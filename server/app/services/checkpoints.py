"""Conversation checkpoints, rewind and branches (task 11-05-conversation-checkpoints; parent design §7, decision D4).

*Checkpoint*: one ``AiCheckpoint`` row per human request (its user message ``message_seq``) listing every object that
request's operations created, changed or archived: ``{object_type, object_id, before_version_id | None (created),
after_version_id | None (archived)}``. The entries are derived from the records' own provenance — versions saved by
the request's runs, its saved CAD results (and their card undo), its main-agent steps (``create_part``,
``set_appearance``), its applied workflow plans and its design versions — so the row written when an operation of
the request ends (:func:`record`, from ``assistant._on_terminal`` in that transaction) is rebuilt identically at any
time (:func:`refresh`, before every rewind), including work applied after the turn (a workflow plan).

*Branches*: messages carry ``branch_key``; ``AiConversation.active_branch_key`` is the branch new messages join. A
branch other than ``main`` starts with a notice whose ``payload.branch = {parent, fork_seq}`` and shows its own
messages after its parent's view before ``fork_seq`` (:func:`lineage`). No message is moved or deleted.

*Rewind* (to before user message ``to_seq``) and *activation* of another branch move every object changed between the
current view and the target view to its version in the target view as a NEW version through the owner type's
existing restore (:data:`ADAPTERS`); an object created there is archived. An object whose head is not the version
this conversation last produced was changed by someone else: 409 ``rewind_conflict`` lists it with the choices
``keep`` / ``restore`` / ``skip`` and nothing changes until the person resends with a choice for it. A running turn is
stopped first (the existing Stop); while the stopped work has not ended the move is 409 ``rewind_busy`` (the client
sends it again). Locks: project (share) → objects sorted by id → conversation. Idempotent by key
(stored on the notice the move writes), audited; the move writes its own checkpoint so it can be rewound the same way.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable, Literal, Sequence

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..errors import AppError, conflict, not_found
from ..models import (AiCheckpoint, AiConversation, AiDesignPlanVersion, AiMessage, AiOperation, AppearanceRevision,
                      Assembly, AssemblyRevision, Drawing, DrawingDocument, DrawingDocumentVersion, ModelRevision, NodeRun,
                      Part, User, Workflow, WorkflowRun)
from ..security import project_access
from . import feature_flags as features
from .audit import audit

log = logging.getLogger("partroute.checkpoints")

FLAG = "conversation_checkpoints"
MAIN = "main"
MODELS = "models_and_conversation"
Mode = Literal["models_and_conversation", "conversation_only"]
CHOICES = ("keep", "restore", "skip")
#: Recorded but never moved: a design version belongs to its request and is immutable (the next request authors anew).
RECORD_ONLY = frozenset({"design_spec"})
Chain = list[tuple[str, int | None]]


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def _s(value: Any) -> str | None:
    return str(value) if value is not None else None


# --- branches and views -----------------------------------------------------------------------------------------


def _starts(db: Session, conversation_id: uuid.UUID) -> dict[str, dict]:
    """Every branch but ``main``: key → ``{parent, fork_seq, seq}`` from its first (branch-starting) notice."""
    out: dict[str, dict] = {}
    for key, seq, payload in db.execute(select(AiMessage.branch_key, AiMessage.seq, AiMessage.payload).where(
            AiMessage.conversation_id == conversation_id, AiMessage.kind == "notice",
            AiMessage.payload.has_key("branch")).order_by(AiMessage.seq)):
        branch = (payload or {}).get("branch")
        if key not in out and isinstance(branch, dict):
            out[key] = {"parent": str(branch.get("parent") or MAIN), "fork_seq": int(branch.get("fork_seq") or 0), "seq": seq}
    return out


def lineage(starts: dict[str, dict], key: str) -> Chain:
    """The branches a view shows: ``[(key, seq limit)]`` from ``key`` up to ``main`` (a parent only before the fork)."""
    chain: Chain = []
    limit: int | None = None
    while key not in {k for k, _ in chain}:
        chain.append((key, limit))
        start = starts.get(key)
        if start is None:
            break
        limit = start["fork_seq"] if limit is None else min(limit, start["fork_seq"])
        key = start["parent"]
    return chain


def visible(chain: Chain, branch_key: str, seq: int) -> bool:
    return any(branch_key == key and (limit is None or seq < limit) for key, limit in chain)


def in_view(db: Session, conv: AiConversation, msgs: list[AiMessage]) -> list[AiMessage]:
    """The messages of the active branch's view (the model context and the summary read only these)."""
    if conv.active_branch_key == MAIN:  # main has no parent: no lookup for a conversation that never left it
        return [m for m in msgs if m.branch_key == MAIN]
    chain = lineage(_starts(db, conv.id), conv.active_branch_key)
    return [m for m in msgs if visible(chain, m.branch_key, m.seq)]


def detail_view(db: Session, conv: AiConversation, *, full: bool) -> tuple[Any, list[dict] | None]:
    """The condition on ``AiMessage`` the conversation detail reads its messages and their operations with (the
    active branch's view), and on a full read the branches (empty until the first rewind). An incremental poll lists
    no branches and, on ``main`` (no parent), looks nothing up."""
    starts = _starts(db, conv.id) if full or conv.active_branch_key != MAIN else {}
    chain = lineage(starts, conv.active_branch_key)
    view = or_(*(and_(AiMessage.branch_key == key, *([AiMessage.seq < limit] if limit is not None else [])) for key, limit in chain))
    return view, (_branches_out(db, conv, starts, chain) if full else None)


def _branches_out(db: Session, conv: AiConversation, starts: dict[str, dict], chain: Chain) -> list[dict]:
    if not starts:
        return []
    rows = db.execute(select(AiMessage.branch_key, func.count(), func.max(AiMessage.seq),
                             func.min(AiMessage.seq).filter(AiMessage.role == "user"))
                      .where(AiMessage.conversation_id == conv.id).group_by(AiMessage.branch_key)).all()
    firsts = [first for *_, first in rows if first is not None]
    texts = dict(db.execute(select(AiMessage.seq, func.left(AiMessage.text, 200))
                            .where(AiMessage.conversation_id == conv.id, AiMessage.seq.in_(firsts))).all()) if firsts else {}
    own = {key: {"messages": n, "last_seq": last,
                 "first_request": {"seq": first, "text": texts.get(first) or ""} if first is not None else None}
           for key, n, last, first in rows}
    shown = {key for key, _ in chain}
    out = []
    for key in (MAIN, *starts):
        start = starts.get(key) or {}
        out.append({"key": key, "parent": start.get("parent"), "fork_seq": start.get("fork_seq"),
                    "active": key == conv.active_branch_key, "in_view": key in shown,
                    **own.get(key, {"messages": 0, "first_request": None, "last_seq": 0})})
    return out


def branch_messages(db: Session, user: User, conversation_id: uuid.UUID, key: str) -> list[dict]:
    """Read one branch as it would show if active (a folded branch stays readable; reads need no flag)."""
    from . import assistant as asst
    from . import assistant_refs as refs

    conv, _ = asst.load_conversation(db, user, conversation_id)
    starts = _starts(db, conv.id)
    if key != MAIN and key not in starts:
        raise not_found("branch")
    chain = lineage(starts, key)
    msgs = [m for m in db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id).order_by(AiMessage.seq))
            if visible(chain, m.branch_key, m.seq)]
    statuses = refs.ref_statuses(db, [r for m in msgs for r in asst._refs_of_message(m)])
    return [asst.message_out(m, statuses) for m in msgs]


# --- checkpoint entries ---------------------------------------------------------------------------------------


def _entry(kind: str, object_id: Any, before: Any, after: Any) -> dict:
    return {"object_type": kind, "object_id": str(object_id), "before_version_id": _s(before), "after_version_id": _s(after)}


def _rows(db: Session, model: type, nodes: set[uuid.UUID], ids: set[uuid.UUID]) -> list:
    conds = ([model.node_run_id.in_(nodes)] if nodes and hasattr(model, "node_run_id") else []) + ([model.id.in_(ids)] if ids else [])
    return list(db.scalars(select(model).where(or_(*conds)))) if conds else []


def _spans(rows: list, owner: str, order: Callable[[Any], Any]) -> dict[Any, list]:
    groups: dict[Any, list] = {}
    for row in sorted(rows, key=order):
        groups.setdefault(getattr(row, owner), []).append(row)
    return groups


