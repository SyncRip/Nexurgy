"""The coil solid on plain protocol data (R1 §2.5, §7; moved from ``app/cad/coil_occ.py``). OCP + stdlib only.

The centre line is exact: the protocol ``centre`` (a degree-2 B-spline in the turn parameter t whose poles are
(angle u [rad], height v [mm]) on the cylinder of radius R) drawn on that cylinder and made 3D; the section wire,
placed normal to it at its start, is swept in the Frenet frame (``BRepOffsetAPI_MakePipeShell``); a ground coil is
kept inside its slab. The law itself (pitch, turns, ends, section frame) is computed by the planner
(``app.cad.coil.CoilLaw``); the kernel and the requirement checker reach this module through ``app.cad.coil_occ``.
"""

from __future__ import annotations

from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeWire
from OCP.BRepLib import BRepLib
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakePipeShell
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.Geom import Geom_CylindricalSurface
from OCP.Geom2d import Geom2d_BSplineCurve
from OCP.gp import gp_Ax2, gp_Circ, gp_Pnt, gp_Pnt2d
from OCP.TColgp import TColgp_Array1OfPnt2d
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopoDS import TopoDS_Shape, TopoDS_Wire

from cad_engines.ocp import direction, frame, name, point, wire
from cad_engines.ocp.commit import solids
from cad_engines.protocol import fail


def centre_curve(centre: dict) -> Geom2d_BSplineCurve:
    """The protocol ``centre`` ({degree, poles [[u, v], ...], knots, mults}, non-rational) as a 2D B-spline."""
    n, k = len(centre["poles"]), len(centre["knots"])
    poles, knots, mults = TColgp_Array1OfPnt2d(1, n), TColStd_Array1OfReal(1, k), TColStd_Array1OfInteger(1, k)
    for i, (u, v) in enumerate(centre["poles"], 1):
        poles.SetValue(i, gp_Pnt2d(float(u), float(v)))
    for i, (t, m) in enumerate(zip(centre["knots"], centre["mults"]), 1):
        knots.SetValue(i, float(t))
        mults.SetValue(i, int(m))
    return Geom2d_BSplineCurve(poles, knots, mults, int(centre["degree"]))


def section_wire(section: dict, api: list[str] | None = None) -> TopoDS_Wire:
    """The protocol coil ``section`` ({plane, loop}) as its wire. A circle or polygon (the planner's round / rect
    sections) is placed straight from the plane's numbers: points origin + u * xdir + v * (normal x xdir), the circle
    on ``gp_Ax2(centre, normal, xdir)``; through a ``gp_Ax3`` the start frame is re-orthogonalised and the section
    moves by rounding, which the pipe's approximation (the coil's bytes) depends on. Other loops: the plane's wire."""
    api = [] if api is None else api
    pl, loop = section["plane"], section["loop"]
    (kind, v), = loop.items()
    if kind not in ("circle", "polygon"):
        return wire(frame(pl), loop, api)
    o, n, x = ([float(c) for c in pl[k]] for k in ("origin", "normal", "xdir"))
    y = (n[1] * x[2] - n[2] * x[1], n[2] * x[0] - n[0] * x[2], n[0] * x[1] - n[1] * x[0])

    def at(p) -> gp_Pnt:
        return point([o[k] + float(p[0]) * x[k] + float(p[1]) * y[k] for k in range(3)])

    if kind == "circle":
        api.append(name(gp_Circ))
        circ = gp_Circ(gp_Ax2(at(v["c"]), direction(n), direction(x)), float(v["r"]))
        return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(circ).Edge()).Wire()
    poly = BRepBuilderAPI_MakePolygon()
    for p in v:
        poly.Add(at(p))
    poly.Close()
    api.append(name(BRepBuilderAPI_MakePolygon))
    return poly.Wire()


def coil_solid(plane: dict, radius: float, centre: dict, section: TopoDS_Wire, slab: dict | None,
               api: list[str] | None = None) -> TopoDS_Shape:
    """The coil as one solid: ``centre`` on ``Geom_CylindricalSurface(gp_Ax3(origin, normal, xdir), radius)``,
    ``BRepLib.BuildCurves3d`` (tol 1e-7, C1, max degree 14, max 2000 segments), ``section`` (a closed wire at the
    centre-line start) swept by ``MakePipeShell`` in Frenet mode, ``MakeSolid``; ``slab`` {length, r}: the common
    with the cylinder of radius r, 0 <= height <= length on ``plane``. Not one solid -> ``coil_failed``."""
    api = [] if api is None else api
    ax = frame(plane)
    surf = Geom_CylindricalSurface(ax, float(radius))
    edge = BRepBuilderAPI_MakeEdge(centre_curve(centre), surf).Edge()
    if not BRepLib.BuildCurves3d_s(edge, 1e-7, MaxSegment=2000):
        raise fail("coil_failed", "the coil centre line could not be built")
    pipe = BRepOffsetAPI_MakePipeShell(BRepBuilderAPI_MakeWire(edge).Wire())
    pipe.SetMode(True)  # Frenet: the section keeps its place relative to the axis along the helix
    pipe.Add(section, False, False)
    pipe.Build()
    if not pipe.IsDone() or not pipe.MakeSolid():
        raise fail("coil_failed", "the coil sweep did not close into a solid")
    api += [name(Geom2d_BSplineCurve), name(Geom_CylindricalSurface), name(BRepBuilderAPI_MakeEdge),
            "OCP.BRepLib.BuildCurves3d_s", name(BRepOffsetAPI_MakePipeShell)]
    shape = pipe.Shape()
    if slab is not None:
        ax2 = gp_Ax2(point(plane["origin"]), direction(plane["normal"]), direction(plane["xdir"]))
        cyl = BRepPrimAPI_MakeCylinder(ax2, float(slab["r"]), float(slab["length"])).Shape()
        common = BRepAlgoAPI_Common(shape, cyl)
        common.Build()
        if not common.IsDone():
            raise fail("coil_failed", "grinding the coil ends failed")
        shape = common.Shape()
        api += [name(BRepPrimAPI_MakeCylinder), name(BRepAlgoAPI_Common)]
    found = solids(shape)
    if len(found) != 1:
        raise fail("coil_failed", f"the coil gives {len(found)} solids instead of one")
    return found[0]
