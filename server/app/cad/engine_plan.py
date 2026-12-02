"""ModelSpec -> tool plans: the create plan and the edit plan of the unified CAD tools (cad_engines/protocol.py).

The isolated CAD tool workers (``cad_engines/protocol.py``, ``nexurgy.cad-engine/3``) execute world-frame millimetre
ops with explicit planes and axes; this module is the one place where ModelSpec conventions become those ops, so no
library default can reinterpret them:

- :func:`lower` states the ModelSpec semantics (as the in-process kernel of ``4d4588c`` defined them) without
  geometry, one protocol op per ModelSpec op (same id): box ``at`` = bottom-face centre, named planes / ``Workplane``
  / ``DatumRef`` frames (:mod:`app.cad.datums`), body ``rotate`` and ``transform`` placement, extrude ``offset`` /
  ``at`` / ``rotate_profile``,
  bent plates as the prism of their outline, revolve (axial, radial) profiles with arcs and inner loops, line / arc
  sweep chains in the kernel's section frame, space sweeps (exact path + the frame law's auxiliary spine), coils (the
  exact centre line in the cylinder's parameters), native / ordered / bounded_c1 lofts, holes (entries, backoff,
  counterbore / countersink, ``flush_entry`` measured by the worker), cuts that must remove material, patterns (the
  target's tool + rigid world copies), text (the font the planner resolved, attached to the job as a file with its
  SHA-256), shells, fillet / chamfer edge groups resolved by the worker on the body, and the surface-body ops (faces,
  open shells, fills; sew, remove_faces, thicken: protocol "Surface ops", 11-05-surface-body-lifecycle). Through
  tools reach past every corner of the current part's box + 1 mm (the box is tracked analytically and conservatively:
  a longer tool cuts the same material). The planner computes every law (coil centre line, frame-law spine,
  bounded-loft rows) and sends plain numbers. A spec on an imported STEP base lowers to an edit of the base's exact
  bytes (``Plan.base``; ``Plan.prepare = "base"`` when the worker must fuse / fix it first, as the kernel imports it).
  What remains a ``problem`` is an invalid design (``no_body``, ``datum_missing``, ``hole_missed``,
  ``unsupported_font``, ...). ``units='inch'`` scales the lowered plan once (lengths × 25.4; weights, knots, angles, a
  sphere patch's latitudes and coil turn angles never scale).
- :func:`refinement` turns a parameter edit of a parent spec into edit ops on the parent's exact geometry: each
  modifying op is preceded by a ``require`` anchor checked on the parent STEP, edge selections carry the exact count
  measured on it, and the scope says which earlier ops were rebuilt. An appended surface op (faces added, sew,
  remove_faces, thicken) acts on the body as it is and is planned as itself; the parent may be a surface. Removed /
  reordered ops and edits whose effect cannot be confined are problems (the modeling loop then rebuilds).

Edge counts, cylinder anchors and point probes are measured with the workers' own queries (``cad_engines/query.py``),
so the planner and every route agree by construction. Nothing here generates a design: the parent is read from its
exact STEP; an op's tool solids are its plan's analytic tool made by the ``ocp`` route's own builders (the solids the
worker adds or cuts); and the material just before an op, which a point probe needs when no cylinder of the op binds
it, is the ``ocp`` worker build of the ops before it (:func:`app.cad.ocp_build.build`, or the caller's ``build``).
"""

from __future__ import annotations

import hashlib
import math
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse

from cad_engines import query, route_ocp
from cad_engines.ocp import made, run_boolean
from cad_engines.ocp.commit import prepare_base
from cad_engines.protocol import ANCHOR_TOL, PROTOCOL, PlanError, validate_request

from . import datums as dt
from .tool_registry import plan_needs, sha256_file
from .assembly_model import IDENTITY, Matrix4, apply, apply_dir, compose, invert
from .assembly_step import read_shape
from .bounded_loft import section_data as bounded_section_data
from .coil_occ import coil_data
from .occ import props, topo
from .ops import (BODY_TYPES, SURFACE_BODY_OPS, SURFACE_BODY_TYPES, HoleOp, ModelSpec, hole_positions, hole_world_frame,
                  plane_refs)
from .space_sweep_occ import bspline_dict, curve_dict
from .sketch import (Frame, Seg, bent_plate_layout, cross3, dot3, loft_wire_loops, profile_loops, resolve_loop, unit3,
                     wire_loop)

INCH = 25.4
HOLE_BACKOFF = 0.01  # mm a hole / cut tool starts before its entry
THROUGH_MARGIN = 1.0  # mm a through tool reaches past the part's box
Box = tuple[list[float], list[float]]
MODES = {"new": "new", "add": "add", "subtract": "cut", "intersect": "common"}


@dataclass
class Plan:
    """Create plan: protocol ``ops`` (world frame, mm; one per ModelSpec op, same id), one ``features`` entry per
    ModelSpec op (``ir_ops`` it lowered to, ``anchors``, analytic ``tool`` shapes, ``bounds``), scheduling ``needs``,
    the part's conservative ``bounds``, ``base`` (the imported STEP base's SHA-256: the ops then edit those exact bytes)
    with ``prepare`` (``"base"``: the worker fuses / fixes the input first), ``files`` (job file name -> the local file
    the runner attaches, e.g. a text op's font), ``warnings`` (what the kernel would report as warnings, e.g.
    ``font_substituted``) and ``problems`` (empty = lowerable)."""

    ops: list[dict] = field(default_factory=list)
    features: list[dict] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)
    bounds: list[list[float]] | None = None
    problems: list[dict] = field(default_factory=list)
    base: str | None = None
    prepare: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    warnings: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class Refinement:
    """Edit plan: ``ops`` on body ``part`` (the parent's exact geometry), the edited ``targets``, the declared
    ``scope`` (``local`` or ``dependency_rebuild:<op ids>``) and ``problems`` (empty = applicable)."""

    ops: list[dict] = field(default_factory=list)
    targets: list[dict] = field(default_factory=list)
    scope: str = "local"
    problems: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


class _Problem(Exception):
    """An op the plan cannot lower: ``code``, ``detail`` and the failure's structured ``details`` (None: none)."""

    def __init__(self, code: str, detail: str, details: dict[str, Any] | None = None):
        super().__init__(detail)
        self.code, self.detail, self.details = code, detail, details


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _l(v: Sequence[float]) -> list[float]:
    return [float(c) + 0.0 for c in v]


def _neg(v: Sequence[float]) -> tuple[float, float, float]:
    return (-v[0], -v[1], -v[2])


def _plane(f: Frame) -> dict:
    return {"origin": _l(f.origin), "normal": _l(f.z), "xdir": _l(f.x)}


def _plane_frame(p: dict) -> Frame:
    return Frame.make(p["origin"], p["normal"], p["xdir"])


def _union(a: Box | None, b: Box | None) -> Box | None:
    if a is None or b is None:
        return a or b
    return [min(x, y) for x, y in zip(a[0], b[0])], [max(x, y) for x, y in zip(a[1], b[1])]


def _overlap(a: Box | None, b: Box | None, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return True  # unknown extent: assume it interacts
    return all(a[0][k] <= b[1][k] + tol and b[0][k] <= a[1][k] + tol for k in range(3))


def _corners(b: Box) -> list[tuple[float, float, float]]:
    return [(x, y, z) for x in (b[0][0], b[1][0]) for y in (b[0][1], b[1][1]) for z in (b[0][2], b[1][2])]


def _box_of(points: Sequence[Sequence[float]]) -> Box:
    return [min(p[k] for p in points) + 0.0 for k in range(3)], [max(p[k] for p in points) + 0.0 for k in range(3)]


def _grown(b: Box, d: float) -> Box:
    return [c - d for c in b[0]], [c + d for c in b[1]]


def _circumcircle(a: Sequence[float], m: Sequence[float], b: Sequence[float]) -> tuple[list[float], float]:
    ax, ay, bx, by, cx, cy = a[0], a[1], m[0], m[1], b[0], b[1]
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    return [ux, uy], math.hypot(ax - ux, ay - uy)


def _circumcircle3(a: Sequence[float], m: Sequence[float], b: Sequence[float]) -> tuple[list[float], float]:
    """Centre and radius of the circle through three world points (an ``arc3`` of a sweep path chain)."""
    p, q = [x - y for x, y in zip(a, b)], [x - y for x, y in zip(m, b)]
    n = cross3(p, q)
    w = cross3([dot3(p, p) * qk - dot3(q, q) * pk for pk, qk in zip(p, q)], n)
    c = [bk + wk / (2.0 * dot3(n, n)) for bk, wk in zip(b, w)]
    return c, math.dist(c, a)


_FONT_SHA: dict[tuple[str, int, int], str] = {}


def _font_file(path: str) -> tuple[str, str]:
    """(job file name, SHA-256) of a resolved font file; the hash is cached by path, size and mtime (a CJK collection
    is tens of MB)."""
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)
    if key not in _FONT_SHA:
        _FONT_SHA[key] = sha256_file(Path(path))
    sha = _FONT_SHA[key]
    return f"font-{sha[:16]}{Path(path).suffix.lower()}", sha


# --------------------------------------------------------------------------- #
# Profiles and curves -> protocol loops
# --------------------------------------------------------------------------- #


def _loop(segs: Sequence[Seg]) -> dict:
    """A resolved loop as a protocol LOOP: one full arc = circle, lines only = polygon, else a segment chain (arcs
    through their mid points, as the kernel's three-point arcs)."""
    if len(segs) == 1 and segs[0].kind == "arc":
        return {"circle": {"c": _l(segs[0].center), "r": segs[0].radius}}
    if all(s.kind == "line" for s in segs):
        return {"polygon": [_l(s.p0) for s in segs]}
    return {"segments": [_seg(s) for s in segs]}


def _seg(s: Seg) -> dict:
    """One resolved segment as a protocol SEG (an arc through its mid point)."""
    if s.kind == "line":
        return {"line": [_l(s.p0), _l(s.p1)]}
    if s.curve is not None:
        return {"bspline": bspline_dict(s.curve)}
    return {"arc3": [_l(s.p0), _l(s.point(0.5)), _l(s.p1)]}


