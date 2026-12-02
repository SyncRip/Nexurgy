"""Bounded plan data; authority and source snapshots are supplied only by the server."""
from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field, GetPydanticSchema, StrictBool, StrictFloat, StrictInt,
                      StrictStr, TypeAdapter, model_validator, with_config)
from typing_extensions import NotRequired, TypedDict

from ..appearance.roles import ROLES
from ..cad.requirements import (BODY_KINDS, GEOMETRIC_KINDS, BandReq, CoilReq, CutReq, EnvelopeReq, HoleReq, LoftReq, NoteReq,
                               PocketReq, PrismReq, Requirements, RevolveReq, SpaceSweepReq, SweepReq, TextReq, WallReq)
from ..cad.surface_profile import hide_constructs
from .surface_bodies import hide_surface_bodies, surface_bodies_on
from .prompts import surface_on
from .spec_agent import (Endpoint, Placement, SpecDefinition, SpecDeliverable, SpecFact, SpecInstance, SpecInterface, SpecOverlap,
                         SpecRelation, StatedValue)

Scalar = StrictStr | StrictInt | StrictFloat | StrictBool
FieldPath = Annotated[list[StrictStr | StrictInt], Field(min_length=1, max_length=12)]
DesignAction = Literal['customize', 'delegate_remaining', 'accept_recommended']


class _M(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class DesignRef(_M):
    plan_id: uuid.UUID
    version_id: uuid.UUID
    version: int = Field(ge=1)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    schema_version: Literal[1] = 1


class DesignDecision(_M):
    id: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=200)
    value: Scalar
    unit: str | None = Field(default=None, max_length=30)
    reason: str = Field(default='', max_length=1000)
    origin: Literal['ai_design', 'user_input', 'user_choice'] = 'ai_design'


class DesignConstraint(_M):
    id: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=200)
    source_quote: str = Field(min_length=1, max_length=1000)
    field_path: FieldPath
    value: Scalar
    unit: str | None = Field(default=None, max_length=30)


class DesignOption(_M):
    id: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=200)
    value: Scalar
    reason: str = Field(default='', max_length=1000)


class RecommendedOption(_M):
    kind: Literal['option'] = 'option'
    option_id: str = Field(min_length=1, max_length=80)


class RecommendedValue(_M):
    kind: Literal['value'] = 'value'
    value: Scalar


class DesignQuestion(_M):
    id: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=1000)
    field_path: FieldPath
    input_kind: Literal['string', 'number', 'boolean']
    unit: str | None = Field(default=None, max_length=30)
    minimum: float | None = None
    maximum: float | None = None
    options: list[DesignOption] = Field(default_factory=list, max_length=12)
    recommended: Annotated[RecommendedOption | RecommendedValue, Field(discriminator='kind')] | None = None
    allow_custom: bool = True
    required: bool = False

    @model_validator(mode='after')
    def valid_options(self):
        ids = [o.id for o in self.options]
        if len(ids) != len(set(ids)):
            raise ValueError('duplicate option id')
        if isinstance(self.recommended, RecommendedOption) and self.recommended.option_id not in ids:
            raise ValueError('recommended option must exist')
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError('minimum exceeds maximum')
        return self


class DesignParameter(_M):
    key: str = Field(pattern=r'^[a-z][a-z0-9_]{0,40}$', description='Name used in binding expressions, e.g. base_length')
    value: float
    unit: str = Field(max_length=30)
    label: str = Field(min_length=1, max_length=200)
    min: float | None = None
    max: float | None = None

    @model_validator(mode='after')
    def ordered_bounds(self):
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f'parameter {self.key}: min exceeds max')
        return self


class DesignBinding(_M):
    field_path: FieldPath = Field(description=(
        'One numeric scalar of this plan, addressed like hard constraints, e.g. ["instances",3,"placement","translate",1] '
        'or ["part_requirements","D-03",1,"s1"]. It holds any number; the server writes the evaluated value.'))
    expr: str = Field(min_length=1, max_length=400, description=(
        'Arithmetic over parameter keys and numbers: + - * / ** ( ), sqrt sin cos tan atan2 radians degrees min max abs '
        '(trigonometry in radians).'))


class MirrorOf(_M):
    definition: str = Field(pattern=r'^D-\d{2,}$', max_length=120,
                            description='Source definition of the same kind (not itself a mirror)')
    plane: Literal['YZ', 'ZX', 'XY'] = Field(description='Principal plane of the definition frame through its origin: '
                                                         'YZ negates X, ZX negates Y, XY negates Z')


