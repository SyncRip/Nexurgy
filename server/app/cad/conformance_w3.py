"""Requirement-checker support for the W3 kinds (prism / revolve / sweep / cut, and coil) — part of
:mod:`app.cad.conformance`.

Like the rest of the checker this works on the exported STEP solid with OCP only and never sees the ops. Each W3
requirement becomes an analytic region (:class:`ReqShape`): point containment, "on the boundary surface", probe
pairs straddling every outline edge (lines and arcs) and an OCP reference solid built from the requirement alone
(prism / revolution of a face made from its loops; a sweep as prisms along lines and partial revolutions along arcs).

- The composite occupancy (:func:`occupancy`) is what the whole requirement list implies at a point: inside a
  material requirement (prism / revolve / sweep / band; or the part's bounding box filler of the original band
  logic when the list has no W3 material) and not inside a removal (cut / hole / pocket). Probes whose expectation
  changes within the probe offset are skipped (corners, touching features). A modify check with the parent's STEP
  (:func:`prior_material_context`, RC04-A02) judges the final solid, not the change: the stated material ∪ (the
  parent's material − the stated removals) where the list states nothing (outside every stated body's unrounded
  extent and band, within what a stated envelope bounds), the parent's material replacing the bounding-box filler.
- The W3 items compare the solid with that occupancy just inside and just outside every outline edge at several
  stations, inside the region, at the end caps and below a blind floor.
- Coverage: faces and bores lying on a W3 requirement's boundary are explained (no unrequested recess / hole /
  edge break), and the reference solid of the volume accounting includes them. The surface checks (wall face classes,
  continuity side faces) explain a face by any geometric requirement's boundary: :func:`boundary_shapes` adds the
  pockets, bands and holes.
- Coil (generation supplement): the region is the coil law of :mod:`app.cad.coil` (point location by Newton on the
  centre line); probes sit across the section edges at stations on constant-pitch stretches. Its reference solid is
  built by :mod:`app.cad.coil_occ` (the same OCP construction as the kernel's coil op), so the independent evidence for
  a coil is the analytic probes, not the accounting.
- Text (generation reliability M): the glyphs of the requirement's text in the font the text op would choose
  (:mod:`app.cad.text_geometry`), as even-odd polygons in the text frame. Raised letters are an *addition* (material
  wherever the glyphs stand, on top of what the rest of the list leaves; the reference solid fuses them after the
  removals), engraved ones a removal. Probes straddle sampled letter outlines at mid-height; any face inside the letters'
  slab (text block x height) is explained.
- Loft: exact only at its sections (each section plane cuts the loft in that outline); probes and section areas are
  taken there (:func:`app.cad.conformance._check_loft`, the loft taken as its outline's prism near each section via
  ``occupancy(replace=…)``). Elsewhere (other requirements' probes, face explanation, accounting of a ruled loft) the
  reference solid is OCCT ThruSections through the same oriented outlines, the kernel's construction (ordered pairing:
  the outlines as stated, without the compatibility pass).
- Curves (surface sf-s1): Bezier / B-spline outline segments become exact OCCT curves from their own poles and knots
  (built here, not by the kernel); probes straddle them like any segment.
- Space sweep (surface S1): the section placed along the path by the checker's own frame law (:class:`SweepFrames`:
  RK4 parallel transport or the fixed projection, plus the twist; never :mod:`app.cad.space_path`), probed at stations
  over the arc length; the reference solid is the kernel's OCCT pipe construction (:mod:`app.cad.space_sweep_occ`) fed
  with these frames. The station sections are compared by :func:`app.cad.conformance._check_space_sweep`.
- Wall (surface S1): the walled body's cavity (:class:`app.cad.wall_check.WallShape`, a removal for the reference
  solid) makes the occupancy of a walled body its walls; the inner wall explains the inner faces.
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np

from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.Bnd import Bnd_Box
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeVertex, BRepBuilderAPI_MakeWire
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.TColStd import TColStd_Array1OfReal, TColStd_Array1OfInteger
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TopTools import TopTools_ListOfShape
from OCP.GC import GC_MakeArcOfCircle
from OCP.Geom import Geom_BezierCurve, Geom_BSplineCurve
from OCP.GeomAbs import GeomAbs_Plane
from OCP.IntTools import IntTools_FClass2d
from OCP.gp import gp_Ax1, gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Pnt2d, gp_Vec
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from .curves import Curve, Piece
from .occ import props, topo, vec
from .requirements import CircleContour, RectContour, contour_loops, requirements_sha256
from .sketch import Frame, Seg, cross3, dot3, loft_wire_loops, loop_distance, point_in_region, resolve_path, unit3

V3 = tuple[float, float, float]
W3_KINDS = ("prism", "revolve", "sweep", "cut", "coil", "text", "loft",
            "space_sweep")

_FINAL_MATERIAL: ContextVar[Any] = ContextVar("independent_final_material", default=None)


def _material_key(reqs: Sequence[Any]) -> str:
    return requirements_sha256([r for r in reqs if r.kind != "note"])


@contextmanager
def final_material_context(reqs: Sequence[Any], factory: Callable[[], Any]):
    """Share one independently built final reference only within this exact check."""
    token = _FINAL_MATERIAL.set((_material_key(reqs), factory))
    try:
        yield
    finally:
        _FINAL_MATERIAL.reset(token)


_PRIOR_MATERIAL: ContextVar[Callable[[Sequence[float]], bool] | None] = ContextVar("prior_material", default=None)


@contextmanager
def prior_material_context(inside: Callable[[Sequence[float]], bool] | None):
    """The parent's material (point containment in its STEP solid) for the occupancy of a modify check (RC04-A02)."""
    token = _PRIOR_MATERIAL.set(inside)
    try:
        yield
    finally:
        _PRIOR_MATERIAL.reset(token)


def final_material(reqs: Sequence[Any]) -> Any | None:
    if not any(r.kind == "edge_round" for r in reqs):
        return None
    context = _FINAL_MATERIAL.get()
    if context is None or context[0] != _material_key(reqs):
        raise ValueError("final rounds require the exact complete independent material context")
    return context[1]()


# --------------------------------------------------------------------------- #
# 2D regions from requirement contours
# --------------------------------------------------------------------------- #


class Region:
    """Outline minus holes (and minus extra voids)."""

    def __init__(self, outline: Any, voids: Sequence[Any] = ()):
        self.outer, self.holes = contour_loops(outline)
        for v in voids:
            vo, _ = contour_loops(v)
            self.holes.append(vo)

    @property
    def loops(self) -> list[list[Seg]]:
        return [self.outer, *self.holes]

    def contains(self, u: float, v: float) -> bool:
        return point_in_region((u, v), self.outer, self.holes)

    def distance(self, u: float, v: float) -> float:
        return min(loop_distance((u, v), lp) for lp in self.loops)

    def edge_pairs(self, delta: float) -> list[tuple[tuple[float, float], tuple[float, float], str]]:
        """(just inside, just outside, label) at 1/4, 1/2, 3/4 of every segment."""
        out = []
        for li, lp in enumerate(self.loops):
            for si, s in enumerate(lp):
                if s.length < 4 * delta:
                    continue
                what = f"{'outline' if li == 0 else f'void {li}'} segment {si + 1}"
                if s.kind == "arc" and s.center:
                    what += f" (arc R{s.radius:g} centre ({s.center[0]:g}, {s.center[1]:g}))"
                elif s.curve is not None:
                    what += " (Bezier)" if s.curve.knots is None else " (B-spline)"
                for t in (0.25, 0.5, 0.75):
                    q = s.point(t)
                    tx, ty = s.tangent(t)
                    a = (q[0] - ty * delta, q[1] + tx * delta)
                    b = (q[0] + ty * delta, q[1] - tx * delta)
                    ia, ib = self.contains(*a), self.contains(*b)
                    if ia != ib:
                        out.append((a, b, what) if ia else (b, a, what))
        return out

    def samples(self, n: int = 4, margin: float = 0.05) -> list[tuple[float, float]]:
        from .sketch import loop_support

        xs_hi, xs_lo = loop_support(self.outer, (1, 0)), -loop_support(self.outer, (-1, 0))
        ys_hi, ys_lo = loop_support(self.outer, (0, 1)), -loop_support(self.outer, (0, -1))
        cand = []
        k = 13
        for i in range(k):
            for j in range(k):
                p = (xs_lo + (i + 0.5) * (xs_hi - xs_lo) / k, ys_lo + (j + 0.5) * (ys_hi - ys_lo) / k)
                if self.contains(*p):
                    d = self.distance(*p)
                    if d > margin:
                        cand.append((d, p))
        cand.sort(reverse=True)
        size = max(1e-6, min(xs_hi - xs_lo, ys_hi - ys_lo))
        out: list[tuple[float, float]] = []
        for _, p in cand:
            if len(out) >= n:
                break
            if all(math.dist(p, q) > 0.15 * size for q in out):
                out.append(p)
        return out


