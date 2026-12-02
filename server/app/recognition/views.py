"""Views and scales of one page (task 10-29 design §0 "View scale"): object geometry → view clusters, view labels
attached (one label per view), and per view a ``scale`` (paper mm per model mm) with its ``scale_source``:

- ``stated``: the view's own label (``B (2:1)``, ``详图 B 2:1``, ``DETAIL B`` over ``SCALE 2:1``) — it beats the sheet
  scale (N09); a label whose scale nobody read exactly leaves its view to its own dimensions, never to the sheet —
  or, for a view without a scale of its own, the sheet statement (title block, ``SCALE 1:2`` note: an unlabelled
  view is drawn at the sheet scale);
- ``derived``: at least two independent dimensions of the view agree on displayed ÷ measured within
  ``SCALE_AGREE_REL`` (plus each sample's own measurement uncertainty) **and** a preferred drawing scale (ISO 5455)
  explains every one of them (within its own band), to which it snaps; the residual is recorded. An unlabelled view
  the sheet scale governs that has no dimensions of its own inherits the main view's derived scale
  (``inherited_from``: a view in projection with it); a labelled section or detail does not — a derived scale states
  nothing about another view, so without a ratio or dimensions of its own its scale is ``unknown``. A
  ratio no preferred scale explains stays untrusted (``unknown``, the ratio kept in the evidence);
- ``unknown``: neither — the geometry stays a draft, nothing is claimed exact.

A stated scale that its own dimensions contradict is flagged (``evidence.conflict``), never overridden. Questions the
page cannot settle are typed in ``evidence.ambiguities`` (the gate fails ``scale:<code>`` for every field the view
scales; open-question strings are for people only):

- ``sheet_statements_disagree``: the sheet states two different scales (every view the sheet scale governs);
- ``label_scale_unattached``: a view label's scale may be this view's but the label could not be attached to it
  (equally near two views, displaced by a nearer label, or the label of a view in its row or column: a piece of that
  view, or a view in projection with it) and the view's own evidence does not settle it (no dimensions of its own, or
  dimensions that derive another scale, unless a sheet statement they confirm gives it that scale) — the view's
  scale is unknown or derived, never silently the sheet's, and in question either way;
- ``stated_scale_contradicted``: the statement this view takes its scale from is contradicted by another view's
  dimensions.

``evidence.unit_ambiguous``: 25.4 × a preferred scale explains a derived (not stated) view's dimensions as well —
inch sizes written without a unit, a unit question rather than a scale. A stated view needs no such flag: an inch
drawing under a stated scale contradicts it.

Every text that states a scale names the views it governs (:class:`Statement`; the records' ``normalized.governs``): a
view label its view, a sheet statement every view without a scale of its own. Its record is judged on those views,
never on the view nearest to the text. The sheet scale is the main view's (the largest view without its own label
scale); every view's ``dimlfac`` is sheet scale ÷ view scale, so a detail view drawn at its paper position displays
true sizes (design §0 "Replica").

The approach follows :mod:`app.cad.drawing_evidence` (bbox clustering of geometry, gap 1 % of the sheet) and
``ai_reconstruct.classify_dimensions`` (dominant displayed ÷ measured ratio per view, minimum support 2).

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from ..cad.annotation_spec import BBox
from .profile import SCALE_AGREE_REL
from .result import ScaleEvidence, ScaleSource, View

MIN_SCALE_SUPPORT = 2
#: Views are separated by more than this fraction of the shorter sheet side (``drawing_evidence._views``).
VIEW_GAP_REL = 0.01
#: A geometry group smaller than this fraction of the shorter sheet side, or with fewer than 3 primitives, is a
#: mark / symbol, not a view (``drawing_evidence._views``).
VIEW_MIN_EXTENT_REL = 0.06
VIEW_MIN_ITEMS = 3

#: Preferred drawing scales (ISO 5455, GB/T 14690) as (num, den): a derived ratio within tolerance of one of them is
#: snapped to it (the residual is kept), anything else stays the measured ratio.
PREFERRED_SCALES: tuple[tuple[str, str], ...] = tuple(
    [("1", "1")] + [(n, "1") for n in ("2", "2.5", "4", "5", "10", "20", "50", "100")]
    + [("1", d) for d in ("1.5", "2", "2.5", "3", "4", "5", "6", "10", "20", "50", "100", "200", "500", "1000")])


@dataclass
class GeomItem:
    id: str
    bbox: BBox


@dataclass
class LabelItem:
    """A view-label text (its lines joined): ``ratio`` (num, den) when the label states a scale, as read; ``exact``
    when every run of it is read exactly — only then is the ratio the view's stated scale."""

    entity_id: str
    text: str
    bbox: BBox
    name: str | None
    view_kind: str
    ratio: tuple[str, str] | None
    exact: bool
    height: float


