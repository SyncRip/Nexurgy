"""Shared AI modeling core: request text (+ base revision, clarification answers) → checked revision.

One path for every entry (W6 parity): the workflow node ``model_3d`` (including
assistant CAD operations, which run through the workflow graph) and the retained
collaboration tool ``model_3d``. Every entry gets the same
requirement contract, the same server gate, the same independent check of the
exported STEP and the same failure codes (.trellis/tasks/archive/2026-10/10-08-cad-ai/design.md
§0.4, §0.7, §1, §2, §6):

- critical requirement facts missing / assumed → ``needs_clarification``, nothing built;
- check still failing after the repair budget → ``failed`` / ``requirements_not_met``,
  no revision (the failed spec and report stay in the steps); a checker that cannot
  evaluate the solid (exception, item not evaluated) is a failure too, never a save;
- in modify mode every changed op is covered by a requirement (agent validation), so a
  change is never saved unchecked; ``not_evaluated`` is only a modification that changed
  nothing measurable (fillets, chamfers, suppression);
- otherwise a revision whose ``requirements`` and ``checks.conformance`` are bound to
  exactly the STEP bytes it stores.

The drawing → STEP reconstruction (services/ai_reconstruct.py) runs through the same
function with ``drawing=`` (reconstruct mode of the agent): same gate, check and repair
budget, plus ``unsupported`` (nothing built) and the source provenance in ``checks``.

Turbo (W7; generation supplement D-01 / D-02): a reply that still asks gets exactly one more request in which every
question reads "decide this yourself and record it" (step ``turbo_decide``; both attempts' steps and calls are
returned); asking again after that fails with ``turbo_clarification_refused`` listing the questions. Every adopted
value becomes a decision record (:func:`turbo_assumptions`) with its trigger, basis and affected ids.

A server-resolved design definition of a new part (``design_context``, no base, no drawing) is compiled from its
frozen requirements by the requirement compiler (ai/modeling_engines.py): no model call, its STEP check
(``model.compile_check``) runs in every policy, and the revision's label says ``engine: requirements_compiler``.

CAD tools (``engine``, cad_engines/README.md §3): every design the modeling agent builds is a race of the CAD tool
workers under the request's tool policy (``engine_pipeline.RaceBuilder`` is the agent's ``build`` callback; ``check``
first reviews the race's candidates against the round's requirements, which chooses the winner, then checks the
winner's exact STEP), and the engine stage publishes the accepted winner (a modify request: from the base revision's
spec and exact stored STEP, one reviewed edit at a time). ``fully_conformant`` saves the final result with the engine
stage's requirement check of the stored bytes and the W3 feature check of the race result's per-op records plus the
equivalence evidence; anything else saves nothing (``cad_tools_failed`` / ``cancelled`` / ``budget_exhausted``) and
keeps the best useful candidate's STEP on the result (``useful_step``) with its identity in the record. The record is
``revision.checks["engine"]``.

Callers record the returned call records themselves (node run vs agent execution),
so this module never writes ``ai_calls``.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import logging
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from .. import policy as exec_policy
from ..ai import retry
from ..ai.build_prefix_evidence import BuildPrefixEvidence, failure_report_sha256
from ..ai.drawing_model_plan import (CandidateGeometryEvidence, geometry_check_binding, open_review_items,
                                    source_coverage_obligations_closed, spec_sha256)
from ..ai.modeling_agent import (
    REPAIR_NO_PROGRESS,
    REQUIREMENTS_NOT_EVALUATED,
    REQUIREMENTS_NOT_MET,
    UNSUPPORTED,
    AgentOutcome,
    CurrentModel,
    DrawingInput,
    checker_error,
    report_problems,
)
from ..ai.modeling_engines import DESIGN_GEOMETRY_INCONSISTENT, ModelingInput, RequirementCompilerEngine, compiler_builds, engine_for
from ..ai.modeling_options import ModelingOptions
from ..ai.repair_feedback import faces_by_op
from ..ai.providers.base import ImagePart, ModelConfig, ModelProvider, ProviderError, clip
from ..cad.candidate_evidence import CandidateEvidenceError, make_candidate_evidence
from ..cad.edge_diagnostics import edge_failure_in_ai_frame, shifted_spec_ids
from ..cad import scope_contract, timings
from ..cad.ops import ModelSpec
from ..cad.requirements import GEOMETRIC_KINDS, DefinitionSourceContext, DesignDefinitionContext, requirements_sha256
from ..errors import AppError
from ..models import ModelRevision, Part, Project, User
from ..storage import read_blob
from . import ai as ai_svc
from . import engine_pipeline
from . import revisions as rev_svc
from . import scope_contracts
from ..cad.tool_policy import ToolPolicy
from .engine_pipeline import EngineOutcome, EngineRequest, ParentModel
from .modeling_manufacturing_base import ManufacturingSeed, problems as manufacturing_problems
from .modeling_build_prefix import make_build_prefix_geometry

log = logging.getLogger(__name__)

Status = Literal["built", "needs_clarification", "failed", "unsupported"]


@dataclass
class ModelingResult:
    """What one modeling request produced. ``error`` (failed / unsupported): ``code``, ``message``, ``retryable``,
    ``details`` and ``kind`` = provider (the model service failed, or the run stopped) | local (the server could not
    read its own control state: :func:`provider_failure`) | outcome (the model could not produce an acceptable design,
    or said the part is out of scope) | service (saving the revision was refused) | source (the input drawing could
    not be read; reconstruct only)."""

    status: Status
    label: dict[str, Any]
    steps: list[dict[str, Any]] = field(default_factory=list)
    calls: list[Any] = field(default_factory=list)
    outcome: AgentOutcome | None = None
    revision: ModelRevision | None = None
    questions: list[str] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    # Turbo (W7): the values the modeling agent adopted (policy.Assumption dumps); [] in standard runs.
    assumptions: list[dict[str, Any]] = field(default_factory=list)
    # A built design :func:`design` made and :func:`save` has not stored yet (None once saved, and for a final result).
    design: Design | None = None
    # The CAD modeling record (engine_pipeline, cad_engines/README.md §5) when the request ran on the CAD tools.
    engine: dict[str, Any] | None = None
    # The best useful candidate's STEP of a request the loop stopped before it was fully conformant (record["best"]).
    useful_step: bytes | None = None
    # request-timings/1 of design() (app/cad/timings.py; also the engine record's ``timings``): a record only.
    timings: dict[str, Any] | None = None


@dataclass(frozen=True)
class PartBrief:
    """What the model + race phase (:func:`design`) reads of the part: plain values, never an ORM object."""

    number: str
    name: str
    material: str | None
    op_counter: int = 0

    @classmethod
    def of(cls, part: Part) -> PartBrief:
        return cls(number=part.number, name=part.name, material=part.material, op_counter=int(part.op_counter or 0))


@dataclass
class Design:
    """A design that was built and passed its check, waiting for :func:`save`: the final spec (op ids shifted), the race
    result whose STEP was checked, the check report, the id shift, the policy and the revision's request text."""

    spec: ModelSpec
    result: Any
    report: dict[str, Any] | None
    offset: int
    policy: str
    request_text: str | None
    design_context: DesignDefinitionContext | None = None
    part_snapshot: PartBrief | None = None
    # The engine stage's outcome (fully_conformant: its result is what is saved, with ``engine_report``, the
    # requirement check of the stored STEP). ``result`` / ``report`` stay the race result the drawing review and the
    # feature check are bound to.
    engine: EngineOutcome | None = None
    engine_report: dict[str, Any] | None = None


@dataclass(frozen=True)
class EngineRun:
    """One request's run through the CAD tools: the frozen choice, the interrupt the loop polls (``cancelled`` /
    ``policy:<json>``), the key its live record is read under and, for a modify request, the parent revision
    (:func:`run_modeling` sets it)."""

    request: EngineRequest
    interrupt: Callable[[], str | None] = lambda: None
    live_key: str | None = None
    parent: ParentModel | None = None
    t0: datetime | None = None  # the request's start (the modeling facts and the root deadline are timed from it)
    t0_operation_id: str | None = None  # the operation whose creation is ``t0`` (RC10-A01; None: the run's or the loop's)
    # the record's checkpoints (engine_pipeline): this attempt's identity, the record an earlier attempt left, the store
    attempt: dict[str, Any] | None = None
    prior: dict[str, Any] | None = None
    checkpoint: Callable[[dict[str, Any]], None] | None = None
    # what the person accepted from the prompt enhancer (app.cad.parameter_ledger.Accepted): suggested_accepted values
    suggested: Any = None


@dataclass(frozen=True)
class ContractBasis:
    """What a change's contract is frozen from (RC-03, :func:`run_modeling`; plain values): the requirements the base
    revision owes (``parent_contract.contract``; None: none) and the request's identity ``frame`` (``base``,
    ``expected_head``, ``input_sha256``: ``parent_contract.change_contract``)."""

    owed: dict[str, Any] | None
    frame: dict[str, Any]


def project_tools(project: Project) -> dict[str, Any]:
    """The project's current CAD tool policy as a v2 snapshot (app/cad/tool_policy.py); the default when unset."""
    return project.cad_tools or {**ToolPolicy().frozen(), "source": "default"}


def freeze_tools(project: Project) -> dict[str, Any]:
    """The tool policy a new modeling request freezes (``op.request["cad_tools"]``): the project's, with its source and
    version; the request, recovered attempts included, finishes on it."""
    return {**project_tools(project), "source": "project" if project.cad_tools else "default",
            "project_version": project.version}


