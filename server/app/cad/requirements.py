"""Checkable requirement list (design §1 of .trellis/tasks/archive/2026-10/10-08-cad-ai/design.md).

The modeling agent extracts what the user / drawing / source STEP actually
states into a list of requirements with citations. The list is frozen and is
the check target of :mod:`app.cad.conformance`; it is separate from the ops
(``ModelSpec``) that try to satisfy it.

Units are mm and degrees, world +Z up (same frame as ``ops``). Pure pydantic:
no geometry kernel, no DB.

Server-side rules on top of the schema:

- :func:`gate` — a critical field (:data:`CRITICAL_FIELDS`) that is missing or
  listed in ``assumed`` makes the reply not acceptable: ask the user
  (:func:`default_question` when the model gave no question).
- :func:`ground` — citations must be real: quotes are substrings of the
  request / an answer (after :func:`normalize_text`), critical numbers and
  positions appear in their cited evidence unless ``derived`` (with a
  derivation from cited numbers) / ``assumed``, through / blind is stated by
  the evidence, drawing citations exist in the evidence index with the same
  value, ``source_geometry`` is read from the current model's op itself.
- :func:`requirements_sha256` — identity of a frozen list.
"""

from __future__ import annotations

import functools
import hashlib
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from types import SimpleNamespace
from typing import Annotated, Any, Literal, NamedTuple, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from .capabilities import Capability
from .curves import Curve
from .ops import Counterbore, Countersink, Vec2, Vec3, canonical_json, space_chain
from .sketch import (
    Frame,
    LOFT_GAP,
    PathSpec,
    Seg,
    SketchProfile,
    Workplane,
    dot3,
    ellipse_loop,
    loft_layout,
    loop_length,
    loop_support,
    loop_distance,
    ordered_section_loop,
    profile_loops,
    point_in_loop,
)
from .space_path import FieldError, FrameLaw, SpacePath, SpaceSegment, check_sweep
from .surface_profile import DETECT_MM, G0_GAP_MM, G1_ANGLE_DEG, SPACE_PATH_MAX_SEGMENTS

RequirementKind = Literal["envelope", "hole", "pocket", "band", "note", "prism", "revolve", "sweep", "cut", "coil", "text",
                          "loft", "space_sweep", "wall", "edge_round", "surface"]
EvidenceSource = Literal["request", "clarification", "drawing_dimension", "drawing_text", "source_geometry", "template", "design_plan"]
NoteCategory = Literal["material", "tolerance", "roughness", "thread", "treatment", "general"]

REQ_ID_RE = re.compile(r"^R[1-9]\d*$")

# Field names allowed in ``derived`` / ``assumed`` per kind (canonical form).
FIELD_NAMES: dict[str, tuple[str, ...]] = {
    "envelope": ("size", "size.x", "size.y", "size.z", "min", "max"),
    "hole": ("diameter", "direction", "entries", "through", "depth", "extent", "counterbore", "countersink", "thread"),
    "pocket": ("contour", "entry_z", "through", "depth"),
    "band": ("z0", "z1", "outer", "voids"),
    "note": ("category", "text"),
    # W3 geometry library kinds (any plane / axis, line and arc outlines)
    "prism": ("plane", "outline", "voids", "s0", "s1", "edge_rounds"),
    "revolve": ("axis_origin", "axis", "section", "angle"),
    "sweep": ("plane", "path", "section"),
    "cut": ("plane", "outline", "through", "depth"),
    # generation supplement: a section swept along a helix (springs, split lock washers)
    "coil": ("axis_origin", "axis", "mean_diameter", "section", "turns", "pitch", "length", "end_form", "handedness"),
    # generation reliability M: one line of raised / engraved lettering
    "text": ("plane", "text", "height", "depth", "at", "rotation", "font"),
    # a body lofted through closed sections on arbitrary planes (surface sf-s1: pairing, stations, continuity)
    "loft": ("sections", "ruled", "pairing", "interpolation", "stations", "continuity", "overshoot_mm"),
    # surface S1: a section swept along a 3D curve path
    "space_sweep": ("path", "section", "frame", "x_dir", "twist", "continuity"),
    # surface S1: a body requirement made hollow (wall thickness to the corresponding inner wall)
    "wall": ("body", "thickness", "min_thickness", "open", "faces", "detect"),
    "edge_round": ("radius", "witnesses"),
    # 11-05-surface-body-lifecycle: a surface result (faces / open shells), or faces sewn into one solid
    "surface": ("result", "faces", "face_type", "area", "openings", "boundaries", "target", "continuity", "gap_mm",
                "volume", "tolerance"),
}

# Server table (not the model's choice): a missing or assumed critical field
# blocks the build and asks the user. ``through/depth`` is one decision: is the
# feature through, and if not, how deep.
CRITICAL_FIELDS: dict[str, tuple[str, ...]] = {
    "envelope": ("size.x", "size.y", "size.z"),
    "hole": ("diameter", "entries", "through/depth"),
    "pocket": ("contour", "through/depth"),
    "band": ("z0", "z1", "outer"),
    "note": (),
    "prism": ("outline", "s1"),
    "revolve": ("section",),
    "sweep": ("path", "section"),
    "cut": ("outline", "through/depth"),
    "coil": ("mean_diameter", "section", "turns", "pitch/length"),
    "text": ("text", "depth"),
    "loft": ("sections",),
    "space_sweep": ("path", "section"),
    "wall": ("thickness",),
    # Undimensioned visible rounds may have an honestly estimated radius. The
    # physical radius and witness positions still pass the ordinary grounding.
    "edge_round": (),
    "surface": ("result",),
}

_AXIS_ALIASES = {"0": "x", "1": "y", "2": "z", "x": "x", "y": "y", "z": "z"}


def canonical_field(kind: str, name: str) -> str:
    """Canonical ``derived`` / ``assumed`` field name, or raise ``ValueError``.

    Accepts small variations a model writes: ``size[0]`` / ``size_x`` /
    ``size.X`` → ``size.x``; ``entries[2]`` → ``entries``; ``contour.size`` →
    ``contour``; ``through/depth`` stays as is (means both).
    """
    raw = name.strip().lower().replace(" ", "")
    if raw == "through/depth" and "through" in FIELD_NAMES.get(kind, ()):
        return raw
    if raw == "pitch/length" and kind == "coil":
        return raw
    m = re.match(r"^size(?:\[([0-2])\]|[._]([0-2xyz]))$", raw)
    if m and kind == "envelope":
        return f"size.{_AXIS_ALIASES[m.group(1) or m.group(2)]}"
    head = re.split(r"[.\[]", raw, maxsplit=1)[0]
    if head in FIELD_NAMES.get(kind, ()) and (head == raw or head != "size"):
        return head
    allowed = ", ".join(FIELD_NAMES.get(kind, ()))
    raise ValueError(f"unknown field {name!r} for a {kind} requirement (use one of: {allowed})")


def _covers(names: Iterable[str], field: str) -> bool:
    """Whether a canonical name list (``derived`` / ``assumed``) covers ``field``."""
    names = set(names)
    if field.startswith("size."):
        return field in names or "size" in names
    if field == "through/depth":
        return bool(names & {"through", "depth", "through/depth"})
    if field in ("through", "depth"):
        return field in names or "through/depth" in names
    if field == "pitch/length":
        return bool(names & {"pitch", "length", "pitch/length"})
    if field in ("pitch", "length"):
        return field in names or "pitch/length" in names
    return field in names


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


class Evidence(BaseModel):
    """A citation for the values of one requirement."""

    model_config = ConfigDict(extra="forbid")

    source: EvidenceSource = Field(
        description=(
            "request = the user's request text; clarification = one of the user's answers; "
            "drawing_dimension / drawing_text = an entity of the attached drawing evidence index; "
            "source_geometry = a feature of the source STEP; template = the part template the reply uses (its table sizes); "
            "design_plan = a requirement of the server-bound AI design plan, referenced by definition/requirement ID"
        )
    )
    ref: str = Field(
        min_length=1,
        description=(
            "request / clarification: a short LITERAL quote copied from that text, containing the numbers you use "
            "(e.g. \"Ø20 盲孔深 8\") and, for a hole or pocket, the words that say through / blind (通孔, THRU, 盲孔深 8); "
            "drawing_dimension / drawing_text: the entity id from the evidence index; source_geometry: the op id of the "
            "current model (the server reads that op's own parameters); template: the template id (the server reads the "
            "expanded template's own numbers)"
        ),
    )
    value: str | None = Field(
        default=None,
        description=(
            "The value as written in the source (e.g. \"Ø20\", \"8\"); for drawing evidence it must equal the index value; "
            "for source_geometry only a note for readers (the server reads the op, never this text)"
        ),
    )


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(description='Requirement id "R1", "R2", … unique in the list; keep ids stable when you revise the list')
    label: str = Field(min_length=1, description='Short human label, e.g. "Ø20 blind hole, 8 deep"')
    evidence: list[Evidence] = Field(
        default_factory=list,
        description=(
            "Citations for the stated values; at least one unless every critical field is assumed or unknown. "
            "Default []"
        ),
    )
    derived: list[str] = Field(
        default_factory=list,
        description=(
            "Fields whose values you computed from cited numbers instead of reading them literally "
            "(e.g. [\"depth\"] when the floor is at Z 7 on a 15 plate: depth = 15 - 7). Through / blind normally "
            "requires explicit evidence. Drawing reconstruction may derive through from a source-supported complete "
            "axial material span shown in a section; include its entry, opposite surface and full-span computation. Default []"
        ),
    )
    derivation: str | None = Field(
        default=None,
        description=(
            "How the derived fields were computed, with the numbers: every input number from the cited evidence / the "
            "request / the answers, and the result (e.g. \"x = ±(100/2 − 15) = ±35\"); required when derived is not empty. "
            "The entire text is checked, including prose: keep assumed coordinates/radii and their basis in the reply's "
            "assumptions or patch assumptions_append, with the affected field still in assumed. Calling a number "
            "estimated or not a source dimension does not exempt it from derivation provenance"
        ),
    )
    assumed: list[str] = Field(
        default_factory=list,
        description=(
            "Fields no source states and you had to choose. Never assume a critical field silently: listing a critical "
            "field here (envelope size; hole diameter / entries / through or depth; pocket contour / through or depth; "
            "band z0 / z1 / outer) means the user is asked first. Default []"
        ),
    )

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not REQ_ID_RE.match(v):
            raise ValueError('requirement id must look like "R1", "R2", …')
        return v

    @model_validator(mode="after")
    def _check_fields(self) -> "_Req":
        kind = self.kind  # type: ignore[attr-defined]
        self.derived = _dedupe(canonical_field(kind, n) for n in self.derived)
        self.assumed = _dedupe(canonical_field(kind, n) for n in self.assumed)
        if self.derived and not (self.derivation or "").strip():
            raise ValueError(f"{self.id}: derived is {self.derived} but derivation is empty; explain how they were computed")
        if not self.evidence:
            crit = CRITICAL_FIELDS[kind]
            if not crit or not all(_covers(self.assumed, f) or f in _missing_fields(self) for f in crit):
                raise ValueError(
                    f"{self.id}: evidence is empty; cite the request / answer / drawing entity for its values "
                    "(only a requirement whose critical fields are all assumed or unknown may have no evidence)"
                )
        return self


def _dedupe(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    for i in items:
        if i not in out:
            out.append(i)
    return out


def _check_pos(v: float, name: str) -> None:
    if not (math.isfinite(v) and v > 0):
        raise ValueError(f"{name} must be a positive number of mm")


class RectContour(BaseModel):
    """Axis-aligned rectangle in the XY plane."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["rect"] = "rect"
    center: Vec2 = Field(description="Centre (X, Y), mm")
    size: Vec2 = Field(description="[width along X, length along Y], mm")
    corner_radius: float = Field(default=0.0, description="Radius of the 4 vertical corners, mm (default 0 = sharp)")

    @model_validator(mode="after")
    def _check(self) -> "RectContour":
        _check_pos(self.size[0], "rect size[0]")
        _check_pos(self.size[1], "rect size[1]")
        if self.corner_radius < 0 or self.corner_radius * 2 > min(self.size) + 1e-9:
            raise ValueError("corner_radius must be >= 0 and at most half the shorter side")
        return self


class CircleContour(BaseModel):
    """Circle in the XY plane."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["circle"] = "circle"
    center: Vec2 = Field(description="Centre (X, Y), mm")
    diameter: float = Field(description="Diameter, mm")

    @model_validator(mode="after")
    def _check(self) -> "CircleContour":
        _check_pos(self.diameter, "circle diameter")
        return self


class PolygonContour(BaseModel):
    """Closed straight-sided outline in the XY plane (absolute X, Y points, no repeat of the first point)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["polygon"] = "polygon"
    points: list[Vec2] = Field(min_length=3, max_length=256, description="Vertices (X, Y) in order, mm")

    @model_validator(mode="after")
    def _check(self) -> "PolygonContour":
        if abs(polygon_area(self.points)) < 1e-9:
            raise ValueError("polygon has zero area")
        return self


Contour = Annotated[Union[RectContour, CircleContour, PolygonContour], Field(discriminator="kind")]


class EnvelopeReq(_Req):
    """Overall size (axis-aligned bounding box) of the finished part, and its absolute pose when stated."""

    kind: Literal["envelope"] = "envelope"
    size: tuple[float | None, float | None, float | None] = Field(
        description=(
            "Overall size along world X, Y, Z in mm. null for an axis no source states (never guess: a null or "
            "assumed size asks the user)"
        )
    )
    min: Vec3 | None = Field(
        default=None,
        description=(
            "Lowest corner (X, Y, Z) of the bounding box when the source fixes the absolute position, e.g. "
            "\"origin at the centre of the bottom face\" of a 120×80×15 plate gives [-60, -40, 0]; null when free"
        ),
    )
    max: tuple[float | None, float | None, float | None] | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description=(
            "Upper limit of the overall size along X, Y, Z in mm where a source states only a limit (\"最宽不超过 80\"), "
            "e.g. a smooth loft whose extent follows from its sections; null per axis without one, null when none. An axis "
            "with a limit needs no exact size"
        ),
    )

    @field_validator("size", "max")
    @classmethod
    def _size(cls, v: tuple[float | None, float | None, float | None] | None, info) -> Any:  # type: ignore[no-untyped-def]
        for n, x in zip("xyz", v or ()):
            if x is not None and x != 0:  # zero: a flat surface result's extent (the list decides: _flat_envelopes)
                _check_pos(x, f"{info.field_name}.{n}")
        return v

    def zero_axes(self) -> list[str]:
        """``size.z`` / ``max.x`` …: the axes stated as a zero extent."""
        return [f"{name}.{n}" for name in ("size", "max") for n, x in zip("xyz", getattr(self, name) or ()) if x == 0]

    @model_validator(mode="after")
    def _within(self) -> "EnvelopeReq":
        for n, s, m in zip("xyz", self.size, self.max or (None, None, None)):
            if s is not None and m is not None and s > m:
                raise ValueError(f"{self.id}: size.{n} {s:g} exceeds its limit max.{n} {m:g}")
        return self


class HoleReq(_Req):
    """Round hole(s) of one size drilled along one direction; one entry point per instance."""

    kind: Literal["hole"] = "hole"
    diameter: float = Field(description="Hole diameter in mm (for a tapped hole: the modelled bore, thread goes in thread)")
    direction: Vec3 = Field(
        default=(0.0, 0.0, -1.0),
        description="Drilling direction pointing into the material (default [0, 0, -1] = drilled from the top face down)",
    )
    entries: list[Vec3] = Field(
        description=(
            "Entry point of EVERY instance, world mm: where the drill first meets the part's material, on a free face "
            "of the finished part (never a face covered by material joined to it); top face of a 15 thick plate → "
            "z = 15. \"4×Ø9\" → four points; [] when the positions are unknown (the user is asked)"
        )
    )
    through: bool = Field(
        description=(
            "true = opens at its far end (into air or a cavity); false = blind, flat floor at depth. Unstated: pick "
            "one, list \"through\" in assumed (the user is asked); never default to through"
        )
    )
    depth: float | None = Field(
        default=None,
        description="Blind holes only: mm from the entry along direction to the flat floor; null when through",
    )
    extent: float | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="Through hole cut by a finite tool (a flange / boss / wall only): its length in mm from the entry "
                    "along direction; the bore opens into air or a cavity by then and the material beyond it (a far "
                    "wall) stays. null = through all material ahead",
    )
    counterbore: Counterbore | None = Field(default=None, description="Counterbore at the entry: diameter and depth from the entry, mm")
    countersink: Countersink | None = Field(
        default=None, description="Countersink at the entry: diameter at the surface (mm) and included angle (default 90°)"
    )
    thread: str | None = Field(
        default=None, description='Thread designation of a tapped hole, e.g. "M8" (threads are not modelled as geometry)'
    )

    @model_validator(mode="after")
    def _check(self) -> "HoleReq":
        _check_pos(self.diameter, "diameter")
        if sum(c * c for c in self.direction) < 1e-12:
            raise ValueError("direction must be a non-zero vector")
        if self.through and self.depth is not None:
            raise ValueError(f"{self.id}: through with a depth: a through hole has no floor. Blind: through false + depth; "
                             "through all material ahead: depth null; through only a flange / boss / wall (the material "
                             "beyond stays): extent = that tool length, depth null")
        if self.depth is not None:
            _check_pos(self.depth, "depth")
        if self.extent is not None:
            if not self.through:
                raise ValueError(f"{self.id}: extent is the tool length of a through hole; a blind hole states depth")
            _check_pos(self.extent, "extent")
        if self.counterbore and self.countersink:
            raise ValueError("a hole cannot have both a counterbore and a countersink")
        if self.counterbore:
            if self.counterbore.diameter <= self.diameter:
                raise ValueError("counterbore diameter must exceed the hole diameter")
            if self.depth is not None and self.counterbore.depth >= self.depth:
                raise ValueError("counterbore depth must be smaller than the hole depth")
        if self.countersink and self.countersink.diameter <= self.diameter:
            raise ValueError("countersink diameter must exceed the hole diameter")
        return self


class PocketReq(_Req):
    """A pocket / slot / window cut straight down (−Z) from a face, with a rect / circle / polygon outline."""

    kind: Literal["pocket"] = "pocket"
    contour: Contour = Field(description="Outline of the pocket in the XY plane, world mm")
    entry_z: float = Field(description="Z of the face the pocket is cut into (its open top), mm; the pocket goes down (−Z) from there")
    through: bool = Field(description="true = cut through the part; false = flat floor at entry_z − depth")
    depth: float | None = Field(default=None, description="Depth in mm below entry_z; null when through")

    @model_validator(mode="after")
    def _check(self) -> "PocketReq":
        if self.through and self.depth is not None:
            raise ValueError(f"{self.id}: a through pocket has no depth (set depth to null)")
        if self.depth is not None:
            _check_pos(self.depth, "depth")
        return self


class BandReq(_Req):
    """A Z range in which EVERY horizontal cross-section of the part is exactly outer minus voids.

    Use one band per step of a stepped shaft, sleeve, boss or block. Voids are all openings crossing the whole
    band (a sleeve bore, through holes inside the outline). A blind hole ending inside the range breaks this:
    split the band at its floor instead.
    """

    kind: Literal["band"] = "band"
    z0: float = Field(description="Lower Z of the band, mm")
    z1: float = Field(description="Upper Z of the band (> z0), mm")
    outer: Contour = Field(description="Outer outline of the material cross-section between z0 and z1 (XY, world mm)")
    voids: list[Contour] = Field(
        default_factory=list, description="Openings through the whole band inside outer (bores, through holes), XY, default []"
    )

    @model_validator(mode="after")
    def _check(self) -> "BandReq":
        if not self.z1 > self.z0:
            raise ValueError(f"{self.id}: band needs z0 < z1 (got {self.z0:g} .. {self.z1:g})")
        return self


class NoteReq(_Req):
    """A manufacturing requirement that is not geometry (material, tolerance, roughness, thread, treatment, …)."""

    kind: Literal["note"] = "note"
    category: NoteCategory = Field(description="material | tolerance | roughness | thread | treatment | general")
    text: str = Field(min_length=1, description="The requirement as stated, e.g. \"Q235A\", \"未注公差 GB/T 1804-m\"")
    # generation reliability C (design §6.3): the capability an omitted / simplified feature needs (cad/capabilities.py);
    # left out of the dump while unset, so older lists keep their sha256
    capability: Capability | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="Only on a note recording something the ops leave out or simplify: the capability it needs (text = "
                    "lettering, thread = thread form, coil = helix, knurl, weld_bead, gear_tooth = tooth flanks, casting_detail, "
                    "freeform = freeform surface, other); null on every other note")


# --------------------------------------------------------------------------- #
# W3 geometry library kinds: any plane / axis, line and arc outlines
# --------------------------------------------------------------------------- #

class EllipseApproximation(BaseModel):
    """An approximation of the exact ellipse that the person chose (never a default), with its error bound."""

    model_config = ConfigDict(extra="forbid")
    max_error_mm: float = Field(description="Largest distance of the built outline from the exact ellipse, mm (≤ 1)")

    @model_validator(mode="after")
    def _check(self) -> "EllipseApproximation":
        if not (math.isfinite(self.max_error_mm) and 0 < self.max_error_mm <= 1.0):
            raise ValueError("approximation max_error_mm must be > 0 and at most 1 mm")
        return self


class EllipseContour(BaseModel):
    """An exact ellipse in plane coordinates (u, v): its centre, semi-axes ``a`` (along the rotated u axis) and ``b``,
    and the rotation of the ``a`` axis from u (degrees, counter-clockwise). Checked exactly as the conic (four rational
    quadratic quarters); ``approximation`` only when the person chose one (its bound then replaces the check tolerance
    on loft sections and stations)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["ellipse"] = "ellipse"
    center: Vec2 = Field(description="Centre (u, v), mm")
    semi_axes: Vec2 = Field(description="[a, b]: half the axis lengths, mm (a along the rotated u axis)")
    rotation: float = Field(default=0.0, description="Degrees counter-clockwise from u to the a axis (default 0)")
    approximation: EllipseApproximation | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="null = exact (default); {max_error_mm} only when the person chose an approximation")

    @model_validator(mode="after")
    def _check(self) -> "EllipseContour":
        _check_pos(self.semi_axes[0], "ellipse semi_axes[0]")
        _check_pos(self.semi_axes[1], "ellipse semi_axes[1]")
        if not math.isfinite(self.rotation):
            raise ValueError("ellipse rotation must be a finite angle in degrees")
        return self

    def loop(self) -> list[Seg]:
        """The exact ellipse as four rational quadratic Bezier quarters (:func:`app.cad.sketch.ellipse_loop`, rotated
        and moved: an affine image keeps the weights), counter-clockwise from the end of the ``a`` axis."""
        c, s = math.cos(math.radians(self.rotation)), math.sin(math.radians(self.rotation))
        cu, cv = float(self.center[0]), float(self.center[1])

        def at(p: Sequence[float]) -> tuple[float, float]:
            return (cu + c * p[0] - s * p[1], cv + s * p[0] + c * p[1])

        out = []
        for q in ellipse_loop(float(self.semi_axes[0]), float(self.semi_axes[1])):
            assert q.curve is not None
            poles = [at(p) for p in q.curve.poles]
            out.append(Seg("curve", poles[0], poles[-1], curve=Curve.bezier(poles, 2, weights=q.curve.weights)))
        return out


