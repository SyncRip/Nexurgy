"""The build123d tool: creates and edits with the build123d 0.12 topology API (worker env ``var/engine-envs/b123d``;
never imports CadQuery).

An edit wraps the exact input solid as a build123d ``Solid`` and keeps building on it. Every op is built with
build123d classes (``Solid``/``Face``/``Wire``/``Edge``/``Plane``/``Axis``/``Location``) on explicit world frames taken
from the plan; builder-mode objects (``Box``, ``Cylinder``, ``BuildSketch``) and their ``Align`` defaults are never
used. Booleans are build123d's own (UnifySameDomain clean on: the planning kernel's library and calls); ``run.Build``
then drops slivers and COMMITs. Hole, pattern and shell are ``cad_engines/compose.py`` on this module's builders (the
shell is the kernel's ``offset_3d`` call); SELECT / GROUP / require and the material checks are the shared OCP
queries (not traced).
"""

from __future__ import annotations

import sys

from build123d import (TOLERANCE, Axis, Compound, Edge, Face, Kind, Location, Plane, Solid, Transition, Vector,
                       Wire)
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopoDS import TopoDS, TopoDS_Shape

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
        "edit": "the input solid wrapped as build123d.Solid; every later op is a build123d call on it",
        "frames": "Plane(origin, x_dir=xdir, z_dir=normal) per plan plane; Solid.make_box/make_cylinder, no Align",
        "bspline": "Edge.make_bspline with the plan's poles, weights and expanded knots: exact, any span count; "
                   "unsupported when two knots are within build123d's TOLERANCE (1e-6), which it would merge",
        "profiles": "Face(outer) minus Face(inner) per hole loop (the kernel's sketch face); not one valid region "
                    "is invalid_profile",
        "revolve": "Solid.revolve of the profile face (a profile with arcs / holes)",
        "sweep": "Solid.sweep of the profile face along a Wire of Edge.make_line / make_three_point_arc (corrected "
                 "Frenet, Transition.RIGHT, inner loops cut: the kernel's call); a space path raises unsupported",
        "cone": "Solid.make_cone on the plan axis",
        "loft": "Solid.make_loft (BRepOffsetAPI_ThruSections, OCCT wire-compatibility check on); ordered pairing and "
                "bounded_c1 raise unsupported",
        "booleans": "Shape.fuse / cut / intersect with every tool in one call (build123d's clean on = CLEAN)",
        "fillet_chamfer": "Solid.fillet / Solid.chamfer(d, None) on the edges the shared SELECT / GROUP query finds",
        "hole_pattern": "pieces by Solid.make_cylinder / make_cone, copies by Shape.moved(Location(Plane)), one boolean",
        "shell": "Solid.offset_3d(open faces, -t, kind=INTERSECTION), closed: the solid minus that offset (the "
                 "kernel's calls); per-face walls raise unsupported",
        "unsupported": "coil, text, sweep.path.space, ordered / bounded_c1 lofts (not build123d calls)",
        "require": "the shared OCP query (cad_engines/query.py), as on every route",
    },
}


def _v(p) -> Vector:
    return Vector(*p)


def _plane(p: dict, api: list[str]) -> Plane:
    api.append("build123d.Plane")
    return Plane(origin=_v(p["origin"]), x_dir=_v(p["xdir"]), z_dir=_v(p["normal"]))


def _centred(pl: Plane, c) -> Plane:
    return Plane(origin=pl.from_local_coords(tuple(c)), x_dir=pl.x_dir, z_dir=pl.z_dir)


def _segment(seg: dict, pl: Plane, api: list[str]) -> Edge:
    (kind, v), = seg.items()
    if kind == "line":
        api.append("build123d.Edge.make_line")
        return Edge.make_line(*(pl.from_local_coords(tuple(p)) for p in v))
    if kind == "arc3":
        api.append("build123d.Edge.make_three_point_arc")
        return Edge.make_three_point_arc(*(pl.from_local_coords(tuple(p)) for p in v))
    if any(b - a <= TOLERANCE for a, b in zip(v["knots"], v["knots"][1:])):
        raise PlanError("unsupported", f"Edge.make_bspline merges knots closer than {TOLERANCE}")
    api.append("build123d.Edge.make_bspline")
    knots = [k for k, m in zip(v["knots"], v["mults"]) for _ in range(m)]
    return Edge.make_bspline([pl.from_local_coords(tuple(p)) for p in v["poles"]], knots, v["degree"],
                             weights=v["weights"])