def _profile(p: Any) -> dict:
    if p.kind == "ellipse":
        return {"outer": {"ellipse": {"c": [0.0, 0.0], "a": float(p.a), "b": float(p.b)}}, "inner": []}
    outer, holes = profile_loops(p)
    return {"outer": _loop(outer), "inner": [_loop(h) for h in holes]}


def _wire(p: Any) -> dict:
    """A surface op's outline as a protocol WIRE: its closed LOOP, or ``{"open": [SEG, ...]}`` of a ``curve`` chain."""
    segs, closed = wire_loop(p)
    if closed:
        return _profile(p)["outer"] if p.kind == "ellipse" else _loop(segs)
    return {"open": [_seg(s) for s in segs]}


def _as_loop(w: dict) -> dict:
    """A WIRE as a LOOP for the bounds (an open chain's segments bound it the same way)."""
    return {"segments": w["open"]} if "open" in w else w


def _scaled_loop(lp: dict, s: float) -> dict:
    """A loop with every plane coordinate and length × ``s``."""
    (kind, v), = lp.items()
    if kind == "circle":
        return {"circle": {"c": [s * c for c in v["c"]], "r": s * v["r"]}}
    if kind == "ellipse":
        return {"ellipse": {"c": [s * c for c in v["c"]], "a": s * v["a"], "b": s * v["b"]}}
    if kind == "polygon":
        return {"polygon": [[s * c for c in p] for p in v]}
    segs = []
    for sg in v:
        (sk, sv), = sg.items()
        segs.append({sk: {**sv, "poles": [[s * c for c in p] for p in sv["poles"]]}} if sk == "bspline"
                    else {sk: [[s * c for c in p] for p in sv]})
    return {"segments": segs}


def _loop_box(lp: dict) -> tuple[float, float, float, float]:
    """Conservative (u0, v0, u1, v1) of a loop: arcs by their whole circle, curves by their control points."""
    (kind, v), = lp.items()
    if kind == "circle":
        (cu, cv), r = v["c"], v["r"]
        return cu - r, cv - r, cu + r, cv + r
    if kind == "ellipse":
        (cu, cv), a, b = v["c"], v["a"], v["b"]
        return cu - a, cv - b, cu + a, cv + b
    pts: list[Sequence[float]] = list(v) if kind == "polygon" else []
    for s in v if kind == "segments" else []:
        (sk, sv), = s.items()
        if sk == "line":
            pts += sv
        elif sk == "bspline":
            pts += sv["poles"]
        else:
            (cu, cv), r = _circumcircle(*sv)
            pts += [(cu - r, cv - r), (cu + r, cv + r)]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def _reach(lp: dict) -> float:
    """Largest distance of a loop's conservative box from the plane origin."""
    u0, v0, u1, v1 = _loop_box(lp)
    return max(math.hypot(u, v) for u in (u0, u1) for v in (v0, v1))


def _loop_circles(lp: dict) -> list[tuple[list[float], float]]:
    """(centre, radius) of the circles and arcs of a loop (the cylindrical walls a prism of it has)."""
    (kind, v), = lp.items()
    if kind == "circle":
        return [(v["c"], v["r"])]
    if kind == "segments":
        return [_circumcircle(*s["arc3"]) for s in v if "arc3" in s]
    return []


def _loop_lines(lp: dict) -> list[tuple[Sequence[float], Sequence[float]]]:
    """The straight edges of a loop (polygon edges, line segments)."""
    (kind, v), = lp.items()
    if kind == "polygon":
        return list(zip(v, v[1:] + v[:1]))
    return [tuple(s["line"]) for s in v if "line" in s] if kind == "segments" else []


# --------------------------------------------------------------------------- #
# Protocol shapes: bounds, cylinders, rigid / similarity moves
# --------------------------------------------------------------------------- #


def _axis_disc(o: Sequence[float], d: Sequence[float], r: float) -> Box:
    e = [r * math.sqrt(max(0.0, 1.0 - c * c)) for c in d]
    return [o[k] - e[k] for k in range(3)], [o[k] + e[k] for k in range(3)]


def _along(o: Sequence[float], d: Sequence[float], t: float) -> list[float]:
    return [o[i] + t * d[i] for i in range(3)]


def shape_bounds(sh: dict) -> Box:
    """A conservative world box of a protocol shape (a through tool sized from it only gets longer)."""
    k = sh["op"]
    if k == "box":
        o, s = sh["origin"], sh["size"]
        return _l(o), [o[i] + s[i] for i in range(3)]
    if k == "prism":
        f, (u0, v0, u1, v1) = _plane_frame(sh["plane"]), _loop_box(sh["profile"]["outer"])
        return _box_of([f.point(u, v, w) for u in (u0, u1) for v in (v0, v1) for w in (0.0, sh["height"])])
    if k in ("cylinder", "cone"):
        o, d = sh["axis"]["origin"], unit3(sh["axis"]["dir"])
        r0, r1 = (sh["r"], sh["r"]) if k == "cylinder" else (sh["r1"], sh["r2"])
        return _union(_axis_disc(o, d, r0), _axis_disc(_along(o, d, sh["length"]), d, r1))  # type: ignore[return-value]
    if k == "revolve":  # the cylinder about the axis over the profile's axial range, radius its largest v
        o, d = sh["axis"]["origin"], unit3(sh["axis"]["dir"])
        u0, _, u1, r = _loop_box(sh["profile"]["outer"])
        return _union(_axis_disc(_along(o, d, u0), d, r), _axis_disc(_along(o, d, u1), d, r))  # type: ignore[return-value]
    if k == "coil":  # the pole hull holds the centre line: heights within the poles' v, grown by the section
        f, m = _plane_frame(sh["plane"]), _reach(sh["section"]["loop"])
        vs = [p[1] for p in sh["centre"]["poles"]]
        return _union(_axis_disc(f.point(0, 0, min(vs) - m), f.z, sh["radius"] + m),  # type: ignore[return-value]
                      _axis_disc(f.point(0, 0, max(vs) + m), f.z, sh["radius"] + m))
    if k == "loft":
        pts = []
        for s in sh["sections"]:
            f = _plane_frame(s["plane"])
            if "pieces" in s:  # bounded_c1: the patches lie in the hull of their mapped piece poles
                pts += [f.point(*p) for seg in s["pieces"] for pc in seg for p in pc["poles"]]
                continue
            u0, v0, u1, v1 = _loop_box(s["loop"])
            pts += [f.point(u, v) for u in (u0, u1) for v in (v0, v1)]
        lo, hi = _box_of(pts)
        if sh["ruled"] or sh.get("interpolation") == "bounded_c1":
            return lo, hi
        pad = [0.5 * (hi[i] - lo[i]) for i in range(3)]  # a smooth loft may bulge between its sections
        return [lo[i] - pad[i] for i in range(3)], [hi[i] + pad[i] for i in range(3)]
    if k == "sweep":
        prof, path = _reach(sh["profile"]["outer"]), sh["path"]
        out = None  # each segment's box (an arc's: its circle's, a curve's: its poles') grown by the profile's reach
        for seg in path["space"]["curves"] if "space" in path else path["segments"]:
            (kind, v), = seg.items()
            if kind == "arc3":
                c, r = _circumcircle3(*v)
                b = ([c[i] - r for i in range(3)], [c[i] + r for i in range(3)])
            else:
                b = _box_of(v["poles"] if kind == "bspline" else v)
            out = _union(out, _grown(b, prof))
        return out  # type: ignore[return-value]
    raise ValueError(f"no bounds for {k}")


def shape_cylinders(sh: dict) -> list[dict]:
    """The cylindrical faces a protocol shape is bounded by, as ``{axis, r}`` (cylinders, circles and arcs of prism
    profiles, revolve profile edges at a constant radius)."""
    k = sh["op"]
    if k == "cylinder":
        return [{"axis": sh["axis"], "r": sh["r"]}]
    if k == "prism":
        f, p = _plane_frame(sh["plane"]), sh["profile"]
        return [{"axis": {"origin": _l(f.point(*c)), "dir": _l(f.z)}, "r": r}
                for lp in [p["outer"], *p["inner"]] for c, r in _loop_circles(lp)]
    if k == "revolve":
        p = sh["profile"]
        return [{"axis": sh["axis"], "r": a[1]} for lp in [p["outer"], *p["inner"]] for a, b in _loop_lines(lp)
                if a[1] > 0 and abs(a[1] - b[1]) < 1e-12 and abs(a[0] - b[0]) > 1e-9]
    return []


def _rect(sx: float, sy: float) -> dict:
    return {"polygon": [[0.0, 0.0], [sx, 0.0], [sx, sy], [0.0, sy]]}


