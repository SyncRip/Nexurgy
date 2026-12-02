"""Protocol queries on raw OCP shapes (protocol.py states the rules): SELECT and GROUP edges, the ``require``
anchors, the planar faces of a direction (shell) and the FACESEL faces (remove_faces), free edges and their loops,
the faces outside every solid and the shape's own body kind (surface bodies: worker and API share these), a hole's
entry normal and the material-change checks.

The one implementation: every tool worker and the API's planner (``app/cad/engine_plan.py``), all on OCP 7.9, import
it, so the edge count the planner measures is the count a worker matches. GROUP, ``outermost_planar``,
``entry_normal`` and ``removes`` / ``adds`` are the planning kernel's rules (``kernel.select_edges``,
``_outermost_planar``, ``_mouth_backoff``, ``_removes_material`` / ``_adds_material``) on raw shapes. Queries only
measure: the checks' common volumes are never kept, and the tools build every op with their own API.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Ax1, gp_Dir, gp_Lin, gp_Pnt, gp_Vec
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_OUT, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Edge, TopoDS_Face, TopoDS_Shape
from OCP.TopTools import TopTools_HSequenceOfShape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape as _AncestorMap
from OCP.TopTools import TopTools_IndexedMapOfShape as _ShapeMap

from cad_engines.protocol import ANCHOR_TOL, COINCIDE_TOL, MATERIAL_TOL, MIN_VOLUME, PlanError, fail


def _pnt(p: Sequence[float]) -> gp_Pnt:
    return gp_Pnt(*map(float, p))


def _dir(d: Sequence[float]) -> gp_Dir:
    return gp_Dir(*map(float, d))


def _subs(shape: TopoDS_Shape, kind) -> list:
    """Sub-shapes of ``shape`` of ``kind`` in TopExp::MapShapes order, each once (= build123d ``edges()`` /
    ``faces()`` order)."""
    found = _ShapeMap()
    TopExp.MapShapes_s(shape, kind, found)
    return [found.FindKey(i) for i in range(1, found.Extent() + 1)]


def _faces(shape: TopoDS_Shape) -> list[TopoDS_Face]:
    return [TopoDS.Face_s(f) for f in _subs(shape, TopAbs_FACE)]


def _bnd(shape: TopoDS_Shape) -> Bnd_Box:
    """build123d ``bounding_box()``: BRepBndLib.AddOptimal on the geometry (no triangulation, no shape tolerance)."""
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    return b


def box(shape: TopoDS_Shape) -> tuple[float, float, float, float, float, float]:
    """The optimal axis box (xmin, ymin, zmin, xmax, ymax, zmax)."""
    return _bnd(shape).Get()


def level_tol(shape: TopoDS_Shape) -> float:
    """The kernel's ``_level_tol``: max(1e-4, 1e-7 * the optimal box diagonal)."""
    b = _bnd(shape)
    return max(1e-4, 1e-7 * (0.0 if b.IsVoid() else b.SquareExtent() ** 0.5))


def _centre(face: TopoDS_Face) -> gp_Pnt:
    """A planar face's centre of mass (build123d ``Face.center()`` of a planar face)."""
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.CentreOfMass()


def normal_at(face: TopoDS_Face, p: gp_Pnt) -> gp_Vec:
    """The face's unit outward normal at the projection of ``p`` onto its surface (build123d ``Face.normal_at(p)``:
    GeomAPI_ProjectPointOnSurf lower-distance parameters, BRepGProp_Face.Normal, orientation-aware)."""
    u, v = GeomAPI_ProjectPointOnSurf(p, BRep_Tool.Surface_s(face)).LowerDistanceParameters()
    pnt, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v, pnt, n)
    return n.Normalized()


def _candidates(shape: TopoDS_Shape) -> list[TopoDS_Edge]:
    """Every edge (MapShapes order) that is not degenerated and not a seam: a seam borders one face, or the same face
    twice (``meshing.seam_edge_set``, which the kernel's selector skips)."""
    anc = _AncestorMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, anc)
    out = []
    for e in _subs(shape, TopAbs_EDGE):
        e = TopoDS.Edge_s(e)
        if BRep_Tool.Degenerated_s(e):
            continue
        faces = anc.FindFromKey(e)
        if faces.Size() == 1 or (faces.Size() == 2 and faces.First().IsSame(faces.Last())):
            continue
        out.append(e)
    return out


def free_edges(shape: TopoDS_Shape) -> list[TopoDS_Edge]:
    """The edges that bound one face once (an open shell's boundary; a seam occurs twice in its face, a degenerated
    edge never counts): the H1 report's free edges, the open_edges finding and a surface's boundary."""
    anc = _AncestorMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, anc)
    edges = [TopoDS.Edge_s(anc.FindKey(i)) for i in range(1, anc.Extent() + 1) if anc.FindFromIndex(i).Size() == 1]
    return [e for e in edges if not BRep_Tool.Degenerated_s(e)]


