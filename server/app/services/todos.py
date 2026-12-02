"""Authorized, read-only inbox projection over the existing decision owners.

No source is capped before counting. Private operations only influence the owner's
location; another member sees the ordinary run without private identifiers.

AC12: a bounded read. Each source is read in bulk with what it is checked against, in a number of statements that does
not grow with the inbox; the rows read are held until the listing is built (the identity map is weak). :func:`inbox`
computes one listing per user and query at a time, reuses it for ``todos_cache_ttl_s`` while no write committed in this
process, and cancels any of its statements after ``todos_statement_timeout_s``.

Routing R4 (task ``11-18-routing-proposals``, design section 10; AC29): the source ``routing_proposal`` lists the open model
proposals to every administrator (``users.is_admin``, whatever their projects) and to no one else, while the flags
``routing`` and ``evaluation`` are both on and no project filter is given; one statement, no model named in the item.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, load_only

from ..config import get_settings
from ..db import end_request_session
from ..errors import AppError
from ..evaluation import compare as eval_compare
from ..models import (AiConversation, AiOperation, ApprovalRequest, Assembly, AssemblyRevision, Asset,
                      AssetDependency, AssetVersion, CollaborationRun, Drawing, EngineeringSpec,
                      EngineeringSpecVersion, ModelRevision, NodeRun, Part, Project, ProjectMember,
                      RoutingProposal, RunInputBinding, User, Workflow, WorkflowRun)
from ..security import ProjectAccess, project_access
from . import approval_requests, assets, engineering_spec, feature_flags, verification

log = logging.getLogger("partroute.todos")

SOURCES = ("engineering_approval", "agent_confirmation", "question", "spec_question", "turbo_assumption")
#: The sixth source (scoring E4): a ready comparison the requester has not finished marking. Listed, and counted, only
#: while the flag ``evaluation`` is on, so the inbox without it is the one of the five sources.
EVALUATION_SOURCE = "evaluation_mark"
#: The seventh source (routing R4): the open model proposals, to administrators only, with the flags ``routing`` and
#: ``evaluation`` on and no project filter; listed and counted only then, so no one else's inbox changes.
ROUTING_SOURCE = "routing_proposal"
LIVE_RUNS = ("queued", "running", "waiting")
OWNER_MODELS = {"model_revision": ModelRevision, "drawing": Drawing,
                "assembly_revision": AssemblyRevision, "engineering_spec_version": EngineeringSpecVersion}


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def _cursor(raw: str | None, scope: dict, now: datetime) -> tuple[datetime, tuple[str, str] | None]:
    if raw is None:
        return now, None
    try:
        if len(raw) > 4096:
            raise ValueError
        data = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True))
        if not isinstance(data, dict) or data.get("v") != 1 or data.get("scope") != scope:
            raise ValueError
        watermark = datetime.fromisoformat(data["watermark"])
        after = data["after"]
        if watermark.tzinfo is None or not isinstance(after, list) or len(after) != 2:
            raise ValueError
        created = datetime.fromisoformat(after[0])
        if created.tzinfo is None or created > watermark or not isinstance(after[1], str) or not after[1]:
            raise ValueError
        return watermark, (_iso(created), after[1])
    except (ValueError, KeyError, TypeError, binascii.Error, UnicodeError):
        raise AppError(422, "invalid_cursor", "reload the first page of this inbox") from None


def _item(source, source_id, acc, obj, version, title, reason, at, location, *, updated=None, target_hash=None, count=1):
    return {"key": f"{source}:{source_id}", "source": source, "source_id": source_id,
            "project": {"id": str(acc.project.id), "code": acc.project.code, "name": acc.project.name},
            "object": obj, "version": version, "title": str(title),
            "reason": {"code": reason, "summary": str(title), "count": count},
            "created_at": _iso(at), "updated_at": _iso(updated or at), "target_hash": target_hash,
            "location": location, "allowed_actions": ["open"]}


def _admin_item(source, source_id, obj, version, title, reason, at, location):
    """An item that belongs to no project (routing R4): ``project`` null, otherwise :func:`_item`'s shape."""
    return {"key": f"{source}:{source_id}", "source": source, "source_id": source_id, "project": None,
            "object": obj, "version": version, "title": str(title),
            "reason": {"code": reason, "summary": str(title), "count": 1},
            "created_at": _iso(at), "updated_at": _iso(at), "target_hash": None,
            "location": location, "allowed_actions": ["open"]}


