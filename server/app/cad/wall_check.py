"""Hollow bodies with wall contracts, checked on the exported STEP (surface S1, SURF-C05; design §0 / §1.4 / §4).

A ``wall`` requirement says a body requirement (loft / revolve / prism / sweep / space sweep) is hollow: its surface is
the outer skin, the wall behind each skin point is ``thickness`` thick (``faces`` override it behind flat faces), the
body's flat faces on the ``open`` planes are removed, and inside the walls lies one cavity. OCP only; the kernel and
the ops are never seen.

**Thickness** at an outer-skin point is its distance to the corresponding inner wall: the faces of the solid that lie
neither on the stated skin nor on an open plane (nor on another requirement's boundary, e.g. a hole through the wall).
Faces are classified by sample points: *open* = on an open plane, *skin* = on the body requirement's reference surface
within the linear tolerance, *other* = on another geometric requirement's boundary (a cut, a pocket, a band, a hole,
another body or its wall: :func:`app.cad.conformance_w3.boundary_shapes`), *inner* = the rest. A solid without inner
faces has no cavity (a filled body: failed). The skin is sampled ``detect / 2`` apart (a UV grid kept inside the trim
plus the face boundaries), so every thin patch at least ``detect`` wide holds a sample; each sample's distance to the
inner faces comes from a KD-tree of dense inner-face samples seeding an exact local projection (foot inside the trim,
else the nearest boundary edge), and the thinnest samples are refined by a local search on their skin face. This is a
sampled field, not a global proof: the report gives min / max / mean, the thinnest point with its inner face, the
sample count and spacing, and the skin area covered. Open-rim faces are not skin, so the zero distance across a shared
rim edge never counts as a wall.

**Cavity**: the requirement's own cavity (:class:`WallShape`, a removal region of the requirement list's occupancy) is
the set of body points farther than their face's wall from every non-open face of the body's reference surface, each
face carried on to first order past its open rims (a shell takes every wall up to the open plane, whatever its tilt
there) and past its concave joins with another skin face (the shell's intersection join runs both walls on until they
meet: the inner corner of a right angle lies t·√2 from the edge). The STEP must be empty there: every inner-face sample
(``detect / 4`` apart) lies within its wall + δ of the skin, so material standing in the cavity is found at the same
scale as a thin spot; probes ``t + δ`` behind skin samples; and points just inside each open plane more than δ beyond
the walls (a closed opening fails). One shell is expected (two when nothing is open: the sealed cavity); any further
shell is a sealed void.

Budget: more than ``CHECK_MAX_SAMPLES`` skin samples or ``CHECK_BUDGET_S`` seconds report ``not_evaluated``, never a
pass. Units mm, world frame of the STEP file.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepClass3d import BRepClass3d
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
from OCP.BRepTools import BRepTools
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape as _EdgeFaces
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Intersection, GeomAbs_Plane
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec, gp_Vec2d
from OCP.GProp import GProp_GProps
from OCP.IntTools import IntTools_FClass2d
from OCP.Extrema import Extrema_ExtPC
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_OUT, TopAbs_SHELL
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from scipy.spatial import cKDTree

from . import conformance_w3 as w3
from .section_check import section_loops
from .sketch import Frame, cross3, dot3
from .surface_profile import CHECK_BUDGET_S, CHECK_MAX_SAMPLES

V3 = tuple[float, float, float]

#: Inner faces are sampled this much finer than the skin (KD seeds of the exact projection).
SEED_RATIO = 2.0
#: The thinnest samples refined by a local search on their skin face.
REFINE_SAMPLES = 8
#: Probe counts: cavity probes behind skin samples, points just inside each open plane.
CAVITY_PROBES = 400
OPEN_PROBES = 300


def _faces(shape: Any) -> list[Any]:
    """The faces of a shape in explorer order (the face numbering of every finding)."""
    out = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        out.append(TopoDS.Face(exp.Current()))
        exp.Next()
    return out


def interior_uvs(face: Any, k: int = 3) -> list[tuple[float, float]]:
    """Up to ``k`` (u, v) inside the face's trim, nearest the middle of its UV box first: cell centres of the first UV
    grid (3, 7, 25 a side) that has any inside, else (a sliver) points stepped from the middle of each boundary edge's
    pcurve into the face, ever closer. Empty only when the trim classifies no point inside (an invalid trim)."""
    cls = IntTools_FClass2d(face, 1e-7)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    for n in (3, 7, 25):
        cells = sorted((((i + 0.5) / n, (j + 0.5) / n) for i in range(n) for j in range(n)),
                       key=lambda c: (c[0] - 0.5) ** 2 + (c[1] - 0.5) ** 2)
        out: list[tuple[float, float]] = []
        for a, b in cells:
            uv = (u0 + (u1 - u0) * a, v0 + (v1 - v0) * b)
            if cls.Perform(gp_Pnt2d(*uv)) == TopAbs_IN:
                out.append(uv)
                if len(out) == k:
                    break
        if out:
            return out
    span = max(u1 - u0, v1 - v0)
    out = []
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More() and len(out) < k:
        c2 = BRepAdaptor_Curve2d(TopoDS.Edge(exp.Current()), face)
        exp.Next()
        p, d = gp_Pnt2d(), gp_Vec2d()
        c2.D1(0.5 * (c2.FirstParameter() + c2.LastParameter()), p, d)
        m = d.Magnitude()
        if m < 1e-12:
            continue
        steps = ((p.X() - s * h * span * d.Y() / m, p.Y() + s * h * span * d.X() / m)
                 for h in (1e-2, 1e-3, 1e-4, 1e-5) for s in (1.0, -1.0))
        hit = next((uv for uv in steps if cls.Perform(gp_Pnt2d(*uv)) == TopAbs_IN), None)
        if hit is not None:
            out.append(hit)
    return out


def _area(shape: Any) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass())


def _f(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") or "0"


def _pt(p: Sequence[float]) -> str:
    return "(" + ", ".join(f"{round(float(c), 3) + 0.0:g}" for c in p) + ")"


def _rv(p: Sequence[float], n: int = 4) -> list[float]:
    return [round(float(c), n) + 0.0 for c in p]


# --------------------------------------------------------------------------- #
# Face sampling and exact nearest points
# --------------------------------------------------------------------------- #


def _across(n: V3, edge: Any, t: float) -> V3:
    """Unit normal × edge tangent at the edge's parameter ``t``: perpendicular to the edge in the tangent plane of a
    face whose unit normal there is ``n``."""
    P, T = gp_Pnt(), gp_Vec()
    edge.D1(t, P, T)
    x = cross3(n, (T.X(), T.Y(), T.Z()))
    m = math.sqrt(dot3(x, x))
    return (x[0] / m, x[1] / m, x[2] / m) if m > 1e-300 else (0.0, 0.0, 0.0)


class _Join:
    """Edge ``k`` of a skin face shared with another skin face ``other``: ``shift`` = this face's wall − the other's;
    ``inward`` (±1, 0 when the trim decides neither side): the sign that turns :func:`_across` into the direction from
    the edge into this face, found once by stepping that way from the edge's middle and classifying against the trim;
    ``spread``: 1 / cos(φ / 2) of the angle φ between the two faces' normals at the middle of a concave join (the inner
    corner of walls t lies t · spread from the edge), 0 for a convex one."""

    def __init__(self, face: _Face, k: int, other: _Face, shift: float):
        self.other, self.shift = other, shift
        e = face.edges[k]
        self.curve = BRepAdaptor_Curve(e)
        self.c2, self.c2_other = BRepAdaptor_Curve2d(e, face.face), BRepAdaptor_Curve2d(e, other.face)
        t = 0.5 * (self.c2.FirstParameter() + self.c2.LastParameter())
        uv, uv_o = self.c2.Value(t), self.c2_other.Value(t)
        n, m = face.point_normal(uv.X(), uv.Y())[1], other.point_normal(uv_o.X(), uv_o.Y())[1]
        x = _across(n, self.curve, t)
        P, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        face.surf.D1(uv.X(), uv.Y(), P, du, dv)
        a, b, c = du.Dot(du), du.Dot(dv), dv.Dot(dv)
        g = (du.X() * x[0] + du.Y() * x[1] + du.Z() * x[2], dv.X() * x[0] + dv.Y() * x[1] + dv.Z() * x[2])
        det = a * c - b * b
        step = ((c * g[0] - b * g[1]) / det, (a * g[1] - b * g[0]) / det) if abs(det) > 1e-300 else (0.0, 0.0)  # x in (u, v)
        h = float(GCPnts_AbscissaPoint.Length_s(self.curve))
        self.inward = next((s for f in (1e-2, 1e-3, 1e-4) for s in (1.0, -1.0)
                            if face.cls.Perform(gp_Pnt2d(uv.X() + s * f * h * step[0], uv.Y() + s * f * h * step[1])) == TopAbs_IN), 0.0)
        concave = self.inward * dot3(m, x) > 1e-9
        self.spread = 1.0 / math.sqrt(max(1e-4, 0.5 * (1.0 + dot3(n, m)))) if concave else 0.0


class _Face:
    """One face prepared for sampling and projection. ``rims``: (edge, outward normal of its open plane) for the edges
    the face shares with an opened face of the reference body; ``joins`` (set by :class:`_Skin`): edge index →
    :class:`_Join` for the edges it shares with another skin face (see :meth:`boundary`)."""

    def __init__(self, face: Any, rims: Sequence[tuple[Any, V3]] = ()):
        self.face = face
        self.surf = BRepAdaptor_Surface(face)
        self.cls = IntTools_FClass2d(face, 1e-7)
        self.normal_at = BRepGProp_Face(face)
        self.sas: ShapeAnalysis_Surface | None = None
        self.edges: list[Any] = []
        exp = TopExp_Explorer(face, TopAbs_EDGE)
        while exp.More():
            e = TopoDS.Edge(exp.Current())
            if not BRep_Tool.Degenerated_s(e):
                self.edges.append(e)
            exp.Next()
        self.rims = {k: n for k, e in enumerate(self.edges) for o, n in rims if e.IsSame(o)}
        self.joins: dict[int, _Join] = {}
        self._curves: list[Any] | None = None

    def inside(self, u: float, v: float) -> bool:
        return self.cls.Perform(gp_Pnt2d(u, v)) != TopAbs_OUT

    def point_normal(self, u: float, v: float) -> tuple[V3, V3]:
        """Point and unit outward normal (the face's orientation) at (u, v)."""
        p, n = gp_Pnt(), gp_Vec()
        self.normal_at.Normal(u, v, p, n)
        m = n.Magnitude()
        nv = (n.X() / m, n.Y() / m, n.Z() / m) if m > 1e-300 else (0.0, 0.0, 0.0)
        return (p.X(), p.Y(), p.Z()), nv

    def samples(self, spacing: float) -> tuple[list[V3], list[V3], list[tuple[float, float]], int]:
        """Points about ``spacing`` apart in 3D: a UV grid (steps from the largest |∂S/∂u|, |∂S/∂v| on a 9 × 9 grid,
        25 % margin) kept inside the trim, plus every boundary edge sampled through its pcurve. Also returns how many
        are grid points."""
        u0, u1, v0, v1 = BRepTools.UVBounds_s(self.face)
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        mu = mv = 0.0
        for i in range(9):
            for j in range(9):
                self.surf.D1(u0 + (u1 - u0) * i / 8, v0 + (v1 - v0) * j / 8, p, du, dv)
                mu, mv = max(mu, du.Magnitude()), max(mv, dv.Magnitude())
        nu = max(1, math.ceil(1.25 * (u1 - u0) * mu / spacing))
        nv = max(1, math.ceil(1.25 * (v1 - v0) * mv / spacing))
        pts: list[V3] = []
        nrm: list[V3] = []
        uvs: list[tuple[float, float]] = []
        for i in range(nu + 1):
            u = u0 + (u1 - u0) * i / nu
            for j in range(nv + 1):
                v = v0 + (v1 - v0) * j / nv
                if self.inside(u, v):
                    q, n = self.point_normal(u, v)
                    pts.append(q)
                    nrm.append(n)
                    uvs.append((u, v))
        grid = len(pts)
        for e in self.edges:
            c2 = BRepAdaptor_Curve2d(e, self.face)
            a, b = c2.FirstParameter(), c2.LastParameter()
            k = max(1, math.ceil(float(GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(e))) / spacing))
            for i in range(k + 1):
                uv = c2.Value(a + (b - a) * i / k)
                q, n = self.point_normal(uv.X(), uv.Y())
                pts.append(q)
                nrm.append(n)
                uvs.append((uv.X(), uv.Y()))
        return pts, nrm, uvs, grid

    def project(self, p: V3, seed: tuple[float, float]) -> tuple[float, V3]:
        """(distance, foot) of the nearest point of the face to ``p``: a local projection from the seed (u, v); a foot
        outside the trim means the nearest point is on the boundary, found on the edges (also a foot on the trim of a
        face continued past its rims or joins: a surface ending there clamps the projection)."""
        if self.sas is None:
            self.sas = ShapeAnalysis_Surface(BRep_Tool.Surface_s(self.face))
        P = gp_Pnt(*p)
        uv = self.sas.NextValueOfUV(gp_Pnt2d(*seed), P, 1e-7, -1.0)
        state = self.cls.Perform(uv)
        if state == TopAbs_IN or (state != TopAbs_OUT and not self.rims and not self.joins):
            q = self.sas.Value(uv)
            return P.Distance(q), (q.X(), q.Y(), q.Z())
        return self.boundary(p)

    def boundary(self, p: V3) -> tuple[float, V3]:
        """Nearest point on the face's boundary edges (extrema inside each edge's range, and its ends). Past some edges
        the face goes on to first order, as the shell (OCCT thick solid, intersection join) builds its walls:

        - an open rim: a shell carries each wall up to the open plane whatever its tilt there, so a point past a rim
          edge is measured to the face's tangent plane at its nearest rim point, not to the rim edge;
        - a concave join with another skin face: the two walls run on until they meet (the inner corner of a right
          angle lies t·√2 from the edge, not t), so a point past the edge is as deep as the deeper of its depths below
          the two faces' tangent planes there, each taken against its own face's wall (read in this face's wall)."""
        if self._curves is None:
            self._curves = [BRepAdaptor_Curve(e) for e in self.edges]
        P, best, at = gp_Pnt(*p), (math.inf, p), (-1, 0.0)
        for k, c in enumerate(self._curves):
            cands = [(c.FirstParameter(), c.Value(c.FirstParameter())), (c.LastParameter(), c.Value(c.LastParameter()))]
            ext = Extrema_ExtPC(P, c)
            if ext.IsDone():
                cands += [(ext.Point(i).Parameter(), ext.Point(i).Value()) for i in range(1, ext.NbExt() + 1)]
            for t, q in cands:
                d = P.Distance(q)
                # A periodic seam and an open rim share their endpoint. Prefer the rim over
                # that seam, while preserving the existing treatment of real face joins.
                tied = abs(d - best[0]) <= 1e-9
                prefer_rim = (tied and k in self.rims and at[0] >= 0
                              and BRep_Tool.IsClosed_s(self.edges[at[0]], self.face))
                keep_rim = tied and at[0] in self.rims and BRep_Tool.IsClosed_s(self.edges[k], self.face)
                if prefer_rim or (d < best[0] and not keep_rim):
                    best, at = (d, (q.X(), q.Y(), q.Z())), (k, t)
        if at[0] in self.joins:
            return self._past_join(p, best, *at)
        if at[0] not in self.rims:
            return best
        uv = BRepAdaptor_Curve2d(self.edges[at[0]], self.face).Value(at[1])
        r, n = self.point_normal(uv.X(), uv.Y())
        out = self.rims[at[0]]  # across the rim: the open plane's normal within the tangent plane
        c = dot3(out, n)
        w = (p[0] - r[0], p[1] - r[1], p[2] - r[2])
        if dot3(w, (out[0] - c * n[0], out[1] - c * n[1], out[2] - c * n[2])) <= 1e-12:
            return best  # beside the rim, not past it
        h = dot3(w, n)
        return abs(h), (p[0] - h * n[0], p[1] - h * n[1], p[2] - h * n[2])

    def _past_join(self, p: V3, best: tuple[float, V3], k: int, t: float) -> tuple[float, V3]:
        """:meth:`boundary` at a join: ``best`` (the edge point) unless ``p`` lies past a concave join."""
        j = self.joins[k]
        uv, uv_o = j.c2.Value(t), j.c2_other.Value(t)
        r, n = self.point_normal(uv.X(), uv.Y())
        m = j.other.point_normal(uv_o.X(), uv_o.Y())[1]
        into = tuple(j.inward * c for c in _across(n, j.curve, t))
        w = (p[0] - r[0], p[1] - r[1], p[2] - r[2])
        if dot3(m, into) <= 1e-9 or dot3(w, into) >= -1e-12:
            return best  # a convex or smooth join, or beside the edge rather than past it
        return max(abs(dot3(w, n)), abs(dot3(w, m)) + j.shift), best[1]