class Sim:
    """p -> m·(s·p) with ``m`` rigid: points move, directions turn, lengths and plane coordinates scale by ``s``;
    weights, knots, counts and angles (a coil centre line's turn angle u too) never change (units, rigid pattern
    copies, body placement)."""

    def __init__(self, m: Matrix4 = IDENTITY, s: float = 1.0):
        self.m, self.s = m, s
        self.turns = any(abs(m[i][j] - (1.0 if i == j else 0.0)) > 1e-12 for i in range(3) for j in range(3))
        self.identity = not self.turns and s == 1.0 and all(m[i][3] == 0.0 for i in range(3))

    def point(self, p: Sequence[float]) -> list[float]:
        return _l(apply(self.m, (self.s * p[0], self.s * p[1], self.s * p[2])))

    def dir(self, d: Sequence[float]) -> list[float]:
        return _l(apply_dir(self.m, (d[0], d[1], d[2])))

    def plane(self, p: dict) -> dict:
        return {"origin": self.point(p["origin"]), "normal": self.dir(p["normal"]), "xdir": self.dir(p["xdir"])}

    def axis(self, a: dict) -> dict:
        return {"origin": self.point(a["origin"]), "dir": self.dir(a["dir"])}

    def loop(self, lp: dict) -> dict:
        return _scaled_loop(lp, self.s)

    def profile(self, p: dict) -> dict:
        return {"outer": self.loop(p["outer"]), "inner": [self.loop(h) for h in p.get("inner") or []]}

    def wire(self, w: dict) -> dict:
        """A WIRE (a LOOP, or an open chain of its segments)."""
        return {"open": self.loop({"segments": w["open"]})["segments"]} if "open" in w else self.loop(w)

    def curve3(self, c: dict) -> dict:
        """A 3D space curve (``line`` / ``bspline``): its points move (weights and knots stay)."""
        if "line" in c:
            return {"line": [self.point(q) for q in c["line"]]}
        return {"bspline": {**c["bspline"], "poles": [self.point(q) for q in c["bspline"]["poles"]]}}

    def copy(self, c: Sequence[Sequence[float]]) -> list[list[float]]:
        """A rigid world copy (3 × 4 rows) as the same motion of the moved, scaled part: m · S·c·S⁻¹ · m⁻¹."""
        t = tuple((*r[:3], self.s * r[3]) for r in c[:3]) + ((0.0, 0.0, 0.0, 1.0),)
        return [_l(r) for r in compose(compose(self.m, t), invert(self.m))[:3]]  # type: ignore[arg-type]

    def box(self, b: Box | None) -> list[list[float]] | None:
        if b is None:
            return None
        lo, hi = _box_of([self.point(c) for c in _corners(b)]) if not self.identity else b
        return [list(lo), list(hi)]

    def select(self, sel: dict) -> dict:
        """A moved edge selection (GROUP: its ``near`` point; SELECT: also its direction and the box around the moved
        box)."""
        near = {"near": self.point(sel["near"])} if sel.get("near") is not None else {}
        if "group" in sel:
            return {**sel, **near}
        return {**sel, "line_dir": None if sel.get("line_dir") is None else self.dir(sel["line_dir"]),
                "within": self.box(sel.get("within")), **near}

    def hole(self, h: dict) -> dict:
        s = self.s
        cb, cs = h["counterbore"], h["countersink"]
        return {**h, "entries": [{"at": self.point(e["at"]), "dir": self.dir(e["dir"]), "length": s * e["length"]}
                                 for e in h["entries"]], "r": s * h["r"], "backoff": s * h["backoff"],
                "counterbore": None if cb is None else {"r": s * cb["r"], "depth": s * cb["depth"]},
                "countersink": None if cs is None else {"r": s * cs["r"], "h": s * cs["h"]}}

    def shape(self, sh: dict) -> dict:
        """A protocol op (shape, hole, pattern, text, shell, fillet / chamfer, surface op) moved; a turned box
        becomes the equal prism."""
        if self.identity:
            return sh
        out, k, s = dict(sh), sh.get("op"), self.s
        if k == "box":
            size = [s * c for c in sh["size"]]
            if not self.turns:
                out.update(origin=self.point(sh["origin"]), size=size)
            else:
                out = {key: v for key, v in sh.items() if key not in ("size", "origin")}
                out.update(op="prism", plane={"origin": self.point(sh["origin"]), "normal": self.dir((0, 0, 1)),
                                              "xdir": self.dir((1, 0, 0))},
                           profile={"outer": _rect(size[0], size[1]), "inner": []}, height=size[2])
        elif k == "prism":
            out.update(plane=self.plane(sh["plane"]), profile=self.profile(sh["profile"]), height=s * sh["height"])
        elif k == "cylinder":
            out.update(axis=self.axis(sh["axis"]), r=s * sh["r"], length=s * sh["length"])
        elif k == "cone":
            out.update(axis=self.axis(sh["axis"]), r1=s * sh["r1"], r2=s * sh["r2"], length=s * sh["length"])
        elif k == "revolve":
            out.update(axis=self.axis(sh["axis"]), radial=self.dir(sh["radial"]), profile=self.profile(sh["profile"]))
        elif k in ("loft", "surface_loft"):
            out.update(sections=[{"plane": self.plane(x["plane"]), **(
                {"pieces": [[{**pc, "poles": [[s * c for c in p] for p in pc["poles"]]} for pc in seg] for seg in x["pieces"]]}
                if "pieces" in x else {"loop": self.loop(x["loop"])})} for x in sh["sections"]])
        elif k == "sweep":
            path = sh["path"]
            if "space" in path:
                sp = path["space"]
                aux = {"params": [s * t for t in sp["aux"]["params"]],
                       "points": [self.point(q) for q in sp["aux"]["points"]]}
                path = {"space": {"curves": [self.curve3(c) for c in sp["curves"]], "aux": aux}}
            else:
                path = {"segments": [{kind: [self.point(q) for q in pts]} for seg in path["segments"]
                                     for kind, pts in seg.items()]}
            out.update(path=path, plane=self.plane(sh["plane"]), profile=self.profile(sh["profile"]))
        elif k == "coil":
            c, slab = sh["centre"], sh["slab"]
            out.update(plane=self.plane(sh["plane"]), radius=s * sh["radius"],
                       centre={**c, "poles": [[u, s * v] for u, v in c["poles"]]},
                       section={"plane": self.plane(sh["section"]["plane"]), "loop": self.loop(sh["section"]["loop"])},
                       slab=None if slab is None else {"length": s * slab["length"], "r": s * slab["r"]})
        elif k == "hole":
            out.update(self.hole(sh))
        elif k == "pattern":
            b = sh["base"]
            out.update(base={**b, "hole": self.hole(b["hole"])} if isinstance(b, dict) else [self.shape(x) for x in b],
                       copies=[self.copy(c) for c in sh["copies"]])
        elif k == "text":
            out.update(plane=self.plane(sh["plane"]), size=s * sh["size"], depth=s * sh["depth"], backoff=s * sh["backoff"])
        elif k == "shell":
            out.update(thickness=s * sh["thickness"], open=[self.dir(d) for d in sh["open"]],
                       walls=[{"normal": self.dir(w["normal"]), "thickness": s * w["thickness"]} for w in sh["walls"]])
        elif k in ("fillet", "chamfer"):
            out.update(edges=self.select(sh["edges"]), **({"r": s * sh["r"]} if k == "fillet" else {"d": s * sh["d"]}))
        elif k == "face" and "patch" in sh:  # radius and heights scale; a sphere's span is latitudes, angles never do
            p = sh["patch"]
            out["patch"] = {**p, "plane": self.plane(p["plane"]), "r": s * p["r"],
                            "span": list(p["span"]) if p["kind"] == "sphere" else [s * v for v in p["span"]]}
        elif k == "face":
            out.update(plane=self.plane(sh["plane"]), profile=self.profile(sh["profile"]))
        elif k == "surface_extrude":
            out.update(plane=self.plane(sh["plane"]), wire=self.wire(sh["wire"]), height=s * sh["height"])
        elif k == "surface_revolve":
            out.update(axis=self.axis(sh["axis"]), radial=self.dir(sh["radial"]), wire=self.wire(sh["wire"]))
        elif k == "fill":
            out["boundary"] = [{**b, "curve": self.curve3(b["curve"])} for b in sh["boundary"]]
        elif k == "remove_faces":
            out["faces"] = [{"normal": self.dir(f["normal"])} if "normal" in f else {"near": self.point(f["near"])}
                            for f in sh["faces"]]
        elif k in ("sew", "thicken"):
            key = "tolerance" if k == "sew" else "thickness"
            out[key] = s * sh[key]
        return out

    def feature(self, f: dict) -> dict:
        if self.identity:
            return {**f, "bounds": None if f["bounds"] is None else [list(f["bounds"][0]), list(f["bounds"][1])]}
        a = dict(f["anchors"])
        if "cylinders" in a:
            a["cylinders"] = [{"axis": self.axis(c["axis"]), "r": self.s * c["r"]} for c in a["cylinders"]]
        if "axes" in a:
            a.update(axes=[self.axis(x) for x in a["axes"]], r=self.s * a["r"])
        if "plane" in a:
            a["plane"] = self.plane(a["plane"])
        if "edges" in a:
            a["edges"] = self.select(a["edges"])
        return {**f, "anchors": a, "tool": None if f["tool"] is None else [self.shape(sh) for sh in f["tool"]],
                "bounds": self.box(f["bounds"])}


def _validate(ops: list[dict], edit: bool, prepare: str | None = None) -> str | None:
    inp = {"path": "part.step", "sha256": "0" * 64, "format": "step", **({"prepare": prepare} if prepare else {})}
    req = {"protocol": PROTOCOL, "job_id": "plan", "tool": "ocp", "ops": ops, "input": inp if edit else None,
           "outputs": ["step"]}
    try:
        validate_request(req)
    except PlanError as exc:
        return f"{exc.op or '-'}: {exc}"
    return None


def _spec(s: ModelSpec | dict) -> ModelSpec:
    return s if isinstance(s, ModelSpec) else ModelSpec.model_validate(s)


# --------------------------------------------------------------------------- #
# Lowering
# --------------------------------------------------------------------------- #


