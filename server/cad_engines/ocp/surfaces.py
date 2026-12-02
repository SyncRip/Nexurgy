"""Surface ops of the ``ocp`` route (child 11-05-surface-body-lifecycle; protocol.py "Surface ops"): faces and open
shells as bodies, sewing, face removal and thickening. OCP + stdlib only.

Shapes (face, surface_extrude, surface_revolve, surface_loft, fill) return the new faces; ``run.Build`` makes them the
body (mode new) or joins them to it as one compound (mode add). Edits (sew, remove_faces, thicken) return the body's
new shape with the maker's history where OCCT keeps one. Nothing here caps, thickens or closes a surface on its own:
only ``sew`` with ``solidify`` and ``thicken`` make solids, and each says so in its op.
"""

from __future__ import annotations

import math
from typing import Any

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeVertex, BRepBuilderAPI_Sewing
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepFill import BRepFill_Filling
from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.Geom import Geom_TrimmedCurve
from OCP.GeomAbs import GeomAbs_Arc, GeomAbs_C0, GeomAbs_G1, GeomAbs_Intersection
from OCP.GeomConvert import GeomConvert
from OCP.GeomFill import GeomFill_BSplineCurves, GeomFill_StretchStyle
from OCP.gp import gp_Ax1, gp_Ax3, gp_Cone, gp_Cylinder, gp_Sphere, gp_Vec
from OCP.Precision import Precision
from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
from OCP.ShapeFix import ShapeFix_Solid
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

from cad_engines import history, query
from cad_engines.ocp import Made, direction, frame, lofts, name, point, wire
from cad_engines.ocp import face as sketch_face
from cad_engines.ocp.commit import solids, valid, volume
from cad_engines.ocp.shell import OFFSET_TOL
from cad_engines.ocp.space_sweep import curve_edge
from cad_engines.protocol import FILL_G0_TOL, FILL_G1_TOL, MIN_VOLUME, fail

JOIN = {"arc": GeomAbs_Arc, "intersection": GeomAbs_Intersection}


def _checked(shape: TopoDS_Shape, code: str, what: str) -> TopoDS_Shape:
    if shape.IsNull() or not history.faces_of(shape) or not valid(shape):
        raise fail(code, f"{what} gives no valid face")
    return shape


# Shapes.


def face(o: dict, body: Any, api: list[str]) -> Made:
    """``face``: the planar sketch face of ``profile`` on ``plane`` (prism's face), or an analytic ``patch``."""
    if "profile" in o:
        return Made(sketch_face(frame(o["plane"]), o["profile"], api))
    p = o["patch"]
    ax, r, kind = frame(p["plane"]), float(p["r"]), p["kind"]
    u0, u1 = (math.radians(a) for a in p["angles"])
    v0, v1 = (float(v) for v in p["span"])
    if kind == "cylinder":
        surface = gp_Cylinder(ax, r)
    elif kind == "cone":  # OCCT's v runs along the generator: height / cos(half angle)
        ha = math.radians(p["half_angle"])
        surface, v0, v1 = gp_Cone(ax, ha, r), v0 / math.cos(ha), v1 / math.cos(ha)
    else:
        surface, v0, v1 = gp_Sphere(ax, r), math.radians(v0), math.radians(v1)
    mk = BRepBuilderAPI_MakeFace(surface, u0, u1, v0, v1)
    if not mk.IsDone():
        raise fail("face_failed", f"the {kind} patch could not be built")
    api.append(name(BRepBuilderAPI_MakeFace))
    return Made(_checked(mk.Face(), "face_failed", f"the {kind} patch"))


def surface_extrude(o: dict, body: Any, api: list[str]) -> Made:
    """``surface_extrude``: BRepPrimAPI_MakePrism of the wire (not a face): the open shell, no caps."""
    ax = frame(o["plane"])
    w = wire(ax, o["wire"], api)
    try:
        shape = BRepPrimAPI_MakePrism(w, gp_Vec(ax.Direction()).Multiplied(float(o["height"]))).Shape()
    except Exception as exc:  # OCP maps OCCT failures to plain exceptions
        raise fail("surface_failed", f"the surface extrude failed: {type(exc).__name__}: {exc}") from exc
    api.append(name(BRepPrimAPI_MakePrism))
    return Made(_checked(shape, "surface_failed", "the surface extrude"))


