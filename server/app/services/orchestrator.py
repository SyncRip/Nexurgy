"""AI-native main agent: turns, sub-agents, wake-up, confirmation and undo (.trellis/tasks/archive/2026-10/10-15-ai-native-orchestrator/design.md).

A *turn* of the main agent is an ``ask`` operation with ``request.runtime = "orchestrator"`` (one per turn; no new kind).
``send`` routes covered ``auto`` and read-only ``ask`` requests here (:func:`routed`) while the main runtime is enabled,
including requests whose frozen model is unavailable; ``execute`` leaves the turn ``pending`` and the assistant worker runs it
(:func:`run_next_turn`): claim (one active turn per conversation), context build (the ask build + ``<work>`` / ``<event>``),
then the agent — the tool agent with role ``orchestrator`` on a real model, the deterministic planner
(``ai/orchestrator_agent.plan_next``) in simulation — calling the same tools through :class:`TurnControl`. Each tool call
is a *step* of ``op.result.steps``, written in its own short transaction (the 2 s polling shows the timeline live).

Sub-agents are ordinary operations (``model_create`` / ``model_modify`` / ``drawing_generate``) started by
:func:`spawn_child` with ``request.parent_op_id``. When one with a run finishes (succeeded / failed), ``_on_terminal``
queues it (:func:`queue_wake`) and ``_touch_conversations`` — after every operation lock — drains the queue
(:func:`drain_wake`): a ``sub_agent_finished`` notice and the next turn, at most once per child. The worker follows active
sub-agents (:func:`follow_children`) so that this happens with no page open.

Locks: operation → conversation, as everywhere in the workspace. A send supersedes a waiting confirmation with SKIP
LOCKED (it holds the conversation lock), so it never waits on a turn row another request holds.
"""

from __future__ import annotations

import logging
import copy
import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..ai import call_identity, evidence, orchestrator_agent, retry as call_retry, team_prompt
from ..ai.harness.base import AttemptSpec, AttemptStopped, HarnessEvent, stopped
from ..ai.orchestrator_agent import ORCHESTRATOR_PROMPT_VERSION, OrchestratorReply
from ..ai.providers.base import ProviderError, clip
from ..ai.tool_registry import ORCHESTRATOR_TOOL_SPECS
from ..ai.timeouts import MAIN_QUEUE_STALE_S, MAIN_TURN_S
from ..config import get_settings
from ..db import new_session, session_scope
from ..errors import AppError, conflict
from ..models import AiConversation, AiMessage, AiOperation, AiTaskDraft, ModelRevision, Part, Task, User
from . import assistant as asst
from . import feature_flags as features
from . import orchestrator_tools as tools
from .assistant_tool_inputs import ChildInput, design_part_id
from .design_validation import DESIGN_FEEDBACK_CODES, failure_items
from .worker_heartbeat import background_heartbeat

log = logging.getLogger("partroute.orchestrator")

RUNTIME = "orchestrator"
#: Model requests, tool calls and wall time of one turn (design §2.3). Revising a design reads its pages in parallel,
#: then authors it with repairs and builds it: the tool calls cover a design of about ten pages. 12 requests (was 8):
#: a whole-product request with ``gemini-4-argon`` through a gateway used declare_scope ×2, guidance, then four
#: plan_design submissions converging 23 → 3 → 1 → 1 validation errors, and ran out at 8 before its build
#: (research/diagnosis-2026-11-17.md of task 11-16-tool-agent-output-limit). Tokens, cost and the turn deadline still
#: bound the turn; retried tries do not count (``retry.counts_as_step``).
MAX_STEPS = 12
MAX_TOOL_CALLS = 24
MAX_DURATION_S = MAIN_TURN_S
#: A running turn whose steps stopped moving this long ago was interrupted (its worker died).
TURN_STALE = timedelta(minutes=15)
#: A turn still queued after this long has no worker to run it (turns wait for others: MAX_DURATION_S each).
TURN_QUEUE_STALE = timedelta(seconds=MAIN_QUEUE_STALE_S)
#: Step statuses (design §2.3).
STEP_STATUSES = ("running", "ok", "failed", "waiting_confirm", "waiting_design", "declined", "superseded", "undone")


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid(v: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v)) if v else None
    except (TypeError, ValueError):
        return None


def is_turn(op: AiOperation) -> bool:
    return op.kind == "ask" and (op.request or {}).get("runtime") == RUNTIME


def _turn_filter() -> tuple:
    return AiOperation.kind == "ask", AiOperation.request["runtime"].astext == RUNTIME


def root_of(op: AiOperation) -> uuid.UUID:
    return _uuid((op.request or {}).get("root_op_id")) or op.id


def request_kind_of(op: AiOperation) -> str:
    """The kind an operation's calls are recorded under: a main-agent turn is an ``ask`` row told apart by its runtime."""
    return "main_agent_turn" if is_turn(op) else op.kind


def call_identity_of(op: AiOperation) -> call_identity.CallIdentity:
    """The request every model call of this operation belongs to (``ai_calls`` identity columns)."""
    return call_identity.CallIdentity(request_kind=request_kind_of(op), root_request_id=root_of(op),
                                      execution_policy=op.execution_policy)


def _task_ancestry(db: Session, op: AiOperation) -> list[AiOperation] | None:
    """Resolve frozen/legacy ancestry with a human-request boundary and bounded reads."""
    scope = op.conversation_id, op.project_id, op.user_id
    current_id, visited, ancestors = op.id, set(), []
    for _ in range(64):
        if current_id in visited:
            return None
        visited.add(current_id)
        current = db.get(AiOperation, current_id, populate_existing=True)
        if current is None or (current.conversation_id, current.project_id, current.user_id) != scope:
            return None
        ancestors.append(current)
        req = current.request or {}
        trigger = req.get("trigger") or {}
        # Each independently sent human request owns its task. Legacy automatic
        # work can instead carry only a parent or a continuation trigger.
        if trigger.get("type") == "request":
            return ancestors
        parent_id, root_id = _uuid(req.get("parent_op_id")), _uuid(req.get("root_op_id"))
        next_id = parent_id or (root_id if root_id != current.id else None)
        if next_id is None and trigger.get("type") in ("sub_agent", "confirmed", "design_choice"):
            next_id = _uuid(trigger.get("operation_id"))
        if next_id is None:
            return ancestors
        current_id = next_id
    return None


def task_stopped(db: Session, op: AiOperation) -> bool:
    """Read the fence without rewriting successful turns or frozen inputs.

    Business saves hold the conversation lock; event delivery reads this under its
    conversation lock without taking operation locks. Invalid ancestry fails closed.
    """
    ancestors = _task_ancestry(db, op)
    return ancestors is None or any(row.status == 'cancelled' or (row.result or {}).get('task_stop') for row in ancestors)


# --- routing (decision 2) ---------------------------------------------------------------------------------------


def _enabled() -> bool:
    """``assistant_runtime=native`` is the rollback to read-only answers (acceptance 6); ``assistant_orchestrator=false``
    also stops the main Agent; new auto requests remain read-only answers."""
    s = get_settings()
    return s.assistant_runtime != "native" and s.assistant_orchestrator


def orchestrator_runtime(snapshot: dict | None) -> bool:
    """Whether a main agent can run on this frozen assistant snapshot: the labelled simulated model, or an OpenAI-family
    configuration that calls tools (and the main agent is enabled)."""
    from . import ai as ai_svc

    if not _enabled() or not ai_svc.is_snapshot(snapshot):
        return False
    assert snapshot is not None
    if snapshot.get("simulated"):
        ai_svc.require_simulation_allowed()
        return True
    from ..ai.harness.tool_agent import TOOL_FAMILIES  # the configurations the tool agent speaks to

    return snapshot.get("provider") in TOOL_FAMILIES and bool((snapshot.get("capabilities") or {}).get("tools"))


def available(db: Session) -> bool:
    """``capabilities.orchestrator``: an ``auto`` request of this workspace goes to the main agent now."""
    from . import ai as ai_svc

    return _enabled() and orchestrator_runtime(ai_svc.try_freeze_model(db, "assistant", None))


def reuses_revisions(operation: str, references: Any) -> bool:
    """RC-01 (D1): an explicit ``assembly_create`` whose ``references`` (its target included: a part revision the
    composer preselected is one more source part) hold saved part revisions. It takes the one identity path of
    ``auto`` — declare_scope binds them, plan_design reuses them as ``source.existing``, create_assembly builds — so
    it is a main-agent turn (``requested_operation`` keeps the person's choice); the spec chain cannot reuse them."""
    return operation == "assembly_create" and any(isinstance(r, dict) and r.get("kind") == "part_revision" for r in references or ())


def routed(operation: str, references: Any = ()) -> bool:
    """Route by request semantics, never by whether a configured model happens to be usable.

    Missing capabilities or failed probes belong to the frozen turn's diagnostic. They must not bypass
    main-agent confirmation by sending the request into an older direct operation.
    """
    return (operation in ("auto", "ask") or reuses_revisions(operation, references)) and _enabled()


def reuse_unrouted(operation: str, references: Any) -> AppError | None:
    """The refusal of a send :func:`reuses_revisions` names while the main agent is off: 422, never its references
    dropped by the spec chain."""
    if not reuses_revisions(operation, references) or _enabled():
        return None
    return AppError(422, "assembly_reuse_needs_main_agent", "an assembly of referenced part revisions is built by the main "
                    "agent, which is turned off on this server; nothing was sent", {"recovery": "change_request"})


def require_enabled(op: AiOperation) -> None:
    """A turn is only retried / confirmed while the main agent is on (the rollback stops chains under way too)."""
    if is_turn(op) and not _enabled():
        raise conflict("orchestrator_disabled", "the main agent is turned off on this server; send the request again")


def default_autonomy(db: Session, user: User) -> str:
    """Initialize the conversation from the account preference; each request freezes its own copy."""
    from .preferences import freeze

    return freeze(db, user.id)["ai_autonomy"]


def as_turn(snapshot: dict) -> dict:
    """A send snapshot as a turn's (the root is the turn itself: :func:`root_turn` once it has an id)."""
    return {**snapshot, "operation": "ask", "runtime": RUNTIME, "trigger": {"type": "request"}}


def root_turn(op: AiOperation) -> None:
    """A turn the person's request started is its own root (``request.root_op_id``); other operations are left alone."""
    if is_turn(op) and ((op.request or {}).get("trigger") or {}).get("type") == "request":
        op.request = {**op.request, "root_op_id": str(op.id)}


def before_send(db: Session, conv: AiConversation) -> None:
    """Under the conversation lock, before a new request is written: 409 agent_busy while a turn is pending / running
    (decision 10); a turn waiting for a confirmation is superseded by the new message (decision 7)."""
    busy = db.scalar(select(AiOperation.id).where(AiOperation.conversation_id == conv.id, AiOperation.status.in_(("pending", "running")),
                                                  *_turn_filter()).limit(1))
    if busy is not None:
        raise conflict("agent_busy", "the main agent is still working on this conversation; wait for it or stop it",
                       operation_id=str(busy))
    waiting = db.scalars(select(AiOperation).where(AiOperation.conversation_id == conv.id, AiOperation.status == "waiting_input",
                                                   *_turn_filter()).with_for_update(skip_locked=True)).all()
    for op in waiting:
        from . import design_plans
        design_plans.close(db.get(AiOperation, root_of(op)))
        _close_waiting(op, "superseded")
        op.status, op.question = "succeeded", None
        asst._on_terminal(db, op)


def _close_waiting(op: AiOperation, status: str) -> None:
    """The steps of a turn still waiting for the person become ``status`` (superseded / declined)."""
    res = dict(op.result or {})
    res["steps"] = [{**s, "status": status, "finished_at": _now().isoformat()} if s.get("status") in ("waiting_confirm", "waiting_design") else s
                    for s in res.get("steps") or []]
    op.result = res


# --- sub-agents and wake-up (decisions 4, 5) ---------------------------------------------------------------------

#: The request fields a woken turn carries over from its root (the person's words and context; not their materials,
#: which the root turn already read).
_CARRIED = ("text", "requested_operation", "target", "references", "constraints", "model_config_id", "execution_policy",
            "policy_source", "policy_source_version", "requested_execution_policy", "model_snapshot",
            "model_snapshots", "preferences_snapshot", "team_snapshot", "appearance_snapshot", "cad_tools", "project_version", "read_only", "materials", "revise", "design_ref", "reuse_earlier_builds")