class _Lowering:
    """The ModelSpec replay without geometry: per ModelSpec op one protocol op, its analytic tool, the part's
    conservative box."""

    def __init__(self, spec: ModelSpec, mm: float, base_bounds: Box | None = None):
        self.spec, self.mm = spec, mm  # mm: one millimetre in spec units (HOLE_BACKOFF, THROUGH_MARGIN are millimetres)
        self.by_id = {op.id: op for op in spec.ops}
        self.transforms: dict[str, list[Any]] = {}
        for op in spec.ops:
            if op.type == "transform" and not op.suppressed:
                target = self.by_id.get(op.target)
                if target is not None and target.type in BODY_TYPES:
                    self.transforms.setdefault(op.target, []).append(op)
        self.ops: list[dict] = []
        self.features: list[dict] = []
        self.problems: list[dict] = []
        self.warnings: list[dict] = []
        self.files: dict[str, str] = {}
        self.bounds: Box | None = base_bounds  # an imported base: the ops edit it

    # -- frames ------------------------------------------------------------ #

    def _known(self, op: Any) -> dict | None:
        return dt.op_datums(self.spec, upto=op.id) if isinstance(getattr(op, "plane", None), dt.DatumRef) else None

    def _frame(self, op: Any, rotate: float = 0.0) -> Frame:
        """The kernel's ``_frame(op.plane, op.offset, op.at, rotate)`` (extrude, cut, bent plate, text)."""
        try:
            return dt.placed_frame(op.plane, op.offset, op.at, rotate, self._known(op))
        except dt.DatumError as exc:
            raise _Problem("datum_missing", str(exc)) from exc
        except ValueError as exc:
            raise _Problem("invalid_workplane", str(exc)) from exc

    # -- tools --------------------------------------------------------------- #

    def body_tool(self, op: Any) -> list[dict]:
        """The placed tool of a body op (its own shape, then ``rotate`` and transforms about the kernel's anchor)."""
        sh, frame = self._body_shape(op)
        m = dt.placement(op, self.transforms.get(op.id, []), dt.body_anchor(op, frame))
        return [Sim(m).shape(sh)]

    def _body_shape(self, op: Any) -> tuple[dict, Frame | None]:
        t = op.type
        if t == "box":
            (sx, sy, sz), (ax, ay, az) = op.size, op.at
            return {"op": "box", "size": [sx, sy, sz], "origin": [ax - sx / 2, ay - sy / 2, az]}, None
        if t == "cylinder":
            d = {"x": [1.0, 0, 0], "y": [0, 1.0, 0], "z": [0, 0, 1.0]}[op.axis]
            return {"op": "cylinder", "axis": {"origin": _l(op.at), "dir": _l(d)}, "r": op.radius, "length": op.height}, None
        if t == "extrude":
            f = self._frame(op, op.rotate_profile)
            return {"op": "prism", "plane": _plane(f), "profile": _profile(op.profile), "height": op.height}, f
        if t == "bent_plate":  # one prism of the line / arc outline
            f = self._frame(op)
            lay = bent_plate_layout(op.thickness, op.legs, op.bends, op.inner_radius, op.leg_length)
            outer = resolve_loop(lay.start, lay.segments, what="bent plate outline")
            return {"op": "prism", "plane": _plane(f), "profile": {"outer": _loop(outer), "inner": []},
                    "height": op.width}, f
        if t == "revolve":
            f = op.frame()  # x = axis, y = radial: profile (u axial, v radial)
            return {"op": "revolve", "axis": {"origin": _l(f.origin), "dir": _l(f.x)}, "radial": _l(f.y),
                    "profile": _profile(op.profile), "angle": op.angle}, None
        if t == "sweep":
            return self._sweep(op)
        if t == "loft":
            return self._loft(op)
        if t == "space_sweep":
            return self._space_sweep(op)
        if t == "coil":
            return self._coil(op), None
        raise ValueError(f"no tool plan for body type {t}")  # pragma: no cover - BODY_TYPES are all lowered

    def _sweep(self, op: Any) -> tuple[dict, Frame]:
        """A line path is the prism on the section frame; any other line / arc path is the world chain (an arc by its
        start, mid and end points) with the profile on the kernel's section frame at the path start."""
        try:
            pf, section, segs = dt.sweep_frames(op, self._known(op))
        except dt.DatumError as exc:
            raise _Problem("datum_missing", str(exc)) from exc
        prof = _profile(op.profile)
        if len(segs) == 1 and segs[0].kind == "line":
            return {"op": "prism", "plane": _plane(section), "profile": prof, "height": segs[0].length}, section
        chain = [{"line": [_l(pf.point(*g.p0)), _l(pf.point(*g.p1))]} if g.kind == "line"
                 else {"arc3": [_l(pf.point(*g.point(t))) for t in (0.0, 0.5, 1.0)]} for g in segs]
        return {"op": "sweep", "path": {"segments": chain}, "plane": _plane(section), "profile": prof}, section

    def _space_sweep(self, op: Any) -> tuple[dict, Frame]:
        """The exact path, the frame law's auxiliary spine and the section outline (an ellipse as its four rational
        quarters, as the kernel draws it) on the law's start frame."""
        law = op.law()
        f0 = law.frame_at(0.0)
        params, points = law.aux_spine()
        space = {"curves": [curve_dict(c) for c in law.geometry.curves],
                 "aux": {"params": [float(s) for s in params], "points": [_l(p) for p in points]}}
        return {"op": "sweep", "path": {"space": space}, "plane": _plane(f0),
                "profile": {"outer": _loop(profile_loops(op.profile)[0]), "inner": []}}, f0

    def _coil(self, op: Any) -> dict:
        """The coil law as plain data: :func:`app.cad.coil_occ.coil_data`, the numbers the kernel's coil builder gets."""
        return {"op": "coil", **coil_data(op.law(), op.frame(), op.section.kind, self.mm)}

    def _loft(self, op: Any) -> tuple[dict, Frame]:
        lay = op.layout()
        if op.interpolation == "bounded_c1":  # rows of Bezier pieces per section segment, as the kernel's builder
            return {"op": "loft", "sections": bounded_section_data(lay), "ruled": False, "pairing": "ordered",
                    "interpolation": "bounded_c1"}, lay.sections[0].frame
        sections = []
        for s, loop in zip(lay.sections, loft_wire_loops(lay)):
            f = s.frame
            if len(loop) == 1 and loop[0].kind == "arc":  # a full circle: its seam and sense as the kernel states them
                c = loop[0]
                seam = f.vector((c.p0[0] - c.center[0]) / c.radius, (c.p0[1] - c.center[1]) / c.radius)
                z = f.z if c.sweep > 0 else _neg(f.z)
                plane = {"origin": _l(f.point(*c.center)), "normal": _l(z), "xdir": _l(seam)}
                sections.append({"plane": plane, "loop": {"circle": {"c": [0.0, 0.0], "r": c.radius}}})
            else:
                sections.append({"plane": _plane(f), "loop": _loop(loop)})
        return {"op": "loft", "sections": sections, "ruled": op.ruled,
                "pairing": "ordered" if op.pairing == "ordered" else "default", "interpolation": "native"}, \
            lay.sections[0].frame

    def _through(self, p: Sequence[float], d: Sequence[float], what: str) -> float:
        """Tool length from ``p`` along ``d`` past every corner of the part's box + 1 mm (0 margin: it misses)."""
        if self.bounds is None:
            raise _Problem("no_body", f"a {what} needs an existing body")
        return max(dot3(tuple(c[k] - p[k] for k in range(3)), d) for c in _corners(self.bounds)) + THROUGH_MARGIN * self.mm

    def hole_op(self, op: HoleOp, length: float | None = None) -> tuple[dict, list[dict]]:
        """The protocol ``hole`` of every instance and its analytic tool pieces (bounds, anchors, edit recipes): bore
        (+ counterbore) cylinders from the backoff before each entry, the countersink cone and its mouth cylinder;
        ``depth`` deep, or past the part's box (``length`` given: a pattern sizes them for its farthest copy). A
        ``plane`` hole's backoff is analytic; a ``flush_entry`` hole's is measured by the worker on the body (its
        pieces here start at the plain backoff)."""
        _, _, d = hole_world_frame(op)
        r, r_max = op.diameter / 2.0, max(op.diameter, op.counterbore.diameter if op.counterbore else 0.0,
                                          op.countersink.diameter if op.countersink else 0.0) / 2.0
        backoff = HOLE_BACKOFF * self.mm
        if op.plane is not None:
            c = abs(dot3(op.plane.frame().z, d))
            if c < 0.05:
                raise _Problem("invalid_hole", "the hole axis is almost parallel to its entry face")
            backoff += r_max * math.sqrt(max(0.0, 1.0 - c * c)) / c
        cb = None if op.counterbore is None else {"r": op.counterbore.diameter / 2.0, "depth": op.counterbore.depth}
        cs = None
        if op.countersink is not None:  # the kernel's cone from the entry plus its mouth cylinder before it
            big = op.countersink.diameter / 2.0
            cs = {"r": big, "h": (big - r) / math.tan(math.radians(op.countersink.angle / 2.0))}
        entries, pieces = [], []
        positions = hole_positions(op)
        lengths = [length if length is not None else op.depth if op.depth is not None else self._through(p, d, "hole")
                   for p in positions]
        missed = [i for i, n in enumerate(lengths) if n <= THROUGH_MARGIN * self.mm and op.depth is None]
        if missed:
            raise _Problem("hole_missed", f"the through hole at {_l(positions[missed[0]])} points away from the part",
                           {"missed_instances": missed})
        for p, n in zip(positions, lengths):
            entries.append({"at": _l(p), "dir": _l(d), "length": n})
            start = {"origin": [p[k] - backoff * d[k] for k in range(3)], "dir": _l(d)}
            pieces.append({"op": "cylinder", "axis": start, "r": r, "length": n + backoff})
            if cb is not None:
                pieces.append({"op": "cylinder", "axis": start, "r": cb["r"], "length": cb["depth"] + backoff})
            if cs is not None:
                pieces += [{"op": "cone", "axis": {"origin": _l(p), "dir": _l(d)}, "r1": cs["r"], "r2": r, "length": cs["h"]},
                           {"op": "cylinder", "axis": start, "r": cs["r"], "length": backoff}]
        hole = {"op": "hole", "entries": entries, "r": r, "counterbore": cb, "countersink": cs, "backoff": backoff,
                "flush": bool(op.flush_entry) and op.plane is None}
        return hole, pieces

    def cut_tool(self, op: Any, length: float | None = None) -> list[dict]:
        """The profile prism from 0.01 mm outside the entry plane, against its normal ``depth`` deep or past the part."""
        f = self._frame(op, op.rotate_profile)
        n = length if length is not None else op.depth if op.depth is not None else self._through(f.origin, _neg(f.z), "cut")
        if n <= THROUGH_MARGIN * self.mm and op.depth is None:
            raise _Problem("cut_missed", f"the through cut from {_l(f.origin)} points away from the part")
        return [{"op": "prism", "plane": _plane(f.moved(w=-n)), "profile": _profile(op.profile),
                 "height": n + HOLE_BACKOFF * self.mm}]

    def select(self, op: Any) -> dict:
        """The kernel's edge group, resolved by the worker on the body before the op (GROUP)."""
        sel = op.edges
        if sel.near is None and sel.max_count is not None:
            self.warnings.append({"op": op.id, "code": "max_count_ignored", "detail": "max_count only applies together with near"})
        return {"group": sel.group, "near": None if sel.near is None else _l(sel.near),
                "max_count": None if sel.near is None else sel.max_count or 1, "count": None}

    # -- replay ---------------------------------------------------------------- #

    def run(self) -> None:
        if self.spec.base is not None and self.bounds is None:
            self.problems.append({"op": "F-00", "code": "base_step", "detail": "the imported base's bytes were not given"})
        for op in self.spec.ops:
            feat = {"id": op.id, "type": op.type, "ir_ops": [], "anchors": {}, "tool": None, "bounds": None}
            self.features.append(feat)
            if op.suppressed:
                feat["anchors"]["suppressed"] = True
                continue
            try:
                self._op(op, feat)
            except _Problem as exc:
                self.problems.append({"op": op.id, "code": exc.code, "detail": exc.detail,
                                      **({"details": exc.details} if exc.details else {})})

    def _shape_op(self, op_id: str, sh: dict, mode: str, feat: dict) -> None:
        """One shape op into ``part``: ``mode`` new for the first body (an add with no body yet is the first body)."""
        if self.bounds is None:
            if mode not in ("add", "new"):
                raise _Problem("no_body", f"nothing to {mode}: there is no body yet")
            mode = "new"
        self.ops.append({"id": op_id, "op": sh["op"], "body": "part", "mode": mode, **{k: v for k, v in sh.items() if k != "op"}})
        feat["ir_ops"].append(op_id)
        b = shape_bounds(sh)
        if mode == "new":
            self.bounds = b
        elif mode == "add":
            self.bounds = _union(self.bounds, b)
        elif mode == "common":
            self.bounds = ([max(x, y) for x, y in zip(self.bounds[0], b[0])],  # type: ignore[index]
                           [min(x, y) for x, y in zip(self.bounds[1], b[1])])  # type: ignore[index]

    def _body_op(self, op_id: str, o: dict, feat: dict, adds: Box | None = None) -> None:
        """One op on the existing body ``part`` (hole, pattern, text, shell, fillet, chamfer); ``adds``: the box of
        material it may add."""
        if self.bounds is None:
            raise _Problem("no_body", f"a {o['op']} needs an existing body")
        self.ops.append({"id": op_id, "op": o["op"], "body": "part", **{k: v for k, v in o.items() if k != "op"}})
        feat["ir_ops"].append(op_id)
        self.bounds = _union(self.bounds, adds)

    def _tooled(self, feat: dict, shapes: list[dict]) -> list[dict]:
        b = None
        for sh in shapes:
            b = _union(b, shape_bounds(sh))
        feat.update(tool=shapes, bounds=b)
        feat["anchors"]["cylinders"] = [c for sh in shapes for c in shape_cylinders(sh)]
        return shapes

    def _op(self, op: Any, feat: dict) -> None:
        t = op.type
        if t in BODY_TYPES:
            if op.mode == "new" and self.bounds is not None:
                raise _Problem("invalid_mode", "mode 'new' is only allowed for the first body")
            shapes = self._tooled(feat, self.body_tool(op))
            if t == "extrude" or (t == "sweep" and shapes[0]["op"] == "prism"):
                feat["anchors"]["plane"] = shapes[0]["plane"]
            self._shape_op(op.id, shapes[0], MODES[op.mode], feat)
        elif t == "hole":
            hole, pieces = self.hole_op(op)
            self._tooled(feat, pieces)
            _, _, d = hole_world_frame(op)
            feat["anchors"].update(axes=[{"origin": _l(p), "dir": _l(d)} for p in hole_positions(op)], r=op.diameter / 2.0,
                                   through=op.depth is None)
            self._body_op(op.id, hole, feat)
        elif t == "cut":
            shapes = self._tooled(feat, self.cut_tool(op))
            feat["anchors"]["plane"] = _plane(self._frame(op, op.rotate_profile))
            self._shape_op(op.id, {**shapes[0], "expect": {"removes": "cut_missed"}}, "cut", feat)
        elif t in ("fillet", "chamfer"):
            sel = self.select(op)
            feat["anchors"]["edges"] = sel
            self._body_op(op.id, {"op": t, "edges": sel, **({"r": op.radius} if t == "fillet" else {"d": op.distance})}, feat)
        elif t == "transform":
            target = self.by_id.get(op.target)
            if target is None or target.type not in BODY_TYPES:
                raise _Problem("transform_target", f"transform target {op.target} must be a body op")
            feat["anchors"]["applied_at"] = op.target  # placed with the target's tool
        elif t == "pattern":
            self._pattern(op, feat)
        elif t == "text":
            self._text(op, feat)
        elif t == "shell":
            self._body_op(op.id, {"op": "shell", "thickness": op.thickness, "open": [_l(unit3(d)) for d in op.open_faces],
                                  "walls": [{"normal": _l(unit3(w.normal)), "thickness": w.thickness}
                                            for w in op.face_thickness or []]}, feat)
        elif t in SURFACE_BODY_OPS:
            self._surface_op(op, feat)
        else:  # pragma: no cover - every ModelSpec op type is lowered
            raise ValueError(f"no tool plan for {t}")

    def _surface_op(self, op: Any, feat: dict) -> None:
        """A surface op (protocol "Surface ops"): its fields and a conservative box. Shapes go into ``part`` (mode new,
        or add: more faces in one compound); sew / remove_faces / thicken edit it (thicken adds up to its thickness
        around it)."""
        t = op.type
        if t == "face" and op.patch is not None:
            p, f = op.patch, op.patch.plane.frame()
            o = {"patch": {"kind": p.kind, "plane": _plane(f), "r": p.radius, "angles": list(p.angles),
                           "span": list(p.span), **({"half_angle": p.half_angle} if p.kind == "cone" else {})}}
            r = p.radius + (max(abs(v) for v in p.span) * abs(math.tan(math.radians(p.half_angle)))
                            if p.kind == "cone" else 0.0)
            lo, hi = (-p.radius, p.radius) if p.kind == "sphere" else p.span
            b = _union(_axis_disc(f.point(0, 0, lo), f.z, r), _axis_disc(f.point(0, 0, hi), f.z, r))
        elif t == "face":
            o = {"plane": _plane(self._frame(op, op.rotate_profile)), "profile": _profile(op.profile)}
            b = shape_bounds({"op": "prism", **o, "height": 0.0})
        elif t == "surface_extrude":
            o = {"plane": _plane(self._frame(op, op.rotate_profile)), "wire": _wire(op.profile), "height": op.height}
            b = shape_bounds({"op": "prism", "plane": o["plane"], "profile": {"outer": _as_loop(o["wire"])},
                              "height": op.height})
        elif t == "surface_revolve":
            f = op.frame()  # x = axis, y = radial: the wire in (u axial, v radial)
            o = {"axis": {"origin": _l(f.origin), "dir": _l(f.x)}, "radial": _l(f.y), "wire": _wire(op.profile),
                 "angle": op.angle}
            b = shape_bounds({"op": "revolve", "axis": o["axis"], "profile": {"outer": _as_loop(o["wire"])}})
        elif t == "surface_loft":  # the loft's own lowering (native / ordered / bounded_c1 sections)
            sh, _ = self._loft(op)
            o, b = {k: v for k, v in sh.items() if k != "op"}, shape_bounds(sh)
        elif t == "fill":
            curves = op.curves()
            o = {"boundary": [{"curve": curve_dict(c), "continuity": x.continuity}
                              for c, x in zip(curves, op.boundary)]}
            b = _box_of([q for c in curves for q in c.poles])
        elif t == "sew":
            o, b = {"tolerance": op.tolerance, "solidify": op.solidify}, None
        elif t == "remove_faces":
            o, b = {"faces": [{"normal": _l(unit3(x.normal))} if x.normal is not None else {"near": _l(x.near)}
                              for x in op.faces]}, None
        else:  # thicken
            o = {"thickness": op.thickness, "side": op.side, "join": op.join}
            b = None if self.bounds is None else _grown(self.bounds, op.thickness)
        if t in SURFACE_BODY_TYPES:
            if op.mode == "new" and self.bounds is not None:
                raise _Problem("invalid_mode", "mode 'new' is only allowed for the first body")
            mode = op.mode if self.bounds is not None else "new"
            self.ops.append({"id": op.id, "op": t, "body": "part", "mode": mode, **o})
            feat["ir_ops"].append(op.id)
            self.bounds = b if mode == "new" else _union(self.bounds, b)
        else:
            self._body_op(op.id, {"op": t, **o}, feat, adds=b)

    def _pattern(self, op: Any, feat: dict) -> None:
        """Copies 1 … n−1 of the target's tool (the target is copy 0) in ONE op with the target's boolean; through holes
        / cuts sized for the farthest copy, as the kernel does. A flush hole's copies reuse the backoffs the target
        hole measured."""
        target = self.by_id.get(op.target)
        if target is None or target.type not in BODY_TYPES | {"hole", "cut"}:
            raise _Problem("pattern_target", f"pattern target {op.target} must be a body, hole or cut op")
        if target.suppressed:
            return
        if getattr(target, "mode", None) == "intersect":
            raise _Problem("pattern_target", f"{target.id} intersects; an intersecting body cannot be patterned")
        mats = dt.pattern_matrices(op.layout)
        if target.type in BODY_TYPES:
            pieces = self.body_tool(target)
            base, mode = pieces, "cut" if target.mode == "subtract" else "add"
        elif target.type == "hole":
            _, _, d = hole_world_frame(target)
            n = target.depth if target.depth is not None else max(
                self._through(apply(m, p), apply_dir(m, d), "hole") for m in mats for p in hole_positions(target))
            hole, pieces = self.hole_op(target, n)
            base, mode = {"hole": {k: v for k, v in hole.items() if k != "op"},
                          "backoffs_of": target.id if hole["flush"] else None}, "cut"
        else:
            f = self._frame(target, target.rotate_profile)
            n = target.depth if target.depth is not None else max(
                self._through(apply(m, f.origin), apply_dir(m, _neg(f.z)), "cut") for m in mats)
            pieces = self.cut_tool(target, n)
            base, mode = pieces, "cut"
        self._tooled(feat, [Sim(m).shape(sh) for m in mats for sh in pieces])  # the expanded copies: bounds, edits
        self._body_op(op.id, {"op": "pattern", "mode": mode, "base": base, "copies": [[_l(r) for r in m[:3]] for m in mats]},
                      feat, adds=feat["bounds"] if mode == "add" else None)

    def _text(self, op: Any, feat: dict) -> None:
        """Lettering in the font the planner resolves (the kernel's ``resolve_font``), attached to the job as a file
        named by its SHA-256; engraved text starts 0.01 mm above the plane."""
        from . import text_geometry as tg

        if self.bounds is None:
            raise _Problem("no_body", "text needs an existing body: raised letters stand on a face, engraved ones cut into it")
        try:
            choice = tg.resolve_font(op.text, op.font)
        except tg.FontUnavailable as exc:
            raise _Problem("unsupported_font", exc.message, exc.details) from exc
        f = self._frame(op, op.rotation)
        name, sha = _font_file(choice.face.path)
        self.files[name] = choice.face.path
        if choice.substituted:
            reason = ("is not installed" if choice.reason == "not_installed"
                      else f"lacks {''.join(choice.missing[:12])}" if choice.missing else "cannot draw the text")
            self.warnings.append({"op": op.id, "code": "font_substituted",
                                  "detail": f"font {choice.requested} {reason}; the text was built in {choice.face.family}",
                                  "details": {**choice.brief(), "text": op.text, "impact": tg.SUBSTITUTION_IMPACT}})
        adds = None
        if op.depth > 0:  # in-plane half extents at most len(text) x size, normal extent 0 … depth
            e = len(op.text) * op.height
            adds = _box_of([f.point(u, v, w) for u in (-e, e) for v in (-e, e) for w in (0.0, op.depth)])
        feat.update(bounds=adds)
        feat["anchors"]["plane"] = _plane(f)
        self._body_op(op.id, {"op": "text", "plane": _plane(f), "string": op.text,
                              "font": {"path": name, "sha256": sha, "index": choice.face.index}, "size": op.height,
                              "depth": op.depth, "backoff": HOLE_BACKOFF * self.mm}, feat, adds=adds)