def surface_revolve(o: dict, body: Any, api: list[str]) -> Made:
    """``surface_revolve``: the wire on revolve's (u axial, v radial) frame, BRepPrimAPI_MakeRevol: no caps."""
    origin, d, radial = point(o["axis"]["origin"]), direction(o["axis"]["dir"]), direction(o["radial"])
    w = wire(gp_Ax3(origin, d.Crossed(radial), d), o["wire"], api)
    angle, axis = float(o["angle"]), gp_Ax1(origin, d)
    try:
        mk = BRepPrimAPI_MakeRevol(w, axis) if angle >= 360 else BRepPrimAPI_MakeRevol(w, axis, math.radians(angle))
        shape = mk.Shape()
    except Exception as exc:
        raise fail("surface_failed", f"the surface revolve failed: {type(exc).__name__}: {exc}") from exc
    api.append(name(BRepPrimAPI_MakeRevol))
    return Made(_checked(shape, "surface_failed", "the surface revolve"))


def surface_loft(o: dict, body: Any, api: list[str]) -> Made:
    """``surface_loft``: the loft builders without caps (``lofts``: default, ordered, bounded_c1)."""
    if o.get("interpolation") == "bounded_c1":
        return lofts.bounded_c1(o, api, solid=False)
    if o.get("pairing") == "ordered":
        return lofts.ordered(o, api, solid=False)
    return Made(lofts.thru_sections(o, api, solid=False))


def _probes(edge: TopoDS_Shape) -> list[TopoDS_Shape]:
    """5 vertices evenly spaced in parameter along ``edge``, its ends included."""
    c = BRepAdaptor_Curve(TopoDS.Edge_s(edge))
    a, b = c.FirstParameter(), c.LastParameter()
    return [BRepBuilderAPI_MakeVertex(c.Value(a + k / 4 * (b - a))).Vertex() for k in range(5)]


def _support(body: Any, curve: TopoDS_Shape, i: int) -> tuple[TopoDS_Shape, TopoDS_Shape]:
    """(edge, face) of ``body`` a G1 boundary curve lies on: a body edge within FILL_G0_TOL of 5 points of the curve,
    a free edge first (its one face), else an edge of one face only; none or several faces: fill_failed."""
    if body is None:
        raise fail("fill_failed", f"boundary {i + 1} is G1 but there is no body to be tangent to")
    probes = _probes(curve)
    owners = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(body, TopAbs_EDGE, TopAbs_FACE, owners)
    found = []
    for k in range(1, owners.Extent() + 1):
        e = owners.FindKey(k)
        if BRep_Tool.Degenerated_s(TopoDS.Edge_s(e)):
            continue
        if all(BRepExtrema_DistShapeShape(e, v).Value() <= FILL_G0_TOL for v in probes):
            faces = TopTools_IndexedMapOfShape()  # IsSame: a seam's face once
            for f in history._listed(owners.FindFromIndex(k)):
                faces.Add(f)
            found.append((faces.Extent(), e, faces.FindKey(1)))
    found.sort(key=lambda t: t[0])
    if not found or found[0][0] != 1:
        raise fail("fill_failed", f"boundary {i + 1} is G1 but lies on no edge of exactly one face of the body",
                   {"boundary": i})
    return found[0][1], found[0][2]


