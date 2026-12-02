"""OCP-only building blocks of protocol 3 (imports OCP and the stdlib only; no numpy, build123d or CadQuery).

``commit`` holds CLEAN / COMMIT, which ``run.py`` applies on every route. The op-family modules (``sweeps``,
``coil``, ``space_sweep``, ``lofts``, ``bounded_loft``, ``text``, ``shell``, ``features``) are the ``ocp`` route's
builders; ``route_ocp`` only dispatches to them (hole / pattern come from ``cad_engines/compose.py``, shared by every
route). ``coil``, ``space_sweep`` and ``bounded_loft`` are also imported by the API (``app/cad/coil_occ.py``,
``space_sweep_occ.py``, ``bounded_loft.py``), so the kernel, the checker and the worker build through the same code.
This module holds what they share: the route contract types :class:`Made` / :class:`Context` with :func:`made` (the
one unwrap of a builder's result), the plan-frame helpers
(PLANE -> ``gp_Ax3``, LOOP -> wire, PROFILE -> the kernel's sketch face) with the frames protocol.py states, and
:func:`boolean` (ONE boolean of all tools, as build123d runs it).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GC import GC_MakeArcOfCircle
from OCP.Geom import Geom_BSplineCurve
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Ax2, gp_Ax3, gp_Circ, gp_Dir, gp_Elips, gp_Pln, gp_Pnt, gp_Vec
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Shape, TopoDS_Wire
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape

from cad_engines.protocol import MIN_VOLUME, PlanError, fail


@dataclass
class Made:
    """What a route builder made for one op; ``run.Build`` COMMITs it. A builder may return its plain body instead
    (= ``Made(body)``); ``combine`` results are booleans by definition."""

    shape: Any  # the route's body type (a raw TopoDS_Shape on the ocp route)
    history: Any = None  # BRepTools_History of the maker / boolean (OCCT history); None: labels follow by signature
    boolean: bool = False  # a boolean result: COMMIT drops sliver solids and runs CLEAN (history merged)
    subs: dict[int, str] | None = None  # sub-label per face index of ``shape`` (side<i>of<n>, start, end)
    tools: list = field(default_factory=list)  # raw tool solids of the op (geometric face labels)
    extra: dict = field(default_factory=dict)  # trace extras (backoffs, glyphs, opened, missed, ...)


def made(x: Any, **defaults: Any) -> Made:
    """A route builder's return as a :class:`Made` (a plain body: ``Made(x, **defaults)``): the route contract's one
    unwrap. Whatever hands a builder's result on (to a route call or, through ``route.raw``, to a kernel API) reads
    ``made(x).shape``, never the wrapper. A Made inside a Made, no shape or a null OCP shape is the route's own bug
    (``internal``), reported before any kernel call sees it."""
    m = x if isinstance(x, Made) else Made(x, **defaults)
    s = m.shape
    if s is None or isinstance(s, Made) or (isinstance(s, TopoDS_Shape) and s.IsNull()):
        what = "no shape" if s is None else "a Made inside a Made" if isinstance(s, Made) else "a null shape"
        raise PlanError("internal", f"route contract: a builder returned {what}, not a body")
    return m


@dataclass
class Context:
    """Run state a feature builder may read: the job folder, the backoffs earlier hole ops measured (pattern
    ``backoffs_of``), a builder of SHAPE pieces on the same route (raw shapes), and the verified font file of a text op."""

    job_dir: Path | None
    backoffs: dict[str, list[float]]
    shape: Callable[[dict, list[str]], Any]
    font: Callable[[dict], Path]


def name(cls) -> str:
    return f"OCP.{cls.__name__}"


def point(p) -> gp_Pnt:
    return gp_Pnt(*map(float, p))


def direction(d) -> gp_Dir:
    return gp_Dir(*map(float, d))


def frame(plane: dict) -> gp_Ax3:
    """(u, v) frame of a protocol PLANE: Y = normal x xdir."""
    return gp_Ax3(point(plane["origin"]), direction(plane["normal"]), direction(plane["xdir"]))


def uv(ax: gp_Ax3, p) -> gp_Pnt:
    v = gp_Vec(ax.XDirection()).Multiplied(float(p[0])).Added(gp_Vec(ax.YDirection()).Multiplied(float(p[1])))
    return ax.Location().Translated(v)


def bspline_curve(ax: gp_Ax3, b: dict) -> Geom_BSplineCurve:
    """A protocol BSPLINE on the plane ``ax`` (weights, knots and multiplicities as given)."""
    n, k = len(b["poles"]), len(b["knots"])
    poles, weights = TColgp_Array1OfPnt(1, n), TColStd_Array1OfReal(1, n)
    knots, mults = TColStd_Array1OfReal(1, k), TColStd_Array1OfInteger(1, k)
    for i, (p, w) in enumerate(zip(b["poles"], b["weights"]), 1):
        poles.SetValue(i, uv(ax, p))
        weights.SetValue(i, float(w))
    for i, (t, m) in enumerate(zip(b["knots"], b["mults"]), 1):
        knots.SetValue(i, float(t))
        mults.SetValue(i, int(m))
    return Geom_BSplineCurve(poles, weights, knots, mults, b["degree"])


def wire(ax: gp_Ax3, loop: dict, api: list[str]) -> TopoDS_Wire:
    """A closed LOOP (or a surface op's open WIRE ``{"open": [SEG, ...]}``) on the plane ``ax`` as one wire: its edges
    joined as one list, as build123d's ``Wire(edges)`` joins them (``BRepBuilderAPI_MakeWire.Add`` of a list: the
    wire's start and orientation, and so a smooth loft through it, follow that rule, not the order the edges were
    added one at a time)."""
    (kind, v), = loop.items()
    if kind == "circle":
        edges = [BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(uv(ax, v["c"]), ax.Direction(), ax.XDirection()), v["r"]))]
        api.append(name(gp_Circ))
    elif kind == "ellipse":
        # gp_Elips needs major >= minor; when b > a the major axis is the plane's Y, so ``a`` stays along xdir.
        x = ax.XDirection() if v["a"] >= v["b"] else ax.YDirection()
        elips = gp_Elips(gp_Ax2(uv(ax, v["c"]), ax.Direction(), x), max(v["a"], v["b"]), min(v["a"], v["b"]))
        edges = [BRepBuilderAPI_MakeEdge(elips)]
        api.append(name(gp_Elips))
    elif kind == "polygon":
        pts = [uv(ax, p) for p in v]
        edges = [BRepBuilderAPI_MakeEdge(p, q) for p, q in zip(pts, pts[1:] + pts[:1])]
    else:
        edges = []
        for seg in v:
            (sk, sv), = seg.items()
            if sk == "line":
                edges.append(BRepBuilderAPI_MakeEdge(uv(ax, sv[0]), uv(ax, sv[1])))
            elif sk == "arc3":
                arc = GC_MakeArcOfCircle(*(uv(ax, p) for p in sv))
                if not arc.IsDone():
                    raise fail("invalid_profile", f"arc3 through {sv} is not a circular arc")
                edges.append(BRepBuilderAPI_MakeEdge(arc.Value()))
                api.append(name(GC_MakeArcOfCircle))
            else:
                edges.append(BRepBuilderAPI_MakeEdge(bspline_curve(ax, sv)))
                api.append(name(Geom_BSplineCurve))
    joined = TopTools_ListOfShape()
    for e in edges:
        if not e.IsDone():
            raise fail("invalid_profile", f"{kind} loop has a degenerate edge")
        joined.Append(e.Edge())
    mk = BRepBuilderAPI_MakeWire()
    mk.Add(joined)
    if not mk.IsDone():
        raise fail("invalid_profile", f"{kind} loop does not form one connected wire")
    api += [name(BRepBuilderAPI_MakeEdge), name(BRepBuilderAPI_MakeWire)]
    return mk.Wire()


def run_boolean(cls, body: Any, tools: list, fuzzy: float | None = None):
    """ONE boolean ``cls`` (BRepAlgoAPI_Fuse / Cut / Common) of ``tools`` on ``body`` as build123d runs it (arguments
    [body], all tools, parallel); the done maker (``Shape()``, ``History()``). Raises (OCCT's exception, or
    RuntimeError when not done); :func:`boolean` and the route's callers give the failure its code. ``fuzzy`` (H2
    repair, ``cad_engines/heal.py``): non-destructive (the arguments' tolerances are left alone) with that fuzzy value
    (0: exact)."""
    args, ts = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(body)
    for t in tools:
        ts.Append(t)
    alg = cls()
    alg.SetArguments(args)
    alg.SetTools(ts)
    alg.SetRunParallel(True)
    if fuzzy is not None:
        alg.SetNonDestructive(True)
        alg.SetFuzzyValue(fuzzy)
    alg.Build()
    if not alg.IsDone():
        raise RuntimeError(f"{cls.__name__} is not done")
    return alg


def boolean(cls, body: Any, tools: list, code: str, api: list[str]):
    """:func:`run_boolean` with the op's failure ``code`` (``fail(code)`` when it raises), traced."""
    try:
        alg = run_boolean(cls, body, tools)
    except Exception as exc:
        raise fail(code, f"the {cls.__name__} of {len(tools)} piece(s) failed: {type(exc).__name__}: {exc}") from exc
    api.append(name(cls))
    return alg


def _area(f: TopoDS_Face) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f, props)
    return props.Mass()


