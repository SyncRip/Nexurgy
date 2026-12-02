"""2D sketches, paths and workplanes of the geometry library (W3).

Pure Python (pydantic + math, no geometry kernel), so ops validation, the worker plan (:mod:`app.cad.engine_plan`),
datums, the independent feature checks (:mod:`app.cad.feature_checks`) and the requirement checker can share one
definition of what a profile *means*, while the CAD tool workers build the B-rep and the checks measure it with OCP.

Conventions (units mm and degrees; see ``docs/development/mechanical-engineering/geometry-ops.zh-CN.md``):

- A sketch loop is ``start`` plus segments. ``line`` goes straight to ``to``; ``arc`` goes from the current point to
  ``to`` on the circle around ``center`` (``ccw`` = counter-clockwise seen from the plane normal, i.e. from +u
  toward +v). A single arc whose ``to`` equals ``start`` is a full circle. A loop that does not end on ``start`` is
  closed with a straight line. Loops may run either way round; holes are separate loops inside the outer loop.
- Surface profile ``sf-s1``: ``bezier`` (degree 2 / 3) and ``bspline`` (degree 2 / 3, explicit clamped knots) go from the
  current point to ``to`` through the control polygon current point + ``ctrl`` + ``to`` (:mod:`app.cad.curves`; the curve
  passes through neither of the ``ctrl`` points). A loop holding such a curve must end on its start: it is never
  closed with a straight line (a silent closer would change a free-form outline). Its measures are exact per
  polynomial piece (areas by Gauss–Legendre, extremes by derivative roots) or certified: the flattened polyline lies
  within ``FLAT_EPS`` of the curve, so a loop that crosses or touches itself does so within 2·``FLAT_EPS``. A
  ``bezier`` may carry positive ``weights`` (rational, e.g. an exact conic arc; dimensionless, never unit-scaled):
  its extremes are the sign changes of the rational derivative's numerator, its area Gauss–Legendre on sub-pieces.
- A path (sweeps) is ``start`` plus line / arc segments too, but open and tangent-continuous.
- A ``curve`` (:class:`CurveProfile`, the wire of an open surface) is ``start`` plus any segments, open (never closed
  with a line), corners allowed, not crossing itself.
- A frame maps plane coordinates ``(u, v, w)`` to world: ``origin + u·x + v·y + w·z``; ``z`` is the plane normal and
  ``y = z × x`` (right-handed, as build123d ``Plane``). The named planes are build123d's: ``XY`` (u = X, v = Y,
  normal +Z), ``XZ`` (u = X, v = Z, normal −Y), ``YZ`` (u = Y, v = Z, normal +X). A :class:`Workplane` gives any
  origin / normal / in-plane x direction; without ``x_dir`` the x axis is the dominant-axis rule of
  ``ops.hole_frame`` (so normal +Z, −Y, +X reproduce XY, XZ, YZ).
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from .curves import FLAT_EPS, Curve, CurveError, Piece, gauss_legendre
from .sketch_diagnostics import (DIAGNOSTIC_LOOP_BASIS, MAX_DIAGNOSTIC_EDGES, SKETCH_PREFLIGHT_CODE,
                                 diagnostic_float_zeros, validate_sketch_diagnostic)

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]

EPS_LEN = 1e-6  # mm: shorter segments are degenerate
CLOSE_SNAP = 1e-6  # mm: a loop ending this close to its start is closed without an extra line
MAX_SEGMENTS = 256
TANGENT_TOL_DEG = 0.05  # sweep paths: largest corner between consecutive segments
#: mm: line / arc loops and paths are validated by the crossings of their polygon within this (a curved loop on its
#: certified ``FLAT_EPS`` polygon, closeness included)
POLY_EPS = 1e-3


def arc_radius_tol(r: float) -> float:
    """How far the end of an arc may be off the circle through its start (rounded coordinates)."""
    return max(1e-3, 1e-4 * r)


#: BHD1 WP08 (frozen thresholds arc_snap_mm / arc_snap_rel): a model's arc whose end radii differ by more than
#: :func:`arc_radius_tol` but at most min(ARC_SNAP_MM, ARC_SNAP_REL · r) is rounding, normalized by :func:`normalize_arcs`.
ARC_SNAP_MM = 0.01
ARC_SNAP_REL = 0.001


def _bisector_centre(p0: Sequence[float], p1: Sequence[float], c: Sequence[float]) -> Vec2:
    """The point of the perpendicular bisector of ``p0``–``p1`` nearest ``c``: equidistant from both ends, on the side
    of the chord ``c`` is on (the arc's sense and sweep side are kept)."""
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    n = math.hypot(dx, dy)
    nx, ny = -dy / n, dx / n
    d = (c[0] - mx) * nx + (c[1] - my) * ny
    return (mx + d * nx, my + d * ny)


def _mm(v: float) -> str:
    """A coordinate in fixed decimals (0.000001 mm, trailing zeros dropped): copied back it stays within the arc
    tolerance at any drawing size (``:g`` keeps 6 significant digits: 0.01 mm at 1000 mm)."""
    text = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _pt2(p: Sequence[float]) -> str:
    return f"({_mm(p[0])}, {_mm(p[1])})"


def _xy(v: Any) -> Vec2 | None:
    ok = (isinstance(v, (list, tuple)) and len(v) == 2
          and all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in v))
    return (float(v[0]), float(v[1])) if ok else None


def normalize_arcs(items: list[Any], owner: Literal["op", "requirement"]) -> tuple[list[Any], list[dict[str, Any]], float | None]:
    """Raw (model) ops or requirements with every centre arc of every loop / path (a dict with ``start`` and
    ``segments``) whose end radii differ by more than :func:`arc_radius_tol` but at most the snap moved onto its ends'
    perpendicular bisector (:func:`_bisector_centre`): both ends stay, one radius. Returns the new list (the input is
    not changed), one ``arc_center_normalized`` record per moved centre, and the largest end-radius difference left
    beyond the snap (None: none) — validation still rejects those, the tolerance is unchanged."""
    records: list[dict[str, Any]] = []
    worst: float | None = None

    def loop(node: dict[str, Any], path: str, item_id: Any) -> list[Any]:
        nonlocal worst
        cur, out = _xy(node.get("start")), []
        for i, s in enumerate(node["segments"]):
            to, c = _xy(s.get("to")), _xy(s.get("center"))
            if s.get("kind") == "arc" and cur is not None and to is not None and c is not None and math.dist(cur, to) >= EPS_LEN:
                r0, r1 = math.dist(cur, c), math.dist(to, c)
                tol, snap, dev = arc_radius_tol(r0), min(ARC_SNAP_MM, ARC_SNAP_REL * min(r0, r1)), abs(r0 - r1)
                if tol < dev <= snap:
                    centre = _bisector_centre(cur, to, c)
                    s = {**s, "center": [centre[0], centre[1]]}
                    records.append({"kind": "arc_center_normalized", owner: item_id, "path": path, "segment": i + 1,
                                    "center_before": list(c), "center_after": list(centre), "r_before": [r0, r1],
                                    "r_after": math.dist(cur, centre), "deviation_mm": dev, "tolerance_mm": tol, "snap_mm": snap})
                elif dev > tol and r0 >= 1e-3:
                    worst = max(worst or 0.0, dev)
            cur = to
            out.append(s)
        return out

    def walk(node: Any, path: str, item_id: Any) -> Any:
        if isinstance(node, list):
            return [walk(v, f"{path}[{i}]", item_id) for i, v in enumerate(node)]
        if not isinstance(node, dict):
            return node
        out = {k: walk(v, f"{path}.{k}" if path else k, item_id) for k, v in node.items() if k != "segments"}
        if "segments" in node:
            out["segments"] = (loop(node, path, item_id) if isinstance(node["segments"], list)
                               and all(isinstance(s, dict) for s in node["segments"]) else node["segments"])
        return {k: out[k] for k in node}

    return [walk(item, "", item.get("id") if isinstance(item, dict) else None) for item in items], records, worst