def _object(kind, row, label):
    return {"type": kind, "id": str(row.id), "label": label}


def _version(kind, row, label=None):
    return {"type": kind, "id": str(row.id), "label": label}


def _retained(run, workflow, part, collabs) -> bool:
    if run.task_id is not None or run.id in collabs or run.status not in LIVE_RUNS or run.cancel_requested:
        return False
    if any(n.get("type") == "business_task" for n in (run.graph_snapshot or {}).get("nodes") or []):
        return False
    if workflow is not None and (workflow.kind != "tool" or workflow.archived_at is not None):
        return False
    return run.part_id is None or (part is not None and part.archived_at is None)


def _load(db, found, keep, keys):
    """Read the decision owners named by ``keys`` ((kind, id)) not read yet, with their parents: one statement per kind.
    ``found`` maps every key read to (row, parent), or None when it does not exist."""
    wanted: dict[str, set[uuid.UUID]] = {}
    for kind, ident in keys:
        ident = _uuid(ident)
        if kind in OWNER_MODELS and ident and (kind, ident) not in found:
            wanted.setdefault(kind, set()).add(ident)
    for kind, ids in wanted.items():
        rows = verification.with_parents(db, OWNER_MODELS[kind], ids, keep)
        found.update({(kind, ident): rows.get(ident) for ident in ids})


def _owner(found, kind, ident, project_id):
    """A true decision owner which is still available in this project (``found``: what :func:`_load` read)."""
    hit = found.get((kind, _uuid(ident)))
    if hit is None:
        return None
    row, parent = hit
    if kind == "engineering_spec_version":
        usable = engineering_spec.effective_status(row)[0] in ("ready", "needs_answers")
    elif kind == "assembly_revision":
        usable = row.status == "ready"
    else:
        usable = row.status == "ready" if kind == "model_revision" else row.kind == "generated"
    if not usable or parent.project_id != project_id or parent.archived_at is not None:
        return None
    return hit


def _approval_items(db, user, accesses, runs, roots, keep):
    items = []
    pending = db.execute(select(ApprovalRequest, AssetVersion, Asset)
                         .outerjoin(AssetVersion, AssetVersion.id == ApprovalRequest.asset_version_id)
                         .outerjoin(Asset, Asset.id == AssetVersion.asset_id)
                         .where(ApprovalRequest.project_id.in_(accesses), ApprovalRequest.kind == "engineering",
                                ApprovalRequest.status == "pending", ApprovalRequest.task_id.is_(None))).all()
    keep += pending  # can_decide reads the version, its subject and part again
    identities = [approval_requests.subject_identity(v) if v else None for _, v, _ in pending]
    subjects = {}
    for kind in {i[0] for i in identities if i}:
        rows = verification.with_parents(db, assets.KIND_MODEL[approval_requests.SUBJECT_ASSET[kind]],
                                         [i[1] for i in identities if i and i[0] == kind], keep)
        subjects.update({(kind, ident): hit for ident, hit in rows.items()})
    versions = []
    for (req, v, asset), identity in zip(pending, identities):
        acc = accesses[req.project_id]
        if req.run_id and req.run_id not in runs:
            continue
        if identity is None or asset is None or asset.archived_at is not None or asset.project_id != req.project_id:
            continue
        kind = identity[0]
        row, part = subjects.get(identity) or (None, None)
        if part is None or part.archived_at is not None or part.project_id != req.project_id:
            continue
        # Inputs stay relevant even if this particular member is not the reviewer.
        versions.append((v, asset, req.project_id))
        if not approval_requests.can_decide(db, user, req, acc.role, acc.project):
            continue
        items.append(_item("engineering_approval", str(req.id), acc, _object("part", part, part.name),
                           _version(kind, row, f"v{v.version_no}"), req.title or "Engineering review", "engineering_review",
                           req.created_at, {"href": f"/approval-requests/{req.id}", "request_id": str(req.id)},
                           target_hash=req.target_hash))
    _asset_roots(db, versions, roots)
    return items


def _operations(db, user, accesses):
    return db.execute(select(AiOperation, AiConversation).join(AiConversation, AiConversation.id == AiOperation.conversation_id)
                      .where(AiOperation.project_id.in_(accesses), AiOperation.user_id == user.id,
                             AiConversation.user_id == user.id, AiConversation.archived_at.is_(None),
                             AiConversation.task_id.is_(None), AiOperation.task_id.is_(None),
                             AiOperation.status == "waiting_input").order_by(AiOperation.created_at.desc(), AiOperation.id)).all()


