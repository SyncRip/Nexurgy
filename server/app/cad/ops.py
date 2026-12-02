"""Modeling operations shared by the AI agent and the manual editor.

A model revision is an optional imported base solid plus an ordered list of
operations. The kernel replays the list from scratch on every build, so the
list is the single source of truth for the geometry. Units: mm and degrees,
world Z up. See .trellis/tasks/archive/2026-10/10-02-v04-platform/design.md §2.

The W3 geometry library (docs/development/mechanical-engineering/geometry-ops.zh-CN.md) adds line / arc sketch
profiles, arbitrary workplanes (``Workplane`` / ``DatumRef``), ``revolve``, ``sweep``, ``bent_plate``, ``cut``,
``shell`` and ``pattern``; the generation supplement adds ``coil`` (a section swept along a helix, :mod:`app.cad.coil`)
and the reliability round ``text`` (raised / engraved lettering, :mod:`app.cad.text_geometry`); ``loft`` passes a body
through 2–16 closed sections on arbitrary planes (ruled or smooth). The surface profile ``sf-s1`` adds Bezier /
B-spline sketch segments (:mod:`app.cad.sketch`) and the loft's ``pairing: "ordered"``. Multi-engine modeling
(2026-11-02) adds the ``ellipse`` profile kind and optional rational ``weights`` on ``bezier`` segments (both exact
conics the engine routes build natively; :mod:`app.cad.engine_plan` lowers specs to their plans). Surface bodies
(11-05-surface-body-lifecycle, behind the ``surface_bodies`` feature) add ``face``, ``surface_extrude``,
``surface_revolve``, ``surface_loft``, ``fill`` (faces / open shells as the result, mode new / add), ``sew`` (with
``solidify``), ``remove_faces`` and ``thicken``; the native OCP worker builds them (cad_engines/protocol.py "Surface
ops"), and a loft section may be an ``ellipse`` (exact rational quarters; bounded_c1 included).
Old specs dump exactly as before (new optional fields of old ops are left out of the dump while unset; new op types are
only new union members), so their ``build_key`` does not change. Where the kernel now builds different geometry from a
dump that was valid before (a closed shell: :meth:`ShellOp.kernel_revision`), that op's revision enters the key, so
those specs alone get a new key.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, TypeAdapter, field_validator, model_serializer, model_validator

from cad_engines.protocol import SURFACE_EDITS, SURFACE_OPS, SURFACE_SHAPES

from .coil import CoilLaw, coil_law
from .curves import Curve, CurveError
from .sketch import (
    CurveProfile,
    DatumRef,
    Frame,
    LoftLayout,
    PathSpec,
    PlaneSpec,
    SketchProfile,
    Workplane,
    bent_plate_layout,
    dot3,
    loft_layout,
    loop_support,
    ordered_section_loop,
    profile_extent,
    profile_loops,
    resolve_path,
    unit3,
    wire_loop,
)
from .space_path import FieldError, FrameLaw, SpacePath, SpaceSegment, check_sweep
from .space_path import _line as space_line

Vec3 = tuple[float, float, float]
Vec2 = tuple[float, float]

OP_ID_RE = re.compile(r"^F-\d{2,}$")

# Hard limits keep AI output and hand-typed values inside what the kernel can
# build reliably: generous for machined parts and long enough for vehicle-scale concept members.
MAX_DIM = 12000.0
MIN_DIM = 0.01
MAX_OPS = 200


def _positive(v: float, name: str) -> float:
    if not (MIN_DIM <= v <= MAX_DIM):
        raise ValueError(f"{name} must be between {MIN_DIM} and {MAX_DIM} mm")
    return v


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Fields added to an existing op type after revisions were stored: left out of every dump while None, so an
    #: old op dumps (and hashes into ``build_key``) exactly as before.
    _OMIT_IF_NONE: ClassVar[tuple[str, ...]] = ()

    id: str
    label: str | None = None
    suppressed: bool = False

    @model_serializer(mode="wrap")
    def _omit_unset_new_fields(self, handler: Any) -> Any:
        data = handler(self)
        if self._OMIT_IF_NONE and isinstance(data, dict):
            for key in self._OMIT_IF_NONE:
                if key in data and data[key] is None:
                    del data[key]
        return data

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not OP_ID_RE.match(v) or v == "F-00":
            raise ValueError("op id must look like F-01, F-02 … (F-00 is reserved for an imported base)")
        return v

    def kernel_revision(self) -> int:
        """Revision of what the kernel builds from this op as dumped (0: as when such dumps were first stored). A kernel
        change that builds different geometry from a dump that was valid before raises it for exactly those dumps; a
        non-zero revision enters :func:`build_key`, so a rebuild of a stored revision no longer claims the stored
        geometry's key, and every other spec keeps its key."""
        return 0


BodyMode = Literal["new", "add", "subtract", "intersect"]


class _BodyOp(_Op):
    mode: BodyMode = "add"
    rotate: Vec3 = (0.0, 0.0, 0.0)


class BoxOp(_BodyOp):
    type: Literal["box"] = "box"
    size: Vec3
    at: Vec3 = (0.0, 0.0, 0.0)  # centre of the bottom face

    @field_validator("size")
    @classmethod
    def _size(cls, v: Vec3) -> Vec3:
        for n, x in zip("xyz", v):
            _positive(x, f"size.{n}")
        return v


class CylinderOp(_BodyOp):
    type: Literal["cylinder"] = "cylinder"
    radius: float
    height: float
    at: Vec3 = (0.0, 0.0, 0.0)  # centre of the base circle
    axis: Literal["x", "y", "z"] = "z"

    @field_validator("radius", "height")
    @classmethod
    def _pos(cls, v: float, info) -> float:  # type: ignore[no-untyped-def]
        return _positive(v, info.field_name)


class RectProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["rect"] = "rect"
    width: float
    length: float
    corner_radius: float = 0.0

    @model_validator(mode="after")
    def _check(self) -> "RectProfile":
        _positive(self.width, "width")
        _positive(self.length, "length")
        if self.corner_radius < 0 or self.corner_radius * 2 >= min(self.width, self.length):
            raise ValueError("corner_radius must be >= 0 and less than half the shorter side")
        return self


class CircleProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["circle"] = "circle"
    radius: float

    @field_validator("radius")
    @classmethod
    def _r(cls, v: float) -> float:
        return _positive(v, "radius")


class SlotProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["slot"] = "slot"
    length: float  # centre-to-centre length plus width, i.e. overall length
    width: float

    @model_validator(mode="after")
    def _check(self) -> "SlotProfile":
        _positive(self.length, "length")
        _positive(self.width, "width")
        if self.width >= self.length:
            raise ValueError("slot width must be smaller than its overall length")
        return self


class PolygonProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["polygon"] = "polygon"
    points: list[Vec2] = Field(min_length=3, max_length=256)


class RingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["ring"] = "ring"
    outer_radius: float
    inner_radius: float

    @model_validator(mode="after")
    def _check(self) -> "RingProfile":
        _positive(self.outer_radius, "outer_radius")
        _positive(self.inner_radius, "inner_radius")
        if self.inner_radius >= self.outer_radius:
            raise ValueError("inner_radius must be smaller than outer_radius")
        return self