class DesignColor(_M):
    srgb: str = Field(pattern=r'^#[0-9A-Fa-f]{6}$')
    quote: str = Field(min_length=1, max_length=200, description="The person's exact words")


#: Appearance only (coloring design §6): never part of the compiled spec, so geometry reuse digests stay unchanged.
APPEARANCE_FIELDS = ('role', 'color', 'region_roles')


def _role_definition(source: Any, handler: Any) -> Any:
    schema = handler(source)
    schema['ref'] = 'Role'  # one schema definition for every role field: the vocabulary is sent once
    return schema


_ROLE = Annotated[str, Field(max_length=40, json_schema_extra={'enum': list(ROLES)}), GetPydanticSchema(_role_definition)]
_REQUIREMENT_ID = Annotated[str, Field(pattern=r'^R[1-9]\d*$')]


class DesignRegionRole(_M):
    requirement: _REQUIREMENT_ID
    role: _ROLE  # the definition role's type: strict output picks from the vocabulary, validation stays free text


_REGION_ROWS = TypeAdapter(Annotated[list[DesignRegionRole], Field(max_length=32)])


def _region_roles_map(value: Any) -> Any:
    """Decode the planner's rows (strict output has no free-form objects); the stored plan keeps the keyed mapping."""
    if not isinstance(value, list):
        return value
    mapped: dict[str, str] = {}
    for row in _REGION_ROWS.validate_python(value):
        if row.requirement in mapped:
            raise ValueError(f'region_roles names requirement {row.requirement} twice')
        mapped[row.requirement] = row.role
    return mapped


#: Requirement id → role of the zone that requirement makes on its part: another finish on the same solid.
RegionRoles = Annotated[dict[_REQUIREMENT_ID, _ROLE], Field(max_length=32),
                        BeforeValidator(_region_roles_map, json_schema_input_type=list[DesignRegionRole])]


class ExistingRevision(_M):
    part_id: uuid.UUID
    revision_id: uuid.UUID


class DefinitionSource(_M):
    existing: ExistingRevision = Field(description='The exact existing part revision this part definition reuses as stored')


class DesignDefinition(SpecDefinition):
    # Task 11-05-intent-scope-delivery (IS-R06): a part definition may reuse an exact existing revision; it is then not
    # modelled (no part_requirements) and the build takes that revision's stored STEP.
    source: DefinitionSource | None = Field(default=None, exclude_if=lambda v: v is None, description=(
        'Only for a part the request reuses: {existing: {part_id, revision_id}} exactly as declare_scope bound it; the '
        'part is not modelled and gets no part_requirements'))
    # Free text on validation (an unknown role is dropped with a note where it is used, never a refused plan); the
    # schema sent to the planner lists the vocabulary. The design rules say when to give either.
    role: _ROLE | None = Field(default=None, exclude_if=lambda v: v is None, description='What the part is for')
    color: DesignColor | None = Field(default=None, exclude_if=lambda v: v is None, description='Only a color the person stated')
    region_roles: RegionRoles = Field(default_factory=dict, exclude_if=lambda v: not v,
                                      description='Zones of another finish (grip, metal, glass, inner_wall) by requirement')
    mirror_of: MirrorOf | None = Field(default=None, exclude_if=lambda v: v is None, description=(
        'Handed copy of another part: the server derives its requirements and its interfaces (source key + "_m" '
        'unless declared); it stays its own definition and BOM line. On an assembly (with no instances of its own) '
        'the server derives its children and relations as the source assembly\'s exact reflection.'))


Vector3 = Annotated[list[float], Field(min_length=3, max_length=3)]


def _nonzero(vector: list[float], what: str) -> None:
    if sum(v * v for v in vector) < 1e-12:
        raise ValueError(f'{what} cannot be zero')


class LinearPattern(_M):
    kind: Literal['linear']
    count: int = Field(ge=2, le=256)
    step: Vector3

    @model_validator(mode='after')
    def moving(self):
        _nonzero(self.step, 'linear pattern step')
        return self


class CircularPattern(_M):
    kind: Literal['circular']
    count: int = Field(ge=2, le=256)
    axis_origin: Vector3
    axis: Vector3
    angle: float = Field(gt=0, le=360)

    @model_validator(mode='after')
    def turning(self):
        _nonzero(self.axis, 'circular pattern axis')
        return self