# --------------------------------------------------------------------------- #
# OCP construction from loops (independent of the modeling tools)
# --------------------------------------------------------------------------- #


def curve_edge(s: Seg, to3: Callable[[float, float], V3]) -> Any:
    """The exact edge of a Bezier / B-spline segment: its poles mapped by ``to3`` (affine, so the curve maps exactly),
    a B-spline's knots as unique values with multiplicities."""
    c = s.curve
    assert c is not None
    poles = TColgp_Array1OfPnt(1, len(c.poles))
    for i, p in enumerate(c.poles, 1):
        poles.SetValue(i, gp_Pnt(*to3(*p)))
    if c.knots is None and c.weights is not None:
        weights = TColStd_Array1OfReal(1, len(c.weights))
        for i, w in enumerate(c.weights, 1):
            weights.SetValue(i, w)
        return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles, weights)).Edge()
    if c.knots is None:
        return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge()
    uniq = sorted(set(c.knots))
    knots, mults = TColStd_Array1OfReal(1, len(uniq)), TColStd_Array1OfInteger(1, len(uniq))
    for i, k in enumerate(uniq, 1):
        knots.SetValue(i, k)
        mults.SetValue(i, c.knots.count(k))
    return BRepBuilderAPI_MakeEdge(Geom_BSplineCurve(poles, knots, mults, c.degree)).Edge()


def _wire(segs: Sequence[Seg], to3: Callable[[float, float], V3], normal: V3, xdir: V3) -> Any:
    mk = BRepBuilderAPI_MakeWire()
    for s in segs:
        if s.kind == "line":
            mk.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*to3(*s.p0)), gp_Pnt(*to3(*s.p1))).Edge())
        elif s.curve is not None:
            mk.Add(curve_edge(s, to3))
        elif abs(s.sweep) >= 2 * math.pi - 1e-9:
            assert s.center is not None
            circ = gp_Circ(gp_Ax2(gp_Pnt(*to3(*s.center)), gp_Dir(*normal), gp_Dir(*xdir)), s.radius)
            mk.Add(BRepBuilderAPI_MakeEdge(circ).Edge())
        else:
            arc = GC_MakeArcOfCircle(gp_Pnt(*to3(*s.p0)), gp_Pnt(*to3(*s.point(0.5))), gp_Pnt(*to3(*s.p1))).Value()
            mk.Add(BRepBuilderAPI_MakeEdge(arc).Edge())
    return mk.Wire()


def region_face(region: Region, to3: Callable[[float, float], V3], normal: V3, xdir: V3) -> Any:
    return loops_face(region.outer, region.holes, to3, normal, xdir)


def loops_face(outer: Sequence[Seg], holes: Sequence[Sequence[Seg]], to3: Callable[[float, float], V3],
               normal: V3, xdir: V3) -> Any:
    """Construct the analytic line/arc outline independently of the modeling kernel."""
    face = BRepBuilderAPI_MakeFace(_wire(outer, to3, normal, xdir), True).Face()
    for h in holes:
        hole = BRepBuilderAPI_MakeFace(_wire(h, to3, normal, xdir), True).Face()
        op = BRepAlgoAPI_Cut(face, hole)
        op.Build()
        exp = TopExp_Explorer(op.Shape(), TopAbs_FACE)
        face = exp.Current() if exp.More() else face
    return face


def fuse_all(shapes: Sequence[Any]) -> Any:
    base = shapes[0]
    for s in shapes[1:]:
        op = BRepAlgoAPI_Fuse(base, s)
        op.SetFuzzyValue(1e-6)
        op.Build()
        if not op.IsDone():
            raise RuntimeError("boolean fuse failed")
        base = op.Shape()
    return base


def common(a: Any, b: Any) -> Any:
    op = BRepAlgoAPI_Common(a, b)
    op.Build()
    return op.Shape()


# --------------------------------------------------------------------------- #
# Requirement shapes
# --------------------------------------------------------------------------- #


class ReqShape:
    """Analytic region of one W3 requirement. ``removal`` for cuts; ``addition`` for raised letters (material added on
    top of whatever the other requirements leave)."""

    removal = False
    addition = False
    #: How far the reference solid may stand from the exact region (an approximated construction); booleans against
    #: it treat geometry this close as coincident.
    fuzzy = 0.0

    def __init__(self, req: Any):
        self.req = req

    def contains(self, p: Sequence[float]) -> bool:
        raise NotImplementedError

    def hull(self, p: Sequence[float]) -> bool:
        """The region before the rounds the requirement declares on itself take its edges off."""
        return self.contains(p)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        raise NotImplementedError

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        """(world point just inside the region, just outside, label)."""
        raise NotImplementedError

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        """World points well inside the region."""
        raise NotImplementedError

    def solid(self, reach: float) -> Any:
        raise NotImplementedError

    def hull_solid(self, reach: float) -> Any:
        """The solid of :meth:`hull`."""
        return self.solid(reach)


def slab_boundary(region: Region, u: float, v: float, s: float, lo: float, hi: float, tol: float, *,
                  ends: tuple[bool, bool] = (True, True)) -> bool:
    """On the boundary of ``region`` swept along its normal from s = ``lo`` to ``hi`` (a prism, a cut, a pocket, a
    band): its walls, and each end that is a face (``ends``: the one at ``lo``, the one at ``hi``)."""
    if lo - tol <= s <= hi + tol and region.distance(u, v) <= tol:
        return True
    if not any(face and abs(s - e) <= tol for face, e in zip(ends, (lo, hi))):
        return False
    return region.contains(u, v) or region.distance(u, v) <= tol


