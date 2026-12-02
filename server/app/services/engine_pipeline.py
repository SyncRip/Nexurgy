"""Unified CAD modeling loop: one modeling request through the CAD tool workers (cad_engines/README.md §3).

:class:`RaceBuilder` is one request: :meth:`~RaceBuilder.build` is the LLM loop's ``build(spec)``,
:meth:`~RaceBuilder.settle` adds the round's requirement review and :meth:`~RaceBuilder.publish` is the engine stage,
which returns an :class:`EngineOutcome` whose ``record`` is the README §4 JSON (records v3; readable while it runs
through :func:`live`). No design is built in-process: every geometry is a worker's.

- Race (native OCP kernel design §6). Each build lowers the spec (``engine_plan.lower``) and races every allowed,
  healthy, capable tool (``engine_runner.race``; window ``race_window_s``, shortened only by the root deadline less the
  reserve, recorded). The ``ok`` candidates are read back and grouped by agreement (``candidate_review``); the
  requirement check of the request's mode reviews them and the winner is chosen (D5; Turbo: ``race_decision``). The
  described candidate becomes the ``BuildResult`` (``race_build``), with the per-op records the members wrote for the
  W3 ops (``steps``: what the save gate's feature check reads). A race is one candidate round; each member job one
  tool job. A round whose spec, imported base and policy are the latest race's reuses that race (its candidates
  reviewed again under the round's requirements: RC04-A08; ``races[].reused_by_rounds``: each round with the change
  contract it was bound to); every other race records why it ran (``races[].why``). A
  planner refusal builds the ops before it on ``ocp``: the last good state the round's feedback describes. A plan with
  an imported STEP base and no op for a worker (the workers refuse an empty plan) races nothing and starts no job: its
  one candidate is the base itself (its own STEP bytes; the prepared part's export when the worker fuses / fixes it),
  read back, reviewed and chosen as a member's.
- Healing and diagnosis (design §7, §7A; ``app/cad/healing.py``, ``app/cad/diagnosis.py``): every heal and diagnose
  job runs on ``ocp`` whatever ``allowed_tools`` says (D2; inspect on the ``diagnosis_helpers``) and is one tool job;
  healing never changes a spec value. H1 shape repair runs on each winner once the round's requirements reviewed it (a
  rejection keeps the winner). When no member built a part that reads back and one failed at an op with the part
  before it, that prefix is diagnosed with the op in focus and, for a fillet / chamfer / boolean op, H2 repairs the op
  on it with the same values (then the later ops and H1, one job): an output that reads back is a candidate of that
  round, judged like any other (its W3 records: the member's for the ops before the repaired op, the job's from it
  on); otherwise what H2 said and the bounded diagnosis join the round's failure feedback. Each step is a ``heals[]``
  entry, each diagnosis a ``diagnoses[]`` entry; a heal output is a candidate with executor ``heal``.
- Publish. A create request publishes the accepted winner after the final verification (its stored re-export is
  checked equivalent to the reviewed STEP). A modify request starts from the parent revision's exact STEP (reviewed
  by readback and the requirement check, never counted as a result) and moves toward the requested design one
  reviewed edit at a time: each edit changes one field of one op, or appends one op, of the design the current state
  realizes (:func:`step_toward`; changes without geometric effect join the next one), planned by
  ``engine_plan.refinement`` on that state's exact bytes and made by H3 on ``ocp`` (then H1, one job). An edit without
  a confined plan, an edit H3 cannot make, or field edits that do not fit the candidates left rebuild the requested
  design whole: its race winner, which needs no job. The final state of the requested design must be the race result
  the LLM loop checked (``step_protocol.geometry_equivalence``; a parent that is not its own design fails there and the
  design is rebuilt whole). It is saved as its exact shape, measured and exported natively (``race_build.describe``),
  with the race result's feature records, holes and per-op records and its face labels carried by signature. The
  revision's ``kernel_version`` names the tools that made it.
- Review and facts. Every candidate is read back in the API (one valid solid; for a design that asks for a surface,
  ``surface_body_check.spec_body_kind``: valid faces outside every solid, recorded as the candidate's ``body_kind`` and,
  accepted, the record's) and the request's requirement check
  runs on its exact bytes (passed / failed / unknown per item); an accepted one is a useful result (U) and replaces the
  best one unless fewer requirements pass on it. The request is fully conformant (F) when the accepted candidate
  realizes the requested design and its stored re-export reads back as it, passes the requirement check and every
  requested output. U, D, F and C are recorded separately, timed from the request's start ``t0`` (parsing, queueing
  and AI included; the loop start when the caller gives none, ``facts.t0``; its time ``facts.t0_at`` and the operation
  whose creation it is ``facts.t0_operation_id``, RC10-A01). U: a useful result exists; it is delivered
  — persisted and downloadable — when the loop returns (as the revision, or as the best useful model of a request that
  stops: ``EngineOutcome.step``, ``record["best"]``); a checkpoint stores the record, never a model, so D is that
  delivery within ``first_useful_s``. F: fully conformant; C: D, and F within ``seconds``. A modify request whose
  parent already is the requested design is fully conformant with ``no_change_needed`` and the parent is no new
  useful result (it is not a modification; the race of the design counted when it ran).
- Budget. One ledger per request: candidates (a race is one round), tool jobs (worker processes: race members, heal,
  diagnose and inspect jobs) and seconds since ``t0`` (the budget, or less when the caller's CallLimits deadline is
  nearer: the root deadline is ``t0 + seconds`` and never moves); nothing new is planned or started unless
  ``reserve_s`` seconds stay before it for the final verification. A heal or diagnosis job without a tool job or time
  left is skipped, never a stop.
- Checkpoints. ``checkpoint(record)`` stores the running record after every attempt, candidate and acceptance; the
  caller's ``attempt`` identity (``{"root", "n"}``) is part of it. An attempt that finds the record an earlier attempt
  of the same root left (``prior``: its worker died or lost its lease) resumes that request: the candidates and tool
  jobs it used carry over (its seconds already count from ``t0``) and ``record["resumed"]`` says so. A modify request's
  change contract (:meth:`~RaceBuilder.freeze_contract`) is stored the same way before the race it binds, fail-closed;
  a resumed attempt goes on with its versions (the same ``contract_id``, the earlier versions kept).
- Interrupts. ``interrupt()`` is polled by the runner and between steps: ``budget_exhausted`` (the caller's time is
  up) and any other stop end the run so (a stop kills every member). ``policy:<json>`` replaces ``preferred_tool`` /
  ``allowed_tools`` on the same ledger, acted on once: it supersedes the race members it disallows, and one read after
  the race drops that race's candidates of the tools it disallows, with their H1 outputs (a dropped choice is made
  again among the rest by the standard rule; raced again under it when none is left eligible; one read at publish that
  drops the verified result verifies again under it); a winner other than the one the LLM loop checked is published
  only when it is that geometry. A stop of the request (cancel, budget, root deadline) met in a build, or by the Turbo
  decision call, reaches the LLM loop as a stop-class ``ProviderError``.

Call without holding ``KERNEL_LOCK``: the in-process checks take it themselves.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from ..ai.retry import current_limits
from ..cad import engine_runner, timings, tool_registry
from ..cad.ops import ModelSpec, canonical_json, spec_dump
from ..cad.results import BuildResult, Issue
from ..cad.tool_policy import ToolPolicy
from ..config import get_settings
from . import revisions
from .revisions import KERNEL_LOCK

log = logging.getLogger(__name__)

#: Each race member and each heal / diagnose / inspect job is one tool job (design §6.1, D7).
DEFAULT_BUDGET: dict[str, float] = {"candidates": 8, "tool_jobs": 64, "seconds": 1200, "first_useful_s": 300,
                                    "reserve_s": 60}
OUTPUTS = ("step:AP203", "step:AP214")
CHECKS = ("readback", "requirements", "equivalence", "export")
OK = ("passed", "not_applicable")
#: Candidate executors that made geometry (a tool's): the saved geometry's lineage and identity.
MADE_BY = ("worker", "heal")


@dataclass(frozen=True)
class EngineRequest:
    """The frozen CAD choice of one request: the tool policy, the shared budget (over :data:`DEFAULT_BUDGET`), the
    outputs the final gate verifies and the units of the plan."""

    policy: ToolPolicy = field(default_factory=ToolPolicy)
    budget: dict[str, float] = field(default_factory=dict)
    requested_outputs: tuple[str, ...] = ("step:AP203",)
    units: str = "mm"

    def __post_init__(self) -> None:
        bad = [k for k, v in self.budget.items() if k not in DEFAULT_BUDGET or not isinstance(v, (int, float)) or v < 0]
        if bad:
            raise ValueError(f"budget takes non-negative {sorted(DEFAULT_BUDGET)}, not {bad}")
        if not self.requested_outputs or not set(self.requested_outputs) <= set(OUTPUTS):
            raise ValueError(f"requested_outputs must be a non-empty subset of {OUTPUTS}")
        if self.units not in ("mm", "inch"):
            raise ValueError("units must be 'mm' or 'inch'")
        object.__setattr__(self, "budget", {**DEFAULT_BUDGET, **self.budget})
        object.__setattr__(self, "requested_outputs", tuple(self.requested_outputs))

    def frozen(self) -> dict[str, Any]:
        return {**self.policy.frozen(), "units": self.units, "requested_outputs": list(self.requested_outputs),
                "budget": dict(self.budget), "v": 3}


@dataclass
class ParentModel:
    """The exact revision a modify request starts from: its spec and its stored STEP bytes."""

    spec: ModelSpec
    step: bytes
    revision_id: str | None = None


@dataclass
class EngineOutcome:
    """``status``: fully_conformant | failed | cancelled | budget_exhausted. ``step``: the final STEP when fully
    conformant, else the best useful candidate's (None: there is none); ``result``: what to save, only when fully
    conformant; ``report``: the requirement report of the stored STEP (None until that check ran)."""

    status: str
    step: bytes | None
    result: BuildResult | None
    record: dict[str, Any]
    error: dict[str, Any] | None
    report: dict[str, Any] | None = None


class _Live:
    """Thread-safe registry ``live_key -> record`` of running requests; finished ones stay for late readers (the last
    ``keep``)."""

    def __init__(self, keep: int = 256) -> None:
        self.keep = keep
        self._lock = threading.Lock()
        self._records: OrderedDict[str, tuple[bool, dict[str, Any]]] = OrderedDict()

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            found = self._records.get(key)
        return copy.deepcopy(found[1]) if found else None

    def put(self, key: str, record: dict[str, Any], *, done: bool = False) -> None:
        snapshot = copy.deepcopy(record)
        with self._lock:
            self._records[key] = (done, snapshot)
            self._records.move_to_end(key)
            finished = [k for k, (d, _) in self._records.items() if d]
            for k in finished[: max(0, len(finished) - self.keep)]:
                del self._records[k]


LIVE = _Live()


def live(key: str) -> dict[str, Any] | None:
    """A copy of the current record of the request running (or recently finished) under ``key``."""
    return LIVE.get(key)


def step_toward(cur: ModelSpec, target: ModelSpec) -> ModelSpec:
    """The design one reviewed edit from ``cur`` toward ``target``: the first changed field of the first changed op,
    else the first op ``target`` appends, as soon as that intermediate design validates (more changes join it while it
    does not); ``target`` itself when they share no op order (an op dropped or reordered, another base)."""
    a, b = spec_dump(cur), spec_dump(target)
    changes = _changes(a, b)
    if changes is None:
        return target
    work = copy.deepcopy(a)
    for kind, i, k in changes:
        if kind == "append":
            work["ops"].append(copy.deepcopy(b["ops"][i]))
        elif k in b["ops"][i]:
            work["ops"][i][k] = copy.deepcopy(b["ops"][i][k])
        else:
            work["ops"][i].pop(k, None)
        try:
            return ModelSpec.model_validate(work)
        except ValidationError:
            continue
    return target


def _changes(a: dict[str, Any], b: dict[str, Any]) -> list[tuple[str, int, str | None]] | None:
    """The field edits ``("edit", op index, field)`` then appends ``("append", op index, None)`` from spec dump ``a``
    to ``b``; None when they share no op order (an op dropped or reordered, another base)."""
    ids_a, ids_b = [o["id"] for o in a["ops"]], [o["id"] for o in b["ops"]]
    if a.get("base") != b.get("base") or ids_b[: len(ids_a)] != ids_a:
        return None
    out: list[tuple[str, int, str | None]] = [
        ("edit", i, k) for i, (oa, ob) in enumerate(zip(a["ops"], b["ops"]))
        for k in list(dict.fromkeys([*ob, *oa])) if oa.get(k) != ob.get(k)]
    return out + [("append", j, None) for j in range(len(ids_a), len(ids_b))]


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #


def _error(category: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"category": category, "message": message, "alternatives": [], **extra}


class _Stop(Exception):
    """Ends the run with ``status`` and the record's ``error``."""

    def __init__(self, status: str, error: dict[str, Any]):
        super().__init__(error["message"])
        self.status, self.error = status, error