#: An outline in plane coordinates (u, v): rect / circle / polygon as for pockets and bands, an exact ellipse, or a
#: sketch of lines, arcs and curves ({"kind":"sketch","start":[u,v],"segments":[{"kind":"line","to":[u,v]} |
#: {"kind":"arc","to":[u,v],"center":[u,v],"ccw":true} | {"kind":"bezier","degree":2|3,"ctrl":[[u,v],…],"to":[u,v]} |
#: {"kind":"bspline","degree":2|3,"ctrl":[…],"to":[u,v],"knots":[…]}], "holes": []}). A weighted (rational) Bezier is
#: measured exactly by the section check (``section_check.outline_distances``).
RequirementSketch = SketchProfile
PlaneContour = Annotated[Union[RectContour, CircleContour, PolygonContour, EllipseContour, RequirementSketch],
                         Field(discriminator="kind")]

_PLANE_DESC = ("The plane in world mm: origin, normal and in-plane x_dir (u axis; default by the dominant-axis rule). "
               "Plane coordinates: point = origin + u·x_dir + v·(normal × x_dir) + s·normal")
_SAME = "as for the other kinds"


class _W3Req(_Req):
    """Same fields and rules as every requirement; short schema descriptions (the reply schema is size-limited)."""

    id: str = Field(description=_SAME)
    label: str = Field(min_length=1, description=_SAME)
    evidence: list[Evidence] = Field(default_factory=list, description=_SAME)
    derived: list[str] = Field(default_factory=list, description=_SAME + "; e.g. radii computed from stated diameters")
    derivation: str | None = Field(default=None, description=
        "Cited arithmetic as for other kinds; the entire text is checked. Keep assumed coordinates/radii and their "
        "basis in assumptions / assumptions_append, not derivation; naming them estimated does not exempt them")
    assumed: list[str] = Field(default_factory=list, description=_SAME)


class PrismRoundEdges(BaseModel):
    """Only the outer cap wire of the independent prism, relative to its plane normal."""

    model_config = ConfigDict(extra="forbid")
    group: Literal["top_outer", "bottom_outer"] = Field(
        description="Outer cap edges at s1 (top_outer) or s0 (bottom_outer); excludes void rims")


class PrismEdgeRound(BaseModel):
    model_config = ConfigDict(extra="forbid")
    radius: float = Field(description="Positive finite radius in mm")
    edges: PrismRoundEdges

    @field_validator("radius")
    @classmethod
    def _radius(cls, v: float) -> float:
        _check_pos(v, "edge round radius")
        return v


class PrismReq(_W3Req):
    """Material whose every cross-section parallel to ``plane`` between ``s0`` and ``s1`` (along the plane normal) is
    ``outline`` minus ``voids``: a plate or block of any outline (arcs, a bent bracket's section) in any orientation."""

    kind: Literal["prism"] = "prism"
    plane: Workplane = Field(description=_PLANE_DESC)
    outline: PlaneContour = Field(description="Outer outline in plane coordinates (u, v), mm")
    voids: list[PlaneContour] = Field(default_factory=list, description="Openings through the whole prism inside outline, default []")
    s0: float = Field(default=0.0, description="Start along the plane normal, mm (default 0 = on the plane)")
    s1: float = Field(description="End along the plane normal (> s0), mm")
    edge_rounds: list[PrismEdgeRound] = Field(
        default_factory=list, exclude_if=lambda v: not v,
        description="Sequential outer cap rounds on this independent prism BEFORE fusion with other material. "
                    "Default [] (sharp); unknown radii may be assumed as edge_rounds, retaining sourced outline/s0/s1")

    @model_validator(mode="after")
    def _check(self) -> "PrismReq":
        if not self.s1 > self.s0:
            raise ValueError(f"{self.id}: prism needs s0 < s1 (got {self.s0:g} .. {self.s1:g})")
        return self


class RevolveReq(_W3Req):
    """Material of a section revolved about an axis: shafts, sleeves, rings, cones / tapers, arc transitions, blind
    bottoms, O-rings. ``section`` is drawn in (u = along the axis from axis_origin, v = radius ≥ 0)."""

    kind: Literal["revolve"] = "revolve"
    axis_origin: Vec3 = Field(description="A point on the axis (where u = 0), world mm")
    axis: Vec3 = Field(default=(0.0, 0.0, 1.0), description="Axis direction (u grows along it)")
    ref_dir: Vec3 | None = Field(default=None, description="Radial direction of angle 0 (only for angle < 360)")
    section: RequirementSketch = Field(description="Closed section in (u axial, v radial ≥ 0) mm: lines and arcs")
    angle: float = Field(default=360.0, description="Revolved angle in degrees (default 360)")

    @model_validator(mode="after")
    def _check(self) -> "RevolveReq":
        if sum(c * c for c in self.axis) < 1e-12:
            raise ValueError("axis must be a non-zero vector")
        if not (0.0 < self.angle <= 360.0):
            raise ValueError("angle must be > 0 and <= 360")
        from .sketch import profile_extent

        if profile_extent(self.section, (0.0, -1.0)) > 1e-9:
            raise ValueError(f"{self.id}: the section's radial coordinate v must be >= 0")
        return self


class SweepReq(_W3Req):
    """Material of a section swept along a planar, tangent-continuous line / arc path (bent bars, rails, tubes).
    The section is drawn in (u = left of travel in the path plane, v = plane normal) at the path start."""

    kind: Literal["sweep"] = "sweep"
    plane: Workplane = Field(description="Path plane: " + _PLANE_DESC)
    path: PathSpec = Field(description="Open path in plane coordinates (u, v): start + line / arc segments, tangent continuous")
    section: PlaneContour = Field(description="Section in (u left of travel, v plane normal), mm")


class CutReq(_W3Req):
    """Material removed by an outline cut into a face of any orientation: entering at ``plane`` (origin on the face,
    normal pointing OUT of the material) and going against the normal, through or ``depth`` deep (a flat floor where
    material continues)."""

    kind: Literal["cut"] = "cut"
    plane: Workplane = Field(description="Entry face plane: origin on the face, normal out of the material; " + _PLANE_DESC)
    outline: PlaneContour = Field(description="Outline of the cut in plane coordinates (u, v), mm")
    through: bool = Field(description="true = through all material ahead; false = removed to depth: a flat floor where "
                                      "material continues, open where it reaches a cavity the other requirements leave empty")
    depth: float | None = Field(default=None, description="Depth in mm from the plane against its normal; null when through")

    @model_validator(mode="after")
    def _check(self) -> "CutReq":
        if self.through and self.depth is not None:
            raise ValueError(f"{self.id}: a through cut has no depth (set depth to null)")
        if self.depth is not None:
            _check_pos(self.depth, "depth")
        return self


class ReferenceEdgeWitness(BaseModel):
    """A geometric witness on the independent reference, never an actual edge id."""

    model_config = ConfigDict(extra="forbid")
    point: Vec3 = Field(description="World-mm point at the intended pre-round reference edge, from source datums")
    max_distance: float = Field(description="Finite positive search bound in mm, not a geometry tolerance or radius")
    convexity: Literal["convex", "concave"] = Field(description="Required dihedral sense of the unrounded edge")

    @field_validator("point")
    @classmethod
    def _finite_point(cls, value: Vec3) -> Vec3:
        if not all(math.isfinite(v) for v in value):
            raise ValueError("edge witness point must contain finite coordinates")
        return value

    @field_validator("max_distance")
    @classmethod
    def _finite_search(cls, value: float) -> float:
        _check_pos(value, "edge witness search distance")
        return value


class EdgeRoundReq(_W3Req):
    """A round on the complete independently declared material after fusion/cuts."""

    kind: Literal["edge_round"] = "edge_round"
    radius: float = Field(description="Constant physical round radius in mm; cite, derive or honestly mark assumed")
    witnesses: list[ReferenceEdgeWitness] = Field(
        min_length=1, max_length=16,
        description="One unique non-seam, non-tangent independent reference edge per witness. Resolve all on this "
                    "requirement's pre-round state, then round together. Multiple edge_round requirements execute "
                    "in list order after all complete body unions and removals. No actual op/edge indices")

    @field_validator("radius")
    @classmethod
    def _finite_radius(cls, value: float) -> float:
        _check_pos(value, "final edge round radius")
        return value


class CoilCircle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["circle"] = "circle"
    diameter: float = Field(description="Wire diameter d, mm")

    @model_validator(mode="after")
    def _check(self) -> "CoilCircle":
        _check_pos(self.diameter, "wire diameter")
        return self


class CoilRect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["rect"] = "rect"
    width: float = Field(description="Size across the radius, mm")
    height: float = Field(description="Size along the axis, mm")

    @model_validator(mode="after")
    def _check(self) -> "CoilRect":
        _check_pos(self.width, "section width")
        _check_pos(self.height, "section height")
        return self


CoilWire = Annotated[Union[CoilCircle, CoilRect], Field(discriminator="kind")]


class CoilReq(_W3Req):
    """Material of a coil: a circular or rectangular wire section swept along a helix (compression springs, split lock
    washers). The coil sits on the plane through ``axis_origin`` normal to ``axis`` and rises along +axis; the end
    forms, length formulas and section placement are those of the coil op (app/cad/coil.py)."""

    kind: Literal["coil"] = "coil"
    axis_origin: Vec3 = Field(description="Centre of the coil's seating plane on its axis, world mm")
    axis: Vec3 = Field(default=(0.0, 0.0, 1.0), description="Coil axis (the coil rises along it)")
    mean_diameter: float = Field(description="Mean diameter D of the centre line, mm (= OD - d = ID + d)")
    section: CoilWire = Field(description='{"kind":"circle","diameter":d} | {"kind":"rect","width":across the radius,"height":along the axis}')
    turns: float = Field(description="Total turns (coils), closed end turns included")
    pitch: float | None = Field(default=None, description="Active pitch (centre-line rise per turn), mm; or give length")
    length: float | None = Field(default=None, description="Overall length along the axis (free length / height), mm; or give pitch")
    end_form: Literal["open", "closed", "closed_ground"] = Field(default="open", description="open | closed | closed_ground")
    handedness: Literal["right", "left"] = "right"
    start_angle: float = Field(default=0.0, description="Degrees about the axis where the wire starts (default 0)")

    @model_validator(mode="after")
    def _check(self) -> "CoilReq":
        if sum(c * c for c in self.axis) < 1e-12:
            raise ValueError("axis must be a non-zero vector")
        _check_pos(self.mean_diameter, "mean_diameter")
        _check_pos(self.turns, "turns")
        for name in ("pitch", "length"):
            v = getattr(self, name)
            if v is not None:
                _check_pos(v, name)
        if self.pitch is not None and self.length is not None:
            raise ValueError(f"{self.id}: give pitch or length, not both (the other follows from the end form)")
        if self.pitch is not None or self.length is not None:
            try:
                self.law()
            except ValueError as exc:
                raise ValueError(f"{self.id}: {exc}") from exc
        return self

    def section_size(self) -> tuple[float, float]:
        s = self.section
        return (s.diameter, s.diameter) if isinstance(s, CoilCircle) else (s.width, s.height)

    def law(self) -> Any:
        from .coil import coil_law

        s_rad, s_ax = self.section_size()
        return coil_law(mean_diameter=self.mean_diameter, s_rad=s_rad, s_ax=s_ax, turns=self.turns, pitch=self.pitch,
                        length=self.length, end_form=self.end_form, handedness=self.handedness, start_angle=self.start_angle)


class ContinuitySpec(BaseModel):
    """Continuity a curved body's surface must have across its seams (surface S1): G0 = no gap wider than ``gap_mm``;
    G1 = also no kink sharper than ``angle_deg`` between the two faces' outward normals. Seams through corners of the
    stated outlines (designed sharp edges) are exempt from G1."""

    model_config = ConfigDict(extra="forbid")
    level: Literal["G0", "G1"] = Field(description="G0 (closed, no gaps) or G1 (also tangent across smooth seams)")
    gap_mm: float = Field(default=G0_GAP_MM, description=f"Largest gap along a seam, mm (default {G0_GAP_MM:g})")
    angle_deg: float = Field(default=G1_ANGLE_DEG,
                             description=f"Largest angle between the outward normals across a G1 seam, degrees (default {G1_ANGLE_DEG:g})")

    @model_validator(mode="after")
    def _check(self) -> "ContinuitySpec":
        if not (math.isfinite(self.gap_mm) and 0 < self.gap_mm <= 1.0):
            raise ValueError("continuity gap_mm must be > 0 and at most 1 mm")
        if not (math.isfinite(self.angle_deg) and 0 < self.angle_deg <= 10.0):
            raise ValueError("continuity angle_deg must be > 0 and at most 10 degrees")
        return self


#: mm along the loft axis: the overshoot check's sampled sections are this close around the largest bulge between two
#: neighbours (evenly spaced at most 16 per gap first, then refined: ``surface_body_check.loft_overshoot``).
OVERSHOOT_STEP_MM = 0.5


class LoftSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plane: Workplane = Field(description="Section plane: " + _PLANE_DESC)
    outline: PlaneContour = Field(description="Closed outer outline in plane coordinates (u, v), mm (a sketch with one "
                                              "inner loop is read as outline + inner)")
    inner: PlaneContour | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="Hollow loft (duct, shroud): the inner outline on this plane, inside the outline; every section has "
                    "one or none. The material is the loft through the outlines minus the loft through the inner "
                    "outlines (same ruled / pairing), open at both ends")

    @model_validator(mode="before")
    @classmethod
    def _annular(cls, data: Any) -> Any:
        """K11: an outline sketch with one inner loop is the hollow-loft section (the same material: the loft through
        the outlines minus the loft through the loops), so its loop becomes ``inner``; more loops are refused."""
        outline = data.get("outline") if isinstance(data, dict) else None
        holes = outline.get("holes") if isinstance(outline, dict) else None
        if not isinstance(holes, list) or not holes:
            return data
        if len(holes) > 1 or data.get("inner") is not None:
            raise ValueError("a loft section is one outline with at most one inner loop: a hollow loft states its inner "
                             "outline as the section's inner")
        inner = holes[0]
        if isinstance(inner, dict) and "kind" not in inner:  # a bare loop {start, segments}
            inner = {"kind": "sketch", **inner}
        return {**data, "outline": {**outline, "holes": []}, "inner": inner}


class LoftStation(BaseModel):
    """A cross-section the loft must have between its sections (surface sf-s1): the solid cut by ``plane`` lies within
    ``tolerance`` of ``outline`` both ways (checked, never built: the intermediate shape is the construction's)."""

    model_config = ConfigDict(extra="forbid")
    plane: Workplane = Field(description="Station plane, as for sections")
    outline: PlaneContour = Field(description="Required outline, as for sections")
    tolerance: float | None = Field(default=None, description="mm; null = check tolerance")


