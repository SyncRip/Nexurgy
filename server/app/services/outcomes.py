"""Request outcomes: one ``ai_request_outcomes`` row when an AI request ends (scoring E1, design §8, §10).

Each request root (an assistant operation, a workflow-page run, a spec version, a recognition run, a drawing drafted through
the document API, a collaboration execution, a collaboration plan, a prompt enhancement, a task draft, a turn closed only
when read) calls one writer here at the point where it reaches its end, in the same transaction as that end. The row is the
state at that moment and is never updated; what happens later (an undo, a retry, an approval) is an ``ai_outcome_events``
row beside it (:func:`event`, step 10).

Writer contract (design §8.1, the same as the usage update of ``assistant._on_terminal``):

* ``db.flush()`` runs **outside** the guarded block, so the caller's own pending writes fail exactly as they would anyway
  and are never swallowed here;
* everything else - every read (totals, owning rows) and the insert - runs inside one ``begin_nested()`` savepoint whose
  failure is logged on ``partroute.outcomes``; a writer never raises, never commits, never calls a ``release``;
* the insert is a Core ``INSERT ... ON CONFLICT DO NOTHING`` on ``(source_table, source_id, source_generation)``, so no ORM
  object is left in the session when the savepoint rolls back, and a repeated end writes nothing.

Totals count the request's own ``live`` calls only (every aggregate over ``ai_calls`` filters ``call_scope = 'live'``).
Simulated calls are never usage; unknown token counts are never 0 (``Usage``); ``repairs`` is null when a counted call's
``is_repair`` is unknown. The class of the outcome (model / provider / system) comes from ``ai/outcome_class.py``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..ai import outcome_class as oc
from ..ai import roles
from ..ai.trace import Usage
from ..evaluation import freeze as eval_freeze
from ..models import (
    AgentExecution,
    AiCall,
    AiOperation,
    AiOutcomeEvent,
    AiRequestOutcome,
    AiTakeover,
    CollaborationNodeTask,
    DrawingRecognitionPage,
    DrawingRecognitionRun,
    EngineeringSpecVersion,
    ModelConfigRow,
    NodeRun,
    WorkflowRun,
)

log = logging.getLogger("partroute.outcomes")

#: The conflict target of every outcome insert (the unique ``uq_ai_request_outcomes_source``).
_SOURCE_KEY = ["source_table", "source_id", "source_generation"]


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


# --------------------------------------------------------------------------------------------------------------------------
# facts of one request end
# --------------------------------------------------------------------------------------------------------------------------

@dataclass
class _Facts:
    """Everything one outcome row needs that the request root knows; totals and the class are computed in :func:`_store`."""
    request_kind: str
    root_request_id: uuid.UUID
    status: str
    #: SQLAlchemy clause that selects the request's own calls (the live-scope filter is added by ``_totals``).
    calls_where: Any
    #: The request's own record. ``None`` source id: the request has no row of its own, its first call stands for it.
    source_table: str | None = None
    source_id: uuid.UUID | None = None
    generation: int = 1
    root_op_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    requester_user_id: uuid.UUID | None = None
    execution_policy: str | None = None
    slot: str | None = None
    #: The frozen snapshot of ``slot`` (``{config_id, config_version, ...}``), else the first counted call names the model.
    snapshot: dict | None = None
    code: str | None = None
    failure_class: str | None = None
    steps: list[dict] | None = None
    check_status: str = "not_applicable"
    check_scope: dict | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    queue_ms: int | None = None
    simulated: bool = False
    execution_role: str | None = None
    #: The version of the evaluation settings the request's root was frozen under (scoring E2); null without a block.
    eval_settings_version: int | None = None
    #: SQLAlchemy clause that selects the request's ``ai_takeovers`` rows (routing R2: its operation, its run, or the
    #: workflow-page run); None: a root no unit links (no takeover can be its).
    takeovers_where: Any = None


@dataclass
class _Totals:
    calls: int = 0
    repairs: int | None = 0
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_unknown: bool = False
    simulated: bool = False
    roles: set[str] = field(default_factory=set)
    first_call_id: uuid.UUID | None = None
    first_started: datetime | None = None
    config_id: uuid.UUID | None = None
    config_version: int | None = None
    #: Routing R2 (design section 5.3): the highest step that served (``served_rank``), more than one serving step, and
    #: the configuration of a later step's first call (None: step 1 or no step; ``_store`` keeps today's rule).
    served_rank: str = "first"
    served_mixed: bool = False
    served_config_id: uuid.UUID | None = None
    served_config_version: int | None = None


#: ``ai_calls.chain_step`` -> ``ai_request_outcomes.served_rank`` (routing R2; a step-1 or unstepped call serves ``first``).
_SERVED_RANK = {1: "first", 2: "fallback", 3: "final"}


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return _aware(datetime.fromisoformat(value))
    except ValueError:
        return None


def _totals(db: Session, where: Any, slot: str | None = None) -> _Totals:
    """One query over the request's live calls: counts, usage, roles seen and the first call (by when it really started)."""
    rows = db.execute(
        select(AiCall.id, AiCall.created_at, AiCall.role, AiCall.is_repair, AiCall.simulated, AiCall.tokens_in, AiCall.tokens_out,
               AiCall.response["worst_case"].as_boolean().label("worst_case"), AiCall.model_config_id, AiCall.config_version,
               AiCall.request["started_at"].astext.label("started"), AiCall.status, AiCall.chain_step, AiCall.slot)
        .where(where, AiCall.call_scope == "live")).all()
    t = _Totals(calls=len(rows))
    if not rows:
        return t
    usage = Usage()
    real = 0
    ordered = []
    for r in rows:
        started = _parse_time(r.started) or _aware(r.created_at)
        ordered.append((started, str(r.id), r))
        if r.role:
            t.roles.add(r.role)
        if not r.simulated:
            usage.add(r.tokens_in, r.tokens_out, estimated=bool(r.worst_case))
            real += 1
    t.simulated = any(r.simulated for r in rows)
    # a repair count is unknown (never 0) when any counted call's role cannot tell
    t.repairs = None if any(r.is_repair is None for r in rows) else sum(1 for r in rows if r.is_repair)
    if real:
        t.tokens_in, t.tokens_out = usage.tokens_in, usage.tokens_out
        t.tokens_unknown = t.tokens_in is None or t.tokens_out is None
    ordered.sort(key=lambda x: (x[0] is None, x[0], x[1]))
    first = ordered[0][2]
    t.first_call_id, t.first_started = first.id, ordered[0][0]
    named = next((r for _, _, r in ordered if r.model_config_id is not None), None)
    if named is not None:
        t.config_id, t.config_version = named.model_config_id, named.config_version
    _served(t, [r for _, _, r in ordered], slot)
    return t