@dataclass
class _Candidate:
    """One geometry package: the parent's STEP (``executor`` parent) or an operation's output."""

    g: str
    step: bytes
    brep: bytes | None
    spec: ModelSpec  # the design it realizes once its review accepts it
    tool: str | None
    executor: str  # parent | worker | unchanged | heal
    runtime: dict[str, Any]
    package: dict[str, Any]
    review: dict[str, Any] | None = None
    result: BuildResult | None = None  # a race winner: its BuildResult (the API re-export that is stored)
    labels: list[dict[str, Any]] | None = None  # a heal output: its face LABELs (the next H3 edit's input)

    @property
    def sha(self) -> str:
        return _sha(self.step)

    def passed(self) -> set[str]:
        return set(((self.review or {}).get("requirements") or {}).get("passed") or ())


@dataclass
class _Operation:
    """One planned step: ``ops`` the protocol plan (an edit's ops for H3; a create / rebuild's lowered plan, None when
    it does not lower or is the imported base alone: either way its result is the race winner of ``spec``; []: no
    geometric change), ``input`` the exact part an edit starts from as ``(format, bytes)``; from a create plan its
    ``prepare`` (an imported base the worker fuses / fixes first), ``files`` (a text op's font) and ``warnings``."""

    kind: str  # create | edit
    purpose: str  # create | edit | rebuild
    spec: ModelSpec
    ops: list[dict[str, Any]] | None
    input: tuple[str, bytes] | None = None
    source: str | None = None  # the candidate (G id) or "base" the edit starts from
    targets: list[dict[str, Any]] = field(default_factory=list)
    scope: str = "local"
    reason: str | None = None
    needs: set[str] = field(default_factory=set)
    prepare: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    warnings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _Race:
    """The latest race of the request: what it built, its candidates (``candidate_review.Candidate``, id = the record's
    ``g``) and their choice; ``result`` describes the chosen candidate (``described``)."""

    n: int
    spec: ModelSpec
    plan: Any
    base_step: bytes | None
    attempts: list[engine_runner.Attempt]  # of the tools the policy allows
    cands: list[Any]
    pick: dict[str, tuple[_Candidate, engine_runner.Attempt]]  # g -> (its record candidate, its attempt)
    groups: Any
    preference: tuple[str, ...]
    choice: Any = None
    settled: tuple[str, str] | None = None  # (requirements sha256, mode) the requirement review ran for
    result: BuildResult | None = None
    described: str | None = None
    superseded: bool = False  # a policy change dropped its winner and left nothing eligible: the design races again
    reqs: list[Any] = field(default_factory=list)  # the requirements of its review (H1's reviewer)
    healed: dict[str, tuple[_Candidate, engine_runner.Attempt]] = field(default_factory=dict)  # winner g -> after H1
    diagnosis: dict[str, Any] | None = None  # the bounded diagnosis of its failing op's prefix (failure feedback)
    repair: str | None = None  # what H2 said when it built nothing (failure feedback)
    policy: dict[str, Any] | None = None  # the tool policy it started under (RC04-A08: a round reuses it only under it)