def _similarity(units: str) -> Sim:
    """Spec units -> world mm: lengths × 25.4 for inch."""
    if units not in ("mm", "inch"):
        raise ValueError("units must be 'mm' or 'inch'")
    return Sim(IDENTITY, INCH if units == "inch" else 1.0)


def _base_info(base_step: bytes) -> tuple[Box, str | None]:
    """The world-mm box of an imported base's STEP bytes (where its through tools must reach) and its ``prepare``:
    ``"base"`` when the worker must first fuse several solids or fix an invalid one (the kernel's base import). An
    imported base is never a surface: faces beside its solid are not part of it."""
    shape = read_shape(base_step)
    (lo, hi), solids = props.bbox(shape), topo.solids(shape)
    one_valid = len(solids) == 1 and topo.is_valid(solids[0])
    return ([float(c) for c in lo], [float(c) for c in hi]), None if one_valid else "base"


def lower(spec: ModelSpec | dict, *, units: str = "mm", base_step: bytes | None = None) -> Plan:
    """The create plan of ``spec`` (see the module docstring). ``units``: ``"mm"`` or ``"inch"`` (lengths × 25.4,
    once). ``base_step``: the imported base's bytes of a spec with a STEP base (its ops then edit them)."""
    sim, spec = _similarity(units), _spec(spec)
    start, prepare = None, None
    if spec.base is not None and base_step is not None:
        if hashlib.sha256(base_step).hexdigest() != spec.base.blob_sha256:  # not the base the spec names: no job
            return Plan(problems=[{"op": "F-00", "code": "base_hash_mismatch",
                                   "detail": "base bytes do not match base.blob_sha256"}], base=spec.base.blob_sha256)
        try:
            (lo, hi), prepare = _base_info(base_step)
        except Exception as exc:  # not a readable STEP: nothing lowers, the build reports the import failure
            return Plan(problems=[{"op": "F-00", "code": "base_import_failed", "detail": f"{exc}"[:300]}],
                        base=spec.base.blob_sha256)
        start = ([c / sim.s for c in lo], [c / sim.s for c in hi])  # spec units, as the replay tracks them
    lw = _Lowering(spec, 1.0 / sim.s, start)
    lw.run()
    ops = [sim.shape(o) for o in lw.ops]
    features = [sim.feature(f) for f in lw.features]
    problems = list(lw.problems)
    edit = spec.base is not None
    if not problems and ops:
        bad = _validate(ops, edit, prepare)
        if bad:
            problems.append({"op": None, "code": "invalid_plan", "detail": bad})
    return Plan(ops=ops, features=features, needs=sorted(plan_needs(ops, edit=edit, prepare=prepare is not None)),
                bounds=sim.box(lw.bounds), problems=problems, base=spec.base.blob_sha256 if edit else None,
                prepare=prepare if edit else None, files=dict(lw.files), warnings=list(lw.warnings))



