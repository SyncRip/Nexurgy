"""Independent read-back of annotation semantics from DXF bytes: the ``drawing.annotation_semantic`` check
(task 10-29 design §0 "Read-back", development brief §4).

The reader queries the entities of the actual file with ezdxf. It never goes through :func:`drafting.import_dxf` and
never trusts the target ids of our XDATA spec: an annotation is found by its own id, its native representation is
read (DIMENSION type, definition points, measurement computed from them, DIMLFAC, DIMTOL / DIMLIM values, text;
TOLERANCE content; symbol block insert with its attributes, or the TEXTs tied to it in the DWG variant), and its
targets are resolved **by geometry in the file**:

- a diameter / radius dimension: the circle or arc concentric with its definition points with the measured radius
  (the other members of an ``n×`` set: circles of that radius elsewhere in the file);
- a linear / aligned / angular dimension: the geometry passing through its extension-line origins / ray points;
- a symbol: the geometry (or the dimension line / extension lines of a dimension) under its leader tip, else under
  its anchor (the roughness symbol's tip, the datum triangle's base).

The result is compared with the version's semantics and with the **geometry** of the version's targets, so a file
whose two hole dimensions point at each other's hole fails even when every id in the metadata is unchanged (N33).
The same code reads the LibreDWG ``dwg2dxf`` readback of the DWG (same engine as the writer: said in the record).
An association that exists only in metadata (a frame without a leader) is reported ``unlinked``, never claimed. L3
(associativity inside another CAD) is not claimed.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import io
import math
from decimal import Decimal
from typing import Any

import ezdxf

from . import annotation_spec as spec
from . import drafting as d

CHECK = "drawing.annotation_semantic"
GEOM_TOL = 1e-4  # mm: file coordinates against the version's geometry
TOUCH_TOL = d.ATTACH_TOL  # mm: an anchor point on geometry
_NATIVE = {"dimension": "DIMENSION", "fcf": "TOLERANCE", "roughness": "INSERT", "datum": "INSERT"}
_DIMTYPES = {"linear": (0,), "aligned": (0, 1), "angular": (2, 5), "diameter": (3,), "radius": (4,)}


def _p(v: Any) -> d.P2:
    return (float(v[0]), float(v[1]))


def _same(a: Any, b: Any) -> bool:
    """Geometry values equal within GEOM_TOL (numbers, points, lists, dicts); strings / flags exactly."""
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= GEOM_TOL
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _same_geometry(f: Any, t: Any) -> bool:
    """A file geometry entity (as a drafting model) is the version's target geometry."""
    if f.type != t.type:
        return False
    if f.type == "line":
        return _same(sorted([f.p1, f.p2]), sorted([t.p1, t.p2]))
    if f.type == "arc":
        return _same([f.center, f.radius], [t.center, t.radius]) and all(
            abs(((x - y) + 180.0) % 360.0 - 180.0) <= 1e-6 for x, y in ((f.start_angle, t.start_angle), (f.end_angle, t.end_angle)))
    keys = ("center", "radius") if f.type == "circle" else ("points", "bulges", "closed")
    return all(_same(getattr(f, k), getattr(t, k)) for k in keys)