@dataclass
class StatedScale:
    """A text stating the sheet scale (the title block's scale field, a ``SCALE 1:2`` note). Read exactly, it states
    the scale; otherwise it states nothing (its own record goes to review), but it still speaks for the views the
    sheet scale governs."""

    ratio: tuple[str, str] | None
    text: str
    source: str  # "title_block" | "note"
    entity_id: str
    exact: bool


@dataclass
class DimSample:
    """One dimension's evidence for its view scale: measured paper length vs nominal model length."""

    entity_id: str
    view_id: str | None
    measured_paper: float
    nominal_mm: float
    key: tuple  # independence key: two samples with the same key measure the same thing
    rel_unc: float  # relative measurement uncertainty of measured_paper

    @property
    def ratio(self) -> float:
        return self.measured_paper / self.nominal_mm


@dataclass
class _Cluster:
    bbox: BBox
    ids: list[str] = field(default_factory=list)


def ratio_value(r: tuple[str, str]) -> float:
    return float(r[0]) / float(r[1])


def exact_ratio(r: tuple[str, str]) -> Fraction:
    """The ratio as an exact rational: ``1:2`` and ``1:2.0`` are the same scale, ``1:2`` and ``1:2.01`` are not."""
    return Fraction(Decimal(r[0])) / Fraction(Decimal(r[1]))


#: An inch is 25.4 mm: a derived ratio of 25.4 × a preferred scale is an inch drawing read as mm, not a scale.
INCH_MM = 25.4


def _explains(p: float, sup: list[DimSample]) -> bool:
    """Scale ``p`` explains every supporting dimension within that dimension's own band (``SCALE_AGREE_REL`` plus its
    measurement uncertainty): the one test of a scale hypothesis."""
    return all(abs(s.ratio - p) <= p * (SCALE_AGREE_REL + s.rel_unc) for s in sup)


def _preferred(r: float, sup: list[DimSample]) -> tuple[str, str] | None:
    """The preferred drawing scale nearest ``r`` that explains every supporter; None when none does."""
    fits = [p for p in PREFERRED_SCALES if _explains(ratio_value(p), sup)]
    return min(fits, key=lambda p: abs(ratio_value(p) - r), default=None)


def unit_ambiguous(sup: list[DimSample]) -> bool:
    """25.4 × a preferred scale explains the supporting dimensions as well: the sizes may be inches written without a
    unit. Each supporter is held to its own band, so a long dimension measured precisely rules the inch reading out
    where the shortest one alone could not."""
    return any(_explains(INCH_MM * ratio_value(p), sup) for p in PREFERRED_SCALES)


def _gap(a: BBox, b: BBox) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return max(dx, dy)


def _union(a: BBox, b: BBox) -> BBox:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _meets(a: BBox, b: BBox) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _area(b: BBox) -> float:
    return max(b[2] - b[0], 0.0) * max(b[3] - b[1], 0.0)