def _confirmations(db, accesses, operations):
    from .orchestrator_tools import TOOLS, TOOL_FEATURES

    items = []
    for op, conv in operations:
        q = op.question or {}
        if op.project_id != conv.project_id or q.get("kind") != "confirm" or op.run_id is not None:
            continue
        index = q.get("step")
        if type(index) is not int:
            continue
        step = next((s for s in (op.result or {}).get("steps") or [] if isinstance(s, dict) and s.get("index") == index), None)
        if not step or step.get("status") != "waiting_confirm" or step.get("tool") != q.get("tool"):
            continue
        name = step.get("tool")
        tool = TOOLS.get(name)
        acc = accesses[op.project_id]
        if tool is None or not acc.can(tool.action) or (name in TOOL_FEATURES and not feature_flags.enabled(TOOL_FEATURES[name])):
            continue
        items.append(_item("agent_confirmation", f"operation:{op.id}:step:{index}", acc,
                           _object("conversation", conv, conv.title), _version("ai_operation", op),
                           q.get("title") or "Confirm Agent action", "tool_confirmation", op.created_at,
                           {"href": f"/assistant/{conv.id}?operation={op.id}&step={index}",
                            "conversation_id": str(conv.id), "operation_id": str(op.id), "step": index}, updated=op.updated_at))
    return items


def _questions(db, accesses, runs, operations):
    own = {}
    for op, conv in operations:
        q = op.question or {}
        if op.project_id == conv.project_id and op.run_id in runs and q.get("kind") == "clarification" and q.get("node_id"):
            own.setdefault((op.run_id, q["node_id"]), (op, conv))
    items = []
    for node in db.scalars(select(NodeRun).where(NodeRun.run_id.in_(runs), NodeRun.status == "waiting_human")):
        run = runs[node.run_id]
        acc = accesses[run.project_id]
        if not acc.can("design") or run.paused:
            continue
        out = node.outputs or {}
        questions = (out.get("clarification") or {}).get("questions") or []
        if node.node_type in ("model_3d", "drawing_reconstruct") and questions:
            reason, title, count = "clarification", str(questions[0]), len(questions)
        elif node.node_type == "drawing_intake" and out.get("manual_entry"):
            reason, title, count = "manual_entry", "Complete drawing intake", 1
        else:
            continue
        loc = {"href": f"/runs/{run.id}?node={quote(node.node_id, safe='')}", "run_id": str(run.id),
               "node_run_id": str(node.id), "node_id": node.node_id}
        if reason == "clarification" and (run.id, node.node_id) in own:
            op, conv = own[(run.id, node.node_id)]
            loc.update(href=f"/assistant/{conv.id}?operation={op.id}", conversation_id=str(conv.id), operation_id=str(op.id))
        items.append(_item("question", f"node:{node.id}", acc, _object("run", run, run.title),
                           _version("workflow_run", run), title, reason, run.created_at, loc,
                           updated=node.updated_at, count=count))
    # No-run clarification JSON alone is not actionable: assistant.answer requires
    # a run. Legacy choice cards have no operation and are handled in the conversation.
    return items


def _spec_items(db, accesses, roots, keep):
    rows = db.execute(select(EngineeringSpecVersion, EngineeringSpec).join(EngineeringSpec, EngineeringSpec.id == EngineeringSpecVersion.spec_id)
                      .where(EngineeringSpec.project_id.in_(accesses), EngineeringSpec.archived_at.is_(None))
                      .distinct(EngineeringSpecVersion.spec_id)
                      .order_by(EngineeringSpecVersion.spec_id, EngineeringSpecVersion.version_no.desc())).all()
    keep += rows
    items = []
    for v, s in rows:
        if engineering_spec.effective_status(v)[0] not in ("ready", "needs_answers"):
            continue
        roots[("engineering_spec_version", v.id)] = v.project_id
        acc = accesses[v.project_id]
        if not acc.can("workflow"):
            continue
        questions = [q for q in (v.content or {}).get("questions") or [] if isinstance(q, dict) and q.get("id") and not q.get("answer")]
        if not questions:
            continue
        items.append(_item("spec_question", str(v.id), acc, _object("engineering_spec", s, s.title),
                           _version("engineering_spec_version", v, f"v{v.version_no}"), s.title, "spec_questions", v.created_at,
                           {"href": f"/specs/{s.id}?version={v.id}", "spec_version_id": str(v.id),
                            "question_ids": [str(q["id"]) for q in questions]}, updated=v.updated_at,
                           target_hash=verification.spec_sha(v), count=len(questions)))
    return items