class _File:
    """The entities of one DXF, read once: annotations by their own id, geometry as drafting models (no ids)."""

    def __init__(self, data: bytes):
        from ezdxf.filemanagement import dxf_stream_info

        # strict read in the file's own encoding (UTF-8 for R2010, the code page of a DWG readback's R2000)
        encoding = dxf_stream_info(io.TextIOWrapper(io.BytesIO(data), encoding="ascii", errors="replace")).encoding
        self.doc = ezdxf.read(io.TextIOWrapper(io.BytesIO(data), encoding=encoding, errors="surrogateescape"))
        self.msp = self.doc.modelspace()
        self.by_id: dict[str, list[Any]] = {}
        self.attribs: dict[str, dict[str, str]] = {}  # annotation id -> attribute TEXTs (DWG variant)
        self.leaders: dict[str, list[d.P2]] = {}
        for e in self.msp:
            x = d.xdata_tags(e)
            eid, role = x.get("id"), x.get("role", "")
            if not eid:
                continue
            if role == "attrib" and e.dxftype() == "TEXT":
                self.attribs.setdefault(eid, {})[x.get("tag", "").upper()] = d.unescape(e.dxf.text)
            elif role == "annotation_leader" and e.dxftype() == "LEADER":
                self.leaders[eid] = [_p(v) for v in e.vertices]
            else:
                self.by_id.setdefault(eid, []).append(e)
        self._geometry: list[tuple[Any, Any]] | None = None

    @property
    def geometry(self) -> list[tuple[Any, Any]]:
        """(file entity, drafting model) of every LINE / LWPOLYLINE / CIRCLE / ARC in model space."""
        if self._geometry is None:
            self._geometry = []
            for e in self.msp:
                t = e.dxftype()
                try:
                    if t == "LINE":
                        m = d.parse_entity({"id": "G", "type": "line", "p1": _p(e.dxf.start), "p2": _p(e.dxf.end)})
                    elif t == "CIRCLE":
                        m = d.parse_entity({"id": "G", "type": "circle", "center": _p(e.dxf.center), "radius": float(e.dxf.radius)})
                    elif t == "ARC":
                        m = d.parse_entity({"id": "G", "type": "arc", "center": _p(e.dxf.center), "radius": float(e.dxf.radius),
                                            "start_angle": float(e.dxf.start_angle), "end_angle": float(e.dxf.end_angle)})
                    elif t == "LWPOLYLINE":
                        pts = list(e.get_points("xyb"))
                        bul = [float(p[2]) for p in pts]
                        m = d.parse_entity({"id": "G", "type": "polyline", "points": [_p(p) for p in pts],
                                            "bulges": bul if any(bul) else None, "closed": bool(e.closed)})
                    else:
                        continue
                except d.DraftingError:
                    continue
                self._geometry.append((e, m))
        return self._geometry

    def dimension_lines(self, e: Any) -> list[tuple[d.P2, d.P2]]:
        """The LINEs of a DIMENSION's rendered block (dimension line, extension lines)."""
        name = e.dxf.get("geometry")
        blk = self.doc.blocks.get(name) if name else None
        return [(_p(x.dxf.start), _p(x.dxf.end)) for x in blk if x.dxftype() == "LINE"] if blk is not None else []


def _touch(m: Any, p: d.P2) -> bool:
    if d.distance_to(m, p) <= TOUCH_TOL:
        return True
    return m.type in ("circle", "arc") and d._dist(m.center, p) <= TOUCH_TOL


# --------------------------------------------------------------------------- #
# native readings
# --------------------------------------------------------------------------- #


def _dim_reading(e: Any) -> dict[str, Any]:
    """Type, definition points, measurement computed from them, effective DIMSTYLE variables, text of a DIMENSION."""
    dxf, dt = e.dxf, e.dimtype
    g = {k: _p(dxf.get(k)) for k in ("defpoint", "defpoint2", "defpoint3", "defpoint4") if dxf.hasattr(k)}
    origin: dict[str, Any] = {}
    if dt in (0, 1):
        a, b = g["defpoint2"], g["defpoint3"]
        if dt == 0:
            u = d._unit(float(dxf.get("angle", 0.0)))
            value = abs((b[0] - a[0]) * u[0] + (b[1] - a[1]) * u[1])
        else:
            value = d._dist(a, b)
        anchors = [a, b]
        origin = {"p1": a, "p2": b}
    elif dt in (3, 4):
        a, b = g["defpoint"], g["defpoint4"]
        center, radius = (((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0), d._dist(a, b) / 2.0) if dt == 3 else (a, d._dist(a, b))
        value = 2.0 * radius if dt == 3 else radius
        anchors = [a, b]
        origin = {"center": center, "radius": radius}
    elif dt in (2, 5):
        if dt == 2:
            l1, l2 = (g["defpoint2"], g["defpoint3"]), (g["defpoint4"], g["defpoint"])
            vertex = d._intersect(*l1, *l2)
            rays = [l1[1] if vertex is None or d._dist(l1[1], vertex) >= d._dist(l1[0], vertex) else l1[0],
                    l2[1] if vertex is None or d._dist(l2[1], vertex) >= d._dist(l2[0], vertex) else l2[0]]
        else:
            vertex, rays = g["defpoint4"], [g["defpoint2"], g["defpoint3"]]
        if vertex is None:
            value = math.nan
        else:
            a1 = math.atan2(rays[0][1] - vertex[1], rays[0][0] - vertex[0])
            a2 = math.atan2(rays[1][1] - vertex[1], rays[1][0] - vertex[0])
            ang = abs(math.degrees(a2 - a1)) % 360.0
            value = 360.0 - ang if ang > 180.0 else ang
        anchors = [p for p in (vertex, *rays) if p is not None]
        origin = {"center": vertex}
    else:
        return {"dimtype": dt, "unsupported": True}
    v = d.dim_vars(e, "dimlfac", "dimgap", *d.TOLERANCE_VARS)
    return {"dimtype": dt, "handle": dxf.handle, "defpoints": {k: list(p) for k, p in g.items()}, "measurement": round(value, 9),
            "anchors": anchors, "origin": origin, "vars": {k: v[k] for k in sorted(v)}, "text": d.unescape(dxf.get("text", "") or "")}


def _quantized(x: float, digits: int) -> Decimal:
    return Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-digits))