class LoftReq(_W3Req):
    """Material lofted through 2–16 closed sections in order (wings, flaps, nose cones, side pods, hulls, ducts): the
    body passes exactly through every section outline, straight between consecutive sections (``ruled``) or smooth; the
    first and last sections are its flat ends. Planes need not be parallel; each section lies wholly on one side of its
    neighbours' planes and the sections do not fold back.

    Surface sf-s1 (each left out of the dump while unset, so older lists keep their sha256): ``pairing`` "ordered" as
    for the loft op (sketch sections with equal segment counts, closed explicitly, all running the same way);
    ``stations`` = required cross-sections between the end sections; ``continuity`` of the side surface (G1 needs a
    smooth loft: a ruled one kinks at every inner section)."""

    kind: Literal["loft"] = "loft"
    sections: list[LoftSection] = Field(min_length=2, max_length=16, description="Sections in order along the body")
    ruled: bool = Field(default=False, description="true = straight between sections; false = smooth (default)")
    pairing: Literal["ordered"] | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description='"ordered": segment i of every sketch section forms side face i; null = automatic')
    interpolation: Literal["native", "bounded_c1"] = Field(
        default="native", exclude_if=lambda v: v == "native",
        description="native: existing OCCT interpolation (default). bounded_c1: linear axial coordinate and shared "
        "cubic smoothstep transverse interpolation, zero transverse slopes at each section; ruled=false, "
        "parallel cooriented frames/same x_dir, increasing offsets, matching segment topology/Bezier spans/degrees/"
        "positive weights. Circle/rect/polygon boundary order is deterministic; sketch closure is explicit. The "
        "reference uses this same declared mode and intrinsically ordered correspondence. Common-frame bounds do not "
        "promise a world-axis box, G2, or no self-intersection.")
    stations: list[LoftStation] = Field(default_factory=list, max_length=16, exclude_if=lambda v: not v,
                                        description="Required cross-sections between the sections, default []")
    continuity: ContinuitySpec | None = Field(default=None, exclude_if=lambda v: v is None,
                                              description="Surface continuity, default null")
    overshoot_mm: float | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="Smooth loft through parallel sections: the largest bulge allowed beyond the larger of the two "
                    "neighbouring sections / stations, mm, checked on sections between them (refined to "
                    f"≤ {OVERSHOOT_STEP_MM:g} mm apart around the largest bulge); null = not checked (default)")

    @model_validator(mode="after")
    def _check(self) -> "LoftReq":
        lay = self.layout()
        if any(s.inner is not None for s in self.sections):  # K11: a hollow loft is stated whole, never dropped
            if any(s.inner is None for s in self.sections):
                raise ValueError(f"{self.id}: a hollow loft states an inner outline on every section (or on none)")
            if self.interpolation == "bounded_c1" or self.stations or self.overshoot_mm is not None:
                raise ValueError(f"{self.id}: a hollow loft (inner outlines) is a native loft without stations or "
                                 "overshoot_mm; state those on a solid loft")
            from .sketch import check_holes

            for i, (sec, inner) in enumerate(zip(lay.sections, self.inner_layout().sections)):
                try:
                    check_holes(sec.loop, [inner.loop])
                except ValueError as exc:
                    raise ValueError(f"{self.id}: loft section {i + 1} inner outline: {exc}") from exc
        if self.ruled and self.continuity is not None and self.continuity.level == "G1":
            raise ValueError(f"{self.id}: a ruled loft kinks at every inner section; G1 continuity needs a smooth loft")
        if self.overshoot_mm is not None:
            if not (math.isfinite(self.overshoot_mm) and 0 < self.overshoot_mm <= 10.0):
                raise ValueError(f"{self.id}: overshoot_mm must be > 0 and at most 10 mm")
            if self.ruled:
                raise ValueError(f"{self.id}: a ruled loft is straight between its sections; overshoot_mm is for smooth lofts")
            n = lay.sections[0].frame.z
            if any(abs(dot3(p.frame().z, n)) < 1 - 1e-9 for p in (*(s.plane for s in self.sections), *(st.plane for st in self.stations))):
                raise ValueError(f"{self.id}: overshoot_mm is checked between parallel sections and stations")
        caps = ((lay.sections[0].frame.origin, lay.start_out), (lay.sections[-1].frame.origin, lay.end_out))
        for i, st in enumerate(self.stations):
            where = f"{self.id}: loft station {i + 1}"
            if st.tolerance is not None and not (math.isfinite(st.tolerance) and 0 < st.tolerance <= 10.0):
                raise ValueError(f"{where}: tolerance must be > 0 and at most 10 mm")
            outer, holes = contour_loops(st.outline)
            if holes:
                raise ValueError(f"{where} is one closed outline without holes")
            f = st.plane.frame()
            for o, out in caps:  # every outline point strictly inside both end caps
                base = dot3((f.origin[0] - o[0], f.origin[1] - o[1], f.origin[2] - o[2]), out)
                if base + loop_support(outer, (dot3(f.x, out), dot3(f.y, out))) > -LOFT_GAP:
                    raise ValueError(f"{where} reaches beyond an end section of the loft; a station lies between them")
        return self

    def layout(self) -> Any:
        """The validated, oriented sections (:func:`app.cad.sketch.loft_layout`)."""
        return self._layout([s.outline for s in self.sections], "loft section")

    def inner_layout(self) -> Any:
        """A hollow loft's inner sections, validated and oriented as :meth:`layout` (the inner outlines)."""
        return self._layout([s.inner for s in self.sections], "loft inner section")

    def _layout(self, outlines: Sequence[Any], what: str) -> Any:
        if self.interpolation == "bounded_c1" and self.ruled:
            raise ValueError(f"{self.id}: bounded_c1 requires ruled=false; its correspondence is intrinsically ordered")
        loops = []
        for i, (s, outline) in enumerate(zip(self.sections, outlines)):
            try:
                if ((self.pairing == "ordered" or self.interpolation == "bounded_c1")
                        and (self.interpolation == "native" or outline.kind == "sketch")):
                    outer = ordered_section_loop(outline, f"{what} {i + 1}")
                else:
                    outer, holes = contour_loops(outline)
                    if holes:
                        raise ValueError(f"{what} {i + 1}: one closed outline without inner loops")
            except ValueError as exc:
                raise ValueError(f"{self.id}: {exc}") from exc
            loops.append((s.plane.frame(), outer))
        try:
            lay = loft_layout(loops, ordered=self.pairing == "ordered" or self.interpolation == "bounded_c1")
            if self.interpolation == "bounded_c1":
                from .bounded_loft import bounded_sections
                bounded_sections(lay)
            return lay
        except ValueError as exc:
            raise ValueError(f"{self.id}: {exc}") from exc


class SpaceSweepReq(_W3Req):
    """Material of a section swept along a 3D path of line / Bezier / B-spline segments (surface S1: handles, bent tubes,
    rails). The section is drawn in (u, v) of the section frame with (0, 0) on the path; the frame at arc length s has
    z = the path tangent and the u axis of the frame law: ``parallel`` (rotation-minimizing, from x_dir projected onto
    the start's normal plane) or ``fixed`` (x_dir projected onto every normal plane), turned by twist · s / L degrees
    about the tangent (app/cad/space_path.py). The ends are flat, normal to the path."""

    kind: Literal["space_sweep"] = "space_sweep"
    path: SpacePath = Field(description='{"start":[x,y,z],"segments":[{"kind":"line","to":[x,y,z]} | {"kind":"bezier","degree":2|3,'
                                        '"ctrl":[[x,y,z],…],"to":[x,y,z]} | {"kind":"bspline","degree":2|3,"ctrl":[…],"to":[x,y,z],'
                                        '"knots":[…]}]}, world mm, tangent continuous')
    section: PlaneContour = Field(description="Section in (u, v) of the section frame, (0, 0) on the path; one outline, no holes")
    frame: Literal["parallel", "fixed"] = Field(description="parallel = no turn about the path (rotation-minimizing); fixed = u "
                                                            "follows x_dir")
    x_dir: Vec3 = Field(description="parallel: the u axis at the start (projected across the path); fixed: the reference direction")
    twist: float = Field(default=0.0, description="Degrees the section turns about the travel direction over the whole path "
                                                  "(right-handed, linear in arc length; default 0)")
    continuity: ContinuitySpec | None = Field(default=None, description="Seam continuity the surface must have, or null")

    @model_validator(mode="after")
    def _check(self) -> "SpaceSweepReq":
        outer, holes = contour_loops(self.section)
        try:
            if holes:
                raise FieldError(("section",), "the space sweep section is one closed outline without holes")
            check_sweep(FrameLaw(self.path, self.frame, self.x_dir, self.twist), outer)
        except FieldError as exc:  # a rule of one field (section, x_dir, twist): reported on it
            raise exc.at(self, f"{self.id}: ") from exc
        except ValueError as exc:
            raise ValueError(f"{self.id}: {exc}") from exc
        return self


class TextReq(_W3Req):
    """One line of lettering on a face (generation reliability M): raised (``depth`` > 0, standing on ``plane`` along its
    normal) or engraved (``depth`` < 0, cut into it), font size ``height``, the text block centred at ``at`` and turned
    ``rotation`` degrees; the glyphs are those of the text op (app/cad/text_geometry.py, same font choice)."""

    kind: Literal["text"] = "text"
    plane: Workplane = Field(description="The face the letters stand on / are cut into: origin on it, normal out of the material; "
                                         + _PLANE_DESC)
    text: str = Field(min_length=1, description="The line of text exactly as stated")
    height: float = Field(description="Character (font) height, mm")
    depth: float = Field(description="Raised height (> 0) or engraved depth (< 0), mm")
    at: Vec2 = Field(default=(0.0, 0.0), description="Centre of the text block in plane coordinates (u, v), mm")
    rotation: float = Field(default=0.0, description="Degrees counter-clockwise from u, seen from the normal (default 0)")
    font: str | None = Field(default=None, description="Font the source names, else null")

    @model_validator(mode="after")
    def _check(self) -> "TextReq":
        if not self.text.strip() or any(ord(c) < 32 for c in self.text):
            raise ValueError(f"{self.id}: text is one visible line (one requirement per line)")
        _check_pos(self.height, "height")
        if not (math.isfinite(self.depth) and abs(self.depth) > 0):
            raise ValueError(f"{self.id}: depth must be > 0 (raised) or < 0 (engraved)")
        return self


#: Requirement kinds whose surface can be the outer skin of a wall.
WALL_BODY_KINDS = ("prism", "revolve", "sweep", "loft", "space_sweep")


class WallFace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plane: Workplane = Field(description="Plane of one flat face of the body (normal out of the material): " + _PLANE_DESC)
    thickness: float = Field(description="Wall thickness behind that face, mm (e.g. a 3 mm bottom)")


class WallReq(_W3Req):
    """The body requirement ``body`` is hollow (surface S1): its surface is the outer skin, the material behind it is a
    wall ``thickness`` thick measured to the corresponding inner wall (``faces`` override it behind flat faces), the
    body's flat faces on the ``open`` planes are removed (the cavity opens there), and inside the walls is one cavity
    (sealed only when nothing is open)."""

    kind: Literal["wall"] = "wall"
    body: str = Field(description="Id of the loft / revolve / prism / sweep / space_sweep requirement whose surface is the outer skin")
    thickness: float = Field(description="Nominal wall thickness t_nom, mm, from each outer-skin point to the inner wall")
    min_thickness: float | None = Field(default=None, description="Least acceptable wall t_min, mm (default t_nom − the linear tolerance)")
    open: list[Workplane] = Field(default_factory=list, max_length=6,
                                  description="Planes of the body's flat faces that are removed (normal out of the material); [] = closed")
    faces: list[WallFace] = Field(default_factory=list, max_length=6, description="Local walls behind flat faces of the body, default []")
    detect: float = Field(default=DETECT_MM, description="Thin spots at least this wide (mm) are guaranteed to be sampled")

    @model_validator(mode="after")
    def _check(self) -> "WallReq":
        _check_pos(self.thickness, "thickness")
        if self.min_thickness is not None:
            _check_pos(self.min_thickness, "min_thickness")
            if self.min_thickness > self.thickness:
                raise ValueError(f"{self.id}: min_thickness {self.min_thickness:g} exceeds the thickness {self.thickness:g}")
        _check_pos(self.detect, "detect")  # the sample count grows as 1/detect²: the check budget reports unknown, never a pass
        for i, f in enumerate(self.faces):
            _check_pos(f.thickness, f"faces[{i}].thickness")
            if any(_same_plane(f.plane, o) for o in self.open):
                raise ValueError(f"{self.id}: faces[{i}] lies on an open plane; an open face has no wall")
            if any(_same_plane(f.plane, g.plane) for g in self.faces[:i]):
                raise ValueError(f"{self.id}: faces[{i}] lies on the plane of an earlier faces entry; a face has one wall")
        return self


def _same_plane(a: Workplane, b: Workplane, tol: float = 1e-6) -> bool:
    fa, fb = a.frame(), b.frame()
    d = tuple(fb.origin[k] - fa.origin[k] for k in range(3))
    return sum(x * y for x, y in zip(fa.z, fb.z)) >= 1 - 1e-9 and abs(sum(x * y for x, y in zip(d, fa.z))) <= tol


# --------------------------------------------------------------------------- #
# Surface results (task 11-05-surface-body-lifecycle, parent design §4.4)
# --------------------------------------------------------------------------- #

SurfaceFaceType = Literal["plane", "cylinder", "cone", "sphere", "torus", "freeform"]


class SurfaceOutline(BaseModel):
    """A closed planar boundary curve: the outer loop of an outline on a plane."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["outline"] = "outline"
    plane: Workplane = Field(description="The curve's plane: " + _PLANE_DESC)
    outline: PlaneContour = Field(description="The closed curve in plane coordinates (u, v), mm")


class SpaceChain(BaseModel):
    """A chain of line / Bezier / B-spline segments in space, each from where the previous ended: open, or closed (the
    last ends on ``start``: a fill's whole boundary), corners allowed."""

    model_config = ConfigDict(extra="forbid")
    start: Vec3
    segments: list[SpaceSegment] = Field(min_length=1, max_length=SPACE_PATH_MAX_SEGMENTS)

    @model_validator(mode="after")
    def _check(self) -> "SpaceChain":
        self.curves()
        return self

    def curves(self) -> list[Curve]:
        return space_chain(self.start, self.segments, "boundary segment")

    def geometry(self) -> SimpleNamespace:
        """``.curves`` (the shape of ``SpacePath.geometry()`` that the surface check samples)."""
        return SimpleNamespace(curves=self.curves())


class SurfacePath(BaseModel):
    """A boundary curve in space: a chain of line / Bezier / B-spline segments, open or closed, corners allowed."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["path"] = "path"
    path: SpaceChain = Field(description='{"start": [x, y, z], "segments": [{"kind": "line", "to": [x, y, z]}, …]} '
                                         "(bezier / bspline as for space_sweep), world mm; open, or closed back to start")


SurfaceBoundary = Annotated[Union[SurfaceOutline, SurfacePath], Field(discriminator="kind")]


class SurfaceTarget(BaseModel):
    """The analytic surface every face lies on (world mm): ``plane`` through origin with normal ``axis``; ``cylinder``
    of ``radius`` about the axis through origin; ``cone`` about that axis with ``radius`` at origin, growing by
    tan(``half_angle``) per mm along the axis; ``sphere`` of ``radius`` about origin."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["plane", "cylinder", "cone", "sphere"]
    origin: Vec3 = Field(description="Plane point / axis point / sphere centre, world mm")
    axis: Vec3 = Field(default=(0.0, 0.0, 1.0), description="Plane normal / cylinder or cone axis")
    radius: float | None = Field(default=None, description="mm (cylinder, sphere; cone: at origin); null for a plane")
    half_angle: float | None = Field(default=None, description="Cone only: degrees between the axis and the side")

    @model_validator(mode="after")
    def _check(self) -> "SurfaceTarget":
        if sum(c * c for c in self.axis) < 1e-12:
            raise ValueError("target axis must be a non-zero vector")
        if self.kind == "plane" and (self.radius is not None or self.half_angle is not None):
            raise ValueError("a plane target has no radius or half_angle")
        if self.kind in ("cylinder", "sphere"):
            if self.half_angle is not None:
                raise ValueError(f"a {self.kind} target has no half_angle")
            _check_pos(self.radius if self.radius is not None else math.nan, f"{self.kind} target radius")
        if self.kind == "cone":
            if self.radius is None or not (math.isfinite(self.radius) and self.radius >= 0):
                raise ValueError("a cone target needs its radius at origin (>= 0)")
            if self.half_angle is None or not (math.isfinite(self.half_angle) and 0 < abs(self.half_angle) < 90):
                raise ValueError("a cone target needs a half_angle strictly between 0 and 90 degrees (signed)")
        return self

    def distance(self, p: Sequence[float]) -> float:
        """Distance of a world point from the target surface (a cone: from its full double-napped side line)."""
        n = math.sqrt(sum(c * c for c in self.axis))
        a = [c / n for c in self.axis]
        d = [p[k] - self.origin[k] for k in range(3)]
        h = sum(x * y for x, y in zip(d, a))
        if self.kind == "plane":
            return abs(h)
        if self.kind == "sphere":
            return abs(math.sqrt(sum(x * x for x in d)) - float(self.radius or 0.0))
        rho = math.sqrt(max(0.0, sum(x * x for x in d) - h * h))
        if self.kind == "cylinder":
            return abs(rho - float(self.radius or 0.0))
        t = math.radians(float(self.half_angle or 0.0))
        return abs(rho - float(self.radius or 0.0) - h * math.tan(t)) * math.cos(t)


class SurfaceReq(_W3Req):
    """A surface result: faces / open shells with nothing capped (``open``), or faces sewn into one closed solid
    (``solid``). Checked on the exported STEP: face validity, count and type, free-edge loops (``openings``), boundary
    curves on free edges, area, deviation from ``target``, continuity across edges shared by two faces; a sewn solid:
    closed shell, sewing gap, volume. Zero thickness: never a thin solid or capped body."""

    kind: Literal["surface"] = "surface"
    result: Literal["open", "solid"] = Field(default="open", description='"open": faces / open shells (default); "solid": sewn into one closed solid')
    faces: int | None = Field(default=None, description="Number of faces, null = any")
    face_type: SurfaceFaceType | None = Field(default=None, description="Surface type of every face, null = any")
    area: float | None = Field(default=None, description="Total face area, mm², null = not stated")
    openings: int | None = Field(default=None, description="open: free-edge loops (a patch 1, an open tube 2; 0: faces sewn "
                                 "into a closed shell, no solid), null = at least one")
    boundaries: list[SurfaceBoundary] = Field(default_factory=list, max_length=16,
                                              description="open: curves that each lie on a free edge, default []")
    target: SurfaceTarget | None = Field(default=None, description="Analytic surface the faces lie on, null = none")
    continuity: ContinuitySpec | None = Field(default=None, description="G0 / G1 across edges shared by two faces, null = none")
    gap_mm: float = Field(default=0.01, description="solid: largest sewing gap (edge / vertex tolerance), mm")
    volume: float | None = Field(default=None, description="solid: enclosed volume, mm³, null = not stated")
    tolerance: float | None = Field(default=None, description="mm for boundaries / target; null = check tolerance")

    @model_validator(mode="after")
    def _check(self) -> "SurfaceReq":
        if self.faces is not None and self.faces < 1:
            raise ValueError(f"{self.id}: faces must be at least 1")
        for name in ("area", "volume", "tolerance"):
            if (v := getattr(self, name)) is not None:
                _check_pos(v, name)
        if not (math.isfinite(self.gap_mm) and 0 < self.gap_mm <= 1.0):
            raise ValueError(f"{self.id}: gap_mm must be > 0 and at most 1 mm")
        if self.result == "open":
            if self.volume is not None:
                raise ValueError(f"{self.id}: an open surface encloses no volume (volume is for result solid)")
            if self.openings is not None and self.openings < 0:
                raise ValueError(f"{self.id}: openings counts free-edge loops (0: a closed shell of faces)")
        else:
            if self.openings not in (None, 0) or self.boundaries:
                raise ValueError(f"{self.id}: a sewn solid has no opening or free boundary")
        for i, b in enumerate(self.boundaries):
            if b.kind == "outline" and contour_loops(b.outline)[1]:
                raise ValueError(f"{self.id}: boundaries[{i}] is one closed curve without inner loops")
        return self


Requirement = Annotated[Union[EnvelopeReq, HoleReq, PocketReq, BandReq, NoteReq, PrismReq, RevolveReq, SweepReq, CutReq, CoilReq,
                              TextReq, LoftReq, SpaceSweepReq, WallReq, EdgeRoundReq, SurfaceReq],
                        Field(discriminator="kind")]
#: Kinds that state positive material (a body); every other geometric kind refines or removes it.
BODY_KINDS = ("band", "prism", "revolve", "sweep", "coil", "loft", "space_sweep")
GEOMETRIC_KINDS = ("envelope", "hole", "pocket", "band", "prism", "revolve", "sweep", "cut", "coil", "text", "loft",
                   "space_sweep", "wall", "edge_round", "surface")
FINISH_KINDS = ("edge_round",)
W3_KINDS = ("prism", "revolve", "sweep", "cut", "coil", "text", "loft", "space_sweep", "wall")


def _unique_ids(reqs: list[Any]) -> list[Any]:
    seen: set[str] = set()
    for r in reqs:
        if r.id in seen:
            raise ValueError(f"duplicate requirement id {r.id}")
        seen.add(r.id)
    return reqs


def _wall_bodies(reqs: list[Any]) -> list[Any]:
    """Every wall names a body requirement of the list, one wall per body."""
    kinds = {r.id: r.kind for r in reqs}
    walled: set[str] = set()
    for r in reqs:
        if r.kind != "wall":
            continue
        if kinds.get(r.body) not in WALL_BODY_KINDS:
            raise ValueError(f"{r.id}: wall body {r.body!r} must name a {' / '.join(WALL_BODY_KINDS)} requirement of the list")
        if r.body in walled:
            raise ValueError(f"{r.id}: {r.body} already has a wall (one wall per body)")
        walled.add(r.body)
    return reqs


def _flat_envelopes(reqs: list[Any]) -> list[Any]:
    """A zero envelope extent (a face at Z = 0) states a flat surface result: allowed only in a list with an open
    ``surface`` requirement; every other envelope extent is positive, as before."""
    if not any(r.kind == "surface" and r.result == "open" for r in reqs):
        for r in reqs:
            if r.kind == "envelope" and (axes := r.zero_axes()):
                raise ValueError(f"{r.id}: {axes[0]} must be a positive number of mm (0 only for a flat surface result, "
                                 "stated with its open surface requirement in the same list)")
    return reqs


Requirements = Annotated[list[Requirement], AfterValidator(_unique_ids), AfterValidator(_wall_bodies),
                         AfterValidator(_flat_envelopes)]
"""Type to embed in reply models (``list[Requirement]`` with unique ids)."""

RequirementList: TypeAdapter[list[Any]] = TypeAdapter(Requirements)


class RequirementsDoc(BaseModel):
    """Structured-output root for a requirement list alone."""

    model_config = ConfigDict(extra="forbid")
    requirements: Requirements = Field(
        description=(
            "Every checkable requirement the sources state: one envelope, the holes / pockets / bands, and notes. "
            "Cite evidence; list derived and assumed fields honestly"
        )
    )


def requirements_json_schema() -> dict[str, Any]:
    """JSON schema (object root) for structured output of a requirement list."""
    return RequirementsDoc.model_json_schema()


def parse_requirements(data: Sequence[Any]) -> list[Any]:
    """Validate a list of requirement dicts / models into models."""
    return RequirementList.validate_python([r.model_dump() if isinstance(r, BaseModel) else r for r in data])


def requirements_sha256(reqs: Sequence[Any]) -> str:
    """sha256 of the canonical JSON of the (validated) list."""
    dumped = RequirementList.dump_python(parse_requirements(reqs), mode="json")
    return hashlib.sha256(canonical_json(dumped).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Geometry helpers for contours (pure Python; also used by the checker)
# --------------------------------------------------------------------------- #


def polygon_area(points: Sequence[Sequence[float]]) -> float:
    """Signed area (counter-clockwise positive)."""
    n = len(points)
    return 0.5 * sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n))


