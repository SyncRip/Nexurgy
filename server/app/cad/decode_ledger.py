"""Decode anomaly ledger of a DWG read (BHD1 fresh build remediation WP06, C28).

The converter log of ``dwg2dxf`` (``app.cad.dwg``) only says how many ERROR / Warning lines there were. The ledger
lists each of them, plus every entity the reader quarantined, as one row: which object it concerns (DWG handle and
type), where that object is (model space → a frame and view, or outside every frame; a block definition; paper space;
a non-graphical object; a handle that names no object), what it can affect and what the reader did with it.

The plain conversion log is authoritative for the counts. A second, verbose ``dwg2dxf -v2`` run of the same bytes
(``app.cad.dwg``) only gives each message its context — the object being decoded (``Object number: <index>/<handle>``)
or written (``Entity <TYPE>``) when it was printed; the messages are matched in order, verbose-only lines are never
counted. A message that names no object keeps ``handle`` None and says so (``placement`` ``file`` / ``unlocated``).
This layer is separate from the specification's unexplained / isolated entities (``DrawingEvidence.entity_coverage``):
decoder warnings are not missing parts and not model failures."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel

Policy = Literal["kept", "kept_default", "ignored", "not_emitted", "removed"]

#: (pattern, impact, policy, stage) per decoder message kind; the first match wins.
RULES: tuple[tuple[re.Pattern[str], str, Policy, str], ...] = (
    (re.compile(r"Unstable Class entity \d+ \S*DIMENSION"), "dimension", "kept", "decode"),
    (re.compile(r"Unstable Class entity"), "geometry", "kept", "decode"),
    (re.compile(r"Unstable Class object"), "none (non-graphical metadata)", "ignored", "decode"),
    (re.compile(r"Object handle not found"), "reference (to an object that does not exist)", "ignored", "references"),
    (re.compile(r"Ignore invalid handleoff"), "reference", "ignored", "decode"),
    (re.compile(r"HATCH common handles|HATCH\.curve_type"), "geometry (hatch boundary / style)", "kept", "decode"),
    (re.compile(r"Unknown flag"), "geometry (curve flag)", "kept", "decode"),
    (re.compile(r"CMC (flag|method)"), "color", "kept_default", "decode"),
    (re.compile(r"ATTRIB\."), "text (attribute flag)", "kept", "decode"),
    (re.compile(r"ASSOC\w*CONSTRAINTGROUP"), "none (constraint metadata)", "ignored", "decode"),
    (re.compile(r"TABLESTYLE|thumbnail|num_segidx"), "none (file / style metadata)", "ignored", "file"),
)
_UNSTABLE = re.compile(r"Unstable Class (?:object|entity) \d+ (\S+) \(0x[0-9a-fA-F]+\) (\d+)/([0-9A-Fa-f]+)")
_NOT_FOUND = re.compile(r"Object handle not found \d+/0x([0-9A-Fa-f]+)")
_OBJECT = re.compile(r"^Object number: (\d+)/([0-9A-Fa-f]+),(?:.*Type: (\d+))?")
_ADD = re.compile(r"^Add (?:entity|object) (\S+) \[\d+\]")
_WRITE = re.compile(r"^(?:Entity|Object) (\S+)$")


class DecodeAnomaly(BaseModel):
    seq: int  # order in the conversion log (quarantined rows follow the log)
    severity: Literal["error", "warning", "quarantined"]
    message: str
    handle: str | None = None  # DWG handle (hex), None when the message names no object
    object_type: str | None = None
    stage: str = "decode"  # decode | references | file | sanitize
    impact: str
    policy: Policy
    # Where the object is: model (with a point, framed by :func:`place`), block <name>, paper, object (non-graphical),
    # missing (no such object in the DXF). None when no object is named.
    space: str | None = None
    point: tuple[float, float] | None = None
    placement: str | None = None  # frame id, outside_frames, block_definition, paper_space, non_graphical_object, …
    view: str | None = None


def _rule(line: str) -> tuple[str, Policy, str]:
    for pattern, impact, policy, stage in RULES:
        if pattern.search(line):
            return impact, policy, stage
    return "unclassified", "kept", "decode"


def _contexts(verbose: str, objects: Mapping[int, tuple[str, str, bool]]) -> list[tuple[str, str | None, str | None]]:
    """(message, handle, type) of every ERROR / Warning line of the verbose log, with the object it was printed for
    (``Object number: <index>/…`` → ``objects[index]``, the handle of the decoded inventory)."""
    out: list[tuple[str, str | None, str | None]] = []
    handle: str | None = None
    kind: str | None = None
    first = 0  # the first message printed for the current object
    for raw in verbose.splitlines():
        line = raw.strip()
        if m := _OBJECT.match(line):
            handle, kind = objects.get(int(m.group(1)), (None, m.group(3) and f"type {m.group(3)}"))[:2]
            first = len(out)
        elif m := _ADD.match(line):
            kind = m.group(1)
            out[first:] = [(msg, h, kind) for msg, h, _ in out[first:]]  # a message printed before the type line
        elif m := _WRITE.match(line):
            handle, kind, first = None, m.group(1), len(out)  # writing: the type is known, the handle is not printed
        elif line.startswith(("ERROR", "Warning")):
            out.append((line, handle, kind))
        elif line.startswith("num_objects"):
            handle, kind, first = None, None, len(out)
    return out


def parse(messages: Iterable[str], verbose: str | None,
          objects: Mapping[int, tuple[str, str, bool]] | None = None) -> list[DecodeAnomaly]:
    """One row per ERROR / Warning line of the plain conversion log, in order, with the verbose run's context;
    ``objects``: object index -> (handle, type, is an entity) of the decoded inventory (``dwgread`` JSON)."""
    objects = objects or {}
    ctx = _contexts(verbose or "", objects)
    at = 0
    rows: list[DecodeAnomaly] = []
    for seq, raw in enumerate(messages):
        line = raw.strip()
        handle = kind = None
        for k in range(at, len(ctx)):  # the same message, later in the verbose log
            if ctx[k][0] == line:
                _, handle, kind = ctx[k]
                at = k + 1
                break
        if m := _UNSTABLE.search(line):  # names its object by index (and handle once known)
            kind = m.group(1)
            handle = m.group(3).upper() if m.group(3) != "0" else objects.get(int(m.group(2)), (None, None))[0]
        space = None
        if m := _NOT_FOUND.search(line):
            handle, kind, space = m.group(1).upper(), None, "missing"
        impact, policy, stage = _rule(line)
        rows.append(DecodeAnomaly(seq=seq, severity="error" if line.startswith("ERROR") else "warning", message=line[:300],
                                  handle=handle, object_type=kind, stage=stage, impact=impact, policy=policy, space=space))
    return rows


def quarantined(rows: list[DecodeAnomaly], items: Iterable[Any]) -> list[DecodeAnomaly]:
    """The reader's quarantined entities (``DwgQuarantinedEntity``) as rows after the log."""
    out = list(rows)
    for q in items:
        out.append(DecodeAnomaly(seq=len(out), severity="quarantined", message=f"{q.type} {q.handle}: {q.reason}"[:300],
                                 handle=str(q.handle).upper(), object_type=q.type, stage="sanitize", impact="geometry",
                                 policy="removed", space="model", point=getattr(q, "point", None)))
    return out