def cluster(items: list[GeomItem], *, width_mm: float, height_mm: float) -> tuple[list[_Cluster], list[str]]:
    """Group object geometry into views: primitives whose boxes touch (within the view gap) join, then groups whose
    boxes overlap (a hole inside an outline) merge until stable. Returns the views (largest first by reading order:
    top-to-bottom, left-to-right) and the ids of minor groups (marks, symbols) that are no view."""
    gap = VIEW_GAP_REL * min(width_mm, height_mm)
    groups = [_Cluster(it.bbox, [it.id]) for it in items]
    merged = True
    while merged:
        merged = False
        groups.sort(key=lambda g: g.bbox[0])
        out: list[_Cluster] = []
        for g in groups:
            for o in out:
                if _gap(o.bbox, g.bbox) <= gap:
                    o.bbox, o.ids = _union(o.bbox, g.bbox), o.ids + g.ids
                    merged = True
                    break
            else:
                out.append(g)
        groups = out
    min_extent = VIEW_MIN_EXTENT_REL * min(width_mm, height_mm)
    views = [g for g in groups if len(g.ids) >= VIEW_MIN_ITEMS
             and max(g.bbox[2] - g.bbox[0], g.bbox[3] - g.bbox[1]) >= min_extent]
    minor = [i for g in groups if g not in views for i in g.ids]
    return _ordered(views), sorted(minor, key=_id_key)


def _ordered(views: list[_Cluster]) -> list[_Cluster]:
    views.sort(key=lambda g: (-round(g.bbox[3], 3), g.bbox[0]))
    for g in views:
        g.ids.sort(key=_id_key)
    return views


def _id_key(pid: str) -> tuple[int, str]:
    digits = "".join(c for c in pid if c.isdigit())
    return (int(digits) if digits else 0, pid)


def _band(views: list[_Cluster], i: int, axis: int, tol: float) -> list[int]:
    """The views other than ``i`` with its extent across ``axis`` (a row along x: the same y extent, within ``tol``)."""
    a, b = 1 - axis, views[i].bbox
    return [j for j, v in enumerate(views)
            if j != i and abs(v.bbox[a] - b[a]) <= tol and abs(v.bbox[a + 2] - b[a + 2]) <= tol]


def _alone(views: list[_Cluster], i: int, j: int) -> bool:
    """Nothing but views ``i`` and ``j`` lies within their common box: they are next to each other."""
    box = _union(views[i].bbox, views[j].bbox)
    return not any(k not in (i, j) and _meets(views[k].bbox, box) for k in range(len(views)))


def _band_mates(views: list[_Cluster], i: int, tol: float) -> list[int]:
    """The views next to ``i`` in its row or column (its extent across the band, nothing between them): pieces of one
    view (the halves of a section through a bore), or views in projection with it — drawn at one scale either way."""
    return list(dict.fromkeys(j for axis in (0, 1) for j in _band(views, i, axis, tol) if _alone(views, i, j)))


@dataclass
class Labels:
    """The views as their labels see them: each view's own label, the scale labels that may be a view's own but could
    not be attached to it (``maybe``), and the labels attached to no view (``loose``)."""

    own: dict[int, LabelItem]
    maybe: dict[int, list[LabelItem]]
    loose: list[LabelItem]
    notes: list[str]


def attach_labels(views: list[_Cluster], labels: list[LabelItem], *, tol: float) -> Labels:
    """Each label goes to its nearest view, and a view has one label (ISO 128). A label equally near two views (within
    its own height), or a second label for an already labelled view (the nearer label keeps it), stays loose. A loose
    label stating a scale may be the label of any unlabelled view it was near (a displaced one: of any unlabelled
    view); a labelled view's scale may also be that of its unlabelled band-mates. Nothing here joins views: which
    clusters are pieces of one view, position alone cannot tell (views in projection share their extents too)."""
    notes: list[str] = []
    loose: list[tuple[LabelItem, list[int]]] = []  # a label attached to no view, and the views it may label
    claims: list[tuple[float, int, LabelItem]] = []
    for lab in labels:
        if not views:
            notes.append(f"view label {lab.text!r} has no view")
            loose.append((lab, []))
            continue
        dists = sorted((_gap(v.bbox, lab.bbox), i) for i, v in enumerate(views))
        near = [i for d, i in dists if d - dists[0][0] <= lab.height]
        if len(near) > 1:
            notes.append(f"view label {lab.text!r} is equally near views {', '.join(f'V{i + 1}' for i in near)}")
            loose.append((lab, near))
            continue
        claims.append((dists[0][0], dists[0][1], lab))
    own: dict[int, LabelItem] = {}
    for _, i, lab in sorted(claims, key=lambda c: c[0]):
        if i in own:
            notes.append(f"view label {lab.text!r}: V{i + 1} already has the label {own[i].text!r}")
            loose.append((lab, list(range(len(views)))))
        else:
            own[i] = lab
    maybe: dict[int, list[LabelItem]] = {}
    for lab, near in loose:
        for i in near if lab.ratio is not None else ():
            if i not in own:  # one view, one label: a labelled view's label is the one it has
                maybe.setdefault(i, []).append(lab)
    for i, lab in own.items():
        for j in _band_mates(views, i, tol) if lab.ratio is not None else ():
            if j not in own:
                maybe.setdefault(j, []).append(lab)
    return Labels(own=own, maybe=maybe, loose=[lab for lab, _ in loose], notes=notes)