def _child_scope(kind: str, target: dict | None, references: list[dict], tool_input: dict,
                 *, spec_outputs: dict[str, dict] | None = None) -> dict:
    """The work identity within one human request, independent of a model's paraphrasing.

    Exact modification bases/selections and drawing variants stay distinct. Creation of a named standalone
    document is once per title in a root; a fresh human request can create another. Failed/partial work keeps its
    existing retry/Continue boundary instead of silently rebuilding all saved intermediate assets on a wake.
    """
    def identity(ref: dict | None) -> dict:
        return {k: ref[k] for k in ("kind", "object_id", "version", "node", "selection", "instance", "entities", "output")
                if ref and ref.get(k) is not None}

    if kind == "spec_extract":
        # The human text is already fixed by the root. A generated spec contains those same sources; using it
        # as the next base (or renaming the title) is not new input. Expand only outputs this root CREATED,
        # so different preexisting exact bases and additional file versions remain distinct work.
        sources: dict[str, dict] = {}

        def add_source(ref: dict | None, expanding: frozenset[str] = frozenset()) -> None:
            if not ref or ref.get("kind") not in ("file_version", "engineering_spec_version"):
                return
            key = str(ref.get("object_id") or "")
            original = (spec_outputs or {}).get(key) if ref["kind"] == "engineering_spec_version" else None
            if original is not None and key not in expanding:
                for source in [original.get("target"), *(original.get("references") or [])]:
                    add_source(source, expanding | {key})
                return
            value = identity(ref)
            sources[json.dumps(value, sort_keys=True)] = value

        for source in [target, *references]:
            add_source(source)
        return {"sources": [sources[key] for key in sorted(sources)],
                **({'design_ref': tool_input['design_ref']} if tool_input.get('design_ref') else {}),
                "source_operation_id": tool_input.get("source_operation_id")}

    scope: dict[str, Any] = {"target": identity(target)}
    if kind == "model_create" and tool_input.get("manufacturing_base_revision_id"):
        scope["manufacturing_base_revision_id"] = tool_input["manufacturing_base_revision_id"]
    if tool_input.get('design_ref'):
        scope['design_ref'] = tool_input['design_ref']
    reference_kinds = ({"file_version", "engineering_spec_version"} if kind in ("assembly_create", "spec_extract")
                       else {"part"} if kind in ("drawing_intake", "drawing_reconstruct")
                       else {"part_revision"} if kind == "assembly_modify" else set())
    if reference_kinds:
        scope["references"] = sorted((identity(r) for r in references if r.get("kind") in reference_kinds),
                                     key=lambda r: json.dumps(r, sort_keys=True))
    if kind == "drafting_create":
        scope["title"] = " ".join(str(tool_input.get("title") or "").split()).casefold()
    if kind == "drawing_generate":
        scope["requirements"] = " ".join(str(tool_input.get("requirements") or "").split())
    if kind == "drawing_reconstruct":
        scope["sheet"] = str(tool_input.get("sheet") or "").strip()
    if kind == "assembly_create":
        scope["source_operation_id"] = tool_input.get("source_operation_id")
        scope["source_message_seq"] = tool_input.get("source_message_seq")  # a request continued by its #n
        scope["base_assembly_revision_id"] = tool_input.get("base_assembly_revision_id")  # AC12: another base is other work
    return scope


def _human_source_snapshot(root: AiOperation) -> dict:
    return {"operation_id": str(root.id), "message_id": str(root.message_id),
            "text": str((root.request or {}).get("text") or "")}


#: Task 11-26-ai-assembly-p0: the earlier requests whose words a request's engineering work continues (the pinned
#: segments before its own, ``[{operation_id, message_id}]``), recorded once on its root when a continuation is bound,
#: also by a call refused before any child, so an answer binding this request by its #n continues the whole chain.
CONTINUED_REQUESTS = "continued_requests"


def _new_material_keys(request: dict) -> list[str]:
    return [m["key"] for m in request.get("materials") or [] if m.get("new") and m.get("key")]


def _request_chain(db: Session, root: AiOperation, origin: AiOperation) -> tuple[dict, dict]:
    """The human source and the request of request ``origin``, bound by its #n (``source_message_seq``), as plan_design's
    ``continued_sources`` follows its chain: the earlier requests ``origin`` continued itself (recorded on it, oldest
    first) and then its own words, each a pinned segment of its root; their files, spec versions, materials and
    constraints together, the newest target and keep / revise choice. So #5's grant bound to #3, which changed a size of
    #1 and was refused, pins #1, #3 and #5 with #1's files."""
    from .design_plans import MAX_LINEAGE

    recorded = (origin.result or {}).get(CONTINUED_REQUESTS) or []
    ids = list(dict.fromkeys([*(str(e.get("operation_id")) for e in recorded if isinstance(e, dict)), str(origin.id)]))
    if len(ids) > MAX_LINEAGE:
        raise AppError(422, "context_over_budget", "this request continues too many earlier requests; start a new request")
    chain = []
    for oid in ids:
        op = db.get(AiOperation, _uuid(oid)) if _uuid(oid) is not None else None
        if (op is None or op.conversation_id != root.conversation_id or op.user_id != root.user_id
                or op.project_id != root.project_id or root_of(op) != op.id):
            raise AppError(404, "source_operation_unavailable", "an earlier request this request continues is unavailable")
        chain.append(op)
    requests = [op.request or {} for op in chain]
    segments = [{**_human_source_snapshot(op), "material_keys": _new_material_keys(r)} for op, r in zip(chain, requests)]
    sources = [s for r in requests for s in [r.get("target"), *(r.get("references") or [])] if isinstance(s, dict)]
    merged = {"target": next((r["target"] for r in reversed(requests) if r.get("target")), None),
              "references": list({s.get("key") or json.dumps(s, sort_keys=True): s for s in sources}.values()),
              "materials": [m for r in requests for m in r.get("materials") or []],
              "constraints": [c for r in requests for c in r.get("constraints") or []],
              "revise": requests[-1].get("revise")}
    return {**segments[0], "amendments": segments[1:]}, merged


def _record_continued(db: Session, root: AiOperation, human_source: dict) -> bool:
    """Record once on the request's root the earlier requests its pinned human source continues (``CONTINUED_REQUESTS``),
    like plan_design's bound ``continued``; whether a new record was made. A later call of the same request that binds
    other earlier requests is refused (409 ``design_stale``, as plan_design's ``_bind``), so an answer bound to this
    request continues what its child used."""
    earlier = [{"operation_id": str(s.get("operation_id")), "message_id": str(s.get("message_id"))}
               for s in [human_source, *(human_source.get("amendments") or [])]
               if isinstance(s, dict) and str(s.get("operation_id")) != str(root.id)]
    if not earlier:
        return False
    db.refresh(root)  # under the conversation lock spawn_child holds, as plan_design's _bind: a step saved meanwhile is kept
    if now := (root.result or {}).get(CONTINUED_REQUESTS):
        if now != earlier:
            raise conflict("design_stale", "this request already continues its earlier requests; a later call cannot "
                           "bind another earlier request", continued=now)
        return False
    root.result = {**(root.result or {}), CONTINUED_REQUESTS: earlier}
    return True


def _continued_engineering_source(db: Session, user: User, root: AiOperation, source_id: str, *,
                                  request: bool = False) -> tuple[dict, dict]:
    """Bind a new human turn to exact prior input, never to the model's reconstruction of the conversation.

    Only source data crosses this boundary. Execution/model/preferences remain frozen by the new human request.
    Existing requests and messages are never edited, including when the source already continued an earlier turn.
    ``request``: ``source_id`` is the root of an earlier request bound by its #n (``source_message_seq``), which has no
    assembly_create / spec_extract operation of its own (e.g. refused before any child); the requests it continued
    itself come first (:func:`_request_chain`).
    """
    previous = db.get(AiOperation, _uuid(source_id))
    if (previous is None or previous.conversation_id != root.conversation_id or previous.user_id != user.id
            or previous.project_id != root.project_id
            or previous.kind not in ("assembly_create", "spec_extract") and not (request and root_of(previous) == previous.id)):
        raise AppError(404, "source_operation_unavailable", "no eligible engineering source operation in this conversation")
    prior_message, current_message = db.get(AiMessage, previous.message_id), db.get(AiMessage, root.message_id)
    if prior_message is None or current_message is None or prior_message.seq >= current_message.seq:
        raise conflict("source_operation_not_prior", "continuation must refer to an earlier human request")
    if previous.status in asst.ACTIVE:
        raise conflict("source_operation_active", "the source operation is still active; inspect or continue its existing checkpoint")
    if request:
        source, req = _request_chain(db, root, previous)
    else:
        req = previous.request or {}
        source = copy.deepcopy(req.get("human_source"))
        if not isinstance(source, dict):
            origin = db.get(AiOperation, root_of(previous))
            if (origin is None or origin.conversation_id != root.conversation_id or origin.user_id != user.id
                    or origin.project_id != root.project_id):
                raise AppError(404, "source_operation_unavailable", "the original engineering source is unavailable")
            source = _human_source_snapshot(origin)
        if "amendments" not in source:
            source["material_keys"] = _new_material_keys(req)
    amendment = _human_source_snapshot(root)
    amendment["material_keys"] = _new_material_keys(root.request or {})
    source["amendments"] = [*(source.get("amendments") or []), amendment]
    return source, req


def _recovered_engineering_source(db: Session, root: AiOperation) -> tuple[str | None, bool]:
    """Task 11-26-ai-assembly-p0 (design §5.4): the engineering source a follow-up recovery of a failed design request
    (or a retry of one, ``design_validation.recovery_continues``) continues when its call names none, and whether it is
    a request root: the failed operation itself when it is an assembly_create / spec_extract, else the latest of those
    in the failed request's tree; none (refused before any child, e.g. ``design_authorization_missing``): the failed
    request's root itself, bound as ``source_message_seq`` binds it (:func:`_request_chain`: its words, files and
    materials, after the requests it continued). (None, False) for any other request."""
    from .design_validation import recovery_continues

    continues = recovery_continues(root.request or {})
    request_id = continues.get("source_operation_id")
    if not request_id:
        return None, False
    failed_id = _uuid(continues.get("of_operation"))
    failed = db.get(AiOperation, failed_id) if failed_id is not None else None
    if failed is not None and failed.kind in ("assembly_create", "spec_extract") and str(root_of(failed)) == request_id:
        return str(failed.id), False
    latest = db.scalar(select(AiOperation.id).where(
        AiOperation.conversation_id == root.conversation_id, AiOperation.kind.in_(("assembly_create", "spec_extract")),
        AiOperation.request["root_op_id"].astext == request_id).order_by(AiOperation.created_at.desc(), AiOperation.id.desc()).limit(1))
    return (str(latest), False) if latest is not None else (request_id, True)


def _require_design_grant(db: Session, root: AiOperation | None, human_source: dict, target: dict | None,
                          references: list[dict], materials: list[dict], tool_input: dict) -> None:
    """AC7 / AC8 (design §4.1): design synthesis is refused before any child, run or extraction call exists. A text-only
    new concept that ``plan_design`` accepts as its root is authored there (409 ``concept_needs_plan_design``, which asks
    for ``wait_for_user`` when the person withholds the missing parameters); any other source needs the person's explicit
    grant in the pinned human source, the original request and its amendments (422 ``design_authorization_missing``
    naming sentences the person can send). The grant comes from the human only: no tool text and no prompt-enhancer
    sentence (the request's ``suggested``) counts, and nothing switches to another path silently. ``synthesize`` checks
    again (defence in depth)."""
    from . import design_plans, engineering_design
    from .attachments import request_sources

    segments = [human_source, *(a for a in human_source.get("amendments") or [] if isinstance(a, dict))]
    pinned = []
    for segment in segments:
        oid = _uuid(segment.get("operation_id"))
        op = db.get(AiOperation, oid) if oid is not None else None
        pinned.append((str(segment.get("text") or ""), list((op.request or {}).get("suggested") or []) if op is not None else []))
    files, spec = request_sources(target, references)
    if (not files and spec is None and not materials and not tool_input.get("source_operation_id")
            and not tool_input.get("base_assembly_revision_id")
            and design_plans.plannable((root.request if root is not None else None) or {})):
        # The person's last word, read in order as the grant is: a later grant clears an earlier withholding.
        withheld = engineering_design.human_withheld(pinned)
        raise conflict("concept_needs_plan_design", engineering_design.CONCEPT_MESSAGE
                       + (engineering_design.CONCEPT_WITHHELD if withheld else ""), tool="plan_design")
    if not engineering_design.human_grant(pinned):
        raise AppError(422, "design_authorization_missing", engineering_design.GRANT_MESSAGE,
                       {"recovery": "authorize_design", "examples": dict(engineering_design.GRANT_EXAMPLES)})