# --------------------------------------------------------------------------- #
# Refinement
# --------------------------------------------------------------------------- #


def _comparable(op: Any) -> dict:
    d = op.model_dump(mode="json")
    d.pop("label", None)
    return d


# Bodies built as a pipe along a 3D spine (coil helix, space-sweep path + frame law): their section field.
PIPE_SECTION = {"coil": "section", "space_sweep": "profile"}


def _pipe_spine_changed(a: Any, b: Any) -> bool:
    """Whether an edit of a pipe body changes more than its section (its spine, frame law or placement, also when it
    only moves with a transform). A pipe builder approximates the pipe surface along the whole spine, so old and new
    pipes on different spines are two approximations running alongside each other: the recipe's booleans between
    them (remove the old, add the new) are not exact. On the same spine (a section-only edit) they are."""
    key = PIPE_SECTION.get(a.type)
    if key is None:
        return False
    da, db = _comparable(a), _comparable(b)
    return da[key] == db[key] or {k: v for k, v in da.items() if k != key} != {k: v for k, v in db.items() if k != key}


def _kind(op: Any, by_id: dict[str, Any]) -> str:
    """How an op changes material: ``add`` / ``sub`` / ``edge`` (fillet, chamfer) / ``none`` / ``other`` (no exact
    analytic tool for an edit recipe: text, shell, a hole whose mouth backoff the worker measures on the body)."""
    if op.suppressed or op.type == "transform":
        return "none"
    if op.type == "hole" and op.flush_entry and op.plane is None:
        return "other"
    if op.type in ("hole", "cut"):
        return "sub"
    if op.type in ("fillet", "chamfer"):
        return "edge"
    if op.type in BODY_TYPES:
        return {"new": "add", "add": "add", "subtract": "sub"}.get(op.mode, "other")
    if op.type == "pattern" and op.target in by_id:
        return _kind(by_id[op.target], by_id)
    return "other"


def _hole_contains(a: HoleOp, b: HoleOp) -> bool:
    """Whether hole ``b``'s tool holds hole ``a``'s: same instances and axis, at least as wide and as deep (a coaxial
    enlargement, so cutting ``b`` from the parent is the rebuild)."""
    same = (a.plane == b.plane and a.flush_entry == b.flush_entry and a.countersink is None and b.countersink is None
            and all(math.dist(p, q) <= 1e-9 for p, q in zip(hole_positions(a), hole_positions(b)))
            and len(hole_positions(a)) == len(hole_positions(b))
            and math.dist(hole_world_frame(a)[2], hole_world_frame(b)[2]) <= 1e-12)
    deep = b.depth is None or (a.depth is not None and b.depth >= a.depth)
    cb = a.counterbore is None or (b.counterbore is not None and b.counterbore.diameter >= a.counterbore.diameter
                                   and b.counterbore.depth >= a.counterbore.depth)
    return same and b.diameter >= a.diameter and deep and cb


def _same_cylinder(a: dict, b: dict) -> bool:
    """Two ``{axis, r}`` anchors are one cylinder by the require rule (query.cylinders): radius, axis angle and the
    distance of ``b``'s axis origin from ``a``'s line within ANCHOR_TOL."""
    d, e = unit3(a["axis"]["dir"]), unit3(b["axis"]["dir"])
    w = [p - q for p, q in zip(b["axis"]["origin"], a["axis"]["origin"])]
    return (abs(a["r"] - b["r"]) <= ANCHOR_TOL and math.dist(cross3(d, e), (0, 0, 0)) <= math.sin(ANCHOR_TOL)
            and math.dist(cross3(w, d), (0, 0, 0)) <= ANCHOR_TOL)


def _probe(tools: Sequence[Any], want: Callable[[Sequence[float]], bool], d: float) -> list[float] | None:
    """A grid point of the tools' box inside a tool where ``want`` holds, also ``d`` around it on every axis (the
    runbook's 0.1 mm boundary clearance), deepest first."""
    box = None
    for t in tools:
        lo, hi = props.bbox(t)
        box = _union(box, ([float(c) for c in lo], [float(c) for c in hi]))
    inside = [query.point_state(t) for t in tools]
    lo, hi = box  # type: ignore[misc]
    centre = [(a + b) / 2 for a, b in zip(lo, hi)]
    for n in (7, 15):
        cells = sorted(([lo[k] + (i + 0.5) * (hi[k] - lo[k]) / n for k, i in enumerate(ijk)]
                        for ijk in ((i, j, k) for i in range(n) for j in range(n) for k in range(n))),
                       key=lambda p: math.dist(p, centre))
        for p in cells:
            near = [p] + [[p[k] + (s * d if k == axis else 0.0) for k in range(3)] for axis in range(3) for s in (-1, 1)]
            if all(any(st(q) == 1 for st in inside) and want(q) for q in near):
                return _l(p)
    return None


def _tool_solid(sh: dict) -> Any:
    """A plan's analytic tool shape as the solid the ``ocp`` worker adds or cuts (the route's own builder)."""
    return made(route_ocp.shape(sh, [])).shape


def _left(tools: Sequence[Any], minus: Sequence[Any]) -> float:
    """Volume of what ``tools`` hold outside every solid of ``minus`` (one fuse, one cut; cutting nothing keeps it)."""
    rest = run_boolean(BRepAlgoAPI_Fuse, tools[0], list(tools[1:])).Shape() if len(tools) > 1 else tools[0]
    return props.volume(run_boolean(BRepAlgoAPI_Cut, rest, list(minus)).Shape() if minus else rest)