def entries_for(db: Session, msg: AiMessage) -> list[dict]:
    """Every object the request of ``msg`` created, changed or archived, with its version before and after it."""
    from . import assets
    from .cad_results import _base_id

    ops = list(db.scalars(select(AiOperation).where(AiOperation.message_id == msg.id)))
    runs = {o.run_id for o in ops if o.run_id}
    nodes = set(db.scalars(select(NodeRun.id).where(NodeRun.run_id.in_(runs)))) if runs else set()
    saved: dict[str, set[uuid.UUID]] = {}
    for o in ops:  # the saved result of each operation and the person's card undo of it (this conversation's own act)
        card = (o.result or {}).get("cad_result") or {}
        for vid in (card.get("version_id"), ((card.get("undo") or {}).get("restored") or {}).get("version_id")):
            if _uuid(vid):
                saved.setdefault(str(card.get("object_type")), set()).add(_uuid(vid))  # type: ignore[arg-type]
    steps = [s for o in ops for s in (o.result or {}).get("steps") or [] if isinstance(s, dict) and s.get("status") == "ok"]
    out: list[dict] = []
    created_parts: set[uuid.UUID] = set()
    for part_id, revs in _spans(_rows(db, ModelRevision, nodes, saved.get("part_model", set())), "part_id", lambda r: r.rev_no).items():
        out.append(_entry("part_model", part_id, revs[0].parent_id, revs[-1].id))
        if revs[0].parent_id is None:
            created_parts.add(part_id)
    drawing_rows = _rows(db, Drawing, nodes, saved.get("part_drawing", set()))
    lineage_of = {d.id: assets.version_for(db, "drawing", d.id) for d in drawing_rows}  # a drawing head follows its asset lineage
    for part_id, drawings in _spans(drawing_rows, "part_id", lambda d: getattr(lineage_of[d.id], "version_no", 0)).items():
        out.append(_entry("part_drawing", part_id, _base_id(db, "part_drawing", drawings[0], lineage_of[drawings[0].id]), drawings[-1].id))
    for asm_id, revs in _spans(_rows(db, AssemblyRevision, nodes, saved.get("assembly", set())), "assembly_id", lambda r: r.rev_no).items():
        out.append(_entry("assembly", asm_id, revs[0].parent_id, revs[-1].id))
    for doc_id, versions in _spans(_rows(db, DrawingDocumentVersion, set(), saved.get("drawing_document", set())), "document_id",
                                   lambda v: v.version_no).items():
        out.append(_entry("drawing_document", doc_id, versions[0].parent_id, versions[-1].id))
    created_parts |= {pid for s in steps if s.get("tool") == "create_part" if (pid := _uuid((s.get("refs") or {}).get("part_id")))}
    if created_parts:  # a part this request made exists after it and did not before it
        out += [_entry("part", p.id, None, p.id) for p in db.scalars(select(Part).where(Part.id.in_(created_parts)))
                if p.created_at >= msg.created_at]
    shades = {aid for s in steps if s.get("tool") == "set_appearance" if (aid := _uuid((s.get("refs") or {}).get("appearance_id")))}
    for subject_id, rows in _spans(_rows(db, AppearanceRevision, set(), shades), "subject_id", lambda r: r.seq).items():
        base = db.get(AppearanceRevision, rows[0].base_id) if rows[0].base_id else None
        out.append(_entry("appearance", subject_id, base.id if base is not None and base.subject_id == subject_id else None, rows[-1].id))
    flows: dict[str, list] = {}
    for o in sorted(ops, key=lambda o: (o.created_at, str(o.id))):
        res = o.result if isinstance(o.result, dict) else {}
        app = res.get("application") if isinstance(res.get("application"), dict) else {}
        if o.kind == "workflow_edit" and app.get("state") == "applied" and res.get("workflow_id"):
            flows.setdefault(str(res["workflow_id"]), []).append((app.get("version_before"), app.get("version_after")))
        elif o.kind == "workflow_create" and app.get("state") == "applied" and app.get("workflow_id"):
            flows.setdefault(str(app["workflow_id"]), []).append((None, app.get("version")))
    out += [_entry("workflow", wid, spans[0][0], spans[-1][1]) for wid, spans in flows.items()]
    designs = list(db.scalars(select(AiDesignPlanVersion).where(AiDesignPlanVersion.root_operation_id.in_([o.id for o in ops])))) if ops else []
    for plan_id, versions in _spans(designs, "plan_id", lambda v: v.version).items():
        out.append(_entry("design_spec", plan_id, versions[0].parent_version_id, versions[-1].id))
    return sorted((e for e in out if e["before_version_id"] != e["after_version_id"]), key=lambda e: (e["object_type"], e["object_id"]))


def _save(db: Session, msg: AiMessage, entries: list[dict]) -> None:
    stmt = insert(AiCheckpoint).values(id=uuid.uuid4(), conversation_id=msg.conversation_id, message_seq=msg.seq,
                                       operation_id=msg.operation_id, branch_key=msg.branch_key, entries=entries)
    db.execute(stmt.on_conflict_do_update(index_elements=["conversation_id", "message_seq"],
                                          set_={"entries": stmt.excluded.entries, "operation_id": stmt.excluded.operation_id}))


def record(db: Session, op: AiOperation) -> None:
    """The checkpoint of ``op``'s request, (re)written when one of its operations ends. Bookkeeping: never blocks it."""
    if not features.enabled(FLAG):
        return
    try:
        with db.begin_nested():
            msg = db.get(AiMessage, op.message_id)
            if msg is not None and msg.role == "user":
                _save(db, msg, entries_for(db, msg))
    except Exception:
        log.exception("checkpoint of operation %s was not recorded", op.id)


def refresh(db: Session, conv: AiConversation) -> None:
    """Rebuild every request's checkpoint from the records (late applications, rows a concurrent end did not see)."""
    for msg in db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id, AiMessage.role == "user",
                                                  AiMessage.operation_id.is_not(None))):
        _save(db, msg, entries_for(db, msg))
    db.flush()


def _all(db: Session, conversation_id: uuid.UUID) -> list[AiCheckpoint]:
    return list(db.scalars(select(AiCheckpoint).where(AiCheckpoint.conversation_id == conversation_id)
                           .order_by(AiCheckpoint.message_seq).execution_options(populate_existing=True)))


# --- restore adapters (each reuses its owner type's existing restore path) -------------------------------------


class _Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Ctx:
    db: Session
    user: User
    conv: AiConversation


def _archive(ctx: Ctx, row: Any, kind: str, archived: bool) -> None:
    if (row.archived_at is not None) == archived:
        return
    row.archived_at = _now() if archived else None
    audit(ctx.db, action=f"{kind}.{'archive' if archived else 'restore'}", subject_type=kind, subject_id=row.id,
          user_id=ctx.user.id, project_id=row.project_id, data={"via": "conversation_rewind", "conversation_id": str(ctx.conv.id)})


def _part_head(db: Session, part: Part) -> str | None:
    return None if part.archived_at is not None else str(part.id)


def _part_restore(ctx: Ctx, part: Part, head: str | None, target: str | None) -> str | None:
    _archive(ctx, part, "part", target is None)
    return target


def _model_head(db: Session, part: Part) -> str | None:
    from .revisions import head_of

    return _s(getattr(head_of(db, part.id), "id", None))


def _model_restore(ctx: Ctx, part: Part, head: str | None, target: str | None) -> str | None:
    from .cad_admission import check_free
    from .revisions import restore

    if target is None or head is None:
        raise _Skip("no_previous_version")
    check_free(ctx.db, ctx.user, part.id)
    return str(restore(ctx.db, part_id=part.id, user=ctx.user, base_revision_id=uuid.UUID(head), revision_id=uuid.UUID(target)).id)


def _drawing_head(db: Session, part: Part) -> str | None:
    from .drawings import latest

    return _s(getattr(latest(db, part.id), "id", None))


def _drawing_restore(ctx: Ctx, part: Part, head: str | None, target: str | None) -> str | None:
    from .cad_admission import check_free
    from .drawings import restore

    if target is None or head is None:
        raise _Skip("no_previous_version")
    check_free(ctx.db, ctx.user, part.id)
    return str(restore(ctx.db, part_id=part.id, user=ctx.user, base_drawing_id=uuid.UUID(head), drawing_id=uuid.UUID(target)).id)


def _assembly_head(db: Session, asm: Assembly) -> str | None:
    from .assemblies import latest_revision

    return None if asm.archived_at is not None else _s(getattr(latest_revision(db, asm.id), "id", None))


def _assembly_restore(ctx: Ctx, asm: Assembly, head: str | None, target: str | None) -> str | None:
    from .assemblies import latest_revision, restore_revision

    _archive(ctx, asm, "assembly", target is None)
    current = latest_revision(ctx.db, asm.id)
    if target is None or current is None or str(current.id) == target:
        return target
    return str(restore_revision(ctx.db, assembly_id=asm.id, user=ctx.user, base_revision_id=current.id,
                                revision_id=uuid.UUID(target)).id)


def _document_head(db: Session, doc: DrawingDocument) -> str | None:
    return None if doc.archived_at is not None else _s(doc.head_version_id)


def _document_restore(ctx: Ctx, doc: DrawingDocument, head: str | None, target: str | None) -> str | None:
    from .drawing_documents import restore

    _archive(ctx, doc, "drawing_document", target is None)
    if target is None or doc.head_version_id is None or str(doc.head_version_id) == target:
        return target
    return str(restore(ctx.db, document_id=doc.id, user=ctx.user, base_version_id=doc.head_version_id, version_id=target,
                       note="conversation rewind").id)


def _workflow_head(db: Session, w: Workflow) -> str | None:
    return None if w.archived_at is not None else str(w.version)


def _workflow_graph(ctx: Ctx, w: Workflow, version: int) -> dict | None:
    """The graph of version ``version`` of ``w`` as this conversation's plans recorded it (before / after each)."""
    if w.version == version:
        return w.graph
    for o in ctx.db.scalars(select(AiOperation).where(AiOperation.conversation_id == ctx.conv.id,
                                                      AiOperation.kind.in_(("workflow_edit", "workflow_create")))):
        res = o.result if isinstance(o.result, dict) else {}
        app = res.get("application") if isinstance(res.get("application"), dict) else {}
        if str(res.get("workflow_id") or app.get("workflow_id")) != str(w.id):
            continue
        if app.get("version_before") == version and isinstance(res.get("graph_before"), dict):
            return res["graph_before"]
        if version in (app.get("version_after"), app.get("version")) and isinstance(res.get("graph_after"), dict):
            return res["graph_after"]
    return None


def _workflow_restore(ctx: Ctx, w: Workflow, head: str | None, target: str | None) -> str | None:
    graph = _workflow_graph(ctx, w, int(target)) if target is not None else None
    if target is not None and graph is None:
        raise _Skip("version_unavailable")  # before anything is written
    _archive(ctx, w, "workflow", target is None)
    if target is None or str(w.version) == target:
        return target
    before = w.version
    w.graph, w.version = graph, before + 1  # a new version, as the workflow undo writes it
    audit(ctx.db, action="ai.workflow.rewind", subject_type="workflow", subject_id=w.id, user_id=ctx.user.id,
          project_id=w.project_id, data={"conversation_id": str(ctx.conv.id), "version_before": before,
                                         "version_after": w.version, "restored_version": int(target)})
    return str(w.version)


def _appearance_head(db: Session, rev: Any) -> str | None:
    from . import appearance

    kind = appearance.PART if isinstance(rev, ModelRevision) else appearance.ASSEMBLY
    return _s(getattr(appearance.latest(db, kind, rev.id), "id", None))


