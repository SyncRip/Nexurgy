"""The SimpleCADAPI tool: creates and edits with SimpleCADAPI 2.2.7 (worker env ``var/engine-envs/scad``; never
imports build123d or CadQuery).

SimpleCADAPI runs on its own C++ engine with OCCT 7.9.3 linked statically inside ``simplecadapi._cpp``; the env's OCP
wheel (the ``verify`` extra) is a second OCCT copy. Shapes cross between the two only through the library's own
``verify.from_ocp`` / ``to_ocp`` (a BinTools copy, exact): an edit's input enters as a SimpleCADAPI ``Solid``, and
``raw`` is one cached OCP copy per body, on which the shared ``query`` selects and anchors (README section 2).
Every op is built by ``simplecadapi.*_r*`` functions in world coordinates (no ``SimpleWorkplane``) and each call is
named in the trace as it is made (:func:`_call`). Library behaviour that would change a protocol result is switched
off or refused (research R2 (d), ``.trellis/tasks/11-04-simplecadapi-worker/research/simplecadapi-2.2.7.md``):
unions run with ``clean=False, tol=0.0`` (CLEAN is run.py's shared one, as on every route; no scale-relative
tolerance), cuts with ``skip_non_intersecting=False`` (a missing tool raises instead of being skipped silently),
a body is one solid or several (:class:`Solids`: union_rsolid refuses operands that do not touch, while the
kernel's part goes on with separate solids, warning ``multiple_solids``, until an op joins them; :func:`boolean`),
every profile loop is wound counter-clockwise about its plane normal (one orientation for the face builder and the 2D
cut of hole loops), a pointed cone is built from its base end, an ellipse is given major >= minor, pattern copies
move by rotate_shape / translate_shape (transform_rsolid turns analytic faces into B-splines), and a line / arc chain
with a corner, an ordered / bounded_c1 loft and a space path are ``unsupported`` (no library equivalent; a corner
sweep would be silently wrong). Hole, pattern and shell are ``cad_engines/compose.py`` on this module's builders:
the shell is ``offset_rsolid(kind="INTERSECTION")`` (the kernel's join; ``shell_rsolid`` uses arc joins), a
feature's one boolean skips tools that touch nothing only after compose checked every entry / copy. SimpleCADAPI has
no stand-alone clean, so the hole-loop cut of a profile face and the inner-loop cut of a sweep are CLEANed by the
shared ``ocp.commit.clean``, as run.Build CLEANs this route's booleans. Failure-evidence renders are off
(``SCA_NO_DIAGNOSTIC_RENDER``) unless the caller set the variable.
"""

from __future__ import annotations

import math
import os
import sys
import weakref

os.environ.setdefault("SCA_NO_DIAGNOSTIC_RENDER", "1")

import simplecadapi as sca  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: E402
from OCP.Precision import Precision  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE  # noqa: E402
from OCP.TopExp import TopExp  # noqa: E402
from OCP.TopoDS import TopoDS, TopoDS_Shape  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402
from simplecadapi.verify import from_ocp, to_ocp  # noqa: E402

