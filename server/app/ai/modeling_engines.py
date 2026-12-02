"""Typed modeling seam: the built-in modeling agent and the deterministic requirement compiler.

An engine proposes structured operations and returns their requirements, call ledger and check outcome. The shared
service owns deterministic STEP building, the independent check of the exact exported bytes and immutable revision
saving; engines receive those as callbacks and only name the check in the ledger. No engine may publish a revision or
replace those callbacks with its own acceptance claim.

The requirement compiler is selected (:func:`compiler_builds`, decided once) only for a server-resolved design
definition of a new part (no current model, no drawing) whose requirements it can express: they already fix the
geometry, so they are compiled to ops (:mod:`app.cad.req_compile`) without a model call, built, and checked against
exactly those requirements (``model.compile_check``, every policy).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .. import checks_ledger
from .. import policy as exec_policy
from ..cad.ops import ModelSpec
from ..cad.req_compile import CompileUnsupported, build_problems, compile_requirements
from ..cad.requirements import DefinitionSourceContext, DesignDefinitionContext, RequirementList, parse_requirements
from .drawing_model_plan import GeometryEvidenceFn
from .modeling_options import ModelingOptions
from .build_prefix_evidence import BuildPrefixEvidenceFn
from .modeling_agent import (
    AgentOutcome,
    BuildFeedback,
    CheckFn,
    CurrentModel,
    DrawingInput,
    _diff,
    _run_build,
    _run_check,
    check_step_detail,
    checker_error,
    report_problems,
    run_modeling_agent,
)
from .providers.base import ModelProvider, clip
from .trace import Tracer

BuildFn = Callable[[ModelSpec], BuildFeedback | Mapping[str, Any]]

#: The compiler's own STEP check: generation failure detection of a deterministic transform, never closed by a policy.
COMPILE_CHECK = "model.compile_check"
DESIGN_GEOMETRY_INCONSISTENT = "design_geometry_inconsistent"
MAX_PROBLEMS = 20


@dataclass(frozen=True)
class ModelingInput:
    """Server-resolved request data, never an engine or credential selector."""

    text: str
    current: CurrentModel | None = None
    answers: list[dict[str, str]] | None = None
    part_name: str | None = None
    material: str | None = None
    context: str | None = None
    data: str | None = None
    constraints: list[str] | None = None
    drawing: DrawingInput | None = None
    policy: Literal["standard", "turbo"] = "standard"
    decide: list[str] | None = None
    source_contexts: tuple[DefinitionSourceContext, ...] = ()
    design_context: DesignDefinitionContext | None = None
    # None keeps the agent's default; an explicit zero disables validation repair.
    max_repairs: int | None = None
    # Untrusted source-bound recovery candidate. The built-in agent recomputes every acceptance check.
    initial_draft: dict[str, Any] | None = None
    draft_provenance: dict[str, str] | None = None
    checked_draft_repair_limit: int | None = None
    geometry_evidence: GeometryEvidenceFn | None = None
    build_prefix_evidence: BuildPrefixEvidenceFn | None = None
    # Service-owned fresh-PDF policy, never an engine/public request selector.
    actual_conformance_reservation: bool = False
    # RC-03: a change's contract, frozen before each race (modeling_agent.run_modeling_agent ``before_build``).
    before_build: Callable[[ModelSpec, list[Any], dict[str, Any] | None], dict[str, Any] | None] | None = None
    # P1 / C1 per-call options of the build phase (ai/modeling_options.py); every option off is today's behaviour.
    options: ModelingOptions = ModelingOptions()


class ModelingEngine(Protocol):
    name: str

    def generate(self, provider: ModelProvider, request: ModelingInput, *,
                 build: BuildFn, check: CheckFn | None) -> AgentOutcome: ...


class BuiltinModelingEngine:
    """The modeling agent; its STEP check is the policy-governed ``model.conformance``."""

    name = "builtin"

    def generate(self, provider: ModelProvider, request: ModelingInput, *,
                 build: BuildFn, check: CheckFn | None) -> AgentOutcome:
        if request.policy != "turbo" and check is None:
            raise ValueError("standard modeling requires the shared independent check")
        gated: CheckFn | None = None if check is None else (
            lambda spec, reqs, mode: exec_policy.run_check("model.conformance", request.policy, lambda: check(spec, reqs, mode)))
        return run_modeling_agent(
            provider, request.text, request.current, build, check=gated,
            answers=request.answers, part_name=request.part_name, material=request.material,
            context=request.context, data=request.data, constraints=request.constraints,
            drawing=request.drawing, policy=request.policy, decide=request.decide, source_contexts=request.source_contexts,
            design_context=request.design_context,
            initial_draft=request.initial_draft, draft_provenance=request.draft_provenance,
            checked_draft_repair_limit=request.checked_draft_repair_limit,
            geometry_evidence=request.geometry_evidence,
            build_prefix_evidence=request.build_prefix_evidence,
            actual_conformance_reservation=request.actual_conformance_reservation,
            before_build=request.before_build,
            options=request.options,
            **({"max_repairs": request.max_repairs} if request.max_repairs is not None else {}),
        )


@dataclass
class CompiledPart:
    """One compile → build → independent check of a frozen requirement list (no model)."""

    spec: ModelSpec | None = None
    unsupported: CompileUnsupported | None = None
    build: BuildFeedback | None = None
    report: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.spec is not None and self.unsupported is None and not self.problems


def compile_part(requirements: Sequence[Any], build: BuildFn, check: CheckFn) -> CompiledPart:
    """Compile, build and check ``requirements``; ``problems`` say which requirement the geometry contradicts."""
    out = CompiledPart()
    try:
        out.spec = compile_requirements(requirements)
    except CompileUnsupported as exc:
        out.unsupported = exc
        return out
    except ValueError as exc:
        out.problems = [clip(f"the requirements do not form valid operations: {exc}", 600)]
        return out
    out.build = _run_build(build, out.spec)
    if not out.build.ok:
        out.problems = build_problems(out.spec, out.build.errors)[:MAX_PROBLEMS] or ["the compiled operations did not build"]
        return out
    checks_ledger.record(COMPILE_CHECK)
    out.report = _run_check(check, out.spec, parse_requirements(requirements), "create")
    error = checker_error(out.report)
    if out.report.get("status") == "failed":
        out.problems = report_problems(out.report)[:MAX_PROBLEMS] or ["the independent check failed without details"]
    elif error is not None:
        out.problems = [f"the independent check could not evaluate the compiled solid: {clip(error, 300)}"]
    return out


class RequirementCompilerEngine:
    """A server-resolved design definition of a new part that the compiler settles (:func:`compiler_builds`; see the
    module doc). Build or check failure is ``design_geometry_inconsistent`` with the problems, never a model fallback."""

    name = "requirements_compiler"

    def generate(self, provider: ModelProvider, request: ModelingInput, *,
                 build: BuildFn, check: CheckFn | None) -> AgentOutcome:
        ctx = request.design_context
        if (ctx is None or request.current is not None or request.drawing is not None
                or request.initial_draft is not None or request.draft_provenance is not None
                or request.checked_draft_repair_limit is not None):
            raise ValueError("the requirement compiler builds only a server-resolved design definition of a new part")
        if check is None:
            raise ValueError("the requirement compiler requires the shared independent check")
        tracer = Tracer()
        reqs = parse_requirements(ctx.requirements)
        with tracer.step("compile") as st:
            part = compile_part(reqs, build, check)
            st.ok = part.ok
            st.detail = {"definition": ctx.definition_key, "requirements": len(reqs), "requirements_sha256": ctx.requirements_sha256,
                         "ops": len(part.spec.ops) if part.spec else None, "check": COMPILE_CHECK}
            if part.build is not None:
                st.detail["build"] = {"ok": part.build.ok, "errors": [e.model_dump() for e in part.build.errors[:10]],
                                      "warnings": len(part.build.warnings)}
            if part.report is not None:
                st.detail["report_summary"] = check_step_detail(part.report)
            if part.problems:
                st.detail.update(problems=[clip(p, 300) for p in part.problems[:10]], report=part.report,
                                 spec=part.spec.model_dump(mode="json") if part.spec else None)
        if part.unsupported is not None:  # never chosen for it: engine_for applies compiler_builds
            raise ValueError(f"the requirement compiler cannot express {part.unsupported.requirement_id}: {part.unsupported.reason}")
        common: dict[str, Any] = dict(mode="create", spec=part.spec, build=part.build, check=part.report, engine=self.name,
                                      requirements=RequirementList.dump_python(reqs, mode="json"),
                                      requirements_sha256=ctx.requirements_sha256, steps=list(tracer.steps), calls=[],
                                      simulated=False)
        if part.problems:
            message = (f"design definition {ctx.definition_key} is geometrically inconsistent: "
                       + "; ".join(clip(p, 200) for p in part.problems[:3]))
            return AgentOutcome(status="failed", errors=part.problems, error={
                "code": DESIGN_GEOMETRY_INCONSISTENT, "message": message, "retryable": False,
                "details": {"definition": ctx.definition_key, "problems": part.problems}}, **common)
        assert part.spec is not None
        return AgentOutcome(status="built", diff=_diff(None, part.spec),
                            changes=[f"compiled {len(part.spec.ops)} operations from the frozen requirements of "
                                     f"{ctx.definition_key} (no model call)"], **common)


_BUILTIN = BuiltinModelingEngine()
_COMPILER = RequirementCompilerEngine()
_ENGINES: dict[str, ModelingEngine] = {_BUILTIN.name: _BUILTIN, _COMPILER.name: _COMPILER}


def get_engine(name: str = "builtin") -> ModelingEngine:
    """An enabled in-process engine by name; no external backend is enabled, discovered or loaded dynamically."""
    engine = _ENGINES.get(name)
    if engine is None:
        raise ValueError(f"CAD engine {name!r} is not enabled")
    return engine


def engine_for(request: ModelingInput) -> ModelingEngine:
    """The compiler when it settles the request (:func:`compiler_builds`), the built-in agent otherwise."""
    if (request.initial_draft is not None or request.draft_provenance is not None
            or request.checked_draft_repair_limit is not None):
        return _BUILTIN  # source-bound recovery is validated by the shared agent, never compiled around its gates
    return _COMPILER if compiler_builds(request.design_context, current=request.current, drawing=request.drawing) else _BUILTIN


def compiler_builds(context: DesignDefinitionContext | None, *, current: CurrentModel | None = None,
                    drawing: DrawingInput | None = None) -> bool:
    """The one engine decision: the compiler, not a model, settles a server-resolved design definition of a new part (no
    current model, no drawing) whose requirements it can express (built, or refused as inconsistent); a requirement no
    op expresses (:class:`CompileUnsupported`) goes to the built-in agent. A compiled part has no model input to budget."""
    if context is None or current is not None or drawing is not None:
        return False
    try:
        compile_requirements(context.requirements)
    except CompileUnsupported:
        return False
    except ValueError:
        pass
    return True