class _Refiner:
    """Refine ops for the edits / appended ops of a spec against its parent, on the parent's exact geometry (world
    mm). ``build`` makes a spec's shape (a single ``ocp`` worker build) for the material before an op."""

    def __init__(self, old: ModelSpec, new: ModelSpec, plan_old: Plan, plan_new: Plan, parent_step: bytes, sim: Sim,
                 changed: Sequence[str], base_step: bytes | None, build: Callable[[ModelSpec], Any]):
        self.old, self.new, self.sim, self.base_step = old, new, sim, base_step  # sim: spec units -> the parent's world mm
        self.build = build
        self.callback_error: Exception | None = None  # what ``build`` raised (a stop): refinement re-raises it
        self.changed = set(changed)
        self.old_by_id = {op.id: op for op in old.ops}
        self.new_by_id = {op.id: op for op in new.ops}
        self.fo = {f["id"]: f for f in plan_old.features}
        self.fn = {f["id"]: f for f in plan_new.features}
        self.pn = {o["id"]: o for o in plan_new.ops}
        self.parent = topo.downcast(read_shape(parent_step))
        solids = topo.solids(self.parent)  # none: a surface parent (no material anywhere)
        self.parent_state = query.point_state(solids[0]) if solids else (lambda p: -1)
        self.ops: list[dict] = []
        self.deps: list[str] = []
        self._tools: dict[tuple[str, str], list[Any]] = {}
        self._before: dict[tuple[str, str], Callable[[Sequence[float]], int]] = {}
        # Point classifiers of the tools the edit ops so far rewrite: there the worker's body holds the new spec's
        # state, no longer the parent's.
        self.touched: list[Callable[[Sequence[float]], int]] = []
        self.recut: set[str] = set()  # subtracting ops the additive recipe already cut again with their new tool

    def touch(self, which: str, op_id: str) -> None:
        self.touched += [query.point_state(t) for t in self.tools(which, op_id)]

    def tools(self, which: str, op_id: str) -> list[Any]:
        """The tool solids of an op of the parent (``old``) or the new spec: its plan's analytic tool built by the
        ``ocp`` route's builders, the solids the worker adds or cuts."""
        key = (which, op_id)
        if key not in self._tools:
            self._tools[key] = [_tool_solid(sh) for sh in (self.fo if which == "old" else self.fn)[op_id]["tool"]]
        return self._tools[key]

    def before(self, which: str, op_id: str) -> Callable[[Sequence[float]], int]:
        """Classifier of the material just before an op of the parent (``old``) or the new spec: the ``build`` of the
        ops before it (with the transforms of their bodies, which place them; built in spec units), else the imported
        base as the worker prepares it, else no material."""
        key = (which, op_id)
        if key not in self._before:
            spec = self.old if which == "old" else self.new
            head = [op for op in spec.ops[: [op.id for op in spec.ops].index(op_id)] if op.type != "transform"]
            made = {op.id for op in head}
            if any(not op.suppressed for op in head):
                ops = head + [op for op in spec.ops if op.type == "transform" and op.target in made]
                try:
                    res = self.build(spec.model_copy(update={"ops": ops}))
                except Exception as exc:
                    self.callback_error = exc
                    raise
                if not res.ok:
                    raise _Problem("build_failed", f"the {which} spec's ops before {op_id} do not build: "
                                                   f"{res.errors[0].message}")
                state, s = query.point_state(res.shape), self.sim.s
                self._before[key] = lambda p: state([c / s for c in p])
            elif spec.base is not None:
                self._before[key] = query.point_state(prepare_base(read_shape(self.base_step))[0])
            else:
                self._before[key] = lambda p: -1
        return self._before[key]

    def _pieces(self, shapes: Sequence[dict], prefix: str, body: str, mode: str, first: str | None = None) -> None:
        for i, sh in enumerate(shapes):
            self.ops.append({"id": f"{prefix}.{i + 1}", **sh, "body": body,
                             "mode": first if (i == 0 and first) else mode})

    # -- anchors ---------------------------------------------------------------- #

    def anchor(self, op_id: str, which: str, removes: bool, parent_in: bool, kept: Sequence[dict] = ()) -> None:
        """``require`` before a modifying op: a cylinder of the parent's feature found on the parent (those the edit
        changes before those in ``kept``), else a material probe the op changed: a point inside one of its tools (the
        op leaves air there when it ``removes``, material else) with material just before the op when it removes,
        none else (:meth:`before`), whose state is ``parent_in``: on the parent where no earlier edit op rewrote it;
        an appended op (``which="new"``) may also bind where one did, since the body there holds the new spec's state
        just before the op, which the probe already requires."""
        cyls = self.fo[op_id]["anchors"].get("cylinders", []) if which == "old" else []
        for c in sorted(cyls, key=lambda c: any(_same_cylinder(c, k) for k in kept)):
            if query.cylinders(self.parent, c):
                self.ops.append({"id": f"{op_id}:anchor", "op": "require", "cylinder": c})
                return
        before, want_parent = self.before(which, op_id), 1 if parent_in else -1

        def want(p: Sequence[float]) -> bool:
            if before(p) != (1 if removes else -1):
                return False
            if any(st(p) != -1 for st in self.touched):
                return which == "new"
            return self.parent_state(p) == want_parent

        p = _probe(self.tools(which, op_id), want, 0.1)
        if p is None:
            raise _Problem("anchor_not_found", f"no point of {op_id}'s change could be bound to the parent geometry")
        self.ops.append({"id": f"{op_id}:anchor", "op": "require", ("inside" if parent_in else "outside"): [p]})

    # -- recipes ------------------------------------------------------------------- #

    def subtractive(self, a: Any, b: Any) -> None:
        """A changed hole / cut / subtracting body: a coaxial enlargement cuts the new tool; anything else first fills
        the old tool's removal (old tool ∩ the rebuilt earlier ops it touched, in its own body), then cuts the new
        tool. Later ops whose material the change would disturb make it unconfined."""
        fa, fb = self.fo[a.id], self.fn[b.id]
        contain = a.type == "hole" and _hole_contains(a, b)
        idx = self.old.ops.index(a)
        for later in self.old.ops[idx + 1:]:
            k, lb = _kind(later, self.old_by_id), self.fo[later.id]["bounds"]
            if (k in ("edge", "other") or (k == "add" and _overlap(lb, _union(fa["bounds"], fb["bounds"])))
                    or (k == "sub" and not contain and _overlap(lb, fa["bounds"]))):
                raise _Problem("dependent_op", f"{later.id} ({later.type}) after {a.id} depends on the geometry it changes")
        self.anchor(a.id, "old", removes=True, parent_in=False, kept=fb["anchors"].get("cylinders", []))
        self.touch("old", a.id)
        self.touch("new", b.id)
        if not contain:
            pre_body, fill_body, started = f"pre:{a.id}", f"fill:{a.id}", False
            for e in self.old.ops[:idx]:
                k = _kind(e, self.old_by_id)
                if k == "none" or not _overlap(self.fo[e.id]["bounds"], fa["bounds"]):
                    continue
                if k in ("edge", "other") or e.id in self.changed:
                    raise _Problem("prefix_not_rebuildable", f"{e.id} ({e.type}{', changed' if e.id in self.changed else ''}) "
                                                             f"shapes the material {a.id} removed")
                if k == "sub" and not started:
                    continue
                self._pieces(self.fo[e.id]["tool"], f"{a.id}:pre:{e.id}", pre_body, "add" if k == "add" else "cut",
                             first=None if started else "new")
                started = True
                self.deps.append(e.id)
            if not started:
                raise _Problem("prefix_not_rebuildable", f"no earlier body holds the material {a.id} removed")
            self._pieces(fa["tool"], f"{a.id}:fill", fill_body, "add", first="new")
            self.ops += [{"id": f"{a.id}:fill-clip", "op": "boolean", "body": fill_body, "mode": "common", "tool_body": pre_body},
                         {"id": f"{a.id}:fill-add", "op": "boolean", "body": "part", "mode": "add", "tool_body": fill_body}]
        self._pieces(fb["tool"], f"{b.id}:new", "part", "cut")

    def additive(self, pairs: Sequence[tuple[Any, Any]]) -> None:
        """Changed adding bodies, together: remove what only their old tools held (old tools minus every new adding
        tool that reaches them, when that is not empty), add the new tools, then cut again every later subtracting op
        that reaches them (its new tool: the kernel cuts it after the bodies; one placed on a changed body's datum is
        moved this way, when no other adding op holds material where its old tool was), a dependency rebuild. A
        subtracting op before them, one that a later adding op fills again, or any fillet / chamfer makes the edit
        unconfined."""
        ids = {a.id for a, _ in pairs}
        bo = bn = None
        for a, b in pairs:
            bo, bn = _union(bo, self.fo[a.id]["bounds"]), _union(bn, self.fn[b.id]["bounds"])
        reach, prefix = _union(bo, bn), self.new.ops[: len(self.old.ops)]  # appended ops run after the recipe
        last = max(self.old.ops.index(a) for a, _ in pairs)
        recut = []
        for i, e in enumerate(prefix):
            k = _kind(e, self.new_by_id)
            reaches = _overlap(self.fo[e.id]["bounds"], reach) or _overlap(self.fn[e.id]["bounds"], reach)
            if e.id in ids or not (k in ("edge", "other") or (k == "sub" and reaches)):
                continue
            refilled = any(_kind(f, self.new_by_id) == "add" and _overlap(self.fn[f.id]["bounds"], self.fn[e.id]["bounds"])
                           for f in prefix[i + 1:])
            moved = e.id in self.changed and _comparable(self.old_by_id[e.id]) == _comparable(e)  # on a changed datum
            shared = any(f.id not in ids and _kind(f, self.new_by_id) == "add"
                         and _overlap(self.fo[f.id]["bounds"], self.fo[e.id]["bounds"]) for f in prefix)
            if k == "sub" and i > last and not refilled and (e.id not in self.changed or (moved and not shared)):
                recut.append(e)
                continue
            raise _Problem("dependent_op", f"{e.id} ({e.type}) interacts with the changed bodies {sorted(ids)}")
        cover = [e for e in prefix if _kind(e, self.new_by_id) == "add" and _overlap(self.fn[e.id]["bounds"], bo)]
        for a, b in pairs:
            self.anchor(a.id, "old", removes=False, parent_in=True, kept=self.fn[b.id]["anchors"].get("cylinders", []))
        for a, b in pairs:
            self.touch("old", a.id)
            self.touch("new", b.id)
        old_tools = [t for a, _ in pairs for t in self.tools("old", a.id)]
        if _left(old_tools, [t for e in cover for t in self.tools("new", e.id)]) > 1e-6:
            for i, (a, _) in enumerate(pairs):
                self._pieces(self.fo[a.id]["tool"], f"{a.id}:old", "rm", "add", first="new" if i == 0 else None)
            for e in cover:
                self._pieces(self.fn[e.id]["tool"], f"{e.id}:keep", "rm", "cut")
            self.ops.append({"id": "rm-cut", "op": "boolean", "body": "part", "mode": "cut", "tool_body": "rm"})
            self.deps += [e.id for e in cover if e.id not in ids]
        for _, b in pairs:
            self._pieces(self.fn[b.id]["tool"], f"{b.id}:new", "part", "add")
        for e in recut:  # the new tools fill what later ops removed: those ops cut again, in order
            self.touch("new", e.id)
            self._pieces(self.fn[e.id]["tool"], f"{e.id}:recut", "part", "cut")
            self.deps.append(e.id)
            self.recut.add(e.id)

    def appended(self, n: Any, after_change: bool) -> None:
        k = _kind(n, self.new_by_id)
        if k == "edge":
            if after_change:
                raise _Problem("edge_op_after_change", f"{n.id}: edge counts are measured on the parent; an earlier change "
                                                       "in this refinement alters its edges")
            sel = self.parent_select(n)  # measured on the parent: world mm already
            size = self.sim.s * (n.radius if n.type == "fillet" else n.distance)
            self.ops += [{"id": f"{n.id}:anchor", "op": "require", "edges": sel},
                         {"id": n.id, "op": n.type, "body": "part", "edges": sel, ("r" if n.type == "fillet" else "d"): size}]
        elif k in ("add", "sub"):
            self.anchor(n.id, "new", removes=k == "sub", parent_in=k == "sub")
            self.touch("new", n.id)
            self._pieces(self.fn[n.id]["tool"], f"{n.id}:tool", "part", "add" if k == "add" else "cut")
        elif n.type in SURFACE_BODY_OPS:  # faces added to the body, or an edit of the body as it is: the op itself
            self.ops.append(dict(self.pn[n.id]))
        else:
            raise _Problem("append_unsupported", f"appending a {n.type} has no edit plan (the loop rebuilds)")

    def parent_select(self, n: Any) -> dict:
        """The op's edge group on the parent (the protocol GROUP rule, :func:`cad_engines.query.group`), as a protocol
        SELECT with its exact count (checked: the SELECT matches exactly those edges' number on the parent). Groups a
        SELECT box cannot state (``*_outer``) rebuild."""
        sel = n.edges
        if sel.group not in ("vertical", "top", "bottom", "all"):
            raise _Problem("selector_group", f"{n.id}: edge group {sel.group!r} has no edit plan (the loop rebuilds)")
        near = None if sel.near is None else self.sim.point(sel.near)
        try:
            edges = query.group(self.parent, {"group": sel.group, "near": near, "max_count": sel.max_count})
        except PlanError as exc:
            raise _Problem("no_edges_selected", f"{n.id}: {sel.group!r} matches no edge of the parent") from exc
        out: dict[str, Any] = {"line_dir": [0.0, 0.0, 1.0] if sel.group == "vertical" else None, "within": None,
                               "count": len(edges)}
        if near is not None:
            out.update(near=near, max_count=sel.max_count or 1)
        if sel.group in ("top", "bottom"):
            lo, hi = props.bbox(self.parent)
            z = float(sum(topo.midpoint(e)[2] for e in edges) / len(edges))
            tol, pad = max(1e-4, 1e-7 * float(props.diagonal(self.parent))), THROUGH_MARGIN
            out["within"] = [[float(lo[0]) - pad, float(lo[1]) - pad, z - tol],
                             [float(hi[0]) + pad, float(hi[1]) + pad, z + tol]]
        if len(query.edges(self.parent, out)) != len(edges):
            raise _Problem("selector_mismatch", f"{n.id}: the edge box does not isolate the {len(edges)} selected edges")
        return out