class EllipseProfile(BaseModel):
    """An ellipse centred on the profile origin: semi-axis ``a`` along u, ``b`` along v."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["ellipse"] = "ellipse"
    a: float
    b: float

    @model_validator(mode="after")
    def _check(self) -> "EllipseProfile":
        _positive(self.a, "a")
        _positive(self.b, "b")
        return self


class ContourProfile(BaseModel):
    """A closed outline of the source drawing named by its contour id (drawing evidence ``contours``): the server
    replaces it with the exact sketch — frame-local mm minus ``origin``, times ``scale``, arcs from bulges — before the
    op list is validated (:func:`app.cad.source_contours.resolve_contour_profiles`), so the coordinates are never
    copied by hand. An unresolved one never validates."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["contour"] = "contour"
    contour: str = Field(description="contour id of the drawing evidence, e.g. K-8987B")
    holes: list[str] = Field(default_factory=list, max_length=64, description="contour ids of inner loops cut out of it")
    origin: Vec2 = Field(description="the frame-local mm point of the sheet that becomes the profile's (0, 0)")
    scale: float = Field(default=1.0, description="part mm per drawing mm: the view's displayed ÷ measured ratio")

    @model_validator(mode="after")
    def _unresolved(self) -> "ContourProfile":
        raise ValueError(f"contour {self.contour!r} is not resolved: a contour profile needs the contour evidence of a "
                         "drawing in this run; use a sketch profile otherwise")


Profile = Annotated[
    Union[RectProfile, CircleProfile, SlotProfile, PolygonProfile, RingProfile, SketchProfile, EllipseProfile,
          ContourProfile],
    Field(discriminator="kind"),
]


class ExtrudeOp(_BodyOp):
    type: Literal["extrude"] = "extrude"
    profile: Profile
    plane: PlaneSpec = "XY"  # a named plane, an arbitrary Workplane or a DatumRef of an earlier op
    offset: float = 0.0  # along the plane normal
    at: Vec2 = (0.0, 0.0)  # profile centre in plane coordinates
    height: float
    rotate_profile: float = 0.0  # degrees, in plane

    @field_validator("height")
    @classmethod
    def _h(cls, v: float) -> float:
        return _positive(v, "height")


class Counterbore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diameter: float
    depth: float

    @model_validator(mode="after")
    def _check(self) -> "Counterbore":
        _positive(self.diameter, "counterbore.diameter")
        _positive(self.depth, "counterbore.depth")
        return self


class Countersink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diameter: float
    angle: float = 90.0

    @model_validator(mode="after")
    def _check(self) -> "Countersink":
        _positive(self.diameter, "countersink.diameter")
        if not (0.0 < self.angle < 180.0):
            raise ValueError("countersink.angle must be between 0 and 180 degrees")
        return self


class LinearPattern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["linear"] = "linear"
    count: tuple[int, int]
    pitch: Vec2


class CircularPattern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["circular"] = "circular"
    count: int = Field(ge=2, le=360)
    radius: float

    @field_validator("radius")
    @classmethod
    def _r(cls, v: float) -> float:
        return _positive(v, "pattern.radius")


HolePattern = Annotated[Union[LinearPattern, CircularPattern], Field(discriminator="kind")]


class HoleOp(_Op):
    type: Literal["hole"] = "hole"
    _OMIT_IF_NONE: ClassVar[tuple[str, ...]] = ("plane", "flush_entry")

    at: Vec3  # entry point in world coordinates (plane coordinates (u, v, w) when ``plane`` is set)
    direction: Vec3 = (0.0, 0.0, -1.0)  # world (plane coordinates when ``plane`` is set: the default drills into it)
    diameter: float
    depth: float | None = None  # None = through
    counterbore: Counterbore | None = None
    countersink: Countersink | None = None
    pattern: HolePattern | None = None
    # W3: a local workplane; ``at`` / ``direction`` are then plane coordinates and patterns step along its u / v.
    plane: Workplane | None = None
    # W3: start the tool outside an inclined entry face so the mouth is cut clean (always on for a ``plane`` hole).
    # Unset keeps the original behaviour (the tool starts 0.01 mm before the entry point).
    flush_entry: bool | None = None

    @model_validator(mode="after")
    def _check(self) -> "HoleOp":
        _positive(self.diameter, "diameter")
        if self.depth is not None:
            _positive(self.depth, "depth")
        if self.counterbore and self.countersink:
            raise ValueError("a hole cannot have both a counterbore and a countersink")
        if self.counterbore and self.counterbore.diameter <= self.diameter:
            raise ValueError("counterbore diameter must exceed the hole diameter")
        if self.countersink and self.countersink.diameter <= self.diameter:
            raise ValueError("countersink diameter must exceed the hole diameter")
        if sum(c * c for c in self.direction) < 1e-12:
            raise ValueError("direction must be a non-zero vector")
        if isinstance(self.pattern, LinearPattern) and (self.pattern.count[0] < 1 or self.pattern.count[1] < 1):
            raise ValueError("linear pattern counts must be >= 1")
        return self


EdgeGroup = Literal["all", "vertical", "top", "bottom", "top_outer", "bottom_outer"]


