"""The main agent's tools (AI native, .trellis/tasks/archive/2026-10/10-15-ai-native-orchestrator/design.md §2.2, §2.4).

:data:`TOOLS` is the one table of what each tool of ``tool_registry.ORCHESTRATOR_TOOL_SPECS`` does: its implementation, the
project action it needs (the operation's own ``OP_ACTION`` for a tool that stands for an operation kind), the autonomies
in which it asks the person first, the child operation kind it creates and how its step is undone (:data:`UNDO`).

Every call (:func:`run_tool`) runs in its own session, as the turn's user: the tool's project action is checked with
``project_access`` first (a refusal is ``ok=false`` / ``code=forbidden``, never an exception) and every other business rule
is the one the same action has elsewhere (task, part and draft services; sub-agents are ordinary AI operations started
through ``assistant.execute``). Results are evidence-style (``ok``, ``message``, ``data``, ``error {code, message}``);
``data.refs`` / ``data.title`` are what the turn's step records.
"""

from __future__ import annotations

import logging
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..ai import evidence
from ..appearance import roles
from ..ai.harness.base import ToolSpec
from ..ai.providers.base import clip
from ..ai.tool_registry import ORCHESTRATOR_TOOL_SPECS, check_args
from ..db import session_scope
from ..errors import AppError, conflict
from ..models import (AiOperation, AppearanceRevision, Asset, Drawing, File, Intake, ModelRevision, Part, ProcessPlan, Quote, Task,
                      User, Workflow)
from ..security import project_access
from . import feature_flags as features
from . import assistant as asst
from . import scope as scope_svc
from .assistant_queries import QUERIES as LOOKUPS, guidance_enabled
from .assistant_tools import RESULT_CHARS_MAX
from .assistant_tool_inputs import ChildInput, ResolvedDesignPlan, design_part_id, source_text

log = logging.getLogger("partroute.orchestrator")

_CJK_START, _CJK_END = "㐀", "鿿"
_QUOTE_QUANTITY = re.compile(r"(?:批量|数量|件数|qty|quantity|quantities|batch(?:\s+size)?)\s*[:：=]?\s*\d+|"
                             r"\d+\s*(?:件|个|辆|pcs\b|pieces\b|units\b)", re.IGNORECASE)


@dataclass(frozen=True)
class ToolContext:
    """Who runs a tool call and where: the turn, its step, the turn's user, project and conversation."""

    turn_id: uuid.UUID
    step: int
    user_id: uuid.UUID
    project_id: uuid.UUID
    conversation_id: uuid.UUID
    limit_chars: int = RESULT_CHARS_MAX


def _done(tool: str, message: str, *, refs: dict[str, Any], title: str, simulated: bool = False, **data: Any) -> evidence.EvidenceResult:
    return evidence.EvidenceResult(ok=True, tool=tool, message=message, simulated=simulated,
                                   data={"refs": {k: str(v) for k, v in refs.items() if v}, "title": title, **data})


def _zh(text: str) -> bool:
    return any(_CJK_START <= ch <= _CJK_END for ch in text or "")


def _turn(db: Session, ctx: ToolContext) -> AiOperation:
    op = db.get(AiOperation, ctx.turn_id)
    assert op is not None
    return op


def _ref(db: Session, user: User, ctx: ToolContext, kind: str, object_id: Any, **selection: Any) -> dict:
    from .assistant_refs import AiRefInput, normalize_ref

    return normalize_ref(db, user, ctx.project_id, AiRefInput(kind=kind, object_id=object_id, **selection))  # type: ignore[arg-type]


# --- look-ups -------------------------------------------------------------------------------------------------


def _lookup(name: str) -> Callable[[Session, User, ToolContext, dict], evidence.EvidenceResult]:
    """The shared query implementation inside the turn's authorized project."""
    return lambda db, user, ctx, args: LOOKUPS[name](db, ctx.project_id, args, ctx.limit_chars)


