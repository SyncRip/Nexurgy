"""Explicitly delegated engineering design, separate from source extraction and CAD generation."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .providers.base import Message, ModelProvider, ProviderError
from .spec_agent import SpecReply
from .trace import Tracer

PROMPT_VERSION = "engineering-design-2026-11-28.1"
SCHEMA_NAME = "partroute_engineering_design"
# A complete assembly is substantially longer than one part's reply. Tracer still caps every attempt
# to the workflow's remaining runtime/call budget and applies the existing cancellation/lease checks.
CALL_TIMEOUT_S = 600


class Calculation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    formula: str = Field(min_length=1, max_length=2000)
    substitution: str = Field(min_length=1, max_length=2000)
    result: str = Field(min_length=1, max_length=1000)
    limitations: str = Field(min_length=1, max_length=2000)


class DesignReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authorization_quote: str = Field(min_length=1, max_length=1000)
    spec: SpecReply
    rationale: str = Field(min_length=1, max_length=8000)
    calculations: list[Calculation] = Field(min_length=1, max_length=30)
    motion: str = Field(min_length=1, max_length=4000)
    unverified: list[str] = Field(min_length=1, max_length=30)


SYSTEM = """You are the engineering design stage of Nexurgy. The human explicitly delegated the choice of missing
design parameters. Design a constructible assembly from the exact human requirements and the extracted facts.
This is design synthesis, not evidence extraction. All your choices remain AI design assumptions, never human facts
or accepted safety validation. Do not claim that strength, motion, stability or manufacturing have been tested.
Return a complete typed spec with a real bill of parts, one definition per unique part, one instance per physical use,
and numerical placements for EVERY instance. This is not a prose-only concept or an image. All parts must be feasible
for the supplied solid-modeling capabilities. Use the fewest distinct parts consistent with the requested product.
Emit compact JSON: omit optional null values, empty arrays and default-valued fields. Do not repeat the same geometry
in notes, facts, assumptions and rationale; describe each detail completely once in that part's facts or local-frame
notes. A design fact's concrete derivation is sufficient for the server to create its assumption record; explicit
assumptions should add distinct engineering decisions, not duplicate every fact. Reuse definitions for identical
components, but retain every physical instance and every feature needed for function, assembly and maintenance.
Keep calculations concise with the actual formula, substitutions, result and limitations; avoid repeated explanations.
The authorization_quote must be an exact contiguous quote from human_requirements explicitly delegating design.
Include fasteners, bearings, retainers and mating holes only when the requested function needs them. A static exterior
model does not imply a working mechanism, hidden internals, a display stand or manufacturing fixtures; do not add them
unless requested or necessary to the stated function. Preserve explicit exclusions.
Do not replace an assembly with a bounding box. No hardcoded product template is provided.
Keep the original root key and all original definitions/instances/relations, all their factual values and quantities.
Only add new facts: do not repeat, modify or reuse ids of extracted facts. New facts have status=assumed, evidence=[],
derivation explaining the engineering choice. Provide assumptions with concrete values and specific bases.
Never invent source locators, source quotes or human confirmations. The server preserves the original facts/evidence.
Omit skeleton and unbound: these are source-extraction records preserved by the server, never design output.
Leave sources/evidence empty on new design assumptions, interfaces and notes. Do not guess template identifiers;
prefer the supplied supported_templates for components they can represent exactly at the declared representation.
Use only their actual ids/parameter names and their template_frames. Supply explicit geometry/interface parameters;
never select a template whose fixed geometry cannot provide required holes, local origin, or functionality. A template
reference replaces repeated descriptions of its generated shape; still record the chosen dimensions and design basis.
Use ordinary detailed part geometry when no listed template fits. Never invent a template.
Use only cad_capabilities.operations. Extrude makes a planar outline into a prism; revolve/sweep/loft make solid bodies;
body modes add/subtract/intersect combine them. cut removes a planar profile prism against its workplane normal,
with a flat floor for a finite depth. A smooth loft passes its closed sections; it does not impose an arbitrary exact
analytic surface or a chosen interpolation law between them. Supply explicit nondegenerate closed sections in ordered
nonintersecting workplanes, their origins/normals/in-plane axes, and the actual curve data. Avoid collapsed point ends.
Do not require heightfields, formula-defined/PCHIP surfaces, UV projection/trimming, surface offsets, patches, sewing or
thickening: these have no supported operation. Choose supported section-based solid geometry while preserving the
requested curved silhouette; do not replace it with boxes or faceted wedges. Exact envelopes must follow that geometry,
not force an unrelated bounding box. Keep all stated conformance/evidence checks; disclose unsupported hard constraints.
Give each part complete executable local geometry. Shared boundaries need identical numeric section/curve data and
explicit clearances in the same frame, not just a symbolic surface name. Reference shared facts by exact fact ID.
For planar glazing/panels, specify a workplane, closed profile and thickness, and matching planar pocket/cut with its
normal and depth. Curved inserts require their own explicit closed solid-loft sections and matching solid cuts;
do not ask the modeler to project a polygon onto an undefined master surface or silently approximate an exact formula.
Use keys D-00,D-01...; I-01...; M-01...; F-100...; A-100...; N-100...; Q-100.... Avoid existing ids.
Specify each part in its LOCAL frame: exact origin, axis, min/max extents, full shape, lengths, diameters, through/blind
holes, hole axes/positions/depths, mating fits/clearance, material and representation. Every manufactured part needs
complete geometry in its facts/notes, not just a name or envelope. Model each part once. Each instance placement is
translate [x,y,z] mm and Euler rotate [rx,ry,rz] degrees (X then Y then Z), in its parent frame, right-handed Z up.
Choose simple consistent datums so generated local solids and placements align. Prefer flat hierarchy when practical.
Establish one common assembly coordinate frame and shared interface dimensions before specifying individual parts.
For mating curved surfaces, give matching section stations/profiles, seating offsets and clearances in that frame;
independent envelopes do not define a fit. Symmetric paired parts must share dimensions and mirrored interfaces,
with explicit local frames and placements that preserve handedness. Explain any intentional asymmetry.
Preserve all human load, travel, usable-area and full-motion-envelope constraints. Assemble at requested motion position.
Check dimensional chains numerically: all travel endpoints fit the envelope, matching bores and shafts align, fasteners
have clearance, no intentional overlaps except nominal thread representation. Moving mechanisms need travel stops and retention.
Simplified standard parts may omit helical thread geometry but must retain functional diameters, bores and interfaces;
label simplifications and put nominal standard/size in BOM. Never claim a threadless shape validates self-locking.
Do concise calculations relevant to the requested function, with formulas, substituted numbers, units, assumptions and
limitations. Cover load capacity, drive/holding behavior, motion or stability only when requested or functionally needed;
static exterior models need dimensional/interface checks, not an invented load case or mechanism. If holding
depends on assumed friction, provide a positive locking mechanism as appropriate and disclose testing needs.
All geometry choices must be settled here; downstream standard modeling may not guess missing critical dimensions.
Unresolved safety verification belongs in unverified, not as a claim of acceptance. An inconsistent human constraint
must remain a question rather than being silently relaxed. previous_attempt_problems, when present, lists what the
previous attempt of this request failed in server validation: do not repeat those problems.
Output only JSON matching the schema."""


@dataclass
class DesignOutcome:
    content: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    calls: list[Any] = field(default_factory=list)
    error: dict[str, Any] | None = None
    # The provider error that ended the design, as raised (routing R2: ``routing_takeover.Failure.of_error``); None for a
    # content failure or a budget refusal. ``error`` keeps the public dict.
    raised: ProviderError | None = field(default=None, repr=False, compare=False)


def modeling_capabilities() -> tuple[dict[str, Any], str]:
    """Registered solid ops and the same flag-aware surface grammar used by the existing design planner."""
    from ..cad.ops import BodyMode, Operation
    from ..cad.surface_profile import PROFILE_VERSION, SURFACE_OP_TYPES
    from .design_agent import surface_design_rules
    from .prompts import surface_on

    from .surface_bodies import SURFACE_OP_TYPES as SURFACE_BODY_OPS, surface_bodies_on

    enabled = surface_on()
    operations = {get_args(op.model_fields["type"].annotation)[0] for op in get_args(get_args(Operation)[0])}
    if not enabled:
        operations -= set(SURFACE_OP_TYPES)
    if not surface_bodies_on():
        operations -= set(SURFACE_BODY_OPS)
    return {"operations": sorted(operations), "body_modes": list(get_args(BodyMode)),
            "surface": {"enabled": enabled, "version": PROFILE_VERSION}}, surface_design_rules()


def run_design(provider: ModelProvider, human_text: str, original: dict[str, Any], *, timeout_s: float = CALL_TIMEOUT_S,
               available_tokens: int | None = None, previous_problems: list[str] | None = None) -> DesignOutcome:
    """``previous_problems`` (task 11-26-ai-assembly-p0, design §5.5): what the previous attempt of this request failed
    (``engineering_design.previous_problems``), sent as ``previous_attempt_problems`` in the first message."""
    from ..errors import AppError
    from ..services.engineering_design import compose_design, explicit_authorization, promoted_root
    from ..services.assistant_context import estimate_tokens
    from ..cad.templates import catalog

    tracer = Tracer(unit="engineering_design")
    templates = [{**{k: t[k] for k in ("id", "version", "representation", "procurement", "standard", "ports")},
                  "title": t["title"]["en"],
                  "params": [{**{k: v for k, v in p.items() if k != "label"}, "description": p["label"]["en"]}
                             for p in t["params"]]} for t in catalog()]
    # The local frames are the existing template module's public contract, not inferred assembly placements.
    frames = ("Round templates: axis +Z, bottom/seating face Z=0; bolt head bearing face Z=0 and shank toward -Z. "
              "Plates and boxes: centred on X/Y, bottom face Z=0. Bent bracket: outer virtual sharp of first bend "
              "at origin, base leg along +X on Z=0, width centred on Y=0. Threads are omitted in simplified bolt/nut "
              "templates; their plain nominal shank/bore must not be treated as verified threads or self-locking.")
    capabilities, surface_rules = modeling_capabilities()
    system = SYSTEM + ("\n\n" + surface_rules if surface_rules else "")
    first = {"human_requirements": human_text, "extracted_spec": original, "supported_templates": templates,
             "template_frames": frames, "cad_capabilities": capabilities}
    if previous_problems:
        first["previous_attempt_problems"] = list(previous_problems)
    messages = [Message(role="user", content=json.dumps(first, ensure_ascii=False, separators=(",", ":")))]
    for attempt in range(3):
        if available_tokens is not None:
            required = estimate_tokens(system + json.dumps(DesignReply.model_json_schema()) + "".join(m.content for m in messages)) + 256
            if required > available_tokens:
                return DesignOutcome(calls=list(tracer.calls), error={"code": "context_over_budget", "message": "Complete design context exceeds the frozen model budget",
                                                                     "details": {"required_est": required, "available": available_tokens}, "retryable": False})
        try:
            result = tracer.model_call(provider, purpose="engineering_design", system=system, system_version=PROMPT_VERSION,
                                       messages=messages, json_schema=DesignReply.model_json_schema(), schema_name=SCHEMA_NAME,
                                       timeout_s=timeout_s)
        except ProviderError as exc:
            return DesignOutcome(calls=list(tracer.calls), error={"code": exc.code, "message": exc.message, "retryable": exc.retryable},
                                 raised=exc)
        try:
            reply = DesignReply.model_validate(result.data or {})
            if reply.authorization_quote not in human_text or not explicit_authorization(reply.authorization_quote):
                raise AppError(422, "design_authorization_missing", "Quote the exact human text that explicitly delegates design")
            content = compose_design(original, reply.model_dump(mode="json"))
            report = reply.model_dump(mode="json", exclude={"spec"})
            if promoted_root(original, content):  # AC23: the extracted lone part root became the assembly root
                report["root_kind_promoted"] = True
            return DesignOutcome(content=content, report=report, calls=list(tracer.calls))
        except (ValidationError, AppError) as exc:
            problem = str(exc) if isinstance(exc, ValidationError) else json.dumps({"message": exc.message, "details": exc.details}, ensure_ascii=False)
            if attempt == 2:
                return DesignOutcome(calls=list(tracer.calls), error={"code": "design_invalid", "message": "The proposed design failed structural validation",
                                                                   "details": {"problems": problem[:6000]}, "retryable": False})
            messages.extend([Message(role="assistant", content=result.text), Message(role="user", content="Repair the complete design JSON. Server validation:\n" + problem)])
    raise AssertionError("bounded design loop")