class EdgeSelector(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group: EdgeGroup = "all"
    near: Vec3 | None = None
    max_count: int | None = Field(default=None, ge=1, le=500)


class FilletOp(_Op):
    type: Literal["fillet"] = "fillet"
    radius: float
    edges: EdgeSelector

    @field_validator("radius")
    @classmethod
    def _r(cls, v: float) -> float:
        return _positive(v, "radius")


class ChamferOp(_Op):
    type: Literal["chamfer"] = "chamfer"
    distance: float
    edges: EdgeSelector

    @field_validator("distance")
    @classmethod
    def _d(cls, v: float) -> float:
        return _positive(v, "distance")


class TransformOp(_Op):
    type: Literal["transform"] = "transform"
    target: str
    translate: Vec3 = (0.0, 0.0, 0.0)
    rotate: Vec3 = (0.0, 0.0, 0.0)


# --------------------------------------------------------------------------- #
# W3 geometry library ops
# --------------------------------------------------------------------------- #

MAX_PATTERN_INSTANCES = 500


def _nonzero(v: Vec3, name: str) -> None:
    if not all(math.isfinite(c) for c in v) or sum(c * c for c in v) < 1e-12:
        raise ValueError(f"{name} must be a non-zero vector")


class CutOp(_Op):
    """Remove a profile prism from the solid, entering at a (work)plane and going against its normal: ``depth`` mm
    deep (flat floor), or through all material ahead when ``depth`` is None. Slots, pockets, windows and notches on
    any face, in any direction."""

    type: Literal["cut"] = "cut"
    profile: Profile
    plane: PlaneSpec = "XY"
    offset: float = 0.0  # entry face along the plane normal
    at: Vec2 = (0.0, 0.0)
    rotate_profile: float = 0.0
    depth: float | None = None  # None = through

    @field_validator("depth")
    @classmethod
    def _depth(cls, v: float | None) -> float | None:
        return None if v is None else _positive(v, "depth")


class RevolveOp(_BodyOp):
    """A sketch profile in (axial u, radial v ≥ 0) coordinates revolved about the axis through ``at`` along ``axis``;
    an ``angle`` below 360 sweeps counter-clockwise about +axis, starting in the half-plane of ``ref_dir``."""

    type: Literal["revolve"] = "revolve"
    profile: SketchProfile
    at: Vec3 = (0.0, 0.0, 0.0)
    axis: Vec3 = (0.0, 0.0, 1.0)
    ref_dir: Vec3 | None = None  # radial direction of angle 0 (default: dominant-axis rule, +X for a Z axis)
    angle: float = 360.0

    @model_validator(mode="after")
    def _check(self) -> "RevolveOp":
        _nonzero(self.axis, "axis")
        if self.ref_dir is not None:
            _nonzero(self.ref_dir, "ref_dir")
            if abs(dot3(unit3(self.axis), unit3(self.ref_dir))) > math.cos(math.radians(1.0)):
                raise ValueError("ref_dir must not be parallel to the axis")
        if not (0.0 < self.angle <= 360.0):
            raise ValueError("angle must be > 0 and <= 360 degrees")
        if profile_extent(self.profile, (0.0, -1.0)) > 1e-9:
            raise ValueError("revolve profile: the radial coordinate v must be >= 0 everywhere (the profile may touch the axis, "
                             "never cross it)")
        return self

    def frame(self) -> Frame:
        """Profile frame: origin ``at``, u along the axis, v along ``ref_dir`` (radial)."""
        a = unit3(self.axis)
        ref = self.ref_dir if self.ref_dir is not None else Frame.make(self.at, a).x
        f = Frame.make(self.at, a, ref)  # z = axis, x = radial
        return Frame(f.origin, f.z, f.x, f.y)


class SweepOp(_BodyOp):
    """A section profile swept along a planar, tangent-continuous line / arc ``path`` drawn on ``plane``. The section
    sits at the path start: its u axis lies in the path plane to the left of travel, its v axis is the plane normal."""

    type: Literal["sweep"] = "sweep"
    profile: Profile
    path: PathSpec
    plane: PlaneSpec = "XY"

    @model_validator(mode="after")
    def _check(self) -> "SweepOp":
        for i, s in enumerate(resolve_path(self.path.start, self.path.segments)):
            if s.kind != "arc":
                continue
            inward = profile_extent(self.profile, (1.0, 0.0) if s.sweep > 0 else (-1.0, 0.0))
            if inward >= s.radius - 1e-6:
                raise ValueError(f"path segment {i + 1}: arc radius {s.radius:g} is not larger than the section's extent "
                                 f"{inward:g} toward its centre (the sweep would fold onto itself)")
        return self


class BentPlateOp(_BodyOp):
    """A statically bent plate (the formed shape only, no unfolding): legs joined by bends of ``inner_radius``, drawn
    on ``plane`` from ``at`` along +u with the thickness toward +v, extruded ``width`` along the plane normal."""

    type: Literal["bent_plate"] = "bent_plate"
    thickness: float
    width: float
    legs: list[float] = Field(min_length=2, max_length=16)
    bends: list[float] = Field(min_length=1, max_length=15)  # degrees, + turns toward the thickness side
    inner_radius: float = 0.0
    leg_length: Literal["outside", "flat"] = "outside"
    plane: PlaneSpec = "XZ"
    offset: float = 0.0
    at: Vec2 = (0.0, 0.0)

    @model_validator(mode="after")
    def _check(self) -> "BentPlateOp":
        _positive(self.thickness, "thickness")
        _positive(self.width, "width")
        for i, length in enumerate(self.legs):
            _positive(length, f"legs[{i}]")
        if len(self.bends) != len(self.legs) - 1:
            raise ValueError(f"bends needs one angle between each pair of legs ({len(self.legs) - 1}), got {len(self.bends)}")
        for i, b in enumerate(self.bends):
            if not (1.0 <= abs(b) <= 175.0):
                raise ValueError(f"bends[{i}] must be between 1 and 175 degrees (either sign)")
        if not (0.0 <= self.inner_radius <= MAX_DIM):
            raise ValueError("inner_radius must be >= 0")
        bent_plate_layout(self.thickness, self.legs, self.bends, self.inner_radius, self.leg_length)
        return self


CoilSection = Annotated[Union[CircleProfile, RectProfile], Field(discriminator="kind")]


class CoilOp(_BodyOp):
    """A circular or rectangular section swept along a helix about ``axis`` through ``at`` (coil springs, split lock
    washers): ``mean_diameter`` of the centre line, ``turns`` in total, and ``pitch`` (active pitch) or ``length``
    (overall length along the axis), ``handedness``, ``start_angle`` (degrees from the frame's x axis: the
    dominant-axis rule, +X for a Z axis) and ``end_form`` open / closed / closed_ground. The coil sits on the plane
    through ``at`` normal to the axis and rises along +axis; a rect section is ``width`` across the radius by
    ``length`` along the axis (sharp corners). The law (end turns, ground ends, length formulas) is
    :mod:`app.cad.coil`."""

    type: Literal["coil"] = "coil"
    section: CoilSection
    mean_diameter: float
    turns: float
    pitch: float | None = None
    length: float | None = None
    handedness: Literal["right", "left"] = "right"
    start_angle: float = 0.0
    end_form: Literal["open", "closed", "closed_ground"] = "open"
    at: Vec3 = (0.0, 0.0, 0.0)
    axis: Vec3 = (0.0, 0.0, 1.0)

    @model_validator(mode="after")
    def _check(self) -> "CoilOp":
        _nonzero(self.axis, "axis")
        _positive(self.mean_diameter, "mean_diameter")
        for name in ("pitch", "length"):
            v = getattr(self, name)
            if v is not None:
                _positive(v, name)
        if isinstance(self.section, RectProfile) and self.section.corner_radius > 0:
            raise ValueError("coil: a rect section has sharp corners (corner_radius 0)")
        if not math.isfinite(self.start_angle) or abs(self.start_angle) > 3600.0:
            raise ValueError("start_angle must be a finite angle in degrees")
        self.law()
        return self

    def section_size(self) -> tuple[float, float]:
        """(size across the radius, size along the axis) of the section."""
        s = self.section
        if isinstance(s, CircleProfile):
            return 2.0 * s.radius, 2.0 * s.radius
        return s.width, s.length

    def law(self) -> CoilLaw:
        s_rad, s_ax = self.section_size()
        return coil_law(mean_diameter=self.mean_diameter, s_rad=s_rad, s_ax=s_ax, turns=self.turns, pitch=self.pitch,
                        length=self.length, end_form=self.end_form, handedness=self.handedness, start_angle=self.start_angle)

    def frame(self) -> Frame:
        """Coil frame: origin ``at`` (seating plane), z = axis, x = the start-angle reference (dominant-axis rule)."""
        return Frame.make(self.at, self.axis)


LoftProfile = Annotated[Union[RectProfile, CircleProfile, PolygonProfile, SketchProfile, EllipseProfile],
                        Field(discriminator="kind")]


class LoftOpSection(BaseModel):
    """One loft section: a closed outline (no inner loops) on its workplane, in plane coordinates (rect / circle
    centred on the plane origin)."""

    model_config = ConfigDict(extra="forbid")
    plane: Workplane
    profile: LoftProfile


class LoftOp(_BodyOp):
    """A body lofted through 2–16 closed sections in order (wings, nose cones, ducts, hulls, transitions): it passes
    exactly through every section outline, straight between consecutive sections (``ruled``) or smooth. Planes need not
    be parallel, but each section lies wholly on one side of its neighbours' planes and the sections do not fold back
    (:func:`app.cad.sketch.loft_layout`); the end sections are the flat end caps.

    ``pairing`` (surface sf-s1): ``"ordered"`` = every section is a sketch with the same number of segments, each
    outline closed explicitly and all running the same way; segment i of every section forms side face i (sub-label
    ``side<i>of<n>``, n segments) and the seam runs through the section start points. Omitted: the construction pairs
    the outlines (as before)."""

    type: Literal["loft"] = "loft"
    _OMIT_IF_NONE: ClassVar[tuple[str, ...]] = ("pairing",)

    sections: list[LoftOpSection] = Field(min_length=2, max_length=16)
    ruled: bool = False
    pairing: Literal["ordered"] | None = None
    interpolation: Literal["native", "bounded_c1"] = Field(
        default="native", exclude_if=lambda v: v == "native",
        description="native: existing OCCT smooth/ruled loft (default). bounded_c1: opt-in linear axial coordinate and "
        "shared cubic smoothstep transverse interpolation; zero transverse slopes at each section. Requires ruled=false, "
        "parallel cooriented frames/same x_dir, increasing offsets, and matching segment topology, "
        "Bezier spans/degrees/positive weights. Circle/rect/polygon use their deterministic boundary order; sketches "
        "must close explicitly. Correspondence is intrinsically ordered. Bounds are in the common loft frame, "
        "not a world-axis box or G2 guarantee.")

    @model_validator(mode="after")
    def _check(self) -> "LoftOp":
        self.layout()
        return self

    def layout(self) -> LoftLayout:
        if self.interpolation == "bounded_c1" and self.ruled:
            raise ValueError("bounded_c1 requires ruled=false; its correspondence is intrinsically ordered")
        loops = []
        for i, s in enumerate(self.sections):
            if ((self.pairing == "ordered" or self.interpolation == "bounded_c1")
                    and (self.interpolation == "native" or s.profile.kind == "sketch")):
                outer = ordered_section_loop(s.profile, f"loft section {i + 1}")
            else:
                outer, holes = profile_loops(s.profile)
                if holes:
                    raise ValueError(f"loft section {i + 1}: one closed outline without inner loops (no voids in a loft)")
            loops.append((s.plane.frame(), outer))
        lay = loft_layout(loops, ordered=self.pairing == "ordered" or self.interpolation == "bounded_c1")
        if max(lay.hi[k] - lay.lo[k] for k in range(3)) > MAX_DIM:
            raise ValueError(f"the loft's sections span more than {MAX_DIM:g} mm")
        if self.interpolation == "bounded_c1":  # rational sections (an ellipse, a weighted bezier) keep their weights
            from .bounded_loft import bounded_sections
            bounded_sections(lay)
        return lay


class SpaceSweepOp(_BodyOp):
    """A section swept along a 3D path of line / Bezier / B-spline segments (handles, bent tubes, rails: surface S1,
    :mod:`app.cad.space_path`). The section is drawn in (u, v) of the section frame, (0, 0) on the path; the frame at
    arc length s has z = the path tangent, u axis per ``frame``: ``parallel`` (rotation-minimizing: no turn about the
    tangent; ``x_dir`` projected onto the start's normal plane gives the u axis there) or ``fixed`` (u = ``x_dir``
    projected onto every normal plane; the path keeps ``FIXED_MIN_ANGLE_DEG`` of the surface profile away from x_dir),
    then turned by ``twist`` · s / L degrees about the tangent. The ends are flat caps on the datums ``start`` / ``end``.
    One outline, no inner loops (hollow it with ``shell``)."""

    type: Literal["space_sweep"] = "space_sweep"
    profile: Profile
    path: SpacePath
    frame: Literal["parallel", "fixed"]
    x_dir: Vec3
    twist: float = 0.0
    _law: Any = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _check(self) -> "SpaceSweepOp":
        """A rule of one field is reported on it (``profile``, ``path``, ``x_dir``, ``twist``: :class:`FieldError`),
        the path against the section (:func:`check_sweep`) on the op."""
        outer, holes = profile_loops(self.profile)
        try:
            if holes:
                raise FieldError(("profile",),
                                 "space sweep section: one closed outline without inner loops (hollow the body with shell)")
            geo = self.path.geometry()
            if any(abs(c) > MAX_DIM for cv in geo.curves for p in cv.poles for c in p):
                raise FieldError(("path",), f"the path's control points must lie within ±{MAX_DIM:g} mm")
            law = self.law()
        except FieldError as exc:
            raise exc.at(self) from exc
        check_sweep(law, outer)
        return self

    def law(self) -> FrameLaw:
        """The frame law of the section along the path (computed once)."""
        if self._law is None:
            self._law = FrameLaw(self.path, self.frame, self.x_dir, self.twist)
        return self._law


MAX_TEXT_CHARS = 120


class TextOp(_Op):
    """One line of lettering on ``plane`` (generation reliability M): raised (``depth`` > 0, material added from the
    plane along its normal) or engraved (``depth`` < 0, cut from the plane against its normal). ``height`` is the font
    size (em height, mm); ``at`` is the centre of the text block's bounding box in plane coordinates, ``rotation``
    degrees counter-clockwise seen from the normal (the text reads along the plane's u axis). ``font`` names the
    requested font; the kernel uses it when installed and covering the text, else the first installed CJK font
    (:mod:`app.cad.text_geometry`) and reports the substitution; no usable font fails ``unsupported_font``."""

    type: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    height: float
    depth: float
    plane: PlaneSpec = "XY"
    offset: float = 0.0
    at: Vec2 = (0.0, 0.0)
    rotation: float = 0.0
    font: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _check(self) -> "TextOp":
        if not self.text.strip():
            raise ValueError("text must contain a visible character")
        if any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 for c in self.text):
            raise ValueError("text is one line without control characters (one text op per line)")
        if not (0.1 <= self.height <= 1000.0):
            raise ValueError("height (font size, mm) must be between 0.1 and 1000")
        if not math.isfinite(self.depth) or not (MIN_DIM <= abs(self.depth) <= 100.0):
            raise ValueError("depth must be +0.01..100 (raised) or -0.01..-100 (engraved) mm")
        if not math.isfinite(self.rotation) or abs(self.rotation) > 3600.0:
            raise ValueError("rotation must be a finite angle in degrees")
        return self


