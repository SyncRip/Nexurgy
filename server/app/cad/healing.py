"""Native OCP healing from the API (native OCP kernel design §7; child ``11-04-native-ocp-healing`` HL-R01..R07).

Every heal step is one ``mode: heal`` job on ``ocp`` (``engine_runner.run("ocp", ops, mode="heal", input=...,
labels=...)``, holding a worker slot) whatever ``allowed_tools`` says (D2, NO-A05): the API never heals in-process and healing
never changes a spec value. Request / result JSON: ``cad_engines/protocol.py`` and README §2a (heal ops
``shape_repair {id}`` and ``feature_repair {id, target, strategy, findings}``; the result's ``heal`` report is
:attr:`engine_runner.Attempt.heal`, also on a failed job).

- :func:`h1`: H1 shape repair of a model (a race winner): its exact BREP with its face labels. Every step ends with H1
  (:func:`h1_op`): a design that asks for a surface (``body_kind`` "surface", ``surface_body_check.spec_body_kind``)
  sends ``shape_repair {id, body_kind: "surface"}``, which keeps it a surface; a solid's H1 op is unchanged.
- :func:`h2`: H2 feature repair of the op that failed on every race member, on the ``ocp`` member's prefix, then the
  plan's later ops and H1, in the same job.
- :func:`h3_edit`: H3, one confined modify edit (``engine_plan.refinement``) on the previous state's exact bytes, then
  H1, in the same job.
- :func:`described`: a heal job's output as the attempt a BuildResult describes, with the per-op records of the attempt
  it healed.

The race (``engine_pipeline.RaceBuilder``) and the single-member ``ocp`` build (:mod:`app.cad.ocp_build`) heal alike.

Each step runs one job: a :class:`Heal`. H1 and H2 review the output with the caller's ``review``
(``candidate_review.review``: readback and the requirement check of the caller's requirements; H2 gets none, so only
the worker's own blend-radius / setback check guards the spec values); H3 leaves the review to the caller (the modify
loop's ``_judge``). The caller checks its tool job budget and root deadline before the step, passes ``interrupt``
(cancel / superseded), records :attr:`Heal.attempt` as one ``tool_jobs`` unit (when its process ran), keeps
:meth:`Heal.record` in ``op.result["engine"]["heals"]`` (records v3, worker-first child design "Records v3"; frozen
``validation/native-ocp/fixtures_heal.HEAL_RECORD``) and stops when the job was ``cancelled``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypedDict

from . import candidate_review as cr
from . import engine_runner

if TYPE_CHECKING:
    from .engine_plan import Refinement

TOOL = "ocp"  # every heal step, whatever allowed_tools says (D2)
H1_OP = {"id": "H1", "op": "shape_repair"}  # protocol heal op ids never clash with plan op ids (F-01, ...)
Reviewer = Callable[[bytes, bytes | None], cr.Review]  # the caller's review of an output's exact STEP and BREP


class HealRecord(TypedDict):
    """One ``heals[]`` entry: the frozen HEAL_RECORD fields, then the links to the round, op, candidate and report."""

    n: int  # 1-based, in record order
    step: str  # H1 | H2 | H3
    tool: str  # the job's tool (TOOL)
    input_sha256: str  # the exact bytes the job healed (Attempt.input_sha256): the input model's BREP or STEP hash
    output_sha256: str | None  # the output's STEP (a no-op H1: the input's own STEP, kept); None without an output
    strategy: str | None  # H2: the winning strategy (its trace entry's "strategy"); None for H1, H3, a plain-op success
    attempt: str  # the heal job's Attempt.id; its AttemptRecord (kind "heal", trace, error) is in attempts[]
    review: dict[str, Any] | None  # the output's review record (H1 / H2: candidate_review.Review.record(); H3: the
    # candidate's review); None without an output
    accepted: bool  # the output replaced its input from here on
    round: int  # the LLM round (as races[].round)
    op: str | None  # H2: the target op id; H3: the edited op id(s); H1: None
    candidate: str | None  # candidates[] g of the output (executor "heal"; a no-op H1: its input's); None without one
    report: dict[str, Any] | None  # the worker's heal report as returned (stages, attempts with findings_used,
    # precheck, accepted, rejected_reason); None when the job ended without a result (timeout, crash, no slot)


@dataclass(frozen=True)
class Model:
    """An exact model a heal job starts from or yields: its STEP and / or BREP bytes, its face LABELs (protocol form,
    MapShapes order: a worker result's ``faces.labels`` or ``prefix.faces``; None: unknown, the worker labels the faces
    F-00 + source), its review (None: not reviewed) and its ``body_kind`` (a surface revision an edit starts from is
    sent as one: protocol ``input.body_kind``)."""

    step: bytes | None = field(repr=False)
    brep: bytes | None = field(repr=False)
    labels: list[dict[str, Any]] | None = field(default=None, repr=False)
    review: cr.Review | None = None
    body_kind: str = "solid"

    @property
    def part(self) -> tuple[str, bytes]:
        """The exact bytes a heal job gets: the BREP (same OCCT, no exchange), else the STEP."""
        return ("brep", self.brep) if self.brep is not None else ("step", self.step)


@dataclass(frozen=True)
class Heal:
    """One heal job. ``output``: the model it yields, reviewed (a no-op H1: its input, unchanged and not reviewed again;
    None when the job wrote no part: a rejection, H2 without a success, a timeout or a stop). ``accepted``: the output
    replaces the input from here on (the caller keeps the input otherwise; an unreviewed output: the caller's review
    decides and records its verdict). On a failure ``attempt.error`` says why:
    H1 ``heal_rejected`` (``attempt.heal["rejected_reason"]``), H2 the target op's own failure (``fillet_failed``,
    ``empty_result``, ...; the precheck and every strategy tried in ``attempt.heal``), which goes to the LLM."""

    step: str  # H1 | H2 | H3
    attempt: engine_runner.Attempt
    output: Model | None
    accepted: bool
    op: str | None = None  # H2: the target op id; H3: the edited op id(s)

    def record(self, n: int, *, round: int, candidate: str | None = None) -> HealRecord:
        """The ``heals[]`` entry (``candidate``: the output's g, see :class:`HealRecord`); hashes, strategy and report
        are read from the job, so the record names exactly what the worker did."""
        trace = (self.attempt.result or {}).get("trace") or []
        out = self.output
        return {"n": n, "step": self.step, "tool": self.attempt.tool, "input_sha256": self.attempt.input_sha256,
                "output_sha256": hashlib.sha256(out.step).hexdigest() if out and out.step is not None else None,
                "strategy": next((t["strategy"] for t in trace if t.get("strategy")), None),
                "attempt": self.attempt.id, "review": out.review.record() if out and out.review else None,
                "accepted": self.accepted, "round": round, "op": self.op, "candidate": candidate,
                "report": self.attempt.heal}


def h1_op(body_kind: str = "solid") -> dict[str, Any]:
    """The H1 heal op of a design of ``body_kind``: :data:`H1_OP` for a solid; a surface's keeps it a surface (fix and
    tolerance only, protocol ``shape_repair.body_kind``)."""
    return H1_OP if body_kind == "solid" else {**H1_OP, "body_kind": body_kind}


def repair_kind(op: dict[str, Any]) -> str | None:
    """What H2 and a diagnose ``focus`` make of a lowered plan op (protocol ``feature_repair`` targets): ``fillet`` for a
    fillet / chamfer, ``boolean`` for a boolean op on body "part"; None for any other op (no H2)."""
    from cad_engines.protocol import _boolean

    if op.get("body", "part") != "part":
        return None
    return "fillet" if op.get("op") in ("fillet", "chamfer") else "boolean" if _boolean(op) else None


def h1(model: Model, *, review: Reviewer, interrupt: Callable[[], str | None] | None = None,
       timeout_s: float | None = None, body_kind: str = "solid") -> Heal:
    """H1 shape repair of ``model`` (a race winner: both its bytes and labels, and its review): ops
    ``[h1_op(body_kind)]``. A valid model the worker leaves unchanged (no stage changed it) is kept with its own bytes.
    Otherwise the output replaces the model when it reads back and, if the model was eligible, is eligible too; a guard
    rejection (``heal_rejected``) keeps the model. ``timeout_s`` None: ``engine_job_timeout_s``."""
    return _heal("H1", model, [h1_op(body_kind)], None, review, interrupt, timeout_s)


def h2(prefix: Model, target: dict[str, Any], rest: list[dict[str, Any]], *, review: Reviewer,
       findings: list[dict[str, Any]] | None = None, interrupt: Callable[[], str | None] | None = None,
       timeout_s: float | None = None, steps: list[str] | None = None, body_kind: str = "solid") -> Heal:
    """H2 feature repair of the plan op ``target`` (the lowered protocol op that failed on every race member: a fillet
    / chamfer or a boolean op on body "part") on the failing op's ``prefix`` (the ``ocp`` member's ``Attempt.prefix``
    BREP with its ``result["prefix"]["faces"]``): ops ``[feature_repair(target, findings), *rest, H1]`` (``rest``:
    the plan's ops after ``target``). ``findings``: the bounded diagnosis report's FINDINGs the worker may use to order
    its strategies (``findings_used``). The output (a candidate of the round) is accepted when it reads back.
    ``steps``: ids among ``target`` and ``rest`` whose per-op records the job writes (``engine_runner.run``)."""
    repair = {"id": "H2", "op": "feature_repair", "target": target, "strategy": None, "findings": findings}
    return _heal("H2", prefix, [repair, *rest, h1_op(body_kind)], target["id"], review, interrupt, timeout_s, steps)


def h3_edit(model: Model, edit: Refinement, *, review: Reviewer | None = None,
            interrupt: Callable[[], str | None] | None = None, timeout_s: float | None = None,
            body_kind: str = "solid") -> Heal:
    """H3: one confined modify edit (``edit``: an ``engine_plan.refinement`` with ops, from the state ``model`` holds)
    on the exact ``model`` (the parent revision's STEP, or the previous state's BREP), whatever ``allowed_tools`` says:
    ops ``[*edit.ops, H1]`` (``body_kind``: the edited design's). Without ``review`` the output is not reviewed here
    (the caller reviews the state it reaches, one reviewed edit at a time); with one it is accepted when it reads back.
    An edit without a confined plan is not healed: the whole target design races (design §7)."""
    op = ",".join(dict.fromkeys(t["op_id"] for t in edit.targets)) or None
    return _heal("H3", model, [*edit.ops, h1_op(body_kind)], op, review, interrupt, timeout_s)


def described(heal: engine_runner.Attempt, base: engine_runner.Attempt) -> engine_runner.Attempt:
    """A heal job as the attempt a BuildResult describes (``race_build.to_build_result``): its part, faces and trace,
    after the per-op trace, per-op records and worker warnings of ``base`` (the model H1 healed, or the attempt whose
    prefix H2 started from), so every op the part went through has its record."""
    res, prior = heal.result or {}, base.result or {}
    done = {t.get("op") for t in res.get("trace") or []}
    trace = [t for t in prior.get("trace") or [] if t.get("op") not in done] + list(res.get("trace") or [])
    return replace(heal, result={**res, "trace": trace,
                                 "warnings": [*(prior.get("warnings") or []), *(res.get("warnings") or [])]},
                   steps={**{k: v for k, v in base.steps.items() if k not in heal.steps}, **heal.steps})


def _heal(step: str, model: Model, ops: list[dict[str, Any]], op: str | None, review: Reviewer | None,
          interrupt: Callable[[], str | None] | None, timeout_s: float | None, steps: list[str] | None = None) -> Heal:
    a = engine_runner.run(TOOL, ops, mode="heal", input=model.part, labels=model.labels,
                          interrupt=interrupt, timeout_s=timeout_s, steps=steps, input_kind=model.body_kind)
    if a.status != "ok":
        return Heal(step, a, None, False, op)
    if step == "H1" and not any(s["changed"] for s in a.heal["stages"]):
        return Heal(step, a, model, True, op)  # nothing to repair: the model keeps its own bytes
    art = a.artifacts
    out = Model(art["step"], art["brep"], (a.result.get("faces") or {}).get("labels"),
                review(art["step"], art["brep"]) if review else None)
    if out.review is None:
        return Heal(step, a, out, False, op)  # the caller's review decides
    kept = cr.eligible(out.review) or not (step == "H1" and cr.eligible(model.review))  # H1 never costs eligibility
    return Heal(step, a, out, out.review.readback["status"] == "passed" and kept, op)


__all__ = ["H1_OP", "TOOL", "Heal", "HealRecord", "Model", "Reviewer", "described", "h1", "h1_op", "h2", "h3_edit",
           "repair_kind"]