class PrismShape(ReqShape):
    def __init__(self, req: Any):
        super().__init__(req)
        self.f = req.plane.frame()
        self.region = Region(req.outline, req.voids)
        self.s0, self.s1 = float(req.s0), float(req.s1)
        self._ref: Any = None
        self._cls: Any = None

    def _classify(self, p: Sequence[float], tol: float) -> Any:
        if self._cls is None:
            self._cls = BRepClass3d_SolidClassifier(self.solid(0.0))
        self._cls.Perform(gp_Pnt(float(p[0]), float(p[1]), float(p[2])), tol)
        return self._cls.State()

    def contains(self, p: Sequence[float]) -> bool:
        if self.req.edge_rounds:
            return self._classify(p, 1e-7) in (TopAbs_IN, TopAbs_ON)
        return self.hull(p)

    def hull(self, p: Sequence[float]) -> bool:
        u, v, s = self.f.local(p)
        return self.s0 <= s <= self.s1 and self.region.contains(u, v)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        if self.req.edge_rounds:
            return self._classify(p, tol) == TopAbs_ON
        u, v, s = self.f.local(p)
        return slab_boundary(self.region, u, v, s, self.s0, self.s1, tol)

    def probe_pairs(self, delta: float, reach: float, *, include_round_faces: bool = True) -> list[tuple[V3, V3, str]]:
        L = self.s1 - self.s0
        out = []
        for frac in (0.25, 0.5, 0.75):
            s = self.s0 + frac * L
            out += [(self.f.point(a[0], a[1], s), self.f.point(b[0], b[1], s), f"{w} at s {s:g}") for a, b, w in self.region.edge_pairs(delta)]
        if L > 4 * delta:
            for u, v in self.region.samples(3):
                out.append((self.f.point(u, v, self.s0 + delta), self.f.point(u, v, self.s0 - delta), f"end face s {self.s0:g}"))
                out.append((self.f.point(u, v, self.s1 - delta), self.f.point(u, v, self.s1 + delta), f"end face s {self.s1:g}"))
        if not self.req.edge_rounds:
            return out
        # Existing profile stations still cover walls and openings. Retain only pairs that really
        # straddle the rounded BRep, then probe its trimmed cap/fillet faces as well.
        out = [(a, b, w) for a, b, w in out if self.contains(a) and not self.contains(b)]
        if include_round_faces:
            out += self.round_face_probe_pairs(delta, reach)
        return out

    def round_face_probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        """The existing extra trimmed-face samples of a reference with declared cap rounds.

        Keep the complete rounded BRep face set, including its trimmed planar caps.
        A checker can choose a separate offset without changing ordinary wall/end probes.
        """
        out: list[tuple[V3, V3, str]] = []
        if not self.req.edge_rounds:
            return out
        exp = TopExp_Explorer(self.solid(reach), TopAbs_FACE)
        index = 0
        while exp.More():
            index += 1
            face = TopoDS.Face(exp.Current())
            trim = IntTools_FClass2d(face, 1e-7)
            normal = BRepGProp_Face(face)
            u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
            for fu in (0.2, 0.5, 0.8):
                for fv in (0.2, 0.5, 0.8):
                    u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
                    if trim.Perform(gp_Pnt2d(u, v)) == TopAbs_OUT:
                        continue
                    p, n = gp_Pnt(), gp_Vec()
                    normal.Normal(u, v, p, n)
                    if n.Magnitude() <= 1e-12:
                        continue
                    n.Normalize()
                    q, d = (p.X(), p.Y(), p.Z()), (n.X(), n.Y(), n.Z())
                    a = tuple(q[k] - delta * d[k] for k in range(3))
                    b = tuple(q[k] + delta * d[k] for k in range(3))
                    if self.contains(a) and not self.contains(b):
                        out.append((a, b, f"rounded prism face {index}"))
            exp.Next()
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        sm = 0.5 * (self.s0 + self.s1)
        points = [(self.f.point(u, v, sm), "inside the prism") for u, v in self.region.samples(4)]
        return [(p, w) for p, w in points if self.contains(p)] if self.req.edge_rounds else points

    def hull_solid(self, reach: float) -> Any:
        f = self.f.moved(w=self.s0)
        face = region_face(self.region, lambda u, v: f.point(u, v), f.z, f.x)
        return BRepPrimAPI_MakePrism(face, gp_Vec(*[c * (self.s1 - self.s0) for c in f.z])).Shape()

    def solid(self, reach: float) -> Any:
        if self._ref is not None:
            return self._ref
        shape = self.hull_solid(reach)
        for item in self.req.edge_rounds:
            level = self.s1 if item.edges.group == "top_outer" else self.s0
            edges: list[Any] = []
            exp = TopExp_Explorer(shape, TopAbs_FACE)
            while exp.More():
                cap = TopoDS.Face(exp.Current())
                surf = BRepAdaptor_Surface(cap)
                if surf.GetType() == GeomAbs_Plane:
                    plane = surf.Plane()
                    n, p = plane.Axis().Direction(), plane.Location()
                    parallel = abs(n.X() * self.f.z[0] + n.Y() * self.f.z[1] + n.Z() * self.f.z[2])
                    if parallel >= 1 - 1e-7 and abs(self.f.local((p.X(), p.Y(), p.Z()))[2] - level) <= 1e-6:
                        rim = TopExp_Explorer(BRepTools.OuterWire_s(cap), TopAbs_EDGE)
                        while rim.More():
                            e = TopoDS.Edge(rim.Current())
                            if not any(e.IsSame(old) for old in edges):
                                edges.append(e)
                            rim.Next()
                exp.Next()
            if not edges:
                raise RuntimeError(f"{self.req.id}: no {item.edges.group} edges on the reference prism")
            mk = BRepFilletAPI_MakeFillet(shape)
            for e in edges:
                mk.Add(float(item.radius), e)
            mk.Build()
            if not mk.IsDone() or mk.Shape().IsNull() or not BRepCheck_Analyzer(mk.Shape()).IsValid():
                raise RuntimeError(f"{self.req.id}: reference prism edge round could not be built")
            shape = mk.Shape()
        if self.req.edge_rounds:
            self._ref = shape
        return shape


class RevolveShape(ReqShape):
    def __init__(self, req: Any):
        super().__init__(req)
        a = unit3(req.axis)
        ref = req.ref_dir if req.ref_dir is not None else Frame.make(req.axis_origin, a).x
        f = Frame.make(req.axis_origin, a, ref)
        self.o, self.a, self.y, self.z = f.origin, a, f.x, f.y  # axis, radial reference, third axis
        self.region = Region(req.section)
        self.angle = math.radians(float(req.angle))
        self.full = req.angle >= 360.0 - 1e-9

    def _local(self, p: Sequence[float]) -> tuple[float, float, float]:
        d = (p[0] - self.o[0], p[1] - self.o[1], p[2] - self.o[2])
        u = dot3(d, self.a)
        w = (d[0] - u * self.a[0], d[1] - u * self.a[1], d[2] - u * self.a[2])
        r = math.sqrt(dot3(w, w))
        phi = math.atan2(dot3(w, self.z), dot3(w, self.y)) % (2 * math.pi)
        return u, r, phi

    def _point(self, u: float, r: float, phi: float) -> V3:
        return tuple(self.o[k] + u * self.a[k] + r * (math.cos(phi) * self.y[k] + math.sin(phi) * self.z[k]) for k in range(3))  # type: ignore[return-value]

    def contains(self, p: Sequence[float]) -> bool:
        u, r, phi = self._local(p)
        return (self.full or phi <= self.angle) and self.region.contains(u, r)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        u, r, phi = self._local(p)
        if self.full or phi <= self.angle + tol / max(r, 1e-6):
            if self.region.distance(u, r) <= tol:
                return True
        if not self.full:
            near_end = min(phi, abs(phi - self.angle), 2 * math.pi - phi) * max(r, 1e-6) <= tol
            return near_end and (self.region.contains(u, r) or self.region.distance(u, r) <= tol)
        return False

    def _phis(self) -> list[float]:
        return [self.angle * f for f in (0.125, 0.375, 0.625, 0.875)]

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        out = []
        for phi in self._phis():
            for a, b, w in self.region.edge_pairs(delta):
                if min(a[1], b[1]) <= 0:
                    continue  # on the axis: the mirrored section is on the other side
                out.append((self._point(a[0], a[1], phi), self._point(b[0], b[1], phi), f"section {w} at {math.degrees(phi):.0f}°"))
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return [(self._point(u, r, phi), "inside the revolved section") for phi in self._phis()[:2] for u, r in self.region.samples(3)]

    def solid(self, reach: float) -> Any:
        face = region_face(self.region, lambda u, v: self._point(u, v, 0.0), cross3(self.a, self.y), self.a)
        return BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(*self.o), gp_Dir(*self.a)), self.angle).Shape()


