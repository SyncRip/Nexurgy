"""Paper geometry of one drawing sheet, read back from its DXF (WP09 / C36).

``check_sheet(doc, page, sheet_h)`` returns

- ``regions``: the frame (``border``, its inner rectangle), ``title_block``, ``notes`` and ``bom`` (any table above the
  title block) in sheet mm, y up. A page that records ``regions`` (generated since WP09) is checked against its record;
  an older page's regions are identified from the template geometry every Nexurgy sheet shares: the frame and the title
  block are the closed polylines on layer BORDER, the notes block runs from the frame corner to the title block up to its
  ``NOTES:`` heading (5 mm above its baseline), the table is the BORDER grid standing on the title block.
- ``sheet_keepout``: every content entity (view geometry, hatches, centre and cutting lines, dimensions, leaders,
  balloons, hole callouts) that leaves the frame or enters a reserved region, with its entity type, layer, region and
  the overlap (``overlap_mm2`` of its extent, ``length_mm`` of a line inside the region). View geometry is reported per
  view (``entity = "view"``: the union of that view's VISIBLE / HIDDEN / CENTER / HATCH entities), annotation per entity.
- ``view_overlap``: pairs of views whose drawn extents (geometry plus the annotation attributed to them) intersect.
  Annotation belongs to the view holding its anchor (a dimension's first definition point, a leader's end, a balloon's
  leader end), else to the nearest view; the views come from the page record (``views[].bbox``, sheet mm y down).
- ``readability`` (assembly sheets): dimension text height, the dimension-line spacing per view and the short side of
  every main view (each projection but the isometric) against the frozen thresholds (A3 basis, scaled linearly with
  the sheet width).
"""

from __future__ import annotations

import math
from typing import Any

from ezdxf import bbox as dxfbbox

Box = tuple[float, float, float, float]

GEOMETRY_LAYERS = frozenset({"VISIBLE", "HIDDEN", "CENTER", "HATCH"})
OUTLINE_LAYERS = frozenset({"VISIBLE", "HIDDEN"})
CONTENT_LAYERS = GEOMETRY_LAYERS | {"CUTLINE", "DIM", "LEADER", "BALLOON", "CALLOUT"}
RESERVED = ("title_block", "notes", "bom")
MIN_AREA_MM2 = 0.5  # extents touching a region edge (text metrics, arrow tips) are not violations
MIN_LENGTH_MM = 0.5
ANCHOR_TOL = 1.0
BALLOON_R = 4.5  # assembly_drawing.BALLOON_R: a balloon's leader starts on its circle
NOTES_HEAD_ABOVE = 5.0  # drawing._notes_block: the NOTES: heading baseline sits 5 mm below the block top
A3_WIDTH = 420.0
# Frozen readability thresholds (BHD1 acceptance runbook, G0-5): A3 basis, scaled with the sheet width
MIN_DIM_TEXT_MM = 2.5
MIN_VIEW_SHORT_SIDE_MM = 60.0
MIN_DIM_SPACING_MM = 7.0
# Proposed for G0-5 confirmation: a main view drawn at natural size or larger (scale >= 1:1) is legible whatever its short
# side (a 10 mm plate edge-on at 1:1); without it every small or slender assembly is blown up to A1 or never fits.
NATURAL_SCALE = 1.0


def _area(b: Box | None) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1]) if b else 0.0


def _meet(a: Box, b: Box) -> Box | None:
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (x0, y0, x1, y1) if x0 <= x1 and y0 <= y1 else None