def spawn_child(db: Session, user: User, ctx: tools.ToolContext, *, kind: str, text: str, target: dict | None, task_id: Any,
                domain_input: ChildInput | None = None) -> AiOperation:
    """A sub-agent: an operation of ``kind`` on ``target`` recorded with the turn's message (no new user message, the
    message keeps its operation), its own card (an ``operation`` message), ``client_request_id = uuid5(turn, step)`` (a
    replayed step returns the same child), with the root policy and model bundle. Then run the operation's own business
    step (``assistant.execute``). Not while the turn is no longer running."""
    from ..policy import frozen_choice

    crid = uuid.uuid5(ctx.turn_id, f"step:{ctx.step}")
    conv = asst.lock_conversation(db, ctx.conversation_id)
    asst.require_open(conv)
    found = db.scalar(select(AiOperation).where(AiOperation.conversation_id == conv.id, AiOperation.client_request_id == crid))
    if found is not None:
        db.commit()
        return found
    turn = db.get(AiOperation, ctx.turn_id)
    assert turn is not None
    if turn.status != "running" or task_stopped(db, turn):
        raise conflict("turn_stopped", "the main agent's turn was stopped; no sub-agent is started")
    req = turn.request or {}
    references = list(req.get("references") or [])
    source_target = req.get("target")
    if kind == "model_create" and isinstance(source_target, dict) and source_target.get("kind") == "file_version":
        # The child's target is its output part; retain a source selected as the parent's target as evidence.
        references = list({r["key"]: r for r in [source_target, *references]}.values())
    if domain_input is not None:
        references = list({r["key"]: r for r in [*domain_input.references, *references]}.values())
    tool_input = domain_input.payload() if domain_input is not None else {}
    resolved_design = None
    if tool_input.get('design_ref'):
        from .design_plans import resolve_authorized_design
        resolved_design = resolve_authorized_design(db, user, tool_input['design_ref'], conversation_id=conv.id,
                                                     root_operation_id=root_of(turn), tool_kind=kind)
        root = next(d for d in resolved_design.content.definitions if d.key == resolved_design.content.root)
        if kind in ("model_create", "assembly_create") and (root.kind == "assembly") != (kind == "assembly_create"):
            raise conflict("design_kind_mismatch", "the child operation must match the adopted design root kind")
        if kind == "model_create" and (references or not target or target.get("kind") != "part"
                or str(target.get("object_id")) != str(design_part_id(root_of(turn), resolved_design.ref))):
            raise conflict("design_scope_mismatch", "a part design may only create its own new part's model")
    # A completion wake is another turn of the same request, not permission to repeat its write. The conversation
    # lock serializes this check with creation, including distinct simultaneous model tool calls.
    candidates = db.scalars(select(AiOperation).where(
        AiOperation.conversation_id == conv.id, AiOperation.kind == kind,
        AiOperation.request["root_op_id"].astext == str(root_of(turn)),
        AiOperation.request["parent_op_id"].astext.is_not(None),
    ).order_by(AiOperation.created_at, AiOperation.id)).all()
    human_source = None
    recorded = False  # a continuation binding recorded on the root (CONTINUED_REQUESTS)
    carried = None  # design §5.5: the root's recovery feedback, which the child's design reads
    materials = copy.deepcopy(req.get("materials") or [])
    constraints = list(req.get("constraints") or [])
    revise = req.get("revise")
    if kind in ("assembly_create", "spec_extract"):
        root = db.get(AiOperation, root_of(turn))
        assert root is not None and root.conversation_id == conv.id
        # A wake can omit the optional bindings (its source; AC12: the assembly base); it still belongs to the same
        # frozen human request. Reuse a binding only from this root, never guess one from unrelated conversation history.
        for key, code, choose in (("source_operation_id", "source_operation_required", "the original source operation"),
                                  ("source_message_seq", "source_operation_required", "the earlier request to continue"),
                                  ("base_assembly_revision_id", "base_assembly_revision_required", "the assembly revision to continue")):
            if not tool_input.get(key) and turn.id != root.id:
                bound = {(c.request.get("tool_input") or {}).get(key) for c in candidates}
                if len(bound) > 1:
                    raise conflict(code, f"select {choose} for this continuation")
                if (value := next(iter(bound), None)) is not None:
                    tool_input[key] = value
        source_id = tool_input.get("source_operation_id")
        seq = tool_input.get("source_message_seq")
        whole_request = seq is not None  # the source is a request's root (its #n), not one of its operations
        if not source_id and seq is None:
            # Design §5.4: a follow-up recovery keeps the failed request's source (its words and files, this message
            # appended as an amendment), bound by the server, never by the model's arguments; a failed request with no
            # operation of its own (refused before any child) is bound as its #n would be.
            source_id, whole_request = _recovered_engineering_source(db, root)
        if kind == "assembly_create":
            from .design_validation import recovery_feedback

            carried = copy.deepcopy(recovery_feedback(root.request or {})) or None
        if seq is not None:
            # Task 11-26-ai-assembly-p0: an earlier request with no operation of its own (refused before any child, e.g.
            # design_authorization_missing) is continued by its #n: its exact text and files, this message appended.
            from .design_plans import request_at

            if source_id:
                raise conflict("continued_source_mismatch", "name the earlier work once: source_operation_id for its "
                               "operation, or source_message_seq for a request that has none")
            source_id = str(request_at(db, user, root, int(seq)).id)
        if source_id:
            from .assistant_refs import AiRefInput, normalize_ref

            human_source, prior = _continued_engineering_source(db, user, root, source_id, request=whole_request)
            recorded = _record_continued(db, root, human_source)
            if not whole_request:
                tool_input["source_operation_id"] = source_id
            inherited = [r for r in [prior.get("target"), *(prior.get("references") or [])]
                         if isinstance(r, dict) and r.get("kind") in ("file_version", "engineering_spec_version")]
            for ref in inherited:
                # Access/lifecycle can change after the original request; validate now while preserving its
                # exact version and source identity, rather than resolving a current head.
                normalize_ref(db, user, ctx.project_id, AiRefInput.model_validate(ref))
            references = list({r["key"]: copy.deepcopy(r) for r in [*inherited, *references]}.values())
            if target is None and prior.get("target"):
                target = copy.deepcopy(prior["target"])
            materials = list({m["key"]: copy.deepcopy(m) for m in [*materials, *(prior.get("materials") or [])]}.values())
            constraints = list({json.dumps(c, sort_keys=True): c for c in [*(prior.get("constraints") or []), *constraints]}.values())
            if revise is None:
                from .attachments import request_sources, spec_material_mix

                files, base_spec = request_sources(target, references)
                old_files = {r["object_id"] for r in inherited if r["kind"] == "file_version"}
                added_files = [r["object_id"] for r in files if r["object_id"] not in old_files]
                # A keep/revise choice covered the earlier inputs only. A plain retry retains it; a new
                # engineering amendment or file needs the existing explicit human spec choice again.
                if base_spec:
                    _, new_files, text_changes = spec_material_mix(db, spec_version_id=base_spec["object_id"],
                        file_version_ids=added_files, text=str((root.request or {}).get("text") or ""), instruction=True)
                    if not new_files and not text_changes:
                        revise = prior.get("revise")
        else:
            human_source = _human_source_snapshot(root)
    spec_outputs = {str((previous.result or {})["spec_version_id"]): previous.request or {} for previous in candidates
                    if kind == "spec_extract" and (previous.result or {}).get("created") is True
                    and (previous.result or {}).get("spec_version_id")}
    scope = _child_scope(kind, target, references, tool_input, spec_outputs=spec_outputs)
    matching = [previous for previous in candidates
                if _child_scope(kind, (previous.request or {}).get("target"), list((previous.request or {}).get("references") or []),
                                (previous.request or {}).get("tool_input") or {}, spec_outputs=spec_outputs) == scope]
    if matching:
        previous = matching[0]
        # An explicit human Retry may create a replacement operation in this root; follow that authorized chain,
        # never select an unrelated legacy duplicate merely because it happened to be created later.
        retries = {row.retry_of: row for row in matching if row.retry_of}
        while previous.id in retries:
            previous = retries[previous.id]
        db.commit()
        return previous
    if kind == "assembly_create" and tool_input.get("design_from_requirements"):
        # After the replay return (a replayed or woken step still gets its child), before anything is written but the
        # request's continuation binding: like plan_design's, it stays on a refusal, so the grant that answers this
        # request by its #n continues the requests this one continued (no child, run or model call is written).
        try:
            _require_design_grant(db, db.get(AiOperation, root_of(turn)), human_source or {}, target, references,
                                  materials, tool_input)
        except AppError:
            if recorded:
                db.commit()
            raise
    if resolved_design is not None and kind == "model_create":
        if db.scalar(select(ModelRevision.id).where(ModelRevision.part_id == design_part_id(root_of(turn), resolved_design.ref)).limit(1)):
            raise conflict("design_scope_mismatch", "a new part plan cannot overwrite an already modeled part")
    tid = _uuid(task_id)
    if tid is not None:
        asst._check_task_in_project(db, tid, conv.project_id)  # as a send: never a task of another project
        features.require_enabled("tasks")
    if kind == "task_draft":
        features.require_enabled("tasks")
    choice = frozen_choice(turn.execution_policy, req.get("policy_source"), req.get("policy_source_version"),
                           project_version=req.get("project_version"))
    # A failed selection of the root froze no model: the sub-agent resolves it again (as a retry does), so a configuration
    # fixed since the request (detection run, key entered, default assigned) applies to the rest of the chain instead of
    # replaying the old failure. Frozen snapshots are inherited exactly.
    from ..ai import routing_rules
    from . import ai as ai_svc
    from . import routing_chains

    bundle = ai_svc.refreeze_failed(db, req.get("model_snapshots"),
                                    preferred={asst.OP_PURPOSE.get(turn.kind, "assistant"): req["model_config_id"]}
                                    if req.get("model_config_id") else None)
    # Routing R2 (design §3.5): a version-2 root's sub-agent serves its own kind's frozen chain: its slot's entry is that
    # chain's first usable step (else step 1's error); everything else stays the root's. Version 1: unchanged.
    bundle = routing_chains.child_bundle(bundle, routing_rules.kind_of_operation(kind, target, references),
                                         asst.OP_PURPOSE.get(kind, "assistant"))
    entry = ((bundle or {}).get("entries") or {}).get(asst.OP_PURPOSE.get(kind, "assistant"), {})
    snapshot = {
        "text": text, "operation": kind, "requested_operation": kind, "target": target, "references": references,
        "constraints": constraints, "task_id": str(tid) if tid else None, "model_config_id": None,
        "client_request_id": str(crid), "execution_policy": choice.policy, "policy_source": choice.source,
        "policy_source_version": choice.source_version, "requested_execution_policy": req.get("requested_execution_policy"),
        "project_version": choice.project_version,
        "model_snapshot": entry.get("snapshot") if bundle is not None else req.get("model_snapshot"),
        "model_snapshots": bundle, "preferences_snapshot": req.get("preferences_snapshot"),
        "team_snapshot": copy.deepcopy(req.get("team_snapshot")),
        "appearance_snapshot": copy.deepcopy(req.get("appearance_snapshot")),
        "cad_tools": copy.deepcopy(req.get("cad_tools")),
        "read_only": req.get("read_only", False), "materials": materials,
        "revise": revise, "reuse_earlier_builds": req.get("reuse_earlier_builds"), "tool_input": tool_input,
        "parent_op_id": str(turn.id), "root_op_id": str(root_of(turn)), "spawned_by": {"operation_id": str(turn.id), "step": ctx.step},
    }
    if carried is not None:
        snapshot["recovery_feedback"] = carried  # engineering_design.previous_problems
    if human_source is not None:
        # The tool's text is step intent, not authoritative engineering input. Read the immutable human root
        # directly, including on completion wakes; no model argument or ChildInput can supply this snapshot.
        snapshot["human_source"] = human_source
    elif kind == "model_create" and (resolved_design is not None or any(
            ref.get("kind") == "file_version" for ref in references)):
        root = db.get(AiOperation, root_of(turn))
        assert root is not None and root.conversation_id == conv.id
        # Delegated descriptions may interpret the drawing, but must not become human engineering facts.
        # Keep the original request beside the exact source versions, including on completion wakes.
        snapshot["human_source"] = _human_source_snapshot(root)
        snapshot["text"] = snapshot["human_source"]["text"]
    msg = db.get(AiMessage, turn.message_id)
    assert msg is not None
    child = asst._create_operation(db, user, conv, msg, kind=kind, request=snapshot, task_id=tid, client_request_id=crid)
    db.commit()
    asst.execute(db, user, child.id)
    out = db.get(AiOperation, child.id)
    assert out is not None
    db.refresh(out)
    turn = db.get(AiOperation, ctx.turn_id)
    db.refresh(turn)  # type: ignore[arg-type]
    if turn is not None and turn.status == "cancelled" and out.status in asst.ACTIVE:
        out = asst.cancel(db, user, out.id)  # the turn was stopped while its sub-agent started: stop that run too
    return out


