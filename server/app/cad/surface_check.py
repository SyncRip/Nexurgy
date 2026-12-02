"""Independent surface checks on the exported STEP (surface S1, SURF-C07; design §0 / §4), for requirement lists with a
loft, a space sweep or a wall. OCP only: never the kernel, build123d or the ops. Each finding names faces (their index
in the solid's face order) and a point.

- **Self-interference**: ``BRepAlgoAPI_Check`` (self-intersection test) on the solid: faces crossing each other or
  themselves (a sweep through its own body, a loft twisted between its stations) fail, whatever the pre-checks said.
  The crossing is located by sampling the faulty faces: two samples closer than the spacing that are far apart on their
  face (or on two faces away from their common edges).
- **Orientation**: every face's outward normal must point out of the material: points just outside / inside each face
  along its normal are classified by ray parity (crossings counted along three fixed rays, majority), which reads no
  face orientation. The probes run on the solid as the file writes it (``StepToTopoDS`` without the reader's shape
  healing, which silently re-orients a reversed face of a closed shell on transfer) when that transfer is valid;
  otherwise on the healed solid, with the written orientation of the face whose written trim holds each probe point
  compared (:func:`orientation`).
- **Continuity** (requirements with ``continuity``: read with ``getattr`` so loft and space-sweep requirements alike
  carry it): the seams are, by topology, every edge shared by two side faces of the body (faces neither on an end-cap
  plane nor on another geometric requirement's boundary, e.g. a cut, a pocket, a band or a hole, nor a walled body's
  inner wall), including the edges across the body where its construction breaks the faces (a ruled loft's sections, a
  sweep's path joints). G0: the largest gap across the seam (the two faces' points of the same edge parameter through
  their pcurves, and the edge curve, apart across the seam). G1 (level G1): the signed angle acos(n1 · n2) of the two
  faces' outward normals (no abs: a reversed face reads ~180°); only a seam running through a corner of a stated outline
  (a designed sharp edge) is exempt, never an edge lying in a section plane. Outline joints: every section outline of a
  loft; a space sweep's section at the start of every path piece and at the path end, placed by the checker's own frame
  law.

Every function returns :class:`app.cad.conformance.CheckItem` dicts. Units mm and degrees.
"""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from OCP.BOPAlgo import BOPAlgo_CheckStatus
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape as _EdgeFaces
from OCP.TopTools import TopTools_IndexedMapOfShape as _ShapeMap
from OCP.Extrema import Extrema_ExtPC
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Pnt2d, gp_Vec
from OCP.IFSelect import IFSelect_ReturnStatus
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.IntTools import IntTools_FClass2d
from OCP.ShapeAnalysis import ShapeAnalysis_Surface
from OCP.STEPControl import STEPControl_ActorRead, STEPControl_Reader
from OCP.StepData import StepData_Factors
from OCP.StepRepr import StepRepr_Representation
from OCP.StepShape import StepShape_ManifoldSolidBrep
from OCP.StepToTopoDS import StepToTopoDS_Builder
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_OUT
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.Transfer import Transfer_TransientProcess
from scipy.spatial import cKDTree

from . import conformance_w3 as w3
from .sketch import TANGENT_TOL_DEG
from .wall_check import _faces, interior_uvs, on_plane

V3 = tuple[float, float, float]

#: Requirement kinds whose lists get the surface items.
SURFACE_KINDS = ("loft", "space_sweep", "wall")
#: Offset of the orientation probes from the face, mm.
ORIENT_EPS = 0.01
#: Fixed generic ray directions of the parity test.
_RAYS = ((0.5773, 0.5774, 0.5773), (-0.2673, 0.5345, 0.8018), (0.8165, -0.4082, 0.4083))


def _pt(p: Sequence[float]) -> str:
    return "(" + ", ".join(f"{round(float(c), 3) + 0.0:g}" for c in p) + ")"


def _f(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".") or "0"


def _rv(p: Sequence[float], n: int = 4) -> list[float]:
    return [round(float(c), n) + 0.0 for c in p]


def _item(kind: str, failures: list[str], head: str, ok: str, requirement_id: str | None = None,
          status: str | None = None, **kw: Any) -> dict[str, Any]:
    st = status or ("failed" if failures else "passed")
    msg = f"{head}: " + ("; ".join(failures[:4]) + (f" (+{len(failures) - 4} more)" if len(failures) > 4 else "") if failures else ok)
    return {"requirement_id": requirement_id, "kind": kind, "status": st, "message": msg, "failures": failures[:12], **kw}


