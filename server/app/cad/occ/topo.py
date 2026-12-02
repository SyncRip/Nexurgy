"""Topology of plain OCP shapes: the boundary helper, sub-shape listing, geometry type and per-entity reads.

:func:`shape_of` is the one boundary helper: it unwraps a build123d object (``.wrapped``; callers still hand some over
during the transition) and downcasts to the shape's own ``TopoDS_*`` type, so its result goes straight into OCP
calls that need a ``TopoDS_Face`` / ``TopoDS_Edge``. Every other function here applies it to its shape arguments.

Sub-shape lists (:func:`subshapes`, :func:`faces`, :func:`edges`, ...) are build123d's ``faces()`` / ``edges()``:
``TopExp_Explorer`` order, each sub-shape once (``IsSame``: same TShape and location) at its first position, with the
orientation of its last occurrence (an edge of a solid is met once per face; build123d keeps the last). So face and
edge indices are the ``mesh_json`` ids, and edge end points come out as the ported code saw them. :func:`edges`
leaves out degenerated edges, as build123d does. :func:`key` is a dict key with ``IsSame`` semantics.

:func:`geom_type` is the ``GeomAbs_*`` curve type of an edge or surface type of a face (``BRepAdaptor_*``);
:func:`geom_name` the build123d ``GeomType`` name of it (``LINE``, ``CIRCLE``, ``PLANE``, ``CYLINDER``, ...). Compare
an edge's type with curve values and a face's with surface values only: OCP enums of different types compare by number
(``GeomAbs_Circle == GeomAbs_Cylinder``).

Per-entity reads follow build123d: :func:`start_point` / :func:`end_point` respect the edge's orientation,
:func:`point_at` is at a fraction of the arc length from the start (``position_at``), :func:`midpoint` at half of it
(an edge's ``center()``), :func:`uv_point` at normalised (u, v) of the face's parameter box (``position_at``),
:func:`normal_at` the unit outward normal at the projection of a point (or the parameter box centre),
:func:`face_center` the face's ``center()`` (centre of mass when planar, else the parameter box centre point).

:func:`split_above` is build123d ``split(Plane(origin, z_dir=normal), keep=Keep.TOP)``: the pieces of a split by
the plane whose centre lies on its +normal side.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import (GeomAbs_BezierCurve, GeomAbs_BezierSurface, GeomAbs_BSplineCurve, GeomAbs_BSplineSurface,
                         GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Ellipse, GeomAbs_Hyperbola,
                         GeomAbs_Line, GeomAbs_OffsetCurve, GeomAbs_OffsetSurface, GeomAbs_OtherCurve,
                         GeomAbs_OtherSurface, GeomAbs_Parabola, GeomAbs_Plane, GeomAbs_Sphere,
                         GeomAbs_SurfaceOfExtrusion, GeomAbs_SurfaceOfRevolution, GeomAbs_Torus)
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomLib import GeomLib_IsPlanarSurface
from OCP.gp import gp_Pln, gp_Pnt, gp_Trsf, gp_Vec
from OCP.TopAbs import (TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_SHELL,
                        TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Iterator, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_ListOfShape

from cad_engines.history import _Same
from cad_engines.query import free_faces  # noqa: F401  (re-exported: the one implementation)

from . import vec as v

_CAST = {TopAbs_VERTEX: TopoDS.Vertex_s, TopAbs_EDGE: TopoDS.Edge_s, TopAbs_WIRE: TopoDS.Wire_s,
         TopAbs_FACE: TopoDS.Face_s, TopAbs_SHELL: TopoDS.Shell_s, TopAbs_SOLID: TopoDS.Solid_s,
         TopAbs_COMPSOLID: TopoDS.CompSolid_s, TopAbs_COMPOUND: TopoDS.Compound_s}
#: GeomAbs curve / surface type -> build123d GeomType name (two tables: OCP enums of different types with the same
#: number compare equal, GeomAbs_Line == GeomAbs_Plane).
_CURVES = {GeomAbs_Line: "LINE", GeomAbs_Circle: "CIRCLE", GeomAbs_Ellipse: "ELLIPSE", GeomAbs_Hyperbola: "HYPERBOLA",
           GeomAbs_Parabola: "PARABOLA", GeomAbs_BezierCurve: "BEZIER", GeomAbs_BSplineCurve: "BSPLINE",
           GeomAbs_OffsetCurve: "OFFSET", GeomAbs_OtherCurve: "OTHER"}
_SURFACES = {GeomAbs_Plane: "PLANE", GeomAbs_Cylinder: "CYLINDER", GeomAbs_Cone: "CONE", GeomAbs_Sphere: "SPHERE",
             GeomAbs_Torus: "TORUS", GeomAbs_BezierSurface: "BEZIER", GeomAbs_BSplineSurface: "BSPLINE",
             GeomAbs_SurfaceOfRevolution: "REVOLUTION", GeomAbs_SurfaceOfExtrusion: "EXTRUSION",
             GeomAbs_OffsetSurface: "OFFSET", GeomAbs_OtherSurface: "OTHER"}
#: build123d's TOLERANCE (planarity test, rebuilt projected edges).
TOLERANCE = 1e-6


def downcast(shape: TopoDS_Shape) -> TopoDS_Shape:
    """``shape`` as its own ``TopoDS_*`` type (same TShape, location and orientation)."""
    return _CAST[shape.ShapeType()](shape)


def shape_of(shape: Any) -> TopoDS_Shape:
    """The plain OCP shape of ``shape`` (a ``TopoDS_*`` object, or a build123d object's ``.wrapped``), downcast."""
    return downcast(getattr(shape, "wrapped", shape))


def key(shape: Any) -> Any:
    """Dict key of a (sub-)shape with ``IsSame`` semantics (any orientation)."""
    return _Same(shape_of(shape))


def subshapes(shape: Any, kind: Any) -> list[TopoDS_Shape]:
    """The sub-shapes of ``kind`` (``TopAbs_*``) in build123d's listing (see the module doc), downcast."""
    out: dict[Any, TopoDS_Shape] = {}
    exp = TopExp_Explorer(shape_of(shape), kind)
    while exp.More():
        item = exp.Current()
        out[_Same(item)] = item
        exp.Next()
    return [downcast(s) for s in out.values()]


def vertices(shape: Any) -> list[Any]:
    return subshapes(shape, TopAbs_VERTEX)


def edges(shape: Any) -> list[Any]:
    """The edges without the degenerated ones (build123d ``edges()``)."""
    return [e for e in subshapes(shape, TopAbs_EDGE) if not BRep_Tool.Degenerated_s(e)]


def wires(shape: Any) -> list[Any]:
    return subshapes(shape, TopAbs_WIRE)


def faces(shape: Any) -> list[Any]:
    return subshapes(shape, TopAbs_FACE)


def shells(shape: Any) -> list[Any]:
    return subshapes(shape, TopAbs_SHELL)


def solids(shape: Any) -> list[Any]:
    return subshapes(shape, TopAbs_SOLID)


def compound(shapes: Sequence[Any]) -> TopoDS_Compound:
    """A compound of ``shapes`` (build123d ``Compound(shapes)``)."""
    out, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(out)
    for s in shapes:
        builder.Add(out, shape_of(s))
    return out


def top_level(shape: Any) -> list[TopoDS_Shape]:
    """The shapes a compound holds, nested compounds opened (build123d ``get_top_level_shapes``); a non-compound
    is its own single entry."""
    s = shape_of(shape)
    if s.ShapeType() != TopAbs_COMPOUND:
        return [s]
    out: list[TopoDS_Shape] = []
    it = TopoDS_Iterator(s)
    while it.More():
        out.extend(top_level(it.Value()))
        it.Next()
    return out


def moved(shape: Any, trsf: gp_Trsf) -> TopoDS_Shape:
    """``shape`` moved by ``trsf`` (a new handle on the same geometry; build123d ``moved(Location(trsf))``)."""
    return downcast(shape_of(shape).Moved(TopLoc_Location(trsf)))


def is_valid(shape: Any) -> bool:
    return bool(BRepCheck_Analyzer(shape_of(shape)).IsValid())


def geom_type(shape: Any) -> Any:
    """``GeomAbs_*`` curve type of an edge, surface type of a face; None for other shapes."""
    s = shape_of(shape)
    if s.ShapeType() == TopAbs_EDGE:
        return BRepAdaptor_Curve(s).GetType()
    if s.ShapeType() == TopAbs_FACE:
        return BRepAdaptor_Surface(s).GetType()
    return None


def geom_name(shape: Any) -> str:
    """build123d ``geom_type.name`` of an edge or face (``OTHER`` for any other shape)."""
    s = shape_of(shape)
    if s.ShapeType() == TopAbs_EDGE:
        return _CURVES[BRepAdaptor_Curve(s).GetType()]
    if s.ShapeType() == TopAbs_FACE:
        return _SURFACES[BRepAdaptor_Surface(s).GetType()]
    return "OTHER"


def seam_edges(shape: Any) -> list[Any]:
    """Edges that border one face only, or the same face twice (cylinder / cone seams)."""
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape_of(shape), TopAbs_EDGE, TopAbs_FACE, emap)
    out = []
    for i in range(1, emap.Extent() + 1):
        owners = emap.FindFromIndex(i)  # iterating the OCP list is slow; First / Last suffice
        if owners.Size() == 1 or (owners.Size() == 2 and owners.First().IsSame(owners.Last())):
            out.append(TopoDS.Edge_s(emap.FindKey(i)))
    return out


