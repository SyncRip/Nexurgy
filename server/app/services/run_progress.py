"""The execution process of a run as the person follows it: its stages, each stage's work units (spec chunks, part
definitions, …), the model calls behind them and the decisions taken on the way (assumptions, skipped checks, repairs).

Phase 1 of .trellis/tasks/10-17-agent-progress-visibility/design.md: built only from records the run already keeps —
node runs, assembly build steps, the AI call ledger, the spec version and the built revisions. Read only, and metadata
only, like ``GET /runs/{id}/ai-calls``: no prompt or reply text. A unit's work in progress shows once its stage
commits it (an assembly commits each definition as it is built; other stages when they end).

RC10: each stage lists its attempts apart; :func:`request_timings` is the request clock of the AI operations (the
assistant's operation views carry it).
"""

from __future__ import annotations

import json
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session, load_only

from .. import checks_ledger
from ..ai import diagnostics
from ..ai import retry as call_retry
from ..ai.trace import Usage
from ..models import (AiCall, AiOperation, AssemblyBuildStep, EngineeringSpecVersion, ModelRevision, NodeRun, OutboxEvent, Part,
                      WorkflowRun)
from . import run_progress_drawings
from .assemblies import spec_tree
from .engineering_spec import quantities

#: Bounds of one view; a run beyond them is cut and says so (``truncated``).
MAX_UNITS = 200
MAX_CALLS = 2000
MAX_DRAWINGS = 200
ACTIVE_NODE = ("pending", "ready", "running", "waiting_human")
_DecisionOwner = tuple[str, str]
_DecisionCopies = dict[tuple[_DecisionOwner, str], _DecisionOwner]
_SeenDecisions = dict[tuple[_DecisionOwner, str], dict[str, Any]]


@dataclass
class _Calls:
    """The model calls of one work unit, added up: ``count`` / ``failed`` HTTP requests (each an ai_calls row, RC11-A04:
    a detail names its logical call and its number in it, ``call_id`` / ``http_attempt``), ``usage`` the known / unknown /
    estimated tokens (RC11-A05)."""

    count: int = 0
    failed: int = 0
    # BHD1 AC28: logical repairs (a repair call's first HTTP request) and call retries (an HTTP request that repeated a
    # call after a transient failure, http_attempt > 1) are counted apart — a network retry is not another repair
    repairs: int = 0
    retries: int = 0
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    started_at: str | None = None
    last_error: dict[str, Any] | None = None
    purposes: list[str] = field(default_factory=list)
    details: list[dict[str, Any]] = field(default_factory=list)

    def add(self, row: Any) -> None:
        self.count += 1
        if row.purpose not in self.purposes:
            self.purposes.append(row.purpose)
        retry = isinstance(row.http_attempt, int) and row.http_attempt > 1
        self.retries += retry
        if row.purpose.endswith("_repair") and not retry:
            self.repairs += 1
        # simulated calls are never summed as usage
        usage = None if row.simulated else self.usage.add(row.tokens_in, row.tokens_out, estimated=bool(row.worst_case))
        self.latency_ms += row.latency_ms or 0
        started = _call_started(row)
        if started and (self.started_at is None or started < self.started_at):
            self.started_at = started
        if row.status != "ok":
            self.failed += 1
            self.last_error = _call_error(row.error)
        self.details.append({
            "id": str(row.id), "purpose": row.purpose, "attempt": row.attempt,
            "call_id": row.call_id, "http_attempt": row.http_attempt,
            "status": row.status, "simulated": row.simulated, "started_at": started,
            "latency_ms": row.latency_ms, "tokens_in": None if row.simulated else row.tokens_in,
            "tokens_out": None if row.simulated else row.tokens_out, "usage": usage,
            "request_id": row.response_request_id or row.error_request_id,
            "error": _call_error(row.error) if row.status != "ok" else None,
        })

    def merge(self, other: _Calls) -> None:
        for key in ("count", "failed", "repairs", "retries", "latency_ms"):
            setattr(self, key, getattr(self, key) + getattr(other, key))
        self.usage.merge(other.usage)
        self.purposes = list(dict.fromkeys([*self.purposes, *other.purposes]))
        self.details = sorted([*self.details, *other.details], key=lambda c: (c["started_at"] or "", c["id"]))
        self.started_at = self.details[0]["started_at"] if self.details else None
        self.last_error = next((c["error"] for c in reversed(self.details) if c["error"]), None)

    @property
    def status(self) -> str:
        return "failed" if self.details and self.details[-1]["status"] != "ok" else "done"

    def out(self, *, details: bool = True) -> dict[str, Any]:
        return {"count": self.count, "failed": self.failed, "repairs": self.repairs, "retries": self.retries,
                "tokens_in": self.usage.tokens_in, "tokens_out": self.usage.tokens_out, "usage": self.usage.out(),
                "latency_ms": self.latency_ms, "started_at": self.started_at,
                "purposes": self.purposes, "last_error": self.last_error, "details": self.details if details else []}


