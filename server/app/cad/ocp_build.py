"""Whole-spec build on the ``ocp`` worker, a race of one (native OCP kernel design §9.3; child api-off-build123d).

The callers that rebuild a whole ``ModelSpec`` (a revision's save, restore, template and import builds, the authoring
preflight, an assembly part without a revision, verification, a modify plan's probe builds) build it here. The spec is
lowered by :func:`app.cad.engine_plan.lower` (millimetres, as a stored spec is) and run on the native OCP worker through
:func:`app.cad.engine_runner.run`, holding one of the process-wide worker slots (the bound every race member and heal
job shares). The race's guards apply to its one member: an ``ok`` attempt is reviewed by
:mod:`app.cad.candidate_review` (readback: the worker's STEP reads back as its BREP, one valid solid, volume > 0, or
for a design that asks for a surface (``surface_body_check.spec_body_kind``) valid faces outside every solid; no
requirement check, the caller runs its own on the exact STEP); a model whose readback fails gets H1 shape repair, and a
failure at a fillet / chamfer / boolean op on the part gets H2 feature repair of that op with the same values, then the
later ops (:mod:`app.cad.healing`), as the race heals its members. So a revision the race saved through a repair
rebuilds here to that geometry. The outcome is described by :func:`app.cad.race_build.to_build_result`: the
BuildResult the race gives the LLM loop and the save path (ok, errors with op id and code, warnings, metrics, features,
holes, face regions, STEP / GLB / mesh artifacts, ``kernel_version``). The worker's geometry, its heal jobs and the
API's export are deterministic, so the same spec and base bytes give the same STEP bytes.

- A plan with no op for a worker is described in this process without a job: a STEP base alone is the prepared base
  (fused, ShapeFix-repaired, as the worker prepares one: its ``F-00`` record, detected holes, source colors); nothing
  at all (no base, no active body op) is ``empty_result``. Base bytes that are missing, do not match the spec's hash or
  are not a readable STEP are the F-00 error (``base_missing`` / ``base_hash_mismatch`` / ``base_import_failed``),
  also without a job.
- A planner refusal (``Plan.problems``: ``datum_missing``, ``hole_missed``, ``no_body``, ...) is the BuildResult's
  error at that op, never an exception; the ops before it are built on the worker for the last good state (metrics,
  mesh), as the race does (``RaceBuilder._last_good``). When one of those ops fails in the worker, that earlier failure
  is the result, as the replay order has it.
- A worker failure H2 does not repair is the failing op's error, worded with the kernel's codes, followed by what H2
  said, and the worker's prefix BREP is the last good state. A timeout or crash is an error with that code and no op.
- A worker that gave no verdict (no environment, no free slot, a stop) makes :func:`build` raise
  :class:`ToolUnavailable`: the caller answers that the CAD worker is unavailable, never that the spec fails, and keeps
  nothing. :func:`build_one` returns those attempts (a caller that records its jobs reads them).
- A result whose STEP does not read back as its BREP, even after H1, fails with ``invalid_result``
  (:func:`app.cad.candidate_review.unread_attempt`: ``exchange_infidelity``, class export_error, when only the STEP
  round trip differs), as a race member does.

``build_key`` is ``race_build.race_build_key(spec, POLICY)``: the spec, ``KERNEL_VERSION`` and the one-member tool
policy. ``shape`` is the TopoDS shape read from the BREP the result describes; ``trace`` holds the W3 ops' per-op
records (the jobs ask the worker for them: ``steps``), which the save gate's feature check reads. ``export=False``
leaves out the artifacts, face map and source colors. OCCT work in this process (lowering, readback, the BuildResult)
runs under the caller's ``lock``; the worker runs outside it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from . import candidate_review as cr
from . import engine_plan, engine_runner, healing, race_build
from .feature_checks import feature_ops
from .results import BuildArtifacts, BuildResult
from .surface_body_check import spec_body_kind

TOOL = "ocp"
#: The tool policy of a race of one (part of ``build_key``).
POLICY = {"preferred_tool": TOOL, "allowed_tools": [TOOL]}
#: Attempt categories that are no verdict on the spec: the worker could not run or was stopped.
NO_VERDICT = ("environment_unavailable", *engine_runner.INTERRUPTS)


class ToolUnavailable(RuntimeError):
    """The ``ocp`` worker gave no verdict on the spec (module doc); ``str()`` is the worker's reason."""


@dataclass(frozen=True)
class OcpBuild:
    """One build: its ``result`` and every worker job it ran in order (the spec's, its heal job, or for a planner
    refusal the build of the ops before the refused op)."""

    result: BuildResult
    attempts: tuple[engine_runner.Attempt, ...] = ()

    @property
    def unavailable(self) -> str | None:
        """Why a job gave no verdict on the spec (:data:`NO_VERDICT`), None when every job did."""
        return next(((a.error or {}).get("message") or a.status for a in self.attempts
                     if (a.error or {}).get("category") in NO_VERDICT), None)


def build(spec: Any, base_step: bytes | None = None, *, export: bool = True,
          interrupt: Callable[[], str | None] | None = None, timeout_s: float | None = None,
          lock: Any = cr.NOLOCK) -> BuildResult:
    """The BuildResult of ``spec`` (``base_step``: its imported base's bytes) built on the ``ocp`` worker (module doc).
    ``interrupt`` and ``timeout_s`` (None: ``engine_job_timeout_s``) as :func:`app.cad.engine_runner.run`; ``lock``:
    the caller's kernel lock. Raises :class:`ToolUnavailable` when a job gave no verdict."""
    made = build_one(spec, base_step, export=export, interrupt=interrupt, timeout_s=timeout_s, lock=lock)
    if made.unavailable:
        raise ToolUnavailable(made.unavailable)
    return made.result