class FaceField:
    """Nearest points on a set of faces: every face sampled ``spacing`` apart (:meth:`_Face.samples`) in a KD-tree whose
    nearest samples seed exact projections onto their faces (``rims`` as for :class:`_Face`)."""

    def __init__(self, faces: Sequence[Any], spacing: float, rims: Sequence[tuple[Any, V3]] = ()):
        self.faces = [_Face(f, rims) for f in faces]
        pts: list[V3] = []
        uvs: list[tuple[float, float]] = []
        idx: list[int] = []
        for i, fc in enumerate(self.faces):
            p, _, uv, _ = fc.samples(spacing)
            pts += p
            uvs += uv
            idx += [i] * len(p)
        self.points = np.array(pts, dtype=float).reshape(-1, 3)
        self.uv = np.array(uvs, dtype=float).reshape(-1, 2)
        self.face = np.array(idx, dtype=int)
        self.tree = cKDTree(self.points)
        self.spacing = spacing
        self._own: list[tuple[np.ndarray, Any]] | None = None  # per face: (sample indices, KD-tree)

    def nearest(self, p: V3, seeds: Sequence[int] | None = None, k: int = 8) -> tuple[float, int, V3]:
        """(distance, face index, foot) of the nearest face point; ``seeds``: sample indices to start from (default the
        ``k`` nearest samples), one projection per face among them."""
        if seeds is None:
            _, got = self.tree.query(p, k=min(k, len(self.points)))
            seeds = np.atleast_1d(got)
        best: tuple[float, int, V3] = (math.inf, -1, p)
        done: set[int] = set()
        for s in seeds:
            f = int(self.face[s])
            if f in done:
                continue
            done.add(f)
            d, q = self.faces[f].project(p, (float(self.uv[s][0]), float(self.uv[s][1])))
            if d < best[0]:
                best = (d, f, q)
        return best

    def near_faces(self, p: V3, radius: float) -> dict[int, float]:
        """Exact distance from ``p`` to every face with a sample within ``radius`` (seeded by its nearest sample)."""
        if self._own is None:
            self._own = []
            for f in range(len(self.faces)):
                ids = np.flatnonzero(self.face == f)
                self._own.append((ids, cKDTree(self.points[ids])))
        out: dict[int, float] = {}
        for f, (ids, tree) in enumerate(self._own):
            d, j = tree.query(p, distance_upper_bound=radius)
            if math.isfinite(d):
                s = ids[j]
                out[f] = self.faces[f].project(p, (float(self.uv[s][0]), float(self.uv[s][1])))[0]
        return out