def _face_map(solid: Any) -> Any:
    m = _ShapeMap()
    TopExp.MapShapes_s(solid, TopAbs_FACE, m)
    return m


def _point_normal(face: Any, u: float, v: float) -> tuple[V3, V3]:
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v, p, n)
    m = max(n.Magnitude(), 1e-300)
    return (p.X(), p.Y(), p.Z()), (n.X() / m, n.Y() / m, n.Z() / m)


# --------------------------------------------------------------------------- #
# Self-interference
# --------------------------------------------------------------------------- #


def _crossing(faces: Sequence[Any], n: int = 60) -> V3 | None:
    """Where the faces cross themselves / each other: two samples of an n × n UV grid per face, closer than twice the
    median sample spacing, that are no grid neighbours on one face (more than 4 steps apart, periodic directions
    wrapped) or lie on two faces away from the edges they share."""
    pts: list[V3] = []
    grid: list[tuple[int, int, int]] = []
    for k, f in enumerate(faces):
        cls = IntTools_FClass2d(f, 1e-7)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(f)
        for i in range(n):
            for j in range(n):
                u, v = u0 + (u1 - u0) * (i + 0.5) / n, v0 + (v1 - v0) * (j + 0.5) / n
                if cls.Perform(gp_Pnt2d(u, v)) == TopAbs_IN:
                    pts.append(_point_normal(f, u, v)[0])
                    grid.append((k, i, j))
    if len(pts) < 3:
        return None
    arr = np.array(pts)
    tree = cKDTree(arr)
    near = 2.0 * float(np.median(tree.query(arr, k=2)[0][:, 1]))
    periodic = [(BRepAdaptor_Surface(f).IsUPeriodic(), BRepAdaptor_Surface(f).IsVPeriodic()) for f in faces]
    shared: list[V3] = []
    if len(faces) > 1:
        for e in set.intersection(*[set(_edges(f)) for f in faces]):
            c = BRepAdaptor_Curve(e)
            shared += [_v(c.Value(c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * i / 40)) for i in range(41)]
    edge_tree = cKDTree(np.array(shared)) if shared else None
    best: tuple[float, V3] | None = None
    for a, b in tree.query_pairs(near):
        (fa, ia, ja), (fb, ib, jb) = grid[a], grid[b]
        if fa == fb:
            di, dj = abs(ia - ib), abs(ja - jb)
            di, dj = (min(di, n - di) if periodic[fa][0] else di), (min(dj, n - dj) if periodic[fa][1] else dj)
            if max(di, dj) <= 4:
                continue
        elif edge_tree is not None and min(edge_tree.query(arr[a])[0], edge_tree.query(arr[b])[0]) < 2 * near:
            continue
        d = float(np.linalg.norm(arr[a] - arr[b]))
        if best is None or d < best[0]:
            best = (d, tuple(0.5 * (arr[a] + arr[b])))  # type: ignore[assignment]
    return None if best is None else best[1]


def _v(p: Any) -> V3:
    return (p.X(), p.Y(), p.Z())


def _edges(face: Any) -> list[Any]:
    out = []
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        out.append(TopoDS.Edge(exp.Current()))
        exp.Next()
    return out


def self_interference(solid: Any) -> dict[str, Any]:
    chk = BRepAlgoAPI_Check(solid, False, True)
    head = "surface self-interference (BRepAlgoAPI_Check)"
    if chk.IsValid():
        return _item("surface.self_interference", [], head, "no face crosses another or itself")
    fmap = _face_map(solid)
    failures: list[str] = []
    for res in chk.Result():
        status = res.GetCheckStatus()
        if status == BOPAlgo_CheckStatus.BOPAlgo_CheckUnknown:
            continue
        shapes = list(res.GetFaultyShapes1()) + list(res.GetFaultyShapes2())
        faces: list[Any] = []
        for s in shapes:
            if s.ShapeType() == TopAbs_FACE and not any(s.IsSame(f) for f in faces):
                faces.append(TopoDS.Face(s))
        names = ", ".join(f"face #{fmap.FindIndex(f) - 1}" for f in faces) or ", ".join(str(s.ShapeType().name) for s in shapes)
        where = _crossing(faces) if faces else None
        failures.append(f"{status.name.replace('BOPAlgo_', '')} of {names}" + (f" near {_pt(where)}" if where else ""))
    return _item("surface.self_interference", failures or ["the solid fails the self-interference test"], head, "")