def free_faces(shape: TopoDS_Shape) -> list[TopoDS_Face]:
    """The faces outside every solid (a face, an open or closed shell; MapShapes order, each once): what a surface body
    holds. The explorer never enters a solid, so a pure solid answers at once."""
    found, ex = _ShapeMap(), TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID)
    while ex.More():
        found.Add(ex.Current())
        ex.Next()
    return [TopoDS.Face_s(found.FindKey(i)) for i in range(1, found.Extent() + 1)]


def body_kind(shape: TopoDS_Shape) -> str:
    """The shape's own protocol BODY_KINDS: ``surface`` when a face lies outside every solid, else ``solid`` (at once
    for a pure solid). What a result must be is the request's (``protocol.requested_kind``), never this."""
    return "surface" if TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID).More() else "solid"


def _nearest(found: list[TopoDS_Edge], near: Sequence[float], max_count: int | None) -> list[TopoDS_Edge]:
    """The kernel's ``near`` rule: the ``max_count`` (default 1) edges closest to the point (distance rounded 1e-6),
    ties by the edge's arc-length midpoint (build123d ``Edge.center()``, rounded 1e-6)."""
    p = BRepBuilderAPI_MakeVertex(_pnt(near)).Vertex()

    def key(e: TopoDS_Edge) -> tuple[float, ...]:
        c = BRepAdaptor_Curve(e)
        m = c.Value(GCPnts_AbscissaPoint(c, GCPnts_AbscissaPoint.Length_s(c) * 0.5, c.FirstParameter()).Parameter())
        return (round(BRepExtrema_DistShapeShape(e, p).Value(), 6), round(m.X(), 6), round(m.Y(), 6), round(m.Z(), 6))

    return sorted(found, key=key)[: max_count or 1]


def edges(shape: TopoDS_Shape, sel: dict) -> list[TopoDS_Edge]:
    """Edges of ``shape`` matching a protocol SELECT (``near`` / ``max_count`` applied last), ``count`` not enforced."""
    line_dir, within = sel.get("line_dir"), sel.get("within")
    out = []
    for e in _candidates(shape):
        c = BRepAdaptor_Curve(e)
        if line_dir is not None and not (
                c.GetType() == GeomAbs_Line and c.Line().Direction().IsParallel(_dir(line_dir), ANCHOR_TOL)):
            continue
        if within is not None:
            t0, t1 = c.FirstParameter(), c.LastParameter()
            pts = [c.Value(t) for t in (t0, (t0 + t1) / 2, t1)]
            if not all(within[0][k] - COINCIDE_TOL <= p.Coord(k + 1) <= within[1][k] + COINCIDE_TOL
                       for p in pts for k in range(3)):
                continue
        out.append(e)
    if sel.get("near") is not None and out:
        out = _nearest(out, sel["near"], sel.get("max_count"))
    return out


def select(shape: TopoDS_Shape, sel: dict) -> list[TopoDS_Edge]:
    """``edges`` with the SELECT's ``count`` enforced (at least one without it), else ``target_not_found``."""
    out, count = edges(shape, sel), sel.get("count")
    if not out or (count is not None and len(out) != count):
        raise PlanError("target_not_found", f"{len(out)} edges match, expected {count or 'at least 1'}")
    return out


def _vertical(e: TopoDS_Edge) -> bool:
    c = BRepAdaptor_Curve(e)
    if c.GetType() != GeomAbs_Line:
        return False
    d = gp_Vec(c.Value(c.FirstParameter()), c.Value(c.LastParameter()))
    return d.Magnitude() > 0 and abs(d.Normalized().Z()) > 1 - 1e-7


def _level(shape: TopoDS_Shape, found: list[TopoDS_Edge], top: bool, outer: bool) -> list[TopoDS_Edge]:
    """``top`` / ``bottom`` (``outer``: ``*_outer``) of the kernel's selector: the edges flat in z within the level
    tolerance at the highest / lowest level; ``outer`` keeps those on the outer wire of an up / down planar face there."""
    tol, flat = level_tol(shape), []
    for e in found:
        _, _, z0, _, _, z1 = box(e)
        if z1 - z0 <= tol:
            flat.append((e, (z1 + z0) / 2.0))
    if not flat:
        return []
    level = max(z for _, z in flat) if top else min(z for _, z in flat)
    out = [e for e, z in flat if abs(z - level) <= tol]
    if not outer:
        return out
    rims = _ShapeMap()
    for f in _faces(shape):
        if BRepAdaptor_Surface(f).GetType() != GeomAbs_Plane:
            continue
        c = _centre(f)
        nz = normal_at(f, c).Z()
        if abs(abs(nz) - 1.0) > 1e-7 or (nz > 0) != top or abs(c.Z() - level) > tol:
            continue
        TopExp.MapShapes_s(BRepTools.OuterWire_s(f), TopAbs_EDGE, rims)
    return [e for e in out if rims.Contains(e)]