InstancePattern = Annotated[LinearPattern | CircularPattern, Field(discriminator='kind')]


class DesignInstance(SpecInstance):
    # The stored plan keeps the seed and its pattern; ``design_spec.expand_patterns`` derives the copies.
    pattern: InstancePattern | None = Field(default=None, exclude_if=lambda v: v is None)


class DesignPlanContent(_M):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default='', max_length=4000)
    root: str = Field(min_length=1, max_length=120)
    parameters: list[DesignParameter] = Field(default_factory=list, max_length=128, exclude_if=lambda v: not v)
    bindings: list[DesignBinding] = Field(default_factory=list, max_length=1024, exclude_if=lambda v: not v)
    definitions: list[DesignDefinition] = Field(min_length=1, max_length=64)
    instances: list[DesignInstance] = Field(max_length=256)
    relations: list[SpecRelation] = Field(default_factory=list, max_length=512)
    facts: list[SpecFact] = Field(default_factory=list, max_length=512)
    interfaces: list[SpecInterface] = Field(default_factory=list, max_length=256)
    deliverables: list[SpecDeliverable] = Field(default_factory=list, max_length=7)
    # RD-A02: compiled to the spec's top-level ``overlaps``; left out of dumps when empty (stored digests unchanged)
    overlaps: list[SpecOverlap] = Field(default_factory=list, max_length=64, exclude_if=lambda v: not v, description=(
        'Only a display concept: an intended embedding of instance a in b (I-xx keys) with its maximum common volume; '
        'any undeclared overlap fails the design'))
    decisions: list[DesignDecision] = Field(default_factory=list, max_length=64)
    hard_constraints: list[DesignConstraint] = Field(default_factory=list, max_length=128)
    part_requirements: dict[str, Requirements]
    locked_placements: list[str] = Field(default_factory=list, max_length=128)
    questions: list[DesignQuestion] = Field(default_factory=list, max_length=12)


# The planner exposes execution grammar directly. Historical/internal plan decoding
# continues to use the canonical source-compatible types above.
DefinitionId = Annotated[str, Field(pattern=r'^D-\d{2,}$', max_length=120)]
InstanceId = Annotated[str, Field(pattern=r'^I-\d{2,}$', max_length=120)]
FactId = Annotated[str, Field(pattern=r'^F-\d{3,}$', max_length=60)]
RequirementId = Annotated[str, Field(pattern=r'^R[1-9]\d*$')]


class PlannerDefinition(DesignDefinition):
    key: DefinitionId
    fact_ids: list[FactId] = Field(default_factory=list)
    template: None = None
    model_frame: None = None  # source reconstruction only; a designed part is modeled in its own frame


class PlannerInstance(DesignInstance):
    key: InstanceId
    definition: DefinitionId
    parent: DefinitionId
    placement: Placement
    fact_ids: list[FactId] = Field(default_factory=list)


class PlannerEndpoint(Endpoint):
    instance: str = Field(pattern=r'^(I-\d{2,}|@D-\d{2,})$', max_length=120)
    datum: str = Field(default='origin', pattern=r'^(origin|X|Y|Z|XY|YZ|ZX|if\.[a-z0-9_]{1,60})$',
                       description='origin, uppercase frame X/Y/Z/XY/YZ/ZX, or if.<declared interface key>, e.g. if.shaft_axis')


def _drop_unused_placeholder(value: Any) -> Any:
    """Strict output requires one field on an otherwise empty params object. Null means no parameters."""
    if isinstance(value, dict) and value.get("unused", False) is None:
        return {key: item for key, item in value.items() if key != "unused"}
    return value


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class EmptyRelationParams(TypedDict):
    unused: NotRequired[Annotated[None, Field(description="Always null. This relation takes no parameters.")]]


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class CoaxialParams(TypedDict):
    aligned: NotRequired[StrictBool]