# --------------------------------------------------------------------------- #
# Orientation
# --------------------------------------------------------------------------- #


def as_written(step_bytes: bytes) -> list[Any] | None:
    """The file's solids transferred as written: ``StepToTopoDS`` on each manifold solid B-rep (units from its
    representation), without the reader's shape healing, which re-orients a reversed face of a closed shell. None when
    the file has no such B-rep or one does not transfer."""
    reader = STEPControl_Reader()
    if reader.ReadStream("surface.step", io.BytesIO(step_bytes)) != IFSelect_ReturnStatus.IFSelect_RetDone:
        return None
    model = reader.StepModel()
    tp = Transfer_TransientProcess(model.NbEntities())
    tp.SetModel(model)
    actor = STEPControl_ActorRead(model)
    out: list[Any] = []
    for i in range(1, model.NbEntities() + 1):
        rep = model.Value(i)
        if not isinstance(rep, StepRepr_Representation):
            continue
        for k in range(1, rep.NbItems() + 1):
            brep = rep.ItemsValue(k)
            if not isinstance(brep, StepShape_ManifoldSolidBrep):
                continue
            factors = StepData_Factors()
            actor.PrepareUnits(rep, tp, factors)
            builder = StepToTopoDS_Builder()
            builder.Init(brep, tp, factors)
            if not builder.IsDone():
                return None
            out.append(builder.Value())
    return out or None


def _parity_inside(rays: IntCurvesFace_ShapeIntersector, q: V3) -> bool:
    """Inside by ray parity (majority of three rays): reads no face orientation."""
    votes = 0
    for d in _RAYS:
        rays.Perform(gp_Lin(gp_Pnt(*q), gp_Dir(*d)), 1e-9, 1e9)
        n = rays.NbPnt() if rays.IsDone() else 0
        votes += n % 2
    return votes >= 2


class _WrittenFaces:
    """The faces of the file's solids as written, looked up by a point: the written faces whose trim holds the point (on
    their surface within ``GAP``, inside or on their trim); only when no trim holds it (a trim that is the invalid part
    of the transfer, e.g. a periodic face's seam), the written faces whose untrimmed surface passes through it within
    their finite UV bounds. An unrelated face's infinite supporting surface is not a counterpart. The
    reader's healing renumbers faces, so a healed face's index never names its written face."""

    GAP = 1e-4  # mm: a point this close to a face's surface lies on it

    def __init__(self, solids: Sequence[Any]):
        self.faces = [f for s in solids for f in _faces(s)]
        self._prep: dict[int, tuple[Any, Any, tuple[float, float, float, float], tuple[float | None, float | None]]] = {}

    def _on(self, k: int, p: V3) -> tuple[V3, bool] | None:
        """(the written face ``k``'s normal at ``p``, whether its trim holds ``p``) when ``p`` lies on its surface."""
        if k not in self._prep:
            face = self.faces[k]
            surf = BRepAdaptor_Surface(face)
            self._prep[k] = (ShapeAnalysis_Surface(BRep_Tool.Surface_s(face)), IntTools_FClass2d(face, 1e-7),
                             BRepTools.UVBounds_s(face),
                             (surf.UPeriod() if surf.IsUPeriodic() else None,
                              surf.VPeriod() if surf.IsVPeriodic() else None))
        sa, cls, bounds, periods = self._prep[k]
        uv = sa.ValueOfUV(gp_Pnt(*p), 1e-7)
        if sa.Gap() > self.GAP:
            return None
        trimmed = cls.Perform(uv) != TopAbs_OUT
        if not trimmed:
            # Shape healing can repair a periodic trim, but cannot turn a remote planar patch into this face. Keep
            # the fallback on the written face's bounded parameter domain; normalize periodic coordinates first.
            for value, lo, hi, period in ((uv.X(), bounds[0], bounds[1], periods[0]),
                                          (uv.Y(), bounds[2], bounds[3], periods[1])):
                tol = 1e-7 + 1e-9 * abs(hi - lo)
                if period is not None:
                    value += math.ceil((lo - value - tol) / period) * period
                if not lo - tol <= value <= hi + tol:
                    return None
        return _point_normal(self.faces[k], uv.X(), uv.Y())[1], trimmed

    def at(self, p: V3) -> V3 | None:
        """The written normal at ``p`` (None: no written face there, or the candidates disagree)."""
        on = [m for k in range(len(self.faces)) if (m := self._on(k, p)) is not None]
        found = [n for n, trimmed in on if trimmed] or [n for n, _ in on]
        return found[0] if found and all(sum(a * b for a, b in zip(n, found[0])) > 0 for n in found) else None