class FaceThickness(BaseModel):
    """A local wall: the outermost planar faces facing ``normal`` (the ``open_faces`` selection rule) get ``thickness``."""

    model_config = ConfigDict(extra="forbid")
    normal: Vec3
    thickness: float


class ShellOp(_Op):
    """Hollow the current solid inward to walls of ``thickness``. The outermost planar faces whose outward normal is
    one of ``open_faces`` are removed (an open top: ``[[0, 0, 1]]``); no open face gives a closed hollow body.
    ``face_thickness`` (surface S1) gives the outermost planar faces facing a normal their own wall (a 3 mm bottom)."""

    type: Literal["shell"] = "shell"
    _OMIT_IF_NONE: ClassVar[tuple[str, ...]] = ("face_thickness",)
    thickness: float
    open_faces: list[Vec3] = Field(default_factory=list, max_length=6)
    face_thickness: list[FaceThickness] | None = Field(default=None, max_length=6)

    @model_validator(mode="after")
    def _check(self) -> "ShellOp":
        _positive(self.thickness, "thickness")
        for i, d in enumerate(self.open_faces):
            _nonzero(d, f"open_faces[{i}]")
        for i, ft in enumerate(self.face_thickness or []):
            _nonzero(ft.normal, f"face_thickness[{i}].normal")
            _positive(ft.thickness, f"face_thickness[{i}].thickness")
            n = _unit(ft.normal)
            if any(dot3(n, _unit(d)) >= 1 - 1e-6 for d in self.open_faces):
                raise ValueError(f"face_thickness[{i}]: the faces facing {list(ft.normal)} are open (open_faces); an open "
                                 "face has no wall")
            if any(dot3(n, _unit(o.normal)) >= 1 - 1e-6 for o in self.face_thickness[:i]):  # type: ignore[index]
                raise ValueError(f"face_thickness[{i}]: the faces facing {list(ft.normal)} already have a thickness")
        return self

    def kernel_revision(self) -> int:
        """1 for a closed shell (no open face): a hollow body since surface S1, where the kernel gave OCCT's inner offset
        solid alone before; a shell with open faces builds as it always did."""
        return 0 if self.open_faces else 1