def _tolerance_mismatch(t: spec.Tolerance | None, v: dict[str, Any], shown: float) -> str | None:
    """None when the DIMTOL / DIMLIM variables carry the version's tolerance (values at the written precision)."""
    tol, lim = bool(v.get("dimtol")), bool(v.get("dimlim"))
    tp, tm = float(v.get("dimtp") or 0.0), float(v.get("dimtm") or 0.0)
    if t is None or (t.kind == "fit" and t.upper is None):
        return None if not tol and not lim else f"the file has {'DIMTOL' if tol else 'DIMLIM'} but the version no deviations"
    if t.kind == "limits":
        assert t.limit_upper is not None and t.limit_lower is not None
        n = max(d.decimals(t.limit_upper), d.decimals(t.limit_lower))
        got = (_quantized(shown + tp, n), _quantized(shown - tm, n))
        if not lim or tol or got != (spec.dec(t.limit_upper), spec.dec(t.limit_lower)):
            return f"limits {t.limit_lower}–{t.limit_upper} read back as DIMLIM={int(lim)} {got[1]}–{got[0]}"
        return None
    assert t.upper is not None and t.lower is not None
    n = max(d.decimals(t.upper), d.decimals(t.lower))
    got = (_quantized(tp, n), _quantized(-tm, n))
    if not tol or got != (spec.dec(t.upper), spec.dec(t.lower)):
        return f"deviations {t.upper}/{t.lower} read back as DIMTOL={int(tol)} {got[0]}/{got[1]}"
    return None


def _symbol_reading(f: _File, e: Any, eid: str) -> dict[str, Any]:
    if e.dxftype() == "TOLERANCE":
        xa = e.dxf.get("x_axis_vector", (1.0, 0.0, 0.0))
        return {"handle": e.dxf.handle, "content": d.unescape(e.dxf.get("content", "")), "insert": _p(e.dxf.insert),
                "rotation": math.degrees(math.atan2(xa[1], xa[0])) % 360.0,
                "fields": d.parse_fcf_content(e.dxf.get("content", ""))}
    block = d.decode_name(e.dxf.name).upper()
    attribs = {a.dxf.tag.upper(): d.unescape(a.dxf.text) for a in e.attribs} or f.attribs.get(eid, {})
    return {"handle": e.dxf.handle, "block": block, "attribs": attribs, "insert": _p(e.dxf.insert),
            "rotation": float(e.dxf.get("rotation", 0.0)) % 360.0, "scale": float(e.dxf.get("xscale", 1.0)),
            "fields": d.symbol_fields(block, attribs)}


# --------------------------------------------------------------------------- #
# targets by geometry
# --------------------------------------------------------------------------- #