def orientation(step_bytes: bytes, solid: Any) -> dict[str, Any]:
    """Every face's outward normal points out of the material: points ``ORIENT_EPS`` along / against the normal at up to
    three interior points of each face are classified by ray parity (majority of three rays; reads no face orientation),
    the majority of a face's points deciding.

    The probes run on the solid as the file writes it when that transfer is valid (BRepCheck) and every face has
    interior points. Otherwise (e.g. a periodic swept face whose trim only the reader's repair makes valid) they run on
    the healed ``solid``, and the normal of the face as the file writes it is compared at the same points, that face
    found by its trim (:class:`_WrittenFaces`; the reader's healing re-orients a face written reversed and renumbers
    the faces). A face without probes, or without its written counterpart, leaves the item not_evaluated, never
    passed."""
    head = "surface orientation (outward normals)"
    written = as_written(step_bytes)
    exact = (written is not None and all(BRepCheck_Analyzer(s).IsValid() for s in written)
             and all(interior_uvs(f, 1) for s in written for f in _faces(s)))
    compare = _WrittenFaces(written) if written is not None and not exact else None
    failures: list[str] = []
    unprobed: list[int] = []
    unmatched: list[int] = []
    probes = k = 0
    for shape in written if exact else [solid]:
        rays = IntCurvesFace_ShapeIntersector()
        rays.Load(shape, 1e-7)
        for face in _faces(shape):
            uvs = interior_uvs(face)
            bad, flipped, lost = [], [], 0
            for u, v in uvs:
                p, n = _point_normal(face, u, v)
                probes += 2
                if (_parity_inside(rays, tuple(p[j] + ORIENT_EPS * n[j] for j in range(3)))
                        or not _parity_inside(rays, tuple(p[j] - ORIENT_EPS * n[j] for j in range(3)))):
                    bad.append(p)
                if compare is not None:
                    m = compare.at(p)
                    if m is None:
                        lost += 1
                    elif sum(a * b for a, b in zip(m, n)) < 0:
                        flipped.append(p)
            if not uvs:
                unprobed.append(k)
            elif 2 * len(bad) > len(uvs):
                failures.append(f"face #{k} points into the material at {_pt(bad[0])} (its outward normal is reversed)")
            elif 2 * len(flipped) > len(uvs):
                failures.append(f"face #{k} points into the material at {_pt(flipped[0])} (the file writes its outward normal "
                                "reversed; the STEP reader re-orients it)")
            elif lost:
                unmatched.append(k)
            k += 1
    where = ("as the file writes it" if exact else "as healed by the STEP reader" + (
        ", each face compared with the file's orientation (the file's own B-rep fails BRepCheck or a face has no interior "
        "point)" if compare is not None else " (the file's B-rep did not transfer as written)"))
    measured = {"probes": probes, "as_written": written is not None, "probed": "as written" if exact else "healed",
                "unprobed_faces": unprobed, "unmatched_faces": unmatched}
    status = "not_evaluated" if not failures and (unprobed or unmatched) else None
    gaps = ([f"no interior point to probe on face(s) {', '.join(f'#{i}' for i in unprobed)}"] if unprobed else []) + (
        [f"face(s) {', '.join(f'#{i}' for i in unmatched)} not found in the file's own B-rep"] if unmatched else [])
    return _item("surface.orientation", failures, head, f"every face's normal points out ({probes} parity probes on the solid "
                 f"{where})" if status is None else "not evaluated: " + "; ".join(gaps), status=status, measured=measured,
                 tolerance={"probe_mm": ORIENT_EPS})


# --------------------------------------------------------------------------- #
# Continuity across the seams through the stated outline joints
# --------------------------------------------------------------------------- #


def _outline_joints(frame: Any, loop: Sequence[Any]) -> list[tuple[V3, bool]]:
    """(world point, is a corner) of every joint of one stated outline on its frame."""
    out = []
    for j, a in enumerate(loop):
        b = loop[(j + 1) % len(loop)]
        ta, tb = a.tangent(1.0), b.tangent(0.0)
        ang = math.degrees(math.acos(max(-1.0, min(1.0, ta[0] * tb[0] + ta[1] * tb[1]))))
        out.append((frame.point(*a.p1), ang > TANGENT_TOL_DEG))
    return out