class LinearLayout(BaseModel):
    """Instances (i, j) at ``i·spacing·direction + j·spacing2·direction2`` for i < count, j < count2."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["linear"] = "linear"
    direction: Vec3
    spacing: float
    count: int = Field(ge=2, le=200)
    direction2: Vec3 | None = None
    spacing2: float = 0.0
    count2: int = Field(default=1, ge=1, le=200)

    @model_validator(mode="after")
    def _check(self) -> "LinearLayout":
        _nonzero(self.direction, "direction")
        _positive(abs(self.spacing), "spacing")
        if self.count2 > 1:
            if self.direction2 is None:
                raise ValueError("count2 > 1 needs direction2")
            _nonzero(self.direction2, "direction2")
            _positive(abs(self.spacing2), "spacing2")
            if abs(dot3(unit3(self.direction), unit3(self.direction2))) > math.cos(math.radians(1.0)):
                raise ValueError("direction2 must not be parallel to direction")
        return self


class CircularLayout(BaseModel):
    """Instance k rotated by ``k·step_angle`` (default 360 / count) about the axis through ``axis_origin``."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["circular"] = "circular"
    axis_origin: Vec3 = (0.0, 0.0, 0.0)
    axis: Vec3 = (0.0, 0.0, 1.0)
    count: int = Field(ge=2, le=360)
    step_angle: float | None = None

    @model_validator(mode="after")
    def _check(self) -> "CircularLayout":
        _nonzero(self.axis, "axis")
        step = self.step
        if not (1e-6 < abs(step) <= 360.0) or abs(step) * (self.count - 1) >= 360.0 - 1e-9:
            raise ValueError("step_angle × (count − 1) must stay below 360 degrees (instances may not repeat)")
        return self

    @property
    def step(self) -> float:
        return self.step_angle if self.step_angle is not None else 360.0 / self.count


PatternLayout = Annotated[Union[LinearLayout, CircularLayout], Field(discriminator="kind")]


class PatternOp(_Op):
    """Copies of an earlier body, hole or cut op at the ``layout`` instances (instance 0 is the target itself); every
    copy uses the target's own boolean (add / subtract) and must change the solid."""

    type: Literal["pattern"] = "pattern"
    target: str
    layout: PatternLayout

    @model_validator(mode="after")
    def _check(self) -> "PatternOp":
        n = self.layout.count * (self.layout.count2 if isinstance(self.layout, LinearLayout) else 1)
        if n > MAX_PATTERN_INSTANCES:
            raise ValueError(f"a pattern makes at most {MAX_PATTERN_INSTANCES} instances (got {n})")
        return self


# --------------------------------------------------------------------------- #
# Surface bodies (11-05-surface-body-lifecycle, behind the ``surface_bodies`` feature)
# --------------------------------------------------------------------------- #


class _SurfaceOp(_Op):
    """A surface op: its faces / open shells are the result (``ModelRevision.body_kind`` "surface"), never capped,
    thickened or closed on its own; only ``sew`` with ``solidify`` and ``thicken`` make solids."""

    mode: Literal["new", "add"] = Field(default="add", description='"new": the part\'s first body (the first face or '
                                        'surface says "new"); "add": more faces joined to the part (no boolean, no '
                                        "sewing: sew joins them)")


WireProfile = Annotated[
    Union[RectProfile, CircleProfile, SlotProfile, PolygonProfile, SketchProfile, EllipseProfile, CurveProfile],
    Field(discriminator="kind"),
]
_WIRE_DESC = ('The wire, never capped: a closed outline (rect / circle / polygon / sketch …) gives a tube, an open '
              '{"kind": "curve", "start": [u, v], "segments": [...]} (segments as a sketch\'s) a strip; a sketch with '
              '"closed": false is read as that curve')


def open_sketch(v: Any) -> Any:
    """A surface op's wire as posted: a ``sketch`` with ``"closed": false`` is the open ``curve`` of its start and
    segments, ``"closed": true`` the sketch itself (the key goes); anything else unchanged."""
    if isinstance(v, dict) and v.get("kind") == "sketch" and isinstance(v.get("closed"), bool):
        closed, v = v["closed"], {k: x for k, x in v.items() if k != "closed"}
        if not closed:
            v = {**{k: x for k, x in v.items() if k != "holes" or x}, "kind": "curve"}
    return v


def space_chain(start: Sequence[float], segments: Sequence[Any], what: str) -> list[Curve]:
    """The 3D curves of a chain of space segments (``SpaceSegment``s, each from where the previous ended; lines as
    degree 1, exact): open or closed, corners allowed. Errors name ``what`` and the segment."""
    cur, out = tuple(float(c) for c in start), []
    for i, sg in enumerate(segments):
        to = tuple(float(c) for c in sg.to)
        try:
            c = (space_line(cur, to) if sg.kind == "line" else  # type: ignore[arg-type]
                 Curve.bezier([cur, *sg.ctrl, to], sg.degree, dim=3) if sg.kind == "bezier" else
                 Curve.bspline([cur, *sg.ctrl, to], sg.knots, sg.degree, dim=3))
        except CurveError as exc:
            raise ValueError(f"{what} {i + 1} ({sg.kind}): {exc}") from exc
        out.append(c)
        cur = c.end
    return out