# --------------------------------------------------------------------------- #
# Edges
# --------------------------------------------------------------------------- #


def _forward(edge: Any) -> bool:
    return edge.Orientation() == TopAbs_FORWARD


def vertex_point(vertex: Any) -> v.P3:
    return v.vec(BRep_Tool.Pnt_s(shape_of(vertex)))


def start_point(edge: Any) -> v.P3:
    e = shape_of(edge)
    c = BRepAdaptor_Curve(e)
    return v.vec(c.Value(c.FirstParameter() if _forward(e) else c.LastParameter()))


def end_point(edge: Any) -> v.P3:
    e = shape_of(edge)
    c = BRepAdaptor_Curve(e)
    return v.vec(c.Value(c.LastParameter() if _forward(e) else c.FirstParameter()))


def point_at(edge: Any, fraction: float) -> v.P3:
    """The point at ``fraction`` of the edge's arc length from its start (orientation respected)."""
    e = shape_of(edge)
    c = BRepAdaptor_Curve(e)
    t = fraction if _forward(e) else 1.0 - fraction
    return v.vec(c.Value(GCPnts_AbscissaPoint(c, GCPnts_AbscissaPoint.Length_s(c) * t, c.FirstParameter()).Parameter()))


def midpoint(edge: Any) -> v.P3:
    """build123d ``Edge.center()``: the arc-length midpoint."""
    return point_at(edge, 0.5)