def normalize_reply_arcs(data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    """:func:`normalize_arcs` of a model reply's ``ops`` and ``requirements`` (the same function for both, so they keep
    one geometry): the new reply (the input is not changed), the records and the largest mismatch left (None: none).
    What every reader of a raw reply applies before validating it (the modeling agent, the retry draft selection)."""
    data, records, worst = dict(data), [], []
    for key, owner in (("ops", "op"), ("requirements", "requirement")):
        if isinstance(data.get(key), list):
            data[key], found, left = normalize_arcs(data[key], owner)  # type: ignore[arg-type]
            records += found
            worst += [left] if left is not None else []
    return data, records, max(worst, default=None)


def arc_normalization_line(r: dict[str, Any]) -> str:
    """The assumption line of one :func:`normalize_arcs` record."""
    who = r.get("op") or r.get("requirement")
    return (f"arc_center_normalized: {who} {r['path']} segment {r['segment']}: centre {_pt2(r['center_before'])} -> "
            f"{_pt2(r['center_after'])}; "
            f"end radii {r['r_before'][0]:g} / {r['r_before'][1]:g} differed by {r['deviation_mm']:.4g} mm (tolerance "
            f"{r['tolerance_mm']:g} mm, snap {r['snap_mm']:g} mm): both ends kept, radius {r['r_after']:g}")


# --------------------------------------------------------------------------- #
# Small vector helpers
# --------------------------------------------------------------------------- #


def _add3(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul3(a: Sequence[float], s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot3(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross3(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def unit3(v: Sequence[float]) -> Vec3:
    n = math.sqrt(dot3(v, v))
    if n < 1e-12:
        raise ValueError("zero-length vector")
    return (v[0] / n, v[1] / n, v[2] / n)


def default_x(normal: Sequence[float]) -> Vec3:
    """In-plane x axis for a plane with this normal: the dominant-axis rule of ``ops.hole_frame`` (Z-dominant → X,
    X-dominant → Y, Y-dominant → X, projected into the plane)."""
    d = unit3(normal)
    ax, ay, az = abs(d[0]), abs(d[1]), abs(d[2])
    if az >= ax and az >= ay:
        ref: Vec3 = (1.0, 0.0, 0.0)
    elif ax >= ay:
        ref = (0.0, 1.0, 0.0)
    else:
        ref = (1.0, 0.0, 0.0)
    return unit3(_add3(ref, _mul3(d, -dot3(ref, d))))


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Frame:
    """An orthonormal right-handed frame (``z`` = plane normal, ``y = z × x``)."""

    origin: Vec3
    x: Vec3
    y: Vec3
    z: Vec3

    @staticmethod
    def make(origin: Sequence[float], z: Sequence[float], x: Sequence[float] | None = None) -> "Frame":
        zz = unit3(z)
        if x is None:
            xx = default_x(zz)
        else:
            xp = _add3(x, _mul3(zz, -dot3(x, zz)))
            if math.sqrt(dot3(xp, xp)) < 1e-9:
                raise ValueError("x_dir is parallel to the normal")
            xx = unit3(xp)
        return Frame(tuple(float(c) for c in origin), xx, cross3(zz, xx), zz)  # type: ignore[arg-type]

    def point(self, u: float, v: float, w: float = 0.0) -> Vec3:
        o, x, y, z = self.origin, self.x, self.y, self.z
        return (o[0] + u * x[0] + v * y[0] + w * z[0], o[1] + u * x[1] + v * y[1] + w * z[1], o[2] + u * x[2] + v * y[2] + w * z[2])

    def vector(self, u: float, v: float, w: float = 0.0) -> Vec3:
        x, y, z = self.x, self.y, self.z
        return (u * x[0] + v * y[0] + w * z[0], u * x[1] + v * y[1] + w * z[1], u * x[2] + v * y[2] + w * z[2])

    def local(self, p: Sequence[float]) -> Vec3:
        d = (p[0] - self.origin[0], p[1] - self.origin[1], p[2] - self.origin[2])
        return (dot3(d, self.x), dot3(d, self.y), dot3(d, self.z))

    def moved(self, u: float = 0.0, v: float = 0.0, w: float = 0.0) -> "Frame":
        return Frame(self.point(u, v, w), self.x, self.y, self.z)

    def rotated(self, deg: float) -> "Frame":
        """Rotated about its normal (counter-clockwise seen from the normal)."""
        if abs(deg) < 1e-12:
            return self
        a = math.radians(deg)
        x = unit3(_add3(_mul3(self.x, math.cos(a)), _mul3(self.y, math.sin(a))))
        return Frame(self.origin, x, cross3(self.z, x), self.z)

    def flipped(self) -> "Frame":
        """Normal reversed, x kept (y follows)."""
        z = _mul3(self.z, -1.0)
        return Frame(self.origin, self.x, cross3(z, self.x), z)


NAMED_PLANES: dict[str, Frame] = {
    "XY": Frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "XZ": Frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "YZ": Frame((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
}


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


def _finite(v: Iterable[float], what: str) -> None:
    if not all(math.isfinite(float(c)) for c in v):
        raise ValueError(f"{what} must be finite numbers")


class Workplane(BaseModel):
    """An arbitrary plane: ``origin``, ``normal`` and the in-plane ``x_dir`` (optional; projected into the plane)."""

    model_config = ConfigDict(extra="forbid")
    origin: Vec3 = (0.0, 0.0, 0.0)
    normal: Vec3 = (0.0, 0.0, 1.0)
    x_dir: Vec3 | None = None

    @model_validator(mode="after")
    def _check(self) -> "Workplane":
        _finite(self.origin, "origin")
        _finite(self.normal, "normal")
        if dot3(self.normal, self.normal) < 1e-12:
            raise ValueError("normal must be a non-zero vector")
        if self.x_dir is not None:
            _finite(self.x_dir, "x_dir")
            n, x = unit3(self.normal), self.x_dir
            if dot3(x, x) < 1e-12:
                raise ValueError("x_dir must be a non-zero vector")
            if abs(dot3(n, unit3(x))) > math.cos(math.radians(1.0)):
                raise ValueError("x_dir must not be parallel to the normal (it is projected into the plane)")
        return self

    def frame(self) -> Frame:
        return Frame.make(self.origin, self.normal, self.x_dir)


DATUM_REF_RE = re.compile(r"^(origin|F-\d{2,}\.[A-Za-z0-9_.\[\]]{1,40})$")


class DatumRef(BaseModel):
    """A plane taken from a named datum of an earlier op (``F-01.top``, ``F-03.end`` …, see :mod:`app.cad.datums`):
    its origin and normal (the outward normal for a face datum), shifted by ``offset`` along the normal; ``flip``
    reverses the normal. A datum the earlier ops no longer produce fails the build with ``datum_missing``."""

    model_config = ConfigDict(extra="forbid")
    ref: str
    offset: float = 0.0
    flip: bool = False

    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        if not DATUM_REF_RE.match(v):
            raise ValueError('ref must name a datum like "F-01.top", "F-02.axis" or "origin"')
        return v

    @property
    def op_id(self) -> str | None:
        return None if self.ref == "origin" else self.ref.split(".", 1)[0]


PlaneName = Literal["XY", "XZ", "YZ"]
PlaneSpec = Union[PlaneName, Workplane, DatumRef]


class LineSeg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["line"] = "line"
    to: Vec2


class ArcSeg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["arc"] = "arc"
    to: Vec2
    center: Vec2
    ccw: bool = True


class BezierSeg(BaseModel):
    """A Bezier curve from the current point to ``to``; ``ctrl`` are the degree − 1 control points between them (the
    curve passes through neither): degree 2 = one point, degree 3 = two. ``weights`` (one per control point, current
    point first, positive, dimensionless) make it rational; omitted = all 1 (and left out of the dump)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["bezier"] = "bezier"
    degree: int = Field(description="2 or 3")
    ctrl: list[Vec2] = Field(max_length=64, description="degree − 1 points")
    to: Vec2
    weights: list[float] | None = Field(default=None, max_length=4, exclude_if=lambda v: v is None,
                                        description="degree + 1 positive weights (rational Bezier); omitted = all 1")


class BSplineSeg(BaseModel):
    """A clamped, non-rational B-spline from the current point to ``to``: its poles are the current point, ``ctrl`` and
    ``to`` (4–16 poles); ``knots`` are explicit (poles + degree + 1 values, non-decreasing, the first and last
    degree + 1 equal)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["bspline"] = "bspline"
    degree: int = Field(description="2 or 3")
    ctrl: list[Vec2] = Field(max_length=64, description="inner poles")
    to: Vec2
    knots: list[float] = Field(max_length=128, description="poles + degree + 1, clamped")


#: Loop segments (profiles, holes, loft sections, requirement contours); a sweep path takes lines and arcs only.
Segment = Annotated[Union[LineSeg, ArcSeg, BezierSeg, BSplineSeg], Field(discriminator="kind")]
PathSegment = Annotated[Union[LineSeg, ArcSeg], Field(discriminator="kind")]
CURVE_KINDS = ("bezier", "bspline")


class Loop(BaseModel):
    """A closed loop (a hole of a sketch profile)."""

    model_config = ConfigDict(extra="forbid")
    start: Vec2
    segments: list[Segment] = Field(min_length=1, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def _check(self) -> "Loop":
        resolve_loop(self.start, self.segments, what="hole loop")
        return self


class ContourSource(BaseModel):
    """Server provenance of a sketch resolved from drawing contour ids (``app.cad.source_contours``): the ids, the
    frame-local origin and scale used, and the SHA-256 of the source geometry. Never written by a model."""

    model_config = ConfigDict(extra="forbid")
    contour: str
    holes: list[str] = Field(default_factory=list)
    origin: Vec2
    scale: float
    sha256: str


class SketchProfile(BaseModel):
    """A closed outline of lines, arcs and Bezier / B-spline curves (``start`` + ``segments``) with optional inner loops
    (``holes``)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["sketch"] = "sketch"
    start: Vec2
    segments: list[Segment] = Field(min_length=1, max_length=MAX_SEGMENTS)
    holes: list[Loop] = Field(default_factory=list, max_length=64)
    # Resolved from drawing contours (BHD1 WP06 C26); left out of dumps and of the model's schema when unset.
    source: SkipJsonSchema[ContourSource | None] = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def _check(self) -> "SketchProfile":
        outer = resolve_loop(self.start, self.segments, what="outline")
        inner = [resolve_loop(h.start, h.segments, what=f"hole loop {i + 1}") for i, h in enumerate(self.holes)]
        check_holes(outer, inner)
        return self

    def loops(self) -> tuple[list["Seg"], list[list["Seg"]]]:
        return resolve_loop(self.start, self.segments), [resolve_loop(h.start, h.segments) for h in self.holes]


class CurveProfile(BaseModel):
    """An open chain of lines, arcs and Bezier / B-spline curves in plane coordinates (``start`` + ``segments``, each
    from where the previous ended; never closed with a line, corners allowed): the wire of an open surface (surface
    ops, 11-05-surface-body-lifecycle)."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["curve"] = "curve"
    start: Vec2
    segments: list[Segment] = Field(min_length=1, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def _check(self) -> "CurveProfile":
        resolve_chain(self.start, self.segments)
        return self

    def chain(self) -> list["Seg"]:
        return resolve_chain(self.start, self.segments)


class PathSpec(BaseModel):
    """An open, tangent-continuous path of lines and arcs in a plane (sweeps)."""

    model_config = ConfigDict(extra="forbid")
    start: Vec2
    segments: list[PathSegment] = Field(min_length=1, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def _check(self) -> "PathSpec":
        resolve_path(self.start, self.segments)
        return self


# --------------------------------------------------------------------------- #
# Resolved segments
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Seg:
    """A resolved segment. ``sweep`` is signed (+ = counter-clockwise), ±2π for a full circle. A ``curve`` segment holds
    its Bezier / B-spline ``curve`` (from ``p0`` to ``p1``); its parameter t ∈ [0, 1] is the curve's own parameter,
    normalized over the domain (not arc length)."""

    kind: Literal["line", "arc", "curve"]
    p0: Vec2
    p1: Vec2
    center: Vec2 | None = None
    radius: float = 0.0
    a0: float = 0.0
    sweep: float = 0.0
    curve: Curve | None = None

    @property
    def length(self) -> float:
        if self.kind == "line":
            return math.dist(self.p0, self.p1)
        if self.curve is not None:
            return _curve_length(self.curve)
        return abs(self.sweep) * self.radius

    def point(self, t: float) -> Vec2:
        if self.kind == "line":
            return (self.p0[0] + t * (self.p1[0] - self.p0[0]), self.p0[1] + t * (self.p1[1] - self.p0[1]))
        if self.curve is not None:
            return self.curve.at(t)  # type: ignore[return-value]
        a = self.a0 + t * self.sweep
        c = self.center
        assert c is not None
        return (c[0] + self.radius * math.cos(a), c[1] + self.radius * math.sin(a))

    def tangent(self, t: float) -> Vec2:
        """Unit travel direction at parameter t."""
        if self.kind == "line":
            dx, dy = self.p1[0] - self.p0[0], self.p1[1] - self.p0[1]
            n = math.hypot(dx, dy)
            return (dx / n, dy / n)
        if self.curve is not None:
            a, b = self.curve.domain
            dx, dy = self.curve.deriv(a + t * (b - a))
            n = math.hypot(dx, dy)
            if n < 1e-12:  # a repeated end pole: the direction is the limit toward the next distinct point
                p, q = self.point(max(0.0, t - 1e-6)), self.point(min(1.0, t + 1e-6))
                dx, dy = q[0] - p[0], q[1] - p[1]
                n = math.hypot(dx, dy)
            return (dx / n, dy / n)
        a = self.a0 + t * self.sweep
        s = 1.0 if self.sweep > 0 else -1.0
        return (-math.sin(a) * s, math.cos(a) * s)

    def reversed(self) -> "Seg":
        if self.kind == "line":
            return Seg("line", self.p1, self.p0)
        if self.curve is not None:
            return Seg("curve", self.p1, self.p0, curve=self.curve.reversed())
        return Seg("arc", self.p1, self.p0, self.center, self.radius, self.a0 + self.sweep, -self.sweep)

    def ended_at(self, p: Vec2) -> "Seg":
        """The same segment with its end point moved onto ``p`` (closing a loop within ``CLOSE_SNAP``)."""
        if self.curve is None:
            return Seg(self.kind, self.p0, p, self.center, self.radius, self.a0, self.sweep)
        c = self.curve
        poles = [*c.poles[:-1], p]
        moved = (Curve.bezier(poles, c.degree, weights=c.weights) if c.knots is None
                 else Curve.bspline(poles, c.knots, c.degree))
        return Seg("curve", self.p0, p, curve=moved)

    def as_dict(self) -> dict[str, Any]:
        """The segment in op form (``to`` / ``center`` / ``ccw``; ``degree`` / ``ctrl`` / ``knots`` of a curve)."""
        if self.kind == "line":
            return {"kind": "line", "to": [self.p1[0], self.p1[1]]}
        if self.curve is not None:
            c = self.curve
            out: dict[str, Any] = {"kind": "bezier" if c.knots is None else "bspline", "degree": c.degree,
                                   "ctrl": [[p[0], p[1]] for p in c.poles[1:-1]], "to": [self.p1[0], self.p1[1]]}
            if c.knots is not None:
                out["knots"] = list(c.knots)
            if c.weights is not None:
                out["weights"] = list(c.weights)
            return out
        assert self.center is not None
        return {"kind": "arc", "to": [self.p1[0], self.p1[1]], "center": [self.center[0], self.center[1]], "ccw": self.sweep > 0}


@functools.lru_cache(maxsize=4096)
def _curve_length(c: Curve) -> float:
    return c.length()


@functools.lru_cache(maxsize=4096)
def _curve_flat(c: Curve, eps: float = FLAT_EPS) -> tuple[Vec2, ...]:
    """The curve's polyline within ``eps`` (start and end included), shared by every measure that flattens it."""
    return tuple(c.flatten(eps))  # type: ignore[arg-type]


def _curve_seg(cur: Vec2, s: Any, kind: str, to: Vec2, where: str) -> Seg:
    """A ``bezier`` / ``bspline`` segment from ``cur`` resolved into its exact :class:`Curve`; invalid data is rejected
    naming the segment and the field (never corrected: no degree, point or knot is changed)."""

    def get(name: str) -> Any:
        return getattr(s, name) if hasattr(s, name) else s.get(name) if isinstance(s, dict) else None

    try:
        degree = get("degree")
        if isinstance(degree, bool) or not isinstance(degree, int):
            raise CurveError("degree", f"degree must be an integer, got {degree!r}")
        poles = [cur, *[tuple(p) for p in get("ctrl") or []], to]
        curve = (Curve.bezier(poles, degree, weights=get("weights")) if kind == "bezier"
                 else Curve.bspline(poles, list(get("knots") or []), degree))
    except CurveError as exc:
        msg = str(exc)
        raise ValueError(f"{where}: {msg if msg.startswith(exc.field) else f'{exc.field}: {msg}'}") from exc
    return Seg("curve", cur, to, curve=curve)


def _resolve(start: Sequence[float], segments: Sequence[Any], *, closed: bool, what: str) -> list[Seg]:
    if not segments:
        raise ValueError(f"{what}: needs at least one segment")
    if len(segments) > MAX_SEGMENTS:
        raise ValueError(f"{what}: at most {MAX_SEGMENTS} segments")
    cur: Vec2 = (float(start[0]), float(start[1]))
    _finite(cur, f"{what} start")
    out: list[Seg] = []
    for i, s in enumerate(segments):
        kind = s.kind if hasattr(s, "kind") else s["kind"]
        to_raw = s.to if hasattr(s, "to") else s["to"]
        to: Vec2 = (float(to_raw[0]), float(to_raw[1]))
        _finite(to, f"{what} segment {i + 1}" + (f" ({kind}) to" if kind in CURVE_KINDS else ""))
        if kind == "line":
            if math.dist(cur, to) < EPS_LEN:
                raise ValueError(f"{what} segment {i + 1} (line) has zero length")
            out.append(Seg("line", cur, to))
        elif kind in CURVE_KINDS:
            out.append(_curve_seg(cur, s, kind, to, f"{what} segment {i + 1} ({kind})"))
        else:
            c_raw = s.center if hasattr(s, "center") else s["center"]
            ccw = bool(s.ccw if hasattr(s, "ccw") else s.get("ccw", True))
            c: Vec2 = (float(c_raw[0]), float(c_raw[1]))
            _finite(c, f"{what} segment {i + 1} centre")
            r0, r1 = math.dist(cur, c), math.dist(to, c)
            if r0 < 1e-3:
                raise ValueError(f"{what} segment {i + 1} (arc): the start point is on the centre (radius 0)")
            if abs(r0 - r1) > arc_radius_tol(r0):
                fit = _bisector_centre(cur, to, c) if math.dist(cur, to) >= EPS_LEN else None
                hint = (f"; keep both ends and put the centre on their perpendicular bisector, e.g. {_pt2(fit)} "
                        f"(radius {math.dist(cur, fit):g}), or correct the end that is off the circle" if fit else "")
                raise ValueError(f"{what} segment {i + 1} (arc): the start {_pt2(cur)} is {r0:g} from the centre {_pt2(c)} "
                                 f"but the end {_pt2(to)} is {r1:g}; both ends must lie on one circle around center "
                                 f"(allowed difference {arc_radius_tol(r0):g} mm, here {abs(r0 - r1):.4g} mm){hint}")
            a0 = math.atan2(cur[1] - c[1], cur[0] - c[0])
            if math.dist(cur, to) < EPS_LEN:
                if not closed or len(segments) != 1:
                    raise ValueError(f"{what} segment {i + 1} (arc) ends where it starts; a full circle must be the only "
                                     "segment of its loop")
                sweep = 2 * math.pi if ccw else -2 * math.pi
            else:
                a1 = math.atan2(to[1] - c[1], to[0] - c[0])
                d = (a1 - a0) % (2 * math.pi)
                sweep = d if ccw else d - 2 * math.pi
                if abs(sweep) < 1e-9:
                    raise ValueError(f"{what} segment {i + 1} (arc) has zero length")
            out.append(Seg("arc", cur, to, c, 0.5 * (r0 + r1), a0, sweep))
        cur = to
    if closed:
        s0: Vec2 = (float(start[0]), float(start[1]))
        gap = math.dist(cur, s0)
        if gap > CLOSE_SNAP and any(g.kind == "curve" for g in out):
            raise ValueError(f"{what}: the loop ends {gap:g} mm from its start; a loop with Bezier / B-spline segments must "
                             "end on its start (state the closing segment: a straight closing line is never added)")
        if gap > CLOSE_SNAP:
            out.append(Seg("line", cur, s0))
        elif gap > 0:  # snap the last end point onto the start so the loop is exactly closed
            out[-1] = out[-1].ended_at(s0)
    return out


def resolve_loop(start: Sequence[float], segments: Sequence[Any], *, what: str = "profile") -> list[Seg]:
    """Resolve and validate a closed loop (auto-closed with a line unless it holds a curve). Raises ``ValueError`` with
    a precise message."""
    segs = _resolve(start, segments, closed=True, what=what)
    area = loop_area(segs)
    if abs(area) < 1e-9:
        raise ValueError(f"{what}: the loop encloses no area")
    if loop_self_intersects(segs):
        message = f"{what}: the loop crosses itself" + (
            f" (or comes within {2 * FLAT_EPS:g} mm of itself)" if _curved(segs) else "")
        # The original predicate decides validity. Its bounded diagnostic cannot admit,
        # modify or automatically repair a loop, even if measurement is unavailable.
        raise PydanticCustomError(SKETCH_PREFLIGHT_CODE, "{message}",
                                  {"message": message, "diagnostic": loop_interference_diagnostic(
                                      segs, what=what, input_segment_count=len(segments))})
    return segs


def resolve_path(start: Sequence[float], segments: Sequence[Any], *, what: str = "path") -> list[Seg]:
    """Resolve and validate an open, tangent-continuous path."""
    segs = _resolve(start, segments, closed=False, what=what)
    if math.dist(segs[0].p0, segs[-1].p1) < EPS_LEN:
        raise ValueError(f"{what}: a closed path is not supported for sweeps (use revolve for a ring)")
    cos_tol = math.cos(math.radians(TANGENT_TOL_DEG))
    for i, (a, b) in enumerate(zip(segs, segs[1:])):
        ta, tb = a.tangent(1.0), b.tangent(0.0)
        if ta[0] * tb[0] + ta[1] * tb[1] < cos_tol:
            ang = math.degrees(math.acos(max(-1.0, min(1.0, ta[0] * tb[0] + ta[1] * tb[1]))))
            raise ValueError(f"{what}: segments {i + 1} and {i + 2} meet at a {ang:.2f}° corner; a sweep path must be tangent "
                             "continuous (put an arc between them)")
    if polyline_self_intersects(polygonize(segs, POLY_EPS), closed=False):
        raise ValueError(f"{what}: the path crosses itself")
    return segs


def resolve_chain(start: Sequence[float], segments: Sequence[Any], *, what: str = "curve") -> list[Seg]:
    """Resolve and validate an open chain (:class:`CurveProfile`): it must not end on its start (a closed outline is a
    profile) nor cross itself; corners are allowed."""
    segs = _resolve(start, segments, closed=False, what=what)
    if math.dist(segs[0].p0, segs[-1].p1) < EPS_LEN:
        raise ValueError(f"{what}: the chain ends on its start; a closed outline is a profile (rect, circle, sketch …)")
    if polyline_self_intersects(polygonize(segs, POLY_EPS), closed=False):
        raise ValueError(f"{what}: the chain crosses itself")
    return segs


def wire_loop(p: Any, what: str = "outline") -> tuple[list[Seg], bool]:
    """The wire of a surface op's outline as (segments, closed): an open ``curve`` chain, or a profile's one closed
    outline (a surface swept from a wire has no holes: inner loops are refused)."""
    if p.kind == "curve":
        return p.chain(), False
    outer, holes = profile_loops(p)
    if holes:
        raise ValueError(f"{what}: one outline without inner loops (the surface of a wire has no holes)")
    return outer, True


# --------------------------------------------------------------------------- #
# Exact measures of line / arc loops
# --------------------------------------------------------------------------- #


def _arc_terms(s: Seg) -> tuple[float, float, float]:
    """(∮ x dy − y dx, ∮ x² dy, ∮ y² dx) over one arc (exact)."""
    assert s.center is not None
    cx, cy, r = s.center[0], s.center[1], s.radius
    a0, a1 = s.a0, s.a0 + s.sweep
    d_sin, d_cos = math.sin(a1) - math.sin(a0), math.cos(a1) - math.cos(a0)
    green = r * r * s.sweep + cx * r * d_sin - cy * r * d_cos

    def i_cos2(a: float) -> float:
        return a / 2 + math.sin(2 * a) / 4

    def i_cos3(a: float) -> float:
        return math.sin(a) - math.sin(a) ** 3 / 3

    def i_sin2(a: float) -> float:
        return a / 2 - math.sin(2 * a) / 4

    def i_sin3(a: float) -> float:
        return -math.cos(a) + math.cos(a) ** 3 / 3

    x2dy = cx * cx * r * d_sin + 2 * cx * r * r * (i_cos2(a1) - i_cos2(a0)) + r ** 3 * (i_cos3(a1) - i_cos3(a0))
    y2dx = -(cy * cy * r * (-d_cos) + 2 * cy * r * r * (i_sin2(a1) - i_sin2(a0)) + r ** 3 * (i_sin3(a1) - i_sin3(a0)))
    return green, x2dy, y2dx


def _sub_pieces(pc: Piece, levels: int) -> list[Piece]:
    out = [pc]
    for _ in range(levels):
        out = [h for q in out for h in q.split(0.5)]
    return out


@functools.lru_cache(maxsize=4096)
def _curve_terms(c: Curve) -> tuple[float, float, float]:
    """(∮ x dy − y dx, ∮ x² dy, ∮ y² dx) over a curve: per polynomial piece by 5-point Gauss–Legendre, exact (the
    integrands of a cubic piece have degree ≤ 8); a rational piece on 16 sub-pieces (smooth integrand, error far below
    the flattening tolerance)."""
    out = [0.0, 0.0, 0.0]
    for pc in (q for p in c.pieces for q in ([p] if p.w is None else _sub_pieces(p, 4))):

        def terms(s: float, pc: Piece = pc) -> tuple[float, float, float]:
            (x, y), (dx, dy) = pc.point(s), pc.deriv(s)
            return x * dy - y * dx, x * x * dy, y * y * dx

        for k in range(3):
            out[k] += gauss_legendre(lambda s, k=k: terms(s)[k])
    return out[0], out[1], out[2]


def _seg_terms(s: Seg) -> tuple[float, float, float]:
    if s.curve is not None:
        return _curve_terms(s.curve)
    if s.kind == "arc":
        return _arc_terms(s)
    (x0, y0), (x1, y1) = s.p0, s.p1
    return (x0 * y1 - x1 * y0, (y1 - y0) * (x0 * x0 + x0 * x1 + x1 * x1) / 3.0, (x1 - x0) * (y0 * y0 + y0 * y1 + y1 * y1) / 3.0)


def loop_area(segs: Sequence[Seg]) -> float:
    """Signed area (counter-clockwise positive)."""
    return 0.5 * sum(_seg_terms(s)[0] for s in segs)


def loop_area_centroid(segs: Sequence[Seg]) -> tuple[float, tuple[float, float]]:
    """(signed area, centroid) of the region a loop encloses (exact for lines and arcs)."""
    g = x2 = y2 = 0.0
    for s in segs:
        a, b, c = _seg_terms(s)
        g += a
        x2 += b
        y2 += c
    area = 0.5 * g
    if abs(area) < 1e-15:
        return 0.0, (0.0, 0.0)
    return area, (x2 / (2 * area), -y2 / (2 * area))


def loop_length(segs: Sequence[Seg]) -> float:
    return sum(s.length for s in segs)


def region_area_centroid(outer: Sequence[Seg], holes: Sequence[Sequence[Seg]] = ()) -> tuple[float, tuple[float, float]]:
    """(area > 0, centroid) of an outline minus its holes."""
    a, c = loop_area_centroid(outer)
    a = abs(a)
    mx, my = a * c[0], a * c[1]
    for h in holes:
        ah, ch = loop_area_centroid(h)
        ah = abs(ah)
        a -= ah
        mx -= ah * ch[0]
        my -= ah * ch[1]
    return a, ((mx / a, my / a) if a > 1e-15 else (0.0, 0.0))


def _angle_in(a: float, s: Seg) -> bool:
    """Whether polar angle ``a`` lies on the arc's sweep."""
    if abs(s.sweep) >= 2 * math.pi - 1e-12:
        return True
    if s.sweep > 0:
        return (a - s.a0) % (2 * math.pi) <= s.sweep + 1e-12
    return (s.a0 - a) % (2 * math.pi) <= -s.sweep + 1e-12


def _deriv_roots(c: Sequence[float]) -> list[float]:
    """Parameters in (0, 1) where the derivative of the 1D Bezier polynomial with Bernstein coefficients ``c`` (degree
    ≤ 3) vanishes: its extremes inside the piece."""
    n = len(c) - 1
    d = [n * (b - a) for a, b in zip(c, c[1:])]
    if len(d) == 2:
        roots = [d[0] / (d[0] - d[1])] if d[0] != d[1] else []
    elif len(d) == 3:  # d0 (1 − s)² + 2 d1 s (1 − s) + d2 s² in power form
        A, B, C = d[0] - 2 * d[1] + d[2], 2 * (d[1] - d[0]), d[0]
        if abs(A) < 1e-15 * max(1.0, abs(B), abs(C)):
            roots = [-C / B] if B != 0 else []
        else:
            disc = B * B - 4 * A * C
            if disc < 0:
                roots = []
            else:
                q = -0.5 * (B + math.copysign(math.sqrt(disc), B))
                roots = [q / A] + ([C / q] if q != 0 else [])
    else:
        roots = []
    return sorted(r for r in roots if 0.0 < r < 1.0)


def _power(b: Sequence[float]) -> list[float]:
    """Power-basis coefficients (constant first) of the polynomial with Bernstein coefficients ``b``."""
    n = len(b) - 1
    out = [0.0] * (n + 1)
    for i, bi in enumerate(b):
        for k in range(i, n + 1):
            out[k] += bi * math.comb(n, i) * math.comb(n - i, k - i) * (-1) ** (k - i)
    return out


def _peval(a: Sequence[float], s: float) -> float:
    v = 0.0
    for c in reversed(a):
        v = v * s + c
    return v


def _sign_changes(a: Sequence[float]) -> list[float]:
    """Parameters in (0, 1) where the power-basis polynomial ``a`` changes sign: its critical points split (0, 1) into
    monotone spans, each bisected when its ends differ in sign (a root of even multiplicity is no sign change)."""
    scale = max((abs(c) for c in a), default=0.0)
    a = list(a)
    while len(a) > 1 and abs(a[-1]) <= 1e-14 * scale:
        a.pop()
    if len(a) < 2 or scale == 0.0:
        return []
    cuts = [0.0, *_sign_changes([k * a[k] for k in range(1, len(a))]), 1.0]
    out = []
    for lo, hi in zip(cuts, cuts[1:]):
        flo, fhi = _peval(a, lo), _peval(a, hi)
        if flo * fhi >= 0:
            continue
        for _ in range(64):
            mid = 0.5 * (lo + hi)
            if (_peval(a, mid) > 0) == (flo > 0):
                lo = mid
            else:
                hi = mid
        out.append(0.5 * (lo + hi))
    return [t for t in out if 0.0 < t < 1.0]


def _extremes(pc: Piece, d: Sequence[float]) -> list[float]:
    """Parameters in (0, 1) where the piece's coordinate along ``d`` has an extreme: derivative roots of a polynomial
    piece; for a rational piece the sign changes of the numerator N′·D − N·D′ of (N / D)′."""
    if pc.w is None:
        return _deriv_roots([q[0] * d[0] + q[1] * d[1] for q in pc.pts])
    num = _power([w * (q[0] * d[0] + q[1] * d[1]) for w, q in zip(pc.w, pc.pts)])
    den = _power(list(pc.w))
    dn, dd = [k * num[k] for k in range(1, len(num))], [k * den[k] for k in range(1, len(den))]
    g = [0.0] * (len(num) + len(den))
    for i, x in enumerate(dn):
        for j, y in enumerate(den):
            g[i + j] += x * y
    for i, x in enumerate(num):
        for j, y in enumerate(dd):
            g[i + j] -= x * y
    return _sign_changes(g)


def _monotone_spans(pc: Piece, k: int) -> list[tuple[float, float]]:
    """``pc`` split at the extremes of coordinate ``k``: parameter ranges along which that coordinate is monotone."""
    cuts = [0.0, *_extremes(pc, (1.0, 0.0) if k == 0 else (0.0, 1.0)), 1.0]
    return list(zip(cuts, cuts[1:]))


def _curve_crossings(c: Curve, px: float, py: float) -> int:
    """How many times the curve crosses the ray y = py, x > px (half-open in y, as for lines: a span counts when its
    ends lie on different sides of ``y > py``)."""
    n = 0
    for pc in c.pieces:
        xs, ys = [q[0] for q in pc.pts], [q[1] for q in pc.pts]
        if min(ys) > py or max(ys) <= py or max(xs) <= px:  # convex hull: no crossing of that ray
            continue
        for a, b in _monotone_spans(pc, 1):
            ya, yb = pc.point(a)[1], pc.point(b)[1]
            if (ya > py) == (yb > py):
                continue
            if min(xs) > px:
                n += 1
                continue
            lo, hi = (a, b) if ya <= py else (b, a)  # y(lo) <= py < y(hi)
            for _ in range(60):
                mid = 0.5 * (lo + hi)
                if pc.point(mid)[1] > py:
                    hi = mid
                else:
                    lo = mid
            if pc.point(0.5 * (lo + hi))[0] > px:
                n += 1
    return n


@functools.lru_cache(maxsize=1024)
def _curve_cells(c: Curve) -> tuple[tuple[Piece, tuple[float, float, float, float]], ...]:
    """The curve's polynomial pieces split into 8 sub-pieces each, with the box of each one's control points (which
    holds the sub-piece: convex hull)."""
    out = []
    for pc in c.pieces:
        subs = [pc]
        for _ in range(3):
            subs = [h for q in subs for h in q.split(0.5)]
        for q in subs:
            xs, ys = [r[0] for r in q.pts], [r[1] for r in q.pts]
            out.append((q, (min(xs), min(ys), max(xs), max(ys))))
    return tuple(out)


def _piece_distance(pc: Piece, px: float, py: float) -> float:
    """Distance from (px, py) to a short polynomial piece: its ends, and Newton on (C − p) · C′ = 0 from the nearest of
    five samples (clamped to the piece; a stationary point that is not the nearest only adds a larger candidate)."""
    samples = [(t, pc.point(t)) for t in (0.0, 0.25, 0.5, 0.75, 1.0)]
    best, s = min((math.hypot(q[0] - px, q[1] - py), t) for t, q in samples)
    for _ in range(25):
        (x, y), (dx, dy), (ddx, ddy) = pc.point(s), pc.deriv(s), pc.deriv2(s)
        f = (x - px) * dx + (y - py) * dy
        df = dx * dx + dy * dy + (x - px) * ddx + (y - py) * ddy
        if df <= 1e-18:
            break
        s2 = min(1.0, max(0.0, s - f / df))
        if abs(s2 - s) < 1e-12:
            s = s2
            break
        s = s2
    x, y = pc.point(s)
    return min(best, math.hypot(x - px, y - py))


def _curve_distance(c: Curve, p: Sequence[float]) -> float:
    """Exact nearest distance to a curve: sub-pieces in order of the distance to their control boxes (a lower bound),
    each measured until the bound reaches the best distance found."""
    px, py = float(p[0]), float(p[1])
    cells = _curve_cells(c)
    order = sorted((math.hypot(max(b[0] - px, 0.0, px - b[2]), max(b[1] - py, 0.0, py - b[3])), i)
                   for i, (_, b) in enumerate(cells))
    best = math.inf
    for lb, i in order:
        if lb >= best:
            break
        best = min(best, _piece_distance(cells[i][0], px, py))
    return best


def seg_distance(p: Sequence[float], s: Seg) -> float:
    if s.curve is not None:
        return _curve_distance(s.curve, p)
    if s.kind == "line":
        (x0, y0), (x1, y1) = s.p0, s.p1
        dx, dy = x1 - x0, y1 - y0
        L2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((p[0] - x0) * dx + (p[1] - y0) * dy) / L2)) if L2 > 0 else 0.0
        return math.hypot(p[0] - x0 - t * dx, p[1] - y0 - t * dy)
    c = s.center
    assert c is not None
    a = math.atan2(p[1] - c[1], p[0] - c[0])
    if _angle_in(a, s):
        return abs(math.hypot(p[0] - c[0], p[1] - c[1]) - s.radius)
    return min(math.dist(p, s.p0), math.dist(p, s.p1))


def loop_distance(p: Sequence[float], segs: Sequence[Seg]) -> float:
    return min(seg_distance(p, s) for s in segs)


def _arc_y_pieces(s: Seg) -> list[tuple[float, float]]:
    """The arc split at its y extremes (θ = ±π/2): angle ranges (start, end) along the sweep, each y-monotone."""
    a0, a1 = s.a0, s.a0 + s.sweep
    lo, hi = min(a0, a1), max(a0, a1)
    cuts = [lo]
    k = math.ceil((lo - math.pi / 2) / math.pi)
    while True:
        t = math.pi / 2 + k * math.pi
        if t >= hi:
            break
        if t > lo:
            cuts.append(t)
        k += 1
    cuts.append(hi)
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]


def point_in_loop(p: Sequence[float], segs: Sequence[Seg]) -> bool:
    """Exact even-odd test with a horizontal ray toward +x (half-open rule at vertices)."""
    px, py = float(p[0]), float(p[1])
    inside = False
    for s in segs:
        if s.curve is not None:  # y-monotone spans of every polynomial piece
            inside ^= _curve_crossings(s.curve, px, py) % 2 == 1
            continue
        if s.kind == "line":
            (x0, y0), (x1, y1) = s.p0, s.p1
            if (y0 > py) != (y1 > py):
                x = x0 + (py - y0) * (x1 - x0) / (y1 - y0)
                if x > px:
                    inside = not inside
            continue
        c = s.center
        assert c is not None
        r = s.radius
        # The arc's own ends use its exact vertices, as the neighbouring segments do: a trig re-evaluation of an end
        # differs from the shared vertex in the last bits, and the half-open rule then counts a crossing at that
        # vertex twice or never (a valid ring refused as "not inside" at a probe level with a vertex).
        ends = {s.a0: s.p0[1], s.a0 + s.sweep: s.p1[1]}
        for t0, t1 in _arc_y_pieces(s):
            y0 = ends.get(t0, c[1] + r * math.sin(t0))
            y1 = ends.get(t1, c[1] + r * math.sin(t1))
            if (y0 > py) != (y1 > py):
                q = max(-1.0, min(1.0, (py - c[1]) / r))
                base = math.asin(q)
                cands = [base + 2 * math.pi * k for k in range(-3, 4)] + [math.pi - base + 2 * math.pi * k for k in range(-3, 4)]
                lo, hi = min(t0, t1), max(t0, t1)
                th = next((a for a in cands if lo - 1e-12 <= a <= hi + 1e-12), None)
                if th is not None and c[0] + r * math.cos(th) > px:
                    inside = not inside
    return inside


def point_in_region(p: Sequence[float], outer: Sequence[Seg], holes: Sequence[Sequence[Seg]] = ()) -> bool:
    return point_in_loop(p, outer) and not any(point_in_loop(p, h) for h in holes)


def loop_support(segs: Sequence[Seg], d: Sequence[float]) -> float:
    """max over the loop of (q · d) (exact; a curve's maxima per polynomial piece at its ends and derivative roots)."""
    best = -math.inf
    for s in segs:
        for q in (s.p0, s.p1):
            best = max(best, q[0] * d[0] + q[1] * d[1])
        if s.curve is not None:
            for pc in s.curve.pieces:
                c = [q[0] * d[0] + q[1] * d[1] for q in pc.pts]
                best = max(best, c[0], c[-1])
                if max(c) > best:  # the convex hull bound leaves room for an interior maximum
                    for t in _extremes(pc, d):
                        q = pc.point(t)
                        best = max(best, q[0] * d[0] + q[1] * d[1])
        elif s.kind == "arc":
            c = s.center
            assert c is not None
            n = math.hypot(d[0], d[1])
            if n > 0 and _angle_in(math.atan2(d[1], d[0]), s):
                best = max(best, c[0] * d[0] + c[1] * d[1] + s.radius * n)
    return best


def polygonize(segs: Sequence[Seg], eps: float = FLAT_EPS) -> list[Vec2]:
    """Vertices of a polyline within ``eps`` of the segments everywhere and they within ``eps`` of it (arcs by chords of
    sagitta ≤ ``eps``, curves by their certified flattening); the start point is not repeated, an open path keeps its
    end point."""
    pts: list[Vec2] = []
    for s in segs:
        pts.append(s.p0)
        if s.curve is not None:
            pts += _curve_flat(s.curve, eps)[1:-1]
        elif s.kind == "arc":
            half = math.acos(1.0 - eps / s.radius) if s.radius > eps else math.pi / 2
            n = max(2, math.ceil(abs(s.sweep) / (2 * half)))
            pts += [s.point(k / n) for k in range(1, n)]
    if segs and math.dist(segs[-1].p1, segs[0].p0) > CLOSE_SNAP:
        pts.append(segs[-1].p1)  # open path: keep its end point
    return pts


def _curved(segs: Sequence[Seg]) -> bool:
    return any(s.curve is not None for s in segs)


def _proper_cross(a: Vec2, b: Vec2, c: Vec2, d: Vec2) -> bool:
    def o(p: Vec2, q: Vec2, r: Vec2) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    eps = 1e-12
    o1, o2, o3, o4 = o(a, b, c), o(a, b, d), o(c, d, a), o(c, d, b)
    return ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and ((o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps))


def polyline_self_intersects(pts: Sequence[Vec2], closed: bool = True, *,
                             on_hit: Callable[[int, int, bool], None] | None = None) -> bool:
    n = len(pts)
    m = n if closed else n - 1
    if m < 3:
        return False
    edges = [(pts[i], pts[(i + 1) % n]) for i in range(m)]
    # sort by x-extent for a cheap sweep
    order = sorted(range(m), key=lambda i: min(edges[i][0][0], edges[i][1][0]))
    for oi, i in enumerate(order):
        a, b = edges[i]
        xmax = max(a[0], b[0])
        for j in order[oi + 1:]:
            c, d = edges[j]
            if min(c[0], d[0]) > xmax:
                break
            if abs(i - j) <= 1 or (closed and abs(i - j) == m - 1):
                continue
            if _proper_cross(a, b, c, d):
                if on_hit is not None:
                    on_hit(i, j, True)
                return True
    return False


#: Curved loops: edges of the flattening nearer than this along the loop are close through the loop itself and are not
#: compared for closeness (a curl that small still shows as a crossing: the flattening is 100 times finer).
NEAR_PATH = 100 * FLAT_EPS


def _point_seg(p: Vec2, a: Vec2, b: Vec2) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2)) if L2 > 0 else 0.0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _edges_meet(edges: Sequence[tuple[Vec2, Vec2]], gap: float, skip: Any, *,
                on_hit: Callable[[int, int, bool], None] | None = None) -> bool:
    """Whether two edges (``skip(i, j)`` false) cross or, for ``gap`` > 0, come within ``gap`` of each other (sweep
    over x, boxes apart in y skipped)."""
    n = len(edges)
    order = sorted(range(n), key=lambda i: min(edges[i][0][0], edges[i][1][0]))
    for oi in range(n):
        i = order[oi]
        a, b = edges[i]
        xmax = max(a[0], b[0]) + gap
        ylo, yhi = min(a[1], b[1]) - gap, max(a[1], b[1]) + gap
        for oj in range(oi + 1, n):
            j = order[oj]
            c, d = edges[j]
            if min(c[0], d[0]) > xmax:
                break
            if max(c[1], d[1]) < ylo or min(c[1], d[1]) > yhi or skip(i, j):
                continue
            crossing = _proper_cross(a, b, c, d)
            if crossing or (gap > 0 and min(_point_seg(a, c, d), _point_seg(b, c, d), _point_seg(c, a, b),
                                             _point_seg(d, a, b)) <= gap):
                if on_hit is not None:
                    on_hit(i, j, crossing)
                return True
    return False


def _closed_edges(pts: Sequence[Vec2]) -> list[tuple[Vec2, Vec2]]:
    return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]


def _loop_meets_itself(pts: Sequence[Vec2], gap: float, *,
                       on_hit: Callable[[int, int, bool], None] | None = None) -> bool:
    edges = _closed_edges(pts)
    cum = [0.0]
    for a, b in edges:
        cum.append(cum[-1] + math.dist(a, b))

    def near(i: int, j: int) -> bool:  # the shorter way along the loop between the two edges
        i, j = min(i, j), max(i, j)
        return min(cum[j] - cum[i + 1], cum[-1] - cum[j + 1] + cum[i]) < NEAR_PATH

    return _edges_meet(edges, gap, near, on_hit=on_hit)


def _loops_meet(a: Sequence[Vec2], b: Sequence[Vec2], gap: float) -> bool:
    ea = _closed_edges(a)
    return _edges_meet(ea + _closed_edges(b), gap, lambda i, j: (i < len(ea)) == (j < len(ea)))


def loop_self_intersects(segs: Sequence[Seg]) -> bool:
    """Whether a closed loop crosses itself: proper crossings of its polygon for lines and arcs; with a curve,
    certified on the ``FLAT_EPS`` flattening (both lie within ε of each other, so a loop that crosses or touches itself
    has two parts of its flattening within 2ε): a crossing, or parts more than ``NEAR_PATH`` apart along it within 2ε."""
    return _loop_interference_hit(tuple(segs)) is not None


@functools.lru_cache(maxsize=512)
def _loop_interference_hit(segs: tuple[Seg, ...]) -> tuple[int, int, bool] | None:
    """Capture the first rejecting pair in the original sweep, without a second diagnostic sweep."""
    found: list[tuple[int, int, bool]] = []
    capture = lambda i, j, crossing: found.append((i, j, crossing))
    if _curved(segs):
        _loop_meets_itself(polygonize(segs), 2 * FLAT_EPS, on_hit=capture)
    else:
        polyline_self_intersects(polygonize(segs, POLY_EPS), on_hit=capture)
    return found[0] if found else None


def loop_interference_diagnostic(segs: Sequence[Seg], *, what: str = "profile",
                                  input_segment_count: int | None = None) -> dict[str, Any]:
    """Explain the first unchanged rejecting sweep pair, within a separate finite record budget.

    Called only after rejection. Chord proximity is a certified-flattening guard, not an exact
    polynomial intersection, material tolerance, or original drawing measurement.
    """
    curved = _curved(segs)
    eps, gap = (FLAT_EPS, 2 * FLAT_EPS) if curved else (POLY_EPS, 0.0)
    input_count = len(segs) if input_segment_count is None else input_segment_count
    # A literal fallback must not run the same failing serializer/schema a second time.
    # The resolved loop can include the existing implicit closer after 256 input segments.
    fallback: dict[str, Any] = {"schema": "sketch-preflight-failure/1", "status": "unavailable",
        "authority": "candidate validity diagnosis only; not source facts, corrected geometry or acceptance",
        "method": "existing_flattening_sweep_first_rejecting_pair",
        "loop": what if isinstance(what, str) and 0 < len(what) <= 80 else "profile",
        "index_and_hash_basis": DIAGNOSTIC_LOOP_BASIS,
        "loop_sha256": None, "input_segment_count": input_count, "segment_count": len(segs),
        "implicit_closing_segment": len(segs) if len(segs) > input_count else None,
        "flattened_edge_count": 0, "flattening_epsilon_mm": eps, "distance_guard_mm": gap,
        "path_exclusion_mm": NEAR_PATH if curved else None, "witness": None,
        "unavailable_reason": "measurement_failed", "later_pairs_evaluated": False,
        "max_flattened_edges": 8192, "max_bytes": 8192}
    record = dict(fallback)
    try:
        loop_bytes = json.dumps(diagnostic_float_zeros({"start": segs[0].p0, "segments": [s.as_dict() for s in segs]}),
                               sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        record["loop_sha256"] = hashlib.sha256(loop_bytes).hexdigest()
        points = polygonize(segs, eps)
        record["flattened_edge_count"] = len(points)
        if len(points) > MAX_DIAGNOSTIC_EDGES:
            record["unavailable_reason"] = "record_limit"
            return validate_sketch_diagnostic(diagnostic_float_zeros(record))
        provenance = []
        for index, segment in enumerate(segs, 1):
            if segment.curve is not None:
                pieces = segment.curve.flat_pieces(eps)
                intervals = [(p.u0, p.u1) for p in pieces]
                kind = "bezier" if segment.curve.knots is None else "bspline"
            elif segment.kind == "arc":
                half = math.acos(1.0 - eps / segment.radius) if segment.radius > eps else math.pi / 2
                arc_piece_count = max(2, math.ceil(abs(segment.sweep) / (2 * half)))
                intervals = [(i / arc_piece_count, (i + 1) / arc_piece_count) for i in range(arc_piece_count)]
                kind = "arc"
            else:
                intervals, kind = [(0.0, 1.0)], "line"
            provenance.extend({"segment_index": index, "input_segment_index": index if index <= input_count else None,
                               "segment_kind": kind,
                               "parameter_interval": interval} for interval in intervals)
        edges = _closed_edges(points)
        if len(provenance) != len(edges):
            raise ValueError("diagnostic flattening provenance differs from validation")
        cum = [0.0]
        for a, b in edges:
            cum.append(cum[-1] + math.dist(a, b))

        def path_gap(i: int, j: int) -> float:
            i, j = min(i, j), max(i, j)
            return min(cum[j] - cum[i + 1], cum[-1] - cum[j + 1] + cum[i])

        hit = _loop_interference_hit(tuple(segs))
        if hit is None:
            record["unavailable_reason"] = "no_corresponding_hit"
            return validate_sketch_diagnostic(diagnostic_float_zeros(record))
        i, j, crossing = hit
        a, b = edges[i]
        c, d = edges[j]

        def projection(p: Vec2, q: Vec2, r: Vec2) -> Vec2:
            dx, dy = r[0] - q[0], r[1] - q[1]
            length2 = dx * dx + dy * dy
            t = max(0.0, min(1.0, ((p[0] - q[0]) * dx + (p[1] - q[1]) * dy) / length2)) if length2 > 0 else 0.0
            return (q[0] + t * dx, q[1] + t * dy)

        if crossing:
            ab, cd = (b[0] - a[0], b[1] - a[1]), (d[0] - c[0], d[1] - c[1])
            denominator = ab[0] * cd[1] - ab[1] * cd[0]
            t = ((c[0] - a[0]) * cd[1] - (c[1] - a[1]) * cd[0]) / denominator
            p = (a[0] + t * ab[0], a[1] + t * ab[1])
            closest, distance = (p, p), 0.0
        else:
            closest = min(((a, projection(a, c, d)), (b, projection(b, c, d)),
                           (projection(c, a, b), c), (projection(d, a, b), d)),
                          key=lambda pair: math.dist(*pair))
            distance = math.dist(*closest)
        record.update(status="measured", unavailable_reason=None, witness={
            "event": "proper_crossing" if crossing else "near_contact",
            "edges": tuple({**provenance[k], "flattened_edge_index": k, "chord": edges[k]} for k in (i, j)),
            "closest_chord_points": closest, "chord_distance_mm": distance,
            "shorter_path_gap_mm": path_gap(i, j) if curved else None})
        return validate_sketch_diagnostic(diagnostic_float_zeros(record))
    except Exception:
        # A failed diagnostic is not a failed validity check and cannot make its rejected loop valid.
        return fallback


def check_holes(outer: Sequence[Seg], holes: Sequence[Sequence[Seg]]) -> None:
    """Hole loops must lie inside the outline and not overlap each other (polygon approximation). With a curve,
    certified: loops whose flattenings neither cross nor come within 2ε are disjoint, so one point of a loop decides
    whether it lies inside another."""
    if any(_curved(lp) for lp in [outer, *holes]):
        gap = 2 * FLAT_EPS
        outer_flat, flats = polygonize(outer), [polygonize(h) for h in holes]
        for i, h in enumerate(holes):
            if _loops_meet(outer_flat, flats[i], gap) or not point_in_loop(flats[i][0], outer):
                raise ValueError(f"hole loop {i + 1} is not inside the outline: " + _ring_reason(
                    outer, outer_flat, h, flats[i], f"touches the outline or comes within {gap:g} mm of it"))
            for j in range(i):
                if (_loops_meet(flats[i], flats[j], gap) or point_in_loop(flats[i][0], holes[j])
                        or point_in_loop(flats[j][0], h)):
                    raise ValueError(f"hole loops {j + 1} and {i + 1} overlap (or come within {gap:g} mm)")
        return
    outer_poly = polygonize(outer, POLY_EPS)
    polys = [polygonize(h, POLY_EPS) for h in holes]
    for i, h in enumerate(holes):
        if not all(point_in_loop(q, outer) for q in polys[i]) or _loops_cross(outer_poly, polys[i]):
            raise ValueError(f"hole loop {i + 1} is not inside the outline: "
                             + _ring_reason(outer, outer_poly, h, polys[i], "touches the outline"))
        for j in range(i):
            if (any(point_in_loop(q, holes[j]) for q in polys[i]) or any(point_in_loop(q, h) for q in polys[j])
                    or _loops_cross(polys[i], polys[j])):
                raise ValueError(f"hole loops {j + 1} and {i + 1} overlap")


def _ring_reason(outer: Sequence[Seg], outer_flat: Sequence[Vec2], hole: Sequence[Seg], hole_flat: Sequence[Vec2],
                 touch: str) -> str:
    """Why a refused hole loop is not inside its outline (the refusal is decided by :func:`check_holes`; this only
    names it, so an invalid ring reads as its input problem, never as a reason to change the material)."""
    if _loops_cross(outer_flat, hole_flat):
        return "it crosses the outline"
    if point_in_loop(outer_flat[0], hole):
        return "it encloses the outline (the outer and inner loops are swapped)"
    if any(point_in_loop(q, outer) for q in hole_flat):
        return f"it {touch} (zero wall thickness)"
    return "it lies outside the outline"


def _loops_cross(a: Sequence[Vec2], b: Sequence[Vec2]) -> bool:
    """Whether two closed polylines properly cross (:func:`_loops_meet` without the closeness test: the x sweep looks
    only at edge pairs whose boxes overlap, so a hole far from another costs nothing)."""
    return _loops_meet(a, b, 0.0)


# --------------------------------------------------------------------------- #
# Profiles of every kind (duck-typed on ``kind``: rect / circle / slot / polygon / ring / ellipse / sketch)
# --------------------------------------------------------------------------- #


#: weight of the middle control point of a rational quadratic quarter of a circle / ellipse
QUARTER_WEIGHT = math.sqrt(0.5)


def ellipse_loop(a: float, b: float) -> list[Seg]:
    """An ellipse centred on 0 with semi-axis ``a`` along u and ``b`` along v, exactly: four rational quadratic Bezier
    quarters (the affine image of the circle's quarters), counter-clockwise from (a, 0)."""
    pts = [(a, 0.0), (0.0, b), (-a, 0.0), (0.0, -b)]
    out = []
    for i, p0 in enumerate(pts):
        p1 = pts[(i + 1) % 4]
        ctrl = (p0[0] + p1[0], p0[1] + p1[1])  # the corner of the bounding box between the two ends
        out.append(Seg("curve", p0, p1, curve=Curve.bezier([p0, ctrl, p1], 2, weights=[1.0, QUARTER_WEIGHT, 1.0])))
    return out


def _rect_without_straights(a: float, b: float, cr: float) -> list[Seg]:
    """A rounded rect (half sizes ``a``, ``b``) whose corner radius reaches half a side, within ``EPS_LEN`` (a
    requirement's ``RectContour`` allows exactly half): that side keeps no straight, so its two corner arcs join
    directly. The result is a full obround, or four quarter arcs of one circle when both sides are 2r. A line shorter
    than ``EPS_LEN`` is degenerate here as in a sketch, and a zero-length one makes no kernel edge (``BRep_API: command
    not done``). The corner centres of such a side snap onto its axis, so every arc end lies on its arc and the loop
    closes exactly."""
    x0 = a - cr if 2.0 * (a - cr) >= EPS_LEN else 0.0  # corner centre offsets from the axes
    y0 = b - cr if 2.0 * (b - cr) >= EPS_LEN else 0.0
    ex, ey = (a if x0 else cr), (b if y0 else cr)  # half extents
    xm, ym = 0.0 - x0, 0.0 - y0  # 0.0 - 0.0 is +0.0: no negative zero in a point
    segs = [Seg("line", (xm, -ey), (x0, -ey)), Seg("arc", (x0, -ey), (ex, ym), (x0, ym), cr, -math.pi / 2, math.pi / 2),
            Seg("line", (ex, ym), (ex, y0)), Seg("arc", (ex, y0), (x0, ey), (x0, y0), cr, 0.0, math.pi / 2),
            Seg("line", (x0, ey), (xm, ey)), Seg("arc", (xm, ey), (-ex, y0), (xm, y0), cr, math.pi / 2, math.pi / 2),
            Seg("line", (-ex, y0), (-ex, ym)), Seg("arc", (-ex, ym), (xm, -ey), (xm, ym), cr, math.pi, math.pi / 2)]
    return [s for s in segs if s.kind == "arc" or s.p0 != s.p1]


def profile_loops(p: Any) -> tuple[list[Seg], list[list[Seg]]]:
    """The loops of any extrude profile, in profile coordinates (rect / slot / circle / ring / ellipse centred on 0). A
    rect whose corner radius reaches half a side has no straight on that side (:func:`_rect_without_straights`)."""
    k = p.kind
    if k == "sketch":
        return p.loops()
    if k == "ellipse":
        return ellipse_loop(float(p.a), float(p.b)), []
    if k == "polygon":
        pts = [(float(u), float(v)) for u, v in p.points]
        return _resolve(pts[0], [{"kind": "line", "to": q} for q in pts[1:]], closed=True, what="polygon"), []
    if k == "circle":
        r = float(p.radius)
        return [Seg("arc", (r, 0.0), (r, 0.0), (0.0, 0.0), r, 0.0, 2 * math.pi)], []
    if k == "ring":
        R, r = float(p.outer_radius), float(p.inner_radius)
        return ([Seg("arc", (R, 0.0), (R, 0.0), (0.0, 0.0), R, 0.0, 2 * math.pi)],
                [[Seg("arc", (r, 0.0), (r, 0.0), (0.0, 0.0), r, 0.0, 2 * math.pi)]])
    if k == "slot":
        L, W = float(p.length), float(p.width)
        h, r = (L - W) / 2.0, W / 2.0
        segs = [Seg("line", (-h, -r), (h, -r)), Seg("arc", (h, -r), (h, r), (h, 0.0), r, -math.pi / 2, math.pi),
                Seg("line", (h, r), (-h, r)), Seg("arc", (-h, r), (-h, -r), (-h, 0.0), r, math.pi / 2, math.pi)]
        return segs, []
    # rect
    w, ln, cr = float(p.width), float(p.length), float(getattr(p, "corner_radius", 0.0) or 0.0)
    a, b = w / 2.0, ln / 2.0
    if cr <= 0:
        pts = [(-a, -b), (a, -b), (a, b), (-a, b)]
        return _resolve(pts[0], [{"kind": "line", "to": q} for q in pts[1:]], closed=True, what="rect"), []
    if min(w, ln) - 2.0 * cr < EPS_LEN:
        return _rect_without_straights(a, b, cr), []
    segs = [Seg("line", (-a + cr, -b), (a - cr, -b)), Seg("arc", (a - cr, -b), (a, -b + cr), (a - cr, -b + cr), cr, -math.pi / 2, math.pi / 2),
            Seg("line", (a, -b + cr), (a, b - cr)), Seg("arc", (a, b - cr), (a - cr, b), (a - cr, b - cr), cr, 0.0, math.pi / 2),
            Seg("line", (a - cr, b), (-a + cr, b)), Seg("arc", (-a + cr, b), (-a, b - cr), (-a + cr, b - cr), cr, math.pi / 2, math.pi / 2),
            Seg("line", (-a, b - cr), (-a, -b + cr)), Seg("arc", (-a, -b + cr), (-a + cr, -b), (-a + cr, -b + cr), cr, math.pi, math.pi / 2)]
    return segs, []


def profile_area_centroid(p: Any) -> tuple[float, tuple[float, float]]:
    """Exact area and centroid of any extrude profile (closed-form per kind)."""
    k = p.kind
    if k == "rect":
        cr = float(getattr(p, "corner_radius", 0.0) or 0.0)
        return float(p.width) * float(p.length) - (4.0 - math.pi) * cr * cr, (0.0, 0.0)
    if k == "circle":
        return math.pi * float(p.radius) ** 2, (0.0, 0.0)
    if k == "ring":
        return math.pi * (float(p.outer_radius) ** 2 - float(p.inner_radius) ** 2), (0.0, 0.0)
    if k == "ellipse":
        return math.pi * float(p.a) * float(p.b), (0.0, 0.0)
    if k == "slot":
        L, W = float(p.length), float(p.width)
        return (L - W) * W + math.pi * W * W / 4.0, (0.0, 0.0)
    outer, holes = profile_loops(p)
    return region_area_centroid(outer, holes)


# --------------------------------------------------------------------------- #
# Bent plate outline
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BentPlateLayout:
    """Outline of a bent plate in its plane (u, v): the reference face starts at (0, 0) running along +u, the
    thickness lies to the left of travel (+v at the start). ``flats`` are the straight leg lengths, ``bend_centers``
    the arc centres, ``legs`` the start / end of each leg on the reference face with its heading (radians)."""

    start: Vec2
    segments: list[dict[str, Any]]
    flats: list[float]
    bend_centers: list[Vec2]
    legs: list[tuple[Vec2, Vec2, float]]


def _left(phi: float) -> Vec2:
    return (-math.sin(phi), math.cos(phi))


def bend_setback(thickness: float, inner_radius: float, angle_deg: float) -> float:
    """Outside setback of one bend: from the virtual sharp of the outer faces to the start of the bend."""
    return (inner_radius + thickness) * math.tan(math.radians(abs(angle_deg)) / 2.0)


def bent_plate_layout(thickness: float, legs: Sequence[float], bends: Sequence[float], inner_radius: float,
                      leg_length: Literal["outside", "flat"] = "outside") -> BentPlateLayout:
    """Closed outline of a statically bent plate (no unfolding / bend allowance: the shape only).

    ``legs`` are measured to the virtual sharps of the outer faces (``outside``, drawing convention) or as the
    straight (flat) part of each leg (``flat``); ``bends[i]`` is the angle between leg i and leg i + 1, positive
    toward the thickness side (+v), negative away from it. Raises ``ValueError`` when a leg is too short for its
    bend radii."""
    t, r = float(thickness), float(inner_radius)
    n = len(legs)
    if n < 2 or len(bends) != n - 1:
        raise ValueError("a bent plate needs at least two legs and one bend angle between each pair of legs")
    flats: list[float] = []
    for i, L in enumerate(legs):
        f = float(L)
        if leg_length == "outside":
            if i > 0:
                f -= bend_setback(t, r, bends[i - 1])
            if i < n - 1:
                f -= bend_setback(t, r, bends[i])
        if f < 1e-6:
            raise ValueError(f"leg {i + 1} ({float(L):g} mm, {leg_length}) is too short for its bend radius and thickness")
        flats.append(f)
    a_side: list[Seg] = []
    b_side: list[Seg] = []
    centers: list[Vec2] = []
    legs_out: list[tuple[Vec2, Vec2, float]] = []
    p: Vec2 = (0.0, 0.0)
    phi = 0.0
    for i in range(n):
        q = (p[0] + flats[i] * math.cos(phi), p[1] + flats[i] * math.sin(phi))
        lf = _left(phi)
        a_side.append(Seg("line", p, q))
        b_side.append(Seg("line", (p[0] + t * lf[0], p[1] + t * lf[1]), (q[0] + t * lf[0], q[1] + t * lf[1])))
        legs_out.append((p, q, phi))
        p = q
        if i == n - 1:
            break
        th = math.radians(float(bends[i]))
        left_turn = th > 0
        ra = r + t if left_turn else r
        rb = r if left_turn else r + t
        sgn = 1.0 if left_turn else -1.0
        c = (p[0] + sgn * ra * lf[0], p[1] + sgn * ra * lf[1])
        centers.append(c)
        a0 = math.atan2(p[1] - c[1], p[0] - c[0])
        q = (c[0] + ra * math.cos(a0 + th), c[1] + ra * math.sin(a0 + th)) if ra > 1e-12 else p
        if ra > 1e-12:
            a_side.append(Seg("arc", p, q, c, ra, a0, th))
        if rb > 1e-12:
            b0 = (c[0] + rb * math.cos(a0), c[1] + rb * math.sin(a0))
            b1 = (c[0] + rb * math.cos(a0 + th), c[1] + rb * math.sin(a0 + th))
            b_side.append(Seg("arc", b0, b1, c, rb, a0, th))
        p = q
        phi += th
    loop: list[Seg] = list(a_side)
    end_b = b_side[-1].p1
    loop.append(Seg("line", a_side[-1].p1, end_b))
    loop += [s.reversed() for s in reversed(b_side)]
    segments = [s.as_dict() for s in loop]  # closing line from B start back to (0, 0) is implicit
    return BentPlateLayout(start=(0.0, 0.0), segments=segments, flats=flats, bend_centers=centers, legs=legs_out)


# --------------------------------------------------------------------------- #
# Sweep sections
# --------------------------------------------------------------------------- #


def profile_extent(p: Any, d: Sequence[float]) -> float:
    """max over a profile of (q · d) for a unit 2D direction (exact for every kind)."""
    outer, _ = profile_loops(p)
    return loop_support(outer, d)


def sweep_centroid_length(path: Sequence[Seg], e_u: float) -> float:
    """Length of the curve the section centroid travels along a planar path when the centroid sits ``e_u`` to the
    left of the path (Pappus' second theorem: swept volume = section area × this length)."""
    total = 0.0
    for s in path:
        if s.kind == "line":
            total += s.length
        else:
            radius = s.radius - e_u if s.sweep > 0 else s.radius + e_u
            total += abs(s.sweep) * radius
    return total


# --------------------------------------------------------------------------- #
# Loft sections
# --------------------------------------------------------------------------- #

LOFT_MIN_SECTIONS, LOFT_MAX_SECTIONS = 2, 16
LOFT_GAP = 0.01  # mm: a section must clear its neighbours' planes by this much


@dataclass(frozen=True)
class LoftSec:
    """One loft section: its frame, its outline oriented so its normal (counter-clockwise side) points along the loft
    (from the first section toward the last; under ordered pairing as stated, every section running the same way), its
    area, world centroid and world extent."""

    frame: Frame
    loop: list[Seg]
    area: float
    centroid: Vec3
    lo: Vec3
    hi: Vec3

    def span(self, n: Sequence[float], o: Sequence[float]) -> tuple[float, float]:
        """(min, max) over the outline of the signed distance to the plane through ``o`` with unit normal ``n``."""
        f = self.frame
        base = dot3((f.origin[0] - o[0], f.origin[1] - o[1], f.origin[2] - o[2]), n)
        a, b = dot3(f.x, n), dot3(f.y, n)
        return base - loop_support(self.loop, (-a, -b)), base + loop_support(self.loop, (a, b))


@dataclass(frozen=True)
class LoftLayout:
    """Validated loft sections in order; ``lo`` / ``hi`` bound every section outline (exactly the body's box for a ruled
    loft); ``start_out`` / ``end_out`` are the outward normals of the two end caps; ``ordered``: segment i of every
    section forms side face i (ordered pairing)."""

    sections: list[LoftSec]
    lo: Vec3
    hi: Vec3
    start_out: Vec3
    end_out: Vec3
    ordered: bool = False


def _loft_side(sec: LoftSec, other: LoftSec) -> int:
    lo, hi = sec.span(other.frame.z, other.frame.origin)
    return 1 if lo > LOFT_GAP else -1 if hi < -LOFT_GAP else 0


def loft_layout(sections: Sequence[tuple[Frame, Sequence[Seg]]], what: str = "loft", *, ordered: bool = False) -> LoftLayout:
    """Validate and orient loft sections (``(frame, outline segments)`` in order; one closed outline each, no inner
    loops). Raises ``ValueError`` when there are fewer than 2 or more than 16 sections, an outline crosses itself or has
    no area, a section touches or crosses a neighbour's plane, or the sections fold back (an inner section's
    neighbours on the same side of its plane): a loft runs from one end cap to the other without folding.

    ``ordered`` (ordered pairing, design sf-s1 §1.2): segment i of every section forms side face i and the seam runs
    through the section start points, so every section has the same number of segments and none is re-oriented: a
    section running the other way round (seen along the loft) than the first is rejected, never reversed."""
    n = len(sections)
    if not LOFT_MIN_SECTIONS <= n <= LOFT_MAX_SECTIONS:
        raise ValueError(f"{what}: needs {LOFT_MIN_SECTIONS} to {LOFT_MAX_SECTIONS} sections, got {n}")
    raw: list[LoftSec] = []
    for i, (f, segs) in enumerate(sections):
        loop = list(segs)
        area, (cu, cv) = loop_area_centroid(loop)
        if abs(area) < 1e-9:
            raise ValueError(f"{what} section {i + 1}: the outline encloses no area")
        if loop_self_intersects(loop):
            raise ValueError(f"{what} section {i + 1}: the outline crosses itself")
        if ordered and len(loop) != len(sections[0][1]):
            raise ValueError(f"{what} section {i + 1}: {len(loop)} segments, section 1 has {len(sections[0][1])}; ordered "
                             "pairing joins segment i of every section into side face i, so every section has the same "
                             "number of segments")
        lo = tuple(f.origin[k] - loop_support(loop, (-f.x[k], -f.y[k])) for k in range(3))
        hi = tuple(f.origin[k] + loop_support(loop, (f.x[k], f.y[k])) for k in range(3))
        raw.append(LoftSec(f, loop, area, f.point(cu, cv), lo, hi))  # type: ignore[arg-type]
    for i in range(n):
        for j in (i - 1, i + 1):
            if 0 <= j < n and _loft_side(raw[j], raw[i]) == 0:
                raise ValueError(f"{what}: section {j + 1} touches or crosses the plane of section {i + 1}; consecutive sections "
                                 "must lie apart, each wholly on one side of its neighbours' planes")
        if 0 < i < n - 1 and _loft_side(raw[i - 1], raw[i]) == _loft_side(raw[i + 1], raw[i]):
            raise ValueError(f"{what}: sections {i} and {i + 2} lie on the same side of section {i + 1}; the sections must "
                             "follow each other along the body without folding back")
    out: list[LoftSec] = []
    senses: list[float] = []
    for i, s in enumerate(raw):
        a, b = raw[max(i - 1, 0)].centroid, raw[min(i + 1, n - 1)].centroid
        ahead = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        senses.append((1.0 if s.area > 0 else -1.0) * dot3(s.frame.z, ahead))  # < 0: clockwise seen along the loft
        if ordered and (senses[i] < 0) != (senses[0] < 0):
            turn = ("counter-clockwise", "clockwise")
            raise ValueError(f"{what} section {i + 1} runs {turn[senses[i] < 0]} seen along the loft, section 1 "
                             f"{turn[senses[0] < 0]}; ordered pairing never re-orients a section (reverse its segments)")
        if not ordered and senses[i] < 0:
            s = LoftSec(s.frame, [g.reversed() for g in reversed(s.loop)], s.area, s.centroid, s.lo, s.hi)
        out.append(LoftSec(s.frame, s.loop, abs(s.area), s.centroid, s.lo, s.hi))
    lo = tuple(min(s.lo[k] for s in out) for k in range(3))
    hi = tuple(max(s.hi[k] for s in out) for k in range(3))
    first, last = out[0].frame.z, out[-1].frame.z
    start_out = _mul3(first, float(_loft_side(out[1], out[0])) * -1.0)
    end_out = _mul3(last, float(_loft_side(out[-2], out[-1])) * -1.0)
    return LoftLayout(out, lo, hi, start_out, end_out, ordered)  # type: ignore[arg-type]


def _full_circle(loop: Sequence[Seg]) -> bool:
    return len(loop) == 1 and loop[0].kind == "arc"


def loft_wire_loops(lay: LoftLayout) -> list[list[Seg]]:
    """The outlines the loft construction pairs (kernel and checker alike). Lines and arcs are kept; a full circle has no
    vertex to pair, so it is split at the polar directions (about its centre) of the other sections' vertices, taken from
    their centroids — a corner pairs with the circle point it faces, with no twist; in a loft of circles only, each
    circle starts in the direction of the first section's x axis. Geometric choices, so a mirrored loft is built as
    the mirror image. Under ordered pairing the outlines are paired as stated (a full circle starts at its start)."""
    if lay.ordered:
        return [list(s.loop) for s in lay.sections]
    out: list[list[Seg]] = []
    for i, s in enumerate(lay.sections):
        if not _full_circle(s.loop):
            out.append(list(s.loop))
            continue
        c, f = s.loop[0], s.frame
        assert c.center is not None
        angles: list[float] = []
        for j, o in enumerate(lay.sections):
            if j == i or _full_circle(o.loop):
                continue
            for g in o.loop:
                p = o.frame.point(*g.p0)
                w = (p[0] - o.centroid[0], p[1] - o.centroid[1], p[2] - o.centroid[2])
                a = math.atan2(dot3(w, f.y), dot3(w, f.x)) % (2 * math.pi)
                if all(min(abs(a - b), 2 * math.pi - abs(a - b)) > 1e-9 for b in angles):
                    angles.append(a)
        if not angles:  # circles only: a common start direction
            r = lay.sections[0].frame.x
            px, py = dot3(r, f.x), dot3(r, f.y)
            angles = [math.atan2(py, px) % (2 * math.pi) if math.hypot(px, py) > 1e-6 else 0.0]
        sgn = 1.0 if c.sweep > 0 else -1.0
        angles.sort(key=lambda a: sgn * a)
        ends = angles + [angles[0] + sgn * 2 * math.pi]
        segs = []
        for a0, a1 in zip(ends, ends[1:]):
            sweep = (a1 - a0) % (2 * math.pi) if sgn > 0 else -((a0 - a1) % (2 * math.pi))
            sweep = sweep if abs(sweep) > 1e-12 else sgn * 2 * math.pi
            p0 = (c.center[0] + c.radius * math.cos(a0), c.center[1] + c.radius * math.sin(a0))
            p1 = (c.center[0] + c.radius * math.cos(a0 + sweep), c.center[1] + c.radius * math.sin(a0 + sweep))
            segs.append(Seg("arc", p0, p1, c.center, c.radius, a0, sweep))
        out.append(segs)
    return out


def ordered_section_loop(p: Any, what: str) -> list[Seg]:
    """The outline of a loft section under ordered pairing: a ``sketch`` without inner loops whose stated segments end on
    its start (they are the side faces in order, so no implicit closing line is added)."""
    if getattr(p, "kind", None) != "sketch":
        raise ValueError(f"{what}: ordered pairing needs a sketch outline (its segments are the side faces), got {p.kind}")
    if p.holes:
        raise ValueError(f"{what}: one closed outline without inner loops")
    segs = resolve_loop(p.start, p.segments, what=what)
    if len(segs) != len(p.segments):
        raise ValueError(f"{what}: the outline ends {segs[-1].length:g} mm from its start; ordered pairing pairs the stated "
                         "segments, so every outline must end on its start (state the closing segment)")
    return segs