class SurfacePatch(BaseModel):
    """A face on an analytic surface with its iso boundary: the axis frame ``plane`` (normal = axis, x_dir = angle 0),
    ``radius`` (a cone's at height 0), ``angles`` [from, to] in degrees about the normal (at most 360 apart) and
    ``span`` [from, to]: heights along the normal (cylinder, cone) or latitudes in degrees within ±90 (sphere)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["cylinder", "cone", "sphere"]
    plane: Workplane
    radius: float
    half_angle: float | None = Field(default=None, description="cone only: degrees, non-zero, within ±90")
    angles: Vec2 = (0.0, 360.0)
    span: Vec2

    @model_validator(mode="after")
    def _check(self) -> "SurfacePatch":
        _positive(self.radius, "radius")
        (a0, a1), (v0, v1) = self.angles, self.span
        if not (a0 < a1 <= a0 + 360.0) or not v0 < v1:
            raise ValueError("angles and span must increase (angles at most 360 degrees apart)")
        if self.kind == "sphere" and not (-90.0 <= v0 and v1 <= 90.0):
            raise ValueError("a sphere patch's span is latitudes within [-90, 90] degrees")
        if (self.kind == "cone") != (self.half_angle is not None):
            raise ValueError("half_angle is given for a cone patch only")
        if self.half_angle is not None:
            if not 0.0 < abs(self.half_angle) < 90.0:
                raise ValueError("half_angle must be non-zero and within ±90 degrees")
            if min(self.radius + v * math.tan(math.radians(self.half_angle)) for v in self.span) < 0:
                raise ValueError("the cone patch passes its apex within its span")
        return self


class FaceOp(_SurfaceOp):
    """One zero-thickness face: the closed ``profile`` (inner loops are holes) on ``plane`` as extrude places it, or an
    analytic ``patch`` (then no profile). A 40 × 30 face at Z = 0: {"type": "face", "mode": "new", "plane": "XY",
    "profile": {"kind": "rect", "width": 40, "length": 30}}."""

    type: Literal["face"] = "face"
    profile: Profile | None = Field(default=None, description="The closed outline (inner loops are holes), placed as "
                                    "extrude places its profile; null with a patch")
    plane: PlaneSpec = "XY"
    offset: float = 0.0
    at: Vec2 = (0.0, 0.0)
    rotate_profile: float = 0.0
    patch: SurfacePatch | None = None

    @model_validator(mode="after")
    def _check(self) -> "FaceOp":
        if (self.profile is None) == (self.patch is None):
            raise ValueError("a face has a profile (planar) or a patch (analytic), exactly one")
        return self


class SurfaceExtrudeOp(_SurfaceOp):
    """The open surface swept by a wire along the plane normal: ``profile`` (a closed outline gives a tube without caps,
    a ``curve`` an open strip) placed as extrude places it, ``height`` long. No caps."""

    type: Literal["surface_extrude"] = "surface_extrude"
    profile: WireProfile = Field(description=_WIRE_DESC)
    plane: PlaneSpec = "XY"
    offset: float = 0.0
    at: Vec2 = (0.0, 0.0)
    height: float
    rotate_profile: float = 0.0

    @field_validator("profile", mode="before")
    @classmethod
    def _open(cls, v: Any) -> Any:
        return open_sketch(v)

    @model_validator(mode="after")
    def _check(self) -> "SurfaceExtrudeOp":
        _positive(self.height, "height")
        wire_loop(self.profile, "surface_extrude profile")
        return self


class SurfaceRevolveOp(_SurfaceOp):
    """The open surface of a wire in (axial u, radial v ≥ 0) coordinates turned about the axis (revolve's frame and
    sense): an open ``curve`` gives a surface of revolution without caps."""

    type: Literal["surface_revolve"] = "surface_revolve"
    profile: Annotated[Union[SketchProfile, CurveProfile], Field(discriminator="kind")] = Field(
        description='The wire in (u axial, v radial >= 0): an open {"kind": "curve", "start": [u, v], "segments": [...]} '
                    '(a quarter arc gives a hemisphere) or a closed sketch (a torus-like tube); a sketch with "closed": '
                    "false is read as that curve")
    at: Vec3 = (0.0, 0.0, 0.0)
    axis: Vec3 = (0.0, 0.0, 1.0)
    ref_dir: Vec3 | None = None
    angle: float = 360.0

    @field_validator("profile", mode="before")
    @classmethod
    def _open(cls, v: Any) -> Any:
        return open_sketch(v)

    @model_validator(mode="after")
    def _check(self) -> "SurfaceRevolveOp":
        _nonzero(self.axis, "axis")
        if self.ref_dir is not None:
            _nonzero(self.ref_dir, "ref_dir")
            if abs(dot3(unit3(self.axis), unit3(self.ref_dir))) > math.cos(math.radians(1.0)):
                raise ValueError("ref_dir must not be parallel to the axis")
        if not (0.0 < self.angle <= 360.0):
            raise ValueError("angle must be > 0 and <= 360 degrees")
        segs, _ = wire_loop(self.profile, "surface_revolve profile")
        if loop_support(segs, (0.0, -1.0)) > 1e-9:
            raise ValueError("surface_revolve profile: the radial coordinate v must be >= 0 everywhere")
        return self

    def frame(self) -> Frame:
        """Profile frame: origin ``at``, u along the axis, v along ``ref_dir`` (revolve's)."""
        return RevolveOp.frame(self)  # type: ignore[arg-type]


class SurfaceLoftOp(_SurfaceOp):
    """The loft's surface without end caps (an open duct / transition): the loft's sections, ``ruled``, ``pairing``
    and ``interpolation`` with the loft's rules."""

    type: Literal["surface_loft"] = "surface_loft"
    sections: list[LoftOpSection] = Field(min_length=2, max_length=16, description="The loft's sections ({plane, "
                                          "profile}: closed outlines, an ellipse included), in order; no end caps")
    ruled: bool = False
    pairing: Literal["ordered"] | None = None
    interpolation: Literal["native", "bounded_c1"] = "native"

    @model_validator(mode="after")
    def _check(self) -> "SurfaceLoftOp":
        self.layout()
        return self

    def layout(self) -> LoftLayout:
        return LoftOp.layout(self)  # type: ignore[arg-type]


class FillCurve(BaseModel):
    """One boundary curve of a fill (3D, from where the previous ended): ``G0`` the patch passes through it, ``G1``
    also tangent to the face of the existing body whose edge the curve is. A bare segment ({"kind": "line", "to":
    [x, y, z]}) is that curve at G0."""

    model_config = ConfigDict(extra="forbid")
    curve: SpaceSegment = Field(description='{"kind": "line", "to": [x, y, z]} | bezier {degree, ctrl, to} | bspline '
                                            "{degree, ctrl, to, knots}, from where the previous curve ended, world mm")
    continuity: Literal["G0", "G1"] = "G0"

    @model_validator(mode="before")
    @classmethod
    def _bare(cls, data: Any) -> Any:
        if isinstance(data, dict) and "curve" not in data and "kind" in data:
            return {"curve": {k: v for k, v in data.items() if k != "continuity"},
                    **({"continuity": data["continuity"]} if "continuity" in data else {})}
        return data


class FillOp(_SurfaceOp):
    """A patch bounded by a closed chain of 3D curves (``start``, then each ``boundary`` curve from where the previous
    ended; the last ends on ``start``): four G0 curves give their exact Coons patch (straight sides: the hyperbolic
    paraboloid through the corners), others BRepFill_Filling through every curve. Four corners A B C D: "start": A,
    "boundary": [{"kind": "line", "to": B}, {"kind": "line", "to": C}, {"kind": "line", "to": D}, {"kind": "line",
    "to": A}]."""

    type: Literal["fill"] = "fill"
    start: Vec3 = Field(description="Where the boundary starts and ends, world mm")
    boundary: list[FillCurve] = Field(min_length=2, max_length=16, description=(
        'The closed chain, each item {"curve": <segment>, "continuity": "G0" | "G1"} or the bare segment (G0); the '
        "last curve ends on start"))

    @model_validator(mode="after")
    def _check(self) -> "FillOp":
        curves = self.curves()
        if math.dist(curves[-1].end, curves[0].start) > 1e-6:
            raise ValueError("the fill boundary must end on its start (a closed chain of curves)")
        return self

    def curves(self) -> list[Curve]:
        """The boundary curves (3D, exact: lines as degree 1)."""
        return space_chain(self.start, [b.curve for b in self.boundary], "fill boundary")


class SewOp(_Op):
    """Sew every face of the part at ``tolerance`` (mm, the largest gap closed); ``solidify``: the sewn faces must close
    into one shell, which becomes the solid (a sewing that leaves an opening fails). It selects nothing: ``targets``
    only lists the face ops it joins."""

    _OMIT_IF_NONE: ClassVar[tuple[str, ...]] = ("targets",)
    type: Literal["sew"] = "sew"
    tolerance: float = Field(default=0.01, gt=0.0, le=1.0, description="Largest gap closed, mm (default 0.01)")
    solidify: bool = Field(default=False, description="true: the sewn faces must close into one shell, which becomes "
                                                      "the solid (six faces of a box → the box)")
    targets: list[str] | None = Field(default=None, max_length=MAX_OPS, description=(
        "Optional: the earlier face ops it joins. Sew always joins every loose face of the part, so targets names all "
        "of them (face / surface_extrude / surface_revolve / surface_loft / fill ops) or is left out"))


class FaceSelector(BaseModel):
    """``normal``: the outermost planar faces facing it (shell's open_faces rule); ``near``: the one face nearest the
    point. Exactly one."""

    model_config = ConfigDict(extra="forbid")
    normal: Vec3 | None = None
    near: Vec3 | None = None

    @model_validator(mode="after")
    def _check(self) -> "FaceSelector":
        if (self.normal is None) == (self.near is None):
            raise ValueError("a face selector has normal or near, exactly one")
        if self.normal is not None:
            _nonzero(self.normal, "normal")
        return self


class RemoveFacesOp(_Op):
    """Remove the selected faces of the part and keep the rest as a surface (the side face of a frustum without its
    caps): a solid becomes an open shell."""

    type: Literal["remove_faces"] = "remove_faces"
    faces: list[FaceSelector] = Field(min_length=1, max_length=16, description=(
        'Faces to remove: {"normal": [x, y, z]} the outermost planar faces facing it (both caps of a frustum along Z: '
        '[0, 0, 1] and [0, 0, -1]) or {"near": [x, y, z]} the one face nearest the point'))


class ThickenOp(_Op):
    """Thicken the part's one face or connected shell into a solid ``thickness`` thick: along the face normal
    (``normal``), against it (``reverse``) or half each way (``both``); ``join`` arc / intersection at its edges."""

    type: Literal["thicken"] = "thicken"
    thickness: float = Field(description="mm, only a thickness the person stated")
    side: Literal["normal", "reverse", "both"] = "normal"
    join: Literal["arc", "intersection"] = "arc"

    @field_validator("thickness")
    @classmethod
    def _t(cls, v: float) -> float:
        return _positive(v, "thickness")


Operation = Annotated[
    Union[BoxOp, CylinderOp, ExtrudeOp, HoleOp, FilletOp, ChamferOp, TransformOp, CutOp, RevolveOp, SweepOp, BentPlateOp,
          ShellOp, PatternOp, CoilOp, TextOp, LoftOp,
          SpaceSweepOp,
          FaceOp, SurfaceExtrudeOp, SurfaceRevolveOp, SurfaceLoftOp, FillOp, SewOp, RemoveFacesOp, ThickenOp],
    Field(discriminator="type"),
]

BODY_TYPES = {"box", "cylinder", "extrude", "revolve", "sweep", "bent_plate", "coil", "loft",
              "space_sweep"}
#: Surface-body ops, the protocol's own lists (cad_engines/protocol.py SURFACE_SHAPES / SURFACE_EDITS: one source with
#: ``app.services.scope`` and ``app.ai.surface_bodies``): offered while the ``surface_bodies`` feature is on
#: (:mod:`app.cad.capabilities`).
SURFACE_BODY_TYPES = frozenset(SURFACE_SHAPES)
SURFACE_EDIT_TYPES = frozenset(SURFACE_EDITS)
SURFACE_BODY_OPS = frozenset(SURFACE_OPS)
PATTERN_TARGET_TYPES = BODY_TYPES | {"hole", "cut"}
#: Op types introduced by the W3 geometry library (extrude / hole variants are recognised by :func:`w3_kind`).
W3_TYPES = ("cut", "revolve", "sweep", "bent_plate", "shell", "pattern", "coil", "loft",
            "space_sweep")


def w3_kind(op: Any) -> str | None:
    """The W3 feature kind of an op (its independent check ``geometry.feature.<kind>``), or None for an op type /
    variant that existed before (box, cylinder, named-plane extrude of a basic profile, world hole, fillet …)."""
    if op.type in W3_TYPES:
        return op.type
    if op.type == "extrude" and (not isinstance(op.plane, str) or op.profile.kind == "sketch"):
        return "extrude"
    if op.type == "hole" and (op.plane is not None or op.flush_entry):
        return "hole"
    return None


def plane_refs(op: Any) -> list[str]:
    """Op ids an op's plane refers to through a :class:`DatumRef`."""
    p = getattr(op, "plane", None)
    return [p.op_id] if isinstance(p, DatumRef) and p.op_id is not None else []


def remap_refs(op: dict[str, Any], mapping: dict[str, str]) -> None:
    """Rewrite the op ids an op dict refers to (transform / pattern ``target``, DatumRef ``plane.ref``) in place."""
    if op.get("type") in ("transform", "pattern") and op.get("target") in mapping:
        op["target"] = mapping[op["target"]]
    plane = op.get("plane")
    if isinstance(plane, dict) and isinstance(plane.get("ref"), str) and "." in plane["ref"]:
        head, rest = plane["ref"].split(".", 1)
        if head in mapping:
            plane["ref"] = f"{mapping[head]}.{rest}"


class StepBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["step"] = "step"
    blob_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ModelSpec(BaseModel):
    """Everything the kernel needs to rebuild one revision."""

    model_config = ConfigDict(extra="forbid")

    base: StepBase | None = None
    ops: list[Operation] = Field(default_factory=list, max_length=MAX_OPS)

    @model_validator(mode="after")
    def _check_sequence(self) -> "ModelSpec":
        seen: set[str] = set()
        bodies = 0
        faces: list[str] = []  # the face ops so far (surface shapes): what a sew joins
        for op in self.ops:
            if op.id in seen:
                raise ValueError(f"duplicate op id {op.id}")
            seen.add(op.id)
            if op.type in BODY_TYPES or op.type in SURFACE_BODY_TYPES:
                if op.mode == "new":
                    if self.base is not None or bodies > 0:
                        raise ValueError(f"{op.id}: mode 'new' is only allowed for the first body without an imported base")
                elif bodies == 0 and self.base is None and not op.suppressed:
                    raise ValueError(f"{op.id}: the first body must use mode 'new'")
                if not op.suppressed:
                    bodies += 1
                    faces += [op.id] if op.type in SURFACE_BODY_TYPES else []
            elif op.type in SURFACE_EDIT_TYPES:
                if bodies == 0 and self.base is None and not op.suppressed:
                    raise ValueError(f"{op.id}: {op.type} needs an existing body")
                if op.type == "sew" and op.targets is not None and not op.suppressed and set(op.targets) != set(faces):
                    missing, other = [f for f in faces if f not in op.targets], [t for t in op.targets if t not in faces]
                    raise ValueError(
                        f"{op.id}: sew joins every loose face of the part (it selects nothing), so its targets name all "
                        f"the earlier face ops ({', '.join(faces) or 'none'}) or are left out"
                        + (f"; missing {', '.join(missing)}" if missing else "")
                        + (f"; not an earlier face op: {', '.join(other)}" if other else ""))
            elif op.type == "transform":
                if op.target not in seen:
                    raise ValueError(f"{op.id}: transform target {op.target} must be an earlier op")
            elif op.type == "pattern":
                if op.target not in seen or op.target == op.id:
                    raise ValueError(f"{op.id}: pattern target {op.target} must be an earlier op (deleted or renumbered?)")
            for ref in plane_refs(op):
                if ref not in seen or ref == op.id:
                    raise ValueError(f"{op.id}: plane ref {ref} must name an earlier op (deleted or renumbered?); pick a datum "
                                     "of an op above it")
        return self


OPERATIONS_ADAPTER: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def canonical_json(data: object) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def spec_dump(spec: ModelSpec) -> dict:
    return spec.model_dump(mode="json", exclude_none=False)


def next_op_id(ops: list[Operation] | list[dict]) -> str:
    """Next free id. Ids are never reused within a part, so callers pass every
    id the part has ever used (including deleted ones) when they have them."""
    n = 0
    for op in ops:
        oid = op["id"] if isinstance(op, dict) else op.id
        m = OP_ID_RE.match(oid)
        if m:
            n = max(n, int(oid[2:]))
    return f"F-{n + 1:02d}"


def model_spec_json_schema() -> dict:
    """JSON schema for structured model output (AI agent)."""
    return ModelSpec.model_json_schema()


def build_key(spec: ModelSpec, kernel_version: str) -> str:
    """Identity of the geometry the kernel builds from ``spec``: the kernel version, the spec dump and, when any op has
    one, the kernel revisions of the ops it builds (:meth:`_Op.kernel_revision`)."""
    data: dict[str, Any] = {"kernel": kernel_version, "spec": spec_dump(spec)}
    revisions = {op.id: r for op in spec.ops if not op.suppressed and (r := op.kernel_revision())}
    if revisions:
        data["revisions"] = revisions
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()


# --- Geometry helpers (pure Python; shared by the kernel, drawing and UI code) ---


def _unit(v: Vec3) -> Vec3:
    n = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) ** 0.5
    if n < 1e-12:
        raise ValueError("zero-length vector")
    return (v[0] / n, v[1] / n, v[2] / n)