def _asset_roots(db, versions, roots):
    """Exact inputs ((version, asset, project id)) and every version they were derived from: one statement per level."""
    seen = set()
    while versions:
        expand: dict[uuid.UUID, list[uuid.UUID]] = {}
        for v, asset, pid in versions:
            if (v.id, pid) in seen:
                continue
            seen.add((v.id, pid))
            if asset is None or asset.project_id != pid or asset.archived_at is not None:
                continue
            for kind, field in (("model_revision", "model_revision_id"), ("drawing", "drawing_id"), ("assembly_revision", "assembly_revision_id")):
                ident = getattr(v, field)
                if ident:
                    roots[(kind, ident)] = pid
            expand.setdefault(v.id, []).append(pid)
        versions = [(dv, da, pid) for source, dv, da in db.execute(
            select(AssetDependency.from_version_id, AssetVersion, Asset).join(AssetVersion, AssetVersion.id == AssetDependency.to_version_id)
            .join(Asset, Asset.id == AssetVersion.asset_id).where(AssetDependency.from_version_id.in_(expand))) for pid in expand[source]] if expand else []


def _reference_roots(value, pid, roots):
    """Only known exact typed inputs; strings in request text are never interpreted."""
    fields = {"revision_id": "model_revision", "model_revision_id": "model_revision", "drawing_id": "drawing",
              "spec_version_id": "engineering_spec_version", "assembly_revision_id": "assembly_revision"}
    if isinstance(value, dict):
        for key, item in value.items():
            kind = fields.get(key)
            ident = _uuid(item) if kind else None
            if ident:
                roots[(kind, ident)] = pid
            if isinstance(item, (dict, list)):
                _reference_roots(item, pid, roots)
    elif isinstance(value, list):
        for item in value:
            _reference_roots(item, pid, roots)


def _current_roots(db, accesses, runs, roots, keep):
    for row, part in db.execute(select(ModelRevision, Part).join(Part, Part.id == ModelRevision.part_id)
                                .where(Part.project_id.in_(accesses), Part.archived_at.is_(None), ModelRevision.status == "ready")
                                .distinct(ModelRevision.part_id).order_by(ModelRevision.part_id, ModelRevision.rev_no.desc())):
        keep.append((row, part))
        roots[("model_revision", row.id)] = part.project_id
    for row, asm in db.execute(select(AssemblyRevision, Assembly).join(Assembly, Assembly.id == AssemblyRevision.assembly_id)
                               .where(Assembly.project_id.in_(accesses), Assembly.archived_at.is_(None), AssemblyRevision.status == "ready")
                               .distinct(AssemblyRevision.assembly_id).order_by(AssemblyRevision.assembly_id, AssemblyRevision.rev_no.desc())):
        keep.append((row, asm))
        roots[("assembly_revision", row.id)] = asm.project_id
    heads = select(AssetVersion.asset_id, func.max(AssetVersion.version_no).label("n")).group_by(AssetVersion.asset_id).subquery()
    for drawing_id, pid in db.execute(select(AssetVersion.drawing_id, Asset.project_id).join(Asset, Asset.id == AssetVersion.asset_id)
                                      .join(heads, (heads.c.asset_id == Asset.id) & (heads.c.n == AssetVersion.version_no))
                                      .where(Asset.project_id.in_(accesses), Asset.type == "drawing", Asset.archived_at.is_(None),
                                             AssetVersion.availability == "ready")):
        if drawing_id:
            roots[("drawing", drawing_id)] = pid
    _asset_roots(db, [(v, asset, runs[run_id].project_id) for run_id, v, asset in db.execute(
        select(RunInputBinding.run_id, AssetVersion, Asset).join(AssetVersion, AssetVersion.id == RunInputBinding.asset_version_id)
        .join(Asset, Asset.id == AssetVersion.asset_id).where(RunInputBinding.run_id.in_(runs)))], roots)
    for run in runs.values():
        for node in (run.graph_snapshot or {}).get("nodes") or []:
            _reference_roots(node.get("params") or {}, run.project_id, roots)
    for run_id, inputs in db.execute(select(NodeRun.run_id, NodeRun.inputs).where(NodeRun.run_id.in_(runs))):
        _reference_roots(inputs, runs[run_id].project_id, roots)


