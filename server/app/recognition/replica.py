"""Recognition results → drawing document content (task 10-29 design §0 "Replica", "Apply", "Invalidation").

:func:`build_state` turns the page results of one run into ``partroute-drafting/2`` content: one sheet per page,
placed along model x; sheet scale = the page's main-view scale; entities on their sheet (a detail view stays at its
paper position and its dimensions carry ``dimlfac`` = sheet scale ÷ view scale); entity ids ``E-…``, field ids
``F-…``; ``recognition`` (field records keyed by entity id; the scale of a view no text states keyed
``<sheet>/<view>``; a scale-stating record names the views it governs, ``normalized.governs``) and
``recognition_pages`` (the page ledger, with each page's front-end conditions and the scale it was read at); the page
render as the sheet's underlay at its exact transform (``mm_per_px`` from the stored render → paper transform), tied
to its sheet so a person's calibration marks the page calibrated. A field's entity carries the targets its record
claims as ``refs`` (annotations, texts and leaders alike; an unbound or ambiguous field claims none).

:func:`merge_into` applies a later run of the same pages to existing content: pages are matched by ``page_hash``
(never by index or name; equal pages keep their own sheets, and the same page from another source lands on the sheet
it was placed on). A sheet keeps its views under its own ids (``Sheet.views``): a later run's views are matched to them
by region, so every view id in the records (the view a field was read in, the views a scale record governs) names the
same view across runs. Fields are matched by identity — the same shape bound to the same targets — and evidence-box
overlap only breaks ties; a new field that identity makes one with no field but that overlaps a field a person owns is
added and kept as a conflict, never matched by overlap alone. What a person did is never replaced or brought back
(N17): an entity they modified, corrected, confirmed, rebound, rejected or deleted (a tombstone on its sheet), the
targets of a field they own, what edits set on the sheet (title block, BOM, scale) and an underlay they placed or
calibrated; when the new run reads one differently that comes back as a conflict, and a new field bound to a target
the person changed is never accepted. Untouched recognised entities are updated in place (their ids, and so every
reference to them, stay), vanished ones are removed, new ones added.

A page result describes page content only (it may be a cached result of an equal page elsewhere): :func:`relabel`
gives it the page's identity in this source, and the replica stamps the document's source id on its evidence.

Signatures (design §0 "Invalidation") are the drafting model's own (:func:`app.cad.drafting.geometry_signature`,
:func:`app.cad.drafting.record_signature`), stamped once the content is complete, so the save path's
``refresh_recognition`` finds every auto-accepted field current.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..cad import drafting
from ..cad.annotation_spec import TRUSTED_PAPER_SCALE, FieldRecord, LedgerCondition, PageLedgerEntry, field_status
from ..cad.drafting import BOM_COLUMNS, DEFAULT_LAYERS, FRAME_LAYERS, TARGETED_TYPES, TEXT_TYPES, TITLE_FIELDS
from .profile import PROFILE_VERSION
from .result import PageResult

REPLICA_VERSION = "dr-replica/3"

_CFG = ConfigDict(extra="forbid")

#: Paper millimetres left between consecutive sheets in model space.
SHEET_GAP_PAPER_MM = 20.0

POINT_KEYS = ("p1", "p2", "center", "location", "insert")
POINT_LIST_KEYS = ("points", "leader")
LENGTH_KEYS = ("radius", "height", "width")
#: Review actions by which a person took ownership of a field (a merge never overwrites it).
PERSON_ACTIONS = ("confirm", "correct", "rebind", "reject")
#: Why a person owns what they removed (a merge never brings that reading back).
DROPPED = ("rejected", "deleted")


class PageRender(BaseModel):
    """The stored render of a page (the run service's ``render_sha`` blob) to place as the sheet's underlay: pixels of
    the page's ``render_px`` space (pixel edges at integers, top-left origin; every page, vector or raster, has its
    render's ``render_px → paper_mm`` transform)."""

    model_config = _CFG
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    content_type: str = "image/png"
    name: str = Field("", max_length=200)
    file_version_id: str | None = None


# --------------------------------------------------------------------------- #
# identity
# --------------------------------------------------------------------------- #


def relabel(pr: PageResult, *, page_index: int, page_id: str) -> PageResult:
    """The result as the page at ``page_index`` / ``page_id`` of this source (same content hash: a cached result may
    have been computed for an equal page at another index or in another source)."""
    if (pr.page.index, pr.page.page_id) == (page_index, page_id):
        return pr
    records = [r.model_copy(update={"evidence": r.evidence.model_copy(update={"page_id": page_id})}) for r in pr.records]
    return pr.model_copy(update={"page": pr.page.model_copy(update={"index": page_index, "page_id": page_id}),
                                 "records": records})


def _sourced(pr: PageResult, source_id: str) -> PageResult:
    """The result's evidence and conflict values under the document's source id."""
    records = [r.model_copy(update={"evidence": r.evidence.model_copy(update={"source_id": source_id})})
               for r in pr.records]
    conflicts = [{**c, "values": [{**v, "source": v.get("source") or source_id} for v in c.get("values", [])]}
                 for c in pr.conflicts]
    return pr.model_copy(update={"records": records, "conflicts": conflicts})


def view_key(sheet_id: str, view_id: str) -> str:
    """The record key of the scale of a view no text states (``S2/V1``)."""
    return f"{sheet_id}/{view_id}"


def _governs(pr: PageResult, rec: FieldRecord) -> list[str]:
    """The views a record states the scale of (C3): its ``normalized.governs``, else the views whose scale evidence
    names it as the stating text (``stated_record``) and, for a view's own scale record, that view."""
    governs = rec.normalized.get("governs")
    if isinstance(governs, list):
        return [str(v) for v in governs]
    return [v.id for v in pr.views if rec.entity_id in (v.id, v.evidence.stated_record)]


def _in_views(pr: PageResult, vmap: Mapping[str, str]) -> PageResult:
    """The result under its sheet's view ids (``vmap``: run view id → sheet view id; others keep theirs): its views,
    the main view, the view each record was read in, a view's scale record, and on every record that states a scale
    the views it governs (``normalized.governs``)."""
    def m(v: str | None) -> str | None:
        return vmap.get(v, v) if v is not None else None

    records = []
    for r in pr.records:
        norm = {**r.normalized, **{k: m(r.normalized[k]) for k in ("view_id", "inherited_from")
                                   if isinstance(r.normalized.get(k), str)}}
        if governs := _governs(pr, r):
            norm["governs"] = [m(v) for v in governs]
        records.append(r.model_copy(update={"entity_id": m(r.entity_id), "normalized": norm,
                                            "evidence": r.evidence.model_copy(update={"view_id": m(r.evidence.view_id)})}))
    views = [v.model_copy(update={"id": m(v.id), "evidence": v.evidence.model_copy(
        update={"inherited_from": m(v.evidence.inherited_from)})}) for v in pr.views]
    return pr.model_copy(update={"records": records, "views": views,
                                 "sheet": pr.sheet.model_copy(update={"main_view": m(pr.sheet.main_view)})})


def _sheet_views(sheet: dict[str, Any], pr: PageResult, old: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The run's view ids → the sheet's (R2-41, C3). A view is the region it covers: a run's view is the sheet view
    its box overlaps most (IoU ≥ 0.5, one to one); a view the sheet does not have gets the next id no view and no
    record of the sheet (``old``, by key) uses. The sheet keeps every view it had, with the new boxes. A sheet saved
    before it kept its views knows those whose own scale record (``<sheet>/<view>``) gives the box."""
    have = {v["id"]: list(v["bbox"]) for v in sheet.get("views") or []} or {
        r["evidence"]["view_id"]: list(r["evidence"]["bbox"]) for k, r in old.items()
        if k.startswith(f"{sheet['id']}/") and r["evidence"].get("view_id")}
    used = {r["evidence"].get("view_id") or "" for r in old.values()}
    pairs = sorted(((_iou(list(v.bbox), box), v.id, vid) for v in pr.views for vid, box in have.items()), reverse=True)
    vmap: dict[str, str] = {}
    for iou, nid, vid in pairs:
        if iou >= 0.5 and nid not in vmap and vid not in vmap.values():
            vmap[nid] = vid
    n = max([int(v[1:]) for v in {*have, *used} if v[1:].isdigit()] or [0])
    for v in pr.views:
        if v.id not in vmap:
            n += 1
            vmap[v.id] = f"V{n}"
    sheet["views"] = [{"id": vid, "bbox": box} for vid, box in {**have, **{vmap[v.id]: list(v.bbox) for v in pr.views}}.items()]
    return vmap


# --------------------------------------------------------------------------- #
# placement
# --------------------------------------------------------------------------- #


def _place(entity: dict[str, Any], origin: tuple[float, float], k: float = 1.0) -> dict[str, Any]:
    """Page-local model coordinates → document model coordinates: p ↦ origin + k·p (k ≠ 1 only when a merged page
    keeps an existing sheet's different scale); lengths × k, ``dimlfac`` ÷ k so displayed values do not change."""
    e = copy.deepcopy(entity)

    def m(p: list[float]) -> list[float]:
        return [round(origin[0] + k * p[0], 6) + 0.0, round(origin[1] + k * p[1], 6) + 0.0]

    for key in POINT_KEYS:
        if e.get(key) is not None:
            e[key] = m(e[key])
    for key in POINT_LIST_KEYS:
        if e.get(key):
            e[key] = [m(p) for p in e[key]]
    for key in LENGTH_KEYS:
        if e.get(key) is not None:
            e[key] = round(e[key] * k, 9)
    for loop in e.get("loops") or []:
        if loop.get("points"):
            loop["points"] = [m(p) for p in loop["points"]]
        if loop.get("center") is not None:
            loop["center"] = m(loop["center"])
            loop["radius"] = round(loop["radius"] * k, 9)
    if e.get("type") == "dimension" and k != 1.0:
        e["dimlfac"] = round(e.get("dimlfac", 1.0) / k, 12)
    return e


def _layers() -> list[dict[str, Any]]:
    out = [lay.model_dump(mode="json") for lay in DEFAULT_LAYERS]
    out.append({"name": "PHANTOM", "color": 8, "linetype": "PHANTOM", "lineweight": 18, "visible": True,
                "locked": False, "description": "phantom lines (recognised)"})
    for name, color in FRAME_LAYERS.items():
        out.append({"name": name, "color": color, "linetype": "CONTINUOUS", "lineweight": -3, "visible": True,
                    "locked": False, "description": "source sheet border / title block / BOM (recognised)"})
    return out


def empty_content() -> dict[str, Any]:
    return {"units": "mm", "sheets": [], "layers": _layers(), "entities": [], "blocks": [], "underlays": [],
            "next_entity_no": 1, "provenance": {}, "conflicts": [], "assumptions": [], "open_questions": [],
            "recognition": {}, "recognition_pages": []}


class _Doc:
    """Id allocation and lookups over one content dict; ``written`` = the record keys this call wrote."""

    def __init__(self, content: dict[str, Any]):
        self.c = content
        self.ids = {e["id"] for e in content["entities"]}
        self.fields = max([int(r["field_id"][2:]) for r in content["recognition"].values()] or [0])
        self.conflicts = max([int(x["id"][2:]) for x in content["conflicts"]] or [0])
        self.written: set[str] = set()
        self.sheets: dict[int, str] = {}  # page index → sheet id placed by this call

    def entity_id(self) -> str:
        while True:
            eid = f"E-{self.c['next_entity_no']:04d}"
            self.c["next_entity_no"] += 1
            if eid not in self.ids:
                self.ids.add(eid)
                return eid

    def field_id(self) -> str:
        self.fields += 1
        return f"F-{self.fields}"

    def conflict_id(self) -> str:
        self.conflicts += 1
        return f"C-{self.conflicts}"


def _sheet_number(content: dict[str, Any]) -> int:
    return max([int(s["id"][1:]) for s in content["sheets"]] or [0]) + 1


def _next_origin(content: dict[str, Any]) -> tuple[float, float]:
    if not content["sheets"]:
        return (0.0, 0.0)
    right = max(s["origin"][0] + s["width"] / s["scale"] + SHEET_GAP_PAPER_MM / s["scale"] for s in content["sheets"])
    return (round(right, 6), 0.0)


def _sheet(pr: PageResult, sheet_id: str, origin: tuple[float, float], source_id: str) -> dict[str, Any]:
    sh = pr.sheet
    title = {k: v for k, v in sh.title_block.items() if k in TITLE_FIELDS}
    locator = f"{pr.page.page_id} {pr.page.page_hash[:16]}"
    return {"id": sheet_id, "name": f"{pr.page.page_id}"[:120], "size": sh.size, "orientation": sh.orientation,
            "width": sh.width_mm, "height": sh.height_mm, "scale": sh.scale, "origin": [origin[0], origin[1]],
            "draw_frame": False, "title_block": title,
            "title_readings": {k: {"text": v, "value": None, "source": source_id, "locator": locator} for k, v in title.items()},
            "bom_columns": list(sh.bom_columns) or list(BOM_COLUMNS), "bom": [dict(r) for r in sh.bom],
            "views": [{"id": v.id, "bbox": list(v.bbox)} for v in pr.views]}


def _read_mm_per_px(pr: PageResult) -> float | None:
    """Paper mm per pixel of the page's render: the scale the page was read at."""
    t = pr.page.transform("render_px", "paper_mm")
    if t is None:
        return None
    p0, px = t.apply((0.0, 0.0)), t.apply((1.0, 0.0))
    return math.hypot(px[0] - p0[0], px[1] - p0[1])


def _underlay(pr: PageResult, render: PageRender, uid: str, sheet: dict[str, Any]) -> dict[str, Any] | None:
    """The render placed exactly: its lower-left pixel corner and pixel x axis mapped through the stored
    render → paper transform, then onto the sheet (paper ÷ sheet scale)."""
    t = pr.page.transform("render_px", "paper_mm")
    if t is None:
        return None
    origin, scale = (float(sheet["origin"][0]), float(sheet["origin"][1])), float(sheet["scale"])
    p0 = t.apply((0.0, float(render.height_px)))
    px = t.apply((1.0, float(render.height_px)))
    dx, dy = px[0] - p0[0], px[1] - p0[1]
    mm_per_px = math.hypot(dx, dy)
    status = pr.page.paper_scale.status
    cal = "calibrated" if status in TRUSTED_PAPER_SCALE else "assumed" if status in ("metadata", "assumed") else "unknown"
    return {"id": uid, "sha256": render.sha256, "name": (render.name or f"rec/{pr.page.page_hash[:16]}")[:300],
            "content_type": render.content_type, "width_px": render.width_px, "height_px": render.height_px,
            "file_version_id": render.file_version_id, "sheet_id": sheet["id"],
            "origin": [round(origin[0] + p0[0] / scale, 6), round(origin[1] + p0[1] / scale, 6)],
            "rotation": round(math.degrees(math.atan2(dy, dx)), 9), "opacity": 0.5, "visible": True,
            "calibration": {"status": cal, "p1_px": None, "p2_px": None, "distance_mm": None,
                            "mm_per_px": round(mm_per_px / scale, 12), "assumption_id": None, "by": None, "at": None,
                            "author": "recognition"}}


def _person_underlay(u: Mapping[str, Any]) -> bool:
    """A person placed or calibrated this underlay (the one rule, read from the underlay itself)."""
    return bool(u.get("modified")) or drafting.Calibration.model_validate(u.get("calibration") or {}).by_person


def _page_prefix(pr: PageResult) -> str:
    return f"{pr.page.page_id}/{pr.page.page_hash[:8]}: "


def _records(doc: _Doc, pr: PageResult, entities: Mapping[str, dict[str, Any]], id_map: Mapping[str, str],
             field_ids: Mapping[str, str], run_id: str | None, *, owned: Mapping[str, str],
             changed: set[str], dead: set[str]) -> dict[str, dict[str, Any]]:
    """The page's records on placed entities (or on a view key): ids remapped; person-owned records keep their own.
    A record claims targets only while its binding is resolved (C8). A field bound to a target the person deleted
    (``dead``) or changed (``changed``) is never accepted on the run's verdict, which was made against the run's own
    geometry (C7). Target and record signatures are stamped once the content is complete."""
    views = {v.id for v in pr.views}
    out: dict[str, dict[str, Any]] = {}
    for rec in pr.records:
        eid = id_map.get(rec.entity_id)
        if eid is None or eid in owned or (eid not in entities and rec.entity_id not in views):
            continue
        r = rec.model_dump(mode="json")
        r.update(entity_id=eid, field_id=field_ids.get(eid) or doc.field_id(), run_id=run_id)
        r["targets"] = [{**t, "entity_id": id_map.get(t["entity_id"], t["entity_id"])}
                        for t in r["targets"]] if r["binding"] == "resolved" else []
        hit = {t["entity_id"] for t in r["targets"]}
        if hit & dead:
            r["binding"] = "stale"
        why = "binding:target_deleted" if hit & dead else "binding:target_changed_by_person" if hit & changed else None
        if why is not None:
            r["reasons"] = [*r["reasons"][:19], why]
            r["status"] = field_status(r["reasons"])
        if r["status"] == "auto_accepted":
            r["review"] = [{"action": "auto_accept", "by": None, "at": None, "reason": f"{PROFILE_VERSION} gate", "old": None,
                            "new": None}]
        out[eid] = FieldRecord.model_validate(r).model_dump(mode="json")
        doc.written.add(eid)
    return out


def _refs(e: Mapping[str, Any], rec: FieldRecord | None, id_map: Mapping[str, str], live: set[str]) -> list[str]:
    """A placed entity's targets: what its record claims (C4, C8: the record's targets while its binding is resolved),
    else the result's own refs; mapped to document ids, live entities only."""
    claimed = [t.entity_id for t in rec.targets] if rec is not None and rec.binding == "resolved" else \
        [] if rec is not None else list(e.get("refs") or [])
    return [x for x in dict.fromkeys(id_map.get(t, t) for t in claimed) if x in live]


def _apply_page(content: dict[str, Any], doc: _Doc, pr: PageResult, *, sheet: dict[str, Any], k: float,
                id_map: dict[str, str], owned: Mapping[str, str], field_ids: Mapping[str, str], source_id: str,
                run_id: str | None, render: PageRender | None, changed: set[str] = frozenset(),
                dead: set[str] = frozenset()) -> None:
    """Write one page's entities (updated in place when ``id_map`` points at an existing id, appended otherwise),
    records, conflicts, provenance, open questions and underlay. Person-owned ids are left alone."""
    origin = (float(sheet["origin"][0]), float(sheet["origin"][1]))
    by_id = {e["id"]: e for e in content["entities"]}
    records = {r.entity_id: r for r in pr.records}
    live = set(by_id) | {eid for e in pr.entities if (eid := id_map.get(e["id"])) is not None and eid not in owned}
    for e in pr.entities:
        eid = id_map.get(e["id"])
        if eid is None or eid in owned:
            continue
        ne = _place(e, origin, k)
        ne["id"] = eid
        if ne["type"] in TARGETED_TYPES:
            ne["refs"] = _refs(e, records.get(e["id"]), id_map, live)
        if eid in by_id:
            by_id[eid].clear()
            by_id[eid].update(ne)
        else:
            content["entities"].append(ne)
            by_id[eid] = ne
    recs = _records(doc, pr, by_id, id_map, field_ids, run_id, owned=owned, changed=changed, dead=dead)
    content["recognition"].update(recs)
    for c in pr.conflicts:
        subject = id_map.get(c["subject"], c["subject"])
        if subject not in owned:
            content["conflicts"].append({**copy.deepcopy(c), "id": doc.conflict_id(), "subject": subject})
    for eid, rec in recs.items():
        if by_id.get(eid, {}).get("type") == "dimension":
            nominal = rec["normalized"].get("nominal")
            content["provenance"][eid] = {"original": {
                "text": rec["raw"], "value": float(nominal) if nominal is not None else None, "source": source_id,
                "locator": f"{pr.page.page_id} {','.join(rec['evidence']['primitives'][:8])}"[:200]}}
    prefix = _page_prefix(pr)
    content["open_questions"] = ([q for q in content["open_questions"] if not q.startswith(prefix)]
                                 + [prefix + q for q in pr.open_questions])[:100]
    if render is not None:  # the sheet's underlay (a re-run replaces it)
        old = next((u for u in content["underlays"] if u.get("sheet_id") == sheet["id"]), None)
        uid = old["id"] if old else f"U-{max([int(u['id'][2:]) for u in content['underlays']] or [0]) + 1}"
        named = render.model_copy(update={"name": f"rec/{pr.page.page_hash[:16]} {render.name}".strip()[:200]})
        u = _underlay(pr, named, uid, sheet)
        if u is None:
            content["open_questions"] = (content["open_questions"]
                                         + [prefix + "no render_px → paper transform; the render is not placed"])[:100]
        elif old is not None and old["sha256"] == u["sha256"] and _person_underlay(old):
            pass  # the same render a person placed or calibrated: their work stays (N17)
        else:
            content["underlays"] = [x for x in content["underlays"] if x["id"] != uid] + [u]
    doc.sheets[pr.page.index] = sheet["id"]


def _new_page(content: dict[str, Any], doc: _Doc, pr: PageResult, *, source_id: str, run_id: str | None,
              render: PageRender | None) -> None:
    pr = _in_views(pr, {})  # a new sheet's views are the run's
    sheet = _sheet(pr, f"S{_sheet_number(content)}", _next_origin(content), source_id)
    content["sheets"].append(sheet)
    id_map = {e["id"]: doc.entity_id() for e in pr.entities} | {v.id: view_key(sheet["id"], v.id) for v in pr.views}
    _apply_page(content, doc, pr, sheet=sheet, k=1.0, id_map=id_map, owned={}, field_ids={}, source_id=source_id,
                run_id=run_id, render=render)


def _conditions(content: dict[str, Any], pr: PageResult, sheet_id: str | None) -> list[dict[str, Any]]:
    """A placed page's conditions: its result's (the one source, with their boxes). A person's acknowledgement is kept
    for the same page content and the same condition (code and box), from any ledger entry of the sheet (C1)."""
    acked = [c for p in content["recognition_pages"] if p.get("sheet_id") == sheet_id and sheet_id is not None
             and p.get("page_hash") == pr.page.page_hash
             for c in (LedgerCondition.model_validate(x) for x in p.get("conditions") or []) if c.acknowledged]
    out = []
    for c in pr.conditions:
        cond = LedgerCondition(code=c.code, bbox=c.bbox, detail=c.detail)
        cond.acknowledged = next((a.acknowledged for a in acked if a.same(cond)), None)
        out.append(cond.model_dump(mode="json"))
    return out


def _ledger(content: dict[str, Any], doc: _Doc, results: list[PageResult], *, source_id: str, run_id: str | None,
            ledger: Iterable[Mapping[str, Any]] | None) -> None:
    """The page ledger of this source, joined here only: ``ledger`` is the run's view (every catalogued page with
    this run's status, ``not_selected`` for a page it did not choose — N12) or, without one, the placed pages. A page
    this run did not choose keeps its earlier entry; a page gets the sheet it was placed on now, else the sheet an
    earlier apply placed it on; a placed page's conditions are its result's (:func:`_conditions`) and it was read at
    its render's scale, while a page this run failed keeps those of the reading its sheet still holds; a page is ``calibrated`` while its sheet's underlay carries a person's calibration (its fields
    are settled against it in :func:`_finish`). Other sources' entries stay as they were."""
    prior = {e["page_index"]: e for e in content["recognition_pages"] if e.get("source_id") == source_id}
    calibrated = {u.get("sheet_id") for u in content["underlays"]
                  if drafting.Calibration.model_validate(u.get("calibration") or {}).by_person}
    placed = {pr.page.index: pr for pr in results}
    if ledger is None:
        ledger = [{"source_id": source_id, "run_id": run_id, "page_index": pr.page.index, "page_id": pr.page.page_id,
                   "page_hash": pr.page.page_hash, "status": pr.status, "paper_scale_status": pr.page.paper_scale.status}
                  for pr in results]
    entries = []
    for e in ledger:
        before = prior.get(e["page_index"]) or {}
        if e["status"] == "not_selected" and before:
            entry = dict(before)
        else:
            entry = {**e, "sheet_id": doc.sheets.get(e["page_index"]) or before.get("sheet_id")}
            pr = placed.get(e["page_index"])
            if pr is not None:
                entry["conditions"] = _conditions(content, pr, entry["sheet_id"])
                entry["read_mm_per_px"] = _read_mm_per_px(pr)
            elif before.get("sheet_id"):  # not placed now (failed, canceled): the sheet holds the earlier reading
                entry |= {k: before[k] for k in ("page_hash", "conditions", "read_mm_per_px") if before.get(k)}
        if entry.get("sheet_id") in calibrated:
            entry["paper_scale_status"] = "calibrated"
        entries.append(PageLedgerEntry.model_validate(entry).model_dump(mode="json"))
    ours = {e["page_index"] for e in entries}
    kept = [e for e in content["recognition_pages"] if e.get("source_id") != source_id or e["page_index"] not in ours]
    content["recognition_pages"] = kept + entries


def _finish(content: dict[str, Any], doc: _Doc) -> dict[str, Any]:
    """Validate the content as a drawing state and, with the drafting model's own functions, settle the paper scale of
    the records this call wrote on a page a person calibrated (R2-37) and the view scale of those in a view whose scale
    a person stated, then stamp their signatures."""
    state = drafting.DraftState.model_validate(content)
    for sheet_id in {u.sheet_id for u in state.underlays if u.sheet_id is not None and u.calibration.by_person}:
        drafting.settle_paper_scale(state, sheet_id, keys=doc.written)
    drafting.settle_stated_scales(state, doc.written)
    drafting.stamp_signatures(state, doc.written)
    return drafting.content_dict(state)


def build_state(page_results: list[PageResult], *, source_id: str, underlays: Mapping[str, PageRender] | None = None,
                run_id: str | None = None, ledger: Iterable[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """DraftState content (``partroute-drafting/2``) for the pages of one run; ``underlays`` maps ``page_hash`` → the
    stored page render; ``ledger`` is the source's complete page ledger (see :func:`_ledger`)."""
    content = empty_content()
    doc = _Doc(content)
    results = [_sourced(pr, source_id) for pr in page_results]
    for pr in results:
        _new_page(content, doc, pr, source_id=source_id, run_id=run_id, render=(underlays or {}).get(pr.page.page_hash))
    _ledger(content, doc, results, source_id=source_id, run_id=run_id, ledger=ledger)
    return _finish(content, doc)


# --------------------------------------------------------------------------- #
# merge
# --------------------------------------------------------------------------- #


def _owner(entity: Mapping[str, Any] | None, record: Mapping[str, Any] | None) -> str | None:
    """Why a person owns this entity (None: untouched recognition output a later run may update)."""
    if entity is not None and entity.get("modified"):
        return "modified"
    if record is not None:
        if record.get("status") in ("confirmed", "corrected", "rejected"):
            return str(record["status"])
        actions = [ev.get("action") for ev in record.get("review", [])]
        return next((a for a in PERSON_ACTIONS if a in actions), None)
    return None


def _on_sheet(e: Mapping[str, Any], sheet: Mapping[str, Any]) -> bool:
    """The entity lies on this sheet's area of model space (sheets sit side by side along x)."""
    pts = _points(e)
    if not pts:
        return True
    x0, y0 = sheet["origin"]
    return all(x0 - 1e-6 <= p[0] <= x0 + sheet["width"] / sheet["scale"] + 1e-6
               and y0 - 1e-6 <= p[1] <= y0 + sheet["height"] / sheet["scale"] + 1e-6 for p in pts[:1])


def _iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - ix * iy
    if union <= 0:  # degenerate boxes match only when equal
        return 1.0 if all(abs(x - y) <= 1e-6 for x, y in zip(a, b)) else 0.0
    return ix * iy / union


def _points(e: Mapping[str, Any]) -> list[list[float]]:
    pts = [e[k] for k in POINT_KEYS if e.get(k) is not None]
    for k in POINT_LIST_KEYS:
        pts += list(e.get(k) or [])
    for loop in e.get("loops") or []:
        pts += list(loop.get("points") or [])
    return pts


def _geometry_close(a: Mapping[str, Any], b: Mapping[str, Any], tol: float) -> bool:
    pa, pb = _points(a), _points(b)
    return (a.get("type") == b.get("type") and len(pa) == len(pb)
            and abs(float(a.get("radius") or 0) - float(b.get("radius") or 0)) <= tol
            and all(abs(x[0] - y[0]) <= tol and abs(x[1] - y[1]) <= tol for x, y in zip(pa, pb)))


def _reading(e: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    """An entity's semantics and geometry signature, by the drafting model's definitions."""
    m = drafting.parse_entity(dict(e))
    return drafting.semantics(m), drafting.geometry_signature(m)


def _shape(e: Mapping[str, Any] | None, kind: str) -> tuple[Any, ...]:
    """What a field is drawn as (part of its identity across runs): the entity type (a text, mtext or leader is one
    text) and a dimension's type; a record without an entity, its kind."""
    if e is None:
        return (kind,)
    return ("text",) if e.get("type") in TEXT_TYPES else (e.get("type"), e.get("dimtype"))


def _short(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)[:400]


def _conflict(doc: _Doc, subject: str, mine: Any, theirs: Any, *, locator: str | None, source_id: str, where: str,
              note: str) -> dict[str, Any]:
    return {"id": doc.conflict_id(), "subject": subject, "kind": "source_conflict", "status": "open",
            "values": [{"value": None, "kind": "stated", "source": "person", "locator": locator, "text": _short(mine)},
                       {"value": None, "kind": "source", "source": source_id, "locator": where[:200],
                        "text": _short(theirs)}],
            "note": note}


def merge_into(content: dict[str, Any], page_results: list[PageResult], *, source_id: str,
               underlays: Mapping[str, PageRender] | None = None, run_id: str | None = None,
               ledger: Iterable[Mapping[str, Any]] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply a later run to existing content (see the module docstring). Returns the new content and the conflicts
    added for person-owned content the new run reads differently (they are also in ``content["conflicts"]``)."""
    content = drafting.content_dict(drafting.DraftState.model_validate(content))  # a fresh copy, in today's shape
    doc = _Doc(content)
    added: list[dict[str, Any]] = []
    results = [_sourced(pr, source_id) for pr in page_results]
    for pr in results:
        render = (underlays or {}).get(pr.page.page_hash)
        same = [e for e in content["recognition_pages"] if e.get("page_hash") == pr.page.page_hash and e.get("sheet_id")]
        # this page of this source first, else an equal page's sheet no page of this call took: equal pages keep
        # their own sheets, and the same page from another source lands on the sheet it was placed on
        entry = next((e for e in same if (e.get("source_id"), e.get("page_index")) == (source_id, pr.page.index)),
                     next((e for e in same if e["sheet_id"] not in doc.sheets.values()), None))
        sheet = next((s for s in content["sheets"] if entry is not None and s["id"] == entry.get("sheet_id")), None)
        if sheet is None:
            _new_page(content, doc, pr, source_id=source_id, run_id=run_id, render=render)
        else:
            added += _merge_page(content, doc, pr, sheet, source_id=source_id, run_id=run_id, render=render)
    _ledger(content, doc, results, source_id=source_id, run_id=run_id, ledger=ledger)
    final = _finish(content, doc)
    ids = {c["id"] for c in added}
    return final, [c for c in final["conflicts"] if c["id"] in ids]


def _merge_page(content: dict[str, Any], doc: _Doc, pr: PageResult, sheet: dict[str, Any], *, source_id: str,
                run_id: str | None, render: PageRender | None) -> list[dict[str, Any]]:
    """One later reading of a placed page onto its sheet: what was there and what a person owns (:func:`_own`), the
    run's views under the sheet's ids (:func:`_sheet_views`), the new reading matched by identity (:func:`_match`),
    person-owned content compared (:func:`_reconcile`, :func:`_merge_sheet`), then the rest updated in place, removed
    or added; a new field beside one a person owns is kept as a conflict (:func:`_beside_owned`)."""
    recs = content["recognition"]
    old, dead, owned = _own(content, pr, sheet)
    pr = _in_views(pr, _sheet_views(sheet, pr, {o: recs[o] for o in old if o in recs}))
    known = {**dead, **{e["id"]: e for e in content["entities"]}}
    where = f"{pr.page.page_id} run {run_id or '-'}"
    person_underlay = any(_person_underlay(u) for u in content["underlays"] if u.get("sheet_id") == sheet["id"])
    added_here = any(e.get("origin") in ("person", "ai") and _on_sheet(e, sheet) for e in content["entities"])
    conflicts = _merge_sheet(doc, sheet, pr, owned_here=bool(owned) or person_underlay or added_here,
                             source_id=source_id, where=where)
    k = pr.sheet.scale / sheet["scale"]  # 1 unless the sheet keeps a scale people worked at
    origin = (float(sheet["origin"][0]), float(sheet["origin"][1]))
    placed_new = {e["id"]: _place(e, origin, k) for e in pr.entities}
    id_map = _match(pr, placed_new, old, known, recs, owned, sheet_id=sheet["id"],
                    tol=2 * pr.uncertainty_mm / sheet["scale"] + 1e-6)
    found, changed = _reconcile(doc, pr, placed_new, id_map, known, recs, owned, source_id=source_id, where=where)
    conflicts += found
    gone = {oid for oid in old if oid not in id_map.values() and oid not in owned}  # no longer found by the new run
    updated = {oid for oid in id_map.values() if oid not in owned}
    field_ids = {oid: recs[oid]["field_id"] for oid in updated if oid in recs}  # an updated field keeps its id
    content["entities"] = [e for e in content["entities"] if e["id"] not in gone]
    for oid in gone | updated:
        recs.pop(oid, None)
        content["provenance"].pop(oid, None)
    raised = {c["subject"] for c in conflicts}  # a newer reading of the same disagreement replaces the older one
    content["conflicts"] = [c for c in content["conflicts"] if not (c.get("status") == "open" and (
        c.get("subject") in gone | updated or (c.get("kind") == "source_conflict" and c.get("subject") in raised)))]
    added = {nid for nid in placed_new if nid not in id_map}
    for nid in placed_new:
        id_map.setdefault(nid, doc.entity_id())
    for v in pr.views:
        id_map.setdefault(v.id, view_key(sheet["id"], v.id))
    conflicts += _beside_owned(doc, pr, added, id_map, recs, owned, source_id=source_id, where=where)
    content["conflicts"] += conflicts
    _apply_page(content, doc, pr, sheet=sheet, k=k, id_map=id_map, owned=owned, field_ids=field_ids,
                source_id=source_id, run_id=run_id, render=render, changed=changed, dead=set(dead))
    return conflicts


def _own(content: dict[str, Any], pr: PageResult, sheet: dict[str, Any]) -> tuple[list[str], dict[str, Any], dict[str, str]]:
    """What the sheet holds of this page (entity and record ids), the person's deletions on the sheet (tombstones,
    whatever source placed the page) and why a person owns each id: their own edits and decisions, their deletions
    and the targets of a field they own (its entity's refs: the one store)."""
    recs, ents = content["recognition"], {e["id"]: e for e in content["entities"]}
    key = f"rec/{pr.page.page_hash[:16]}/"
    # what was placed from this page is this sheet's wherever it was moved since (or the sheet's frame was), unless
    # equal pages sit on several sheets: then it is the content lying on this one
    only = {p.get("sheet_id") for p in content["recognition_pages"]
            if p.get("page_hash") == pr.page.page_hash and p.get("sheet_id")} == {sheet["id"]}
    old = [e["id"] for e in content["entities"]
           if str(e.get("source_ref") or "").startswith(key) and (only or _on_sheet(e, sheet))]
    old += [eid for eid, r in recs.items() if r["evidence"]["page_hash"] == pr.page.page_hash and eid not in old
            and (only or _on_sheet(ents[eid], sheet) if eid in ents else "/" not in eid or eid.startswith(f"{sheet['id']}/"))]
    dead = {t["entity"]["id"]: t["entity"] for t in sheet.get("deleted") or [] if t["entity"]["id"] not in ents}
    old += [eid for eid in dead if eid not in old]
    owned = {eid: why for eid in old if (why := "deleted" if eid in dead else _owner(ents.get(eid), recs.get(eid)))}
    for eid, why in list(owned.items()):
        if why not in DROPPED:
            for ref in (ents.get(eid) or {}).get("refs") or []:
                owned.setdefault(ref, f"target of {eid}")
    return old, dead, owned


def _match(pr: PageResult, placed_new: Mapping[str, dict[str, Any]], old: list[str], known: Mapping[str, Any],
           recs: Mapping[str, Any], owned: Mapping[str, str], *, sheet_id: str, tol: float) -> dict[str, str]:
    """New ids → old ids, by identity (C7). A view's scale record is its view's (the sheet's view ids). Geometry
    (type and coordinates, then the same source primitive a person moved); then fields: the same shape bound to the
    same targets (through the geometry just matched), with evidence-box overlap breaking ties, else (a field that binds
    nothing, or whose targets changed) the same kind with mostly the same evidence box (IoU ≥ 0.5). A field a person
    rejected or deleted takes only the same reading (another one is added beside it as a conflict,
    :func:`_beside_owned`)."""
    views = {v.id for v in pr.views}
    new_recs = {r.entity_id: r for r in pr.records if r.entity_id not in views}
    unmatched = set(old)
    id_map = {v: key for v in views if (key := view_key(sheet_id, v)) in unmatched}
    unmatched -= set(id_map.values())

    def assign(pairs: list[tuple[float, str, str]]) -> None:
        for _, nid, oid in sorted(pairs, key=lambda p: -p[0]):
            if nid not in id_map and oid in unmatched:
                id_map[nid] = oid
                unmatched.discard(oid)

    geo = [nid for nid in placed_new if nid not in new_recs]
    assign([(1.0, nid, oid) for nid in geo for oid in old
            if oid not in recs and oid in known and _geometry_close(known[oid], placed_new[nid], tol)])
    by_ref = {(known[oid]["type"], known[oid].get("source_ref")): oid for oid in unmatched if oid in known and oid not in recs}
    assign([(1.0, nid, oid) for nid in geo if (oid := by_ref.get((placed_new[nid]["type"], placed_new[nid].get("source_ref"))))])
    pairs = []
    for nid, nr in new_recs.items():
        targets = {id_map.get(t.entity_id) for t in nr.targets} if nr.binding == "resolved" else set()
        for oid in old:
            orc = recs.get(oid)
            if orc is None or "/" in oid:  # a view's scale record is matched by its view
                continue
            if owned.get(oid) in DROPPED and orc["raw"] != nr.raw:
                continue  # a person dropped the reading they saw there, not a different one
            iou = _iou(list(orc["evidence"]["bbox"]), list(nr.evidence.bbox))
            if (targets and None not in targets and targets == {t["entity_id"] for t in orc["targets"]}
                    and _shape(placed_new.get(nid), nr.kind) == _shape(known.get(oid), orc["kind"])):
                pairs.append((2.0 + iou, nid, oid))
            elif orc["kind"] == nr.kind and iou >= 0.5:
                pairs.append((iou, nid, oid))
    assign(pairs)
    return id_map


def _beside_owned(doc: _Doc, pr: PageResult, added: set[str], id_map: Mapping[str, str], recs: Mapping[str, Any],
                  owned: Mapping[str, str], *, source_id: str, where: str) -> list[dict[str, Any]]:
    """A new field identity made one with no field, whose evidence overlaps a field a person owns (C7): it is added —
    a field of its own, never matched by overlap alone — and kept as a conflict on it for the person to settle (it may
    be their field read anew), never a silent addition."""
    out = []
    for r in pr.records:
        if r.entity_id not in added:
            continue
        mine = sorted(oid for oid in owned if oid in recs and _iou(list(recs[oid]["evidence"]["bbox"]), list(r.evidence.bbox)) > 0)
        if mine:
            out.append(_conflict(doc, id_map[r.entity_id], {"fields": mine, "raw": [recs[o]["raw"] for o in mine]},
                                 {"kind": r.kind, "raw": r.raw}, locator=None, source_id=source_id, where=where,
                                 note="a new reading overlaps a field a person owns and was added beside it; keep both or delete one"))
    return out


def _reconcile(doc: _Doc, pr: PageResult, placed_new: Mapping[str, dict[str, Any]], id_map: Mapping[str, str],
               known: Mapping[str, Any], recs: Mapping[str, Any], owned: Mapping[str, str], *, source_id: str,
               where: str) -> tuple[list[dict[str, Any]], set[str]]:
    """Each new reading of something a person owns, compared with the person's version: a deletion or rejection stays
    (the reading is not brought back); a different reading is a conflict and the person's version is kept. Returns the
    conflicts and the owned entities whose geometry the person changed from the run's (``changed``)."""
    new_recs = {r.entity_id: r for r in pr.records}
    conflicts: list[dict[str, Any]] = []
    changed: set[str] = set()
    for nid, oid in id_map.items():
        if oid not in owned or owned[oid] in DROPPED:
            continue  # untouched, or the person rejected / deleted it: the new reading is not brought back
        nr, cur, orc = new_recs.get(nid), known.get(oid), recs.get(oid) or {}
        if cur is None or nid not in placed_new:  # a record without an entity (a view's scale): its stated value
            theirs, mine = (nr.normalized.get("value") if nr else None), orc.get("normalized", {}).get("value")
            if theirs is not None and theirs != mine:
                conflicts.append(_conflict(doc, oid, {"value": mine}, {"value": theirs}, locator=orc.get("field_id"),
                                           source_id=source_id, where=where,
                                           note=f"a later recognition run reads this scale differently; the person's ({owned[oid]}) is kept"))
            continue
        cand = _reading({**placed_new[nid], "id": oid})
        if _reading(cur) == cand:
            continue
        changed.add(oid)
        conflicts.append(_conflict(doc, oid, {"semantics": _reading(cur)[0], "geometry": _reading(cur)[1]},
                                   {"semantics": cand[0], "raw": nr.raw if nr else None},
                                   locator=orc.get("field_id"), source_id=source_id, where=where,
                                   note=f"a later recognition run reads this differently; the person's version ({owned[oid]}) is kept"))
    return conflicts, changed


def _merge_sheet(doc: _Doc, sheet: dict[str, Any], pr: PageResult, *, owned_here: bool, source_id: str,
                 where: str) -> list[dict[str, Any]]:
    """The sheet-level reading of the page (title block, BOM, scale). What an edit set on the sheet
    (``Sheet.modified``) is kept and a reading that differs comes back as a conflict; the rest takes the new reading.
    ``title_readings`` (what the source says) is always the new reading. The scale is the frame the sheet's content
    is drawn in (an edit cannot change it on a recognised sheet): it is kept while people worked on the sheet at it,
    and the new reading is then placed at it."""
    modified = set(sheet.get("modified") or [])
    fresh = _sheet(pr, sheet["id"], (0.0, 0.0), source_id)
    conflicts = []

    def keep(subject: str, mine: Any, theirs: Any) -> None:
        if theirs not in (None, [], "") and theirs != mine:
            conflicts.append(_conflict(doc, f"{sheet['id']}:{subject}", mine, theirs, locator=None, source_id=source_id,
                                       where=where, note="a later recognition run reads this differently; the edit is kept"))

    title = dict(fresh["title_block"])
    for key in sorted({*sheet["title_block"], *fresh["title_block"]}):
        if f"title_block.{key}" in modified:
            mine = sheet["title_block"].get(key)
            title.pop(key, None)
            title |= {key: mine} if mine is not None else {}
            keep(f"title_block.{key}", mine, fresh["title_block"].get(key))
    sheet["title_block"], sheet["title_readings"] = title, fresh["title_readings"]
    if "bom" in modified:
        keep("bom", {"columns": sheet["bom_columns"], "rows": sheet["bom"]},
             {"columns": fresh["bom_columns"], "rows": fresh["bom"]} if fresh["bom"] else None)
    else:
        sheet["bom_columns"], sheet["bom"] = fresh["bom_columns"], fresh["bom"]
    if not owned_here:
        sheet["scale"] = pr.sheet.scale
    return conflicts