def is_closed(edge: Any) -> bool:
    return bool(BRep_Tool.IsClosed_s(shape_of(edge)))


def radius(edge: Any) -> float:
    """Radius of a circular edge (``ValueError`` otherwise)."""
    c = BRepAdaptor_Curve(shape_of(edge))
    if c.GetType() != GeomAbs_Circle:
        raise ValueError("the edge is not a circle")
    return c.Circle().Radius()


def arc_center(edge: Any) -> v.P3:
    """Centre of a circular or elliptical edge (``ValueError`` otherwise)."""
    c = BRepAdaptor_Curve(shape_of(edge))
    if c.GetType() == GeomAbs_Circle:
        return v.vec(c.Circle().Position().Location())
    if c.GetType() == GeomAbs_Ellipse:
        return v.vec(c.Ellipse().Position().Location())
    raise ValueError("the edge has no arc centre")


# --------------------------------------------------------------------------- #
# Faces
# --------------------------------------------------------------------------- #


def _uv(face: Any, u: float, v_: float) -> tuple[float, float]:
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    return u0 + u * (u1 - u0), v0 + v_ * (v1 - v0)


def _point_normal(face: Any, u: float, v_: float) -> tuple[gp_Pnt, gp_Vec]:
    p, n = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal(u, v_, p, n)
    return p, n


def uv_point(face: Any, u: float, v_: float) -> v.P3:
    """The point at normalised (u, v) of the face's parameter box."""
    f = shape_of(face)
    return v.vec(_point_normal(f, *_uv(f, u, v_))[0])


def normal_at(face: Any, point: Sequence[float] | None = None) -> v.P3:
    """Unit outward normal at the projection of ``point`` onto the face's surface, or at the parameter box centre."""
    f = shape_of(face)
    if point is None:
        u, v_ = _uv(f, 0.5, 0.5)
    else:
        u, v_ = GeomAPI_ProjectPointOnSurf(v.pnt(point), BRep_Tool.Surface_s(f)).LowerDistanceParameters()
    return v.unit(v.vec(_point_normal(f, u, v_)[1]))


def is_planar(face: Any) -> bool:
    return bool(GeomLib_IsPlanarSurface(BRep_Tool.Surface_s(shape_of(face)), TOLERANCE).IsPlanar())


def face_center(face: Any) -> v.P3:
    """build123d ``Face.center()``: centre of mass of a planar face, else the point at the parameter box centre."""
    from .props import center

    f = shape_of(face)
    return center(f) if is_planar(f) else uv_point(f, 0.5, 0.5)


def outer_wire(face: Any) -> Any:
    return BRepTools.OuterWire_s(shape_of(face))


def inner_wires(face: Any) -> list[Any]:
    outer = outer_wire(face)
    return [w for w in wires(face) if not w.IsSame(outer)]


# --------------------------------------------------------------------------- #
# Split
# --------------------------------------------------------------------------- #


def split_above(shape: Any, origin: Sequence[float], normal: Sequence[float]) -> list[TopoDS_Shape]:
    """The pieces of ``shape`` split by the plane through ``origin`` with ``normal`` whose centre lies on the +normal
    side (build123d ``split(Plane(origin, z_dir=normal), keep=Keep.TOP)`` as a list; empty when none)."""
    from .props import center

    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(shape_of(shape))
    tools.Append(BRepBuilderAPI_MakeFace(gp_Pln(v.ax3(origin, normal))).Face())
    splitter = BRepAlgoAPI_Splitter()
    splitter.SetArguments(args)
    splitter.SetTools(tools)
    splitter.SetRunParallel(True)
    splitter.Build()
    n = v.unit(normal)
    o = v.vec(origin)
    return [p for p in top_level(splitter.Shape()) if v.dot(center(p) - o, n) >= 0]
