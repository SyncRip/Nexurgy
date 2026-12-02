"""3D paths and frame laws of the space sweep (surface S1, task 10-27-surface-modeling design §1.3 / §2).

Pure Python (math + numpy, no geometry kernel), so the op and requirement validation, the datums, the kernel (frames
only; the B-rep is built by :mod:`app.cad.space_sweep_occ`) and the op-level feature check share one definition of
where a space sweep's section stands. The requirement checker places its stations with its own frame law (RK4
transport, :mod:`app.cad.conformance_w3`), never with this module.

- A path is ``start`` plus 1–``SPACE_PATH_MAX_SEGMENTS`` segments, each a line, a Bezier or a clamped B-spline of
  :mod:`app.cad.curves` in 3D starting where the previous one ends. It must be open, never stop (no zero speed: a cusp
  or repeated control points) and be tangent continuous within ``TANGENT_TOL_DEG`` at every joint, including the
  knots inside a B-spline.
- Arc length s ∈ [0, L] parametrizes the whole path: a table of ``SUBDIV`` sub-intervals per Bezier piece with their
  Gauss–Legendre lengths, inverted by Newton at any s.
- The section frame at s (design §1.3): origin C(s), z = T(s), x = the section's u axis, y = z × x. ``parallel``: x is
  transported without rotation about T (the rotation-minimizing frame, double reflection of Wang et al. 2008 between
  the table nodes, O(h⁴)); ``fixed``: x = x_dir projected onto the normal plane. Then x is turned by twist · s / L
  degrees about T (right-handed about the travel direction). Frenet is not offered.
- Pre-checks (:class:`FrameLaw` and :func:`check_sweep`), each error naming the path segment and its own parameter u:
  zero speed, a tangent break, a closed path, x_dir within ``FIXED_MIN_ANGLE_DEG`` of the start tangent (parallel) or
  of the path anywhere (fixed), a curvature radius not larger than the section's reach toward the centre of curvature,
  and the path coming back closer than twice the section's reach (the least distance of a double-critical pair: a
  local minimum of |C(s₁) − C(s₂)| away from s₁ = s₂).
- A rule broken by one input raises :class:`FieldError` with that input's location (``x_dir``, ``twist``,
  ``segments.1.knots``); the models report it there (:meth:`FieldError.at`), so an editor shows it on the field. Rules
  between the path and the section (:func:`check_sweep`) stay on the model.

Units mm and degrees, world frame of the ops.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from typing import Annotated, Any, Literal, Union

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator
from pydantic_core import InitErrorDetails
from scipy.spatial import cKDTree

from .curves import GL_W, GL_X, Curve, CurveError, Piece, gauss_legendre
from .sketch import Frame, Seg, TANGENT_TOL_DEG, cross3, dot3, loop_support, unit3
from .surface_profile import FIXED_MIN_ANGLE_DEG, SPACE_PATH_MAX_SEGMENTS, SPACE_TWIST_MAX_DEG

Vec3 = tuple[float, float, float]

SUBDIV = 32  # arc-length table: sub-intervals per Bezier piece (RMF error ~1e-5° on the test paths)
AUX_STEP_DEG = 4.0  # auxiliary spine: at most this much frame rotation between two of its points
SPEED_REL = 1e-6  # a piece whose speed falls below this fraction of its control polygon length stops (zero speed)
CLOSED_MM = 1e-6


class FieldError(ValueError):
    """A space-sweep rule broken by one input: ``loc`` is that input's location in the model holding it (``("x_dir",)``,
    ``("segments", 1, "knots")``)."""

    def __init__(self, loc: tuple[str | int, ...], message: str):
        super().__init__(message)
        self.loc = loc

    def at(self, model: BaseModel, prefix: str = "") -> ValidationError:
        """This error as ``model``'s pydantic error at ``loc`` (pydantic puts the model's own location in front, so an
        op's ``x_dir`` error reads ``ops.0.space_sweep.x_dir``), the message after ``prefix``."""
        return ValidationError.from_exception_data(type(model).__name__, [InitErrorDetails(
            type="value_error", loc=self.loc, input=getattr(model, str(self.loc[0]), None),
            ctx={"error": ValueError(f"{prefix}{self}")})])