SignedPlaneDistance = Annotated[StrictFloat, Field(description=(
    'Signed mm = dot(b.origin - a.origin, a.direction) after both datum poses in the parent assembly frame; '
    'signed, not absolute. flip changes normal alignment only.'))]


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class PlanarParams(TypedDict):
    flip: NotRequired[Annotated[StrictBool, Field(description=(
        'Reverse normal alignment: two planes default to opposed; any frame endpoint defaults to same-way.'))]]
    distance: NotRequired[SignedPlaneDistance]
    offset: NotRequired[SignedPlaneDistance]


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class OffsetParams(TypedDict):
    distance: Annotated[StrictFloat, Field(description=(
        'mm in the parent assembly frame. Both plane/frame: signed dot(b.origin-a.origin,a.direction). '
        'Only one plane: signed distance from that plane along its normal to the other origin. '
        'Two axes: nonnegative perpendicular separation from axis a. Otherwise: nonnegative Euclidean origin distance.'))]
    flip: NotRequired[StrictBool]


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class AngleParams(TypedDict):
    angle: StrictFloat


@with_config(ConfigDict(extra='forbid', allow_inf_nan=False))
class PatternParams(TypedDict):
    shift: NotRequired[StrictInt]


class _PlannerRelation(SpecRelation):
    key: str = Field(pattern=r'^M-\d{2,}$', max_length=120)
    a: PlannerEndpoint
    b: PlannerEndpoint
    fact_ids: list[FactId] = Field(default_factory=list)


class PlannerSimpleRelation(_PlannerRelation):
    kind: Literal['fixed', 'parallel', 'perpendicular']
    params: Annotated[EmptyRelationParams, BeforeValidator(_drop_unused_placeholder)] = Field(default_factory=dict)


class PlannerCoaxialRelation(_PlannerRelation):
    kind: Literal['coaxial']
    params: CoaxialParams = Field(default_factory=dict)


class PlannerPlanarRelation(_PlannerRelation):
    kind: Literal['planar']
    params: PlanarParams = Field(default_factory=dict)

    @model_validator(mode='after')
    def one_distance(self):
        if 'distance' in self.params and 'offset' in self.params:
            raise ValueError('planar params may use distance or offset, never both')
        return self


class PlannerOffsetRelation(_PlannerRelation):
    kind: Literal['offset']
    params: OffsetParams


class PlannerAngleRelation(_PlannerRelation):
    kind: Literal['angle']
    params: AngleParams


class PlannerPatternRelation(_PlannerRelation):
    kind: Literal['pattern_match']
    params: PatternParams = Field(default_factory=dict)


PlannerRelation = Annotated[PlannerSimpleRelation | PlannerCoaxialRelation | PlannerPlanarRelation |
    PlannerOffsetRelation | PlannerAngleRelation | PlannerPatternRelation, Field(discriminator='kind')]


class PlannerFact(SpecFact):
    id: FactId
    subject: str = Field(pattern=r'^(D-\d{2,}|I-\d{2,}|M-\d{2,})\.[a-zA-Z_][a-zA-Z0-9_.\[\]-]*$',
                         max_length=200, description='Canonical key.field, e.g. D-01.length; never a natural-language label')
    value: StatedValue = None  # typed for strict output (AC37); the stored spec's SpecFact keeps Any


class PlannerInterface(SpecInterface):
    key: str = Field(pattern=r'^[a-z0-9_]{1,60}$', description=(
        'globally unique across the entire plan, including different owners; use a distinct owner-qualified key '
        'for each interface and reference it as if.<key>.'))
    owner: DefinitionId
    at: list[float] = Field(min_length=3, max_length=3)
    sources: list[str] = Field(default_factory=list, max_length=20)  # where it is stated (AC37: typed for strict output)


class PlannerEvidence(_M):
    source: Literal['design_plan']
    ref: str = Field(pattern=r'^D-\d{2,}/R[1-9]\d*$', description='This exact owning definition/requirement, e.g. D-01/R1')
    value: None = None


class _PlannerRequirement(_M):
    id: RequirementId
    evidence: list[PlannerEvidence] = Field(min_length=1, max_length=1)
    derived: list[str] = Field(default_factory=list, description='Fields computed from the designed values; explain in derivation')
    derivation: str | None = Field(default=None, description='Calculation from the designed values, when derived is nonempty')
    assumed: list[str] = Field(default_factory=list, max_length=0, description='Empty: the plan must resolve all critical design values')


class PlannerEnvelope(_PlannerRequirement, EnvelopeReq):
    """Bounding box only. Also freeze a positive solid shape; this requirement does not define its outer contour."""

    min: tuple[float, float, float]


class PlannerHole(_PlannerRequirement, HoleReq):
    pass


class PlannerPocket(_PlannerRequirement, PocketReq):
    pass