def _served(t: _Totals, ordered: list[Any], slot: str | None = None) -> None:
    """Routing R2 (design section 5.3, AC23) from the calls' ``chain_step``, in the order they started: the highest step
    among the ok calls (none ok: among all counted calls) and whether the ok calls carry more than one step, over every
    counted call; and, when the highest step **of the request's own slot** (``slot``; None: every call) is a later one,
    the configuration of that step's first ok call there (no ok call: of its first call, the step whose failure ended the
    request). A takeover in another slot (an intake, drafting or drawing reading beside a part's modeling) never credits
    its configuration to the request (E4 review: ``primary_config_id`` names who served the slot E4 redoes). Step 1 keeps
    today's rule (the slot's frozen snapshot). Calls without a step (version-1 bundles, the flag off, unconverted readers)
    leave today's values."""
    ok = [r for r in ordered if r.status == "ok" and r.chain_step is not None]
    stepped = ok or [r for r in ordered if r.chain_step is not None]
    if not stepped:
        return
    top = max(int(r.chain_step) for r in stepped)
    t.served_rank = _SERVED_RANK.get(top, "first")
    t.served_mixed = len({int(r.chain_step) for r in ok}) > 1
    own = [r for r in ordered if slot is None or r.slot == slot]
    own_stepped = ([r for r in own if r.status == "ok" and r.chain_step is not None]
                   or [r for r in own if r.chain_step is not None])
    if not own_stepped:
        return
    own_top = max(int(r.chain_step) for r in own_stepped)
    named = next((r for r in own_stepped if int(r.chain_step) == own_top and r.model_config_id is not None), None)
    if own_top > 1 and named is not None:
        t.served_config_id, t.served_config_version = named.model_config_id, named.config_version


def _config_of(snapshot: dict | None) -> tuple[uuid.UUID | None, int | None]:
    if not isinstance(snapshot, dict) or not snapshot.get("config_id"):
        return None, None
    try:
        version = snapshot.get("config_version")
        return uuid.UUID(str(snapshot["config_id"])), version if isinstance(version, int) else None
    except (ValueError, TypeError):
        return None, None


def _slot_snapshot(bundle: Any, legacy: Any, slot: str | None) -> dict | None:
    """The frozen snapshot of a slot from a request's bundle (``model_snapshots``), else its legacy single snapshot."""
    entry = ((bundle or {}).get("entries") or {}).get(slot) if isinstance(bundle, dict) and slot else None
    snap = entry.get("snapshot") if isinstance(entry, dict) else None
    if isinstance(snap, dict) and snap.get("config_id"):
        return snap
    return legacy if isinstance(legacy, dict) and legacy.get("config_id") else None