def hole_frame(direction: Vec3) -> tuple[Vec3, Vec3, Vec3]:
    """In-plane axes ``(u, v, d)`` for a hole drilled along ``direction``.

    ``d`` is the unit drilling direction. ``u`` and ``v`` are world axes
    projected into the plane normal to ``d`` (Gram-Schmidt), chosen by the
    dominant component of ``d``: Z-dominant -> (X, Y), X-dominant -> (Y, Z),
    Y-dominant -> (X, Z). So a hole drilled along -Z patterns along world X/Y.
    """
    d = _unit(direction)
    ax, ay, az = abs(d[0]), abs(d[1]), abs(d[2])
    if az >= ax and az >= ay:
        refs: tuple[Vec3, Vec3] = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    elif ax >= ay:
        refs = ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    else:
        refs = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0))

    def _reject(v: Vec3, *basis: Vec3) -> Vec3:
        out = list(v)
        for b in basis:
            dot = out[0] * b[0] + out[1] * b[1] + out[2] * b[2]
            out = [out[i] - dot * b[i] for i in range(3)]
        return _unit((out[0], out[1], out[2]))

    u = _reject(refs[0], d)
    v = _reject(refs[1], d, u)
    return u, v, d


def hole_entry(op: HoleOp) -> Vec3:
    """``op.at`` in world coordinates (the plane maps it when the hole has a local ``plane``)."""
    if op.plane is None:
        return (float(op.at[0]), float(op.at[1]), float(op.at[2]))
    return op.plane.frame().point(*op.at)