from cad_engines import compose  # noqa: E402
from cad_engines.ocp import commit  # noqa: E402
from cad_engines.protocol import ANCHOR_TOL, PlanError, fail  # noqa: E402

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
    "modes": ["create", "edit", "inspect"],
    "notes": {
        "edit": "the input solid copied into SimpleCADAPI by verify.from_ocp; every later op is a SimpleCADAPI call",
        "inspect": "cad_engines/inspect_simplecadapi.py: simplecadapi.inspect.brep on the exact input (summary, "
                   "descriptors, sections, renders), no part written",
        "frames": "world coordinates from the plan's planes and axes; SimpleWorkplane is never entered",
        "profiles": "make_face_from_wires_rface per loop (wound counter-clockwise about the plane normal), "
                    "make_2d_cut_rface of each inner loop, CLEANed: the kernel's sketch face; not one valid region is "
                    "invalid_profile",
        "bspline": "make_spline_redge with the plan's poles, weights, knots and multiplicities",
        "cone": "make_cone_rsolid; a cone with r1 = 0 is built from its other end (the library refuses a zero base)",
        "revolve": "revolve_rsolid of the profile face (a profile with arcs / holes)",
        "loft": "loft_rsolid (BRepOffsetAPI_ThruSections, default pairing, native interpolation); ordered pairing "
                "and bounded_c1 raise unsupported",
        "sweep": "line / arc chain: is_frenet=False (corrected Frenet), tangent-continuous chains only: a chain with a corner raises unsupported; inner profile "
                 "loops are swept on their own, cut and CLEANed; a space path raises unsupported",
        "booleans": "a body is one or more solids; union: union_rsolid(clean=False, tol=0.0) of each group the tools "
                    "connect (a solid or tool nothing touches stays apart, as OCCT's fuse keeps it; CLEAN is "
                    "run.Build's); cut: cut_rsolid_list(skip_non_intersecting=False) per solid a tool touches (every "
                    "piece kept); common: intersect_rsolid per solid; a tool that touches no solid, an empty common "
                    "and edge / vertex-only contact raise in the library: boolean_failed at that op",
        "fillet_chamfer": "fillet_rsolid / chamfer_rsolid per solid on its own edges at the TopExp::MapShapes indices "
                          "of the edges the shared SELECT / GROUP query finds",
        "hole_pattern": "pieces by make_cylinder_rsolid / make_cone_rsolid, copies by rotate_shape + translate_shape, "
                        "the booleans above with all pieces (cut: skip_non_intersecting=True after compose's checks)",
        "shell": "offset_rsolid(solid, -t, openings, kind='INTERSECTION'); closed: cut_rsolid(solid, offset); "
                 "per-face walls raise unsupported",
        "unsupported": "coil, text, sweep.path.space, ordered / bounded_c1 lofts (no SimpleCADAPI call)",
        "require": "the shared OCP query (cad_engines/query.py), as on every route",
    },
}

Vec = tuple[float, float, float]


def _call(api: list[str], name: str, *args, **kwargs):
    """``simplecadapi.<name>(*args, **kwargs)``, named in the trace."""
    api.append(f"simplecadapi.{name}")
    return getattr(sca, name)(*args, **kwargs)


def _add(a, b) -> Vec:
    return tuple(x + y for x, y in zip(a, b))


def _sub(a, b) -> Vec:
    return tuple(x - y for x, y in zip(a, b))


def _mul(a, k: float) -> Vec:
    return tuple(x * k for x in a)


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(a) -> Vec:
    n = math.sqrt(_dot(a, a))
    return tuple(x / n for x in a)


def _p3(p) -> Vec:
    return tuple(map(float, p)) + (0.0,) * (3 - len(p))


class _Frame:
    """A protocol PLANE: (u, v) -> origin + u*xdir + v*(normal x xdir)."""

    def __init__(self, origin, normal, xdir):
        self.o, self.n, self.x = _p3(origin), _unit(normal), _unit(xdir)
        self.y = _cross(self.n, self.x)

    @classmethod
    def of(cls, plane: dict) -> _Frame:
        return cls(plane["origin"], plane["normal"], plane["xdir"])

    def at(self, uv) -> Vec:
        return _add(self.o, _add(_mul(self.x, float(uv[0])), _mul(self.y, float(uv[1]))))


def _arc(a, m, b) -> tuple[Vec, Vec, float]:
    """(centre, unit normal, swept angle) of the circular arc from ``a`` through ``m`` to ``b`` (2D or 3D points); the
    arc runs counter-clockwise about the normal."""
    a, m, b = _p3(a), _p3(m), _p3(b)
    u, v = _sub(m, a), _sub(b, a)
    w = _cross(u, v)
    ww = _dot(w, w)
    if ww < 1e-24:
        raise ValueError(f"arc3 through {a}, {m}, {b} is not a circular arc")
    c = _add(a, _mul(_add(_mul(_cross(v, w), _dot(u, u)), _mul(_cross(w, u), _dot(v, v))), 0.5 / ww))
    n = _unit(_cross(_sub(m, a), _sub(b, m)))
    ra, rb = _sub(a, c), _sub(b, c)
    sweep = math.atan2(_dot(_cross(ra, rb), n), _dot(ra, rb)) % (2 * math.pi)
    return c, n, sweep or 2 * math.pi


def _arc_points(a, m, b, step: float = math.pi / 8) -> list[Vec]:
    """Points along the arc from ``a`` up to (not including) ``b``, at most ``step`` apart in angle."""
    c, n, sweep = _arc(a, m, b)
    r0 = _sub(_p3(a), c)
    k = max(2, math.ceil(sweep / step))
    out = []
    for i in range(k):  # Rodrigues rotation of r0 about n (r0 is perpendicular to n)
        t = sweep * i / k
        out.append(_add(c, _add(_mul(r0, math.cos(t)), _mul(_cross(n, r0), math.sin(t)))))
    return out