def child_brief(op: AiOperation) -> dict:
    """A sub-agent as the main agent and the work panel see it: status, error, question and its result in brief (model
    revision, label and check status; drawing ids) — never its context."""
    from sqlalchemy.orm import object_session
    from .cad_results import projected_card

    res = op.result if isinstance(op.result, dict) else {}
    db = object_session(op)
    card = projected_card(db, op) if db is not None else res.get("cad_result")
    card = card if isinstance(card, dict) else {}
    listed = [i for i in res.get("items") or [] if isinstance(i, dict)]
    # WP01 C02: only current outputs are this result; the rest (earlier attempts, another revision) is history_refs
    items = [i for i in listed if i.get("current", True)]
    primary = next((i for i in items if (
        card.get("asset_version_id") and i.get("asset_version_id") == card["asset_version_id"]
        or card.get("version_id") and (i.get("ref") or {}).get("object_id") == card["version_id"])), None)
    # The revision a sub-agent *made* comes only from its own result; the revision it started from is apart (a failed
    # change must never look like a model to draw, acceptance 2).
    model = None
    if op.kind in ("model_create", "model_modify", "drawing_reconstruct"):
        models = [i for i in items if i.get("asset_type") == "part_model"]
        if card.get("object_type") == "part_model":
            model = primary
        elif not card and len(models) == 1:
            model = models[0]
    target = (op.request or {}).get("target") or {}
    rev = card.get("version_id") if card.get("object_type") == "part_model" else ((model or {}).get("ref") or {}).get("object_id")
    assembly = res.get("assembly")
    if op.kind == "assembly_create":
        value = next((s.get("value") for s in (res.get("chain") or {}).get("steps") or []
                      if s.get("node_id") == "assembly" and isinstance(s.get("value"), dict)), None)
        if value:
            assembly = {k: value[k] for k in ("assembly_id", "assembly_revision_id", "rev_no", "label", "complete") if k in value}
    if card.get("object_type") == "assembly":
        assembly = {**(assembly or {}), "assembly_id": card["object_id"],
                    "assembly_revision_id": card["version_id"], "label": card["version_label"]}
    # Keep all historical items on the operation; a completion advertises the current principal first,
    # without presenting its older versions as alternative outputs of this generation.
    principal_type = (primary or {}).get("asset_type")
    result_items = ([primary] if primary else []) + [i for i in items if i is not primary
                    and (not principal_type or i.get("asset_type") != principal_type)]
    base = target.get("object_id") if target.get("kind") in ("part_revision", "cad_selection") else None
    q = op.question if isinstance(op.question, dict) else None
    plan_only = op.kind in ("workflow_edit", "workflow_create", "assembly_modify", "drafting_modify")
    application = res.get("application") or {}
    applied_state = application.get("state") if isinstance(application, dict) else None
    if ((res.get("cad_result") or {}).get("undo") or {}).get("restored"):
        applied_state = "undone"
    outcome = applied_state if applied_state in ("applied", "undone") else "plan_ready" if plan_only and op.status == "succeeded" else op.status
    # DF-R06: the summary generated from the records (state first, tools / candidates / repairs / counts from the ledger)
    from . import result_state

    state = result_state.of_operation(db, op, res) if db is not None else None
    details = (op.error or {}).get("details") or {}
    return {"operation_id": str(op.id), "root_operation_id": str(root_of(op)), "parent_operation_id": (op.request or {}).get("parent_op_id"),
            # K16: whether the result is complete and each required dimension that applies as recorded — settled (pass,
            # fail …) or pending with why — so the agent states what is settled (formal_artifact: the saved STEP) and
            # never reads a check still to come as a blocker
            "result_state": {"status": state["status"], "summary": state["summary"]["lines"], "complete": state["complete"],
                             "dimensions": {n: {k: v for k, v in d.items() if k != "required"} for n, d in state["dimensions"].items()
                                            if d.get("required") and d["state"] != "not_applicable"},
                             # AC01: kept candidates apart from formal revisions (no formal revision is not "no STEP")
                             **({"candidates": state["candidates"]} if state.get("candidates") else {}),
                             # WP01 C05: the deterministic asset ledger — the only source of what this revision has — and
                             # (C04) an earlier delivery as history, for the deterministic receipt
                             **({"asset_ledger": state["asset_ledger"]} if state.get("asset_ledger") else {}),
                             **({"history": state["history"]} if state.get("history") else {})} if state else None,
            "kind": op.kind, "status": op.status, "outcome": outcome, "part_id": str(op.part_id) if op.part_id else None,
            "task_id": str(op.task_id) if op.task_id else None, "revision_id": rev,
            "revision_label": card.get("version_label") if card.get("object_type") == "part_model" else (model or {}).get("label"),
            "base_revision_id": base or res.get("base_revision_id"), "generation": op.generation,
            "latest_event_id": (res.get("completion_event") or {}).get("event_id"),
            "event_seq": (res.get("completion_event") or {}).get("event_seq"),
            "plan_hash": res.get("plan_hash"), "base_version_id": res.get("base_version_id"),
            "workflow_id": application.get("workflow_id") or res.get("workflow_id"),
            "document_id": res.get("document_id"), "drawing_document_version_id": res.get("drawing_document_version_id"),
            "spec_version_id": res.get("spec_version_id"), "spec": res.get("spec"), "assembly": assembly, "chain": res.get("chain"),
            # the recovery its card and continue_operation read (AC09: a crash-closed step's Continue)
            "recovery": (asst.recovery_of(op.error, details.get("failed_node")) or {}).get("recovery") or details.get("recovery"),
            "application": application or None, "output_status": res.get("output_status"),
            "result_refs": [i["ref"] for i in result_items if i.get("ref")],
            # WP01 C02: outputs of an earlier attempt or bound to another revision — history, never this result
            "history_refs": [{**i["ref"], "bound_revision_id": i.get("bound_revision_id"), "attempt": i.get("attempt")}
                             for i in listed if i.get("current") is False and i.get("ref")],
            "check_status": (model or {}).get("check_status"),
            "drawing_ids": [card["version_id"]] if card.get("object_type") == "part_drawing" else
                           [str(d.get("drawing_id")) for d in res.get("drawings") or [] if isinstance(d, dict) and d.get("drawing_id")],
            "error": _error_brief(op.error),
            "question": {"kind": q.get("kind"), "questions": list(q.get("questions") or [])} if q else None}


def _error_brief(err: Any) -> dict | None:
    """A sub-agent's failure as the main agent sees it: code, message, the failed check items of its report (what the
    person has to fix, e.g. a dimension the drawing lacks) — else, for a design failure, what the design got wrong —
    and the questions / unsupported requests / part changes it raised, at most five each."""
    if not isinstance(err, dict):
        return None
    report = (err.get("details") or {}).get("report") if isinstance(err.get("details"), dict) else None
    items = [str(i.get("message")) for i in (report or {}).get("items") or [] if isinstance(i, dict) and i.get("status") == "failed" and i.get("message")]
    if not items and err.get("code") in DESIGN_FEEDBACK_CODES:  # AC12: design_invalid / invalid_design_plan items
        items = failure_items(err)
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    # A needs_input / unsupported / part_change_required failure is only actionable with what it asked, refused or needs first.
    asked = {k: [str(q) for q in details[k]][:5] for k in ("questions", "unsupported") if isinstance(details.get(k), list) and details[k]}
    if isinstance(details.get("part_changes"), list) and details["part_changes"]:
        asked["part_changes"] = details["part_changes"][:5]
    # F-P1: the provider's code of an ai_unavailable whose message is the provider's (no ``detail`` of its own), so the
    # notice's requester copy (``assistant.message_out``) is answered by that code
    reason = details.get("reason") if isinstance(details.get("reason"), str) and "detail" not in details else None
    return {"code": err.get("code"), "message": err.get("message"), **({"reason": reason} if reason else {}),
            **({"problems": items[:5]} if items else {}), **asked}


def queue_wake(db: Session, op: AiOperation) -> None:
    """Commit the immutable event with the child result; delivery happens after commit."""
    from . import operation_events

    if op.status in asst.TERMINAL and (op.request or {}).get("parent_op_id"):
        operation_events.emit(db, op)


def drain_wake(db: Session) -> None:
    """Compatibility entry point for the dedicated consumer (a fresh transaction only)."""
    from . import operation_events

    operation_events.drain(db)


def _turn_in(db: Session, conversation_id: uuid.UUID, statuses: tuple[str, ...], *, other_than: uuid.UUID | None = None) -> uuid.UUID | None:
    """A turn of the conversation in one of ``statuses`` (other than ``other_than``)."""
    q = select(AiOperation.id).where(AiOperation.conversation_id == conversation_id, AiOperation.status.in_(statuses), *_turn_filter())
    if other_than is not None:
        q = q.where(AiOperation.id != other_than)
    return db.scalar(q.limit(1))


def _turn_of(db: Session, conversation_id: uuid.UUID, crid: uuid.UUID) -> AiOperation | None:
    return db.scalar(select(AiOperation).where(AiOperation.conversation_id == conversation_id, AiOperation.client_request_id == crid))


def _queue_turn(db: Session, conv: AiConversation, root: AiOperation, trigger: dict, crid: uuid.UUID) -> AiOperation:
    """The next turn of a chain (pending; the worker runs it): the root request's words and context, the conversation's
    task now, recorded with the root's message. The caller holds the conversation lock and checked ``crid`` is new."""
    if task_stopped(db, root):
        raise conflict("turn_stopped", "the task was stopped; no automatic continuation is queued")
    rreq = root.request or {}
    task_id = conv.task_id or _uuid(rreq.get("task_id"))
    req = {**{k: rreq.get(k) for k in _CARRIED}, "operation": "ask", "task_id": str(task_id) if task_id else None,
           "client_request_id": str(crid), "runtime": RUNTIME, "root_op_id": str(root.id), "trigger": trigger}
    req['design_ref'] = ((root.result or {}).get('design_plan_state') or {}).get('current_ref')
    user, msg = db.get(User, root.user_id), db.get(AiMessage, root.message_id)
    assert user is not None and msg is not None
    conv.last_activity_at = _now()
    return asst._create_operation(db, user, conv, msg, kind="ask", request=req, task_id=task_id, client_request_id=crid)


def follow_children() -> int:
    """Synchronize domains, commit, then deliver outbox events in a separate transaction."""
    from ..models import OutboxEvent
    from . import operation_events

    try:
        with session_scope() as db:
            touched: set[uuid.UUID] = set()
            emitted = select(OutboxEvent.id).where(OutboxEvent.ai_operation_id == AiOperation.id,
                OutboxEvent.ai_generation == AiOperation.generation, OutboxEvent.ai_phase == "terminal").exists()
            ops = db.scalars(select(AiOperation).where(AiOperation.request.has_key("parent_op_id"),
                or_(AiOperation.status.in_(asst.ACTIVE), ~emitted)).order_by(AiOperation.id)).all()
            for op in ops:
                if op.status in asst.ACTIVE:
                    asst.sync_operation(db, op, defer=touched)
                elif op.status in asst.TERMINAL:
                    queue_wake(db, op)
            asst._touch_conversations(db, touched)
            count = len(ops)
        with session_scope() as db:
            count += operation_events.drain(db)
        return count
    except Exception:  # noqa: BLE001 - the worker loop must go on
        log.exception("following sub-agents failed")
        return 0


def sync_turn(db: Session, op: AiOperation, *, defer: set[uuid.UUID] | None = None) -> AiOperation:
    """``sync_operation`` of a turn (it has no run): a pending turn older than STALE_PENDING or a running one whose steps
    stopped moving for TURN_STALE was interrupted; a turn waiting for a confirmation waits. The age is checked again under
    the lock (a turn the worker has just claimed is live)."""
    def stale(o: AiOperation) -> bool:
        limit, stamp = {"pending": (TURN_QUEUE_STALE, o.created_at), "running": (TURN_STALE, o.updated_at)}.get(o.status, (None, None))
        return limit is not None and stamp is not None and stamp < _now() - limit

    if not stale(op):
        return op
    op = asst._lock_op(db, op.id)
    if stale(op):
        error = {"code": "interrupted", "message": "the main agent's turn was interrupted; send the request again", "details": {}}
        _receipt(db, op.id, error)  # AC02: its completions' receipt, as on every other close without an answer
        op.status, op.error = "failed", error
        asst._on_terminal(db, op, defer=defer)
    return op


# --- turn actions: cancel, confirm, undo (decisions 7, 10; design §2.4) ---------------------------------------------


def cancel_turn(db: Session, user: User, op: AiOperation) -> AiOperation:
    """Fence the frozen task, then cancel its active members in separate short transactions.

    A successful handoff is history, not proof that its task finished. The durable root
    fence serializes with child creation, wake delivery and claim under the conversation
    lock. Do not hold it while acquiring descendant/run locks: workers use operation ->
    conversation, and the event consumer uses conversation -> outbox.
    """
    selected_id = op.id
    ancestors = _task_ancestry(db, op)
    if not ancestors:
        raise conflict("operation_scope_mismatch", "the task ancestry is not available in this operation's scope")
    root = asst._lock_op(db, ancestors[-1].id)
    if (root.conversation_id, root.project_id, root.user_id) != (op.conversation_id, op.project_id, op.user_id):
        raise conflict("operation_scope_mismatch", "the task root does not belong to this operation")
    from . import design_plans
    asst.require_open(asst.lock_conversation(db, root.conversation_id))
    root.result = {**(root.result or {}), "task_stop": (root.result or {}).get("task_stop") or {
        "operation_id": str(selected_id), "requested_by": str(user.id), "requested_at": _now().isoformat()}}
    design_plans.close(root)
    if root.status in asst.ACTIVE:
        _close_waiting(root, "superseded")
        root.status, root.question = "cancelled", None
        asst._on_terminal(db, root)
    rows = list(db.scalars(select(AiOperation).where(AiOperation.conversation_id == root.conversation_id,
                AiOperation.project_id == root.project_id, AiOperation.user_id == root.user_id)))
    members = {root.id}
    # Legacy children may have only parent_op_id. Never absorb an independent human
    # request or a different explicit root through its trigger/reference to prior work.
    while True:
        added = {row.id for row in rows if (row.id == root.id or
            ((row.request or {}).get("trigger") or {}).get("type") != "request") and (root_of(row) == root.id or (
            not (row.request or {}).get("root_op_id")
            and ((row.request or {}).get("trigger") or {}).get("type") != "request"
            and (_uuid((row.request or {}).get("parent_op_id")) in members
                 or _uuid(((row.request or {}).get("trigger") or {}).get("operation_id")) in members)))}
        if added <= members:
            break
        members |= added
    db.commit()
    from ..api.workflows import cancel as cancel_run

    for oid in sorted(members - {root.id}, key=str):
        child = asst._lock_op(db, oid)
        if child.status not in asst.ACTIVE:
            db.commit()
            continue
        run_id = child.run_id
        db.commit()
        if run_id is not None:
            try:
                cancel_run(run_id, user, db)
            except AppError as exc:
                db.rollback()
                if exc.code != "run_finished":
                    raise
        child = asst._lock_op(db, oid)
        if child.status in asst.ACTIVE:
            child = asst.sync_operation(db, child)
            if child.status in asst.ACTIVE:
                _close_waiting(child, "superseded")
                child.status, child.question = "cancelled", None
                asst._on_terminal(db, child)
        db.commit()
    _record_request_end(db, root.id)
    out = db.get(AiOperation, selected_id, populate_existing=True)
    assert out is not None
    return out