def hole_world_frame(op: HoleOp) -> tuple[Vec3, Vec3, Vec3]:
    """``(u, v, d)`` in world coordinates: :func:`hole_frame` of the direction for a world hole; for a hole on a
    local plane, d = the direction mapped by the plane and u / v = the plane's x / y made perpendicular to d."""
    if op.plane is None:
        return hole_frame(op.direction)
    f = op.plane.frame()
    d = _unit(f.vector(*op.direction))

    def _reject(w: Vec3, *basis: Vec3) -> Vec3:
        out = list(w)
        for b in basis:
            k = out[0] * b[0] + out[1] * b[1] + out[2] * b[2]
            out = [out[i] - k * b[i] for i in range(3)]
        return _unit((out[0], out[1], out[2]))

    u = _reject(f.x, d)
    v = _reject(f.y, d, u)
    return u, v, d


def hole_positions(op: HoleOp) -> list[Vec3]:
    """Entry point of every hole instance, in world coordinates.

    With a local ``plane`` the entry and the pattern axes come from that plane (:func:`hole_world_frame`).

    - No pattern: ``[op.at]``.
    - Linear pattern: ``op.at`` is the first instance; instance ``(i, j)`` sits
      at ``at + i*pitch[0]*u + j*pitch[1]*v`` for ``i < count[0]``,
      ``j < count[1]`` (negative pitch walks the other way), ``u``/``v`` from
      :func:`hole_frame`. Order: j-major rows, i within a row.
    - Circular pattern: ``op.at`` is the pattern centre (no hole there);
      instance ``k`` sits at ``at + radius*(cos t*u + sin t*v)`` with
      ``t = 360*k/count`` degrees, starting on ``+u``.
    """
    at = hole_entry(op)

    def _clean(p: tuple[float, ...]) -> Vec3:
        return (round(p[0], 9) + 0.0, round(p[1], 9) + 0.0, round(p[2], 9) + 0.0)

    if op.pattern is None:
        return [_clean(tuple(float(c) for c in at))]
    u, v, _ = hole_world_frame(op)
    out: list[Vec3] = []
    if isinstance(op.pattern, LinearPattern):
        nx, ny = op.pattern.count
        px, py = op.pattern.pitch
        for j in range(ny):
            for i in range(nx):
                out.append(_clean(tuple(at[k] + i * px * u[k] + j * py * v[k] for k in range(3))))
    else:
        n, r = op.pattern.count, op.pattern.radius
        for k in range(n):
            t = math.radians(360.0 * k / n)
            c, s = math.cos(t), math.sin(t)
            out.append(_clean(tuple(at[m] + r * (c * u[m] + s * v[m]) for m in range(3))))
    return out