class SweepShape(ReqShape):
    def __init__(self, req: Any):
        super().__init__(req)
        self.pf = req.plane.frame()
        self.segs = resolve_path(req.path.start, req.path.segments)
        self.region = Region(req.section)

    def _pieces(self, p: Sequence[float]) -> list[tuple[float, float, float, Seg]]:
        """Per path segment: (fraction along it, u, v) of the point in that segment's section frame."""
        x, y, w = self.pf.local(p)
        out = []
        for s in self.segs:
            if s.kind == "line":
                tx, ty = s.tangent(0.0)
                dx, dy = x - s.p0[0], y - s.p0[1]
                along = dx * tx + dy * ty
                u = -dx * ty + dy * tx  # left of travel
                out.append((along / s.length, u, w, s))
            else:
                c = s.center
                assert c is not None
                rho = math.hypot(x - c[0], y - c[1])
                ang = math.atan2(y - c[1], x - c[0])
                d = (ang - s.a0) % (2 * math.pi) if s.sweep > 0 else (s.a0 - ang) % (2 * math.pi)
                if d > abs(s.sweep) + 1e-9 and d > math.pi + abs(s.sweep) / 2:
                    d -= 2 * math.pi  # just before the start
                u = s.radius - rho if s.sweep > 0 else rho - s.radius
                out.append((d / abs(s.sweep), u, w, s))
        return out

    def contains(self, p: Sequence[float]) -> bool:
        return any(0.0 <= t <= 1.0 and self.region.contains(u, v) for t, u, v, _ in self._pieces(p))

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        pcs = self._pieces(p)
        for t, u, v, s in pcs:
            span = tol / max(s.length, 1e-9)
            if -span <= t <= 1 + span and self.region.distance(u, v) <= tol:
                return True
        for (t, u, v, s), end in ((pcs[0], 0.0), (pcs[-1], 1.0)):
            if abs(t - end) * s.length <= tol and (self.region.contains(u, v) or self.region.distance(u, v) <= tol):
                return True
        return False

    def _section_at(self, s: Seg, t: float) -> Callable[[float, float], V3]:
        q = s.point(t)
        tx, ty = s.tangent(t)
        base = self.pf.point(q[0], q[1])
        left = self.pf.vector(-ty, tx)
        return lambda u, v: tuple(base[k] + u * left[k] + v * self.pf.z[k] for k in range(3))  # type: ignore[return-value]

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        out = []
        for i, s in enumerate(self.segs):
            to3 = self._section_at(s, 0.5)
            out += [(to3(*a), to3(*b), f"section {w} at path segment {i + 1}") for a, b, w in self.region.edge_pairs(delta)]
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return [(self._section_at(s, 0.5)(u, v), "inside the swept section") for s in self.segs for u, v in self.region.samples(2)]

    def solid(self, reach: float) -> Any:
        pieces = []
        for s in self.segs:
            to3 = self._section_at(s, 0.0)
            tx, ty = s.tangent(0.0)
            T = self.pf.vector(tx, ty)
            left = self.pf.vector(-ty, tx)
            face = region_face(self.region, to3, T, left)
            if s.kind == "line":
                pieces.append(BRepPrimAPI_MakePrism(face, gp_Vec(*[c * s.length for c in T])).Shape())
            else:
                assert s.center is not None
                axis = self.pf.z if s.sweep > 0 else tuple(-c for c in self.pf.z)
                pieces.append(BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(*self.pf.point(*s.center)), gp_Dir(*axis)), abs(s.sweep)).Shape())
        return fuse_all(pieces)


class CutShape(ReqShape):
    removal = True

    def __init__(self, req: Any):
        super().__init__(req)
        self.f = req.plane.frame()
        self.region = Region(req.outline)
        self.depth = None if req.through else float(req.depth)

    def contains(self, p: Sequence[float]) -> bool:
        u, v, s = self.f.local(p)
        return s <= 0.0 and (self.depth is None or s >= -self.depth) and self.region.contains(u, v)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        u, v, s = self.f.local(p)
        lo = -math.inf if self.depth is None else -self.depth
        return slab_boundary(self.region, u, v, s, lo, 0.0, tol, ends=(self.depth is not None, False))

    def _depth(self, reach: float) -> float:
        return self.depth if self.depth is not None else reach

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        d = self._depth(reach)
        out = []
        for frac in ((0.5,) if self.depth is None else (0.25, 0.75)):
            s = -d * frac if self.depth is not None else -min(d, 2.0 * delta + 0.5 * d)
            out += [(self.f.point(a[0], a[1], s), self.f.point(b[0], b[1], s), f"{w} at depth {-s:g}") for a, b, w in self.region.edge_pairs(delta)]
        if self.depth is not None:
            for u, v in self.region.samples(3):
                out.append((self.f.point(u, v, -self.depth + delta), self.f.point(u, v, -self.depth - delta), f"floor at depth {self.depth:g}"))
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        d = self._depth(reach)
        fr = (0.1, 0.5, 0.9) if self.depth is not None else (0.05,)
        return [(self.f.point(u, v, -d * k if self.depth is not None else -k * min(d, 10.0)), "inside the cut")
                for u, v in self.region.samples(3) for k in fr]

    def solid(self, reach: float) -> Any:
        # The entry plane bounds the removal, including when it trims a body's top from the opposite direction.
        # Extending behind it removes unstated material and contradicts contains() and the section probes.
        f = self.f
        face = region_face(self.region, lambda u, v: f.point(u, v), f.z, f.x)
        return BRepPrimAPI_MakePrism(face, gp_Vec(*[-c * self._depth(reach) for c in f.z])).Shape()


class _WireSection(Region):
    """A coil's wire section centred on its centre line: analytic containment and distance (a loop's ray test is
    ambiguous exactly at the centre of a circle)."""

    def __init__(self, kind: str, s_rad: float, s_ax: float):
        super().__init__(CircleContour(center=(0.0, 0.0), diameter=s_rad) if kind == "circle"
                         else RectContour(center=(0.0, 0.0), size=(s_rad, s_ax)))
        self.kind, self.a, self.b = kind, s_rad / 2.0, s_ax / 2.0

    def contains(self, u: float, v: float) -> bool:
        if self.kind == "circle":
            return u * u + v * v <= self.a * self.a
        return abs(u) <= self.a and abs(v) <= self.b

    def distance(self, u: float, v: float) -> float:
        if self.kind == "circle":
            return abs(math.hypot(u, v) - self.a)
        du, dv = abs(u) - self.a, abs(v) - self.b
        if du <= 0 and dv <= 0:
            return min(-du, -dv)
        return math.hypot(max(du, 0.0), max(dv, 0.0))


class CoilShape(ReqShape):
    def __init__(self, req: Any):
        super().__init__(req)
        self.f = Frame.make(req.axis_origin, req.axis)
        self.law = req.law()
        s_rad, s_ax = req.section_size()
        self.kind = req.section.kind
        self.region = _WireSection(self.kind, s_rad, s_ax)

    def contains(self, p: Sequence[float]) -> bool:
        return self.law.contains(self.f.local(p), self.region.contains)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        q = self.f.local(p)
        law = self.law
        if law.ground and (abs(q[2]) <= tol or abs(q[2] - law.length) <= tol):  # a ground face
            if any(-tol <= t <= law.turns + tol and (self.region.contains(u, v) or self.region.distance(u, v) <= tol)
                   for t, u, v in law.locate(q)):
                return True
        if law.ground and not (-tol <= q[2] <= law.length + tol):
            return False
        for t, u, v in law.locate(q):
            span = tol / law.speed(min(max(t, 0.0), law.turns))
            if -span <= t <= law.turns + span and self.region.distance(u, v) <= tol:
                return True
            for end in (0.0, law.turns):  # the wire's end caps
                if abs(t - end) <= span and (self.region.contains(u, v) or self.region.distance(u, v) <= tol):
                    return True
        return False

    def _to3(self, t: float) -> Callable[[float, float], V3]:
        return lambda u, v: self.f.point(*self.law.section_point(t, u, v))

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        out = []
        for t in self.law.stations(4):
            to3 = self._to3(t)
            out += [(to3(*a), to3(*b), f"coil section {w} at turn {t:.3g}") for a, b, w in self.region.edge_pairs(delta)]
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return [(self._to3(t)(u, v), "inside the coil wire") for t in self.law.stations(4) for u, v in self.region.samples(2)]

    def solid(self, reach: float) -> Any:
        from .coil_occ import coil_solid

        return coil_solid(self.law, self.f, self.kind)