def _record_request_end(db: Session, turn_id: uuid.UUID) -> None:
    """K16 at a request end that records no part-path scope check (its last turn failed, its task was stopped; the reply
    path records one: :func:`_finish`): once nothing of the request goes on, store again the state of each of its part
    results as :func:`app.services.orchestration.record_part_scope_check` does, so their scope reads ``not_checked``,
    never ``pending`` (``request_running``) for ever. Commits; a problem is logged and changes nothing else."""
    from . import result_state
    from .scope import request_ops

    try:
        got = request_ops(db, db.get(AiOperation, turn_id))
        for o in sorted(got[1] if got else [], key=lambda o: str(o.id)):
            card = (o.result or {}).get("cad_result") if isinstance(o.result, dict) else None
            if isinstance(card, dict) and card.get("object_type") == "part_model":
                result_state.record(db, asst._lock_op(db, o.id))
        db.commit()
    except Exception:  # noqa: BLE001 - bookkeeping: the request's outcome stands
        db.rollback()
        log.exception("result states of the request of turn %s were not refreshed", turn_id)


def _steps(op: AiOperation) -> list[dict]:
    return [dict(s) for s in (op.result or {}).get("steps") or [] if isinstance(s, dict)]


def _put_step(op: AiOperation, step: dict) -> None:
    steps = [s for s in _steps(op) if s.get("index") != step["index"]] + [step]
    op.result = {**(op.result or {}), "steps": sorted(steps, key=lambda s: s["index"])}


def _ctx(op: AiOperation, step: int, limit_chars: int = tools.RESULT_CHARS_MAX) -> tools.ToolContext:
    return tools.ToolContext(turn_id=op.id, step=step, user_id=op.user_id, project_id=op.project_id, conversation_id=op.conversation_id,
                             limit_chars=limit_chars)


def confirm(db: Session, user: User, operation_id: uuid.UUID, accept: bool) -> AiOperation:
    """POST /ai/operations/{id}/confirm. Accept: the waiting step's tool runs now (same function, same user), the turn
    succeeds and the next turn is queued (``uuid5(turn, "confirm:<step>")``). Decline: the step is declined, the turn
    succeeds and a notice says so — no model call. 409 not_waiting for a turn that never waited; a decided confirmation
    returns the turn as it is (replay-safe: the step runs at most once). Commits."""
    op, conv, _ = asst.load_operation(db, user, operation_id)
    asst.require_open(conv)
    require_enabled(op)
    op = asst._lock_op(db, op.id)
    q = op.question if isinstance(op.question, dict) else {}
    if op.status != "waiting_input" or q.get("kind") != "confirm":
        if is_turn(op) and any(s.get("decision") for s in _steps(op)):
            db.commit()
            return op
        raise conflict("not_waiting", "this request is not waiting for a confirmation", status=op.status)
    index = int(q.get("step") or 0)
    step = next((s for s in _steps(op) if s.get("index") == index), None)
    if step is None:
        raise conflict("not_waiting", "the step to confirm is missing", status=op.status)
    step.update(decision="accepted" if accept else "declined")
    op.question = None
    if not accept:
        step.update(status="declined", finished_at=_now().isoformat())
        _put_step(op, step)
        op.status = "succeeded"
        asst._on_terminal(db, op)
        conv = asst.lock_conversation(db, op.conversation_id)
        asst._append(db, conv, role="assistant", kind="notice", operation_id=op.id,
                     payload={"event": "confirmation_declined", "operation_id": str(op.id), "step": index, "tool": step.get("tool")})
        db.commit()
        return op
    if _turn_in(db, op.conversation_id, ("pending", "running"), other_than=op.id) is not None:
        raise conflict("agent_busy", "the main agent is working on this conversation; confirm when it has finished")
    step.update(status="running", started_at=_now().isoformat())
    _put_step(op, step)
    op.status = "running"  # one active turn: the worker claims nothing else of this conversation meanwhile
    db.commit()
    with team_prompt.team_scope((op.request or {}).get("team_snapshot")), call_identity.scope(call_identity_of(op)):
        res = tools.run_tool(str(step["tool"]), q.get("args") or {}, _ctx(op, index))
    op = asst._lock_op(db, op.id)
    _put_step(op, _finished(step, res))
    if op.status == "running":
        op.status = "succeeded"
        asst._on_terminal(db, op)
        root = db.get(AiOperation, root_of(op))
        conv = asst.lock_conversation(db, op.conversation_id)
        crid = uuid.uuid5(op.id, f"confirm:{index}")
        if root is not None and conv.archived_at is None and _turn_of(db, conv.id, crid) is None:
            _queue_turn(db, conv, root, {"type": "confirmed", "operation_id": str(op.id), "step": index}, crid)
    db.commit()
    return op


def undo(db: Session, user: User, operation_id: uuid.UUID, index: int) -> AiOperation:
    """POST /ai/operations/{id}/steps/{index}/undo (design §2.4): the step's reverse action with that action's own
    permission (draft discarded, part archived, task cancelled with its runs, sub-agent stopped while active); the step
    becomes ``undone``. Finished versions are never deleted. 409 not_undoable otherwise; an undone step returns as is.
    Commits."""
    op, conv, _ = asst.load_operation(db, user, operation_id)
    asst.require_open(conv)
    step = next((s for s in _steps(op) if s.get("index") == index), None) if is_turn(op) else None
    if step is not None and step.get("status") == "undone":
        return op
    u = tools.UNDO.get(str((step or {}).get("tool")))
    oid = _uuid(((step or {}).get("refs") or {}).get(u.ref)) if u is not None else None
    target = db.get(u.model, oid) if u is not None and oid is not None else None
    if step is None or u is None or step.get("status") != "ok" or target is None or not u.can(db, target):
        raise conflict("not_undoable", "this step cannot be undone (now)", step=index)
    u.run(db, user, target)
    op = asst._lock_op(db, op.id)
    _put_step(op, {**step, "status": "undone", "undone_at": _now().isoformat()})
    from . import outcomes

    outcomes.event(db, "undo", source=("ai_operations", op.id), generation=op.generation, actor=user,
                   ref={"generation": op.generation, "step": index, "tool": str(step.get("tool"))},
                   dedupe_key=f"undo:{op.id}:step:{index}")  # scoring E1: the turn's outcome (the child's own undo is its own event)
    asst._touch_conversations(db, {op.conversation_id})
    db.commit()
    return op


# --- output -------------------------------------------------------------------------------------------------------


def undoable(db: Session, ops: list[AiOperation]) -> dict[uuid.UUID, set[int]]:
    """turn id → indexes of its steps that can be undone now (one read per object type); a step of a tool whose
    feature is off is not (:func:`tools.tool_enabled`)."""
    wanted: dict[type, set[uuid.UUID]] = {}
    pending: list[tuple[uuid.UUID, int, Any, uuid.UUID]] = []
    for op in ops:
        if not is_turn(op):
            continue
        for s in _steps(op):
            u = tools.UNDO.get(str(s.get("tool"))) if tools.tool_enabled(str(s.get("tool"))) else None
            oid = _uuid((s.get("refs") or {}).get(u.ref)) if u is not None and s.get("status") == "ok" else None
            if u is not None and oid is not None:
                wanted.setdefault(u.model, set()).add(oid)
                pending.append((op.id, int(s["index"]), u, oid))
    rows = {(m, r.id): r for m, ids in wanted.items() for r in db.scalars(select(m).where(m.id.in_(ids))).all()}
    out: dict[uuid.UUID, set[int]] = {}
    for op_id, index, u, oid in pending:
        row = rows.get((u.model, oid))
        if row is not None and u.can(db, row):
            if isinstance(row, AiOperation):
                from .cad_results import result_out as cad_result_out

                card = cad_result_out(db, row).get("cad_result")
                if card and not (card.get("undo") or {}).get("eligible"):
                    continue
                if not card and row.status == "cancelled":
                    continue
            out.setdefault(op_id, set()).add(index)
    return out


def result_out(op: AiOperation, undo_now: set[int] | None) -> Any:
    """An operation's result as returned; a turn's steps carry ``undo`` (the step can be undone now). The request's
    activity marker (:func:`activity`) is not returned: the request clock shows it as ``timing.activity``."""
    if not isinstance(op.result, dict):
        return op.result
    result = {k: v for k, v in op.result.items() if k != "activity"}
    if not result and op.result:  # only the marker: no result yet
        return None
    if is_turn(op):
        result["steps"] = [{**s, "undo": s.get("index") in (undo_now or set())} for s in _steps(op)]
    return result


def _step_refs(ops: list[AiOperation], tool: str, key: str) -> list[uuid.UUID]:
    found = [_uuid((s.get("refs") or {}).get(key)) for o in ops if is_turn(o) for s in _steps(o) if s.get("tool") == tool and s.get("status") == "ok"]
    return list(dict.fromkeys(f for f in found if f is not None))


def work_out(db: Session, conv: AiConversation, ops: list[AiOperation]) -> dict:
    """``detail.work``: what the main agent made in this conversation — its drafts, and the tasks and parts of its steps."""
    from .ai_drafts import draft_out

    drafts = db.scalars(select(AiTaskDraft).where(AiTaskDraft.conversation_id == conv.id).order_by(AiTaskDraft.created_at, AiTaskDraft.id)).all()
    task_ids, part_ids = _step_refs(ops, "create_task", "task_id"), _step_refs(ops, "create_part", "part_id")
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(task_ids))).all()} if task_ids else {}
    parts = {p.id: p for p in db.scalars(select(Part).where(Part.id.in_(part_ids))).all()} if part_ids else {}
    receipts = [r for op in ops if is_turn(op) for r in ((op.result or {}).get("manufacturing_receipts") or {}).values()]
    plans, quotes = {}, {}
    for receipt in receipts:
        data = receipt.get("data") or {}
        refs = data.get("refs") or {}
        common = {"asset_version_id": refs.get("asset_version_id"), "title": data.get("title") or ""}
        if receipt.get("tool") == "create_process_plan":
            plans[refs["process_plan_id"]] = {**common, "id": refs["process_plan_id"], "revision_id": refs.get("revision_id"),
                                             "priceable": data.get("priceable")}
        if receipt.get("tool") == "create_quote":
            quotes[refs["quote_id"]] = {**common, "id": refs["quote_id"], "process_plan_id": refs["process_plan_id"]}
    return {"drafts": [draft_out(d) for d in drafts],
            "tasks": [{"id": str(t.id), "number": t.number, "title": t.title, "status": t.status} for i in task_ids if (t := tasks.get(i))],
            "parts": [{"id": str(p.id), "number": p.number, "name": p.name} for i in part_ids if (p := parts.get(i))],
            "process_plans": list(plans.values()), "quotes": list(quotes.values()),
            "assumptions": [a for op in ops if is_turn(op) for a in (op.result or {}).get("assumptions") or []]}


def work_state(db: Session, conv: AiConversation, current: uuid.UUID) -> dict:
    """The conversation's work as plain data, for the planner and the ``<work>`` block: every turn with its steps, the
    drafts, the parts and tasks the main agent made, the sub-agents in brief, and the conversation's current design.
    ``recovering`` (task 11-26-ai-assembly-p0, design §5.5): the design failure this request recovers, from its root's
    ``recovery`` (``{operation_id, code, problems}``; absent otherwise). ``current_design.answers_of_this_request``
    (R17-12): the typed design answers this request sent to that version (``{field_path, label, value, unit}``), so its
    first write can be their revision."""
    from . import design_answers, design_plans
    from .design_validation import recovery_feedback

    ops = list(db.scalars(select(AiOperation).where(AiOperation.conversation_id == conv.id).order_by(AiOperation.created_at, AiOperation.id)).all())
    made = work_out(db, conv, ops)

    def turn(o: AiOperation) -> dict:
        req = o.request or {}
        target = req.get("target") or {}
        return {"id": str(o.id), "root_id": str(root_of(o)), "trigger": ((req.get("trigger") or {}).get("type") or "request"),
                "retry_of": str(o.retry_of) if o.retry_of else None,
                "text": req.get("text") or "", "target_part_id": (target.get("part_id") or target.get("object_id")) if target.get("kind") == "part"
                else target.get("part_id") if target.get("kind") == "run" else None,
                "target_revision_id": target.get("object_id") if target.get("kind") in ("part_revision", "cad_selection") else None,
                "steps": [{k: s.get(k) for k in ("index", "tool", "status", "error")} | {"refs": s.get("refs") or {}} for s in _steps(o)]}

    root_id = next((root_of(o) for o in ops if o.id == current), current)
    latest = design_plans.current_version(db, conv.id)
    root_req = next(((o.request or {}) for o in ops if o.id == root_id), {})
    recovering = ({"operation_id": str(root_req["recovery"].get("of_operation")), "code": feedback.get("code"),
                   "problems": list(feedback.get("items") or [])} if (feedback := recovery_feedback(root_req)) else None)
    current_design = design_plans.brief(latest) if latest is not None and latest.root_operation_id != root_id else None
    if current_design is not None and design_answers.answered_version(root_req) == latest.id:
        current_design["answers_of_this_request"] = [{k: o.get(k) for k in ("field_path", "label", "value", "unit")}
                                                     for o in root_req["design_answers"].get("overrides") or []]
    return {**made, "current": str(current), "turns": [turn(o) for o in ops if is_turn(o)],
            **({"recovering": recovering} if recovering is not None else {}),
            "sub_agents": [child_brief(o) for o in ops if (o.request or {}).get("parent_op_id")],
            # its summary without the keys only the person's surfaces read (task 11-27-ux-first-minutes, design §6.3)
            "design_plan": design_plans.work_view(next(((root.result or {}).get('design_plan') for o in ops if o.id == current
                                                        for root in ops if root.id == root_of(o)), None)),
            # K15: what the request's declared scope delivers (its own words, and each earlier request's stored decision)
            "deliverables": next((((root.request or {}).get("scope") or {}).get("deliverables") for root in ops if root.id == root_id), None),
            # An earlier request's design stays the conversation's current design until a new version supersedes it.
            "current_design": current_design}