def contour_area(c: Any) -> float:
    if isinstance(c, RectContour):
        w, h = c.size
        return w * h - (4.0 - math.pi) * c.corner_radius**2
    if isinstance(c, CircleContour):
        return math.pi * c.diameter**2 / 4.0
    if isinstance(c, EllipseContour):
        return math.pi * c.semi_axes[0] * c.semi_axes[1]
    return abs(polygon_area(c.points))


def contour_perimeter(c: Any) -> float:
    if isinstance(c, RectContour):
        w, h = c.size
        return 2.0 * (w + h) - 8.0 * c.corner_radius + 2.0 * math.pi * c.corner_radius
    if isinstance(c, CircleContour):
        return math.pi * c.diameter
    if isinstance(c, EllipseContour):
        return loop_length(c.loop())
    pts = c.points
    return sum(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))


def _shift(segs: list[Seg], c: Sequence[float]) -> list[Seg]:
    if abs(c[0]) < 1e-15 and abs(c[1]) < 1e-15:
        return segs
    out = []
    for s in segs:
        ctr = None if s.center is None else (s.center[0] + c[0], s.center[1] + c[1])
        out.append(Seg(s.kind, (s.p0[0] + c[0], s.p0[1] + c[1]), (s.p1[0] + c[0], s.p1[1] + c[1]), ctr, s.radius, s.a0, s.sweep))
    return out


def contour_loops(c: Any) -> tuple[list[Seg], list[list[Seg]]]:
    """(outer, holes) of a requirement contour in its plane coordinates."""
    if isinstance(c, SketchProfile):
        return c.loops()
    if isinstance(c, RectContour):
        outer, _ = profile_loops(SimpleNamespace(kind="rect", width=c.size[0], length=c.size[1], corner_radius=c.corner_radius))
        return _shift(outer, c.center), []
    if isinstance(c, CircleContour):
        r = c.diameter / 2.0
        return [Seg("arc", (c.center[0] + r, c.center[1]), (c.center[0] + r, c.center[1]), (c.center[0], c.center[1]), r, 0.0,
                    2 * math.pi)], []
    if isinstance(c, EllipseContour):
        return c.loop(), []
    assert isinstance(c, PolygonContour)
    outer, _ = profile_loops(SimpleNamespace(kind="polygon", points=c.points))
    return outer, []


def contour_allowance(c: Any) -> float:
    """The error bound of an approximation the person chose for this contour (an ellipse's), else 0."""
    approx = getattr(c, "approximation", None)
    return float(approx.max_error_mm) if approx is not None else 0.0


def contour_centroid(c: Any) -> tuple[float, float]:
    if isinstance(c, (RectContour, CircleContour, EllipseContour)):
        return (float(c.center[0]), float(c.center[1]))
    pts = c.points
    a = polygon_area(pts)
    n = len(pts)
    cx = sum((pts[i][0] + pts[(i + 1) % n][0]) * (pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]) for i in range(n))
    cy = sum((pts[i][1] + pts[(i + 1) % n][1]) * (pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]) for i in range(n))
    return (cx / (6.0 * a), cy / (6.0 * a))


# --------------------------------------------------------------------------- #
# Critical gate
# --------------------------------------------------------------------------- #


class CriticalGap(BaseModel):
    """A critical field the user must answer before anything is built."""

    requirement_id: str
    kind: RequirementKind
    label: str
    field: str
    reason: Literal["missing", "assumed"]


def _missing_fields(req: Any) -> set[str]:
    out: set[str] = set()
    if req.kind == "envelope":  # an axis is stated by its exact size or by a limit
        out |= {f"size.{n}" for n, v, m in zip("xyz", req.size, req.max or (None, None, None)) if v is None and m is None}
    elif req.kind == "hole":
        if not req.entries:
            out.add("entries")
        if not req.through and req.depth is None:
            out.add("through/depth")
    elif req.kind in ("pocket", "cut"):
        if not req.through and req.depth is None:
            out.add("through/depth")
    elif req.kind == "coil":
        if req.pitch is None and req.length is None:
            out.add("pitch/length")
    return out


def gate(reqs: Sequence[Any]) -> list[CriticalGap]:
    """Critical fields that are missing or assumed, in list order."""
    gaps: list[CriticalGap] = []
    for req in reqs:
        missing = _missing_fields(req)
        for f in CRITICAL_FIELDS[req.kind]:
            reason: Literal["missing", "assumed"] | None = None
            if f in missing:
                reason = "missing"
            elif _covers(req.assumed, f):
                reason = "assumed"
            if reason:
                gaps.append(CriticalGap(requirement_id=req.id, kind=req.kind, label=req.label, field=f, reason=reason))
    return gaps


_QUESTIONS: dict[tuple[str, str], tuple[str, str]] = {
    ("envelope", "size.x"): ("零件沿 X 方向的总尺寸是多少（mm）？", "what is the overall size of the part along X (mm)?"),
    ("envelope", "size.y"): ("零件沿 Y 方向的总尺寸是多少（mm）？", "what is the overall size of the part along Y (mm)?"),
    ("envelope", "size.z"): ("零件沿 Z 方向的总尺寸（高度/厚度）是多少（mm）？", "what is the overall size (height / thickness) of the part along Z (mm)?"),
    ("hole", "diameter"): ("孔的直径是多少（mm）？", "what is the hole diameter (mm)?"),
    ("hole", "entries"): ("每个孔的中心位置在哪里（相对哪个基准，mm）？", "where is the centre of each hole (mm, from which datum)?"),
    ("hole", "through/depth"): (
        "这个孔是通孔还是盲孔？如果是盲孔，从孔口起算的深度是多少（mm）？",
        "is this hole through or blind? If blind, how deep is it from the entry (mm)?",
    ),
    ("pocket", "contour"): ("这个槽/型腔的轮廓尺寸和位置是多少（mm）？", "what are the outline size and position of this pocket (mm)?"),
    ("pocket", "through/depth"): (
        "这个槽/型腔是贯穿的还是有底的？如果有底，深度是多少（mm）？",
        "does this pocket go through, or does it have a floor? If it has a floor, how deep is it (mm)?",
    ),
    ("band", "z0"): ("这一段从哪个高度开始（Z，mm）？", "at which height (Z, mm) does this section start?"),
    ("band", "z1"): ("这一段到哪个高度结束（Z，mm）？", "at which height (Z, mm) does this section end?"),
    ("band", "outer"): ("这一段的外轮廓形状和尺寸是多少（mm）？", "what are the outer shape and size of this section (mm)?"),
    ("prism", "outline"): ("这段型材/板的截面轮廓（含圆弧）尺寸和位置是多少（mm）？",
                           "what are the outline (with any arcs) and position of this profile / plate (mm)?"),
    ("prism", "s1"): ("这段型材/板沿法向的长度或厚度是多少（mm）？", "how long / thick is this profile along its normal (mm)?"),
    ("revolve", "section"): ("回转件的截面（各段轴向位置、直径、锥度与圆角）是多少（mm）？",
                             "what is the turned section (axial positions, diameters, tapers and radii, mm)?"),
    ("sweep", "path"): ("扫掠路径（直线段和圆弧半径）是多少（mm）？", "what is the sweep path (straight lengths and arc radii, mm)?"),
    ("sweep", "section"): ("扫掠截面的形状和尺寸是多少（mm）？", "what are the shape and size of the swept section (mm)?"),
    ("coil", "mean_diameter"): ("弹簧的中径（或外径 / 内径）是多少（mm）？", "what is the coil's mean diameter (or its outer / inner diameter, mm)?"),
    ("coil", "section"): ("弹簧丝的截面（线径或矩形截面尺寸）是多少（mm）？", "what is the wire section (wire diameter or rectangle size, mm)?"),
    ("coil", "turns"): ("弹簧的总圈数（含支承圈）是多少？", "how many turns does the coil have in total (end turns included)?"),
    ("coil", "pitch/length"): ("弹簧的节距或自由高度是多少（mm）？", "what is the coil's pitch or free length (mm)?"),
    ("cut", "outline"): ("这个切口/槽的轮廓尺寸和位置是多少（mm）？", "what are the outline size and position of this cut (mm)?"),
    ("cut", "through/depth"): ("这个切口是贯穿的还是有底的？如果有底，深度是多少（mm）？",
                               "does this cut go through, or does it have a floor? If it has a floor, how deep is it (mm)?"),
    ("text", "text"): ("这一行文字的内容是什么？", "what does this line of text say?"),
    ("text", "depth"): ("文字是凸起还是刻入？凸起高度或刻入深度是多少（mm）？",
                        "are the letters raised or engraved, and how high / deep (mm)?"),
    ("loft", "sections"): ("放样体各截面的位置、平面和轮廓尺寸是多少（mm）？",
                           "where are the loft's sections, on which planes, and what are their outlines (mm)?"),
    ("space_sweep", "path"): ("空间扫掠路径的起点和各段（直线终点、Bezier / B 样条控制点）是多少（mm）？",
                              "what is the 3D sweep path: its start and every segment's end / control points (mm)?"),
    ("space_sweep", "section"): ("扫掠截面的形状和尺寸是多少（mm）？", "what are the shape and size of the swept section (mm)?"),
    ("surface", "result"): ("这个曲面结果是开放的面（不封口、零厚度）还是缝合成封闭实体？",
                            "is this surface result open faces (no caps, zero thickness) or sewn into one closed solid?"),
    ("wall", "thickness"): ("空心件的壁厚是多少（mm）？哪些面开口、底部等局部壁厚是多少？",
                            "how thick is the hollow body's wall (mm), which faces are open, and how thick are local walls such as the bottom?"),
}


def default_question(gap: CriticalGap, lang: Literal["zh", "en"] = "zh") -> str:
    """Server-generated question naming the gap's requirement and field."""
    zh, en = _QUESTIONS.get((gap.kind, gap.field), (f"请确认 {gap.field}。", f"please confirm {gap.field}."))
    if lang == "zh":
        return f"{gap.requirement_id}（{gap.label}）：{zh}"
    return f"{gap.requirement_id} ({gap.label}): {en}"


# --------------------------------------------------------------------------- #
# Grounding
# --------------------------------------------------------------------------- #

_DIAMETER_SIGNS = "øØφΦϕ⌀∅"
_TIMES_SIGNS = "×✕✖╳*"
_MINUS_SIGNS = "−–—"
_NUMBER_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)")
_DXF_CODES = (("%%c", "ø"), ("%%d", "°"), ("%%p", "±"))
# A number that counts instances, not a size: "4×Ø9", "4-Ø9", "4 x M8", "4 holes", "4 个" (normalised text), or one
# introduced as a count: "孔数 4", "数量 4", "个数 4", "qty 4", "quantity 4", "number of holes 4". "处" is no count
# marker ("在 X=30 处" is a place). A count is never a diameter; it makes no position claim.
_COUNT_AFTER = re.compile(r"\s*(?:[x-]\s*(?=ø|m\d)|(?:个|places?\b|holes?\b|pcs\b))")
_COUNT_BEFORE = re.compile(r"(?:孔数|数量|个数|(?<![a-z])(?:(?P<word>qty\.?|quantity)|number of holes))\s*(?:为|是|共|=|:|of)?\s*$")
# A number written as a radius: "R10", "SR10", "R=10", "半径 10", "radius 10". A radius is never a diameter; it makes no
# position claim (an R number may be a coordinate: a bolt-circle hole on an axis, a disc's min = −R).
_RADIUS_BEFORE = re.compile(r"(?:(?<![a-z])s?r|(?P<word>半径|radius))\s*(?:为|是|of|=|:)?\s*$")
# A number written as a diameter in words: "直径 60", "直径为 60", "diameter 60", "dia. 9" (the Ø sign: ``_Tok.callout``).
_DIAMETER_BEFORE = re.compile(r"(?P<word>直径|(?<![a-z])(?:diameter|diam?\.?))\s*(?:为|是|of|=|:)?\s*$")
# A marker word (group "word" above) right after a number and its unit is that number's postfix unit, not a prefix of
# the next number: "100 mm diameter 10 mm thick", "8 dia 15 from the left edge", "5 mm radius 8 mm through hole",
# "2 qty 8 mm through holes", "8-mm-diameter 15", "100 毫米直径 10 毫米厚" mark neither number. The postfix reading is
# narrow: a labelled value ("z=0", "x = -30", "l=100") is complete, so a word after it marks the next number ("Z=0 直径
# 60", "X=50 Y=30 半径 6", "L=100 dia 60"); a Chinese 直径 / 半径 is a postfix only after a number with its unit ("100
# 毫米直径", not "长 100 直径 60"); a word followed by ":" is a label ("diameter: 12", "radius: 15": the key lines of
# source_geometry / template texts, whatever line stands before them). The signs (Ø, R, SR) always mark the number
# after them, and so do 孔数 / 数量 / 个数 / number of holes, which never follow their number ("Ø8 孔数 4" counts 4).
_POSTFIX_HEAD = re.compile(r"\d\s*-?\s*(?:(?P<unit>mm|cm|m|in|inch|inches|\"|毫米|厘米|公分)\s*-?\s*)?$")
_LABELLED_HEAD = re.compile(r"=\s*[-+±]?\s*$")  # what stands right before the digits of a labelled value
#: A dimension word or axis letter right before the digits of a Chinese value (长 100, 厚10, Z0, 长度：100): the value is
#: complete, so a 直径 / 半径 after it starts the next one. A bare ":" is no label ("钢轴：100直径10厚").
_CN_LABEL_HEAD = re.compile(r"(?:[长宽高厚深]度?|孔距|间距|距离?|[XYZxyz])\s*[:：]?\s*$")
_UNIT_POSTFIX_WORDS = ("直径", "半径")

#: Words (normalised) that state a through feature / a blind one (or its depth). Through or blind is grounded only by
#: these in the cited evidence (or, for blind, by the cited depth number); never by a default or a derivation.
THROUGH_WORDS = ("thru", "through", "通孔", "通槽", "贯通", "贯穿", "穿透", "打穿", "钻穿", "铣穿", "切穿", "直通", "通至", "通到",
                 "穿通", "打通", "window", "窗口", "cut-out", "cutout")
BLIND_WORDS = ("盲", "深", "depth", "deep", "blind", "↧", "floor", "孔底", "槽底")

#: Numbers a derivation may use without a citation (halving, inch conversion, whole turns, and the control-point factor
#: 4(√2 − 1)/3 ≈ 0.552285 of the cubic Bezier quarter circle / ellipse, surface sf-s1). Angles written with a degree sign
#: ("60°") are not lengths and are left out of the check altogether.
DERIVATION_CONSTANTS = (0.0, 0.5, 1.0, 2.0, 25.4, 90.0, 180.0, 360.0, 4.0 * (math.sqrt(2.0) - 1.0) / 3.0)
_ANGLE = re.compile(r"\d+(?:\.\d+)?\s*(?:°|º|deg\b|degrees?\b)", re.IGNORECASE)
_DERIVED_TOL = 0.01  # mm: a derived value written rounded in the derivation still counts as present


def normalize_text(text: str) -> str:
    """Normalise for quote matching: NFKC (full-width → ASCII), casefold,
    Ø/φ/⌀ (and DXF ``%%c``) → ``ø``, ×/x/* → ``x``, minus signs → ``-``,
    whitespace collapsed."""
    s = unicodedata.normalize("NFKC", text or "")
    for code, ch in _DXF_CODES:
        s = re.sub(re.escape(code), ch, s, flags=re.I)
    for ch in _DIAMETER_SIGNS:
        s = s.replace(ch, "ø")
    for ch in _TIMES_SIGNS:
        s = s.replace(ch, "x")
    for ch in _MINUS_SIGNS:
        s = s.replace(ch, "-")
    s = s.casefold()
    return re.sub(r"\s+", " ", s).strip()


class _Tok(NamedTuple):
    """One number of a normalised text. ``value`` is signed as :func:`extract_numbers` reads it; ``callout``: right after
    Ø / φ / ⌀; ``dia``: written as a diameter (a callout, or after "直径" / "diameter" / "dia."); ``count``: an instance
    count ("4×Ø9", "孔数 4"); ``tally``: a count read from what follows the number ("4×Ø9", "4 holes", "4 个"; the base
    reading); ``radius``: written as a radius ("R10", "半径 10"); ``start`` / ``end``: the digits. A marker word that
    follows a number itself marks nothing after it (``_POSTFIX_HEAD``)."""

    value: float
    dia: bool
    callout: bool
    count: bool
    tally: bool
    radius: bool
    start: int
    end: int


def _marked(rx: re.Pattern[str], s: str, i: int, back: int) -> bool:
    """Whether the marker ``rx`` ends right before position ``i`` of ``s`` (looking ``back`` characters) and marks the
    number there: a marker word (group ``word``) right after a number and its unit does not (``_POSTFIX_HEAD``), unless
    that number is a labelled value (Z=0), the word is a Chinese 直径 / 半径 after a labelled number without a unit
    (长 100 直径 60; after a bare one, "100直径10厚", it marks nothing), or a ":" follows the word."""
    m = rx.search(s, max(0, i - back), i)
    if m is None:
        return False
    w = m.start("word")
    if w < 0 or ":" in s[m.end("word"):i]:
        return True
    h = _POSTFIX_HEAD.search(s, max(0, w - 16), w)
    if h is None:
        return True
    j = h.start()
    while j > 0 and (s[j - 1].isdigit() or s[j - 1] == "."):
        j -= 1
    if _LABELLED_HEAD.search(s, max(0, j - 4), j):
        return True
    # a Chinese 直径 / 半径 after a bare number: the prefix of the next number only after a labelled value (长 100 直径
    # 60); after a bare one ("100直径10厚") it may be that number's postfix, so it claims nothing
    return m.group("word") in _UNIT_POSTFIX_WORDS and not h.group("unit") and bool(
        _CN_LABEL_HEAD.search(s, max(0, j - 4), j))


@functools.lru_cache(maxsize=64)
def _tokens(s: str) -> tuple[_Tok, ...]:
    """Every number of the normalised text ``s`` (:func:`normalize_text`), with the sign rule of
    :func:`extract_numbers` and the role markers of ``_Tok``."""
    out: list[_Tok] = []
    for m in _NUMBER_RE.finditer(s):
        value = float(m.group(1))
        i = m.start()
        prev = s[i - 1] if i >= 1 else ""
        before = s[i - 2] if i >= 2 else ""
        j = i - 1
        while j >= 0 and s[j] == " ":
            j -= 1
        callout = j >= 0 and s[j] == "ø"
        dia = callout or _marked(_DIAMETER_BEFORE, s, i, 16)
        # "Ø8 hole", "M8 holes", "R5" are sizes; only a bare number before ×Ø / holes / 个 (or after 孔数 / qty) counts
        tally = not callout and not prev.isalpha() and bool(_COUNT_AFTER.match(s, m.end()))
        count = not dia and (tally or _marked(_COUNT_BEFORE, s, i, 24))
        radius = not dia and _marked(_RADIUS_BEFORE, s, i, 16)
        tok = (dia, callout, count, tally, radius, i, m.end())
        if prev == "±":
            out += [_Tok(value, *tok), _Tok(-value, *tok)]
            continue
        if prev == "-" and not before.isalnum():
            value = -value
        out.append(_Tok(value, *tok))
    return tuple(out)