def _store(db: Session, f: _Facts) -> bool:
    """Totals, class and the insert of one outcome row. True when a row was written (False: it already exists, or the
    request has no call and no row of its own, so it has no durable identity)."""
    t = _totals(db, f.calls_where, f.slot)
    source_table, source_id = f.source_table, f.source_id
    if source_id is None:  # a request whose own row is written after its calls, or never: its first call is its source
        if t.first_call_id is None:
            return False
        source_table, source_id = "ai_calls", t.first_call_id
        f.summary.setdefault("source_kind", "first_call")
    klass, unclassified = oc.classify(f.status, f.code, f.failure_class, f.steps)
    summary = dict(f.summary)
    if f.status not in ("succeeded", "partial") and f.code:
        summary.setdefault("error_code", f.code)
    if f.failure_class:
        summary.setdefault("failure_class", f.failure_class)
    if unclassified is not None:
        summary["unclassified_code"] = unclassified
    # The configuration that served: a later step's that served (routing R2, design section 5.3; scoring E4 credits the
    # served result to it and leaves it out of the redo), else the frozen snapshot of the slot, else the first counted
    # call that names one.
    config_id, config_version = t.served_config_id, t.served_config_version
    if config_id is None:
        config_id, config_version = _config_of(f.snapshot)
    if config_id is None:
        config_id, config_version = t.config_id, t.config_version
    if config_id is not None and db.scalar(select(ModelConfigRow.id).where(ModelConfigRow.id == config_id)) is None:
        config_id, config_version = None, None  # the configuration row is gone: the foreign key would refuse it
    # Routing R2: the request's takeover rows no earlier outcome names (a reopened generation counts only its own).
    takeover_ids = (list(db.scalars(select(AiTakeover.id).where(f.takeovers_where, AiTakeover.outcome_id.is_(None))))
                    if f.takeovers_where is not None else [])
    finished = f.finished_at or _now()
    started = f.started_at or t.first_started
    duration = int((finished - started).total_seconds() * 1000) if started is not None and finished >= started else None
    values: dict[str, Any] = {
        "id": uuid.uuid4(), "request_kind": f.request_kind, "source_table": source_table, "source_id": source_id,
        "source_generation": f.generation, "root_request_id": f.root_request_id, "root_op_id": f.root_op_id,
        "project_id": f.project_id, "requester_kind": "human" if f.requester_user_id else None,
        "requester_user_id": f.requester_user_id, "requester_agent_id": None, "execution_policy": f.execution_policy,
        "primary_role": roles.primary_role(f.request_kind, roles_seen=t.roles, execution_role=f.execution_role),
        "primary_slot": f.slot, "primary_config_id": config_id, "primary_config_version": config_version,
        "served_rank": t.served_rank, "served_mixed": t.served_mixed, "takeovers": len(takeover_ids),
        "eval_settings_version": f.eval_settings_version,
        "status": f.status, "outcome_class": klass, "check_status": f.check_status,
        "calls": t.calls, "repairs": t.repairs, "tokens_in": t.tokens_in, "tokens_out": t.tokens_out,
        "tokens_unknown": t.tokens_unknown, "started_at": started, "finished_at": finished, "duration_ms": duration,
        "queue_ms": f.queue_ms, "simulated": bool(f.simulated or t.simulated),
        "summary": oc.clean_summary({k: v for k, v in summary.items() if v is not None}),
    }
    if f.check_scope:
        values["check_scope"] = f.check_scope  # omitted when none: SQL NULL, not a JSON null
    # RETURNING, not rowcount: a conflicting insert returns no row (an ORM-enabled Core insert reports a rowcount of 1 either way)
    inserted = db.execute(pg_insert(AiRequestOutcome).values(**values).on_conflict_do_nothing(index_elements=_SOURCE_KEY)
                          .returning(AiRequestOutcome.id)).scalar_one_or_none()
    if inserted is None:
        log.debug("outcome of %s %s generation %s already recorded", source_table, source_id, f.generation)
    elif takeover_ids:  # the same rows name this outcome (design section 5.3), inside the writer's savepoint
        db.execute(update(AiTakeover).where(AiTakeover.id.in_(takeover_ids), AiTakeover.outcome_id.is_(None))
                   .values(outcome_id=inserted).execution_options(synchronize_session=False))
    return inserted is not None


def _guarded(db: Session, label: str, build: Callable[[], _Facts | None]) -> bool:
    """The writer contract: flush outside, then read and insert inside one savepoint whose failure is only logged."""
    db.flush()
    try:
        with db.begin_nested():
            facts = build()
            return False if facts is None else _store(db, facts)
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to change or fail the request it records
        log.exception("the outcome of %s was not recorded", label)
        return False


# --------------------------------------------------------------------------------------------------------------------------
# small readers shared by the roots
# --------------------------------------------------------------------------------------------------------------------------