#: Glyph faces and outline segments per (text, font, height, font dirs): one check builds the text shapes several times.
_GLYPHS: dict[tuple[Any, ...], tuple[list[Any], Any, list[tuple[int, int]], str | None]] = {}


class TextShape(ReqShape):
    """Lettering: see the module doc. Without a usable font the region is empty (``error`` says why): the item is then
    not evaluated."""

    MAX_PAIRS = 32

    def __init__(self, req: Any):
        super().__init__(req)
        from . import text_geometry as tg

        self.f = req.plane.frame().moved(float(req.at[0]), float(req.at[1]), 0.0).rotated(float(req.rotation))
        self.depth = float(req.depth)
        self.removal, self.addition = self.depth < 0, self.depth > 0
        self.s0, self.s1 = (0.0, self.depth) if self.depth > 0 else (self.depth, 0.0)
        key = (req.text, req.font, float(req.height), tg.font_dirs())
        hit = _GLYPHS.get(key)
        if hit is None:
            error: str | None = None
            faces: list[Any] = []
            try:
                faces = tg.text_faces(req.text, tg.resolve_font(req.text, req.font), float(req.height))
            except Exception as exc:  # no usable font, no outline
                error = str(getattr(exc, "message", exc))
            segs: list[tuple[float, float, float, float]] = []
            ranges: list[tuple[int, int]] = []  # the segments of each glyph face
            for face in faces:
                first = len(segs)
                for wire in topo.wires(face):
                    edges = BRepTools_WireExplorer(wire)  # connection order
                    while edges.More():
                        edge = TopoDS.Edge_s(edges.Current())
                        edges.Next()
                        n = 2 if topo.geom_name(edge) == "LINE" else 9
                        pts = [topo.point_at(edge, i / (n - 1)) for i in range(n)]
                        segs += [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])
                                 if abs(a[0] - b[0]) + abs(a[1] - b[1]) > 1e-12]
                ranges.append((first, len(segs)))
            hit = (faces, np.array(segs, dtype=float).reshape(-1, 4), ranges, error)
            if len(_GLYPHS) > 64:
                _GLYPHS.clear()
            _GLYPHS[key] = hit
        self.faces, self.segs, self.ranges, self.error = hit
        if len(self.segs):
            self.half_w = float(np.abs(self.segs[:, [0, 2]]).max())
            self.half_h = float(np.abs(self.segs[:, [1, 3]]).max())
        else:
            self.half_w = self.half_h = 0.0

    def _in2d(self, u: float, v: float) -> bool:
        if not len(self.segs) or abs(u) > self.half_w or abs(v) > self.half_h:
            return False
        x0, y0, x1, y1 = self.segs[:, 0], self.segs[:, 1], self.segs[:, 2], self.segs[:, 3]
        cross = (y0 > v) != (y1 > v)
        with np.errstate(divide="ignore", invalid="ignore"):
            xi = x0 + (v - y0) * (x1 - x0) / (y1 - y0)
        return bool(int((cross & (u < xi)).sum()) % 2)

    def contains(self, p: Sequence[float]) -> bool:
        u, v, s = self.f.local(p)
        return self.s0 <= s <= self.s1 and self._in2d(u, v)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        if not len(self.segs):
            return False
        u, v, s = self.f.local(p)
        return self.s0 - tol <= s <= self.s1 + tol and abs(u) <= self.half_w + tol and abs(v) <= self.half_h + tol

    def _pair(self, g: Any, delta: float) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """(just inside, just outside) the letters across segment ``g``, None when both or neither side is inside."""
        mx, my = (g[0] + g[2]) / 2.0, (g[1] + g[3]) / 2.0
        L = math.hypot(g[2] - g[0], g[3] - g[1])
        nx, ny = -(g[3] - g[1]) / L, (g[2] - g[0]) / L
        a, b = (mx + nx * delta, my + ny * delta), (mx - nx * delta, my - ny * delta)
        ia, ib = self._in2d(*a), self._in2d(*b)
        return None if ia == ib else ((a, b) if ia else (b, a))

    def _pairs2d(self, delta: float) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        long = [g for g in self.segs if math.hypot(g[2] - g[0], g[3] - g[1]) > 2.0 * delta]
        step = max(1, len(long) // self.MAX_PAIRS)
        return [pr for g in long[::step][: self.MAX_PAIRS] if (pr := self._pair(g, delta)) is not None]

    def _face_points(self, delta: float) -> list[tuple[float, float]]:
        """One point just inside every glyph face (across its longest outline segment): a missing or different letter
        is probed even where the sampled outline pairs miss it."""
        out = []
        for a, b in self.ranges:
            seg = self.segs[a:b]
            if not len(seg):
                continue
            g = seg[int(np.argmax(np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])))]
            pr = self._pair(g, delta)
            if pr is not None:
                out.append(pr[0])
        return out

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        sm = 0.5 * (self.s0 + self.s1)
        return [(self.f.point(a[0], a[1], sm), self.f.point(b[0], b[1], sm), "letter outline") for a, b in self._pairs2d(delta)]

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        sm = 0.5 * (self.s0 + self.s1)
        return [(self.f.point(a[0], a[1], sm), "inside a letter") for a in self._face_points(min(0.05, max(0.01, abs(self.depth) / 3.0)))]

    def volume(self) -> float:
        """Signed material of the letters: glyph area × depth (+ raised, − engraved)."""
        return sum(props.area(f) for f in self.faces) * self.depth

    def mask(self, margin: float = 0.2) -> Any:
        """A box around the letters' slab (text block + ``margin``, 0.01 mm beyond both slab faces): the volume
        accounting compares the solid and the reference with it removed (the letters are checked on their own)."""
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

        e = 0.01
        corner = self.f.point(-self.half_w - margin, -self.half_h - margin, self.s0 - e)
        ax = gp_Ax2(gp_Pnt(*corner), gp_Dir(*self.f.z), gp_Dir(*self.f.x))
        return BRepPrimAPI_MakeBox(ax, 2 * (self.half_w + margin), 2 * (self.half_h + margin), self.s1 - self.s0 + 2 * e).Shape()

    def solid(self, reach: float) -> Any:
        if not self.faces:
            raise ValueError(f"{self.req.id}: no letters ({self.error or 'no outline'})")
        start = self.f.moved(w=1.0) if self.removal else self.f
        place = vec.frame_trsf(start.origin, start.z, start.x)
        length = -(1.0 + abs(self.depth)) if self.removal else self.depth
        along = gp_Vec(*[c * length for c in start.z])
        return topo.compound([BRepPrimAPI_MakePrism(topo.moved(face, place), along).Shape() for face in self.faces])


LOFT_END = 0.005  # mm: an end section is probed and cut this far inside the loft (its cap face is boundary)


def _loft_wire(loop: Sequence[Seg], f: Frame) -> Any:
    """One loft section's wire, its edges added as one list (vertices merged as the kernel's wires are; edge by edge,
    a split circle's closing vertex can stay apart and ThruSections then pairs it wrongly). A full circle keeps its
    sense and starts at its segment's start."""
    edges = TopTools_ListOfShape()
    for s in loop:
        if s.kind == "line":
            edges.Append(BRepBuilderAPI_MakeEdge(gp_Pnt(*f.point(*s.p0)), gp_Pnt(*f.point(*s.p1))).Edge())
        elif s.curve is not None:
            edges.Append(curve_edge(s, f.point))
        elif abs(s.sweep) >= 2 * math.pi - 1e-9:
            assert s.center is not None
            seam = f.vector((s.p0[0] - s.center[0]) / s.radius, (s.p0[1] - s.center[1]) / s.radius)
            normal = f.z if s.sweep > 0 else tuple(-c for c in f.z)
            edges.Append(BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(gp_Pnt(*f.point(*s.center)), gp_Dir(*normal), gp_Dir(*seam)), s.radius)).Edge())
        else:
            arc = GC_MakeArcOfCircle(gp_Pnt(*f.point(*s.p0)), gp_Pnt(*f.point(*s.point(0.5))), gp_Pnt(*f.point(*s.p1))).Value()
            edges.Append(BRepBuilderAPI_MakeEdge(arc).Edge())
    mk = BRepBuilderAPI_MakeWire()
    mk.Add(edges)
    mk.Build()
    return mk.Wire()