def _number_tokens(text: str) -> tuple[_Tok, ...]:
    return _tokens(normalize_text(text))


#: The token roles of a normalised text and the angle pattern, borrowed by the design-plan quote reader
#: (``services/design_quote.stated``) so it reads counts, Ø / R values and angles as this reader does.
number_tokens = _tokens
ANGLE = _ANGLE


def _quote_tokens(quote: str, sources: Sequence[str]) -> list[_Tok]:
    """The numbers of a literal ``quote``: values, signs, Ø callouts and counts read from what follows a number as the
    quote itself reads them (the base reading), and the other role markers as the source text reads them around each
    place the quote is copied from (whitespace-insensitive, as :func:`_quote_in` matches): a number the source writes as
    a diameter (Ø / 直径), a radius (R / 半径 / radius) or a count ("孔数 4", "4 个") keeps that role when the quote leaves
    the marker out ("10 通孔" of "R10 通孔"), and a marker word the source writes as the postfix of a number the quote
    leaves out marks nothing ("dia 15 …" of "8 dia 15 …"). A number the quote cuts ("5" of "25") is read from the quote
    alone. Signs and axis letters of the surrounding text are not read (EC-Q-01 proposals pending teammate review)."""
    q = normalize_text(quote)
    alone = _tokens(q)
    q_keep = [i for i, ch in enumerate(q) if ch != " "]
    at = {i: k for k, i in enumerate(q_keep)}  # quote index → index in the quote without spaces
    qt = "".join(q[i] for i in q_keep)
    out: list[_Tok] = []
    found = False
    for src in sources:
        s = normalize_text(src)
        keep = [i for i, ch in enumerate(s) if ch != " "]
        tight = "".join(s[i] for i in keep)
        k = tight.find(qt) if qt else -1
        placed = {(t.start, t.end): t for t in _tokens(s)} if k >= 0 else {}
        while k >= 0:
            found = True
            for t in alone:
                p = placed.get((keep[k + at[t.start]], keep[k + at[t.end - 1]] + 1))
                out.append(t if p is None else t._replace(dia=t.callout or p.dia, count=t.tally or p.count, radius=p.radius))
            k = tight.find(qt, k + 1)
    return out if found else list(alone)


def extract_numbers(text: str) -> list[float]:
    """Numbers written in ``text`` (Ø20, φ20, ⌀20, 20mm, R5, M10, 4×Ø9, 4-Ø9,
    120x80x15, 12.5, full-width digits). A minus sign counts only when it is
    not a range dash (``-7``, ``Z=-7``, ``(−30, 0)``; not ``10-20``); ``±48``
    gives both 48 and -48."""
    return [t.value for t in _number_tokens(text)]


def _number_in(x: float, numbers: Iterable[float], tol: float = 0.0) -> bool:
    eps = max(tol, 1e-6 * max(1.0, abs(x)))
    for n in numbers:
        if abs(x - n) <= eps:
            return True
        if n >= 0 and abs(x + n) <= eps:  # unsigned text, sign from the frame convention
            return True
    return False


def _contour_parts(c: Any) -> tuple[list[tuple[str, float, bool]], list[float]]:
    """``([(what, value, is_diameter)], position coordinates)`` of a contour."""
    if isinstance(c, RectContour):
        return [("width", float(c.size[0]), False), ("length", float(c.size[1]), False)], [float(v) for v in c.center]
    if isinstance(c, CircleContour):
        return [("diameter", float(c.diameter), True)], [float(v) for v in c.center]
    if isinstance(c, EllipseContour):
        sizes = [("semi-axis a", float(c.semi_axes[0]), False), ("semi-axis b", float(c.semi_axes[1]), False)]
        if c.approximation is not None:
            sizes.append(("approximation error bound", float(c.approximation.max_error_mm), False))
        return sizes, [float(v) for v in c.center] + ([float(c.rotation)] if c.rotation else [])
    if isinstance(c, SketchProfile):
        return [], _sketch_numbers(c.start, c.segments) + [x for h in c.holes for x in _sketch_numbers(h.start, h.segments)]
    return [], [float(v) for p in c.points for v in p]


def _sketch_numbers(start: Any, segments: Any) -> list[float]:
    """Every coordinate a sketch states: start, segment ends, arc centres (an arc radius is implied by them) and curve
    control points (knots are parameters, not positions)."""
    out = [float(v) for v in start]
    for s in segments:
        out += [float(v) for v in s.to]
        if s.kind == "arc":
            out += [float(v) for v in s.center]
        elif s.kind in ("bezier", "bspline"):
            out += [float(v) for p in s.ctrl for v in p]
    return out


def _w3_sizes(req: Any) -> list[tuple[str, str, float, bool]]:
    """Size scalars of the W3 kinds (outline / section sizes, extents, depth, partial angle)."""
    out: list[tuple[str, str, float, bool]] = []
    if req.kind == "edge_round":
        out.append(("radius", "edge round radius", float(req.radius), False))
    elif req.kind == "prism":
        out += [("s0", "s0", float(req.s0), False), ("s1", "s1", float(req.s1), False)]
        out += [("outline", f"outline {w}", v, d) for w, v, d in _contour_parts(req.outline)[0]]
        out += [("edge_rounds", f"edge round {i + 1} radius", float(r.radius), False)
                for i, r in enumerate(req.edge_rounds)]
    elif req.kind == "sweep":
        out += [("section", f"section {w}", v, d) for w, v, d in _contour_parts(req.section)[0]]
    elif req.kind == "cut":
        out += [("outline", f"outline {w}", v, d) for w, v, d in _contour_parts(req.outline)[0]]
        if not req.through and req.depth is not None:
            out.append(("depth", "depth", float(req.depth), False))
    elif req.kind == "revolve" and req.angle < 360.0:
        out.append(("angle", "angle", float(req.angle), False))
    elif req.kind == "loft":
        out += [("sections", f"section {i + 1} outline {w}", v, d) for i, s in enumerate(req.sections)
                for w, v, d in _contour_parts(s.outline)[0]]
        out += [("sections", f"section {i + 1} inner outline {w}", v, d) for i, s in enumerate(req.sections)
                if s.inner is not None for w, v, d in _contour_parts(s.inner)[0]]
        out += [("stations", f"station {i + 1} outline {w}", v, d) for i, s in enumerate(req.stations)
                for w, v, d in _contour_parts(s.outline)[0]]
        if req.overshoot_mm is not None:
            out.append(("overshoot_mm", "overshoot bound", float(req.overshoot_mm), False))
    elif req.kind == "surface":
        for name, what in (("area", "area"), ("volume", "volume"), ("tolerance", "tolerance")):
            if (v := getattr(req, name)) is not None:
                out.append((name, what, float(v), False))
        if req.target is not None and req.target.radius:
            out.append(("target", f"{req.target.kind} radius", float(req.target.radius), False))
        if req.target is not None and req.target.half_angle is not None:
            out.append(("target", "cone half angle", abs(float(req.target.half_angle)), False))
        out += [("boundaries", f"boundary {i + 1} {w}", v, d) for i, b in enumerate(req.boundaries) if b.kind == "outline"
                for w, v, d in _contour_parts(b.outline)[0]]
    elif req.kind == "space_sweep":
        out += [("section", f"section {w}", v, d) for w, v, d in _contour_parts(req.section)[0]]
        if req.twist:
            out.append(("twist", "twist", float(req.twist), False))
    elif req.kind == "text":
        out += [("height", "height", float(req.height), False), ("depth", "depth", abs(float(req.depth)), False)]
    elif req.kind == "wall":
        out.append(("thickness", "wall thickness", float(req.thickness), False))
        if req.min_thickness is not None:
            out.append(("min_thickness", "minimum wall thickness", float(req.min_thickness), False))
        out += [("faces", f"face {i + 1} wall thickness", float(f.thickness), False) for i, f in enumerate(req.faces)]
    elif req.kind == "coil":
        out.append(("mean_diameter", "mean diameter", float(req.mean_diameter), False))
        if isinstance(req.section, CoilCircle):
            out.append(("section", "wire diameter", float(req.section.diameter), False))
        else:
            out += [("section", "section width", float(req.section.width), False), ("section", "section height", float(req.section.height), False)]
        out.append(("turns", "turns", float(req.turns), False))
        if req.pitch is not None:
            out.append(("pitch", "pitch", float(req.pitch), False))
        if req.length is not None:
            out.append(("length", "length", float(req.length), False))
    return out


def _w3_positions(req: Any) -> list[tuple[str, str, list[float]]]:
    out: list[tuple[str, str, list[float]]] = []
    if req.kind == "edge_round":
        out.append(("witnesses", "reference edge witness positions", [float(v) for w in req.witnesses for v in w.point]))
    if req.kind in ("prism", "sweep", "cut", "text"):
        out.append(("plane", "plane origin", [float(v) for v in req.plane.origin]))
    if req.kind == "text":
        out.append(("at", "text position", [float(v) for v in req.at]))
    if req.kind in ("prism", "cut"):
        out.append(("outline", "outline position", _contour_parts(req.outline)[1]))
    if req.kind == "prism":
        vals: list[float] = []
        for v in req.voids:
            sizes, pos = _contour_parts(v)
            vals += [x for _, x, _ in sizes] + pos
        out.append(("voids", "void sizes / positions", vals))
    elif req.kind == "sweep":
        out.append(("path", "path coordinates", _sketch_numbers(req.path.start, req.path.segments)))
        out.append(("section", "section position", _contour_parts(req.section)[1]))
    elif req.kind == "revolve":
        out.append(("axis_origin", "axis origin", [float(v) for v in req.axis_origin]))
        out.append(("section", "section coordinates (u axial, v radius)", _contour_parts(req.section)[1]))
    elif req.kind == "coil":
        out.append(("axis_origin", "axis origin", [float(v) for v in req.axis_origin]))
    elif req.kind == "loft":
        out.append(("sections", "section planes / outline positions",
                    [float(v) for s in req.sections for v in [*s.plane.origin, *_contour_parts(s.outline)[1],
                                                                *(_contour_parts(s.inner)[1] if s.inner is not None else ())]]))
        if req.stations:
            out.append(("stations", "station planes / outline positions",
                        [float(v) for s in req.stations for v in [*s.plane.origin, *_contour_parts(s.outline)[1]]]))
    elif req.kind == "space_sweep":
        out.append(("path", "path start / end / control points",
                    [float(v) for v in req.path.start] + [float(v) for s in req.path.segments
                                                          for p in [*getattr(s, "ctrl", []), s.to] for v in p]))
        out.append(("section", "section position", _contour_parts(req.section)[1]))
    elif req.kind == "surface":
        vals: list[float] = []
        for b in req.boundaries:
            if b.kind == "outline":
                vals += [float(v) for v in b.plane.origin] + _contour_parts(b.outline)[1]
            else:
                vals += [float(v) for v in b.path.start] + [float(v) for s in b.path.segments
                                                            for p in [*getattr(s, "ctrl", []), s.to] for v in p]
        out.append(("boundaries", "boundary curve positions", vals))
        if req.target is not None:
            out.append(("target", "target origin", [float(v) for v in req.target.origin]))
    elif req.kind == "wall":
        out.append(("open", "open plane positions", [float(v) for p in req.open for v in p.origin]))
        out.append(("faces", "local wall plane positions", [float(v) for f in req.faces for v in f.plane.origin]))
    return out


def _critical_scalars(req: Any) -> list[tuple[str, str, float, bool]]:
    """``(field, what, value, is_diameter)`` of the size numbers that must be cited."""
    out: list[tuple[str, str, float, bool]] = []
    if req.kind == "envelope":
        for n, v in zip("xyz", req.size):
            if v is not None:
                out.append((f"size.{n}", f"size {n.upper()}", float(v), False))
        for n, v in zip("xyz", req.max or ()):
            if v is not None:
                out.append(("max", f"limit {n.upper()}", float(v), False))
    elif req.kind == "hole":
        out.append(("diameter", "diameter", float(req.diameter), True))
        if not req.through and req.depth is not None:
            out.append(("depth", "depth", float(req.depth), False))
        if req.extent is not None:
            out.append(("extent", "tool extent", float(req.extent), False))
    elif req.kind == "pocket":
        out.extend(("contour", f"contour {w}", v, d) for w, v, d in _contour_parts(req.contour)[0])
        if not req.through and req.depth is not None:
            out.append(("depth", "depth", float(req.depth), False))
    elif req.kind == "band":
        out.append(("z0", "z0", float(req.z0), False))
        out.append(("z1", "z1", float(req.z1), False))
        out.extend(("outer", f"outer {w}", v, d) for w, v, d in _contour_parts(req.outer)[0])
    else:
        out += _w3_sizes(req)
    return out


def _position_values(req: Any) -> list[tuple[str, str, list[float]]]:
    """``(field, what, values)`` of positions / poses that must be cited too (entries, contour centres, entry_z, min,
    voids): a default position is as much an invention as a default size."""
    out: list[tuple[str, str, list[float]]] = []
    if req.kind == "envelope" and req.min is not None:
        out.append(("min", "min", [float(v) for v in req.min]))
    elif req.kind == "hole":
        out.append(("entries", "entry coordinates", [float(v) for e in req.entries for v in e]))
    elif req.kind == "pocket":
        out.append(("contour", "contour position", _contour_parts(req.contour)[1]))
        out.append(("entry_z", "entry_z", [float(req.entry_z)]))
    elif req.kind == "band":
        out.append(("outer", "outer position", _contour_parts(req.outer)[1]))
        vals: list[float] = []
        for v in req.voids:
            sizes, pos = _contour_parts(v)
            vals += [x for _, x, _ in sizes] + pos
        out.append(("voids", "void sizes / positions", vals))
    else:
        out += _w3_positions(req)
    return out


def _field_values(req: Any, field: str) -> list[float]:
    """Numeric values of one canonical field (the outputs of a derivation)."""
    k = req.kind
    if k == "envelope":
        if field == "size":
            return [float(v) for v in req.size if v is not None]
        if field.startswith("size."):
            v = req.size["xyz".index(field[-1])]
            return [] if v is None else [float(v)]
        if field == "min":
            return [float(v) for v in req.min] if req.min is not None else []
        if field == "max":
            return [float(v) for v in req.max or () if v is not None]
    elif k == "hole":
        if field == "diameter":
            return [float(req.diameter)]
        if field == "entries":
            return [float(v) for e in req.entries for v in e]
        if field in ("depth", "through/depth"):
            return [] if req.depth is None else [float(req.depth)]
        if field == "extent":
            return [] if req.extent is None else [float(req.extent)]
        if field == "counterbore" and req.counterbore is not None:
            return [float(req.counterbore.diameter), float(req.counterbore.depth)]
        if field == "countersink" and req.countersink is not None:
            return [float(req.countersink.diameter), float(req.countersink.angle)]
    elif k == "pocket":
        if field == "contour":
            sizes, pos = _contour_parts(req.contour)
            return [v for _, v, _ in sizes] + pos
        if field == "entry_z":
            return [float(req.entry_z)]
        if field in ("depth", "through/depth"):
            return [] if req.depth is None else [float(req.depth)]
    elif k == "band":
        if field in ("z0", "z1"):
            return [float(getattr(req, field))]
        if field == "outer":
            sizes, pos = _contour_parts(req.outer)
            return [v for _, v, _ in sizes] + pos
        if field == "voids":
            out: list[float] = []
            for v in req.voids:
                sizes, pos = _contour_parts(v)
                out += [x for _, x, _ in sizes] + pos
            return out
    elif k in W3_KINDS or k in FINISH_KINDS or k == "surface":
        vals = [v for f, _, v, _ in _w3_sizes(req) if f == field or (field == "through/depth" and f == "depth")
                or (field == "pitch/length" and f in ("pitch", "length"))]
        vals += [x for f, _, xs in _w3_positions(req) if f == field for x in xs]
        if k == "revolve" and field == "axis":
            vals += [float(v) for v in req.axis]
        return vals
    return []


_NUMERIC_FIELDS = {"size", "size.x", "size.y", "size.z", "min", "diameter", "entries", "depth", "extent", "through/depth", "counterbore",
                   "countersink", "contour", "entry_z", "z0", "z1", "outer", "voids",
                   "plane", "outline", "s0", "s1", "edge_rounds", "axis_origin", "section", "angle", "path",
                   "mean_diameter", "turns", "pitch", "length", "pitch/length", "height", "at", "sections", "stations",
                   "twist", "thickness", "min_thickness", "open", "faces", "radius", "witnesses", "overshoot_mm",
                   "area", "volume", "tolerance", "boundaries", "target"}


def _values_match(claimed: str, actual: str) -> bool:
    if normalize_text(claimed) == normalize_text(actual):
        return True
    a, b = extract_numbers(claimed), extract_numbers(actual)
    return bool(a) and len(a) == len(b) and all(abs(x - y) <= 1e-6 * max(1.0, abs(y)) for x, y in zip(sorted(a), sorted(b)))


def _quote_in(quote: str, sources: Sequence[str]) -> bool:
    q = normalize_text(quote)
    if not q:
        return False
    q_tight = q.replace(" ", "")
    for src in sources:
        s = normalize_text(src)
        if q in s or q_tight in s.replace(" ", ""):
            return True
    return False


def _clip(s: str, n: int = 60) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,23}$")


def safe_id(ref: str) -> str:
    """A model-written id for a problem message: echoed only when it looks like an id (never free text, which could
    carry quoted private context)."""
    return repr(ref) if _SAFE_ID.match(ref or "") else "(not an id)"


def _fmt_values(values: Iterable[float], n: int = 6) -> str:
    vals = list(dict.fromkeys(round(v, 6) for v in values))
    out = ", ".join(f"{v:g}" for v in vals[:n])
    return out + (", …" if len(vals) > n else "")


#: The markers that keep a cited number from grounding a value of each role: a size takes any number; a position none
#: written as a diameter (Ø / 直径: a size); a radial position (a revolve section's v, the distance from the axis) the
#: same, with the hint r = Ø/2. R / 半径 / radius and count numbers make no position claim (a radius may well be a
#: coordinate: a bolt-circle hole on an axis, a disc's min = −R; "radius positions" is an EC-Q-01 proposal); they are
#: only never a diameter.
_ROLE_MARKERS: dict[str, tuple[str, ...]] = {"size": (), "position": ("dia",), "radial": ("dia",)}


class _Cited:
    """What the (valid) evidence of one requirement provides: numbers, Ø-marked numbers (callouts; a diameter written
    in words keeps a position from citing it, but is not one of the Ø values a diameter must be one of: "外圆直径 45 …
    内径 35" states an unmarked Ø35 too), the numbers that may be a diameter (neither a count nor a radius), radii,
    counts, every number with its role markers (``toks``) and the normalised texts (for through / blind words)."""

    def __init__(self) -> None:
        self.numbers: list[float] = []
        self.dia: list[float] = []
        self.plain: list[float] = []
        self.radius: list[float] = []
        self.count: list[float] = []
        self.toks: list[_Tok] = []
        self.texts: list[str] = []
        self.request_quotes: list[str] = []

    def _take(self, toks: Iterable[_Tok]) -> None:
        for t in toks:
            self.numbers.append(t.value)
            if t.callout:
                self.dia.append(t.value)
            if t.radius:
                self.radius.append(t.value)
            if t.count:
                self.count.append(t.value)
            if not t.count and not t.radius:
                self.plain.append(t.value)
            self.toks.append(t)

    def add(self, text: str) -> None:
        """A drawing / template / model text, with the counts a quote of it reads (:func:`_quote_tokens`): a count read
        from what follows a number ("DIA 6 HOLES", the base reading) whatever marks the number, else one introduced
        before a number that is not a diameter ("QTY 4")."""
        self._take(t._replace(count=t.tally or t.count) for t in _number_tokens(text))
        self.texts.append(normalize_text(text))

    def add_quote(self, quote: str, sources: Sequence[str]) -> None:
        """A literal quote of the request / an answer, with the role markers of its source (:func:`_quote_tokens`)."""
        self._take(_quote_tokens(quote, sources))
        self.texts.append(normalize_text(quote))

    def states(self, v: float, role: str = "size") -> bool:
        """Whether a cited number is ``v`` (:func:`_number_in`: an unsigned number either sign) and may ground a value
        of ``role`` (``_ROLE_MARKERS``)."""
        return any(_number_in(v, (t.value,)) and not any(getattr(t, mark) for mark in _ROLE_MARKERS[role]) for t in self.toks)

    def says(self, words: Iterable[str]) -> bool:
        return any(w in t for t in self.texts for w in words)