def _assumptions(db, accesses, roots, keep):
    items = {}
    locations = {}
    sources = {}
    drawings = []
    pending = []
    found = {}
    design = [(key, pid) for key, pid in roots.items() if accesses[pid].can("design")]
    _load(db, found, keep, [key for key, _ in design])
    _load(db, found, keep, [("model_revision", found[key][0].model_revision_id) for key, _ in design if key[0] == "drawing" and found.get(key)])
    for (kind, ident), pid in design:
        actual = _owner(found, kind, ident, pid)
        if actual is None:
            continue
        row = actual[0]
        if kind == "drawing":
            drawings.append((pid, row))
            # Its source revision's open decisions are decided, and listed, on that revision.
            source = _owner(found, "model_revision", row.model_revision_id, pid)
            if source is not None:
                sources.setdefault(pid, []).append(source[0])
        else:
            sources.setdefault(pid, []).append(row)
    with verification.preload(db, [row for rows in sources.values() for row in rows] + [d for _, d in drawings]):
        for pid, d in drawings:
            pending.extend((pid, a) for a in verification.drawing_unconfirmed(db, d))
        for pid, rows in sources.items():
            pending.extend((pid, a) for a in verification.upstream_assumption_items(db, rows) if a["state"] == "unconfirmed")
        _load(db, found, keep, [((a.get("owner") or {}).get("type"), (a.get("owner") or {}).get("id")) for _, a in pending])
    for pid, assumption in pending:
        acc = accesses[pid]
        owner = assumption.get("owner") or {}
        owner_kind, oid, aid = owner.get("type"), owner.get("id"), assumption.get("id")
        sid = f"{owner_kind}:{oid}:{aid}"
        if sid in items:
            continue
        actual = _owner(found, owner_kind, oid, pid)
        if actual is None or not aid:
            continue
        row, parent = actual
        owner_key = owner_kind, row.id
        if owner_key not in locations:
            if owner_kind == "engineering_spec_version":
                obj = _object("engineering_spec", parent, parent.title)
                path, target_hash, label = f"/specs/{parent.id}?version={row.id}", verification.spec_sha(row), f"v{row.version_no}"
            elif owner_kind == "assembly_revision":
                obj = _object("assembly", parent, parent.name)
                path, target_hash, label = f"/assemblies/{parent.id}/structure?rev={row.id}", row.content_sha256, f"A{row.rev_no}"
            elif owner_kind == "drawing":
                obj = _object("part", parent, parent.name)
                path, target_hash, label = f"/parts/{parent.id}/drawings?drawing={row.id}", row.manifest_sha256, None
            else:
                obj = _object("part", parent, parent.name)
                path, target_hash, label = f"/parts/{parent.id}/model?rev={row.id}", row.step_sha, f"R{row.rev_no}"
            locations[owner_key] = obj, path, target_hash, label
        obj, path, target_hash, label = locations[owner_key]
        items[sid] = _item("turbo_assumption", sid, acc, obj, _version(owner_kind, row, label),
                           assumption.get("subject") or assumption.get("field") or "Confirm assumption", "assumption_unconfirmed",
                           row.created_at, {"href": f"{path}&assumption={quote(str(aid), safe='')}", "assumption_id": str(aid)},
                           updated=getattr(row, "updated_at", None), target_hash=target_hash)
    return list(items.values())