def _appearance_restore(ctx: Ctx, rev: Any, head: str | None, target: str | None) -> str | None:
    from . import appearance

    if target is None:
        raise _Skip("no_previous_version")
    if not features.enabled("appearance"):
        raise _Skip("feature_disabled")
    geom = appearance.part_geometry(ctx.db, rev) if isinstance(rev, ModelRevision) else appearance.assembly_geometry(ctx.db, rev)
    current = appearance.latest(ctx.db, geom.kind, rev.id)
    row = appearance.apply(ctx.db, ctx.user.id, geom, op="restore", expected_seq=current.seq if current else None,
                           restore_id=uuid.UUID(target), via="conversation_rewind")
    return _s(getattr(row, "id", None)) or head


def _geometry(db: Session, object_id: uuid.UUID, lock: bool) -> Any:
    return db.get(ModelRevision, object_id) or db.get(AssemblyRevision, object_id)  # immutable; the service checks its seq


@dataclass(frozen=True)
class Adapter:
    owner: Callable[[Session, uuid.UUID, bool], Any]  # the row the restore locks / reads (part, assembly, document, ...)
    head: Callable[[Session, Any], str | None]
    restore: Callable[[Ctx, Any, str | None, str | None], str | None]
    order: int  # existence first (archive / unarchive), then the versions inside it


def _get(model: type) -> Callable[[Session, uuid.UUID, bool], Any]:
    def get(db: Session, oid: uuid.UUID, lock: bool) -> Any:
        stmt = select(model).where(model.id == oid)
        return db.scalar(stmt.with_for_update().execution_options(populate_existing=True) if lock else stmt)
    return get


ADAPTERS: dict[str, Adapter] = {
    "part": Adapter(_get(Part), _part_head, _part_restore, 0),
    "assembly": Adapter(_get(Assembly), _assembly_head, _assembly_restore, 1),
    "drawing_document": Adapter(_get(DrawingDocument), _document_head, _document_restore, 1),
    "workflow": Adapter(_get(Workflow), _workflow_head, _workflow_restore, 1),
    "part_model": Adapter(_get(Part), _model_head, _model_restore, 2),
    "part_drawing": Adapter(_get(Part), _drawing_head, _drawing_restore, 3),
    "appearance": Adapter(_geometry, _appearance_head, _appearance_restore, 4),
}


def _project_of(db: Session, row: Any) -> uuid.UUID | None:
    if isinstance(row, ModelRevision):
        part = db.get(Part, row.part_id)
        return part.project_id if part else None
    if isinstance(row, AssemblyRevision):
        asm = db.get(Assembly, row.assembly_id)
        return asm.project_id if asm else None
    return getattr(row, "project_id", None)


def _title(db: Session, row: Any) -> str:
    if isinstance(row, Part):
        return f"{row.number} · {row.name}"
    if isinstance(row, ModelRevision):
        part = db.get(Part, row.part_id)
        return f"{part.number if part else ''} R{row.rev_no}"
    if isinstance(row, AssemblyRevision):
        asm = db.get(Assembly, row.assembly_id)
        return f"{asm.name if asm else ''} A{row.rev_no}"
    if isinstance(row, DrawingDocument):
        return f"{row.number} · {row.title}"
    return str(getattr(row, "name", "") or getattr(row, "id", ""))


# --- planning a move ------------------------------------------------------------------------------------------


@dataclass
class _Item:
    object_type: str
    object_id: str
    ours: str | None
    target: str | None
    head: str | None = None
    title: str = ""
    row: Any = None

    @property
    def key(self) -> str:
        return f"{self.object_type}:{self.object_id}"

    def out(self, status: str, **extra: Any) -> dict:
        return {"key": self.key, "object_type": self.object_type, "object_id": self.object_id, "title": self.title,
                "status": status, "current_version_id": self.head, "ours_version_id": self.ours,
                "target_version_id": self.target, **extra}


def _plan(cps: list[AiCheckpoint], current: Chain, target: Chain) -> list[_Item]:
    """Per object changed between the two views: its version in the target view and the last one this conversation
    produced (any branch). In the target view an object not changed there is at its version where the views part."""
    frm = [c for c in cps if visible(current, c.branch_key, c.message_seq)]
    to = [c for c in cps if visible(target, c.branch_key, c.message_seq)]
    common = {c.id for c in frm} & {c.id for c in to}
    moved = [c for c in frm + to if c.id not in common]
    items: dict[tuple[str, str], _Item] = {}
    for cp in moved:
        for e in cp.entries or []:
            key = (e["object_type"], e["object_id"])
            if e["object_type"] in RECORD_ONLY or e["object_type"] not in ADAPTERS or key in items:
                continue
            in_target = [x for c in to for x in c.entries or [] if (x["object_type"], x["object_id"]) == key]
            tgt = (in_target[-1]["after_version_id"] if in_target else
                   next(x["before_version_id"] for c in frm if c.id not in common for x in c.entries or []
                        if (x["object_type"], x["object_id"]) == key))
            ours = [x["after_version_id"] for c in cps for x in c.entries or [] if (x["object_type"], x["object_id"]) == key]
            items[key] = _Item(e["object_type"], e["object_id"], ours[-1], tgt)
    return sorted(items.values(), key=lambda i: (ADAPTERS[i.object_type].order, i.object_id))


def _read_heads(db: Session, conv: AiConversation, items: list[_Item], *, lock: bool) -> None:
    for item in items:
        adapter = ADAPTERS[item.object_type]
        row = adapter.owner(db, uuid.UUID(item.object_id), lock)
        if row is None or _project_of(db, row) != conv.project_id:
            raise not_found("checkpoint object")
        item.row, item.head, item.title = row, adapter.head(db, row), _title(db, row)


def _decide(items: list[_Item], choices: dict[str, str], expected: dict[str, str | None] | None) -> list[tuple[_Item, str, str | None]]:
    """``(item, decision, reason)`` with decision restore / unchanged / kept / skipped; 409 ``rewind_conflict`` lists
    every object changed by someone else that has no choice yet (and every head that moved since the person looked)."""
    out, conflicts = _sort(items, choices, expected)
    if conflicts:
        raise conflict("rewind_conflict", "some objects were changed after this conversation's last change; choose for each",
                       conflicts=conflicts, choices=list(CHOICES))
    return out


def _sort(items: list[_Item], choices: dict[str, str], expected: dict[str, str | None] | None) -> tuple[list[tuple[_Item, str, str | None]], list[dict]]:
    """The decisions and the conflicts of :func:`_decide`, without raising (the preview shows both). A part the move
    archives takes its model and drawing with it, so one of them changed by someone else (head neither ours nor the
    target) makes the part the conflict; they follow the part's decision (``_plan`` orders parts first)."""
    children = ("part_model", "part_drawing")
    archived: set[str] = set()
    out, conflicts = [], []
    for item in items:
        choice = choices.get(item.key)
        changed = [c.key for c in items if item.object_type == "part" and item.target is None and c.object_type in children
                   and c.object_id == item.object_id and c.head not in (c.ours, c.target)]
        ours = item.head == item.ours and not changed
        if expected is not None and item.key in expected and expected[item.key] != item.head:
            conflicts.append(item.out("conflict", reason="head_moved"))
        elif item.object_type in children and item.object_id in archived:
            out.append((item, "unchanged", "archived_with_part"))
        elif item.head == item.target:
            out.append((item, "unchanged", None))
        elif item.target is None and item.object_type in (*children, "appearance"):
            out.append((item, "skipped", "no_previous_version"))
        elif ours or choice == "restore":
            out.append((item, "restore", None if ours else "restore_anyway"))
            if item.object_type == "part" and item.target is None:
                archived.add(item.object_id)
        elif choice in ("keep", "skip"):
            out.append((item, "kept" if choice == "keep" else "skipped", "changed_elsewhere"))
        else:
            conflicts.append(item.out("conflict", reason="changed_elsewhere", **({"changed": changed} if changed else {})))
    return out, conflicts


def _plan_sha(db: Session, items: list[_Item], conv: AiConversation) -> str:
    """The identity of what a move would change: each object with its head now and its target (RC09-A01), and the view
    it leaves — the active branch and its last request (AC36: a request written after the preview would be folded too,
    in either mode; the notices of the work the move itself stops are not the person's and change nothing)."""
    last_request = db.scalar(select(func.max(AiMessage.seq)).where(AiMessage.conversation_id == conv.id, AiMessage.role == "user"))
    view = [conv.active_branch_key, last_request]
    return hashlib.sha256(json.dumps([view, sorted([i.key, i.head, i.target] for i in items)]).encode()).hexdigest()


def _check_plan(db: Session, items: list[_Item], conv: AiConversation, expected_plan: str | None) -> None:
    if expected_plan is not None and _plan_sha(db, items, conv) != expected_plan:
        raise conflict("rewind_plan_changed", "what this move would change is no longer what was previewed; look at the preview again")


#: The object types of a checkpoint whose versions an outcome knows the producer of (``outcomes.producer_of``).
_ARTIFACT_OF = {"part_model": "model_revision", "part_drawing": "part_drawing", "assembly": "assembly_revision",
                "drawing_document": "drawing_document_version"}


def _execute(ctx: Ctx, decisions: list[tuple[_Item, str, str | None]]) -> list[dict]:
    results = []
    for item, decision, reason in decisions:
        if decision != "restore":
            results.append(item.out(decision, **({"reason": reason} if reason else {})))
            continue
        try:
            new = ADAPTERS[item.object_type].restore(ctx, item.row, item.head, item.target)
        except _Skip as skip:
            results.append(item.out("skipped", reason=skip.reason))
            continue
        status = "archived" if new is None else "restored"
        artifact_type = _ARTIFACT_OF.get(item.object_type)
        if new is not None and artifact_type is not None and item.head:
            from . import outcomes

            outcomes.event(ctx.db, "restored", artifact=(artifact_type, item.head), actor=ctx.user,
                           ref={"object_type": item.object_type, "restored_version_id": str(new)},
                           dedupe_key=f"restored:{new}")  # scoring E1: beside the outcome of the request that made the replaced head
        results.append(item.out(status, new_version_id=new, **({"reason": reason} if reason else {})))
    return results