def _failed_steps(db: Session, run_id: uuid.UUID | None) -> tuple[list[dict] | None, str | None]:
    """The work steps and node id of the run's last failed node (they let ``retry.outcome_class`` tell a geometry failure
    from a reply that never validated)."""
    if run_id is None:
        return None, None
    row = db.execute(select(NodeRun.node_id, NodeRun.steps).where(NodeRun.run_id == run_id, NodeRun.status == "failed")
                     .order_by(NodeRun.finished_at.desc().nullslast(), NodeRun.id).limit(1)).first()
    if row is None:
        return None, None
    return (row.steps if isinstance(row.steps, list) else None), row.node_id


def _run_error(db: Session, run_id: uuid.UUID) -> dict | None:
    return db.scalar(select(NodeRun.error).where(NodeRun.run_id == run_id, NodeRun.status == "failed")
                     .order_by(NodeRun.finished_at.desc().nullslast(), NodeRun.id).limit(1))


def _next_generation(db: Session, source_table: str, source_id: uuid.UUID) -> int:
    """The generation of a request's next end: one more than the latest end that a ``retry`` event followed (1 when none did).
    Several retry events on one end (a run reopened twice before it ends again) still make exactly the next generation."""
    latest = db.scalar(select(func.max(AiRequestOutcome.source_generation)).join(
        AiOutcomeEvent, AiOutcomeEvent.outcome_id == AiRequestOutcome.id)
        .where(AiRequestOutcome.source_table == source_table, AiRequestOutcome.source_id == source_id,
               AiOutcomeEvent.kind == "retry"))
    return (latest or 0) + 1


def _operation_check(result: Any) -> tuple[str, dict | None]:
    """The first result item that carries a check state (an operation's principal result), and its scope."""
    items = result.get("items") if isinstance(result, dict) else None
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("check_status") is not None:
            scope = item.get("check_scope")
            return oc.check_status_of(item["check_status"]), scope if isinstance(scope, dict) else None
    return "not_applicable", None


def _ms(a: datetime | None, b: datetime | None) -> int | None:
    if a is None or b is None or b < a:
        return None
    return int((b - a).total_seconds() * 1000)


# --------------------------------------------------------------------------------------------------------------------------
# root 1 and 10: every assistant operation (a main-agent turn included; a turn closed only when read reaches it too)
# --------------------------------------------------------------------------------------------------------------------------

def write_operation(db: Session, op: AiOperation) -> bool:
    """Hook of ``assistant._on_terminal``. The generation is part of the key: a reopened operation ends again under
    ``generation + 1``."""
    def build() -> _Facts | None:
        from . import assistant as asst
        from . import orchestrator

        code = oc.error_code(op.error)
        status = oc.operation_status(op.status, code)
        if status is None:
            return None
        slot = "assistant" if orchestrator.is_turn(op) else asst.OP_PURPOSE.get(op.kind, "assistant")
        req = op.request or {}
        root = orchestrator.root_of(op)
        root_op = root if root == op.id or db.scalar(select(AiOperation.id).where(AiOperation.id == root)) is not None else None
        conds = [AiCall.ai_operation_id == op.id]
        taken = [AiTakeover.operation_id == op.id]
        if op.run_id:
            conds.append(AiCall.node_run_id.in_(select(NodeRun.id).where(NodeRun.run_id == op.run_id)))
            taken.append(AiTakeover.run_id == op.run_id)
        steps, node_id = _failed_steps(db, op.run_id) if status == "failed" else (None, None)
        check_status, check_scope = _operation_check(op.result)
        block = eval_freeze.evaluation_block(db, op)  # the root's frozen evaluation settings, read inside this savepoint
        version = block.get("settings_version") if block else None
        return _Facts(
            request_kind=orchestrator.request_kind_of(op), root_request_id=root, status=status, calls_where=or_(*conds),
            source_table="ai_operations", source_id=op.id, generation=int(op.generation or 1), root_op_id=root_op,
            project_id=op.project_id, requester_user_id=op.user_id, execution_policy=op.execution_policy, slot=slot,
            snapshot=_slot_snapshot(req.get("model_snapshots"), req.get("model_snapshot"), slot), code=code,
            failure_class=oc.error_failure_class(op.error), steps=steps, check_status=check_status, check_scope=check_scope,
            summary={"node_id": node_id}, started_at=_aware(op.created_at), finished_at=_aware(op.finished_at),
            simulated=bool(op.simulated), eval_settings_version=version if isinstance(version, int) else None,
            takeovers_where=or_(*taken))

    return _guarded(db, f"operation {op.id}", build)


# --------------------------------------------------------------------------------------------------------------------------
# root 2: a workflow-page run (an operation that owns its run records it instead)
# --------------------------------------------------------------------------------------------------------------------------