def _evaluation_items(db, user, accesses):
    """The requester's ready, unexpired comparisons with two or more results, one of them without the user's mark: one
    item per request (root operation), counting its waiting subjects. ``compare.awaiting_marks`` reads them in bulk (only
    the user's own subjects of the inbox's projects), then one statement reads their root operations and conversations,
    held to the rules of the user's own operations (the user's conversation, neither archived nor of a task). The item
    names the request only: never a model, a result, which one served, or a digest."""
    waiting = eval_compare.awaiting_marks(db, user, viewable=[pid for pid, acc in accesses.items() if acc.can("view")])
    if not waiting:
        return []
    items = []
    for op, conv in db.execute(select(AiOperation, AiConversation).join(AiConversation, AiConversation.id == AiOperation.conversation_id)
                               .where(AiOperation.id.in_(list(waiting)), AiOperation.user_id == user.id,
                                      AiConversation.user_id == user.id, AiConversation.archived_at.is_(None),
                                      AiConversation.task_id.is_(None), AiOperation.task_id.is_(None))):
        acc = accesses.get(op.project_id)
        if acc is None or conv.project_id != op.project_id:
            continue
        items.append(_item(EVALUATION_SOURCE, f"operation:{op.id}", acc, _object("conversation", conv, conv.title),
                           _version("ai_operation", op), "Compare results", "compare_results", op.created_at,
                           {"href": f"/assistant/{conv.id}?operation={op.id}&compare=1",
                            "conversation_id": str(conv.id), "operation_id": str(op.id)},
                           updated=op.updated_at, count=len(waiting[op.id])))
    return items


def _routing_items(db):
    """The open model proposals (routing R4, design section 10), one statement: one item per proposal naming its kind and
    type, never a model (the proposal page does, to administrators). The caller decides who gets them."""
    items = []
    for pid, kind, type_, created in db.execute(
            select(RoutingProposal.id, RoutingProposal.kind, RoutingProposal.type, RoutingProposal.created_at)
            .where(RoutingProposal.status == "open")):
        items.append(_admin_item(ROUTING_SOURCE, str(pid), {"type": "routing_kind", "id": kind, "label": kind},
                                 {"type": "routing_proposal", "id": str(pid), "label": None}, "Model proposal", type_,
                                 created, {"href": f"/settings?section=evaluation&view=proposals&proposal={pid}",
                                           "proposal_id": str(pid)}))
    return items