# --- moves: rewind and branch activation ----------------------------------------------------------------------


def _replay(db: Session, conversation_id: uuid.UUID, key: str, fingerprint: dict) -> dict | None:
    notice = db.scalar(select(AiMessage).where(AiMessage.conversation_id == conversation_id, AiMessage.kind == "notice",
                                               AiMessage.payload["idempotency_key"].astext == key).limit(1))
    if notice is None:
        return None
    stored = dict((notice.payload or {}).get("checkpoint") or {})
    if any(stored.get(k) != v for k, v in fingerprint.items()):
        raise conflict("idempotency_conflict", "this idempotency key was used for a different rewind", **fingerprint)
    return {**stored, "replayed": True}


def _request_message(db: Session, conv: AiConversation, seq: int) -> AiMessage:
    msg = db.scalar(select(AiMessage).where(AiMessage.conversation_id == conv.id, AiMessage.seq == seq))
    if msg is None or msg.role != "user":
        raise not_found("request message")
    if not in_view(db, conv, [msg]):
        raise conflict("message_not_in_view", "this message is on a folded branch; return to that branch first", seq=seq)
    return msg


def _stop_running(db: Session, user: User, conv: AiConversation) -> None:
    """CK-R08: the conversation's running work stops first, with the existing Stop (each stop commits). RC09-A09: work
    whose run already has its stop requested is only followed to its end (``rewind_busy`` until then), never stopped
    again — a resent move or a sub-agent its task's Stop already reached sends no second Stop."""
    from . import assistant as asst

    for oid in list(db.scalars(select(AiOperation.id).where(AiOperation.conversation_id == conv.id,
                                                             AiOperation.status.in_(asst.ACTIVE)).order_by(AiOperation.created_at))):
        op = db.get(AiOperation, oid, populate_existing=True)
        if op is None or op.status not in asst.ACTIVE:
            continue
        run = db.get(WorkflowRun, op.run_id, populate_existing=True) if op.run_id else None
        if run is not None and run.cancel_requested:
            asst.sync_operation(db, op)
            db.commit()
            continue
        try:
            asst.cancel(db, user, oid)
        except AppError as exc:
            db.rollback()
            if exc.code == "not_cancellable":
                raise _busy(oid) from None
            raise


def _busy(operation_id: Any) -> AppError:
    return conflict("rewind_busy", "an operation of this conversation is still finishing; try again in a moment",
                    operation_id=str(operation_id))


def _require_idle(db: Session, conv: AiConversation) -> None:
    """Under the conversation lock: a stop is only requested, and work still running could save after the move, so
    409 ``rewind_busy`` while an operation of the conversation is active or its run has not ended (the client sends
    the same move again once the stop has landed)."""
    from . import assistant as asst

    busy = db.scalar(select(AiOperation.id).outerjoin(WorkflowRun, WorkflowRun.id == AiOperation.run_id)
                     .where(AiOperation.conversation_id == conv.id,
                            or_(AiOperation.status.in_(asst.ACTIVE), WorkflowRun.status.not_in(asst.RUN_TERMINAL))).limit(1))
    if busy is not None:
        raise _busy(busy)


def _items(db: Session, conv: AiConversation, target_of: Callable[[AiConversation, dict[str, dict]], Chain]) -> list[_Item]:
    """What moving ``conv``'s objects to ``target_of`` would do, from its checkpoints now: one plan for the move and its
    preview (:func:`preview_move`)."""
    starts = _starts(db, conv.id)
    return _plan(_all(db, conv.id), lineage(starts, conv.active_branch_key), target_of(conv, starts))


def _move(db: Session, user: User, conversation_id: uuid.UUID, *, action: str, mode: Mode, idempotency_key: str,
          choices: dict[str, str] | None, expected_heads: dict[str, str | None] | None, fingerprint: dict,
          target_of: Callable[[AiConversation, dict[str, dict]], Chain], check: Callable[[AiConversation], None],
          finish: Callable[[AiConversation, str, list[dict]], dict], expected_plan: str | None = None) -> dict:
    from . import assistant as asst
    from .lifecycle import lock_project

    conv, _ = asst.load_conversation(db, user, conversation_id)
    models = mode == MODELS
    project_access(db, user, conv.project_id, "design" if models else "view")  # CK-R07: before the feature check
    features.require_enabled(FLAG)
    asst.require_open(conv)
    if (replayed := _replay(db, conv.id, idempotency_key, fingerprint)) is not None:
        return replayed
    check(conv)

    def plan() -> list[_Item]:
        return _items(db, conv, target_of) if models else []

    # nothing is stopped for a move the person still has to decide on, or one that is no longer what they previewed
    if models:
        refresh(db, conv)
    items = plan()
    _read_heads(db, conv, items, lock=False)
    _check_plan(db, items, conv, expected_plan)
    _decide(items, choices or {}, expected_heads)
    db.commit()
    _stop_running(db, user, conv)
    if models:
        refresh(db, conv)  # what the stopped work saved meanwhile
        db.commit()
    lock_project(db, conv.project_id)
    project_access(db, user, conv.project_id, "design" if models else "view")
    items = plan()
    for item in sorted(items, key=lambda i: i.object_id):  # objects sorted by id, then the conversation
        ADAPTERS[item.object_type].owner(db, uuid.UUID(item.object_id), True)
    conv = asst.lock_conversation(db, conv.id)
    asst.require_open(conv)
    if (replayed := _replay(db, conv.id, idempotency_key, fingerprint)) is not None:
        return replayed
    check(conv)
    _require_idle(db, conv)
    items = plan()
    _read_heads(db, conv, items, lock=True)
    _check_plan(db, items, conv, expected_plan)
    decisions = _decide(items, choices or {}, expected_heads)
    with db.begin_nested():
        results = _execute(Ctx(db, user, conv), decisions)
        out = finish(conv, idempotency_key, results)
        db.flush()
    return out


def _notice(db: Session, conv: AiConversation, *, text: str, idempotency_key: str, out: dict, branch: dict | None,
            results: list[dict], user: User) -> dict:
    """The move's notice (on the branch now active), its own checkpoint and audit; the summary follows the view. The
    stored result carries the notice's own ``notice_seq`` (its seq is taken before it is written), so a replay returns
    the first result unchanged (RC09-A06, D13: only ``replayed`` differs)."""
    from . import assistant as asst
    from . import assistant_context as actx

    out = {**out, "notice_seq": conv.next_seq}  # the seq _append gives the notice
    msg = asst._append(db, conv, role="assistant", kind="notice", text=text,
                       payload={"code": out["action"], "idempotency_key": idempotency_key, "checkpoint": out,
                                **({"branch": branch} if branch else {})})
    entries = [_entry(r["object_type"], r["object_id"], r["current_version_id"], r["new_version_id"])
               for r in results if r["status"] in ("restored", "archived")]
    db.add(AiCheckpoint(conversation_id=conv.id, message_seq=msg.seq, branch_key=conv.active_branch_key, entries=entries))
    conv.last_activity_at = _now()
    conv.version = (conv.version or 0) + 1
    audit(db, action=f"ai.conversation.{out['action']}", subject_type="ai_conversation", subject_id=conv.id, user_id=user.id,
          project_id=conv.project_id, data={k: out[k] for k in ("mode", "to_seq", "branch", "active_branch_key", "objects") if k in out})
    db.flush()
    try:
        with db.begin_nested():
            actx.refresh_summary(db, conv, force=True)
    except Exception:
        log.exception("summary of conversation %s was not rebuilt after a rewind", conv.id)
    return {**out, "replayed": False}


#: The person's choices a request froze (its operation's snapshot) that an edit-and-rerun sends again; the send checks
#: them as it checks any send. ``requested_execution_policy`` is the explicit policy (none: the project default).
#: ``scope_choices`` are the send's own (``scope_choices_own`` beside an enhancement, RC06-A06): the send derives the
#: enhancement's quick choices again from the edited text, so a chip whose sentence the person changed no longer holds.
RERUN_OPTIONS = {"model_config_id": "model_config_id", "revise": "revise", "reuse_earlier_builds": "reuse_earlier_builds",
                 "scope_choices": "scope_choices", "enhancement_id": "enhancement_id",
                 "execution_policy": "requested_execution_policy"}


def _options(db: Session, msg: AiMessage) -> dict:
    op = db.get(AiOperation, msg.operation_id) if msg.operation_id else None
    frozen = (op.request if op is not None and isinstance(op.request, dict) else None) or {}
    if "scope_choices_own" in frozen:  # an older request without it re-sends its merged choices
        frozen = {**frozen, "scope_choices": frozen["scope_choices_own"]}
    return {name: frozen[key] for name, key in RERUN_OPTIONS.items() if frozen.get(key) not in (None, "", {})}


def _following(db: Session, user: User, conv: AiConversation, items: list[dict], results: list[dict]) -> list[dict]:
    """``items`` with each reference to a version this move replaced by a restore made again on the restored copy, as
    adding it anew would (a workflow is pinned by its version number); one that no longer normalises — a face picked on
    another build — stays as it was and reads stale."""
    from . import assistant_refs as refs

    def pin(workflow: bool, object_id: Any, version: Any) -> str:
        return f"{object_id}:v{version}" if workflow else str(version)

    moved = {pin(r["object_type"] == "workflow", r["object_id"], r["target_version_id"]): r["new_version_id"]
             for r in results if r["status"] == "restored"}
    out = []
    for ref in items:
        workflow = ref.get("kind") == "workflow"
        new = moved.get(pin(workflow, ref.get("object_id"), ref.get("version") if workflow else ref.get("object_id")))
        if new is not None:
            try:
                ref = refs.normalize_ref(db, user, conv.project_id, refs.AiRefInput.model_validate(
                    {**ref, **({"version": int(new)} if workflow else {"object_id": new})}))
            except (AppError, ValueError):
                pass
        out.append(ref)
    return out