def view(db: Session, run: WorkflowRun) -> dict[str, Any]:
    """The progress view of ``run`` (caller checked access, as for the run detail)."""
    nodes = list(db.scalars(select(NodeRun).where(NodeRun.run_id == run.id)).all())
    calls, simulated, calls_cut = _calls(db, run.id)
    specs = _spec_versions(db, run, nodes)
    steps = _build_steps(db, run, nodes, specs, calls)
    revision_ids = {s.revision_id for rows in steps.values() for s in rows.values() if s.revision_id}
    revision_ids.update(rid for nr in nodes if (rid := _model_revision_id(nr)) is not None)
    revisions = _revisions(db, run.project_id, revision_ids)
    drawings, drawings_cut = run_progress_drawings.view(db, run, _ordered(run, nodes), limit=MAX_DRAWINGS)
    now = db.scalar(select(func.now())).astimezone(UTC)  # AC40: live budget estimates on the database clock
    stages, units_left = [], MAX_UNITS
    seen: _SeenDecisions = {}
    copies = _decision_copies(nodes, specs)
    for nr in _ordered(run, nodes):
        units = _units(nr, calls.get(nr.node_id, {}), steps.get(nr.id, {}), specs.get(nr.id), revisions, now)
        cut = len(units) > units_left
        units = units[:units_left]
        units_left -= len(units)
        for unit in units:
            unit["decisions"] = _unique_decisions(unit["decisions"], seen, ("unit", f"{nr.id}/{unit['key']}"), copies)
        stage_calls = _Calls()
        for c in calls.get(nr.node_id, {}).values():
            stage_calls.merge(c)
        stages.append({
            "node_id": nr.node_id,
            "node_type": nr.node_type,
            "label": _label(run, nr.node_id),
            "status": nr.status,
            "attempt": nr.attempt,
            "attempts": _attempts(nr),
            "started_at": _iso(nr.started_at),
            "finished_at": _iso(nr.finished_at),
            "units": units,
            "units_truncated": cut,
            "calls": stage_calls.out(details=False),
            "decisions": _stage_decisions(nr, seen, copies),
            "error": _error(nr.error),
            "stop": _stop(nr),
        })
    return {
        "run_id": str(run.id),
        "status": run.status,
        "policy": run.execution_policy,
        "simulated": simulated,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "totals": _totals(stages),
        "request_usage": _request_usage(db, run),
        "truncated": calls_cut or drawings_cut or any(s["units_truncated"] for s in stages),
        "stages": stages,
        "drawings": drawings,
    }


# --- sources -------------------------------------------------------------------------------------------------------


def _calls(db: Session, run_id: uuid.UUID) -> tuple[dict[str, dict[str, _Calls]], bool, bool]:
    """{node_id: {unit: calls}} in the order the units first called a model, whether any call was simulated, and
    whether the ledger was cut at :data:`MAX_CALLS`."""
    rows = db.execute(
        select(NodeRun.node_id, AiCall.id, AiCall.purpose, AiCall.status, AiCall.error, AiCall.latency_ms, AiCall.tokens_in,
               AiCall.tokens_out, AiCall.simulated, AiCall.created_at,
               AiCall.request["unit"].astext.label("unit"), AiCall.request["started_at"].astext.label("started_at"),
               AiCall.request["attempt"].label("attempt"), AiCall.request["call_id"].astext.label("call_id"),
               AiCall.request["http_attempt"].label("http_attempt"), AiCall.response["worst_case"].as_boolean().label("worst_case"),
               AiCall.response["request_id"].astext.label("response_request_id"),
               AiCall.error["request_id"].astext.label("error_request_id"))
        .join(NodeRun, NodeRun.id == AiCall.node_run_id)
        .where(NodeRun.run_id == run_id).order_by(AiCall.created_at, AiCall.id).limit(MAX_CALLS + 1)
    ).all()
    out: dict[str, dict[str, _Calls]] = defaultdict(dict)
    for r in sorted(rows[:MAX_CALLS], key=lambda row: (_call_started(row) or "", str(row.id))):
        out[r.node_id].setdefault(r.unit or r.purpose, _Calls()).add(r)
    for units in out.values():  # first call first (created_at is the commit's transaction start, not the call's)
        ordered = sorted(units.items(), key=lambda kv: kv[1].started_at or "")
        units.clear()
        units.update(ordered)
    return out, any(r.simulated for r in rows), len(rows) > MAX_CALLS


def _build_steps(db: Session, run: WorkflowRun, nodes: list[NodeRun], specs: dict[uuid.UUID, EngineeringSpecVersion],
                 calls: dict[str, dict[str, _Calls]]) -> dict[uuid.UUID, dict[str, AssemblyBuildStep]]:
    """Build records for only the definitions the bounded view can display, using their existing unique index."""
    out: dict[uuid.UUID, dict[str, AssemblyBuildStep]] = defaultdict(dict)
    wanted: list[tuple[str, uuid.UUID, str]] = []
    left = MAX_UNITS
    for nr in _ordered(run, nodes):
        definitions = _part_definitions(specs.get(nr.id)) if nr.node_type == "assembly_from_spec" else []
        for definition in definitions[:left]:
            wanted.append((f"node_run:{nr.id}", specs[nr.id].id, definition["key"]))
        keys = {f"definition:{d['key']}" for d in definitions}
        count = 1 if nr.node_type in ("model_3d", "drawing_reconstruct") else len(definitions) + len(set(calls.get(nr.node_id, {})) - keys)
        left = max(0, left - count)
        if not left:
            break
    if not wanted:
        return out
    # node_run_id alone has no index. The exact (scope, spec version, definition) tuple also avoids loading
    # hidden revisions or presenting a clipped-away build record as an unstarted visible definition.
    rows = db.scalars(select(AssemblyBuildStep).where(
        tuple_(AssemblyBuildStep.scope, AssemblyBuildStep.spec_version_id, AssemblyBuildStep.definition_key).in_(wanted),
        AssemblyBuildStep.node_run_id.in_([nr.id for nr in nodes]), AssemblyBuildStep.project_id == run.project_id,
    )).all()
    for step in rows:
        out[step.node_run_id].setdefault(step.definition_key, step)
    return out