class LoftShape(ReqShape):
    """A native loft states its section outlines; bounded_c1 also states its shared cubic transverse law. Each section
    plane cuts it in that outline (an end section just inside its cap). Between sections the material is the declared
    construction's (ruled: straight; native smooth: OCCT interpolation; bounded_c1: linear axial/smoothstep transverse), so
    containment and boundary use the reference solid built here from the requirement alone with OCCT ThruSections (the
    kernel's construction, like the coil's), or the opt-in bounded builder. Independent evidence includes the actual
    section check of :func:`app.cad.conformance._check_loft`; bounded_c1 additionally enables material accounting.
    Native smooth lofts keep their historical sections-only accounting scope."""

    def __init__(self, req: Any):
        super().__init__(req)
        self.layout = req.layout()
        #: a hollow loft (K11): the loft through the inner outlines is taken out of it (open at both ends)
        self.inner = req.inner_layout() if req.sections[0].inner is not None else None
        self.regions = [Region(s.outline, [s.inner] if s.inner is not None else []) for s in req.sections]
        secs = self.layout.sections
        #: signed offset along each section's normal where it is probed (0 inside the loft, LOFT_END into it at the ends)
        self.offsets = [0.0] * len(secs)
        self.offsets[0] = -LOFT_END * dot3(self.layout.start_out, secs[0].frame.z)
        self.offsets[-1] = -LOFT_END * dot3(self.layout.end_out, secs[-1].frame.z)
        self._ref: Any = None
        self._cls: Any = None
        self._outer_bounds: tuple[V3, V3] | None = None

    def frame(self, i: int) -> Frame:
        """Section ``i``'s frame moved to its probing offset."""
        return self.layout.sections[i].frame.moved(w=self.offsets[i])

    def membership(self, i: int) -> Callable[[Sequence[float]], bool]:
        """The loft near section ``i`` taken as that outline's prism (exact on the section plane)."""
        f, region = self.layout.sections[i].frame, self.regions[i]
        return lambda p: region.contains(*f.local(p)[:2])

    def _classify(self, p: Sequence[float], tol: float) -> Any:
        if self._cls is None:
            solid = self.solid(0.0)
            # Use a conservative BRep box, never section bounds (smooth lofts may bulge).
            try:
                box = Bnd_Box()
                BRepBndLib.Add_s(solid, box, False)
                if not box.IsVoid() and not box.IsWhole():
                    a, b = box.CornerMin(), box.CornerMax()
                    self._outer_bounds = ((a.X(), a.Y(), a.Z()), (b.X(), b.Y(), b.Z()))
            except Exception:  # no safe box: retain the original classifier path
                pass
            self._cls = BRepClass3d_SolidClassifier(solid)
        if self._outer_bounds is not None:
            lo, hi = self._outer_bounds
            margin = max(0.0, tol) + 1e-7
            if any(p[k] < lo[k] - margin or p[k] > hi[k] + margin for k in range(3)):
                return TopAbs_OUT
        self._cls.Perform(gp_Pnt(float(p[0]), float(p[1]), float(p[2])), tol)
        return self._cls.State()

    def contains(self, p: Sequence[float]) -> bool:
        return self._classify(p, 1e-7) != TopAbs_OUT

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        return self._classify(p, tol) == TopAbs_ON

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        out = []
        for i, region in enumerate(self.regions):
            f = self.frame(i)
            out += [(f.point(*a), f.point(*b), f"section {i + 1} {w}") for a, b, w in region.edge_pairs(delta)]
        return out

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return [(self.frame(i).point(u, v), f"inside section {i + 1}") for i, r in enumerate(self.regions) for u, v in r.samples(3)]

    def solid(self, reach: float) -> Any:
        if self._ref is None:
            if self.req.interpolation == "bounded_c1":
                from .bounded_loft import make_bounded_loft
                self._ref = make_bounded_loft(self.layout).solid
                return self._ref
            self._ref = self._thru(self.layout)
            if self.inner is not None:
                op = BRepAlgoAPI_Cut(self._ref, self._thru(self.inner))
                op.Build()
                if not op.IsDone():
                    raise RuntimeError(f"{self.req.id}: the reference hollow loft could not be built")
                self._ref = op.Shape()
        return self._ref

    def _thru(self, layout: Any) -> Any:
        mk = BRepOffsetAPI_ThruSections(True, bool(self.req.ruled))
        mk.CheckCompatibility(not layout.ordered)
        for s, loop in zip(layout.sections, loft_wire_loops(layout)):
            mk.AddWire(_loft_wire(loop, s.frame))
        mk.Build()
        if not mk.IsDone():
            raise RuntimeError(f"{self.req.id}: the reference loft could not be built")
        return mk.Shape()


SWEEP_STATIONS = 9
SWEEP_END = 0.5  # mm: the first and last station sit this far inside the path ends
SWEEP_STEP = 0.5  # mm: largest RK4 step of the checker's frame transport (and at least 16 steps per Bezier piece)


def _v_unit(a: Sequence[float]) -> V3:
    n = math.sqrt(dot3(a, a))
    return (a[0] / n, a[1] / n, a[2] / n)


def path_curves(path: Any) -> list[Curve]:
    """The segments of a space-sweep path as :class:`app.cad.curves.Curve` (a line as a degree-1 curve), read from the
    requirement data."""
    cur = tuple(float(c) for c in path.start)
    out = []
    for sg in path.segments:
        to = tuple(float(c) for c in sg.to)
        if sg.kind == "line":
            out.append(Curve(1, (cur, to), None, (Piece((cur, to), 0.0, 1.0),)))
        elif sg.kind == "bezier":
            out.append(Curve.bezier([cur, *sg.ctrl, to], sg.degree, dim=3))
        else:
            out.append(Curve.bspline([cur, *sg.ctrl, to], sg.knots, sg.degree, dim=3))
        cur = to
    return out