def rerun(db: Session, user: User, conversation_id: uuid.UUID, seq: int, *, text: str, client_request_id: uuid.UUID,
          execution_policy: str | None, mode: Mode, idempotency_key: str, choices: dict[str, str] | None = None,
          expected_heads: dict[str, str | None] | None = None, expected_plan: str | None = None) -> tuple[dict, dict, bool]:
    """Edit and rerun: :func:`rewind` to before ``seq`` (committed), then send ``text`` on the new branch with that
    request's operation, references (in the composer) and frozen options (``prefill.options``); an explicit
    ``execution_policy`` wins. Both steps are idempotent by key. Returns (rewind result, send result, created)."""
    from . import assistant as asst

    result = rewind(db, user, conversation_id, to_seq=seq, mode=mode, idempotency_key=idempotency_key, choices=choices,
                    expected_heads=expected_heads, expected_plan=expected_plan)
    db.commit()
    prefill = result.get("prefill") or {}
    opts = prefill.get("options") or {}
    sent, created = asst.send(db, user, conversation_id, client_request_id=client_request_id, text=text,
                              operation=prefill.get("operation") or "auto", auto_references=False,
                              execution_policy=execution_policy or opts.get("execution_policy"),
                              model_config_id=_uuid(opts.get("model_config_id")), revise=opts.get("revise"),
                              reuse_earlier_builds=opts.get("reuse_earlier_builds"), scope_choices=opts.get("scope_choices"),
                              enhancement_id=_uuid(opts.get("enhancement_id")))
    return result, sent, created


def _rewind_target(to_seq: int) -> Callable[[AiConversation, dict[str, dict]], Chain]:
    def target(conv: AiConversation, starts: dict[str, dict]) -> Chain:
        return [(key, to_seq if limit is None else min(limit, to_seq)) for key, limit in lineage(starts, conv.active_branch_key)]
    return target


def _branch_check(db: Session, key: str) -> Callable[[AiConversation], None]:
    def check(conv: AiConversation) -> None:
        if key != MAIN and key not in _starts(db, conv.id):
            raise not_found("branch")
        if key == conv.active_branch_key:
            raise conflict("branch_active", "this branch is already the active one", branch=key)
    return check


def rewind(db: Session, user: User, conversation_id: uuid.UUID, *, to_seq: int, mode: Mode, idempotency_key: str,
           choices: dict[str, str] | None = None, expected_heads: dict[str, str | None] | None = None,
           expected_plan: str | None = None) -> dict:
    """Back to before user message ``to_seq``: objects as they were then (new versions), later messages folded into
    the branch the view leaves, a new active branch, the composer holding that message's references (``prefill``;
    a reference to a version the rewind restored follows the restored copy) and its frozen options."""
    from . import assistant as asst

    def finish(conv: AiConversation, key: str, results: list[dict]) -> dict:
        msg = _request_message(db, conv, to_seq)
        parent, new = conv.active_branch_key, f"b-{uuid.uuid4().hex[:10]}"
        conv.active_branch_key = new
        refs = ([msg.target] if msg.target else []) + [r for r in msg.references or [] if not msg.target or r.get("key") != msg.target.get("key")]
        refs = _following(db, user, conv, refs, results)
        target_key = refs[0].get("key") if msg.target else None
        asst._set_composer(conv, target_key, refs)
        payload = msg.payload or {}
        out = {"action": "rewind", "mode": mode, "to_seq": to_seq, "active_branch_key": new, "folded_branch_key": parent,
               "branch": {"key": new, "parent": parent, "fork_seq": to_seq}, "objects": results,
               "prefill": {"seq": msg.seq, "text": msg.text, "operation": payload.get("requested_operation") or "auto",
                           "target_key": target_key, "reference_keys": [r.get("key") for r in refs], "options": _options(db, msg)}}
        return _notice(db, conv, text=f"Rewound to before message {to_seq}", idempotency_key=key, out=out,
                       branch={"parent": parent, "fork_seq": to_seq}, results=results, user=user)

    return _move(db, user, conversation_id, action="rewind", mode=mode, idempotency_key=idempotency_key, choices=choices,
                 expected_heads=expected_heads, fingerprint={"action": "rewind", "to_seq": to_seq, "mode": mode},
                 target_of=_rewind_target(to_seq), check=lambda conv: _request_message(db, conv, to_seq), finish=finish,
                 expected_plan=expected_plan)


def activate(db: Session, user: User, conversation_id: uuid.UUID, key: str, *, mode: Mode, idempotency_key: str,
             choices: dict[str, str] | None = None, expected_heads: dict[str, str | None] | None = None,
             expected_plan: str | None = None) -> dict:
    """Return to a folded branch: its messages show again and its objects move to their state at its end."""

    def finish(conv: AiConversation, ikey: str, results: list[dict]) -> dict:
        previous = conv.active_branch_key
        conv.active_branch_key = key
        out = {"action": "branch_activated", "mode": mode, "active_branch_key": key, "folded_branch_key": previous, "objects": results}
        return _notice(db, conv, text=f"Returned to branch {key}", idempotency_key=ikey, out=out, branch=None,
                       results=results, user=user)

    return _move(db, user, conversation_id, action="branch_activated", mode=mode, idempotency_key=idempotency_key,
                 choices=choices, expected_heads=expected_heads,
                 fingerprint={"action": "branch_activated", "active_branch_key": key, "mode": mode},
                 target_of=lambda conv, starts: lineage(starts, key), check=_branch_check(db, key), finish=finish,
                 expected_plan=expected_plan)


# --- impact previews and recovery records (RC-09) -------------------------------------------------------------


def preview_move(db: Session, user: User, conversation_id: uuid.UUID, *, mode: Mode, to_seq: int | None = None,
                 branch: str | None = None) -> dict:
    """RC09-A01: what a rewind to before ``to_seq`` (or a return to ``branch``) would do, computed as the move computes
    it and written nowhere: ``change`` (restored as a new version / archived), ``keep`` (unchanged, kept or skipped,
    with the reason), ``conflict`` (changed elsewhere: the move asks for a choice), ``side_effects``, ``snapshot``
    (AC36: when it was taken and the view it read: the active branch and its last message seq) and ``plan_sha256``.
    Sent back as ``expected_plan``, the move refuses with 409 ``rewind_plan_changed`` (nothing stopped or written) once
    what it would change — objects or folded messages — is no longer this. Same access as the move."""
    from . import assistant as asst

    conv, _ = asst.load_conversation(db, user, conversation_id)
    models = mode == MODELS
    project_access(db, user, conv.project_id, "design" if models else "view")
    features.require_enabled(FLAG)
    if to_seq is not None:
        _request_message(db, conv, to_seq)
        action, target_of = "rewind", _rewind_target(to_seq)
    else:
        _branch_check(db, branch or "")(conv)
        action, target_of = "branch_activated", (lambda c, starts: lineage(starts, branch or ""))
    items: list[_Item] = []
    if models:
        savepoint = db.begin_nested()  # the checkpoints rebuilt as the move rebuilds them, then dropped: a preview stores nothing
        try:
            refresh(db, conv)
            items = _items(db, conv, target_of)
            _read_heads(db, conv, items, lock=False)
        finally:
            savepoint.rollback()
    decisions, conflicts = _sort(items, {}, None)
    change = [i.out("archived" if i.target is None else "restored") for i, d, _ in decisions if d == "restore"]
    keep = [i.out(d, **({"reason": r} if r else {})) for i, d, r in decisions if d != "restore"]
    running = db.scalar(select(AiOperation.id).where(AiOperation.conversation_id == conv.id, AiOperation.status.in_(asst.ACTIVE)).limit(1))
    effects = (["stops_running_work"] if running else []) + ["folds_messages"] + (["prefills_composer"] if action == "rewind" else [])
    return {"action": action, "mode": mode, **({"to_seq": to_seq} if to_seq is not None else {"branch": branch}),
            "snapshot": {"as_of": _now().isoformat(), "active_branch_key": conv.active_branch_key, "through_seq": conv.next_seq - 1},
            "change": change, "keep": keep, "conflict": conflicts,
            "side_effects": effects + (["new_versions"] if change else []), "plan_sha256": _plan_sha(db, items, conv)}


#: The steps of an AI assembly request's run in order (``assistant.CHAIN_ORDER``) and the objects each one writes.
_STEP_OBJECTS = {"assembly": ("assembly",), "drawings": ("drawing_document", "part_drawing")}
_FAILING = ("failed", "generated_with_failures")
#: The ref kind of a result state's subject (:func:`_subject_key`).
_SUBJECT_REF = {"model_revision": "part_revision", "assembly_revision": "assembly_revision", "part": "part"}

#: WP04 C17: the gaps no continue closes — the spec has to change, or a person has to decide (a recorded recovery or a
#: placement cause; ``needs_decision`` / ``wait_for_definition`` are WP05's arranged-item recoveries: one that waits for
#: a definition the preview lists takes that definition's action instead).
_NEEDS_SPEC = ("fix_spec", "change_input", "fix_input", "replace_source")
_NEEDS_DECISION = ("answer_questions", "needs_decision", "configure_model", "rebase", "new_independent_work", "wait_for_definition")
_DECISION_CODES = ("quantity_exceeds_positions", "duplicate_definition_candidate")


def _gap_action(recovery: Any, code: Any, rerun: bool) -> str:
    """What a continue does with one missing object: ``needs_spec`` / ``needs_decision`` (no continue closes it), else
    ``retry`` when its step runs again, else ``skip`` (left as it is)."""
    if recovery in _NEEDS_DECISION or code in _DECISION_CODES:
        return "needs_decision"
    if recovery in _NEEDS_SPEC:
        return "needs_spec"
    return "retry" if rerun else "skip"


