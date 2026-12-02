"""Closed source contours of a drawing sheet, and sketch profiles resolved from them (BHD1 fresh build remediation WP06,
C25 / C26).

**Evidence (C25).** :func:`collect` turns the line work of one frame into closed outlines, each with a stable id:

- a closed LWPOLYLINE / 2D POLYLINE (``source`` ``polyline``, id ``K-<handle>``);
- a HATCH boundary loop (``hatch``, ``K-<handle>.<loop>``);
- LINE / ARC / open polyline runs whose ends meet within ``tol`` (``chain``, ``K-<lowest handle>+<other members>``).
  Dangling runs are pruned first; a run group that still branches (a vertex shared by more than two runs) is not
  guessed into loops, it is counted under ``contour_skipped["branching"]``.

Vertices are ``[x, y, bulge]`` in model-space drawing units (the bulge belongs to the segment to the next vertex,
``tan(sweep / 4)``, + = counter-clockwise), in the source's own order and coordinates. Block content keeps its INSERT
occurrence path (``insert_path``) and the block → model-space transform (``transform``, row-vector Matrix44); its
vertices are already transformed. A transform that would turn an arc into an ellipse (non-uniform scale), splines /
ellipse edges and non-planar entities are counted in ``contour_skipped``, never approximated.

**Resolution (C26).** The model never copies coordinates: a profile ``{"kind": "contour", "contour": id, "holes": [ids],
"origin": [x, y], "scale": s}`` (``ops.ContourProfile``) is replaced by :func:`resolve_contour_profiles` with the exact
sketch of those contours — frame-local mm, minus ``origin``, times ``scale``, bulges as arcs, closed by construction —
and ``source`` provenance (ids, origin, scale, SHA-256 of the geometry used), before the op list is validated. A stored
revision is therefore self-contained; the source ids stay visible on every resolved profile."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from .sketch import MAX_SEGMENTS

Box = tuple[float, float, float, float]
P2 = tuple[float, float]
Vertex = tuple[float, float, float]

CONTOUR_TYPES = frozenset({"LINE", "ARC", "LWPOLYLINE", "POLYLINE", "HATCH"})
#: Contour evidence characters per sheet / definition (frozen threshold contour_evidence_max_chars).
CONTOUR_EVIDENCE_MAX_CHARS = 60_000
_FLAT = 1e-12  # |bulge| below this is a straight segment
_HEX = re.compile(r"[0-9A-Fa-f]+")


class ContourEvidence(BaseModel):
    id: str
    source: Literal["polyline", "chain", "hatch", "lobe"]
    entities: list[str]  # DXF handles (block content: INSERT occurrence path / handle) in traversal order
    layer: str = "0"
    vertices: list[Vertex]  # [x, y, bulge] model-space drawing units, closed implicitly
    insert_path: list[str] = Field(default_factory=list)
    transform: list[float] | None = None  # row-vector Matrix44, block → model space (already applied to vertices)
    area: float = 0.0  # enclosed area, drawing units²
    bbox: Box
    frame_id: str | None = None
    view_id: str | None = None
    # An outline touching itself (a vertex on another of its segments) is no single sketch region: its simple lobes
    # (``source`` lobe, id ``<id>~<n>``, exact pieces of it) are contours too; ``pinches`` are the touch points.
    lobes: list[str] = Field(default_factory=list)
    pinches: list[P2] = Field(default_factory=list)
    parent: str | None = None


@dataclass
class _Run:
    """An open run of segments from ``pts[0]`` to ``pts[-1]`` (``bulges[i]`` for the segment from ``pts[i]``)."""

    ident: str
    pts: list[P2]
    bulges: list[float]


def _sweep_bulge(sweep_deg: float, ccw: bool) -> float:
    b = math.tan(math.radians(sweep_deg) / 4.0)
    return b if ccw else -b


def _planar(entity: Any) -> tuple[Any, bool] | None:
    """The entity's OCS and whether it mirrors (extrusion -Z); None when its plane is not the XY plane."""
    ocs = entity.ocs()
    uz = ocs.uz
    if abs(uz.x) > 1e-9 or abs(uz.y) > 1e-9:
        return None
    return ocs, uz.z < 0