def _resolve_targets(f: _File, a: Any, reading: dict[str, Any], state_ents: dict[str, Any], out: dict[str, Any],
                     mismatches: list[str]) -> None:
    """Each target of the version is looked for among the file's geometry at the annotation's anchors (never by the
    ids in the spec); the file entity that matches its geometry is recorded with its handle (and the id the file
    gives it, which must be the same)."""
    targets = []
    if a.type == "dimension":
        anchors, circle = reading["anchors"], reading["origin"] if a.dimtype in ("diameter", "radius") else None
    else:
        tip = (f.leaders.get(a.id) or [None])[0]
        anchors = [tip] if tip is not None else ([reading["insert"]] if a.type in ("roughness", "datum") else [])
        circle = None
    for ref in a.refs:
        t = state_ents.get(ref)
        if t is None:
            targets.append({"entity_id": ref, "status": "dangling"})
            continue
        if not anchors:
            targets.append({"entity_id": ref, "status": "unlinked"})  # the file holds no geometric link
            continue
        hit, how = None, "geometry"
        if t.type in d.GEOMETRY_TYPES:
            for fe, m in f.geometry:
                at = (m.type in ("circle", "arc") and d._dist(m.center, circle["center"]) <= TOUCH_TOL
                      and abs(m.radius - circle["radius"]) <= TOUCH_TOL) if circle else any(_touch(m, p) for p in anchors)
                if at and _same_geometry(m, t):
                    hit = fe
                    break
            if hit is None and circle and a.count:  # another member of an n× set: the same size elsewhere in the file
                hit = next((fe for fe, m in f.geometry if _same_geometry(m, t) and m.type in ("circle", "arc")
                            and abs(m.radius - circle["radius"]) <= TOUCH_TOL), None)
                how = "set_member"
        elif t.type == "dimension":  # a feature of size: the leader tip on that dimension's lines
            for fe in f.msp.query("DIMENSION"):
                r = _dim_reading(fe)
                same = not r.get("unsupported") and fe.dimtype in _DIMTYPES[t.dimtype] and abs(r["measurement"] - d.measure(t)[0]) <= GEOM_TOL \
                    and all(_same(r["origin"].get(k), getattr(t, k)) for k in r["origin"] if hasattr(t, k) and getattr(t, k) is not None)
                if same and any(d._seg_dist(p, *ln) <= TOUCH_TOL for p in anchors for ln in f.dimension_lines(fe)):
                    hit = fe
                    break
        if hit is None:
            mismatches.append(f"{a.id}: target {ref} ({t.type}) is not the geometry at the annotation's place in the file")
            targets.append({"entity_id": ref, "status": "not_found"})
            continue
        file_id = d.xdata_tags(hit).get("id")
        if file_id is not None and file_id != ref:
            mismatches.append(f"{a.id}: the file names the geometry of target {ref} {file_id!r}")
        targets.append({"entity_id": ref, "status": "resolved", "by": how, "handle": hit.dxf.handle, "file_id": file_id})
    if circle and targets and not any(t.get("by") == "geometry" for t in targets):
        mismatches.append(f"{a.id}: none of its targets is the circle / arc at the dimension's definition points")
    out["targets"] = targets


# --------------------------------------------------------------------------- #
# the check
# --------------------------------------------------------------------------- #


def _check_dimension(a: Any, r: dict[str, Any], mm: list[str]) -> None:
    if r.get("unsupported") or r["dimtype"] not in _DIMTYPES[a.dimtype]:
        mm.append(f"{a.id}: {a.dimtype} dimension read back as DIMENSION type {r['dimtype']}")
        return
    if abs(r["measurement"] - d.measure(a)[0]) > GEOM_TOL:
        mm.append(f"{a.id}: measures {d.fmt(d.measure(a)[0], 4)} but the file's definition points measure {d.fmt(r['measurement'], 4)}")
    for k, got in r["origin"].items():
        want = getattr(a, k, None)
        if want is not None and got is not None and not _same(got, want):
            mm.append(f"{a.id}: {k} {want} read back as {got}")
    lfac = float(r["vars"].get("dimlfac") or 1.0)
    if a.dimtype != "angular" and abs(lfac - a.dimlfac) > 1e-9 * max(1.0, a.dimlfac):
        mm.append(f"{a.id}: DIMLFAC {a.dimlfac:g} read back as {lfac:g}")
    # the text as shown (a literal value and "<>" showing the same value read the same; the value itself is the
    # measurement compared above)
    value = d.fmt(d.shown_value(a))
    label, want = d.label_from_native(r["text"], a.dimtype).replace("<>", value), d.dimension_label(a).replace("<>", value)
    if label != want:
        mm.append(f"{a.id}: text {want!r} read back as {label!r}")
    shown = r["measurement"] * (lfac if a.dimtype != "angular" else 1.0)
    why = _tolerance_mismatch(a.tolerance, r["vars"], shown)
    if why:
        mm.append(f"{a.id}: {why}")
    if (float(r["vars"].get("dimgap") or 0.0) < 0) != a.basic:
        mm.append(f"{a.id}: basic (boxed) {a.basic} read back as {not a.basic}")