def _signed_area(points) -> float:
    return 0.5 * sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(points, points[1:] + points[:1]))


def _chain_samples(segments: list[dict]) -> list:
    """Points along a closed uv chain in order (B-splines by their control polygon), for its winding."""
    pts = []
    for seg in segments:
        (kind, v), = seg.items()
        pts += ([v[0]] if kind == "line" else _arc_points(*v) if kind == "arc3" else v["poles"][:-1])
    return pts


def _reversed_segment(seg: dict) -> dict:
    (kind, v), = seg.items()
    if kind != "bspline":
        return {kind: v[::-1]}
    lo, hi = v["knots"][0], v["knots"][-1]
    return {kind: {"degree": v["degree"], "poles": v["poles"][::-1], "weights": v["weights"][::-1],
                   "knots": [lo + hi - k for k in v["knots"][::-1]], "mults": v["mults"][::-1]}}


def _ccw(loop: dict) -> dict:
    """``loop`` wound counter-clockwise in its (u, v) frame, i.e. about the plane normal (circles and ellipses are
    built that way)."""
    (kind, v), = loop.items()
    if kind == "polygon" and _signed_area(v) < 0:
        return {kind: v[::-1]}
    if kind == "segments" and _signed_area(_chain_samples(v)) < 0:
        return {kind: [_reversed_segment(s) for s in v[::-1]]}
    return loop


def _edge(seg: dict, f: _Frame, api: list[str]):
    (kind, v), = seg.items()
    if kind == "line":
        return _call(api, "make_segment_redge", f.at(v[0]), f.at(v[1]))
    if kind == "arc3":
        return _call(api, "make_three_point_arc_redge", *(f.at(p) for p in v))
    return _call(api, "make_spline_redge", control_points=[f.at(p) for p in v["poles"]], degree=v["degree"],
                 knots=[float(k) for k in v["knots"]], multiplicities=list(v["mults"]),
                 weights=[float(w) for w in v["weights"]])


def _wire(loop: dict, f: _Frame, api: list[str]):
    """A closed LOOP on the frame ``f`` as one SimpleCADAPI wire."""
    (kind, v), = loop.items()
    if kind == "circle":
        return _call(api, "make_circle_rwire", f.at(v["c"]), float(v["r"]), normal=f.n)
    if kind == "ellipse":  # the library needs major >= minor: when b > a the major axis is the plane's v direction
        major, minor, d = (v["a"], v["b"], f.x) if v["a"] >= v["b"] else (v["b"], v["a"], f.y)
        return _call(api, "make_ellipse_rwire", f.at(v["c"]), float(major), float(minor), normal=f.n,
                     major_direction=d)
    if kind == "polygon":
        return _call(api, "make_polyline_rwire", [f.at(p) for p in v], closed=True)
    return _call(api, "make_wire_from_edges_rwire", [_edge(s, f, api) for s in v])


def _face(profile: dict, f: _Frame, api: list[str]):
    """PROFILE as a planar face on ``f`` (normal = plane normal), as the kernel's sketch face: the outer loop's face
    minus each inner loop's face (make_2d_cut_rface), then CLEANed (shared; SimpleCADAPI has no clean); not one valid
    region is invalid_profile."""

    def build():
        face = _call(api, "make_face_from_wires_rface", _wire(_ccw(profile["outer"]), f, api), [], normal=f.n)
        inner = profile.get("inner") or []
        for lp in inner:
            hole = _call(api, "make_face_from_wires_rface", _wire(_ccw(lp), f, api), [], normal=f.n)
            face = _call(api, "make_2d_cut_rface", face, hole)
        return from_ocp(commit.clean(to_ocp(face))[0]) if inner else face

    return compose.profile_face(build, to_ocp)


def _box(o: dict, api: list[str]):
    (x, y, z), (dx, dy, dz) = map(_p3, (o["origin"], o["size"]))
    return _call(api, "make_box_rsolid", dx, dy, dz, bottom_face_center=(x + dx / 2, y + dy / 2, z))


def _cylinder(o: dict, api: list[str]):
    ax = o["axis"]
    return _call(api, "make_cylinder_rsolid", float(o["r"]), float(o["length"]), bottom_face_center=_p3(ax["origin"]),
                 axis=_unit(ax["dir"]))