# --- running a turn (decision 3) ----------------------------------------------------------------------------------


def _recorded_args(args: dict) -> dict:
    """Step arguments as the timeline keeps them: a large structured value (an authored design) by size and digest."""
    from ..ai.harness.base import MAX_ARG_CHARS, safe_args

    out = {}
    for key, value in safe_args(args).items():
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str) if isinstance(value, (dict, list)) else ""
        out[key] = ({"omitted_chars": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}
                    if len(text) > MAX_ARG_CHARS else value)
    return out


def _new_step(index: int, name: str, args: dict) -> dict:
    return {"index": index, "tool": name, "title": tools.step_title(name, args), "args": _recorded_args(args), "status": "running",
            "message": "", "refs": {}, "started_at": _now().isoformat(), "finished_at": None}


def _finished(step: dict, res: evidence.EvidenceResult) -> dict:
    data = res.data if isinstance(res.data, dict) else {}
    out = {**step, "status": "ok" if res.ok else "failed", "message": clip(res.message, 500), "refs": dict(data.get("refs") or step.get("refs") or {}),
           "title": str(data.get("title") or step.get("title") or ""), "finished_at": _now().isoformat()}
    if not res.ok:
        out["error"] = {"code": (res.error or {}).get("code") or "failed", "message": clip(str((res.error or {}).get("message") or res.message), 500)}
        if (res.error or {}).get("details"):  # the exact repairable problems the Agent saw, kept for review
            details = res.error['details']
            if out['error']['code'] == 'invalid_design_plan' and isinstance(details, dict):
                from ..ai.design_agent import bounded_validation_issues

                details = {'problems': clip(str(details.get('problems') or ''), 3000),
                           **({'issues': bounded_validation_issues(details['issues'])}
                              if isinstance(details.get('issues'), list) and details['issues'] else {}),
                           **({key: details[key] for key in ('issues_truncated', 'issues_omitted') if key in details})}
                out['error']['details'] = json.dumps(details, ensure_ascii=False, separators=(',', ':'), default=str)
            else:
                out["error"]["details"] = clip(json.dumps(details, ensure_ascii=False, default=str), 3000)
    if isinstance(data.get("evidence"), dict):
        out["evidence"] = {k: data["evidence"][k] for k in ("kind", "id", "title", "page", "pages", "count")
                           if data["evidence"].get(k) is not None}
    return out


def _save_step(turn_id: uuid.UUID, step: dict) -> None:
    """One step in its own short transaction (the conversation's polling shows it at once)."""
    with session_scope() as db:
        _put_step(asst._lock_op(db, turn_id), step)


def _status_of(turn_id: uuid.UUID) -> tuple[str | None, str]:
    """(turn status, conversation autonomy) now."""
    with session_scope() as db:
        op = db.get(AiOperation, turn_id)
        conv = db.get(AiConversation, op.conversation_id) if op is not None else None
        preferences = ((op.request or {}).get("preferences_snapshot") or {}) if op else {}
        return ("cancelled" if op is not None and task_stopped(db, op) else op.status if op is not None else None), (preferences.get("ai_autonomy") or
                                                        (conv.autonomy if conv is not None else "step"))


def _scope_refusal(turn_id: uuid.UUID, name: str, args: dict | None) -> evidence.EvidenceResult | None:
    """The scope gate's refusal of a scoped write tool (:func:`app.services.scope.require`), and the route gate's of a
    request with typed design answers (:func:`app.services.design_answers.require_route`, R17-12, on the step's own
    ``args``, so an adopted request's ``create_assembly`` naming another source is refused too), checked before its step
    is put to the person; None when both pass (the tool checks them again when it runs)."""
    from . import design_answers, scope

    try:
        with session_scope() as db:
            turn = db.get(AiOperation, turn_id)
            if name in scope.SCOPED_TOOLS:
                scope.require(db, turn)
            design_answers.require_route(db, turn, name, dict(args or {}))
    except AppError as exc:
        return evidence.EvidenceResult(ok=False, tool=name, message=exc.message, error={
            "code": exc.code, "message": exc.message, **({"details": exc.details} if exc.details else {})})
    return None


def _assembly_handoff(db: Session, op: AiOperation, *, expected_child: uuid.UUID | None = None) -> tuple[AiOperation, OrchestratorReply] | None:
    """Finish only a verified assembly workflow started by this turn, never an unexecuted tool claim or an old child.

    The workflow owns its dependent modeling/drawing steps and wakes the main agent with its actual result. A final
    model summary adds no work. Recheck this proof when saving the reply; cancellation/failure can win meanwhile.
    """
    steps = _steps(op)
    if op.status != "running" or op.error or op.question or not steps or any(s.get("status") != "ok" for s in steps):
        return None
    step = steps[-1]
    child_id = _uuid((step.get("refs") or {}).get("operation_id"))
    if step.get("tool") != "create_assembly" or child_id is None or (expected_child and child_id != expected_child):
        return None
    child = db.get(AiOperation, child_id)
    conv = db.get(AiConversation, op.conversation_id)
    root = db.get(AiOperation, root_of(op))
    if child is None or conv is None or conv.archived_at is not None or root is None or task_stopped(db, op):
        return None
    req = child.request or {}
    if (child.kind != "assembly_create" or child.run_id is None or child.error
            or child.status not in ("running", "succeeded")
            or child.conversation_id != op.conversation_id or child.project_id != op.project_id or child.user_id != op.user_id
            or req.get("parent_op_id") != str(op.id) or req.get("root_op_id") != str(root_of(op))
            or req.get("spawned_by") != {"operation_id": str(op.id), "step": step["index"]}
            or child.client_request_id != uuid.uuid5(op.id, f"step:{step['index']}")):
        return None
    zh = tools._zh((op.request or {}).get("text") or "")
    if child.status == "running":
        message = ("装配子任务已启动，仍在运行。生成结果和校验状态会显示在任务卡片中。" if zh else
                   "The assembly task has started and is still running. Generated results and check status will appear in its card.")
    else:
        message = ("装配子任务已结束，请查看任务卡片中的实际生成结果和校验状态。" if zh else
                   "The assembly task has finished. See its card for the actual generated results and check status.")
    return child, OrchestratorReply(message=message)


class TurnControl:
    """``AttemptControl`` of one turn (like ``assistant_tools.AskControl``): deadline, model-request and tool-call limits,
    the turn's own status (a stopped turn stops before its next step). Every tool call is a step written before and after
    it runs; a write tool the conversation's autonomy asks about waits for the person instead (``waiting_confirm``; the
    agent is told to end its turn and every later write tool answers ``awaiting_confirmation``). Model calls are recorded
    on the turn at once."""

    def __init__(self, turn: AiOperation, *, limit_chars: int = tools.RESULT_CHARS_MAX, deadline: float | None = None) -> None:
        self.turn = turn
        self.limit_chars = limit_chars
        self.stop_reason: str | None = None
        self.deadline = min(time.monotonic() + MAX_DURATION_S, deadline) if deadline is not None else time.monotonic() + MAX_DURATION_S
        self.next_index = max((int(s["index"]) for s in _steps(turn)), default=-1) + 1
        self.calls = 0
        self.tool_count = 0
        self.question: dict | None = None
        self.handoff_operation_id: uuid.UUID | None = None
        self.tool_failed = False
        self._lock = threading.Lock()

    def handoff_reply(self) -> dict | None:
        """Optional tool-agent callback before its next model request; no new execution budget is consumed."""
        if self.question is not None or self.tool_failed:
            return None
        with session_scope() as db:
            op = db.get(AiOperation, self.turn.id)
            handoff = _assembly_handoff(db, op) if op is not None else None
            if handoff is None:
                return None
            child, reply = handoff
            self.handoff_operation_id = child.id
            return reply.model_dump(mode="json")

    def alive(self) -> bool:
        status, _ = _status_of(self.turn.id)
        if status != "running":
            self.stop_reason = "cancelled"
        elif time.monotonic() >= self.deadline:
            self.stop_reason = "timeout"
        elif self.calls > MAX_STEPS:
            self.stop_reason = "max_steps"
        elif self.tool_count > MAX_TOOL_CALLS:
            self.stop_reason = "max_tool_calls"
        else:
            self.stop_reason = None
        return self.stop_reason is None

    def call_tool(self, name: str, args: dict[str, Any]) -> evidence.EvidenceResult:
        # Tool callbacks may run on framework worker threads; inherit the saved turn explicitly.
        with team_prompt.team_scope((self.turn.request or {}).get("team_snapshot")), call_identity.scope(call_identity_of(self.turn)):
            return self._call_tool(name, args)

    def _call_tool(self, name: str, args: dict[str, Any]) -> evidence.EvidenceResult:
        if not self.alive():
            raise AttemptStopped(self.stop_reason)
        if name in tools.TOOL_FEATURES and not features.enabled(tools.TOOL_FEATURES[name]):
            # Run the normal permission-first refusal before creating any confirmation request.
            self.tool_failed = True
            return tools.run_tool(name, args, _ctx(self.turn, self.next_index, self.limit_chars))
        spec = ORCHESTRATOR_TOOL_SPECS.get(name)
        writes = spec is not None and not spec.read_only
        if writes and (self.turn.request or {}).get("read_only"):
            self.tool_failed = True
            return tools.run_tool(name, args, _ctx(self.turn, self.next_index, self.limit_chars))
        with self._lock:
            self.tool_count += 1
            if writes and self.question is not None:
                if self.question.get('kind') == 'design_choice':
                    return evidence.fail(name, 'awaiting_design_choice', 'the saved design awaits the person\'s choice; end this turn')
                return evidence.fail(name, "awaiting_confirmation", "a step is waiting for the person's confirmation; end the turn with a "
                                                                   "short reply")
            index, self.next_index = self.next_index, self.next_index + 1
        step = _new_step(index, name, args or {})
        if writes and tools.needs_confirm(name, _status_of(self.turn.id)[1]):
            # IS-R01: the scope gate first, so the person never confirms a step the gate then refuses
            if (refused := _scope_refusal(self.turn.id, name, args)) is not None:
                self.tool_failed = True
                _save_step(self.turn.id, _finished(step, refused))
                return refused
            question = tools.confirm_question(name, dict(args or {}), _ctx(self.turn, index, self.limit_chars))
            with self._lock:
                self.question = question
            _save_step(self.turn.id, {**step, "status": "waiting_confirm", "title": question["title"] or step["title"]})
            return evidence.EvidenceResult(ok=False, tool=name, message="this step waits for the person's confirmation in the conversation; "
                                           "end the turn with one short sentence", error={"code": "confirmation_required", "message": question["summary"]})
        _save_step(self.turn.id, step)
        if name in ('plan_design', 'extract_spec'):
            # Synchronous planning and extraction share this already-running turn's deadline.
            with call_retry.deadline_scope(self.deadline):
                res = tools.run_tool(name, args, _ctx(self.turn, index, self.limit_chars))
        else:
            res = tools.run_tool(name, args, _ctx(self.turn, index, self.limit_chars))
        if not res.ok:
            self.tool_failed = True
        finished = _finished(step, res)
        design_question = res.data.get('design_question') if isinstance(res.data, dict) else None
        if res.ok and isinstance(design_question, dict) and design_question.get('kind') == 'design_choice':
            with self._lock:
                self.question = design_question
            finished['status'] = 'waiting_design'
        _save_step(self.turn.id, finished)
        return res

    def record_model_call(self, call: Any) -> str | None:
        from . import ai as ai_svc

        with session_scope() as db:
            rows = ai_svc.record_calls(db, [call], None, ai_operation_id=self.turn.id)
            db.flush()
            call_id = str(rows[0].id)
        with self._lock:
            if call_retry.counts_as_step(call):  # a resent try is the same model request
                self.calls += 1
        return call_id

    def emit(self, event: HarnessEvent) -> None:  # the steps are the turn's timeline
        return None


def run_next_turn() -> bool:
    """Worker: claim the oldest pending turn of a conversation with no running turn (``FOR UPDATE SKIP LOCKED`` on the turn
    and its conversation) and run it to its end; False when there is none. Never raises."""
    try:
        with session_scope() as db:
            turn_id = _claim(db)
    except Exception:  # noqa: BLE001
        log.exception("claiming a main-agent turn failed")
        return False
    if turn_id is None:
        return False
    try:
        _run(turn_id)
    except ProviderError as exc:
        _fail(turn_id, {"code": "ai_unavailable", "message": exc.message,
                        "details": {"reason": exc.code, "retryable": exc.retryable}})
    except AppError as exc:
        _fail(turn_id, {"code": exc.code, "message": exc.message, "details": exc.details or {}})
    except Exception:  # noqa: BLE001
        log.exception("main-agent turn %s failed", turn_id)
        _fail(turn_id, {"code": "internal_error", "message": "the main agent's turn failed unexpectedly", "details": {}})
    return True


def _fail(turn_id: uuid.UUID, error: dict) -> None:
    with session_scope() as db:
        _receipt(db, turn_id, error)
        asst._fail(db, turn_id, error)
        _record_request_end(db, turn_id)