def _wcs(ocs: Any, x: float, y: float, z: float) -> P2:
    p = ocs.to_wcs((x, y, z))
    return (float(p.x), float(p.y))


def _arc_run(ocs: Any, mirrored: bool, cx: float, cy: float, z: float, r: float, a0: float, a1: float, ccw: bool,
             ident: str) -> _Run | None:
    sweep = (a1 - a0) % 360.0
    if sweep <= 1e-12:
        return None
    p0 = _wcs(ocs, cx + r * math.cos(math.radians(a0)), cy + r * math.sin(math.radians(a0)), z)
    p1 = _wcs(ocs, cx + r * math.cos(math.radians(a1)), cy + r * math.sin(math.radians(a1)), z)
    b = _sweep_bulge(sweep, not mirrored)  # p0 -> p1 runs counter-clockwise in the OCS (angles are stored that way)
    return _Run(ident, [p0, p1], [b]) if ccw else _Run(ident, [p1, p0], [-b])


def _shapes(e: Any, ident: str) -> tuple[list[_Run], list[tuple[str, list[Vertex]]], str | None]:
    """(open runs, closed loops as (id suffix, vertices), skip reason) of one planar entity in model space."""
    t = e.dxftype()
    if t == "LINE":
        s, n = e.dxf.start, e.dxf.end
        return [_Run(ident, [(float(s.x), float(s.y)), (float(n.x), float(n.y))], [0.0])], [], None
    plane = _planar(e)
    if plane is None:
        return [], [], "non_planar"
    ocs, mirrored = plane
    sign = -1.0 if mirrored else 1.0
    if t == "ARC":
        c = e.dxf.center
        run = _arc_run(ocs, mirrored, c.x, c.y, c.z, e.dxf.radius, e.dxf.start_angle, e.dxf.end_angle, True, ident)
        return ([run] if run else []), [], None
    if t in ("LWPOLYLINE", "POLYLINE"):
        if t == "LWPOLYLINE":
            raw = [(float(x), float(y), float(b)) for x, y, b in e.get_points("xyb")]
            z, closed = float(e.dxf.get("elevation", 0.0)), bool(e.closed)
        else:
            if not e.is_2d_polyline or e.dxf.get("flags", 0) & 6:  # 3D / mesh, or a curve- / spline-fit polyline
                return [], [], "non_planar" if not e.is_2d_polyline else "curve_fit"
            raw = [(float(v.dxf.location.x), float(v.dxf.location.y), float(v.dxf.get("bulge", 0.0))) for v in e.vertices]
            z, closed = float(e.dxf.get("elevation", (0, 0, 0))[2]), bool(e.is_closed)
        pts = [(*_wcs(ocs, x, y, z), sign * b) for x, y, b in raw]
        if len(pts) < 2:
            return [], [], None
        if closed:
            return [], [("", pts)], None
        return [_Run(ident, [p[:2] for p in pts], [p[2] for p in pts[:-1]])], [], None
    if t == "HATCH":
        z = float(e.dxf.get("elevation", (0, 0, 0))[2])
        loops: list[tuple[str, list[Vertex]]] = []
        reason = None
        for n, path in enumerate(e.paths, start=1):
            if hasattr(path, "vertices"):  # polyline path
                pts = [(*_wcs(ocs, float(v[0]), float(v[1]), z), sign * float(v[2] if len(v) > 2 else 0.0)) for v in path.vertices]
                if len(pts) >= 2:
                    loops.append((f".{n}", pts))
                continue
            runs: list[_Run] = []
            for k, edge in enumerate(path.edges):
                kind = type(edge).__name__
                if kind == "LineEdge":
                    runs.append(_Run(f"{k}", [_wcs(ocs, edge.start.x, edge.start.y, z), _wcs(ocs, edge.end.x, edge.end.y, z)], [0.0]))
                elif kind == "ArcEdge":
                    run = _arc_run(ocs, mirrored, edge.center.x, edge.center.y, z, edge.radius, edge.start_angle,
                                   edge.end_angle, edge.ccw, f"{k}")
                    if run:
                        runs.append(run)
                else:
                    reason, runs = "curve_edge", []
                    break
            closed, _ = chain(runs, 1e-6 * max(1.0, _extent(runs)))
            loops.extend((f".{n}", verts) for verts, _ in closed[:1])
        return [], loops, reason
    return [], [], None