def build_one(spec: Any, base_step: bytes | None = None, *, export: bool = True,
              interrupt: Callable[[], str | None] | None = None, timeout_s: float | None = None,
              lock: Any = cr.NOLOCK) -> OcpBuild:
    """:func:`build` with the jobs it ran (:class:`OcpBuild`); never raises for a job without a verdict."""
    with lock:
        plan = engine_plan.lower(spec, base_step=base_step)

    def done(choice: Any, attempts: list[engine_runner.Attempt], ran: list[engine_runner.Attempt],
             described: Any = plan, repair: str | None = None) -> OcpBuild:
        with lock:
            result = race_build.to_build_result(spec, described, choice, attempts, policy=POLICY,
                                                base_step=base_step, repair=repair)
        if not export:
            result.artifacts, result.face_regions, result.source_colors = BuildArtifacts(), None, None
        return OcpBuild(result, tuple(ran))

    # refused, or no op for a worker (a base alone, or nothing: the result says so), before the spec's build
    if plan.problems or not plan.ops or (spec.base is not None and base_step is None):
        head, att = _last_good(spec, plan, base_step, interrupt, timeout_s, lock)
        ran = [att] if att is not None else []
        if att is not None and att.status != "ok" and (att.error or {}).get("op"):  # an earlier op fails first
            return done(None, ran, ran, head)
        good = att if att is not None and att.status == "ok" else None
        return done(good, [good] if good else [], ran)
    att = _run(plan, base_step, interrupt, timeout_s, steps=feature_ops(spec))
    if att.status != "ok":
        heal = _h2(spec, plan, att, interrupt, timeout_s, lock)
        if heal is None:
            return done(None, [att], [att])
        if heal.accepted:
            return done(healing.described(heal.attempt, att), [att], [att, heal.attempt])
        said = (heal.attempt.error or {}).get("message") or heal.attempt.status
        return done(None, [att], [att, heal.attempt],
                    repair=f"The server's feature repair (H2) of {heal.op} with the same values failed: {said}")
    kind = spec_body_kind(spec)
    rev = cr.review(att.artifacts["step"], att.artifacts.get("brep"), [], "create", check=_unchecked, lock=lock,
                    body_kind=kind)
    if rev.readback["status"] == "passed":
        return done(att, [att], [att])
    model = healing.Model(att.artifacts["step"], att.artifacts.get("brep"),
                          ((att.result or {}).get("faces") or {}).get("labels"), rev)
    heal = healing.h1(model, review=_readback(lock, kind), interrupt=interrupt, timeout_s=timeout_s, body_kind=kind)
    if heal.accepted and heal.output is not model:
        return done(healing.described(heal.attempt, att), [att], [att, heal.attempt])
    what = "one valid solid" if kind == "solid" else "a valid surface"
    return done(None, [cr.unread_attempt(replace(att), rev.readback, what)], [att, heal.attempt])


def _run(plan: Any, base_step: bytes | None, interrupt: Callable[[], str | None] | None,
         timeout_s: float | None, steps: list[str] | None = None) -> engine_runner.Attempt:
    return engine_runner.run(TOOL, plan.ops, input=("step", base_step) if plan.base is not None else None,
                             prepare=plan.prepare, files=plan.files, timeout_s=timeout_s, interrupt=interrupt,
                             steps=steps)


def _h2(spec: Any, plan: Any, att: engine_runner.Attempt, interrupt: Callable[[], str | None] | None,
        timeout_s: float | None, lock: Any) -> healing.Heal | None:
    """H2 of the plan op the attempt failed at, on its prefix, when that op is one H2 repairs (as the race's ``_h2``,
    without a diagnosis: no findings order the strategies); None when there is nothing to repair."""
    ids = [o["id"] for o in plan.ops]
    op = (att.error or {}).get("op")
    if not att.prefix or op not in ids or healing.repair_kind(plan.ops[ids.index(op)]) is None:
        return None
    i = ids.index(op)
    ran = set(ids[i:])
    prefix = healing.Model(None, att.prefix, ((att.result or {}).get("prefix") or {}).get("faces"))
    kind = spec_body_kind(spec)
    return healing.h2(prefix, plan.ops[i], plan.ops[i + 1:], review=_readback(lock, kind), interrupt=interrupt,
                      timeout_s=timeout_s, steps=[o for o in feature_ops(spec) if o in ran], body_kind=kind)


def _last_good(spec: Any, plan: Any, base_step: bytes | None, interrupt: Callable[[], str | None] | None,
               timeout_s: float | None, lock: Any) -> tuple[Any, engine_runner.Attempt | None]:
    """The plan of the ops before the refused op and its worker build (none when nothing is refused, the refused op
    is the first, or the ops before it do not lower either)."""
    ids = [o.id for o in spec.ops]
    op = next((p.get("op") for p in plan.problems), None)
    if op not in ids[1:]:
        return None, None
    with lock:
        head = engine_plan.lower(spec.model_copy(update={"ops": spec.ops[:ids.index(op)]}), base_step=base_step)
    return head, (_run(head, base_step, interrupt, timeout_s) if head.ok else None)


def _readback(lock: Any, body_kind: str = "solid") -> healing.Reviewer:
    return lambda step, brep: cr.review(step, brep, [], "create", check=_unchecked, lock=lock, body_kind=body_kind)


def _unchecked(*_: Any, **__: Any) -> dict[str, Any]:
    raise AssertionError("an ocp build reviews readback only; its caller checks requirements on the STEP")


__all__ = ["NO_VERDICT", "OcpBuild", "POLICY", "TOOL", "ToolUnavailable", "build", "build_one"]