class PlannerBand(_PlannerRequirement, BandReq):
    """Positive solid shape: every XY section in the Z interval is outer minus all full-interval voids."""


class PlannerNote(_PlannerRequirement, NoteReq):
    pass


class PlannerPrism(_PlannerRequirement, PrismReq):
    """Positive solid shape along plane.normal: outline minus all full-interval voids, from s0 to s1.

    Rect outline defines a block; circle outline defines a cylinder along any local axis. A bore is also a void.
    """


class PlannerRevolve(_PlannerRequirement, RevolveReq):
    pass


class PlannerSweep(_PlannerRequirement, SweepReq):
    pass


class PlannerCut(_PlannerRequirement, CutReq):
    pass


class PlannerCoil(_PlannerRequirement, CoilReq):
    pass


class PlannerText(_PlannerRequirement, TextReq):
    pass


class PlannerLoft(_PlannerRequirement, LoftReq):
    pass


class PlannerSpaceSweep(_PlannerRequirement, SpaceSweepReq):
    pass


class PlannerWall(_PlannerRequirement, WallReq):
    pass


PlannerRequirement = Annotated[PlannerEnvelope | PlannerHole | PlannerPocket | PlannerBand | PlannerNote | PlannerPrism |
    PlannerRevolve | PlannerSweep | PlannerCut | PlannerCoil | PlannerText | PlannerLoft | PlannerSpaceSweep | PlannerWall,
    Field(discriminator='kind')]

PlannerRequirements = Annotated[list[PlannerRequirement], Field(min_length=2, max_length=128)]


class PlannerPartRequirements(_M):
    """One part's complete geometry; an array avoids repeating its union schema for every possible key."""

    definition: DefinitionId = Field(description='An existing part definition key; each part appears exactly once.')
    requirements: PlannerRequirements


PlannerParts = Annotated[list[PlannerPartRequirements], Field(max_length=64)]  # empty only when every part reuses source.existing
_PLANNER_PARTS = TypeAdapter(PlannerParts)


def _part_requirements_map(value: Any) -> Any:
    """Decode model transport once; canonical internal plans still use the same keyed mapping."""
    if not isinstance(value, list):
        return value
    rows = _PLANNER_PARTS.validate_python(value)
    mapped: dict[str, list[PlannerRequirement]] = {}
    for index, row in enumerate(rows):
        if row.definition in mapped:
            raise ValueError(f'duplicate part_requirements definition {row.definition} at row {index}; each part appears once')
        mapped[row.definition] = row.requirements
    return mapped


class PlannerContent(DesignPlanContent):
    root: DefinitionId
    definitions: list[PlannerDefinition] = Field(min_length=1, max_length=64)
    instances: list[PlannerInstance] = Field(max_length=256)
    relations: list[PlannerRelation] = Field(default_factory=list, max_length=512)
    facts: list[PlannerFact] = Field(default_factory=list, max_length=512)
    interfaces: list[PlannerInterface] = Field(default_factory=list, max_length=256)
    part_requirements: Annotated[dict[DefinitionId, PlannerRequirements], Field(max_length=64),
        BeforeValidator(_part_requirements_map, json_schema_input_type=PlannerParts)] = Field(
        description='Each part needs exactly one envelope AND a positive solid shape (band/prism/revolve/sweep/coil/loft), '
                    'plus its geometric features. Envelope is only the bounding box; hole/pocket/cut or notes cannot '
                    'define the outer body. Freeze all full-section openings in band/prism voids. '
                    'One entry per part definition, at most 64; no duplicates, unknown or assembly definitions. '
                    'A mirror_of definition may be omitted: the server derives it. '
                    'The server stores a definition-keyed map. All field_path values address that canonical map, '
                    'for example ["part_requirements","D-01",0,"size",0], never a transport row index.')
    locked_placements: list[Annotated[str, Field(pattern=r'^I-\d{2,}(/I-\d{2,})*$')]] = Field(default_factory=list, max_length=128)

    @model_validator(mode='after')
    def complete_part_requirements(self):
        keys = [definition.key for definition in self.definitions]
        if len(keys) != len(set(keys)):
            raise ValueError('duplicate design definition key')
        if any(definition.source is not None and definition.kind == 'assembly' for definition in self.definitions):
            raise ValueError('source.existing names a part revision; an assembly definition cannot reuse one')
        parts = {definition.key for definition in self.definitions if definition.kind != 'assembly'}
        derived = {definition.key for definition in self.definitions if definition.mirror_of is not None}
        existing = {definition.key for definition in self.definitions if definition.source is not None}
        supplied = set(self.part_requirements)
        if supplied - parts:
            raise ValueError(f'part_requirements has unknown or non-part definitions: {sorted(supplied - parts)}')
        if supplied & existing:
            raise ValueError(f'a source.existing definition is not modelled; remove its part_requirements: {sorted(supplied & existing)}')
        if parts - derived - existing - supplied:
            raise ValueError(f'part_requirements is missing part definitions: {sorted(parts - derived - existing - supplied)}')
        return self