def _wire(loop: dict, pl: Plane, api: list[str]) -> Wire:
    (kind, v), = loop.items()
    if kind == "circle":
        api.append("build123d.Edge.make_circle")
        return Wire(Edge.make_circle(v["r"], _centred(pl, v["c"])))
    if kind == "ellipse":
        api.append("build123d.Edge.make_ellipse")  # x_radius runs along the plane's x_dir (= plan xdir)
        return Wire(Edge.make_ellipse(v["a"], v["b"], _centred(pl, v["c"])))
    if kind == "polygon":
        api.append("build123d.Wire.make_polygon")
        return Wire.make_polygon([pl.from_local_coords(tuple(p)) for p in v], close=True)
    api.append("build123d.Wire")
    return Wire([_segment(s, pl, api) for s in v])


def _face(profile: dict, pl: Plane, api: list[str]) -> Face:
    """The kernel's sketch face: the outer loop's face, minus each inner loop's face (build123d's cut, cleaned);
    exactly one valid region, else invalid_profile."""

    def build() -> Face:
        api.append("build123d.Face")
        face = Face(_wire(profile["outer"], pl, api))
        for lp in profile.get("inner") or []:
            hole = Face(_wire(lp, pl, api))
            api.extend(["build123d.Face", "build123d.Shape.cut"])
            faces = face.cut(hole).faces()
            if len(faces) != 1:
                raise fail("invalid_profile", f"a hole loop splits the outline into {len(faces)} regions")
            face = faces[0]
        return face

    return compose.profile_face(build, raw)


def _revolve(o: dict, api: list[str]) -> Solid:
    ax = o["axis"]
    org, d, radial = _v(ax["origin"]), _v(ax["dir"]).normalized(), _v(o["radial"]).normalized()
    half = Plane(origin=org, x_dir=d, z_dir=d.cross(radial))  # (u, v) = (axial, radial): y_dir = z_dir x x_dir = radial
    api.append("build123d.Plane")
    face = _face(o["profile"], half, api)
    api += ["build123d.Axis", "build123d.Solid.revolve"]
    return Solid.revolve(face, o["angle"], Axis(org, d))


def _loft(o: dict, api: list[str]) -> Solid:
    if o.get("pairing", "default") != "default" or o.get("interpolation", "native") != "native":
        raise PlanError("unsupported", "build123d Solid.make_loft has no ordered pairing (CheckCompatibility off) or "
                                       "bounded_c1 interpolation")
    wires = [_wire(s["loop"], _plane(s["plane"], api), api) for s in o["sections"]]
    api.append("build123d.Solid.make_loft")
    return Solid.make_loft(wires, ruled=o["ruled"])


def _sweep(o: dict, api: list[str]) -> Solid:
    path = o["path"]
    if "space" in path:
        raise PlanError("unsupported", "build123d has no sweep along an auxiliary-spine frame law (sweep.path.space)")
    edges = []  # a line / arc chain, corrected Frenet, right corners (the kernel's sweep)
    for seg in path["segments"]:
        (k, v), = seg.items()
        api.append("build123d.Edge.make_line" if k == "line" else "build123d.Edge.make_three_point_arc")
        edges.append(Edge.make_line(*map(_v, v)) if k == "line" else Edge.make_three_point_arc(*map(_v, v)))
    api.append("build123d.Wire")
    spine = Wire(edges)
    face = _face(o["profile"], _plane(o["plane"], api), api)
    api.append("build123d.Solid.sweep")
    return Solid.sweep(face, spine, transition=Transition.RIGHT)


