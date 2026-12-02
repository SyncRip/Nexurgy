"""Page assembler (task 10-29 design §4): :class:`~app.recognition.ir.PageIR` (paper mm) → :class:`PageResult`.

Structure first, then semantics, then the gate:

1. **Separation.** Primitives inside a glyph-outline text box are glyphs, never geometry (N30). Line styles from the
   dash pattern: continuous / centre (dash-dot) / hidden (dashed) / phantom; thick vs thin from the widths when the
   page has two width classes (ISO 128 ratio 2 : 1). The sheet border = long axis-aligned lines near the paper edge.
2. **Tables.** Axis-aligned segments (arrow shafts excluded) → grids → closed cells (merged cells by uncovered
   edges). A text run is placed in a cell by its characters, so a PDF run that joins the texts of adjacent cells on
   one baseline (``Ø0.02 M A`` across a frame) is read cell by cell. A cell group is the title block (label
   vocabulary → ``drafting.TITLE_FIELDS``, or by position: the table in the border's lower-right corner, ISO 7200),
   a parts list (a header row of ``drafting.BOM_COLUMNS`` labels, or a band of equal rows on the title block; one
   field per row), feature control frames (each row of a frame stack: a symbol cell — a glyph, or ISO 1101 symbol
   geometry read by its strokes — then a tolerance cell; circled modifiers are the letters a small circle encloses),
   a datum box (one square cell, one capital letter) or a boxed (basic) size.
3. **Annotation structures.** Arrow ↔ shaft (a segment along the arrow through its tip). Two collinear opposite
   arrows, mutually nearest = a dimension line: across a circle through its centre → that circle's diameter when its
   text says so; else extension lines at the tips (perpendicular, through the tip, with a free end — an outline edge
   is joined at both ends; every such line on the same line is the same extension line, drawn once per chained
   dimension; shared by baseline dimensions; continued by collinear centre lines) → linear / aligned. Two arrows
   tangent to one arc → angular (a thin line along a ray through its tip is its extension line). A single arrow (its
   shaft touches the arrowhead) = a leader (segments chained end to end); on a circle / arc with a size text →
   diameter / radius dimension. Datum feature symbol = box + stem + filled triangle; roughness symbol = the 60° check
   mark (+ bar: removal required, + inscribed circle: removal prohibited, circle at the knee: all around) with its
   texts, on a surface, on a leader's reference line, or free (a general requirement). Every other thin line with a
   free end that continues an outline edge is that edge's extension line — never geometry; whatever stands on it
   stands on the edge. Texts are assigned globally by cost (aligned within ``TEXT_GAP_H`` h of the line and above it
   in their own reading frame, or at the leader's end), each with a margin over its rival pairings; a dimension then
   takes every run next to it on its main baseline, the stacked deviations beside it and the text after them
   (``Ø20H7(`` ± ``)``). A letter that names a labelled section / detail view, at a cutting-plane arrow or beside a
   detail circle, is that view's marker.
4. **Geometry and views.** The rest are object lines / arcs / curves (a Bezier flattened with a proven bound) →
   entities; views and scales by :mod:`app.recognition.views`.
5. **Binding** (design §4), only once every structure is separated (a target is always emitted geometry, never a
   symbol stroke). Every target is chosen among the real candidates there by a geometric cost, and the gate holds
   it unique only when the runner-up loses by a margin (:class:`~app.recognition.gate.Choice`). Diameter / radius
   → the circle / arc measured; linear → the features at the extension-line origins (collinear edge at or beyond
   the origin, circle centre the line reaches, end point; within ``EXT_GAP_H`` h — a feature the line merely
   crosses is not its origin); angular → the edge on each ray's line, either side of the vertex; ``n×`` → exactly
   n equal features in the view, for every counted dimension; a leader or a symbol → the surface it touches (an
   edge, a circle, or the edge an extension line continues); an FCF / datum on a dimension → the feature of size
   that dimension measures (a diameter / radius, or a width between opposed edges), never a location.
6. **Consistency and gate.** measured ÷ view scale vs nominal within the bound derived from the page uncertainty (a
   disagreement is a conflict with both values — geometry is never stretched, N19); then the six positive conditions
   of :mod:`app.recognition.gate` per field. Criticality comes from content: a text carrying manufacturing tokens
   that no recognised structure explains is critical and unbound, and so is any free text touching a critical
   structure (which then has unexplained text nearby).

Tolerances come from the page's positional uncertainty u (``PageIR.uncertainty_mm``, the paper-scale uncertainty):
two positions coincide within 2u, a direction measured over a length L is uncertain by 2u / L per end. Drafting
conventions (text distance, extension-line gap, symbol proportions) are multiples of the lettering height h and
named constants below. Model self-reported confidence (reader ``score``) never enters the gate (N25).

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..cad.annotation_grammar import CIRCLED as _CIRCLED_LETTER
from ..cad.annotation_grammar import LAY as _LAY_SYMBOLS
from ..cad.annotation_grammar import GRAMMAR_VERSION, GrammarContext, Parsed, parse_annotation, semantic_tokens
from ..cad.annotation_spec import SPEC_VERSION, BBox, FieldEvidence, FieldRecord, ReaderOutput, TargetRef
from . import gate
from . import views as vw
from .ir import (IR_VERSION, ArcP, Arrow, CurveP, FilledP, PageCondition, PageIR, Seg, TextRun, canonical,
                 symbol_slot_agreement)
from .profile import match_iso
from .result import RESULT_VERSION, PageResult, SheetInfo, View, page_stats

ASSEMBLER_VERSION = "dr-assemble/5"

P2 = tuple[float, float]

#: Drafting conventions in lettering heights h (ISO 129-1 / ISO 3098 practice).
TEXT_GAP_H = 2.0  # a dimension / leader text sits within 2 h of its line
TEXT_MARGIN_H = 0.5  # a text belongs to one line only when every rival line costs it more than h / 2 more
EXT_GAP_H = 2.0  # an extension line starts within 2 h of its feature
WORD_GAP_H = 1.0  # runs of one annotation on one baseline are at most one lettering height apart
OVERLAP_H = 0.5  # … and may overlap by half a height (advance widths, kerning, slanted lettering)
TOUCH_H = 1.0  # a free text within one lettering height of a structure touches it
#: Limits written upper over lower are one text only on positive evidence: both written to the same number of
#: decimals (ISO 129-1, at least one), and a band that is a tolerance of the size — at most the ISO 286-1 standard
#: tolerance of this grade for it (IT13: 250 tolerance units, 0.43 mm at 50 mm), not a second size. A wider band
#: cannot verify a measurement either.
LIMITS_BAND_MAX_IT = 13
SYMBOL_MAX_H = 6.0  # a roughness symbol leg is at most 6 h long
FCF_MAX_ROW_H = 3.0  # a feature control frame row is 2 h high (ISO 1101); at most 3 h
DEFAULT_TEXT_H = 3.5  # ISO 3098 lettering height when the page has no text
CAPTION_H_REL = 0.75  # a title-block caption is lettered smaller than the value of its cell
#: ISO 1302: the legs of the roughness symbol are at 60° to the surface (60° to each other), the long one about twice
#: the short one; ±5° covers the drafting variation of "approximately 60°" (the measurement error is added).
ROUGHNESS_LEG_DEG = 60.0
ROUGHNESS_LEG_DRAFT_DEG = 5.0
ROUGHNESS_MIN_LEG_RATIO = 1.5
#: ISO 128-2 line widths thick : thin = 2 : 1; two width classes are told apart when they differ by ≥ 1.5×.
WIDTH_CLASS_RATIO = 1.5
#: Sheet border: axis-aligned lines covering ≥ 75 % of the sheet within 13 % of its edge (``drawing_evidence``).
BORDER_COVER_REL = 0.75
BORDER_EDGE_REL = 0.13
#: A closed region larger than this share of the sheet is the drawing area, not a table cell.
CELL_MAX_AREA_REL = 0.25

TITLE_LABELS: dict[str, tuple[str, ...]] = {
    "title": ("名称", "图名", "零件名称", "TITLE", "NAME", "PART NAME"),
    "drawing_number": ("图号", "图样代号", "DWG NO", "DWG NO.", "DRAWING NO", "DRAWING NO.", "DRAWING NUMBER"),
    "material": ("材料", "MATERIAL", "MATL", "MAT'L"),
    "scale": ("比例", "SCALE"),
    "sheet": ("张次", "SHEET"),
    "revision": ("版本", "版次", "REV", "REV.", "REVISION"),
    "drawn_by": ("设计", "制图", "绘图", "DRAWN", "DRAWN BY", "DESIGNED BY"),
    "checked_by": ("审核", "校核", "CHECKED", "CHECKED BY"),
    "date": ("日期", "DATE"),
    "company": ("公司", "COMPANY"),
    "project": ("项目", "PROJECT"),
    "units": ("UNITS",),
    "weight": ("重量", "质量", "WEIGHT", "MASS"),
}
BOM_LABELS: dict[str, tuple[str, ...]] = {
    "item": ("序号", "ITEM", "NO", "NO."),
    "number": ("代号", "PART NO", "PART NO.", "PART NUMBER"),
    "name": ("名称", "NAME", "DESCRIPTION"),
    "qty": ("数量", "QTY", "QTY."),
    "material": ("材料", "MATERIAL"),
    "note": ("备注", "NOTE", "REMARK", "REMARKS"),
}
_STYLE_LAYER = {"continuous": "OUTLINE", "center": "CENTER", "hidden": "HIDDEN", "phantom": "PHANTOM"}
_ROLE_LAYER = {"frame": "PR_FRAME", "title": "PR_TITLE", "bom": "PR_BOM"}
_CIRCLED = {letter: glyph for glyph, letter in _CIRCLED_LETTER.items()}  # the grammar's table, letter → glyph
#: Semantic fields a symbol entity cannot exist without (design §2); missing → the symbol is kept as its text.
_SYMBOL_REQUIRED = {"fcf": ("symbol", "value"), "roughness": ("parameter", "value"), "datum": ("letter",)}
#: Grammar classes that explain a whole text without manufacturing semantics (N23 / N31).
_NON_CRITICAL_CLASSES = ("thread", "material", "date", "quantity")
#: Title-block fields and parts-list columns whose values are explained by their key (never a manufacturing
#: requirement, whatever tokens a drawing number or a name happens to contain).
_PLAIN_TITLE_FIELDS = ("title", "drawing_number", "material", "sheet", "revision", "drawn_by", "checked_by", "date",
                       "company", "project", "units", "weight")
_PLAIN_BOM_COLUMNS = ("item", "number", "name", "qty", "material")
#: Page conditions that limit the geometry (``PageCondition``): they meet a field through the strokes it is drawn with
#: and the geometry it measures, not only through its text (the others limit reading).
_GEOMETRY_LIMITS = ("non_planar", "skew_over_limit")
_MARKER_LETTERS = re.compile(r"^[A-Z]{1,2}$")

# --------------------------------------------------------------------------- #
# Vector helpers
# --------------------------------------------------------------------------- #


def _sub(a: P2, b: P2) -> P2:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: P2, b: P2) -> P2:
    return (a[0] + b[0], a[1] + b[1])


def _mul(a: P2, k: float) -> P2:
    return (a[0] * k, a[1] * k)


def _mid(a: P2, b: P2) -> P2:
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _dot(a: P2, b: P2) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross(a: P2, b: P2) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _len(a: P2) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: P2) -> P2:
    n = _len(a)
    return (a[0] / n, a[1] / n) if n > 1e-12 else (0.0, 0.0)


def _dist(a: P2, b: P2) -> float:
    return math.dist(a, b)


def _dir(s: Seg) -> P2:
    return _unit(_sub(s.p2, s.p1))


def _seg_dist(p: P2, a: P2, b: P2) -> float:
    ab = _sub(b, a)
    L2 = _dot(ab, ab)
    t = 0.0 if L2 < 1e-24 else max(0.0, min(1.0, _dot(_sub(p, a), ab) / L2))
    return _dist(p, _add(a, _mul(ab, t)))


def _line_dist(p: P2, a: P2, d: P2) -> float:
    """Distance of ``p`` from the line through ``a`` with unit direction ``d``."""
    return abs(_cross(d, _sub(p, a)))


def _bbox(points: Iterable[P2]) -> BBox:
    pts = list(points)
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _bbox_union(boxes: Iterable[BBox]) -> BBox:
    bs = list(boxes)
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def _bbox_gap(a: BBox, b: BBox) -> float:
    return math.hypot(max(a[0] - b[2], b[0] - a[2], 0.0), max(a[1] - b[3], b[1] - a[3], 0.0))


def _pt_box(p: P2) -> BBox:
    return (p[0], p[1], p[0], p[1])


def _inside(inner: BBox, outer: BBox, pad: float) -> bool:
    return (inner[0] >= outer[0] - pad and inner[1] >= outer[1] - pad and inner[2] <= outer[2] + pad
            and inner[3] <= outer[3] + pad)


def _center(b: BBox) -> P2:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def _seg_box_dist(a: P2, b: P2, box: BBox) -> float:
    """Distance between a segment and a box (0 when they touch)."""
    if any(_inside(_pt_box(p), box, 0.0) for p in (a, b)):
        return 0.0
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
    d = min(_seg_dist(c, a, b) for c in corners)
    return min(d, *(_bbox_gap(_pt_box(p), box) for p in (a, b)))


def _seg_meets_box(a: P2, b: P2, box: BBox) -> bool:
    """Whether a segment meets a box (Liang–Barsky clipping)."""
    d = _sub(b, a)
    t0, t1 = 0.0, 1.0
    for p, q in ((-d[0], a[0] - box[0]), (d[0], box[2] - a[0]), (-d[1], a[1] - box[1]), (d[1], box[3] - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return False
        elif p < 0:
            t0 = max(t0, q / p)
        else:
            t1 = min(t1, q / p)
        if t0 > t1:
            return False
    return True


def _deg(d: P2) -> float:
    return math.degrees(math.atan2(d[1], d[0]))


def _arc_point(a: ArcP, deg: float) -> P2:
    t = math.radians(deg)
    return (a.center[0] + a.radius * math.cos(t), a.center[1] + a.radius * math.sin(t))


def _angle_on_arc(deg: float, start: float, end: float, slack: float = 0.0) -> bool:
    sweep = (end - start) % 360.0 or 360.0
    rel = (deg - start) % 360.0
    return rel <= sweep + slack or rel >= 360.0 - slack


def _prim_bbox(p: Any) -> BBox:
    if isinstance(p, Seg):
        return _bbox([p.p1, p.p2])
    if isinstance(p, ArcP):
        c, r = p.center, p.radius
        if p.full:
            return (c[0] - r, c[1] - r, c[0] + r, c[1] + r)
        pts = [_arc_point(p, p.start_deg), _arc_point(p, p.end_deg)]
        pts += [_arc_point(p, 90.0 * k) for k in range(4) if _angle_on_arc(90.0 * k, p.start_deg, p.end_deg)]
        return _bbox(pts)
    if isinstance(p, CurveP | FilledP):
        return _bbox(p.points)
    if isinstance(p, Arrow):
        return _bbox([p.tip, _sub(p.tip, _mul(p.direction, p.size_mm))])
    return p.bbox


def _flatten(points: list[P2], tol: float) -> tuple[list[P2], float]:
    """A cubic Bezier as a polyline with a proven bound: uniform subdivision into n parts deviates from the curve by
    at most (3/4) · max(|P0 − 2P1 + P2|, |P1 − 2P2 + P3|) / n²."""
    p0, p1, p2, p3 = points
    m = max(_len(_add(_sub(p0, _mul(p1, 2)), p2)), _len(_add(_sub(p1, _mul(p2, 2)), p3)))
    n = max(1, math.ceil(math.sqrt(0.75 * m / tol))) if m > 0 else 1
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out, 0.75 * m / (n * n)


def _dedup(points: Iterable[P2], tol: float) -> list[P2]:
    out: list[P2] = []
    for p in points:
        if all(_dist(p, q) > tol for q in out):
            out.append(p)
    return out


# --------------------------------------------------------------------------- #
# Working state
# --------------------------------------------------------------------------- #


@dataclass
class _Feature:
    pid: str  # primitive id of the bound geometry
    sub: str  # circle | arc | edge | start | end | center
    point: P2  # defining point on the geometry (paper mm): where an annotation meets it (:func:`_on`), an end, a centre


@dataclass
class _Frag:
    """What one table cell holds of a text run: the whole run, or the characters inside the cell."""

    run: TextRun
    text: str
    chars: list[Any]
    bbox: BBox


@dataclass
class _Cell:
    bbox: BBox
    frags: list[_Frag] = field(default_factory=list)
    segs: list[str] = field(default_factory=list)

    @property
    def runs(self) -> list[TextRun]:
        return list({f.run.id: f.run for f in self.frags}.values())

    @property
    def text(self) -> str:
        return " ".join(f.text for f in sorted(self.frags, key=lambda f: (-f.bbox[3], f.bbox[0]))).strip()


@dataclass
class _Ann:
    """One annotation structure on its way to an entity and a field record. Detection sets its structure (``kind``,
    ``prims``, ``geo``), text assignment its text (``runs``: the main runs in reading order, then ``stacked`` and
    ``tail``) and the choice it rests on, :func:`_parse` its reading, binding its targets (``features``, each chosen
    among real candidates: ``choices``, plus ``binding_issues`` and ``count``), :func:`_consistency` its
    measurement. The gate reads them once, in :func:`_record`."""

    kind: str  # dimension | fcf | roughness | datum | leader | text | title | bom | bom_cell | view_label | scale
    prims: list[str] = field(default_factory=list)
    runs: list[TextRun] = field(default_factory=list)
    stacked: tuple[TextRun, TextRun] | None = None
    tail: list[TextRun] = field(default_factory=list)
    geo: dict[str, Any] = field(default_factory=dict)
    ctx: GrammarContext = field(default_factory=GrammarContext)
    parsed: Parsed | None = None
    reading: str | None = None  # the main run as parsed, when it is not the run's text (§3.4 corroboration)
    corroborate: str | None = None  # prefix symbol a raster reading needs geometry to confirm ("Ø" / "R")
    features: list[_Feature | None] = field(default_factory=list)
    choices: list[gate.Choice] = field(default_factory=list)
    binding_issues: list[str] = field(default_factory=list)
    count: tuple[int, int] | None = None  # an n× dimension: (n stated, equal features found)
    parse_issues: list[str] = field(default_factory=list)
    unexplained: list[str] = field(default_factory=list)  # ids of free runs touching this structure
    touches_critical: bool = False  # a free text touching a critical structure
    candidates: list[dict[str, Any]] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    record_kind: str | None = None  # overrides the record kind (a thread callout on a leader is a dimension field)
    record: bool = True  # False: a drawn text only (a read table caption, a parts-list cell of a row field)
    free: bool = False  # a text no structure claimed
    view: int | None = None
    eid: str = ""
    measured: float | None = None  # true-size measurement (mm or deg) when the scale is known
    consistent: bool | None = None

    @property
    def all_runs(self) -> list[TextRun]:
        return [*self.runs, *(self.stacked or ()), *self.tail]

    def bind(self) -> gate.Binding:
        return gate.Binding(choices=tuple(self.choices), issues=tuple(dict.fromkeys(self.binding_issues)),
                            count=self.count)

    @property
    def state(self) -> str:
        return gate.binding_state(self.bind())

    def main_text(self) -> str:
        """The main runs as parsed (the first as its reading, §3.4); the stacked runs and the tail go in the context."""
        return " ".join([self.reading or self.runs[0].text, *(r.text for r in self.runs[1:])]) if self.runs else ""

    def written(self) -> str:
        """The text as written (its main run as parsed): main runs, the stacked pair as ``upper/lower``, the text
        after it."""
        if self.geo.get("text") is not None:
            return self.geo["text"]
        main = self.main_text()
        if self.stacked:
            main += f" {self.stacked[0].text}/{self.stacked[1].text}"
        return " ".join([main, *(r.text for r in self.tail)]).strip()


class _Page:
    def __init__(self, ir: PageIR):
        self.ir = ir
        self.W, self.H = ir.page.width_mm, ir.page.height_mm
        self.u = max(ir.uncertainty_mm, ir.page.paper_scale.uncertainty_mm, 1e-6)
        self.tol = 2.0 * self.u
        heights = [t.height_mm for t in ir.texts]
        self.h = statistics.median(heights) if heights else DEFAULT_TEXT_H
        self.prims: dict[str, Any] = {p.id: p for p in ir.primitives()}
        #: primitive id → glyph | frame | title | bom | annotation (absent: geometry / free text)
        self.role: dict[str, str] = {}
        self.style: dict[str, str] = {}
        self.thick: dict[str, bool] = {}
        self.anns: list[_Ann] = []
        self.boxed: set[str] = set()
        self.ext_ids: set[str] = set()  # extension lines (baseline / chain dimensions share them)
        #: extension line id → the object edges it continues, as (gap, edge id), nearest first (:func:`_extensions`)
        self.extends: dict[str, list[tuple[float, str]]] = {}
        self._cell = max(EXT_GAP_H * self.h, 8 * self.tol)
        self._grid: dict[tuple[int, int], list[Seg]] | None = None
        self.frame_ids: list[str] = []
        self.border: BBox | None = None
        self.unsupported: list[dict[str, Any]] = []
        self.warnings: list[str] = list(ir.warnings)
        self.open: list[str] = []
        self.title_block: dict[str, str] = {}
        self.bom_columns: list[str] = []
        self.bom: list[dict[str, str]] = []

    def ang_tol(self, *lengths: float) -> float:
        """Angular uncertainty (radians) of directions measured over these lengths (each end within u)."""
        return sum(2.0 * self.u / max(L, 1e-9) for L in lengths) + 1e-9

    def parallel(self, d1: P2, L1: float, d2: P2, L2: float) -> bool:
        return abs(_cross(d1, d2)) <= self.ang_tol(L1, L2)

    def perpendicular(self, d1: P2, L1: float, d2: P2, L2: float) -> bool:
        return abs(_dot(d1, d2)) <= self.ang_tol(L1, L2)

    def free(self, pid: str) -> bool:
        return pid not in self.role

    def near(self, p: P2) -> list[Seg]:
        """Every segment passing within ¾ of a grid cell of a point (an index of samples along each segment, half a
        cell apart, each marking its cell and the eight around it; built once): joins are local."""
        c = self._cell
        if self._grid is None:
            self._grid = defaultdict(list)
            for s in self.ir.segments:
                n = max(1, math.ceil(2 * s.length / c))
                cells = {(math.floor(q[0] / c) + dx, math.floor(q[1] / c) + dy)
                         for q in (_add(s.p1, _mul(_sub(s.p2, s.p1), k / n)) for k in range(n + 1))
                         for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
                for key in cells:
                    self._grid[key].append(s)
        return self._grid.get((math.floor(p[0] / c), math.floor(p[1] / c)), [])

    def segs(self, *styles: str, thin_only: bool = False) -> list[Seg]:
        return [s for s in self.ir.segments if self.free(s.id) and self.style[s.id] in styles
                and not (thin_only and self.thick.get(s.id)) and s.length > self.tol]

    def object_segs(self) -> list[Seg]:
        return self.segs("continuous", "hidden")

    def arcs(self) -> list[ArcP]:
        return [a for a in self.ir.arcs if self.free(a.id)]

    def on_circle(self, p: P2, a: ArcP) -> bool:
        if abs(_dist(p, a.center) - a.radius) > self.tol + a.fit_error_mm:
            return False
        return a.full or _angle_on_arc(_deg(_sub(p, a.center)), a.start_deg, a.end_deg,
                                       math.degrees(self.tol / a.radius))

    def claim(self, ann: _Ann, role: str = "annotation") -> _Ann:
        for pid in ann.prims + [r.id for r in ann.all_runs]:
            self.role[pid] = role
        self.anns.append(ann)
        return ann


# --------------------------------------------------------------------------- #
# 1. separation
# --------------------------------------------------------------------------- #


def _line_style(dash: list[float] | None) -> str:
    if not dash:
        return "continuous"
    on = [x for x in dash[0::2] if x > 0]
    if not on or max(on) <= 1.5 * min(on):
        return "hidden"
    return "center" if sum(1 for x in on if x < 0.5 * max(on)) <= 1 else "phantom"


def _separate(pg: _Page) -> None:
    glyph_boxes = [t.bbox for t in pg.ir.texts if t.source == "glyph_outline"]
    n = 0
    for p in pg.ir.primitives():
        if not isinstance(p, TextRun) and any(_inside(_prim_bbox(p), gb, pg.tol) for gb in glyph_boxes):
            pg.role[p.id] = "glyph"
            n += 1
    if n:
        pg.warnings.append(f"{n} primitive(s) inside glyph-outline text boxes kept as text, not geometry")
    for p in [*pg.ir.segments, *pg.ir.arcs, *pg.ir.curves]:
        pg.style[p.id] = _line_style(p.dash)
    widths = [s.width_mm for s in pg.ir.segments if s.width_mm > 0 and pg.style[s.id] == "continuous"]
    if widths and max(widths) >= WIDTH_CLASS_RATIO * min(widths):
        cut = math.sqrt(min(widths) * max(widths))
        pg.thick = {s.id: s.width_mm >= cut for s in pg.ir.segments if s.width_mm > 0}


def _border(pg: _Page) -> None:
    """The sheet border: long axis-aligned lines near the paper edge (claimed after the tables, which may share its
    lines: a title block in the corner closes its cells with the border)."""
    edge = BORDER_EDGE_REL * min(pg.W, pg.H)
    for s in pg.segs("continuous"):
        b = _bbox([s.p1, s.p2])
        horizontal = abs(s.p1[1] - s.p2[1]) <= pg.tol and b[2] - b[0] >= BORDER_COVER_REL * pg.W
        vertical = abs(s.p1[0] - s.p2[0]) <= pg.tol and b[3] - b[1] >= BORDER_COVER_REL * pg.H
        if (horizontal and min(b[1], pg.H - b[3]) <= edge) or (vertical and min(b[0], pg.W - b[2]) <= edge):
            pg.frame_ids.append(s.id)
    if pg.frame_ids:
        pg.border = _bbox_union(_prim_bbox(pg.prims[i]) for i in pg.frame_ids)


def _shafts(pg: _Page, a: Arrow, pool: list[Seg]) -> list[Seg]:
    """Segments along the arrow through its tip that touch the arrowhead: drawn to the tip, or on from its base (an
    arrow outside its extension lines). A line merely near the tip, beyond it (a datum stem in line with the
    dimension line), is not its shaft."""
    out = []
    for s in pool:
        if not pg.parallel(_dir(s), s.length, a.direction, a.size_mm) or _line_dist(a.tip, s.p1, _dir(s)) > pg.tol:
            continue
        t1, t2 = _dot(_sub(s.p1, a.tip), a.direction), _dot(_sub(s.p2, a.tip), a.direction)
        if min(t1, t2) <= pg.tol and max(t1, t2) >= -a.size_mm - pg.tol:  # meets the head [base, tip]
            out.append(s)
    return out


# --------------------------------------------------------------------------- #
# 2. tables
# --------------------------------------------------------------------------- #


def _cluster_values(vals: list[float], tol: float) -> list[float]:
    groups: list[list[float]] = []
    for v in sorted(vals):
        if groups and v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _covered(intervals: list[tuple[float, float]], a: float, b: float, tol: float) -> bool:
    reach = a + tol
    for lo, hi in sorted(intervals):
        if lo - tol > reach:
            return False
        reach = max(reach, hi)
        if reach >= b - tol:
            return True
    return reach >= b - tol


class _UF:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, k: int) -> int:
        while self.p[k] != k:
            self.p[k] = self.p[self.p[k]]
            k = self.p[k]
        return k

    def join(self, a: int, b: int) -> None:
        self.p[self.find(a)] = self.find(b)

    def groups(self) -> list[list[int]]:
        g: dict[int, list[int]] = defaultdict(list)
        for k in range(len(self.p)):
            g[self.find(k)].append(k)
        return list(g.values())


def _grid_cells(pg: _Page, hs: list[Seg], vs: list[Seg]) -> list[_Cell]:
    """Closed cells of one grid component: grid rectangles between consecutive lines, merged across uncovered
    edges; a region reaching the grid's outside through an uncovered edge is not a cell."""
    tol = pg.tol
    xs = _cluster_values([(s.p1[0] + s.p2[0]) / 2 for s in vs], tol)
    ys = _cluster_values([(s.p1[1] + s.p2[1]) / 2 for s in hs], tol)
    if len(xs) < 2 or len(ys) < 2:
        return []
    hcov: dict[int, list[tuple[float, float]]] = defaultdict(list)
    vcov: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for s in hs:
        hcov[min(range(len(ys)), key=lambda k: abs(ys[k] - s.p1[1]))].append(tuple(sorted((s.p1[0], s.p2[0]))))  # type: ignore[arg-type]
    for s in vs:
        vcov[min(range(len(xs)), key=lambda k: abs(xs[k] - s.p1[0]))].append(tuple(sorted((s.p1[1], s.p2[1]))))  # type: ignore[arg-type]
    nx, ny = len(xs) - 1, len(ys) - 1

    def h_edge(i: int, j: int) -> bool:
        return _covered(hcov[j], xs[i], xs[i + 1], tol)

    def v_edge(i: int, j: int) -> bool:
        return _covered(vcov[i], ys[j], ys[j + 1], tol)

    uf = _UF(nx * ny)
    open_ = [False] * (nx * ny)
    for j in range(ny):
        for i in range(nx):
            k = j * nx + i
            if (i == 0 and not v_edge(0, j)) or (i == nx - 1 and not v_edge(nx, j)) \
                    or (j == 0 and not h_edge(i, 0)) or (j == ny - 1 and not h_edge(i, ny)):
                open_[k] = True
            if i + 1 < nx and not v_edge(i + 1, j):
                uf.join(k, k + 1)
            if j + 1 < ny and not h_edge(i, j + 1):
                uf.join(k, k + nx)
    cells = []
    for ks in uf.groups():
        if not any(open_[k] for k in ks):
            cells.append(_Cell(_bbox_union([(xs[k % nx], ys[k // nx], xs[k % nx + 1], ys[k // nx + 1]) for k in ks])))
    return cells


def _axis_components(pg: _Page, exclude: set[str]) -> list[tuple[list[Seg], list[Seg]]]:
    tol = pg.tol
    segs = [s for s in pg.segs("continuous") if s.id not in exclude]
    hs = [s for s in segs if abs(s.p1[1] - s.p2[1]) <= tol]
    vs = [s for s in segs if abs(s.p1[0] - s.p2[0]) <= tol]
    items = hs + vs
    boxes = [_bbox([s.p1, s.p2]) for s in items]
    uf = _UF(len(items))
    order = sorted(range(len(items)), key=lambda k: boxes[k][0])
    for ai, a in enumerate(order):
        for b in order[ai + 1:]:
            if boxes[b][0] > boxes[a][2] + tol:
                break
            if boxes[b][1] <= boxes[a][3] + tol and boxes[a][1] <= boxes[b][3] + tol:
                uf.join(a, b)
    out = []
    for g in uf.groups():
        h = [items[k] for k in g if k < len(hs)]
        v = [items[k] for k in g if k >= len(hs)]
        if len(h) >= 2 and len(v) >= 2:
            out.append((h, v))
    return out


def _label_field(text: str, vocab: dict[str, tuple[str, ...]]) -> tuple[str, str] | None:
    """(field, inline value) when the text is a label of the vocabulary (``比例``, ``SCALE: 1:2``)."""
    t = text.strip()
    up = t.upper()
    for fld, words in vocab.items():
        for w in sorted(words, key=len, reverse=True):
            if up.rstrip(":：").strip() == w:
                return fld, ""
            if up.startswith(w) and len(t) > len(w) and t[len(w)] in " :：":
                return fld, t[len(w):].lstrip(" :：").strip()
    return None


def _on_cells(pg: _Page, s: Seg, cells: list[_Cell]) -> bool:
    """At least half of the segment lies on edges of these cells."""
    horizontal = abs(s.p1[1] - s.p2[1]) <= pg.tol
    lo, hi = sorted((s.p1[0], s.p2[0]) if horizontal else (s.p1[1], s.p2[1]))
    ivs = []
    for c in cells:
        b = c.bbox
        if horizontal and any(abs(s.p1[1] - y) <= pg.tol for y in (b[1], b[3])):
            ivs.append((max(lo, b[0]), min(hi, b[2])))
        elif not horizontal and any(abs(s.p1[0] - x) <= pg.tol for x in (b[0], b[2])):
            ivs.append((max(lo, b[1]), min(hi, b[3])))
    covered, end = 0.0, lo
    for a, b in sorted(ivs):
        if b > end:
            covered += b - max(a, end)
            end = b
    return covered >= 0.5 * s.length


def _cell_groups(pg: _Page, cells: list[_Cell]) -> list[list[_Cell]]:
    uf = _UF(len(cells))
    for i, a in enumerate(cells):
        for j in range(i + 1, len(cells)):
            x, y = a.bbox, cells[j].bbox
            touch_x = abs(x[2] - y[0]) <= pg.tol or abs(y[2] - x[0]) <= pg.tol
            touch_y = abs(x[3] - y[1]) <= pg.tol or abs(y[3] - x[1]) <= pg.tol
            if (touch_x and min(x[3], y[3]) - max(x[1], y[1]) > pg.tol) or \
                    (touch_y and min(x[2], y[2]) - max(x[0], y[0]) > pg.tol):
                uf.join(i, j)
    return [[cells[k] for k in g] for g in uf.groups()]


def _fragments(r: TextRun, cells: list[_Cell]) -> list[tuple[_Cell, _Frag]]:
    """Where a run lies in a table: one cell for the whole run, or — when its characters fall into several cells (a PDF
    writer joins the texts of adjacent cells on one baseline into one run) — one fragment per cell. A run reaching
    outside the cells stays whole, in the cell holding its centre."""

    def at(p: P2) -> _Cell | None:
        inside = [c for c in cells if c.bbox[0] <= p[0] <= c.bbox[2] and c.bbox[1] <= p[1] <= c.bbox[3]]
        return min(inside, key=lambda c: (c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1])) if inside else None

    whole = at(_center(r.bbox))
    parts: list[tuple[_Cell | None, list[Any]]] = []
    for ch in r.chars:
        c = at(_center(ch.bbox)) if ch.c.strip() else (parts[-1][0] if parts else None)
        if parts and parts[-1][0] is c:
            parts[-1][1].append(ch)
        else:
            parts.append((c, [ch]))
    if len(parts) <= 1 or any(c is None for c, _ in parts):
        return [(whole, _Frag(r, r.text, list(r.chars), r.bbox))] if whole is not None else []
    out = []
    for c, chs in parts:
        ink = [ch for ch in chs if ch.c.strip()]
        if c is not None and ink:
            out.append((c, _Frag(r, "".join(ch.c for ch in chs).strip(), chs, _bbox_union(ch.bbox for ch in ink))))
    return out


def _rows(pg: _Page, cells: list[_Cell]) -> list[list[_Cell]]:
    """Cells by row band (same bottom and top), top row first, each row left to right."""
    rows: dict[tuple[int, int], list[_Cell]] = defaultdict(list)
    for c in cells:
        rows[(round(c.bbox[1] / pg.tol), round(c.bbox[3] / pg.tol))].append(c)
    return [sorted(rows[k], key=lambda c: c.bbox[0]) for k in sorted(rows, key=lambda k: -k[0])]


def _inner_prims(pg: _Page, box: BBox, exclude: set[str]) -> list[Any]:
    return [p for p in pg.ir.primitives() if not isinstance(p, TextRun) and pg.free(p.id) and p.id not in exclude
            and _inside(_prim_bbox(p), box, -pg.tol)]


def _modifier_circles(pg: _Page, cell: _Cell) -> list[ArcP]:
    h = cell.bbox[3] - cell.bbox[1]
    return [a for a in pg.arcs() if a.full and a.radius <= h / 2 and _inside(_prim_bbox(a), cell.bbox, pg.tol)]


def _frame_cell_text(pg: _Page, cell: _Cell) -> tuple[str, list[ArcP]]:
    """A frame cell's text with circled modifiers: a letter inside a small circle of the cell is that letter circled
    (``Ⓜ``). Returns the text and the circles used."""
    circles = _modifier_circles(pg, cell)
    used: dict[str, ArcP] = {}
    parts = []
    for f in sorted(cell.frags, key=lambda f: f.bbox[0]):
        if not f.chars or not circles:
            parts.append(f.text)
            continue
        out = []
        for ch in f.chars:
            ring = next((a for a in circles if ch.c in _CIRCLED and _dist(_center(ch.bbox), a.center) <= a.radius), None)
            if ring is not None:
                used[ring.id] = ring
            out.append(_CIRCLED[ch.c] if ring is not None else ch.c)
        parts.append("".join(out).strip())
    return " ".join(p for p in parts if p), list(used.values())


def _classify_table(pg: _Page, group: list[_Cell]) -> list[tuple[str, list[_Cell]]]:
    labels = sum(1 for c in group if c.text and (_label_field(c.text, TITLE_LABELS) or _label_field(c.text, BOM_LABELS)))
    box = _bbox_union(c.bbox for c in group)
    corner = pg.border is not None and abs(box[2] - pg.border[2]) <= pg.tol and abs(box[1] - pg.border[1]) <= pg.tol
    if labels >= 2 or (corner and len(group) >= 2):  # ISO 7200: the title block sits in the lower-right corner
        return [("title_bom", group)]
    rows = _rows(pg, group)
    if all(_frame_row(pg, row) for row in rows):  # a frame, or a stack of frames (one tolerance each)
        return [("fcf", row) for row in rows]
    if len(group) == 1 and len(group[0].runs) == 1:
        c = group[0]
        w, h = c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1]
        t = c.runs[0].text.strip()
        if h <= FCF_MAX_ROW_H * pg.h:
            if len(t) == 1 and t.isupper() and 2 / 3 <= w / h <= 3 / 2:
                return [("datum_box", group)]
            if parse_annotation(t).kind == "dimension":
                return [("boxed", group)]
    return [("table", group)]


def _frame_row(pg: _Page, row: list[_Cell]) -> bool:
    """One row of a feature control frame: ≥ 2 cells, at most 3 h high, a symbol cell (a glyph or drawn strokes)
    and a tolerance cell whose value reads."""
    if len(row) < 2 or row[0].bbox[3] - row[0].bbox[1] > FCF_MAX_ROW_H * pg.h:
        return False
    if not row[0].frags and not _inner_prims(pg, row[0].bbox, set()):
        return False
    text, _ = _frame_cell_text(pg, row[1])
    return bool(text) and parse_annotation(["position", text]).fields.get("value") is not None


def _tables(pg: _Page, exclude: set[str]) -> list[_Cell]:
    """Detect and read tables; returns the datum-box candidates (a box becomes a datum symbol with its stem and
    triangle)."""
    page_area = pg.W * pg.H
    datum_boxes: list[_Cell] = []
    for hs, vs in _axis_components(pg, exclude):
        cells = [c for c in _grid_cells(pg, hs, vs)
                 if (c.bbox[2] - c.bbox[0]) * (c.bbox[3] - c.bbox[1]) <= CELL_MAX_AREA_REL * page_area]
        if not cells:
            continue
        for r in pg.ir.texts:
            if pg.free(r.id):
                for c, frag in _fragments(r, cells):
                    c.frags.append(frag)
        for group in _cell_groups(pg, cells):
            group_box = _bbox_union(c.bbox for c in group)
            for kind, part in _classify_table(pg, group):
                seg_ids = [s.id for s in hs + vs if _on_cells(pg, s, part)]
                if kind == "title_bom":
                    for sid in seg_ids:
                        pg.role[sid] = "title"
                    _read_title_bom(pg, part)
                elif kind == "fcf":
                    _frame(pg, part, seg_ids, group_box)
                elif kind == "datum_box":
                    part[0].segs = seg_ids
                    datum_boxes.append(part[0])
                elif kind == "boxed":
                    pg.boxed.update(r.id for r in part[0].runs)
                    for sid in seg_ids:
                        pg.role[sid] = "annotation"
    for sid in pg.frame_ids:
        pg.role.setdefault(sid, "frame")
    return datum_boxes


def _frame(pg: _Page, row: list[_Cell], seg_ids: list[str], group_box: BBox) -> None:
    """One feature control frame: cells left to right (symbol, tolerance, datums), circled modifiers read from their
    circles, a symbol drawn as strokes read by its shape (:func:`_gdt_symbol`); unknown strokes stay unsupported."""
    texts, rings = [], []
    for c in row:
        t, used = _frame_cell_text(pg, c)
        texts.append(t)
        rings += used
    ann = _Ann(kind="fcf", prims=seg_ids + [a.id for a in rings],
               runs=list({r.id: r for c in row for r in c.runs}.values()),
               geo={"frame": _bbox_union(c.bbox for c in row), "group": group_box, "cells": texts})
    if not row[0].frags:
        inner = _inner_prims(pg, row[0].bbox, set(ann.prims))
        symbol = _gdt_symbol(pg, row[0].bbox, inner)
        ann.prims += [p.id for p in inner]
        if symbol is not None:
            texts[0] = symbol
            ann.geo["symbol_strokes"] = True
        elif inner:
            ann.unsupported.append("gdt_symbol_drawn_as_geometry")
    pg.claim(ann)


def _gdt_symbol(pg: _Page, box: BBox, prims: list[Any]) -> str | None:
    """The ISO 1101 characteristic symbol drawn as strokes in a frame's symbol cell (a font-less PDF draws them as
    paths), by its parts — circles, straight strokes by direction, open arcs, arrowheads — and how they meet. Only the
    exact part lists of the standard shapes count; anything else is None (kept unsupported)."""
    if any(isinstance(p, CurveP | TextRun) for p in prims):
        return None
    H = box[3] - box[1]
    near = 0.1 * H  # construction tolerance of a symbol drawn in a 2 h cell
    segs = [p for p in prims if isinstance(p, Seg)]
    circles = [p for p in prims if isinstance(p, ArcP) and p.full]
    arcs = [p for p in prims if isinstance(p, ArcP) and not p.full]
    heads = [p for p in prims if isinstance(p, Arrow | FilledP)]
    slack = math.radians(3.0)

    def ang(s: Seg) -> float:
        return math.atan2(s.p2[1] - s.p1[1], s.p2[0] - s.p1[0]) % math.pi

    hor = [s for s in segs if min(ang(s), math.pi - ang(s)) <= slack]
    ver = [s for s in segs if abs(ang(s) - math.pi / 2) <= slack]
    sl = [s for s in segs if s not in hor and s not in ver]
    counts = (len(circles), len(arcs), len(hor), len(ver), len(sl), len(heads))

    def parallel(a: Seg, b: Seg) -> bool:
        return abs(ang(a) - ang(b)) <= slack

    def mid(s: Seg) -> P2:
        return _mid(s.p1, s.p2)

    if counts == (1, 0, 1, 1, 0, 0):
        c = circles[0]
        if all(_dist(mid(s), c.center) <= near and s.length > 2 * c.radius for s in (hor[0], ver[0])):
            return "position"
    elif counts == (2, 0, 0, 0, 0, 0) and _dist(circles[0].center, circles[1].center) <= near:
        return "concentricity"
    elif counts == (1, 0, 0, 0, 0, 0):
        return "circularity"
    elif counts == (1, 0, 0, 0, 2, 0) and parallel(*sl):
        return "cylindricity"
    elif counts == (0, 0, 1, 0, 0, 0):
        return "straightness"
    elif counts == (0, 0, 2, 0, 2, 0) and parallel(*sl):
        return "flatness"
    elif counts == (0, 0, 0, 0, 2, 0) and parallel(*sl):
        return "parallelism"
    elif counts == (0, 0, 1, 1, 0, 0):
        h, v = hor[0], ver[0]
        foot = min((v.p1, v.p2), key=lambda p: p[1])
        if _seg_dist(foot, h.p1, h.p2) <= near and abs(foot[0] - mid(h)[0]) <= near:
            return "perpendicularity"
    elif counts == (0, 0, 1, 0, 1, 0):
        if min(_dist(p, q) for p in (hor[0].p1, hor[0].p2) for q in (sl[0].p1, sl[0].p2)) <= near:
            return "angularity"
    elif counts == (0, 0, 3, 0, 0, 0):
        ordered = sorted(hor, key=lambda s: mid(s)[1])
        if ordered[1].length > max(ordered[0].length, ordered[2].length):
            return "symmetry"
    elif counts[:5] in ((0, 0, 0, 0, 1), (0, 0, 1, 0, 2)) and counts[5] >= 1:
        ends = [p for s in sl for p in (s.p1, s.p2)]
        tips = [p.tip if isinstance(p, Arrow) else max(p.points, key=lambda q: q[1]) for p in heads]
        if all(min(_dist(t, e) for e in ends) <= 3 * near for t in tips):
            return "circular_runout" if counts[2] == 0 else "total_runout"
    elif counts[:5] in ((0, 1, 0, 0, 0), (0, 1, 1, 0, 0)) and counts[5] == 0:
        a = arcs[0]
        if abs((a.end_deg - a.start_deg) % 360.0 - 180.0) <= 5.0:
            return "profile_line" if counts[2] == 0 else "profile_surface"
    return None


def _read_title_bom(pg: _Page, group: list[_Cell]) -> None:
    rows = _rows(pg, group)
    bom_cells = _read_bom(pg, rows)
    _read_title(pg, [c for c in group if id(c) not in bom_cells])


def _read_bom(pg: _Page, rows: list[list[_Cell]]) -> set[int]:
    """The parts list (ISO 7573): a band of equal rows (same columns, same height, ≥ 3 columns) with a header row of
    column labels — or, when no header label reads, the only such band without title labels, whose header is the
    row next to the title block. One field per row ``{header, cells}``; unread column labels leave the row for
    review. Returns the ids of the cells it used."""

    def cols(row: list[_Cell]) -> list[tuple[float, float]]:
        return [(c.bbox[0], c.bbox[2]) for c in row]

    def same(a: list[_Cell], b: list[_Cell]) -> bool:
        return len(a) == len(b) and all(abs(x[0] - y[0]) <= pg.tol and abs(x[1] - y[1]) <= pg.tol
                                        for x, y in zip(cols(a), cols(b), strict=True)) \
            and abs((a[0].bbox[3] - a[0].bbox[1]) - (b[0].bbox[3] - b[0].bbox[1])) <= pg.tol

    bands: list[list[int]] = []
    for k, row in enumerate(rows):
        if bands and same(rows[bands[-1][-1]], row):
            bands[-1].append(k)
        else:
            bands.append([k])
    labelled = [k for k, row in enumerate(rows)
                if sum(1 for c in row if c.text and _label_field(c.text, BOM_LABELS)) >= max(3, len(row) / 2)]
    header: int | None
    if labelled:
        header = labelled[0]
        band = next(b for b in bands if header in b)
    else:
        cands = [b for b in bands if len(b) >= 2 and len(rows[b[0]]) >= 3
                 and not any(c.text and _label_field(c.text, TITLE_LABELS) for k in b for c in rows[k])]
        if len(cands) != 1:
            return set()
        band = cands[0]
        others = [k for k in range(len(rows)) if k not in band]
        header = band[-1] if others and min(others) > band[-1] else band[0] if others and max(others) < band[0] else None
    keys = [(_label_field(c.text, BOM_LABELS) or (None,))[0] if c.text else None for c in rows[header]] \
        if header is not None else [None] * len(rows[band[0]])
    known = all(keys) and len(set(keys)) == len(keys)
    pg.bom_columns = list(keys) if known else []  # type: ignore[arg-type]
    used: set[int] = set()
    for k in band:
        row = rows[k]
        used.update(id(c) for c in row)
        cells = {(keys[i] if known else f"col{i + 1}"): c.text[:200] for i, c in enumerate(row) if c.text}
        filled = [c for c in row if c.runs]
        if not filled:
            continue
        ann = _Ann(kind="bom", runs=filled[0].runs, ctx=GrammarContext(role="bom"),
                   geo={"text": " | ".join(cells.values()), "row": {"header": k == header, "cells": cells},
                        "box": _bbox_union(c.bbox for c in row), "first_text": filled[0].text,
                        "row_runs": [r for c in filled for r in c.runs]})
        if not known:
            ann.parse_issues.append("bom_columns_unread")
        pg.claim(ann, "bom")
        for c in filled[1:]:  # each cell stays its own text in the drawing; the row's record covers them
            pg.claim(_Ann(kind="bom_cell", runs=c.runs, record=False, geo={"text": c.text}), "bom")
        if known and k != header:
            pg.bom.append(cells)
    return used


def _neighbour(pg: _Page, c: _Cell, o: _Cell) -> int | None:
    """0 when ``o`` is the cell right of ``c`` (sharing an edge), 1 when it is below it, else None."""
    if abs(o.bbox[0] - c.bbox[2]) <= pg.tol and min(o.bbox[3], c.bbox[3]) - max(o.bbox[1], c.bbox[1]) > pg.tol:
        return 0
    if abs(o.bbox[3] - c.bbox[1]) <= pg.tol and min(o.bbox[2], c.bbox[2]) - max(o.bbox[0], c.bbox[0]) > pg.tol:
        return 1
    return None


def _caption_split(c: _Cell) -> tuple[list[TextRun], list[TextRun]]:
    """(captions, values) of a title-block cell: a caption is lettered above the value in the same cell (ISO 7200), or
    smaller beside it."""
    runs = c.runs
    mid = (c.bbox[1] + c.bbox[3]) / 2
    above = [r for r in runs if _center(r.bbox)[1] > mid]
    below = [r for r in runs if _center(r.bbox)[1] <= mid]
    if above and below:
        return above, below
    tallest = max((r.height_mm for r in runs), default=0.0)
    small = [r for r in runs if r.height_mm <= CAPTION_H_REL * tallest]
    return small, [r for r in runs if r not in small]


def _read_title(pg: _Page, title_cells: list[_Cell]) -> None:
    """Title-block fields: a label (vocabulary) with its value inline or in the cell to its right, else below; a cell
    whose caption does not read keeps its value as a title field with an unknown key (a ratio there is the sheet
    scale: its place says so)."""
    done: set[int] = set()

    def caption(r: TextRun) -> None:  # a read label is the table's structure; an unread one is text to review
        pg.claim(_Ann(kind="title", runs=[r], ctx=GrammarContext(role="title"), record=not r.exact), "title")

    def value(runs: list[TextRun], text: str, fld: str | None) -> None:
        ann = _Ann(kind="scale" if fld == "scale" else "title", runs=runs, ctx=GrammarContext(role="title", field=fld),
                   geo={"title_field": fld, "text": text})
        if fld is None:
            ann.parse_issues.append("title_key_unread")
        else:
            pg.title_block[fld] = text[:200]
        pg.claim(ann, "title")

    for c in title_cells:
        lab = _label_field(c.text, TITLE_LABELS) if c.text else None
        if lab is None:
            continue
        fld, inline = lab
        value_cell = c if inline else None
        if value_cell is None:
            cand = [(side, _bbox_gap(o.bbox, c.bbox), i) for i, o in enumerate(title_cells)
                    if o is not c and (side := _neighbour(pg, c, o)) is not None
                    and o.text and not _label_field(o.text, TITLE_LABELS)]
            if cand:
                value_cell = title_cells[min(cand)[2]]
        done.add(id(c))
        if value_cell is not c:
            for r in c.runs:
                caption(r)
        if value_cell is None or any(not pg.free(r.id) for r in value_cell.runs):
            continue
        done.add(id(value_cell))
        value(list(value_cell.runs), inline or value_cell.text, fld)
    for c in title_cells:  # cells without a label that reads
        if id(c) in done or not c.runs:
            continue
        captions, values = _caption_split(c)
        for r in captions:
            if pg.free(r.id):
                caption(r)
        values = [r for r in values if pg.free(r.id)]
        if values:
            text = " ".join(r.text for r in sorted(values, key=lambda r: (-r.bbox[3], r.bbox[0])))
            p = parse_annotation(text, context=GrammarContext(role="title"))
            value(values, text, "scale" if p.kind == "scale" and p.complete else None)


# --------------------------------------------------------------------------- #
# 3. annotation structures
# --------------------------------------------------------------------------- #


def _structures(pg: _Page) -> None:
    pool = pg.segs("continuous", thin_only=True)
    arrows = [a for a in pg.ir.arrows if pg.free(a.id)]
    shafts = {a.id: _shafts(pg, a, pool) for a in arrows}
    paired: set[str] = set()
    for arc in [x for x in pg.arcs() if not x.full]:  # angular: two arrows tangent to one arc
        on = [a for a in arrows if a.id not in paired and pg.on_circle(a.tip, arc)
              and abs(_dot(a.direction, _unit(_sub(a.tip, arc.center)))) <= pg.ang_tol(a.size_mm, arc.radius)]
        if len(on) == 2:
            paired.update(a.id for a in on)
            _angular(pg, arc, on[0], on[1], pool)
    best: dict[str, tuple[float, Arrow]] = {}
    free_arrows = [a for a in arrows if a.id not in paired]
    for i, a in enumerate(free_arrows):  # linear pairs: collinear, opposite, with shafts, mutually nearest
        for b in free_arrows[i + 1:]:
            if _dot(a.direction, b.direction) > -1.0 + pg.ang_tol(a.size_mm, b.size_mm):
                continue
            v = _sub(b.tip, a.tip)
            L = _len(v)
            if L < min(a.size_mm, b.size_mm) or _line_dist(b.tip, a.tip, a.direction) > pg.tol:
                continue
            inside = _dot(a.direction, v) < 0 and _dot(b.direction, v) > 0
            outside = _dot(a.direction, v) > 0 and _dot(b.direction, v) < 0
            if not (inside or outside) or not shafts[a.id] or not shafts[b.id]:
                continue
            for x, y in ((a, b), (b, a)):
                if x.id not in best or L < best[x.id][0]:
                    best[x.id] = (L, y)
    for a in free_arrows:
        if a.id in paired or a.id not in best:
            continue
        b = best[a.id][1]
        if b.id in paired or best.get(b.id, (0.0, None))[1] is not a:
            continue
        paired.update((a.id, b.id))
        _dimension_line(pg, a, b, list({s.id: s for s in shafts[a.id] + shafts[b.id]}.values()), pool)
    for a in free_arrows:
        if a.id not in paired:
            _leader(pg, a, shafts[a.id], pool)


def _dimension_line(pg: _Page, a: Arrow, b: Arrow, lines: list[Seg], pool: list[Seg]) -> None:
    """A dimension line between two arrows. Across a circle / arc through its centre (both tips on it) it measures
    that circle when its text says so (:func:`_retype`); otherwise its extension lines are found and claimed here.
    Its features are bound once every structure of the page has been separated from the geometry (:func:`_bind`)."""
    ta, tb = a.tip, b.tip
    d, L = _unit(_sub(tb, ta)), _dist(ta, tb)
    ann = pg.claim(_Ann(kind="dimension", prims=[a.id, b.id] + [s.id for s in lines]))
    ann.geo.update(tips=(ta, tb), direction=d, line=(ta, tb), measured_paper=L, location=_mid(ta, tb))
    across = [c.id for c in pg.arcs() if pg.on_circle(ta, c) and pg.on_circle(tb, c)
              and _line_dist(c.center, ta, d) <= pg.tol + c.fit_error_mm]
    if across:
        ann.geo.update(dimtype="diameter", across=across, circle=across[0], ext=[None, None])
        return
    exts: list[Seg | None] = []
    for tip in (ta, tb):
        found = _extension(pg, tip, d, pool)
        for seg in found:
            if pg.style[seg.id] == "continuous":  # may be shared by baseline / chain dimensions
                pg.ext_ids.add(seg.id)
                pg.role[seg.id] = "annotation"
                if seg.id not in ann.prims:
                    ann.prims.append(seg.id)
        exts.append(found[0] if found else None)
    ann.geo.update(dimtype="linear", ext=exts)


def _choose(code: str, cands: Iterable[tuple[float, Any, Any]], margin: float) -> tuple[Any, gate.Choice]:
    """The cheapest of real candidates ``(cost, identity, item)`` and the choice it rests on (R2-32): the runner-up is
    the cheapest candidate of another identity (one feature found twice is one candidate); the gate decides whether it
    loses by more than ``margin``."""
    best: dict[Any, tuple[float, Any]] = {}
    for cost, key, item in cands:
        if key not in best or cost < best[key][0]:
            best[key] = (cost, item)
    ranked = sorted(best.values(), key=lambda c: c[0])
    if not ranked:
        return None, gate.Choice(code, None)
    return ranked[0][1], gate.Choice(code, ranked[0][0], ranked[1][0] if len(ranked) > 1 else None, margin)


def _bind_linear(pg: _Page, ann: _Ann) -> None:
    """The features at a linear / aligned dimension's extension-line origins (or at its tips), each chosen among the
    candidates there, and from them the dimension's definition points, type and angle."""
    (ta, tb), d, L = ann.geo["tips"], ann.geo["direction"], ann.geo["measured_paper"]
    ends: list[P2] = []
    for tip, seg in zip((ta, tb), ann.geo["ext"], strict=True):
        if seg is None:
            f, choice = _feature_at_tip(pg, tip, d)
            origin = tip
        else:
            f, origin, choice = _ext_feature(pg, tip, seg)
        ann.features.append(f)
        ann.choices.append(choice)
        ends.append(f.point if f else origin)
    p1, p2 = ends
    ang = _deg(d) % 180.0
    if abs(math.sin(math.radians(ang))) <= pg.ang_tol(L):
        dimtype, angle = "linear", 0.0
    elif abs(math.cos(math.radians(ang))) <= pg.ang_tol(L):
        dimtype, angle = "linear", 90.0
    elif _dist(p1, p2) > pg.tol and abs(_cross(_unit(_sub(p2, p1)), d)) <= pg.ang_tol(L, _dist(p1, p2)):
        dimtype, angle = "aligned", ang
    else:
        dimtype, angle = "linear", ang
    if all(ann.features) and abs(abs(_dot(_sub(p2, p1), d)) - L) > 2 * pg.tol:
        ann.binding_issues.append("inconsistent")
    ann.geo.update(dimtype=dimtype, p1=p1, p2=p2, angle=angle)


def _bind_circle(pg: _Page, ann: _Ann) -> None:
    """A diameter / radius measures one circle / arc: the one a leader's tip touches (any other surface there is a
    rival), or the one its dimension line crosses through the centre."""
    if "tip" in ann.geo:
        f, choice = _choose("leader_target", _surfaces(pg, ann.geo["tip"]), pg.tol)
    else:
        f, choice = _choose("measured_circle", [(0.0, cid, _Feature(cid, "circle" if pg.prims[cid].full else "arc",
                                                                     pg.prims[cid].center))
                                                for cid in ann.geo["across"]], pg.tol)
        c = pg.prims[ann.geo["circle"]]
        if abs(ann.geo["measured_paper"] - 2 * c.radius) > 2 * (pg.tol + c.fit_error_mm):
            ann.binding_issues.append("inconsistent")
    ann.features, ann.choices = [f], [*ann.choices, choice]


def _dangling(pg: _Page, s: Seg) -> bool:
    """A segment with a free end (no other line at an angle, or arc, there). Edges of an outline are joined at both
    ends; an extension line passes its dimension line and stops in the open. Collinear overlaps are not joins."""
    sd = _dir(s)
    for p in (s.p1, s.p2):
        joined = any(o.id != s.id and _seg_dist(p, o.p1, o.p2) <= pg.tol and not pg.parallel(_dir(o), o.length, sd, s.length)
                     for o in pg.near(p) if pg.role.get(o.id) not in ("annotation", "glyph") or o.id in pg.ext_ids)
        if not joined and not any(abs(_dist(p, a.center) - a.radius) <= pg.tol + a.fit_error_mm for a in pg.ir.arcs
                                  if pg.role.get(a.id) != "glyph"):
            return True
    return False


def _extension(pg: _Page, tip: P2, d: P2, pool: list[Seg]) -> list[Seg]:
    """The extension line at a dimension-line tip: perpendicular to the dimension line with the tip on it and a free
    end (an outline edge through the tip is a feature, not an extension line; baseline dimensions share one).
    Continuous lines first, then centre lines; among them the one with an end nearest the tip (the overshoot) comes
    first, followed by every other continuous line there — all lie on one line through the tip: the same extension
    line, drawn once by each chained dimension (never an object edge)."""
    cands: list[tuple[tuple[int, float], Seg]] = []
    for s in pool + pg.segs("center"):
        sd = _dir(s)
        if not pg.perpendicular(sd, s.length, d, s.length) or _line_dist(tip, s.p1, sd) > pg.tol:
            continue
        t1, t2 = _dot(_sub(s.p1, tip), sd), _dot(_sub(s.p2, tip), sd)
        if min(t1, t2) > pg.tol or max(t1, t2) < -pg.tol:
            continue  # the tip is not on this segment
        continuous = pg.style[s.id] == "continuous"
        if continuous and s.id not in pg.ext_ids and not _dangling(pg, s):
            continue
        cands.append(((0 if continuous else 1, min(abs(t1), abs(t2))), s))
    if not cands:
        return []
    cands.sort(key=lambda c: c[0])
    best = cands[0][1]
    return [best] + ([s for _, s in cands[1:] if pg.style[s.id] == "continuous"]
                     if pg.style[best.id] == "continuous" else [])


def _face_reach(pg: _Page, e: Seg, fillets: Callable[[P2], list[tuple[P2, P2]]]) -> tuple[float, float]:
    """How far the face of edge ``e`` reaches beyond its p1 / p2 end: to its virtual sharp corner, where the extension
    line of a filleted or chamfered face starts (R2-10). A corner piece joined at the end (a fillet arc, a chamfer
    segment) turns to the next face; the corner is where ``e``'s line meets that face's line (the tangent at the arc's
    far end, the edge joined at the chamfer's far end), no farther from the end than the piece is long. 0 at a sharp
    corner. ``fillets(p)``: (far end, tangent there) of each arc with an end at ``p``."""
    u, out = _dir(e), []
    for p, w in ((e.p1, _mul(u, -1.0)), (e.p2, u)):
        turns = fillets(p)  # (the corner piece's far end, the next face's direction there)
        for c in _joined(pg, p, e):
            if not pg.parallel(_dir(c), c.length, u, e.length):
                q = c.p2 if _dist(c.p1, p) <= pg.tol else c.p1
                turns += [(q, _dir(f)) for f in _joined(pg, q, c)
                          if f.id != e.id and not pg.parallel(_dir(f), f.length, _dir(c), c.length)]
        reach = 0.0
        for q, fd in turns:
            if abs(den := _cross(w, fd)) > 1e-9 and pg.tol < (t := _cross(_sub(q, p), fd) / den) <= _dist(p, q) + pg.tol:
                reach = max(reach, t)
        out.append(reach)
    return out[0], out[1]


def _joined(pg: _Page, p: P2, s: Seg) -> list[Seg]:
    """The object segments other than ``s`` with an end at ``p``."""
    return [o for o in pg.near(p) if o.id != s.id and pg.free(o.id) and pg.style[o.id] in ("continuous", "hidden")
            and min(_dist(o.p1, p), _dist(o.p2, p)) <= pg.tol]


def _continued(pg: _Page, s: Seg, edges: Iterable[tuple[Seg, tuple[float, float]]]) -> list[tuple[float, str]]:
    """The edges a line continues: collinear with it and beyond its face's end (never along the edge), the near ends
    at most ``EXT_GAP_H`` h apart measured from the face's virtual corner (``edges``: each with its
    :func:`_face_reach`), as (gap, edge id), nearest first."""
    reach = EXT_GAP_H * pg.h + pg.tol
    sd, out = _dir(s), []
    for e, (r1, r2) in edges:
        ed = _dir(e)
        if e.id == s.id or _line_dist(s.p1, e.p1, ed) > pg.tol or _line_dist(s.p2, e.p1, ed) > pg.tol \
                or not pg.parallel(ed, e.length, sd, s.length):
            continue
        b1, b2 = sorted((_dot(_sub(s.p1, e.p1), ed), _dot(_sub(s.p2, e.p1), ed)))
        gap = b1 - e.length - r2 if b1 >= e.length - pg.tol else -b2 - r1 if b2 <= pg.tol else None
        if gap is not None and gap <= reach:
            out.append((max(gap, 0.0), e.id))
    return sorted(out)


def _extensions(pg: _Page) -> None:
    """Every extension line of the page and the edges it continues — one classifier for every structure, not only
    dimension tips (R2-10). A thin continuous line with a free end that continues an outline edge (joined at both its
    ends) beyond a gap of at most ``EXT_GAP_H`` h from its face's corner is that edge's extension line: an annotation
    line, never geometry. A datum, a roughness symbol or a leader standing on any extension line stands on the edge it
    continues (:func:`_surfaces`). Edges are looked up by their faces' corners (the near ends lie within the reach)."""
    cell = EXT_GAP_H * pg.h + pg.tol
    def key(p: P2) -> tuple[int, int]:
        return math.floor(p[0] / cell), math.floor(p[1] / cell)

    arc_ends: dict[tuple[int, int], list[tuple[P2, P2, P2, float]]] = defaultdict(list)  # (end, far end, tangent, tol)
    for a in pg.arcs():
        ends = [_add(a.center, (a.radius * math.cos(math.radians(t)), a.radius * math.sin(math.radians(t))))
                for t in (a.start_deg, a.end_deg)]
        for p0, q in ((ends, ends[::-1]) if not a.full else ()):
            arc_ends[key(p0)].append((p0, q, (q[1] - a.center[1], a.center[0] - q[0]), pg.tol + a.fit_error_mm))

    def fillets(p: P2) -> list[tuple[P2, P2]]:
        k = key(p)
        return [(q, t) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for p0, q, t, tol in arc_ends.get((k[0] + dx, k[1] + dy), [])
                if _dist(p0, p) <= tol]

    grid: dict[tuple[int, int], list[tuple[Seg, tuple[float, float]]]] = defaultdict(list)
    for e in pg.object_segs():
        r = _face_reach(pg, e, fillets)
        for p in (_add(e.p1, _mul(_dir(e), -r[0])), _add(e.p2, _mul(_dir(e), r[1]))):
            grid[key(p)].append((e, r))
    outline: dict[str, bool] = {}  # edge id → joined at both ends (memo of _dangling)

    def continued(s: Seg) -> list[tuple[float, str]]:
        near = {e.id: (e, r) for p in (s.p1, s.p2) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                for e, r in grid.get((key(p)[0] + dx, key(p)[1] + dy), [])}
        out = []
        for gap, eid in _continued(pg, s, near.values()):
            if eid not in outline:
                outline[eid] = not _dangling(pg, pg.prims[eid])
            if outline[eid]:
                out.append((gap, eid))
        return out

    for s in pg.segs("continuous", thin_only=True):
        if continued(s) and _dangling(pg, s):
            pg.ext_ids.add(s.id)
            pg.role[s.id] = "annotation"
    for sid in pg.ext_ids:
        pg.extends[sid] = continued(pg.prims[sid])


def _surfaces(pg: _Page, p: P2, along: tuple[P2, float] | None = None) -> list[tuple[float, str, _Feature]]:
    """What a point touches, as candidates ``(distance, feature id, feature)``: circles / arcs through it, object
    edges through it, and the edge an extension line through it continues (at the extension line's gap). ``along``
    (direction, length measured): only straight surfaces in that direction (a symbol standing on a surface)."""
    out: list[tuple[float, str, _Feature]] = []
    if along is None:
        out += [(abs(_dist(p, x.center) - x.radius), x.id, _Feature(x.id, "circle" if x.full else "arc", _on(x, p)))
                for x in pg.arcs() if pg.on_circle(p, x)]

    def lies(s: Seg) -> bool:
        return _seg_dist(p, s.p1, s.p2) <= pg.tol and (along is None or pg.parallel(_dir(s), s.length, *along))

    out += [(_seg_dist(p, s.p1, s.p2), s.id, _Feature(s.id, "edge", _on(s, p))) for s in pg.object_segs()
            if lies(s) and not (pg.thick.get(s.id) is False and _dangling(pg, s))]  # a thin free-ended line: no surface
    for sid in pg.ext_ids:
        if lies(x := pg.prims[sid]):
            out += [(_seg_dist(p, x.p1, x.p2) + gap, eid, _Feature(eid, "edge", _on(pg.prims[eid], p)))
                    for gap, eid in pg.extends.get(sid, [])]
    return out


def _on(g: Seg | ArcP, p: P2) -> P2:
    """Where a point that touches ``g`` (within the page tolerance) meets it: the foot on a segment's line (an edge
    reached along its extension line too), the nearest point of a circle / arc. A feature found by touch carries this
    point, so what is bound there — a dimension's definition point, a symbol's anchor or leader arrow — lies on the
    geometry, not where its ink was read: on a raster page a thin line's end that meets a thick outline is found where
    the two inks part, about half the outline's width off its centre line."""
    if isinstance(g, ArcP):
        u = _unit(_sub(p, g.center))
        return _add(g.center, _mul(u, g.radius)) if u != (0.0, 0.0) else p
    u = _dir(g)
    return _add(g.p1, _mul(u, _dot(_sub(p, g.p1), u)))


def _ext_feature(pg: _Page, tip: P2, seg: Seg) -> tuple[_Feature | None, P2, gate.Choice]:
    """The feature an extension line comes from, searched from the tip toward each end of the line (continued by
    collinear centre lines): every feature at either origin is a candidate, ranked by its distance from that origin
    (:func:`_origin_candidates`). The line has one origin: the end that does not overshoot a dimension line — the one
    farther past the last dimension tip on its side (a line shared by baseline dimensions overshoots the outer one).
    A feature beyond the overshoot end never wins: it costs at least the best feature at the origin (a rival only),
    and alone it is no origin. Returns (feature, the line's feature-side end, the choice)."""
    sd = _dir(seg)
    t1, t2 = _dot(_sub(seg.p1, tip), sd), _dot(_sub(seg.p2, tip), sd)
    sides: dict[int, tuple[float, P2, list[tuple[float, int, _Feature, P2]]]] = {}  # ±1 → (reach, origin, candidates)
    for sign, along, t_end in ((1, sd, max(t1, t2)), (-1, _mul(sd, -1), -min(t1, t2))):
        if t_end <= pg.tol:
            continue
        for c in pg.segs("center"):  # a centre line continues the extension line toward its feature
            if c is seg or not pg.parallel(_dir(c), c.length, along, t_end) or _line_dist(c.p1, tip, along) > pg.tol:
                continue
            c1, c2 = _dot(_sub(c.p1, tip), along), _dot(_sub(c.p2, tip), along)
            if min(c1, c2) <= t_end + EXT_GAP_H * pg.h:
                t_end = max(t_end, c1, c2)
        origin = _add(tip, _mul(along, t_end))
        sides[sign] = (t_end, origin, [(cost, cls, f, origin) for cost, cls, f in _origin_candidates(pg, tip, along, t_end)])
    if not sides:
        return None, tip, gate.Choice("extension_origin", None)
    tips = [t for x in pg.anns if x.kind == "dimension" and "tips" in x.geo for q in x.geo["tips"]
            if _line_dist(q, tip, sd) <= pg.tol and min(t1, t2) - pg.tol <= (t := _dot(_sub(q, tip), sd)) <= max(t1, t2) + pg.tol]
    side = max(sides, key=lambda k: sides[k][0] - max([0.0, *(k * t for t in tips)]))  # farther past its last tip
    cands = sides[side][2]
    best = min((c[0] for c in cands), default=None)
    if best is not None:  # beyond the overshoot: a rival at best, never the origin
        cands += [(max(c[0], best), *c[1:]) for k, v in sides.items() if k != side for c in v[2]]
    # one location is one candidate (a corner: the collinear edge and its neighbour's end point; the edge is kept)
    kept: list[tuple[float, int, _Feature, P2]] = []
    for c in sorted(cands, key=lambda c: (c[0], c[1])):
        if all(_dist(c[2].point, k[2].point) > pg.tol for k in kept):
            kept.append(c)
    picked, choice = _choose("extension_origin", [(c[0], i, c) for i, c in enumerate(kept)], pg.tol)
    if picked is not None:
        return picked[2], picked[3], choice
    return None, sides[side][1], choice


def _origin_candidates(pg: _Page, tip: P2, along: P2, t_end: float) -> list[tuple[float, int, _Feature]]:
    """The features at an extension line's origin (its feature-side end at ``t_end`` from the tip), as
    ``(distance from the origin, class, feature)``: an object edge collinear with the line at or beyond the origin, a
    circle / arc centre the line stops short of or passes just past (a hole's centre line carries it there), an
    object end point near the origin — within ``EXT_GAP_H`` h. A feature the line runs past part-way (an edge it
    overlaps, a centre it crosses far from its end) is crossed, not its origin (R2-03)."""
    gap = EXT_GAP_H * pg.h + pg.tol
    out: list[tuple[float, int, _Feature]] = []
    for s in pg.object_segs():
        t1, t2 = _dot(_sub(s.p1, tip), along), _dot(_sub(s.p2, tip), along)
        if _line_dist(s.p1, tip, along) <= pg.tol and _line_dist(s.p2, tip, along) <= pg.tol:
            lo, hi = min(t1, t2), max(t1, t2)
            if hi > pg.tol and hi >= t_end - pg.tol and lo <= t_end + gap:
                end = s.p1 if abs(t1 - t_end) <= abs(t2 - t_end) else s.p2
                out.append((max(0.0, lo - t_end), 0, _Feature(s.id, "edge", end)))
            continue
        for p, sub, t in ((s.p1, "start", t1), (s.p2, "end", t2)):
            if _line_dist(p, tip, along) <= pg.tol and t >= -pg.tol and abs(t - t_end) <= gap:
                out.append((abs(t - t_end), 2, _Feature(s.id, sub, p)))
    for a in pg.arcs():
        t = _dot(_sub(a.center, tip), along)
        if _line_dist(a.center, tip, along) > pg.tol + a.fit_error_mm or t < -pg.tol:
            continue
        if t > t_end:
            cost = t - a.radius - t_end  # the line stops short of the circle
        elif t_end - t <= a.radius + gap:
            cost = 0.0  # carried through the centre to just past the circle
        else:
            continue
        if cost <= gap:
            out.append((max(0.0, cost), 1, _Feature(a.id, "center", a.center)))
    return out


def _feature_at_tip(pg: _Page, tip: P2, d: P2) -> tuple[_Feature | None, gate.Choice]:
    """No extension line: the surface the tip touches — a straight edge perpendicular to the dimension line (or the
    edge an extension line through the tip continues), which is what a linear dimension measures to; where no such
    edge is, an arc / circle the tip touches at its extreme along the line (its tangent perpendicular to it)."""
    cands = _surfaces(pg, tip, along=((-d[1], d[0]), 1.0))
    if not cands:
        cands = [(abs(_dist(tip, x.center) - x.radius), x.id,
                  _Feature(x.id, "circle" if x.full else "arc", _on(x, tip))) for x in pg.arcs() if pg.on_circle(tip, x)
                 and abs(_cross(_unit(_sub(tip, x.center)), d)) <= pg.ang_tol(x.radius)]
    return _choose("dimension_end", cands, pg.tol)


def _angular(pg: _Page, arc: ArcP, a: Arrow, b: Arrow, pool: list[Seg]) -> None:
    """Two arrows tangent to one arc: the angle between the rays from its centre through the tips. A thin line along a
    ray through its tip with a free end is the angle's extension line (never geometry, R2-01); each ray's edge is
    bound once every structure is separated (:func:`_bind_angular`)."""
    c = arc.center
    ann = pg.claim(_Ann(kind="dimension", prims=[arc.id, a.id, b.id]))
    for tip in (a.tip, b.tip):
        ray = _unit(_sub(tip, c))
        for s in pool:
            if pg.free(s.id) and _seg_dist(tip, s.p1, s.p2) <= pg.tol \
                    and pg.parallel(_dir(s), s.length, ray, _dist(tip, c)) and _dangling(pg, s):
                pg.ext_ids.add(s.id)
                pg.role[s.id] = "annotation"
                ann.prims.append(s.id)
    mid = arc.start_deg + ((arc.end_deg - arc.start_deg) % 360.0) / 2.0
    va, vb = _sub(a.tip, c), _sub(b.tip, c)
    ann.geo.update(dimtype="angular", center=c, p1=a.tip, p2=b.tip, location=_arc_point(arc, mid),
                   measured_deg=math.degrees(abs(math.atan2(_cross(va, vb), _dot(va, vb)))),
                   ray_lengths=(_len(va), _len(vb)), dim_arc=(c, arc.radius))


def _bind_angular(pg: _Page, ann: _Ann) -> None:
    """Each ray binds the object edge on its line, on either side of the vertex (an edge behind the vertex, continued
    by the angle's extension line, is the usual way to dimension a chamfer or a taper): candidates ranked by their
    distance from the vertex. No edge on the line: the ray is unbound (its extension line is never the edge)."""
    c = ann.geo["center"]
    for tip in (ann.geo["p1"], ann.geo["p2"]):
        ray, R = _unit(_sub(tip, c)), _dist(tip, c)
        f, choice = _choose("angular_ray_edges", [(_seg_dist(c, s.p1, s.p2), s.id, _Feature(s.id, "edge", tip))
                                            for s in pg.object_segs() if pg.parallel(_dir(s), s.length, ray, R)
                                            and _line_dist(s.p1, c, ray) <= pg.tol and _line_dist(s.p2, c, ray) <= pg.tol],
                            pg.tol)
        ann.features.append(f)
        ann.choices.append(choice)


def _leader(pg: _Page, a: Arrow, shafts: list[Seg], pool: list[Seg]) -> None:
    ann = _Ann(kind="leader", prims=[a.id])
    if shafts:
        first = min(shafts, key=lambda s: _seg_dist(a.tip, s.p1, s.p2))
        pts, used = [a.tip], [first.id]
        far = first.p2 if _dist(first.p1, a.tip) <= _dist(first.p2, a.tip) else first.p1
        pts.append(far)
        while True:  # follow segments joined end to end; stop at a branch or a free end
            nxt = [s for s in pool if s.id not in used and pg.free(s.id) and min(_dist(s.p1, far), _dist(s.p2, far)) <= pg.tol]
            if len(nxt) != 1:
                break
            used.append(nxt[0].id)
            far = nxt[0].p2 if _dist(nxt[0].p1, far) <= _dist(nxt[0].p2, far) else nxt[0].p1
            pts.append(far)
        ann.prims += used
    else:
        pts = [a.tip, _sub(a.tip, _mul(a.direction, a.size_mm))]
        ann.binding_issues.append("leader_without_line")
    ann.geo.update(points=pts, tip=a.tip)
    pg.claim(ann)


def _link_fcf_leaders(pg: _Page) -> None:
    """A leader whose free end touches a feature control frame (or the stack it belongs to) belongs to it."""
    for fcf in [a for a in pg.anns if a.kind == "fcf"]:
        box = fcf.geo["group"]
        leaders = [x for x in pg.anns if x.kind == "leader" and not x.runs
                   and _bbox_gap(_pt_box(x.geo["points"][-1]), box) <= pg.tol]
        if len(leaders) > 1:
            fcf.binding_issues.append("several_leaders_on_frame")
        for ld in leaders:
            pg.anns.remove(ld)
            fcf.prims += ld.prims
            fcf.geo.setdefault("leaders", []).append(ld.geo["points"])


def _datums(pg: _Page, boxes: list[_Cell]) -> None:
    """Datum feature symbols: box + stem + filled triangle. A datum box without its stem and triangle is still a datum
    letter (never a note, its lines never geometry), with no target."""
    tris = [f for f in pg.ir.filled if pg.free(f.id) and len(_dedup(f.points, pg.tol)) == 3]
    pool = pg.segs("continuous", thin_only=True)
    for box in boxes:
        found = None
        for s in pool:
            if s.id in box.segs:
                continue
            for near, far in ((s.p1, s.p2), (s.p2, s.p1)):
                if _bbox_gap(_pt_box(near), box.bbox) <= pg.tol and not _inside(_pt_box(far), box.bbox, pg.tol):
                    tri = next((t for t in tris if min(_dist(far, q) for q in t.points) <= pg.tol), None)
                    if tri is not None:
                        found = (s, far, tri)
        if found is None:
            ann = _Ann(kind="datum", prims=list(box.segs), runs=list(box.runs), ctx=GrammarContext(role="datum"),
                       geo={"box": box.bbox}, binding_issues=["datum_without_triangle"])
            pg.claim(ann)
            continue
        s, apex_pt, tri = found
        pts = _dedup(tri.points, pg.tol)
        apex = min(pts, key=lambda q: _dist(q, apex_pt))
        base = [q for q in pts if q is not apex]
        pg.claim(_Ann(kind="datum", prims=box.segs + [s.id, tri.id], runs=list(box.runs),
                      ctx=GrammarContext(role="datum"), geo={"box": box.bbox, "base": (base[0], base[1])}))


def _roughness(pg: _Page) -> None:
    """Roughness symbols: two thin legs from one root at 60° (long ≥ 1.5 × short, ≤ ``SYMBOL_MAX_H`` h)."""
    pool = pg.segs("continuous", thin_only=True)
    legs = [s for s in pool if s.length <= SYMBOL_MAX_H * pg.h]
    cell = max(pg.tol * 4, 1e-3)
    ends: dict[tuple[int, int], list[tuple[Seg, P2, P2]]] = defaultdict(list)
    for s in legs:
        for p, q in ((s.p1, s.p2), (s.p2, s.p1)):
            ends[(round(p[0] / cell), round(p[1] / cell))].append((s, p, q))
    seen: set[tuple[str, str]] = set()
    for (kx, ky), here in list(ends.items()):
        near = [e for dx in (-1, 0, 1) for dy in (-1, 0, 1) for e in ends.get((kx + dx, ky + dy), [])]
        for s1, v, e1 in here:
            for s2, w, e2 in near:
                key = tuple(sorted((s1.id, s2.id)))
                if s2 is s1 or key in seen or _dist(v, w) > pg.tol or not (pg.free(s1.id) and pg.free(s2.id)):
                    continue
                seen.add(key)  # type: ignore[arg-type]
                l1, l2 = _dist(e1, v), _dist(e2, w)
                ang = math.degrees(math.acos(max(-1.0, min(1.0, _dot(_unit(_sub(e1, v)), _unit(_sub(e2, w)))))))
                if abs(ang - ROUGHNESS_LEG_DEG) > ROUGHNESS_LEG_DRAFT_DEG + math.degrees(pg.ang_tol(l1, l2)):
                    continue
                (sh, ls), (lo, ll) = sorted(((e1, l1), (e2, l2)), key=lambda x: x[1])
                if ll < ROUGHNESS_MIN_LEG_RATIO * ls:
                    continue
                _roughness_symbol(pg, v, sh, lo, s1, s2, pool)


def _roughness_symbol(pg: _Page, v: P2, short_end: P2, long_end: P2, s1: Seg, s2: Seg, pool: list[Seg]) -> None:
    us, ul = _unit(_sub(short_end, v)), _unit(_sub(long_end, v))
    up = _unit(_add(us, ul))  # away from the surface
    surf = (up[1], -up[0])
    if _dot(surf, ul) < 0:
        surf = _mul(surf, -1)  # along the surface, toward the long leg
    ls = _dist(short_end, v)
    prims, process, all_around = [s1.id, s2.id], "any", False
    for s in pool:
        if s.id in prims or not pg.free(s.id) or not pg.parallel(_dir(s), s.length, surf, ls):
            continue
        if min(_dist(s.p1, short_end), _dist(s.p2, short_end)) <= pg.tol and \
                any(_seg_dist(p, v, long_end) <= pg.tol for p in (s.p1, s.p2)):
            process = "removal_required"  # the bar closing the V
            prims.append(s.id)
        elif min(_dist(s.p1, long_end), _dist(s.p2, long_end)) <= pg.tol:
            prims.append(s.id)  # the line the parameter text sits under
    for c in [x for x in pg.arcs() if x.full and x.radius <= ls]:
        err = pg.tol + c.fit_error_mm
        if abs(_line_dist(c.center, v, us) - c.radius) <= err and abs(_line_dist(c.center, v, ul) - c.radius) <= err \
                and _dot(_sub(c.center, v), up) > 0:
            process = "removal_prohibited"
            prims.append(c.id)
        elif abs(_dist(c.center, long_end) - c.radius) <= err:
            all_around = True
            prims.append(c.id)
    region = _bbox_union([_prim_bbox(pg.prims[p]) for p in prims])
    g = 1.5 * pg.h
    region = (region[0] - g, region[1] - g, region[2] + g, region[3] + g)
    runs = [r for r in pg.ir.texts if pg.free(r.id) and _inside(r.bbox, region, 0.0)]
    probe = GrammarContext(role="roughness")
    params = [r for r in runs if not parse_annotation(r.text, context=probe).errors]
    if not params and process == "any":
        return  # two thin lines at 60° with neither a parameter nor a process mark: not a symbol
    lay = next((r for r in runs if r not in params and r.text.strip() in _LAY_SYMBOLS), None)
    drawn = None if lay else _lay_strokes(pg, v, surf, up, _dot(_sub(long_end, v), surf) + g, _dot(_sub(short_end, v), up))
    top = _dot(_sub(long_end, v), up)
    method = [r for r in runs if r not in params and r is not lay and _dot(_sub(_center(r.bbox), v), up) > top]
    ann = _Ann(kind="roughness", prims=prims, runs=params[:1] + ([lay] if lay else []) + method)
    ann.ctx = GrammarContext(role="roughness", process=process, all_around=all_around,  # type: ignore[arg-type]
                             lay=lay.text.strip() if lay else drawn[0] if drawn else None,
                             method=" ".join(r.text for r in method) or None)
    if drawn:
        ann.prims += drawn[1]
        ann.geo["lay_strokes"] = True
    if len(params) > 1:
        ann.parse_issues.append("several_roughness_parameters")
        ann.runs += params[1:]
    if not params:
        ann.unsupported.append("roughness_symbol_without_parameter")
    ann.geo.update(root=v, up=up, surface=surf, leg=ls, mark=[short_end, v, long_end])
    for ld in [x for x in pg.anns if x.kind == "leader" and not x.runs]:  # a symbol on a leader's reference line
        pts = ld.geo["points"]
        if _seg_dist(v, pts[-2], pts[-1]) <= pg.tol:
            pg.anns.remove(ld)
            ann.prims += ld.prims
            ann.geo.setdefault("leaders", []).append(pts)
    pg.claim(ann)


def _lay_strokes(pg: _Page, v: P2, surf: P2, up: P2, reach: float, height: float) -> tuple[str, list[str]] | None:
    """A lay symbol drawn as strokes at its place (right of the root, under the symbol, ISO 1302 position d): ``⊥``
    (an upright stroke on the middle of a base stroke), ``=`` (two equal strokes along the surface), ``X`` (two
    strokes crossing at their middles), in the symbol's own frame. Exact part lists only."""

    def local(p: P2) -> P2:
        q = _sub(p, v)
        return (_dot(q, surf), _dot(q, up))

    strokes = []
    for s in pg.segs("continuous", thin_only=True):
        a, b = local(s.p1), local(s.p2)
        if all(0.0 < p[0] <= reach and 0.0 < p[1] <= height for p in (a, b)):
            strokes.append((s.id, a, b))
    if len(strokes) != 2:
        return None
    near = 0.15 * height

    def ang(st: tuple[str, P2, P2]) -> float:
        return math.degrees(math.atan2(st[2][1] - st[1][1], st[2][0] - st[1][0])) % 180.0

    (i1, a1, b1), (i2, a2, b2) = strokes
    k1, k2 = ang(strokes[0]), ang(strokes[1])
    flat = [st for st in strokes if min(ang(st), 180.0 - ang(st)) <= 3.0]
    upright = [st for st in strokes if abs(ang(st) - 90.0) <= 3.0]
    if len(flat) == 1 and len(upright) == 1:
        base, stem = flat[0], upright[0]
        foot = min((stem[1], stem[2]), key=lambda p: p[1])
        if _seg_dist(foot, base[1], base[2]) <= near and abs(foot[0] - _mid(base[1], base[2])[0]) <= near:
            return "⊥", [i1, i2]
    if len(flat) == 2 and abs(_dist(a1, b1) - _dist(a2, b2)) <= near:
        return "=", [i1, i2]
    if not flat and not upright and abs(k1 - k2) > 30.0 and _dist(_mid(a1, b1), _mid(a2, b2)) <= near:
        return "X", [i1, i2]
    return None


# --------------------------------------------------------------------------- #
# texts → structures
# --------------------------------------------------------------------------- #


def _line_cost(pg: _Page, run: TextRun, a: P2, b: P2, drawn: list[Seg]) -> float | None:
    """Cost of a text for a dimension line a–b (drawn by the segments ``drawn``): aligned with it (or horizontal),
    within ``TEXT_GAP_H`` h of it and not beyond its ends by more than its own width + 2 h. A text aligned with the
    line stands above it in its own reading frame (ISO 129-1: above a horizontal line, left of a vertical one), or
    across it in a break of it — a run on the other side, or one the line runs through, is not that line's text
    (R2-02). Unidirectional (horizontal) text beside a sloping line has no side."""
    d, L = _unit(_sub(b, a)), _dist(a, b)
    if L <= 0:
        return None
    ra = math.radians(run.angle_deg)
    tol = pg.ang_tol(max(run.width_mm, run.height_mm), L) + 1e-6
    aligned = abs(_cross((math.cos(ra), math.sin(ra)), d)) <= tol
    if not (aligned or abs(math.sin(ra)) <= tol):
        return None
    c = _center(run.bbox)
    perp, t = _line_dist(c, a, d), _dot(_sub(c, a), d)
    margin = run.width_mm + TEXT_GAP_H * run.height_mm
    if perp > TEXT_GAP_H * run.height_mm + run.height_mm / 2 + pg.tol or t < -margin or t > L + margin:
        return None
    u, n = _frame_of(run)
    if (aligned and _dot(_sub(c, a), n) <= -run.height_mm / 2) or any(_runs_through(run, s, u, n) for s in drawn):
        return None  # below the line in the text's own reading frame, or the line runs through it (not broken)
    return perp + max(0.0, -t, t - L)


def _runs_through(run: TextRun, s: Seg, u: P2, n: P2) -> bool:
    """Whether a segment runs through a text's ink: its box in the text's own frame, a tenth of a height inside."""
    k = run.height_mm / 10

    def local(p: P2) -> P2:
        q = _sub(p, run.origin_pt)
        return (_dot(q, u), _dot(q, n))

    return _seg_meets_box(local(s.p1), local(s.p2), (k, k, run.width_mm - k, run.height_mm - k))


def _drawn(pg: _Page, ann: _Ann, a: P2, b: P2) -> list[Seg]:
    """The segments of a structure that draw its line a–b."""
    d = _unit(_sub(b, a))
    return [s for p in ann.prims if isinstance(s := pg.prims[p], Seg)
            and _line_dist(s.p1, a, d) <= pg.tol and _line_dist(s.p2, a, d) <= pg.tol]


def _text_cost(pg: _Page, ann: _Ann, r: TextRun) -> float | None:
    if ann.kind == "dimension" and ann.geo.get("dimtype") == "angular":
        c, rad = ann.geo["dim_arc"]
        gap = abs(_dist(_center(r.bbox), c) - rad)
        return gap if gap <= TEXT_GAP_H * r.height_mm + r.height_mm / 2 + pg.tol else None
    if ann.kind == "dimension":
        return _line_cost(pg, r, *ann.geo["line"], _drawn(pg, ann, *ann.geo["line"]))
    pts = ann.geo["points"]
    costs = [x for x in (_line_cost(pg, r, pts[0], pts[1], _drawn(pg, ann, pts[0], pts[1])),) if x is not None]
    end_gap = _seg_box_dist(pts[-2], pts[-1], r.bbox)
    if end_gap <= TEXT_GAP_H * r.height_mm + pg.tol:
        costs.append(end_gap)
    return min(costs) if costs else None


def _frame_of(run: TextRun) -> tuple[P2, P2]:
    ra = math.radians(run.angle_deg)
    return (math.cos(ra), math.sin(ra)), (-math.sin(ra), math.cos(ra))


def _assign_texts(pg: _Page) -> None:
    """Every free text to at most one dimension / leader and back, cheapest pairs first; then each takes the rest of
    its text (:func:`_gather`). The pairing is a choice of the binding condition, never decided by the order of a
    greedy pass (R2-02): its runner-up is the cheapest rival pairing — another structure for its run, or another free
    run for its structure that no other structure holds more cheaply by the margin — and it must lose by more than
    ``TEXT_MARGIN_H`` h. Stacked deviation runs belong to the run they stand beside and never compete as a main
    text."""
    runs = [r for r in pg.ir.texts if pg.free(r.id)]
    stacks = {r.id: st for r in runs if (st := _stacked(pg, r, runs))}
    satellites = {x.id for st in stacks.values() for x in st}
    mains = {r.id: r for r in runs if r.id not in satellites}
    anns = [a for a in pg.anns if a.kind in ("dimension", "leader") and not a.all_runs]
    cost = {(k, r.id): c for k, a in enumerate(anns) for r in mains.values()
            if (c := _text_cost(pg, a, r)) is not None}
    owner: dict[str, tuple[int, float]] = {}
    picked: dict[int, TextRun] = {}
    for (k, rid), c in sorted(cost.items(), key=lambda x: (x[1], x[0])):
        if k not in picked and rid not in owner:
            picked[k] = mains[rid]
            owner[rid] = (k, c)
            pg.role[rid] = "annotation"
    for k, r in picked.items():
        a = anns[k]
        a.runs = [r]
        _gather(pg, a, stacks)
    held = {x.id: k for k in picked for x in anns[k].all_runs}
    for k, r in picked.items():
        margin = TEXT_MARGIN_H * r.height_mm
        rivals = [c for (j, rid), c in cost.items() if rid == r.id and j != k]
        for (j, rid), c in cost.items():
            if j != k or held.get(rid) == k:
                continue
            if rid in held and (rid not in owner or owner[rid][1] < c - margin):
                continue  # part of another structure's text, or its main run by more than the margin
            rivals.append(c)
        anns[k].choices.append(gate.Choice("text_assignment", owner[r.id][1], min(rivals, default=None), margin))


def _limits_pair(upper: str, lower: str) -> bool:
    """Two numerals stacked on their own are one limits text only on positive evidence (R2-09): both written to the
    same number of decimals, at least one (ISO 129-1), and a band that is a tolerance of the size
    (:func:`_tolerance_band`), not a second size."""
    u, lo = (x.strip().replace(",", ".") for x in (upper, lower))
    places = [len(x.split(".")[1]) if "." in x else 0 for x in (u, lo)]
    if places[0] != places[1] or places[0] == 0:
        return False
    a, b = sorted((Decimal(u), Decimal(lo)))
    return _tolerance_band(float(a), float(b))  # a reversed pair is still one text: the grammar reports it


def _tolerance_band(lo: float, hi: float) -> bool:
    """A limits band is a tolerance of its size: positive and at most the ISO 286-1 standard tolerance of grade
    ``LIMITS_BAND_MAX_IT`` for it — the formula, not a table: tolerance unit i = 0.45 ∛D + 0.001 D µm (I = 0.004 D
    + 2.1 above 500 mm), IT6 = 10 units, × 10^(1/5) per grade. Sizes are read in mm (an inch size fails its measurement
    anyway)."""
    if lo <= 0:
        return False
    unit = 0.45 * lo ** (1 / 3) + 0.001 * lo if lo <= 500 else 0.004 * lo + 2.1
    return 0 < hi - lo <= 10 * 10 ** ((LIMITS_BAND_MAX_IT - 6) / 5) * unit / 1000


def _gather(pg: _Page, ann: _Ann, stacks: dict[str, tuple[TextRun, TextRun]]) -> None:
    """A dimension / leader text is every run on the main run's baseline next to it (a word gap, or touching /
    slightly overlapping: one interval, R2-47 — ``Ø20`` ``H7``, ``2×`` ``Ø20``), the stacked deviations beside the
    last of them, and the runs after the stack on the same baseline (``Ø20H7(`` ± ``)``) — never the one run a cost
    happened to pick. Two numerals one above the other with nothing beside them are limits stacked on their own
    (upper over lower, no main text) only on positive evidence (:func:`_limits_pair`); otherwise they may be two
    texts (``stacked_limits_or_two_texts``)."""
    m = ann.runs[0]
    d, n = _frame_of(m)
    h = m.height_mm
    numeral = re.compile(r"^\s*\d+(?:[.,]\d+)?\s*$")

    def span(r: TextRun) -> tuple[float, float]:
        u0 = _dot(_sub(r.origin_pt, m.origin_pt), d)
        return u0, u0 + r.width_mm

    def near(g: float) -> bool:
        return -OVERLAP_H * h - pg.tol <= g <= WORD_GAP_H * h + pg.tol

    def parallel(r: TextRun) -> bool:
        return abs((r.angle_deg - m.angle_deg + 180.0) % 360.0 - 180.0) <= 1e-3

    line = [r for r in pg.ir.texts if r is not m and pg.free(r.id) and parallel(r)
            and abs(_dot(_sub(r.origin_pt, m.origin_pt), n)) <= 0.25 * h]
    lo, hi = span(m)
    beside = [r for r in line if near(lo - span(r)[1]) or near(span(r)[0] - hi)]
    pair = [r for r in pg.ir.texts if r is not m and pg.free(r.id) and numeral.match(r.text) and parallel(r)
            and abs(r.height_mm - h) <= 0.1 * h and abs(_dot(_sub(r.origin_pt, m.origin_pt), d)) <= 0.5 * h
            and 0.9 * h <= abs(_dot(_sub(r.origin_pt, m.origin_pt), n)) <= 1.6 * h] \
        if numeral.match(m.text) and not beside else []
    if len(pair) == 1:
        up, low = sorted((m, pair[0]), key=lambda r: -_dot(_sub(r.origin_pt, m.origin_pt), n))
        if _limits_pair(up.text, low.text):
            ann.runs, ann.stacked = [], (up, low)
            for r in (up, low):
                pg.role[r.id] = "annotation"
            return
        ann.parse_issues.append("stacked_limits_or_two_texts")
    left: list[TextRun] = []
    while (prev := [r for r in line if r not in left and near(lo - span(r)[1])]):
        r = max(prev, key=lambda x: span(x)[1])
        left.insert(0, r)
        lo = span(r)[0]
    right: list[TextRun] = []
    while ann.stacked is None:
        last = right[-1] if right else m
        if last.id in stacks and all(pg.free(x.id) for x in stacks[last.id]):
            ann.stacked = stacks[last.id]
            hi = max(span(x)[1] for x in ann.stacked)
            break
        nxt = [r for r in line if r not in right and r not in left and near(span(r)[0] - hi)]
        if not nxt:
            break
        r = min(nxt, key=lambda x: span(x)[0])
        right.append(r)
        hi = span(r)[1]
    tail: list[TextRun] = []
    while ann.stacked is not None and (nxt := [r for r in line if r not in tail and r not in ann.stacked
                                               and r not in left and r not in right and near(span(r)[0] - hi)]):
        r = min(nxt, key=lambda x: span(x)[0])
        tail.append(r)
        hi = span(r)[1]
    ann.runs, ann.tail = [*left, m, *right], tail
    for r in ann.all_runs:
        pg.role[r.id] = "annotation"


def _on_baseline(pg: _Page, a: _Ann, runs: list[TextRun], reach_h: float) -> list[TextRun]:
    """The runs on the baseline of a structure's text within ``reach_h`` lettering heights of it, along the line."""
    if not a.runs:
        return []
    m = a.runs[0]
    d, n = _frame_of(m)
    spans = [(_dot(_sub(r.origin_pt, m.origin_pt), d), r.width_mm) for r in a.all_runs]
    lo, hi = min(s for s, _ in spans), max(s + w for s, w in spans)
    out = []
    for r in runs:
        if abs((r.angle_deg - m.angle_deg + 180.0) % 360.0 - 180.0) > 1e-3 \
                or abs(_dot(_sub(r.origin_pt, m.origin_pt), n)) > 0.25 * m.height_mm:
            continue
        u0 = _dot(_sub(r.origin_pt, m.origin_pt), d)
        if max(lo - (u0 + r.width_mm), u0 - hi) <= reach_h * m.height_mm + pg.tol:
            out.append(r)
    return out


def _stacked(pg: _Page, main: TextRun, runs: list[TextRun]) -> tuple[TextRun, TextRun] | None:
    """Two runs no taller than the main run, starting within one height after its end, one above and one below its
    middle (in the main run's reading frame): (upper, lower)."""
    ra = math.radians(main.angle_deg)
    cs, sn = math.cos(ra), math.sin(ra)
    above, below = [], []
    for r in runs:
        if r is main or abs((r.angle_deg - main.angle_deg + 180.0) % 360.0 - 180.0) > 1e-3 \
                or r.height_mm > main.height_mm + pg.tol:
            continue
        q = _sub(r.origin_pt, main.origin_pt)
        x, y = q[0] * cs + q[1] * sn, -q[0] * sn + q[1] * cs
        if -pg.tol <= x - main.width_mm <= main.height_mm and -main.height_mm <= y <= main.height_mm:
            (above if y + r.height_mm / 2 > main.height_mm / 2 else below).append(r)
    return (above[0], below[0]) if len(above) == 1 and len(below) == 1 else None


def _classify_free_texts(pg: _Page) -> None:
    """Texts no structure claimed: view labels, stated scales, notes (an orphan size text stays an unbound field), and
    view markers: a letter that names a labelled section / detail view, on a cutting-plane arrow (a leader whose tip
    touches nothing) or beside a detail circle, is that view's marker (the circle is the marker's, not a hole)."""
    for r in pg.ir.texts:
        if pg.free(r.id):
            kind = {"view_label": "view_label", "scale": "scale"}.get(parse_annotation(r.text).kind, "text")
            pg.claim(_Ann(kind=kind, runs=[r], free=kind == "text"))
    names: dict[str, str] = {}
    for a in pg.anns:
        p = parse_annotation(a.runs[0].text) if a.kind == "view_label" and a.runs else None
        if p is not None and p.kind == "view_label" and p.fields.get("view_kind") in ("section", "detail"):
            for letter in re.findall(r"[A-Z]{1,2}", p.fields["name"] or ""):
                names.setdefault(letter, "section_marker" if p.fields["view_kind"] == "section" else "detail_marker")
    for a in pg.anns:
        letter = a.runs[0].text.strip() if len(a.runs) == 1 and a.kind in ("leader", "text") else ""
        marker = names.get(letter) if _MARKER_LETTERS.match(letter) else None
        if marker == "section_marker" and a.kind == "leader" and not _surfaces(pg, a.geo["tip"]):
            a.kind, a.ctx, a.free, a.choices = "view_label", GrammarContext(role="view_label", marker=marker), False, []
        elif marker == "detail_marker":
            rings = [c for c in pg.arcs() if c.full and _detail_circle(pg, c)
                     and abs(_dist(_center(a.runs[0].bbox), c.center) - c.radius) <= TEXT_GAP_H * pg.h + a.runs[0].width_mm]
            if len(rings) == 1:
                a.kind, a.ctx, a.free = "view_label", GrammarContext(role="view_label", marker=marker), False
                a.prims.append(rings[0].id)
                pg.role[rings[0].id] = "annotation"


def _detail_circle(pg: _Page, c: ArcP) -> bool:
    """A detail circle encloses part of an outline (an object line ends inside it); a hole encloses only its centre
    lines, which pass through it."""
    return any(_dist(p, c.center) < c.radius - pg.tol for s in pg.segs("continuous") for p in (s.p1, s.p2))


# --------------------------------------------------------------------------- #
# 4. reading, parsing, binding
# --------------------------------------------------------------------------- #


_PREFIX_SYMBOL = re.compile(r"^\(?(?:\d{1,3}×)?S?([ØR])")


def _reading(a: _Ann, run: TextRun) -> str | None:
    """The characters of a main size run to parse when they are not the run's text: when two raster readers differ
    only in the Ø / R prefix slot (§3.4), the reading with the symbol — which the gate accepts only if the geometry
    measured corroborates it. It is the record's raw text too (R2-73: the reading parsed, with the corroboration
    note). Never a merge of readers; None: the run as read."""
    if run.exact or len({x.reader for x in run.readers}) < 2:
        return None
    texts = [x.text for x in run.readers if x.text]
    canon = [canonical(t) for t in texts]
    distinct = list(dict.fromkeys(canon))
    if len(distinct) == 2:
        pick = symbol_slot_agreement(*distinct)
        m = _PREFIX_SYMBOL.match(pick) if pick is not None else None
        if pick is not None and m:
            a.corroborate = m.group(1)
            return texts[canon.index(pick)]
    return None


def _parse(pg: _Page, a: _Ann) -> None:
    if a.kind == "fcf":
        a.parsed = parse_annotation(list(a.geo["cells"]), context=GrammarContext(role="fcf"))
        return
    if not a.all_runs:
        return
    if a.kind in ("dimension", "leader"):
        a.reading = _reading(a, a.runs[0]) if a.runs else None
        a.ctx = GrammarContext(role="dimension" if a.kind == "dimension" else "leader", dimtype=a.geo.get("dimtype"),
                               boxed=any(r.id in pg.boxed for r in a.runs),
                               stacked=None if a.stacked is None else (a.stacked[0].text, a.stacked[1].text),
                               tail=" ".join(r.text for r in a.tail) or None)
        a.parsed = parse_annotation(a.main_text(), context=a.ctx).model_copy(update={"raw": a.written()})
        return
    if a.kind == "roughness":
        a.parsed = parse_annotation(a.runs[0].text, context=a.ctx)
        return
    a.parsed = parse_annotation(a.written(), context=a.ctx)


def _exact(a: _Ann) -> bool:
    return bool(a.all_runs) and all(r.exact for r in a.all_runs)


def _retype(pg: _Page, a: _Ann) -> None:
    """What a structure is, from its text: one rule for a size drawn on a circle / arc (R2-62 / R2-73), whether it
    is drawn as a dimension line across it or as a leader to it. Ø / SØ: a diameter; R / SR: a radius (on a line
    across, the grammar refuses it); no symbol: the missing symbol is a parse issue (ISO 129-1 writes it always) —
    except that a line across whose tips stand on straight edges perpendicular to it measures between those edges (a
    slot's width over its end arc), a linear size. A leader with a size text not on a circle stays a dimension field
    that is not bound to one; any other leader carries a text bound to what it touches (a thread callout is such a
    text, classified ``thread``, never parsed)."""
    p = a.parsed
    if p is None or p.kind != "dimension":
        return
    prefix = p.fields.get("prefix") or ""
    if a.kind == "leader":
        circ = [f for _, _, f in _surfaces(pg, a.geo["tip"]) if f.sub in ("circle", "arc")]
        size = "prefix" in p.fields  # a size reading (a chamfer or another construct reading is none)
        if not size or not circ:  # a dimension field on a leader, not a size of a circle
            a.record_kind = "dimension"
            if size:
                a.binding_issues.append("size_leader_not_on_a_circle")
            return
        c = pg.prims[circ[0].pid]
        dimtype = ("diameter" if prefix in ("Ø", "SØ") else "radius" if prefix in ("R", "SR")
                   else "diameter" if c.full else "radius")  # no symbol: the grammar reports it against the dimtype
        a.kind = "dimension"
        _reparse(a, dimtype)
        a.geo.update(circle=c.id, measured_paper=2 * c.radius if dimtype == "diameter" else c.radius)
    elif a.kind == "dimension" and a.geo.get("across") and not p.unsupported and prefix not in ("Ø", "SØ", "R", "SR"):
        ends = [_feature_at_tip(pg, t, a.geo["direction"])[0] for t in a.geo["tips"]]
        if all(f is not None and f.sub == "edge" for f in ends):
            _reparse(a, "linear")  # read as drawn across the circle, the grammar asked for the symbol


def _reparse(a: _Ann, dimtype: str) -> None:
    """Parse the size again against the dimension type the structure turned out to be."""
    a.geo["dimtype"] = dimtype
    a.ctx = a.ctx.model_copy(update={"dimtype": dimtype})
    a.parsed = parse_annotation(a.main_text(), context=a.ctx).model_copy(update={"raw": a.written()})


def _bind(pg: _Page, a: _Ann, prim_view: dict[str, int], clusters: list[Any]) -> None:
    """Targets, each chosen among the real candidates there (R2-32), the annotation's view, and ``n×`` sets."""
    dimtype = a.geo.get("dimtype") if a.kind == "dimension" else None
    if dimtype in ("linear", "aligned"):
        _bind_linear(pg, a)
    elif dimtype == "angular":
        _bind_angular(pg, a)
    elif dimtype in ("diameter", "radius"):
        _bind_circle(pg, a)
    elif a.kind == "leader":  # a text on a leader binds what its tip touches
        f, choice = _choose("leader_target", _surfaces(pg, a.geo["tip"]), pg.tol)
        a.features, a.choices = [f], [*a.choices, choice]
    elif a.kind == "fcf":
        _bind_fcf(pg, a)
    elif a.kind == "datum" and "base" in a.geo:
        _bind_datum(pg, a)
    elif a.kind == "roughness":
        _bind_roughness(pg, a, clusters)
    feats = [f for f in a.features if f]
    views = {prim_view[f.pid] for f in feats if f.pid in prim_view}
    if len(views) == 1:
        a.view = views.pop()
    elif len(views) > 1:
        a.binding_issues.append("targets_in_several_views")
    elif a.view is None:
        boxes = [r.bbox for r in a.all_runs] + [_prim_bbox(pg.prims[p]) for p in a.prims]
        if boxes:
            a.view = vw.view_of(clusters, _bbox_union(boxes), gap=max(pg.W, pg.H))
    p = a.parsed
    n = p.fields.get("count") if p is not None and p.kind == "dimension" else None
    if a.kind == "dimension" and isinstance(n, int) and feats:
        _count(pg, a, n, feats, clusters)


def _count(pg: _Page, a: _Ann, n: int, feats: list[_Feature], clusters: list[Any]) -> None:
    """``n×``: exactly n equal features in the view, for every counted dimension — n equal circles / arcs for a
    diameter / radius; for a linear one between two edges, n copies of that edge pair (same lengths, same distance,
    same offset: four bosses, two slots); any other counted dimension is not verifiable here."""
    members = clusters[a.view].ids if a.view is not None else list(pg.prims)
    dimtype = a.geo.get("dimtype")
    if dimtype in ("diameter", "radius"):
        first = pg.prims[feats[0].pid]
        equal = sorted((pg.prims[i] for i in members if isinstance(pg.prims.get(i), ArcP) and pg.free(i)
                        and pg.prims[i].full == first.full
                        and abs(pg.prims[i].radius - first.radius) <= pg.tol + pg.prims[i].fit_error_mm + first.fit_error_mm),
                       key=lambda c: (c.center[0], c.center[1]))
        if len(equal) == n:
            a.features = [_Feature(c.id, "circle" if c.full else "arc", c.center) for c in equal]
        found = len(equal)
        ids = [c.id for c in equal]
    elif dimtype in ("linear", "aligned") and len(feats) == 2 and all(f.sub == "edge" for f in feats):
        e1, e2 = pg.prims[feats[0].pid], pg.prims[feats[1].pid]
        d = a.geo["direction"]
        nd = (-d[1], d[0])
        sep, off = _dot(_sub(e2.p1, e1.p1), d), _dot(_sub(_mid(e2.p1, e2.p2), _mid(e1.p1, e1.p2)), nd)
        edges = [s for s in pg.object_segs() if s.id in members and pg.parallel(_dir(s), s.length, _dir(e1), e1.length)]
        pairs = [(f1.id, f2.id) for f1 in edges if abs(f1.length - e1.length) <= 2 * pg.tol
                 for f2 in edges if f2 is not f1 and abs(f2.length - e2.length) <= 2 * pg.tol
                 and abs(_dot(_sub(f2.p1, f1.p1), d) - sep) <= 2 * pg.tol
                 and abs(_dot(_sub(_mid(f2.p1, f2.p2), _mid(f1.p1, f1.p2)), nd) - off) <= 2 * pg.tol]
        found = len(pairs)  # the bound pair is one instance; each equal one is a translated copy of it
        ids = [x for pr in pairs for x in pr]
    else:
        a.binding_issues.append("count_not_verifiable")
        return
    a.count = (n, found)
    if found != n:
        a.candidates.append({"targets": ids[:32], "found": found, "stated": n})


def _bind_fcf(pg: _Page, a: _Ann) -> None:
    """On a leader: what its tip touches. Without one, a frame placed at a dimension's text names that dimension as
    its feature of size (:func:`_feature_of_size`): the nearest dimension text within ``TEXT_GAP_H`` h, with a margin
    of ``TEXT_MARGIN_H`` h over the next."""
    leaders = a.geo.get("leaders", [])
    if leaders:
        f, choice = _choose("leader_target", _surfaces(pg, leaders[0][0]), pg.tol)
        a.features, a.choices = [f], [choice]
        return
    box = a.geo["group"]
    a.geo["feature_of_size"] = _choose("feature_of_size", (
        (g, id(x), x) for x in pg.anns if x.kind == "dimension" and x.all_runs
        and (g := _bbox_gap(_bbox_union([r.bbox for r in x.all_runs]), box)) <= TEXT_GAP_H * pg.h), TEXT_MARGIN_H * pg.h)


def _bind_datum(pg: _Page, a: _Ann) -> None:
    """A datum triangle in line with a dimension line — its base across the dimension line at a tip, on that
    dimension's extension line (ISO 5459: the median plane / axis of what the dimension measures) — names that
    dimension as its feature of size (:func:`_feature_of_size`, R2-05). Otherwise its base stands on a surface: an
    object edge, or the edge an extension line continues (:func:`_surfaces`, R2-10)."""
    b0, b1 = a.geo["base"]
    bd, L, mid = _unit(_sub(b1, b0)), _dist(b0, b1), _mid(b0, b1)
    inline = [(_dist(mid, tip), id(x), x) for x in pg.anns if x.kind == "dimension" and "line" in x.geo
              and pg.perpendicular(bd, L, x.geo["direction"], x.geo["measured_paper"])
              for tip in x.geo["line"] if _dist(mid, tip) <= pg.tol]
    if inline:
        a.geo["feature_of_size"] = _choose("feature_of_size", inline, pg.tol)
        return
    f, choice = _choose("surface", _surfaces(pg, mid, along=(bd, L)), pg.tol)
    a.features, a.choices = [f], [choice]


def _bind_roughness(pg: _Page, a: _Ann, clusters: list[Any]) -> None:
    """On a leader: what its tip touches. Standing on a surface: the object edge its root touches (on the segment, not
    on its extension), or the edge an extension line under it continues. Touching nothing, away from every view: a
    general requirement — no target by definition (standing on a line that is no surface, it is unbound)."""
    leaders = a.geo.get("leaders", [])
    if leaders:
        f, choice = _choose("leader_target", _surfaces(pg, leaders[0][0]), pg.tol)
        a.features, a.choices = [f], [choice]
        if len(leaders) > 1:
            a.binding_issues.append("several_leaders_on_symbol")
        return
    root = a.geo["root"]
    cands = _surfaces(pg, root, along=(a.geo["surface"], a.geo["leg"]))
    box = _bbox_union([r.bbox for r in a.all_runs] + [_prim_bbox(pg.prims[p]) for p in a.prims])
    if not cands and all(_bbox_gap(box, c.bbox) > TEXT_GAP_H * pg.h for c in clusters) \
            and not any(_seg_dist(root, s.p1, s.p2) <= pg.tol for s in pg.object_segs()):
        a.geo["general"] = True  # ISO 1302: a symbol on its own states the requirement of the other surfaces
        return
    f, choice = _choose("surface", cands, pg.tol)
    a.features, a.choices = [f], [choice]


def _feature_of_size(pg: _Page, a: _Ann) -> None:
    """An FCF / datum placed on a dimension tolerances / names the feature of size that dimension measures, and takes
    its (final) targets, choices and view — only when the dimension measures a size (:func:`_measures_a_size`, R2-11):
    placed on a location dimension it has no feature of size (``not_a_feature_of_size``)."""
    if "feature_of_size" not in a.geo:
        return
    dim, choice = a.geo["feature_of_size"]
    if dim is not None and not _measures_a_size(pg, dim):
        a.binding_issues.append("not_a_feature_of_size")
        dim, choice = None, gate.Choice(choice.code, None)
    a.choices.append(choice)
    if dim is not None:
        a.features = list(dim.features)
        a.choices += dim.choices
        a.binding_issues += [x for x in dim.binding_issues if x not in a.binding_issues]
        a.count = dim.count
        a.view = dim.view


def _measures_a_size(pg: _Page, dim: _Ann) -> bool:
    """A dimension measures a feature of size: a diameter / radius, or a linear size between two parallel edges that
    face each other (:func:`_face_each_other`) — never a step between faces side by side, nor a location (an edge to a
    centre)."""
    if dim.geo.get("dimtype") in ("diameter", "radius"):
        return True
    fs = [f for f in dim.features if f]
    if dim.geo.get("dimtype") not in ("linear", "aligned") or len(fs) != 2 or any(f.sub != "edge" for f in fs):
        return False
    e1, e2 = pg.prims[fs[0].pid], pg.prims[fs[1].pid]
    return pg.parallel(_dir(e1), e1.length, _dir(e2), e2.length) and _face_each_other(pg, e1, e2)


def _face_each_other(pg: _Page, e1: Seg, e2: Seg) -> bool:
    """Two parallel edges are opposed faces — the material between them (a block) or around them (a slot) — when some
    perpendicular between them, inside the span both share, crosses no other visible outline line (a continuous
    object line, a thick one when the page has width classes, or a circle / arc): from one face nothing changes until
    the other. Faces side by side (a step) share no span; a face between them (an undercut) crosses every
    perpendicular, and so does hatching on a page without width classes, where nothing tells it from an outline — no
    evidence, no size (R2-11)."""
    u = _dir(e1)
    n = (-u[1], u[0])
    spans = [sorted((_dot(e.p1, u), _dot(e.p2, u))) for e in (e1, e2)]
    lo, hi = max(spans[0][0], spans[1][0]) + pg.tol, min(spans[0][1], spans[1][1]) - pg.tol
    c1, c2 = sorted((_dot(e1.p1, n), _dot(e2.p1, n)))
    c1, c2 = c1 + pg.tol, c2 - pg.tol
    if hi - lo <= pg.tol or c2 <= c1:
        return False
    crossed: list[tuple[float, float]] = []  # the spans (along the edges) of what lies between them
    for s in pg.object_segs():
        if s.id in (e1.id, e2.id) or pg.style[s.id] != "continuous" or (pg.thick and not pg.thick.get(s.id)):
            continue
        a1, a2 = _dot(s.p1, n), _dot(s.p2, n)
        if abs(a2 - a1) <= 1e-12:
            t0, t1 = (0.0, 1.0) if c1 < a1 < c2 else (1.0, 0.0)
        else:
            t0, t1 = sorted(((c1 - a1) / (a2 - a1), (c2 - a1) / (a2 - a1)))
            t0, t1 = max(t0, 0.0), min(t1, 1.0)
        if t0 <= t1:
            crossed.append(tuple(sorted(_dot(_add(s.p1, _mul(_sub(s.p2, s.p1), t)), u) for t in (t0, t1))))
    for c in pg.arcs():
        if pg.style.get(c.id) != "continuous" or abs(_dot(c.center, n) - (c1 + c2) / 2) > c.radius + (c2 - c1) / 2:
            continue
        sweep = 360.0 if c.full else (c.end_deg - c.start_deg) % 360.0 or 360.0
        k = math.ceil(sweep)  # 1° chords: within r·(1 − cos 0.5°) of the arc
        inside = [_dot(q, u) for q in (_arc_point(c, c.start_deg + sweep * i / k) for i in range(k + 1))
                  if c1 < _dot(q, n) < c2]
        if inside:
            crossed.append((min(inside), max(inside)))
    x = lo
    for b0, b1 in sorted(crossed):
        if min(b0, hi) - x > pg.tol:
            return True
        x = max(x, b1)
    return hi - x > pg.tol


def _box(pg: _Page, a: _Ann) -> BBox | None:
    """Where a structure is drawn: a dimension's text; a symbol's strokes and texts."""
    if a.kind == "dimension":
        boxes = [r.bbox for r in a.all_runs]
    else:
        boxes = [r.bbox for r in a.all_runs] + [_prim_bbox(pg.prims[p]) for p in a.prims
                                                 if not isinstance(pg.prims[p], Arrow) and p not in pg.ext_ids]
        if a.kind == "fcf":
            boxes.append(a.geo["frame"])
    return _bbox_union(boxes) if boxes else None


def _geometry(pg: _Page, a: _Ann) -> list[BBox]:
    """Where a field's geometric evidence lies (R2-72): its strokes (dimension and extension lines, arrows, a symbol, a
    frame) and the geometry it measures and targets."""
    boxes = [_prim_bbox(pg.prims[p]) for p in a.prims] + [_prim_bbox(pg.prims[f.pid]) for f in a.features if f]
    if a.geo.get("circle"):
        boxes.append(_prim_bbox(pg.prims[a.geo["circle"]]))
    return boxes


def _reach(pg: _Page, h: float) -> float:
    """How near something must be to a structure to touch it: ``TOUCH_H`` lettering heights (``h``, at least the
    page's) — the one neighbourhood for free text and for page conditions alike."""
    return TOUCH_H * max(h, pg.h) + pg.tol


def _unexplained(pg: _Page) -> None:
    """A free text touching a critical structure (within one lettering height of its text or symbol), or standing on
    its text's baseline within the text reach (``TEXT_GAP_H`` h: too far to be gathered, near enough to be its fit or
    deviation, R2-24), is something that structure does not explain — a deviation split off a size, a word after a
    callout, a method nobody read: the structure is not complete, and the text is critical and unbound."""
    leftovers = [a for a in pg.anns if a.free and a.runs]
    for a in pg.anns:
        if a.kind not in gate.GEOMETRIC_KINDS:
            continue
        box = _box(pg, a)
        if box is None:
            continue
        on_line = {r.id for r in _on_baseline(pg, a, [x.runs[0] for x in leftovers], TEXT_GAP_H)}
        for x in leftovers:
            r = x.runs[0]
            if r.id in on_line or _bbox_gap(r.bbox, box) <= _reach(pg, r.height_mm):
                a.unexplained.append(r.id)
                x.touches_critical = True


def _conditions(pg: _Page, box: BBox, h: float, geometry: Iterable[BBox] = ()) -> tuple[PageCondition, ...]:
    """The page conditions a field is read under: those whose box touches the evidence the condition limits — a
    reading limit the field's text and symbol (``box``: an unread method beside a roughness symbol is as much the
    symbol's as an unexplained text there), a geometry limit (``_GEOMETRY_LIMITS``) its geometry as well: the
    strokes it is drawn with and the geometry it measures and targets (R2-72)."""
    m = _reach(pg, h)

    def meets(c: PageCondition, b: BBox) -> bool:
        return gate.meets((b[0] - m, b[1] - m, b[2] + m, b[3] + m), c.bbox)

    geo = list(geometry)
    return tuple(c for c in pg.ir.conditions
                 if meets(c, box) or (c.code in _GEOMETRY_LIMITS and any(meets(c, b) for b in geo)))


# --------------------------------------------------------------------------- #
# 5. scales, consistency
# --------------------------------------------------------------------------- #


def _nominal_mm(p: Parsed) -> Decimal | None:
    f = p.fields
    if p.kind != "dimension" or f.get("nominal") is None or f.get("unit") == "deg":
        return None
    v = Decimal(f["nominal"])
    return v * Decimal("25.4") if f.get("unit") == "in" else v


def _scale_samples(pg: _Page) -> list[vw.DimSample]:
    """Dimensions that may vouch for their view's scale: completely parsed, exact text, uniquely bound, nothing
    unexplained around them."""
    out = []
    for a in pg.anns:
        p = a.parsed
        mp = a.geo.get("measured_paper")
        if a.kind != "dimension" or p is None or not p.complete or a.state != "resolved" or a.binding_issues \
                or a.unexplained or not _exact(a) or not mp:
            continue
        nom = _nominal_mm(p)
        if nom is None or nom <= 0:
            continue
        key = (a.geo.get("dimtype"), tuple(sorted((f.pid, f.sub) for f in a.features if f)))
        out.append(vw.DimSample(entity_id=a.eid, view_id=None if a.view is None else f"V{a.view + 1}",
                                measured_paper=mp, nominal_mm=float(nom), key=key, rel_unc=2 * pg.u / mp))
    return out


def _consistency(pg: _Page, a: _Ann, view: View | None, sheet_scale: float | None,
                 conflicts: list[dict[str, Any]]) -> None:
    """Measured (geometry ÷ view scale) vs nominal within the uncertainty bound; on a conflict both values are kept."""
    p = a.parsed
    if a.kind != "dimension" or p is None or p.kind != "dimension":
        return
    f = p.fields
    if a.geo.get("dimtype") == "angular":
        if f.get("nominal") is None:
            return
        measured = a.geo["measured_deg"]
        bound = math.degrees(pg.ang_tol(*a.geo["ray_lengths"]))
        lo = hi = float(Decimal(f["nominal"]))
        unit = "deg"
    else:
        scale = view.scale if view is not None else sheet_scale
        mp = a.geo.get("measured_paper")
        if scale is None or not mp:
            return
        measured = mp / scale
        fit_err = max((pg.prims[x.pid].fit_error_mm for x in a.features
                       if x and isinstance(pg.prims.get(x.pid), ArcP)), default=0.0)
        residual = view.evidence.derived_residual or 0.0 if view is not None and view.scale_source == "derived" else 0.0
        bound = 2 * (pg.u + fit_err) / scale + residual * measured
        tol = f.get("tolerance") or {}
        nom = _nominal_mm(p)
        if nom is not None:
            lo = hi = float(nom)
        elif tol.get("kind") == "limits":
            k = 25.4 if f.get("unit") == "in" else 1.0
            lo, hi = float(Decimal(tol["limit_lower"])) * k, float(Decimal(tol["limit_upper"])) * k
            if not _tolerance_band(lo, hi):
                return  # a band wider than a tolerance of the size verifies no measurement (R2-09)
        else:
            return
        unit = "mm"
    a.measured = measured
    a.consistent = lo - bound <= measured <= hi + bound
    if a.consistent:
        return
    shown = f"{measured:.6g}"
    a.candidates.append({"source": "geometry", "value": shown, "unit": unit,
                         "note": "measured on the page ÷ view scale; the text stays the value of record"})
    locator = f"{pg.ir.page.page_id} {a.runs[0].id if a.runs else ''}".strip()
    conflicts.append({
        "id": f"C-{len(conflicts) + 1}", "subject": a.eid, "kind": "reading_mismatch", "status": "open",
        "values": [
            {"value": f.get("nominal") or f"{lo:g}..{hi:g}", "text": p.raw, "kind": "displayed",
             "source": None, "locator": locator},
            {"value": round(measured, 6), "text": f"{shown} {unit} (geometry ÷ view scale)", "kind": "measured",
             "source": None, "locator": f"{pg.ir.page.page_id} {','.join(a.prims[:6])}"[:200]},
        ],
        "note": f"text {p.raw!r} vs geometry {shown} {unit}, beyond the uncertainty bound {bound:.3g} {unit}; both kept",
    })


# --------------------------------------------------------------------------- #
# 6. entities, records, gate
# --------------------------------------------------------------------------- #


def _source_ref(pg: _Page, prims: list[str]) -> str:
    return f"rec/{pg.ir.page.page_hash[:16]}/{','.join(prims)}"[:120]


def _r(p: P2, S: float) -> list[float]:
    return [round(p[0] / S, 6) + 0.0, round(p[1] / S, 6) + 0.0]


def _geometry_entities(pg: _Page, eid_of: dict[str, str], S: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in [*pg.ir.segments, *pg.ir.arcs, *pg.ir.curves, *pg.ir.filled]:
        if p.id not in eid_of:
            continue
        role = pg.role.get(p.id)
        base = {"id": eid_of[p.id], "layer": _ROLE_LAYER.get(role or "", _STYLE_LAYER.get(pg.style.get(p.id, ""), "OUTLINE")),
                "origin": "source", "source_ref": _source_ref(pg, [p.id])}
        if isinstance(p, Seg):
            out.append({**base, "type": "line", "p1": _r(p.p1, S), "p2": _r(p.p2, S)})
        elif isinstance(p, ArcP):
            geo = {"center": _r(p.center, S), "radius": round(p.radius / S, 9)}
            out.append({**base, "type": "circle", **geo} if p.full else
                       {**base, "type": "arc", **geo, "start_angle": round(p.start_deg, 9), "end_angle": round(p.end_deg, 9)})
        elif isinstance(p, CurveP):
            pts, err = _flatten(list(p.points), pg.u)
            out.append({**base, "type": "polyline", "points": [_r(q, S) for q in pts], "closed": False})
            pg.warnings.append(f"curve {p.id} flattened to {len(pts) - 1} segments (deviation ≤ {err:.2g} mm paper)")
        else:
            out.append({**base, "type": "hatch", "loops": [{"points": [_r(q, S) for q in p.points]}], "solid": True})
    return out


def _entity(pg: _Page, a: _Ann, refs: list[str], S: float, view: View | None) -> dict[str, Any]:
    """The drawing entity of an annotation; ``refs``: its record's targets (none while unbound / ambiguous, C8)."""
    p = a.parsed
    fields = p.fields if p is not None else {}
    base = {"id": a.eid, "origin": "source", "source_ref": _source_ref(pg, a.prims + [r.id for r in a.all_runs])}
    main = a.runs[0] if a.runs else None
    if a.kind == "dimension":
        dimtype = a.geo["dimtype"]
        complete = p is not None and p.kind == "dimension" and p.complete
        count = fields.get("count")
        sem = {"nominal": fields.get("nominal"), "prefix": fields.get("prefix") or "",
               "count": count if isinstance(count, int) and 2 <= count <= 999 else None,
               "tolerance": fields.get("tolerance"), "basic": bool(fields.get("basic")),
               "reference": bool(fields.get("reference")), "suffix": fields.get("suffix") or "", "unit": fields.get("unit")}
        ent = {**base, "type": "dimension", "layer": "DIM", "dimtype": dimtype,
               "text_override": None if complete else (p.raw if p is not None else None),
               "dimlfac": round(view.dimlfac, 12) if view is not None else 1.0, "refs": refs, **sem}
        if dimtype in ("diameter", "radius"):
            c = pg.prims[a.geo["circle"]]
            toward = a.geo.get("tip") or a.geo["tips"][0]
            ent.update(center=_r(c.center, S), radius=round(c.radius / S, 9), angle=round(_deg(_sub(toward, c.center)), 9),
                       location=_r(main.origin_pt if main else a.geo.get("location", c.center), S))
        elif dimtype == "angular":
            ent.update(center=_r(a.geo["center"], S), p1=_r(a.geo["p1"], S), p2=_r(a.geo["p2"], S),
                       location=_r(a.geo["location"], S))
        else:
            ent.update(p1=_r(a.geo["p1"], S), p2=_r(a.geo["p2"], S), angle=round(a.geo["angle"], 9),
                       location=_r(a.geo["location"], S))
        return ent
    if a.kind in _SYMBOL_REQUIRED and (any(fields.get(k) is None for k in _SYMBOL_REQUIRED[a.kind])
                                       or (a.kind == "datum" and "base" not in a.geo)):
        # a symbol whose required semantics were not read (or a datum box without its triangle) stays visible as what
        # was drawn (its text, or the check mark of a roughness symbol without one); its record carries the review
        text = p.raw if p is not None and p.raw else " ".join(r.text for r in a.all_runs)
        if not text and a.geo.get("mark"):
            return {**base, "type": "polyline", "layer": "DIM", "points": [_r(q, S) for q in a.geo["mark"]], "closed": False}
        box = _bbox_union([r.bbox for r in a.all_runs] + [_prim_bbox(pg.prims[x]) for x in a.prims])
        return {**base, "type": "text", "layer": "DIM", "insert": _r((box[0], box[1]), S), "text": text[:400],
                "height": round((main.height_mm if main else pg.h) / S, 9), "rotation": 0.0}
    # symbol entities in the drafting point semantics (the one definition: ``drafting._Symbol``): the point on the
    # target — a leader's arrow, else the roughness vertex / datum base — is the bound feature's point on the geometry
    # (:func:`_on`), never where the ink was read; as drawn while the symbol claims no target or names a feature of size
    on = a.features[0] if refs and len(a.features) == 1 and "feature_of_size" not in a.geo else None
    leader = list(a.geo.get("leaders", [[]])[0])  # arrow on the target first, last point at the symbol
    if leader and on is not None:
        leader[0] = on.point
    anchor = on.point if on is not None and not leader else None
    if a.kind == "fcf":
        frame = a.geo["frame"]
        sem = {k: fields.get(k) for k in ("symbol", "zone_diameter", "value", "material", "modifiers", "datums", "standard")}
        return {**base, "type": "fcf", "layer": "DIM", **sem, "insert": _r((frame[0], frame[1]), S),
                "height": round((frame[3] - frame[1]) / 2 / S, 9), "rotation": 0.0,
                "leader": [_r(q, S) for q in leader] or None, "refs": refs}
    if a.kind == "roughness":
        sem = {k: fields.get(k) for k in ("parameter", "value", "unit", "process", "lay", "cutoff", "limit", "method",
                                          "all_around", "standard")}
        sem["process"] = sem["process"] or a.ctx.process or "any"
        sem["unit"] = sem["unit"] or "µm"  # ISO 1302: a roughness value without a unit is in µm
        return {**base, "type": "roughness", "layer": "DIM", **sem, "insert": _r(anchor or a.geo["root"], S),
                "rotation": round(_deg(a.geo["up"]) - 90.0, 9), "height": round(pg.h / S, 9),
                "leader": [_r(q, S) for q in leader] or None, "refs": refs}
    if a.kind == "datum":
        box, (b0, b1) = a.geo["box"], a.geo["base"]
        foot = _mid(b0, b1)
        return {**base, "type": "datum", "layer": "DIM", "letter": fields.get("letter"),
                "insert": _r(anchor or foot, S), "rotation": round(_deg(_sub(_center(box), foot)) - 90.0, 9),
                "height": round((box[3] - box[1]) / 2 / S, 9), "refs": refs}
    if a.kind == "leader" or (a.kind == "view_label" and a.geo.get("points")):
        return {**base, "type": "leader", "layer": "DIM", "points": [_r(q, S) for q in a.geo["points"]],
                "text": a.written() if main else "", "height": round((main.height_mm if main else pg.h) / S, 9)}
    assert main is not None
    layer = _ROLE_LAYER.get(pg.role.get(main.id, ""), "TEXT")
    text = a.geo.get("first_text") or a.written() if a.kind == "bom" else a.written() if a.kind == "bom_cell" \
        else " ".join(r.text for r in a.runs)
    return {**base, "type": "text", "layer": layer, "insert": _r(main.origin_pt, S), "text": text,
            "height": round(main.height_mm / S, 9), "rotation": round(main.angle_deg, 9)}


def _critical(kind: str, p: Parsed | None, text: str, a: _Ann) -> bool:
    """Criticality from content (review D1 / item 4, R2-14), never from the structure a text sits in: the critical
    kinds; a view label stating a scale; a title-block value or parts-list cell unless its key explains it (a read
    field / column that is never a requirement: a name, a drawing number, a quantity, …); and any other text carrying
    manufacturing tokens that no non-critical class (thread / material / date / quantity) explains — or touching a
    critical structure. A general tolerance or roughness written in the title block is as critical as on the sheet."""
    if kind in gate.CRITICAL_KINDS:
        return True
    if kind == "view_label":
        return bool(p is not None and p.fields.get("scale"))
    if kind == "title":
        return a.geo.get("title_field") not in _PLAIN_TITLE_FIELDS and _semantic(p, text)
    if kind == "bom":
        return any(_semantic(parse_annotation(t, context=GrammarContext(role="bom", field=k)), t)
                   for k, t in a.geo["row"]["cells"].items() if k not in _PLAIN_BOM_COLUMNS)
    return a.touches_critical or _semantic(p, text)


def _semantic(p: Parsed | None, text: str) -> bool:
    """A text states a requirement: manufacturing tokens that no complete non-critical class explains."""
    return not (p is not None and p.kind in _NON_CRITICAL_CLASSES and p.complete) and bool(semantic_tokens(text))


def _constructs(a: _Ann) -> list[str]:
    """The unsupported constructs of a structure, one derivation for its record and for the page (R2-63): what the
    structure found (a GD&T symbol drawn as strokes, a roughness symbol without a parameter) and what the grammar
    refused to read (``Parsed.constructs``; a reading note such as a comma decimal is not a construct)."""
    return list(dict.fromkeys(a.unsupported + (a.parsed.constructs if a.parsed is not None else [])))


def _record(pg: _Page, a: _Ann, field_id: str, eid_of: dict[str, str], view: View | None,
            plan: vw.ViewPlan) -> FieldRecord:
    """The field record: the evidence established for the annotation, judged by the six conditions of the gate. Its
    targets are the features bound only while the binding is resolved: an unbound / ambiguous field claims none (C8)."""
    page = pg.ir.page
    p = a.parsed
    kind = a.record_kind or ("text" if a.kind == "leader" else a.kind)
    if kind == "text" and p is not None and p.kind == "dimension":
        kind = "dimension"  # a size text without arrows: a dimension field that is not bound
        a.binding_issues.append("no_dimension_lines")
    text = a.written()
    critical = _critical(kind, p, text, a)
    feats = [f for f in a.features if f]
    if any(f.pid not in eid_of for f in feats):  # a target must be emitted geometry, never a symbol stroke
        a.binding_issues.append("target_not_geometry")
        a.choices.append(gate.Choice("target", None))
    general = bool(a.geo.get("general"))
    unsupported = _constructs(a)
    boxes = [r.bbox for r in a.all_runs] if kind == "dimension" and a.all_runs else []
    if a.kind == "bom":
        boxes = [a.geo["box"]]
    boxes = boxes or [r.bbox for r in a.all_runs] + [_prim_bbox(pg.prims[x]) for x in a.prims]
    bbox = _bbox_union(boxes) if boxes else (0.0, 0.0, 0.0, 0.0)
    consumed = [*a.all_runs, *(r for r in a.geo.get("row_runs", []) if r not in a.all_runs)]
    corroborated = False
    if a.corroborate is not None:  # §3.4: a Ø / R prefix one reader saw, confirmed only by the geometry measured
        c = pg.prims.get(a.geo.get("circle") or "")
        corroborated = (isinstance(c, ArcP) and a.consistent is True and a.state == "resolved"
                        and ((a.corroborate == "Ø" and a.geo.get("dimtype") == "diameter" and c.full)
                             or (a.corroborate == "R" and a.geo.get("dimtype") == "radius")))
    info = ["info:general_requirement"] if general else []
    if a.geo.get("symbol_strokes"):
        info.append("info:gdt_symbol_read_from_strokes")
    if a.geo.get("lay_strokes"):
        info.append("info:lay_read_from_strokes")
    verdict = gate.evaluate(gate.Evidence(
        kind=kind, critical=critical, runs=consumed, parsed=p, binding=a.bind(), consistent=a.consistent,
        scales=gate.Scales(paper=page.paper_scale.status, view=view, sheet_source=plan.sheet_source,
                           statement=tuple(st.issues) if (st := plan.statements.get(a.eid)) is not None else ()),
        general=general,
        corroborate=a.corroborate, corroborated=corroborated, parse_issues=tuple(a.parse_issues),
        unexplained=tuple(a.unexplained), unsupported=tuple(unsupported),
        conditions=_conditions(pg, bbox, max((r.height_mm for r in a.all_runs), default=0.0), _geometry(pg, a)),
        info=info))
    targets = [TargetRef(entity_id=eid_of[f.pid], sub=f.sub) for f in feats] if verdict.binding == "resolved" else []
    readers: list[ReaderOutput] = []
    for r in consumed:
        readers += list(r.readers) or [ReaderOutput(reader=r.source, text=r.text)]
    normalized = dict(p.fields) if p is not None else {}
    # the text kinds read as one schema (validation/drawing-recognition README "Truth format"): scale {value: "1:2"}
    # (the exact parts stay in num / den), view_label {name, view_kind, scale: "2:1"}, title {key, value},
    # text {class, text}, bom {header, cells}
    if kind == "scale":
        normalized["value"] = _scale_text(normalized)
    elif kind == "view_label" and normalized.get("scale"):
        normalized["scale"] = _scale_text(normalized["scale"])
    elif kind == "title":
        normalized |= {"key": a.geo.get("title_field"), "value": text}
    elif kind == "bom":
        normalized = dict(a.geo["row"])
    elif kind == "text":
        cls = p.kind if p is not None and p.kind in _NON_CRITICAL_CLASSES else "note"
        normalized |= {"class": cls, "text": text}
    if kind == "dimension" and a.geo.get("dimtype"):
        normalized["dimtype"] = a.geo["dimtype"]
    if targets and "feature_of_size" in a.geo:  # the targets are the size's faces / circles: the frame or datum names
        normalized["feature_of_size"] = True  # its median plane / axis (ISO 5459), not a common surface of them
    if a.measured is not None:
        normalized["measured"] = round(a.measured, 6)
    return FieldRecord(
        field_id=field_id, entity_id=a.eid, kind=kind, raw=(p.raw if p is not None else text)[:400],  # type: ignore[arg-type]
        evidence=FieldEvidence(source_id="", page_id=page.page_id, page_hash=page.page_hash,
                               view_id=view.id if view is not None else None,
                               bbox=tuple(round(x, 6) for x in bbox),  # type: ignore[arg-type]
                               readers=readers[:8], primitives=(a.prims + [r.id for r in consumed])[:64]),
        normalized=normalized, candidates=a.candidates[:8],
        targets=targets[:64],  # type: ignore[arg-type]
        binding=verdict.binding, status=verdict.status, critical=critical,  # type: ignore[arg-type]
        reasons=verdict.reasons[:20])


def _scale_text(ratio: dict[str, Any] | tuple[str, str] | None) -> str | None:
    if not ratio:
        return None
    num, den = (ratio.get("num"), ratio.get("den")) if isinstance(ratio, dict) else ratio  # a bare "SCALE": no parts
    return f"{num}:{den}" if num is not None and den is not None else None


#: The lines of one view label (``DETAIL B`` over ``SCALE 2:1``) are at most one lettering height apart.
LINE_GAP_H = 1.0


def _label_lines(pg: _Page) -> None:
    """A view label written in two lines — ``DETAIL B`` over ``SCALE 2:1`` (the ASME layout), ``详图 B`` over
    ``比例 2:1`` — is one view label: a scale text that is the next line of a label without a scale (the same column,
    at most ``LINE_GAP_H`` apart), and of no other label, is that label's scale line (read after its name, as its
    ``tail``). It stays a drawn text and is never a sheet statement."""

    def name_line(a: _Ann) -> bool:
        if a.kind != "view_label" or len(a.runs) != 1 or a.tail or a.ctx.marker is not None:
            return False
        p = parse_annotation(a.runs[0].text)
        return p.kind == "view_label" and p.fields.get("view_kind") in ("view", "section", "detail") \
            and not p.fields.get("scale")

    def next_line(a: TextRun, b: TextRun) -> bool:
        h = max(a.height_mm, b.height_mm)
        gap = max(a.bbox[1] - b.bbox[3], b.bbox[1] - a.bbox[3])
        return -h / 2 < gap <= LINE_GAP_H * h and min(a.bbox[2], b.bbox[2]) > max(a.bbox[0], b.bbox[0])

    names = [a for a in pg.anns if name_line(a)]
    scales = [a for a in pg.anns if a.kind == "scale" and len(a.runs) == 1 and not a.geo.get("title_field")]
    pairs = [(n, s) for n in names for s in scales if next_line(n.runs[0], s.runs[0])]
    for n, s in pairs:
        if [q for m, q in pairs if m is n] == [s] and [m for m, q in pairs if q is s] == [n]:
            n.tail = [s.runs[0]]
            s.kind, s.record = "text", False


def _view_labels(pg: _Page) -> list[tuple[_Ann, vw.LabelItem]]:
    """The labels of section / detail / auxiliary views (not their markers), with the scale each states as read."""
    out = []
    for a in pg.anns:
        p = a.parsed
        if a.kind != "view_label" or p is None or p.kind != "view_label" \
                or p.fields.get("view_kind") not in ("view", "section", "detail"):
            continue
        sc = p.fields.get("scale") or {}
        out.append((a, vw.LabelItem(
            entity_id=a.eid, text=a.written(), bbox=_bbox_union(r.bbox for r in a.all_runs), name=p.fields.get("name"),
            view_kind=p.fields.get("view_kind", "view"),
            ratio=(sc["num"], sc["den"]) if sc.get("num") and sc.get("den") else None, exact=_exact(a),
            height=a.runs[0].height_mm)))
    return out


def _sheet_statements(pg: _Page) -> list[vw.StatedScale]:
    """The texts stating the sheet scale: by their place (the title block's scale field) or their label
    (``SCALE 1:2``). A bare ratio may be a taper; a view label's scale line is the label's."""
    out = []
    for a in pg.anns:
        p = a.parsed
        title = bool(a.geo.get("title_field"))
        if a.kind != "scale" or not a.record or not (title or (p is not None and p.fields.get("labelled"))):
            continue
        ratio = (p.fields["num"], p.fields["den"]) if p is not None and p.kind == "scale" and p.fields.get("num") \
            and p.fields.get("den") else None
        out.append(vw.StatedScale(ratio=ratio, text=a.written(), source="title_block" if title else "note",
                                  entity_id=a.eid, exact=ratio is not None and _exact(a)))
    return out


def _view_scale_record(pg: _Page, v: View, field_id: str) -> FieldRecord:
    """The scale of a view that no text governs (derived from its dimensions, or unknown) as a critical ``scale``
    field of its own, keyed by the view id (the replica keys it ``<sheet>/<view>``). Every view's scale is then a
    critical field: the others are the records of the texts that govern them (view label, title block, scale note),
    so ``drawing.recognition`` stays pending until a person confirms an unknown scale. A confirmation binds it to the
    scale of the sheet at that moment (its signature; ``normalized.dimlfac`` fixes the view's ratio to the sheet); the
    dimensions a derived scale rests on stay in the page result's view evidence (not targets: no binding). Its
    evidence is those dimensions, not text: it passes the text and parse conditions by construction."""
    ev = v.evidence
    page = pg.ir.page
    verdict = gate.evaluate(gate.Evidence(
        kind=gate.VIEW_SCALE, critical=True, runs=(), parsed=None,
        scales=gate.Scales(paper=page.paper_scale.status, view=v), conditions=_conditions(pg, v.bbox, 0.0)))
    return FieldRecord(
        field_id=field_id, entity_id=v.id, kind="scale", raw="",
        evidence=FieldEvidence(source_id="", page_id=page.page_id, page_hash=page.page_hash, view_id=v.id,
                               bbox=tuple(round(x, 6) for x in v.bbox)),  # type: ignore[arg-type]
        normalized={"value": _scale_text(v.ratio), "scale": v.scale, "scale_source": v.scale_source, "view_id": v.id,
                    "governs": [v.id], "dimlfac": v.dimlfac, "derived": ev.derived,
                    "derived_residual": ev.derived_residual, "derived_support": len(ev.derived_support),
                    "inherited_from": ev.inherited_from},
        binding="not_applicable", status=verdict.status, critical=True, reasons=verdict.reasons[:20])


def _paper(w: float, h: float) -> dict[str, Any]:
    return {"size": match_iso(w, h) or "custom", "orientation": "landscape" if w >= h else "portrait", "width_mm": w,
            "height_mm": h}


def assemble(ir: PageIR) -> PageResult:
    """Assemble one page: structures, semantics, binding, views / scales, consistency and the auto-accept gate."""
    pg = _Page(ir)
    _separate(pg)
    thin = pg.segs("continuous", thin_only=True)
    shaft_ids = {s.id for a in ir.arrows if pg.free(a.id) for s in _shafts(pg, a, thin)}
    _border(pg)
    datum_boxes = _tables(pg, shaft_ids)
    _structures(pg)
    _link_fcf_leaders(pg)
    _datums(pg, datum_boxes)
    _roughness(pg)
    _extensions(pg)  # every structure is separated now: what is left is geometry
    _assign_texts(pg)
    _classify_free_texts(pg)
    _label_lines(pg)
    # ids: geometry first (primitive order), then annotations
    eid_of: dict[str, str] = {}
    for p in [*ir.segments, *ir.arcs, *ir.curves, *ir.filled]:
        if pg.role.get(p.id) not in ("glyph", "annotation"):
            eid_of[p.id] = f"R{len(eid_of) + 1}"
    for k, a in enumerate(pg.anns):
        a.eid = f"R{len(eid_of) + k + 1}"
    for a in pg.anns:
        _parse(pg, a)
        _retype(pg, a)
    # views
    geo_items = [vw.GeomItem(pid, _prim_bbox(pg.prims[pid])) for pid in eid_of if pg.role.get(pid) is None]
    clusters, _ = vw.cluster(geo_items, width_mm=pg.W, height_mm=pg.H)
    labels = _view_labels(pg)
    labelled = vw.attach_labels(clusters, [item for _, item in labels], tol=pg.tol)
    prim_view = {pid: i for i, c in enumerate(clusters) for pid in c.ids}
    pg.open += labelled.notes
    for i, lab in labelled.own.items():
        next(a for a, item in labels if item is lab).view = i
    for a in pg.anns:
        _bind(pg, a, prim_view, clusters)
    for a in pg.anns:
        _feature_of_size(pg, a)
    _unexplained(pg)
    plan = vw.resolve_scales(clusters, labelled, _sheet_statements(pg), _scale_samples(pg))
    pg.open += plan.notes
    view_index = {v.id: i for i, v in enumerate(plan.views)}
    for a in pg.anns:  # a text stating a scale is judged on the views it governs, never on the nearest one
        if (st := plan.statements.get(a.eid)) is not None:
            a.view = view_index.get(st.judged_on) if st.judged_on is not None else None
    S = plan.sheet_scale or 1.0
    entities = _geometry_entities(pg, eid_of, S)
    conflicts: list[dict[str, Any]] = []
    records: list[FieldRecord] = []
    for a in pg.anns:
        view = plan.views[a.view] if a.view is not None else None
        _consistency(pg, a, view, plan.sheet_scale, conflicts)
        rec = _record(pg, a, f"F-{len(records) + 1}", eid_of, view, plan) if a.record else None
        if rec is not None:
            records.append(rec)
        refs = list(dict.fromkeys(t.entity_id for t in rec.targets)) if rec is not None else []
        entities.append(_entity(pg, a, refs, S, view))
    for r in records:  # contract C3: a record stating a scale names the views it governs (restating it restates them)
        if r.kind == "scale" or (r.kind == "view_label" and r.critical):
            st = plan.statements.get(r.entity_id)
            r.normalized["governs"] = st.governs if st is not None else []
    governed = {vid for st in plan.statements.values() for vid in st.governs}
    for v in plan.views:
        if v.id not in governed:  # no text governs this view's scale: it is a field of its own
            records.append(_view_scale_record(pg, v, f"F-{len(records) + 1}"))
        if v.scale_source == "unknown":
            pg.open.append(f"{v.id}: view scale unknown (no stated scale, fewer than {vw.MIN_SCALE_SUPPORT} agreeing "
                           "dimensions on a preferred scale) — its geometry is a draft")
    page = ir.page
    if page.paper_scale.status not in gate.TRUSTED_PAPER_SCALE:
        pg.open.append(f"paper scale is {page.paper_scale.status}: nothing on this page is claimed exact")
    for c in ir.conditions:
        pg.open.append(f"page condition {c.code}{'' if c.bbox is not None else ' (whole page)'}: {c.detail}"[:300])
    for a in pg.anns:
        for u in _constructs(a):
            pg.unsupported.append({"entity_id": a.eid, "kind": a.kind, "reason": f"support:{u}",
                                   "raw": a.parsed.raw if a.parsed else "",
                                   "primitives": (a.prims + [r.id for r in a.all_runs])[:20]})
    title_eids = {a.geo["title_field"]: a.eid for a in pg.anns if a.geo.get("title_field")}
    sheet = SheetInfo(scale=S, ratio=plan.sheet_ratio, scale_source=plan.sheet_source, main_view=plan.main_view,
                      **_paper(page.width_mm, page.height_mm), title_block=dict(pg.title_block),
                      title_entities=title_eids, bom_columns=pg.bom_columns, bom=pg.bom)
    return PageResult(page=page, uncertainty_mm=pg.u, sheet=sheet, views=plan.views,
                      entities=entities, records=records, conflicts=conflicts, open_questions=pg.open[:100],
                      unsupported=pg.unsupported, warnings=pg.warnings[:200], conditions=list(ir.conditions),
                      stats=page_stats(records, entities),
                      versions={"assembler": ASSEMBLER_VERSION, "grammar": GRAMMAR_VERSION, "spec": SPEC_VERSION,
                                "ir": IR_VERSION, "result": RESULT_VERSION,
                                **{f"ir.{k}": v for k, v in sorted(ir.versions.items())}})