def definition_source_header(name: str) -> re.Pattern[str]:
    """A literal, named part declaration, not a mention of that part in another part's description."""
    return re.compile(r"^[ \t]*(?:\d+[.)、][ \t]*)?" + re.escape(normalize_text(name))
                      + r"(?:\s*[x×]\s*\d+)?\s*[:：]", re.IGNORECASE)


DESIGN_MODELING_SYSTEM = """This run implements a separately authorized AI design, not source reconstruction.
The server-bound design block supplies complete critical geometry for this one definition. Preserve its exact
requirement IDs, kinds and typed values; cite source=design_plan and ref=definition/requirement ID. These planned
values are known design inputs, not missing user measurements, assumed fields or human confirmations. Do not
ask for them again and do not copy them into request evidence. Reject unsupported geometry honestly. This
instruction does not authorize changing requirements, omitting features, or bypassing independent STEP checks."""


class DesignDefinitionContext(BaseModel):
    """Server-resolved immutable design inputs, passed separately from model/user text.

    Construct only after resolving the persisted plan and its authority. This type is not a request or reply field.
    The digest is checked again when consumed so even mutation of a nested dictionary cannot change the contract.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    plan_ref: dict[str, Any]
    spec_version_id: str
    # ``D-05.YZ``: a handed copy the server derives inside a mirrored assembly (``design_spec._mirror_modules``)
    definition_key: str = Field(pattern=r"^D-\d{2,}(\.(YZ|ZX|XY))?$")
    requirements: tuple[dict[str, Any], ...]
    interfaces: tuple[dict[str, Any], ...] = ()
    requirements_sha256: str = ""
    #: ``design_spec.design_part_contract`` of this definition: what reuse and the assembly design contract compare.
    contract: str = ""

    @model_validator(mode="after")
    def checked_requirements(self) -> DesignDefinitionContext:
        digest = requirements_sha256(self.requirements)
        if self.requirements_sha256 and self.requirements_sha256 != digest:
            raise ValueError("design requirements hash mismatch")
        object.__setattr__(self, "requirements_sha256", digest)
        return self

    def provenance(self) -> dict[str, Any]:
        return {"origin": "ai_design", "design_ref": dict(self.plan_ref), "spec_version_id": self.spec_version_id,
                "definition_key": self.definition_key, "requirements_sha256": self.requirements_sha256,
                "interfaces": list(self.interfaces), "contract": self.contract}

    def prompt(self) -> str:
        return ("\nAuthorized AI design inputs for this definition (not human measurements or confirmation). "
                "Implement every frozen requirement below, preserving its ID and typed geometry exactly. "
                "Cite source=design_plan and ref=definition/requirement ID as provided; omit evidence.value. "
                "Do not remove a requirement, relax a dimension or add unplanned geometry. "
                "The server independently checks the exported STEP.\n" + canonical_json(
                    {"definition": self.definition_key, "requirements": self.requirements}))


def design_requirement_problems(reqs: Sequence[Any], context: DesignDefinitionContext) -> list[str]:
    """A design model may implement the frozen requirements, not rewrite or silently omit them."""
    if requirements_sha256(context.requirements) != context.requirements_sha256:
        return ["design requirements hash mismatch"]
    expected = {r.id: r for r in parse_requirements(context.requirements)}
    actual = {r.id: r for r in reqs}
    problems = []
    if set(expected) != set(actual):
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        detail = []
        if missing:
            detail.append("missing " + ",".join(missing))
        if extra:
            detail.append("extra " + ",".join(extra))
        problems.append("design requirement coverage differs: " + "; ".join(detail))
    for key in expected.keys() & actual.keys():
        # Wording and evidence presentation are not geometry; every typed geometric field is frozen.
        exclude = {"label", "evidence", "derived", "derivation"}
        if canonical_json(expected[key].model_dump(exclude=exclude)) != canonical_json(actual[key].model_dump(exclude=exclude)):
            problems.append(f"{key}: geometry differs from its frozen design requirement")
        ref = f"{context.definition_key}/{key}"
        if not any(e.source == "design_plan" and e.ref == ref for e in actual[key].evidence):
            problems.append(f"{key}: cite its own server-bound design requirement")
    return problems


class DefinitionSourceContext(BaseModel):
    """Server-located original text belonging to one definition; never part of the model's reply schema.

    The spec service constructs this from a unique verified quote in the pinned, sent source. The typed value
    travels separately to grounding. Serializing it in the prompt does not confer this authority on user text.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    definition: str = Field(pattern=r"^D-\d{2,}$")
    name: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=20)
    chunk: int = Field(ge=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=400)
    anchor_quote: str = Field(min_length=2, max_length=400)

    @model_validator(mode="after")
    def located_text(self) -> DefinitionSourceContext:
        if self.end - self.start != len(self.text):
            raise ValueError("source context offsets must cover its exact original text")
        if not definition_source_header(self.name).match(normalize_text(self.text)):
            raise ValueError("source context must start with its own named definition")
        if not _quote_in(self.anchor_quote, [self.text]):
            raise ValueError("the located quote must belong to this source context")
        return self


# An annular *solid* states its central void; a ring profile, annular groove, split ring or another hole does not.
# Keep this independent of model-generated band requirements and of the general through-word vocabulary.
_ANNULAR_SOLID = re.compile(r"圆环形实体|\bannular\s+solid\b")
_ANNULAR_CONFLICT = re.compile(
    r"盲孔|有底|孔(?:的)?深(?:度)?|环形槽|开口|缺口|非圆环|不是|并非|不为|不贯|不通|未贯|未通|非贯|"
    r"偏心|偏置|偏移|旁孔|侧孔|径向|"
    r"\b(?:blind|depth|deep|groove|split|partial|c-shaped|eccentric|offset|radial)\b|\bside\s+(?:hole|bore)\b|"
    r"\bnot\s+(?:(?:an?|a)\s+)?(?:annular|through)\b")
_ANNULAR_EXTRA_GEOMETRY = re.compile(
    r"孔(?:中心|轴|位|入口|出口|口|沿)|"
    r"(?:[2-9]\d*|两|二|三|四|多个)\s*(?:个|处)?\s*(?:中心)?孔|"
    r"\b(?:hole|bore)\s+(?:is\s+)?(?:axis|cent(?:er|re)|located|entry|entrance|exit|along|at)\b")
_POSITIVE_NUMBER = r"(\d+(?:\.\d+)?)"
_SIGNED_NUMBER = r"(-?\d+(?:\.\d+)?)"
_CENTRAL_BORE = re.compile(r"(?:中心孔\s*(?:直径|ø)|(?:central|center|centre)\s+(?:hole|bore)\s*(?:diameter\s*|ø))"
                           + _POSITIVE_NUMBER)
_LOCAL_AXIS = re.compile(r"(?:局部(?:圆柱)?轴向|local\s+(?:cylinder\s+)?axis\s*)\s*([xyz])")
_BORE_REFERENCE = re.compile(r"(?:中心|该|此|本|这个)(?:中心)?孔|孔(?:的)?(?:中心|轴|位|入口|出口)|"
                             r"\b(?:central|center|centre)\s+(?:hole|bore)\b|\b(?:the|this)\s+(?:hole|bore)\b")


def _annular_context_qualified(text: str) -> bool:
    # The narrow proof understands one central-bore declaration only. A second statement about that hole needs
    # its own semantic validation; never discard it or let a positive substring inside its negation bypass it.
    # Assembly poses, the shaft passing through the wheel and global delivery notes are not extra bore claims.
    return bool(_ANNULAR_CONFLICT.search(text) or _ANNULAR_EXTRA_GEOMETRY.search(text)
                or len(list(_BORE_REFERENCE.finditer(text))) > 1)


def _cites_context_bore(cited: _Cited, context: DefinitionSourceContext) -> bool:
    bores = list(_CENTRAL_BORE.finditer(normalize_text(context.text)))
    # The model may quote a narrower range than extraction did. Match at the complete central-bore phrase,
    # never at a coincident number or unrelated axis quote; source ownership and offsets remain server-owned.
    return any(_quote_in(q, [context.text]) and any(
        _quote_in(bore.group(0), [q]) and (_quote_in(context.anchor_quote, [q])
                                         or _quote_in(bore.group(0), [context.anchor_quote]))
        for bore in bores) for q in cited.request_quotes)


def _annular_bore_qualified(req: Any, cited: _Cited, contexts: Sequence[DefinitionSourceContext],
                            part_name: str | None) -> bool:
    """A trusted same-bore qualification wins over a positive through keyword in that source."""
    if not part_name or req.kind != "hole":
        return False
    return any(context.name == part_name and _ANNULAR_SOLID.search(normalize_text(context.text))
               and _annular_context_qualified(normalize_text(context.text)) and _cites_context_bore(cited, context)
               for context in contexts)


def _annular_bore_stated(req: Any, cited: _Cited, contexts: Sequence[DefinitionSourceContext],
                         part_name: str | None) -> bool:
    """Recognize only the named annulus's one central bore, cited by this exact hole requirement."""
    if not part_name or req.kind != "hole" or len(req.entries) != 1:
        return False
    for context in contexts:
        text = normalize_text(context.text)
        if context.name != part_name or _annular_context_qualified(text):
            continue
        # The first full sentence declares the solid. Later sentences stay in the context to retain exclusions.
        statement = normalize_text(re.split(r"[。!?！？;；\n]", context.text, maxsplit=1)[0])
        if not _ANNULAR_SOLID.search(statement):
            continue
        bores, axes = list(_CENTRAL_BORE.finditer(statement)), list(_LOCAL_AXIS.finditer(statement))
        if (len(bores) != 1 or len(axes) != 1
                or len(list(_CENTRAL_BORE.finditer(text))) != 1 or len(list(_LOCAL_AXIS.finditer(text))) != 1):
            continue
        bore, axis = bores[0], axes[0].group(1)
        if not math.isclose(float(bore.group(1)), req.diameter, abs_tol=1e-7):
            continue
        # A numeric coincidence, a quote of the axis alone or a citation to another paragraph is insufficient.
        if not _cites_context_bore(cited, context):
            continue
        bounds = list(re.finditer(r"(?:局部\s*" + axis + r"\s*从|local\s+" + axis + r"\s+from\s*)"
                                  + _SIGNED_NUMBER + r"\s*(?:到|to)\s*" + _SIGNED_NUMBER, statement))
        if len(bounds) != 1:
            continue
        lo, hi = (float(v) for v in bounds[0].groups())
        if hi <= lo:
            continue
        index = "xyz".index(axis)
        entry, direction = req.entries[0], req.direction
        if any(abs(entry[i]) > 1e-7 or abs(direction[i]) > 1e-7 for i in range(3) if i != index):
            continue
        if ((math.isclose(entry[index], lo, abs_tol=1e-7) and direction[index] > 0)
                or (math.isclose(entry[index], hi, abs_tol=1e-7) and direction[index] < 0)):
            return True
    return False


# --- derivations ------------------------------------------------------------------------------------------------

_GENERIC_IDS = re.compile(r"\bF-\d{2,}\b|\bS\d{2,}(?:\.V\d+)?\b|\bV\d+\b")
_DERIVATION_SYMBOL = "\ufffc"  # A lexical barrier, never whitespace or a numeric operand.
_DIMENSION_LIKE_ID = re.compile(r"(?:[RrMm]|[Ss][Rr]|[XYZxyz])[+-]?\d+(?:\.\d+)?$")
_ID_REFERENCE_HEAD = re.compile(r"(?:\b(?:feature|requirement|req|operation|op|for|see)|特征|需求|要求|操作|引用)\s*[:#]?\s*$", re.I)
_ID_REFERENCE_TAIL = re.compile(
    r"^(?:\s+(?:is|denotes|represents|identifies)\s+(?:(?:the|a|an)\s+)?"
    r"(?:(?:source[- ]sized|sourced|declared|independent|referenced|geometric|positive|negative|complete)\s+){0,3}"
    r"(?:feature|requirement|operation|body|solid|stock|prism|platform|profile|contour|sketch)\b"
    r"|\s*(?:是|表示|指代|代表)(?:该|此)?(?:(?:有来源的|已声明的|独立的|参考的|几何的)){0,3}"
    r"(?:特征|需求|要求|操作|实体|棱柱|平台|轮廓|草图))", re.I)
_DIMENSION_HEAD = re.compile(r"(?:\b(?:radius|diameter|thread|coordinate|angle)|半径|直径|螺纹|坐标|角度)\s*[:=]?\s*$", re.I)
_DERIVATION_UNITS = re.compile(r'(?<![a-z])(?:mm|cm|m|in|inch(?:es)?|millimet(?:er|re)s?|centimet(?:er|re)s?)(?![a-z])|毫米|厘米|公分|英寸|"', re.I)


def _symbol_operand(text: str) -> bool:
    """IDs in arithmetic/assignment fragments are unresolved, while prose ID lists are harmless.

    Words and sentence punctuation terminate a fragment. An ID-only list
    F-03/F-02 has neither a numeric operand nor an assignment; x=(H3) does have one.
    """
    # Units do not separate an operand from its arithmetic operator. Ordinary prose,
    # ':' and ';' still do; never make arbitrary words transparent to this check.
    normalized = normalize_text(text)

    def sentence_period(match: re.Match[str]) -> str:
        following = normalized[match.end():].lstrip()
        # A decimal or malformed arithmetic continuation must retain its barrier.
        # Do not turn "8. + ID" or repeated dots into separate harmless prose.
        return "." if following and (following[0].isdigit() or following[0] in ".+-*/x=()") else ";"

    normalized = re.sub(r"(?<!\.)\.(?![\d.])(?=\s|$)", sentence_period, normalized)
    normalized = _DERIVATION_UNITS.sub(" ", normalized)
    for match in re.finditer(r"[\d.\ufffc+\-*/x=()\s]+", normalized):
        fragment = match.group()
        if _DERIVATION_SYMBOL not in fragment:
            continue
        sides = fragment.split("=")
        if len(sides) > 1:
            # An ID can label an assigned value (H3=8); an ID on the numeric RHS,
            # or in an arithmetic LHS such as F-03/F-02=8, remains unresolved.
            if any(_DERIVATION_SYMBOL in rhs for rhs in sides[1:]):
                return True
            if re.search(r"[+\-*/]|[\d)\ufffc]\s*x\s*[\d(\ufffc]", sides[0]):
                return True
        elif re.search(r"\d", fragment) and re.search(r"[+\-*/x]", fragment):
            return True
    return False


def _strip_ids(text: str, ids: Iterable[str]) -> str:
    """The derivation without op / sheet / view ids and without the given ids (requirement ids, cited drawing entity
    ids that contain a letter): their digits are not numbers. A barrier prevents concatenating arithmetic around IDs;
    dimensional-looking collisions such as R6 retain their numeric meaning unless explicitly used as an ID."""
    s = unicodedata.normalize("NFKC", text or "")
    s = _GENERIC_IDS.sub(_DERIVATION_SYMBOL, s)
    toks = sorted({unicodedata.normalize("NFKC", i) for i in ids if i and any(ch.isalpha() for ch in i)}, key=len, reverse=True)
    if toks:
        def replace(match: re.Match[str]) -> str:
            token = match.group()
            if _DIMENSION_LIKE_ID.fullmatch(token):
                before = s[:match.start()]
                quoted = before.endswith("`") and s[match.end():].startswith("`")
                # R6/M6/X6 may be real dimensions. Only an explicit symbolic reference
                # resolves this collision; ambiguous dimensions retain their numeric meaning.
                if _DIMENSION_HEAD.search(before) or not (quoted or _ID_REFERENCE_HEAD.search(before)
                        or _ID_REFERENCE_TAIL.match(s[match.end():])
                        or _symbol_operand(s[:match.start()] + _DERIVATION_SYMBOL + s[match.end():])):
                    return token
            return _DERIVATION_SYMBOL
        s = re.sub(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(t) for t in toks) + r")(?![A-Za-z0-9])", replace, s)
    return s


_NUM_AT = re.compile(r"\d+(?:\.\d+)?")
_MATH_MAX_TOKENS = 128
_MATH_MAX_DEPTH = 16
_MATH_MAX_FIELD_CHARS = 2048
_MATH_MAX_FIELDS = 64
_MATH_FUNCTION = re.compile(r"(?<![a-z0-9_])([a-z_][a-z0-9_]*)\s*\(")
_MATH_UNSUPPORTED = "\ufff9"


def _protect_math(text: str) -> str:
    s = (text or "").replace("**", "^").replace("²", "^2")
    return s.translate(str.maketrans({char: _MATH_UNSUPPORTED for char in "⁰¹³⁴⁵⁶⁷⁸⁹⁺⁻"}))


def _math_text(text: str) -> str:
    """Preserve explicit squares before the general text normalizer changes '*' or superscripts.

    This is private to derivation arithmetic. Source extraction and its number roles do not change.
    """
    return normalize_text(_protect_math(text))


def _expr_segments(text: str) -> list[list[tuple[str, Any]]]:
    """Token runs of arithmetic in ``text``: ("n", value) | ("op", "+-*/") | ("(", ) | (")", ) | ("±", );
    anything else (words, "=", ",", units) ends a run. "x" / "×" between two operands is a multiplication."""
    s = _math_text(text)
    segs: list[list[tuple[str, Any]]] = [[]]
    i = 0
    while i < len(s):
        ch = s[i]
        cur = segs[-1]
        if ch == " ":
            i += 1
            continue
        m = _NUM_AT.match(s, i)
        if m:
            token = ("n", float(m.group(0)))
            if cur and cur[-1][0] == "pow" and not re.fullmatch(r"2(?:\.0+)?", m.group(0)):
                token = ("invalid", None)
            cur.append(token)
            i = m.end()
            continue
        if s.startswith("sqrt", i) and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] == "_")) and re.match(r"\s*\(", s[i + 4:]):
            cur.append(("fn", "sqrt"))
            i += 4
            continue
        if ch in "+-/*":
            cur.append(("op", ch))
        elif ch == "^":
            cur.append(("pow", None))
        elif ch in "()":
            cur.append((ch, None))
        elif ch == "±":
            cur.append(("±", None))
        elif ch == "x" and cur and cur[-1][0] in ("n", ")") and re.match(r"\s*[\d(]", s[i + 1:]):
            cur.append(("op", "*"))
        elif cur:
            segs.append([])
        i += 1
    return [seg for seg in segs if seg]