def _cone(o: dict, api: list[str]):
    a, d, length = _p3(o["axis"]["origin"]), _unit(o["axis"]["dir"]), float(o["length"])
    if o["r1"] > 0:
        return _call(api, "make_cone_rsolid", float(o["r1"]), length, top_radius=float(o["r2"]),
                     bottom_face_center=a, axis=d)
    return _call(api, "make_cone_rsolid", float(o["r2"]), length, top_radius=0.0,
                 bottom_face_center=_add(a, _mul(d, length)), axis=_mul(d, -1.0))


def _prism(o: dict, api: list[str]):
    f = _Frame.of(o["plane"])
    return _call(api, "extrude_rsolid", _face(o["profile"], f, api), f.n, float(o["height"]))


def _revolve(o: dict, api: list[str]):
    ax = o["axis"]
    d, radial = _unit(ax["dir"]), _unit(o["radial"])
    f = _Frame(ax["origin"], _cross(d, radial), d)  # (u, v) = (axial, radial): x = dir, y = normal x dir = radial
    face = _face(o["profile"], f, api)
    return _call(api, "revolve_rsolid", face, axis=d, angle=float(o["angle"]), origin=_p3(ax["origin"]))


def _loft(o: dict, api: list[str]):
    if o.get("pairing", "default") != "default" or o.get("interpolation", "native") != "native":
        raise PlanError("unsupported", "loft_rsolid has no ordered pairing (CheckCompatibility off) or bounded_c1 "
                                       "interpolation")
    wires = [_wire(s["loop"], _Frame.of(s["plane"]), api) for s in o["sections"]]
    return _call(api, "loft_rsolid", wires, ruled=bool(o["ruled"]))


def _tangents(seg: dict) -> tuple[Vec, Vec]:
    """Unit tangents of a path segment at its start and end, in the path's direction."""
    (kind, v), = seg.items()
    if kind == "line":
        t = _unit(_sub(_p3(v[1]), _p3(v[0])))
        return t, t
    c, n, _ = _arc(*v)
    return tuple(_unit(_cross(n, _sub(_p3(p), c))) for p in (v[0], v[2]))


def _sweep(o: dict, api: list[str]):
    path = o["path"]
    if "segments" not in path:
        raise PlanError("unsupported", f"the SimpleCADAPI tool sweeps line / arc paths, not {sorted(path)}")
    segs = path["segments"]
    for i, (s0, s1) in enumerate(zip(segs, segs[1:]), 1):
        cos = _dot(_tangents(s0)[1], _tangents(s1)[0])
        if math.acos(max(-1.0, min(1.0, cos))) > ANCHOR_TOL:
            raise PlanError("unsupported", f"sweep path joint {i} is a corner: SimpleCADAPI's sweep has no "
                                           "right-corner transition")
    edges = [_call(api, "make_segment_redge", *map(_p3, v)) if k == "line"
             else _call(api, "make_three_point_arc_redge", *map(_p3, v)) for seg in segs for k, v in seg.items()]
    spine = _call(api, "make_wire_from_edges_rwire", edges)
    return _swept(o["profile"], _Frame.of(o["plane"]), spine, api)


def _swept(profile: dict, f: _Frame, spine, api: list[str]):
    """sweep_rsolid (corrected Frenet) takes the outer profile wire only: each loop is swept on its own, the inner
    ones are cut in one cut_rsolid and the result CLEANed (the kernel's sweep)."""
    out = _call(api, "sweep_rsolid", _face({"outer": profile["outer"]}, f, api), spine, is_frenet=False)
    inner = [_call(api, "sweep_rsolid", _face({"outer": lp}, f, api), spine, is_frenet=False)
             for lp in profile.get("inner") or []]
    if not inner:
        return out
    return from_ocp(TopoDS.Solid_s(commit.clean(raw(boolean(out, "cut", inner, api)))[0]))


#: Builders of the shape ops; an op without a builder here is ``unsupported`` (add a v3 op by adding its builder).
SHAPES = {"box": _box, "cylinder": _cylinder, "cone": _cone, "prism": _prism, "revolve": _revolve, "loft": _loft,
          "sweep": _sweep}

_RAW: dict[int, tuple[weakref.ref, TopoDS_Shape]] = {}  # id(body) -> (body, its OCP copy) while the body lives


