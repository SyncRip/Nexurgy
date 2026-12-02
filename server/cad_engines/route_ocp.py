"""The bare-OCP tool: creates and edits directly on OCCT 7.9 through OCP (an edit starts from the exact input solid).

Every protocol op is one or a few OCCT builder calls; nothing here imports build123d or CadQuery (the ``ocp``
environment does not contain them). This module dispatches each op to its builder: the primitives below, the op
families in ``cad_engines/ocp/`` (sweeps, coil, space_sweep, lofts, bounded_loft, text, shell, surfaces) and the shared
``compose`` (hole, pattern) on this route's primitives (``shape`` / ``boolean`` / ``moved``). Planes, axes and frames
come from the op as protocol.py defines them, never from an OCCT default. ``run.Build`` drives the builders (README
section 2): SELECT / GROUP / require are the shared ``query``, CLEAN / COMMIT the shared ``ocp.commit``; this route
also returns each maker's ``BRepTools_History`` so ``history.Tracker`` (``labeller``) can label faces by OCCT history.
"""

from __future__ import annotations

import sys

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.gp import gp_Ax2, gp_Trsf, gp_Vec
from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

from cad_engines import compose, history
from cad_engines.ocp import (Context, Made, direction, face, frame, lofts, name, point, run_boolean, shell, surfaces,
                             sweeps, text)
from cad_engines.protocol import ALL_OPS, PlanError, fail

CAPABILITIES = {
    "ops": list(ALL_OPS),
    "loops": ["circle", "ellipse", "polygon", "segments", "open"],
    "segments": ["line", "arc3", "bspline", "bspline_rational", "bspline_multispan"],
    "paths": ["segments", "space"],
    "lofts": ["default", "ordered", "bounded_c1"],
    "selects": ["group"],
    "holes": ["flush"],
    "shells": ["walls"],
    "inputs": ["prepare", "surface"],
    "modes": ["create", "edit", "heal", "diagnose"],
    "notes": {
        "edit": "starts from the exact input solid as body 'part'",
        "heal": "cad_engines/heal.py on the exact input with its face labels: shape_repair (H1), feature_repair (H2) "
                "and plan ops, then COMMIT and the final rule as an edit",
        "diagnose": "cad_engines/diagnose.py: OCCT analyzers on the exact input, findings only",
        "commit": "CLEAN (UnifySameDomain) after every boolean and COMMIT after every op, as the planning kernel",
        "cone": "BRepPrimAPI_MakeCone on the plan axis",
        "loft": "BRepOffsetAPI_ThruSections: default with OCCT's wire-compatibility check on (as build123d, CadQuery "
                "and the planning kernel), ordered without it",
        "sweep": "arc path: BRepOffsetAPI_MakePipe with the corrected-Frenet trihedron (rigid along a circle); line / "
                 "arc chain: BRepOffsetAPI_MakePipeShell per profile loop, corrected Frenet, right corners, inner "
                 "loops cut in one boolean",
        "bspline": "Geom_BSplineCurve with the given weights, knots and multiplicities (rational, multi-span)",
        "revolve": "profile: the kernel's sketch face (holes cut out in 2D + CLEAN) on (u axial, v radial), MakeRevol",
        "space": "sweep.path.space: BRepOffsetAPI_MakePipeShell with the aux spine (frame law), plane mode",
        "coil": "2D centre line on a cylinder, Frenet MakePipeShell, slab common (the kernel's coil_occ)",
        "hole": "compose.hole on this route's cylinders / cones: the kernel's backoffs, flush entry, 8 axis probes, "
                "one cut",
        "text": "StdPrs_BRepFont / StdPrs_BRepTextBuilder glyphs, one prism each, one fuse / cut",
        "shell": "BRepOffsetAPI_MakeThickSolid (intersection joins), per-face walls by SetOffsetOnFace",
        "faces": "OCCT history (BRepTools_History of every maker, merged with CLEAN's)",
        "surface": "cad_engines/ocp/surfaces.py: faces / open shells as bodies (MakeFace, MakePrism / MakeRevol of a "
                   "wire, ThruSections without caps, Coons patch / BRepFill_Filling), Sewing (+ MakeSolid), face removal, "
                   "BRepOffset thickening; an edit may start from a surface body",
    },
}