def _joints(req: Any) -> tuple[list[tuple[V3, bool]], list[Any], list[Any]]:
    """((world joint point, is a corner) of the stated outlines, the two end-cap frames, every outline frame) of a loft
    or space-sweep requirement: a loft's sections; a space sweep's section placed by the checker's own frame law at the
    start of every path piece and at the path end (a seam on any stretch of the path runs through the joints there)."""
    if req.kind == "loft":
        lay = req.layout()
        frames = [sec.frame for sec in lay.sections]
        return [j for sec in lay.sections for j in _outline_joints(sec.frame, sec.loop)], [frames[0], frames[-1]], frames
    law = w3.SweepFrames(req)
    at = [0.0]
    for plen in law.lengths:
        at.append(at[-1] + plen)
    frames = law.frames(at)
    loop = w3.Region(req.section).outer
    return [j for f in frames for j in _outline_joints(f, loop)], [frames[0], frames[-1]], frames


def _on_frame_plane(c: Any, frames: Sequence[Any], lin: float) -> bool:
    ts = [c.FirstParameter() + (c.LastParameter() - c.FirstParameter()) * i / 8 for i in range(9)]
    pts = [_v(c.Value(t)) for t in ts]
    return any(all(abs(f.local(p)[2]) <= lin for p in pts) for f in frames)


class _SideFaces:
    """Which faces of the solid are the body's side faces: neither on an end-cap plane or a wall's open plane, nor on
    another geometric requirement's boundary (a cut, a pocket, a band, a hole, another body:
    :func:`app.cad.conformance_w3.boundary_shapes`), nor deeper than half a wall below a walled body's skin (an inner
    wall)."""

    def __init__(self, req: Any, reqs: Sequence[Any], caps: Sequence[Any], lin: float):
        shapes = w3.boundary_shapes(reqs)
        self.others = [s for s in shapes if s.req.id != req.id and s.req.kind != "wall"]
        self.walls = [s for s in shapes if s.req.kind == "wall"]
        self.caps, self.lin = caps, lin
        self._known: dict[int, bool] = {}

    def __call__(self, k: int, face: Any) -> bool:
        if k not in self._known:
            self._known[k] = self._side(face)
        return self._known[k]

    def _side(self, face: Any) -> bool:
        pts = [_point_normal(face, u, v)[0] for u, v in interior_uvs(face)]
        if not pts or any(all(abs(f.local(p)[2]) <= self.lin for p in pts) for f in self.caps):
            return False
        if any(on_plane(face, o, self.lin) for w in self.walls for o in w.req.open):
            return False
        if w3.explained(pts, self.others, self.lin):
            return False
        return not any(all(w.skin.margin(p) > -0.5 * float(w.req.thickness) and w.body.contains(p) for p in pts) for w in self.walls)