def _parse_expr(toks: list[tuple[str, Any]], known: Any, *, atoms: list[float] | None = None) -> float | None:
    """A complete finite expression from known literals, sqrt and explicit squares; never eval.

    Powers bind before unary signs. Only one literal-square suffix is allowed at each primary;
    repeated squares need explicit parentheses rather than an implicit exponent-chain rule.
    """
    if len(toks) > _MATH_MAX_TOKENS:
        return None
    pos = 0
    depth = 0

    def finite(value: float) -> float:
        if not math.isfinite(value):
            raise ValueError
        return value

    def peek() -> tuple[str, Any] | None:
        return toks[pos] if pos < len(toks) else None

    def primary() -> float:
        nonlocal pos, depth
        t = peek()
        if t is None:
            raise ValueError
        if t[0] == "n":
            # Token signs are operators. A sourced negative coordinate also supplies its magnitude inside a real
            # computation (e.g. (-40-20)/2 after computing -20); it does not become a positive source fact.
            positive = known(t[1])
            minus = pos > 0 and toks[pos - 1] == ("op", "-")
            if not positive and not (minus and known(-t[1])):
                raise ValueError
            pos += 1
            if atoms is not None:
                atoms.append(float(t[1]) if positive else -float(t[1]))
            return finite(float(t[1]))
        if t[0] in {"(", "fn"}:
            is_root = t == ("fn", "sqrt")
            pos += 1
            if is_root:
                if peek() != ("(", None):
                    raise ValueError
                pos += 1
            depth += 1
            if depth > _MATH_MAX_DEPTH:
                raise ValueError
            v = expr()
            if peek() is None or peek()[0] != ")":  # type: ignore[index]
                raise ValueError
            pos += 1
            depth -= 1
            if is_root:
                if v < 0:
                    raise ValueError
                v = math.sqrt(v)
            return finite(v)
        raise ValueError

    def power() -> float:
        nonlocal pos
        v = primary()
        if peek() == ("pow", None):
            pos += 1
            # Two is the square operator's exact syntax, not a source-derived exponent.
            if peek() != ("n", 2.0):
                raise ValueError
            pos += 1
            v = finite(v * v)
            if peek() == ("pow", None):
                raise ValueError
        return v

    def factor() -> float:
        nonlocal pos
        t = peek()
        if t is not None and (t[0] == "op" and t[1] in "+-" or t[0] == "±"):
            pos += 1
            v = factor()
            return finite(-v if t == ("op", "-") else v)
        return power()

    def term() -> float:
        nonlocal pos
        v = factor()
        while (t := peek()) is not None and t[0] == "op" and t[1] in "*/":
            pos += 1
            r = factor()
            if t[1] == "*":
                v = finite(v * r)
            else:
                if abs(r) < 1e-12:
                    raise ValueError
                v = finite(v / r)
        return v

    def expr() -> float:
        nonlocal pos
        v = term()
        while (t := peek()) is not None and t[0] == "op" and t[1] in "+-":
            pos += 1
            r = term()
            v = finite(v + r if t[1] == "+" else v - r)
        return v

    try:
        v = expr()
    except (ValueError, OverflowError, RecursionError):
        return None
    return v if pos == len(toks) and math.isfinite(v) else None


def _has_binary_op(toks: list[tuple[str, Any]]) -> bool:
    return (any(t[0] in {"fn", "pow"} for t in toks)
            or any(t[0] == "op" and k > 0 and toks[k - 1][0] in ("n", ")") for k, t in enumerate(toks))
            or sum(t[0] == "op" and t[1] in "+-" for t in toks) >= 2)  # explicit nested negation also computes a value


def _strict_math_tokens(text: str) -> list[tuple[str, Any]] | None:
    """Tokenize a whole explicit math side. Unknown names/operators cannot become barriers or valid substrings."""
    s = _math_text(text).strip().rstrip(".").rstrip()
    result: list[tuple[str, Any]] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch.isspace():
            i += 1
            continue
        m = _NUM_AT.match(s, i)
        if m:
            value = float(m.group())
            if not math.isfinite(value):
                return None
            if result and result[-1][0] == "pow" and not re.fullmatch(r"2(?:\.0+)?", m.group()):
                return None
            result.append(("n", value))
            i = m.end()
        elif s.startswith("sqrt", i) and re.match(r"\s*\(", s[i + 4:]):
            result.append(("fn", "sqrt"))
            i += 4
        elif ch in "+-/*":
            result.append(("op", ch))
            i += 1
        elif ch == "x":
            result.append(("op", "*"))
            i += 1
        elif ch == "^":
            result.append(("pow", None))
            i += 1
        elif ch in "()±":
            result.append((ch, None))
            i += 1
        else:
            # Units may follow a numeric value or closed expression. A prefix such as m13 is an unknown operand.
            unit = _DERIVATION_UNITS.match(s, i) if result and result[-1][0] in {"n", ")"} else None
            if unit is None or unit.end() < len(s) and (s[unit.end()].isalnum() or s[unit.end()] == "_"):
                return None
            i = unit.end()
        if len(result) > _MATH_MAX_TOKENS:
            return None
    return result or None


def _explicit_math_fields(text: str) -> list[str]:
    fields = re.split(r"[;；。!?！？\n,，、:：]", _math_text(text))
    selected: list[str] = []
    for field in fields:
        functions = list(_MATH_FUNCTION.finditer(field))
        # A prose t(x,y) is not declared arithmetic. A numeric function or an explicit new operator is.
        if any(marker in field for marker in ("^", "√", "∛", "∜", _MATH_UNSUPPORTED)) or any(
                m.group(1) == "sqrt" or re.search(r"\d", field[m.end():]) for m in functions):
            selected.append(field.strip())
    return selected


def _extended_math_problems(text: str, known: list[float], *, syntax_only: bool = False) -> list[str]:
    """Validate complete explicit root/square equations before the legacy written-output compatibility rule.

    This adds no source numbers. Unknown functions in numeric expressions and unsupported math remain errors,
    including when a claimed value also occurs in a derived field or another source dimension.
    """
    selected = _explicit_math_fields(text)
    if len(selected) > _MATH_MAX_FIELDS:
        return ["too many explicit mathematical expressions"]
    for field in selected:
        if len(field) > _MATH_MAX_FIELD_CHARS:
            return ["explicit mathematical expression exceeds its character limit"]
        sides = re.split(r"=|≈", field)
        if len(sides) > 1:
            label = sides[0].strip()
            if (label == _DERIVATION_SYMBOL or (re.search(r"[a-z\u3400-\u9fff]", label)
                    and not re.search(r"[()+\-*/^]", label))):
                sides = sides[1:]  # An LHS label names a value; it never supplies an RHS operand.
        values = []
        for side in sides:
            tokens = _strict_math_tokens(side)
            # A standalone number in an equality is a claim to verify, not an input supplied to another expression.
            # Parse it even when unsourced so a wrong output literal cannot hide behind the old compatibility rule.
            literal_claim = len(sides) > 1 and tokens is not None and (
                len(tokens) == 1 and tokens[0][0] == "n"
                or len(tokens) == 2 and tokens[0] in (("op", "+"), ("op", "-"), ("±", None)) and tokens[1][0] == "n")
            value = _parse_expr(tokens, lambda x: syntax_only or literal_claim or _number_in(x, known, _DERIVED_TOL)) if tokens else None
            if value is None:
                return ["explicit mathematical expression is unsupported, non-finite, too complex, or uses an unknown operand; "
                        "use complete numeric sqrt(...) and literal ^2/**2 squares from cited or already computed numbers"]
            values.append(value)
        if not syntax_only and any(not _number_in(value, [values[0]], _DERIVED_TOL) for value in values[1:]):
            return ["explicit mathematical equality is inconsistent with its computed value"]
    return []


_DIFFERENCE_NUMBER = r"(?<![\d.+-])([+-]?\d+(?:\.\d+)?)(?![\d.])"
_WRITTEN_DIFFERENCES = (
    re.compile(_DIFFERENCE_NUMBER + r"\s*(?:mm|毫米)?\s*[,，;；]?\s*与\s*(?:参考(?:尺寸|值)?\s*)?"
               + _DIFFERENCE_NUMBER + r"\s*(?:mm|毫米)?\s*相差\s*" + _DIFFERENCE_NUMBER),
    re.compile(_DIFFERENCE_NUMBER + r"\s*(?:mm)?\s+differs?\s+from\s+(?:reference\s+)?"
               + _DIFFERENCE_NUMBER + r"\s*(?:mm)?\s+by\s+" + _DIFFERENCE_NUMBER),
)


def _written_differences(text: str, known: Any) -> list[float]:
    """A written numeric difference is arithmetic, even when its operator is prose. Both operands must already be
    sourced or computed, and the claimed difference must agree; nearby numbers without that relation prove nothing."""
    found: list[float] = []
    for pattern in _WRITTEN_DIFFERENCES:
        for match in pattern.finditer(normalize_text(text)):
            left, right, claimed = map(float, match.groups())
            value = abs(left - right)
            if known(left) and known(right) and _number_in(claimed, [value], _DERIVED_TOL):
                found.append(value)
    return found


def _reachable(text: str, known: list[float], *, atoms: list[float] | None = None,
               computations: list[float] | None = None) -> list[float]:
    """Values of written arithmetic from known numbers, including bounded chains of intermediate results. Signed
    results stay signed; ``atoms`` records magnitudes only where a complete valid computation actually used them.
    ``computations`` also records successful results already known (e.g. sourced 8 in ``8 - 0 = 8``)."""
    segs = _expr_segments(text)
    # The complete strict side also handles postfix units without breaking its expression into token runs.
    # Numeric equality claims and labels are not computations and cannot supply intermediate source values.
    for field in _explicit_math_fields(text):
        for side in re.split(r"=|≈", field):
            tokens = _strict_math_tokens(side)
            if tokens and any(t[0] in {"fn", "pow"} for t in tokens):
                segs.append(tokens)
    pool = list(known)
    found: list[float] = []
    seen = set(pool)
    used_atoms: set[float] = set()
    for _ in range(16):
        def ok(x: float) -> bool:
            return _number_in(x, pool, _DERIVED_TOL)
        new: list[float] = []
        for seg in segs:
            n = len(seg)
            # A valid whole root/square expression can exceed the legacy 25-token substring window.
            # Evaluate it within the new finite parser bound, then keep the old subexpression closure unchanged.
            complete = [seg] if n <= _MATH_MAX_TOKENS and any(t[0] in {"fn", "pow"} for t in seg) else []
            for i in range(n):
                for j in range(i + 2, min(n, i + 25) + 1):
                    complete.append(seg[i:j])
            for sub in complete:
                if not _has_binary_op(sub):
                    continue  # a plain (signed) number is no computation
                used: list[float] = []
                v = _parse_expr(sub, ok, atoms=used)
                if v is not None:
                    used_atoms.update(used)
                    if computations is not None:
                        computations.append(v)
                if v is not None and v not in seen:
                    new.append(v)
                    seen.add(v)
        new += _written_differences(text, lambda x: _number_in(x, pool + new, _DERIVED_TOL))
        new = list(dict.fromkeys(new))
        new = [v for v in new if v not in pool]
        if not new:
            break
        found += new
        pool += new
        seen.update(new)
    if atoms is not None:
        atoms.extend(sorted(used_atoms))
    return found