def derive_ratio(samples: list[DimSample]) -> tuple[float, tuple[str, str] | None, list[str], float, bool] | None:
    """The dominant displayed ÷ measured ratio of one view: the candidate ratio supported by the most independent
    samples (≥ ``MIN_SCALE_SUPPORT``, a tie between different supporter sets → None). Two samples agree when their
    ratios differ by at most ``SCALE_AGREE_REL`` plus both measurement uncertainties. Returns (ratio, the preferred
    scale that explains every supporter or None, supporting entity ids, residual, whether 25.4 × a preferred scale
    explains them too)."""
    usable = [s for s in samples if s.measured_paper > 0 and s.nominal_mm > 0]
    if not usable:
        return None

    def agree(a: DimSample, b: DimSample) -> bool:
        return abs(a.ratio - b.ratio) <= max(a.ratio, b.ratio) * (SCALE_AGREE_REL + a.rel_unc + b.rel_unc)

    best: list[tuple[int, frozenset[str], list[DimSample]]] = []
    for c in usable:
        sup = [s for s in usable if agree(c, s)]
        keys = frozenset(str(s.key) for s in sup)
        best.append((len(keys), frozenset(s.entity_id for s in sup), sup))
    top = max(b[0] for b in best)
    if top < MIN_SCALE_SUPPORT:
        return None
    sets = {b[1] for b in best if b[0] == top}
    if len(sets) > 1:
        return None
    sup = next(b[2] for b in best if b[0] == top)
    r = statistics.median(s.ratio for s in sup)
    pref = _preferred(r, sup)
    if pref is not None:
        r = ratio_value(pref)
    residual = max(abs(s.ratio - r) / r for s in sup)
    return r, pref, sorted(s.entity_id for s in sup), residual, unit_ambiguous(sup)


def _agrees(a: float, b: float, rel_unc: float) -> bool:
    return abs(a - b) <= max(a, b) * (SCALE_AGREE_REL + rel_unc)


def _transform(scale: float, anchor: tuple[float, float]) -> tuple[list[float], list[float]]:
    k = 1.0 / scale
    fwd = [k, 0.0, -anchor[0] * k, 0.0, k, -anchor[1] * k, 0.0, 0.0, 1.0]
    inv = [scale, 0.0, anchor[0], 0.0, scale, anchor[1], 0.0, 0.0, 1.0]
    return fwd, inv


@dataclass
class Statement:
    """A text that states a scale: the views it governs (contract C3: restating it restates them) and the view whose
    evidence judges its record — the first view it governs (they share every question about the statement), or a
    view its unattached scale leaves unknown; None: it scales nothing on this page."""

    governs: list[str]
    judged_on: str | None
    #: The statement's own scale questions (``label_unattached``: a view label attached to no view — whatever its
    #: candidate views turn out to be, the drawing does not say which view it scales).
    issues: list[str] = field(default_factory=list)


@dataclass
class ViewPlan:
    views: list[View]
    sheet_scale: float | None
    sheet_ratio: tuple[str, str] | None
    sheet_source: ScaleSource
    main_view: str | None
    #: Every text that states a scale (provisional entity id): the views it governs.
    statements: dict[str, Statement]
    notes: list[str]