class RaceBuilder:
    """One modeling request (module docstring): :meth:`build` per LLM round, :meth:`settle` with the round's requirements
    and check mode, :meth:`publish` as the engine stage, :meth:`close` when the request ends otherwise. ``provider``: the
    run's modeling provider under Turbo (the winner is an AI decision), None under standard; ``capture_build_prefix``: a
    failed edge op keeps its prefix receipt (source-grounded drawings)."""

    def __init__(self, req: EngineRequest, *, interrupt: Callable[[], str | None], live_key: str | None = None,
                 t0: datetime | None = None, attempt: dict[str, Any] | None = None,
                 prior: dict[str, Any] | None = None, checkpoint: Callable[[dict[str, Any]], None] | None = None,
                 provider: Any = None, capture_build_prefix: bool = False, suggested: Any = None,
                 parent: ParentModel | None = None, t0_operation_id: str | None = None, previews: bool = True,
                 worker_faults_system: bool = False):
        self.req, self.interrupt, self.live_key, self.on_checkpoint = req, interrupt, live_key, checkpoint
        self.provider, self.capture = provider, capture_build_prefix
        self.suggested = suggested  # what the person accepted from the prompt enhancer (parameter_ledger.Accepted)
        # the engine stage's request (publish): the requested design, its requirements and check, the race result the LLM
        # loop checked and the imported base's bytes
        self.spec: ModelSpec | None = None
        self.requirements: list[Any] = []
        self.check: Callable[[bytes], dict[str, Any] | None] = lambda step: None
        # a modify request's parent revision, known from the start: the round reviews check the final solid against it
        self.parent: ParentModel | None = parent
        self.planning: BuildResult | None = None
        self.base_step: bytes | None = None
        self.target_sha: str | None = None
        self.started = time.monotonic()
        self.t0 = t0 or datetime.now(UTC)  # the request's start: the facts and the root deadline are timed from it
        self.stop: str | None = None  # the interrupt that stopped the run (cancelled, budget_exhausted, lease_lost, ...)
        age = max(0.0, self._since_t0())  # what the request used before the loop (queue, AI, an earlier attempt)
        limits = current_limits()
        left = limits.remaining_s() if limits is not None else None
        seconds = float(req.budget["seconds"]) if left is None else min(float(req.budget["seconds"]), age + max(0.0, left))
        self.deadline = self.started - age + seconds  # t0 + seconds on the monotonic clock
        self.policy = req.policy
        self.seen: set[str] = set()  # policy strings already acted on
        self.pending: ToolPolicy | None = None  # a policy change read, not yet applied
        self.cache: dict[tuple[str, str], dict[str, Any]] = {}  # (check, step sha) -> result
        self.current: _Candidate | None = None
        self.best: _Candidate | None = None
        # every useful candidate by the sha256 of the STEP bytes the caller's checks saw (its BuildResult's): ``keep``
        self.useful: dict[str, _Candidate] = {}
        self.rebuild: str | None = None  # why the next operation rebuilds the requested design whole
        self.report: dict[str, Any] | None = None  # the requirement report of the stored STEP
        self.used = {"candidates": 0, "tool_jobs": 0, "seconds": round(age, 3)}
        self.limits = {**req.budget, "seconds": round(seconds, 3)}
        resumed = _resumable(prior, attempt)
        if resumed is not None:  # the same request, cut short in an earlier attempt: its spending stays spent
            for k in ("candidates", "tool_jobs"):
                self.used[k] = int(resumed["used"].get(k) or 0)
        self.record: dict[str, Any] = {
            "v": 3, "request": req.frozen(), "policy": self.policy.frozen(), "status": None, "stage": "freeze",
            "error": None, "parameters": None, "attempt": attempt, "resumed": resumed,
            "facts": {"useful": False, "timely_delivery": False, "fully_conformant": False, "timely_conformance": False,
                      "t0": "request" if t0 else "loop", "t0_at": self.t0.isoformat(), "t0_operation_id": t0_operation_id,
                      "t_useful_s": None, "t_delivered_s": None,
                      "t_conformant_s": None, "no_change_needed": False},
            "operations": [], "candidates": [], "attempts": [], "best": None, "tools_used": [], "policy_changes": [],
            "acceptance": {"checks": {k: {"status": "not_run"} for k in CHECKS}, "open": [],
                           "stored_step_sha256": None, "final_step_sha256": None},
            "ledger": {"limits": self.limits, "used": self.used}, "timeline": [], "races": [], "heals": [],
            "diagnoses": [],
        }
        if resumed is not None and (prior or {}).get("contracts"):  # RC03-A08: its change contract versions go on
            self.record["contracts"] = list((prior or {})["contracts"])
        self.calls: list[Any] = []  # Turbo decision calls (the caller records them with the run's calls)
        self.rounds = 0
        self.last: _Race | None = None
        self.outcome: EngineOutcome | None = None  # the record ended (published, stopped or closed)
        # a stop the CAD tools met in the LLM loop: nothing races any more; :meth:`close` ends the record with it, after
        # the caller kept the loop's best candidate (:meth:`keep`)
        self.halt: _Stop | None = None
        from . import engine_previews

        # model stage previews (flag model_stage), frozen for the request; ``previews=False`` (a fixed evaluation case,
        # scoring E3) makes none whatever the flag says
        self.previews = previews and engine_previews.enabled()
        self.preview_refs: list[dict[str, Any]] = []  # the previews still being made (engine_previews.fill)
        # P1 option repair_feedback (design §6): a round in which no CAD worker could give a verdict ends the request as
        # the system's failure (``cad_worker_unavailable``, :meth:`_round`) instead of a build failure the model repairs
        self.worker_faults_system = worker_faults_system
        # the last round was refused by the planner before any worker ran (read by the feedback block only)
        self.planner_refused = False

    # ------------------------------------------------------------------ the LLM loop's callbacks

    def build(self, spec: ModelSpec, base_step: bytes | None = None) -> BuildResult:
        """One round: race ``spec`` (``base_step``: its imported base's bytes), read back and group the candidates and
        choose without requirements yet (:meth:`settle` adds them); the BuildResult of the chosen candidate, else of the
        failure. A request the CAD tools stopped (cancel, budget, root deadline) races no more: that stop is raised as a
        stop-class ``ProviderError``, so the LLM loop ends as it does before a model call (no repair round on it).
        A round that asks for exactly what the latest race raced reuses it (:meth:`_reuse`)."""
        from ..ai.providers.base import ProviderError

        self.rounds += 1
        self.planner_refused = False
        if self.outcome is None and self.halt is None:
            try:
                reused, why = self._reuse(spec, base_step)
                if reused is not None:
                    return reused
                return self._round(spec, base_step, why)
            except _Stop as stop:
                self.halt = stop
            except ProviderError:  # a no-verdict round (worker_faults_system): the request's end, not a defect
                raise
            except Exception:  # a defect here reaches the LLM loop as a build exception; the log keeps it
                log.exception("CAD worker race failed")
                raise
        self.last = None
        end = self.halt if self.halt is not None else self.outcome
        status, err = end.status, end.error or {}
        message = err.get("message") or status
        if status in ("cancelled", "budget_exhausted"):
            code = self.stop if self.stop in ("cancelled", "lease_lost") else status
            raise ProviderError(code, f"the CAD tools stopped the request ({status}): {message}"[:500])
        return self._failed(spec, status, message)

    def _reuse(self, spec: ModelSpec, base_step: bytes | None) -> tuple[BuildResult | None, dict[str, Any] | None]:
        """RC04-A08: the latest race once more when this round asks for exactly what it raced — the same spec, imported
        base and tool policy — and it has ok candidates: nothing new races (a ``reuse_race`` mark; the race entry's
        ``reused_by_rounds``: the round and the change contract it is bound to, ``contract_sha256``) and :meth:`settle`
        reviews its candidates under the round's requirements: (its result, None). Otherwise (None, why the next race is
        needed: ``races[].why``, ``first`` / ``spec_changed`` with the op ids and spec fields / ``base_changed`` /
        ``policy_changed`` / ``no_ok_candidate`` / ``superseded`` / ``no_race_to_reuse``)."""
        prev = self.last
        self._apply_policy()  # a change read since then counts (it may drop the race's candidates)
        if prev is None:
            return None, {"code": "first" if not self.record["races"] else "no_race_to_reuse"}
        a, b = spec_dump(prev.spec), spec_dump(spec)
        ops_a, ops_b = {o["id"]: o for o in a["ops"]}, {o["id"]: o for o in b["ops"]}
        changed = [i for i in dict.fromkeys([*ops_a, *ops_b]) if ops_a.get(i) != ops_b.get(i)]
        fields = [k for k in dict.fromkeys([*a, *b]) if k != "ops" and a.get(k) != b.get(k)]
        if changed or fields:
            why = {"code": "spec_changed", "ops": changed, "fields": fields}
        elif prev.base_step != base_step:
            why = {"code": "base_changed"}
        elif prev.policy != self.policy.frozen():
            why = {"code": "policy_changed", "from": prev.policy, "to": self.policy.frozen()}
        elif prev.superseded or not prev.cands:
            why = {"code": "superseded" if prev.superseded else "no_ok_candidate"}
        else:
            entry = next(r for r in self.record["races"] if r["n"] == prev.n)
            entry.setdefault("reused_by_rounds", []).append(
                {"round": self.rounds, "contract_sha256": (self.record.get("contracts") or [{}])[-1].get("sha256")})
            self._mark("reuse_race", "ok", f"race {prev.n}: same spec, base and policy; its candidates are reviewed again")
            return prev.result, None
        self.last = None
        return None, why

    def settle(self, requirements: Sequence[Any], mode: str) -> BuildResult | None:
        """The latest race reviewed against ``requirements`` in the request's check ``mode`` and its winner chosen (D5;
        Turbo: one AI decision among two or more eligible candidates): the chosen candidate's BuildResult, which changes
        when the choice does. None when the latest build raced nothing; once per requirements and mode."""
        if self.last is None or self.last.choice is None:
            return None
        if self.outcome is not None or self.halt is not None:
            return self.last.result
        try:
            return self._review(requirements, mode)
        except _Stop as stop:
            self.halt = stop
            return self.last.result if self.last is not None else None

    def _review(self, requirements: Sequence[Any], mode: str) -> BuildResult | None:
        """:meth:`settle`'s work (raises ``_Stop``). A policy change read here that dropped every candidate the race
        had chosen (:meth:`_drop_disallowed`) races the design again under the new policy first."""
        from ..cad import candidate_review as cr
        from ..cad.requirements import requirements_sha256

        key = (requirements_sha256(list(requirements)), mode)
        if self.last.settled == key and not self.last.superseded:
            return self.last.result
        self._enter("review")
        if self.last.superseded:
            failed = self._round(self.last.spec, self.last.base_step, {"code": "superseded"})
            if self.last is None:
                return failed
        race = self.last
        race.reqs, race.healed = list(requirements), {}  # these requirements judge H1's output (and the winner) anew
        member = functools.partial(self.check_step, origin="member")
        race.cands = [replace(c, review=cr.review(c.step, c.brep, race.reqs, mode, check=member,
                                                  lock=KERNEL_LOCK, readback_of=c.review.readback))
                      for c in race.cands]
        choice = cr.winner(race.cands, race.groups, race.preference)
        if self.provider is not None and choice.eligible:  # the call ends before the root deadline less the reserve
            from ..ai import race_decision

            left = min(race_decision.CALL_TIMEOUT_S, self._left() - self.limits["reserve_s"])
            turbo = race_decision.decide(**cr.decision_inputs(race.cands, race.groups, race.preference),
                                         standard=choice.winner, provider=self.provider, race=race.n, timeout_s=left)
            self.calls += turbo.calls
            choice = cr.adopt(choice, turbo.candidate, turbo.rule, turbo.decision, race.cands, race.groups)
        race.settled = key
        entry = next(r for r in self.record["races"] if r["n"] == race.n)
        entry["review"] = {"requirements_sha256": key[0], "mode": mode}
        self._choose(choice, entry, heal=True)
        self._mark("review", "chosen", f"race {race.n}: {choice.winner or 'none eligible'} ({choice.rule})")
        self._checkpoint()
        return race.result

    def publish(self, spec: ModelSpec, requirements: Sequence[Any], *, check: Callable[[bytes], dict[str, Any] | None],
                planning: BuildResult | None = None, base_step: bytes | None = None) -> EngineOutcome:
        """The engine stage: create -> the final verification and publishing of the accepted winner of ``spec``'s race;
        modify (the request's ``parent``) -> the per-operation loop from the parent's exact STEP, ``planning`` (the
        race's result) its reference and the race winner its rebuild. ``check(step)``: the caller's requirement check of exact STEP
        bytes (None: not evaluated), run on every candidate and on the stored STEP; ``base_step``: the bytes of the
        imported STEP base of ``spec`` (when it has one). Tool, geometry, budget, interrupt and controller outcomes are
        returned, never raised."""
        if self.halt is not None:  # the CAD tools stopped the request in the LLM loop: nothing is published
            return self.close(self.halt.status, self.halt.error)
        if self.outcome is not None:
            return self.outcome
        self.spec, self.requirements, self.check = spec, list(requirements or ()), check
        self.planning, self.base_step, self.target_sha = planning, base_step, _spec_sha(spec)
        with timings.stage("publish"):
            self.outcome = self._guarded(self._loop if self.parent is not None else self._publish_winner)
        return self.outcome

    def close(self, status: str, error: dict[str, Any] | None) -> EngineOutcome:
        """End the record of a request that ends without publishing (a stop, or the LLM loop gave up), once — with the
        stop the CAD tools met (``halt``) when there was one; the outcome keeps the best useful candidate's STEP."""
        if self.outcome is None:
            if self.halt is not None:
                status, error = self.halt.status, self.halt.error
            self.outcome = self._finish(status, error=error)
        return self.outcome

    def wait(self) -> dict[str, Any]:
        """The request waits for a person's answers: its record stays open (the attempt that resumes the request carries
        it on, ``resumed``) and only its live entry ends; a copy of the record."""
        self._mark(self.record["stage"], "waiting_input", done=True)
        return copy.deepcopy(self.record)

    def freeze_contract(self, contract: dict[str, Any]) -> None:
        """RC-03: a modify request's change contract (``parent_contract.change_contract``), frozen before the race it
        binds: the record's ``contracts`` (every version, oldest first; the latest binds the next race,
        ``races[].contract_sha256``, and the save), with a ``contract`` timeline mark, stored at once. Fail-closed: a store that fails raises (the mark says ``not_stored``), so nothing races on a contract that
        is not on record; a request without a store (no operation) keeps it in the record it returns."""
        self.record.setdefault("contracts", []).append(contract)
        self._mark("contract", "frozen", f"v{contract['version']} {contract['sha256'][:12]}")
        if self.on_checkpoint is None:
            return
        try:
            self.on_checkpoint(copy.deepcopy(self.record), strict=True)
        except Exception:
            self._mark("contract", "not_stored", f"v{contract['version']}")
            raise

    # ------------------------------------------------------------------ one round

    def _round(self, spec: ModelSpec, base_step: bytes | None, reason: dict[str, Any] | None) -> BuildResult:
        """One race of ``spec`` (``reason``: why it runs, ``races[].why``), its candidates read back, grouped and chosen."""
        from ..cad import engine_plan, race_build

        self.last = None
        self._enter("race")
        with timings.stage("lower"), KERNEL_LOCK:
            plan = engine_plan.lower(spec, units=self.req.units, base_step=base_step)
        if plan.problems or (spec.base is not None and base_step is None):  # refused before any worker runs
            self._mark("race", "no_plan", "; ".join(f"{p['code']} at {p['op'] or '-'}" for p in plan.problems[:1])
                       or "the imported base's bytes are missing")
            self.planner_refused = True
            good = self._last_good(spec, plan, base_step)
            with timings.stage("describe"), KERNEL_LOCK:
                return race_build.to_build_result(spec, plan, good, [good] if good else [], policy=self.policy,
                                                  base_step=base_step, capture_build_prefix=self.capture)
        if plan.base is not None and not plan.ops:  # the imported base alone: no op for a worker, nothing races
            alone, alone_entry = self._base_alone(spec, plan, base_step, reason)
            return self._reviewed(spec, plan, base_step, alone, alone_entry, [], self.policy.frozen())
        kind = "edit" if plan.base is not None else "create"
        attempts: list[engine_runner.Attempt] = []
        members: list[str] = []  # every tool raced this round, as tool_registry.order ranked it: the preference
        entry = None
        while True:  # a policy change that superseded every member: the tools it newly allows race, once each
            d = tool_registry.order(kind, plan.needs, preferred=self.policy.preferred_tool,
                                    allowed=self.policy.allowed_tools, exclude=set(members))
            if not d["order"]:
                break
            if entry is not None:
                self.record["races"].append(entry)
            under = self.policy.frozen()  # the policy this race starts under (a change during it does not make it)
            got, entry = self._race(spec, plan, d["order"], base_step, reason)
            entry["not_members"] = {c["tool"]: c["reason"]["code"] for c in d["candidates"]  # allowed, not raced: why
                                    if c["reason"] and c["reason"]["code"] not in ("not_allowed", "ruled_out")}
            # AC30: which feature tokens of this plan each such tool does not support (the routing explanation)
            entry["needs"] = sorted(plan.needs)
            entry["unsupported"] = {c["tool"]: c["missing"] for c in d["candidates"]
                                    if c["reason"] and c["reason"]["code"] == "unsupported"}
            members += d["order"]  # members the tool job budget left out (_race) never race this round
            attempts += [a for a in got if a.tool in self.policy.allowed_tools]
            if any(a.status == "ok" for a in attempts):
                break
        if not attempts:  # nothing raced, or a policy change superseded every member and no allowed tool can build it
            if entry is not None:
                self.record["races"].append(entry)
            why = d["reason"]
            if self.worker_faults_system and why["code"] != "unsupported":
                self._no_verdict(f"nothing raced: {why['code']} ({why['detail']})")
            return self._failed(spec, "unsupported" if why["code"] == "unsupported" else "environment_unavailable",
                                f"no allowed CAD tool can build this design now: {why['detail']}")
        if self.worker_faults_system and self._gave_no_verdict(attempts):
            self.record["races"].append(entry)
            self._no_verdict(", ".join(f"{a.tool} {(a.error or {}).get('category') or a.status}"
                                       + (f" ({(a.error or {})['detail']})" if (a.error or {}).get("detail") else "")
                                       for a in attempts))
        return self._reviewed(spec, plan, base_step, attempts, entry, members, under)

    def _reviewed(self, spec: ModelSpec, plan: Any, base_step: bytes | None, attempts: list[engine_runner.Attempt],
                  entry: dict[str, Any], members: list[str], under: dict[str, Any]) -> BuildResult:
        """The round's ``ok`` attempts as its candidates: read back, grouped, H2 when none reads back, chosen; the
        latest race (``members``: its preference, ``under``: the policy it started under) and its BuildResult."""
        from ..cad import candidate_review as cr

        pick: dict[str, tuple[_Candidate, engine_runner.Attempt]] = {}
        cands = []
        for a in (a for a in attempts if a.status == "ok"):
            c = self._candidate(a.artifacts["step"], a.artifacts.get("brep"), spec, a.tool, "worker", a.runtime or {},
                                None, a.id, race=entry["n"], labels=((a.result or {}).get("faces") or {}).get("labels"))
            pick[c.g] = (c, a)
            cands.append(cr.Candidate(c.g, a.tool, c.step, c.brep, cr.review(c.step, c.brep, [], "create",
                                                                              check=revisions.check_step,
                                                                              lock=KERNEL_LOCK,
                                                                              body_kind=c.package["body_kind"])))
        groups = cr.agreement(cands, lock=KERNEL_LOCK)
        self.last = race = _Race(entry["n"], spec, plan, base_step, attempts, cands, pick, groups, tuple(members),
                                 policy=under)
        entry.update(candidates=list(pick), **groups.record())
        self.record["races"].append(entry)  # before the choice: a defect describing it never drops the race
        if not any(c.review.readback["status"] == "passed" for c in cands):  # no member built a usable part
            self._h2(race, entry)
        self._choose(cr.winner(race.cands, groups, race.preference), entry)
        self._mark("race", "reviewed", f"race {entry['n']}: {entry['winner'] or 'none eligible'}")
        self._checkpoint()
        return self.last.result

    @staticmethod
    def _gave_no_verdict(attempts: list[engine_runner.Attempt]) -> bool:
        """P1 design §6: no member built and every one ended without a verdict on the spec (``ocp_build.NO_VERDICT``:
        the worker could not run, or it was cancelled or superseded)."""
        from ..cad.ocp_build import NO_VERDICT

        return bool(attempts) and all(a.status != "ok" and (a.error or {}).get("category") in NO_VERDICT for a in attempts)

    def _no_verdict(self, members: str) -> None:
        """End the round as the system's failure (P1 design §6): a ``race`` / ``no_verdict`` mark, then
        ``cad_worker_unavailable`` (class ``local``: never a repair round, the request ends ``failed``)."""
        from ..ai.providers.base import ProviderError

        self._mark("race", "no_verdict", members[:300])
        raise ProviderError("cad_worker_unavailable", f"no CAD worker could give a verdict on this design: {members}"[:500],
                            retryable=False, failure_class="local")

    def _last_good(self, spec: ModelSpec, plan: Any, base_step: bytes | None) -> engine_runner.Attempt | None:
        """The part before the op the planner refused, built by the ``ocp`` worker (one tool job, recorded with its
        window): the last good state the round's feedback describes (metrics, faces), as the in-process kernel's failed
        build did. None when the first op is refused, ``ocp`` is not allowed or the tool job budget is used up; like a
        race it starts only before the root deadline less the reserve, and its window is the race's (D6)."""
        from ..cad import engine_plan

        ids = [o.id for o in spec.ops]
        op = next((p.get("op") for p in plan.problems), None)
        if op not in ids[1:] or "ocp" not in self.policy.allowed_tools or self.used["tool_jobs"] >= self.limits["tool_jobs"]:
            return None
        with timings.stage("lower"), KERNEL_LOCK:
            head = engine_plan.lower(spec.model_copy(update={"ops": spec.ops[:ids.index(op)]}), units=self.req.units,
                                     base_step=base_step)
        if not head.ok:
            return None
        self._in_time("race")
        window, why = self._window()
        (att,) = engine_runner.race(["ocp"], head.ops, input=("step", base_step) if head.base is not None else None,
                                    prepare=head.prepare, files=head.files, window_s=window, interrupt=self._member_poll)
        self._record_attempt(att, operation=None, race=None, purpose=f"last good state before {op}",
                             window_s=round(window, 3), window_reason=why)
        if att.status == "cancelled":
            raise self._stopping(f"stopped ({self.stop}) while the last good state before {op} was built", stage="race")
        return att if att.status == "ok" else None

    def _race(self, spec: ModelSpec, plan: Any, members: list[str], base_step: bytes | None,
              reason: dict[str, Any] | None) -> tuple[list[engine_runner.Attempt], dict[str, Any]]:
        """One race of ``members`` within the budget (one candidate round; one tool job per member, the members past
        the budget, last in preference, stay out) and before the final reserve, in its window, each member writing the
        per-op records of the W3 ops; its attempts recorded and its entry (appended by the caller). A stop during it
        kills every member and ends the request."""
        from ..cad.feature_checks import feature_ops

        members = members[:self._admit("race")]
        self.used["candidates"] += 1
        window, why = self._window()
        n = len(self.record["races"]) + 1
        self._mark("race", "running", f"race {n}: {', '.join(members)}")
        got = engine_runner.race(members, plan.ops, input=("step", base_step) if plan.base is not None else None,
                                 prepare=plan.prepare, files=plan.files, window_s=window, interrupt=self._member_poll,
                                 steps=feature_ops(spec))
        self._apply_policy()  # a change read during the race holds from here on
        for a in got:
            rec = self._record_attempt(a, operation=None, race=n)
            if a.status == "ok" and a.tool not in self.policy.allowed_tools:
                rec["discarded"] = "policy_changed"  # a late result of a tool the change disallows never counts
        entry = self._race_entry(n, spec, members, window, why, got, reason)
        self._mark("race", "ended", f"race {n}: " + ", ".join(f"{a.tool} {a.status}" for a in got))
        if any(a.status == "cancelled" for a in got):
            self.record["races"].append(entry)
            raise self._stopping(f"stopped ({self.stop}) while race {n} ran", stage="race")
        return got, entry

    def _base_alone(self, spec: ModelSpec, plan: Any, base_step: bytes,
                    reason: dict[str, Any] | None) -> tuple[list[engine_runner.Attempt], dict[str, Any]]:
        """A plan with an imported STEP base and no op for a worker (every op semantic-only or suppressed; the workers
        refuse an empty plan) races nothing and starts no job: its one candidate is the base itself
        (``race_build.base_attempt``: an ``ocp`` attempt without a process, the base's own STEP bytes or, ``prepare:
        "base"``, the prepared part's export), read back, reviewed and chosen as a member's is (:meth:`_reviewed`). One
        candidate round within the same budget and deadline as a race; its ``races[]`` entry has no members and
        ``window_reason`` ``base_alone``."""
        from ..cad import race_build

        self._admit("race", jobs=0)
        self.used["candidates"] += 1
        n = len(self.record["races"]) + 1
        with timings.stage("describe"), KERNEL_LOCK:
            att = race_build.base_attempt(plan, base_step)
        self._record_attempt(att, operation=None, race=n, purpose="the imported base alone: no op for a worker")
        self._mark("race", "base_alone", f"race {n}: the imported base is the candidate, no worker runs")
        return [att], self._race_entry(n, spec, [], 0.0, "base_alone", [att], reason)

    def _race_entry(self, n: int, spec: ModelSpec, members: list[str], window: float, why: str,
                    got: list[engine_runner.Attempt], reason: dict[str, Any] | None) -> dict[str, Any]:
        """Race ``n``'s ``races[]`` entry before its review adds the candidates, groups and choice."""
        return {"n": n, "round": self.rounds, "spec_sha256": _spec_sha(spec), "members": list(members),
                "window_s": round(window, 3), "window_reason": why,
                "waited_s": max((a.waited_s or 0.0 for a in got), default=0.0), "attempts": [a.id for a in got],
                "candidates": [], "groups": [], "pairs": [], "agreement_tolerance_mm": None, "winner": None,
                "rule": None, "decision": None, "review": {"requirements_sha256": None, "mode": None},
                "contract_sha256": (self.record.get("contracts") or [{}])[-1].get("sha256"), "why": reason}

    def _choose(self, choice: Any, entry: dict[str, Any], *, heal: bool = False) -> None:
        """Record the race's choice; its target (the winner, else the best useful candidate) becomes the round's
        BuildResult and a useful result. ``heal`` (the round's requirement review, :meth:`settle`): the winner is the
        model H1 leaves (:meth:`_h1`); otherwise a winner H1 already healed stays healed and no heal job starts (a
        choice made again after a policy change). Without a target, the BuildResult describes the members' failures (a
        result that did not read back among them: ``invalid_result``) and what H2 and the diagnosis said
        (:meth:`_h2`)."""
        from ..cad import race_build
        from ..cad.candidate_review import unread_attempt

        race = self.last
        race.choice = choice
        entry.update({k: v for k, v in choice.record().items() if k != "tool"})
        for c in race.cands:
            race.pick[c.id][0].review = race.pick[c.id][0].package["review"] = c.review.record()
        target = choice.target
        cand, att = (self._h1(race, target, entry) if heal and target == choice.winner
                     else race.healed.get(target, race.pick[target])) if target else (None, None)
        g = cand.g if cand else None
        if race.result is None or g != race.described:
            unread = {} if target else {race.pick[c.id][1].id: c.review.readback for c in race.cands}
            what = "one valid solid" if _body_kind(race.spec) == "solid" else "a valid surface"
            atts = [unread_attempt(replace(a), unread[a.id], what) if a.id in unread else a for a in race.attempts]
            with timings.stage("describe"), KERNEL_LOCK:
                result = race_build.to_build_result(race.spec, race.plan, att, atts, policy=self.policy,
                                                    base_step=race.base_step, capture_build_prefix=self.capture,
                                                    diagnosis=race.diagnosis, repair=race.repair)
            race.result, race.described = result, g
        if cand is not None:
            cand.result = race.result
            self._useful(cand)

    # ------------------------------------------------------------------ healing and diagnosis (design §7, §7A)

    def _h1(self, race: _Race, w: str, entry: dict[str, Any]) -> tuple[_Candidate, engine_runner.Attempt]:
        """H1 shape repair of the race winner ``w`` (its exact BREP and face labels, on ``ocp`` whatever
        ``allowed_tools`` says: D2), once per requirement review (``race.healed``): what the round describes. A changed
        output that H1 accepted (it reads back and, the winner being eligible, is eligible with the round's
        requirements) is a candidate of the round, executor ``heal``; a no-op, a rejection (recorded) or no tool job
        left keeps the winner. An H2 output had its H1 in its own job."""
        from ..cad import healing

        won = race.pick[w]
        if w in race.healed or won[0].executor == "heal":
            return race.healed.get(w, won)
        if not self._room():
            self._mark("heal", "skipped", f"H1 of {w}: no tool job or time left")
            return won
        cand, att = won
        model = healing.Model(cand.step, cand.brep, ((att.result or {}).get("faces") or {}).get("labels"),
                              next(c.review for c in race.cands if c.id == w))
        kind = _body_kind(race.spec)
        heal = healing.h1(model, review=_reviewer(race.reqs, race.settled[1], kind,
                                                  functools.partial(self.check_step, origin="heal")), interrupt=self._poll,
                          timeout_s=self._job_s(), body_kind=kind)
        race.healed[w] = self._healed(heal, model, race, entry, source=w, base=att) or won
        return race.healed[w]

    def _h2(self, race: _Race, entry: dict[str, Any]) -> None:
        """No member built a part that reads back. When one failed at a plan op with the part before it (its
        ``prefix``; the ``ocp`` member's first), that prefix is diagnosed with the op in focus (design §7A) and, for a
        fillet / chamfer / boolean op, H2 repairs the op on it (same values, the findings ordering its strategies) and
        runs the plan's later ops and H1 in the same job (design §7). An output that reads back is a candidate of this
        race (executor ``heal``); otherwise what H2 said and the bounded diagnosis go to the LLM with the round's
        failure (``race.repair``, ``race.diagnosis``). The job writes the per-op records of the W3 ops it runs (the
        member wrote those before the op). One tool job is kept for H2: the diagnosis takes only the others."""
        from ..cad import candidate_review as cr
        from ..cad import healing
        from ..cad.feature_checks import feature_ops

        ids = [o["id"] for o in race.plan.ops]
        src = next((a for a in sorted(race.attempts, key=lambda a: a.tool != "ocp")
                    if a.status != "ok" and a.prefix and (a.error or {}).get("op") in ids), None)
        if src is None or not self._room():
            return
        i = ids.index(src.error["op"])
        target, labels = race.plan.ops[i], ((src.result or {}).get("prefix") or {}).get("faces")
        kind = healing.repair_kind(target)
        left = int(self.limits["tool_jobs"] - self.used["tool_jobs"])
        race.diagnosis = self._diagnose(race, entry, ("brep", src.prefix), ops=race.plan.ops[:i + 1], labels=labels,
                                        focus={"op": target["id"], "kind": kind or "shape", "tool": None},
                                        used_by="h2" if kind else "llm", jobs=left - 1 if kind else left)
        if kind is None:
            return
        if not self._room():
            self._mark("heal", "skipped", f"H2 of {target['id']}: no tool job or time left")
            return
        prefix = healing.Model(None, src.prefix, labels)
        ran = set(ids[i:])
        kind = _body_kind(race.spec)
        heal = healing.h2(prefix, target, race.plan.ops[i + 1:], review=_reviewer([], "create", kind),
                          findings=race.diagnosis["findings"] if race.diagnosis else None, interrupt=self._poll,
                          timeout_s=self._job_s(), steps=[o for o in feature_ops(race.spec) if o in ran], body_kind=kind)
        made = self._healed(heal, prefix, race, entry, source=None, base=src)
        if made is None:
            said = (heal.attempt.error or {}).get("message") or heal.attempt.status
            race.repair = f"The server's feature repair (H2) of {target['id']} with the same values failed: {said}"
            return
        race.pick[made[0].g] = made
        race.cands.append(cr.Candidate(made[0].g, made[0].tool, made[0].step, made[0].brep, heal.output.review))
        entry["candidates"] = list(race.pick)

    def _healed(self, heal: Any, model: Any, race: _Race, entry: dict[str, Any], *, source: str | None,
                base: engine_runner.Attempt) -> tuple[_Candidate, engine_runner.Attempt] | None:
        """Record one create-time heal job (H1 / H2: its attempt, one tool job, and its ``heals[]`` entry). Its
        accepted, changed output becomes a candidate of ``race`` (executor ``heal``, from ``source``; not another
        candidate round) described with ``base``'s per-op trace (:func:`app.cad.healing.described`); None otherwise. A
        cancelled job stops the request."""
        from ..cad import healing

        a = heal.attempt
        self._record_attempt(a, operation=None, race=race.n, purpose=f"{heal.step} of {heal.op or source}")
        made = None
        if heal.accepted and heal.output is not model:
            out = heal.output
            c = self._candidate(out.step, out.brep, race.spec, a.tool, "heal", a.runtime or {}, None, a.id,
                                source=source, race=race.n, labels=out.labels)
            c.labels, c.review = out.labels, out.review.record()
            c.package["review"] = c.review
            made = (c, healing.described(a, base))
        g = made[0].g if made else source if heal.accepted else None
        self.record["heals"].append(heal.record(len(self.record["heals"]) + 1, round=entry["round"], candidate=g))
        if self.previews:  # a rejected output is no candidate: the heal entry names its preview itself
            out = heal.output if heal.output is not model else None
            self.record["heals"][-1]["preview"] = made[0].package.get("preview") if made else (
                self._preview(out.part, out.labels, _sha(out.step)) if out is not None and out.step is not None else None)
        if a.status == "cancelled":
            raise self._stopping(f"stopped ({self.stop}) while the ocp heal job ran", stage=self.record["stage"])
        self._mark("heal", "accepted" if heal.accepted else "rejected", f"{heal.step} of {heal.op or source}")
        self._checkpoint()
        return made

    def _h3(self, op: _Operation, rec: dict[str, Any]) -> None:
        """H3 (design §7): the edit's ops, then H1, in one heal job on ``ocp`` (whatever ``allowed_tools`` says: D2) on
        the current state's exact bytes (the parent's STEP, then each healed state's BREP and face labels). Its output
        (executor ``heal``) is reviewed like any candidate (:meth:`_judge`: readback, the requirement check and, for the
        requested design, the race result's geometry), the one review of the edit: its ``heals[]`` entry keeps that
        review and verdict. An edit H3 cannot make (no tool job or time left for it, a failed job, an output that review
        rejects) changes strategy once, as an edit without a confined plan does: the requested design is rebuilt whole
        (its race winner, which needs no job)."""
        from ..cad import engine_plan, healing

        if not self._room():
            problem = _error("budget_exhausted", "no tool job or time is left for the H3 job", stage="execute")
        else:
            cur = self.current
            self._mark("execute", "running", "ocp (H3)")
            heal = healing.h3_edit(healing.Model(cur.step, cur.brep, cur.labels, body_kind=cur.package["body_kind"]),
                                   engine_plan.Refinement(op.ops, op.targets, op.scope), interrupt=self._poll,
                                   timeout_s=self._job_s(), body_kind=_body_kind(op.spec))
            a, out = heal.attempt, heal.output
            self._record_attempt(a, operation=rec["n"])
            rec["attempts"].append(a.id)
            self._mark("execute", a.status, "ocp (H3)")
            cand = None
            if out is not None:
                cand = self._candidate(out.step, out.brep, op.spec, a.tool, "heal", a.runtime or {}, rec["n"], a.id,
                                       op.source, labels=out.labels)
                cand.labels = out.labels
            entry = heal.record(len(self.record["heals"]) + 1, round=self.rounds, candidate=cand.g if cand else None)
            if self.previews:
                entry["preview"] = cand.package.get("preview") if cand else None
            self.record["heals"].append(entry)
            if a.status == "cancelled":
                raise self._stopping(f"stopped ({self.stop}) while the ocp heal job ran", tool="ocp")
            if cand is None:  # the job failed: its error says why
                problem = _error("modeling_failed", (a.error or {}).get("message") or a.status)
            else:
                problem = self._judge(cand, op.spec)
                entry.update(review=cand.review, accepted=problem is None)
            if problem is None:
                return self._settle(op, rec, cand, None)
        rec["status"] = "failed"
        self.rebuild = f"H3 did not make the edit of {op.source}: {problem['message']}"[:300]
        self._mark("execute", "strategy_changed", "rebuild the requested design whole")
        self._checkpoint()

    def _diagnose(self, race: _Race, entry: dict[str, Any], part: tuple[str, bytes], *, ops: list[dict[str, Any]],
                  labels: list[dict[str, Any]] | None, focus: dict[str, Any], used_by: str,
                  jobs: int) -> dict[str, Any] | None:
        """One diagnosis of ``part`` (``diagnosis.launch``: the ``ocp`` diagnose job, then each ``diagnosis_helpers``
        inspect job; at most ``jobs`` of them start, each counted as a tool job when its process ran, its time cut to
        the root deadline less the reserve): its attempts and ``diagnoses[]`` entry recorded; the bounded report, None
        when the diagnose job did not end ok. It decides nothing (HL-R11): a helper's failure only sets its state."""
        from ..cad import diagnosis

        atts = diagnosis.launch(part, ops=ops, labels=labels, focus=focus, helpers=get_settings().diagnosis_helpers,
                                interrupt=self._poll, timeout_s=max(0.0, self._left() - self.limits["reserve_s"]),
                                jobs=jobs)
        for a in atts:
            self._record_attempt(a, operation=None, race=race.n, purpose=f"diagnosis of {focus['op']}")
        if not atts:
            return None
        report = diagnosis.build_report(atts, op_order=[o["id"] for o in race.plan.ops])
        self.record["diagnoses"].append(diagnosis.record(len(self.record["diagnoses"]) + 1, entry["round"], atts,
                                                         report, used_by))
        if self.previews:  # the diagnosed file itself: the MapShapes numbers its findings name
            self.record["diagnoses"][-1]["preview"] = self._preview(part, labels)
        if any(a.status == "cancelled" for a in atts):
            raise self._stopping(f"stopped ({self.stop}) while a diagnosis job ran", stage=self.record["stage"])
        self._checkpoint()
        return diagnosis.bounded(report) if atts[0].status == "ok" else None

    def _room(self) -> bool:
        """A heal or diagnosis job may start: a tool job is left and the root deadline less the reserve is not
        reached. Otherwise it is skipped, never a stop: the round keeps what it has (H3: the design is rebuilt)."""
        return self.used["tool_jobs"] < self.limits["tool_jobs"] and self._left() > self.limits["reserve_s"]

    def _job_s(self) -> float:
        return min(get_settings().engine_job_timeout_s, max(0.0, self._left() - self.limits["reserve_s"]))

    # ------------------------------------------------------------------ the engine stage

    def _requested(self) -> _Race | None:
        """The latest race when it built exactly the requested design."""
        race = self.last
        return race if race is not None and race.choice is not None and _spec_sha(race.spec) == self.target_sha else None

    def _winner(self) -> _Candidate | None:
        """The winner of the requested design's race under the policy now (:meth:`_drop_disallowed`), as H1 left it."""
        race = self._requested()
        if race is None or race.choice.winner is None:
            return None
        w = race.choice.winner
        return race.healed.get(w, race.pick[w])[0]

    def _accepted(self) -> _Candidate | None:
        """:meth:`_winner`; when a policy change dropped every candidate that race had chosen, the requested design is
        raced again under the new policy and reviewed in the mode of its last review first."""
        race = self._requested()
        if race is not None and race.superseded:
            self._round(race.spec, race.base_step, {"code": "superseded"})
            if self.last is not None:
                mode = race.settled[1] if race.settled else "modify" if self.parent is not None else "create"
                self._review(self.requirements, mode)
        return self._winner()

    def _publish_winner(self) -> BuildResult:
        self._freeze()
        self._parameters()  # a policy change read here drops the candidates it disallows
        cand = self._accepted()
        if cand is None:
            raise _Stop("failed", _error("requirements_unmet", "no race candidate of the requested design is eligible",
                                         stage="final_verify"))
        if cand.result is not self.planning:  # another candidate than the one the LLM loop checked: it must be its geometry
            problem = self._judge(cand, self.spec)
            if problem is not None:
                raise _Stop("failed", problem)
        cand.package["accepted"] = True
        self.current = cand
        return self._final()

    def _loop(self) -> BuildResult:
        self._freeze()
        self._parameters()
        if self.parent is not None:
            self._review_parent()
        while not self._realized():
            self._in_time("plan_operation")
            self._operate(self._plan())
        return self._final()

    def _guarded(self, body: Callable[[], BuildResult]) -> EngineOutcome:
        """``body`` to its verified result, then publish; every stop and controller defect ends the record."""
        try:
            try:
                result = body()
                self._enter("publish")  # the last point a cancel or a policy change is honoured
                while self._withdrawn():  # that change dropped what was just verified: verified again under it
                    result = body()
                    self._enter("publish")
                return self._finish("fully_conformant", result=result)
            except _Stop as stop:
                return self._finish(stop.status, error=stop.error)
        except Exception as exc:  # a defect of this controller: logged; the record ends failed and the best result is kept
            from ..ai.providers.base import ProviderError

            if isinstance(exc, ProviderError) and exc.failure_class == "local":
                # AC07: the request's control state could not be read (the native cancel poll, control_read): that
                # class on the record (the definition is continued, never repaired), not a controller crash
                return self._finish("failed", error=_error(exc.code, exc.message, failure_class="local"))
            log.exception("CAD modeling loop failed")
            return self._finish("failed", error=_error("crashed", f"modeling loop error: {type(exc).__name__}: {exc}"))

    def _withdrawn(self) -> bool:
        return self.current is not None and self.current.package.get("discarded") == "policy_changed"

    def _freeze(self) -> None:
        from ..cad.requirements import requirements_sha256

        self._mark("freeze", "started")
        try:
            reqs_sha = requirements_sha256(self.requirements)
        except ValueError as exc:  # pydantic ValidationError
            raise _Stop("failed", _error("input_invalid", f"the requirements do not validate: {exc}"[:500])) from None
        p, plan = self.parent, self.planning
        self.record["request"].update(
            spec_sha256=self.target_sha, requirements_sha256=reqs_sha,
            base_sha256=self.spec.base.blob_sha256 if self.spec.base else None,
            parent=None if p is None else {"revision_id": p.revision_id, "step_sha256": _sha(p.step),
                                           "spec_sha256": _spec_sha(p.spec)},
            planning=None if plan is None else {
                "build_key": plan.build_key, "kernel_version": plan.kernel_version,
                "step_sha256": _sha(plan.artifacts.step) if plan.artifacts.step else None})
        if self.spec.base is not None and (self.base_step is None
                                           or _sha(self.base_step) != self.spec.base.blob_sha256):
            raise _Stop("failed", _error("input_invalid", "the design's imported base bytes are missing or differ"))
        self._mark("freeze", "ok")

    def _parameters(self) -> None:
        """The ParameterLedger of the frozen requirements (app/cad/parameter_ledger.py)."""
        from ..cad.parameter_ledger import ledger

        self._enter("resolve_parameters")
        try:
            self.record["parameters"] = ledger(self.requirements, suggested=self.suggested)
        except ValueError as exc:
            self.record["parameters"] = {"v": 1, "entries": [], "counts": {}, "error": str(exc)[:300]}
        self._mark("resolve_parameters", "ok")

    def _review_parent(self) -> None:
        """The parent's exact STEP as the starting candidate: read back and checked against this request's
        requirements (what is still to do); compared with the race result only when the parent's spec is the requested
        design. A parent that fails that review cannot be edited reliably: the requested design is then rebuilt
        whole."""
        cand = self._candidate(self.parent.step, None, self.parent.spec, None, "parent", {}, None)
        cand.package["parent_revision_id"] = self.parent.revision_id
        problem = self._judge(cand, self.parent.spec)
        if problem is None:
            self.current = cand
            self._mark("review_parent", "ok", cand.g)
        else:
            self.rebuild = f"the parent revision's STEP is not its design's geometry: {problem['message']}"[:300]
            self._mark("review_parent", "rebuild", self.rebuild)

    def _realized(self) -> bool:
        return self.current is not None and _spec_sha(self.current.spec) == self.target_sha

    # ------------------------------------------------------------------ planning

    def _plan(self) -> _Operation:
        from ..cad import engine_plan

        self._enter("plan_operation")
        cur = self.current
        if cur is None or self.rebuild:
            purpose = "create" if self.parent is None and cur is None else "rebuild"
            return self._create(self.spec, purpose, self.rebuild)
        left = self.limits["candidates"] - self.used["candidates"] - 1  # one stays for a rebuild
        todo = _changes(spec_dump(cur.spec), spec_dump(self.spec))
        if todo is not None and len(todo) > left:
            return self._create(self.spec, "rebuild", f"{len(todo)} field edits do not fit the {left} candidates left; "
                                                      "the requested design is rebuilt whole")
        nxt = cur.spec
        while True:  # a change without geometric effect (no edit ops) joins the next edit instead of its own candidate
            nxt = step_toward(nxt, self.spec)
            with KERNEL_LOCK:
                rf = engine_plan.refinement(cur.spec, nxt, cur.step, units=self.req.units, base_step=self.base_step,
                                            build=self._planning_build)
            if not rf.ok:
                p = rf.problems[0]
                return self._create(self.spec, "rebuild", f"no confined edit of {cur.g} ({p['code']}: {p['detail']})"[:300])
            if rf.ops or _spec_sha(nxt) == self.target_sha:
                break
        fmt, data = ("brep", cur.brep) if cur.brep is not None else ("step", cur.step)
        return _Operation("edit", "edit", nxt, rf.ops, (fmt, data), cur.g, rf.targets, rf.scope, None,
                          tool_registry.plan_needs(rf.ops, edit=True, surface=cur.package["body_kind"] == "surface")
                          if rf.ops else set())

    def _planning_build(self, spec: ModelSpec) -> BuildResult:
        """``engine_plan.refinement``'s ``build`` (the material before an op that a probe anchor needs): the ``ocp``
        worker build of ``spec`` without export, one tool job recorded with its purpose. Called under ``KERNEL_LOCK``,
        which is free while the worker runs. No tool job or time left: a failed result (the edit is then rebuilt
        whole); a stop met in the job stops the request."""
        from ..cad import ocp_build

        if not self._room():
            return self._failed(spec, "budget_exhausted", "no tool job or time is left for the edit plan's build")
        KERNEL_LOCK.release()
        try:
            made = ocp_build.build_one(spec, self.base_step, export=False, interrupt=self._poll,
                                       timeout_s=self._job_s(), lock=KERNEL_LOCK)
        finally:
            KERNEL_LOCK.acquire()
        upto = spec.ops[-1].id if spec.ops else "F-00"
        for a in made.attempts:
            self._record_attempt(a, operation=None, race=None, purpose=f"edit planning: the part through {upto}")
        if any(a.status == "cancelled" for a in made.attempts):
            raise self._stopping(f"stopped ({self.stop}) while the edit plan's ocp build ran", stage="plan_operation")
        return made.result

    def _create(self, spec: ModelSpec, purpose: str, reason: str | None) -> _Operation:
        from ..cad import engine_plan

        with timings.stage("lower"), KERNEL_LOCK:
            plan = engine_plan.lower(spec, units=self.req.units, base_step=self.base_step)
        if plan.problems:
            p = plan.problems[0]
            why = f"no tool plan ({p['code']} at {p['op'] or '-'}: {p['detail']})"
            return _Operation("create", purpose, spec, None, reason=f"{reason}; {why}" if reason else why)
        made = {"needs": set(plan.needs), "files": dict(plan.files), "warnings": list(plan.warnings)}
        if plan.base is not None:  # the ops edit the imported base's exact bytes (no op: the base alone, its winner)
            return _Operation("edit", purpose, spec, plan.ops or None, ("step", self.base_step), "base", reason=reason,
                              prepare=plan.prepare, **made)
        return _Operation("create", purpose, spec, plan.ops, reason=reason, **made)

    # ------------------------------------------------------------------ execution

    def _operate(self, op: _Operation) -> None:
        rec = {"n": len(self.record["operations"]) + 1, "kind": op.kind, "purpose": op.purpose, "source": op.source,
               "intended_spec_sha256": _spec_sha(op.spec), "targets": op.targets, "scope": op.scope,
               "reason": op.reason, "ops_sha256": _sha(canonical_json(op.ops).encode()) if op.ops else None,
               "decisions": [], "attempts": [], "status": "running", "candidate": None}
        if op.warnings:  # the create plan's build warnings (font_substituted, ...)
            rec["warnings"] = op.warnings
        self.record["operations"].append(rec)
        self.rebuild = None
        self._enter("execute")
        if op.ops == []:  # a change with no geometric effect: the current part, reviewed as the new design
            cur = self.current
            cand = self._candidate(cur.step, cur.brep, op.spec, cur.tool, "unchanged", cur.runtime, rec["n"],
                                   source=cur.g)
            return self._settle(op, rec, cand, self._judge(cand, op.spec))
        self._sync_policy()
        if op.purpose == "edit":  # one confined edit: H3 on ocp
            return self._h3(op, rec)
        self._settle(op, rec, *self._whole(op, rec))

    def _whole(self, op: _Operation, rec: dict[str, Any]) -> tuple[_Candidate, dict[str, Any] | None]:
        """A create or rebuild operation: the reviewed race winner of the requested design (no job)."""
        cand = self._accepted()
        if cand is None:
            raise self._stopped(rec, _error("unsupported", f"operation {rec['n']} needs the whole design rebuilt and the "
                                            "race has no eligible winner of it", stage="execute"))
        rec["attempts"].append(cand.package["attempt"])
        op.reason = rec["reason"] = f"race winner {cand.g} ({cand.tool}){'; ' + op.reason if op.reason else ''}"[:300]
        return cand, self._judge(cand, self.spec)

    def _settle(self, op: _Operation, rec: dict[str, Any], cand: _Candidate, problem: dict[str, Any] | None) -> None:
        if problem is not None:
            raise self._stopped(rec, problem)
        self.current = cand
        rec["status"], rec["candidate"] = "accepted", cand.g
        cand.package["accepted"] = True
        if self.parent is not None and cand.sha == _sha(self.parent.step):  # the parent as it is: no new result
            self._mark("checkpoint", "accepted", f"{cand.g} (the parent's own geometry)")
            self._checkpoint()
            return
        self._useful(cand)
        self._mark("checkpoint", "accepted", f"{cand.g} {cand.tool or ''} {cand.executor}".strip())
        self._checkpoint()

    def _useful(self, cand: _Candidate) -> None:
        """A useful result (U): it replaces the best one unless fewer requirements pass on it."""
        facts = self.record["facts"]
        self.useful[_checked_sha(cand)] = cand
        if self.best is None or len(cand.passed()) >= len(self.best.passed()):
            self._best(cand, "requirements_passed")
        if not facts["useful"]:
            facts["useful"], facts["t_useful_s"] = True, self._since_t0()

    def _best(self, cand: _Candidate, chosen_by: str) -> None:
        from ..cad.step_protocol import protocol_of

        self.best = cand
        # AC32: the protocol its header states (never its name): a candidate is labelled with what it really is; AC23:
        # the spec and requirements its review saw, so a later attempt's recheck can name it (it travels in ``kept``)
        self.record["best"] = {"g": cand.g, "step_sha256": cand.sha, "checked_step_sha256": _checked_sha(cand),
                               "tool": cand.tool, "executor": cand.executor, "at_s": self._since_t0(), "chosen_by": chosen_by,
                               "protocol": protocol_of(cand.step), "spec_sha256": cand.package.get("spec_sha256"),
                               "requirements_sha256": ((cand.review or {}).get("requirements") or {}).get("requirements_sha256")}

    def keep(self, checked_step_sha256: str) -> bool:
        """AC25/AC24 finalizer: the LLM loop's best candidate (its findings ledger's, named by the STEP bytes its check
        saw) is the useful result a request that ends unpublished keeps — a candidate built before the stop, never a new
        one; the count rule of :meth:`_useful` stands only without it. False (the best stays) when the record has ended
        or no useful candidate of these bytes exists."""
        cand = self.useful.get(checked_step_sha256)
        if cand is None or self.outcome is not None:
            return False
        if cand is not self.best:
            self._best(cand, "best_checked")
        return True

    def _stopped(self, rec: dict[str, Any], problem: dict[str, Any]) -> _Stop:
        rec["status"] = "failed"
        return _Stop("failed", problem)

    def _admit(self, stage: str = "execute", jobs: int = 1) -> int:
        """An operation's attempt (a race: its members) starts only within the candidate and job budgets (``jobs``: the
        tool jobs it needs at least; the imported base alone needs none) and with the final reserve left; the tool jobs
        left."""
        used, lim = self.used, self.limits
        room = int(lim["tool_jobs"] - used["tool_jobs"])
        why = None
        if used["candidates"] + 1 > lim["candidates"]:
            why = f"the candidate budget ({lim['candidates']:g}) is used up"
        elif room < jobs:
            why = f"the tool job budget ({lim['tool_jobs']:g}) is used up"
        if why:
            raise _Stop("budget_exhausted", _error("budget_exhausted", why, stage=stage))
        self._in_time(stage)
        return room

    def _record_attempt(self, attempt: engine_runner.Attempt, **extra: Any) -> dict[str, Any]:
        """A worker attempt's record (README §5) with ``extra`` (its operation, race, ...); one tool job when its
        process ran."""
        self.used["tool_jobs"] += attempt.pid is not None
        rec = {**attempt.record(), "executor": "worker", **extra, "trace": (attempt.result or {}).get("trace") or []}
        self.record["attempts"].append(rec)
        return rec

    def _in_time(self, stage: str) -> None:
        """Nothing new is planned or started past the root deadline (``t0 + seconds``) less the final reserve."""
        if self._left() < self.limits["reserve_s"]:
            raise _Stop("budget_exhausted", _error(
                "budget_exhausted", f"fewer than the reserved {self.limits['reserve_s']:g} s remain before the root "
                f"deadline ({max(0.0, self._left()):.0f} s of {self.limits['seconds']:g} s from t0 left)", stage=stage))

    def _left(self) -> float:
        return self.deadline - time.monotonic()

    @property
    def work_deadline(self) -> float:
        """AC24: the one deadline every new phase of the request is admitted against (monotonic): the root deadline D =
        min(t0 + seconds, the caller's deadline) less the final reserve. Past it only the finalizer runs: the final
        verification of an already built candidate (:meth:`publish`) or :meth:`close` with the best useful one."""
        return self.deadline - float(self.limits["reserve_s"])

    # ------------------------------------------------------------------ interrupts

    def _poll(self) -> str | None:
        """The interrupt of the request's own jobs (heal, diagnose: on ``ocp`` whatever the policy says): ``cancelled``,
        else None (a policy change is kept pending for the next step; race members poll :meth:`_member_poll`)."""
        reason = self.interrupt()
        if not reason:
            return None
        if not reason.startswith("policy:"):
            self.stop = reason
            return "cancelled"
        if reason in self.seen:
            return None
        self.seen.add(reason)
        policy = _parse_policy(reason, self.policy)
        if policy is None:
            self._mark(self.record["stage"], "policy_ignored", reason[:200])
            return None
        self.pending = policy
        return None

    def _member_poll(self, tool: str) -> str | None:
        """A race member's interrupt (polled per member): ``cancelled`` on a stop; ``superseded`` once a policy change
        (pending or applied) no longer allows ``tool``; the kept members run on."""
        if self._poll() == "cancelled":
            return "cancelled"
        return "superseded" if tool not in (self.pending or self.policy).allowed_tools else None

    def _apply_policy(self) -> None:
        """Apply a pending policy change (recorded), then drop the latest race's candidates it disallows."""
        if self.pending is None:
            return
        old, self.policy, self.pending = self.policy, self.pending, None
        self.record["policy"] = self.policy.frozen()
        self.record["policy_changes"].append({"at": _now(), "from": old.frozen(), "to": self.policy.frozen(),
                                              "operation": len(self.record["operations"]) or None})
        self._mark(self.record["stage"], "policy_changed",
                   f"preferred {self.policy.preferred_tool}, allowed {','.join(self.policy.allowed_tools)}")
        self._drop_disallowed()

    def _drop_disallowed(self) -> None:
        """After a race, a policy change (applied wherever it is read: review, the engine stage, ...) drops that race's
        candidates of the tools it no longer allows (their attempts are discarded ``policy_changed``), so a disallowed
        tool's candidate is never accepted. A choice that stays allowed stands (a Turbo decision too); a dropped one is
        made again among the rest by the standard rule. When that drops the winner and leaves nothing eligible the race
        is ``superseded``: the next review or the engine stage races the design again under the new policy."""
        from ..cad import candidate_review as cr

        race, allowed = self.last, self.policy.allowed_tools
        if race and next((r for r in self.record["races"] if r["n"] == race.n), {}).get("window_reason") == "base_alone":
            return  # the imported base itself, no tool made it: a tool policy has nothing to drop (no re-race, no slot)
        gone = [g for g, (c, a) in race.pick.items() if c.executor != "heal" and a.tool not in allowed] \
            if race and race.choice else []  # a heal output is ocp's whatever the policy allows (D2)
        if not gone:
            return
        healed = [race.healed.pop(g) for g in gone if g in race.healed]  # H1 of a dropped candidate goes with it
        ids = {race.pick[g][1].id for g in gone} | {a.id for _, a in healed}
        for att in self.record["attempts"]:
            if att["id"] in ids:
                att["discarded"] = "policy_changed"
        for c, _ in [race.pick.pop(g) for g in gone] + healed:
            c.package["discarded"] = "policy_changed"
        race.attempts = [a for a in race.attempts if a.tool in allowed]
        race.cands = [c for c in race.cands if c.id not in gone]
        race.groups = cr.agreement(race.cands, lock=KERNEL_LOCK)
        entry = next(r for r in self.record["races"] if r["n"] == race.n)
        entry.update(candidates=list(race.pick), **race.groups.record())
        old = race.choice
        choice = cr.winner(race.cands, race.groups, race.preference) if old.target in gone else replace(
            old, eligible=tuple(i for i in old.eligible if i not in gone),
            single_source=old.winner is not None and len(race.groups.group_of(old.winner)) < 2)
        race.superseded = old.winner in gone and choice.winner is None
        if race.superseded:  # nothing is described until the design races again
            race.choice, race.described = choice, None
            race.result = self._failed(race.spec, "superseded", f"a policy change dropped the candidates of race "
                                       f"{race.n}; the design races again under it")
            entry.update({k: v for k, v in choice.record().items() if k != "tool"})
        else:
            self._choose(choice, entry)
        then = "it races again" if race.superseded else f"winner {choice.winner or 'none eligible'}"
        self._mark(self.record["stage"], "policy_dropped", f"race {race.n}: {', '.join(gone)} dropped; {then}")
        self._checkpoint()

    def _sync_policy(self) -> None:
        """Read the interrupt now and apply a pending policy change (before every tool choice and acceptance)."""
        if self._poll() == "cancelled":
            raise self._stopping(f"stopped ({self.stop}) before {self.record['stage']}", stage=self.record["stage"])
        self._apply_policy()

    def _stopping(self, message: str, **extra: Any) -> _Stop:
        """The stop an interrupt means: the caller's time used up is ``budget_exhausted``, anything else ``cancelled``."""
        status = "budget_exhausted" if self.stop == "budget_exhausted" else "cancelled"
        return _Stop(status, _error(status, message, **extra))

    def _enter(self, stage: str) -> None:
        if self._poll() == "cancelled":
            raise self._stopping(f"stopped ({self.stop}) before {stage}", stage=stage)
        self._apply_policy()
        self.record["stage"] = stage
        self._mark(stage, "started")

    def _mark(self, stage: str, status: str, detail: str | None = None, *, done: bool = False) -> None:
        self.record["timeline"].append({"stage": stage, "at": _now(), "status": status, "detail": detail})
        self.used["seconds"] = self._since_t0()
        self._fill_previews()
        if self.live_key is not None:
            LIVE.put(self.live_key, self.record, done=done)

    def _checkpoint(self) -> None:
        """The caller stores the running record (module docstring, Checkpoints); a store that fails never stops the
        loop."""
        if self.on_checkpoint is None:
            return
        self._fill_previews()
        try:
            self.on_checkpoint(copy.deepcopy(self.record))
        except Exception:  # noqa: BLE001 - the live record and the final store still have it
            log.warning("CAD modeling checkpoint was not stored", exc_info=True)

    def _window(self) -> tuple[float, str]:
        """D6: ``race_window_s``, shortened only by the root deadline less the final reserve (the reason is recorded)."""
        full, left = get_settings().race_window_s, self._left() - self.limits["reserve_s"]
        return (full, "race_window_s") if left >= full else (max(0.0, left), "root_deadline")

    def _failed(self, spec: ModelSpec, code: str, message: str) -> BuildResult:
        from ..cad import race_build

        return BuildResult(ok=False, build_key=race_build.race_build_key(spec, self.policy),
                           kernel_version=race_build.KERNEL_VERSION,
                           errors=[Issue(op_id=None, code=code, message=message[:500])])

    # ------------------------------------------------------------------ review

    def _candidate(self, step: bytes, brep: bytes | None, spec: ModelSpec, tool: str | None, executor: str,
                   runtime: dict[str, Any], op: int | None, attempt_id: str | None = None,
                   source: str | None = None, race: int | None = None,
                   labels: list[dict[str, Any]] | None = None) -> _Candidate:
        if executor != "parent" and race is None:  # a race's candidates are one round, counted when it starts
            self.used["candidates"] += 1
        g = f"G{len(self.record['candidates'])}"
        package = {"g": g, "operation": op, "attempt": attempt_id, "source": source, "tool": tool, "executor": executor,
                   "step_sha256": _sha(step), "brep_sha256": _sha(brep) if brep else None, "body_kind": _body_kind(spec),
                   "kernel": f"occt-{_occt(runtime)}", "spec_sha256": _spec_sha(spec), "units": "mm", "frame": "world",
                   "editability": "replayable_plan", "review": None, "accepted": False}
        if race is not None:
            package["race"] = race
        if self.previews and executor in MADE_BY:
            package["preview"] = self._preview(("brep", brep) if brep else ("step", step), labels, package["step_sha256"])
        self.record["candidates"].append(package)
        self._checkpoint()
        return _Candidate(g, step, brep, spec, tool, executor, runtime, package)

    def _preview(self, part: tuple[str, bytes], labels: list[dict[str, Any]] | None,
                 sha: str | None = None) -> dict[str, Any] | None:
        """Model stage (``engine_previews``): the bounded preview of the exact ``part`` under ``sha`` (default: its own),
        queued: a background thread meshes it, outside the loop's time."""
        from . import engine_previews

        if not self.previews:
            return None
        ref = engine_previews.request(part, sha or _sha(part[1]), labels)
        self.preview_refs.append(ref)
        return ref

    def _fill_previews(self) -> None:
        """Model stage: the previews meshed since into the record, before it is written."""
        if self.preview_refs:
            from . import engine_previews

            self.preview_refs = engine_previews.fill(self.preview_refs)

    def _judge(self, cand: _Candidate, intended: ModelSpec) -> dict[str, Any] | None:
        """Review the candidate's exact bytes (module docstring); None when it is accepted, else why not."""
        self._enter("review_exact_artifact")
        kind = _body_kind(intended)
        readback = self._readback(cand.step, kind)
        review: dict[str, Any] = {"step_sha256": cand.sha, "readback": readback,
                                  "intended": {"status": "not_run"}, "requirements": {"status": "not_run"}}
        cand.review = cand.package["review"] = review
        if readback["status"] != "passed":
            self._mark("review_exact_artifact", "rejected", cand.g)
            what = "one valid solid" if kind == "solid" else "a valid surface"
            return _error("exchange_infidelity", f"{cand.g} does not read as {what}: {readback['message']}",
                          stage="review_exact_artifact", tool=cand.tool, signature="exchange_infidelity@readback")
        review["intended"] = intended_eq = self._intended(cand, intended)
        review["requirements"] = self._requirements(cand.step)
        cur = self.current
        if cur is not None and cur is not cand:
            review["regressed"] = sorted(cur.passed() - cand.passed())
        if intended_eq["status"] not in OK:
            self._mark("review_exact_artifact", "rejected", cand.g)
            return _error("exchange_infidelity", f"{cand.g} from {cand.tool or 'the parent'} is not the intended geometry "
                          f"({', '.join(intended_eq.get('failed') or [intended_eq.get('reason') or intended_eq['status']])})",
                          stage="review_exact_artifact", tool=cand.tool,
                          signature=f"exchange_infidelity@{','.join(intended_eq.get('failed') or ['-'])}")
        self._mark("review_exact_artifact", "ok", cand.g)
        return None

    def _intended(self, cand: _Candidate, spec: ModelSpec) -> dict[str, Any]:
        """No design is built in-process for review. The requested design's reference is the race result the LLM loop
        checked (``planning``: a worker's BREP as the API re-exports it), compared by
        ``step_protocol.geometry_equivalence``; the parent and an intermediate H3 state have none (``not_applicable``:
        readback and the requirement check review them, the final state meets the race result)."""
        from ..cad import step_protocol

        ref = self.planning
        if _spec_sha(spec) != self.target_sha or ref is None or not ref.ok or not ref.artifacts.step:
            return {"status": "not_applicable", "reason": "no race result of this design (the parent or an H3 state)"}

        def compute() -> dict[str, Any]:
            with KERNEL_LOCK:
                eq = step_protocol.geometry_equivalence(ref.artifacts.step, cand.step)
            return {"of": "race_result", "reference_step_sha256": _sha(ref.artifacts.step),
                    **{k: eq.get(k) for k in ("status", "failed", "tolerance_mm", "volume_mm3", "bbox", "local")}}
        return self._cached(f"intended:{self.target_sha}", cand.step, compute)

    def _cached(self, kind: str, step: bytes, compute: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        key = (kind, _sha(step))
        if key not in self.cache:
            self.cache[key] = compute()
        return self.cache[key]

    def _readback(self, step: bytes, body_kind: str = "solid") -> dict[str, Any]:
        """The exact STEP read alone: the source audit of one valid solid, or (``surface``) valid faces outside every
        solid (``surface_body_check.readback_step``)."""
        def compute() -> dict[str, Any]:
            with timings.stage("readback"):
                return readback()

        def readback() -> dict[str, Any]:
            if body_kind == "surface":
                from ..cad.surface_body_check import readback_step

                with KERNEL_LOCK:
                    return readback_step(step)
            audit = revisions.audit_step_bytes(step)
            return {"status": "passed" if audit.code == "accepted" else "failed", "code": audit.code,
                    "message": audit.message, "solids": audit.solids, "protocol": audit.application_protocol,
                    "length_unit": audit.length_unit}
        return self._cached(f"readback:{body_kind}", step, compute)

    def _requirements(self, step: bytes, *, keep: bool = False) -> dict[str, Any]:
        """The caller's requirement check of exact STEP bytes, read by ``candidate_review.requirement_status`` against
        the frozen requirements: ``passed`` / ``failed``; ``unknown`` when the checker broke, geometric requirements
        were not evaluated or the report names other bytes or requirements; ``not_applicable`` without any. Per item:
        which requirement items passed, failed or stayed unknown. ``keep``: the stored STEP's report becomes
        :attr:`report`."""
        from ..cad import candidate_review as cr

        def compute() -> dict[str, Any]:
            try:
                report, broke = self.check(step), None
            except Exception as exc:  # a checker that breaks gives no verdict
                report, broke = None, f"{type(exc).__name__}: {exc}"[:300]
            out = cr.requirement_status(report or {}, _sha(step), geometric=cr.geometric(self.requirements),
                                        requirements_sha256=self.record["request"].get("requirements_sha256"))
            if broke is not None:
                out.update(status="unknown", note=broke)
            items = (report or {}).get("items") or []
            return {**out, "open": [i.get("requirement_id") or i.get("kind") for i in items
                                    if i.get("status") in ("failed", "not_evaluated")][:20], "_report": report}
        out = self._cached("requirements", step, compute)
        if keep:
            self.report = out["_report"]
        return {k: v for k, v in out.items() if k != "_report"}

    # ------------------------------------------------------------------ final verification

    def _final(self) -> BuildResult:
        """F: the accepted candidate realizes the requested design (reviewed), and its stored re-export reads back as
        it, passes the requirement check and every requested output."""
        cur = self.current
        self._enter("final_verify")
        acc = self.record["acceptance"]
        acc["final_step_sha256"] = cur.sha
        self.record["body_kind"] = cur.package["body_kind"]  # what the revision stores (ModelRevision.body_kind)
        review = cur.review or {}
        acc["checks"].update(readback=review.get("readback") or {"status": "not_run"},
                             equivalence=review.get("intended") or {"status": "not_run"})
        result = self._stage(cur)
        self._export(cur, result)
        facts = self.record["facts"]
        facts["fully_conformant"], facts["t_conformant_s"] = True, self._since_t0()
        facts["no_change_needed"] = self.parent is not None and cur.sha == _sha(self.parent.step)
        return result

    def _stage(self, final: _Candidate) -> BuildResult:
        """The saveable result. A race winner is its BuildResult (the API's re-export of its BREP) once that re-export is
        checked equivalent to the reviewed STEP (one identity link). Any other final state (an H3 output, an unchanged
        state, the parent itself) was judged the race result's geometry: it is its own exact shape (its BREP, else its
        STEP) measured and exported natively, with the race result's feature records, holes, per-op records and key,
        and the race result's face labels carried by unique signature. Either way ``kernel_version`` names the tools
        that made it."""
        from ..cad import race_build, step_protocol
        from ..cad.assembly_step import read_shape
        from ..cad.face_regions import sig_tolerance
        from ..cad.occ import io as occ_io

        acc = self.record["acceptance"]
        if final.result is not None:
            result = final.result
            with KERNEL_LOCK:
                eq = step_protocol.geometry_equivalence(final.step, result.artifacts.step)
            acc["checks"]["equivalence"] = {"of": "stored_reexport", "reviewed_step_sha256": final.sha,
                                            **{k: eq.get(k) for k in ("status", "failed", "tolerance_mm", "local")}}
            if eq["status"] != "passed":
                raise _Stop("failed", _error("exchange_infidelity", "the stored re-export is not the reviewed winner's "
                                             f"geometry ({', '.join(eq.get('failed') or [])})", stage="final_verify",
                                             failure_class="export_error"))
        else:
            ref = self.planning if (final.review or {}).get("intended", {}).get("status") == "passed" else None
            if ref is None:
                raise _Stop("failed", _error("requirements_unmet", f"{final.g} was not judged the race result's geometry",
                                             stage="final_verify"))
            with timings.stage("describe"), KERNEL_LOCK:
                shape = (occ_io.read_brep_bytes(final.brep) if final.brep else occ_io.import_step_solid(final.step)[0]
                         if final.package["body_kind"] == "solid" else read_shape(final.step))  # a surface: as read
                own = race_build.describe(shape, final.spec)
                ctol = sig_tolerance(shape)
            if not own.ok:
                raise _Stop("failed", _error("exchange_infidelity", "the final geometry does not export: "
                                             + "; ".join(e.message for e in own.errors)[:400], stage="final_verify",
                                             failure_class="export_error"))
            regions, acc["face_regions"] = _carry_regions(own.face_regions, ref.face_regions, ctol)
            result = ref.model_copy(update={"metrics": own.metrics, "artifacts": own.artifacts,
                                            "face_regions": regions, "body_kind": own.body_kind})
            result._shape = own.shape
        result.kernel_version = self._identity()  # the stored revision names the tools that made it
        acc["stored_step_sha256"] = _sha(result.artifacts.step)
        self._mark("final_verify", "staged", result.kernel_version)
        return result

    def _export(self, final: _Candidate, result: BuildResult) -> None:
        """Each requested output reads back as the final STEP; then the requirement check of the stored STEP (the
        bytes the revision keeps)."""
        from ..cad import step_protocol as SP

        stored, outs = result.artifacts.step, {}
        for out in self.req.requested_outputs:
            protocol = out.split(":", 1)[1]
            try:
                with KERNEL_LOCK:
                    data = stored if SP.protocol_of(stored) == protocol else SP.reexport(stored, protocol)
                    eq = SP.geometry_equivalence(final.step, data)
            except SP.StepProtocolError as exc:
                outs[out] = {"status": "failed", "message": exc.message}
                continue
            # AC32: complete (not truncated) and in the protocol by its header, never by its name
            file = SP.delivery_check(data, protocol, solids=int((eq.get("solids") or {}).get("b") or 0),
                                     body_kind=final.package.get("body_kind", "solid"))
            ok = eq["status"] == "passed" and file["status"] == "passed"
            outs[out] = {"status": "passed" if ok else "failed", "sha256": _sha(data), "protocol": file["protocol"],
                         "file": {k: file[k] for k in ("complete", "solids", "problems")},
                         "equivalence": {k: eq.get(k) for k in ("status", "failed", "tolerance_mm", "local")}}
        failed = [k for k, v in outs.items() if v["status"] != "passed"]
        checks = self.record["acceptance"]["checks"]
        checks["export"] = {"status": "failed" if failed else "passed", "outputs": outs}
        if failed:
            raise _Stop("failed", _error("exchange_infidelity", f"{', '.join(failed)} does not read back as the final "
                                         "STEP", stage="final_verify", failure_class="export_error"))
        checks["requirements"] = req = self._requirements(stored, keep=True)
        if self.report is not None and self.record.get("parameters"):  # adopted values next to what was measured
            from ..cad.parameter_ledger import with_measured

            self.record["parameters"] = with_measured(self.record["parameters"], self.report)
        if req["status"] not in OK:
            why = ", ".join(map(str, req.get("open") or ())) or req.get("note") or req.get("report_status")
            raise _Stop("failed", _error("requirements_unmet", f"requirements {req['status']}" + (f": {why}" if why else ""),
                                         stage="final_verify"))
        if req["status"] == "not_applicable" and checks["equivalence"]["status"] != "passed":
            raise _Stop("failed", _error("requirements_unmet", "neither requirements nor the race result check this "
                                         "geometry", stage="final_verify"))
        self._mark("final_verify", "ok")

    def _finish(self, status: str, *, result: BuildResult | None = None,
                error: dict[str, Any] | None = None) -> EngineOutcome:
        rec, acc = self.record, self.record["acceptance"]
        rec["status"], rec["error"] = status, error
        for o in rec["operations"]:  # an operation the stop cut short (cancel, budget) ends with the run's status
            if o["status"] == "running":
                o["status"] = status
        acc["open"] = [k for k, v in acc["checks"].items() if v["status"] not in OK]
        facts = rec["facts"]
        if status != "fully_conformant":
            facts["fully_conformant"] = False
        if facts["useful"]:  # what the loop returns is what the caller persists: delivered now
            facts["t_delivered_s"] = self._since_t0()
            facts["timely_delivery"] = facts["t_delivered_s"] <= self.limits["first_useful_s"]
        facts["timely_conformance"] = (facts["timely_delivery"] and facts["fully_conformant"]
                                       and facts["t_conformant_s"] <= self.limits["seconds"])
        rec["tools_used"] = self._lineage()
        if self.previews:  # no preview is left pending (bounded wait); the final (else the best useful) model's is kept
            from . import engine_previews

            self.preview_refs = engine_previews.settle(self.preview_refs)
            final = self.current if status == "fully_conformant" else self.best
            engine_previews.keep(final.package.get("preview") if final is not None else None)
        rec["stage"] = "complete"
        self._mark("complete", status, None if error is None else error["category"], done=True)
        if status == "fully_conformant":
            return EngineOutcome(status, self.current.step, result, rec, error, self.report)
        return EngineOutcome(status, self.best.step if self.best else None, None, rec, error, self.report)

    def _chain(self) -> list[dict[str, Any]]:
        """The candidates the final (or best) geometry was made through, oldest first (edits back to their source)."""
        by_g = {c["g"]: c for c in self.record["candidates"]}
        final = self.current if self.record["status"] in (None, "fully_conformant") else self.best
        chain, g = [], final.g if final is not None else None
        while g in by_g:
            chain.append(by_g[g])
            g = by_g[g].get("source")
        return chain[::-1]

    def _lineage(self) -> list[str]:
        """The tools that made the saved (or best) geometry, in order."""
        return list(dict.fromkeys(c["tool"] for c in self._chain() if c["executor"] in MADE_BY))

    def _identity(self) -> str:
        """The tools that made the saved geometry, in order (at most 80 characters, ``ModelRevision.kernel_version``);
        ``edit:`` when the chain starts from the parent revision."""
        chain = self._chain()
        parts = [_tool_id(c["tool"], self.record["attempts"], c.get("attempt"))
                 for c in chain if c["executor"] in MADE_BY]
        edit = "edit:" if chain and chain[0]["executor"] == "parent" else ""
        return ("cad:" + edit + ("+".join(dict.fromkeys(parts)) or "parent"))[:80]

    def _since_t0(self) -> float:
        return round((datetime.now(UTC) - self.t0).total_seconds(), 3)

    def timing_summary(self, sc: timings.Scope) -> dict[str, Any]:
        """The request's ``request-timings/1`` summary (``app/cad/timings.py``) with the worker, race and preview totals
        of this record, written as ``record["timings"]`` (record v3; readers ignore the key)."""
        from . import engine_previews

        self._fill_previews()
        rec = self.record
        out = sc.summary(attempts=rec["attempts"], races=rec["races"],
                         previews=list(engine_previews.preview_dicts(rec)))
        rec["timings"] = out
        return out

    def check_step(self, step: bytes, requirements: list[Any], *, mode: str, origin: str = "result") -> dict[str, Any]:
        """This request's requirement check (the round reviews, H1 and the caller's checks): a modify check judges the
        final solid against the parent's STEP (RC04-A02). ``origin`` (``timings.ORIGINS``): where the check came from;
        with a request timing scope open, the check's exact key, origin and time are reported to it (a record only)."""
        prior = self.parent.step if self.parent else None
        sc = timings.current()
        if sc is None:
            return revisions.check_step(step, requirements, mode=mode, prior=prior)
        started = time.monotonic()
        try:
            return revisions.check_step(step, requirements, mode=mode, prior=prior)
        finally:
            _report_check(sc, step, requirements, mode, prior, origin, time.monotonic() - started)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _checked_sha(cand: _Candidate) -> str:
    """The STEP bytes the caller's checks of a candidate saw: a race winner's BuildResult (the API re-export), else its
    own STEP."""
    return _sha(cand.result.artifacts.step) if cand.result is not None and cand.result.artifacts.step else cand.sha


def _report_check(sc: timings.Scope, step: bytes, requirements: list[Any], mode: str, prior: bytes | None,
                  origin: str, seconds: float) -> None:
    """One check's exact key (STEP sha256, requirements sha256, mode, parent STEP sha256, checker version) reported to
    the request timing scope; a record only: a failure here is logged and changes nothing."""
    try:
        from ..cad.conformance import VALIDATOR_VERSION
        from ..cad.requirements import requirements_sha256

        try:
            reqs = requirements_sha256(list(requirements))
        except ValueError:  # requirements that do not validate: the checker reports them; the key still counts
            reqs = "-"
        key = (_sha(step), reqs, str(mode), _sha(prior) if prior else "-", VALIDATOR_VERSION)
        sc.check(key, origin, seconds)
    except Exception:  # noqa: BLE001 - the timing record never changes a check
        log.warning("the check timing was not recorded", exc_info=True)


def _reviewer(requirements: Sequence[Any], mode: str, body_kind: str = "solid",
              check: Callable[..., dict[str, Any]] | None = None) -> Callable[[bytes, bytes | None], Any]:
    """``healing.Reviewer``: ``candidate_review.review`` of a heal output with these requirements, check mode, the
    design's body kind and requirement check (``RaceBuilder.check_step``; default ``revisions.check_step``), timed as
    the ``heal_review`` stage."""
    from ..cad import candidate_review as cr

    def review(step: bytes, brep: bytes | None) -> Any:
        with timings.stage("heal_review"):
            return cr.review(step, brep, list(requirements), mode, check=check or revisions.check_step,
                             lock=KERNEL_LOCK, body_kind=body_kind)
    return review


def _body_kind(spec: Any) -> str:
    """``solid`` | ``surface``: what the design asks for (``surface_body_check.spec_body_kind``)."""
    from ..cad.surface_body_check import spec_body_kind

    return spec_body_kind(spec)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _spec_sha(spec: Any) -> str:
    spec = spec if isinstance(spec, ModelSpec) else ModelSpec.model_validate(spec)
    return _sha(canonical_json(spec_dump(spec)).encode())


def _resumable(prior: dict[str, Any] | None, attempt: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a resumed attempt carries over from ``prior`` (module docstring, Checkpoints): None unless it is the record
    of an earlier attempt of the same root."""
    was, now = (prior or {}).get("attempt") or {}, attempt or {}
    if not (was.get("root") and was.get("root") == now.get("root") and int(was.get("n") or 0) < int(now.get("n") or 0)):
        return None
    used = (prior.get("ledger") or {}).get("used") or {}
    return {"from_attempt": was.get("n"), "status": prior.get("status"), "stage": prior.get("stage"),
            "used": {k: used.get(k) for k in ("candidates", "tool_jobs", "seconds")},
            "candidates": len(prior.get("candidates") or ()), "best": prior.get("best"), "kept": kept(prior), "at": _now()}


def kept(record: dict[str, Any] | None) -> list[dict[str, Any]]:
    """AC01 / AC39: every useful model a request's attempts kept, oldest first, each with the ``attempt`` that made it:
    the earlier attempts' (``resumed["kept"]``; a record before it: ``resumed["best"]`` of ``from_attempt``) and this
    attempt's ``best``. One per STEP: an attempt that made the same bytes again is the same candidate, named by the
    attempt that made it first, so a later attempt — failed or not — never relabels it or drops it."""
    rec = record or {}
    attempt = rec.get("attempt") if isinstance(rec.get("attempt"), dict) else None
    resumed = rec.get("resumed") if isinstance(rec.get("resumed"), dict) else {}
    earlier: list[dict[str, Any]] = []
    if isinstance(resumed.get("kept"), list):
        earlier = [b for b in resumed["kept"] if isinstance(b, dict)]
    elif isinstance(resumed.get("best"), dict):  # a record before ``kept``: the previous attempt's best only
        made = {"root": (attempt or {}).get("root"), "n": resumed["from_attempt"]} if resumed.get("from_attempt") is not None else None
        earlier = [{**resumed["best"], "attempt": made}]
    own = [{**rec["best"], "attempt": attempt}] if isinstance(rec.get("best"), dict) else []
    out: list[dict[str, Any]] = []
    for b in [*earlier, *own]:
        if b.get("step_sha256") and not any(o["step_sha256"] == b["step_sha256"] for o in out):
            out.append(b)
    return out


def _parse_policy(reason: str, current: ToolPolicy) -> ToolPolicy | None:
    """``policy:{"preferred_tool"?, "allowed_tools"?, ...}`` over ``current`` (other keys, e.g. a sequence number, are
    ignored); None when malformed, naming nothing or not a valid policy."""
    try:
        payload = json.loads(reason.partition(":")[2] or "{}")
    except ValueError:
        return None
    if not isinstance(payload, dict) or not ({"preferred_tool", "allowed_tools"} & payload.keys()):
        return None
    try:
        return ToolPolicy(preferred_tool=payload.get("preferred_tool") or current.preferred_tool,
                          allowed_tools=tuple(payload.get("allowed_tools") or current.allowed_tools),
                          source=current.source)
    except (TypeError, ValueError):
        return None


def _occt(runtime: dict[str, Any]) -> str:
    v = runtime.get("ocp_version") or "?"
    return ".".join(str(v).split(".")[:3])


def _tool_id(tool: str, attempts: list[dict[str, Any]], attempt_id: str | None) -> str:
    rt = next((a.get("runtime") or {} for a in attempts if a.get("id") == attempt_id), {})
    lib = (rt.get("distributions") or {}).get(tool) if tool != "ocp" else None
    ocp = f"ocp-{rt.get('ocp_version')}"
    return f"{tool}-{lib}/{ocp}" if lib else ocp


def _carry_regions(staged: dict[str, Any] | None, planning: dict[str, Any] | None,
                   ctol: float) -> tuple[dict[str, Any] | None, dict[str, int]]:
    """The staged face map with each face's labels taken from the one planning face of the same signature; faces
    with none (split, merged, ambiguous) keep no labels (stale) rather than the import's ``F-00``."""
    from ..cad.face_regions import match_sigs

    faces = (staged or {}).get("faces") or []
    ref = (planning or {}).get("faces") or []
    hits = match_sigs([f["sig"] for f in ref], [f["sig"] for f in faces], ctol) if ref else [None] * len(faces)
    empty = {"origin": None, "datum": None, "source": None}
    out = [{**({k: ref[i][k] for k in empty} if i is not None else empty), "sig": f["sig"]}
           for f, i in zip(faces, hits, strict=True)]
    carried = sum(i is not None for i in hits)
    regions = None if staged is None else {**staged, "faces": out}
    return regions, {"faces": len(out), "carried": carried, "unmatched": len(out) - carried}


__all__ = ["DEFAULT_BUDGET", "LIVE", "OUTPUTS", "EngineOutcome", "EngineRequest", "ParentModel", "RaceBuilder", "live",
           "step_toward"]