def _changed(old: ModelSpec, new: ModelSpec) -> list[str]:
    """Ids of the parent's ops whose tool the new spec changes: edited ops, plus the targets of edited transforms,
    patterns of changed targets and ops placed on a changed op's datum (in list order, to a fixed point)."""
    a, b = {op.id: op for op in old.ops}, {op.id: op for op in new.ops}
    changed = {i for i in a if _comparable(a[i]) != _comparable(b[i])}
    grew = True
    while grew:
        n0 = len(changed)
        for op in new.ops[: len(old.ops)]:
            if op.type == "transform" and op.id in changed:
                changed.add(op.target)
            if (op.type == "pattern" and op.target in changed) or any(r in changed for r in plane_refs(op)):
                changed.add(op.id)
        grew = len(changed) > n0
    return [op.id for op in old.ops if op.id in changed]


def refinement(parent_spec: ModelSpec | dict, spec: ModelSpec | dict, parent_step: bytes, *, units: str = "mm",
               base_step: bytes | None = None, build: Callable[[ModelSpec], Any] | None = None) -> Refinement:
    """The edit plan from ``parent_spec`` (whose exact geometry is ``parent_step``, made with the same ``units``) to
    ``spec`` (see the module docstring): parameter edits of holes / cuts / bodies and appended fillets / chamfers /
    holes / cuts / bodies / surface ops. ``base_step``: the bytes of the imported base both specs share. ``build``: the
    ``BuildResult`` of a spec, for the material just before an op that a probe anchor needs (default
    :func:`app.cad.ocp_build.build` without export: one ``ocp`` worker job; a caller passes its own to bound,
    interrupt or record those jobs). What ``build`` raises (the caller's stop) propagates; every other failure of
    the plan is a refusal."""
    if build is None:
        from . import ocp_build

        def build(s: ModelSpec) -> Any:
            return ocp_build.build(s, base_step, export=False)

    old, new = _spec(parent_spec), _spec(spec)
    sim = _similarity(units)
    out = Refinement()

    def refuse(code: str, detail: str, op: str | None = None) -> Refinement:
        out.ops, out.scope = [], "local"
        out.problems.append({"op": op, "code": code, "detail": detail})
        return out

    if old.base != new.base or (old.base is not None and base_step is None):
        return refuse("base_step", "the edit changes the imported base, or its bytes were not given", "F-00")
    if [op.id for op in old.ops] != [op.id for op in new.ops[: len(old.ops)]]:
        return refuse("ops_removed_or_reordered", "the new spec must keep the parent's ops in order (edits and appended ops)")
    by_old = {op.id: op for op in old.ops}
    changed = _changed(old, new)
    for op_id in changed:
        da, db = _comparable(by_old[op_id]), _comparable(new.ops[old.ops.index(by_old[op_id])])
        out.targets += [{"op_id": op_id, "field": k, "old": da.get(k), "new": db.get(k)}
                        for k in sorted(set(da) | set(db)) if da.get(k) != db.get(k)]
    appended = [op for op in new.ops[len(old.ops):] if not op.suppressed]
    out.targets += [{"op_id": op.id, "field": "op", "old": None, "new": _comparable(op)} for op in appended]
    if not changed and not appended:
        return out
    plan_old, plan_new = lower(old, units=units, base_step=base_step), lower(new, units=units, base_step=base_step)
    if plan_old.problems or plan_new.problems:
        p = (plan_old.problems + plan_new.problems)[0]
        return refuse("not_lowerable", f"{p['code']}: {p['detail']}", p["op"])
    try:
        rf = _Refiner(old, new, plan_old, plan_new, parent_step, sim, changed, base_step, build)
    except Exception as exc:  # the parent STEP is unreadable or holds no solid
        return refuse("parent_unreadable", f"{type(exc).__name__}: {exc}")
    try:
        pairs = [(by_old[i], rf.new_by_id[i]) for i in changed]
        for a, b in pairs:
            if a.type != b.type or a.suppressed != b.suppressed or getattr(a, "mode", None) != getattr(b, "mode", None):
                raise _Problem("edit_unsupported", f"{a.id}: changing the op type, mode or suppression has no edit plan "
                                                   "(the loop rebuilds)")
            if _pipe_spine_changed(a, b):
                raise _Problem("pipe_spine_changed", f"{a.id}: a {a.type} edit beyond its section re-approximates the "
                                                     "pipe along a new spine; no exact edit recipe (the loop rebuilds)")
        kinds = {a.id: _kind(a, rf.old_by_id) for a, _ in pairs}
        if any(k not in ("add", "sub", "none") for k in kinds.values()):
            bad = next(a for a, _ in pairs if kinds[a.id] not in ("add", "sub", "none"))
            raise _Problem("edit_unsupported", f"{bad.id}: editing a {bad.type} has no edit plan (the loop rebuilds)")
        adds = [(a, b) for a, b in pairs if kinds[a.id] == "add"]
        if adds:
            rf.additive(adds)
        for a, b in pairs:
            if kinds[a.id] == "sub" and a.id not in rf.recut:
                rf.subtractive(a, b)
        dependents = [i for i in changed if _comparable(by_old[i]) == _comparable(rf.new_by_id[i])]
        rf.deps += dependents
        for i, n in enumerate(appended):
            rf.appended(n, after_change=bool(pairs) or any(_kind(x, rf.new_by_id) != "edge" for x in appended[:i]))
    except _Problem as exc:
        return refuse(exc.code, exc.detail)
    except Exception as exc:  # an OCCT failure measuring the parent or a tool: no confined edit (the loop rebuilds)
        if exc is rf.callback_error:  # the caller's own build raised (its stop): the caller handles it
            raise
        return refuse("edit_plan_failed", f"{type(exc).__name__}: {exc}"[:300])
    bad = _validate(rf.ops, True) if rf.ops else None  # no ops: the change has no geometric effect
    if bad:
        return refuse("invalid_plan", bad)
    out.ops = rf.ops
    deps = list(dict.fromkeys(rf.deps))
    out.scope = f"dependency_rebuild:{','.join(deps)}" if deps else "local"
    return out
