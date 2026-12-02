"""Straight edges between two planar faces, for H2 feature repair (``cad_engines/heal.py``; research R4 6, P-1 / S9).

:func:`corner` reads such an edge's frame: its ends, direction, the in-face directions pointing away from it into each
face, the opening angle between the faces and whether the edge is convex. On that frame:

* :func:`limit` (pre-check P-1): the largest fillet radius / chamfer distance the adjacent faces hold. A blend of
  value v sets back ``v * f`` on each face (fillet: f = 1 / tan(angle / 2), chamfer: f = 1); the room on a face is its
  extent from the edge, measured over the coplanar faces it continues into (a face only split by an earlier op is one
  face here), and two selected parallel edges facing each other on one face share the distance between them.
* :func:`tool` (strategy S9 constructive): the material a convex blend removes, for an edge that ends on faces square
  to it and meets no other selected edge: the prism of the polygon (edge, setback points, axis) minus the round's
  cylinder, or the chamfer's triangle prism. Cut out of the part, it is the blend with exactly the requested value.

OCP + stdlib only.
"""

from __future__ import annotations

import math
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
from OCP.gp import gp_Ax2, gp_Ax3, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_VERTEX
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

from cad_engines import history
from cad_engines.protocol import ANCHOR_TOL

EPS = 1e-3  # mm: probe offset from an edge into its faces / the material, beyond the local tolerances
PARALLEL = 1e-9  # 1 - |cos| below which two directions are parallel


def ancestors(shape: Any, kind: Any, of: Any) -> TopTools_IndexedDataMapOfShapeListOfShape:
    """Each sub-shape of ``kind`` mapped to its ancestors of kind ``of`` (TopExp::MapShapesAndAncestors)."""
    found = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, kind, of, found)
    return found


def _unique(shapes: Any) -> list:
    out: list = []
    for s in history._listed(shapes):
        if not any(s.IsSame(x) for x in out):
            out.append(s)
    return out


def _plane(face: Any):
    s = BRepAdaptor_Surface(TopoDS.Face_s(face))
    return s.Plane() if s.GetType() == GeomAbs_Plane else None


def _xyz(p: gp_Pnt) -> tuple[float, float, float]:
    return p.X(), p.Y(), p.Z()


def corner(shape: Any, edge: Any, faces: TopTools_IndexedDataMapOfShapeListOfShape) -> dict | None:
    """The frame of a straight edge between two planar faces of the solid ``shape`` (``faces``: edge -> faces map):
    ``p0`` / ``p1`` (ends), ``t`` (unit p0 -> p1), ``length``, ``sides`` [(face, w)] with w the unit direction in
    the face, perpendicular to the edge, pointing into the face; ``angle`` between the two w (rad, the faces' opening
    angle on the material side for a convex edge) and ``convex``. None for any other edge."""
    edge = TopoDS.Edge_s(edge)
    curve = BRepAdaptor_Curve(edge)
    if curve.GetType() != GeomAbs_Line or not faces.Contains(edge):
        return None
    fs = _unique(faces.FindFromKey(edge))
    planes = [_plane(f) for f in fs]
    if len(fs) != 2 or any(p is None for p in planes):
        return None
    a, b = curve.FirstParameter(), curve.LastParameter()
    p0, p1, mid = curve.Value(a), curve.Value(b), curve.Value((a + b) / 2)
    length = p0.Distance(p1)
    if length <= ANCHOR_TOL:
        return None
    t = gp_Vec(p0, p1).Normalized()
    eps = EPS + 2 * max(BRep_Tool.Tolerance_s(edge), *(BRep_Tool.Tolerance_s(TopoDS.Face_s(f)) for f in fs))
    sides = []
    for f, pl in zip(fs, planes):
        w = gp_Vec(pl.Axis().Direction()).Crossed(t).Normalized()
        if history.face_distance(_xyz(mid.Translated(w.Multiplied(eps))), f, 1e-9) > eps / 2:
            w.Reverse()
        sides.append((f, w))
    inside = mid.Translated(sides[0][1].Added(sides[1][1]).Multiplied(eps))
    convex = BRepClass3d_SolidClassifier(shape, inside, 1e-9).State() == TopAbs_IN
    return {"p0": p0, "p1": p1, "t": t, "length": length, "sides": sides, "convex": convex,
            "angle": sides[0][1].Angle(sides[1][1])}


def setback(c: dict, kind: str) -> float:
    """Setback per unit value on each face: fillet 1 / tan(angle / 2), chamfer 1 (equal distance)."""
    return 1.0 if kind == "chamfer" else 1.0 / math.tan(c["angle"] / 2)