def _build(o: dict, api: list[str]) -> Solid:
    kind = o["op"]
    if kind == "box":
        api.append("build123d.Solid.make_box")
        frame = Plane(origin=_v(o["origin"]), x_dir=(1, 0, 0), z_dir=(0, 0, 1))  # min corner at origin
        return Solid.make_box(*o["size"], plane=frame)
    if kind == "cylinder":
        api.append("build123d.Solid.make_cylinder")
        ax = o["axis"]
        return Solid.make_cylinder(o["r"], o["length"], plane=Plane(origin=_v(ax["origin"]), z_dir=_v(ax["dir"])))
    if kind == "cone":
        api.append("build123d.Solid.make_cone")
        ax = o["axis"]
        return Solid.make_cone(o["r1"], o["r2"], o["length"], plane=Plane(origin=_v(ax["origin"]), z_dir=_v(ax["dir"])))
    if kind == "prism":
        pl = _plane(o["plane"], api)
        face = _face(o["profile"], pl, api)
        api.append("build123d.Solid.extrude")
        return Solid.extrude(face, pl.z_dir * o["height"])
    if kind == "revolve":
        return _revolve(o, api)
    if kind == "loft":
        return _loft(o, api)
    if kind == "sweep":
        return _sweep(o, api)
    raise PlanError("unsupported", f"the build123d tool does not build {kind!r}")


# Route contract for run.Build (README section 2) and compose.py; bodies are build123d shapes.


def shape(o: dict, api: list[str]) -> Solid:
    """One SHAPE_OPS op (or a feature's piece), with the kernel's failure codes."""
    return compose.tool(o, lambda: _build(o, api), raw)


def body(part: TopoDS_Shape) -> Solid | Compound:
    """A raw body as build123d: a solid as ``Solid``; a COMMIT compound of several solids as ``Compound``."""
    return Solid(TopoDS.Solid_s(part)) if part.ShapeType() == TopAbs_SOLID else Compound(TopoDS.Compound_s(part))


def raw(part) -> TopoDS_Shape:
    return part.wrapped


def boolean(a, mode: str, tools: list, api: list[str], checked: bool = False):
    """ONE build123d boolean of ``a`` with every tool (its UnifySameDomain clean is CLEAN)."""
    if mode == "add":
        api.append("build123d.Shape.fuse")
        return a.fuse(*tools)
    if mode == "cut":
        api.append("build123d.Shape.cut")
        return a.cut(*tools)
    api.append("build123d.Shape.intersect")
    parts = a.intersect(*tools)
    if not parts:
        raise fail("empty_result", "operation leaves no material")
    return parts[0] if len(parts) == 1 else Compound(list(parts))


def combine(a, mode: str, b, api: list[str]):
    try:
        return boolean(a, mode, [b], api)
    except PlanError:
        raise
    except Exception as exc:
        raise fail("boolean_failed", f"{mode} failed: {type(exc).__name__}: {exc}") from exc


def moved(b, m: list[list[float]], api: list[str]):
    """``b`` moved by the rigid 3x4 world matrix ``m``: the location of the frame (origin = translation, x / z = the
    first / third rotation column), as the kernel's ``tool.moved(Location(trsf))``."""
    col = [Vector(m[0][j], m[1][j], m[2][j]) for j in range(4)]
    api += ["build123d.Plane", "build123d.Location", "build123d.Shape.moved"]
    return b.moved(Location(Plane(origin=col[3], x_dir=col[0], z_dir=col[2])))


def hollow(b, faces: list, t: float, api: list[str]):
    """The kernel's shell: ``offset_3d(open faces, -t, kind=INTERSECTION)``; no open face: the solid minus it."""
    api.append("build123d.Solid.offset_3d")
    out = b.offset_3d([Face(TopoDS.Face_s(f)) for f in faces], -t, kind=Kind.INTERSECTION)
    if faces:
        return out
    api.append("build123d.Shape.cut")
    return b.cut(out)


def edge_op(kind: str, part, edges: list, size: float, api: list[str]):
    api.append(f"build123d.Solid.{kind}")
    picked = [Edge(e) for e in edges]
    return part.fillet(size, picked) if kind == "fillet" else part.chamfer(size, None, picked)


def feature(o: dict, part, ctx, api: list[str]):
    return compose.feature(sys.modules[__name__], o, part, ctx, api)