def _receipt(db: Session, turn_id: uuid.UUID, error: dict) -> None:
    """AC02: a turn that ends without its answer while it carried completions (its context was refused, its model was
    unavailable or gave no reply, its worker stopped) leaves their deterministic receipt as its answer
    (``completion_context.receipt``), so the conversation never stops at "started": identity, outcome, formal results,
    kept candidates and failure from the frozen events, the candidates' availability and the legal next steps read now —
    a summary-only retry (``retry(summary_only=True)``: read-only, no CAD, model, assembly or budget change) unless a
    retry is refused the same way (``completion_context.retry_repeats``), and each available candidate's download; never
    a Continue. ``result["receipt"]`` marks the turn. Nothing for a turn without completions or of a stopped task."""
    from . import completion_context, operation_events, result_state

    op = asst._lock_op(db, turn_id)
    if op.status not in asst.ACTIVE or task_stopped(db, op):
        return
    events = operation_events.context(db, op)
    if not events:
        return
    conv = asst.lock_conversation(db, op.conversation_id)
    actions: list[dict] = [] if completion_context.retry_repeats(error) else [{"action": "retry_summary", "operation_id": str(op.id)}]
    for e in events:
        state = e.get("result_state") if isinstance(e.get("result_state"), dict) else {}
        layer = result_state.available_now(db, state.get("candidates")) if isinstance(state.get("candidates"), dict) else None
        if layer is not None:
            e["result_state"] = {**state, "candidates": layer}
            actions += [{"action": "download_candidate", "operation_id": e["operation_id"], "g": c.get("g"), "sha256": c["blob_sha256"]}
                        for c in layer["items"] if c.get("available") == "available"]
    made = completion_context.receipt(events, error, actions=actions, zh=tools._zh((op.request or {}).get("text") or ""))
    msg = asst._append(db, conv, role="assistant", kind="answer", text=made["text"], operation_id=op.id,
                       payload={"runtime": RUNTIME, "receipt": {k: v for k, v in made.items() if k != "text"}, "simulated": False})
    op.result = {**(op.result or {}), "receipt": {"message_seq": msg.seq, "code": made["cause"]["code"]}}


def _stop_answer(db: Session, conv: AiConversation, op: AiOperation, error: dict) -> None:
    """R17-7 (task 11-27-ux-first-minutes): a turn that ends ``max_steps_exhausted`` without a reply or a receipt
    leaves one deterministic answer (``turn_stop_reply.stop_answer``: the steps, the refusals and the person's words they
    concerned, whether work started), so the conversation does not end on the bare error. No follow-ups, no suggested
    operation, no Continue: Retry stays the person's own. ``result["stop_answer"]`` marks the turn (written once);
    ``op.error`` is unchanged."""
    from .turn_stop_reply import stop_answer

    if "stop_answer" in (op.result or {}):
        return
    made = stop_answer(_steps(op), error, zh=tools._zh((op.request or {}).get("text") or ""))
    if made is None:
        return
    msg = asst._append(db, conv, role="assistant", kind="answer", text=made["text"], operation_id=op.id,
                       payload={"runtime": RUNTIME, "stopped": made["stopped"], "follow_ups": [], "simulated": bool(op.simulated)})
    op.result = {**(op.result or {}), "stop_answer": {"message_seq": msg.seq, "code": made["stopped"]["code"]}}


def _claim(db: Session) -> uuid.UUID | None:
    """The next pending turn to run. A turn queued in an archived conversation, or while the main agent is turned off (the
    rollback), never runs: it is cancelled / failed here instead."""
    running = select(AiOperation.conversation_id).where(AiOperation.status == "running", *_turn_filter())
    for op in db.scalars(select(AiOperation).where(AiOperation.status == "pending", *_turn_filter(), AiOperation.conversation_id.not_in(running))
                         .order_by(AiOperation.created_at, AiOperation.id).limit(5).with_for_update(skip_locked=True)).all():
        conv = db.scalar(select(AiConversation).where(AiConversation.id == op.conversation_id).with_for_update(skip_locked=True))
        if conv is None or db.scalar(running.where(AiOperation.conversation_id == conv.id).limit(1)) is not None:
            continue
        root_cancelled = task_stopped(db, op)
        from . import operation_events
        for completion in operation_events.context(db, op):
            parent_id = _uuid(completion.get("parent_operation_id"))
            parent = db.get(AiOperation, parent_id, populate_existing=True) if parent_id else None
            root_cancelled = root_cancelled or parent is None or parent.status == "cancelled"
        if conv.archived_at is not None or root_cancelled or not _enabled():
            op.status = "cancelled" if conv.archived_at is not None or root_cancelled else "failed"
            if op.status == "failed":
                op.error = {"code": "orchestrator_disabled", "message": "the main agent was turned off; send the request again", "details": {}}
            asst._on_terminal(db, op)
            continue
        op.status = "running"
        # RC10-A01: the claim time (created_at → claimed_at is the time the turn waited for a worker)
        op.result = {"kind": "orchestrator", "steps": [], "trigger": (op.request or {}).get("trigger") or {"type": "request"}, "simulated": False,
                     "claimed_at": _now().isoformat()}
        return op.id
    return None


def _event(db: Session, op: AiOperation) -> str:
    from . import completion_context, operation_events

    snapshots = operation_events.context(db, op)
    if snapshots:
        return completion_context.event_text(snapshots)
    trigger = (op.request or {}).get("trigger") or {}
    if trigger.get("event_id"):
        return ""  # Never replace an immutable event with the child's current state.
    if trigger.get("type") == "design_choice":
        from ..models import AiDesignChoice

        choice = db.get(AiDesignChoice, _uuid(trigger.get("choice_id"))) if trigger.get("choice_id") else None
        response = None if choice is None or choice.root_operation_id != root_of(op) else {
            "action": choice.request.get("action"), "free_text": choice.request.get("free_text") or "",
            "answers": [{k: o.get(k) for k in ("label", "field_path", "value", "unit")} for o in choice.parameter_overrides]}
        return orchestrator_agent.event_text(trigger, response=response)
    ref = db.get(AiOperation, _uuid(trigger.get("operation_id"))) if trigger.get("operation_id") else None
    if ref is None:
        return ""
    step = next((s for s in _steps(ref) if s.get("index") == trigger.get("step")), None)
    return orchestrator_agent.event_text(trigger, child_brief(ref), step)


def _turn_build(db: Session, op: AiOperation, conv: AiConversation, notes: dict | None, work: dict, *, attachments: Any = None,
                model_ref: Any = None) -> Any:
    """The ask build (memory, references, target, constraints, request) as a turn's: the main agent's rules and tools in
    its manifest instead of the ask's, and the ``<work>`` (and ``<event>``) blocks before the request. ``model_ref``: the
    model the build is for (routing R2: the step of the turn's unit; default the frozen ``assistant`` entry)."""
    from . import assistant_context as actx

    req = op.request or {}
    specs = tools.available_specs(read_only=bool(req.get("read_only")))
    tool_schema = json.dumps({"tools": [{"name": spec.name, "description": spec.description, "parameters": spec.json_schema()}
                                      for spec in specs], "output": OrchestratorReply.model_json_schema()}, ensure_ascii=False)
    build = actx.build_context(db, conversation=conv, kind="ask", text=req.get("text") or "", target=req.get("target"),
                               references=list(req.get("references") or []), constraints=list(req.get("constraints") or []),
                               model_config_id=asst._model_ref(req) if model_ref is None else model_ref, materials=asst.material_keys(req),
                               material_notes=notes,
                               system_prompt=orchestrator_agent.system_prompt(op.execution_policy), output_schema=tool_schema,
                               attachment_context=attachments)
    if not build.ok:
        return build
    try:
        event = _event(db, op)
    except AppError as exc:
        build.ok = False
        build.error = {"code": exc.code, "message": exc.message, "details": exc.details or {}}
        return build
    # RC-01 (D1): the operation the person chose for a routed explicit request (reuses_revisions) is a line of <work>
    work = {**work, "requested_operation": req.get("requested_operation")}
    blocks = [("Work in this conversation", orchestrator_agent.work_block(orchestrator_agent.work_text(work)))]
    if event:
        blocks.append(("Event", orchestrator_agent.event_block(event)))
    asst._with_blocks(build, blocks, None, insert=orchestrator_agent.with_turn_blocks)
    used, available = int(build.budget.get("used_est") or 0), int(build.budget.get("available") or 0)
    if build.ok and used > available:
        build.ok = False
        build.error = actx._over_budget("ask", build.items, int(build.budget.get("required_est") or 0), available,
                                       limit="input", model_label=build.model_label, extra={"used_est": used})
    return build


def _heartbeat_turn(turn_id: uuid.UUID, generation: int, deadline: float) -> bool:
    """Refresh only this still-running generation; a locked row is retried on the next pulse."""
    if time.monotonic() >= deadline:
        return False
    with session_scope() as db:
        query = select(AiOperation).where(AiOperation.id == turn_id, AiOperation.generation == generation,
                                          AiOperation.status == "running", *_turn_filter())
        op = db.scalar(query.with_for_update(skip_locked=True))
        if op is None:
            return db.scalar(query.with_only_columns(AiOperation.id)) is not None
        if time.monotonic() >= deadline:
            return False
        op.updated_at = _now()
        return True


def _run(turn_id: uuid.UUID) -> None:
    from .run_progress import request_of

    with session_scope() as db:
        op = db.get(AiOperation, turn_id)
        assert op is not None
        snapshot = (op.request or {}).get("team_snapshot")
        generation = op.generation
        request = request_of(db, op)
        identity = call_identity_of(op)
    deadline = time.monotonic() + MAX_DURATION_S
    act = activity(request)

    def pulse() -> bool:
        act.flush()
        return _heartbeat_turn(turn_id, generation, deadline)

    with (team_prompt.team_scope(snapshot), call_identity.scope(identity), call_retry.activity_scope(act),
          background_heartbeat(pulse, name=f"turn-heartbeat-{turn_id}")):
        _run_scoped(turn_id, deadline=deadline)


def activity(root_id: uuid.UUID) -> call_retry.Activity:
    """RC10-A03: the live activity marker of a request (``result.activity`` of its root operation,
    ``run_progress.request_of``), written by the turns and node attempts that work for it. A short transaction of its own that never waits: a root row locked right now
    is not written (False: the marker stays pending for the next transition or heartbeat) and a failure never reaches
    the model call. Merged into a result object only (a JSON null result starts a new one)."""
    from sqlalchemy import case, cast, func, update
    from sqlalchemy.dialects.postgresql import JSONB

    def write(marker: dict) -> bool:
        try:
            with session_scope() as db:
                if db.scalar(select(AiOperation.id).where(AiOperation.id == root_id).with_for_update(skip_locked=True)) is None:
                    return False
                current = case((func.jsonb_typeof(AiOperation.result) == "object", AiOperation.result), else_=cast({}, JSONB))
                # not a state change: updated_at (the turn's liveness, the clients' copy order) stays as it is
                db.execute(update(AiOperation).where(AiOperation.id == root_id).values(
                    result=current.op("||")(cast({"activity": marker}, JSONB)), updated_at=AiOperation.updated_at))
            return True
        except Exception:  # noqa: BLE001 - bookkeeping only
            log.exception("could not write the activity of request %s", root_id)
            return False

    return call_retry.Activity(write)


def _turn_unit(op: AiOperation, deadline: Any) -> Any:
    """Routing R2 (design §4.3, §4.4): the turn is one unit ``turn:<op_id>:<generation>`` of the frozen (``main_agent``,
    ``assistant``) chain; with the flag or takeover off, a version-1 bundle or an explicit choice, the chain is today's one
    step (``assistant._model_ref``). ``deadline()`` is the turn's deadline: the time a next step has left; the unit goes on
    only while the turn is still running before it."""
    from . import routing_takeover as takeover

    req = op.request or {}
    chain = takeover.chain_of(req.get("model_snapshots"), "main_agent", "assistant", legacy_snapshot=req.get("model_snapshot"))
    turn_id = op.id

    def alive() -> bool:  # a person's stop, a stopped task or the passed deadline: no next step
        return time.monotonic() < deadline() and _status_of(turn_id)[0] == "running"

    return takeover.Unit(chain, f"turn:{op.id}:{op.generation}", {"root_op_id": req.get("root_op_id") or op.id, "operation_id": op.id},
                         remaining=lambda: deadline() - time.monotonic(), alive=alive)


def _turn_step(db: Session, op: AiOperation, conv: AiConversation, notes: dict | None, work: dict, attachments: Any,
               unit: Any) -> tuple[Any, Any]:
    """The unit's current step: its context build for that step's model (recorded on the turn) and its provider. A
    refusal of the provider's build or of its live guard that the trigger table names moves the unit to the next step,
    whose build is made for its own model (design §4.4); any other refusal is today's 503 ``ai_unavailable``. Returns
    ``(build, None)`` when the build does not fit (the caller fails the turn).

    A refused step's build is not recorded (Review G2): no request was made with it, and every build of this loop shares
    one transaction, so ``created_at`` (its start) ties and the requester's newest build (``_latest_builds``,
    ``context_out``) could name the refused model instead of the served one (AC17). Today's refusal rolled it back too."""
    from . import assistant_context as actx
    from . import routing_takeover as takeover

    while True:
        build = _turn_build(db, op, conv, notes, work, attachments=attachments, model_ref=unit.step.snapshot)
        if not build.ok:
            actx.record_build(db, op, build)
            return build, None
        try:
            provider, _ = unit.provider(db)
        except ProviderError as exc:
            if unit.take_over(takeover.Failure.of_error(exc)) is None:
                raise AppError(503, "ai_unavailable", "the AI model of the main agent is not usable; check the model settings",
                               {"reason": exc.code, "detail": exc.message})
            continue
        actx.record_build(db, op, build)
        return build, provider