class _Regions:
    """Faces grouped into regions of coplanar faces joined by edges (a face split by an earlier op is one region)."""

    def __init__(self, shape: Any, faces: TopTools_IndexedDataMapOfShapeListOfShape):
        self.faces, self.index, self.regions = faces, TopTools_IndexedMapOfShape(), []
        TopExp.MapShapes_s(shape, TopAbs_FACE, self.index)
        self.of: dict[int, int] = {}

    def __call__(self, face: Any) -> tuple[int, Any]:
        """(region id, compound of its faces) of a planar face."""
        i = self.index.FindIndex(face)
        if i not in self.of:
            pl, members, todo = _plane(face), [], [face]
            n, rid = gp_Vec(pl.Axis().Direction()), len(self.regions)
            while todo:
                f = todo.pop()
                j = self.index.FindIndex(f)
                if j in self.of:
                    continue
                self.of[j] = rid
                members.append(f)
                ex = TopExp_Explorer(f, TopAbs_EDGE)
                while ex.More():
                    for g in history._listed(self.faces.FindFromKey(ex.Current())):
                        q = _plane(g)
                        if self.index.FindIndex(g) not in self.of and q is not None \
                                and abs(abs(n.Dot(gp_Vec(q.Axis().Direction()))) - 1) <= PARALLEL \
                                and pl.Distance(q.Location()) <= ANCHOR_TOL:
                            todo.append(g)
                    ex.Next()
            comp, builder = TopoDS_Compound(), BRep_Builder()
            builder.MakeCompound(comp)
            for f in members:
                builder.Add(comp, f)
            self.regions.append(comp)
        rid = self.of[i]
        return rid, self.regions[rid]


def _extent(region: Any, origin: gp_Pnt, w: gp_Vec, t: gp_Vec) -> float:
    """max over the region of (x - origin) . w, exact (optimal box in the frame whose X axis is w)."""
    trsf = gp_Trsf()
    trsf.SetTransformation(gp_Ax3(origin, gp_Dir(t.XYZ()), gp_Dir(w.XYZ())))
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(region.Moved(TopLoc_Location(trsf)), box, False, False)
    return box.Get()[3]


def limit(shape: Any, edges: list, kind: str) -> float | None:
    """The largest value of a ``kind`` ("fillet" / "chamfer") on ``edges`` that the faces beside them hold, or None
    when no selected edge is a straight edge between two planar faces at an angle below 180 degrees."""
    faces = ancestors(shape, TopAbs_EDGE, TopAbs_FACE)
    region = _Regions(shape, faces)
    corners = [c for c in (corner(shape, e, faces) for e in edges)
               if c is not None and c["angle"] < math.pi - 1e-6]
    bounds = []
    for i, c in enumerate(corners):
        f = setback(c, kind)
        for face, w in c["sides"]:
            rid, comp = region(face)
            bounds.append(_extent(comp, c["p0"], w, c["t"]) / f)
            for c2 in corners[i + 1:]:  # a parallel selected edge across the same face shares its width
                for face2, w2 in c2["sides"]:
                    gap = gp_Vec(c["p0"], c2["p0"]).Dot(w)
                    if region(face2)[0] != rid or w.Dot(w2) > -1 + PARALLEL or gap <= ANCHOR_TOL:
                        continue
                    s0, s1 = sorted(gp_Vec(c["p0"], p).Dot(c["t"]) for p in (c2["p0"], c2["p1"]))
                    if min(s1, c["length"]) - max(s0, 0.0) > ANCHOR_TOL:
                        bounds.append(gap / (f + setback(c2, kind)))
    return min(bounds) if bounds else None


def tool(shape: Any, edge: Any, selected: list, kind: str, value: float,
         faces: TopTools_IndexedDataMapOfShapeListOfShape) -> Any:
    """The solid a convex ``kind`` of ``value`` on ``edge`` removes from ``shape``; raises ValueError (why) when the
    construction does not apply to this edge."""
    c = corner(shape, edge, faces)
    if c is None:
        raise ValueError("the edge is not a straight edge between two planar faces")
    if not c["convex"]:
        raise ValueError("the edge is concave")
    ends = [TopExp.FirstVertex_s(TopoDS.Edge_s(edge)), TopExp.LastVertex_s(TopoDS.Edge_s(edge))]
    for other in selected:
        if not other.IsSame(edge) and any(v.IsSame(u) for v in ends for u in (
                TopExp.FirstVertex_s(TopoDS.Edge_s(other)), TopExp.LastVertex_s(TopoDS.Edge_s(other)))):
            raise ValueError("another selected edge meets it at a vertex")
    at_vertex = ancestors(shape, TopAbs_VERTEX, TopAbs_FACE)
    sides = [f for f, _ in c["sides"]]  # every other face at an end must be a plane square to the edge
    for v in ends:
        for f in _unique(at_vertex.FindFromKey(v)):
            if any(f.IsSame(s) for s in sides):
                continue
            pl = _plane(f)
            if pl is None or abs(abs(gp_Vec(pl.Axis().Direction()).Dot(c["t"])) - 1) > PARALLEL:
                raise ValueError("the edge does not end on faces square to it")
    (_, w1), (_, w2) = c["sides"]
    p0, s = c["p0"], value * setback(c, kind)
    pts = [p0, p0.Translated(w1.Multiplied(s)), p0.Translated(w2.Multiplied(s))]
    axis = None
    if kind == "fillet":
        axis = p0.Translated(w1.Added(w2).Normalized().Multiplied(value / math.sin(c["angle"] / 2)))
        pts.insert(2, axis)
    poly = BRepBuilderAPI_MakePolygon()
    for p in pts:
        poly.Add(p)
    poly.Close()
    prism = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(poly.Wire(), True).Face(),
                                  c["t"].Multiplied(c["length"])).Shape()
    if axis is None:
        return prism
    cyl = BRepPrimAPI_MakeCylinder(gp_Ax2(axis, gp_Dir(c["t"].XYZ())), value, c["length"]).Shape()
    cut = BRepAlgoAPI_Cut(prism, cyl)
    if not cut.IsDone():
        raise ValueError("the round's tool could not be built")
    return cut.Shape()