def _coons(edges: list[TopoDS_Shape], api: list[str]) -> tuple[TopoDS_Shape, float]:
    """(face, g0_error) of four G0 curves in chain order: the bilinearly blended Coons patch of their B-splines
    (GeomFill_BSplineCurves, GeomFill_StretchStyle; OCCT's CoonsStyle blends cubically), exact on every curve and,
    for straight sides, the hyperbolic paraboloid through the corners. Ends that meet within the chain tolerance are
    joined at their midpoint first. g0_error: the largest distance of 5 points per curve from the face."""
    curves = []
    for e in edges:
        c = BRepAdaptor_Curve(TopoDS.Edge_s(e))
        curves.append(GeomConvert.CurveToBSplineCurve_s(
            Geom_TrimmedCurve(BRep_Tool.Curve_s(TopoDS.Edge_s(e), 0.0, 0.0), c.FirstParameter(), c.LastParameter())))
    for prev, nxt in zip(curves[-1:] + curves[:-1], curves):
        corner = prev.EndPoint()
        corner.BaryCenter(1.0, nxt.StartPoint(), 1.0)
        prev.SetPole(prev.NbPoles(), corner)
        nxt.SetPole(1, corner)
    try:
        face = BRepBuilderAPI_MakeFace(GeomFill_BSplineCurves(*curves, GeomFill_StretchStyle).Surface(),
                                       Precision.Confusion_s()).Face()
    except Exception as exc:
        raise fail("fill_failed", f"the boundary patch failed: {type(exc).__name__}: {exc}") from exc
    api.append(name(GeomFill_BSplineCurves))
    return face, max(BRepExtrema_DistShapeShape(face, v).Value() for e in edges for v in _probes(e))


def _filling(o: dict, body: Any, api: list[str]) -> tuple[TopoDS_Shape, float, float | None]:
    """(face, g0_error, g1_error or None) of BRepFill_Filling bounded by the curves (G0), a G1 curve on the body edge
    it lies on with that edge's face as support."""
    mk, g1 = BRepFill_Filling(), False
    for i, b in enumerate(o["boundary"]):
        e = curve_edge(b["curve"])
        if b["continuity"] == "G1":
            edge, support = _support(body, e, i)
            mk.Add(TopoDS.Edge_s(edge), TopoDS.Face_s(support), GeomAbs_G1, True)
            g1 = True
        else:
            mk.Add(TopoDS.Edge_s(e), GeomAbs_C0, True)
    try:
        mk.Build()
        done = mk.IsDone()
    except Exception as exc:
        raise fail("fill_failed", f"the boundary fill failed: {type(exc).__name__}: {exc}") from exc
    if not done:
        raise fail("fill_failed", "the boundary fill could not be built through its curves")
    api.append(name(BRepFill_Filling))
    return mk.Face(), mk.G0Error(), mk.G1Error() if g1 else None


def fill(o: dict, body: Any, api: list[str]) -> Made:
    """``fill``: four G0 curves: their exact Coons patch (:func:`_coons`); otherwise (another count, any G1) the
    BRepFill_Filling approximation (:func:`_filling`). Trace g0_error / g1_error, bounded by FILL_G0_TOL /
    FILL_G1_TOL."""
    b = o["boundary"]
    if len(b) == 4 and all(x["continuity"] == "G0" for x in b):
        (face, g0e), g1e = _coons([curve_edge(x["curve"]) for x in b], api), None
    else:
        face, g0e, g1e = _filling(o, body, api)
    errors = {"g0_error": g0e, "g1_error": g1e}
    if g0e > FILL_G0_TOL or (g1e is not None and g1e > FILL_G1_TOL):
        raise fail("fill_failed", f"the fill misses its boundary (G0 {g0e:.3g} mm, G1 {g1e} rad)", errors)
    return Made(_checked(face, "fill_failed", "the boundary fill"), extra=errors)


# Edits.


def _max_tolerance(shape: TopoDS_Shape, kind=None) -> float:
    st = ShapeAnalysis_ShapeTolerance()
    return st.Tolerance(shape, 1) if kind is None else st.Tolerance(shape, 1, kind)


def sew(o: dict, body: Any, api: list[str]) -> Made:
    """``sew``: BRepBuilderAPI_Sewing(tolerance) of every face of the body; ``solidify``: one closed shell made a
    solid (ShapeFix_Solid.SolidFromShell, outward)."""
    mk = BRepBuilderAPI_Sewing(float(o["tolerance"]))
    mk.Add(body)
    mk.Perform()
    api.append(name(BRepBuilderAPI_Sewing))
    out = mk.SewedShape()
    free = len(query.free_edges(out))
    extra = {"faces": len(history.faces_of(out)), "free_edges": free,
             "max_gap": _max_tolerance(out, TopAbs_EDGE) if history.faces_of(out) else 0.0}
    if o["solidify"]:
        shells = query._subs(out, TopAbs_SHELL)
        if len(shells) != 1 or free or len(query.free_faces(out)) != len(history.faces_of(shells[0])):
            raise fail("sew_failed", f"sewing at {o['tolerance']:g} mm leaves {len(shells)} shell(s) and {free} free "
                                     "edge(s): no closed shell to make a solid of", {"free_edges": free,
                                                                                     "shells": len(shells)})
        solid = ShapeFix_Solid().SolidFromShell(TopoDS.Shell_s(shells[0]))
        api.append(name(ShapeFix_Solid))
        if volume(solid) < 0:
            solid.Reverse()
        if not valid(solid) or volume(solid) <= MIN_VOLUME:
            raise fail("sew_failed", "the sewn shell gives no valid solid", {"free_edges": 0, "shells": 1})
        out = solid
    return Made(out, mk.GetContext().History(), extra=extra)