def _spec_versions(db: Session, run: WorkflowRun, nodes: list[NodeRun]) -> dict[uuid.UUID, EngineeringSpecVersion]:
    """Resolve each assembly's exact input; a not-yet-started stage follows its own incoming spec edge."""
    by_node = {nr.node_id: nr for nr in nodes}
    wanted: dict[uuid.UUID, uuid.UUID] = {}
    for nr in nodes:
        if nr.node_type != "assembly_from_spec":
            continue
        value = (nr.inputs or {}).get("spec")
        if not isinstance(value, dict):
            value = (nr.outputs or {}).get("assembly")
        if not isinstance(value, dict):
            for edge in (run.graph_snapshot or {}).get("edges") or []:
                if edge.get("target") == nr.node_id and edge.get("target_port") == "spec":
                    parent = by_node.get(edge.get("source"))
                    value = (parent.outputs or {}).get(edge.get("source_port")) if parent else None
                    break
        version_id = _uuid(value.get("spec_version_id")) if isinstance(value, dict) else None
        if version_id is not None:
            wanted[nr.id] = version_id
    versions = {v.id: v for v in db.scalars(select(EngineeringSpecVersion).where(
        EngineeringSpecVersion.id.in_(set(wanted.values())), EngineeringSpecVersion.project_id == run.project_id,
    )).all()} if wanted else {}
    return {nid: versions[vid] for nid, vid in wanted.items() if vid in versions}


def _revisions(db: Session, project_id: uuid.UUID, ids: set[uuid.UUID]) -> dict[uuid.UUID, ModelRevision]:
    return {r.id: r for r in db.scalars(select(ModelRevision).join(Part, Part.id == ModelRevision.part_id)
            .where(ModelRevision.id.in_(ids), Part.project_id == project_id)
            .options(load_only(ModelRevision.id, ModelRevision.part_id, ModelRevision.rev_no, ModelRevision.status,
                               ModelRevision.metrics, ModelRevision.ops, ModelRevision.checks, ModelRevision.ai_summary)))} if ids else {}


# --- shaping -------------------------------------------------------------------------------------------------------


def _ordered(run: WorkflowRun, nodes: list[NodeRun]) -> list[NodeRun]:
    """Stages in the order of the run's graph."""
    order = {n.get("id"): i for i, n in enumerate((run.graph_snapshot or {}).get("nodes") or [])}
    return sorted(nodes, key=lambda nr: (order.get(nr.node_id, len(order)), nr.started_at or datetime.max.replace(tzinfo=UTC)))


def _label(run: WorkflowRun, node_id: str) -> str | None:
    node = next((n for n in (run.graph_snapshot or {}).get("nodes") or [] if n.get("id") == node_id), None)
    return (node or {}).get("label") or None


def _units(nr: NodeRun, calls: dict[str, _Calls], steps: dict[str, AssemblyBuildStep],
           spec: EngineeringSpecVersion | None, revisions: dict[uuid.UUID, ModelRevision], now: datetime) -> list[dict[str, Any]]:
    """The stage's work units: the spec's part definitions for an assembly stage (built or not yet), then every other
    unit that called a model (spec chunks, placement, …)."""
    units: list[dict[str, Any]] = []
    seen: set[str] = set()
    if nr.node_type in ("model_3d", "drawing_reconstruct"):
        return [_model_unit(nr, calls, revisions.get(_model_revision_id(nr)))]
    if nr.node_type == "assembly_from_spec" and spec is not None:
        content = spec.content or {}
        quantity = quantities(content)
        for d in _part_definitions(spec):
            key = f"definition:{d['key']}"
            seen.add(key)
            units.append(_definition_unit(nr, key, d, quantity.get(d["key"], {}).get("total", 0),
                                          steps.get(d["key"]), calls.get(key), revisions, now))
    for key, c in calls.items():
        if key in seen:
            continue
        units.append({"key": key, "kind": key.split(":", 1)[0], "title": None, "quantity": None,
                      "status": c.status, "attempts": None,
                      "revision": None, "calls": c.out(), "decisions": _repair(c),
                      "error": c.last_error if c.status == "failed" else None})
    return units


def _part_definitions(spec: EngineeringSpecVersion | None) -> list[dict[str, Any]]:
    if spec is None:
        return []
    content = spec.content or {}
    reachable = spec_tree(content)["definitions"]
    return [d for d in content.get("definitions") or []
            if isinstance(d, dict) and d.get("kind") != "assembly" and d.get("key") in reachable]


def _model_revision_id(nr: NodeRun) -> uuid.UUID | None:
    value = (nr.outputs or {}).get("model")
    return _uuid(value.get("revision_id")) if isinstance(value, dict) and value.get("type") == "model" else None


def _model_unit(nr: NodeRun, calls: dict[str, _Calls], revision: ModelRevision | None) -> dict[str, Any]:
    combined = _Calls()
    for value in calls.values():
        combined.merge(value)
    if nr.status == "waiting_human":
        status = "needs_clarification"
    elif nr.status in ACTIVE_NODE:
        status = "pending"
    elif nr.status == "succeeded" and revision is not None:
        status = "built"
    else:
        status = "failed" if nr.status == "failed" else "not_started"
    return {"key": "model", "kind": "model", "title": None, "quantity": 1, "status": status,
            "attempts": nr.attempt, "revision": _revision_out(revision), "calls": combined.out() if combined.count else None,
            "decisions": [*_revision_decisions(revision), *_repair(combined)], "error": _error(nr.error)}


