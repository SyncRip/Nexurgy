"""Interface datums resolved on a part revision's real B-rep (CAP-03; tolerances TOL-P / TOL-A / TOL-AX).

A part revision an assembly reuses as stored (``source.existing``) carries no record of the interfaces the current
design declares for it, and a design-built revision only exposes an interface its STEP really has. Both resolve a
declared interface here, on the solid itself: an ``axis`` on a cylindrical face (a hole or a shaft) whose axis passes
through the declared point along the declared direction, a ``plane`` on a planar face through the declared point with
the declared normal (either sense). A pattern interface resolves axis by axis. An axis needs at least a half-round
cylinder on its line (a hole, a shaft, a D-shaft, a slot end): a corner fillet or another partial arc there is a
look-alike, never the hole. An axis that declares a ``diameter`` (book 4.3.1 item 2: type, size and position) needs a
cylinder of that diameter on its line (within TOL_MM; a counterbore line has two): a hole of another size at the right
place does not resolve. Without a declared diameter the size is not checked.

Exactly one geometric support resolves a datum. None at the declared place is ``missing``; several distinct ones —
or none at the declared place while several of that type and direction exist elsewhere (two equal holes) — are
``ambiguous``. Both list the supports of that type and direction as candidates (``F<i>``: the face's index in the
STEP's face map, with its position), so a follow-up can state which one is meant. A datum is never re-bound to a
feature at another place, and nothing here changes the revision.

Pure geometry on an OCP shape; no database.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .assembly_model import Datum
from .datums import _axis, _plane

#: TOL-P / TOL-AX: a declared point lies on the support's axis / plane within this distance (mm).
TOL_MM = 0.01
#: TOL-A / TOL-AX: the declared direction is parallel to the support's axis / normal within this angle (rad).
TOL_RAD = 1e-4
#: Candidates listed for a datum that does not resolve (nearest first).
MAX_CANDIDATES = 8

V3 = tuple[float, float, float]


def _sub(a: V3, b: V3) -> V3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: V3, b: V3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross_norm(a: V3, b: V3) -> float:
    return math.sqrt((a[1] * b[2] - a[2] * b[1]) ** 2 + (a[2] * b[0] - a[0] * b[2]) ** 2 + (a[0] * b[1] - a[1] * b[0]) ** 2)


def _unit(v: V3) -> V3:
    n = math.sqrt(_dot(v, v))
    return (v[0] / n, v[1] / n, v[2] / n)


def _canonical(d: V3) -> V3:
    """An axis direction with its sense fixed (largest component positive): a cylinder has no preferred sense."""
    k = max(range(3), key=lambda i: abs(d[i]))
    return d if d[k] > 0 else (-d[0], -d[1], -d[2])


def _parallel(a: V3, b: V3) -> bool:
    return _cross_norm(a, b) <= TOL_RAD


def _foot(p: V3, origin: V3, d: V3, kind: str) -> V3:
    """The point of the support (axis line / plane) nearest to ``p``."""
    w = _sub(p, origin)
    if kind == "cylinder":
        t = _dot(w, d)
        return (origin[0] + t * d[0], origin[1] + t * d[1], origin[2] + t * d[2])
    t = _dot(w, d)
    return (p[0] - t * d[0], p[1] - t * d[1], p[2] - t * d[2])


def _distance(p: V3, origin: V3, d: V3, kind: str) -> float:
    w = _sub(p, origin)
    return _cross_norm(w, d) if kind == "cylinder" else abs(_dot(w, d))


def _r(v: Any, nd: int = 6) -> list[float]:
    return [round(float(x), nd) + 0.0 for x in v]


@dataclass(frozen=True)
class Support:
    """One geometric support of a solid: the faces lying on one axis line (cylinders) or on one plane.

    ``origin`` is the point of the line / plane nearest to the part origin, ``direction`` the axis (sense fixed) or the
    first face's outward normal; ``diameters`` every cylinder diameter on the line (a counterbore has two); ``arc``: the
    largest angle (rad) one radius covers on the line; ``full``: a whole hole / shaft (a closed cylinder), not a fillet
    or a partial arc."""

    id: str
    type: str
    origin: V3
    direction: V3
    faces: tuple[int, ...]
    diameters: tuple[float, ...] = ()
    arc: float = 0.0
    full: bool = False

    def out(self) -> dict[str, Any]:
        """JSON form; ``label`` names it for a person (``F7 Ø10 at (20, 0, 0) along (0, 0, 1)``)."""
        at, d = _r(self.origin), _r(self.direction, 9)
        size = "Ø" + "/".join(f"{x:g}" for x in sorted({round(x, 4) for x in self.diameters})) + " " if self.diameters else ""
        out: dict[str, Any] = {"id": self.id, "type": self.type, "faces": list(self.faces), "at": at, "dir": d,
                               "label": f"{self.id} {size}{self.type} at ({', '.join(f'{x:g}' for x in at)}) "
                                        f"along ({', '.join(f'{x:g}' for x in d)})"}
        if self.type == "cylinder":
            out.update(diameters=[round(x, 6) for x in self.diameters], full=self.full)
        return out


def supports(shape: Any) -> list[Support]:
    """The cylinder lines and planes of ``shape`` (faces in the STEP's face-map order; the caller holds the kernel lock)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    cast = getattr(TopoDS, "Face_s", None) or getattr(TopoDS, "Face")
    # per group: [type, origin, direction, faces, {radius: span}]
    groups: list[list[Any]] = []
    for i in range(1, faces.Extent() + 1):
        face = cast(faces.FindKey(i))
        surface = BRepAdaptor_Surface(face)
        kind = surface.GetType()
        if kind == GeomAbs_Cylinder:
            cyl = surface.Cylinder()
            ax, radius = cyl.Axis(), float(cyl.Radius())
            typ, d = "cylinder", _canonical(_unit(ax.Direction().Coord()))
            u0, u1, _v0, _v1 = BRepTools.UVBounds_s(face)
            span = float(u1 - u0)
        elif kind == GeomAbs_Plane:
            ax, radius, span = surface.Plane().Axis(), 0.0, 0.0
            typ, d = "plane", _unit(ax.Direction().Coord())
            if face.Orientation() == TopAbs_REVERSED:
                d = (-d[0], -d[1], -d[2])  # the outward normal
        else:
            continue
        at = tuple(float(c) for c in ax.Location().Coord())
        origin = _foot((0.0, 0.0, 0.0), at, d, typ)  # type: ignore[arg-type]
        group = next((g for g in groups if g[0] == typ and _parallel(g[2], d) and _distance(origin, g[1], g[2], typ) <= TOL_MM), None)
        if group is None:
            groups.append([typ, origin, d, [i], {radius: span}])
        else:
            group[3].append(i)
            key = next((r for r in group[4] if abs(r - radius) <= TOL_MM / 2), radius)
            group[4][key] = group[4].get(key, 0.0) + span
    out = []
    for typ, origin, d, fs, spans in groups:
        arc = max(spans.values()) if typ == "cylinder" else 0.0
        out.append(Support(id="+".join(f"F{i}" for i in fs), type=typ, origin=origin, direction=d, faces=tuple(fs),
                           diameters=tuple(sorted(2 * r for r in spans)) if typ == "cylinder" else (), arc=arc,
                           full=typ == "cylinder" and arc >= 2 * math.pi - 1e-6))
    return out


#: Supports a design author is shown per reused revision (:func:`listing`).
MAX_LISTED = 24


def _num(v: float, nd: int) -> str:
    """``v`` to ``nd`` fixed decimals, trailing zeros dropped (never exponent or 6-significant-digit form, so a copied
    coordinate stays within TOL_MM however large)."""
    return f"{round(float(v), nd) + 0.0:.{nd}f}".rstrip("0").rstrip(".")


def listing(found: list[Support], limit: int = MAX_LISTED) -> list[str]:
    """What a design author may declare an interface on, in the part's own frame, one line each: every hole / shaft
    line at least half round (what an ``axis`` resolves on; ``partial`` when not a whole cylinder) as ``axis Ø10 at
    (0, 0, 0) dir (0, 0, 1)``, then every plane as ``plane at (0, 0, 8) normal (0, 0, 1)``; at most ``limit`` lines,
    the last one counting the rest."""
    axes = sorted((s for s in found if s.type == "cylinder" and s.arc >= math.pi - 1e-6), key=lambda s: not s.full)
    rows = []
    for s in [*axes, *(s for s in found if s.type == "plane")]:
        at, d = (", ".join(_num(x, 4) for x in s.origin), ", ".join(_num(x, 6) for x in s.direction))
        if s.type == "cylinder":
            size = "/".join(_num(x, 4) for x in sorted({round(x, 4) for x in s.diameters}))
            rows.append(f"axis Ø{size} at ({at}) dir ({d})" + ("" if s.full else " partial"))
        else:
            rows.append(f"plane at ({at}) normal ({d})")
    return rows if len(rows) <= limit else [*rows[:limit - 1], f"{len(rows) - limit + 1} more supports not listed"]


def resolve(declared: list[Datum], found: list[Support],
            diameters: dict[str, float] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(resolved, problems) for the declared interface datums (:func:`app.cad.datums.interface_datums`) on ``found``;
    ``diameters``: the declared diameter per interface key (an axis ``if.<key>``, a pattern's ``if.<key>.axis[i]``).

    A resolved entry is the datum on the real geometry — the declared point projected onto the support, the support's
    direction in the declared sense — as ``{name, kind, origin, direction, x_dir, source: "geometry", support}``. A
    problem is ``{datum, status: missing | ambiguous, reason, declared, candidates}``."""
    resolved: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    for d in declared:
        dia = (diameters or {}).get(d.name[3:].split(".axis[")[0]) if d.kind == "axis" and d.name.startswith("if.") else None
        decl = {"kind": d.kind, "at": _r(d.origin), "dir": _r(d.direction, 9), **({"diameter": dia} if dia else {})}
        if d.kind not in ("axis", "plane"):
            problems.append({"datum": d.name, "status": "missing", "declared": decl, "candidates": [],
                             "reason": f"a {d.kind} interface has no face to resolve on the stored geometry"})
            continue
        typ = "cylinder" if d.kind == "axis" else "plane"
        direction = _unit(d.direction)
        sized = lambda s: not dia or any(abs(x - dia) <= TOL_MM for x in s.diameters)  # noqa: E731
        same = [s for s in found if s.type == typ and _parallel(s.direction, direction)]
        here = [s for s in same if _distance(d.origin, s.origin, s.direction, typ) <= TOL_MM]
        round_ = [s for s in here if typ == "plane" or s.arc >= math.pi - 1e-6]  # a fillet / partial arc is not a hole
        fits = [s for s in round_ if sized(s)]
        if len(fits) == 1:
            s = fits[0]
            sense = s.direction if _dot(s.direction, direction) >= 0 else (-s.direction[0], -s.direction[1], -s.direction[2])
            at = _foot(d.origin, s.origin, s.direction, typ)
            datum = _axis(d.name, at, sense) if typ == "cylinder" else _plane(d.name, at, sense)
            resolved.append({"name": datum.name, "kind": datum.kind, "origin": list(datum.origin), "direction": list(datum.direction),
                             "x_dir": list(datum.x_dir), "source": "geometry", "support": s.out()})
            continue
        pool = fits or [s for s in same if typ == "plane" or s.full]
        pool = sorted(pool, key=lambda s: _distance(d.origin, s.origin, s.direction, typ))
        of_size = [s for s in pool if sized(s)]  # all of ``pool`` without a declared diameter
        size = f"Ø{dia:g} " if dia else ""
        what = f"{size}cylindrical face (hole / shaft) on an axis" if typ == "cylinder" else "planar face"
        where = f"through ({', '.join(f'{x:g}' for x in decl['at'])}) along ({', '.join(f'{x:g}' for x in decl['dir'])})"
        if fits:
            status, reason = "ambiguous", f"{len(fits)} distinct {what}s lie {where} within {TOL_MM} mm"
        elif len(of_size) > 1:
            status, reason = "ambiguous", (f"no {what} {where} within {TOL_MM} mm; {len(of_size)} {size}{typ}s of that "
                                           "direction exist elsewhere and the declaration does not say which one")
        else:
            status, reason = "missing", (f"no {what} {where} within {TOL_MM} mm"
                                         + (f"; another size lies there: {'; '.join(s.out()['label'] for s in round_)}" if round_
                                            else "; only a partial arc (a fillet / round under 180°) lies there" if here else "")
                                         + (f"; the only {size}{typ} of that direction is elsewhere" if of_size else ""))
        problems.append({"datum": d.name, "status": status, "reason": reason, "declared": decl,
                         "candidates": [s.out() for s in pool[:MAX_CANDIDATES]]})
    return resolved, problems