def _loop_face(pln: gp_Pln, w: TopoDS_Wire) -> TopoDS_Face:
    # Inside=True orients the boundary so the face bounds the finite region on ``pln`` (normal kept).
    return BRepBuilderAPI_MakeFace(pln, w, True).Face()


def face(ax: gp_Ax3, profile: dict, api: list[str]) -> TopoDS_Face:
    """PROFILE as the kernel's sketch face (``kernel._loops_face``) on the plane ``ax`` (normal = plane normal): the
    outer loop's face, then each inner loop's face removed by a 2D ``BRepAlgoAPI_Cut`` + CLEAN, which must leave
    exactly one region (a hole drawn as two arcs is then one edge, as in the kernel); the result must be valid with
    area > MIN_VOLUME. Failures: ``invalid_profile`` (a self-crossing outline, a hole loop touching or splitting the
    outline)."""
    from cad_engines.ocp.commit import clean  # commit imports this package's protocol helpers only

    pln = gp_Pln(ax)
    out = _loop_face(pln, wire(ax, profile["outer"], api))
    api.append(name(BRepBuilderAPI_MakeFace))
    for loop in profile.get("inner") or []:
        hole = _loop_face(pln, wire(ax, loop, api))
        try:
            alg = boolean(BRepAlgoAPI_Cut, out, [hole], "invalid_profile", api)
            found = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(clean(alg.Shape())[0], TopAbs_FACE, found)
        except PlanError:
            raise
        except Exception as exc:  # OCP maps OCCT failures to plain exceptions
            raise fail("invalid_profile", f"cutting an inner loop out of the profile failed: {type(exc).__name__}") from exc
        if found.Extent() != 1:
            raise fail("invalid_profile", f"a hole loop splits the outline into {found.Extent()} regions")
        out = TopoDS.Face_s(found.FindKey(1))
    if not BRepCheck_Analyzer(out).IsValid() or _area(out) <= MIN_VOLUME:
        raise fail("invalid_profile", "the profile is not one valid region (self-crossing or touching loops)")
    return out