def _definition_unit(nr: NodeRun, key: str, d: dict, quantity: int, step: AssemblyBuildStep | None, calls: _Calls | None,
                     revisions: dict[uuid.UUID, ModelRevision], now: datetime) -> dict[str, Any]:
    outcome = step.outcome if step is not None and isinstance(step.outcome, dict) else {}
    running = _open_execution(outcome.get("unit_budget"), nr)
    if step is not None and running is None:
        status = step.status
    else:  # not built yet (or being modelled now): still to come while the stage runs, else it never started
        status = "pending" if nr.status in ACTIVE_NODE else "not_started"
    rev = revisions.get(step.revision_id) if step is not None and step.revision_id else None
    decisions: list[dict[str, Any]] = []
    for a in outcome.get("assumptions") or []:
        if isinstance(a, dict):
            owner = {"type": "model_revision", "id": str(rev.id), "rev_no": rev.rev_no} if rev else None
            decisions.append(_assumption({**a, "owner": a.get("owner") or owner}))
    decisions += _revision_decisions(rev)
    check = outcome.get("check") if isinstance(outcome.get("check"), dict) else {}
    skipped = [s.get("check") for s in check.get("skipped") or [] if isinstance(s, dict) and s.get("check")]
    if skipped:  # the checks Turbo closed for it (its conformance verdict is the check status itself)
        decisions.append({"kind": "check_skipped", "checks": skipped})
    if calls is not None:
        decisions += _repair(calls)
    return {
        "key": key,
        "kind": "definition",
        "title": d.get("name") or d.get("key"),
        "quantity": quantity or None,
        "status": status,
        "attempts": step.attempts if step is not None else None,
        "source": step.source if step is not None else None,
        "revision": _revision_out(rev),
        # AC35: a revision this step did not model (an existing part's, another build's); None: unknown (no revision,
        # or one saved before revisions recorded their node run)
        "reused": True if outcome.get("reused_from") else (None if rev is None or rev.node_run_id is None else rev.node_run_id != nr.id),
        "calls": calls.out() if calls is not None else None,
        "decisions": decisions,
        "error": _error(step.error) if step is not None and running is None else None,  # running: not failed (again) yet
        "budget": _unit_budget(outcome.get("unit_budget"), running, now),
    }


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _open_execution(ledger: Any, nr: NodeRun) -> dict[str, Any] | None:
    """K3: the execution of a definition this attempt of its step opened and has not closed — it is modelled now (its
    row reads not started, or an earlier failure, until it ends); one an earlier attempt left open crashed."""
    runs = ledger.get("executions") if isinstance(ledger, dict) else None
    last = runs[-1] if isinstance(runs, list) and runs and isinstance(runs[-1], dict) else None
    return last if last and nr.status in ACTIVE_NODE and last.get("ended_at") is None and last.get("attempt") == nr.attempt else None