def remove_faces(o: dict, body: Any, api: list[str]) -> Made:
    """``remove_faces``: the body's faces except the FACESEL ones, sewn at the body's largest tolerance."""
    chosen = TopTools_IndexedMapOfShape()
    for f in query.faces(body, o["faces"]):
        chosen.Add(f)
    kept = [f for f in history.faces_of(body) if not chosen.Contains(f)]
    if not kept:
        raise fail("empty_result", "removing the selected faces leaves no face")
    mk = BRepBuilderAPI_Sewing(max(_max_tolerance(body), 1e-7))
    for f in kept:
        mk.Add(f)
    mk.Perform()
    api.append(name(BRepBuilderAPI_Sewing))
    out = mk.SewedShape()
    return Made(_checked(out, "surface_failed", "the kept faces"), mk.GetContext().History(),
                extra={"removed": chosen.Extent()})


def thicken(o: dict, body: Any, api: list[str]) -> Made:
    """``thicken``: the one face or shell of a surface body as a solid (BRepOffset_MakeOffset, skin mode, thickening);
    ``both``: the -t/2 offset of it (BRepOffsetAPI_MakeOffsetShape) thickened by t."""
    if solids(body):
        raise fail("thicken_failed", "thicken takes a surface body (a face or an open shell), not a solid")
    shells, loose = query._subs(body, TopAbs_SHELL), query.free_faces(body)
    if len(shells) > 1 or (not shells and len(loose) != 1) or (shells and len(history.faces_of(shells[0])) != len(loose)):
        raise fail("thicken_failed", "thicken takes one face or one connected shell; sew the faces first")
    src, t, join = shells[0] if shells else loose[0], float(o["thickness"]), JOIN[o["join"]]
    try:
        if o["side"] == "both":
            off = BRepOffsetAPI_MakeOffsetShape()
            off.PerformByJoin(src, -t / 2, OFFSET_TOL, BRepOffset_Skin, False, False, join)
            src = off.Shape()
            api.append(name(BRepOffsetAPI_MakeOffsetShape))
        mk = BRepOffset_MakeOffset()
        mk.Initialize(src, t if o["side"] != "reverse" else -t, OFFSET_TOL, BRepOffset_Skin, False, False, join, True,
                      False)
        mk.MakeOffsetShape()
        done = mk.IsDone()
        out = mk.Shape() if done else None
    except Exception as exc:
        raise fail("thicken_failed", f"thicken of {t:g} mm failed: {type(exc).__name__}: {exc}") from exc
    api.append(name(BRepOffset_MakeOffset))
    if out is None or len(solids(out)) != 1 or not valid(out):
        raise fail("thicken_failed", f"thicken of {t:g} mm gave no valid solid (thicker than the surface's curvature "
                                     "allows?)")
    out = solids(out)[0]
    if volume(out) < 0:
        out.Reverse()
    if volume(out) <= MIN_VOLUME:
        raise fail("thicken_failed", f"thicken of {t:g} mm gave no material")
    try:  # OCCT keeps no usable face record for an offset; the surviving faces are read from the geometry
        record = history.offset_record(body, out)
    except Exception:
        record = None
    return Made(out, record)


BUILDERS = {"face": face, "surface_extrude": surface_extrude, "surface_revolve": surface_revolve,
            "surface_loft": surface_loft, "fill": fill, "sew": sew, "remove_faces": remove_faces, "thicken": thicken}