class Solids(list):
    """A body of several separate SimpleCADAPI solids (a COMMIT compound of several solids; empty: nothing left)."""


def _parts(b) -> list:
    return list(b) if isinstance(b, Solids) else [b]


def _of(parts: list):
    """The body of these solids: the one ``Solid``, else :class:`Solids`."""
    return parts[0] if len(parts) == 1 else Solids(parts)


def _touch(a, b) -> bool:
    """Whether two bodies' solids meet (an OCP measurement on their raw copies, as SELECT is, not traced): boxes not
    apart and BRepExtrema distance <= Precision::Confusion (0 also when one holds the other)."""
    x, y = raw(a), raw(b)
    bx, by = Bnd_Box(), Bnd_Box()
    BRepBndLib.Add_s(x, bx, False)
    BRepBndLib.Add_s(y, by, False)
    if bx.IsOut(by):
        return False
    d = BRepExtrema_DistShapeShape(x, y)
    return not d.IsDone() or d.Value() <= Precision.Confusion_s()  # unmeasured: the library call decides


# Route contract for run.Build (README section 2) and compose.py; bodies are SimpleCADAPI solids (or Solids).


def body(part: TopoDS_Shape):
    """A raw body as SimpleCADAPI: its one solid as a ``Solid`` (a one-solid compound root is unwrapped); a COMMIT
    compound of several solids as :class:`Solids`, one ``Solid`` each."""
    return _of([from_ocp(TopoDS.Solid_s(s)) for s in commit.solids(part)])


def raw(b) -> TopoDS_Shape:
    """One OCP copy per body (``to_ocp`` copies on every call): SELECT indices and the final part refer to it. The
    copy of :class:`Solids` is the compound of its solids' own copies (their sub-shapes are the same)."""
    hit = _RAW.get(id(b))
    if hit is None or hit[0]() is not b:
        key = id(b)
        copy = commit.compound([raw(s) for s in b]) if isinstance(b, Solids) else to_ocp(b)
        hit = _RAW[key] = (weakref.ref(b, lambda _, k=key: _RAW.pop(k, None)), copy)
    return hit[1]


def shape(o: dict, api: list[str]):
    """One SHAPE_OPS op (or a feature's piece), with the kernel's failure codes."""
    build = SHAPES.get(o["op"])
    if build is None:
        raise PlanError("unsupported", f"the SimpleCADAPI tool does not build {o['op']!r}")
    return compose.tool(o, lambda: build(o, api), raw)


def _union(parts: list, tools: list, api: list[str]) -> list:
    """The solids of ``parts`` + ``tools`` as OCCT's fuse leaves them: shapes connected through the tools (a tool
    touching a solid or another tool, :func:`_touch`) are ONE union_rsolid; a solid no tool touches is kept as it is,
    a tool touching nothing is a solid of its own. Groups in the order of their first shape."""
    shapes, n = parts + list(tools), len(parts)
    up = list(range(len(shapes)))

    def root(i: int) -> int:
        while up[i] != i:
            up[i] = i = up[up[i]]
        return i

    for j in range(n, len(shapes)):  # the solids of the body meet only through a tool
        for i in range(j):
            if root(i) != root(j) and _touch(shapes[i], shapes[j]):
                up[root(j)] = root(i)
    groups: dict[int, list] = {}
    for i, s in enumerate(shapes):
        groups.setdefault(root(i), []).append(s)
    return [g[0] if len(g) == 1 else _call(api, "union_rsolid", *g, clean=False, tol=0.0) for g in groups.values()]


def boolean(a, mode: str, tools: list, api: list[str], checked: bool = False):
    """The SimpleCADAPI boolean of body ``a`` (one solid or :class:`Solids`) with every tool: a union by
    :func:`_union`; a cut / common per solid of ``a``, ONE call with the tools that touch it (one solid: every tool;
    cut_rsolid_list keeps every piece, a common drops a solid no tool touches). A cut skips tools that touch nothing
    only when the caller ``checked`` every entry / copy (a hole's mouth piece in the air); otherwise a tool that
    misses raises."""
    parts = _parts(a)
    if mode == "add":
        return _of(_union(parts, tools, api))
    hits = [list(tools)] if len(parts) == 1 else [[t for t in tools if _touch(p, t)] for p in parts]
    missed = [k for k, t in enumerate(tools) if not any(t is h for ts in hits for h in ts)]
    if missed and not (mode == "cut" and checked):
        raise ValueError(f"{mode} tools {missed} touch none of the body's {len(parts)} solids")
    out = []
    for p, ts in zip(parts, hits):
        if mode == "cut":
            out += _call(api, "cut_rsolid_list", p, *ts, skip_non_intersecting=checked) if ts else [p]
        elif ts:
            out.append(_call(api, "intersect_rsolid", p, *ts))
    return _of(out)