def continuity(solid: Any, req: Any, spec: Any, tol: Any, reqs: Sequence[Any] = ()) -> dict[str, Any]:
    """G0 / G1 across every seam of the body (see the module doc); ``reqs``: the whole list, whose other requirements'
    faces are not the body's."""
    head = f"{req.id} {spec.level} continuity (gap ≤ {_f(spec.gap_mm)} mm" + (f", kink ≤ {_f(spec.angle_deg)}°)" if spec.level == "G1" else ")")
    kind = "continuity"
    joints, caps, planes = _joints(req)
    corner_at = [J for J, corner in joints if corner]
    find = max(10.0 * spec.gap_mm, 2.0 * tol.linear)  # a seam passes this close to its joint
    side = _SideFaces(req, reqs, caps, tol.linear)
    fmap = _face_map(solid)
    emap = _EdgeFaces()
    TopExp.MapShapesAndAncestors_s(solid, TopAbs_EDGE, TopAbs_FACE, emap)
    seams = corners = across = 0
    gap: tuple[float, V3 | None, str] = (0.0, None, "")
    kink: tuple[float, V3 | None, str] = (0.0, None, "")
    for i in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge(emap.FindKey(i))
        faces = [TopoDS.Face(f) for f in emap.FindFromIndex(i)]
        if len(faces) != 2 or faces[0].IsSame(faces[1]):
            continue  # a free edge, or the seam of one periodic face (smooth by itself)
        ks = [fmap.FindIndex(f) - 1 for f in faces]
        if not all(side(k, f) for k, f in zip(ks, faces)):
            continue  # an end cap's, an opening's, another requirement's or the inner wall's edge
        c = BRepAdaptor_Curve(edge)
        seams += 1
        flat = _on_frame_plane(c, planes, tol.linear)  # lies in a section plane: runs across the body
        across += flat
        corner = not flat and any(_curve_distance(c, J) <= find for J in corner_at)
        corners += corner
        names = f"faces #{ks[0]} / #{ks[1]}"
        a, b = c.FirstParameter(), c.LastParameter()
        n = max(16, min(400, math.ceil(float(GCPnts_AbscissaPoint.Length_s(c)))))
        pcs = [BRepAdaptor_Curve2d(edge, f) for f in faces]
        for s in range(n + 1):
            t = a + (b - a) * s / n
            C, T = gp_Pnt(), gp_Vec()
            c.D1(t, C, T)
            tu = T.Normalized() if T.Magnitude() > 1e-12 else None
            got = []
            for f, pc in zip(faces, pcs):
                uv = pc.Value(t)
                got.append(_point_normal(f, uv.X(), uv.Y()))
            (p1, n1), (p2, n2) = got
            g = max(_across(p1, p2, tu), _across(p1, _v(C), tu), _across(p2, _v(C), tu))
            if g > gap[0]:
                gap = (g, _v(C), names)
            if spec.level == "G1" and not corner:
                ang = math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(n1, n2))))))
                if ang > kink[0]:
                    kink = (ang, _v(C), names)
    failures: list[str] = []
    if gap[0] > spec.gap_mm:
        failures.append(f"G0 gap {_f(gap[0])} mm across the seam of {gap[2]} at {_pt(gap[1] or (0, 0, 0))}, allowed {_f(spec.gap_mm)} mm")
    if spec.level == "G1" and kink[0] > spec.angle_deg:
        failures.append(f"G1 kink {kink[0]:.2f}° between the outward normals of {kink[2]} at {_pt(kink[1] or (0, 0, 0))} (a "
                        f"seam that is no designed corner of the stated outlines), allowed {_f(spec.angle_deg)}°")
    measured = {"seams": seams, "seams_across": across, "corner_seams_exempt": corners, "joints": len(joints),
                "gap_mm": round(gap[0], 5), "gap_at": _rv(gap[1]) if gap[1] else None, "kink_deg": round(kink[0], 4),
                "kink_at": _rv(kink[1]) if kink[1] else None}
    return _item(kind, failures, head, f"{seams} seam(s) between the body's side faces checked ({corners} designed corner(s) "
                 f"exempt from G1): gap {_f(gap[0])} mm, kink {kink[0]:.3f}°", requirement_id=req.id, measured=measured,
                 expected={"level": spec.level, "gap_mm": spec.gap_mm, "angle_deg": spec.angle_deg},
                 tolerance={"seam_find_mm": find})


def _curve_distance(c: Any, p: V3) -> float:
    """Distance from ``p`` to the edge ``c`` (extrema inside its range, and its ends)."""
    P = gp_Pnt(*p)
    d = min(P.Distance(c.Value(c.FirstParameter())), P.Distance(c.Value(c.LastParameter())))
    ext = Extrema_ExtPC(P, c)
    if ext.IsDone() and ext.NbExt():
        d = min(d, min(math.sqrt(ext.SquareDistance(i)) for i in range(1, ext.NbExt() + 1)))
    return d


def _across(p: V3, q: V3, t: Any) -> float:
    """|p − q| without its component along the seam tangent ``t`` (the gap across the seam)."""
    d = (p[0] - q[0], p[1] - q[1], p[2] - q[2])
    if t is not None:
        k = d[0] * t.X() + d[1] * t.Y() + d[2] * t.Z()
        d = (d[0] - k * t.X(), d[1] - k * t.Y(), d[2] - k * t.Z())
    return math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)


def check_surface(step_bytes: bytes, solid: Any, reqs: Sequence[Any], tol: Any) -> list[dict[str, Any]]:
    """The surface items of a requirement list (self-interference, orientation, and continuity per requirement that
    states it)."""
    items = [self_interference(solid), orientation(step_bytes, solid)]
    for req in reqs:
        spec = getattr(req, "continuity", None)
        if spec is not None:
            items.append(continuity(solid, req, spec, tol, reqs))
    return items