def listing(db: Session, user: User, *, project_id: uuid.UUID | None = None, limit=50, cursor=None):
    now = datetime.now(UTC)
    if project_id is not None:
        project_access(db, user, project_id)
    scope = {"user_id": str(user.id), "project_id": str(project_id) if project_id else None}
    watermark, after = _cursor(cursor, scope, now)
    stmt = select(Project, ProjectMember).join(ProjectMember, ProjectMember.project_id == Project.id).where(
        ProjectMember.user_id == user.id, Project.status == "active", Project.archived_at.is_(None),
        Project.lifecycle.in_(("active", "on_hold")))
    if project_id is not None:
        stmt = stmt.where(Project.id == project_id)
    accesses = {p.id: ProjectAccess(p, user, m.role, tuple(m.capabilities or ())) for p, m in db.execute(stmt)}
    collabs = set(db.scalars(select(CollaborationRun.run_id).join(WorkflowRun, WorkflowRun.id == CollaborationRun.run_id)
                             .where(WorkflowRun.project_id.in_(accesses))))
    runs = {r.id: r for r, wf, part in db.execute(
        select(WorkflowRun, Workflow, Part).outerjoin(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .outerjoin(Part, Part.id == WorkflowRun.part_id).options(load_only(Workflow.kind, Workflow.archived_at))
        .where(WorkflowRun.project_id.in_(accesses), WorkflowRun.status.in_(LIVE_RUNS))) if _retained(r, wf, part, collabs)}
    keep: list[Any] = []  # every row read stays alive until the listing is built: later reads of it need no statement
    roots = {}
    operations = _operations(db, user, accesses)
    items = _approval_items(db, user, accesses, runs, roots, keep)
    items += _confirmations(db, accesses, operations)
    items += _questions(db, accesses, runs, operations)
    items += _spec_items(db, accesses, roots, keep)
    _current_roots(db, accesses, runs, roots, keep)
    items += _assumptions(db, accesses, roots, keep)
    sources = SOURCES
    if feature_flags.enabled("evaluation"):
        sources += (EVALUATION_SOURCE,)
        items += _evaluation_items(db, user, accesses)
    if user.is_admin and project_id is None and feature_flags.enabled("routing") and feature_flags.enabled("evaluation"):
        sources += (ROUTING_SOURCE,)
        items += _routing_items(db)
    items = list({i["key"]: i for i in items}.values())
    counts = {source: sum(i["source"] == source for i in items) for source in sources}
    eligible = [i for i in items if i["created_at"] <= _iso(watermark) and
                (after is None or i["created_at"] < after[0] or (i["created_at"] == after[0] and i["key"] > after[1]))]
    eligible.sort(key=lambda i: i["key"])
    eligible.sort(key=lambda i: i["created_at"], reverse=True)
    page = eligible[:limit]
    next_cursor = None
    if len(eligible) > limit:
        payload = {"v": 1, "scope": scope, "watermark": _iso(watermark), "after": [page[-1]["created_at"], page[-1]["key"]]}
        next_cursor = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    return {"items": page, "total": len(items), "counts": counts, "next_cursor": next_cursor, "as_of": _iso(now)}


# --- one computation per (user, query) at a time, reused while nothing was written (AC12) ------------------------------

_WROTE = "todos.wrote"
_lock = threading.Lock()
_generation = 0  # bumped by every commit of a session that wrote in this process
_STATEMENTS: ContextVar[list[int] | None] = ContextVar("todos_statements", default=None)  # counted while a listing runs


@event.listens_for(Session, "after_flush")
def _flushed(session, _context):
    if not session.info.get("control"):  # a control session (lease renewal, cancel flag) never changes the inbox
        session.info[_WROTE] = True


@event.listens_for(Session, "do_orm_execute")
def _executed(state):
    if (state.is_insert or state.is_update or state.is_delete) and not state.session.info.get("control"):
        state.session.info[_WROTE] = True


@event.listens_for(Session, "after_commit")
def _committed(session):
    global _generation
    if not session.in_nested_transaction() and session.info.get(_WROTE):
        with _lock:
            _generation += 1


@event.listens_for(Session, "after_transaction_end")
def _ended(session, transaction):
    if transaction.parent is None:  # committed, rolled back or closed; a savepoint's rollback keeps earlier writes
        session.info.pop(_WROTE, None)


@event.listens_for(Engine, "before_cursor_execute")
def _statement(*_):
    if (seen := _STATEMENTS.get()) is not None:
        seen[0] += 1


class _Flight:
    """One computation of a listing: requests that arrive while it runs wait for it; its result is reused while fresh (a
    failed one leaves ``_flights`` at once)."""

    def __init__(self, generation: int):
        self.generation = generation
        self.done = threading.Event()
        self.result: dict | None = None
        self.error: BaseException | None = None
        self.at = 0.0

    def fresh(self, ttl: float, now: float) -> bool:
        return self.generation == _generation and (not self.done.is_set() or now - self.at < ttl)


_flights: dict[tuple, _Flight] = {}


def inbox(db: Session, user: User, *, project_id: uuid.UUID | None = None, limit=50, cursor=None) -> tuple[dict, bool]:
    """(:func:`listing`, reused) for the API. Identical requests of one user (same project, limit, cursor) share one
    computation: while it runs the others wait for it without holding a connection; its result is then reused for
    ``todos_cache_ttl_s`` seconds unless a write committed in this process meanwhile. A failure is never reused: the
    requests waiting for it get it too."""
    key = (user.id, project_id, limit, cursor)
    ttl = get_settings().todos_cache_ttl_s
    with _lock:
        now = time.monotonic()
        for stale in [k for k, f in _flights.items() if not f.fresh(ttl, now)]:
            del _flights[stale]
        flight = _flights.get(key)
        lead = flight is None
        if lead:
            flight = _flights[key] = _Flight(_generation)
    if not lead:
        if not flight.done.is_set():
            end_request_session(db)
        flight.done.wait()
        if flight.error is not None:
            raise flight.error
        return flight.result, True
    try:
        flight.result, flight.at = _timed(db, user, project_id=project_id, limit=limit, cursor=cursor), time.monotonic()
    except BaseException as exc:
        with _lock:
            flight.error = exc
            if _flights.get(key) is flight:
                del _flights[key]
        raise
    finally:
        flight.done.set()
    return flight.result, False


def _timed(db: Session, user: User, **query) -> dict:
    """:func:`listing` with each statement cancelled after ``todos_statement_timeout_s`` (a database error: 503
    ``database_busy``), logged with its statement count and time (never its SQL)."""
    db.execute(text(f"SET LOCAL statement_timeout = {max(1, round(get_settings().todos_statement_timeout_s * 1000))}"))
    seen, start = [0], time.monotonic()
    token = _STATEMENTS.set(seen)
    try:
        return listing(db, user, **query)
    finally:
        _STATEMENTS.reset(token)
        log.info("todos listing for user %s: %d statements in %.0f ms", user.id, seen[0], (time.monotonic() - start) * 1000)