def combine(a, mode: str, b, api: list[str]):
    try:
        return boolean(a, mode, [b], api)
    except Exception as exc:
        raise fail("boolean_failed", f"{mode} failed: {type(exc).__name__}: {exc}") from exc


def _axis_angle(m: list[list[float]]) -> tuple[float, Vec]:
    """(angle in degrees, unit axis) of the rotation part of a rigid 3x4 matrix (its quaternion, Shepperd's method)."""
    (a, b, c), (d, e, f), (g, h, i) = (row[:3] for row in m)
    tr = a + e + i
    if tr > 0:
        s = 2 * math.sqrt(tr + 1)
        w, x, y, z = s / 4, (h - f) / s, (c - g) / s, (d - b) / s
    elif a >= e and a >= i:
        s = 2 * math.sqrt(1 + a - e - i)
        w, x, y, z = (h - f) / s, s / 4, (b + d) / s, (c + g) / s
    elif e >= i:
        s = 2 * math.sqrt(1 + e - a - i)
        w, x, y, z = (c - g) / s, (b + d) / s, s / 4, (f + h) / s
    else:
        s = 2 * math.sqrt(1 + i - a - e)
        w, x, y, z = (d - b) / s, (c + g) / s, (f + h) / s, s / 4
    v = math.sqrt(x * x + y * y + z * z)
    return (math.degrees(2 * math.atan2(v, w)), (x / v, y / v, z / v)) if v > 1e-15 else (0.0, (0.0, 0.0, 1.0))


def moved(b, m: list[list[float]], api: list[str]):
    """``b`` moved by the rigid 3x4 world matrix ``m``: rotate_shape about the world origin, then translate_shape
    (exact; transform_rsolid takes any affine map and turns analytic faces into B-splines)."""
    angle, axis = _axis_angle(m)
    out = _call(api, "rotate_shape", b, angle, axis=axis, origin=(0.0, 0.0, 0.0)) if angle else b
    return _call(api, "translate_shape", out, tuple(float(row[3]) for row in m))


def _index(b, kind) -> TopTools_IndexedMapOfShape:
    index = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(raw(b), kind, index)
    return index


def _own(b, kind, shapes: list) -> list:
    """The SDK sub-shapes of the solid ``b`` at the TopExp::MapShapes indices of ``shapes`` (sub-shapes of raw(b))."""
    index = _index(b, kind)
    found = [index.FindIndex(s) for s in shapes]
    if not all(found):
        raise ValueError("a selected sub-shape is not part of the body")
    get = b.get_edges if kind == TopAbs_EDGE else b.get_faces
    return [get(i - 1) for i in found]


def hollow(b, faces: list, t: float, api: list[str]):
    """The kernel's shell: inward offset with intersection joins and the open faces removed; no open face: the
    solid minus that offset."""
    out = _call(api, "offset_rsolid", b, -t, openings=_own(b, TopAbs_FACE, faces), kind="INTERSECTION")
    return out if faces else _call(api, "cut_rsolid", b, out, skip_non_intersecting=False)


def feature(o: dict, b, ctx, api: list[str]):
    return compose.feature(sys.modules[__name__], o, b, ctx, api)


def edge_op(kind: str, b, edges: list, size: float, api: list[str]):
    """Fillet / chamfer the body's own edges, per solid of the body: the SDK edge at each selected OCP edge's
    MapShapes index of raw(solid); a solid none of whose edges is selected is kept."""
    parts = _parts(b)
    mine = [edges] if len(parts) == 1 else [[e for e in edges if ix.FindIndex(e)] for ix in
                                             (_index(p, TopAbs_EDGE) for p in parts)]
    if sum(map(len, mine)) != len(edges):
        raise ValueError("a selected edge is not part of the body")
    return _of([_call(api, f"{kind}_rsolid", p, _own(p, TopAbs_EDGE, es), size) if es else p
                for p, es in zip(parts, mine)])