def locate(rows: list[DecodeAnomaly], doc: Any, objects: Mapping[int, tuple[str, str, bool]]) -> None:
    """Fill ``space`` / ``point`` / ``object_type`` from the derived DXF (``ezdxf`` document) for rows naming a handle.
    An object decoded but not written to the DXF (erased / unreachable) cannot affect the sheet: policy ``not_emitted``.
    Only an entity's type is compared with the DXF record holding its handle (the converter can give an entity's handle
    to another record); a table record or non-graphical object keeps its handle under its DXF name (BLOCK_HEADER ->
    BLOCK_RECORD, ASSOC2DCONSTRAINTGROUP -> ACDBASSOC2DCONSTRAINTGROUP). ``objects`` as in :func:`parse`."""
    from ezdxf import bbox

    entities = {h for h, _, entity in objects.values() if entity}
    msp = doc.modelspace().block_record_handle
    paper = {layout.layout_key for layout in doc.layouts if layout.name.lower() != "model"}
    for r in rows:
        if r.handle is None or r.space == "missing":
            continue
        e = doc.entitydb.get(r.handle)
        dwg_type = r.object_type if r.object_type and not r.object_type.startswith("type ") else None
        if e is None or (r.handle in entities and dwg_type and dwg_type != e.dxftype()
                         and not dwg_type.startswith(e.dxftype() + "_")):
            # not written, or the converter gave the entity handle to another record (e.g. anonymous dimension graphics)
            if r.space is None:  # a quarantined entity keeps space model: it was removed on purpose
                r.space, r.policy, r.impact = "not_in_dxf", "not_emitted", "none (not in the derived DXF)"
            continue
        r.object_type = dwg_type or e.dxftype()
        owner = e.dxf.get("owner")
        rec = doc.entitydb.get(owner) if owner else None
        while rec is not None and rec.dxftype() in ("INSERT", "POLYLINE"):  # an attribute / vertex: where its parent is
            e, owner = rec, rec.dxf.get("owner")
            rec = doc.entitydb.get(owner) if owner else None
        if rec is None or rec.dxftype() != "BLOCK_RECORD":
            r.space = "object"  # owned by a dictionary / table: not drawn
        elif owner == msp:
            r.space = "model"
            try:
                ext = bbox.extents([e], fast=True)
                if ext.has_data:
                    r.point = ((ext.extmin.x + ext.extmax.x) / 2, (ext.extmin.y + ext.extmax.y) / 2)
            except Exception:
                r.point = None
        else:
            r.space = "paper" if owner in paper else "block " + str(rec.dxf.get("name", "?"))