def continue_items(nodes: dict[str, Any], redo: Sequence[str], revisions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """WP04 C17: per object of an AI assembly request's run, what continuing it with steps ``redo`` does — each item
    ``{object, kind, action, reason}`` with ``action`` ``retry`` (it runs again), ``skip`` (kept as it is: ``reason``
    ``succeeded``, or ``not_selected`` — its step does not run again), ``needs_spec`` / ``needs_decision`` (a gap no
    continue closes: the spec has to change / a person has to decide; ``reason`` its code). Objects: every part
    definition of the assembly step (kind ``definition``), its placement gaps (``placement``, per definition with its
    ``instances``): the assembly failure's WP05 ``details.gaps`` of stage ``placement`` (the arranged-only instances;
    those of one definition with the same cause, recovery, ``depends_on`` and ``questions`` are one item), then each
    other placement / structure gap of its coverage no such gap lists. A gap that waits for definitions (WP05
    ``depends_on``, a list) takes the action of the one that keeps it longest (needs_spec, needs_decision, skip, retry)
    and names them in ``waits_for``; open spec questions are its ``questions``. Then each revision of the saved tree for
    the canonical STEP stage (``revision``: ``revisions`` = ``[{object, assembly_revision_id, step_sha}]``; ``step``
    exported / not_exported / failed with the last stage's ``error`` code) and the drawing and delivery steps (``stage``).
    ``nodes``: node id → its run step (``status``, ``error``, ``outputs``, ``attempt``, ``outputs_attempt``); an output
    its current attempt did not record is history, never read (``engine.current_outputs``)."""
    from ..workflow.engine import current_outputs

    items: list[dict[str, Any]] = []
    asm = nodes.get("assembly")
    value = ((current_outputs(asm) or {}).get("assembly") if asm is not None else None) or {}
    details = ((asm.error or {}).get("details") or {}) if asm is not None else {}
    defs = value.get("definitions") or details.get("definitions") or []  # no revision: the definitions the failure lists
    rerun = "assembly" in redo
    by_key: dict[str, str] = {}
    for d in defs:
        if not isinstance(d, dict) or not d.get("key"):
            continue
        err = d.get("error") if isinstance(d.get("error"), dict) else {}
        if d.get("status") == "built":
            action, reason = "skip", "succeeded"
        elif d.get("status") in ("blocked", "needs_clarification"):
            action, reason = "needs_decision", "spec_questions_open" if d.get("status") == "blocked" else "modeling_questions"
        else:
            action, reason = _gap_action(err.get("recovery"), err.get("code"), rerun), err.get("code") or d.get("status")
        by_key[d["key"]] = action
        items.append({"object": d["key"], "kind": "definition", "action": action,
                      "reason": "not_selected" if action == "skip" and reason != "succeeded" else reason})
    gaps: dict[str, dict[str, Any]] = {}
    for g in details.get("gaps") or []:
        if isinstance(g, dict) and g.get("stage") == "placement" and g.get("key"):
            sig = json.dumps([g.get(k) for k in ("key", "cause", "recovery", "depends_on", "questions")], default=str)
            gaps.setdefault(sig, {**g, "instances": []})["instances"] += list(g.get("instances") or [])
    listed = {k for g in gaps.values() for k in g["instances"]}
    missing = [m for m in (value.get("coverage") or {}).get("missing") or []  # a definition without geometry is listed above
               if isinstance(m, dict) and m.get("stage") != "modeling" and (m.get("key") or m.get("instance"))
               and not (m.get("instances") and set(m["instances"]) <= listed)]
    for m in [*gaps.values(), *missing]:
        waits = list(m.get("depends_on") or [])
        on = {by_key[d] for d in waits if d in by_key}
        action = next((a for a in ("needs_spec", "needs_decision", "skip", "retry") if a in on), None) or _gap_action(
            m.get("recovery"), m.get("code") or m.get("cause"), rerun)
        items.append({"object": m.get("key") or m["instance"], "kind": "placement", "action": action,
                      "reason": "not_selected" if action == "skip" else m.get("code") or m.get("cause"),
                      **({"instances": list(m["instances"])} if m.get("instances") else {}), **({"waits_for": waits} if waits else {}),
                      **({"questions": list(m["questions"])} if m.get("questions") else {})})
    consumers = [n for n in ("drawings", "delivery") if n in nodes]
    staged = any(n in redo for n in consumers)
    # the last canonical STEP stage that ran (assembly, then drawings, then delivery) says why a revision has none
    failures = {r.get("assembly_revision_id"): r.get("error") or {} for nid in ("assembly", *consumers) if nid in nodes
                for r in (((current_outputs(nodes[nid]) or {}).get("assembly_step") or {}).get("revisions") or [])
                if r.get("state") == "failed"}
    for r in revisions:
        done = bool(r.get("step_sha"))
        err = None if done else failures.get(r["assembly_revision_id"])
        items.append({"object": r["object"], "kind": "revision", "assembly_revision_id": r["assembly_revision_id"],
                      "action": "skip" if done or not staged else "retry",
                      "reason": "succeeded" if done else "step_not_exported" if staged else "not_selected",
                      "step": "exported" if done else "failed" if err is not None else "not_exported",
                      **({"error": err.get("code")} if err else {})})
    for nid in consumers:
        n = nodes[nid]
        err = n.error or {}
        if n.status == "succeeded":
            action, reason = "skip", "succeeded"
        elif nid in redo:
            action, reason = "retry", err.get("code") or n.status
        else:
            action = _gap_action(err.get("recovery"), err.get("code"), False)
            reason = "not_selected" if action == "skip" else err.get("code")
        items.append({"object": nid, "kind": "stage", "action": action, "reason": reason})
    return items


def _tree_steps(db: Session, nodes: dict[str, Any]) -> list[dict[str, Any]]:
    """The saved assembly revision tree of the run's assembly step (its current value, ``engine.current_outputs``: root
    first, then each distinct sub-assembly revision) with each revision's canonical STEP (``step_sha``; None while not
    exported), for :func:`continue_items`."""
    from ..workflow.engine import current_outputs
    from .assemblies import subassembly_revisions

    asm = nodes.get("assembly")
    value = ((current_outputs(asm) or {}).get("assembly") if asm is not None else None) or {}
    root = db.get(AssemblyRevision, _uuid(value.get("assembly_revision_id"))) if _uuid(value.get("assembly_revision_id")) else None
    if root is None:
        return []
    tree = [(root.id, f"{value.get('number') or value.get('name') or root.assembly_id} A{root.rev_no}")]
    tree += [(uuid.UUID(s["assembly_revision_id"]), f"{s['number'] or s['name']} A{s['rev_no']}") for s in subassembly_revisions(db, root.id)]
    shas = dict(db.execute(select(AssemblyRevision.id, AssemblyRevision.step_sha).where(AssemblyRevision.id.in_([t[0] for t in tree]))).all())
    return [{"object": label, "assembly_revision_id": str(rid), "step_sha": shas.get(rid)} for rid, label in tree]


def _call(step: dict) -> str:
    """A main-agent call's identity: its tool and its arguments in canonical form (the client's ``failedTools`` key)."""
    return hashlib.sha256(json.dumps([step.get("tool"), step.get("args")], sort_keys=True, default=str).encode()).hexdigest()[:16]


def _names(value: Any, ids: list[str]) -> list[str]:
    """The ids of ``ids`` that ``value`` (a call's arguments, a request target) names."""
    text = json.dumps(value, default=str)
    return sorted(i for i in ids if i in text)


def _referenced(db: Session, op: AiOperation) -> list[str]:
    """The saved objects the person's request of ``op`` named (its target and references)."""
    from .orchestrator import root_of

    root = op if root_of(op) == op.id else db.get(AiOperation, root_of(op))
    req = root.request if root is not None and isinstance(root.request, dict) else {}
    return [str(r["object_id"]) for r in [req.get("target"), *(req.get("references") or [])] if isinstance(r, dict) and r.get("object_id")]


def _settle(failed: dict[str, dict], op: AiOperation, key: Callable[[dict], str] = _call) -> None:
    """``op``'s main-agent calls applied in order to ``failed`` (``key`` of a call → its failed step), one rule with
    the client's ``journey.failedTools``: a failed call is added; a successful one retires the same call (by default
    tool + arguments), a declared scope every refused declaration, a plan_design that saved the turn's design plan every
    failed planning (not the same call otherwise), and a direct change (``design_plans._EDIT_TOOL``) a planning
    refused as ``design_path_unsupported``."""
    from .design_plans import _EDIT_TOOL, PATH_UNSUPPORTED
    from .orchestrator import _steps  # in index order (``_put_step``)

    res = op.result if isinstance(op.result, dict) else {}
    plan = ((res.get("design_plan") or {}).get("ref") or {}).get("version_id")
    for s in _steps(op):
        tool = s.get("tool")
        if s.get("status") == "failed":
            failed[key(s)] = s
        elif s.get("status") == "ok":
            if tool != "plan_design":
                failed.pop(key(s), None)
            saved_plan = tool == "plan_design" and plan is not None and (s.get("refs") or {}).get("design_version_id") == plan
            for k, f in list(failed.items()):
                code = (f.get("error") or {}).get("code") if isinstance(f.get("error"), dict) else None
                if ((f.get("tool") == tool == "declare_scope") or (f.get("tool") == "plan_design" and saved_plan)
                        or (f.get("tool") == "plan_design" and code == PATH_UNSUPPORTED and tool in _EDIT_TOOL.values())):
                    del failed[k]


def _failed_steps(op: AiOperation) -> list[dict]:
    """Main-agent calls that failed and that no later call retired (:func:`_settle`), in order."""
    failed: dict[str, dict] = {}
    _settle(failed, op)
    return sorted(failed.values(), key=lambda s: s.get("index") or 0)


def _states(op: AiOperation) -> list[dict]:
    res = op.result if isinstance(op.result, dict) else {}
    return [s for s in [res.get("result_state"), *(res.get("item_states") or {}).values()] if isinstance(s, dict)]


def _failing(op: AiOperation) -> bool:
    return op.status == "failed" or bool(_failed_steps(op)) or any(s.get("status") in _FAILING for s in _states(op))


def failure_point(db: Session, op: AiOperation) -> dict | None:
    """Where ``op`` failed, from its own records (the first that applies): a failed step of its run (chain order first),
    a failed main-agent call, its error, a failed check / recorded failure of its saved result (``subject``: that
    result). None: nothing failed. A call and an operation carry the ``objects`` the person's request named that they
    work on (:func:`_referenced`), what they are about in any request: an object the failed request created itself
    (a new part, its revision) is its own, and a new attempt creates its own."""
    return _failure(db, op)[0]


def _failure(db: Session, op: AiOperation) -> tuple[dict | None, dict | None]:
    """:func:`failure_point` and the full error it points at (the point keeps the code only): the failed run step's
    ``error``, the failed call's own ``error`` (its details as the turn stored them) or the operation's; None for a
    failed result, which records codes only."""
    from .assistant import CHAIN_ORDER

    base = {"operation_id": str(op.id), "operation_kind": op.kind}
    nodes = list(db.scalars(select(NodeRun).where(NodeRun.run_id == op.run_id, NodeRun.status == "failed"))) if op.run_id else []
    if nodes:
        node = min(nodes, key=lambda n: (CHAIN_ORDER.index(n.node_id) if n.node_id in CHAIN_ORDER else len(CHAIN_ORDER), n.node_id))
        err = node.error or {}
        return {**base, "type": "node", "node_id": node.node_id, "code": err.get("code"), "recovery": err.get("recovery")}, err
    if steps := _failed_steps(op):
        step = steps[-1]
        err = step.get("error") if isinstance(step.get("error"), dict) else None
        return {**base, "type": "step", "tool": step.get("tool"), "objects": _names(step.get("args"), _referenced(db, op)),
                "index": step.get("index"), "code": err.get("code") if err is not None else None}, err
    if op.status == "failed" and isinstance(op.error, dict):
        return {**base, "type": "operation", "objects": _names((op.request or {}).get("target"), _referenced(db, op)),
                "code": op.error.get("code"), "recovery": op.error.get("recovery")}, op.error
    state = next((s for s in _states(op) if s.get("status") in _FAILING), None)
    if state is not None:
        return {**base, "type": "result", "subject": state.get("subject"),
                "codes": [f.get("code") for f in state.get("failures") or [] if isinstance(f, dict)]}, None
    return None, None


#: Task 11-26-ai-assembly-p0 (design §5.3): a design failure — by its code, the main-agent call that failed or its
#: operation kind — whose recovery carries what it got wrong and its request's words to the next attempt.
_DESIGN_REFUSALS = ("design_authorization_missing",)
_DESIGN_TOOLS = ("plan_design", "create_assembly")


def _feedback(op: AiOperation, point: dict | None, err: dict | None) -> dict | None:
    """What a recovery of ``op``'s design failure carries (``request.recovery.feedback``): the failure's code, at most
    five items of what it got wrong (``design_validation.failure_items`` of the full error ``point`` names) and the root
    operation of the failed request (``source_operation_id``), whose words a follow-up keeps (``design_plans`` trigger
    (b), ``orchestrator.spawn_child``). None for any other failure. The failed records are immutable: the preview and the
    send read the same items."""
    from .design_validation import DESIGN_FEEDBACK_CODES, failure_items
    from .orchestrator import root_of

    if point is None:
        return None
    code = point.get("code") if point.get("type") != "result" else next(iter(point.get("codes") or []), None)
    if not (code in DESIGN_FEEDBACK_CODES or code in _DESIGN_REFUSALS or point.get("tool") in _DESIGN_TOOLS
            or op.kind == "assembly_create"):
        return None
    return {"code": code, "items": failure_items(err), "source_operation_id": str(root_of(op))}


def _repeats(point: dict | None, err: dict | None) -> bool:
    """The failure is not retryable (design §5.6): its error (or the details a turn stored as text) says ``retryable``
    false, or it is a design refusal, which the same inputs meet again."""
    from .design_validation import DESIGN_FEEDBACK_CODES, _decoded

    if (point or {}).get("code") in DESIGN_FEEDBACK_CODES or (point or {}).get("code") in _DESIGN_REFUSALS:
        return True
    details = (err or {}).get("details")
    details = _decoded(details) if isinstance(details, str) else details if isinstance(details, dict) else {}
    return (err or {}).get("retryable", details.get("retryable")) is False


def _ref_key(db: Session, ref: Any) -> str | None:
    """The checkpoint key of the object a request's target changes (None: it targets no versioned object)."""
    r = ref if isinstance(ref, dict) else {}
    oid, kind = _uuid(r.get("object_id")), r.get("kind")
    if oid is None:
        return None
    if kind == "part":
        return f"part_model:{oid}"
    if kind in ("part_revision", "cad_selection"):
        rev = db.get(ModelRevision, oid)
        return f"part_model:{rev.part_id}" if rev is not None else None
    if kind == "assembly_revision":
        arev = db.get(AssemblyRevision, oid)
        return f"assembly:{arev.assembly_id}" if arev is not None else None
    if kind == "drawing_document_version":
        version = db.get(DrawingDocumentVersion, oid)
        return f"drawing_document:{version.document_id}" if version is not None else None
    return f"workflow:{oid}" if kind == "workflow" else None


def _subject_key(db: Session, subject: Any) -> str | None:
    """The checkpoint key of the object a result state's subject is a version of (a part's model, an assembly)."""
    s = subject if isinstance(subject, dict) else {}
    return _ref_key(db, {"kind": _SUBJECT_REF.get(str(s.get("type"))), "object_id": s.get("id")})


def _object(db: Session, e: dict) -> dict:
    after = _uuid(e["after_version_id"])
    row = (db.get(ModelRevision, after) if e["object_type"] == "part_model" and after else
           db.get(AssemblyRevision, after) if e["object_type"] == "assembly" and after else
           ADAPTERS[e["object_type"]].owner(db, uuid.UUID(e["object_id"]), False))
    return {"key": f"{e['object_type']}:{e['object_id']}", "object_type": e["object_type"], "object_id": e["object_id"],
            "version_id": e["after_version_id"], "title": _title(db, row) if row is not None else ""}


def recovery_record(db: Session, op: AiOperation, kind: str, expected_plan: str | None = None, *, extend_budget: bool = False,
                    summary_only: bool = False, stages: Sequence[str] | None = None) -> dict:
    """RC09-A01/A03: recovering ``op`` with ``kind`` — where it failed (:func:`failure_point`) and the impact preview:
    the steps redone, the objects that change, the objects kept (everything else its request saved, at the version
    it saved) and the side effects, with ``plan_sha256`` (the identity of all of it). The preview endpoint shows it
    before anything runs and the recovery stores the same record (``request.recovery``), so what the recovery then
    changed is compared with it (``drift``). Sent back as ``expected_plan`` (the move contract), a recovery whose plan
    is no longer the one shown is refused with 409 ``recovery_plan_changed`` before it writes anything.

    ``continue`` redoes the failed run step and the steps after it in the same run (objects of those steps change);
    ``retry`` sends the request again from its snapshot and ``follow_up`` sends a new request in its saved context:
    both change their target (the request's target) and the result whose check or recorded failure is the failure
    point (its object), and add new objects. ``extend_budget`` (K4, a continue with the person's approval of more time)
    and ``summary_only`` (AC02, a read-only retry of a turn's summary: it changes no object) are part of the record, so
    their ``plan_sha256`` differs from a recovery without them.

    WP04: a continue redoes the step :func:`assistant.continue_target` picks (the same as the continue itself; an assembly
    gap no continue closes no longer hides a later retryable step) and the steps after it; ``stages`` (C16, the stage
    retry) is part of the record, and ``items`` (C17, :func:`continue_items`) says per object what the continue does:
    retry, skip, needs_spec or needs_decision. ``redo`` names ``assembly_step`` before the drawing / delivery step it
    starts.

    Task 11-26-ai-assembly-p0 (design §5.3): a retry or follow-up of a design failure carries ``feedback`` (:func:`_feedback`:
    its code, what it got wrong, its request's root), and the preview says so: a follow-up ``carries`` ``{problems: n,
    source: kept}``, a retry with items ``{problems: n}``; a retry with no items of a failure that is not retryable
    (:func:`_repeats`) has ``same_inputs`` (it may fail the same way). Both are inside the hashed record. The follow-up's
    next attempt binds the failed request's source on the server (``design_plans`` trigger (b),
    ``orchestrator._recovered_engineering_source``: its root itself when it has no child). A retry of a follow-up turn
    (its own root: it copies the request snapshot, not the binding that turn recorded) keeps what the follow-up
    continues as ``continues`` (``design_validation.recovery_continues``), also inside the hash. A summary-only retry
    redoes no design: none of these."""
    from .assistant import CHAIN_ORDER, RETRY_STAGES, continue_target

    msg = db.get(AiMessage, op.message_id)
    saved = [e for e in (entries_for(db, msg) if msg is not None else []) if e["object_type"] in ADAPTERS]
    point, error = _failure(db, op)
    named: dict[str | None, str] = {}  # an object to change → its title when the failed request did not save it
    items: list[dict] | None = None
    if kind == "continue":
        nodes = {n.node_id: n for n in db.scalars(select(NodeRun).where(NodeRun.run_id == op.run_id))} if op.run_id else {}
        step = continue_target(nodes, stages=stages, extend_budget=extend_budget)
        node = step.node_id if step is not None else (point or {}).get("node_id") if stages is None else None
        redo = [s for s in CHAIN_ORDER[CHAIN_ORDER.index(node):] if s in nodes] if node in CHAIN_ORDER else []
        types = {t for s in redo for t in _STEP_OBJECTS.get(s, ())}
        change_keys = {f"{e['object_type']}:{e['object_id']}" for e in saved if e["object_type"] in types}
        effects = ["ai_calls"] if any(s in redo for s in ("spec", "assembly")) else []  # C16: drawing / delivery ask no model
        items = continue_items(nodes, redo, _tree_steps(db, nodes))
        if any(s in redo for s in ("drawings", "delivery")) and any(i["kind"] == "revision" for i in items):
            first = next(i for i, s in enumerate(redo) if s in ("drawings", "delivery"))
            redo = [*redo[:first], "assembly_step", *redo[first:]]
    else:
        target = (op.request or {}).get("target") if kind == "retry" else (msg.target if msg is not None else None)
        subject = (point or {}).get("subject") or {}
        named = {_subject_key(db, subject): str(subject.get("label") or ""), _ref_key(db, target): " ".join(
            str(v) for v in ((target or {}).get("title"), (target or {}).get("version_label")) if v)}
        named.pop(None, None)
        redo, change_keys, effects = ["request"], set() if summary_only else {str(k) for k in named}, ["new_request", "ai_calls"]
    objects = [_object(db, e) for e in saved]
    change = [o for o in objects if o["key"] in change_keys]
    for key in sorted(change_keys - {o["key"] for o in change}):  # an object the failed request did not save
        object_type, object_id = key.split(":", 1)
        change.append({"key": key, "object_type": object_type, "object_id": object_id, "version_id": None, "title": named.get(key, "")})
    record = {"of_operation": str(op.id), "kind": kind, "failure_point": point,
              "preview": {"redo": redo, "change": change, "keep": [o for o in objects if o["key"] not in change_keys],
                          "side_effects": effects + (["new_versions"] if change else []),
                          **({"items": items} if items is not None else {})}}
    record.update({flag: True for flag, on in (("extend_budget", extend_budget), ("summary_only", summary_only)) if on})
    if stages is not None:
        record["stages"] = [s for s in RETRY_STAGES if s in stages]
    if kind in ("retry", "follow_up") and not summary_only:
        from .design_validation import recovery_continues

        if kind == "retry" and (continues := recovery_continues(op.request)):
            record["continues"] = continues  # a retried follow-up turn keeps the failed request it continues
        feedback = _feedback(op, point, error)
        n = len((feedback or {}).get("items") or [])
        if feedback is not None:
            record["feedback"] = feedback
            if kind == "follow_up" or n:
                record["preview"]["carries"] = {"problems": n, **({"source": "kept"} if kind == "follow_up" else {})}
        if kind == "retry" and not n and _repeats(point, error):
            record["preview"]["same_inputs"] = True
    plan = hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()
    if expected_plan is not None and plan != expected_plan:
        raise conflict("recovery_plan_changed", "what this recovery would do is no longer what was previewed; look at the preview again")
    return {**record, "plan_sha256": plan}


def recovery_of_send(db: Session, conv: AiConversation, recovery: dict) -> AiOperation:
    """The operation a send says it recovers (``of_operation``; the API admits only ``kind`` follow_up): one of this
    conversation's, else 404."""
    oid = _uuid(recovery.get("of_operation"))
    op = db.get(AiOperation, oid) if oid is not None else None
    if op is None or op.conversation_id != conv.id:
        raise not_found("operation")
    return op


def _drift(db: Session, preview: dict, entries: list[dict]) -> list[dict]:
    """Objects the recovery changed beyond its preview, named as the preview names its objects (:func:`_object`): a
    kept one at another version, or an existing object it did not announce (objects it created are expected)."""
    change = {o.get("key") for o in preview.get("change") or []}
    keep = {o.get("key"): o.get("version_id") for o in preview.get("keep") or []}
    out: dict[str, dict] = {}
    for e in entries:
        key = f"{e['object_type']}:{e['object_id']}"
        if key in change or e["object_type"] not in ADAPTERS:
            continue
        if (keep[key] != e["after_version_id"]) if key in keep else e["before_version_id"] is not None:
            out[key] = e
    return [_object(db, out[key]) for key in sorted(out)]


def _rechecked(db: Session, point: dict | None, members: list[AiOperation]) -> bool:
    """The failed item ran again and passed: the failed run step succeeded; the failed call was retired by the
    attempt's calls (:func:`_settle`, a call identified by its tool and the failure point's ``objects`` it names: a
    new request writes its own ids and words), or by the call a designed refusal names; a result of the same object
    (:func:`_subject_key`) was checked again and passed; or (a failed operation, which saved nothing) the same kind of
    work on the same ``objects`` succeeded in the attempt."""
    kind = (point or {}).get("type")
    objects = list((point or {}).get("objects") or [])
    if kind == "node":
        runs = [m.run_id for m in members if m.run_id]
        return bool(runs) and db.scalar(select(NodeRun.id).where(NodeRun.run_id.in_(runs), NodeRun.node_id == point["node_id"],
                                                                  NodeRun.status == "succeeded").limit(1)) is not None
    if kind == "step":
        def about(s: dict) -> str:
            return _call({"tool": s.get("tool"), "args": _names(s.get("args"), objects)})
        item = about({"tool": point.get("tool"), "args": objects})
        failed = {item: {"tool": point.get("tool"), "error": {"code": point.get("code")}}}
        for m in members:
            _settle(failed, m, about)
        return item not in failed
    if kind == "result":  # (the attempt has no failing state at all: recovery_states checks that first)
        key = _subject_key(db, point.get("subject"))
        return any(st.get("stage") == "checked" and st.get("state") == "done" for m in members for s in _states(m)
                   if key is None or _subject_key(db, s.get("subject")) == key for st in s.get("stages") or [] if isinstance(st, dict))
    if kind == "operation":
        return any(m.kind == point.get("operation_kind") and m.status == "succeeded"
                   and _names((m.request or {}).get("target"), objects) == sorted(objects) for m in members)
    return True


def _recovery(op: AiOperation) -> dict | None:
    """What ``op`` recovers: its stored ``request.recovery``, else (a retry) the operation it retries."""
    rec = (op.request or {}).get("recovery") if isinstance(op.request, dict) else None
    rec = rec if isinstance(rec, dict) else ({"of_operation": str(op.retry_of), "kind": "retry"} if op.retry_of else None)
    return rec if rec is not None and _uuid(rec.get("of_operation")) is not None else None


def recovery_states(db: Session, ops: list[AiOperation]) -> dict[uuid.UUID, dict]:
    """RC09-A03: the recovery state of each operation, derived from the records (stored nothing): ``attempt`` — this
    operation is a recovery (its ``request.recovery``, or a retry) with its ``stage`` ``sent`` → ``recovered`` and its
    ``outcome`` (running / not_recovered / recovered) and ``drift``; ``entry`` — this operation failed and its
    recovery is ``offered`` → ``sent`` → ``recovered`` (``operation_id``: the attempt). ``recovered`` only once the
    attempt's whole request ended successfully with no failure and the failed item re-checked as passed
    (:func:`_rechecked`); an attempt that ends otherwise keeps the link and is itself a failure to recover from. The
    attempts of the listed operations (in the conversation's active view) and every operation of each attempt's request
    (``run_progress.request_groups``, as its clock counts them; an attempt that is no request — a continued sub-agent
    operation — alone) are read here, so one operation's stage never depends on which others were listed. An operation
    whose latest completion still waits to wake its main agent (``run_progress.wake_states``) runs, and one whose wake
    failed to deliver failed. The person's unsent draft between offered and sent is the client's (it never reaches the
    server)."""
    from . import assistant as asst
    from . import run_progress

    if not ops:
        return {}
    listed, ids, convs = [o.id for o in ops], [str(o.id) for o in ops], sorted({o.conversation_id for o in ops}, key=str)
    tried: list[AiOperation] = []
    for cid in convs:
        view, _ = detail_view(db, db.get(AiConversation, cid), full=False)
        tried += db.scalars(select(AiOperation).join(AiMessage, AiMessage.id == AiOperation.message_id).where(
            AiOperation.conversation_id == cid, view,
            or_(AiOperation.retry_of.in_(listed), AiOperation.request["recovery"]["of_operation"].astext.in_(ids)))).all()
    records = {o.id: (o, rec) for o in [*ops, *tried] if (rec := _recovery(o)) is not None}
    request, groups = run_progress.request_groups(db, [o for o, _ in records.values()])
    tasks = {i: groups[i] if request[i] == i else [o] for i, (o, _) in records.items()}
    wake = run_progress.wake_states(db, [m for task in tasks.values() for m in task])
    attempts: dict[uuid.UUID, dict] = {}
    of: dict[uuid.UUID, list[AiOperation]] = {}
    for o, rec in sorted(records.values(), key=lambda r: (r[0].created_at, str(r[0].id))):
        of.setdefault(_uuid(rec["of_operation"]), []).append(o)
        task = tasks[o.id]
        if any(m.status in asst.ACTIVE or wake.get(m.id) in run_progress.WAKING for m in task):
            stage, outcome = "sent", "running"
        elif (o.status == "succeeded" and not any(m.status != "succeeded" or _failing(m) or wake.get(m.id) == "delivery_failed" for m in task)
              and _rechecked(db, rec.get("failure_point"), task)):
            stage, outcome = "recovered", "recovered"
        else:
            stage, outcome = "sent", "not_recovered"
        attempts[o.id] = {**rec, "stage": stage, "outcome": outcome, "drift": None}
    ended = {o.message_id: o.id for o in ops if o.id in attempts and attempts[o.id]["outcome"] != "running"
             and isinstance(attempts[o.id].get("preview"), dict)}
    if ended:  # what each ended attempt's request changed, as its checkpoint recorded it (none while the feature is off)
        for message_id, entries in db.execute(select(AiMessage.id, AiCheckpoint.entries).join(AiCheckpoint, and_(
                AiCheckpoint.conversation_id == AiMessage.conversation_id, AiCheckpoint.message_seq == AiMessage.seq))
                .where(AiMessage.id.in_(list(ended)))):
            attempt = attempts[ended[message_id]]
            attempt["drift"] = _drift(db, attempt["preview"], entries or [])
    out: dict[uuid.UUID, dict] = {}
    for o in ops:
        tried_o = of.get(o.id) or []
        done = next((a for a in tried_o if attempts[a.id]["stage"] == "recovered"), None)
        if tried_o:
            entry = {"stage": "recovered" if done else "sent", "operation_id": str((done or tried_o[-1]).id)}
        elif o.status in asst.TERMINAL and _failing(o):
            entry = {"stage": "offered", "operation_id": None}
        else:
            entry = None
        if entry is not None or o.id in attempts:
            out[o.id] = {"attempt": attempts.get(o.id), "entry": entry}
    return out


__all__ = ["ADAPTERS", "FLAG", "MAIN", "activate", "branch_messages", "detail_view", "entries_for",
           "failure_point", "in_view", "lineage", "preview_move", "record", "recovery_of_send", "recovery_record",
           "recovery_states", "refresh", "rerun", "rewind", "visible"]
