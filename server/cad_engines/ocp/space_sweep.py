"""The space sweep on plain protocol data (R1 §2.4, §7; moved from ``app/cad/space_sweep_occ.py``). OCP + stdlib only.

The path is exact: a line or a ``Geom_BSplineCurve`` per protocol curve, except a one-span clamped B-spline on [0, 1]
(how a Bezier arrives), which is that Bezier exactly and is built as the ``Geom_BezierCurve`` the kernel always built for
a Bezier segment (the pipe's approximation depends on the curve's representation, not only its shape).
The section is swept by ``BRepOffsetAPI_MakePipeShell`` with an auxiliary spine in plane mode
(``SetMode(aux, False, BRepFill_NoContact)``): at every path point P OCCT intersects the path's normal plane with the
auxiliary curve in Q and turns the section so that its u axis points along PQ. The caller (the planner's frame law,
or the requirement checker's own frames) supplies the spine as points C(s) + d*x(s) at arc lengths s, so this module
never decides where the section stands. Curvilinear-equivalence mode is not used: it pairs P and Q by the ratio of
arc lengths, which tilts the section out of the normal plane on a curved path.
"""

from __future__ import annotations

from collections.abc import Sequence

from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFill import BRepFill_TypeOfContact
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell
from OCP.Geom import Geom_BezierCurve, Geom_BSplineCurve
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.TColgp import TColgp_Array1OfPnt, TColgp_HArray1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal, TColStd_HArray1OfReal
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopoDS import TopoDS_Edge, TopoDS_Wire

from cad_engines.ocp import name, point
from cad_engines.protocol import fail


def curve_edge(c: dict) -> TopoDS_Edge:
    """A protocol space curve as its exact edge: {"line": [P, Q]} or {"bspline": BSPLINE3} (weights, distinct knots
    and multiplicities as given; one span on [0, 1] is its Bezier: rational when the weights are not all 1)."""
    (kind, v), = c.items()
    if kind == "line":
        return BRepBuilderAPI_MakeEdge(point(v[0]), point(v[1])).Edge()
    n, k = len(v["poles"]), len(v["knots"])
    poles, weights = TColgp_Array1OfPnt(1, n), TColStd_Array1OfReal(1, n)
    knots, mults = TColStd_Array1OfReal(1, k), TColStd_Array1OfInteger(1, k)
    ws = [float(w) for w in v.get("weights") or [1.0] * n]
    for i, (p, w) in enumerate(zip(v["poles"], ws), 1):
        poles.SetValue(i, point(p))
        weights.SetValue(i, w)
    if [float(t) for t in v["knots"]] == [0.0, 1.0] and list(v["mults"]) == [n, n]:  # one span on [0, 1]: a Bezier
        bez = Geom_BezierCurve(poles) if all(w == 1.0 for w in ws) else Geom_BezierCurve(poles, weights)
        return BRepBuilderAPI_MakeEdge(bez).Edge()
    for i, (t, m) in enumerate(zip(v["knots"], v["mults"]), 1):
        knots.SetValue(i, float(t))
        mults.SetValue(i, int(m))
    return BRepBuilderAPI_MakeEdge(Geom_BSplineCurve(poles, weights, knots, mults, int(v["degree"]))).Edge()


def path_wire(curves: Sequence[dict]) -> TopoDS_Wire:
    mk = BRepBuilderAPI_MakeWire()
    for c in curves:
        mk.Add(curve_edge(c))
    if not mk.IsDone():
        raise fail("space_sweep_failed", "the path segments do not join into one wire")
    return mk.Wire()


def aux_wire(params: Sequence[float], points: Sequence[Sequence[float]]) -> TopoDS_Wire:
    """The auxiliary spine: the cubic B-spline through ``points`` at the parameters ``params`` (arc lengths)."""
    pts, par = TColgp_HArray1OfPnt(1, len(points)), TColStd_HArray1OfReal(1, len(points))
    for i, (s, p) in enumerate(zip(params, points), 1):
        pts.SetValue(i, point(p))
        par.SetValue(i, float(s))
    interp = GeomAPI_Interpolate(pts, par, False, 1e-9)
    interp.Perform()
    if not interp.IsDone():
        raise fail("space_sweep_failed", "the auxiliary spine of the frame law could not be interpolated")
    return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(interp.Curve()).Edge()).Wire()


def make_pipe(curves: Sequence[dict], section: TopoDS_Wire, params: Sequence[float], points: Sequence[Sequence[float]],
              api: list[str] | None = None) -> BRepOffsetAPI_MakePipeShell:
    """The built ``BRepOffsetAPI_MakePipeShell`` of ``section`` (a closed wire at the path start, in the frame law's
    start frame) along the exact path of ``curves``, turned by the auxiliary spine through ``points`` at ``params``.
    Its ``Shape()`` is one valid solid; ``Generated`` / ``FirstShape`` / ``LastShape`` name the faces. Failures:
    ``space_sweep_failed``."""
    api = [] if api is None else api
    pipe = BRepOffsetAPI_MakePipeShell(path_wire(curves))
    pipe.SetMode(aux_wire(params, points), False, BRepFill_TypeOfContact.BRepFill_NoContact)
    pipe.Add(section, False, False)
    pipe.Build()
    api += [name(Geom_BSplineCurve), name(GeomAPI_Interpolate), name(BRepBuilderAPI_MakeWire),
            name(BRepOffsetAPI_MakePipeShell)]
    if not pipe.IsDone():
        raise fail("space_sweep_failed", "OCCT could not sweep the section along the path")
    if not pipe.MakeSolid():
        raise fail("space_sweep_failed", "the swept surface does not close into a solid")
    shape = pipe.Shape()
    if shape.ShapeType() != TopAbs_SOLID or not BRepCheck_Analyzer(shape).IsValid():
        raise fail("space_sweep_failed", "the sweep does not give one valid solid")
    return pipe