class SweepFrames:
    """The checker's own frame law of a space-sweep requirement (design §4: never :mod:`app.cad.space_path`). Arc
    length and the u axis are integrated together by classical RK4 over every Bezier piece of the path, state
    (t, x): dt/ds = 1 / |P′(t)|, and for ``parallel`` the parallel-transport law dx/ds = −(x · dT/ds) T with
    dT/ds = (P″ − T (T · P″)) / |P′|²; ``fixed`` takes x = x_dir projected onto the normal plane. Then x turns by
    twist · s / L about T."""

    def __init__(self, req: Any):
        self.req = req
        self.pieces = [pc for c in path_curves(req.path) for pc in c.pieces]
        self.lengths = [pc.length() for pc in self.pieces]
        self.length = sum(self.lengths)
        self.x_dir = _v_unit(req.x_dir)

    @staticmethod
    def kinematics(pc: Piece, t: float) -> tuple[float, V3, V3]:
        """(speed |P′(t)|, T, dT/ds) of a piece at t."""
        d1, d2 = pc.deriv(t), pc.deriv2(t)
        v2 = dot3(d1, d1)
        T = _v_unit(d1)
        tt = dot3(T, d2)
        return math.sqrt(v2), T, tuple((d2[i] - T[i] * tt) / v2 for i in range(3))  # type: ignore[return-value]

    def frames(self, targets: Sequence[float]) -> list[Frame]:
        """The section frames at the arc lengths ``targets`` (in ascending order; origin, x = u axis with the twist,
        z = T)."""
        want = sorted(min(max(float(s), 0.0), self.length) for s in targets)
        out: list[Frame] = []
        x: V3 = self.x_dir
        base, w = 0.0, 0
        for i, (pc, plen) in enumerate(zip(self.pieces, self.lengths)):
            T = _v_unit(pc.deriv(0.0))
            x = _v_unit(tuple(x[k] - dot3(x, T) * T[k] for k in range(3)))  # type: ignore[assignment]
            mine: list[float] = []
            while w < len(want) and (want[w] <= base + plen or i == len(self.pieces) - 1):
                mine.append(want[w] - base)
                w += 1
            n = max(16, math.ceil(plen / SWEEP_STEP))
            at: dict[float, tuple[float, V3]] = {}
            t, prev = 0.0, 0.0
            for s in sorted({plen * j / n for j in range(n + 1)} | set(mine)):
                if s > prev:
                    t, x = self._rk4(pc, t, x, s - prev)
                    prev = s
                at[s] = (t, x)
            out += [self._frame(pc, min(at[s][0], 1.0), at[s][1], base + s) for s in mine]
            base += plen
        return out

    def _rk4(self, pc: Piece, t: float, x: V3, h: float) -> tuple[float, V3]:
        def f(t: float, x: V3) -> tuple[float, V3]:
            speed, T, k = self.kinematics(pc, min(max(t, 0.0), 1.0))
            xk = dot3(x, k)
            return 1.0 / speed, (-xk * T[0], -xk * T[1], -xk * T[2])

        def add(t: float, x: V3, k: tuple[float, V3], c: float) -> tuple[float, V3]:
            return t + c * k[0], tuple(x[i] + c * k[1][i] for i in range(3))  # type: ignore[return-value]

        k1 = f(t, x)
        k2 = f(*add(t, x, k1, h / 2))
        k3 = f(*add(t, x, k2, h / 2))
        k4 = f(*add(t, x, k3, h))
        t2 = t + h / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        x2 = tuple(x[i] + h / 6 * (k1[1][i] + 2 * k2[1][i] + 2 * k3[1][i] + k4[1][i]) for i in range(3))
        return t2, x2  # type: ignore[return-value]

    def _frame(self, pc: Piece, t: float, x: V3, s: float) -> Frame:
        T = _v_unit(pc.deriv(t))
        ref = self.x_dir if self.req.frame == "fixed" else x
        u = _v_unit(tuple(ref[i] - dot3(ref, T) * T[i] for i in range(3)))
        a = math.radians(float(self.req.twist)) * min(max(s, 0.0), self.length) / self.length
        v = cross3(T, u)
        xt = _v_unit(tuple(u[i] * math.cos(a) + v[i] * math.sin(a) for i in range(3)))
        return Frame(tuple(pc.point(t)), xt, cross3(T, xt), T)  # type: ignore[arg-type]


class SpaceSweepShape(ReqShape):
    """A space sweep (surface S1) placed by the checker's own frame law (:class:`SweepFrames`). Containment and boundary
    use the reference solid built here from those frames with the kernel's OCCT construction
    (:func:`app.cad.space_sweep_occ.make_pipe`, like the coil's); the independent evidence is the station check of
    :func:`app.cad.conformance._check_space_sweep`: ``SWEEP_STATIONS`` stations over the arc length, the first and last
    ``SWEEP_END`` inside the ends."""

    fuzzy = 2e-4  # two OCCT pipe approximations of one sweep (1e-4 each: MakePipeShell's default) may differ by this

    def __init__(self, req: Any):
        super().__init__(req)
        self.region = Region(req.section)
        self.law = SweepFrames(req)
        L = self.law.length
        end = min(SWEEP_END, L / 4.0)
        self.stations = [end + k * (L - 2 * end) / (SWEEP_STATIONS - 1) for k in range(SWEEP_STATIONS)]
        self.station_frames = self.law.frames(self.stations)
        self.ends = self.law.frames([0.0, L])
        self._ref: Any = None
        self._inside: Any = None
        self._skin: Any = None

    def contains(self, p: Sequence[float]) -> bool:
        if self._inside is None:  # long swept B-spline faces: the classifier alone misjudges some points
            from .coil_occ import RobustInside

            self._inside = RobustInside(self.solid(0.0))
        return bool(self._inside(p))

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        """Within ``tol`` of the reference solid's faces: the exact distance to its shell (the classifier's ON misses
        points on swept B-spline faces; to the solid itself the distance reads 0 everywhere inside)."""
        if self._skin is None:
            exp = TopExp_Explorer(self.solid(0.0), TopAbs_SHELL)
            self._skin = exp.Current()
        d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(float(p[0]), float(p[1]), float(p[2]))).Vertex(),
                                       self._skin)
        return d.IsDone() and d.Value() <= tol

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        return [(f.point(*a), f.point(*b), f"section at s {s:.4g} {w}") for s, f in zip(self.stations, self.station_frames)
                for a, b, w in self.region.edge_pairs(delta)]

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return [(f.point(u, v), f"inside the section at s {s:.4g}") for s, f in zip(self.stations, self.station_frames)
                for u, v in self.region.samples(2)]

    def solid(self, reach: float) -> Any:
        if self._ref is None:
            from .space_sweep_occ import make_pipe

            law = self.law
            n = max(64, math.ceil(law.length / SWEEP_STEP), math.ceil(abs(float(self.req.twist)) / 2.0))  # ≤ 2° of twist apart
            ss = [law.length * j / n for j in range(n + 1)]
            frames = law.frames(ss)
            kmax = max(math.sqrt(dot3(k, k)) for k in (law.kinematics(pc, j / 8)[2] for pc in law.pieces for j in range(9)))
            d = 0.5 * min(law.length, 1.0 / kmax if kmax > 1e-12 else math.inf)  # the offset curve stays regular
            f0 = frames[0]
            section = _wire(self.region.outer, lambda u, v: f0.point(u, v), f0.z, f0.x)
            pts = [tuple(f.origin[i] + d * f.x[i] for i in range(3)) for f in frames]
            self._ref = make_pipe(path_curves(self.req.path), section, ss, pts).Shape()
        return self._ref


def shapes_of(reqs: Sequence[Any]) -> list[ReqShape]:
    out: list[ReqShape] = []
    for r in reqs:
        if r.kind == "loft":
            out.append(LoftShape(r))
        elif r.kind == "space_sweep":
            out.append(SpaceSweepShape(r))
        elif r.kind == "prism":
            out.append(PrismShape(r))
        elif r.kind == "revolve":
            out.append(RevolveShape(r))
        elif r.kind == "sweep":
            out.append(SweepShape(r))
        elif r.kind == "cut":
            out.append(CutShape(r))
        elif r.kind == "coil":
            out.append(CoilShape(r))
        elif r.kind == "text":
            out.append(TextShape(r))
    walls = [r for r in reqs if r.kind == "wall"]
    if walls:  # a wall's cavity is a removal of its body (surface S1, :mod:`app.cad.wall_check`)
        from .wall_check import WallShape

        out += [WallShape(r, b) for r in walls for b in out if b.req.id == r.body]
    return out


class _ZSlab(ReqShape):
    """A pocket or band requirement as a region swept along Z, for face explanation only (:func:`boundary_shapes`; the
    occupancy and the reference solid take these kinds themselves)."""

    def __init__(self, req: Any):
        super().__init__(req)
        if req.kind == "pocket":
            self.region = Region(req.contour)
            self.lo = -math.inf if req.through or req.depth is None else float(req.entry_z - req.depth)
            self.hi = float(req.entry_z)
            self.ends = (math.isfinite(self.lo), False)  # the floor of a blind pocket; its top is the opening
        else:
            self.region = Region(req.outer, req.voids)
            self.lo, self.hi, self.ends = float(req.z0), float(req.z1), (True, True)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        return slab_boundary(self.region, p[0], p[1], p[2], self.lo, self.hi, tol, ends=self.ends)