def engine_request(snapshot: dict[str, Any], *, node: dict[str, Any] | None = None) -> EngineRequest:
    """The request of a frozen v2 tool policy, narrowed by a workflow node's own ``preferred_tool`` /
    ``allowed_tools`` (a node may narrow the allowed tools, never widen them). Raises ``ValueError`` for a node policy
    outside the frozen limit."""
    base = ToolPolicy.of(snapshot)
    node = {k: v for k, v in (node or {}).items() if v is not None}
    if not node:
        return EngineRequest(policy=base)
    allowed = tuple(t for t in base.allowed_tools if t in (node.get("allowed_tools") or base.allowed_tools))
    if not allowed:
        raise ValueError(f"the node's allowed tools {node.get('allowed_tools')} are outside the frozen limit "
                         f"{list(base.allowed_tools)}")
    preferred = node.get("preferred_tool") or (base.preferred_tool if base.preferred_tool in allowed else "auto")
    return EngineRequest(policy=ToolPolicy(preferred, allowed, "node"))


def _limits_interrupt() -> str | None:
    """The calling attempt's stop (CallLimits of this thread's context) as the modeling loop's interrupt."""
    limits = retry.current_limits()
    stop = limits.interrupt_reason() if limits is not None else None
    return stop.code if stop is not None else None


def project_engine(project: Project, *, t0: datetime | None = None) -> EngineRun:
    """The CAD tool run of a modeling request that froze no policy of its own (agent tools, drawing reconstruction,
    assembly definitions): the project's current policy, stopped by the calling attempt's limits."""
    return EngineRun(engine_request(freeze_tools(project)), _limits_interrupt, t0=t0 or datetime.now(UTC))


#: run_modeling's default: the project's own policy (:func:`project_engine`).
PROJECT_ENGINE: Any = object()


def require_writer(db: Session, user: User, project_id: uuid.UUID) -> None:
    """The requester may still change models of the project (``design``): a request is authorized when it is made but
    runs and saves later, so a member removed or made a viewer meanwhile gets no model call and nothing written (UC-X13).
    403 ``permission_denied``, the project-access refusal in ``details.reason``."""
    from ..security import project_access

    try:
        project_access(db, user, project_id, "design")
    except AppError as exc:
        raise AppError(403, "permission_denied", f"the requester may no longer change models of this project ({exc.message})",
                       {"reason": exc.code}) from exc


def select_provider(db: Session, model_config_id: ai_svc.ModelRef) -> tuple[ModelProvider, ModelConfig | None]:
    """The modeling provider (raises ProviderError when nothing usable is configured). ``model_config_id`` may be
    a frozen model snapshot of the run / role (services/ai.py), built exactly with its live restrictions."""
    return ai_svc.provider_for(db, "modeling", model_config_id)


def label_of(provider: ModelProvider, cfg: ModelConfig | None, simulated: bool | None = None, *,
             engine: str = "builtin") -> dict[str, Any]:
    """Who produced the ops: the modeling model, or (no model, no call) the requirement compiler."""
    # Keys must not collide with port names ("model"): downstream nodes read outputs["model"].
    if engine == RequirementCompilerEngine.name:
        return {"simulated": False, "engine": engine}
    return {"simulated": provider.simulated if simulated is None else simulated,
            "ai_model": cfg.model_id if cfg else "simulated", "ai_provider": cfg.provider if cfg else "simulated"}


def current_model(part: Part | PartBrief, base: ModelRevision | None) -> CurrentModel | None:
    if base is None:
        return None
    return CurrentModel(spec=rev_svc.spec_of(base), metrics=base.metrics, holes=base.holes, part_name=part.name, material=part.material,
                        used_ids=[f"F-{i:02d}" for i in range(1, part.op_counter + 1)])


@dataclass(frozen=True)
class ChangeFrame:
    """What a change of a base revision is made from, as plain values (:func:`change_frame`): the current model the agent
    edits, the bytes of the base's imported STEP (None without one), the change contract's basis and the parent the race
    compares with (None when the base stores no STEP)."""

    current: CurrentModel
    base_bytes: bytes | None
    basis: ContractBasis
    parent: ParentModel | None


def change_frame(base: ModelRevision, part: Part | PartBrief, *, base_step: bytes | None, base_bytes: bytes | None, text: str,
                 answers: list[dict[str, str]] | None, context: str | None, private: dict[str, Any] | None,
                 head: ModelRevision | None, base_facts: bool = False) -> ChangeFrame:
    """The inputs of a change of ``base`` (RC-03) that :func:`design` takes, from values the caller read: ``base_step`` the
    exact stored STEP of ``base`` (checked against ``base.step_sha`` by the caller), ``base_bytes`` its imported base's
    bytes, ``head`` the part's latest revision (None when it has none). Reads no database of its own, so a revision that was
    never stored (the fixed-case executor's transient base, scoring E3) can stand in for ``base``; a revision without a
    session owes nothing but its own requirements (:func:`parent_contract.contract`).

    ``base_facts`` (C1a, the ``base_facts`` modeling option; default off: no kernel work, today's inputs byte for byte): the
    current model carries what the server measured on ``base_step`` (:func:`revisions.base_facts`, cached by its sha256);
    nothing without a stored STEP."""
    from . import parent_contract

    digest = json.dumps({"text": text, "answers": answers, "context": context, "private": private, "base": base.step_sha},
                        sort_keys=True, ensure_ascii=False, default=str)
    basis = ContractBasis(parent_contract.contract(base), {
        "base": {"revision_id": str(base.id), "rev_no": base.rev_no, "step_sha256": base.step_sha, "body_kind": base.body_kind},
        "expected_head": {"revision_id": str(head.id), "rev_no": head.rev_no} if head is not None else None,
        "input_sha256": hashlib.sha256(digest.encode()).hexdigest()})
    parent = ParentModel(spec=rev_svc.spec_of(base), step=base_step, revision_id=str(base.id)) if base_step is not None else None
    current = current_model(part, base)
    if base_facts and base_step is not None and current is not None:
        faces = (current.metrics or {}).get("faces") if isinstance(current.metrics, dict) else None
        current.base_facts = rev_svc.base_facts(base_step, current.spec, faces=faces if isinstance(faces, int) else None)
    return ChangeFrame(current=current, base_bytes=base_bytes, basis=basis, parent=parent)


def renumber(spec: ModelSpec, offset: int) -> ModelSpec:
    """Shift every op id by ``offset`` (a fresh design on a part with history: ids are never reused)."""
    return shifted_spec_ids(spec, offset)


def _template_meta(outcome: AgentOutcome, offset: int) -> dict[str, Any] | None:
    """The reply's part-template metadata with op ids shifted like the saved spec (W3)."""
    meta = outcome.template
    if not meta or not offset:
        return meta
    return {**meta, "op_ids": [f"F-{int(i[2:]) + offset:02d}" for i in meta.get("op_ids") or []]}


def provider_failure(exc: ProviderError) -> dict[str, Any]:
    """A ProviderError ending a modeling request as its ``error``: ``kind`` ``local`` for the server's own control
    failure (class ``local``: the database did not answer a cancel / lease / live-guard read), else ``provider``. AC04:
    a local failure is never labelled the provider's; its class and recovery stay as raised. Routing R2: the provider's
    ``http_status`` and why the tracer stopped retrying (``retry_stop``) when known, which the takeover rule reads
    (``routing_takeover.Failure.of_result``)."""
    out = {"kind": "local" if exc.failure_class == "local" else "provider", "code": exc.code, "message": exc.message,
           "retryable": exc.retryable, "failure_class": exc.failure_class, "details": {}}
    if exc.http_status is not None:
        out["http_status"] = exc.http_status
    if getattr(exc, "retry_stop", None) is not None:
        out["retry_stop"] = exc.retry_stop
    return out


def redact_calls(calls: list[Any]) -> list[Any]:
    """Call records without the private prompt blocks: ai_calls rows belong to the run, the private
    context to the conversation owner (its context build keeps what the model was given)."""
    from ..ai.prompts import redact_private_blocks

    out = []
    for c in calls:
        request = dict(c.request or {})
        messages = [{**m, "content": redact_private_blocks(m.get("content") or "")} if m.get("role") == "user" else m
                    for m in request.get("messages") or []]
        if messages != request.get("messages"):
            request["messages"], request["private_context"] = messages, "omitted"
        out.append(c.model_copy(update={"request": request}))
    return out


def check_summary(requirements: list[dict[str, Any]] | None, report: dict[str, Any] | None) -> dict[str, Any]:
    """Compact, public summary of a requirement list and its check report (node outputs, tool results,
    assistant results): verdict, requirement counts, item counts, first problems, note coverage, and how much a pass
    checked (``scope`` / ``scope_reasons`` / ``accounting`` / ``mode`` / ``validator_version``:
    :func:`app.cad.conformance.report_scope`)."""
    from ..cad.conformance import report_scope

    reqs = [r for r in requirements or [] if isinstance(r, dict)]
    by_kind: dict[str, int] = {}
    for r in reqs:
        by_kind[str(r.get("kind"))] = by_kind.get(str(r.get("kind")), 0) + 1
    out: dict[str, Any] = {
        "status": (report or {}).get("status") or "not_evaluated",
        "requirements": {"total": len(reqs), "geometric": sum(1 for r in reqs if r.get("kind") in GEOMETRIC_KINDS),
                         "by_kind": by_kind},
    }
    if report is None:
        out["reason"] = "no geometric requirement to check" if reqs else "no requirements"
        return out
    items: dict[str, int] = {}
    for i in report.get("items") or []:
        items[str(i.get("status"))] = items.get(str(i.get("status")), 0) + 1
    notes = report.get("notes") or {}

    def _texts(key: str) -> list[str]:
        return [f"{n.get('requirement_id')}: {n.get('text')}" for n in notes.get(key) or [] if isinstance(n, dict)][:20]

    out.update({
        "items": items,
        "unrequested": len(report.get("unrequested") or []),
        "problems": report_problems(report)[:5],
        "notes": {"covered": _texts("covered"), "uncovered": _texts("uncovered"), "unknown": _texts("unknown")},
        "step_sha256": report.get("step_sha256"),
        "requirements_sha256": report.get("requirements_sha256"),
        **report_scope(report),
    })
    if report.get("error"):
        out["error"] = report["error"]
    return out