def selected(shape: TopoDS_Shape, sel: dict) -> list[TopoDS_Edge]:
    """The edges a fillet / chamfer's ``edges`` name: a GROUP (:func:`group`) or a SELECT (:func:`select`)."""
    return group(shape, sel) if "group" in sel else select(shape, sel)


def group(shape: TopoDS_Shape, sel: dict) -> list[TopoDS_Edge]:
    """A protocol GROUP on ``shape`` (the kernel's ``select_edges``): all / vertical / top / bottom / top_outer /
    bottom_outer of the non-seam edges, then ``near`` (``max_count`` is ignored without it). None, or ``count`` given
    and not met: ``target_not_found`` no_edges_selected."""
    g = sel["group"]
    found = _candidates(shape)
    if g == "vertical":
        found = [e for e in found if _vertical(e)]
    elif g != "all":
        found = _level(shape, found, g.startswith("top"), g.endswith("_outer"))
    if sel.get("near") is not None and found:
        found = _nearest(found, sel["near"], sel.get("max_count"))
    count = sel.get("count")
    if not found or (count is not None and len(found) != count):
        raise fail("no_edges_selected", f"edge group {g!r} selects {len(found)} edges, expected {count or 'at least 1'}",
                   {"group": g, "matched": len(found), "count": count})
    return found


def outermost_planar(shape: TopoDS_Shape, d: Sequence[float], field: str = "open") -> list[TopoDS_Face]:
    """The planar faces of ``shape`` (MapShapes order) whose outward normal at their centre of mass is the direction
    ``d`` (n . d >= 1 - 1e-6), at the extreme level max(centre . d) within ``level_tol`` (kernel
    ``_outermost_planar``); none: ``target_not_found`` no_faces_selected with details {field ("open[i]" |
    "walls[i]"), normal}."""
    n = math.sqrt(sum(float(c) * float(c) for c in d))
    du = gp_Vec(*(float(c) / n for c in d))
    cands = []
    for f in _faces(shape):
        if BRepAdaptor_Surface(f).GetType() == GeomAbs_Plane:
            c = _centre(f)
            if normal_at(f, c).Dot(du) >= 1 - 1e-6:
                cands.append((f, gp_Vec(c.XYZ()).Dot(du)))
    if not cands:
        raise fail("no_faces_selected", f"{field} {list(d)}: no planar face of the solid faces that way",
                   {"field": field, "normal": list(d)})
    level, tol = max(h for _, h in cands), level_tol(shape)
    return [f for f, h in cands if abs(h - level) <= tol]


def faces(shape: TopoDS_Shape, sels: Sequence[dict], field: str = "faces") -> list[TopoDS_Face]:
    """protocol FACESEL list (remove_faces): ``{"normal": D}`` = :func:`outermost_planar`, ``{"near": P}`` = the one
    face nearest P (BRepExtrema distance, the first in MapShapes order on ties); each face once, MapShapes order."""
    chosen = _ShapeMap()
    for i, sel in enumerate(sels):
        if "normal" in sel:
            found = outermost_planar(shape, sel["normal"], f"{field}[{i}]")
        else:
            v = BRepBuilderAPI_MakeVertex(_pnt(sel["near"])).Vertex()
            dist = [(BRepExtrema_DistShapeShape(f, v).Value(), k) for k, f in enumerate(_faces(shape))]
            if not dist:
                raise fail("no_faces_selected", f"{field}[{i}]: the body has no face", {"field": f"{field}[{i}]"})
            found = [_faces(shape)[min(dist)[1]]]
        for f in found:
            chosen.Add(f)
    return [f for f in _faces(shape) if chosen.Contains(f)]


def free_loops(shape: TopoDS_Shape) -> tuple[int, int]:
    """(closed loops, open chains) the free edges (:func:`free_edges`) form, joined at shared vertices
    (ShapeAnalysis_FreeBounds.ConnectEdgesToWires): an open cylinder side has 2 closed loops, a face 1."""
    edges = TopTools_HSequenceOfShape()
    for e in free_edges(shape):
        edges.Append(e)
    if edges.Length() == 0:
        return 0, 0
    wires = TopTools_HSequenceOfShape()
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges, COINCIDE_TOL, True, wires)
    closed = sum(1 for i in range(1, wires.Length() + 1) if BRep_Tool.IsClosed_s(wires.Value(i)))
    return closed, wires.Length() - closed