BOOLEANS = {"add": BRepAlgoAPI_Fuse, "cut": BRepAlgoAPI_Cut, "common": BRepAlgoAPI_Common}
labeller = history.Tracker


def _box(o: dict, api: list[str]) -> TopoDS_Shape:
    api.append(name(BRepPrimAPI_MakeBox))
    return BRepPrimAPI_MakeBox(point(o["origin"]), *map(float, o["size"])).Shape()


def _cylinder(o: dict, api: list[str]) -> TopoDS_Shape:
    api.append(name(BRepPrimAPI_MakeCylinder))
    ax = gp_Ax2(point(o["axis"]["origin"]), direction(o["axis"]["dir"]))
    return BRepPrimAPI_MakeCylinder(ax, float(o["r"]), float(o["length"])).Shape()


def _cone(o: dict, api: list[str]) -> TopoDS_Shape:
    api.append(name(BRepPrimAPI_MakeCone))
    ax = gp_Ax2(point(o["axis"]["origin"]), direction(o["axis"]["dir"]))
    return BRepPrimAPI_MakeCone(ax, float(o["r1"]), float(o["r2"]), float(o["length"])).Shape()


def _prism(o: dict, api: list[str]) -> TopoDS_Shape:
    ax = frame(o["plane"])
    prof = face(ax, o["profile"], api)
    api.append(name(BRepPrimAPI_MakePrism))
    return BRepPrimAPI_MakePrism(prof, gp_Vec(ax.Direction()).Multiplied(float(o["height"]))).Shape()


PRIMITIVES = {"box": _box, "cylinder": _cylinder, "cone": _cone, "prism": _prism, "coil": sweeps.coil}
FEATURES = {"text": text.text, "shell": shell.shell}  # hole / pattern: compose


def _builder(o: dict):
    """The builder of one shape op, by its kind and variant."""
    kind = o["op"]
    if kind == "revolve":
        return sweeps.revolve_profile
    if kind == "sweep":
        path = o["path"]
        return sweeps.space_sweep if "space" in path else sweeps.chain_sweep
    if kind == "loft":
        if o.get("interpolation") == "bounded_c1":
            return lofts.bounded_c1
        return lofts.ordered if o.get("pairing") == "ordered" else lofts.thru_sections
    return PRIMITIVES[kind]


# Route contract for run.Build (README section 2); bodies are raw OCP shapes.


def body(part: TopoDS_Shape) -> TopoDS_Shape:
    return part


def raw(part: TopoDS_Shape) -> TopoDS_Shape:
    return part


def shape(o: dict, api: list[str]) -> TopoDS_Shape | Made:
    return _builder(o)(o, api)


def boolean(a: TopoDS_Shape, mode: str, tools: list, api: list[str], checked: bool = False) -> Made:
    """ONE boolean of ``a`` with every tool as build123d runs it (arguments [a], all tools, parallel), with its OCCT
    history; raises on failure (callers give the code). COMMIT then drops slivers and CLEANs."""
    cls = BOOLEANS[mode]
    alg = run_boolean(cls, a, tools)
    api.append(name(cls))
    return Made(alg.Shape(), alg.History(), boolean=True)


def combine(a: TopoDS_Shape, mode: str, b: TopoDS_Shape, api: list[str]) -> Made:
    try:
        return boolean(a, mode, [b], api)
    except PlanError:
        raise
    except Exception as exc:
        raise fail("boolean_failed", f"{mode} failed: {type(exc).__name__}: {exc}") from exc


def moved(b: TopoDS_Shape, m: list[list[float]], api: list[str]) -> TopoDS_Shape:
    """A copy of ``b`` moved by the rigid 3x4 world matrix ``m`` (build123d ``moved``: BRepBuilderAPI_Copy + Moved)."""
    t = gp_Trsf()
    t.SetValues(*(float(x) for row in m for x in row))
    api += [name(BRepBuilderAPI_Copy), name(TopLoc_Location)]
    return BRepBuilderAPI_Copy(b).Shape().Moved(TopLoc_Location(t))


def _enum(e) -> str:
    return getattr(e, "name", str(e).rsplit(".", 1)[-1])