def _now_step(kind: str, ok: bool = True, **detail: Any) -> dict[str, Any]:
    """A step in the handler format (NodeContext.step)."""
    return {"kind": kind, "ok": ok, "at": datetime.now(UTC).isoformat(), "detail": detail}


#: The modeling checks Turbo closes (``policy.TURBO_CLOSED_CHECKS``): its adopted values are recorded as AI decisions.
SKIPPED_MODEL_CHECKS = ("model.grounding", "model.gate")


def _field_value(req: dict[str, Any], field_name: str) -> Any:
    """The value a requirement states for one canonical field (``size.x``, ``through/depth``, ``entries`` …)."""
    if field_name.startswith("size."):
        size = req.get("size") or [None, None, None]
        return size["xyz".index(field_name[-1])] if len(size) == 3 else None
    if field_name == "through/depth":
        return {"through": req.get("through"), "depth": req.get("depth")}
    return req.get(field_name)


_VALUE_UNIT = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(mm|deg|°|pcs|%)\s*$")


def superseded_assumptions(requirements: list[dict[str, Any]] | None, model_lines: list[str] | None,
                           earlier: list[str] | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    """RC04-A07: the reply's assumption lines split into the current ones and the history. A decision line about a
    field of a final requirement (``R2.depth = 5 mm``; a field of its schema) that it does not list as assumed and whose written
    value it no longer holds (the field is empty, or another number) is superseded; so is every line of an earlier reply
    of the run (``earlier``) the final reply no longer makes. History entries: ``{line, reason, subject?, written?,
    final?}``; they are kept, never shown as current."""
    from ..ai.turbo import parse_decision_line
    from ..cad.requirements import parse_requirements

    try:
        reqs = {r.id: r.model_dump(mode="json") for r in parse_requirements(list(requirements or []))}
    except Exception:  # noqa: BLE001 - a list that does not parse supersedes nothing
        reqs = {}
    current: list[str] = []
    history: list[dict[str, Any]] = [{"line": x, "reason": "earlier_reply"}
                                     for x in dict.fromkeys(earlier or []) if x not in (model_lines or [])]
    for line in model_lines or []:
        p = parse_decision_line(line)
        rid, _, name = str((p or {}).get("subject") or "").partition(".")
        req = reqs.get(rid)
        if (p is None or req is None or name.split(".")[0] not in {*req, "through/depth"}
                or name in (req.get("assumed") or [])):
            current.append(line)
            continue
        final = _field_value(req, name)
        m = _VALUE_UNIT.match(str(p["value"])) or re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*", str(p["value"]))
        written = float(m.group(1)) if m else None
        stale = (written is not None and (final is None or (isinstance(final, (int, float)) and not isinstance(final, bool)
                                                            and abs(float(final) - written) > 1e-9)))
        if stale:
            history.append({"line": line, "reason": "final_requirement_differs", "subject": p["subject"],
                            "written": p["value"], "final": final})
        else:
            current.append(line)
    return current, history


def turbo_assumptions(requirements: list[dict[str, Any]] | None, model_lines: list[str] | None, *,
                      template: dict[str, Any] | None = None, op_params: list[dict[str, Any]] | None = None,
                      op_offset: int = 0) -> list[dict[str, Any]]:
    """Assumption records (``app.policy.Assumption``) of a Turbo modeling result: every requirement field the model
    listed in ``assumed`` (the value the requirement holds, with the trigger, basis and affected ids of its decision
    line), every critical field it left empty (trigger ``missing``, no value: kept and shown with that problem), then
    any other line — a decision line about another object as a decision, anything else as a note. Never a user
    confirmation. Template overrides use their server-resolved values even if the reply omitted their decision lines;
    missing bases remain visible, and only an exact parameter/value/unit match supplies a model's basis. Matching
    freeform box fields use their saved op ids and values, without claiming the discarded template was instantiated.
    Decision lines follow ``ai/turbo.MODELING_TURBO_BLOCK`` (:func:`app.ai.turbo.parse_decision_line`); a
    trigger the model did not write stays empty, never guessed (generation supplement D-02)."""
    from ..ai.turbo import parse_decision_line
    from ..cad.requirements import CRITICAL_FIELDS, _missing_fields, parse_requirements

    lines = [str(x) for x in model_lines or [] if str(x).strip()]
    parsed_lines = [parse_decision_line(line) for line in lines]
    used: set[int] = set()
    out: list[dict[str, Any]] = []

    def line_for(subject: str) -> dict[str, Any]:
        for i, p in enumerate(parsed_lines):
            if i not in used and p is not None and p["subject"] == subject:
                used.add(i)
                return p
        # lines about parts of the field ("R2.outer.center = …" for R2.outer, BHD1 real run): one decision, their reasons joined
        finer = [i for i, p in enumerate(parsed_lines) if i not in used and p is not None and str(p["subject"]).startswith(subject + ".")]
        if finer:
            used.update(finer)
            ps = [parsed_lines[i] for i in finer]
            return {"basis": "; ".join(f"{str(p['subject'])[len(subject) + 1:]}: {p['basis']}" for p in ps if p and p["basis"])[:500],
                    "trigger": next((p["trigger"] for p in ps if p and p["trigger"]), None),
                    "affected": list(dict.fromkeys(a for p in ps if p for a in p["affected"]))}
        for i, line in enumerate(lines):  # a line that starts with the subject but is not in the decision form
            if i not in used and line.startswith(subject):
                used.add(i)
                return {"basis": line[:500], "trigger": None, "affected": []}
        return {"basis": "", "trigger": None, "affected": []}

    def lengths(v: Any) -> bool:  # sizes, positions, depths (mm); never a flag
        if isinstance(v, bool):
            return False
        if isinstance(v, (int, float)):
            return True
        return isinstance(v, list) and bool(v) and all(lengths(x) for x in v)

    def add(subject: str, field_name: str, adopted: Any, basis: str, affected: list[str], trigger: Any = None,
            unit: str | None = None, *, infer_unit: bool = True) -> None:
        out.append(exec_policy.Assumption(id=f"A-{len(out) + 1:02d}", subject=subject, field=field_name, adopted=adopted,
                                          unit=unit or ("mm" if infer_unit and lengths(adopted) else None), basis=str(basis or "")[:500],
                                          affected=list(dict.fromkeys(str(x)[:80] for x in affected if str(x).strip()))[:50],
                                          author="ai_turbo", trigger=trigger).model_dump(mode="json"))

    try:
        parsed = parse_requirements(list(requirements or []))
    except Exception:  # noqa: BLE001 - a list that does not parse has no field-level assumptions to report
        parsed = []
    for req in parsed:
        data = req.model_dump(mode="json")
        for f in data.get("assumed") or []:
            ln = line_for(f"{req.id}.{f}")
            add(f"{req.id}.{f}", f, _field_value(data, f), ln["basis"], [req.id, *ln["affected"]], ln["trigger"])
        for f in sorted(_missing_fields(req)):
            if f in CRITICAL_FIELDS.get(req.kind, ()) and not any(a["subject"] == f"{req.id}.{f}" for a in out):
                add(f"{req.id}.{f}", f, None, "the requirement leaves this critical field empty and the reply recorded no value for it",
                    [req.id], "missing")
    choices = [{**p, "subject": f"template.{p['name']}", "field": p["name"],
                "affected": list((template or {}).get("op_ids") or [])}
               for p in (template or {}).get("adopted_params") or []]
    for param in op_params or []:
        oid = f"F-{int(param['op_id'][2:]) + op_offset:02d}"
        choices.append({**param, "subject": f"{oid}.{param['field']}", "affected": [oid],
                        "original_subject": param.get("original_subject") or f"{param['op_id']}.{param['field']}"})
    for param in choices:
        name, value, unit = param["field"], param["value"], param.get("unit")
        subject = param["subject"]
        subjects = {subject, param.get("source_subject"), param.get("original_subject")}
        matches = []
        for i, p in enumerate(parsed_lines):
            if p is None or p["subject"] not in subjects:
                continue
            # Keep the raw line in ai_summary, but never make a second, conflicting adopted parameter from it.
            used.add(i)
            written = str(p["value"])
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                match = _VALUE_UNIT.fullmatch(written)
                try:
                    same_value = (float(match.group(1)) == value and match.group(2) == unit if match else
                                  unit is None and float(written) == value)
                except ValueError:
                    same_value = False
            else:
                same_value = written == str(value)
            if same_value:
                matches.append(p)
        decision = next((p for p in matches if p["basis"]), matches[0] if matches else {})
        add(subject, name, value, str(decision.get("basis") or ""), param["affected"],
            decision.get("trigger"), unit, infer_unit=False)
    for i, line in enumerate(lines):
        if i in used or line.startswith("simulated reply"):
            continue
        p = parsed_lines[i]
        if p is not None and p["value"]:
            m = _VALUE_UNIT.match(str(p["value"]))
            value: Any = float(m.group(1)) if m else p["value"]
            add(str(p["subject"])[:200], str(p["subject"]).split(".", 1)[1][:120], value, p["basis"], list(p["affected"]), p["trigger"],
                unit=m.group(2) if m else None)
        else:
            add("model", "note", None, line[:500], [])
    return out


def design_budget_error(cfg: ModelConfig | None, *, design_context: DesignDefinitionContext, part: PartBrief, text: str,
                        current: CurrentModel | None, context: str | None, private: dict[str, Any] | None,
                        answers: list[dict[str, str]] | None, policy: str | None, options: ModelingOptions,
                        drawing: DrawingInput | None = None) -> dict[str, Any] | None:
    """The ``context_over_budget`` error of a design-bound request whose whole first prompt (the system prompt the agent
    sends, the user message with the adopted design, the reply schema) exceeds ``cfg``'s input budget; None when it fits.
    :func:`run_modeling` returns it before any model call; the evaluation redo (scoring E4) asks it with the redo model's
    limits and ends ``not_run`` / ``over_budget``."""
    from ..ai import prompts
    from ..ai.modeling_agent import agent_reply_json_schema, reconstruct_reply_json_schema, turbo_reply_json_schema
    from ..ai.turbo import MODELING_TURBO_BLOCK
    from .assistant_context import _budget, estimate_tokens

    turbo = exec_policy.is_turbo(policy)
    # P1 design §8.1: the system prompt the agent sends (options, C1a's rule with the block, design block, Turbo)
    system, _ = prompts.modeling_system(
        turbo=turbo, options=options, design=True,
        base_facts=current is not None and bool(prompts.base_facts_lines(current.base_facts)))
    user_prompt = prompts.modeling_user_message(text, current, part_name=part.name, material=part.material,
        context=context, data=(private or {}).get("data"), constraints=(private or {}).get("constraints"), answers=answers)
    user_prompt += design_context.prompt()
    if turbo:
        user_prompt += "\n\n" + MODELING_TURBO_BLOCK
    schema = (turbo_reply_json_schema(drawing=drawing is not None) if turbo else
              reconstruct_reply_json_schema() if drawing is not None else agent_reply_json_schema())
    required = estimate_tokens(system + user_prompt + json.dumps(schema, ensure_ascii=False)) + 256
    input_limit, _, _, available, limit_source = _budget(cfg)
    if required <= available:
        return None
    return {"code": "context_over_budget", "retryable": False,
            "message": "the complete adopted design and modeling context exceed the model input budget",
            "details": {"required_est": required, "available": available, "input_limit": input_limit,
                        "limit_source": limit_source, "estimated": True}}


def run_modeling(
    db: Session,
    *,
    provider: ModelProvider,
    cfg: ModelConfig | None,
    part: Part,
    user: User,
    base: ModelRevision | None,
    text: str,
    answers: list[dict[str, str]] | None = None,
    context: str | None = None,
    private: dict[str, Any] | None = None,
    node_run_id: uuid.UUID | None = None,
    drawing: DrawingInput | None = None,
    manufacturing_seed: ManufacturingSeed | None = None,
    source_file_version_id: uuid.UUID | None = None,
    extra_checks: dict[str, Any] | None = None,
    note: str = "",
    policy: str | None = None,
    design_context: DesignDefinitionContext | None = None,
    max_repairs: int | None = None,
    initial_draft: dict | None = None,
    draft_provenance: dict | None = None,
    checked_draft_repair_limit: int | None = None,
    engine: EngineRun | Any = PROJECT_ENGINE,
    expected_head: uuid.UUID | None = None,
    capture: Any = None,
) -> ModelingResult:
    """Run the modeling agent for ``part`` (create when ``base`` is None, else modify ``base``) and save the
    revision when the design is built and its check did not fail. Runs inside the caller's transaction; the
    caller records ``result.calls`` and maps ``result.status`` / ``result.error`` to its own outcome.

    A change of ``base`` (RC-03) is made of that exact revision, even when a later one is the part's head: it is refused
    ``stale_base`` before any model call when the head is no longer ``expected_head`` (the head when the change was
    requested; None: ``base`` itself), and again at the save (:func:`save`). Its change contract
    (``parent_contract.change_contract``: what the base owes, its identity, the frozen head and the digest of the
    request's input) is frozen before the first race (:func:`design`).

    Reconstruct (``drawing`` given, ``base`` None): ``text`` is the user's optional notes; the revision gets
    ``source_file_version_id`` and ``extra_checks`` (source provenance, evidence frame) next to the check.
    ``manufacturing_seed`` is separate stock for a new part: its exact STEP is immutable F-00, only removal
    operations may be added, and it never supplies the new revision's history parent.
    Without an explicit ``max_repairs`` cap every input gets the agent's default (the ``validation_max_repairs``
    setting); zero explicitly disables validation repair.

    ``policy`` is the caller's frozen execution policy (run / operation / tool call; None = standard). Turbo
    (W7): grounding and the critical gate are skipped (``model.grounding``, ``model.gate`` recorded as
    ``skipped_turbo`` in ``revision.checks``; never called) and the agent adopts missing values instead of asking
    (``result.assumptions``); the conformance check runs and refuses a failing solid as under standard (decision
    2026-10-23), and a real built solid with STEP bytes is required (a build failure stays a failure).

    ``engine``: the request's CAD tool run (default: the project's policy; module docstring); with a ``base`` the
    parent is that revision's spec and exact stored STEP.

    Two phases: :func:`design` (model calls and races, no database) then :func:`save` (the revision). A caller
    that models several parts at once runs :func:`design` in worker threads and :func:`save` in the thread that owns the
    session (``orchestration.build_assembly``).

    ``capture`` (scoring E4, ``evaluation/capture.py``; only ``model_3d`` passes one): the subject and the copied inputs of
    this served job are written immediately before :func:`design`, after every early return above it, unless the call
    carries answers, a drawing or a manufacturing seed, or the requirement compiler builds the part. Capture never raises
    and is bounded at about 0.5 s; None (every other caller) changes nothing."""
    # P1 R1 / C1: the modeling options' process flags, read once for this request; design() never reads a flag
    options = ModelingOptions.from_flags()
    if engine is PROJECT_ENGINE:
        engine = project_engine(db.get(Project, part.project_id))
    current: CurrentModel | None = None
    basis: ContractBasis | None = None
    head: ModelRevision | None = None
    imported: bytes | None = None  # the bytes of the base's imported STEP (None without one)
    if base is not None:
        if (stale := rev_svc.stale_base(db, part.id, base, expected_head)) is not None:
            return ModelingResult(status="failed", label=label_of(provider, cfg), error={
                "kind": "service", "code": stale.code, "message": stale.message, "retryable": False, "details": dict(stale.details)})
        head = rev_svc.head_of(db, part.id)
        step: bytes | None = None
        if base.step_sha:
            step = read_blob(db, base.step_sha)[0]
            if (got := hashlib.sha256(step).hexdigest()) != base.step_sha:  # the worker gets exactly the base's STEP
                return ModelingResult(status="failed", label=label_of(provider, cfg), error={
                    "kind": "service", "code": "input_invalid", "retryable": False,
                    "message": f"the stored STEP of R{base.rev_no} is not the file recorded for it; nothing was changed",
                    "details": {"base_revision_id": str(base.id), "expected_sha256": base.step_sha, "actual_sha256": got}})
        # C1a: the measured base facts with the option read above (C1 design §4; P1 design §3, §15)
        frame = change_frame(base, part, base_step=step, base_bytes=rev_svc.base_bytes(db, rev_svc.spec_of(base)), text=text,
                             answers=answers, context=context, private=private, head=head, base_facts=options.base_facts)
        current, basis, imported = frame.current, frame.basis, frame.base_bytes
        if frame.parent is not None:
            engine = dataclasses.replace(engine, parent=frame.parent)
    if manufacturing_seed is not None:
        if base is not None or drawing is None or design_context is not None:
            return ModelingResult(status="failed", label=label_of(provider, cfg),
                                  error={"kind": "service", "code": "manufacturing_base_invalid", "retryable": False,
                                         "message": "A manufacturing seed creates a separate part from its source drawing, without a history base."})
        current = manufacturing_seed.current
        drawing.detail = {**drawing.detail, "manufacturing_seed": manufacturing_seed.provenance}
        extra_checks = {**(extra_checks or {}), "manufacturing_base": manufacturing_seed.provenance}
    if drawing is not None:  # AC21: every stage of this run reads the part's scope contract in effect now, of this drawing
        drawing.scope_contract = scope_contracts.head(part)
        unbound = scope_contracts.source_mismatch(drawing.scope_contract,
                                                  scope_contracts.source_of(drawing, source_file_version_id))
        if unbound is not None:
            return ModelingResult(status="failed", label=label_of(provider, cfg), error={
                "kind": "service", "code": unbound.code, "message": unbound.message, "retryable": False,
                "details": dict(unbound.details)})
    part_snapshot = PartBrief.of(part)
    compiled = compiler_builds(design_context, current=current, drawing=drawing)  # False without a design context
    if design_context is not None and not compiled:
        over = design_budget_error(cfg, design_context=design_context, part=part_snapshot, text=text, current=current,
                                   context=context, private=private, answers=answers, policy=policy, options=options,
                                   drawing=drawing)
        if over is not None:
            return ModelingResult(status="failed", label=label_of(provider, cfg), error=over)
    if capture is not None and not compiled and not answers and drawing is None and manufacturing_seed is None:
        from ..ai.team_prompt import current_team_snapshot
        from ..evaluation import capture as eval_capture

        eval_capture.capture(capture, eval_capture.CaptureInputs(
            text=text, context=context, answers=answers, policy=policy, max_repairs=max_repairs, part=part_snapshot,
            options=options, design_context=design_context, engine=engine, base=base, head=head, basis=basis,
            private_given=private is not None, team_snapshot=current_team_snapshot))  # read inside capture's guard
    res = design(provider=provider, cfg=cfg, part=part_snapshot, text=text, current=current,
                 base_bytes=manufacturing_seed.step_bytes if manufacturing_seed is not None else imported,
                 answers=answers, context=context, private=private, drawing=drawing,
                 manufacturing_seed=manufacturing_seed, policy=policy, design_context=design_context, max_repairs=max_repairs,
                 initial_draft=initial_draft, draft_provenance=draft_provenance,
                 checked_draft_repair_limit=checked_draft_repair_limit, engine=engine, contract=basis, options=options)
    if design_context is not None and res.design is not None:
        res.design.part_snapshot = part_snapshot
    return save(db, res, part=part, user=user, base=base, node_run_id=node_run_id, source_file_version_id=source_file_version_id,
                extra_checks=extra_checks, note=note, expected_head=expected_head)


def _request_timings(fn: Callable[..., ModelingResult]) -> Callable[..., ModelingResult]:
    """:func:`design` inside its request timing scope (``app/cad/timings.py``): every return carries the summary."""
    @functools.wraps(fn)
    def run(**kwargs: Any) -> ModelingResult:
        with timings.scope():
            return fn(**kwargs)
    return run


def _timed(res: ModelingResult, racer: engine_pipeline.RaceBuilder) -> ModelingResult:
    """The request's ``request-timings/1`` summary into ``res.timings`` and its engine record (a record only: a
    failure to summarise is logged and leaves both without it)."""
    sc = timings.current()
    if sc is None:
        return res
    try:
        res.timings = racer.timing_summary(sc)
        if isinstance(res.engine, dict):
            res.engine["timings"] = res.timings
    except Exception:  # noqa: BLE001 - the timing record never changes the result
        log.warning("the request timing summary was not recorded", exc_info=True)
    return res


@_request_timings
def design(
    *,
    provider: ModelProvider,
    cfg: ModelConfig | None,
    part: PartBrief,
    text: str,
    current: CurrentModel | None = None,
    base_bytes: bytes | None = None,
    answers: list[dict[str, str]] | None = None,
    context: str | None = None,
    private: dict[str, Any] | None = None,
    drawing: DrawingInput | None = None,
    manufacturing_seed: ManufacturingSeed | None = None,
    policy: str | None = None,
    source_contexts: tuple[DefinitionSourceContext, ...] = (),
    design_context: DesignDefinitionContext | None = None,
    max_repairs: int | None = None,
    initial_draft: dict | None = None,
    draft_provenance: dict | None = None,
    checked_draft_repair_limit: int | None = None,
    engine: EngineRun | None = None,
    contract: ContractBasis | None = None,
    previews: bool = True,
    options: ModelingOptions | None = None,
) -> ModelingResult:
    """The model + race phase of :func:`run_modeling`: the modeling agent (Turbo: its one decide request), the races
    and checks of its designs, then the engine stage (:func:`_engine_stage`). No database and no ORM object: ``part``
    and ``current`` are plain values and ``base_bytes`` the imported base of ``current`` (read by the caller), so this may
    run in a worker thread. A design that is built and passed its check comes back ``built`` with
    :attr:`ModelingResult.design` set and no revision yet (:func:`save` stores it); every other result is final.

    ``contract`` (a change of ``current``, RC-03): before each race the agent's validated reply gets its change contract
    (``parent_contract.change_contract``), frozen in the engine record when its terms are new
    (``RaceBuilder.freeze_contract``: version 1, then a new version per changed reply); a contract that cannot be made
    or stored fails the request before that race (``contract_not_frozen``).

    Every design is built by a race of the CAD tool workers (``engine_pipeline.RaceBuilder`` of ``engine``; None: the
    default tool policy, stopped by the calling attempt's limits): ``check`` first reviews the race's candidates with
    the round's requirements and mode (that chooses the winner) and then checks the winner's exact STEP; the engine
    stage publishes that winner.

    ``previews=False`` makes no model stage preview, whatever the ``model_stage`` flag says: a fixed evaluation case
    (scoring E3) and an assembly's part builds (never shown, task 11-27 AC10) make none; a single-part request keeps the
    default.

    ``options`` (P1 / C1, ``ai/modeling_options.py``): the per-call options of the build phase, set by the caller
    (:func:`run_modeling` and the assembly definitions from the process flags, the benchmark from its variant); None is
    every option off. ``design()`` itself never reads a flag."""
    options = options or ModelingOptions()
    pol = exec_policy.parse_policy(policy)
    turbo = exec_policy.is_turbo(pol)
    offset = part.op_counter if current is None and part.op_counter > 0 else 0
    last: dict[str, Any] = {}
    source_diagnostics = drawing is not None and drawing.detail.get("require_source_grounding") is True
    engine = engine or EngineRun(EngineRequest(), _limits_interrupt, t0=datetime.now(UTC))
    racer = engine_pipeline.RaceBuilder(engine.request, interrupt=engine.interrupt, live_key=engine.live_key,
                                        t0=engine.t0, attempt=engine.attempt, prior=engine.prior,
                                        checkpoint=engine.checkpoint, provider=provider if turbo else None,
                                        capture_build_prefix=source_diagnostics, suggested=engine.suggested,
                                        parent=engine.parent, t0_operation_id=engine.t0_operation_id, previews=previews,
                                        worker_faults_system=options.repair_feedback)

    if drawing is not None:  # AC21: the contract every candidate of this request is made under (None: strict scope)
        racer.record["scope_contract"] = {"binding": scope_contract.binding(drawing.scope_contract)}

    def out(res: ModelingResult) -> ModelingResult:
        o = res.outcome
        plan = o.source_plan if drawing is not None and o is not None else None
        if plan:  # AC20: the run's requirement table (raw source text, its reading, the problems, the drawing it cites)
            racer.record["scope_contract"]["table"] = {
                **scope_contract.table_from_plan(plan, drawing.values, drawing.locations),
                "source": scope_contracts.source_of(drawing)}
        return _timed(_race_closed(res, racer), racer)

    def race(spec: ModelSpec) -> Any:  # a spec's base is the current model's (modeling_agent keeps it)
        return racer.build(spec, base_bytes if spec.base is not None else None)

    def build(spec: ModelSpec) -> dict[str, Any]:
        # Build exactly what will be saved (a fresh design on a part with history gets its ids shifted),
        # so the checked STEP bytes are the stored ones.
        final = renumber(spec, offset) if offset else spec
        last.clear()
        if manufacturing_seed is not None and (problems := manufacturing_problems(final, manufacturing_seed)):
            return {"ok": False, "errors": [{"code": "manufacturing_stock_changed", "message": p} for p in problems],
                    "warnings": [], "metrics": None}
        result = race(final)
        last.update(result=result, spec_sha256=spec_sha256(spec), built_spec_sha256=spec_sha256(final))
        errors = [e.model_dump() for e in result.errors]
        if offset:
            inverse = {built.id: original.id for original, built in zip(spec.ops, final.ops)}
            built_ops = {op.id: op for op in final.ops}
            for error in errors:
                actual_op = built_ops.get(error.get("op_id"))
                if (actual_op is not None and actual_op.type in {"fillet", "chamfer"}
                        and isinstance(error.get("details"), dict) and error["details"].get("schema") == "edge-op-failure/1"):
                    # Keep the real result and export in their saved frame. Only the feedback has an explicit AI frame.
                    error["details"] = edge_failure_in_ai_frame(error["details"], spec, final, offset, actual_op.id, error["code"])
                    error["op_id"] = inverse[actual_op.id]
        feedback = {"ok": result.ok, "errors": errors,
                    "warnings": [w.model_dump() for w in result.warnings],
                    "metrics": result.metrics.model_dump() if result.metrics else None}
        if options.repair_feedback and drawing is None:  # P1: what the feedback block reads (absent otherwise)
            rename = {built.id: original.id for original, built in zip(spec.ops, final.ops)} if offset else None
            feedback["repair_facts"] = {"faces": faces_by_op(result.face_regions, rename),
                                        "planner": bool(racer.planner_refused)}
        try:
            last["build_feedback_sha256"] = failure_report_sha256(feedback) if not result.ok else None
        except ValueError:
            # Optional evidence cannot replace a genuine native failure.
            last["build_feedback_sha256"] = None
        return feedback

    def build_prefix_evidence(spec: ModelSpec, reqs: list[Any], feedback: dict[str, Any]) -> BuildPrefixEvidence:
        """Failed-build diagnosis only; never records checked or accepted geometry."""
        def check_live() -> None:
            provider.check_live()
            limits = retry.current_limits()
            if limits is not None and (stop := limits.interrupt_reason()) is not None:
                raise stop.error()

        check_live()
        result = last.get("result")
        if (result is None or result.ok or last.get("spec_sha256") != spec_sha256(spec)
                or last.get("build_feedback_sha256") != failure_report_sha256(feedback)):
            raise ValueError("prefix diagnosis requires the exact current failed build")
        final = renumber(spec, offset) if offset else spec
        if last.get("built_spec_sha256") != spec_sha256(final):
            raise ValueError("prefix diagnosis has a stale saved-spec frame")
        deadline = time.monotonic() + 90.0
        limits = retry.current_limits()
        if limits is not None and limits.remaining_s() is not None:
            deadline = min(deadline, time.monotonic() + limits.remaining_s())
        with timings.stage("prefix_render"):
            while True:
                check_live()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("prefix diagnosis timed out waiting for the kernel")
                if rev_svc.KERNEL_LOCK.acquire(timeout=min(0.1, remaining)):
                    break
            try:
                check_live()
                packet = make_build_prefix_geometry(result, spec, final, reqs, feedback, offset, deadline=deadline)
            finally:
                rev_svc.KERNEL_LOCK.release()
        check_live()
        return packet

    def check(spec: ModelSpec, reqs: list[Any], mode: str) -> dict[str, Any] | None:
        # The exact STEP bytes of the last build; every policy gets it, the engine names (and gates) it in the ledger.
        result = last.get("result")
        if (result is None or not result.ok or not result.artifacts.step
                or last.get("spec_sha256") != spec_sha256(spec)):
            return None
        # these requirements review the race's candidates and choose its winner first
        result = last["result"] = racer.settle(reqs, mode) or result
        if not result.ok or not result.artifacts.step:
            return None
        report = racer.check_step(result.artifacts.step, reqs, mode=mode, origin="result")
        last.update(check=report, checked_requirements_sha256=requirements_sha256(reqs))
        return report

    def geometry_evidence(spec: ModelSpec, reqs: list[Any]) -> CandidateGeometryEvidence:
        """Render exact checked bytes; failed checks produce diagnostic evidence only."""
        def check_live() -> None:
            provider.check_live()
            live_limits = retry.current_limits()
            if live_limits is not None and (stop := live_limits.interrupt_reason()) is not None:
                raise stop.error()

        check_live()
        result = last.get("result")
        if (result is None or not result.ok or not result.artifacts.step
                or last.get("spec_sha256") != spec_sha256(spec)
                or last.get("checked_requirements_sha256") != requirements_sha256(reqs)):
            raise ValueError("candidate geometry requires the exact current build and requirement check")
        step_bytes = result.artifacts.step
        step_hash = hashlib.sha256(step_bytes).hexdigest()
        checked = last.get("check") or {}
        if (checked.get("status") not in {"passed", "failed"} or checked.get("step_sha256") != step_hash
                or checked.get("requirements_sha256") != last["checked_requirements_sha256"]):
            raise ValueError("candidate check is not bound to the actual STEP bytes")
        purpose: Literal["source_review", "failed_check_diagnostic"] = (
            "source_review" if checked["status"] == "passed" else "failed_check_diagnostic")
        binding = geometry_check_binding(checked, spec, reqs, purpose=purpose)
        deadline = time.monotonic() + 90.0
        limits = retry.current_limits()
        if limits is not None and limits.remaining_s() is not None:
            deadline = min(deadline, time.monotonic() + limits.remaining_s())
        with timings.stage("evidence_render"):
            while True:
                check_live()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CandidateEvidenceError("candidate_evidence_timeout", "Candidate evidence timed out waiting for the kernel", "kernel_wait")
                if rev_svc.KERNEL_LOCK.acquire(timeout=min(0.1, remaining)):
                    break
            try:
                check_live()
                evidence = make_candidate_evidence(step_bytes, deadline=deadline)
            finally:
                rev_svc.KERNEL_LOCK.release()
        check_live()
        if evidence.manifest.get("step_sha256") != step_hash:
            raise ValueError("candidate renderer returned evidence for different STEP bytes")
        records = [dict(record, kind="orthographic" if i == 0 else "section")
                   for i, record in enumerate(evidence.manifest["images"])]
        packet = CandidateGeometryEvidence(
            images=[ImagePart(data=data, mime_type="image/png", name=record["name"])
                    for data, record in zip(evidence.images, records)],
            manifest={"schema": "candidate-geometry-evidence/1", "spec_sha256": last["spec_sha256"],
                      "built_spec_sha256": last["built_spec_sha256"],
                      "requirements_sha256": last["checked_requirements_sha256"],
                      "step_sha256": step_hash, "images": records, "actual_geometry": evidence.manifest,
                      **binding},
        )
        last["geometry_evidence"] = packet.manifest
        return packet

    def before_build(spec: ModelSpec, reqs: list[Any], repair: dict[str, Any] | None) -> dict[str, Any] | None:
        """RC-03: the change contract of this reply, frozen before its race (fail-closed); a refusal, else None."""
        from . import parent_contract

        assert contract is not None and current is not None
        prev = (racer.record.get("contracts") or [None])[-1]
        try:
            frozen = parent_contract.change_contract(contract.owed, current.spec, spec, reqs, frame=contract.frame,
                                                     prev=prev, reason=repair)
            if frozen is not prev:
                racer.freeze_contract(frozen)
        except Exception as exc:  # noqa: BLE001 - nothing races on a contract that is not on record
            return {"code": "contract_not_frozen", "message": "the change contract could not be frozen before the build; "
                    f"nothing was built ({clip(f'{type(exc).__name__}: {exc}', 300)})"}
        return None

    private = private or None
    earlier: tuple[list[dict[str, Any]], list[Any]] = ([], [])  # steps / calls of a Turbo reply that asked (D-01)
    decide: list[str] | None = None
    while True:
        request = ModelingInput(
            text=text, current=current, answers=answers, part_name=part.name, material=part.material,
            context=context or None, data=(private or {}).get("data") or None,
            constraints=(private or {}).get("constraints") or None, drawing=drawing, policy=pol, decide=decide,
            source_contexts=source_contexts, design_context=design_context,
            max_repairs=max_repairs,
            initial_draft=initial_draft if decide is None else None,
            draft_provenance=draft_provenance if decide is None else None,
            checked_draft_repair_limit=checked_draft_repair_limit if decide is None else None,
            geometry_evidence=geometry_evidence if drawing is not None and drawing.detail.get("require_source_grounding") is True else None,
            build_prefix_evidence=build_prefix_evidence if source_diagnostics else None,
            actual_conformance_reservation=(drawing is not None and drawing.detail.get("require_source_grounding") is True
                and drawing.detail.get("source_format") == "pdf" and current is None and manufacturing_seed is None
                and initial_draft is None and draft_provenance is None and checked_draft_repair_limit is None and decide is None),
            before_build=before_build if contract is not None and current is not None else None,
            options=options,
        )
        impl = engine_for(request)
        if getattr(impl, "name", None) == RequirementCompilerEngine.name:
            racer.provider = None  # a compiled design makes no model call: the standard rule picks its race winner
        try:
            # AC24: every model call, build, diagnosis and check of the loop is admitted against the request's one work
            # deadline (min(t0 + budget, the caller's deadline) less the final reserve); calls are capped at it.
            with retry.deadline_scope(racer.work_deadline, deadline_kind="request"):
                outcome = impl.generate(provider, request, build=build, check=check)
        except ProviderError as exc:
            partial = getattr(exc, "partial", None)
            steps = earlier[0] + ([s.model_dump() for s in partial.steps] if partial is not None else [])
            calls = earlier[1] + (list(partial.calls) if partial is not None else [])
            return out(ModelingResult(status="failed", label=label_of(provider, cfg), steps=steps,
                                      calls=redact_calls(calls) if private else calls, outcome=partial,
                                      error=provider_failure(exc)))
        if not (turbo and outcome.status == "needs_clarification" and decide is None
                and checked_draft_repair_limit is None):
            break
        # Turbo never waits for a person (generation supplement D-01): ask exactly once more, every question turned into
        # "decide this yourself and record it". The first attempt's steps and calls stay in the result.
        decide = list(outcome.questions) or ["The previous reply asked for clarification without a question: adopt every open value."]
        earlier = (earlier[0] + [s.model_dump() for s in outcome.steps] + [_now_step("turbo_decide", questions=decide[:10])],
                   earlier[1] + list(outcome.calls))
    calls = earlier[1] + list(outcome.calls)
    calls = redact_calls(calls) if private else calls
    steps = earlier[0] + [s.model_dump() for s in outcome.steps]
    # RC04-A09: every repair's rewrite of the requirement list (added / removed / changed, trigger, flagged)
    racer.record["requirement_changes"] = [s["detail"]["requirement_changes"] for s in steps
                                           if s.get("kind") == "validation" and "requirement_changes" in (s.get("detail") or {})]
    label = label_of(provider, cfg, outcome.simulated, engine=outcome.engine)
    res = ModelingResult(status=outcome.status, label=label, steps=steps, calls=calls, outcome=outcome)

    if outcome.status == "needs_clarification" and turbo:  # it asked again after the one decide request: protocol error
        questions = list(outcome.questions or decide or [])
        bounded_draft = checked_draft_repair_limit is not None
        res.status = "failed"
        res.error = {"kind": "outcome", "code": exec_policy.TURBO_CLARIFICATION_REFUSED, "retryable": False,
                     "message": ("The checked draft requires clarification; no additional decide request is permitted: " if bounded_draft else
                                 "Turbo: the model still asked after it was told to decide and record the values itself: ")
                                + "; ".join(clip(q, 160) for q in questions[:5]),
                     "details": {"questions": [clip(q, 300) for q in questions[:10]], "decide_requests": 0 if bounded_draft else 1, "protocol_error": True,
                                 "recovery": exec_policy.PROTOCOL_RECOVERY}}
        return out(res)
    if outcome.status == "needs_clarification":
        res.questions, res.gaps = list(outcome.questions), list(outcome.gaps)
        return out(res)
    if outcome.status == "unsupported":
        reason = (outcome.error or {}).get("message") or "the part is out of scope"
        res.error = {"kind": "outcome", "code": UNSUPPORTED, "message": reason, "retryable": False,
                     "details": {**((outcome.error or {}).get("details") or {}), "outcome": UNSUPPORTED, "reason": reason}}
        return out(res)
    if outcome.status != "built" or outcome.spec is None:
        err = outcome.error or {}
        code = err.get("code", "ai_failed")
        details: dict[str, Any] = {**(err.get("details") or {}), "errors": outcome.errors}
        if code in (REQUIREMENTS_NOT_MET, REQUIREMENTS_NOT_EVALUATED, REPAIR_NO_PROGRESS, DESIGN_GEOMETRY_INCONSISTENT):
            res.summary = details["check"] = check_summary(outcome.requirements, outcome.check)
        res.status = "failed"
        res.error = {"kind": "outcome", "code": code,
                     "message": err.get("message") or "; ".join(outcome.errors) or "the model could not produce a buildable design",
                     "retryable": bool(err.get("retryable")), "details": details,
                     **({"failure_class": err["failure_class"]} if err.get("failure_class") else {})}  # e.g. export_error (K10)
        return out(res)

    spec = outcome.spec
    if manufacturing_seed is not None and (problems := manufacturing_problems(spec, manufacturing_seed)):
        res.status = "failed"
        res.error = {"kind": "service", "code": "manufacturing_stock_changed", "retryable": False,
                     "message": "; ".join(problems), "details": {"errors": problems}}
        return out(res)
    if offset:
        spec = renumber(spec, offset)
        steps.append(_now_step("renumber_ops", offset=offset))
    outcome.spec = spec
    report = outcome.check
    result = last.get("result")
    # The race of exactly this spec (the build callback already raced the renumbered spec, else it races again), its
    # winner chosen for the accepted requirements; a winner other than the one checked is checked on its stored bytes.
    try:
        if result is None or not result.ok or last.get("built_spec_sha256") != spec_sha256(spec):
            result = race(spec)
    except ProviderError as exc:  # the CAD tools stopped the request (RaceBuilder.build): nothing to save
        res.status = "failed"
        res.error = provider_failure(exc)
        return out(res)
    result = racer.settle(outcome.requirements, outcome.mode) or result
    if result is not last.get("result"):
        same_bytes = (result.ok and report is not None
                      and hashlib.sha256(result.artifacts.step).hexdigest() == report.get("step_sha256")
                      and report.get("requirements_sha256") == outcome.requirements_sha256)
        # The same bytes against the same requirements: the agent's report (the one its drawing review is bound to)
        # is this STEP's check. A re-run would only differ in its timing fields.
        if result.ok and report is not None and not same_bytes:
            try:
                step_bytes = result.artifacts.step
                report = exec_policy.run_check("model.conformance", pol,
                                               lambda: racer.check_step(step_bytes, outcome.requirements, mode=outcome.mode,
                                                                         origin="final"))
            except Exception as exc:  # noqa: BLE001 - a checker crash fails the request, it never saves unchecked
                report = {"status": "not_evaluated", "error": clip(f"{type(exc).__name__}: {exc}", 400), "items": [],
                          "unrequested": []}
            error = checker_error(report)
            if report.get("status") == "failed" or error is not None:
                problems = report_problems(report) if report.get("status") == "failed" else [
                    f"the independent check could not evaluate the rebuilt solid: {clip(error or '', 300)}"]
                res.status, res.summary = "failed", check_summary(outcome.requirements, report)
                met = report.get("status") == "failed"  # K10: a checker that could not evaluate is no geometry miss
                res.error = {"kind": "outcome", "code": REQUIREMENTS_NOT_MET if met else REQUIREMENTS_NOT_EVALUATED,
                             "retryable": False,
                             "message": ("the rebuilt model does not meet the stated requirements: " if met else
                                         "the checker could not evaluate the rebuilt model: ") + "; ".join(problems[:3]),
                             "details": {"errors": problems, "check": res.summary}}
                return out(res)
    if not _review_saveable(outcome, spec, result.artifacts.step, report):
        res.status = "failed"
        res.error = {"kind": "service", "code": "drawing_geometry_evidence_stale", "retryable": False,
                     "message": "the final model lacks passed drawing-review geometry evidence for its exact STEP", "details": {}}
        return out(res)
    res.design = Design(spec=spec, result=result, report=report, offset=offset, policy=pol, design_context=design_context,
                        request_text=text or None if drawing is not None else text)
    return out(_engine_stage(res, outcome, base_bytes, racer))


def _engine_stage(res: ModelingResult, outcome: AgentOutcome, base_bytes: bytes | None,
                  racer: engine_pipeline.RaceBuilder) -> ModelingResult:
    """Publish the accepted race winner of the design (a modify request: the per-operation loop from the parent, the
    race result its reference). ``fully_conformant`` keeps the design with the staged final result and the engine
    stage's requirement check of its stored STEP bytes; anything else fails the request, saves nothing and keeps the
    best useful candidate (``useful_step``)."""
    d = res.design
    assert d is not None
    base = base_bytes if d.spec.base is not None else None

    def check(step: bytes) -> dict[str, Any]:
        return racer.check_step(step, outcome.requirements, mode=outcome.mode, origin="stored")

    out = racer.publish(d.spec, outcome.requirements, planning=d.result, base_step=base,
                        check=_reusing(d.report, outcome.requirements_sha256, check))
    rec = res.engine = out.record
    res.steps.append(_now_step("engine", ok=out.status == "fully_conformant", status=out.status,
                               policy=rec["policy"], tools=rec["tools_used"], operations=len(rec["operations"]),
                               facts=rec["facts"], error=out.error))
    if out.status == "fully_conformant":
        # The revision's conformance report is the loop's requirement check of the bytes it stores; a design the
        # planner did not check (no geometric requirement) stores none.
        d.engine, d.engine_report = out, out.report if d.report is not None else None
        return res
    err = out.error or {}
    res.status, res.design, res.useful_step = "failed", None, out.step
    res.error = {"kind": "service", "retryable": False,
                 "code": out.status if out.status in ("cancelled", "budget_exhausted") else "cad_tools_failed",
                 "message": f"the CAD tools did not complete the model ({err.get('category')}): {err.get('message')}",
                 "details": {"engine": rec}, **({"failure_class": err["failure_class"]} if err.get("failure_class") else {})}
    return res


def _reusing(report: dict[str, Any] | None, requirements_sha: str | None,
             check: Callable[[bytes], dict[str, Any]]) -> Callable[[bytes], dict[str, Any]]:
    """``check``, except for the exact bytes ``report`` already checked against the same requirements (a race winner's
    stored STEP is the one the LLM loop checked)."""
    def run(step: bytes) -> dict[str, Any]:
        if (report and report.get("step_sha256") == hashlib.sha256(step).hexdigest()
                and report.get("requirements_sha256") == requirements_sha):
            return report
        return check(step)
    return run


def _race_closed(res: ModelingResult, racer: engine_pipeline.RaceBuilder) -> ModelingResult:
    """A request's result: the Turbo decision calls join its calls. One that waits for a person's answers keeps its
    record open (the attempt that resumes the request carries it on; no record while nothing raced) and ends only its
    live entry. One that ends otherwise without publishing (failed, unsupported) ends its
    record, stored and live (the stop it met, else failed), with the best useful candidate's STEP, as the engine stage
    does."""
    res.calls = [*res.calls, *racer.calls]
    racer.calls = []
    agent = res.outcome
    if agent is not None and agent.finding_ledger is not None:  # the stored record (also ``res.engine`` once ended)
        racer.record["findings"] = agent.finding_ledger  # AC31: the findings of each built candidate, by its STEP
    if agent is not None:
        # AC25: a request that ends unpublished keeps the loop's best candidate (its findings ledger's, not the race's
        # count); AC23: a recheck of the stored candidate checks the requirement list that candidate was checked under
        best = agent.best_checked
        kept = best if res.engine is None and best is not None and racer.keep(best["step_sha256"]) else None
        reqs = kept or {"requirements": agent.requirements, "requirements_sha256": agent.requirements_sha256}
        if reqs["requirements"] and racer.record.get("best"):
            racer.record["requirements"] = {"sha256": reqs["requirements_sha256"], "mode": agent.mode,
                                            "list": reqs["requirements"]}
    if res.engine is not None:  # the engine stage ended it
        return res
    # (a stop the race met still ends it, below)
    if res.status == "needs_clarification" and racer.outcome is None and racer.halt is None:
        res.engine = racer.wait() if racer.rounds else None
        return res
    err = res.error or {}
    code = err.get("code") or res.status
    stop = ("cancelled" if code in ("cancelled", "lease_lost") else "budget_exhausted" if code == "budget_exhausted"
            else None)
    category = stop or ("requirements_unmet" if code == REQUIREMENTS_NOT_MET else
                        "unsupported" if res.status == "unsupported" else
                        "environment_unavailable" if code == "cad_worker_unavailable" else "modeling_failed")
    out = racer.close(stop or "failed", {"category": category, "message": str(err.get("message") or code)[:300],
                                         "alternatives": [], "code": code})
    res.engine, res.useful_step = out.record, out.step
    if out.status in ("cancelled", "budget_exhausted") and stop != out.status:  # the race met the stop first
        res.status = "failed"
        res.error = {"kind": "service", "code": out.status, "retryable": False, "details": {"engine": out.record},
                     "message": f"the CAD tools did not complete the model ({out.status}): {(out.error or {}).get('message')}"}
    return res


def _review_saveable(outcome: AgentOutcome, spec: ModelSpec, step_bytes: bytes, report: dict[str, Any] | None) -> bool:
    """A drawing review allows a save when it passed with its coverage obligations closed, or when the agent ended
    with its best fully checked candidate and names the findings left open. Either way, reviewed images must be of
    exactly this STEP."""
    geometry = (outcome.source_review or {}).get("candidate_geometry_evidence")
    if outcome.source_review_open:
        return geometry is not None and _reviewed_geometry_matches(geometry, spec, outcome.requirements, step_bytes, report)
    return source_coverage_obligations_closed(outcome.source_review) and (
        geometry is None or _reviewed_geometry_matches(geometry, spec, outcome.requirements, step_bytes, report))


def _reviewed_geometry_matches(manifest: Any, spec: ModelSpec, requirements: list[Any],
                               step_bytes: bytes, report: dict[str, Any] | None) -> bool:
    """A failed-check picture can guide repair but cannot authorize design or save."""
    if not isinstance(manifest, dict) or not report or report.get("status") != "passed":
        return False
    if (manifest.get("step_sha256") != hashlib.sha256(step_bytes).hexdigest()
            or manifest.get("requirements_sha256") != requirements_sha256(requirements)
            or manifest.get("built_spec_sha256") != spec_sha256(spec)):
        return False
    markers = ("purpose", "diagnostic_only", "check_status", "check_report_sha256")
    if any(key in manifest for key in markers):
        try:
            expected = geometry_check_binding(report, spec, requirements, purpose="source_review")
        except (TypeError, ValueError):
            return False
        # The agent's spec retains its original IDs; built_spec_sha256 above binds
        # the final renumbered spec. Do not confuse these two legitimate frames.
        expected.pop("spec_sha256")
        if (not isinstance(manifest.get("spec_sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", manifest["spec_sha256"]) is None):
            return False
        if any(type(manifest.get(key)) is not type(value) or manifest.get(key) != value
               for key, value in expected.items()):
            return False
    return (report.get("step_sha256") == manifest["step_sha256"]
            and report.get("requirements_sha256") == manifest["requirements_sha256"])


def save(
    db: Session,
    res: ModelingResult,
    *,
    part: Part,
    user: User,
    base: ModelRevision | None,
    node_run_id: uuid.UUID | None = None,
    source_file_version_id: uuid.UUID | None = None,
    extra_checks: dict[str, Any] | None = None,
    note: str = "",
    expected_head: uuid.UUID | None = None,
) -> ModelingResult:
    """The database phase of :func:`run_modeling`: the revision of the design :func:`design` built, in the caller's
    transaction (and thread). A result without a pending design is final and returned as it is; a refused save is
    ``failed`` (kind service), a CAD tools result keeping its final model as the best useful one (``useful_step``).

    The write is authorized again here (:func:`require_writer`), and a change of ``base`` is saved, as the part's new
    head with ``base`` its parent, only while the head is still ``expected_head`` (the head when the change was
    requested; None: ``base`` itself; ``create_revision(require_head=True)``: 409 ``stale_base`` naming the current
    head, UC-X12)."""
    d, outcome = res.design, res.outcome
    if d is None or outcome is None:
        return res
    res.design = None
    turbo = exec_policy.is_turbo(d.policy)
    # Compiled from frozen design requirements: no model reply to ground or gate, and its STEP check (the compiler's
    # model.compile_check) ran in every policy, so its real report is stored, never a skip.
    compiled = outcome.engine == RequirementCompilerEngine.name
    assert d.engine is not None and d.engine.status == "fully_conformant"  # a pending design passed the engine stage
    result, report = d.engine.result, d.engine_report
    try:
        require_writer(db, user, part.project_id)
        # The drawing review saw the race result; the saved result is its verified equivalent (checks["engine"]).
        if not _review_saveable(outcome, d.spec, d.result.artifacts.step, d.report):
            raise AppError(409, "drawing_geometry_evidence_stale",
                           "the saved model requires passed drawing-review geometry evidence for its exact STEP")
        if d.part_snapshot is not None:
            # A user may edit metadata while the provider works. Compare under the same lock used by
            # create_revision so its refreshed material cannot contradict the adopted design at save time.
            locked = rev_svc.lock_part(db, part.id)
            if (locked.name, locked.material) != (d.part_snapshot.name, d.part_snapshot.material):
                raise AppError(409, "design_part_metadata_changed", "the part name or material changed during modeling; create a new design request")
        checks: dict[str, Any] = {"conformance": report, "requirements_sha256": outcome.requirements_sha256, "mode": outcome.mode,
                                  "repairs": outcome.repairs, **(extra_checks or {})}
        checks["engine"] = d.engine.record
        # The W3 feature check of the race result's per-op records (the worker's), with the evidence that the saved
        # geometry is that race result's geometry.
        features = rev_svc.checked_features(d.spec, d.result, execution_policy=d.policy)
        if features is not None:
            checks["features"] = {**features, "engine_equivalence": d.engine.record["acceptance"]["checks"]["equivalence"]}
        if getattr(outcome, "source_review", None) is not None:
            checks["source_review"] = outcome.source_review
        if getattr(outcome, "source_plan", None) is not None:
            checks["source_plan"] = outcome.source_plan
        if d.design_context is not None:
            checks["design"] = d.design_context.provenance()
        # assumptions the final requirements no longer hold, and earlier replies', are history, never current (RC04-A07)
        lines, history = superseded_assumptions(outcome.requirements, outcome.assumptions, outcome.earlier_assumptions)
        ai_summary: dict[str, Any] = {"changes": outcome.changes, "assumptions": lines,
                                      "diff": outcome.diff.model_dump() if outcome.diff else None, **res.label}
        if history:
            ai_summary["superseded_assumptions"] = history
        if turbo and compiled:
            checks.update({"execution_policy": d.policy, "assumptions": res.assumptions})
            ai_summary["execution_policy"] = d.policy
        elif turbo:
            # Real build and conformance report as under standard; the checks Turbo closed (grounding / gate, skipped by
            # the agent itself) are recorded as skipped, never as passed, next to the values adopted (reconstruct: the
            # sheet / units first).
            res.assumptions = [*(checks.pop("drawing_assumptions", None) or []),
                               *turbo_assumptions(outcome.requirements, lines,
                                                 template=_template_meta(outcome, d.offset),
                                                 op_params=outcome.adopted_op_params, op_offset=d.offset)]
            checks.update({"grounding": exec_policy.skipped("model.grounding"), "gate": exec_policy.skipped("model.gate"),
                           "execution_policy": d.policy, "assumptions": res.assumptions})
            ai_summary["execution_policy"] = d.policy
        # AC21/AC22: under the part lock create_revision keeps, the contract head is the run's and is met; the grade
        contract, evaluation = _scope_gate(db, part, d.engine.record, outcome, report)
        if evaluation is not None:  # the binding and the requirement table are the record's (checks["engine"])
            checks["scope_contract"] = {"evaluation": evaluation}
        checks["delivery"] = scope_contract.grade(contract=contract, evaluation=evaluation,
                                                  open_findings=open_review_items(outcome.source_review))
        rev = rev_svc.create_revision(
            db, part_id=part.id, user=user, spec=d.spec, source="ai", parent_id=base.id if base else None,
            request_text=d.request_text, note=note,
            ai_summary=ai_summary, node_run_id=node_run_id, result=result, requirements=outcome.requirements,
            source_file_version_id=source_file_version_id, checks=checks,
            template=_template_meta(outcome, d.offset),  # W3: part template provenance
            execution_policy=d.policy,  # W3 feature checks run in every policy
            require_head=True, expected_head=expected_head,
        )
    except AppError as exc:
        res.status = "failed"
        res.error = {"kind": "service", "code": exc.code, "message": exc.message, "retryable": False, "details": dict(exc.details or {})}
        if res.engine is not None:  # the engine stage's final model was not saved: it stays the best useful model
            res.engine.update(status="failed", error={"category": "save_refused", "message": exc.message[:300],
                                                      "alternatives": [], "code": exc.code})
            res.engine["facts"] = {**res.engine["facts"], "fully_conformant": False, "timely_conformance": False}
            res.useful_step = d.engine.step
        return res
    res.revision = rev
    res.summary = (turbo_summary(outcome.requirements, report) if turbo and not compiled
                   else check_summary(outcome.requirements, report))
    res.summary = rev_svc.modify_summary(rev_svc.source_review_scope(rev_svc.record_scope(res.summary, rev.checks),
                                                                     outcome.source_review), rev)
    return res


def _scope_gate(db: Session, part: Part, record: dict[str, Any], outcome: AgentOutcome,
                report: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """AC21/AC22, under the part lock of the save: a drawing run's result is saved only while the part's scope contract
    is the one it was made under (generation, its source review and this measurement read that one; 409
    ``scope_contract_stale``) and only when it satisfies it (409 ``scope_contract_unmet``); either way it stays a
    candidate. (the head contract, its evaluation); (None, None) for a run without a contract."""
    if "scope_contract" not in record:
        return None, None
    used = record["scope_contract"].get("binding")
    reviewed = (outcome.source_review or {}).get("scope_contract")
    if outcome.source_review and (reviewed or {}).get("sha256") != (used or {}).get("sha256"):
        raise AppError(409, "scope_contract_stale", "the source review read another scope contract than this run",
                       {"used": used, "reviewed": reviewed, "formally_saved": False})
    contract = scope_contracts.require_current(db, part.id, used)
    if contract is None:
        return None, None
    evaluation = scope_contract.evaluate(contract, requirements=outcome.requirements, report=report,
                                         source_review=outcome.source_review)
    if evaluation["status"] != "satisfied":
        raise AppError(409, "scope_contract_unmet", "the model does not satisfy the part's scope contract; it is kept as a "
                       "candidate and not formally saved", {"evaluation": evaluation, "formally_saved": False})
    return contract, evaluation


def turbo_summary(requirements: list[dict[str, Any]] | None, report: dict[str, Any] | None) -> dict[str, Any]:
    """The public check summary of a Turbo revision: the real conformance verdict and the checks Turbo closed
    (``skipped``, never a verdict)."""
    out = check_summary(requirements, report)
    out["skipped"] = [exec_policy.skipped(c) for c in SKIPPED_MODEL_CHECKS]
    return out