# --------------------------------------------------------------------------- #
# The requirement's own cavity (a removal region of the occupancy)
# --------------------------------------------------------------------------- #


def _plane_of(face: Any) -> tuple[V3, V3] | None:
    """(point, unit normal along the face's orientation) of a planar face, else None."""
    if BRepAdaptor_Surface(face).GetType() != GeomAbs_Plane:
        return None
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(0.5 * (u0 + u1), 0.5 * (v0 + v1), p, n)
    m = n.Magnitude()
    return (p.X(), p.Y(), p.Z()), (n.X() / m, n.Y() / m, n.Z() / m)


def on_plane(face: Any, plane: Any, lin: float, cos_tol: float = math.cos(math.radians(0.5))) -> bool:
    """A planar face lying on the workplane ``plane`` with the same outward normal."""
    pl = _plane_of(face)
    if pl is None:
        return False
    f = plane.frame()
    p, n = pl
    return dot3(n, f.z) >= cos_tol and abs(dot3((p[0] - f.origin[0], p[1] - f.origin[1], p[2] - f.origin[2]), f.z)) <= lin


def face_wall(face: Any, req: Any, tol: float) -> tuple[float, float]:
    """(wall, least acceptable wall) behind a face of the walled body: the ``faces`` entry whose plane the face lies on
    within ``tol`` (least: its thickness − ``tol``), else the nominal wall (least: ``min_thickness``, default thickness −
    ``tol``). Requirement validation keeps ``faces`` planes distinct, so at most one entry matches."""
    for w in req.faces:
        if on_plane(face, w.plane, tol):
            return float(w.thickness), float(w.thickness) - tol
    t = float(req.thickness)
    return t, float(req.min_thickness) if req.min_thickness is not None else t - tol


