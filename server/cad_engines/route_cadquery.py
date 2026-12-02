"""The CadQuery tool: creates and edits with the CadQuery 2.8 shape API (README section 2); an edit casts the exact
input solid to ``cq.Shape`` and keeps building on it.

Every construction gets explicit world-frame ``cq.Vector`` points and directions; no ``Workplane``, so no plane
origin or centering can move geometry. CadQuery 2.8 has no rational B-spline constructor, so that single curve
primitive is an OCP ``Geom_BSplineCurve`` wrapped in ``cq.Edge``; the trace and CAPABILITIES say so. Every boolean is
followed by ``Shape.clean`` (the kernel's CLEAN: UnifySameDomain(True, True, True), no internal edges), as the
planning kernel's build123d booleans; ``run.Build`` then drops slivers and COMMITs. Hole, pattern and shell are
``cad_engines/compose.py`` on this module's builders; SELECT / GROUP / require and the material checks are the
shared OCP queries (not traced).
"""

from __future__ import annotations

import sys

import cadquery as cq
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.Geom import Geom_BSplineCurve
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopoDS import TopoDS_Shape

from cad_engines import compose
from cad_engines.protocol import PlanError, fail

CAPABILITIES = {
    "ops": ["box", "prism", "revolve", "loft", "sweep", "cylinder", "cone", "fillet", "chamfer", "boolean", "require",
            "hole", "pattern", "shell"],
    "loops": ["circle", "ellipse", "polygon", "segments"],
    "segments": ["line", "arc3", "bspline", "bspline_rational", "bspline_multispan"],
    "paths": ["segments"],
    "lofts": ["default"],
    "selects": ["group"],
    "holes": ["flush"],
    "inputs": ["prepare"],
    "modes": ["create", "edit"],
    "notes": {
        "edit": "the input solid as cadquery.Shape.cast; every later op is a CadQuery call on it",
        "cone": "cadquery.Solid.makeCone on the plan axis",
        "bspline": "CadQuery 2.8 has no rational spline API: OCP Geom_BSplineCurve + BRepBuilderAPI_MakeEdge, "
                   "wrapped in cadquery.Edge",
        "profiles": "cadquery.Face.makeFromWires of the outer loop (ShapeFix wire, planar face, orientation fix) "
                    "minus each inner loop's face, cleaned: the kernel's sketch face; not one valid region is "
                    "invalid_profile",
        "revolve": "cadquery.Solid.revolve of the profile face (a profile with arcs / holes)",
        "sweep": "a line / arc chain (cadquery.Edge.makeLine / makeThreePointArc) as cadquery.Wire.assembleEdges "
                 "(corrected Frenet, transitionMode right), inner loops cut and cleaned; a space path raises "
                 "unsupported (no auxiliary-spine law in CadQuery)",
        "loft": "cadquery.Solid.makeLoft (wire-compatibility check on); ordered pairing and bounded_c1 raise unsupported",
        "booleans": "Shape.fuse / cut / intersect with every tool in one call, then Shape.clean (CLEAN)",
        "frames": "explicit world-frame cadquery.Vector points/directions; no Workplane defaults",
        "fillet_chamfer": "Shape.fillet / Shape.chamfer(d, None) on the edges the shared SELECT / GROUP query finds",
        "hole_pattern": "pieces by Solid.makeCylinder / makeCone, copies by Shape.moved(Location(Plane)), one boolean",
        "shell": "Solid.hollow(faces, -t, kind='intersection') (BRepOffsetAPI_MakeThickSolid; closed: the solid between "
                 "the outer and the offset shell); per-face walls raise unsupported",
        "unsupported": "coil, text, sweep.path.space, ordered / bounded_c1 lofts (not CadQuery calls)",
        "require": "the shared OCP query (cad_engines/query.py), as on every route",
    },
}
BOOLEAN = {"add": "fuse", "cut": "cut", "common": "intersect"}


def _v(p) -> cq.Vector:
    return cq.Vector(*p)


def _frame(plane: dict) -> tuple[cq.Vector, cq.Vector, cq.Vector, cq.Vector]:
    """(origin, xdir, ydir, normal) with ydir = normal x xdir, as protocol.PLANE defines (u, v)."""
    n, x = _v(plane["normal"]).normalized(), _v(plane["xdir"]).normalized()
    return _v(plane["origin"]), x, n.cross(x), n