class DesignPlannerReply(_M):
    content: PlannerContent
    wait_for_user: bool = False


# Geometry-library models already constrained by types, bounds and the planner field description.
# Their modeling essays are not sent again on every concept-design request.
_GEOMETRY_LIBRARY_DEFS = frozenset({
    'ArcSeg', 'BSplineSeg', 'BezierSeg', 'CircleContour', 'CoilCircle', 'CoilRect', 'ContinuitySpec', 'Counterbore',
    'Countersink', 'LineSeg', 'LoftSection', 'LoftStation', 'Loop', 'PathSpec', 'PlannerBand', 'PlannerCoil', 'PlannerCut',
    'PlannerEnvelope', 'PlannerHole', 'PlannerLoft', 'PlannerNote', 'PlannerPocket', 'PlannerPrism', 'PlannerRevolve',
    'PlannerSpaceSweep', 'PlannerSweep', 'PlannerText', 'PlannerWall', 'PolygonContour', 'RectContour', 'SketchProfile',
    'SpaceBSpline', 'SpaceBezier', 'SpaceLine', 'SpacePath', 'WallFace', 'Workplane',
})


def _compact_schema(node: Any, *, drop_desc: bool = False, in_properties: bool = False) -> Any:
    """Drop generated titles and, for geometry-library models, field essays. Keep types, bounds and enums."""
    if isinstance(node, dict):
        items = node.get('prefixItems')
        if (not in_properties and isinstance(items, list) and items and all(i == {'type': 'number'} for i in items)
                and node.get('minItems') == node.get('maxItems') == len(items)):
            node = {k: v for k, v in node.items() if k != 'prefixItems'} | {'items': {'type': 'number'}}
        # `title` inside properties is the plan field. Elsewhere it is generated schema metadata.
        return {k: _compact_schema(v, drop_desc=drop_desc, in_properties=k == 'properties')
                for k, v in node.items()
                if (in_properties or k != 'title') and not (drop_desc and k == 'description')}
    if isinstance(node, list):
        return [_compact_schema(v, drop_desc=drop_desc) for v in node]
    return node


def _unsent_dropped(node: Any, *, in_properties: bool = False) -> Any:
    """``node`` without the keys no provider dialect sends (``schema_dialects._clean``): union ``discriminator`` maps
    (each branch keeps its required constant tag) and ``default: null`` (an omitted optional field is null). Every
    dialect's wire schema stays the same; these keys only counted against the planner budget (RC11-A01)."""
    if isinstance(node, dict):
        return {k: _unsent_dropped(v, in_properties=k == 'properties' and not in_properties) for k, v in node.items()
                if in_properties or not (k == 'discriminator' or (k == 'default' and v is None))}
    if isinstance(node, list):
        return [_unsent_dropped(v) for v in node]
    return node


# Concept plans use solid bodies (band, prism, revolve, sweep, loft, space_sweep) with rect/circle/polygon/sketch outlines,
# hole/pocket/cut features and walls. Coil and text stay in server validation for stored plans; they are not sent on every
# request. The surface kinds (space_sweep, wall) and fields are sent only while the surface flag is on (hide_constructs),
# and the part_requirements description names only the kinds the schema offers (_describe_part_requirements).
_PLANNER_REQUIREMENT_KINDS = frozenset({'envelope', 'hole', 'prism', 'band', 'revolve', 'sweep', 'loft', 'pocket', 'cut',
                                        'space_sweep', 'wall'})