def write_workflow_run(db: Session, run: WorkflowRun) -> bool:
    """Hook of ``engine.refresh_run_status`` when the run turns terminal. Only a run no operation owns, whose graph
    calls a model or holds a collaboration task."""
    def build() -> _Facts | None:
        from .ai import AI_NODE_PURPOSE

        status = oc.run_status(run.status)
        if status is None:
            return None
        if db.scalar(select(AiOperation.id).where(AiOperation.run_id == run.id).limit(1)) is not None:
            return None  # the owning operation records the request
        nodes = (run.graph_snapshot or {}).get("nodes") or []
        if not any(isinstance(n, dict) and n.get("type") in AI_NODE_PURPOSE for n in nodes) and db.scalar(
                select(CollaborationNodeTask.id).where(CollaborationNodeTask.run_id == run.id).limit(1)) is None:
            return None
        error = _run_error(db, run.id) if status == "failed" else None
        steps, node_id = _failed_steps(db, run.id) if status == "failed" else (None, None)
        started = _aware(run.started_at) or _aware(run.created_at)
        return _Facts(
            request_kind="workflow_run", root_request_id=run.id, status=status,
            calls_where=AiCall.node_run_id.in_(select(NodeRun.id).where(NodeRun.run_id == run.id)),
            source_table="workflow_runs", source_id=run.id, generation=_next_generation(db, "workflow_runs", run.id),
            project_id=run.project_id, requester_user_id=run.created_by, execution_policy=run.execution_policy,
            code=oc.error_code(error) or oc.error_code(run.error), failure_class=oc.error_failure_class(error), steps=steps,
            summary={"node_id": node_id}, started_at=started, finished_at=_aware(run.finished_at),
            queue_ms=_ms(_aware(run.created_at), _aware(run.started_at)), takeovers_where=AiTakeover.run_id == run.id)

    return _guarded(db, f"workflow run {run.id}", build)


# --------------------------------------------------------------------------------------------------------------------------
# root 3: a spec version extracted from the spec API (outside any operation or node)
# --------------------------------------------------------------------------------------------------------------------------

def write_spec_version(db: Session, v: EngineeringSpecVersion) -> bool:
    """Hook of ``engineering_spec.run_extraction_job`` once the extraction returns. A continuation is a new version."""
    def build() -> _Facts | None:
        error = v.error if isinstance(v.error, dict) else None
        code = oc.error_code(error)
        status = oc.spec_version_status(v.status, code)
        if status is None:
            return None
        planning = v.planning or {}
        ids: list[uuid.UUID] = []
        for raw in [*(planning.get("ai_call_ids") or []), *((error or {}).get("call_ids") or [])]:
            try:
                ids.append(uuid.UUID(str(raw)))
            except ValueError:
                continue
        return _Facts(
            request_kind="spec_version", root_request_id=v.id, status=status, calls_where=AiCall.id.in_(ids),
            source_table="engineering_spec_versions", source_id=v.id, project_id=v.project_id, requester_user_id=v.created_by,
            execution_policy=v.execution_policy, slot="planning", code=code,
            # routing R3 (design §5.3): the step that read the version after a move first; its unit's rows by unit key
            snapshot=planning.get("served_snapshot") or planning.get("model_snapshot"),
            failure_class=oc.error_failure_class(error), summary={"spec_status": v.status, "stage": (error or {}).get("stage")},
            started_at=_aware(v.created_at), finished_at=_aware(v.finished_at), simulated=bool(v.simulated),
            takeovers_where=AiTakeover.unit_key == f"version:{v.id}")

    return _guarded(db, f"spec version {v.id}", build)


# --------------------------------------------------------------------------------------------------------------------------
# root 4: a recognition run
# --------------------------------------------------------------------------------------------------------------------------

def write_recognition_run(db: Session, run: DrawingRecognitionRun) -> bool:
    """Hook of ``drawing_recognition._refresh`` when the run's status turns terminal (not on every page change). A retry of
    pages makes the next end the next generation."""
    def build() -> _Facts | None:
        status = oc.recognition_status(run.status)
        if status is None:
            return None
        pages = db.execute(select(DrawingRecognitionPage.status, DrawingRecognitionPage.error, DrawingRecognitionPage.summary)
                           .where(DrawingRecognitionPage.run_id == run.id).order_by(DrawingRecognitionPage.page_index)).all()
        counts: dict[str, int] = {}
        ids: list[uuid.UUID] = []
        error = run.error if isinstance(run.error, dict) else None
        for page_status, page_error, summary in pages:
            counts[page_status] = counts.get(page_status, 0) + 1
            if error is None and page_status == "failed" and isinstance(page_error, dict):
                error = page_error  # the first failed page names the failure
            flow = (summary or {}).get("data_flow") if isinstance(summary, dict) else None
            for raw in (flow or {}).get("call_ids") or []:
                try:
                    ids.append(uuid.UUID(str(raw)))
                except ValueError:
                    continue
        return _Facts(
            request_kind="recognition_run", root_request_id=run.id, status=status,
            calls_where=AiCall.id.in_(ids), source_table="drawing_recognition_runs", source_id=run.id,
            generation=_next_generation(db, "drawing_recognition_runs", run.id), project_id=run.project_id,
            requester_user_id=run.created_by, execution_policy=run.execution_policy, slot="intake",
            snapshot=run.model_snapshot if isinstance(run.model_snapshot, dict) else None,
            code=oc.error_code(error), failure_class=oc.error_failure_class(error),
            summary={"recognition_status": run.status, "page_counts": counts}, started_at=_aware(run.created_at))

    return _guarded(db, f"recognition run {run.id}", build)