def _bspline(b: dict, at, api: list[str]) -> cq.Edge:
    poles, weights = TColgp_Array1OfPnt(1, len(b["poles"])), TColStd_Array1OfReal(1, len(b["weights"]))
    knots, mults = TColStd_Array1OfReal(1, len(b["knots"])), TColStd_Array1OfInteger(1, len(b["mults"]))
    for i, (p, w) in enumerate(zip(b["poles"], b["weights"]), 1):
        poles.SetValue(i, at(p).toPnt())
        weights.SetValue(i, float(w))
    for i, (k, m) in enumerate(zip(b["knots"], b["mults"]), 1):
        knots.SetValue(i, float(k))
        mults.SetValue(i, m)
    api += ["OCP.Geom_BSplineCurve", "OCP.BRepBuilderAPI_MakeEdge", "cadquery.Edge"]
    return cq.Edge(BRepBuilderAPI_MakeEdge(Geom_BSplineCurve(poles, weights, knots, mults, b["degree"])).Edge())


def _wire(loop: dict, frame, api: list[str]) -> cq.Wire:
    (kind, v), = loop.items()
    o, x, y, n = frame

    def at(p):
        return o + x * p[0] + y * p[1]

    if kind == "circle":
        api.append("cadquery.Wire.makeCircle")
        return cq.Wire.makeCircle(v["r"], at(v["c"]), n)
    if kind == "ellipse":
        api.append("cadquery.Wire.makeEllipse")
        return cq.Wire.makeEllipse(v["a"], v["b"], at(v["c"]), n, x)
    if kind == "polygon":
        api.append("cadquery.Wire.makePolygon")
        return cq.Wire.makePolygon([at(p) for p in v], close=True)
    edges = []
    for seg in v:
        (sk, sv), = seg.items()
        if sk == "line":
            api.append("cadquery.Edge.makeLine")
            edges.append(cq.Edge.makeLine(at(sv[0]), at(sv[1])))
        elif sk == "arc3":
            api.append("cadquery.Edge.makeThreePointArc")
            edges.append(cq.Edge.makeThreePointArc(*(at(p) for p in sv)))
        else:
            edges.append(_bspline(sv, at, api))
    api.append("cadquery.Wire.assembleEdges")
    return cq.Wire.assembleEdges(edges)


def _face(profile: dict, frame, api: list[str]) -> cq.Face:
    """The kernel's sketch face: the outer loop's face, minus each inner loop's face (cut, then CLEAN); exactly one
    valid region, else invalid_profile."""

    def build() -> cq.Face:
        api.append("cadquery.Face.makeFromWires")
        face = cq.Face.makeFromWires(_wire(profile["outer"], frame, api))
        for lp in profile.get("inner") or []:
            hole = cq.Face.makeFromWires(_wire(lp, frame, api))
            api.extend(["cadquery.Face.makeFromWires", "cadquery.Shape.cut", "cadquery.Shape.clean"])
            faces = face.cut(hole).clean().Faces()
            if len(faces) != 1:
                raise fail("invalid_profile", f"a hole loop splits the outline into {len(faces)} regions")
            face = faces[0]
        return face

    return compose.profile_face(build, raw)


def _revolve(o: dict, api: list[str]) -> cq.Shape:
    org, d, rad = _v(o["axis"]["origin"]), _v(o["axis"]["dir"]).normalized(), _v(o["radial"]).normalized()
    # (u, v) = (axial, radial): xdir = axis.dir, ydir = radial, normal = dir x radial
    face = _face(o["profile"], (org, d, rad, d.cross(rad)), api)
    api.append("cadquery.Solid.revolve")
    return cq.Solid.revolve(face, o["angle"], org, org + d)


def _loft(o: dict, api: list[str]) -> cq.Shape:
    if o.get("pairing", "default") != "default" or o.get("interpolation", "native") != "native":
        raise PlanError("unsupported", "cadquery.Solid.makeLoft has no ordered pairing (CheckCompatibility off) or "
                                       "bounded_c1 interpolation")
    wires = [_wire(s["loop"], _frame(s["plane"]), api) for s in o["sections"]]
    api.append("cadquery.Solid.makeLoft")
    return cq.Solid.makeLoft(wires, o["ruled"])