def _unit_budget(ledger: Any, running: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    """K3: a definition's own CAD time (``assembly_unit_budget/1`` on its build step, kept across attempts): its cap, the
    seconds every extension added, the seconds used, what remains (``orchestration._unit_limit`` less the seconds used),
    the layer that bound its latest window (unit / node / run), that window, since when the execution of this attempt
    runs, and each extension (policy or a person's approval).

    AC40: ``used_s`` / ``remaining_s`` are the settled ledger, which the open execution joins only when it closes. While
    it runs, ``elapsed_open_s`` is its time so far on the database clock ``now`` (``server_now``) and
    ``remaining_live_s`` what remains once it is charged what its window allows of that time (the ledger's own estimate,
    ``orchestration._unit_close``): never negative, 0 at the deadline; settled, it equals ``remaining_s``."""
    if not isinstance(ledger, dict):
        return None
    extensions = [e for e in ledger.get("extensions") or [] if isinstance(e, dict)]
    runs = [e for e in ledger.get("executions") or [] if isinstance(e, dict)]
    cap, used = _num(ledger.get("cap_s")), _num(ledger.get("used_s"))
    extended = sum(_num(e.get("seconds")) or 0.0 for e in extensions)
    last = runs[-1] if runs else {}
    window = _num(last.get("window_s"))
    remaining = round(max(0.0, cap + extended - used), 3) if cap is not None and used is not None else None
    started = _parse(running.get("started_at")) if running else None
    elapsed = max(0.0, (now - started).total_seconds()) if started is not None else None
    charged = min(elapsed, window) if elapsed is not None and window is not None else elapsed or 0.0
    return {"cap_s": cap, "extended_s": extended, "used_s": used, "remaining_s": remaining,
            "window_s": window, "bound": last.get("bound"),
            "running_since": running.get("started_at") if running else None,
            "elapsed_open_s": round(elapsed, 3) if elapsed is not None else None,
            "remaining_live_s": round(max(0.0, remaining - charged), 3) if remaining is not None else None,
            "server_now": now.isoformat(),
            "extensions": [{k: e.get(k) for k in ("seq", "seconds", "source")} for e in extensions]}


def _stop(nr: NodeRun) -> dict[str, Any] | None:
    """J / K7: why a finished step started no further unit — its value's ``units`` (an assembly's definitions, a drawing
    step's packages): what stopped it and how many units were started / never started. None while it runs (a continue
    keeps the outputs of the attempt before it)."""
    if nr.status in ACTIVE_NODE:
        return None
    for value in (nr.outputs or {}).values():
        units = value.get("units") if isinstance(value, dict) else None
        if isinstance(units, dict) and units.get("stopped_by"):
            return {"stopped_by": units["stopped_by"], "not_started": len(units.get("not_started") or []),
                    "started": len(units["started"]) if isinstance(units.get("started"), list) else None}
    return None


def _assumption(a: dict) -> dict[str, Any]:
    fields = ("id", "subject", "field", "adopted", "author", "unit", "trigger", "affected", "state",
              "problems", "confirmation", "replaced_by", "owner", "at", "alternatives", "sources")
    return {"kind": "assumption", "text": a.get("basis"), **{key: a.get(key) for key in fields}}


def _revision_out(revision: ModelRevision | None) -> dict[str, Any] | None:
    if revision is None:
        return None
    operations = Counter(op["type"] for op in revision.ops or []
                         if isinstance(op, dict) and isinstance(op.get("type"), str) and not op.get("suppressed"))
    return {"id": str(revision.id), "part_id": str(revision.part_id), "label": f"R{revision.rev_no}",
            "status": revision.status, "size": ((revision.metrics or {}).get("bbox") or {}).get("size"),
            "operations": [{"op": op, "count": count} for op, count in operations.items()]}


def _revision_decisions(revision: ModelRevision | None) -> list[dict[str, Any]]:
    if revision is None:
        return []
    # Structured check decisions are authoritative; older revisions only kept the model's assumption summaries.
    assumptions = (revision.checks or {}).get("assumptions") or (revision.ai_summary or {}).get("assumptions") or []
    owner = {"type": "model_revision", "id": str(revision.id), "rev_no": revision.rev_no}
    return [_assumption({**(a if isinstance(a, dict) else {"basis": a}),
                         "owner": (a.get("owner") if isinstance(a, dict) else None) or owner})
            for a in assumptions if isinstance(a, (dict, str))]


def _repair(c: _Calls) -> list[dict[str, Any]]:
    return [{"kind": "repair", "count": c.repairs, "retries": c.retries}] if c.repairs or c.retries else []


def _stage_decisions(nr: NodeRun, seen: _SeenDecisions, copies: _DecisionCopies) -> list[dict[str, Any]]:
    """What the stage itself decided: its assumptions not owned by a unit's part revision (e.g. placement; a spec step's
    adopted values) and not already shown at an earlier stage, and the checks its ledger skipped (both known once the
    stage ended)."""
    out: list[dict[str, Any]] = []
    outputs = nr.outputs or {}
    spec = outputs.get("spec") if isinstance(outputs.get("spec"), dict) else {}
    for a in [*(outputs.get("assumptions") or []), *(spec.get("assumptions") or [])]:
        if not isinstance(a, dict):
            continue
        out.append(_assumption(a))
    ledger = checks_ledger.from_steps(nr.steps)
    skipped = sorted((ledger or {}).get("skipped") or {})
    if skipped:
        out.append({"kind": "check_skipped", "checks": skipped})
    scope = ("engineering_spec_version", str(spec["spec_version_id"])) if spec.get("spec_version_id") else ("node_run", str(nr.id))
    return _unique_decisions(out, seen, scope, copies)


def _decision_signature(decision: dict[str, Any]) -> str:
    return json.dumps([*(decision.get(k) for k in ("id", "subject", "field")),
                       decision.get("text") or decision.get("basis"), decision.get("adopted"), decision.get("unit")],
                      sort_keys=True, default=str)


def _decision_copies(nodes: list[NodeRun], specs: dict[uuid.UUID, EngineeringSpecVersion]) -> _DecisionCopies:
    """Only a verified source relationship makes equal records under different owners the same decision.

    Assembly revisions copy their exact input spec's assumptions. Deliveries repeat those same owner ids; model
    revisions have independent local ids and must never be merged merely because their wording is identical.
    """
    copies: _DecisionCopies = {}
    for nr in nodes:
        spec = specs.get(nr.id)
        assembly = (nr.outputs or {}).get("assembly")
        if spec is None or not isinstance(assembly, dict) or not assembly.get("assembly_revision_id"):
            continue
        owner = ("assembly_revision", str(assembly["assembly_revision_id"]))
        for assumption in (spec.content or {}).get("assumptions") or []:
            if isinstance(assumption, dict):
                copies[(owner, _decision_signature(assumption))] = ("engineering_spec_version", str(spec.id))
    return copies


def _merge_decision(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Enrich the first source projection without counting its inherited snapshots again.

    Source values and an already-final decision state stay authoritative. Older/thinner copies cannot erase
    metadata; a confirmation or replacement missing from the source projection must still become visible.
    Only these newly-created projection dictionaries are updated, never the saved source records.
    """
    for key, value in incoming.items():
        if key not in ("kind", "owner", "state") and existing.get(key) in (None, "", [], {}):
            existing[key] = value
    if existing.get("state") not in ("person", "confirmed", "corrected", "replaced") and incoming.get("state"):
        existing["state"] = incoming["state"]
    if existing.get("author") == "person":
        existing["state"] = "person"
    elif existing.get("replaced_by"):
        existing["state"] = "replaced"
    elif existing.get("state") not in ("confirmed", "corrected", "replaced"):
        confirmation = existing.get("confirmation")
        if isinstance(confirmation, dict) and confirmation.get("decision") in ("confirmed", "corrected"):
            existing["state"] = confirmation["decision"]


def _unique_decisions(decisions: list[dict[str, Any]], seen: _SeenDecisions,
                      scope: _DecisionOwner, copies: _DecisionCopies) -> list[dict[str, Any]]:
    out = []
    for decision in decisions:
        if decision["kind"] == "assumption":
            raw = decision.get("owner")
            owner = (str(raw["type"]), str(raw["id"])) if isinstance(raw, dict) and raw.get("type") and raw.get("id") else scope
            signature = _decision_signature(decision)
            identity = f"id:{decision['id']}" if decision.get("id") else f"content:{signature}"
            key = (copies.get((owner, signature), owner), identity)
            if key in seen:
                _merge_decision(seen[key], decision)
                continue
            seen[key] = decision
        out.append(decision)
    return out


def _error(err: Any) -> dict[str, Any] | None:
    """The public part of a failure: what failed, why, and the recovery the person can take."""
    if not isinstance(err, dict) or not err:
        return None
    # Even node/build messages can originate in provider exceptions and quote a private prompt. The failure's
    # code, category and recovery are the public explanation; neither message nor nested details is metadata.
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    budget = details.get("budget")
    checker = details.get("checker") if isinstance(details.get("checker"), dict) else {}
    return {**{k: err.get(k) for k in ("code", "stage", "recovery", "failure_class") if isinstance(err.get(k), str)},
            "diagnostic_code": _diagnostic_code(err),
            # BHD1 AC28: what the checker itself could not do (reference | selection), never its message
            **({"checker_stage": checker["stage"]} if checker.get("stage") in ("reference", "selection") else {}),
            # K7: the limit involved (unit / run_time / node_time / calls / cancelled / lease_lost) in numbers only: seconds,
            # or requests for the calls cap
            **({"budget": {k: budget[k] for k in ("layer", "limit_s", "used_s", "remaining_s", "limit", "used", "remaining") if k in budget}}
               if isinstance(budget, dict) else {})}


def _call_error(err: Any) -> dict[str, Any]:
    # Match /ai-calls: provider exception messages may quote requests; only their public code/class may leave the ledger.
    return {"code": err.get("code") if isinstance(err, dict) else None, "failure_class": call_retry.row_class(err),
            "diagnostic_code": _diagnostic_code(err)}


def _diagnostic_code(err: Any) -> str | None:
    if not isinstance(err, dict):
        return None
    code = diagnostics.code_of(err.get("code") if isinstance(err.get("code"), str) else None,
                               err.get("message") if isinstance(err.get("message"), str) else None)
    return code if code != "unknown" else None


def _is_legacy_model_note(assumption: dict[str, Any]) -> bool:
    """Match the frontend's isLegacyModelNote: plain modeling notes are not structured decisions."""
    return (bool(assumption.get("basis") or assumption.get("text"))
            and assumption.get("adopted") is None
            and assumption.get("confirmation") is None and assumption.get("replaced_by") is None
            and not any(assumption.get(key) for key in (
                "subject", "field", "author", "unit", "trigger", "state", "problems", "affected", "alternatives", "sources")))


def _totals(stages: list[dict[str, Any]]) -> dict[str, int | None]:
    units = [u for s in stages for u in s["units"]]
    return {
        "calls": sum(s["calls"]["count"] for s in stages),
        "failed_calls": sum(s["calls"]["failed"] for s in stages),
        "tokens_in": _usage_sum([s["calls"]["tokens_in"] for s in stages]),
        "tokens_out": _usage_sum([s["calls"]["tokens_out"] for s in stages]),
        "usage": {k: sum(s["calls"]["usage"][k] for s in stages) for k in Usage().out()},
        "assumptions": sum(1 for x in [*(d for u in units for d in u["decisions"]), *(d for s in stages for d in s["decisions"])]
                           if x["kind"] == "assumption" and not _is_legacy_model_note(x)),
        "units": sum(1 for u in units if u["kind"] in ("definition", "model")),
        "units_built": sum(1 for u in units if u["kind"] in ("definition", "model") and u["status"] == "built"),
    }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _request_usage(db: Session, run: WorkflowRun) -> dict[str, int] | None:
    """RC11-A05: the usage of the whole request this run works for (:func:`request_groups`), so no manager / main-agent
    scope is left out: the calls of every operation of the request (``ai_operation_id``: the main agent's turns,
    planners) and the node calls of every run they started. None for a run no AI operation started."""
    owners = list(db.scalars(select(AiOperation).where(AiOperation.run_id == run.id)))
    if not owners:
        return None
    request, groups = request_groups(db, owners)
    ops = [o for rid in {request[o.id] for o in owners} for o in groups[rid]]
    runs = {run.id} | {o.run_id for o in ops if o.run_id}
    rows = db.execute(select(AiCall.tokens_in, AiCall.tokens_out, AiCall.response["worst_case"].as_boolean())
                      .where(AiCall.simulated.is_(False),
                             or_(AiCall.ai_operation_id.in_([o.id for o in ops]),
                                 AiCall.node_run_id.in_(select(NodeRun.id).where(NodeRun.run_id.in_(runs)))))).all()
    usage = Usage()
    for tokens_in, tokens_out, worst_case in rows:
        usage.add(tokens_in, tokens_out, estimated=bool(worst_case))
    return {"operations": len(ops), "runs": len(runs), "calls": len(rows), **usage.out()}


def _attempts(nr: Any) -> list[dict[str, Any]]:
    """RC10-A04: each attempt of a stage apart — the finished ones from their ``attempt`` rows (workflow.engine), the
    current one (and the only one of a stage from before those rows) from the node's own columns."""
    out = []
    for s in nr.steps or []:
        detail = s.get("detail") if isinstance(s, dict) and s.get("kind") == checks_ledger.ATTEMPT_KIND else None
        if isinstance(detail, dict):
            out.append({"attempt": s.get("attempt"), "started_at": detail.get("started_at"), "finished_at": s.get("at"),
                        "status": detail.get("status"), "code": detail.get("code")})
    if nr.started_at is not None and nr.attempt not in {a["attempt"] for a in out}:
        code = nr.error.get("code") if isinstance(nr.error, dict) and nr.status == "failed" else None
        out.append({"attempt": nr.attempt, "started_at": _iso(nr.started_at), "finished_at": _iso(nr.finished_at),
                    "status": nr.status, "code": code})
    return out


# --- the request clock (RC10-A01..A04) -----------------------------------------------------------------------------

_LIVE = ("pending", "running")
#: Wake states of a completion that still has to wake its main agent (:func:`wake_states`).
WAKING = ("pending", "assigned")
_ENGINE_FACTS = ("t0", "t0_at", "t0_operation_id", "t_useful_s", "t_delivered_s", "t_conformant_s", "useful",
                 "timely_delivery", "fully_conformant")
_MAX_CHAIN = 20


def request_timings(db: Session, ops: list[AiOperation], *, spans: bool = False
                    ) -> tuple[dict[uuid.UUID, uuid.UUID], dict[uuid.UUID, dict[str, Any]]]:
    """The request each operation of ``ops`` counts for (:func:`_request_id`) and the clock of each of them that is a
    request (an operation the person's message started), read only.

    Every value is a server event as recorded, never an estimate: ``accepted_at`` (the root's creation, when the request
    message was accepted); ``terminal_at`` (every operation of the request finished and no completion wake is pending;
    None while it runs or waits for the person); ``chain``: the first request of the ``retry_of`` chain — the cumulative
    clock starts at its ``accepted_at`` — and this request's ``attempt`` number in it; ``activity`` (A03): what the
    request does now, the latest-started of its open spans and of its live marker (``result.activity``: a model request
    or a backoff wait, :class:`app.ai.retry.Activity`) as ``{kind, detail, since, source}``, None once it is terminal or
    waits only for the person. Apart from these events, a live main-agent request may carry ``estimate``
    (:func:`app.services.request_estimate.estimate`): how long such requests took here, labelled an estimate wherever
    shown and never a clock value.

    With ``spans`` (one operation's view) also the recorded intervals: ``queue`` (a main-agent turn created → claimed),
    ``turn`` (claimed → finished), ``step`` (a turn's tool call), ``operation`` (another operation of the request),
    ``node_attempt`` (one attempt of a stage of its run: retries apart), and ``engine``: each modeling record's own
    facts as the engine wrote them (t0 / t0_at / t0_operation_id, t_useful_s / t_delivered_s / t_conformant_s in seconds
    from that t0, first_useful_s). No observed interval is written here: download availability is sampled by the
    acceptance harness and reported on its own."""
    from .assistant import TERMINAL
    from .request_estimate import estimate

    if not ops:
        return {}, {}
    request, groups = request_groups(db, ops)
    roots = [o for o in ops if request[o.id] == o.id]
    live = {rid for rid, group in groups.items() if any(o.status in _LIVE for o in group)}
    runs = {o.run_id for rid, group in groups.items() if spans or rid in live for o in group if o.run_id}
    nodes: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for row in db.execute(select(NodeRun.run_id, NodeRun.node_id, NodeRun.node_type, NodeRun.status, NodeRun.attempt,
                                 NodeRun.started_at, NodeRun.finished_at, NodeRun.error,
                                 func.jsonb_path_query_array(NodeRun.steps, cast(f'$[*] ? (@.kind == "{checks_ledger.ATTEMPT_KIND}")', JSONPATH)).label("steps"))
                          .where(NodeRun.run_id.in_(runs)).order_by(NodeRun.started_at)).all() if runs else []:
        nodes[row.run_id].append(row)
    wake = wake_states(db, [o for rid, group in groups.items() if rid not in live for o in group])
    first = _chain_starts(db, roots, request)
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for root in roots:
        group = groups[root.id]
        terminal = all(o.status in TERMINAL and wake.get(o.id) not in WAKING for o in group)
        first_id, first_at, attempt = first[root.id]
        timing: dict[str, Any] = {
            "accepted_at": _iso(root.created_at),
            "terminal_at": _iso(max(o.finished_at or o.updated_at for o in group)) if terminal else None,
            "chain": {"attempt": attempt, "first_operation_id": str(first_id), "accepted_at": _iso(first_at)},
            "activity": None,
        }
        if spans or root.id in live:
            found, candidates = _spans(group, nodes)
            marker = (root.result or {}).get("activity") if isinstance(root.result, dict) else None
            if isinstance(marker, dict) and marker.get("since") and not marker.get("until"):
                candidates.append({"kind": marker.get("kind"), "detail": marker.get("detail"), "since": marker["since"],
                                   "source": "marker"})
            if root.id in live and candidates:
                timing["activity"] = max(candidates, key=lambda c: _at(c["since"]))
            if root.id in live and (guess := estimate(db, root)) is not None:
                timing["estimate"] = guess  # 11-27-ux-first-minutes A: apart from the clock, on a live request only
            if spans:
                timing["spans"] = sorted(found, key=lambda s: (s["start"] is None, _at(s["start"])))
                timing["engine"] = [_engine_facts(o) for o in group if isinstance((o.result or {}).get("engine"), dict)]
        out[root.id] = timing
    return {o.id: request[o.id] for o in ops}, out


def _spans(group: list[AiOperation], nodes: dict[uuid.UUID, list[Any]]) -> tuple[list[dict], list[dict]]:
    """The recorded intervals of a request's operations and the activities of those still open (A03)."""
    from .assistant import TERMINAL
    from .orchestrator import is_turn

    spans: list[dict[str, Any]] = []
    open_: list[dict[str, Any]] = []

    def add(kind: str, op: AiOperation, start: Any, end: Any, status: Any, activity: tuple[str, Any] | None, **extra: Any) -> None:
        span = {"kind": kind, "operation_id": str(op.id), "start": _iso_text(start), "end": _iso_text(end), "status": status, **extra}
        spans.append(span)
        if activity is not None and span["start"]:
            open_.append({"kind": activity[0], "detail": activity[1], "since": span["start"], "source": kind})

    for op in group:
        result = op.result if isinstance(op.result, dict) else {}
        live = op.status in _LIVE
        if is_turn(op):
            claimed = result.get("claimed_at")
            add("queue", op, op.created_at, claimed or (op.finished_at if op.status in TERMINAL else None), None,
                ("queued", None) if op.status == "pending" else None)
            steps = [s for s in result.get("steps") or [] if isinstance(s, dict)]
            running = op.status == "running"
            for s in steps:
                add("step", op, s.get("started_at"), s.get("finished_at"), s.get("status"),
                    ("tool_step", s.get("tool")) if running and s.get("status") == "running" else None,
                    tool=s.get("tool"), index=s.get("index"))
            if claimed:  # its model requests show through the activity marker (tool_agent), not from this span
                add("turn", op, claimed, op.finished_at, op.status, ("worker_job", op.kind) if running else None)
        else:
            add("operation", op, op.created_at, op.finished_at, op.status,
                (("queued" if op.status == "pending" else "worker_job"), op.kind) if live else None, operation_kind=op.kind)
        for nr in nodes.get(op.run_id, []) if op.run_id else []:
            for a in _attempts(nr):
                add("node_attempt", op, a["started_at"], a["finished_at"], a["status"],
                    ("worker_job", nr.node_type) if live and a["status"] == "running" else None,
                    node_id=nr.node_id, node_type=nr.node_type, attempt=a["attempt"], code=a["code"])
        engine = result.get("engine") if isinstance(result.get("engine"), dict) else {}
        mark = (engine.get("timeline") or [None])[-1]
        if live and isinstance(mark, dict) and mark.get("at"):  # the engine's last stored mark (its worker jobs)
            open_.append({"kind": "worker_job", "detail": mark.get("stage"), "since": _iso_text(mark["at"]), "source": "engine"})
    return spans, open_


def _engine_facts(op: AiOperation) -> dict[str, Any]:
    record = op.result["engine"]
    facts = record.get("facts") if isinstance(record.get("facts"), dict) else {}
    limits = (record.get("ledger") or {}).get("limits") or {}
    return {"operation_id": str(op.id), **{k: facts[k] for k in _ENGINE_FACTS if k in facts},
            "first_useful_s": limits.get("first_useful_s")}


def _chain_starts(db: Session, roots: list[AiOperation], request: dict[uuid.UUID, uuid.UUID]
                  ) -> dict[uuid.UUID, tuple[uuid.UUID, datetime, int]]:
    """A04: (first request, its accepted time, this request's attempt number) of each root's ``retry_of`` chain; a
    retried operation that was not a request itself stands for the request it worked for (``request``)."""
    known: dict[uuid.UUID, tuple[uuid.UUID | None, datetime]] = {
        r.id: (request.get(r.retry_of, r.retry_of), r.created_at) for r in roots}
    wanted = {parent for parent, _ in known.values() if parent} - set(known)
    for _ in range(_MAX_CHAIN):
        if not wanted:
            break
        rows = db.execute(select(AiOperation.id, AiOperation.retry_of, AiOperation.created_at).where(AiOperation.id.in_(wanted))).all()
        known.update((i, (request.get(parent, parent), at)) for i, parent, at in rows)
        wanted = {request.get(parent, parent) for _, parent, _ in rows if parent} - set(known)
    out = {}
    for root in roots:
        current, attempt = root.id, 1
        while (parent := known[current][0]) in known and attempt < _MAX_CHAIN:
            current, attempt = parent, attempt + 1
        out[root.id] = (current, known[current][1], attempt)
    return out


def request_groups(db: Session, ops: list[AiOperation]
                   ) -> tuple[dict[uuid.UUID, uuid.UUID], dict[uuid.UUID, list[AiOperation]]]:
    """Every operation of the tasks of ``ops`` with the request it counts for (:func:`_request_id`), and each request's
    operations in creation order: the one grouping of a request's clock, its usage and its recovery
    (``checkpoints.recovery_states``)."""
    from .orchestrator import root_of

    if not ops:
        return {}, {}
    members = {o.id: o for o in ops}
    members.update((o.id, o) for o in db.scalars(select(AiOperation).where(
        AiOperation.conversation_id.in_({o.conversation_id for o in ops}),
        or_(AiOperation.id.in_({root_of(o) for o in ops}), AiOperation.request["root_op_id"].astext.in_({str(root_of(o)) for o in ops})),
        AiOperation.id.not_in(set(members)))))
    request = {o.id: _request_id(o, members.get) for o in members.values()}
    groups: dict[uuid.UUID, list[AiOperation]] = defaultdict(list)
    for o in sorted(members.values(), key=lambda o: (o.created_at, str(o.id))):
        groups[request[o.id]].append(o)
    return request, groups


def wake_states(db: Session, ops: list[AiOperation]) -> dict[uuid.UUID, str]:
    """The wake state of each operation's latest completion of its current generation (``operation_events``; none: it
    has none): one rule for the request clock and the recovery stage, as the client reads ``completion_events``."""
    from .operation_events import KIND

    generation = {o.id: o.generation for o in ops}
    rows = db.execute(select(OutboxEvent.ai_operation_id, OutboxEvent.ai_generation, OutboxEvent.ai_wake_state).where(
        OutboxEvent.kind == KIND, OutboxEvent.ai_operation_id.in_(list(generation))).order_by(OutboxEvent.ai_event_seq)
    ).all() if generation else []
    return {oid: state for oid, gen, state in rows if gen == generation[oid]}


def _request_id(op: Any, get: Callable[[uuid.UUID], Any]) -> uuid.UUID:
    """The request ``op`` works for: itself when the person's message started it — the root of its task, or a retry sent
    with a request message of its own (the person's Retry; the main agent's own retry, the CAP-07 redraw, is recorded
    under its turn's message) — else the request of what caused it: the operation that woke a continuation turn
    (``trigger.operation_id``), else the turn that started it, else its root."""
    from .orchestrator import root_of

    for _ in range(_MAX_CHAIN):
        req = op.request or {}
        if root_of(op) == op.id and not req.get("parent_op_id"):
            return op.id
        cause = get(_uuid((req.get("trigger") or {}).get("operation_id")) or _uuid(req.get("parent_op_id")) or root_of(op))
        if cause is None or cause.id == op.id:
            break
        if op.retry_of is not None and op.message_id != cause.message_id:
            return op.id
        op = cause
    return root_of(op)


#: The columns :func:`request_of` reads.
REQUEST_COLUMNS = (AiOperation.id, AiOperation.retry_of, AiOperation.request, AiOperation.message_id)


def request_of(db: Session, op: Any) -> uuid.UUID:
    """RC10: the request an operation works for (:func:`_request_id`, read from the database): the one whose clock it
    counts for and whose activity marker it writes. ``op``: an operation or a row of :data:`REQUEST_COLUMNS`."""
    return _request_id(op, lambda i: db.execute(select(*REQUEST_COLUMNS).where(AiOperation.id == i)).first())


def _parse(value: Any) -> datetime | None:
    """A recorded time (a datetime column or the ISO text of a JSON record), None when there is none."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        at = datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None
    return at if at is None or at.tzinfo else at.replace(tzinfo=UTC)


def _iso_text(value: Any) -> str | None:
    at = _parse(value)
    return at.astimezone(UTC).isoformat() if at is not None else None


def _at(value: Any) -> datetime:
    """For ordering: a missing time sorts first."""
    return _parse(value) or datetime.min.replace(tzinfo=UTC)


def _usage_sum(values: list[int | None]) -> int | None:
    return None if any(v is None for v in values) else sum(v for v in values if v is not None)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _call_started(row: Any) -> str | None:
    if isinstance(row.started_at, str):
        try:
            return datetime.fromisoformat(row.started_at).astimezone(UTC).isoformat()
        except ValueError:
            pass
    return _iso(row.created_at)