class _Skin:
    """The body requirement's reference surface without its open faces, each face with its wall; a face's open rims
    (edges shared with an opened face) carry it on past the open plane, and its concave joins with another skin face
    past that edge (:meth:`_Face.boundary`). ``least``: per face, the least wall of it and the faces it joins (a
    margin is never above the distance to the face minus that); ``reach``: how far from the skin a wall reaches (the
    thickest wall, or a concave join's inner corner)."""

    def __init__(self, req: Any, solid: Any):
        self.solid = solid
        faces, opened = [], []
        for fc in _faces(solid):
            (opened if any(on_plane(fc, o, 1e-6) for o in req.open) else faces).append(fc)
        self.opened = opened
        self.faces = faces
        self.walls = np.array([face_wall(fc, req, 1e-6)[0] for fc in faces])
        self.reach = max([float(req.thickness), *(float(w.thickness) for w in req.faces)])
        rims = []
        for fc in opened:
            pl = _plane_of(fc)
            assert pl is not None  # on an open plane
            exp = TopExp_Explorer(fc, TopAbs_EDGE)
            while exp.More():
                rims.append((exp.Current(), pl[1]))
                exp.Next()
        self.field = FaceField(faces, max(0.5, min(float(req.detect) / 2.0, float(req.thickness))), rims)
        emap = _EdgeFaces()
        TopExp.MapShapesAndAncestors_s(solid, TopAbs_EDGE, TopAbs_FACE, emap)
        self.least = self.walls.copy()
        for i, fc in enumerate(self.field.faces):
            for k, e in enumerate(fc.edges):
                across = [] if k in fc.rims else [f for f in emap.FindFromKey(e) if not f.IsSame(fc.face)]
                j = next((j for j, g in enumerate(faces) if g.IsSame(across[0])), None) if len(across) == 1 else None
                if j is None:
                    continue  # an open rim, a periodic face's own seam
                join = _Join(fc, k, self.field.faces[j], float(self.walls[i] - self.walls[j]))
                if join.inward:
                    fc.joins[k] = join
                    self.least[i] = min(self.least[i], self.walls[j])
                    self.reach = max(self.reach, max(self.walls[i], self.walls[j]) * join.spread)

    def margin(self, p: Sequence[float]) -> float:
        """min over the skin faces of (distance − wall): > 0 in the cavity, ≤ 0 in the walls (∞: nothing near)."""
        q = (float(p[0]), float(p[1]), float(p[2]))
        near = self.field.near_faces(q, self.reach + 2.0 * self.field.spacing)
        return min((d - self.walls[f] for f, d in near.items()), default=math.inf)