# --------------------------------------------------------------------------- #
# Small vector helpers (tuples: a few per call, numpy would only add overhead; dot3 / cross3 / unit3 from sketch)
# --------------------------------------------------------------------------- #


def _sub(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Sequence[float], b: Sequence[float]) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _mul(a: Sequence[float], s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(dot3(a, a))


def _angle(a: Sequence[float], b: Sequence[float]) -> float:
    """Angle between two vectors, degrees (atan2: accurate near 0)."""
    return math.degrees(math.atan2(_norm(cross3(a, b)), dot3(a, b)))


def _golden(fn: Any, lo: float, hi: float, best: tuple[float, float], iters: int = 60) -> tuple[float, float]:
    """(value, x) of the least ``fn(x)`` found by golden-section search on [lo, hi], starting from ``best``."""
    for _ in range(iters):
        m1, m2 = hi - 0.618 * (hi - lo), lo + 0.618 * (hi - lo)
        f1, f2 = fn(m1), fn(m2)
        best = min(best, (f1, m1), (f2, m2))
        if f1 < f2:
            hi = m2
        else:
            lo = m1
    return best


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


class SpaceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["line"] = "line"
    to: Vec3


# The point and knot counts are Curve's rules (an error naming the field, as for the 2D segments); the list bounds of
# these models only cap the input size, like the 2D segments' bounds.


class SpaceBezier(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["bezier"] = "bezier"
    degree: int = Field(description="2 (one control point between) or 3 (two between)")
    ctrl: list[Vec3] = Field(max_length=64, description="The degree − 1 control points between the current point and to")
    to: Vec3


class SpaceBSpline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["bspline"] = "bspline"
    degree: int = Field(description="2 or 3")
    ctrl: list[Vec3] = Field(max_length=64, description="Poles between the current point and to (4–16 poles in all)")
    to: Vec3
    knots: list[float] = Field(max_length=128, description="Explicit clamped knots, poles + degree + 1 of them")


SpaceSegment = Annotated[Union[SpaceLine, SpaceBezier, SpaceBSpline], Field(discriminator="kind")]


class SpacePath(BaseModel):
    """An open, tangent-continuous 3D path: ``start`` plus line / Bezier / B-spline segments (see the module doc)."""

    model_config = ConfigDict(extra="forbid")
    start: Vec3
    segments: list[SpaceSegment] = Field(min_length=1, max_length=SPACE_PATH_MAX_SEGMENTS)
    _geometry: Any = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _check(self) -> "SpacePath":
        try:
            self.geometry()
        except FieldError as exc:
            raise exc.at(self) from exc
        return self

    def geometry(self) -> "PathGeometry":
        """The resolved, validated path (computed once)."""
        if self._geometry is None:
            self._geometry = PathGeometry.of(self.start, self.segments)
        return self._geometry


# --------------------------------------------------------------------------- #
# Resolved path: curves and the arc-length table
# --------------------------------------------------------------------------- #


def _line(p0: Vec3, p1: Vec3) -> Curve:
    """A straight segment as a degree-1 curve (one piece, parameter 0 … 1)."""
    if math.dist(p0, p1) < 1e-6:
        raise CurveError("to", "the line has no length (it ends where it starts)")
    return Curve(1, (p0, p1), None, (Piece((p0, p1), 0.0, 1.0),))


def _bern(n: int, t: np.ndarray) -> np.ndarray:
    """Bernstein basis of degree n at the parameters t: shape (len(t), n + 1)."""
    k = np.arange(n + 1)
    binom = np.array([math.comb(n, i) for i in k], float)
    return binom * t[:, None] ** k * (1.0 - t[:, None]) ** (n - k)


def _hodograph(pc: Piece) -> np.ndarray:
    """Control points of dP/dt of a piece (degree n − 1)."""
    p = np.array(pc.pts, float)
    return pc.degree * np.diff(p, axis=0)


def _speeds(pc: Piece, t: np.ndarray) -> np.ndarray:
    h = _hodograph(pc)
    return np.linalg.norm(_bern(len(h) - 1, t) @ h, axis=1)


class PathGeometry:
    """The path's curves (one per segment) with an arc-length table: ``intervals`` (segment, piece, t0, t1) and their
    start lengths ``s0`` (sorted), sub-intervals of ``SUBDIV`` per Bezier piece; ``length`` L."""

    def __init__(self, curves: list[Curve], kinds: list[str]):
        self.curves, self.kinds = curves, kinds
        self.intervals: list[tuple[int, Piece, float, float]] = []
        self.s0: list[float] = []
        self.ds: list[float] = []
        s = 0.0
        x, w = np.array(GL_X), np.array(GL_W)
        starts = np.arange(SUBDIV) / SUBDIV
        for i, c in enumerate(curves):
            for pc in c.pieces:
                ts = (starts[:, None] + x[None, :] / SUBDIV).ravel()
                lens = (_speeds(pc, ts).reshape(SUBDIV, 5) @ w) / SUBDIV
                for k in range(SUBDIV):
                    self.intervals.append((i, pc, k / SUBDIV, (k + 1) / SUBDIV))
                    self.s0.append(s)
                    self.ds.append(float(lens[k]))
                    s += float(lens[k])
        self.length = s
        kmax = max(max(_norm(_curvature(pc, t0)), _norm(_curvature(pc, t1))) for _, pc, t0, t1 in self.intervals)
        self.min_radius = 1.0 / kmax if kmax > 1e-12 else math.inf  # at the table nodes

    # -- construction ------------------------------------------------------- #

    @staticmethod
    def of(start: Sequence[float], segments: Sequence[Any]) -> "PathGeometry":
        """Resolve and validate a path (module doc) from its segment models; errors (:class:`FieldError`, located in
        the path) name the segment and its parameter."""
        cur: Vec3 = tuple(float(c) for c in start)  # type: ignore[assignment]
        if not all(math.isfinite(c) for c in cur):
            raise FieldError(("start",), "path start: coordinates must be finite numbers")
        curves: list[Curve] = []
        for i, sg in enumerate(segments):
            to = tuple(float(c) for c in sg.to)
            try:
                if sg.kind == "line":
                    if not all(math.isfinite(c) for c in to):
                        raise CurveError("to", "to: coordinates must be finite numbers")
                    c = _line(cur, to)  # type: ignore[arg-type]
                elif sg.kind == "bezier":
                    c = Curve.bezier([cur, *sg.ctrl, to], sg.degree, dim=3)
                else:
                    c = Curve.bspline([cur, *sg.ctrl, to], sg.knots, sg.degree, dim=3)
            except CurveError as exc:
                raise FieldError(("segments", i, exc.field), f"path segment {i + 1} ({sg.kind}): {exc}") from exc
            _check_speed(c, i, sg.kind)
            curves.append(c)
            cur = c.end  # type: ignore[assignment]
        kinds = [sg.kind for sg in segments]
        if math.dist(curves[0].start, curves[-1].end) < CLOSED_MM:
            raise FieldError(("segments", len(segments) - 1, "to"),
                             "path: a closed path is not supported (the sweep would meet its own start)")
        geo = PathGeometry(curves, kinds)
        geo._check_tangents()
        return geo

    def _check_tangents(self) -> None:
        """Tangent continuity at every piece joint: segment joints and the knots inside a B-spline."""
        joints: list[tuple[int, Piece, int, Piece]] = []
        for i, c in enumerate(self.curves):
            joints += [(i, a, i, b) for a, b in zip(c.pieces, c.pieces[1:])]
            if i + 1 < len(self.curves):
                joints.append((i, c.pieces[-1], i + 1, self.curves[i + 1].pieces[0]))
        for i, a, j, b in joints:
            ang = _angle(a.deriv(1.0), b.deriv(0.0))
            if ang > TANGENT_TOL_DEG:
                where = (f"segments {i + 1} and {j + 1} meet" if i != j
                         else f"path segment {i + 1} ({self.kinds[i]}) has a knot at u = {a.u1:g} making")
                raise FieldError(("segments", j) if i != j else ("segments", i, "ctrl"),
                                 f"{where} a {ang:.2f}° corner; a space sweep path must be tangent continuous (within "
                                 f"{TANGENT_TOL_DEG:g}°): put the control points on each side of the joint in line with it")

    # -- evaluation ----------------------------------------------------------- #

    def nodes(self) -> list[float]:
        """Arc lengths of the table nodes (every sub-interval start, and L)."""
        return self.s0 + [self.length]

    def _interval(self, s: float) -> int:
        """Index of the sub-interval holding arc length s (the later one at a node)."""
        return max(0, min(len(self.s0) - 1, bisect.bisect_right(self.s0, s) - 1))

    def _find(self, s: float) -> tuple[int, Piece, float]:
        """(segment, piece, local parameter t) at arc length s (Newton in its sub-interval)."""
        s = min(max(s, 0.0), self.length)
        k = self._interval(s)
        i, pc, t0, t1 = self.intervals[k]
        target = s - self.s0[k]
        if target <= 0.0:  # a table node
            return i, pc, t0
        if target >= self.ds[k]:
            return i, pc, t1
        t = t0 + (t1 - t0) * target / self.ds[k]
        for _ in range(8):
            g = (t - t0) * gauss_legendre(lambda x: _norm(pc.deriv(t0 + x * (t - t0)))) - target
            v = _norm(pc.deriv(t))
            if v <= 0:
                break
            t2 = min(t1, max(t0, t - g / v))
            if abs(t2 - t) < 1e-15:
                break
            t = t2
        return i, pc, t

    def point(self, s: float) -> Vec3:
        _, pc, t = self._find(s)
        return pc.point(t)  # type: ignore[return-value]

    def tangent(self, s: float) -> Vec3:
        _, pc, t = self._find(s)
        return unit3(pc.deriv(t))

    def curvature(self, s: float) -> Vec3:
        """dT/ds (points to the centre of curvature, length 1 / radius)."""
        _, pc, t = self._find(s)
        return _curvature(pc, t)

    def where(self, s: float) -> str:
        """"path segment 2 (bezier) at u = 0.42": the segment and its own parameter at arc length s."""
        i, pc, t = self._find(s)
        return f"path segment {i + 1} ({self.kinds[i]}) at u = {pc.u0 + t * (pc.u1 - pc.u0):.4g}"

    def samples(self, h: float) -> tuple[np.ndarray, np.ndarray]:
        """(arc lengths, points) spaced at most about ``h`` apart along the path, joints once."""
        ss: list[float] = []
        pts: list[np.ndarray] = []
        for k, (_, pc, t0, t1) in enumerate(self.intervals):
            n = max(1, math.ceil(self.ds[k] / h))
            t = t0 + (t1 - t0) * np.arange(n) / n
            ss += [self.s0[k] + self.ds[k] * j / n for j in range(n)]  # within h²κ of the true lengths: spacing only
            pts.append(_bern(pc.degree, t) @ np.array(pc.pts, float))
        ss.append(self.length)
        pts.append(np.array([self.curves[-1].end], float))
        return np.array(ss), np.vstack(pts)


def _curvature(pc: Piece, t: float) -> Vec3:
    d1, d2 = pc.deriv(t), pc.deriv2(t)
    v2 = dot3(d1, d1)
    T = _mul(d1, 1.0 / math.sqrt(v2))
    return _mul(_sub(d2, _mul(T, dot3(T, d2))), 1.0 / v2)


def _check_speed(c: Curve, i: int, kind: str) -> None:
    """A piece whose speed |dP/dt| reaches zero stops there (a cusp, or repeated control points)."""
    for pc in c.pieces:
        if pc.degree < 2:
            continue
        scale = sum(math.dist(a, b) for a, b in zip(pc.pts, pc.pts[1:]))
        t = np.linspace(0.0, 1.0, 257)
        v = _speeds(pc, t)
        k = int(np.argmin(v))
        lo, hi = float(t[max(0, k - 1)]), float(t[min(len(t) - 1, k + 1)])
        speed, at = _golden(lambda x: _norm(pc.deriv(x)), lo, hi, (float(v[k]), float(t[k])))  # around the sampled least
        if speed <= SPEED_REL * scale:
            raise FieldError(("segments", i, "ctrl"),
                             f"path segment {i + 1} ({kind}) stops at u = {pc.u0 + at * (pc.u1 - pc.u0):.4g}: its "
                             "derivative is zero there (a cusp or repeated control points), so the travel direction is "
                             "undefined")


# --------------------------------------------------------------------------- #
# Frame law
# --------------------------------------------------------------------------- #


def _transport(p0: Vec3, t0: Vec3, r0: Vec3, p1: Vec3, t1: Vec3) -> Vec3:
    """Double reflection (Wang, Jüttler, Zheng, Liu 2008): r0 ⟂ t0 at p0 carried to p1 with tangent t1, rotation
    minimizing. Coincident points (a joint) only turn r with the tangent: the least rotation taking t0 to t1 (about
    t0 × t1). One reflection alone would mirror r there, a half turn of a section for any kink however small."""
    v1 = _sub(p1, p0)
    c1 = dot3(v1, v1)
    if c1 <= 1e-24:
        k = cross3(t0, t1)
        sin, cos = _norm(k), dot3(t0, t1)
        if sin <= 1e-15:
            r1 = r0
        else:
            a = _mul(k, 1.0 / sin)  # Rodrigues: r cos θ + (a × r) sin θ + a (a · r)(1 − cos θ)
            r1 = _add(_add(_mul(r0, cos), _mul(cross3(a, r0), sin)), _mul(a, dot3(a, r0) * (1.0 - cos)))
        return unit3(_sub(r1, _mul(t1, dot3(r1, t1))))
    rl = _sub(r0, _mul(v1, 2.0 * dot3(v1, r0) / c1))
    tl = _sub(t0, _mul(v1, 2.0 * dot3(v1, t0) / c1))
    v2 = _sub(t1, tl)
    c2 = dot3(v2, v2)
    r1 = _sub(rl, _mul(v2, 2.0 * dot3(v2, rl) / c2)) if c2 > 1e-24 else rl
    return unit3(_sub(r1, _mul(t1, dot3(r1, t1))))


class FrameLaw:
    """Section frames of a space sweep along ``path`` (module doc): ``frame`` "parallel" / "fixed", ``x_dir``,
    ``twist`` (degrees over the whole path). Raises :class:`FieldError` (at ``x_dir`` / ``twist``) when they do not
    define the frame."""

    def __init__(self, path: SpacePath, frame: str, x_dir: Sequence[float], twist: float):
        self.geometry = geo = path.geometry()
        self.law = frame
        self.twist = float(twist)
        a = tuple(float(c) for c in x_dir)
        if not all(math.isfinite(c) for c in a) or _norm(a) < 1e-12:
            raise FieldError(("x_dir",), "x_dir must be a non-zero vector")
        if not abs(self.twist) <= SPACE_TWIST_MAX_DEG:
            raise FieldError(("twist",), f"twist must be a finite angle of at most {SPACE_TWIST_MAX_DEG:g} degrees either way")
        self.x_dir: Vec3 = unit3(a)
        sin_min = math.sin(math.radians(FIXED_MIN_ANGLE_DEG))
        if frame == "parallel":
            t0 = geo.tangent(0.0)
            if _norm(cross3(self.x_dir, t0)) < sin_min:
                raise FieldError(("x_dir",),
                                 f"x_dir {_fmt(a)} is parallel to the path's start tangent {_fmt(t0)} (within "
                                 f"{FIXED_MIN_ANGLE_DEG:g}°): it gives no u axis; pick a direction across the path")
            self._x = self._transport_table(unit3(_sub(self.x_dir, _mul(t0, dot3(self.x_dir, t0)))))
        else:
            s, val = _minimize(geo, lambda s: _norm(cross3(self.x_dir, geo.tangent(s))))
            if val < sin_min:
                raise FieldError(("x_dir",),
                                 f"x_dir {_fmt(a)}: {geo.where(s)} runs within {math.degrees(math.asin(min(1.0, val))):.2f}° "
                                 f"of it (the fixed frame needs at least {FIXED_MIN_ANGLE_DEG:g}°): the u axis turns abruptly "
                                 "there; pick another x_dir or the parallel frame")

    def _transport_table(self, x0: Vec3) -> list[Vec3]:
        """The rotation-minimizing x at every sub-interval start."""
        out: list[Vec3] = []
        x = x0
        prev: tuple[Vec3, Vec3] | None = None
        for _, pc, t0, t1 in self.geometry.intervals:
            p, t = pc.point(t0), unit3(pc.deriv(t0))
            if prev is not None:
                x = _transport(prev[0], prev[1], x, p, t)  # type: ignore[arg-type]
            out.append(x)
            p1, tg1 = pc.point(t1), unit3(pc.deriv(t1))
            x = _transport(p, t, x, p1, tg1)  # type: ignore[arg-type]
            prev = (p1, tg1)  # type: ignore[assignment]
        return out

    @property
    def length(self) -> float:
        return self.geometry.length

    def axis(self, s: float) -> tuple[Vec3, Vec3, Vec3]:
        """(point, tangent, u axis before twist) at arc length s."""
        geo = self.geometry
        _, pc, t = geo._find(s)
        p, tg = pc.point(t), unit3(pc.deriv(t))
        if self.law == "fixed":
            return p, tg, unit3(_sub(self.x_dir, _mul(tg, dot3(self.x_dir, tg))))  # type: ignore[return-value]
        k = geo._interval(min(max(s, 0.0), geo.length))
        _, pk, tk, _ = geo.intervals[k]
        return p, tg, _transport(pk.point(tk), unit3(pk.deriv(tk)), self._x[k], p, tg)  # type: ignore[arg-type,return-value]

    def frame_at(self, s: float) -> Frame:
        """The section frame at arc length s: origin C(s), z = T(s), x = the u axis turned by the twist."""
        p, z, x = self.axis(s)
        a = math.radians(self.twist) * min(max(s, 0.0), self.length) / self.length
        y = cross3(z, x)
        xt = unit3(_add(_mul(x, math.cos(a)), _mul(y, math.sin(a))))
        return Frame(tuple(p), xt, cross3(z, xt), z)  # type: ignore[arg-type]

    def aux_spine(self) -> tuple[list[float], list[Vec3]]:
        """Points C(s) + d·x(s) of the auxiliary spine that realizes this law in OCCT (:mod:`app.cad.space_sweep_occ`)
        with their arc lengths s: every table node, more where the frame turns faster than ``AUX_STEP_DEG`` per node.
        d = half the smaller of the path length and its least curvature radius, so the offset curve stays regular."""
        geo = self.geometry
        d = 0.5 * min(geo.length, geo.min_radius)
        nodes = geo.nodes()
        ss: list[float] = []
        for a, b in zip(nodes, nodes[1:]):
            if b - a <= 1e-12:
                continue
            turn = _angle(geo.tangent(a), geo.tangent(b)) + abs(self.twist) * (b - a) / geo.length
            n = max(1, math.ceil(turn / AUX_STEP_DEG))
            ss += [a + (b - a) * j / n for j in range(n)]
        ss.append(geo.length)
        pts = []
        for s in ss:
            f = self.frame_at(s)
            pts.append(_add(f.origin, _mul(f.x, d)))
        return ss, pts


def _fmt(v: Sequence[float]) -> str:
    return "(" + ", ".join(f"{c:g}" for c in v) + ")"


def _minimize(geo: PathGeometry, fn: Any) -> tuple[float, float]:
    """(s, value) of the least ``fn(s)`` over the path: the best table node, then golden section between its
    neighbours."""
    ns = geo.nodes()
    vals = [fn(s) for s in ns]
    k = min(range(len(ns)), key=vals.__getitem__)
    val, s = _golden(fn, ns[max(0, k - 1)], ns[min(len(ns) - 1, k + 1)], (vals[k], ns[k]))
    return s, val


# --------------------------------------------------------------------------- #
# Section pre-checks
# --------------------------------------------------------------------------- #


def section_radius(outline: Sequence[Seg]) -> float:
    """Largest distance of the section from the path point (0, 0): its support over 360 directions, raised by the
    sampling bound 1 / cos(0.5°)."""
    best = max(loop_support(outline, (math.cos(math.radians(a)), math.sin(math.radians(a)))) for a in range(360))
    return best / math.cos(math.radians(0.5))


def check_sweep(law: FrameLaw, outline: Sequence[Seg]) -> None:
    """The section ``outline`` (u, v of the section frame) swept by ``law`` must not fold onto itself: the curvature
    radius exceeds the section's reach toward the centre of curvature everywhere, and the path never comes back closer
    than twice the section's radius. Raises ``ValueError`` naming the segment and parameter."""
    geo = law.geometry

    def margin(s: float) -> float:
        k = geo.curvature(s)
        kn = _norm(k)
        if kn <= 1e-12:
            return math.inf
        f = law.frame_at(s)
        d = (dot3(k, f.x) / kn, dot3(k, f.y) / kn)
        return 1.0 / kn - loop_support(outline, d)

    s, m = _minimize(geo, margin)
    if m <= 1e-6:
        k = geo.curvature(s)
        r = 1.0 / _norm(k)
        raise ValueError(f"{geo.where(s)}: the curvature radius {r:.4g} mm is not larger than the section's reach "
                         f"{r - m:.4g} mm toward the centre of curvature (the sweep would fold onto itself); open the bend "
                         "or make the section smaller")
    R = section_radius(outline)
    near = _self_approach(geo, R)
    if near is not None:
        s1, s2, dist = near
        raise ValueError(f"{geo.where(s1)} comes within {dist:.4g} mm of {geo.where(s2)}; the section reaches {R:.4g} mm "
                         f"from the path, so the sweep would run into itself (it needs at least {2 * R:.4g} mm)")


def _self_approach(geo: PathGeometry, R: float) -> tuple[float, float, float] | None:
    """The closest double-critical pair nearer than 2R, or None: s₁ < s₂ with the chord C(s₂) − C(s₁) perpendicular to
    both tangents (to the interior one at a path end), or crossing (distance 0). Discrete local minima of the distance
    on samples about min(R, least curvature radius) / 4 apart (KD-tree pairs within 2R + two spacings), off the
    diagonal, then alternating projections to the exact pair."""
    h = max(min(R / 4.0, geo.min_radius / 4.0, geo.length / 50.0), geo.length / 20000.0)
    ss, pts = geo.samples(h)
    gap = float(np.max(np.diff(ss)))
    pairs = cKDTree(pts).query_pairs(2.0 * R + 2.0 * gap, output_type="ndarray")
    if not len(pairs):
        return None
    i, j = pairs.min(axis=1), pairs.max(axis=1)
    keep = j - i >= 2
    i, j = i[keep], j[keep]
    n = len(pts)

    def dist(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        ok = (a >= 0) & (b < n) & (a < b)
        out = np.full(len(a), np.inf)
        out[ok] = np.linalg.norm(pts[a[ok]] - pts[b[ok]], axis=1)
        return out

    d = dist(i, j)
    local = (d <= dist(i - 1, j)) & (d <= dist(i + 1, j)) & (d <= dist(i, j - 1)) & (d <= dist(i, j + 1))
    best: tuple[float, float, float] | None = None
    for a, b in zip(i[local], j[local]):
        s1, s2, dd = _refine_pair(geo, float(ss[a]), float(ss[b]), gap)
        if dd >= 2.0 * R or (best is not None and dd >= best[2]):
            continue
        chord = _sub(geo.point(s2), geo.point(s1))
        c = _norm(chord)
        if c > 1e-9:
            perp1 = s1 <= 0.0 or abs(dot3(chord, geo.tangent(s1))) <= 0.1 * c
            perp2 = s2 >= geo.length or abs(dot3(chord, geo.tangent(s2))) <= 0.1 * c
            if not (perp1 and perp2):
                continue  # not a double-critical pair (the samples straddle a tight bend)
        elif s2 - s1 <= gap:
            continue
        best = (s1, s2, dd)
    return best


def _refine_pair(geo: PathGeometry, s1: float, s2: float, gap: float) -> tuple[float, float, float]:
    """Alternating projections from a discrete pair to the nearby double-critical pair (each kept within a few sample
    spacings of where it started)."""
    lo1, hi1, lo2, hi2 = s1 - 2 * gap, s1 + 2 * gap, s2 - 2 * gap, s2 + 2 * gap
    best = (s1, s2, math.dist(geo.point(s1), geo.point(s2)))
    for _ in range(30):
        s2 = _project(geo, geo.point(s1), s2, lo2, hi2)
        s1 = _project(geo, geo.point(s2), s1, lo1, hi1)
        d = math.dist(geo.point(s1), geo.point(s2))
        if d < best[2] - 1e-12:
            best = (s1, s2, d)
        else:
            break
    return best


def _project(geo: PathGeometry, p: Vec3, s: float, lo: float, hi: float) -> float:
    """Newton on (C(s) − p) · T(s) = 0 from s, kept in [lo, hi] ∩ [0, L]."""
    lo, hi = max(lo, 0.0), min(hi, geo.length)
    for _ in range(20):
        c, t, k = geo.point(s), geo.tangent(s), geo.curvature(s)
        r = _sub(c, p)
        f, df = dot3(r, t), 1.0 + dot3(r, k)
        if df <= 1e-12:
            break
        s2 = min(hi, max(lo, s - f / df))
        if abs(s2 - s) < 1e-12:
            return s2
        s = s2
    return s