# --------------------------------------------------------------------------------------------------------------------------
# root 6: a collaboration execution attempt
# --------------------------------------------------------------------------------------------------------------------------

def write_execution(db: Session, ex: AgentExecution) -> bool:
    """Hook of ``agent_runtime._finish_execution``: each attempt is its own request (and its own row)."""
    def build() -> _Facts | None:
        status = oc.execution_status(ex.status)
        if status is None:
            return None
        run = db.execute(select(WorkflowRun.created_by, WorkflowRun.project_id, WorkflowRun.execution_policy)
                         .where(WorkflowRun.id == ex.run_id)).first()
        error = ex.error if isinstance(ex.error, dict) else None
        started = _aware(ex.started_at) or _aware(ex.created_at)
        return _Facts(
            request_kind="collaboration_execution", root_request_id=ex.run_id, status=status,
            calls_where=AiCall.agent_execution_id == ex.id, source_table="agent_executions", source_id=ex.id,
            project_id=run.project_id if run else None, requester_user_id=run.created_by if run else None,
            execution_policy=run.execution_policy if run else None, code=oc.error_code(error),
            failure_class=oc.error_failure_class(error), summary={"execution_role": ex.role}, started_at=started,
            finished_at=_aware(ex.finished_at), queue_ms=_ms(_aware(ex.created_at), _aware(ex.started_at)),
            execution_role=ex.role)

    return _guarded(db, f"collaboration execution {ex.id}", build)


# --------------------------------------------------------------------------------------------------------------------------
# roots 5, 7, 8, 9: requests that end in an API answer. Their calls carry a fresh ``root_request_id`` (one scope, one request);
# a request whose own row is written after its calls, or never (a failure), is identified by its first call.
# --------------------------------------------------------------------------------------------------------------------------

def _api_request(db: Session, label: str, *, request_kind: str, root_request_id: uuid.UUID, project_id: uuid.UUID | None,
                 requester_id: uuid.UUID | None, execution_policy: str | None, slot: str | None, ok: bool,
                 error: dict | None, source_table: str | None, source_id: uuid.UUID | None, snapshot: dict | None = None,
                 check_status: str = "not_applicable", started_at: datetime | None = None,
                 takeovers_where: Any = None) -> bool:
    def build() -> _Facts | None:
        code = oc.error_code(error)
        return _Facts(
            request_kind=request_kind, root_request_id=root_request_id, status=oc.api_status(ok, code),
            calls_where=AiCall.root_request_id == root_request_id, source_table=source_table, source_id=source_id,
            project_id=project_id, requester_user_id=requester_id, execution_policy=execution_policy, slot=slot,
            snapshot=snapshot, code=code, failure_class=oc.error_failure_class(error), check_status=check_status,
            started_at=started_at, takeovers_where=takeovers_where)

    return _guarded(db, label, build)


def write_document_draft(db: Session, *, root_request_id: uuid.UUID, project_id: uuid.UUID, requester_id: uuid.UUID,
                         execution_policy: str, version_id: uuid.UUID | None = None, check_status: str | None = None,
                         error: dict | None = None, snapshot: dict | None = None) -> bool:
    """Hook of ``POST /projects/{id}/drawing-documents`` (mode ``text``): success is the saved version, a failure is
    identified by its first call (a request that made no call has no outcome). Routing R3 (design §6): its unit's rows by
    unit key (``draft:<root request id>``)."""
    return _api_request(db, f"drawing document draft {root_request_id}", request_kind="drafting_document",
                        root_request_id=root_request_id, project_id=project_id, requester_id=requester_id,
                        execution_policy=execution_policy, slot="assistant", ok=error is None, error=error,
                        source_table="drawing_document_versions" if version_id else None, source_id=version_id, snapshot=snapshot,
                        check_status=oc.check_status_of(check_status),
                        takeovers_where=AiTakeover.unit_key == f"draft:{root_request_id}")