def _get_operation_status(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import child_brief, root_of

    op = db.get(AiOperation, uuid.UUID(str(args["operation_id"])))
    if op is None or op.conversation_id != ctx.conversation_id or op.project_id != ctx.project_id or op.user_id != user.id:
        return evidence.fail("get_operation_status", "not_found", "no such operation in this conversation")
    if args.get("event_id"):
        from ..models import OutboxEvent
        from . import completion_context, operation_events

        event = db.get(OutboxEvent, uuid.UUID(str(args["event_id"])))
        turn = _turn(db, ctx)
        if (event is None or event.kind != operation_events.KIND or event.ai_operation_id != op.id
                or event.project_id != ctx.project_id or turn.user_id != user.id
                or turn.conversation_id != ctx.conversation_id
                or event.payload.get("root_operation_id") != str(root_of(turn))):
            return evidence.fail("get_operation_status", "not_found", "no such completion in this request")
        if (event.payload.get("event_id") != str(event.id) or event.payload.get("operation_id") != str(op.id)
                or event.payload.get("generation") != event.ai_generation
                or event.payload.get("event_seq") != event.ai_event_seq or event.payload.get("phase") != event.ai_phase):
            raise AppError(422, "completion_context_invalid", "The frozen event identity does not match its stored locator")
        data = completion_context.fragment(event.payload, args.get("event_path") or "", args.get("offset", 0),
                                           min(args.get("chars", 1000), max(1, ctx.limit_chars // 8)))
        return evidence.EvidenceResult(ok=True, tool="get_operation_status", message="Exact immutable completion JSON fragment",
                                       data=data)
    brief = child_brief(op)
    return evidence.EvidenceResult(ok=True, tool="get_operation_status", message=f"{op.kind} {op.status}",
                                   data={"operation": brief, "note": "status only; the sub-agent's context is not shown"})


# --- scope (task 11-05-intent-scope-delivery) ---------------------------------------------------------------------


def _declare_scope(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    """scope/1 of the request, validated and stored before its first write (:func:`app.services.scope.declare`); a
    stop (capability_unsupported, reuse_binding_failed) is an ``ok=false`` result naming what is missing."""
    scope, stop = scope_svc.declare(db, user, _turn(db, ctx), args)
    title = f"{scope['fidelity']} · {scope['structure']}"
    if stop is not None:
        return evidence.EvidenceResult(ok=False, tool="declare_scope", message=stop[1] + "; end the turn and tell the person",
                                       data={"refs": {}, "title": title, "scope": scope}, error={"code": stop[0], "message": stop[1]})
    from . import assemblies
    drawn = {item: v["state"] for item, v in scope["deliverables"].items()}
    # CAP-03: the bound revisions' own axes and planes, for the interfaces a design declares on them
    reused = assemblies.reused_revisions(db, scope)
    return _done("declare_scope", f"scope saved and shown to the person; deliverables {drawn or 'none'}; keep to it: never "
                 "produce an excluded deliverable, keep requested names, reuse bound revisions exactly",
                 refs={}, title=title, scope=scope, **({"reused_revisions": reused} if reused else {}))


def _scope_excludes(db: Session, ctx: ToolContext, tool: str, item: str, part_id: uuid.UUID) -> evidence.EvidenceResult | None:
    """The refusal of a tool whose deliverable the request's scope excludes (IS-R04: never produced), once the scope
    is bound to the part the tool works on (K15, :func:`app.services.scope.bind_part`; committed at once, so the request's
    root is not locked across the tool's own locks)."""
    from . import deliverables

    scope = scope_svc.bind_part(db, _turn(db, ctx), part_id)
    db.commit()
    if scope is None or not deliverables.excluded(scope.get("deliverables"), item):
        return None
    d = scope["deliverables"][item] or {}
    earlier = ", in their earlier request on this part" if d.get("origin") else ""
    said = f" ({d['quote']!r}{earlier})" if d.get("quote") else ""
    return evidence.fail(tool, "deliverable_excluded", f"the person excluded {item}{said}; do not produce it. Only the person's "
                         "words in this request change that: if they ask for it, declare_scope again naming those words "
                         f"(named to deliverables.{item}, state included)")


# --- parts ---------------------------------------------------------------------------------


def _request_steps(db: Session, ctx: ToolContext, root: uuid.UUID) -> list[dict]:
    """The main-agent calls of the request ``root`` started: the step logs of its root and of every operation of it."""
    from .orchestrator import _steps

    return [s for op in db.scalars(select(AiOperation).where(AiOperation.conversation_id == ctx.conversation_id, or_(
        AiOperation.id == root, AiOperation.request["root_op_id"].astext == str(root)))) for s in _steps(op)]


def _selected_design(db: Session, user: User, ctx: ToolContext, *, assembly: bool) -> ResolvedDesignPlan | None:
    from . import design_plans
    from .orchestrator import root_of

    turn = _turn(db, ctx)
    ref = design_plans.selected_ref(db, user, turn, tool_kind="modeling")
    if ref is None:
        root = db.get(AiOperation, root_of(turn))
        request = root.request or {}
        if not any(request.get(key) for key in ("target", "references", "materials")):
            if any(step.get("tool") == "plan_design" and step.get("status") != "undone"
                   for step in _request_steps(db, ctx, root.id)):
                raise conflict("design_not_authorized", "concept planning has not produced an adopted design; resolve the planning failure before generating CAD")
        return None
    resolved = design_plans.resolve_authorized_design(db, user, ref, conversation_id=ctx.conversation_id,
                                                       root_operation_id=root_of(turn), tool_kind="modeling")
    root = next(d for d in resolved.content.definitions if d.key == resolved.content.root)
    if (root.kind == "assembly") != assembly:
        raise conflict("design_kind_mismatch", "use create_assembly for an assembly plan or create_part/create_model for a part plan")
    return resolved


def _create_part(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from . import design_spec, parts as part_svc
    from .lifecycle import lock_project
    from .orchestrator import root_of, _steps, task_stopped

    # This synchronous write has no child operation. Give it the same per-human-request protection, including a
    # crash after the domain commit but before the tool step's result was recorded.
    lock_project(db, ctx.project_id, share=False)
    turn = asst._lock_op(db, ctx.turn_id)
    asst.require_open(asst.lock_conversation(db, ctx.conversation_id))
    if turn.status != "running" or task_stopped(db, turn):
        raise conflict("turn_stopped", "the main agent's turn was stopped; no part is created")
    design = _selected_design(db, user, ctx, assembly=False)
    data = {k: args[k] for k in ("name", "number", "material", "description") if args.get(k)}
    if design is not None:
        index, root = next((i, d) for i, d in enumerate(design.content.definitions) if d.key == design.content.root)
        if len(root.material or "") > 40 or len(root.number or "") > 80:
            raise conflict("design_part_metadata_invalid", "the adopted part material or number exceeds its supported length")
        number_path = ["definitions", index, "number"]
        number_bound = any(c.field_path == number_path and c.value == root.number for c in design.content.hard_constraints) or any(
            override.get("field_path") == number_path and override.get("value") == root.number
            and override.get("semantic_anchor") == {"definition_key": root.key}
            for override in design_spec.honoured_overrides(design.content.model_dump(mode="json"), design.source_snapshot))
        # A model-proposed label stays in the immutable plan; business numbers use the existing locked allocator
        # unless this exact root field is bound to a validated human constraint or persisted typed choice.
        data = {"name": root.name or design.content.title, "material": root.material or "unknown",
                "number": root.number if number_bound else "", "description": root.notes}
    if requested := scope_svc.requested_part_name(scope_svc.of(db, turn)):
        data["name"] = requested  # IS-R05: the name the person requested is saved literally
    def identity(value: dict) -> str:
        return json.dumps([" ".join(str(value.get(k) or "").split()).casefold() for k in ("name", "number")], ensure_ascii=False)
    root_id = root_of(turn)
    key = identity(args)
    part_id = design_part_id(root_id, design.ref) if design is not None else uuid.uuid5(root_id, f"create_part:{key}")
    # Existing turns written before deterministic part identities retain their successful/undone receipts.
    for prior in db.scalars(select(AiOperation).where(AiOperation.conversation_id == ctx.conversation_id,
                            AiOperation.request["root_op_id"].astext == str(root_id), AiOperation.kind == "ask")):
        for step in _steps(prior):
            same = ((step.get("refs") or {}).get("part_id") == str(part_id) if design is not None
                    else identity(step.get("args") or {}) == key)
            if step.get("tool") == "create_part" and same:
                recorded = asst._uuid((step.get("refs") or {}).get("part_id"))
                if recorded:
                    if step.get("status") == "undone":
                        raise conflict("work_undone", "the person undid this part; do not recreate it in the same request")
                    part_id = recorded
    part = db.get(Part, part_id)
    reused = part is not None
    if reused:
        _ref(db, user, ctx, "part", part_id)  # Repeat permission/lifecycle checks before exposing the saved object.
    else:
        if turn.execution_policy == "turbo" and design is None and not data.get("material"):
            from ..policy import Assumption

            data["material"] = "AL6061-T651"
            assumption = Assumption(id=f"material-{part_id}", subject=f"part.{part_id}.material", field="material",
                                    adopted=data["material"], basis="No material was supplied; use the shop table's "
                                    "6061 aluminium baseline for a machinable prototype, not a production material decision.",
                                    trigger="missing", affected=[str(part_id)], author="ai_turbo").model_dump(mode="json")
            turn.result = {**(turn.result or {}), "assumptions": [*((turn.result or {}).get("assumptions") or []), assumption]}
        part = part_svc.create_part(db, user, ctx.project_id,
                                   {"id": part_id, **data})
    label = f"{part.number} · {part.name}"
    return _done("create_part", f"part {label} {'already exists for this request' if reused else 'created'}",
                 refs={"part_id": part.id}, title=label, number=part.number, material=part.material, reused=reused,
                 assumptions=(turn.result or {}).get("assumptions") or [])


# --- sub-agents ---------------------------------------------------------------------------------------------------


def _child_result(tool: str, child: AiOperation, what: str, target: dict) -> evidence.EvidenceResult:
    """A started sub-agent (running, the turn is woken when it finishes) or its synchronous failure; the step is titled
    with the object it works on."""
    refs = {"operation_id": str(child.id), **({"part_id": str(child.part_id)} if child.part_id else {})}
    title = " ".join(str(v) for v in (target.get("title"), target.get("version_label")) if v)
    from .orchestrator import child_brief
    brief = child_brief(child)
    if child.status in ("failed", "cancelled"):
        err = child.error or {}
        format_refusal = child.status == "failed" and child.run_id is None and err.get("code") == "drawing_format_mismatch"
        redrawn = child.kind == "drawing_generate" and err.get("code") in REDRAW_CODES  # CAP-07: only the drawing failed
        recovery = ("the file is present and no CAD run started; inspect its format capabilities and choose a compatible tool "
                    "for the same original source and request; do not retry this incompatible tool" if format_refusal else
                    "nothing was planned; modify_model each listed part revision with its change, then modify_assembly again with "
                    "the saved revisions in part_revision_ids" if err.get("code") == "part_change_required" else
                    "the model revision stays saved and unchanged (same id and geometry hash), only its drawing failed: report "
                    "the saved model as partial delivery with each failed drawing item (page, view, expected value, nearest "
                    "value found) and the drawing's Retry; never create or modify a model to supply the drawing" if redrawn else
                    "report its saved partial results and recovery to the person; do not restart it or create a replacement automatically")
        error: dict[str, Any] = {"code": err.get("code") or child.status, "message": err.get("message") or child.status}
        if format_refusal:
            entry = (err.get("details") or {}).get("entry") or {}
            error["details"] = {"entry": {k: entry[k] for k in ("action", "actual_format", "formats", "compatible_tools") if k in entry}}
        return evidence.EvidenceResult(ok=False, tool=tool, message=f"the existing {what} sub-agent {child.status}: "
                                       f"{err.get('message') or err.get('code') or child.status}; {recovery}",
                                       data={"refs": refs, "title": title, "status": child.status, "outcome": brief["outcome"], "operation": brief},
                                       error=error)
    if child.status in asst.TERMINAL:
        return _done(tool, f"the {what} sub-agent already finished ({brief['outcome']}); use this recorded result, "
                     "do not repeat the completed work; only continue remaining dependent steps requested by the person",
                     refs=refs, title=title, status=child.status, outcome=brief["outcome"], operation=brief)
    return _done(tool, f"the {what} sub-agent started (operation {child.id}, {child.status}); end the turn, you are woken with its result",
                 refs=refs, title=title, status=child.status)


def _create_model(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target = _ref(db, user, ctx, "part", args["part_id"])
    design = _selected_design(db, user, ctx, assembly=False)
    manufacturing_id = args.get("manufacturing_base_revision_id")
    if manufacturing_id is not None:
        if design is not None:
            raise conflict("manufacturing_base_invalid", "An adopted new-part design cannot also use manufacturing stock.")
        from .modeling_manufacturing_base import revision as manufacturing_revision
        request = _turn(db, ctx).request or {}
        manufacturing_revision(db, user, ctx.project_id, manufacturing_id, list(request.get("references") or []))
    child = spawn_child(db, user, ctx, kind="model_create", text=args["description"], target=target, task_id=None,
                        domain_input=(ChildInput(design_ref=design.ref if design is not None else None,
                                                 manufacturing_base_revision_id=str(manufacturing_id) if manufacturing_id is not None else None)
                                      if design is not None or manufacturing_id is not None else None))
    scope_svc.bind_part(db, _turn(db, ctx), uuid.UUID(str(args["part_id"])))  # K15: the request works on this part
    return _child_result("create_model", child, "modeling", target)


def _modify_model(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import root_of, spawn_child

    target = _ref(db, user, ctx, "part_revision", args["revision_id"])
    request = _turn(db, ctx).request or {}
    selections = [r for r in [request.get("target"), *(request.get("references") or [])]
                  if isinstance(r, dict) and r.get("kind") == "cad_selection"]
    if selections:
        if any(str(r.get("object_id")) != str(args["revision_id"]) for r in selections):
            raise conflict("selection_revision_mismatch", "the selected CAD feature belongs to a different exact revision")
        # Revalidate the original semantic pick, retaining its build/mesh identity.
        from .assistant_refs import AiRefInput, normalize_ref
        target = normalize_ref(db, user, ctx.project_id, AiRefInput.model_validate(selections[0]))
    # RC-03: the exact revision of this part the person referenced is the one changed, never silently another (the
    # latest) one. Asked once per request and revision: the same revision_id again is the agent's stated choice (a
    # revision referenced for comparison only, one this request made), kept in the timeline with the refusal.
    chosen = db.get(ModelRevision, uuid.UUID(str(args["revision_id"])))  # exists: _ref read it
    ids = [asst._uuid(r.get("object_id")) for r in [request.get("target"), *(request.get("references") or [])]
           if isinstance(r, dict) and r.get("kind") == "part_revision"]
    named = [rev for rev in (db.get(ModelRevision, i) for i in ids if i is not None) if rev is not None and rev.part_id == chosen.part_id]
    if named and all(rev.id != chosen.id for rev in named):
        if not any(s.get("tool") == "modify_model" and (s.get("error") or {}).get("code") == "revision_not_selected"
                   and asst._uuid((s.get("args") or {}).get("revision_id")) == chosen.id
                   for s in _request_steps(db, ctx, root_of(_turn(db, ctx)))):
            raise conflict("revision_not_selected", "the person referenced " + ", ".join(f"R{rev.rev_no}" for rev in named)
                           + f" of this part, not R{chosen.rev_no}: change exactly the referenced revision, or call again "
                           "with this revision_id when the request is to change it (asked once per request)",
                           referenced_revision_ids=[str(rev.id) for rev in named], revision_id=str(chosen.id))
    child = spawn_child(db, user, ctx, kind="model_modify", text=args["change"], target=target, task_id=None)
    scope_svc.bind_part(db, _turn(db, ctx), chosen.part_id)  # K15: the request works on this part
    return _child_result("modify_model", child, "modeling", target)


#: Failures of a drawing operation whose model revision passed and stays as saved: only the drawing failed (CAP-07).
REDRAW_CODES = ("drawing_check_failed", "drawing_failed")


def _redraw(db: Session, user: User, ctx: ToolContext, failed: AiOperation) -> AiOperation:
    """The one drawing-only retry of a drawing whose model passed (CAP-07, A07-07): the failed drawing operation's own
    frozen request again — the same exact model revision in revision mode, so no model is built, changed or re-versioned
    — linked to it by ``retry_of``: its success retires that failure (the request moves from partial to complete) and
    ``spawn_child`` returns it for the same work from then on. At most once: a drawing already retried (by this step, an
    earlier one or the person) is returned as it is. Only for a request whose second run can differ: one with drawing
    requirements, whose AI configuration planner runs again. The default drawing is deterministic (the same package and
    check of the same STEP), so it is never retried automatically."""
    import copy

    from ..models import AiMessage
    from .orchestrator import task_stopped

    crid = uuid.uuid5(ctx.turn_id, f"step:{ctx.step}:redraw")
    conv = asst.lock_conversation(db, ctx.conversation_id)
    asst.require_open(conv)
    found = db.scalar(select(AiOperation).where(AiOperation.conversation_id == conv.id, AiOperation.client_request_id == crid))
    if found is not None or db.scalar(select(AiOperation.id).where(AiOperation.retry_of == failed.id).limit(1)) is not None:
        db.commit()
        return found or failed
    turn = _turn(db, ctx)
    if turn.status != "running" or task_stopped(db, turn):
        raise conflict("turn_stopped", "the main agent's turn was stopped; no drawing is started")
    request = {**copy.deepcopy(failed.request), "client_request_id": str(crid), "parent_op_id": str(turn.id),
               "spawned_by": {"operation_id": str(turn.id), "step": ctx.step}}
    msg = db.get(AiMessage, turn.message_id)
    assert msg is not None
    child = asst._create_operation(db, user, conv, msg, kind=failed.kind, request=request, task_id=failed.task_id,
                                   client_request_id=crid, retry_of=failed.id)
    from . import outcomes

    outcomes.event(db, "retry", source=("ai_operations", failed.id), generation=failed.generation,
                   ref={"generation": failed.generation, "new_operation_id": str(child.id), "by": "main_agent"},
                   dedupe_key=f"retry:{failed.id}:{child.id}")  # scoring E1
    db.commit()
    asst.execute(db, user, child.id)
    db.refresh(child)
    db.refresh(turn)
    if turn.status == "cancelled" and child.status in asst.ACTIVE:
        child = asst.cancel(db, user, child.id)  # the turn was stopped while the retry started: stop it too
    return child


def _generate_drawing(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    """Decision 9: only an exact, ready solid revision of this project whose check did not fail is drawn (revision mode,
    no model call), so a failed model step can never be continued into a drawing. A drawing of this request that failed
    while its model passed is retried once, drawing only, when a second run can differ (:func:`_redraw`); otherwise its
    failure is returned with the drawing's Retry."""
    from .orchestrator import spawn_child
    from .revisions import check_status, surface_refusal

    rev = db.get(ModelRevision, uuid.UUID(str(args["revision_id"])))
    target = _ref(db, user, ctx, "part_revision", args["revision_id"])  # 404 outside the project / archived part
    assert rev is not None
    if (refused := _scope_excludes(db, ctx, "generate_drawing", "drawings", rev.part_id)) is not None:
        return refused
    if rev.status != "ready":
        raise conflict("revision_not_ready", f"R{rev.rev_no} is {rev.status}; only a ready model revision is drawn", revision_id=str(rev.id))
    if (reason := surface_refusal(rev, "drawing")) is not None:  # A07-10: say so, the model stays
        return evidence.fail("generate_drawing", "surface_not_supported", f"{reason}. R{rev.rev_no} stays saved unchanged; no "
                             "drawing is made: tell the person", revision_id=str(rev.id))
    if check_status(rev) == "failed":
        raise conflict("model_check_failed", f"the requirement check of R{rev.rev_no} failed; fix the model before drawing it",
                       revision_id=str(rev.id))
    text = f"生成 {target.get('title')} R{rev.rev_no} 的二维工程图" if _zh(_turn(db, ctx).request.get("text") or "") else \
        f"2D drawing of {target.get('title')} R{rev.rev_no}"
    child = spawn_child(db, user, ctx, kind="drawing_generate", text=text, target=target, task_id=None,
                        domain_input=ChildInput(requirements=args.get("requirements") or ""))
    if (child.status == "failed" and (child.error or {}).get("code") in REDRAW_CODES and child.retry_of is None
            and ((child.request or {}).get("tool_input") or {}).get("requirements")):  # only a planned config can differ
        child = _redraw(db, user, ctx, child)
    out = _child_result("generate_drawing", child, "drawing", target)
    out.data["refs"]["revision_id"] = str(rev.id)
    return out


def _manufacturing_turn(db: Session, user: User, ctx: ToolContext, part_id: uuid.UUID) -> AiOperation:
    """Serialize the short save and its replay receipt; a stopped/archived turn never creates downstream work."""
    from .lifecycle import lock_project
    from .revisions import lock_part
    from .orchestrator import task_stopped

    lock_project(db, ctx.project_id, share=False)
    _ref(db, user, ctx, "part", part_id)
    lock_part(db, part_id)
    turn = asst._lock_op(db, ctx.turn_id)
    asst.require_open(asst.lock_conversation(db, ctx.conversation_id))
    if turn.status != "running" or task_stopped(db, turn):
        raise conflict("turn_stopped", "the main agent's turn was stopped; no manufacturing output is created")
    return turn


def _manufacturing_receipt(db: Session, turn: AiOperation, key: str) -> dict | None:
    """A saved result belongs to the whole human request, including later completion wakes."""
    from .orchestrator import root_of

    root = root_of(turn)
    for prior in db.scalars(select(AiOperation).where(AiOperation.conversation_id == turn.conversation_id,
                            AiOperation.kind == "ask")).all():
        if root_of(prior) == root and (receipt := ((prior.result or {}).get("manufacturing_receipts") or {}).get(key)):
            return receipt
    return None


def _save_manufacturing_receipt(turn: AiOperation, key: str, result: evidence.EvidenceResult) -> evidence.EvidenceResult:
    turn.result = {**(turn.result or {}), "manufacturing_receipts": {
        **((turn.result or {}).get("manufacturing_receipts") or {}), key: result.to_dict()}}
    return result


def _create_process_plan(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from ..domain import PlanParams
    from . import assets, manufacturing
    from .revisions import check_status

    target = _ref(db, user, ctx, "part_revision", args["revision_id"])
    rev = db.get(ModelRevision, uuid.UUID(str(args["revision_id"])))
    assert rev is not None
    if (refused := _scope_excludes(db, ctx, "create_process_plan", "process", rev.part_id)) is not None:
        return refused
    turn = _manufacturing_turn(db, user, ctx, rev.part_id)
    key = f"plan:{rev.id}"
    params = PlanParams.model_validate({"allowance_mm": args["allowance_mm"]} if args.get("allowance_mm") is not None else {}).model_dump(mode="json")
    if receipt := _manufacturing_receipt(db, turn, key):
        if receipt["data"]["params"] != params:
            raise conflict("manufacturing_parameters_conflict", "this request already saved a process plan with different "
                           "parameters; report its saved result instead of silently replacing it", saved=receipt["data"])
        return evidence.EvidenceResult(**receipt)
    if rev.status != "ready" or check_status(rev) == "failed":
        raise conflict("model_check_failed", "only an exact ready model revision whose checks did not fail can be planned")
    part = db.get(Part, rev.part_id)
    assert part is not None
    row = manufacturing.create_plan(db, part=part, user=user, model_revision_id=rev.id,
                                    params=params)
    version = assets.ensure_version(db, "process_plan", row.id)
    assert version is not None
    title = f"{target['title']} R{rev.rev_no} · process plan"
    out = _done("create_process_plan", "machining process plan saved from the exact model revision", title=title,
                refs={"part_id": part.id, "revision_id": rev.id, "process_plan_id": row.id,
                      "asset_id": version.asset_id, "asset_version_id": version.id},
                process_plan_id=str(row.id), params=row.params, priceable=bool(row.plan.get("priceable")),
                gaps=row.plan.get("gaps") or [], estimated=bool(row.plan.get("estimated")),
                operations=row.plan.get("operations") or [], source_path=f"/assets/{version.asset_id}?version={version.id}")
    return _save_manufacturing_receipt(turn, key, out)


def _create_quote(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from ..domain import QuoteParams
    from . import assets, manufacturing

    row = db.get(ProcessPlan, uuid.UUID(str(args["process_plan_id"])))
    if row is None:
        from ..errors import not_found
        raise not_found("process plan")
    target = _ref(db, user, ctx, "part", row.part_id)
    if (refused := _scope_excludes(db, ctx, "create_quote", "quote", row.part_id)) is not None:
        return refused
    turn = _manufacturing_turn(db, user, ctx, row.part_id)
    key = f"quote:{row.id}"
    params = {k: args[k] for k in ("quantities", "margin_pct", "tax_pct", "validity_days") if k in args}
    params.setdefault("quantities", [1])
    if receipt := _manufacturing_receipt(db, turn, key):
        requested = QuoteParams.model_validate({**params, "quote_date": receipt["data"]["params"]["quote_date"]}).model_dump(mode="json")
        if receipt["data"]["params"] != requested:
            raise conflict("manufacturing_parameters_conflict", "this request already saved a quote with different "
                           "parameters; report its saved result instead of silently replacing it", saved=receipt["data"])
        return evidence.EvidenceResult(**receipt)
    if turn.execution_policy == "turbo" and not _QUOTE_QUANTITY.search((turn.request or {}).get("text") or ""):
        from ..policy import Assumption

        assumption = Assumption(id=f"quote-quantity-{row.id}", subject=f"process_plan.{row.id}.quantities", field="quantities",
                                adopted=params["quantities"], unit="pcs", basis="No quote batch size was stated in the human "
                                "request; use the agent's selected estimate tiers with the shop's per-order setup allocation.",
                                trigger="missing", affected=[str(row.id)],
                                author="ai_turbo").model_dump(mode="json")
        turn.result = {**(turn.result or {}), "assumptions": [*((turn.result or {}).get("assumptions") or []), assumption]}
    quote = manufacturing.create_quote(db, plan_row=row, user=user, params=params)
    version = assets.ensure_version(db, "quote", quote.id)
    assert version is not None
    out = _done("create_quote", "estimated quote saved using the shop's synthetic demo rate tables", title=f"{target['title']} · quote",
                refs={"part_id": row.part_id, "process_plan_id": row.id, "quote_id": quote.id,
                      "asset_id": version.asset_id, "asset_version_id": version.id},
                quote_id=str(quote.id), params=quote.params, estimated=True, currency=quote.currency,
                tiers=[{k: tier.get(k) for k in ("qty", "unit_inc_tax_fen", "order_inc_tax_fen", "lead_days")}
                       for tier in quote.result.get("tiers") or []],
                source_path=f"/assets/{version.asset_id}?version={version.id}")
    return _save_manufacturing_receipt(turn, key, out)


def _selected_ref(db: Session, user: User, ctx: ToolContext, kind: str, object_id: str, scope: str) -> dict:
    request = _turn(db, ctx).request or {}
    selected = [r for r in [request.get("target"), *(request.get("references") or [])]
                if isinstance(r, dict) and r.get("kind") == kind and r.get(scope)]
    if selected:
        if len(selected) != 1 or str(selected[0].get("object_id")) != str(object_id):
            raise conflict("selection_revision_mismatch", "the original selection belongs to a different or ambiguous exact version")
        return _ref(db, user, ctx, kind, object_id, **{scope: selected[0][scope]})
    return _ref(db, user, ctx, kind, object_id)


def _source_refs(db: Session, user: User, ctx: ToolContext, args: dict) -> tuple[dict | None, tuple[dict, ...]]:
    files = tuple(_ref(db, user, ctx, "file_version", fid) for fid in args.get("file_version_ids") or [])
    sid = args.get("spec_version_id") or args.get("base_spec_version_id")
    return (_ref(db, user, ctx, "engineering_spec_version", sid) if sid else None), files


def _plan_design(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    """The Agent's own design (or its patch of the revised one) is validated and adopted directly; without either, the
    separate planner is the fallback. A patch without revise_version_id corrects the design this turn submitted and the
    server rejected (``design_plans.patched_rejected``); the corrected design then takes the complete-design path. In a
    request with typed design answers and no such design, it revises the answered version (R17-12)."""
    from . import design_answers, design_plans
    from .orchestrator import root_of
    turn = _turn(db, ctx)
    revise = uuid.UUID(str(args["revise_version_id"])) if args.get("revise_version_id") else None
    # Task 11-26-ai-assembly-p0 (design §4.4): the earlier request this message answers; its words join the source.
    seq = int(args["source_message_seq"]) if args.get("source_message_seq") is not None else None
    patch = args.get("patch")
    design = args.get("design")
    if patch is not None and revise is None and design is None:
        root = db.get(AiOperation, root_of(turn))
        answered = design_answers.answered_version((root.request or {}) if root is not None else None)
        if (answered is not None and not design_plans._state(root).get("current_ref")
                and design_plans.rejected_design(turn.id) is None):
            revise = answered
        else:
            design, patch = design_plans.patched_rejected(turn.id, patch), None
    if isinstance(design, dict) and isinstance(design.get("definitions"), list):
        # Names and exact reuse are checked before anything is saved (create_assembly checks the adopted plan again).
        found = scope_svc.design_problems(scope_svc.of(db, turn), [d for d in design["definitions"] if isinstance(d, dict)],
                                          str(design.get("root") or ""),
                                          [i for i in design.get("instances") or [] if isinstance(i, dict)])
        if found:
            if patch is None:
                design_plans.remember_rejected(turn.id, design)
            raise conflict("scope_mismatch", "the design breaks the request's scope; fix and resubmit (a patch of only the "
                           "corrections, without revise_version_id, applies to this design): " + "; ".join(found),
                           problems=found)
    if design is not None or patch is not None:
        plan, question = design_plans.author(db, user, turn, design, wait_for_user=bool(args.get("wait_for_user")),
                                             revise_version_id=revise, patch=patch, source_message_seq=seq)
    else:
        plan, question = design_plans.plan(db, user, turn, revise_version_id=revise, source_message_seq=seq)
    next_action = ('create_assembly' if plan['root_kind'] == 'assembly' else
                   "create_part, then create_model; preserve the request's drawing scope")
    message = ('Design choices are ready' if question else
               f'This request already adopted this design; nothing new was saved; continue with {next_action}'
               if plan.get('existing') else f'Design plan saved; continue with {next_action}')
    return _done('plan_design', message, refs={'design_version_id': plan['ref']['version_id']}, title=plan['title'],
                 design_plan=plan, design_question=question)


def _get_design(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from . import design_plans
    version_id = uuid.UUID(str(args["version_id"])) if args.get("version_id") else None
    page = design_plans.read(db, user, _turn(db, ctx), version_id=version_id, page=int(args.get("page") or 1))
    return evidence.EvidenceResult(ok=True, tool="get_design", data={"refs": {"design_version_id": page["design_ref"]["version_id"]}, **page},
                                   message=f"design page {page['page']} of {page['pages']}; join content_json of every page in order "
                                           "for the complete plan_design design")


def _assembly_base(db: Session, ctx: ToolContext, revision_id: Any) -> str | None:
    """AC12: the exact base an assembly continue names — a revision of this project (404). Whether it is still its
    assembly's latest is the build's check (before any modeling, again locked at the save), so a replay or a completion
    wake of this request returns its existing child first (``spawn_child``)."""
    if revision_id is None:
        return None
    from . import assemblies as asm_svc

    return str(asm_svc.exact_base(db, ctx.project_id, revision_id).id)


def _create_assembly(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target, files = _source_refs(db, user, ctx, args)
    design = _selected_design(db, user, ctx, assembly=True)
    design_ref = design.ref if design is not None else None
    scope = scope_svc.of(db, _turn(db, ctx))
    if design is not None:
        found = scope_svc.design_problems(scope, [d.model_dump(mode="json") for d in design.content.definitions], design.content.root,
                                          [i.model_dump(mode="json") for i in design.content.instances])
        if found:
            raise conflict("scope_mismatch", "the adopted design breaks the request's scope; revise it with plan_design: "
                           + "; ".join(found), problems=found)
    elif any(b.get("binding") == "exact" for b in (scope or {}).get("reuse") or []):
        raise conflict("reuse_needs_design", "exact reused revisions are bound through a design: plan_design with a "
                       "source.existing definition for each, then create_assembly")
    if design_ref is not None and (target or files):
        raise conflict('design_scope_mismatch', 'a new design cannot replace or mix with a referenced source specification')
    # An adopted plan carries its own design authority and is compiled directly; synthesis is for extracted specs.
    synthesize = design_ref is None and bool(args.get("design_from_requirements"))
    base = _assembly_base(db, ctx, args.get("base_assembly_revision_id"))
    child = spawn_child(db, user, ctx, kind="assembly_create", text=args["description"], target=target,
                        task_id=None, domain_input=ChildInput(references=files, design_ref=design_ref,
                            reuse_earlier_builds=args.get("reuse_earlier_builds", True),
                            source_operation_id=str(args["source_operation_id"]) if args.get("source_operation_id") else None,
                            source_message_seq=int(args["source_message_seq"]) if args.get("source_message_seq") is not None else None,
                            design_from_requirements=synthesize, base_assembly_revision_id=base))
    return _child_result("create_assembly", child, "assembly", target or {})


def _modify_assembly(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target = _selected_ref(db, user, ctx, "assembly_revision", args["revision_id"], "instance")
    if len((target.get("instance") or {}).get("path") or []) > 1:
        raise conflict("nested_assembly_edit_unsupported", "select the nested assembly definition explicitly before editing it; the root instance path cannot be flattened")
    # Supplied part revisions are exact inputs of the plan (and of its work identity: a plan again with the part's new
    # revision after part_change_required is new work).
    parts = tuple(_ref(db, user, ctx, "part_revision", rid) for rid in args.get("part_revision_ids") or [])
    child = spawn_child(db, user, ctx, kind="assembly_modify", text=args["change"], target=target, task_id=None,
                        domain_input=ChildInput(references=parts) if parts else None)
    return _child_result("modify_assembly", child, "assembly change", target)


def _create_workflow(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target = _ref(db, user, ctx, "part", args["part_id"])
    child = spawn_child(db, user, ctx, kind="workflow_create", text=args["description"], target=target, task_id=None)
    return _child_result("create_workflow", child, "workflow plan", target)


def _edit_workflow(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    selection = {"version": args["expected_version"]}
    if args.get("focus_node_id"):
        selection["node"] = {"node_id": args["focus_node_id"]}
    target = _ref(db, user, ctx, "workflow", args["workflow_id"], **selection)
    child = spawn_child(db, user, ctx, kind="workflow_edit", text=args["change"], target=target, task_id=None)
    return _child_result("edit_workflow", child, "workflow change", target)


def _destination(db: Session, user: User, ctx: ToolContext, source: dict, part_id: str) -> dict:
    part = _ref(db, user, ctx, "part", part_id)
    if source.get("part_id") and str(source["part_id"]) != str(part_id):
        raise conflict("source_part_mismatch", "the exact source belongs to another part; select a compatible destination")
    return part


def _read_drawing(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target = _ref(db, user, ctx, "file_version", args["file_version_id"])
    part = _destination(db, user, ctx, target, args["part_id"])
    child = spawn_child(db, user, ctx, kind="drawing_intake", text=args.get("hints") or "", target=target,
                        task_id=None, domain_input=ChildInput(references=(part,)))
    return _child_result("read_drawing", child, "drawing intake", target)


def _reconstruct_drawing(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child
    from .assistant_refs import AiRefInput, normalize_ref

    req = _turn(db, ctx).request or {}
    target = next((r for r in [req.get("target"), *(req.get("references") or [])]
                   if isinstance(r, dict) and r.get("key") == args["source_ref_key"]), None)
    if target is None:
        raise conflict("source_reference_required", "choose an exact drawing reference already frozen on this request")
    if target["kind"] == "drawing_document_version":
        raise conflict("reconstruct_source_unsupported", "standalone drawing versions do not yet have a verified reconstruction export adapter")
    target = normalize_ref(db, user, ctx.project_id, AiRefInput.model_validate(target))
    part = _destination(db, user, ctx, target, args["part_id"])
    child = spawn_child(db, user, ctx, kind="drawing_reconstruct", text=args.get("notes") or "", target=target,
                        task_id=None, domain_input=ChildInput(sheet=args.get("sheet") or "", notes=args.get("notes") or "", references=(part,)))
    return _child_result("reconstruct_drawing", child, "drawing reconstruction", target)


def _extract_spec(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child
    from . import design_plans

    target, files = _source_refs(db, user, ctx, args)
    design_ref = design_plans.selected_ref(db, user, _turn(db, ctx), tool_kind='spec_extract')
    if design_ref is not None and (target or files):
        raise conflict('design_scope_mismatch', 'a new design cannot overwrite an existing source specification')
    req = _turn(db, ctx).request or {}
    if not (source_text(req).strip() or files or target or req.get("materials")):
        raise conflict("spec_sources_required", "provide text, exact files or an existing specification version")
    child = spawn_child(db, user, ctx, kind="spec_extract", text=args.get("text") or "", target=target,
                        task_id=None, domain_input=ChildInput(title=args.get("title") or "", references=files, design_ref=design_ref,
                            source_operation_id=str(args["source_operation_id"]) if args.get("source_operation_id") else None))
    return _child_result("extract_spec", child, "spec extraction", target or {})


def _create_drawing_document(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    child = spawn_child(db, user, ctx, kind="drafting_create", text=args["description"], target=None,
                        task_id=None, domain_input=ChildInput(title=args["title"]))
    return _child_result("create_drawing_document", child, "standalone drawing", {"title": args["title"]})


def _modify_drawing_document(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    from .orchestrator import spawn_child

    target = _selected_ref(db, user, ctx, "drawing_document_version", args["version_id"], "entities")
    child = spawn_child(db, user, ctx, kind="drafting_modify", text=args["change"], target=target, task_id=None)
    return _child_result("modify_drawing_document", child, "standalone drawing change", target)


# --- appearance (task 10-27-automatic-coloring design §5, brief §4) ----------------------------------------------------


def _appearance_subject(db: Session, user: User, ctx: ToolContext, revision_id: Any) -> tuple[Any, dict]:
    """The part or assembly revision of this project named by ``revision_id`` (404 otherwise), as appearance targets
    see it, and its reference."""
    from ..models import AssemblyRevision
    from . import appearance

    rid = uuid.UUID(str(revision_id))
    if (rev := db.get(ModelRevision, rid)) is not None:
        target = _ref(db, user, ctx, "part_revision", rid)
        return appearance.part_geometry(db, rev), target
    target = _ref(db, user, ctx, "assembly_revision", rid)  # 404 for anything else
    return appearance.assembly_geometry(db, db.get(AssemblyRevision, rid)), target


def _subject_part(db: Session, geom: Any, ref: str) -> uuid.UUID:
    """A part of the subject by id, number or exact name; a name of several parts or none is refused, never guessed."""
    parts = [p for pid in geom.index.parts if (p := db.get(Part, pid)) is not None]
    key = ref.strip().casefold()
    for field_of in (lambda p: str(p.id), lambda p: p.number, lambda p: p.name):
        hits = [p for p in parts if str(field_of(p) or "").casefold() == key]
        if len(hits) > 1:
            raise AppError(422, "appearance_target_ambiguous", f"{ref!r} names several parts; use a part number",
                           {"parts": [{"part_id": str(p.id), "number": p.number, "name": p.name} for p in hits[:30]]})
        if hits:
            return hits[0].id
    raise AppError(422, "appearance_target_missing", f"{ref!r} is no part of this revision",
                   {"parts": [{"part_id": str(p.id), "number": p.number, "name": p.name} for p in parts[:30]]})


def _appearance_target(db: Session, geom: Any, raw: dict) -> dict:
    """A tool target as an appearance target (design §2): exactly one of all / part / instance_path, plus an optional
    face region; on a part revision a region alone names that part's region. An unclear target is refused."""
    from . import appearance

    named = [k for k in ("all", "part", "instance_path") if raw.get(k)]
    region = {"region": r} if (r := str(raw.get("region") or "").strip()) else {}
    if len(named) > 1 or (named == ["all"] and region) or (not named and not (region and geom.kind == appearance.PART)):
        raise AppError(422, "appearance_target_ambiguous", "name exactly one target: all, one part or one instance_path "
                       "(a region belongs to one part or occurrence); ask the person when the target is unclear")
    face = "face" if region else "body"
    if not named:
        return {"scope": "definition-face", **region}
    if named == ["all"]:
        return {"scope": "product-default"}
    if named == ["part"]:
        return {"scope": f"definition-{face}", "part_id": str(_subject_part(db, geom, str(raw["part"]))), **region}
    return {"scope": f"occurrence-{face}", "path": str(raw["instance_path"]).strip(), **region}


#: Region rows one set_appearance result lists over all parts of an assembly (at most 12 per part): with 30 parts and
#: 10 unresolved targets the result stays under 10,000 characters, well inside the tool-result clip.
_BRIEF_REGION_ROWS = 24


def _appearance_brief(db: Session, geom: Any) -> list[dict]:
    """What each part now shows (body color, its face regions, unresolved targets), bounded for the tool result: the
    region ids are what a later call targets to change only part of a part. The unresolved targets come first (a clip
    cuts the end); in an assembly only parts whose faces show other colors than their body list regions, the others'
    are in get_revision."""
    from . import appearance

    room = _BRIEF_REGION_ROWS

    def shown(name: Any, resolved: dict, regions: list[dict], listed: bool) -> dict:
        nonlocal room
        body = resolved.get("body")
        out = {"part": name, "body": {k: body[k] for k in ("srgb", "source", "role")} if body else None,
               "unresolved": len(resolved.get("diagnostics") or [])}
        if listed:
            rows, more = appearance.region_colors(regions, resolved, cap=min(12, room))
            room -= len(rows)
            out.update(regions=rows, **({"more_regions": more} if more else {}))
        return out

    view = appearance.view(db, geom)
    out: list[dict] = []
    if view["diagnostics"]:  # every target that paints nothing (stale, missing, ...), drawn or not
        out.append({"unresolved_targets": [{k: d.get(k) for k in ("state", "target", "layer")} for d in view["diagnostics"][:10]]})
    if geom.kind == appearance.PART:
        return out + [shown(next(iter(geom.names.values())), view["resolved"], view["regions"], True)]
    if view["occurrences"]:
        out.append({"occurrences_with_own_colors": len(view["occurrences"])})
    return out + [shown(geom.names.get(uuid.UUID(d["part_id"])), d["resolved"], d["regions"], bool(d["resolved"].get("faces")))
                  for d in list(view["definitions"].values())[:30]]


def _current_seq(db: Session, geom: Any) -> int:
    from . import appearance

    current = appearance.latest(db, geom.kind, geom.rev.id)
    return current.seq if current is not None else 0


def _pin_appearance(db: Session, user: User, ctx: ToolContext, args: dict) -> dict:
    """A set_appearance step as proposed: on the appearance version current now unless the agent named the one it read,
    so a change made while the step waits for the person is a conflict, never overwritten."""
    if args.get("expected_seq") is not None:
        return args
    return {**args, "expected_seq": _current_seq(db, _appearance_subject(db, user, ctx, args.get("revision_id"))[0])}


def _set_appearance(db: Session, user: User, ctx: ToolContext, args: dict) -> evidence.EvidenceResult:
    """A new appearance of an exact revision through the appearance service (the same rules as the API). Manual colors
    only from the person: ``quote`` must be a literal part of this request's message. It is saved on the version the
    agent read or the step was proposed on (``expected_seq``, else the current one; 409 ``appearance_conflict`` when it
    changed since)."""
    from . import appearance

    geom, target = _appearance_subject(db, user, ctx, args["revision_id"])
    op, quote = args["op"], str(args.get("quote") or "").strip()
    items = None
    if op == "assign":
        if not quote or quote not in str((_turn(db, ctx).request or {}).get("text") or ""):
            return evidence.fail("set_appearance", "quote_not_in_request", "manual colors come only from the person: quote "
                                 "their exact words from this request; if they did not say which color for which target, ask them")
        items = []
        for a in args.get("assignments") or []:
            # The color is the one the person's words state (a hex as written, a color word as its profile color).
            srgb, stated = roles.stated_color(quote, str(a.get("srgb") or "") or None)
            if srgb is None:
                return evidence.fail("set_appearance", "color_not_stated", "the quoted words state no color for this "
                                     f"target ({stated}); quote the person's words that name the color, or ask them")
            items.append({"target": _appearance_target(db, geom, dict(a.get("target") or {})), "srgb": srgb,
                          "alpha": a.get("alpha"), "evidence": f"{quote} [{stated}]"})
    seq = args["expected_seq"] if args.get("expected_seq") is not None else _current_seq(db, geom)
    row = appearance.apply(db, user.id, geom, op=op, expected_seq=seq, mode=args.get("mode") if op == "assign" else None,
                           assignments=items, via="agent", note=quote or None)
    changed = row is not None and row.seq != seq  # None: nothing to change on a subject without a version
    title = " ".join(str(v) for v in (target.get("title"), target.get("version_label")) if v)
    now = row.seq if row is not None else seq
    refs = {"appearance_id": row.id if changed else None,
            "revision_id" if geom.kind == appearance.PART else "assembly_revision_id": geom.rev.id}
    return _done("set_appearance", f"appearance {now} of {title} {'saved' if changed else 'unchanged (same colors)'}",
                 refs=refs, title=title, seq=now, changed=changed, colors=_appearance_brief(db, geom))


# --- the table ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolDef:
    run: Callable[[Session, User, ToolContext, dict], evidence.EvidenceResult]
    action: str
    asks_in: frozenset[str] = frozenset()  # autonomies in which the step waits for the person's confirmation
    op_kind: str | None = None  # the operation kind the tool stands for (routing)
    title_arg: str | None = None  # the argument a step is titled with until the tool names its object
    # fixes in the arguments what a step is proposed on, so a step that waits for the person runs on exactly that
    pin: Callable[[Session, User, ToolContext, dict], dict] | None = None


_EVERY = frozenset({"step"})


def _op(kind: str, run: Callable[..., evidence.EvidenceResult], title_arg: str | None) -> ToolDef:
    return ToolDef(run=run, action=asst.OP_ACTION[kind], asks_in=_EVERY, op_kind=kind, title_arg=title_arg)


TOOLS: dict[str, ToolDef] = {
    **{name: ToolDef(run=_lookup(name), action="view", title_arg="query") for name in LOOKUPS},
    "get_operation_status": ToolDef(run=_get_operation_status, action="view"),
    "get_design": ToolDef(run=_get_design, action="view"),
    "declare_scope": ToolDef(run=_declare_scope, action="design"),
    "plan_design": ToolDef(run=_plan_design, action="design", title_arg="description"),
    "create_part": ToolDef(run=_create_part, action="design", asks_in=_EVERY, title_arg="name"),
    "create_model": _op("model_create", _create_model, "description"),
    "modify_model": _op("model_modify", _modify_model, "change"),
    "generate_drawing": _op("drawing_generate", _generate_drawing, None),
    "create_process_plan": ToolDef(run=_create_process_plan, action="process", asks_in=_EVERY),
    "create_quote": ToolDef(run=_create_quote, action="quote", asks_in=_EVERY),
    "create_assembly": _op("assembly_create", _create_assembly, "description"),
    "modify_assembly": _op("assembly_modify", _modify_assembly, "change"),
    "set_appearance": ToolDef(run=_set_appearance, action="design", asks_in=_EVERY, title_arg="quote", pin=_pin_appearance),
    "create_workflow": _op("workflow_create", _create_workflow, "description"),
    "edit_workflow": _op("workflow_edit", _edit_workflow, "change"),
    "read_drawing": _op("drawing_intake", _read_drawing, "hints"),
    "reconstruct_drawing": _op("drawing_reconstruct", _reconstruct_drawing, "notes"),
    "extract_spec": _op("spec_extract", _extract_spec, "text"),
    "create_drawing_document": _op("drafting_create", _create_drawing_document, "description"),
    "modify_drawing_document": _op("drafting_modify", _modify_drawing_document, "change"),
}
assert set(TOOLS) == set(ORCHESTRATOR_TOOL_SPECS), "every main-agent tool has exactly one implementation"


TOOL_FEATURES: dict[str, features.FeatureName] = {
    "search_knowledge": "collaboration",
    "set_appearance": "appearance",
}


def tool_enabled(name: str) -> bool:
    """Whether the tool's feature (:data:`TOOL_FEATURES`) is on: only then does the catalog offer it and do its steps
    advertise undo (:func:`app.services.orchestrator.undoable`). A direct call still runs its own permission-first
    refusal (:func:`run_tool`, the :data:`UNDO` action)."""
    return name not in TOOL_FEATURES or features.enabled(TOOL_FEATURES[name])


def available_specs(*, read_only: bool = False) -> list[ToolSpec]:
    """The current turn's tool catalog; retained definitions still decode historical steps."""
    return [spec for name, spec in ORCHESTRATOR_TOOL_SPECS.items()
            if (not read_only or spec.read_only) and tool_enabled(name)
            and (name != "read_modeling_guidance" or guidance_enabled())]


def needs_confirm(name: str, autonomy: str) -> bool:
    d = TOOLS.get(name)
    return d is not None and autonomy in d.asks_in


def step_title(name: str, args: dict) -> str:
    d = TOOLS.get(name)
    return clip(str(args.get(d.title_arg) or ""), 120) if d is not None and d.title_arg else ""


def run_tool(name: str, args: Any, ctx: ToolContext) -> evidence.EvidenceResult:
    """One tool call in its own session as the turn's user; never raises (refusals and errors are ok=false results)."""
    spec, d = ORCHESTRATOR_TOOL_SPECS.get(name), TOOLS.get(name)
    if spec is None or d is None:
        return evidence.fail(name, "unknown_tool", f"{name} is not a tool of the main agent")
    checked, problems = check_args(spec, args if args is not None else {})
    if checked is None:
        return evidence.EvidenceResult(ok=False, tool=name, message="invalid arguments: " + "; ".join(problems)[:1500],
                                       error={"code": "invalid_args", "message": "the arguments do not match the tool schema", "problems": problems})
    try:
        with session_scope() as db:
            user = db.get(User, ctx.user_id)
            assert user is not None
            project_access(db, user, ctx.project_id, d.action)
            turn = _turn(db, ctx)
            if (turn.request or {}).get("read_only") and not spec.read_only:
                return evidence.fail(name, "read_only_request", "this request permits read-only tools only")
            if name in TOOL_FEATURES:
                features.require_enabled(TOOL_FEATURES[name])
            if name in scope_svc.SCOPED_TOOLS:
                scope_svc.require(db, turn)  # IS-R01 / IS-R03: no write before the request's scope, none after a stop
            if not spec.read_only:  # R17-12: a request with typed design answers writes only through their revision
                from . import design_answers
                design_answers.require_route(db, turn, name, checked)
            return d.run(db, user, ctx, checked)
    except AppError as exc:
        return evidence.EvidenceResult(ok=False, tool=name, message=exc.message,
                                       error={"code": exc.code, "message": exc.message, **({"details": exc.details} if exc.details else {})})
    except Exception as exc:  # noqa: BLE001 - a tool problem is a tool result
        log.exception("main agent tool %s failed", name)
        return evidence.fail(name, "tool_error", clip(f"{type(exc).__name__}: {exc}", 300))


def confirm_question(name: str, args: dict, ctx: ToolContext) -> dict:
    """The exact tool arguments the person is asked to confirm before a write, with what the step is proposed on
    (``ToolDef.pin``; arguments it cannot read are left as they are and refused when the step runs)."""
    d = TOOLS.get(name)
    if d is not None and d.pin is not None:
        try:
            with session_scope() as db:
                user = db.get(User, ctx.user_id)
                assert user is not None
                args = d.pin(db, user, ctx, args)
        except (AppError, ValueError, TypeError):
            pass
    title = step_title(name, args)
    return {"kind": "confirm", "step": ctx.step, "tool": name, "title": title,
            "summary": f"{name}: {title}".rstrip(": "), "args": args}


# --- undo (design §2.4) ---------------------------------------------------------------------------------------


def _empty_part(db: Session, part: Part) -> bool:
    """Only an untouched draft can reverse creation; saved engineering history must stay accessible."""
    if part.archived_at is not None or part.status != "draft" or part.op_counter:
        return False
    history = [select(model.id).where(model.part_id == part.id).exists()
               for model in (ModelRevision, Drawing, Intake, ProcessPlan, Quote, Asset, File, Task, Workflow)]
    return not db.scalar(select(or_(*history)))


def _undo_part(db: Session, user: User, part: Part) -> None:
    from .audit import audit
    from .cad_admission import check_free
    from .lifecycle import lock_project
    from .revisions import lock_part

    project_access(db, user, part.project_id, "design")  # as POST /parts/{id}/archive
    project = lock_project(db, part.project_id)
    if project.archived_at is not None or project.status == "archived":
        raise conflict("project_archived", "restore the project before undoing this step")
    part = lock_part(db, part.id)
    if not _empty_part(db, part):
        raise conflict("not_undoable", "the part has engineering history; its creation cannot be undone")
    check_free(db, user, part.id)
    part.archived_at = datetime.now(UTC)
    audit(db, action="part.archive", subject_type="part", subject_id=part.id, user_id=user.id, project_id=part.project_id)


def _undo_child(db: Session, user: User, child: AiOperation) -> None:
    card = (child.result or {}).get("cad_result")
    if card:
        from .cad_results import undo

        undo(db, user, child, uuid.UUID(card["undo"]["expected_head"]))
    elif child.status != "cancelled":
        asst.cancel(db, user, child.id)


@dataclass(frozen=True)
class Undo:
    """How a step is undone: the step ref naming the object, its row type, whether it can be undone now, the reverse
    action (with that action's own permission check)."""

    ref: str
    model: type
    can: Callable[[Session, Any], bool]
    run: Callable[[Session, User, Any], None]


def _appearance_current(db: Session, row: AppearanceRevision) -> bool:
    """Only the subject's latest appearance can be undone: a later change by anyone else is never overwritten."""
    from . import appearance

    latest = appearance.latest(db, row.subject_kind, row.subject_id)
    return latest is not None and latest.id == row.id


def _undo_appearance(db: Session, user: User, row: AppearanceRevision) -> None:
    """A new version of the subject equal to the one before ``row``, part layers an assembly operation rewrote included
    (:func:`app.services.appearance.undo`)."""
    from . import appearance

    project_access(db, user, row.project_id, "design")  # as POST .../appearance
    features.require_enabled("appearance")
    appearance.undo(db, user.id, row)


_CHILD_UNDO = Undo("operation_id", AiOperation, lambda db, o: o.status in (*asst.ACTIVE, "cancelled") or
                   bool(((o.result or {}).get("cad_result") or {}).get("base_version_id")), _undo_child)
UNDO: dict[str, Undo] = {
    "create_part": Undo("part_id", Part, _empty_part, _undo_part),
    "set_appearance": Undo("appearance_id", AppearanceRevision, _appearance_current, _undo_appearance),
    "create_model": _CHILD_UNDO,
    "modify_model": _CHILD_UNDO,
    "generate_drawing": _CHILD_UNDO,
    **{name: _CHILD_UNDO for name, tool in TOOLS.items() if tool.op_kind is not None},
}