def entry_normal(shape: TopoDS_Shape, at: Sequence[float]) -> gp_Vec:
    """The unit normal of the body face nearest to ``at`` (BRepExtrema distance, the first face in MapShapes order on
    ties) at the projection of ``at`` onto its surface: the kernel's flush-entry normal (``_mouth_backoff``)."""
    p = _pnt(at)
    v = BRepBuilderAPI_MakeVertex(p).Vertex()
    best, dist = None, math.inf
    for f in _faces(shape):
        d = BRepExtrema_DistShapeShape(f, v).Value()
        if d < dist:
            best, dist = f, d
    if best is None:
        raise PlanError("invalid_request", "the body has no face")
    return normal_at(best, p)


def _volume(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def _common_volume(body: TopoDS_Shape, piece: TopoDS_Shape) -> float:
    """Volume of body x piece over its solids above MIN_VOLUME (the kernel's ``_as_part(part.intersect(piece))``)."""
    alg = BRepAlgoAPI_Common(body, piece)
    if not alg.IsDone():
        raise fail("boolean_failed", "the material check's common failed")
    return sum(v for s in _subs(alg.Shape(), TopAbs_SOLID) if (v := _volume(s)) > MIN_VOLUME)


def _apart(a: tuple, b: tuple) -> bool:
    return any(a[k] > b[k + 3] or a[k + 3] < b[k] for k in range(3))


def removes(body: TopoDS_Shape, pieces: Sequence[TopoDS_Shape]) -> bool:
    """Some piece removes material from ``body`` (kernel ``_removes_material``): its box meets the body's and the
    common volume exceeds MATERIAL_TOL."""
    bb = box(body)
    return any(not _apart(box(pc), bb) and _common_volume(body, pc) > MATERIAL_TOL for pc in pieces)


def adds(body: TopoDS_Shape, pieces: Sequence[TopoDS_Shape]) -> bool:
    """Some piece adds material to ``body`` (kernel ``_adds_material``): volume(piece) - volume(common) >
    MATERIAL_TOL."""
    return any(_volume(pc) - _common_volume(body, pc) > MATERIAL_TOL for pc in pieces)


def cylinders(shape: TopoDS_Shape, cyl: dict) -> int:
    """Cylindrical faces of ``shape`` on the ``{axis, r}`` anchor: radius, axis angle and axis distance within
    ANCHOR_TOL (the face's axis location measured from the anchor's line)."""
    axis = gp_Ax1(_pnt(cyl["axis"]["origin"]), _dir(cyl["axis"]["dir"]))
    line, r, n = gp_Lin(axis), float(cyl["r"]), 0
    for f in _faces(shape):
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Cylinder:
            c = s.Cylinder()
            n += (abs(c.Radius() - r) <= ANCHOR_TOL and c.Axis().Direction().IsParallel(axis.Direction(), ANCHOR_TOL)
                  and line.Distance(c.Location()) <= ANCHOR_TOL)
    return n


def point_state(shape: TopoDS_Shape) -> Callable[[Sequence[float]], int]:
    """Classifier of points against the solid ``shape``: +1 inside, -1 outside, 0 within COINCIDE_TOL of its boundary."""
    clf = BRepClass3d_SolidClassifier(shape)

    def state(p: Sequence[float]) -> int:
        clf.Perform(_pnt(p), COINCIDE_TOL)
        st = clf.State()
        return 1 if st == TopAbs_IN else -1 if st == TopAbs_OUT else 0

    return state


def require(shape: TopoDS_Shape, o: dict, api: list[str]) -> int:
    """Matches of a ``require`` op's predicate on ``shape`` (its OCP classes appended to ``api``); raises
    ``target_not_found`` when the anchor is absent."""
    if "edges" in o:
        api.append("OCP.BRepAdaptor_Curve")
        return len(select(shape, o["edges"]))
    if "cylinder" in o:
        api.append("OCP.BRepAdaptor_Surface")
        n = cylinders(shape, o["cylinder"])
        if not n:
            raise PlanError("target_not_found", f"no cylindrical face r={o['cylinder']['r']} on the required axis")
        return n
    key = "inside" if "inside" in o else "outside"
    api.append("OCP.BRepClass3d_SolidClassifier")
    state, want = point_state(shape), 1 if key == "inside" else -1
    wrong = [p for p in o[key] if state(p) != want]
    if wrong:
        raise PlanError("target_not_found", f"probes {wrong} are not {key} the material")
    return len(o[key])