def write_collaboration_planning(db: Session, *, root_request_id: uuid.UUID, project_id: uuid.UUID, requester_id: uuid.UUID,
                                 execution_policy: str, planning: dict) -> bool:
    """Hook of ``collaboration.plan`` after the AI planning: identified by its first call, so a plan that made no call
    (the model was unavailable before any request) has no outcome."""
    ok = planning.get("status") == "planned"
    return _api_request(db, f"collaboration planning {root_request_id}", request_kind="collaboration_planning",
                        root_request_id=root_request_id, project_id=project_id, requester_id=requester_id,
                        execution_policy=execution_policy, slot=None, ok=ok, error=None if ok else planning.get("error"),
                        source_table=None, source_id=None,
                        snapshot=planning.get("model_snapshot") if isinstance(planning.get("model_snapshot"), dict) else None)


def write_enhancement(db: Session, *, root_request_id: uuid.UUID, project_id: uuid.UUID | None, requester_id: uuid.UUID,
                      enhancement_id: uuid.UUID | None = None, error: dict | None = None) -> bool:
    """Hook of ``prompt_enhance.enhance``: success is the enhancement record, a failure is identified by its first call."""
    return _api_request(db, f"prompt enhancement {root_request_id}", request_kind="prompt_enhancement",
                        root_request_id=root_request_id, project_id=project_id, requester_id=requester_id, execution_policy=None,
                        slot=None, ok=error is None, error=error, source_table="ai_enhancements" if enhancement_id else None,
                        source_id=enhancement_id)


def write_task_draft(db: Session, *, root_request_id: uuid.UUID, project_id: uuid.UUID, requester_id: uuid.UUID | None,
                     error: dict | None = None) -> bool:
    """Hook of ``stages.draft_task`` (the API path; an operation records the draft itself). The draft stores nothing else,
    so its own first ``ai_calls`` row is its source."""
    return _api_request(db, f"task draft {root_request_id}", request_kind="task_draft", root_request_id=root_request_id,
                        project_id=project_id, requester_id=requester_id, execution_policy=None, slot="modeling",
                        ok=error is None, error=error, source_table=None, source_id=None)


# --------------------------------------------------------------------------------------------------------------------------
# events: what happened to a request's result after its outcome was written (design §9). Append-only, never an update.
# --------------------------------------------------------------------------------------------------------------------------

#: Artifact types :func:`producer_of` resolves (a checkpoint's object types map onto these, see ``checkpoints``).
ARTIFACT_TYPES = ("model_revision", "part_drawing", "assembly_revision", "drawing_document_version", "engineering_spec_version")


def _owner_of_node_run(db: Session, node_run_id: uuid.UUID | None) -> tuple[str, uuid.UUID] | None:
    """The request that ran a node: the operation that owns its run (the latest, should several name it), else the run."""
    if node_run_id is None:
        return None
    run_id = db.scalar(select(NodeRun.run_id).where(NodeRun.id == node_run_id))
    if run_id is None:
        return None
    op_id = db.scalar(select(AiOperation.id).where(AiOperation.run_id == run_id).order_by(AiOperation.created_at.desc(), AiOperation.id.desc()).limit(1))
    return ("ai_operations", op_id) if op_id is not None else ("workflow_runs", run_id)


def _has_outcome(db: Session, source_table: str, source_id: uuid.UUID) -> bool:
    return db.scalar(select(AiRequestOutcome.id).where(AiRequestOutcome.source_table == source_table,
                                                       AiRequestOutcome.source_id == source_id).limit(1)) is not None


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def producer_of(db: Session, artifact_type: str, artifact_id: Any) -> tuple[str, uuid.UUID] | None:
    """``(source_table, source_id)`` of the request that produced an artifact, or None when no outcome can be named: a part,
    a workflow or an appearance has no producer; an artifact made outside any node (a person's own edit) has none; a drawing
    document version or a spec version is its own request's source only when an outcome with that source exists. Never raises
    for an unknown id (None)."""
    oid = _as_uuid(artifact_id)
    if oid is None:
        return None
    if artifact_type == "model_revision":
        from ..models import ModelRevision

        return _owner_of_node_run(db, db.scalar(select(ModelRevision.node_run_id).where(ModelRevision.id == oid)))
    if artifact_type == "part_drawing":
        from ..models import Drawing

        return _owner_of_node_run(db, db.scalar(select(Drawing.node_run_id).where(Drawing.id == oid)))
    if artifact_type == "assembly_revision":
        from ..models import AssemblyRevision

        return _owner_of_node_run(db, db.scalar(select(AssemblyRevision.node_run_id).where(AssemblyRevision.id == oid)))
    if artifact_type == "drawing_document_version":
        # a version an operation made is reached by that operation's own undo, which names the operation
        return ("drawing_document_versions", oid) if _has_outcome(db, "drawing_document_versions", oid) else None
    if artifact_type == "engineering_spec_version":
        if _has_outcome(db, "engineering_spec_versions", oid):
            return ("engineering_spec_versions", oid)
        planning = db.scalar(select(EngineeringSpecVersion.planning).where(EngineeringSpecVersion.id == oid))
        return _owner_of_node_run(db, _as_uuid((planning or {}).get("node_run_id")) if isinstance(planning, dict) else None)
    return None