_CACHE = threading.local()


def _skin_of(req: Any, body: Any) -> _Skin:
    """The prepared reference skin, kept per thread for the last few (wall, body) pairs (one check builds many occupancy
    functions; OCCT classifiers are not shared between threads)."""
    key = (req.model_dump_json(), body.req.model_dump_json())
    cache: dict[Any, _Skin] = getattr(_CACHE, "skins", None) or {}
    if key not in cache:
        if len(cache) >= 4:
            cache.pop(next(iter(cache)))
        cache[key] = _Skin(req, body.solid(0.0))
    _CACHE.skins = cache
    return cache[key]


class WallShape(w3.ReqShape):
    """A wall requirement's cavity as a removal region (:mod:`app.cad.conformance_w3`): body points farther than their
    face's wall from every non-open face of the body's reference surface. In the requirement list's occupancy the walled
    body's interior is thus empty; :meth:`on_boundary` (the inner wall) explains the inner faces to the coverage checks;
    :meth:`solid` is the cavity as an OCCT thick solid of the reference body (offset flags of the kernel's shell)
    subtracted from it: the list's reference material takes it out of its own body only, and a loft / space-sweep
    plane of the walled body expects its outline minus it (:func:`app.cad.conformance._expected_region`)."""

    removal = True

    def __init__(self, req: Any, body: w3.ReqShape):
        super().__init__(req)
        self.body = body
        self._cavity: Any = None
        self._skin: _Skin | None = None

    @property
    def skin(self) -> _Skin:
        if self._skin is None:
            self._skin = _skin_of(self.req, self.body)
        return self._skin

    def contains(self, p: Sequence[float]) -> bool:
        return self.skin.margin(p) > 0.0 and self.body.contains(p)

    def material(self, base: Callable[[Sequence[float]], bool]) -> Callable[[Sequence[float]], bool]:
        """The walled body's material given its containment ``base``: body points within their face's wall of the
        skin (body ∧ ¬cavity; a point with a positive margin is never material, inside or out)."""
        return lambda p: self.skin.margin(p) <= 0.0 and base(p)

    def on_boundary(self, p: Sequence[float], tol: float) -> bool:
        return abs(self.skin.margin(p)) <= tol and self.body.contains(p)

    def probe_pairs(self, delta: float, reach: float) -> list[tuple[V3, V3, str]]:
        return []  # the wall check probes its cavity itself (check_wall)

    def samples(self, reach: float) -> list[tuple[V3, str]]:
        return []

    def solid(self, reach: float) -> Any:
        if self._cavity is None:
            skin = self.skin
            mk = BRepOffset_MakeOffset()
            mk.Initialize(skin.solid, -float(self.req.thickness), 1e-4, BRepOffset_Skin, True, False, GeomAbs_Intersection, False, True)
            for fc in skin.opened:
                mk.AddFace(fc)
            for fc, t in zip(skin.faces, skin.walls):
                if t != float(self.req.thickness):
                    mk.SetOffsetOnFace(fc, -float(t))
            mk.MakeThickSolid()
            if not mk.IsDone():
                raise RuntimeError(f"{self.req.id}: the reference wall could not be built")
            if not skin.opened:  # nothing removed: OCCT's thick solid is the inner offset solid, i.e. the sealed cavity
                cavity = mk.Shape()
            else:
                cut = BRepAlgoAPI_Cut(skin.solid, mk.Shape())
                cut.SetFuzzyValue(1e-6)
                cut.Build()
                if not cut.IsDone():
                    raise RuntimeError(f"{self.req.id}: the reference cavity could not be built")
                cavity = cut.Shape()
            # OCCT may report success with an empty or whole-body result: never judge a plane against that
            props, whole = GProp_GProps(), GProp_GProps()
            BRepGProp.VolumeProperties_s(cavity, props)
            BRepGProp.VolumeProperties_s(skin.solid, whole)
            if not 0.0 < props.Mass() < whole.Mass():
                raise RuntimeError(f"{self.req.id}: the reference cavity is degenerate ({props.Mass():.4g} of the body's "
                                   f"{whole.Mass():.4g} mm³)")
            self._cavity = cavity
        return self._cavity


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def _probe_points(face: _Face) -> list[V3]:
    """A few points inside a face (:func:`interior_uvs`; the middle of its UV box only when its trim classifies no
    point inside)."""
    uvs = interior_uvs(face.face, 9)
    if not uvs:
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face.face)
        uvs = [(0.5 * (u0 + u1), 0.5 * (v0 + v1))]
    return [face.point_normal(u, v)[0] for u, v in uvs]