def _computed_prose_negative(text: str, sign_text: str, token: _Tok,
                             computations: Sequence[float]) -> bool | None:
    """A repeated negative result after Chinese prose, without changing source-token sign rules.

    None leaves the historical token interpretation alone. A Chinese-adjacent minus is accepted here only as a
    prose mention of an actually computed negative result, never as a new input or a positive result with a sign
    silently changed. En/em dashes remain ambiguous separators rather than acquiring this extra interpretation.
    """
    if (token.value <= 0 or token.start < 2 or text[token.start - 1] != "-"
            or not unicodedata.name(text[token.start - 2], "").startswith(
                ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH"))):
        return None
    # Source normalization folds several dash glyphs together. The parallel text preserves only true minus signs.
    if len(sign_text) != len(text) or sign_text[token.start - 1] != "-":
        return False
    tail = re.sub(r"^\s*(?:mm|cm|in|millimet(?:er|re)s?)\b", "", text[token.end:]).lstrip()
    if tail.startswith(("+", "-", "*", "/", "x", "^", "=", "≈")):
        return False  # this narrow prose repair is not an expression/unknown-variable parser
    return any(value < 0 and math.isfinite(value)
               and _number_in(-token.value, (value,), _DERIVED_TOL) for value in computations)


def _derivation_problems(req: Any, known: list[float], strip: Iterable[str]) -> list[str]:
    """``derived`` must be a real computation: numbers in the derivation come from the cited evidence / the request /
    the answers (or are the derived values themselves, or a constant), and each derived value is either cited, the
    result of arithmetic written in the derivation, or written there next to at least one cited input number."""
    # Preserve identifiers' original spelling for _strip_ids; only math operators need protection before NFKC.
    raw = _protect_math(req.derivation or "")
    stripped = _ANGLE.sub(" ", _strip_ids(raw, strip))
    text = _math_text(stripped)
    sign_text = _math_text(stripped.replace("–", "\ufff8").replace("—", "\ufff8"))
    if req.derived and _symbol_operand(text):
        return [f"{req.id}: a symbolic feature/operation/requirement ID is used as an arithmetic operand; "
                "cite and write its numeric value explicitly instead of deleting the ID or treating its digits as a number"]
    # Reject new-grammar size/depth/token/finite failures before the older substring closure can scan them.
    # This bounded syntax pass grants no numeric authority and does not add its results to the source pool.
    preflight = _extended_math_problems(text, [], syntax_only=True) if req.derived else []
    if preflight:
        return [f"{req.id}: {problem}" for problem in preflight]
    arithmetic_atoms: list[float] = []
    computations: list[float] = []
    reach = _reachable(text, known + list(DERIVATION_CONSTANTS), atoms=arithmetic_atoms, computations=computations)
    math_problems = _extended_math_problems(text, known + list(DERIVATION_CONSTANTS) + reach) if req.derived else []
    if math_problems:
        return [f"{req.id}: {problem}" for problem in math_problems]
    fields = [f for f in req.derived if f in _NUMERIC_FIELDS]
    if not fields:
        return []
    outputs = [v for f in fields for v in _field_values(req, f)]
    tokens = _tokens(text)
    prose_negatives = [_computed_prose_negative(text, sign_text, token, computations) for token in tokens]
    nums = [-t.value if decision is not None else t.value for t, decision in zip(tokens, prose_negatives)]
    names = ", ".join(fields)
    if not nums:
        return [f"{req.id}: derived {names} but the derivation has no numbers; write the computation from cited numbers "
                "(e.g. \"x = ±(100/2 − 15) = ±35\"), or list the field in assumed when no source states it"]
    problems: list[str] = []
    unknown = []
    for t, decision in zip(tokens, prose_negatives):
        if decision is not None:
            if not decision:
                unknown.append(-t.value)
            continue
        if not (_number_in(t.value, known) or _number_in(t.value, DERIVATION_CONSTANTS)
                or _number_in(t.value, outputs, _DERIVED_TOL) or _number_in(t.value, reach, _DERIVED_TOL)
                or _number_in(t.value, arithmetic_atoms, _DERIVED_TOL)
                or (text[:t.start].rstrip().endswith("-")
                    and _number_in(-t.value, arithmetic_atoms, _DERIVED_TOL))):
            unknown.append(t.value)
    if unknown:
        problems.append(f"{req.id}: the derivation uses {_fmt_values(unknown)}, which is not in the cited evidence, the request "
                        "or the answers; every input number of a derivation must come from a cited source. "
                        "The entire derivation text is checked, including prose about estimated or unmarked values. "
                        f"Derived fields checked: {names}; declared assumed fields: {', '.join(req.assumed) or '(none)'}. "
                        "Keep the cited computation in derivation; preserve genuinely assumed values and their basis "
                        "in assumptions / assumptions_append with the affected requirement.field still in assumed. "
                        "Do not invent evidence, erase assumptions or relabel a sourced field to bypass this error")
    inputs = [n for n in nums if _number_in(n, known) and not _number_in(n, outputs, _DERIVED_TOL)]
    bad = [v for v in outputs if abs(v) > 1e-12 and not _number_in(v, known) and not _number_in(v, reach, _DERIVED_TOL)
           and not (_number_in(v, nums, _DERIVED_TOL) and inputs)]
    if bad:
        problems.append(f"{req.id}: derived {names} value(s) {_fmt_values(bad)} cannot be reproduced from the derivation; "
                        "write how each follows from cited numbers (e.g. \"x = ±(100/2 − 15) = ±35\")")
    return problems


def _through_footprints(req: Any) -> list[tuple[Frame, list[Seg]]]:
    """Outward entry frame and complete outer footprint of each removal instance. Cut plane normals point OUT;
    hole directions point IN. A pocket always removes along -Z."""
    if req.kind == "hole":
        outer, _ = contour_loops(CircleContour(center=(0, 0), diameter=req.diameter))
        return [(Frame.make(p, tuple(-x for x in req.direction)), outer) for p in req.entries]
    if req.kind == "pocket":
        return [(Frame.make((0, 0, req.entry_z), (0, 0, 1)), contour_loops(req.contour)[0])]
    return [(req.plane.frame(), contour_loops(req.outline)[0])]


def _footprint_range(f: Frame, outer: Sequence[Seg], axis: Sequence[float]) -> tuple[float, float]:
    shift = dot3(f.origin, axis)
    d = (dot3(f.x, axis), dot3(f.y, axis))
    return shift - loop_support(outer, (-d[0], -d[1])), shift + loop_support(outer, d)


def _box_inside_outline(box: tuple[float, float, float, float], outer: Sequence[Seg], margin: float) -> bool:
    """Certify the whole enclosing rectangle, not sampled vertices or its bounding-box overlap. Distance to the
    exact line/arc/polynomial boundary bounds a cell's inscribed material ball. Unproved boundary cells are split;
    a finite work/depth cap refuses a close, concave or numerically ambiguous case instead of assuming inclusion."""
    todo = [(box, 0)]
    work = 0
    while todo:
        (x0, y0, x1, y1), depth = todo.pop()
        work += 1
        if work > 512:
            return False
        center = ((x0 + x1) / 2, (y0 + y1) / 2)
        distance = loop_distance(center, outer)
        radius = math.hypot(x1 - x0, y1 - y0) / 2
        inside = point_in_loop(center, outer)
        if inside and distance > radius + margin + 1e-6:
            continue
        if not inside or depth >= 8:
            return False
        xm, ym = center
        todo.extend([((x0, y0, xm, ym), depth + 1), ((xm, y0, x1, ym), depth + 1),
                     ((x0, ym, xm, y1), depth + 1), ((xm, ym, x1, y1), depth + 1)])
    return True


def _prism_source_span(body: Any) -> tuple[Frame, list[Seg], float, float, tuple[str, str]] | None:
    if body.kind == "prism":
        return body.plane.frame(), contour_loops(body.outline)[0], body.s0, body.s1, ("s0", "s1")
    if body.kind == "band":
        return Frame.make((0, 0, 0), (0, 0, 1)), contour_loops(body.outer)[0], body.z0, body.z1, ("z0", "z1")
    return None


def _span_endpoint_sourced(body: Any, field: str, value: float, cited: Mapping[str, _Cited], strip: Iterable[str]) -> bool:
    c = cited[body.id]
    if _covers(body.assumed, field) or not c.texts:
        return False
    if abs(value) < 1e-12 or _number_in(value, c.numbers):
        return True
    return (_covers(body.derived, field) and bool(body.derivation)
            and not _symbol_operand(_strip_ids(body.derivation, strip))
            and _number_in(value, _reachable(_strip_ids(body.derivation, strip), c.numbers + list(DERIVATION_CONSTANTS)),
                           _DERIVED_TOL))


def _loft_source_scope_apart(body: Any, f: Frame, outer: Sequence[Seg]) -> bool:
    """Separate the loft's DECLARED section-cap source region from this opening's source association. This is
    not a bound on the generated BRep: smooth interpolation may overshoot even along the station axis. Such actual
    material, union and silhouette discrepancies still require the independent STEP and full original-image gates.
    Section-outline lateral boxes do not define the declared longitudinal region and are not used here."""
    if body.kind != "loft":
        return False
    axis = body.sections[0].plane.frame().z
    if abs(dot3(axis, f.z)) > 1e-7 or any(abs(abs(dot3(s.plane.frame().z, axis)) - 1) > 1e-7 for s in body.sections):
        return False
    lo, hi = _footprint_range(f, outer, axis)
    stations = [dot3(s.plane.origin, axis) for s in body.sections]
    return hi < min(stations) - 1e-6 or lo > max(stations) + 1e-6


def _sourced_global_axis_span(reqs: Sequence[Any], f: Frame, cited: Mapping[str, _Cited],
                             strip: Iterable[str]) -> float | None:
    axis = max(range(3), key=lambda i: abs(f.z[i]))
    if abs(abs(f.z[axis]) - 1) > 1e-7:
        return None
    env = next((r for r in reqs if r.kind == "envelope"), None)
    extent = env.size[axis] if env is not None and env.size else None
    if (extent is None or extent <= 0
            or not _span_endpoint_sourced(env, "size." + "xyz"[axis], extent, cited, strip)):
        return None
    return float(extent)


def _local_through_span(req: Any, reqs: Sequence[Any], f: Frame, footprint: list[Seg],
                        cited: Mapping[str, _Cited], strip: Iterable[str], why: list[str] | None = None) -> bool | None:
    """A complete, source-supported chain of aligned prismatic material at this footprint. The adopted outlines
    only associate the opening with a body; they never supply a thickness. Final voids are ignored here because the
    opening may already be subtracted from the final material requirement. This validates declared source scope,
    endpoints and arithmetic, not the actual BRep's total material span or interpolation. STEP and image checks
    still verify the actual removal, all other bodies and their unions; adopted outlines acquire no source authority.
    Known final edge rounds are modifiers, not pre-finish stock thickness sources. Their ordinary numeric grounding
    remains required, and conformance independently checks the finished reference and actual through connectivity.

    None means no local material definition was supplied (the legacy overall-span path remains available).
    False means a local definition is present but cannot prove the complete span, and must not borrow an envelope;
    ``why`` then receives the reason, naming the requirement and field that stopped the proof.
    """
    def no(reason: str) -> bool:
        if why is not None:
            why.append(reason)
        return False

    intervals: list[tuple[float, float]] = []
    uncertain: list[str] = []
    local_definition = False
    for body in reqs:
        if body.kind in ("envelope", "note", "hole", "pocket", "cut", "wall", "edge_round"):
            continue
        span = _prism_source_span(body)
        if span is None:
            if not _loft_source_scope_apart(body, f, footprint):
                uncertain.append(body)
            continue
        bf, outline, s0, s1, fields = span
        # Project the whole prism into the entry plane. A separate neighbouring body is not a source of thickness.
        apart = False
        for axis in (f.x, f.y):
            lo, hi = _footprint_range(f, footprint, axis)
            blo, bhi = _footprint_range(bf, outline, axis)
            ends = (dot3(bf.z, axis) * s0, dot3(bf.z, axis) * s1)
            if hi < blo + min(ends) - 1e-6 or lo > bhi + max(ends) + 1e-6:
                apart = True
                break
        if apart:
            continue
        local_definition = True
        if abs(abs(dot3(bf.z, f.z)) - 1) > 1e-7:
            return no(f"{body.id} overlaps the opening but is not extruded along its axis")
        x0, x1 = _footprint_range(f, footprint, bf.x)
        y0, y1 = _footprint_range(f, footprint, bf.y)
        shiftx, shifty = dot3(bf.origin, bf.x), dot3(bf.origin, bf.y)
        margin = max((r.radius for r in getattr(body, "edge_rounds", ())), default=0.0)
        if not _box_inside_outline((x0 - shiftx, y0 - shifty, x1 - shiftx, y1 - shifty), outline, margin):
            return no(f"the opening is not wholly inside {body.id}'s outline" + (" less its edge rounds" if margin else ""))
        for field, value in zip(fields, (s0, s1)):
            if not _span_endpoint_sourced(body, field, value, cited, strip):
                return no(f"{body.id} {field} {value:g} is not sourced (it is listed in assumed, or not in its evidence "
                          "or its derivation)")
        # Distances into material from the actual entry plane, independent of a world's axis or frame translation.
        ends = [dot3(tuple(f.origin[i] - bf.point(0, 0, s)[i] for i in range(3)), f.z) for s in (s0, s1)]
        lo, hi = sorted(ends)
        if lo < -1e-6:  # The proposed entry lies inside or behind other locally overlapping material.
            return no(f"the entry lies inside or behind {body.id}'s material, not on its surface")
        intervals.append((max(0.0, lo), hi))
    if not local_definition:
        return no(f"no prism bounds the material at the opening and {_bodies(uncertain)} may reach it") if uncertain else None
    if not intervals:
        return no("no aligned body supports the opening")
    end = 0.0
    for lo, hi in sorted(intervals):
        if lo > end + 1e-6:
            return no(f"the bodies at the opening leave a gap at {lo:g} mm from the entry")  # or an entry above its material
        end = max(end, hi)
    if end <= 1e-6:
        return no("the bodies at the opening have no thickness along its axis")
    overall = _sourced_global_axis_span(reqs, f, cited, strip)
    whole_axis_chain = (overall is not None and abs(overall - end) <= 1e-6
                        and _number_in(overall, cited[req.id].numbers))
    if uncertain:
        # A local chain shorter than a source-ambiguous body cannot borrow its thickness. A complete chain already
        # equal to the independently sourced overall-axis span retains the legacy overall-source interpretation.
        # This is still not a guarantee that an actual smooth BRep respects that source envelope.
        if not whole_axis_chain:
            env = "the envelope's size along the axis is not sourced (no envelope, or its size is listed in assumed)" \
                if overall is None else (f"the sourced overall size {overall:g} differs from the local chain {end:g}"
                                         if abs(overall - end) > 1e-6 else f"{req.id} does not cite the overall size {overall:g}")
            lofts = any(b.kind == "loft" for b in uncertain)
            return no(f"{_bodies(uncertain)} may reach the opening and its material along the axis is not read from "
                      f"source, so the local chain of {end:g} mm is accepted only when it equals the sourced overall size, "
                      f"but {env}. " + ("End the loft's stations before the opening, or source" if lofts else "Source")
                      + " the envelope size")
    text = _strip_ids(req.derivation or "", strip)
    nums = extract_numbers(text)
    if whole_axis_chain and _number_in(end, nums, _DERIVED_TOL):
        # The already stated complete overall-axis thickness needs no new numeric derivation. Retain older
        # section descriptions which name that sourced full thickness; this is not a shorter local-span fallback.
        return True
    entry = dot3(f.origin, f.z)
    exit_ = entry - end
    # A bare occurrence of the local height is insufficient: identify both actual surfaces and compute the span
    # from this removal's own source citations. Other requirements' values do not become its numeric evidence.
    computations: list[float] = []
    _reachable(text, cited[req.id].numbers + list(DERIVATION_CONSTANTS), computations=computations)
    if (all(_number_in(v, nums, _DERIVED_TOL) for v in (entry, exit_, end))
            and _number_in(end, computations, _DERIVED_TOL)):
        return True
    return no(f"the derivation must name the entry {entry:g} and exit {exit_:g} surfaces and compute the span {end:g} "
              f"from {req.id}'s own cited numbers")


def _bodies(bodies: Sequence[Any]) -> str:
    return ", ".join(f"{b.kind} {b.id}" for b in bodies)


def _spans_full_extent(req: Any, reqs: Sequence[Any], strip: Iterable[str], cited: Mapping[str, _Cited],
                       why: list[str] | None = None) -> bool:
    """A drawing section can support a local complete material chain, or the legacy full overall thickness when
    no local positive material is defined. A diagonal direction cannot borrow its dominant world-axis length.
    ``why`` receives the reason when the proof fails."""
    def no(reason: str) -> bool:
        if why is not None:
            why.append(reason)
        return False

    if not req.derivation or cited[req.id].says(("blind", "盲", "孔底", "槽底")):
        return no("there is no derivation" if not req.derivation else "its evidence says blind")
    if _symbol_operand(_strip_ids(req.derivation, strip)):
        return no("the derivation uses an identifier as an arithmetic operand")
    footprints = _through_footprints(req)
    if not footprints:
        return no("the opening has no footprint on a plane")
    for frame, outer in footprints:
        local = _local_through_span(req, reqs, frame, outer, cited, strip, why)
        if local is not None:
            if not local:
                return False
            continue
        extent = _sourced_global_axis_span(reqs, frame, cited, strip)
        if extent is None or extent <= 0:
            return no("no body bounds the material at the opening and the envelope's size along the axis is not sourced")
        if (not _number_in(float(extent), cited[req.id].numbers)
                or not _number_in(float(extent), extract_numbers(_strip_ids(req.derivation, strip)), _DERIVED_TOL)):
            return no(f"cite the overall size {float(extent):g} along the axis in {req.id}'s evidence and derivation")
    return True


def _value_roles(req: Any, field: str, n: int) -> list[str]:
    """The role (``_ROLE_MARKERS``) of each of the ``n`` values of a position field: void lists mix sizes and positions;
    a revolve section is (u axial, v radial) pairs."""
    if field == "voids":
        return ["size"] * n
    if req.kind == "revolve" and field == "section":
        return ["radial" if k % 2 else "position" for k in range(n)]
    return ["position"] * n


# --- grounding ----------------------------------------------------------------------------------------------------


def ground(
    reqs: Sequence[Any],
    *,
    request_text: str,
    answers: Iterable[str] = (),
    drawing_values: Mapping[str, str] | None = None,
    geometry: Mapping[str, str] | None = None,
    derivation_sources: Iterable[str] = (),
    derived_through: bool = False,
    template_values: Mapping[str, str] | None = None,
    part_name: str | None = None,
    source_contexts: Sequence[DefinitionSourceContext] = (),
    design_context: DesignDefinitionContext | None = None,
    symbolic_ids: Iterable[str] = (),
) -> list[str]:
    """Problems with the citations of ``reqs`` (empty = grounded).

    W3: ``template`` refs are read from ``template_values`` (template id → the numbers of the template instance the
    reply expands, serialised by the server like ``source_geometry``).

    ``symbolic_ids`` are caller-validated plan identifiers, used only to read derivation prose. Their spelling
    supplies no numeric evidence; using an identifier as an arithmetic operand remains an error.

    - ``request`` / ``clarification`` refs are literal quotes of the request /
      an answer (after :func:`normalize_text`; whitespace-insensitive).
    - ``drawing_*`` refs exist in ``drawing_values`` (evidence id → displayed
      value) and their ``value`` (when given) matches it.
    - ``source_geometry`` refs are read from ``geometry`` (op id → the op as the
      CURRENT model states it, serialised by the caller); the model-written
      ``value`` is never evidence.
    - every critical number (sizes, diameter, depth) and every position (hole
      entries, contour centres / points, pocket entry_z, envelope min, band
      voids) not in ``derived`` / ``assumed`` appears among the numbers of the
      requirement's evidence; a diameter must be a Ø-marked number when the
      cited text marks any (a count such as "4×" / "孔数 4" or a radius such
      as "R10" is never a diameter). 0 is the datum and needs no citation.
    - roles: a quoted number keeps the role marker its source writes next to
      it, even when the quote leaves the marker out (:func:`_quote_tokens`).
      A number written as a diameter (Ø, 直径, diameter) never grounds a
      position, a revolve section's v (the distance from the axis)
      included: that takes a diameter only through r = Ø/2 (a derivation).
      A radius (R, 半径, radius) or a count makes no position claim (an R
      number as a position is an EC-Q-01 proposal). Only a Ø callout is
      one of the Ø values a diameter must be. A marker word right after a
      number (and its unit) is that number's postfix unit and marks nothing
      after it ("100 mm diameter 10 mm thick", "8 dia 15 from the left
      edge", "2 qty 8 mm through holes"; ``_POSTFIX_HEAD``), unless that
      number is a labelled value ("Z=0 直径 60"), the word is a Chinese
      直径 / 半径 after a number without a unit ("长 100 直径 60") or a ":"
      follows the word ("diameter: 12" of a source_geometry text).
    - axes and signs are read as written, without claims: no X / Y / Z label
      ties a number to an axis, and a number grounds either sign unless a
      minus is glued to its digits (:func:`extract_numbers`), which states
      a negative value. Axis-label and sign claims, and hole entries inside
      the stated envelope, are EC-Q-01 proposals pending teammate review
      (.trellis/spec/backend/quality-guidelines.md).
    - through / blind of a hole or pocket is stated by its evidence (a through
      word, or a blind / depth word or the cited depth), unless assumed (then
      the gate asks); it is never derived.
    - ``derived`` fields come with a derivation whose input numbers are cited
      (see :func:`_derivation_problems`). ``derivation_sources`` are further
      stated texts whose numbers a derivation may use as inputs without citing
      them (reconstruct: the displayed values of the bound sheet, conflicting
      dimensions excluded); they never ground a critical value directly.
    - ``derived_through`` (reconstruct only: a drawing shows a through bore
      in its section): ``through`` may be listed in ``derived`` when the
      derivation proves the complete source-supported material span at the opening along its actual axis. Aligned
      prism/band requirements can establish the local entry-to-exit chain; an unrelated global envelope is not the
      thickness of a lower step. The legacy overall-axis extent applies when no local material is defined.

    Problems never repeat quote text (a quote may be private context the model
    copied); they name the requirement, the evidence index and numbers.
    """
    answers = [a for a in answers if a]
    problems: list[str] = design_requirement_problems(reqs, design_context) if design_context is not None else []
    design_refs = {f"{design_context.definition_key}/{r['id']}": r for r in design_context.requirements} if design_context else {}
    design_grounded: set[str] = set()
    cited: dict[str, _Cited] = {}
    for req in reqs:
        c = cited[req.id] = _Cited()
        for k, ev in enumerate(req.evidence):
            where = f"{req.id} evidence[{k}]"
            if ev.source == "design_plan":
                expected = design_refs.get(ev.ref)
                if expected is None or ev.ref != f"{design_context.definition_key}/{req.id}":
                    problems.append(f"{where}: no server-bound design evidence for this definition and requirement")
                    continue
                if ev.value is not None:
                    problems.append(f"{where}: design evidence values are server-owned; omit value")
                    continue
                # Exact typed values/topology and complete requirement coverage were checked above. Do not turn
                # an AI-authored plan into request quotes or infer booleans from a bag of numeric/text tokens.
                design_grounded.add(req.id)
            elif ev.source == "request":
                if not _quote_in(ev.ref, [request_text]):
                    problems.append(f"{where}: the quote is not in the request text; copy the exact characters of the request "
                                    "(no paraphrase, no other block)")
                    continue
                c.add_quote(ev.ref, [request_text])
                c.request_quotes.append(ev.ref)
            elif ev.source == "clarification":
                if not answers:
                    problems.append(f"{where}: cites a clarification but there are no answers yet")
                    continue
                if not _quote_in(ev.ref, answers):
                    problems.append(f"{where}: the quote is not in any answer; copy the exact characters of one answer")
                    continue
                c.add_quote(ev.ref, answers)
            elif ev.source in ("drawing_dimension", "drawing_text"):
                if drawing_values is None:
                    problems.append(f"{where}: cites drawing entity {safe_id(ev.ref)} but no drawing evidence is attached")
                    continue
                if ev.ref not in drawing_values:
                    problems.append(f"{where}: drawing entity {safe_id(ev.ref)} does not exist in the evidence index")
                    continue
                actual = drawing_values[ev.ref]
                if ev.value is not None and not _values_match(ev.value, actual):
                    problems.append(f"{where}: value does not match drawing entity {ev.ref} (\"{_clip(actual)}\"); copy the "
                                    "displayed value exactly as listed")
                    continue
                c.add(actual)
            elif ev.source == "template":  # the expanded template's own numbers (server text), never the written value
                if not template_values or ev.ref not in template_values:
                    problems.append(f"{where}: cites template {safe_id(ev.ref)} but the reply uses no such template")
                    continue
                c.add(template_values[ev.ref])
            elif geometry is not None and ev.ref in geometry:  # source_geometry: the op itself, never the written value
                c.add(geometry[ev.ref])
    known = extract_numbers(request_text) + [n for a in answers for n in extract_numbers(a)] + \
        [n for c in cited.values() for n in c.numbers] + [n for t in derivation_sources for n in extract_numbers(t)]
    strip = list(symbolic_ids) + [r.id for r in reqs] + [ev.ref for r in reqs for ev in r.evidence if ev.source != "request" and ev.source != "clarification"]
    for req in reqs:
        if req.id in design_grounded:
            continue
        if not req.evidence:
            continue  # only allowed when every critical field is assumed / missing (gate asks)
        c = cited[req.id]
        for field, what, value, is_dia in _critical_scalars(req):
            if _covers(req.derived, field) or _covers(req.assumed, field) or abs(value) < 1e-12:
                continue
            if (req.kind == "edge_round" and field == "radius"
                    and not any(not t.dia and not t.count and _number_in(value, (t.value,)) for t in c.toks)):
                problems.append(
                    f"{req.id}: edge round radius {value:g} is not a radius or unqualified size in its cited evidence; "
                    "a diameter or count is not a radius. Cite the radius, or list radius in derived with its computation "
                    "(for example R = D/2), or honestly assumed when the source does not state it"
                )
            elif is_dia and c.dia and not _number_in(value, c.dia):
                problems.append(
                    f"{req.id}: {what} {value:g} is not one of the Ø values of its cited evidence ({_fmt_values(c.dia)}); a count "
                    f"such as \"4×\" is not a diameter. Cite the text that states it, or list \"{field}\" in derived (with "
                    "derivation) or assumed"
                )
            elif is_dia and not _number_in(value, c.plain) and _number_in(value, c.radius):
                problems.append(
                    f"{req.id}: {what} {value:g} is written as a radius in its cited evidence; a radius is not a diameter. "
                    f"Cite the Ø value, or list \"{field}\" in derived (Ø = 2 × R, with derivation) or assumed"
                )
            elif is_dia and not _number_in(value, c.plain) and _number_in(value, c.count):
                problems.append(
                    f"{req.id}: {what} {value:g} is written as a count in its cited evidence; a count is not a diameter. "
                    f"Cite the Ø value, or list \"{field}\" in derived (with derivation) or assumed"
                )
            elif not _number_in(value, c.plain if is_dia else c.numbers):
                problems.append(
                    f"{req.id}: {what} {value:g} does not appear in its cited evidence; cite the text that states it, "
                    f"or list \"{field}\" in derived (with derivation) or assumed"
                )
        for field, what, values in _position_values(req):
            if _covers(req.derived, field) or _covers(req.assumed, field):
                continue
            missing: list[float] = []
            sized: list[float] = []  # cited only as a diameter (a size), not as this position
            radial = False
            for v, role in zip(values, _value_roles(req, field, len(values))):
                if abs(v) > 1e-12 and not c.states(v, role):
                    if not c.states(v):
                        missing.append(v)
                        continue
                    sized.append(v)
                    radial = radial or role == "radial"
            if missing:
                problems.append(
                    f"{req.id}: {what} {_fmt_values(missing)} do not appear in its cited evidence; cite the text that "
                    f"states them (e.g. the thickness for an entry on the top face), or list \"{field}\" in derived (with the "
                    "computation in derivation) or assumed"
                )
            if sized:
                how = "e.g. a radius r = Ø/2, with the computation in derivation" if radial else "with the computation in derivation"
                problems.append(
                    f"{req.id}: {what} {_fmt_values(sized)} are cited from numbers written as a diameter: a size, not this "
                    f"position; cite the text that states the position, or list \"{field}\" in derived ({how}) or assumed"
                )
        if req.kind in ("hole", "pocket", "cut") and not _covers(req.assumed, "through/depth"):
            why: list[str] = []
            if req.through:
                stated = not _annular_bore_qualified(req, c, source_contexts, part_name) and (
                    c.says(THROUGH_WORDS) or _annular_bore_stated(req, c, source_contexts, part_name)
                    or (derived_through and "through" in req.derived and _spans_full_extent(req, reqs, strip, cited, why)))
            else:
                stated = c.says(BLIND_WORDS) or (req.depth is not None and (_number_in(float(req.depth), c.numbers)
                                                                          or _covers(req.derived, "depth")))
            if not stated:
                word = "through" if req.through else "blind"
                extra = ("" if "through" not in req.derived else
                         " (a derived through must prove the full length along the drilling axis at this opening: "
                         "source-supported local material, actual entry/opposite surfaces and complete span arithmetic"
                         + ("; not proven because " + "; ".join(why) if why else "") + ")"
                         if derived_through else " (through / blind is never derived)")
                problems.append(
                    f"{req.id}: {word} is not stated by its cited evidence{extra}; cite the words that say through or blind "
                    "(or the depth), or list \"through\" in assumed (an explicit assumption: the user is asked, or under "
                    "Turbo it is recorded as a decision)"
                )
        problems += _derivation_problems(req, known, strip)
    return problems


def quote_in(quote: str, sources: Sequence[str]) -> bool:
    """Whether ``quote`` is a literal quote of one of ``sources`` (normalised, whitespace-insensitive)."""
    return _quote_in(quote, sources)


def requirement_numbers(req: Any) -> list[float]:
    """Every size and position number of one requirement (sizes, diameter, depth, entries, contours, z range, min)."""
    return [v for _, _, v, _ in _critical_scalars(req)] + [v for _, _, vals in _position_values(req) for v in vals]


def number_in(x: float, numbers: Iterable[float]) -> bool:
    """``x`` among ``numbers`` (relative 1e-6; an unsigned number also matches its negative)."""
    return _number_in(x, numbers)