class _HoleSurface(ReqShape):
    """A hole requirement's surfaces at every entry, for face explanation only (:func:`boundary_shapes`): the bore,
    a blind floor, a counterbore's wall and floor, a countersink's cone."""

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        h = self.req
        d = unit3(h.direction)
        r = h.diameter / 2.0
        for e in h.entries:
            w = (p[0] - e[0], p[1] - e[1], p[2] - e[2])
            t = dot3(w, d)
            rad = math.sqrt(max(0.0, dot3(w, w) - t * t))
            if t < -tol:
                continue
            if abs(rad - r) <= tol or (h.depth is not None and abs(t - h.depth) <= tol and rad <= r + tol):
                return True
            cb = h.counterbore
            if cb is not None and ((t <= cb.depth + tol and abs(rad - cb.diameter / 2.0) <= tol)
                                   or (abs(t - cb.depth) <= tol and r - tol <= rad <= cb.diameter / 2.0 + tol)):
                return True
            cs = h.countersink
            if cs is not None:
                k = math.tan(math.radians(cs.angle) / 2.0)
                if t <= (cs.diameter / 2.0 - r) / k + tol and abs(rad - (cs.diameter / 2.0 - t * k)) * math.cos(math.atan(k)) <= tol:
                    return True
        return False


def boundary_shapes(reqs: Sequence[Any]) -> list[ReqShape]:
    """Every geometric requirement's boundary for face explanation (:func:`explained`): the W3 shapes
    (:func:`shapes_of`, a wall's inner wall among them), plus the pockets, bands and holes."""
    result = shapes_of(reqs) + [_ZSlab(r) for r in reqs if r.kind in ("pocket", "band")] + [
        _HoleSurface(r) for r in reqs if r.kind == "hole"]
    finished = final_material(reqs)
    # A finish only owns its generated faces. Calling the complete boundary an
    # "other feature" would hide every original body's continuity seam.
    return result + finished.finish_boundaries if finished is not None else result


# --------------------------------------------------------------------------- #
# Composite occupancy of the whole requirement list
# --------------------------------------------------------------------------- #


def _contour_has(c: Any, x: float, y: float) -> bool:
    outer, holes = contour_loops(c)
    return point_in_region((x, y), outer, holes)


def _envelope_box(reqs: Sequence[Any], lo: V3, hi: V3) -> tuple[list[float], list[float]]:
    """The box stated envelopes bound the final material to: on each side they state (a size or a limit bounds both
    sides of its axis, a fixed position its low side), the solid's own box there, which the envelope item measures
    against the statement; unbounded on every side they leave free."""
    blo, bhi = [-math.inf] * 3, [math.inf] * 3
    for r in reqs:
        if r.kind != "envelope":
            continue
        for k in range(3):
            if r.size[k] is not None or (r.max or (None, None, None))[k] is not None:
                blo[k], bhi[k] = lo[k], hi[k]
            elif r.min is not None:
                blo[k] = lo[k]
    return blo, bhi


def occupancy(reqs: Sequence[Any], lo: V3, hi: V3, *,
              replace: Mapping[str, Callable[[Sequence[float]], bool]] | None = None) -> Callable[[Sequence[float]], bool]:
    """Material the requirement list implies at a point (see the module docstring). ``replace`` maps a requirement id
    to the containment used for it instead of its shape's (a loft taken as its section outline near that section).
    With the parent's material (:func:`prior_material_context`): the stated material ∪ (parent material − the stated
    removals), the parent's counting only where the list states nothing: outside every stated body's unrounded extent
    (:meth:`ReqShape.hull`: its wall cavity and its declared rounds are its own; its voids and the inside of its
    section are not, so a frame or collar keeps the parent's boss or shaft and a removal there is stated as one),
    outside every band's Z range, and within the sides of the box a stated envelope bounds (:func:`_envelope_box`)."""
    parent = _PRIOR_MATERIAL.get()
    finished = final_material(reqs)
    if finished is not None and parent is None:
        # A final finish follows the complete union/removal law. A component's
        # nominal section replacement must not put its removed sharp corners back.
        return finished.contains
    shapes = shapes_of(reqs)
    swap = replace or {}
    walls = {s.req.body: s for s in shapes if s.req.kind == "wall"}  # a walled body's material is its walls

    def own(s: ReqShape) -> Callable[[Sequence[float]], bool]:
        base = swap.get(s.req.id, s.contains)
        return walls[s.req.id].material(base) if s.req.id in walls else base

    bodies = [s for s in shapes if not s.removal and not s.addition]
    mats = [own(s) for s in bodies]
    hulls = [swap.get(s.req.id, s.hull) for s in bodies]
    cuts = [swap.get(s.req.id, s.contains) for s in shapes if s.removal and s.req.kind != "wall"]
    adds = [swap.get(s.req.id, s.contains) for s in shapes if s.addition]
    bands = [r for r in reqs if r.kind == "band"]
    holes = [r for r in reqs if r.kind == "hole"]
    pockets = [r for r in reqs if r.kind == "pocket"]
    blo, bhi = _envelope_box(reqs, lo, hi)

    def prior(p: Sequence[float]) -> bool:  # with a parent only
        return (all(blo[k] <= p[k] <= bhi[k] for k in range(3)) and not any(h(p) for h in hulls)
                and not any(b.z0 <= p[2] <= b.z1 for b in bands) and parent(p))

    def in_band(p: Sequence[float]) -> bool:
        return any(b.z0 <= p[2] <= b.z1 and _contour_has(b.outer, p[0], p[1]) and not any(_contour_has(v, p[0], p[1]) for v in b.voids)
                   for b in bands)

    def material(p: Sequence[float]) -> bool:
        if any(m(p) for m in mats) or in_band(p):
            return True
        if parent is not None:  # modify: the parent's material, never the bounding box
            return prior(p)
        if mats:
            return False
        if any(b.z0 <= p[2] <= b.z1 for b in bands):
            return False
        return all(lo[k] <= p[k] <= hi[k] for k in range(3))

    def in_hole(p: Sequence[float]) -> bool:
        for h in holes:
            d = unit3(h.direction)
            r = h.diameter / 2.0
            for e in h.entries:
                w = (p[0] - e[0], p[1] - e[1], p[2] - e[2])
                t = dot3(w, d)
                limit = h.extent if h.through else h.depth  # a finite tool (through: its extent) keeps what lies beyond
                if t < 0 or (limit is not None and t > limit):
                    continue
                rad = math.sqrt(max(0.0, dot3(w, w) - t * t))
                if rad <= r:
                    return True
                if h.counterbore is not None and t <= h.counterbore.depth and rad <= h.counterbore.diameter / 2.0:
                    return True
                if h.countersink is not None:
                    rs = h.countersink.diameter / 2.0
                    if rad <= rs - t * math.tan(math.radians(h.countersink.angle) / 2.0):
                        return True
        return False

    def in_pocket(p: Sequence[float]) -> bool:
        for pk in pockets:
            top = pk.entry_z
            bot = -math.inf if pk.through or pk.depth is None else pk.entry_z - pk.depth
            if bot <= p[2] <= top and _contour_has(pk.contour, p[0], p[1]):
                return True
        return False

    def removed(p: Sequence[float]) -> bool:
        return any(c(p) for c in cuts) or in_hole(p) or in_pocket(p)

    if finished is not None:  # the stated finished material ∪ (parent material − the stated removals)
        return lambda p: finished.contains(p) or (prior(p) and not removed(p))

    def occ(p: Sequence[float]) -> bool:
        if any(a(p) for a in adds):  # raised letters stand on whatever the rest leaves
            return True
        return material(p) and not removed(p)

    return occ


def certain(occ: Callable[[Sequence[float]], bool], p: Sequence[float], h: float) -> bool | None:
    """occ(p) when it does not change within ``h`` along X, Y, Z (else None: an ambiguous spot)."""
    v = occ(p)
    for k in range(3):
        for sgn in (-1.0, 1.0):
            q = list(p)
            q[k] += sgn * h
            if occ(q) != v:
                return None
    return v


def explained(points: Sequence[Sequence[float]], shapes: Sequence[ReqShape], tol: float) -> bool:
    """Every point lies on the boundary of some requirement of ``shapes`` (:func:`shapes_of` / :func:`boundary_shapes`)."""
    return bool(points) and bool(shapes) and all(any(s.on_boundary(p, tol) for s in shapes) for p in points)