def _did_nothing(ctl: TurnControl, first_index: int) -> bool:
    """The turn's own half of the main-agent rule (design §4.4, AC15): no tool was called, no step saved, no handoff
    taken and no question stored since the attempt began (``routing_takeover.Failure.of_attempt`` adds no completed
    response and no tool call of the attempt)."""
    return (ctl.tool_count == 0 and ctl.next_index == first_index and ctl.handoff_operation_id is None
            and ctl.question is None and not ctl.tool_failed)


def _turn_next_step(turn_id: uuid.UUID, unit: Any, notes: dict | None, attachments: Any) -> tuple[Any, Any] | None:
    """After a takeover of the harness's first request: a new session builds and records the context for the next step's
    model and builds its provider (design §4.4). None when the turn stopped meanwhile (left as it is) or the build does
    not fit (the turn failed with its error)."""
    db = new_session()
    try:
        op = asst._lock_op(db, turn_id)
        conv = asst.lock_conversation(db, op.conversation_id)
        if op.status != "running" or task_stopped(db, op):
            db.commit()
            return None
        build, provider = _turn_step(db, op, conv, notes, work_state(db, conv, op.id), attachments, unit)
        db.commit()
    finally:
        db.close()
    if provider is None:
        _fail(turn_id, build.error or {"code": "context_over_budget", "message": "the required context does not fit the model", "details": {}})
        return None
    return build, provider


def _run_scoped(turn_id: uuid.UUID, *, deadline: float | None = None) -> None:
    """One claimed turn: materials, the turn's build (recorded on it), then the agent; the end writes the answer."""
    from ..ai.harness import get_harness
    from . import routing_takeover as takeover
    from .assistant_tools import result_chars
    from . import chat_attachments

    db = new_session()
    try:
        op = db.get(AiOperation, turn_id)
        assert op is not None
        req = op.request or {}
        asst._check_workflow_versions(db, [req.get("target"), *(req.get("references") or [])])
        preparation_control = TurnControl(op, deadline=deadline)

        def attachment_boundary() -> None:
            if not preparation_control.alive():
                raise AttemptStopped(preparation_control.stop_reason)

        try:
            # Native/file I/O must not hold the operation/conversation save locks.
            attachments = chat_attachments.prepare(db, op, check=attachment_boundary)
        except AttemptStopped:
            db.rollback()
            if preparation_control.stop_reason == "timeout":
                _fail(turn_id, {"code": "timeout", "message": "The main turn timed out while reading attachments.", "details": {}})
            return
        clock = [preparation_control]  # the turn's control whose deadline a takeover reads (the agent's, once it exists)
        unit = _turn_unit(op, lambda: clock[0].deadline)
        # The main AttemptControl is created after context construction. Chunk reads
        # need the same live fence while waiting for their first/next stream event. They are made by the step the turn's
        # unit starts on (routing R2, AC19: a frozen-unusable step 1 writes the at-start row first).
        with call_retry.deadline_scope(deadline if deadline is not None else time.monotonic() + MAX_DURATION_S):
            notes = asst._read_materials(db, op, model_ref=lambda: unit.start().snapshot)
        # Material I/O committed its call ledger and may have overlapped Stop. Reload
        # under the save locks before merging context, preserving the root fence.
        op = asst._lock_op(db, op.id)
        conv = asst.lock_conversation(db, op.conversation_id)
        if op.status != 'running' or task_stopped(db, op):
            db.commit()
            return
        assert conv is not None
        work = work_state(db, conv, op.id)
        unit.start()
        from . import operation_events
        build, provider = _turn_step(db, op, conv, notes, work, attachments, unit)
        op.result = {**(op.result or {}), "completion_context": [e["event_id"] for e in operation_events.context(db, op)]}
        if provider is None:
            db.commit()
            _fail(turn_id, build.error or {"code": "context_over_budget", "message": "the required context does not fit the model", "details": {}})
            return
        db.commit()  # nothing is held while the agent works
        ctl = TurnControl(op, limit_chars=result_chars(build), deadline=deadline)
        clock[0] = ctl
    finally:
        db.close()
    trigger = req.get("trigger") or {"type": "request"}
    if provider.simulated:
        reply, payload, error = _simulate(ctl, op, provider, build, trigger)
    else:
        made = 0  # model requests of the steps taken over (design §4.4: the turn's MAX_STEPS is shared)
        while True:
            first_index = ctl.next_index
            kept = unit.kept_s()  # R2 part B (design §4.6): a covered step 1 leaves the next step its reserve
            spec = AttemptSpec(role="orchestrator", runtime="tool_agent", provider=provider, tools=tools.available_specs(read_only=bool(req.get("read_only"))),
                               runtime_options={"parallel_tool_calls": True, "max_tool_calls": MAX_TOOL_CALLS},
                               limits={"max_steps": max(1, MAX_STEPS - made), "max_duration_s": max(0.0, ctl.deadline - time.monotonic() - kept),
                                       "max_tool_calls": MAX_TOOL_CALLS},
                               instructions=orchestrator_agent.system_prompt(op.execution_policy), user_message=build.context_text,
                               user_images=attachments.images, prompt_version=ORCHESTRATOR_PROMPT_VERSION)
            result = get_harness("tool_agent").run(spec, ctl)  # type: ignore[arg-type]
            made += int(result.requests_made or 0)
            if not _did_nothing(ctl, first_index) or unit.take_over(takeover.Failure.of_attempt(result)) is None:
                break
            nxt = _turn_next_step(turn_id, unit, notes, attachments)
            if nxt is None:  # stopped meanwhile, or the next step's context does not fit (the turn failed)
                return
            build, provider = nxt
            ctl.limit_chars = result_chars(build)
            if provider.simulated:  # a simulated step (never a frozen chain's): the labelled simulated agent serves
                reply, payload, error = _simulate(ctl, op, provider, build, trigger)
                _finish(turn_id, ctl, reply, payload, error, simulated=True)
                return
        reply = OrchestratorReply.model_validate(result.output) if result.status == "delivered" and result.output else None
        payload = {}
        error = None if reply is not None or result.status == "superseded" else (result.error or {"code": "bad_response",
                                                                                                    "message": "the main agent gave no reply"})
    _finish(turn_id, ctl, reply, payload, error, simulated=bool(provider.simulated))


def _simulate(ctl: TurnControl, op: AiOperation, provider: Any, build: Any, trigger: dict) -> tuple[OrchestratorReply | None, dict, dict | None]:
    """The labelled simulated main agent (decision 11): the deterministic planner's moves through the same control, or
    the existing simulated ask answer for a question without action intent."""
    from ..ai import assistant_agent
    from . import ai as ai_svc

    text = (op.request or {}).get("text") or ""
    try:
        while ctl.alive():  # the tool-call limit ends the loop through alive() like the tool agent's
            with session_scope() as db:
                conv = db.get(AiConversation, op.conversation_id)
                work = work_state(db, conv, op.id)  # type: ignore[arg-type]
            plan = orchestrator_agent.plan_next(text, work, trigger)
            if plan.ask or (op.request or {}).get("read_only"):
                outcome = assistant_agent.run_ask(provider, assistant_agent.ASK_SYSTEM_PROMPT, build.context_text, timeout_s=60)
                with session_scope() as db:
                    ai_svc.record_calls(db, list(outcome.calls or []), None, ai_operation_id=op.id)
                if outcome.error:
                    return None, {}, outcome.error
                return (OrchestratorReply(message=outcome.answer, suggested_operation=outcome.suggested_operation, follow_ups=outcome.follow_ups),
                        {"cited_keys": list(outcome.cited_keys or [])}, None)
            if plan.reply is not None:
                return plan.reply, {}, None
            ctl.call_tool(str(plan.tool), plan.args)
    except AttemptStopped:
        pass
    return None, {}, stopped(ctl)[1] or {"code": "agent_stopped", "message": "the main agent stopped before replying"}


def _finish(turn_id: uuid.UUID, ctl: TurnControl, reply: OrchestratorReply | None, payload: dict, error: dict | None, *,
            simulated: bool) -> None:
    """The end of a turn: its answer message and ``succeeded`` (``waiting_input`` with the question when a step waits for
    the person), or ``failed`` with the reason (steps already done stay). A turn stopped meanwhile is left as it is.

    IS-R07 / IS-R08: a part-path request never reaches ``orchestration.deliver``. A turn that ends its request (it waits
    for no one, and nothing else of the request is pending) first checks the request's result against its scope
    (:func:`app.services.orchestration.record_part_scope_check`, in its own transaction: the root turn is locked without
    the conversation lock), so a failed check leads the reply written here. Then (CAP-01, A01-10) it stores the request's
    intent-coverage table under that reply (:func:`app.services.intent_coverage.record`). A request with typed design
    answers whose turn ends with a reply but adopted no revision (:func:`app.services.design_answers.unapplied`, R17-12)
    fails with ``design_answers_not_applied``, its answer led by "未应用：… / Not applied: …"."""
    from . import intent_coverage, result_state
    from .assistant_queries import consulted_of
    from .orchestration import record_part_scope_check

    check = None
    if ctl.question is None:
        try:
            with session_scope() as db:
                check = record_part_scope_check(db, db.get(AiOperation, turn_id))
        except Exception:  # bookkeeping: never changes the turn
            log.exception("part-path scope check failed for turn %s", turn_id)
        try:
            with session_scope() as db:
                intent_coverage.record(db, db.get(AiOperation, turn_id))
        except Exception:  # bookkeeping: never changes the turn
            log.exception("intent coverage failed for turn %s", turn_id)
    with session_scope() as db:
        op = asst._lock_op(db, turn_id)
        conv = asst.lock_conversation(db, op.conversation_id)
        if op.status != "running" or task_stopped(db, op):
            return
        op.simulated = simulated
        op.result = {**(op.result or {}), "simulated": simulated}
        if ctl.handoff_operation_id is not None:
            handoff = _assembly_handoff(db, op, expected_child=ctl.handoff_operation_id)
            reply = handoff[1] if handoff is not None else None
            if reply is None:
                error = {"code": "handoff_changed", "message": "the assembly handoff is no longer running or successful; check its task card"}
        if reply is None and ctl.question is not None:  # the stored question survives even if the agent gives no reply
            if ctl.question.get('kind') == 'design_choice':
                reply = OrchestratorReply(message='方案已保存，可以调整参数，或让我决定其余部分。'
                    if tools._zh((op.request or {}).get('text') or '') else
                    'The design is saved; customize it or delegate the remaining choices.')
            else:
                reply = orchestrator_agent.waiting_reply((op.request or {}).get("text") or "")
        if reply is None:
            error = error or {"code": "agent_stopped", "message": "the main agent stopped before replying", "details": {}}
            _receipt(db, turn_id, error)
            if "receipt" not in (op.result or {}):  # R17-7: a request turn out of steps still answers once
                _stop_answer(db, conv, op, error)
            op.status, op.error = "failed", error
            _close_waiting(op, "superseded")
            asst._on_terminal(db, op)
            return
        reply = reply.cleaned()
        if (check or {}).get("status") == "failed":
            failed = [str(i.get("message")) for i in result_state.scope_failures(check)]
            lead = (f"生成但有失败项：结果与请求范围不符：{'；'.join(failed)}。" if tools._zh((op.request or {}).get("text") or "")
                    else result_state.lead_line("generated_with_failures", result_state.delivery_failures({"scope_check": check})))
            reply = reply.model_copy(update={"message": clip(f"{lead}\n\n{reply.message}", orchestrator_agent.MAX_MESSAGE_CHARS)})
        # R17-12: a request with typed design answers that adopted no revision of the answered design applied nothing;
        # its answer says so first and the turn fails (design_answers_not_applied), its text kept.
        from . import design_answers
        unapplied = design_answers.unapplied(db, op) if ctl.question is None and ctl.handoff_operation_id is None else None
        if unapplied is not None:
            reply = reply.model_copy(update={"message": clip(f"{unapplied['lead']}\n\n{reply.message}",
                                                             orchestrator_agent.MAX_MESSAGE_CHARS)})
        consulted = consulted_of([{"name": step["tool"], "ok": step.get("status") == "ok", "evidence": step.get("evidence"),
                                   "error": step.get("error")} for step in _steps(op) if step.get("tool") in tools.LOOKUPS])
        # WP01 C05: the assets of the completions this turn answers, rendered from their ledgers under the model's text
        from . import completion_context, operation_events

        zh = tools._zh((op.request or {}).get("text") or "")
        ledger = completion_context.ledger_block(operation_events.context(db, op), zh=zh)
        text = reply.message + ("\n\n---\n" + ledger[0] + "\n" + "\n".join(f"- {line}" for line in ledger[1:]) if ledger else "")
        asst._append(db, conv, role="assistant", kind="answer", text=text, operation_id=op.id,
                     payload={"runtime": RUNTIME, "cited_keys": payload.get("cited_keys") or [], "suggested_operation": reply.suggested_operation,
                              "follow_ups": reply.follow_ups, "consulted": consulted, "simulated": simulated})
        if ctl.question is not None:
            op.status, op.question = "waiting_input", ctl.question
            conv.last_activity_at = _now()
            from . import operation_events
            operation_events.complete_context(db, op)
            return
        if unapplied is not None:
            op.status, op.error = "failed", unapplied["error"]
            asst._on_terminal(db, op)
            return
        op.status = "succeeded"
        from . import operation_events
        operation_events.complete_context(db, op)
        asst._on_terminal(db, op)