def _xyz(p) -> list[float]:
    return [p.X(), p.Y(), p.Z()]


def _curve(e) -> dict:
    """An edge's curve kind and oriented ends (as build123d's geom_type / start_point / end_point gave them)."""
    c = BRepAdaptor_Curve(TopoDS.Edge_s(e))
    ends = (c.FirstParameter(), c.LastParameter())
    if e.Orientation() == TopAbs_REVERSED:
        ends = ends[::-1]
    return {"curve": _enum(c.GetType()).removeprefix("GeomAbs_").removesuffix("Curve").upper(),
            "start": _xyz(c.Value(ends[0])), "end": _xyz(c.Value(ends[1]))}


def faults(mk: BRepFilletAPI_MakeFillet, part: TopoDS_Shape, edges: list) -> dict:
    """The failed fillet maker's own report (the one reader of it: a failed fillet's error details here, diagnose's
    fillet_failure finding): ``has_result``, ``contours`` (count), every faulty contour {"contour", "status":
    "ChFiDS_<name>", "edges": [{"index", "rank", "curve", "start", "end"}]} and faulty vertex {"index", "point",
    "edges"}. Indices are 1-based TopExp::MapShapes indices of ``part`` (the maker's input, the failing op's prefix);
    rank is the edge's 1-based place in the selection ``edges``, None when the maker propagated to it."""
    emap, vmap, owners = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape(), \
        TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapes_s(part, TopAbs_EDGE, emap)
    TopExp.MapShapes_s(part, TopAbs_VERTEX, vmap)
    TopExp.MapShapesAndAncestors_s(part, TopAbs_VERTEX, TopAbs_EDGE, owners)
    rank = {emap.FindIndex(e): n for n, e in enumerate(edges, 1)}
    faulty = []
    for p in range(1, mk.NbFaultyContours() + 1):
        c = mk.FaultyContour(p)
        index = [emap.FindIndex(mk.Edge(c, j)) for j in range(1, mk.NbEdges(c) + 1)]
        faulty.append({"contour": c, "status": _enum(mk.StripeStatus(c)),
                       "edges": [{"index": i, "rank": rank.get(i), **_curve(emap.FindKey(i))} for i in index]})
    vertices = []
    for p in range(1, mk.NbFaultyVertices() + 1):
        v = mk.FaultyVertex(p)
        meeting = history._listed(owners.FindFromKey(v)) if owners.Contains(v) else []
        vertices.append({"index": vmap.FindIndex(v), "point": _xyz(BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))),
                         "edges": sorted({emap.FindIndex(e) for e in meeting})})
    return {"has_result": mk.HasResult(), "contours": mk.NbContours(), "faulty": faulty, "vertices": vertices}


def edge_op(kind: str, part: TopoDS_Shape, edges: list, size: float, api: list[str]) -> Made:
    cls = BRepFilletAPI_MakeFillet if kind == "fillet" else BRepFilletAPI_MakeChamfer
    mk = cls(part)
    for e in edges:
        mk.Add(size, e)
    try:
        mk.Build()
        done = mk.IsDone()
    except Exception:
        done = False
    if not done:
        try:  # the report is evidence: reading it never hides the failure
            report = faults(mk, part, edges) if kind == "fillet" else None
        except Exception:
            report = None
        details = {"phase": "native_operation", "faults": report}
        raise fail(f"{kind}_failed", f"{kind} of {size:g} mm on {len(edges)} edge(s) failed; inspect selected edges, "
                                     "neighboring blends and size", details)
    api.append(name(cls))
    return Made(mk.Shape(), history.record(mk, part))


def surface(o: dict, part: TopoDS_Shape | None, api: list[str]) -> Made:
    """One surface op (protocol "Surface ops"): a shape's new faces, or an edit's new body (``part``: the body
    before the op, None for a first shape)."""
    return surfaces.BUILDERS[o["op"]](o, part, api)


def feature(o: dict, part: TopoDS_Shape, ctx: Context, api: list[str]) -> Made:
    if o["op"] in FEATURES:
        return FEATURES[o["op"]](o, part, ctx, api)
    return compose.feature(sys.modules[__name__], o, part, ctx, api)