def _check_symbol(a: Any, r: dict[str, Any], mm: list[str], leader: list[d.P2] | None) -> None:
    fields = r["fields"]
    if fields is None:
        mm.append(f"{a.id}: the {a.type} in the file is not readable ({r.get('content') or r.get('block')})")
        return
    for k, got in fields.items():
        if k == "type":
            continue
        want = d._json(getattr(a, k))
        if got != want:
            mm.append(f"{a.id}: {k} {want!r} read back as {got!r}")
    if not _same(r["insert"], a.insert) or abs(((r["rotation"] - a.rotation) + 180.0) % 360.0 - 180.0) > 1e-6:
        mm.append(f"{a.id}: placed at {a.insert} / {a.rotation:g}° but the file has {r['insert']} / {r['rotation']:g}°")
    if a.type != "fcf" and abs(r["scale"] - a.height) > GEOM_TOL:
        mm.append(f"{a.id}: height {a.height:g} read back as {r['scale']:g}")
    if not _same(leader, a.leader):
        mm.append(f"{a.id}: leader {a.leader} read back as {leader}")


def check_annotation_semantic(data: bytes, state: d.DraftState) -> dict[str, Any]:
    """Read every annotation of ``state`` back from the DXF bytes and compare its native representation, its exact
    spec and its targets' geometry with the version (``{check, status, mismatches, items, ...}``)."""
    out: dict[str, Any] = {"check": CHECK, "reader": f"ezdxf {ezdxf.__version__} entity queries on the file bytes; targets "
                           "resolved by geometry, never by import_dxf or the XDATA target ids"}
    try:
        f = _File(data)
    except Exception as exc:  # noqa: BLE001 — an unreadable file fails the check
        return {**out, "status": "failed", "mismatches": [f"the file does not load: {type(exc).__name__}: {str(exc)[:200]}"]}
    mm: list[str] = []
    if int(f.doc.header.get("$INSUNITS", 0) or 0) != 4:
        mm.append(f"file units $INSUNITS={f.doc.header.get('$INSUNITS')} are not millimetres")
    ents = {e.id: e for e in state.entities}
    annotations = [e for e in state.entities if e.type in d.ANNOTATION_TYPES]
    items: list[dict[str, Any]] = []
    counts = {"resolved": 0, "unlinked": 0, "dangling": 0, "not_found": 0}
    for a in annotations:
        found = f.by_id.get(a.id, [])
        native = [x for x in found if x.dxftype() == _NATIVE[a.type]]
        if not native:
            mm.append(f"{a.id}: no native {_NATIVE[a.type]} in the file" + (
                f" (written as {', '.join(sorted({x.dxftype() for x in found}))})" if found else ""))
            continue
        e = native[0]
        before = len(mm)
        if a.type == "dimension":
            r = _dim_reading(e)
            _check_dimension(a, r, mm)
            item = {"id": a.id, "type": a.type, "native": f"DIMENSION:{r['dimtype']}", "handle": e.dxf.handle,
                    **{k: r[k] for k in ("measurement", "defpoints", "vars", "text") if k in r}}
        else:
            r = _symbol_reading(f, e, a.id)
            _check_symbol(a, r, mm, f.leaders.get(a.id))
            item = {"id": a.id, "type": a.type, "native": e.dxftype(), "handle": e.dxf.handle,
                    **{k: r[k] for k in ("content", "block", "attribs") if k in r}}
        sp = d.read_spec(d.xdata_tags(e))
        want = {k: v for k, v in d.spec_payload(a).items() if k != "refs"}
        if sp is None or {k: v for k, v in sp.items() if k != "refs"} != want:
            mm.append(f"{a.id}: the exact spec (XDATA) is " + ("missing" if sp is None else "not the version's semantics"))
        if a.refs and not r.get("unsupported"):
            _resolve_targets(f, a, r, ents, item, mm)
            for t in item["targets"]:
                counts[t["status"]] += 1
        item["status"] = "failed" if len(mm) > before else "passed"
        items.append(item)
    known = {a.id for a in annotations}
    for eid, found in sorted(f.by_id.items()):
        if eid not in known and any(d.read_spec(d.xdata_tags(x)) for x in found):
            mm.append(f"{eid}: an annotation in the file that the version does not have")
    return {**out, "status": "failed" if mm else "passed", "annotations": len(annotations),
            "matched": sum(1 for i in items if i["status"] == "passed"), "targets": counts, "mismatches": mm[:60], "items": items[:300]}