class _Budget(Exception):
    pass


def check_wall(P: Any, req: Any, reqs: Sequence[Any], tol: Any) -> dict[str, Any]:
    """The wall item (a :class:`app.cad.conformance.CheckItem` as a dict) of ``req`` (see the module doc). ``P``: the
    checker's probe of the STEP solid (``solid``, ``inside``, ``lo`` / ``hi``); ``reqs``: the list's geometric
    requirements; ``tol``: its tolerances."""
    started = time.monotonic()
    lin = tol.linear
    delta = max(tol.probe_min, 2 * lin)
    t_nom = float(req.thickness)
    t_min = float(req.min_thickness) if req.min_thickness is not None else t_nom - lin
    head = f"{req.id} wall {_f(t_nom)} mm of {req.body}"
    spacing = float(req.detect) / 2.0
    expected: dict[str, Any] = {
        "thickness": t_nom, "min_thickness": round(t_min, 6), "detect_mm": float(req.detect), "open_planes": len(req.open),
        "faces": [{"origin": _rv(w.plane.origin), "normal": _rv(w.plane.normal), "thickness": float(w.thickness),
                   "min_thickness": round(float(w.thickness) - lin, 6)} for w in req.faces],
        "shells": 1 if req.open else 2,
    }
    tolerance = {"linear_mm": lin, "probe_mm": delta, "spacing_mm": spacing}
    measured: dict[str, Any] = {}

    def item(status: str, failures: list[str], text: str) -> dict[str, Any]:
        measured["seconds"] = round(time.monotonic() - started, 2)
        msg = f"{head}: " + ("; ".join(failures[:4]) + (f" (+{len(failures) - 4} more)" if len(failures) > 4 else "")
                             if failures else text)
        return {"requirement_id": req.id, "kind": "wall", "status": status, "expected": expected, "measured": measured,
                "tolerance": tolerance, "message": msg, "failures": failures[:12]}

    phases: dict[str, float] = {}
    measured["phase_s"] = phases
    mark = [started]

    def tick(phase: str | None = None) -> None:
        """Budget check; ``phase`` books the time since the last booked phase."""
        now = time.monotonic()
        if phase:
            phases[phase] = round(now - mark[0], 3)
            mark[0] = now
        if now - started > CHECK_BUDGET_S:
            raise _Budget(f"check budget {CHECK_BUDGET_S:g} s exceeded")

    shapes = w3.shapes_of(reqs)
    body = next((s for s in shapes if s.req.id == req.body), None)
    wall = next((s for s in shapes if s.req.id == req.id), None)
    if body is None or not isinstance(wall, WallShape):
        return item("not_evaluated", [], f"not evaluated: the body {req.body} has no reference surface in this checker")
    failures: list[str] = []

    # -- shells: one (two with a sealed cavity when nothing is open) ------------------------------------------- #
    shells = []
    exp = TopExp_Explorer(P.solid, TopAbs_SHELL)
    while exp.More():
        shells.append(exp.Current())
        exp.Next()
    measured["shells"] = len(shells)
    if len(shells) != expected["shells"]:
        outer = BRepClass3d.OuterShell_s(TopoDS.Solid(P.solid))
        where = []
        for s in shells:
            if s.IsSame(outer):
                continue
            box = Bnd_Box()
            BRepBndLib.Add_s(s, box)
            lo, hi = box.CornerMin(), box.CornerMax()
            where.append(_pt(((lo.X() + hi.X()) / 2, (lo.Y() + hi.Y()) / 2, (lo.Z() + hi.Z()) / 2)))
        if len(shells) > expected["shells"]:
            failures.append(f"sealed void: the solid has {len(shells)} shells, {expected['shells']} expected "
                            f"({'the cavity is closed off' if req.open else 'more than one cavity'}; inner shells at {', '.join(where)})")
        else:
            failures.append(f"the solid has {len(shells)} shell(s), {expected['shells']} expected (a closed wall has a sealed cavity)")

    # -- face classes ----------------------------------------------------------------------------------------- #
    others = [s for s in w3.boundary_shapes(reqs) if s.req.id not in (req.id, req.body)]
    classes: dict[str, list[int]] = {"skin": [], "inner": [], "open": [], "other": []}
    faces = [_Face(f) for f in _faces(P.solid)]
    for i, fc in enumerate(faces):
        pts = _probe_points(fc)
        if any(on_plane(fc.face, o, lin) for o in req.open):
            classes["open"].append(i)
        elif all(body.on_boundary(p, lin) for p in pts):
            classes["skin"].append(i)
        elif w3.explained(pts, others, lin):
            classes["other"].append(i)
        else:
            classes["inner"].append(i)
    measured["faces"] = {k: len(v) for k, v in classes.items()}
    tick("classes")
    if not classes["inner"]:
        failures.insert(0, f"no cavity: every face lies on the outer skin of {req.body}, an open plane or another requirement "
                           "(a filled, solid body)")
        return item("failed", failures, "")
    if not classes["skin"]:
        failures.insert(0, f"no face of the solid lies on the surface of {req.body}: no outer skin to measure from")
        return item("failed", failures, "")

    try:
        # -- thickness field ----------------------------------------------------------------------------------- #
        areas = {i: _area(faces[i].face) for i in classes["skin"]}
        skin_area = sum(areas.values())
        estimate = 1.6 * skin_area / spacing**2
        if estimate > CHECK_MAX_SAMPLES:
            raise _Budget(f"about {estimate:.0f} skin samples at {_f(spacing)} mm exceed the budget of {CHECK_MAX_SAMPLES}")
        inner = FaceField([faces[i].face for i in classes["inner"]], spacing / SEED_RATIO)
        tick()
        S_pts: list[V3] = []
        S_nrm: list[V3] = []
        S_uv: list[tuple[float, float]] = []
        S_face: list[int] = []
        S_req: list[float] = []
        S_nom: list[float] = []
        grid_count: dict[int, int] = {}
        for i in classes["skin"]:
            t_face, least = face_wall(faces[i].face, req, lin)
            p, n, uv, grid_count[i] = faces[i].samples(spacing)
            S_pts += p
            S_nrm += n
            S_uv += uv
            S_face += [i] * len(p)
            S_req += [least] * len(p)
            S_nom += [t_face] * len(p)
            if len(S_pts) > CHECK_MAX_SAMPLES:
                raise _Budget(f"more than {CHECK_MAX_SAMPLES} skin samples at {_f(spacing)} mm")
            tick()
        n_s = len(S_pts)
        pts = np.array(S_pts)
        _, seeds = inner.tree.query(pts, k=min(8, len(inner.points)))
        seeds = seeds.reshape(n_s, -1)
        thick = np.empty(n_s)
        to_face = np.empty(n_s, dtype=int)
        for k in range(n_s):
            d, f, _ = inner.nearest(S_pts[k], seeds[k])
            thick[k], to_face[k] = d, f
            if k % 2000 == 1999:
                tick()
        margin = thick - np.array(S_req)
        tick("thickness")

        # local refinement of the thinnest samples on their skin face
        thin_pt, thin_n, thin_d, thin_inner, thin_face, thin_req = None, None, math.inf, -1, -1, 0.0
        for k in np.argsort(margin)[:REFINE_SAMPLES]:
            fc = faces[S_face[k]]
            u, v = S_uv[k]
            u0, u1, v0, v1 = BRepTools.UVBounds_s(fc.face)
            best = (float(thick[k]), int(to_face[k]), S_pts[k], S_nrm[k], (u, v))
            step = [spacing / max(1e-9, _metric(fc, u, v, 0)), spacing / max(1e-9, _metric(fc, u, v, 1))]  # one spacing in 3D
            for _ in range(40):
                moved = False
                for du, dv in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                    uu, vv = best[4][0] + du * step[0] / 2, best[4][1] + dv * step[1] / 2
                    if not (u0 <= uu <= u1 and v0 <= vv <= v1) or not fc.inside(uu, vv):
                        continue
                    q, nq = fc.point_normal(uu, vv)
                    d, f, _ = inner.nearest(q)
                    if d < best[0] - 1e-9:
                        best, moved = (d, f, q, nq, (uu, vv)), True
                if not moved:
                    step = [s / 2 for s in step]
                    if step[0] * _metric(fc, *best[4], 0) < 1e-4 * spacing:
                        break
            if best[0] - S_req[k] < thin_d - thin_req or thin_pt is None:
                thin_d, thin_inner, thin_pt, thin_n, thin_face, thin_req = best[0], best[1], best[2], best[3], S_face[k], S_req[k]
        tick("refine")
        # a skin face is covered when its in-trim grid holds samples (a sliver narrower than the spacing has only its
        # boundary samples: its area is reported as unsampled)
        unsampled = sum(a for i, a in areas.items() if grid_count[i] == 0)
        measured.update({
            "thickness_min": round(min(float(thick.min()), thin_d), 4), "thickness_max": round(float(thick.max()), 4),
            "thickness_mean": round(float(thick.mean()), 4), "samples": n_s, "spacing_mm": round(spacing, 4),
            "thinnest": {"point": _rv(thin_pt), "normal": _rv(thin_n), "thickness": round(thin_d, 4),
                         "required": round(thin_req, 4), "skin_face": thin_face, "inner_face": classes["inner"][thin_inner]},
            "contracts": _contracts(thick, np.array(S_nom), np.array(S_req)),
            "skin_area_mm2": round(skin_area, 2), "unsampled_area_mm2": round(unsampled, 3),
            "coverage": round(1.0 - unsampled / skin_area, 6) if skin_area > 0 else 0.0,
        })
        bad = margin < 0
        if bad.any() or thin_d < thin_req:
            n_bad = int(bad.sum())
            failures.append(f"wall {_f(thin_d)} mm at {_pt(thin_pt)} (skin face #{thin_face}, inner face "
                            f"#{classes['inner'][thin_inner]}, normal {_pt(thin_n)}), required ≥ {_f(thin_req)} mm"
                            + (f"; {n_bad} of {n_s} samples ({spacing:g} mm apart) are thinner than required" if n_bad > 1 else ""))

        # -- excess material: every inner-face sample within its wall + δ of the skin -------------------------- #
        # the reverse of the thickness field, on the inner faces' samples (spacing / SEED_RATIO): material standing
        # more than δ into the cavity over a patch at least ``detect`` wide holds a sample. The nearest skin sample
        # bounds a point's margin from above (its distance minus the least wall of its face and the faces that face
        # joins); only points that bound leaves open are measured exactly.
        skin = wall.skin
        near_d, near_s = skin.field.tree.query(inner.points)
        bound = near_d - skin.least[skin.field.face[near_s]]
        excess: list[int] = []
        for i, k in enumerate(np.flatnonzero(bound > delta)):
            if skin.margin(inner.points[k]) > delta:
                excess.append(int(k))
            if i % 500 == 499:
                tick()
        measured["inner_samples"] = len(inner.points)
        tick("excess")
        if excess:
            k = max(excess, key=lambda j: bound[j])
            d, f, _ = skin.field.nearest(tuple(inner.points[k]))
            failures.append(f"material in the cavity: inner face #{classes['inner'][inner.face[k]]} reaches {_pt(inner.points[k])}, "
                            f"{_f(d)} mm from the skin where the wall is {_f(skin.walls[f])} mm ({len(excess)} of {len(inner.points)} "
                            f"inner-face samples, {_f(inner.spacing)} mm apart, lie more than {_f(delta)} mm beyond their wall)")

        # -- cavity probes t + δ behind the skin ----------------------------------------------------------------- #
        geom = list(reqs)
        occ = w3.occupancy(geom, P.lo, P.hi)
        stride = max(1, n_s // CAVITY_PROBES)
        probes = filled = 0
        for k in range(0, n_s, stride):
            p, n = S_pts[k], S_nrm[k]
            q = tuple(p[j] - (S_nom[k] + delta) * n[j] for j in range(3))
            if w3.certain(occ, q, 0.75 * delta) is not False:
                continue
            probes += 1
            if P.inside(q):
                filled += 1
                if filled <= 3:
                    failures.append(f"material in the cavity at {_pt(q)}, {_f(S_nom[k] + delta)} mm behind the skin at {_pt(p)}")
            if probes % 100 == 0:
                tick()
        measured["cavity_probes"] = probes
        tick("cavity")
        if filled > 3:
            failures.append(f"… {filled} of {probes} cavity probes found material")

        # -- open planes: the opening must be open ------------------------------------------------------------- #
        open_probes = 0
        for j, plane in enumerate(req.open):
            got, closed = _probe_opening(P, occ, wall, plane, delta, spacing)
            open_probes += got
            if got == 0:
                failures.append(f"open plane {j + 1} at {_pt(plane.origin)}: no point of the body's section there lies more "
                                f"than {_f(delta)} mm beyond the walls (the walls close the opening)")
            elif closed:
                failures.append(f"open plane {j + 1} at {_pt(plane.origin)} is closed: material just inside it at "
                                f"{', '.join(_pt(q) for q in closed[:3])} ({len(closed)} of {got} probes)")
            tick()
        measured["open_probes"] = open_probes
        tick("openings")
    except _Budget as exc:
        measured["coverage"] = None
        return item("not_evaluated", [], f"not evaluated: {exc} (unknown, never a pass)")
    if failures:
        return item("failed", failures, "")
    return item("passed", [], f"walls {_f(measured['thickness_min'])}–{_f(measured['thickness_max'])} mm "
                              f"(mean {_f(measured['thickness_mean'])}) over {measured['samples']} skin samples "
                              f"{_f(spacing)} mm apart, cavity empty ({measured['inner_samples']} inner-face samples within their walls, "
                              f"{measured['cavity_probes']} probes), "
                              f"{len(req.open)} opening(s) open")


def _contracts(thick: np.ndarray, nominal: np.ndarray, required: np.ndarray) -> list[dict[str, float]]:
    """The thickness field per wall contract (the nominal wall and each local face wall): samples, min / mean / max."""
    out = []
    for t in sorted(set(nominal.tolist())):
        sel = nominal == t
        out.append({"thickness": t, "required": round(float(required[sel][0]), 4), "samples": int(sel.sum()),
                    "min": round(float(thick[sel].min()), 4), "mean": round(float(thick[sel].mean()), 4),
                    "max": round(float(thick[sel].max()), 4)})
    return out


def _metric(fc: _Face, u: float, v: float, axis: int) -> float:
    """|∂S/∂u| (axis 0) or |∂S/∂v| (axis 1) at (u, v)."""
    p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
    fc.surf.D1(u, v, p, du, dv)
    return (du if axis == 0 else dv).Magnitude()


def _probe_opening(P: Any, occ: Any, wall: WallShape, plane: Any, delta: float, spacing: float) -> tuple[int, list[V3]]:
    """Probe just inside an open plane: points of the body's section ``delta`` inside it that lie more than ``delta``
    beyond their walls (the requirement's cavity, whose walls the skin carries up to the open plane at whatever tilt:
    :meth:`_Face.boundary`), where the list's occupancy is certainly empty. Returns (probes, points found in material)."""
    f: Frame = plane.frame().moved(w=-delta)
    ref = wall.skin.solid
    box = Bnd_Box()
    BRepBndLib.Add_s(ref, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    corners = [f.local((x, y, z)) for x in (lo.X(), hi.X()) for y in (lo.Y(), hi.Y()) for z in (lo.Z(), hi.Z())]
    window = (min(c[0] for c in corners) - 1.0, min(c[1] for c in corners) - 1.0,
              max(c[0] for c in corners) + 1.0, max(c[1] for c in corners) + 1.0)
    loops = [np.array(lp) for lp in section_loops(ref, f, window) if len(lp) >= 3]
    if not loops:
        return 0, []
    g = max(spacing, max(window[2] - window[0], window[3] - window[1]) / 60.0)
    us = np.arange(window[0] + g / 2, window[2], g)
    vs = np.arange(window[1] + g / 2, window[3], g)
    grid = np.array([(u, v) for u in us for v in vs])
    inside = np.zeros(len(grid), dtype=bool)
    for lp in loops:  # even-odd containment against the (decimated) section loops
        a = lp[:: max(1, len(lp) // 2000)]
        b = np.roll(a, -1, axis=0)
        x, y = grid[:, :1], grid[:, 1:]
        cross = ((a[:, 1] > y) != (b[:, 1] > y)) & (x < a[:, 0] + (y - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1] + 1e-300))
        inside ^= (cross.sum(axis=1) % 2).astype(bool)
    cand = [q for q in (f.point(float(u), float(v)) for u, v in grid[inside]) if wall.skin.margin(q) > delta]
    if len(cand) > OPEN_PROBES:
        cand = [cand[i] for i in np.linspace(0, len(cand) - 1, OPEN_PROBES).astype(int)]
    probes, closed = 0, []
    for q in cand:
        if w3.certain(occ, q, 0.75 * delta) is not False:
            continue
        probes += 1
        if P.inside(q):
            closed.append(q)
    return probes, closed