def _extent(runs: list[_Run]) -> float:
    pts = [p for r in runs for p in r.pts]
    if not pts:
        return 0.0
    return max(max(p[0] for p in pts) - min(p[0] for p in pts), max(p[1] for p in pts) - min(p[1] for p in pts))


def chain(runs: list[_Run], tol: float) -> tuple[list[tuple[list[Vertex], list[str]]], int]:
    """Closed loops formed by runs whose ends meet within ``tol``: ``([(vertices, run idents)], branching groups)``.
    Dangling runs are pruned; a group where some end is shared by more than two runs is counted, not split."""
    cell = tol if tol > 0 else 1e-9
    nodes: list[P2] = []
    grid: dict[tuple[int, int], list[int]] = {}

    def node(p: P2) -> int:
        gx, gy = round(p[0] / cell), round(p[1] / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    if math.dist(nodes[i], p) <= tol:
                        return i
        nodes.append(p)
        grid.setdefault((gx, gy), []).append(len(nodes) - 1)
        return len(nodes) - 1

    ends = [(node(r.pts[0]), node(r.pts[-1])) for r in runs]
    loops: list[tuple[list[Vertex], list[str]]] = []
    incident: dict[int, set[int]] = {}
    alive: set[int] = set()
    for k, (a, b) in enumerate(ends):
        if a == b:  # a run that closes on itself (an open polyline ending at its start)
            verts = [(p[0], p[1], bl) for p, bl in zip(runs[k].pts[:-1], runs[k].bulges)]
            if len(verts) >= 2 and abs(_area(verts)) > 0.0:
                loops.append((verts, [runs[k].ident]))
            continue
        alive.add(k)
        incident.setdefault(a, set()).add(k)
        incident.setdefault(b, set()).add(k)
    stack = [n for n, ks in incident.items() if len(ks) == 1]
    while stack:  # prune dangling runs
        n = stack.pop()
        for k in list(incident.get(n, ())):
            if k not in alive:
                continue
            alive.discard(k)
            for m in ends[k]:
                incident[m].discard(k)
                if len(incident[m]) == 1:
                    stack.append(m)
    seen: set[int] = set()
    branching = 0
    for first in sorted(alive, key=lambda k: ident_key(runs[k].ident)):
        if first in seen:
            continue
        group, todo = set(), [first]
        while todo:  # the connected group of this run
            k = todo.pop()
            if k in group:
                continue
            group.add(k)
            for m in ends[k]:
                todo.extend(incident[m] - group)
        seen |= group
        if any(len(incident[m]) != 2 for k in group for m in ends[k]):
            branching += 1
            continue
        verts: list[Vertex] = []
        idents: list[str] = []
        k, at = first, ends[first][0]
        for _ in range(len(group)):
            r = runs[k]
            fwd = ends[k][0] == at
            pts, bulges = (r.pts, r.bulges) if fwd else (r.pts[::-1], [-b for b in r.bulges[::-1]])
            verts.extend((p[0], p[1], b) for p, b in zip(pts[:-1], bulges))
            idents.append(r.ident)
            at = ends[k][1] if fwd else ends[k][0]
            nxt = [j for j in incident[at] if j != k]
            if nxt[0] == first:
                break
            k = nxt[0]
        if len(verts) >= 2 and abs(_area(verts)) > 0.0:
            loops.append((verts, idents))
    return loops, branching


def ident_key(ident: str) -> tuple[Any, ...]:
    """Handle order of an id / occurrence path (``A40F4+28``, ``1F/2A[3]/7``)."""
    out = []
    for part in ident.split("/"):
        m = _HEX.match(part)
        out.append((int(m.group(), 16) if m else 1 << 62, part))
    return tuple(out)


def _area(verts: list[Vertex]) -> float:
    """Signed area of a closed vertex/bulge loop (+ = counter-clockwise)."""
    a = 0.0
    n = len(verts)
    for i in range(n):
        x0, y0, b = verts[i]
        x1, y1, _ = verts[(i + 1) % n]
        a += x0 * y1 - x1 * y0
        if abs(b) > _FLAT:
            th = 4.0 * math.atan(b)
            c = math.hypot(x1 - x0, y1 - y0)
            r = c / (2.0 * math.sin(abs(th) / 2.0))
            a += math.copysign(r * r * (abs(th) - math.sin(abs(th))), th)
    return a / 2.0


def _bbox(verts: list[Vertex]) -> Box:
    """Bounding box of the loop's vertices and of the arc extremes between them."""
    xs, ys = [v[0] for v in verts], [v[1] for v in verts]
    n = len(verts)
    for i in range(n):
        x0, y0, b = verts[i]
        if abs(b) <= _FLAT:
            continue
        x1, y1, _ = verts[(i + 1) % n]
        (cx, cy), r, ccw = arc_of((x0, y0), (x1, y1), b)
        a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
        sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
        for k in range(4):
            q = k * math.pi / 2
            rel = (q - a0) % (2 * math.pi) if ccw else -((a0 - q) % (2 * math.pi))
            if abs(rel) <= abs(sweep):
                xs.append(cx + r * math.cos(q))
                ys.append(cy + r * math.sin(q))
    return (min(xs), min(ys), max(xs), max(ys))


def arc_of(p: P2, q: P2, bulge: float) -> tuple[P2, float, bool]:
    """Centre, radius and direction (counter-clockwise) of the arc from ``p`` to ``q`` with ``bulge``."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    d = math.hypot(dx, dy)
    k = (1.0 - bulge * bulge) / (4.0 * bulge)  # signed distance from the chord midpoint to the centre, in chords
    cx, cy = (p[0] + q[0]) / 2.0 - k * dy, (p[1] + q[1]) / 2.0 + k * dx
    return (cx, cy), d * (1.0 + bulge * bulge) / (4.0 * abs(bulge)), bulge > 0


def collect(items: Iterable[tuple[Any, str, Any]], tol: float) -> tuple[list[ContourEvidence], Counter[str]]:
    """The closed contours among ``(entity, ident, block → model matrix or None)`` of one frame (see the module doc)."""
    contours: list[ContourEvidence] = []
    skipped: Counter[str] = Counter()
    runs: list[_Run] = []
    meta: dict[str, tuple[str, list[str], list[float] | None]] = {}  # run ident -> (layer, insert path, transform)
    for entity, ident, matrix in items:
        t = entity.dxftype()
        if t not in CONTOUR_TYPES:
            continue
        layer = str(entity.dxf.get("layer", "0"))
        insert_path = ident.split("/")[:-1]
        transform = [float(v) for v in matrix] if matrix is not None else None
        if matrix is not None:
            try:
                entity = entity.copy()
                entity.transform(matrix)
            except Exception as exc:  # an arc / bulge under non-uniform scale is an ellipse: never approximated
                skipped["nonuniform_insert_scale" if "uniform" in str(exc) else "unreadable_insert_content"] += 1
                continue
        try:
            open_runs, closed, reason = _shapes(entity, ident)
        except Exception:
            skipped["unreadable_geometry"] += 1
            continue
        if reason:
            skipped[reason] += 1
        for suffix, verts in closed:
            if abs(_area(verts)) <= 0.0:
                continue
            contours.append(_contour(f"K-{ident}{suffix}", "hatch" if t == "HATCH" else "polyline", [ident], layer,
                                     verts, insert_path, transform))
        for r in open_runs:
            meta[r.ident] = (layer, insert_path, transform)
            runs.append(r)
    loops, branching = chain(runs, tol)
    if branching:
        skipped["branching"] += branching
    for verts, idents in loops:
        anchor = min(idents, key=ident_key)
        layers = {meta[i][0] for i in idents}
        paths = {tuple(meta[i][1]) for i in idents}
        one = len(paths) == 1 and len({tuple(meta[i][2] or ()) for i in idents}) == 1
        contours.append(_contour(f"K-{anchor}" + (f"+{len(idents) - 1}" if len(idents) > 1 else ""), "chain", idents,
                                 layers.pop() if len(layers) == 1 else "*", verts,
                                 list(paths.pop()) if one else [], meta[anchor][2] if one else None))
    for c in list(contours):
        parts, pinches = lobes(c.vertices, tol)
        if len(parts) > 1:
            c.lobes, c.pinches = [f"{c.id}~{n}" for n in range(1, len(parts) + 1)], pinches
            contours.extend(_contour(lid, "lobe", c.entities, c.layer, part, c.insert_path, c.transform).model_copy(
                update={"parent": c.id}) for lid, part in zip(c.lobes, parts))
    return sorted(contours, key=lambda c: ident_key(c.id[2:])), skipped


MAX_PINCH_VERTICES = 512  # longer loops (large hatch boundaries) are not searched for self-touching points


def _on_segment(p: P2, a: Vertex, b: Vertex, tol: float) -> float | None:
    """Where ``p`` lies on the segment a → b (bulge a[2]) as the swept angle / chord fraction from a, else None."""
    if abs(a[2]) <= _FLAT:
        dx, dy = b[0] - a[0], b[1] - a[1]
        ll = dx * dx + dy * dy
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll if ll > 0 else 0.0
        if -1e-12 <= t <= 1 + 1e-12 and math.dist(p, (a[0] + t * dx, a[1] + t * dy)) <= tol:
            return t
        return None
    (cx, cy), r, ccw = arc_of(a[:2], b[:2], a[2])
    if abs(math.dist(p, (cx, cy)) - r) > tol:
        return None
    sweep = 4.0 * math.atan(abs(a[2]))
    rel = (math.atan2(p[1] - cy, p[0] - cx) - math.atan2(a[1] - cy, a[0] - cx)) * (1 if ccw else -1) % (2 * math.pi)
    return rel if rel <= sweep + 1e-12 else None


def lobes(verts: list[Vertex], tol: float) -> tuple[list[list[Vertex]], list[P2]]:
    """The simple loops of a loop that touches itself (a vertex on another of its segments or on another vertex), split
    exactly at the touch points (an arc is split into two arcs of the same circle); zero-area spikes are dropped."""
    todo, out, pinches = [list(verts)], [], []
    while todo:
        v = todo.pop()
        n = len(v)
        hit = _touch(v, tol) if n <= MAX_PINCH_VERTICES else None
        if hit is None:
            out.append(v)
            continue
        i, j, at = hit
        p = v[i][:2]
        a, b = v[j], v[(j + 1) % n]
        pinches.append((p[0], p[1]))
        if math.dist(p, b[:2]) <= tol:
            k = (j + 1) % n
        elif math.dist(p, a[:2]) <= tol:
            k = j
        else:  # insert the touch point into segment j, splitting an arc into two of the same circle
            sweep = 4.0 * math.atan(abs(a[2]))
            sign = 1.0 if a[2] >= 0 else -1.0
            b1, b2 = ((0.0, 0.0) if abs(a[2]) <= _FLAT else
                      (sign * math.tan(at / 4.0), sign * math.tan((sweep - at) / 4.0)))
            v = [*v[:j], (a[0], a[1], b1), (p[0], p[1], b2), *v[j + 1:]]
            k = j + 1
            i = i + 1 if i > j else i
        lo, hi = sorted((i, k))
        for part in (v[lo:hi], v[hi:] + v[:lo]):
            if len(part) >= 2 and abs(_area(part)) > tol * tol:
                todo.append(part)
    return out, pinches


def _touch(v: list[Vertex], tol: float) -> tuple[int, int, float] | None:
    """The first vertex ``i`` lying on another segment ``j`` of the loop, as ``(i, j, where on j)``. Each vertex is
    tested only against the segments whose box, grown by ``2 tol``, holds it (found through a grid of those boxes)."""
    n = len(v)
    boxes = []
    for j in range(n):
        x0, y0, x1, y1 = _bbox([v[j], (*v[(j + 1) % n][:2], 0.0)])
        boxes.append((x0 - 2 * tol, y0 - 2 * tol, x1 + 2 * tol, y1 + 2 * tol))
    lo_x, lo_y, hi_x, hi_y = zip(*boxes)
    cell = max(max(hi_x) - min(lo_x), max(hi_y) - min(lo_y)) / math.sqrt(n) or 1.0
    grid: dict[tuple[int, int], list[int]] = {}
    for j, (x0, y0, x1, y1) in enumerate(boxes):
        for gx in range(math.floor(x0 / cell), math.floor(x1 / cell) + 1):
            for gy in range(math.floor(y0 / cell), math.floor(y1 / cell) + 1):
                grid.setdefault((gx, gy), []).append(j)
    for i, (x, y, _) in enumerate(v):
        for j in grid.get((math.floor(x / cell), math.floor(y / cell)), ()):  # ascending j: the first hit as before
            b = boxes[j]
            if j in (i, (i - 1) % n) or not (b[0] <= x <= b[2] and b[1] <= y <= b[3]):
                continue
            at = _on_segment((x, y), v[j], v[(j + 1) % n], tol)
            if at is not None:
                return i, j, at
    return None


def _contour(cid: str, source: str, entities: list[str], layer: str, verts: list[Vertex], insert_path: list[str],
             transform: list[float] | None) -> ContourEvidence:
    return ContourEvidence(id=cid, source=source, entities=entities, layer=layer, vertices=verts, insert_path=insert_path,
                           transform=transform, area=abs(_area(verts)), bbox=_bbox(verts))


# --------------------------------------------------------------------------- #
# Resolution: contour ids -> sketch profiles (C26)
# --------------------------------------------------------------------------- #


def digest(vertices: list[Vertex]) -> str:
    return hashlib.sha256(json.dumps([list(v) for v in vertices], separators=(",", ":")).encode()).hexdigest()


def _loop(cid: str, table: Mapping[str, Mapping[str, Any]], origin: P2, scale: float) -> dict[str, Any]:
    entry = table.get(cid)
    if entry is None:
        known = ", ".join(sorted(table)[:12]) or "none on this sheet"
        raise ValueError(f"contour {cid!r} is not in this sheet's contour evidence (ids: {known}{' …' if len(table) > 12 else ''})")
    pts: list[Vertex] = []
    for x, y, b in entry["vertices"]:
        p = ((x - origin[0]) * scale, (y - origin[1]) * scale, float(b))
        if pts and math.dist(pts[-1][:2], p[:2]) <= 1e-9:
            pts[-1] = (*pts[-1][:2], p[2])  # a zero-length source segment carries no geometry; the next one keeps its bulge
            continue
        pts.append(p)
    if len(pts) > 1 and math.dist(pts[-1][:2], pts[0][:2]) <= 1e-9:
        pts.pop()
    if len(pts) < 2 or (len(pts) == 2 and all(abs(p[2]) <= _FLAT for p in pts)):
        raise ValueError(f"contour {cid!r} does not enclose an area")
    if len(pts) > MAX_SEGMENTS:
        raise ValueError(f"contour {cid!r} has {len(pts)} segments; one sketch loop takes at most {MAX_SEGMENTS} "
                         "(missing capability: longer source loops)")
    segs: list[dict[str, Any]] = []
    for i, (x, y, b) in enumerate(pts):
        q = pts[(i + 1) % len(pts)][:2]
        if abs(b) <= _FLAT:
            segs.append({"kind": "line", "to": list(q)})
        else:
            c, _, ccw = arc_of((x, y), q, b)
            segs.append({"kind": "arc", "to": list(q), "center": list(c), "ccw": ccw})
    return {"start": list(pts[0][:2]), "segments": segs}


def contour_sketch(profile: Mapping[str, Any], table: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The sketch profile of a contour reference (see the module docstring); ValueError names what is wrong."""
    cid = profile.get("contour")
    holes = profile.get("holes") or []
    origin = profile.get("origin", (0.0, 0.0))
    scale = profile.get("scale", 1.0)
    if not isinstance(cid, str) or not isinstance(holes, list) or not all(isinstance(h, str) for h in holes):
        raise ValueError("a contour profile names its outline id in 'contour' and inner loop ids in 'holes'")
    if (not isinstance(origin, (list, tuple)) or len(origin) != 2
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in origin)):
        raise ValueError("'origin' is the frame-local mm point [x, y] that becomes the profile's (0, 0)")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not (math.isfinite(scale) and scale > 0):
        raise ValueError("'scale' (part mm per drawing mm, e.g. 2 on a 1:2 view) must be a positive number")
    o = (float(origin[0]), float(origin[1]))
    outer = _loop(cid, table, o, float(scale))
    used = [cid, *holes]
    return {"kind": "sketch", **outer, "holes": [_loop(h, table, o, float(scale)) for h in holes],
            "source": {"contour": cid, "holes": list(holes), "origin": list(o), "scale": float(scale),
                       "sha256": hashlib.sha256("".join(table[i]["sha256"] for i in used).encode()).hexdigest()}}