def resolve_scales(clusters: list[_Cluster], labels: Labels, sheet_stated: list[StatedScale],
                   samples: list[DimSample]) -> ViewPlan:
    """Per-view scale, source, evidence, dimlfac and transforms, and what each stating text governs (see the module
    docstring for the rules)."""
    notes: list[str] = []
    ids = [f"V{i + 1}" for i in range(len(clusters))]
    by_view: dict[str, list[DimSample]] = {}
    for s in samples:
        if s.view_id is not None:
            by_view.setdefault(s.view_id, []).append(s)
    derived = {vid: derive_ratio(by_view.get(vid, [])) for vid in ids}
    exact = {exact_ratio(s.ratio): s for s in reversed(sheet_stated) if s.exact and s.ratio}  # the first per ratio
    disagree = len(exact) > 1
    stated_sheet = next(iter(exact.values())) if len(exact) == 1 else None
    if disagree:
        notes.append("the sheet states different scales: " + ", ".join(sorted(":".join(s.ratio) for s in exact.values())))  # type: ignore[arg-type]
    own = {i for i, lab in labels.own.items() if lab.ratio is not None}
    candidates = [i for i in range(len(clusters)) if i not in own] or list(range(len(clusters)))
    main = max(candidates, key=lambda i: _area(clusters[i].bbox)) if candidates else None
    main_id = ids[main] if main is not None else None
    sheet_scale: float | None = None
    sheet_ratio: tuple[str, str] | None = None
    sheet_source: ScaleSource = "unknown"
    if stated_sheet is not None:
        sheet_ratio, sheet_scale, sheet_source = stated_sheet.ratio, ratio_value(stated_sheet.ratio), "stated"  # type: ignore[arg-type]
    elif main_id is not None and derived[main_id] is not None and derived[main_id][1] is not None:  # type: ignore[index]
        r, pref, _, _, _ = derived[main_id]  # type: ignore[misc]
        sheet_scale, sheet_ratio, sheet_source = r, pref, "derived"
    views: list[View] = []
    governed: list[str] = []  # the views the sheet scale governs
    unattached: dict[str, list[str]] = {}  # loose label → the views its scale leaves unknown
    for i, c in enumerate(clusters):
        vid, lab, d = ids[i], labels.own.get(i), derived[ids[i]]
        sup = [s for s in by_view.get(vid, []) if d is not None and s.entity_id in d[2]]
        ev = ScaleEvidence()
        scale: float | None = None
        ratio: tuple[str, str] | None = None
        source: ScaleSource = "unknown"
        settled = d is not None and d[1] is not None  # its own dimensions give it a preferred scale
        # a stated sheet scale its dimensions confirm rules a loose label out; dimensions alone do not (R2-13)
        confirmed = settled and stated_sheet is not None and exact_ratio(d[1]) == exact_ratio(stated_sheet.ratio)  # type: ignore[arg-type,index]
        maybe = [] if confirmed else labels.maybe.get(i, [])
        if d is not None:
            ev.derived, ev.derived_support, ev.derived_residual = d[0], d[2], d[3]
            if d[1] is None:  # no preferred scale: the ratio is kept as evidence, never trusted as the view scale
                notes.append(f"{vid}: its dimensions agree on {d[0]:.6g}, which is no preferred drawing scale")
        stating = lab if lab is not None and lab.ratio is not None else None  # its own scale, never the sheet's
        # the scale it takes without the maybes: its own label's, its own dimensions', else the sheet's
        expected = stating.ratio if stating is not None else d[1] if settled else sheet_ratio  # type: ignore[index]
        in_question = any(expected is None or exact_ratio(m.ratio) != exact_ratio(expected) for m in maybe)  # type: ignore[arg-type]
        at_sheet = stating is None and not in_question
        if stating is not None:
            ev.stated_text, ev.stated_from, ev.stated_record = stating.text, "view_label", stating.entity_id
        if in_question:  # a label's scale may be this view's and nothing of its own settles it
            ev.ambiguities.append("label_scale_unattached")
            for m in maybe:
                unattached.setdefault(m.entity_id, []).append(vid)
            notes.append(f"{vid}: the scale of {', '.join(repr(m.text) for m in maybe)} may be this view's, but the "
                         "label could not be attached to it: its scale is in question")
        elif stating is not None and stating.ratio is not None:
            if stating.exact:
                ratio, scale, source = stating.ratio, ratio_value(stating.ratio), "stated"
                ev.stated = scale
        else:  # drawn at the sheet scale
            governed.append(vid)
            if disagree:
                ev.ambiguities.append("sheet_statements_disagree")
            elif stated_sheet is not None:
                ratio, scale, source = stated_sheet.ratio, ratio_value(stated_sheet.ratio), "stated"  # type: ignore[arg-type]
                ev.stated_text, ev.stated_from = stated_sheet.text, stated_sheet.source  # type: ignore[assignment]
                ev.stated_record, ev.stated = stated_sheet.entity_id, scale
        if source == "unknown":
            if settled:
                scale, ratio, source = d[0], d[1], "derived"  # type: ignore[index]
            elif d is None and at_sheet and lab is None and sheet_source == "derived" and sheet_scale is not None:
                scale, ratio, source = sheet_scale, sheet_ratio, "derived"  # no evidence of its own: the sheet's
                ev.inherited_from = main_id
        if source == "stated" and d is not None:
            if not _agrees(d[0], scale, max((s.rel_unc for s in sup), default=0.0)):  # type: ignore[arg-type]
                ev.conflict = True
                notes.append(f"{vid}: the stated scale {ev.stated_text!r} disagrees with its dimensions "
                             f"(derived {d[0]:.6g})")
        elif d is not None and d[4]:
            ev.unit_ambiguous = True
            notes.append(f"{vid}: 25.4 × a preferred scale explains its dimensions too (inch sizes without a unit?)")
        used = scale or sheet_scale or 1.0
        fwd, inv = _transform(used, (c.bbox[0], c.bbox[1]))
        dimlfac = (sheet_scale or 1.0) / scale if scale else 1.0
        views.append(View(id=vid, kind=lab.view_kind if lab else "view", name=lab.name if lab else None,  # type: ignore[arg-type]
                          label=lab.text if lab else None, bbox=c.bbox, primitive_ids=list(c.ids), scale=scale,
                          ratio=ratio, scale_source=source, evidence=ev, dimlfac=dimlfac, paper_to_model=fwd,
                          model_to_paper=inv))
    by_sheet = [v for v in views if v.id in governed and v.scale_source == "stated"]
    if any(v.evidence.conflict for v in by_sheet):  # one statement for all of them: contradicted for all of them
        for v in by_sheet:
            if not v.evidence.conflict:
                v.evidence.ambiguities.append("stated_scale_contradicted")
    order = sorted(governed, key=lambda v: v != main_id)  # the main view first
    statements = {s.entity_id: Statement(governs=list(order), judged_on=order[0] if order else None)
                  for s in sheet_stated}
    for lab in labels.loose:
        if lab.ratio is not None:
            left = unattached.get(lab.entity_id, [])
            statements[lab.entity_id] = Statement(governs=[], judged_on=left[0] if left else None,
                                                  issues=["label_unattached"])
    for i, lab in labels.own.items():
        if lab.ratio is not None:
            statements[lab.entity_id] = Statement(governs=[ids[i]], judged_on=ids[i])
    return ViewPlan(views=views, sheet_scale=sheet_scale, sheet_ratio=sheet_ratio, sheet_source=sheet_source,
                    main_view=main_id, statements=statements, notes=notes)


def view_of(views: list[_Cluster], bbox: BBox, *, gap: float) -> int | None:
    """The view whose box contains or is nearest (within ``gap``) to ``bbox``; None when none is that near or two are
    equally near."""
    dists = sorted((_gap(v.bbox, bbox), i) for i, v in enumerate(views))
    if not dists or dists[0][0] > gap:
        return None
    if len(dists) > 1 and dists[1][0] == dists[0][0]:
        return None
    return dists[0][1]