def _sweep(o: dict, api: list[str]) -> cq.Shape:
    path = o["path"]
    if "space" in path:
        raise PlanError("unsupported", "CadQuery has no sweep along an auxiliary-spine frame law (sweep.path.space)")
    edges = []  # a line / arc chain, corrected Frenet, right corners
    for seg in path["segments"]:
        (k, v), = seg.items()
        api.append("cadquery.Edge.makeLine" if k == "line" else "cadquery.Edge.makeThreePointArc")
        edges.append(cq.Edge.makeLine(*map(_v, v)) if k == "line" else cq.Edge.makeThreePointArc(*map(_v, v)))
    api.append("cadquery.Wire.assembleEdges")
    spine = cq.Wire.assembleEdges(edges)
    face = _face(o["profile"], _frame(o["plane"]), api)
    api.append("cadquery.Solid.sweep")
    out = cq.Solid.sweep(face.outerWire(), face.innerWires(), spine, makeSolid=True, isFrenet=False,
                         transitionMode="right")
    if face.innerWires():  # the outer solid minus the inner ones, CLEANed (kernel sweep)
        api.append("cadquery.Shape.clean")
        out = out.clean()
    return out


def _build(o: dict, api: list[str]) -> cq.Shape:
    kind = o["op"]
    if kind == "box":
        api.append("cadquery.Solid.makeBox")
        return cq.Solid.makeBox(*o["size"], pnt=_v(o["origin"]), dir=cq.Vector(0, 0, 1))
    if kind == "cylinder":
        api.append("cadquery.Solid.makeCylinder")
        return cq.Solid.makeCylinder(o["r"], o["length"], _v(o["axis"]["origin"]), _v(o["axis"]["dir"]).normalized())
    if kind == "cone":
        api.append("cadquery.Solid.makeCone")
        return cq.Solid.makeCone(o["r1"], o["r2"], o["length"], _v(o["axis"]["origin"]), _v(o["axis"]["dir"]).normalized())
    if kind == "prism":
        frame = _frame(o["plane"])
        face = _face(o["profile"], frame, api)
        api.append("cadquery.Solid.extrudeLinear")
        return cq.Solid.extrudeLinear(face, frame[3] * o["height"])
    if kind == "revolve":
        return _revolve(o, api)
    if kind == "loft":
        return _loft(o, api)
    if kind == "sweep":
        return _sweep(o, api)
    raise PlanError("unsupported", f"the CadQuery tool does not build {kind!r}")


# Route contract for run.Build (README section 2) and compose.py; bodies are CadQuery shapes.


def shape(o: dict, api: list[str]) -> cq.Shape:
    """One SHAPE_OPS op (or a feature's piece), with the kernel's failure codes."""
    return compose.tool(o, lambda: _build(o, api), raw)


def body(part: TopoDS_Shape) -> cq.Shape:
    return cq.Shape.cast(part)


def raw(part: cq.Shape) -> TopoDS_Shape:
    return part.wrapped


def boolean(a: cq.Shape, mode: str, tools: list, api: list[str], checked: bool = False) -> cq.Shape:
    """ONE boolean of ``a`` with every tool, then CLEAN (``Shape.clean``)."""
    api += [f"cadquery.Shape.{BOOLEAN[mode]}", "cadquery.Shape.clean"]
    return getattr(a, BOOLEAN[mode])(*tools).clean()


def combine(a: cq.Shape, mode: str, b: cq.Shape, api: list[str]) -> cq.Shape:
    try:
        return boolean(a, mode, [b], api)
    except Exception as exc:
        raise fail("boolean_failed", f"{mode} failed: {type(exc).__name__}: {exc}") from exc


def moved(b: cq.Shape, m: list[list[float]], api: list[str]) -> cq.Shape:
    """A copy of ``b`` moved by the rigid 3x4 world matrix ``m``: the location of the frame (origin = translation,
    x / z = the first / third rotation column), as the kernel's build123d ``moved`` (copy + ``TopoDS_Shape.Moved``)."""
    col = [cq.Vector(m[0][j], m[1][j], m[2][j]) for j in range(4)]
    api += ["cadquery.Plane", "cadquery.Location", "cadquery.Shape.copy", "cadquery.Shape.moved"]
    return b.copy().moved(cq.Location(cq.Plane(origin=col[3], xDir=col[0], normal=col[2])))


def hollow(b: cq.Shape, faces: list, t: float, api: list[str]) -> cq.Shape:
    api.append(f"cadquery.{type(b).__name__}.hollow")
    return b.hollow([cq.Face(f) for f in faces], -t, kind="intersection")


def edge_op(kind: str, part: cq.Shape, edges: list, size: float, api: list[str]) -> cq.Shape:
    api.append(f"cadquery.{type(part).__name__}.{kind}")
    picked = [cq.Edge(e) for e in edges]
    return part.fillet(size, picked) if kind == "fillet" else part.chamfer(size, None, picked)


def feature(o: dict, part: cq.Shape, ctx, api: list[str]):
    return compose.feature(sys.modules[__name__], o, part, ctx, api)