def _union(a: Box | None, b: Box) -> Box:
    return b if a is None else (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _clip(p: tuple[float, float], q: tuple[float, float], r: Box) -> float:
    """Length of segment pq inside rectangle r (Liang–Barsky)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for pk, qk in ((-dx, p[0] - r[0]), (dx, r[2] - p[0]), (-dy, p[1] - r[1]), (dy, r[3] - p[1])):
        if abs(pk) < 1e-12:
            if qk < 0:
                return 0.0
            continue
        t = qk / pk
        if pk < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
    return max(0.0, t1 - t0) * math.hypot(dx, dy)


def _dist(p: tuple[float, float], b: Box) -> float:
    return math.hypot(max(b[0] - p[0], 0.0, p[0] - b[2]), max(b[1] - p[1], 0.0, p[1] - b[3]))


def _boxes(entities: list[Any]) -> list[tuple[Any, Box]]:
    out = []
    for e in entities:
        ext = dxfbbox.extents([e], fast=True)
        if ext.has_data:
            out.append((e, (ext.extmin.x, ext.extmin.y, ext.extmax.x, ext.extmax.y)))
    return out


def _closed_boxes(msp: Any) -> list[Box]:
    out = []
    for e in msp.query("LWPOLYLINE"):
        if e.dxf.layer.upper() == "BORDER" and e.closed:
            pts = list(e.get_points("xy"))
            out.append((min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)))
    return out


def identify_regions(doc: Any) -> dict[str, Box]:
    """Regions of a sheet without a record, from the template geometry (see the module doc)."""
    msp = doc.modelspace()
    frames = sorted(_closed_boxes(msp), key=_area, reverse=True)
    if not frames:
        return {}
    border = frames[0]
    out: dict[str, Box] = {"border": border}
    title = next((b for b in frames[1:] if abs(b[2] - border[2]) < 0.5 and abs(b[1] - border[1]) < 0.5), None)
    if title is None:
        return out
    out["title_block"] = title
    head = [e for e in msp.query("TEXT") if e.dxf.text.strip() == "NOTES:"]
    if head:
        out["notes"] = (border[0], border[1], title[0], max(e.dxf.insert[1] for e in head) + NOTES_HEAD_ABOVE)
    grid = [e for e in msp.query("LINE") if e.dxf.layer.upper() == "BORDER" and min(e.dxf.start[0], e.dxf.end[0]) >= title[0] - 0.5
            and max(e.dxf.start[0], e.dxf.end[0]) <= title[2] + 0.5 and min(e.dxf.start[1], e.dxf.end[1]) >= title[3] - 0.5]
    if grid:
        out["bom"] = (title[0], title[3], title[2], max(max(e.dxf.start[1], e.dxf.end[1]) for e in grid))
    return out


def _anchor(e: Any, box: Box, leaders: list[Any]) -> tuple[float, float]:
    t = e.dxftype()
    if t == "DIMENSION":
        p = e.dxf.get("defpoint2")
        if p is not None:
            return (p[0], p[1])
    elif t == "LINE":
        return (e.dxf.end[0], e.dxf.end[1])
    elif t == "LWPOLYLINE":
        p = next(iter(e.get_points("xy")), None)
        if p is not None:
            return (p[0], p[1])
    elif t == "INSERT":
        c = (e.dxf.insert[0], e.dxf.insert[1])
        lead = min(leaders, key=lambda ln: abs(math.dist((ln.dxf.start[0], ln.dxf.start[1]), c) - BALLOON_R), default=None)
        if lead is not None and abs(math.dist((lead.dxf.start[0], lead.dxf.start[1]), c) - BALLOON_R) < 1e-3:
            return (lead.dxf.end[0], lead.dxf.end[1])
        return c
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _label(doc: Any, e: Any) -> str | None:
    if e.dxftype() == "INSERT":
        blk = doc.blocks.get(e.dxf.name)
        return next((x.dxf.text for x in blk if x.dxftype() == "TEXT"), None) if blk is not None else None
    if e.dxftype() == "DIMENSION":
        try:
            return f"{e.get_measurement() * float(e.override().get('dimlfac', 1.0) or 1.0):.2f}"
        except Exception:  # noqa: BLE001 - kinds ezdxf cannot measure
            return None
    if e.dxftype() == "TEXT":
        return e.dxf.get("text") or None
    return None


def _entries(doc: Any, views: dict[str, Box]) -> list[dict[str, Any]]:
    """Content entities with their extents; view geometry merged per view (see the module doc)."""
    msp = doc.modelspace()
    content = [e for e in msp if e.dxf.get("layer", "").upper() in CONTENT_LAYERS]
    leaders = [e for e in content if e.dxftype() == "LINE" and e.dxf.layer.upper() == "LEADER"]

    def owner(p: tuple[float, float]) -> str | None:
        return min(views, key=lambda n: (_dist(p, views[n]) > ANCHOR_TOL, _dist(p, views[n]), n)) if views else None

    merged: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for e, box in _boxes(content):
        layer = e.dxf.layer.upper()
        if layer in GEOMETRY_LAYERS and views:
            name = owner(((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0))
            m = merged.setdefault(name, {"entity": "view", "layer": "VISIBLE", "view": name, "box": None, "outline": None, "count": 0})  # type: ignore[arg-type]
            m["box"] = _union(m["box"], box)
            if layer in OUTLINE_LAYERS:
                m["outline"] = _union(m["outline"], box)
            m["count"] += 1
            continue
        a = _anchor(e, box, leaders)
        seg = ((e.dxf.start[0], e.dxf.start[1]), (e.dxf.end[0], e.dxf.end[1])) if e.dxftype() == "LINE" else None
        out.append({"entity": e.dxftype(), "layer": layer, "handle": e.dxf.handle, "view": owner(a), "box": box,
                    "label": _label(doc, e), "segment": seg})
    return [merged[k] for k in sorted(merged)] + out


def _keepout(entries: list[dict[str, Any]], regions: dict[str, Box]) -> list[dict[str, Any]]:
    border = regions.get("border")
    out = []
    for en in entries:
        b, seg = en["box"], en.get("segment")
        hits: list[tuple[str, float, float]] = []
        if border is not None:
            inside = _meet(b, border)
            area = _area(b) - _area(inside)
            length = (math.dist(*seg) - _clip(*seg, border)) if seg else 0.0
            if area > MIN_AREA_MM2 or length > MIN_LENGTH_MM:
                hits.append(("border", area, length))
        for name in RESERVED:
            r = regions.get(name)
            if r is None:
                continue
            area = _area(_meet(b, r))
            length = _clip(*seg, r) if seg else 0.0
            if area > MIN_AREA_MM2 or length > MIN_LENGTH_MM:
                hits.append((name, area, length))
        for region, area, length in hits:
            v = {"entity": en["entity"], "layer": en["layer"], "region": region, "overlap_mm2": round(area, 3),
                 "length_mm": round(length, 3), "view": en["view"], "box": [round(c, 3) for c in b]}
            for k in ("handle", "label", "count"):
                if en.get(k) is not None:
                    v[k] = en[k]
            out.append(v)
    return out


def _overlaps(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Box]]:
    ext: dict[str, Box] = {}
    for en in entries:
        if en["view"] is not None:
            ext[en["view"]] = _union(ext.get(en["view"]), en["box"])
    names = sorted(ext)
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            area = _area(_meet(ext[a], ext[b]))
            if area > MIN_AREA_MM2:
                pairs.append({"views": [a, b], "overlap_mm2": round(area, 3)})
    return pairs, ext


def _readability(doc: Any, entries: list[dict[str, Any]], page_views: list[dict[str, Any]], factor: float) -> dict[str, Any]:
    msp = doc.modelspace()
    dims = list(msp.query("DIMENSION"))
    heights, lines = [], {}
    view_of = {en["handle"]: en["view"] for en in entries if en["entity"] == "DIMENSION"}
    for d in dims:
        ovr = d.override()
        heights.append(float(ovr.get("dimtxt", 2.5) or 0.0) * float(ovr.get("dimscale", 1.0) or 1.0))
        vertical = abs(abs(float(d.dxf.get("angle", 0.0))) - 90.0) < 1e-6
        base = d.dxf.defpoint
        lines.setdefault((view_of.get(d.dxf.handle), vertical), set()).add(round(base[0] if vertical else base[1], 3))
    gaps = [b - a for vals in lines.values() for a, b in zip(sorted(vals), sorted(vals)[1:])]
    outline = {en["view"]: en["outline"] for en in entries if en["entity"] == "view" and en.get("outline")}
    main = [v["name"] for v in page_views if v.get("kind") == "projection" and v.get("name") != "iso" and v.get("name") in outline]
    sides = {n: round(min(outline[n][2] - outline[n][0], outline[n][3] - outline[n][1]), 3) for n in main}
    need = MIN_VIEW_SHORT_SIDE_MM * factor
    scale_of = {v["name"]: float(v.get("scale") or 0.0) for v in page_views}
    natural = sorted(n for n, s in sides.items() if s < need - 1e-6 and scale_of.get(n, 0.0) >= NATURAL_SCALE - 1e-9)
    short = sorted(n for n, s in sides.items() if s < need - 1e-6 and n not in natural)
    ok_text = not heights or min(heights) >= MIN_DIM_TEXT_MM - 1e-9
    ok_gap = not gaps or min(gaps) >= MIN_DIM_SPACING_MM - 1e-6
    return {"ok": not short and ok_text and ok_gap, "sheet_factor": round(factor, 4),
            "min_dimension_text_mm": round(min(heights), 3) if heights else None,
            "min_dimension_spacing_mm": round(min(gaps), 3) if gaps else None,
            "main_view_short_sides_mm": sides, "views_below_threshold": short, "natural_size_views": natural,
            "thresholds": {"min_dimension_text_mm": MIN_DIM_TEXT_MM, "min_view_short_side_mm": round(need, 3),
                           "min_dimension_spacing_mm": MIN_DIM_SPACING_MM, "natural_scale": NATURAL_SCALE}}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def check_sheet(doc: Any, page: Any, sheet_h: float) -> dict[str, Any]:
    """Keep-out, view overlap and (assembly sheets) readability of one page, from its DXF (see the module doc)."""
    rec = _get(page, "regions")
    regions = {k: tuple(rec[k]) for k in ("border", *RESERVED) if rec.get(k)} if rec else identify_regions(doc)
    page_views = [v if isinstance(v, dict) else v.model_dump(mode="json") for v in (_get(page, "views") or [])]
    views = {v["name"]: (v["bbox"][0], sheet_h - v["bbox"][3], v["bbox"][2], sheet_h - v["bbox"][1]) for v in page_views}
    entries = _entries(doc, views)
    pairs, extents = _overlaps(entries)
    out: dict[str, Any] = {"regions": {k: [round(c, 3) for c in b] for k, b in regions.items()},
                           "sheet_keepout": _keepout(entries, regions), "view_overlap": pairs,
                           "view_extents": {k: [round(c, 3) for c in b] for k, b in extents.items()}}
    if _get(page, "role") == "assembly" and views and "border" in regions:
        width = regions["border"][2] + regions["border"][0]  # frame + its margin on both sides
        out["readability"] = _readability(doc, entries, page_views, width / A3_WIDTH)
    return out