def place(rows: Iterable[DecodeAnomaly | Mapping[str, Any]], evidence: Any) -> list[dict[str, Any]]:
    """Rows as dicts with ``placement`` (frame id or a named place) and ``view`` from the drawing evidence's frames."""
    out = []
    for raw in rows:
        r = dict(raw) if isinstance(raw, Mapping) else raw.model_dump(mode="json")
        space, point = r.get("space"), r.get("point")
        if r.get("handle") is None:
            r["placement"] = "file" if r.get("stage") == "file" else "unlocated"
        elif space == "model" and point is not None:
            frames = [f for f in evidence.frames if f.bbox[0] <= point[0] <= f.bbox[2] and f.bbox[1] <= point[1] <= f.bbox[3]]
            f = min(frames, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])) if frames else None
            r["placement"] = f.id if f is not None else "outside_frames"
            if f is not None:
                r["view"] = next((v.id for v in f.views if v.bbox[0] <= point[0] <= v.bbox[2]
                                  and v.bbox[1] <= point[1] <= v.bbox[3]), None)
        else:
            r["placement"] = {"model": "model_space_no_position", "paper": "paper_space", "object": "non_graphical_object",
                              "missing": "missing_object", "not_in_dxf": "not_in_derived_dxf"}.get(space or "", "block_definition" if str(space).startswith("block") else "unlocated")
        out.append(r)
    return out


def summary(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts of the decode layer (never the specification's unexplained / isolated entities)."""
    rows = list(rows)
    sev = Counter(r["severity"] for r in rows)
    return {"layer": "decode", "errors": sev["error"], "warnings": sev["warning"], "quarantined": sev["quarantined"],
            "located": sum(1 for r in rows if r.get("handle")),
            "by_placement": dict(Counter(r.get("placement") or r.get("space") or "unlocated" for r in rows).most_common()),
            "by_impact": dict(Counter(r["impact"] for r in rows).most_common()),
            "by_policy": dict(Counter(r["policy"] for r in rows).most_common())}