def _describe_part_requirements(defs: dict[str, Any]) -> None:
    kinds = defs['PlannerPartRequirements']['properties']['requirements']['items']['discriminator']['mapping']
    bodies = [kind for kind in BODY_KINDS if kind in kinds]
    rest = [kind for kind in GEOMETRIC_KINDS if kind in kinds and kind not in bodies and kind != 'envelope']
    defs['PlannerContent']['properties']['part_requirements']['description'] = (
        f'Each part needs exactly one envelope AND one positive body ({", ".join(bodies[:-1])} or {bodies[-1]}), plus any '
        f'{"/".join(rest)} requirements. Envelope is only the bounding box. One entry per part definition, at most 64; '
        'a mirror_of definition may be omitted. The server stores a definition-keyed map. '
        'field_path uses that map, for example ["part_requirements","D-01",0,"size",0], never a transport row index.')


def _refs(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get('$ref')
        if isinstance(ref, str) and ref.startswith('#/$defs/'):
            found.add(ref.removeprefix('#/$defs/'))
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)


def _limit_requirement_kinds(defs: dict[str, Any]) -> None:
    items = defs['PlannerPartRequirements']['properties']['requirements']['items']
    mapping = items['discriminator']['mapping']
    items['discriminator']['mapping'] = {kind: ref for kind, ref in mapping.items() if kind in _PLANNER_REQUIREMENT_KINDS}
    allowed = set(items['discriminator']['mapping'].values())
    items['oneOf'] = [branch for branch in items['oneOf'] if branch.get('$ref') in allowed]


def _reachable_defs(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    pending: set[str] = set()
    _refs(schema, pending)
    keep: set[str] = set()
    while pending:
        name = pending.pop()
        if name in keep:
            continue
        keep.add(name)
        _refs(defs[name], pending)
    return {name: defs[name] for name in keep}


def _require_discriminators(node: Any, defs: dict[str, Any]) -> None:
    """A defaulted union tag (``kind``) is optional in generated schemas, yet parsing needs it to pick the branch."""
    if isinstance(node, dict):
        tag = node.get('discriminator')
        if isinstance(tag, dict):
            for ref in tag.get('mapping', {}).values():
                branch = defs.get(ref.removeprefix('#/$defs/'))
                if branch is None:
                    continue
                # A defaulted tag reads as optional to a model; the transport shows only its required constant.
                branch.get('properties', {}).get(tag['propertyName'], {}).pop('default', None)
                if tag['propertyName'] not in branch.setdefault('required', []):
                    branch['required'].append(tag['propertyName'])
        for value in node.values():
            _require_discriminators(value, defs)
    elif isinstance(node, list):
        for value in node:
            _require_discriminators(value, defs)


def planner_json_schema() -> dict[str, Any]:
    """Schema actually sent to the planner. Validation still uses the full Pydantic models."""
    raw = DesignPlannerReply.model_json_schema()
    defs = {name: _compact_schema(body, drop_desc=name in _GEOMETRY_LIBRARY_DEFS)
            for name, body in (raw.get('$defs') or {}).items()}
    _limit_requirement_kinds(defs)
    schema = _compact_schema({k: v for k, v in raw.items() if k != '$defs'})
    schema['$defs'] = _reachable_defs(schema, defs)
    if not surface_on():
        hide_constructs(schema)
    if not surface_bodies_on():  # surface results, exact ellipses, loft overshoot (ai/surface_bodies.py)
        hide_surface_bodies(schema)
    _describe_part_requirements(schema['$defs'])
    _require_discriminators(schema, schema['$defs'])
    return _unsent_dropped(schema)


class OptionAnswer(_M):
    question_id: str = Field(min_length=1, max_length=80)
    kind: Literal['option']
    option_id: str = Field(min_length=1, max_length=80)


class ValueAnswer(_M):
    question_id: str = Field(min_length=1, max_length=80)
    kind: Literal['value']
    value: Scalar


class DesignChoiceIn(_M):
    client_request_id: uuid.UUID
    design_ref: DesignRef
    question_set_id: uuid.UUID
    action: DesignAction
    answers: list[Annotated[OptionAnswer | ValueAnswer, Field(discriminator='kind')]] = Field(default_factory=list, max_length=12)
    free_text: str = Field(default='', max_length=4000)

    @model_validator(mode='after')
    def distinct_answers(self):
        ids = [a.question_id for a in self.answers]
        if len(ids) != len(set(ids)):
            raise ValueError('duplicate question answer')
        if self.action == 'customize' and not self.answers and not self.free_text.strip():
            raise ValueError('customize needs an answer or free text')
        return self
