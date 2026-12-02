"""Feature-level reads of a solid: edge selection, hole detection and the drawing-style hole callout.

:func:`select_edges` evaluates a ModelSpec :class:`~app.cad.ops.EdgeSelector` with the protocol's GROUP rules
(:func:`cad_engines.query.group`, the one implementation shared with the workers):

- ``all``: every edge; ``vertical``: straight edges parallel to Z.
- ``top`` / ``bottom``: edges lying entirely in one horizontal plane, at the highest / lowest such level.
- ``top_outer`` / ``bottom_outer``: the ``top`` / ``bottom`` edges on the outer wire of an up- / down-facing planar
  face at that level (hole and pocket rims are excluded).
- ``near``: keep the ``max_count`` (default 1) edges of the group closest to the point (ties broken by edge centre).
  Without ``near``, ``max_count`` is ignored.

Seam and degenerated edges are never selected; no match is an empty list. Each edge is returned as
:func:`app.cad.occ.topo.edges` lists it (its orientation there).

:func:`detect_holes` finds hole-like bores on a solid (heuristic, for imported bases). A bore is a group of coaxial,
equal-radius cylindrical faces whose normals point at the axis (material outside) and that together cover the full
360°. An end is "closed" when material sits just beyond it (probe ring at 0.9 r, 0.25 r past the end); open at both
ends = through, closed at one = blind (axis points from the open end into the material), closed at both = unknown
(``through=None``). Identical bores are grouped with a count.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.TopAbs import TopAbs_IN

from cad_engines import query
from cad_engines.protocol import PlanError

from ..ops import EdgeSelector, hole_frame
from ..results import DetectedHole
from . import props, topo
from . import vec as v


def select_edges(shape: Any, selector: EdgeSelector) -> list[Any]:
    """The edges of ``shape`` an :class:`EdgeSelector` names (module doc); empty when none match."""
    s = topo.shape_of(shape)
    try:
        found = query.group(s, {"group": selector.group, "near": selector.near, "max_count": selector.max_count})
    except PlanError:  # GROUP refuses an empty selection; the kernel's selector answers it with no edges
        return []
    listed = {topo.key(e): e for e in topo.edges(s)}
    return [listed[topo.key(e)] for e in found]


def detect_holes(shape: Any) -> list[DetectedHole]:
    """Hole-like bores of a solid (module doc)."""
    s = topo.shape_of(shape)
    classifier = BRepClass3d_SolidClassifier(s)

    def inside(p: v.P3) -> bool:
        classifier.Perform(v.pnt(p), 1e-6)
        return classifier.State() == TopAbs_IN

    groups: dict[tuple, list[tuple[Any, float, v.P3, v.P3]]] = defaultdict(list)
    for face in topo.faces(s):
        if topo.geom_type(face) != GeomAbs_Cylinder:
            continue
        surf = BRepAdaptor_Surface(face).Cylinder()
        ax = surf.Axis()
        r = float(surf.Radius())
        d, o = v.vec(ax.Direction()), v.vec(ax.Location())
        dom = max(range(3), key=lambda i: abs(d[i]))  # canonical direction: dominant component positive
        if d[dom] < 0:
            d = -d
        o = o - d * v.dot(o, d)  # canonical origin: the axis point closest to the world origin
        pnt = topo.uv_point(face, 0.5, 0.5)
        radial = pnt - (o + d * v.dot(pnt - o, d))
        if v.length(radial) < 1e-9 or v.dot(topo.normal_at(face, pnt), radial) >= 0:
            continue  # outer cylinder (boss): not a hole
        key = (tuple(round(c, 4) + 0.0 for c in d), tuple(round(c, 3) + 0.0 for c in o), round(r, 4))
        groups[key].append((face, r, d, o))

    bores: list[dict[str, Any]] = []
    for items in groups.values():
        _, r, d, o = items[0]
        ts = [v.dot(topo.vertex_point(x) - o, d) for face, *_ in items for x in topo.vertices(face)]
        if not ts:
            continue
        t0, t1 = min(ts), max(ts)
        length = t1 - t0
        if length <= 1e-6:
            continue
        coverage = sum(props.area(f) for f, *_ in items) / (2 * math.pi * r * length)
        if coverage < 0.98:
            continue  # partial cylinder (fillet, slot end, ...)
        uu, vv, _ = (v.vec(a) for a in hole_frame((float(d[0]), float(d[1]), float(d[2]))))

        def closed(t_end: float, sign: float) -> bool:
            c = o + d * (t_end + sign * 0.25 * r)
            probes = [c] + [c + (uu * math.cos(a) + vv * math.sin(a)) * (0.9 * r)
                            for a in (k * math.pi / 4 for k in range(8))]
            return any(inside(p) for p in probes)

        lo_closed, hi_closed = closed(t0, -1.0), closed(t1, 1.0)
        if not lo_closed and not hi_closed:
            through: bool | None = True
            entry, axis = o + d * t1, -d
        elif lo_closed and not hi_closed:
            through, entry, axis = False, o + d * t1, -d
        elif hi_closed and not lo_closed:
            through, entry, axis = False, o + d * t0, d
        else:
            through, entry, axis = None, o + d * t1, -d
        bores.append({"diameter": round(2 * r, 4), "length": round(length, 4), "through": through,
                      "axis": [round(float(c), 6) + 0.0 for c in axis],
                      "entry": [round(float(c), 4) + 0.0 for c in entry]})

    grouped: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for b in bores:
        grouped[(b["diameter"], b["length"], b["through"], tuple(b["axis"]))].append(b)
    order = sorted(grouped.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]), kv[0][3]))
    return [DetectedHole(diameter=dia, length=length, through=through, axis=list(axis), count=len(items),
                         positions=sorted(i["entry"] for i in items)) for (dia, length, through, axis), items in order]


def _fmt(x: float) -> str:
    return f"{x:g}"


def hole_callout_text(diameter: float, depth: float | None, count: int = 1, counterbore: dict[str, float] | None = None,
                      countersink: dict[str, float] | None = None) -> str:
    """Drawing-style hole callout, e.g. ``4× Ø8 THRU`` or ``Ø6 ↧10 ⌴Ø11 ↧4``."""
    s = (f"{count}× " if count > 1 else "") + f"Ø{_fmt(diameter)} "
    s += "THRU" if depth is None else f"↧{_fmt(depth)}"
    if counterbore:
        s += f" ⌴Ø{_fmt(counterbore['diameter'])} ↧{_fmt(counterbore['depth'])}"
    if countersink:
        s += f" ⌵Ø{_fmt(countersink['diameter'])}×{_fmt(countersink.get('angle', 90.0))}°"
    return s