def _clean_ref(ref: dict[str, Any] | None) -> dict[str, Any]:
    """Ids and codes only: strings (cut), numbers, booleans, null, and short lists of those. Nothing nested, no prose."""
    out: dict[str, Any] = {}
    for key, value in (ref or {}).items():
        if isinstance(value, uuid.UUID):
            value = str(value)
        if value is None or isinstance(value, (bool, int, float)):
            out[str(key)[:40]] = value
        elif isinstance(value, str):
            out[str(key)[:40]] = value[:120]
        elif isinstance(value, (list, tuple)):
            out[str(key)[:40]] = [str(v)[:120] if not isinstance(v, (bool, int, float)) else v for v in list(value)[:50]
                                  if isinstance(v, (str, bool, int, float, uuid.UUID))]
    return out


def event(db: Session, kind: str, *, source: tuple[str, Any] | None = None, artifact: tuple[str, Any] | None = None,
          generation: int | None = None, actor: Any = None, ref: dict[str, Any] | None = None, dedupe_key: str | None = None) -> bool:
    """Append one ``ai_outcome_events`` row to the outcome of the request named by ``source`` ``(table, id)`` or by the
    producer of ``artifact`` ``(type, id)`` (:func:`producer_of`): the outcome of ``generation`` when given (a reopened
    operation's closing end), else the latest. True when a row was appended.

    Nothing is written when the request has no outcome (it ended before outcomes existed, or its outcome write failed) or when
    the ``dedupe_key`` was already used (a replayed human action). ``actor`` is a person (a user or an id) or None (the main
    agent, the system). The writer contract of :func:`_guarded` holds: flush outside, one savepoint, never raises. The outcome
    row itself is never touched."""
    db.flush()
    target = source or artifact
    try:
        with db.begin_nested():
            target = source if source is not None else (producer_of(db, *artifact) if artifact is not None else None)
            if target is None:
                return False
            table, source_id = target[0], _as_uuid(target[1])
            if source_id is None:
                return False
            q = select(AiRequestOutcome.id).where(AiRequestOutcome.source_table == table, AiRequestOutcome.source_id == source_id)
            if generation is not None:
                q = q.where(AiRequestOutcome.source_generation == generation)
            outcome_id = db.scalar(q.order_by(AiRequestOutcome.source_generation.desc()).limit(1))
            if outcome_id is None:
                log.debug("no outcome of %s %s to append a %s event to", table, source_id, kind)
                return False
            actor_id = _as_uuid(getattr(actor, "id", actor)) if actor is not None else None
            values: dict[str, Any] = {"id": uuid.uuid4(), "outcome_id": outcome_id, "kind": kind,
                                      "actor_kind": "human" if actor_id else None, "actor_user_id": actor_id,
                                      "actor_agent_id": None, "ref": _clean_ref(ref), "dedupe_key": dedupe_key}
            # no conflict target: the only other unique index is the primary key; a used dedupe key appends nothing
            inserted = db.execute(pg_insert(AiOutcomeEvent).values(**values).on_conflict_do_nothing()
                                  .returning(AiOutcomeEvent.id)).scalar_one_or_none()
            return inserted is not None
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to change or fail the action it records
        log.exception("the %s event of %s was not recorded", kind, target)
        return False


def reopened(db: Session, source: tuple[str, Any], *, ref: dict[str, Any] | None = None, actor: Any = None) -> bool:
    """A request that had ended is queued again (a collaboration run reopened by ``engine.requeue_node`` or ``reopen_node``):
    append one ``retry`` event to its latest outcome, so that its next end is the next generation (:func:`_next_generation`).
    At most one event per outcome (``retry:<source id>:g<generation>``): a second reopening before the request ends again adds
    none. True when an event was appended; nothing is written (False) when the request has no outcome. Same writer contract
    as :func:`event`."""
    table, source_id = source[0], _as_uuid(source[1])
    if source_id is None:
        return False
    db.flush()
    try:
        with db.begin_nested():
            generation = db.scalar(select(func.max(AiRequestOutcome.source_generation))
                                   .where(AiRequestOutcome.source_table == table, AiRequestOutcome.source_id == source_id))
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to change or fail the action it records
        log.exception("the generation of %s was not read for a retry event", source)
        return False
    if generation is None:
        return False
    return event(db, "retry", source=(table, source_id), generation=generation, actor=actor, ref=ref,
                 dedupe_key=f"retry:{source_id}:g{generation}")