def resolve_contour_profiles(ops: list[Any], table: Mapping[str, Mapping[str, Any]]) -> tuple[list[Any], list[str]]:
    """Replace every ``{"kind": "contour"}`` profile of raw op dicts by its resolved sketch; problems in the
    validation-error form (``op #n (id, type) profile: …``). A ``source`` a reply wrote on a sketch is dropped: only
    the resolution sets it."""
    out: list[Any] = []
    problems: list[str] = []
    for n, op in enumerate(ops, start=1):
        profile = op.get("profile") if isinstance(op, dict) else None
        if isinstance(profile, dict) and profile.get("kind") == "contour":
            try:
                op = {**op, "profile": contour_sketch(profile, table)}
            except ValueError as exc:
                problems.append(f"op #{n} ({op.get('id')}, {op.get('type')}) profile: {exc}")
        elif isinstance(profile, dict) and "source" in profile:
            op = {**op, "profile": {k: v for k, v in profile.items() if k != "source"}}
        out.append(op)
    return out, problems


def frame_table(contours: Iterable[ContourEvidence], to_local: Any) -> dict[str, dict[str, Any]]:
    """Resolution table of one frame: id -> frame-local mm vertices (``to_local`` maps a drawing point) and a digest of
    exactly those vertices."""
    table: dict[str, dict[str, Any]] = {}
    for c in contours:
        verts = [(*to_local((x, y)), b) for x, y, b in c.vertices]
        table[c.id] = {"vertices": verts, "sha256": digest(verts)}
    return table
