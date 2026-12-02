"""Deterministic requirement compiler: a frozen requirement list → the kernel ops that make exactly that material.

A design definition's typed requirements (:mod:`app.cad.requirements`) already fix its geometry; this maps each kind to
existing ops (:mod:`app.cad.ops`) without a model. Pure and deterministic: the same list gives the same ops and op ids.
The compiled spec is never trusted on its own: callers build it and run the independent STEP check
(:mod:`app.cad.conformance`) against the same list.

- material first, in requirement order (the first body ``new``, later ones ``add``): band → extrude of ``outer`` minus
  ``voids`` on the XY workplane at ``z0``; prism → extrude of ``outline`` minus ``voids`` on its plane from ``s0`` to
  ``s1``; revolve → revolve; sweep → sweep; coil → coil; loft → loft of the section outlines (sketch profiles on their
  planes, same ``ruled`` and ``pairing``; its ``stations`` and ``continuity`` are checked, never built); space sweep →
  space_sweep (same path, frame law and twist; the section as a sketch profile);
- a wall (surface S1) → one shell after the bodies: open planes → ``open_faces`` normals, local walls → ``face_thickness``
  (the shell picks flat faces by direction, the outermost ones facing it, so each stated plane must lie at the level of
  the body's outermost flat face along its normal; planes facing one way give that normal once);
- then removals, in requirement order: hole → one flush-entry hole per entry (counterbore / countersink as stated);
  pocket → cut down from the XY workplane at ``entry_z``; cut → cut; engraved text → text;
- raised text last: the checker puts raised letters on whatever the removals leave;
- envelope and note make no op (the envelope is checked, never built).

Contours become sketch profiles (lines, arcs and curves in plane coordinates), so voids are holes of the same profile
and a body never removes another body's material. :class:`CompileUnsupported` names the requirement no op can express
exactly; op validation errors (``ValueError``) are geometry the requirements state inconsistently.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from .ops import BODY_TYPES, MAX_OPS, OPERATIONS_ADAPTER, ModelSpec
from .requirements import BODY_KINDS, REQ_ID_RE, contour_loops, gate, parse_requirements
from .sketch import Frame, Seg, Vec3, dot3, loop_area, resolve_path
from .space_path import FrameLaw

REMOVAL_KINDS = ("hole", "pocket", "cut")
_XY = (0.0, 0.0, 1.0)
#: mm: a wall's stated open / local-wall plane this close to the level of the body's outermost flat face along its
#: normal is that level.
PLANE_TOL = 1e-3
#: The shell's facing test (:class:`app.cad.ops.ShellOp`, the kernel's face selection): a face faces a direction when
#: their unit vectors' dot product is at least this.
FACING = 1.0 - 1e-6


class CompileUnsupported(Exception):
    """No existing op expresses this requirement exactly (the modeling agent must handle the definition)."""

    def __init__(self, kind: str, reason: str, requirement_id: str | None = None):
        super().__init__(f"{requirement_id + ' ' if requirement_id else ''}{kind}: {reason}")
        self.kind, self.reason, self.requirement_id = kind, reason, requirement_id


def _line(u: float, v: float) -> dict[str, Any]:
    return {"kind": "line", "to": [u, v]}


def _arc(u: float, v: float, cu: float, cv: float) -> dict[str, Any]:
    return {"kind": "arc", "to": [u, v], "center": [cu, cv], "ccw": True}


def _rect_loop(c: Any) -> tuple[list[float], list[dict[str, Any]]]:
    (cx, cy), (w, h), r = c.center, c.size, float(c.corner_radius)
    a, b = w / 2.0, h / 2.0
    if r <= 0:
        return [cx - a, cy - b], [_line(cx + a, cy - b), _line(cx + a, cy + b), _line(cx - a, cy + b)]
    corners = [((cx + a - r, cy - b), (cx + a, cy - b + r), (cx + a - r, cy - b + r)),
               ((cx + a, cy + b - r), (cx + a - r, cy + b), (cx + a - r, cy + b - r)),
               ((cx - a + r, cy + b), (cx - a, cy + b - r), (cx - a + r, cy + b - r)),
               ((cx - a, cy - b + r), (cx - a + r, cy - b), (cx - a + r, cy - b + r))]
    start, segments = [cx - a + r, cy - b], []
    cur = tuple(start)
    for line_end, arc_end, centre in corners:
        if math.dist(cur, line_end) > 1e-9:  # a corner radius of half a side leaves no straight edge there
            segments.append(_line(*line_end))
        segments.append(_arc(*arc_end, *centre))
        cur = arc_end
    return start, segments


def _loop(c: Any) -> tuple[list[float], list[dict[str, Any]], list[dict[str, Any]]]:
    """(start, segments, inner loops) of a requirement contour in its own plane coordinates."""
    if c.kind == "sketch":
        data = c.model_dump(mode="json")
        return data["start"], data["segments"], data["holes"]
    if c.kind == "rect":
        return (*_rect_loop(c), [])
    if c.kind == "circle":
        r = c.diameter / 2.0
        return [c.center[0] + r, c.center[1]], [_arc(c.center[0] + r, c.center[1], *c.center)], []
    if c.kind == "ellipse":  # the exact conic: four rational quadratic quarters (EllipseContour.loop)
        segs = c.loop()
        return [float(x) for x in segs[0].p0], [seg.as_dict() for seg in segs], []
    points = [[float(u), float(v)] for u, v in c.points]
    return points[0], [_line(*p) for p in points[1:]], []


def _profile(outline: Any, voids: Sequence[Any], req: Any) -> dict[str, Any]:
    start, segments, holes = _loop(outline)
    for void in voids:
        v_start, v_segments, v_holes = _loop(void)
        if v_holes:
            raise CompileUnsupported(req.kind, "a void with its own inner loops (an island inside an opening)", req.id)
        holes.append({"start": v_start, "segments": v_segments})
    return {"kind": "sketch", "start": start, "segments": segments, "holes": holes}


def _plane(origin: Sequence[float], normal: Sequence[float] = _XY) -> dict[str, Any]:
    return {"origin": [float(c) for c in origin], "normal": list(normal), "x_dir": [1.0, 0.0, 0.0]}


def _body(req: Any) -> dict[str, Any]:
    if req.kind == "band":
        return {"type": "extrude", "plane": _plane((0.0, 0.0, req.z0)), "profile": _profile(req.outer, req.voids, req),
                "height": req.z1 - req.z0}
    if req.kind == "prism":
        if req.edge_rounds:
            raise CompileUnsupported("prism", "outer cap rounds must precede fusion of independent prisms", req.id)
        return {"type": "extrude", "plane": req.plane.model_dump(mode="json"), "offset": req.s0,
                "profile": _profile(req.outline, req.voids, req), "height": req.s1 - req.s0}
    if req.kind == "revolve":
        return {"type": "revolve", "profile": req.section.model_dump(mode="json"), "at": list(req.axis_origin),
                "axis": list(req.axis), "ref_dir": None if req.ref_dir is None else list(req.ref_dir), "angle": req.angle}
    if req.kind == "sweep":
        return {"type": "sweep", "profile": _profile(req.section, (), req), "path": req.path.model_dump(mode="json"),
                "plane": req.plane.model_dump(mode="json")}
    if req.kind == "loft":  # stations and continuity are checked, never built
        if req.sections[0].inner is not None:  # never compiled as its outer loft alone (the inner loft dropped)
            raise CompileUnsupported("loft", "a hollow loft (inner outlines) is no single body op", req.id)
        if req.interpolation == "bounded_c1":
            lay = req.layout()
            return {"type": "loft", "ruled": False, "pairing": "ordered", "interpolation": "bounded_c1",
                    "sections": [{"plane": s.plane.model_dump(mode="json"),
                                  "profile": {"kind": "sketch", "start": list(sec.loop[0].p0),
                                              "segments": [seg.as_dict() for seg in sec.loop]}}
                                 for s, sec in zip(req.sections, lay.sections)]}
        return {"type": "loft", "ruled": req.ruled, "sections": [{"plane": s.plane.model_dump(mode="json"),
                                                                 "profile": _profile(s.outline, (), req)} for s in req.sections],
                **({"pairing": req.pairing} if req.pairing is not None else {})}
    if req.kind == "space_sweep":
        return {"type": "space_sweep", "profile": _profile(req.section, (), req), "path": req.path.model_dump(mode="json"),
                "frame": req.frame, "x_dir": list(req.x_dir), "twist": req.twist}
    section = ({"kind": "circle", "radius": req.section.diameter / 2.0} if req.section.kind == "circle"
               else {"kind": "rect", "width": req.section.width, "length": req.section.height})
    return {"type": "coil", "section": section, "mean_diameter": req.mean_diameter, "turns": req.turns, "pitch": req.pitch,
            "length": req.length, "handedness": req.handedness, "start_angle": req.start_angle, "end_form": req.end_form,
            "at": list(req.axis_origin), "axis": list(req.axis)}


def _line_normals(contour: Any, voids: Sequence[Any] = ()) -> list[tuple[Seg, tuple[float, float]]]:
    """Every straight segment of a contour's loops and of its voids' outlines, with its unit normal out of the material
    (a loop's inside is material for the outer loop, void for the others)."""
    outer, holes = contour_loops(contour)
    out = []
    for loop, solid in [(outer, True), *((h, False) for h in holes), *((contour_loops(v)[0], False) for v in voids)]:
        k = 1.0 if (loop_area(loop) > 0) == solid else -1.0  # the right of travel is out of a counter-clockwise loop
        for s in loop:
            if s.kind == "line":
                tu, tv = s.tangent(0.0)
                out.append((s, (k * tv, -k * tu)))
    return out


def _flat_faces(body: Any) -> list[tuple[Vec3, Vec3]]:
    """(outward unit normal, a point) of the faces the kernel builds flat (planes: the faces a shell selects among) for
    a wall's body requirement, read from its construction: a prism's ends and the straight sides of its outline and
    voids; a revolve's end faces (angle < 360°) and the faces of section lines across the axis; a sweep's end caps
    (∓ the path tangent), its section lines along straight path segments and the ones parallel to the path plane along
    arcs; a loft's and a space sweep's end caps. A flat side of a loft (between translated straight edges) or of a
    straight space sweep is left out: it faces across the body, not along an end cap's normal, so a plane stated on it
    is refused rather than compiled to another face."""
    if body.kind == "prism":
        f = body.plane.frame()
        return [(_neg(f.z), f.point(0, 0, body.s0)), (f.z, f.point(0, 0, body.s1)),
                *((f.vector(*n), f.point(*s.p0)) for s, n in _line_normals(body.outline, body.voids))]
    if body.kind == "loft":
        lay = body.layout()
        return [(lay.start_out, lay.sections[0].frame.origin), (lay.end_out, lay.sections[-1].frame.origin)]
    if body.kind == "revolve":  # the section in (u along the axis, v radial) on the half-planes from angle 0 to φ
        f, a = Frame.make(body.axis_origin, body.axis, body.ref_dir), math.radians(body.angle)
        ends = [(_neg(f.y), f.origin), (f.vector(-math.sin(a), math.cos(a)), f.origin)] if body.angle < 360.0 else []
        return ends + [(f.vector(0, 0, nu), f.point(0, 0, s.p0[0])) for s, (nu, nv) in _line_normals(body.section) if nv == 0.0]
    lines = _line_normals(body.section)
    if body.kind == "sweep":  # the section in (u left of travel in the path plane, v the plane normal)
        pf = body.plane.frame()

        def frame(seg: Seg, t: float) -> Frame:
            (tu, tv) = seg.tangent(t)
            return Frame(pf.point(*seg.point(t)), pf.vector(-tv, tu), pf.z, pf.vector(tu, tv))

        legs = resolve_path(body.path.start, body.path.segments)
        f0, f1 = frame(legs[0], 0.0), frame(legs[-1], 1.0)
        out = [(_neg(f0.z), f0.origin), (f1.z, f1.origin)]
        for leg in legs:
            f = frame(leg, 0.0)
            out += [(f.vector(*n), f.point(*s.p0)) for s, n in lines if leg.kind == "line" or n[0] == 0.0]
        return out
    law = FrameLaw(body.path, body.frame, body.x_dir, body.twist)  # space sweep
    f0, f1 = law.frame_at(0.0), law.frame_at(law.length)
    return [(_neg(f0.z), f0.origin), (f1.z, f1.origin)]


def _neg(v: Sequence[float]) -> Vec3:
    return (-v[0], -v[1], -v[2])


def _shell(walls: Sequence[Any], bodies: Sequence[Any]) -> list[dict[str, Any]]:
    """The one shell of a walled body (surface S1): its open planes become ``open_faces`` normals, its local walls
    ``face_thickness``. A shell hollows the whole part, so the walled body must be the only body. The shell picks flat
    faces by direction alone: every one at the outermost level among the flat faces facing it (:class:`app.cad.ops.ShellOp`).
    So the stated planes are grouped by normal (the shell's facing test, :data:`FACING`); each must lie at that level
    of the body's construction (:func:`_flat_faces`, within :data:`PLANE_TOL`), and a group asks for one wall (open, or
    one local thickness). Each group gives its normal once. Anything else would compile to a different part and is
    unsupported."""
    if not walls:
        return []
    w = walls[0]
    if len(walls) > 1 or len(bodies) > 1:
        raise CompileUnsupported("wall", "a wall compiles to one shell of the whole part: one wall and its body as the only "
                                         "body requirement", w.id)
    planes = ([(f"open[{i}]", p, None) for i, p in enumerate(w.open)]
              + [(f"faces[{i}]", f.plane, f.thickness) for i, f in enumerate(w.faces)])
    flats = _flat_faces(bodies[0])
    firsts: list[tuple[str, Any, float | None]] = []  # the first stated plane of each direction
    for name, plane, wall in planes:
        f = plane.frame()
        n = "(" + ", ".join(f"{c:g}" for c in f.z) + ")"
        facing = [p for nf, p in flats if dot3(nf, f.z) >= FACING]
        if not facing:
            raise CompileUnsupported("wall", f"{name}: no flat face of {bodies[0].id} faces {n}; a shell opens / thickens "
                                             "only flat faces", w.id)
        level, top = dot3(f.origin, f.z), max(dot3(p, f.z) for p in facing)
        if abs(level - top) > PLANE_TOL:
            raise CompileUnsupported("wall", f"{name} lies at {level:g} along {n}, but the outermost flat face of {bodies[0].id} "
                                             f"facing that way lies at {top:g}: a shell opens / thickens only those", w.id)
        first = next((g for g in firsts if dot3(g[1].frame().z, f.z) >= FACING), None)
        if first is None:
            firsts.append((name, plane, wall))
        elif first[2] != wall:
            asks = ["open" if t is None else f"a {t:g} mm wall" for t in (first[2], wall)]
            raise CompileUnsupported("wall", f"{first[0]} and {name} both face {n} (the same faces of the shell) but ask for "
                                             f"{asks[0]} and {asks[1]}", w.id)
    op: dict[str, Any] = {"type": "shell", "thickness": w.thickness,
                          "open_faces": [list(p.normal) for _, p, t in firsts if t is None]}
    if w.faces:
        op["face_thickness"] = [{"normal": list(p.normal), "thickness": t} for _, p, t in firsts if t is not None]
    return [_labelled(op, w)]


def _removals(req: Any) -> list[dict[str, Any]]:
    if req.kind == "hole":
        tools = {"diameter": req.diameter, "direction": list(req.direction),
                 "depth": req.extent if req.through else req.depth,  # a finite through tool cuts to its extent
                 "counterbore": req.counterbore.model_dump() if req.counterbore else None,
                 "countersink": req.countersink.model_dump() if req.countersink else None}
        return [{"type": "hole", "at": list(entry), **tools, "flush_entry": True} for entry in req.entries]
    if req.kind == "pocket":
        return [{"type": "cut", "plane": _plane((0.0, 0.0, req.entry_z)), "profile": _profile(req.contour, (), req),
                 "depth": None if req.through else req.depth}]
    return [{"type": "cut", "plane": req.plane.model_dump(mode="json"), "profile": _profile(req.outline, (), req),
             "depth": None if req.through else req.depth}]


def _text(req: Any) -> dict[str, Any]:
    return {"type": "text", "text": req.text, "height": req.height, "depth": req.depth,
            "plane": req.plane.model_dump(mode="json"), "at": list(req.at), "rotation": req.rotation, "font": req.font}


def _labelled(op: dict[str, Any], req: Any) -> dict[str, Any]:
    label = f"{req.id} {req.label}"
    return {**op, "label": label if len(label) <= 120 else label[:119] + "…"}


def compile_requirements(requirements: Sequence[Any]) -> ModelSpec:
    """The ops that build exactly ``requirements`` (models or dicts); raises :class:`CompileUnsupported` when no op
    can express one, ``ValueError`` when a requirement is incomplete or its geometry cannot form a valid op."""
    reqs = parse_requirements(list(requirements))
    if any(r.kind == "edge_round" for r in reqs):
        raise CompileUnsupported("edge_round", "final reference witnesses cannot be silently translated to actual edge selectors")
    missing = [f"{g.requirement_id}.{g.field}" for g in gate(reqs) if g.reason == "missing"]
    if missing:
        raise ValueError("critical requirement values are missing: " + ", ".join(missing))
    bodies = [_labelled(_body(r), r) for r in reqs if r.kind in BODY_KINDS]
    if not bodies:
        raise CompileUnsupported("envelope", "no positive body requirement states the material")
    bodies += _shell([r for r in reqs if r.kind == "wall"], [r for r in reqs if r.kind in BODY_KINDS])
    removals: list[dict[str, Any]] = []
    for r in reqs:
        if r.kind in REMOVAL_KINDS:
            removals += [_labelled(op, r) for op in _removals(r)]
        elif r.kind == "text" and r.depth < 0:
            removals.append(_labelled(_text(r), r))
    raised = [_labelled(_text(r), r) for r in reqs if r.kind == "text" and r.depth > 0]
    ops = bodies + removals + raised
    if len(ops) > MAX_OPS:
        most = Counter(op["type"] for op in ops).most_common(1)[0][0]
        raise CompileUnsupported(most, f"{len(ops)} operations exceed the {MAX_OPS} a model revision holds")
    for i, op in enumerate(ops):
        op["id"] = f"F-{i + 1:02d}"
        if op["type"] in BODY_TYPES:
            op["mode"] = "new" if i == 0 else "add"
        try:
            OPERATIONS_ADAPTER.validate_python([op])
        except ValidationError as exc:
            errors = exc.errors(include_url=False, include_context=False, include_input=False)
            text = "; ".join(f"{'.'.join(str(p) for p in e['loc'][2:]) or op['type']}: {e['msg']}" for e in errors[:4])
            raise ValueError(f"{requirement_of(op)} ({op['type']} {op['id']}): {text}") from None
    return ModelSpec.model_validate({"ops": ops})


def requirement_of(op: Any) -> str | None:
    """The requirement id a compiled op was made from (its label starts with it)."""
    label = (op.get("label") if isinstance(op, dict) else getattr(op, "label", None)) or ""
    head = label.split(" ", 1)[0]
    return head if REQ_ID_RE.match(head) else None


def build_problems(spec: ModelSpec, errors: Sequence[Any]) -> list[str]:
    """Kernel errors of a compiled spec, each naming the requirement its op was made from."""
    ops = {op.id: op for op in spec.ops}
    out = []
    for e in errors:
        op = ops.get(e.op_id or "")
        where = f"{requirement_of(op)} ({op.type} {op.id})" if op is not None else (e.op_id or "model")
        out.append(f"{where}: {e.code}: {e.message}")
    return out
