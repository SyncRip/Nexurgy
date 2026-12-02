"""Vector front-end (task 10-29 design §3, §4): one PDF page → :class:`~app.recognition.ir.PageIR` in paper mm.

- **Transforms.** ``pdf_pt → paper_mm`` (visible-box offset, /Rotate, /UserUnit) and ``render_px → paper_mm`` at
  :data:`VECTOR_RENDER_DPI` are stored in the page spec with their inverses. The page is read with its annotations
  flattened (as rendered); content outside the visible box is dropped with a warning.
- **Paths.** Page objects are walked through Form XObjects with composed matrices. Outlines (stroked paths) are
  geometry: lines → :class:`Seg` (a rectangle is four), a run of cubics that is the standard encoding of a circular
  arc → one :class:`ArcP` (a closed run → full circle), other cubics → :class:`CurveP` with their exact control
  points. A filled path is read shape by shape (an outer sub-path with the sub-paths inside it): small shapes filled
  with visible ink are symbols (below); a large thin filled bar is a rule (a :class:`Seg` of its width); any other
  large ink fill without an outline (a solid hatch, big outlined lettering) is not geometry and may hide text, so it is
  a raster region read like outlined text (``region_unread`` unless exact text covers it). Paper-white or transparent
  fills paint nothing of their own (but hide what they cover, below).
- **Arc recognition.** The standard encoding of an arc splits it into pieces of at most a quarter turn, each a cubic
  with end points on the circle and tangent handles of length ``4/3·tan(θ/4)·r`` (it stays within 2.7e-4·r of the
  true circle). ``fit_error_mm`` is the largest control-point distance of the source cubics from that encoding of the
  fitted circle; since a Bezier curve is a convex combination of its control points it bounds the distance between
  the source curve and the encoded arc everywhere (an analytic bound, no sampling). Accepted when ≤
  :data:`VECTOR_GEOM_TOL_MM`. PDFium keeps path coordinates as 32-bit floats, so the floor of this error is half a
  float ulp of the coordinates (≈ 1e-6 mm near the origin, ≈ 4e-5 mm at A0 extents).
- **Small ink fills** (≤ :data:`SMALL_FILL_MM`): a triangle with a unique shortest side → :class:`Arrow` (tip = the
  vertex opposite that side); shapes that sit in lines of text (:func:`app.recognition.ocr.text_lines`, the one
  grouping primitive), or have holes, are **glyph outlines** (text drawn as filled curves, N30): never geometry, their
  regions go to ``raster_regions`` for OCR with a warning; other small fills → :class:`FilledP`.
- **Stroked lettering** (single-line / SHX fonts) is found by the same structure: small stroked cells (strokes that
  touch) in a line of text with at least two cells that are letters rather than plain closed shapes are glyph
  outlines too, never geometry (an O or Ø ring of such lettering is never a hole).
- **Text.** The PDF characters become :class:`TextRun` s grouped by baseline and angle and split at large gaps,
  exact by construction (``agreed``, reader ``pdf_text``). A character is visible when it is painted: its render mode
  draws it and the page shows it — the page rendered with and without the text differs in its box — so text under a
  later fill or image (a wipeout, a scan over its OCR layer), in paper colour or outside its clip is invisible.
  Invisible text is kept as an unagreed candidate (reader ``pdf_hidden_text``) and its region goes to OCR; runs with
  characters that have no Unicode mapping are not text of record, only their region goes to OCR.
- **Images** become raster regions; a page with images and vector content is ``mixed``. :func:`merge_ocr_texts` adds
  the OCR runs read in the raster regions, pairing them with PDF text by position so nothing counts twice.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import ctypes
import itertools
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

import cv2
import numpy as np
import pypdfium2.raw as pdfium_c

from ..cad.annotation_spec import BBox, ReaderOutput
from .ir import (
    P2,
    ArcP,
    Arrow,
    Char,
    CurveP,
    FilledP,
    PageIR,
    PageCondition,
    PageKind,
    PageSpec,
    PaperScale,
    RasterRegion,
    Seg,
    TextRun,
    canonical,
    inverse3,
    matmul,
)
from .ocr import capitals, coalesce_conditions, connected, glyph_ring, in_words, text_lines
from .profile import GLYPH_MAX_MM, VECTOR_GEOM_TOL_MM, VECTOR_RENDER_DPI, VECTOR_UNCERTAINTY_FLOOR_MM
from .source import (
    PDFIUM_VERSION,
    PYPDFIUM_VERSION,
    Matrix,
    Source,
    _render,
    _render_plan,
    iter_page_objects,
    object_matrix,
    open_pdf_page,
    pdf_to_paper,
    pdf_transform,
    render_transform,
)

EXTRACTOR_VERSION = "pdf_vector/6"

#: Filled shapes up to this size (mm) are symbols or glyphs (arrowheads, dots, outlined text): half again the tallest
#: glyph (a Ø or a bracket stands out of its line).
SMALL_FILL_MM = 1.5 * GLYPH_MAX_MM
#: A large filled shape this thin (mm) is a rule: a line drawn as a filled bar (an underline, a thick border).
RULE_MAX_MM = 2.0
#: A large fill lighter than mid grey (relative luminance, 0–255) is a tint — a shaded title-block cell, a highlighted
#: zone — painted behind the drawing: no geometry, and counted in a warning. Lightness alone never makes ink paper: a
#: small fill (≤ SMALL_FILL_MM: an arrowhead, a glyph, a dot) is ink in any colour; only a paper-white or transparent
#: fill is a mask
TINT_LUMINANCE = 128.0
_SHAPE_TOL_MM = 0.05  # two glyph outlines' edges agree within this (fonts overshoot a little)
_ARROW_BASE_MARGIN = 0.05  # an arrowhead's base is ≥ 5 % shorter than both flanks, so its direction is defined
_GLYPH_MARGIN = 0.25  # region margin around a glyph group, × its glyph height
_RUN_GAP = 1.0  # a text run splits where the gap along the baseline exceeds one em
_RUN_BACKSTEP = 0.5  # … or where the next character starts half an em behind the previous one
_BASELINE_TOL = 0.25  # baseline offset tolerated inside a run, × em
_ANGLE_TOL_DEG = 1.0
_DUP_OVERLAP = 0.5  # text boxes pair when they share at least half of the relevant box
_FLATTEN = 8  # samples per cubic when a small fill is stored as a polygon
_MAX_RUN_CHARS = 400
_MAX_REGIONS = 200
_INVISIBLE_MODES = (pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE, pdfium_c.FPDF_TEXTRENDERMODE_CLIP)
#: Text visibility: the page is rendered at this resolution (at most VISIBILITY_MAX_PX pixels) with and without its
#: text; a character whose box changes in fewer than VISIBLE_SHARE of its pixels (by more than VISIBLE_STEP grey
#: levels) is not seen on the page.
VISIBILITY_DPI = 200.0
VISIBILITY_MAX_PX = 24_000_000
VISIBLE_SHARE = 0.05
VISIBLE_STEP = 32
#: A character whose box a later opaque fill or image covers by this share is partly painted over (a wipeout over half
#: an 8 shows a 3): never exact.
COVERED_SHARE = 0.1
#: PDFium merges a character with an identical one an earlier text object draws at the same place (a correction written
#: over the value it replaces), so the run it reports for the later object is not what that object paints. A text
#: object lost characters when its own extent, or a gap between the advances PDFium reports for it, leaves at least
#: this much (× em) open and another object's character stands in that opening on its baseline.
_LOST_EM = 0.2

HIDDEN_TEXT_READER = "pdf_hidden_text"


# --------------------------------------------------------------------------------------------------------------------
# small geometry helpers (paper mm)
# --------------------------------------------------------------------------------------------------------------------


def _apply(m: list[float], x: float, y: float) -> P2:
    return (m[0] * x + m[1] * y + m[2], m[3] * x + m[4] * y + m[5])


def _linear_scale(m: list[float]) -> float:
    return math.sqrt(abs(m[0] * m[4] - m[1] * m[3]))


def _to_paper(to_mm: list[float], matrix: Matrix) -> list[float]:
    a, b, c, d, e, f = matrix  # PDF order → row-major 3×3
    return matmul(to_mm, [a, c, e, b, d, f, 0.0, 0.0, 1.0])


def _bbox(points: Iterable[P2]) -> BBox:
    xs, ys = zip(*points, strict=True)
    return (min(xs), min(ys), max(xs), max(ys))


def _union(boxes: Iterable[BBox]) -> BBox:
    x0, y0, x1, y1 = zip(*boxes, strict=True)
    return (min(x0), min(y0), max(x1), max(y1))


def _clip(box: BBox, width: float, height: float) -> BBox | None:
    x0, y0, x1, y1 = max(box[0], 0.0), max(box[1], 0.0), min(box[2], width), min(box[3], height)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _area(box: BBox) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection(a: BBox, b: BBox) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _overlap(a: BBox, b: BBox) -> float:
    """Intersection area over the smaller box's area (0 for a degenerate box)."""
    small = min(_area(a), _area(b))
    return _intersection(a, b) / small if small > 0 else 0.0


def _cover(a: BBox, b: BBox) -> float:
    """The fraction of ``b`` covered by ``a`` (0 for a degenerate ``b``)."""
    return _intersection(a, b) / _area(b) if _area(b) > 0 else 0.0


#: The kind a merged region keeps (OCR runs take ``ocr`` from all three; only glyph outlines differ and are never merged).
_REGION_RANK = {"image": 0, "hidden_text": 1, "unmapped_text": 2}


def _merge_regions(regions: list[RasterRegion], gap: float = 0.0) -> list[RasterRegion]:
    """Union regions that overlap or lie within ``gap`` of each other until none do (image strips → one region, an
    OCR layer over its image → that image), so no area is read twice."""
    out = list(regions)
    merged = True
    while merged:
        merged = False
        for i in range(len(out)):
            for j in range(i + 1, len(out)):
                a, b = out[i].bbox, out[j].bbox
                if a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]:
                    kind = min(out[i].kind, out[j].kind, key=_REGION_RANK.__getitem__)
                    out[i] = RasterRegion(kind=kind, bbox=_union((a, b)))
                    del out[j]
                    merged = True
                    break
            if merged:
                break
    return out


def _angle_deg(dx: float, dy: float) -> float:
    a = math.degrees(math.atan2(dy, dx))
    return a + 360.0 if a <= -180.0 else a


# --------------------------------------------------------------------------------------------------------------------
# coordinate quantisation (the page's positional uncertainty)
# --------------------------------------------------------------------------------------------------------------------

#: Grids a writer may round content-stream coordinates to (units of the content stream), coarsest first: decimal
#: and binary steps (a writer drawing in integer device units under a scaling matrix, ``0.12 0 0 0.12 0 0 cm``, rounds
#: to 1; one writing 1/64 pt to 0.015625).
_GRIDS = tuple(sorted({10.0 ** -k for k in range(0, 7)} | {2.0 ** -k for k in range(1, 11)}, reverse=True))
_QUANT_SAMPLES = 20_000  # coordinates kept per scale (a stride over the whole page, never only its first ones)
_QUANT_MIN = 32  # fewer coordinates say nothing about a grid: the floor stands


@dataclass
class _Coords:
    """The coordinates written under one scale to paper mm, sampled across the whole page."""

    scale: float
    values: list[float] = field(default_factory=list)
    seen: int = 0
    stride: int = 1

    def add(self, x: float, y: float) -> None:
        self.seen += 1
        if self.seen % self.stride:
            return
        self.values += (x, y)
        if len(self.values) >= 2 * _QUANT_SAMPLES:  # thin out (every other point) and sample half as often
            self.values = [v for k in range(0, len(self.values), 4) for v in self.values[k:k + 2]]
            self.stride *= 2

    def grid(self) -> float | None:
        """The grid every coordinate lies on, within float32 rounding of the written number: the coarsest grid of
        :data:`_GRIDS` they fit that float32 can still tell (coordinates this many would fit it by their rounding
        alone with a chance under one in a million), then its step times the greatest common divisor of their
        multiples of it (a 0.2-unit writer is not a 0.1-unit one), at most one unit; None when no such grid holds
        (float32 is then the only quantisation)."""
        v = np.abs(np.asarray(self.values, dtype=np.float64))
        tol = np.maximum(v * 2.0 ** -23, 1e-12)
        for q in _GRIDS:
            if float(np.log(np.minimum(1.0, 2 * tol / q)).sum()) > math.log(1e-6):
                break  # float32 rounding alone would put them on it: no finer grid can be told either
            k = np.round(v / q)
            if np.all(np.abs(v / q - k) * q <= tol):
                step = int(np.gcd.reduce(k.astype(np.int64))) if len(k) else 1
                return min(1.0, q * max(step, 1))
        return None


@dataclass
class _Quantisation:
    """The path coordinates as written (before any matrix; PDFium keeps them as 32-bit floats), per scale from those
    units to paper mm: each matrix scale is its own writer's grid (a page may mix them)."""

    by_scale: dict[float, _Coords] = field(default_factory=dict)

    def add(self, x: float, y: float, m: list[float]) -> None:
        scale = _linear_scale(m)
        key = float(f"{scale:.9g}")
        coords = self.by_scale.get(key)
        if coords is None:
            coords = self.by_scale[key] = _Coords(scale)
        coords.add(x, y)

    def uncertainty_mm(self) -> tuple[float, str]:
        """D3: the positional uncertainty of the page's geometry — one step of the coordinate grid in paper mm (two
        rounded points of one join differ by up to a step per axis), the largest over the page's scales (each
        measured in its own units), at least :data:`VECTOR_UNCERTAINTY_FLOOR_MM`."""
        best: tuple[float, str] | None = None
        for c in self.by_scale.values():
            if len(c.values) < _QUANT_MIN or c.scale <= 0:
                continue
            q = c.grid()
            step = q if q is not None else float(np.abs(np.asarray(c.values)).max()) * 2.0 ** -23
            how = f"coordinates on a {q:g}-unit grid" if q is not None else "float32 coordinates"
            u = step * c.scale
            if best is None or u > best[0]:
                best = (u, f"{how} × {c.scale:.4g} mm/unit")
        if best is None:
            return VECTOR_UNCERTAINTY_FLOOR_MM, "too few coordinates to measure a grid; the floor"
        return max(VECTOR_UNCERTAINTY_FLOOR_MM, best[0]), best[1]


# --------------------------------------------------------------------------------------------------------------------
# reading paths
# --------------------------------------------------------------------------------------------------------------------


@dataclass
class _Sub:
    pieces: list[tuple[P2, ...]] = field(default_factory=list)  # (p0, p1) line or (p0, c1, c2, p3) cubic

    @property
    def points(self) -> list[P2]:
        return [p for piece in self.pieces for p in piece]


@dataclass
class _Path:
    ref: str
    subs: list[_Sub]
    fill: bool  # filled with visible paint (not paper white, not transparent)
    stroke: bool
    width_mm: float
    dash: list[float] | None
    color: tuple[int, int, int] | None
    light: bool = False  # the fill is lighter than TINT_LUMINANCE: its large shapes are tints

    @cached_property
    def bbox(self) -> BBox:
        return _bbox(p for sub in self.subs for p in sub.points)


def _read_path(obj: Any, m: list[float], ref: str, quant: _Quantisation) -> _Path | None:
    fill_mode, stroke = ctypes.c_int(), ctypes.c_int()
    pdfium_c.FPDFPath_GetDrawMode(obj, fill_mode, stroke)
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    known = pdfium_c.FPDFPageObj_GetFillColor(obj, r, g, b, a)
    paper = known and (a.value == 0 or (r.value, g.value, b.value) == (255, 255, 255))
    light = bool(known) and 0.2126 * r.value + 0.7152 * g.value + 0.0722 * b.value >= TINT_LUMINANCE
    ink = fill_mode.value != pdfium_c.FPDF_FILLMODE_NONE and not paper
    if not ink and not stroke.value:
        return None  # clipping path, or a paper-white / transparent mask: nothing to read
    subs: list[_Sub] = []
    x, y = ctypes.c_float(), ctypes.c_float()
    start = last = (0.0, 0.0)
    pending: list[P2] = []
    for k in range(pdfium_c.FPDFPath_CountSegments(obj)):
        seg = pdfium_c.FPDFPath_GetPathSegment(obj, k)
        pdfium_c.FPDFPathSegment_GetPoint(seg, x, y)
        quant.add(x.value, y.value, m)
        p = _apply(m, x.value, y.value)
        kind = pdfium_c.FPDFPathSegment_GetType(seg)
        if kind == pdfium_c.FPDF_SEGMENT_MOVETO or not subs:
            subs.append(_Sub())
            start = last = p
            pending = []
            if kind == pdfium_c.FPDF_SEGMENT_MOVETO:
                continue
        if kind == pdfium_c.FPDF_SEGMENT_LINETO:
            subs[-1].pieces.append((last, p))
            last = p
        elif kind == pdfium_c.FPDF_SEGMENT_BEZIERTO:
            pending.append(p)
            if len(pending) == 3:
                subs[-1].pieces.append((last, *pending))
                last, pending = pending[2], []
        if pdfium_c.FPDFPathSegment_GetClose(seg) and not pending:
            if math.dist(last, start) > 1e-9:
                subs[-1].pieces.append((last, start))
            last = start
    subs = [s for s in subs if s.pieces]
    if not subs:
        return None
    scale = _linear_scale(m)
    width = ctypes.c_float()
    pdfium_c.FPDFPageObj_GetStrokeWidth(obj, width)
    dash = None
    n_dash = pdfium_c.FPDFPageObj_GetDashCount(obj)
    if n_dash > 0:
        arr = (ctypes.c_float * n_dash)()
        if pdfium_c.FPDFPageObj_GetDashArray(obj, arr, n_dash) and any(v > 0 for v in arr):
            dash = [max(0.0, v) * scale for v in arr]
    color = (r.value, g.value, b.value) if pdfium_c.FPDFPageObj_GetStrokeColor(obj, r, g, b, a) else None
    return _Path(ref=ref, subs=subs, fill=ink, stroke=bool(stroke.value), width_mm=max(0.0, width.value) * scale,
                 dash=dash, color=color, light=ink and light)


# --------------------------------------------------------------------------------------------------------------------
# arcs
# --------------------------------------------------------------------------------------------------------------------


def _canonical(center: P2, r: float, a0: float, sweep: float) -> tuple[P2, P2, P2, P2]:
    """Control points of the standard cubic for the arc from angle ``a0`` sweeping ``sweep`` radians (CCW > 0)."""
    cx, cy = center
    a1 = a0 + sweep
    k = 4.0 / 3.0 * math.tan(sweep / 4.0) * r
    p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
    p3 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
    return p0, (p0[0] - k * math.sin(a0), p0[1] + k * math.cos(a0)), \
        (p3[0] + k * math.sin(a1), p3[1] - k * math.cos(a1)), p3


def _sweep(center: P2, cubic: tuple[P2, ...], ccw: bool) -> tuple[float, float]:
    """Start angle and signed sweep of a cubic's end points around ``center``."""
    (x0, y0), (x3, y3) = cubic[0], cubic[3]
    a0 = math.atan2(y0 - center[1], x0 - center[0])
    a3 = math.atan2(y3 - center[1], x3 - center[0])
    return a0, ((a3 - a0) % math.tau if ccw else -((a0 - a3) % math.tau))


def _encoding_error(cubic: tuple[P2, ...], center: P2, r: float, ccw: bool) -> float:
    """Largest control-point distance from the standard encoding of the arc around (``center``, ``r``). The standard
    encoding splits arcs into pieces of at most a quarter turn, which keeps it within 2.7e-4·r of the circle; a
    longer single cubic is not a circle encoding however well its handles match (``inf``)."""
    a0, sweep = _sweep(center, cubic, ccw)
    if not 1e-12 < abs(sweep) <= math.pi / 2 + 1e-9:
        return math.inf
    return max(math.dist(p, q) for p, q in zip(cubic, _canonical(center, r, a0, sweep), strict=True))


@dataclass
class _ArcFit:
    center: P2
    r: float
    ccw: bool
    error: float


def _fit_cubic(cubic: tuple[P2, ...]) -> _ArcFit | None:
    """The circle whose canonical encoding this cubic is: centre = intersection of the end-point normals."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = cubic
    t0, t3 = (x1 - x0, y1 - y0), (x3 - x2, y3 - y2)
    n0, n3 = (-t0[1], t0[0]), (-t3[1], t3[0])
    det = n0[1] * n3[0] - n0[0] * n3[1]
    if abs(det) <= 1e-12 * max(1e-30, math.hypot(*n0) * math.hypot(*n3)):
        return None  # parallel normals: a straight or half-turn cubic is not taken as an arc
    dx, dy = x3 - x0, y3 - y0
    s = (dy * n3[0] - dx * n3[1]) / det
    center = (x0 + s * n0[0], y0 + s * n0[1])
    r = (math.dist(center, (x0, y0)) + math.dist(center, (x3, y3))) / 2.0
    if r <= 1e-9:
        return None
    ccw = (x0 - center[0]) * t0[1] - (y0 - center[1]) * t0[0] > 0
    err = _encoding_error(cubic, center, r, ccw)
    return _ArcFit(center, r, ccw, err) if err <= VECTOR_GEOM_TOL_MM else None


def _common_fit(cubics: Sequence[tuple[P2, ...]], fits: Sequence[_ArcFit]) -> _ArcFit:
    center = (sum(f.center[0] for f in fits) / len(fits), sum(f.center[1] for f in fits) / len(fits))
    r = sum(f.r for f in fits) / len(fits)
    ccw = fits[0].ccw
    return _ArcFit(center, r, ccw, max(_encoding_error(c, center, r, ccw) for c in cubics))


def _arc_runs(cubics: list[tuple[P2, ...]]) -> list[tuple[list[tuple[P2, ...]], _ArcFit | None]]:
    """Split consecutive cubics into maximal runs encoding one circle (with their common fit) and single curves."""
    fits = [_fit_cubic(c) for c in cubics]
    out: list[tuple[list[tuple[P2, ...]], _ArcFit | None]] = []
    i = 0
    while i < len(cubics):
        fit = fits[i]
        if fit is None:
            out.append(([cubics[i]], None))
            i += 1
            continue
        j = i + 1
        while j < len(cubics):
            nxt = fits[j]
            if nxt is None or nxt.ccw != fit.ccw:
                break
            candidate = _common_fit(cubics[i:j + 1], [f for f in fits[i:j + 1] if f is not None])
            if candidate.error > VECTOR_GEOM_TOL_MM:
                break
            fit, j = candidate, j + 1
        out.append((cubics[i:j], fit))
        i = j
    return out


def _arc_primitive(cubics: list[tuple[P2, ...]], fit: _ArcFit, gid: str, path: _Path, ref: str) -> ArcP:
    total = sum(_sweep(fit.center, c, fit.ccw)[1] for c in cubics)
    full = abs(total) * fit.r >= math.tau * fit.r - VECTOR_GEOM_TOL_MM
    a_first = _sweep(fit.center, cubics[0], fit.ccw)[0]
    start = a_first if total > 0 else a_first + total
    start_deg = math.degrees(start) % 360.0
    return ArcP(id=gid, source_ref=ref, center=fit.center, radius=fit.r, full=full,
                start_deg=0.0 if full else start_deg,
                end_deg=360.0 if full else (start_deg + math.degrees(abs(total))) % 360.0,
                width_mm=path.width_mm, dash=path.dash, fit_error_mm=fit.error)


# --------------------------------------------------------------------------------------------------------------------
# small fills: arrows, glyph outlines, filled symbols
# --------------------------------------------------------------------------------------------------------------------


def _polygon(sub: _Sub, steps: int = _FLATTEN) -> list[P2]:
    pts: list[P2] = [sub.pieces[0][0]]
    for piece in sub.pieces:
        if len(piece) == 2:
            pts.append(piece[1])
            continue
        p0, c1, c2, p3 = piece
        for k in range(1, steps + 1):
            t = k / steps
            u = 1.0 - t
            pts.append((u ** 3 * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * p3[0],
                        u ** 3 * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * p3[1]))
    dedup = [p for i, p in enumerate(pts) if i == 0 or math.dist(p, pts[i - 1]) > 1e-9]
    if len(dedup) > 1 and math.dist(dedup[0], dedup[-1]) <= 1e-9:
        dedup.pop()
    return dedup


def _triangle(path: _Path) -> list[P2] | None:
    if len(path.subs) != 1 or any(len(p) != 2 for p in path.subs[0].pieces):
        return None
    pts = _polygon(path.subs[0])
    if len(pts) != 3:
        return None
    (ax, ay), (bx, by), (cx, cy) = pts
    return pts if abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) > 1e-12 else None


def _arrowhead(pts: list[P2]) -> tuple[P2, P2, float] | None:
    """``(tip, direction, size)``: the tip is the vertex opposite the unique shortest side, the direction runs from
    that side's midpoint toward the tip. ``None`` when no side is clearly shortest (e.g. a filled datum triangle)."""
    sides = sorted((math.dist(pts[(i + 1) % 3], pts[(i + 2) % 3]), i) for i in range(3))
    (short, tip), (second, _) = sides[0], sides[1]
    if short > (1.0 - _ARROW_BASE_MARGIN) * second:
        return None
    b, c = pts[(tip + 1) % 3], pts[(tip + 2) % 3]
    mid = ((b[0] + c[0]) / 2, (b[1] + c[1]) / 2)
    t = pts[tip]
    return t, (t[0] - mid[0], t[1] - mid[1]), math.dist(t, mid)


def _shapes(path: _Path) -> list[_Path]:
    """A filled path read shape by shape: each outer sub-path with the sub-paths directly inside it (its holes — a
    glyph's counter, a ring's inside — whatever the fill rule). One compound path may hold a line of outlined text,
    its underline and a chain of arrowheads; each shape is classified on its own."""
    if len(path.subs) == 1:
        return [path]
    polys = [np.asarray(_polygon(sub), dtype=np.float32) for sub in path.subs]
    boxes = [_bbox(map(tuple, poly)) for poly in polys]  # type: ignore[arg-type]

    def inside(i: int, j: int) -> bool:  # sub-path i lies within sub-path j
        bi, bj = boxes[i], boxes[j]
        if not (bj[0] <= bi[0] and bj[1] <= bi[1] and bi[2] <= bj[2] and bi[3] <= bj[3]) or _area(bi) >= _area(bj):
            return False
        x, y = polys[i][0]
        return len(polys[j]) >= 3 and cv2.pointPolygonTest(polys[j].reshape(-1, 1, 2), (float(x), float(y)),
                                                           False) >= 0

    holders = [[j for j in range(len(polys)) if j != i and inside(i, j)] for i in range(len(polys))]
    shapes: dict[int, list[int]] = {}
    for i, hs in enumerate(holders):
        if len(hs) % 2 == 0:  # an outer sub-path (or an island in a hole): a shape of its own
            shapes.setdefault(i, []).insert(0, i)
        else:  # a hole of the smallest sub-path holding it
            shapes.setdefault(min(hs, key=lambda j: _area(boxes[j])), []).append(i)
    return [_Path(ref=f"{path.ref} shape {k}", subs=[path.subs[i] for i in members], fill=True, stroke=path.stroke,
                  width_mm=path.width_mm, dash=path.dash, color=path.color) for k, members in enumerate(shapes.values())]


def _rule(shape: _Path) -> Seg | None:
    """A large filled shape that is a thin bar (no holes, its area the area of its oriented box): a rule — a line
    drawn as a filled rectangle (an underline, a thick border) — as a :class:`Seg` of its thickness."""
    if len(shape.subs) != 1:
        return None
    pts = np.asarray(_polygon(shape.subs[0]), dtype=np.float32)
    if len(pts) < 3:
        return None
    (cx, cy), (w, h), ang = cv2.minAreaRect(pts.reshape(-1, 1, 2))
    thin, long = min(w, h), max(w, h)
    if thin > RULE_MAX_MM or long < 4 * thin or abs(cv2.contourArea(pts)) < 0.9 * w * h:
        return None
    t = math.radians(ang if w >= h else ang + 90)
    dx, dy = math.cos(t) * long / 2, math.sin(t) * long / 2
    return Seg(id="g0", source_ref=shape.ref, p1=(cx - dx, cy - dy), p2=(cx + dx, cy + dy), width_mm=thin,
               color=shape.color)


def _glyph_lines(boxes: Sequence[BBox]) -> tuple[list[tuple[str, list[int]]], list[int]]:
    """The lines of text among shapes, as the raster glyph ink has them (:func:`app.recognition.ocr.text_lines`,
    along rows and along columns, each on its own — a shape may be in a row and in a column, two lines never merge
    through it), and the shapes on no line."""
    lines = [(axis, g) for axis in ("row", "column") for g in text_lines(boxes, axis=axis)  # type: ignore[arg-type]
             if len(g) >= 2]
    on = {i for _, g in lines for i in g}
    return lines, [i for i in range(len(boxes)) if i not in on]


def _region_boxes(boxes: list[BBox]) -> list[BBox]:
    """Region boxes that overlap merged into one (no ink is read twice)."""
    groups = connected(len(boxes), ((i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes))
                                    if _intersection(boxes[i], boxes[j]) > 0))
    return [_union(boxes[i] for i in g) for g in groups]


def _margin(box: BBox, h: float) -> BBox:
    return box[0] - _GLYPH_MARGIN * h, box[1] - _GLYPH_MARGIN * h, box[2] + _GLYPH_MARGIN * h, box[3] + _GLYPH_MARGIN * h


def _lettering(paths: list[_Path]) -> tuple[list[_Path], list[BBox]]:
    """Stroked lettering (single-line / SHX fonts drawn as strokes) found by its structure: small strokes that touch
    make a cell, and a line of text (:func:`_glyph_lines`) with at least two cells that are letters is lettering —
    its letters and the cells its words tie to them (:func:`app.recognition.ocr.in_words`; an O, a 0 of the words).
    Those are read like outlined text (regions returned) and never geometry: a letter O's ring is not a hole. A letter
    has strokes with free ends, or is a closed figure that is not convex (a B drawn as one closed polyline); a convex
    closed figure (a box, a hexagon) and one straight stroke (a 1, a frame divider) vouch for nothing and stay geometry
    unless a word ties them in; a ring is tied in only at a glyph's size (:func:`app.recognition.ocr.glyph_ring`), a
    ring with its centre lines never: a row of holes beside its tag stays geometry. The paths that are not lettering
    are returned for the geometry."""
    small = [p for p in paths if p.dash is None and max(p.bbox[2] - p.bbox[0], p.bbox[3] - p.bbox[1]) <= GLYPH_MAX_MM]
    if len(small) < 2:
        return paths, []
    boxes = [p.bbox for p in small]
    pad = 0.05  # mm: strokes of one letter meet
    order = sorted(range(len(small)), key=lambda i: boxes[i][0])

    def touching() -> Iterator[tuple[int, int]]:
        for k, i in enumerate(order):
            for j in order[k + 1:]:
                if boxes[j][0] > boxes[i][2] + pad:
                    break
                if boxes[j][1] <= boxes[i][3] + pad and boxes[i][1] <= boxes[j][3] + pad:
                    yield i, j

    members = connected(len(small), touching())
    cell_boxes = [_union(boxes[i] for i in m) for m in members]
    kinds = [_cell_kind([small[i] for i in m]) for m in members]
    lettered: set[int] = set()
    regions: list[BBox] = []
    for axis, g in _glyph_lines(cell_boxes)[0]:
        flags = np.array([kinds[c] == "letter" for c in g])
        if flags.sum() < 2:
            continue
        b = np.array([cell_boxes[c] for c in g])
        a0, a1, c0, c1 = (b[:, 0], b[:, 2], b[:, 1], b[:, 3]) if axis == "row" else (b[:, 1], b[:, 3], b[:, 0], b[:, 2])
        cap = capitals(c0[flags], c1[flags], -1 if axis == "row" else None, tol=_SHAPE_TOL_MM)  # paper y is up
        drawn = np.array([kinds[c] == "drawn" or (kinds[c] == "ring" and not glyph_ring(c1[k] - c0[k], cap))
                          for k, c in enumerate(g)])
        words = [c for c, w in zip(g, in_words(a0, a1, flags, cap, drawn), strict=True) if w]
        for c in words:
            lettered.update(members[c])
        regions.append(_margin(_union(cell_boxes[c] for c in words), cap))
    gone = {id(small[i]) for i in lettered}
    return [p for p in paths if id(p) not in gone], _region_boxes(regions)


def _cell_kind(cell: list[_Path]) -> str:
    """What a cell of touching strokes is (:func:`_lettering`): ``letter``; ``drawn`` (a ring with its centre lines —
    two strokes crossing at its centre — is a drawn hole); ``ring`` (a lone circle: an O, a °, or a hole, as its size
    says); or ``mark`` (anything else: one stroke, a convex closed figure, a ring with strokes running far beyond it).
    Rings and marks are lettering only when a word ties them in."""
    pieces = [pc for p in cell for sub in p.subs for pc in sub.pieces]
    box = _union(p.bbox for p in cell)
    size = max(box[2] - box[0], box[3] - box[1])
    rings = [ring for p in cell for ring in _circles_of(p)]
    if len(rings) == 1 and all(len(pc) == 4 for pc in pieces):
        return "ring"
    if size > GLYPH_MAX_MM or len(pieces) < 2:
        return "mark"  # one straight stroke (a 1, an I, a frame divider) vouches for nothing
    for (cx, cy), r in rings:
        through = [pc for pc in pieces if len(pc) == 2 and _passes(pc, (cx, cy), 0.1 * r)]
        if len({round(math.degrees(math.atan2(pc[1][1] - pc[0][1], pc[1][0] - pc[0][0])) % 180) // 10
                for pc in through}) >= 2:
            return "drawn"
    ends: dict[tuple[float, float], int] = {}
    for pc in pieces:
        for q in (pc[0], pc[-1]):
            key = (round(q[0], 2), round(q[1], 2))
            ends[key] = ends.get(key, 0) + 1
    if all(n % 2 == 0 for n in ends.values()):  # a closed figure: a letter only if it is not convex
        pts = np.array([q for pc in pieces for q in pc], dtype=np.float32)
        hull = cv2.convexHull(pts.reshape(-1, 1, 2))
        convex = all(cv2.pointPolygonTest(hull, (float(x), float(y)), True) <= 0.05 * size
                     for x, y in (_mid(pc) for pc in pieces))
        return "mark" if convex else "letter"
    return "letter" if all(2 * r >= 0.6 * size for _, r in rings) else "mark"


def _passes(seg: tuple[P2, ...], c: P2, tol: float) -> bool:
    """Whether a straight stroke runs through point ``c`` (within ``tol``, between its ends)."""
    (x0, y0), (x1, y1) = seg[0], seg[-1]
    dx, dy = x1 - x0, y1 - y0
    length2 = dx * dx + dy * dy
    if length2 <= 0:
        return False
    t = ((c[0] - x0) * dx + (c[1] - y0) * dy) / length2
    return 0.0 < t < 1.0 and abs((c[0] - x0) * dy - (c[1] - y0) * dx) / math.sqrt(length2) <= tol


def _mid(piece: tuple[P2, ...]) -> P2:
    """The middle point of a line (two points) or a cubic (four)."""
    if len(piece) == 2:
        return ((piece[0][0] + piece[1][0]) / 2, (piece[0][1] + piece[1][1]) / 2)
    p0, p1, p2, p3 = piece
    return ((p0[0] + 3 * p1[0] + 3 * p2[0] + p3[0]) / 8, (p0[1] + 3 * p1[1] + 3 * p2[1] + p3[1]) / 8)


def _circles_of(path: _Path) -> list[tuple[P2, float]]:
    """The full circles (canonical arc encodings: centre, radius) among a stroked path's sub-paths."""
    out = []
    for sub in path.subs:
        cubics = [pc for pc in sub.pieces if len(pc) == 4]
        if len(cubics) != len(sub.pieces) or not cubics:
            continue
        for run, fit in _arc_runs(cubics):
            if fit is not None and abs(sum(_sweep(fit.center, c, fit.ccw)[1] for c in run)) * fit.r \
                    >= math.tau * fit.r - VECTOR_GEOM_TOL_MM:
                out.append((fit.center, fit.r))
    return out


# --------------------------------------------------------------------------------------------------------------------
# text
# --------------------------------------------------------------------------------------------------------------------


@dataclass
class _Ch:
    c: str
    box: BBox
    origin: P2
    direction: P2  # unit reading direction in paper mm
    angle: float
    height: float  # em size in mm
    font: str | None
    hidden: bool
    unmapped: bool
    generated: bool = False
    obj: int = 0  # the text object that paints it (its handle's address)
    loose: BBox = (0.0, 0.0, 0.0, 0.0)  # its advance box (origin to origin along the baseline)


def _font_name(textpage: Any, i: int) -> str | None:
    n = pdfium_c.FPDFText_GetFontInfo(textpage, i, None, 0, None)
    if n <= 1:
        return None
    buf = ctypes.create_string_buffer(n)
    pdfium_c.FPDFText_GetFontInfo(textpage, i, buf, n, None)
    return buf.value.decode("utf-8", errors="replace")[:120] or None


def _read_chars(textpage: Any, to_mm: list[float]) -> list[_Ch | None]:
    """The page characters in reading order; ``None`` marks a line break PDFium inserted."""
    s = _linear_scale(to_mm)
    out: list[_Ch | None] = []
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    ox, oy = ctypes.c_double(), ctypes.c_double()
    loose = pdfium_c.FS_RECTF()
    for i in range(pdfium_c.FPDFText_CountChars(textpage)):
        code = pdfium_c.FPDFText_GetUnicode(textpage, i)
        generated = bool(pdfium_c.FPDFText_IsGenerated(textpage, i))
        if generated and code in (0x0A, 0x0D):
            out.append(None)
            continue
        if generated:
            out.append(_Ch(" ", (0.0, 0.0, 0.0, 0.0), (0.0, 0.0), (1.0, 0.0), 0.0, 0.0, None, False, False, True))
            continue
        pdfium_c.FPDFText_GetCharBox(textpage, i, left, right, bottom, top)
        pdfium_c.FPDFText_GetCharOrigin(textpage, i, ox, oy)
        m = pdfium_c.FS_MATRIX()
        pdfium_c.FPDFText_GetMatrix(textpage, i, m)
        size = pdfium_c.FPDFText_GetFontSize(textpage, i)
        dx, dy = to_mm[0] * m.a + to_mm[1] * m.b, to_mm[3] * m.a + to_mm[4] * m.b  # reading direction in paper mm
        norm = math.hypot(dx, dy) or 1.0
        em = size * abs(m.a * m.d - m.b * m.c) / (math.hypot(m.a, m.b) or 1.0) * s
        obj = pdfium_c.FPDFText_GetTextObject(textpage, i)
        hidden = bool(obj) and pdfium_c.FPDFTextObj_GetTextRenderMode(obj) in _INVISIBLE_MODES
        unmapped = (bool(pdfium_c.FPDFText_HasUnicodeMapError(textpage, i)) or code in (0, 0xFFFD, 0xFFFE)
                    or 0xD800 <= code <= 0xDFFF or 0xE000 <= code <= 0xF8FF)
        corners = [_apply(to_mm, x, y) for x in (left.value, right.value) for y in (bottom.value, top.value)]
        pdfium_c.FPDFText_GetLooseCharBox(textpage, i, loose)
        advance = [_apply(to_mm, x, y) for x in (loose.left, loose.right) for y in (loose.bottom, loose.top)]
        out.append(_Ch(chr(code) if code < 0x110000 else "�", _bbox(corners), _apply(to_mm, ox.value, oy.value),
                       (dx / norm, dy / norm), _angle_deg(dx, dy), em, _font_name(textpage, i), hidden, unmapped,
                       obj=_address(obj), loose=_bbox(advance)))
    return out


def _address(obj: Any) -> int:
    return ctypes.cast(obj, ctypes.c_void_p).value or 0


def _object_box(obj: Any, m: list[float]) -> BBox | None:
    """A page object's bounds (PDFium states them in the space holding the object, its own matrix applied) in paper
    mm; ``m`` maps the object's own space."""
    left, bottom, right, top = (ctypes.c_float() for _ in range(4))
    if not pdfium_c.FPDFPageObj_GetBounds(obj, left, bottom, right, top):
        return None
    back = matmul(m, inverse3(_to_paper([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0], object_matrix(obj))))
    return _bbox(_apply(back, x, y) for x in (left.value, right.value) for y in (bottom.value, top.value))


def _overpainted(chars: list[_Ch | None], objects: dict[int, tuple[int, BBox]],
                 painters: list[tuple[int, BBox]]) -> int:
    """Mark as hidden the text objects the page does not show as PDFium reports them, from each object's own extent and
    what is painted after it: one with a character a later opaque fill or image covers in part (COVERED_SHARE of its
    box; the renderer test in :func:`_unseen` only sees whole boxes), or one PDFium reports short (_LOST_EM): its run is
    not the text it paints; then the object whose characters stood in for its lost ones goes too. A whole object goes,
    so no part of a value stays exact. ``objects``: text object → (z-order, box); ``painters``: (z-order, box) of each
    opaque fill and image. Returns the number of characters it hid."""
    by_obj: dict[int, list[_Ch]] = {}
    for c in chars:
        if c is not None and not c.generated and c.obj in objects:
            by_obj.setdefault(c.obj, []).append(c)
    others = [c for run in by_obj.values() for c in run if not c.c.isspace()]
    o_obj = np.array([c.obj for c in others], dtype=np.int64)
    o_mid = np.array([((c.loose[0] + c.loose[2]) / 2, (c.loose[1] + c.loose[3]) / 2) for c in others]).reshape(-1, 2)
    o_origin = np.array([c.origin for c in others], dtype=np.float64).reshape(-1, 2)
    partners: set[int] = set()  # the objects to hide
    z_of = np.array([z for z, _ in painters], dtype=np.int64).reshape(-1)
    boxes = np.array([b for _, b in painters], dtype=np.float64).reshape(-1, 4)
    hidden = 0
    for addr, run in by_obj.items():
        z, box = objects[addr]
        ink = [c for c in run if not c.c.isspace()]
        if not ink:
            continue
        em = max(c.height for c in ink)
        ux, uy = ink[0].direction

        def along(b: BBox) -> tuple[float, float]:
            v = [x * ux + y * uy for x in (b[0], b[2]) for y in (b[1], b[3])]
            return min(v), max(v)

        def merged(lo: float, hi: float) -> bool:  # an opening the run does not fill, where another object's
            if hi - lo < _LOST_EM * em:            # character stands on the same baseline (it stands for both)
                return False
            at = o_mid[:, 0] * ux + o_mid[:, 1] * uy
            off = (o_origin[:, 0] - ink[0].origin[0]) * uy - (o_origin[:, 1] - ink[0].origin[1]) * ux
            found = set(o_obj[(o_obj != addr) & (at >= lo) & (at <= hi) & (np.abs(off) <= 0.25 * em)].tolist())
            partners.update(found)
            return bool(found)

        ends = sorted(along(c.loose) for c in run)
        extent = along(box)
        reach = np.maximum.accumulate([e[1] for e in ends])
        lost = merged(extent[0], ends[0][0]) or merged(float(reach[-1]), extent[1]) \
            or any(merged(float(reach[k]), ends[k + 1][0]) for k in range(len(ends) - 1))
        later = boxes[z_of > z]

        def covered(c: _Ch) -> bool:
            w = np.clip(np.minimum(later[:, 2], c.box[2]) - np.maximum(later[:, 0], c.box[0]), 0, None)
            h = np.clip(np.minimum(later[:, 3], c.box[3]) - np.maximum(later[:, 1], c.box[1]), 0, None)
            return _area(c.box) > 0 and bool((w * h >= COVERED_SHARE * _area(c.box)).any())

        if lost or (len(later) and any(covered(c) for c in ink)):  # the whole object: its reading is one value
            partners.add(addr)
    for addr in partners:
        hidden += sum(not c.hidden and not c.c.isspace() for c in by_obj[addr])
        for c in by_obj[addr]:
            c.hidden = c.hidden or not c.c.isspace()
    return hidden


def _unseen(page: Any, entry: Any, chars: list[_Ch | None], texts: list[Any]) -> int:
    """Mark the characters the page does not show as hidden: a render mode that draws them is not enough — text under
    a later opaque fill or image (a wipeout, a scan over its OCR layer), in paper colour or outside its clip path is not
    on the drawing. The page is rendered as it is and again with every text object invisible; a character whose box
    hardly changes is not seen (any painter, clip or transparency is decided by the renderer itself). This turns the
    page's text objects invisible: call it last. Returns the number of characters it hid."""
    todo = [c for c in chars if c is not None and not c.generated and not c.hidden and not c.c.isspace()]
    if not todo or not texts:
        return 0
    w_mm, h_mm = entry.width_mm, entry.height_mm
    region = _clip(_union(c.box for c in todo), w_mm, h_mm)
    if region is None:
        return 0
    area_in2 = (region[2] - region[0]) * (region[3] - region[1]) / 25.4 ** 2
    dpi = min(VISIBILITY_DPI, math.sqrt(VISIBILITY_MAX_PX / max(area_in2, 1e-9)))
    plan = _render_plan(entry, dpi, (region[0] - 1, region[1] - 1, region[2] + 1, region[3] + 1))
    shown = np.asarray(_render(page, plan, grayscale=True), dtype=np.int16)
    for obj in texts:
        pdfium_c.FPDFTextObj_SetTextRenderMode(obj, pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE)
    without = np.asarray(_render(page, plan, grayscale=True), dtype=np.int16)
    changed = (np.abs(shown - without) > VISIBLE_STEP).astype(np.int32)
    integral = np.pad(changed.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    sx, sy = plan.full_w / w_mm, plan.full_h / h_mm
    hidden = 0
    for c in todo:
        x0 = min(max(int(math.floor(c.box[0] * sx)) - plan.left, 0), plan.width)
        x1 = min(max(int(math.ceil(c.box[2] * sx)) - plan.left, 0), plan.width)
        y0 = min(max(int(math.floor((h_mm - c.box[3]) * sy)) - plan.top, 0), plan.height)
        y1 = min(max(int(math.ceil((h_mm - c.box[1]) * sy)) - plan.top, 0), plan.height)
        if x1 <= x0 or y1 <= y0:
            continue
        seen = integral[y1, x1] - integral[y0, x1] - integral[y1, x0] + integral[y0, x0]
        if seen <= VISIBLE_SHARE * (x1 - x0) * (y1 - y0):
            c.hidden = True
            hidden += 1
    return hidden


def _hide_spaces(chars: list[_Ch | None]) -> None:
    """A space between hidden characters paints nothing either way: it goes with them."""
    real = [c for c in chars if c is not None and not c.generated]
    for k, c in enumerate(real):
        if c.c.isspace() and not c.hidden:
            before = next((p for p in reversed(real[:k]) if not p.c.isspace()), None)
            after = next((p for p in real[k + 1:] if not p.c.isspace()), None)
            c.hidden = bool(before and after and before.hidden and after.hidden)


def _continues(run: list[_Ch], ch: _Ch) -> bool:
    first, last = run[0], next(c for c in reversed(run) if not c.generated)
    if ch.hidden != first.hidden or abs((ch.angle - first.angle + 180.0) % 360.0 - 180.0) > _ANGLE_TOL_DEG:
        return False
    em = max(first.height, ch.height)
    ux, uy = first.direction
    rel = (ch.origin[0] - first.origin[0], ch.origin[1] - first.origin[1])
    if abs(ux * rel[1] - uy * rel[0]) > _BASELINE_TOL * em:
        return False

    def along(box: BBox) -> list[float]:
        return [(x - first.origin[0]) * ux + (y - first.origin[1]) * uy
                for x in (box[0], box[2]) for y in (box[1], box[3])]

    gap = min(along(ch.box)) - max(along(last.box))
    return -_RUN_BACKSTEP * em <= gap <= _RUN_GAP * em


def _trim(run: list[_Ch]) -> list[_Ch]:
    """A run without the spaces PDFium inserted at its ends."""
    real = [i for i, c in enumerate(run) if not c.generated]
    return run[real[0]:real[-1] + 1] if real else []


def _group_runs(chars: list[_Ch | None]) -> list[list[_Ch]]:
    runs: list[list[_Ch]] = []
    current: list[_Ch] = []
    for ch in [*chars, None]:
        if ch is not None and ch.generated:
            if current:
                current.append(ch)
            continue
        if ch is not None and current and _continues(current, ch):
            current.append(ch)
            continue
        runs.append(current)
        current = [ch] if ch is not None else []
    chunks = (_trim(r[i:i + _MAX_RUN_CHARS]) for r in runs for i in range(0, len(r), _MAX_RUN_CHARS))
    return [c for c in chunks if c]


def _text_run(run: list[_Ch], gid: str) -> TextRun:
    real = [c for c in run if not c.generated]
    first = real[0]
    chars: list[Char] = []
    for k, c in enumerate(run):
        if c.generated:  # a space PDFium inserted for a gap: its box spans the neighbouring character centres
            a = next(p.box for p in reversed(run[:k]) if not p.generated)
            b = next(p.box for p in run[k + 1:] if not p.generated)
            chars.append(Char(c=" ", bbox=_bbox([((a[0] + a[2]) / 2, (a[1] + a[3]) / 2),
                                                  ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)])))
        else:
            chars.append(Char(c=c.c, bbox=c.box))
    ux, uy = first.direction
    along = [(x - first.origin[0]) * ux + (y - first.origin[1]) * uy for c in real
             for x in (c.box[0], c.box[2]) for y in (c.box[1], c.box[3])]
    text = "".join(c.c for c in chars)
    reader = HIDDEN_TEXT_READER if first.hidden else "pdf_text"
    return TextRun(id=gid, text=text, origin_pt=first.origin, angle_deg=first.angle,
                   height_mm=max(c.height for c in real) or 1e-6, width_mm=max(along) - min(along),
                   bbox=_union(c.box for c in real), chars=chars,
                   readers=[ReaderOutput(reader=reader, version=PDFIUM_VERSION, text=text)],
                   agreed=not first.hidden, source="pdf_text", font=first.font)


# --------------------------------------------------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------------------------------------------------


@dataclass
class _Page:
    """The primitives of one page under construction (ids ``g<n>`` in emission order), its OCR regions and warnings."""

    width: float
    height: float
    warnings: list[str]
    segments: list[Seg] = field(default_factory=list)
    arcs: list[ArcP] = field(default_factory=list)
    curves: list[CurveP] = field(default_factory=list)
    filled: list[FilledP] = field(default_factory=list)
    arrows: list[Arrow] = field(default_factory=list)
    texts: list[TextRun] = field(default_factory=list)
    glyph_regions: list[RasterRegion] = field(default_factory=list)  # text drawn as filled outlines
    text_regions: list[RasterRegion] = field(default_factory=list)  # unmapped or invisible PDF text
    _ids: Iterator[int] = field(default_factory=lambda: itertools.count(1))

    def gid(self) -> str:
        return f"g{next(self._ids)}"

    def add_stroked(self, path: _Path) -> None:
        """Lines → segments; runs of cubics → arcs (canonical encodings) or exact curves."""
        for si, sub in enumerate(path.subs):
            k = 0
            while k < len(sub.pieces):
                ref = f"{path.ref} sub {si} piece {k}"
                if len(sub.pieces[k]) == 2:
                    p1, p2 = sub.pieces[k]
                    if math.dist(p1, p2) > 1e-9:
                        self.segments.append(Seg(id=self.gid(), source_ref=ref, p1=p1, p2=p2, width_mm=path.width_mm,
                                                 dash=path.dash, color=path.color))
                    k += 1
                    continue
                j = k
                while j < len(sub.pieces) and len(sub.pieces[j]) == 4:
                    j += 1
                for run, fit in _arc_runs(sub.pieces[k:j]):
                    if fit is None:
                        self.curves.append(CurveP(id=self.gid(), source_ref=ref, points=list(run[0]),
                                                  width_mm=path.width_mm, dash=path.dash))
                    else:
                        self.arcs.append(_arc_primitive(run, fit, self.gid(), path, ref))
                k = j

    def add_fills(self, small: list[list[_Path]], large: list[_Path]) -> None:
        """The ink fills without an outline: arrowheads, glyph outlines (→ OCR regions, never geometry), rules and
        other filled shapes. ``small``: the small shapes of each filled path (:func:`_shapes`), each classified (a
        triangle → an arrowhead or a filled triangle; the other shapes of one path stay one glyph candidate: one path
        is one glyph, or a line of them, and the parts of a CJK character are never scattered); ``large``: the large
        shapes (a thin bar → a rule). Every other shape, small or large, is decided the same way: shapes in a line of
        text (:func:`_glyph_lines`) are lettering, read in a region, whether or not they are also stroked (big
        outlined lettering is never its outline's geometry); a lone shape is a filled shape — a dot, a solid section
        (its outline is the geometry when it is stroked) — unless it is a small one with holes (a glyph)."""
        candidates: list[_Path] = []
        for shapes in small:
            rest = []
            for path in shapes:
                tri = _triangle(path)
                head = _arrowhead(tri) if tri is not None else None
                if head is not None:
                    self.arrows.append(Arrow(id=self.gid(), source_ref=path.ref, tip=head[0], direction=head[1],
                                             size_mm=head[2]))
                elif tri is not None:
                    self.filled.append(FilledP(id=self.gid(), source_ref=path.ref, points=tri))
                else:
                    rest.append(path)
            if len(rest) == 1:
                candidates.append(rest[0])
            elif rest:
                candidates.append(_Path(ref=rest[0].ref, subs=[sub for q in rest for sub in q.subs], fill=True,
                                        stroke=False, width_mm=0.0, dash=None, color=rest[0].color))
        for shape in large:
            rule = _rule(shape)
            if rule is not None:
                self.segments.append(rule.model_copy(update={"id": self.gid()}))
            else:
                candidates.append(shape)
        lines, alone = _glyph_lines([p.bbox for p in candidates])
        boxes: list[BBox] = []
        for _, g in lines:  # a member is a glyph or a line of them (one path): its glyph height is its smaller side
            heights = [min(b[2] - b[0], b[3] - b[1]) for b in (candidates[i].bbox for i in g)]
            boxes.append(_margin(_union(candidates[i].bbox for i in g), float(np.median(heights))))
        for i in alone:
            shape = candidates[i]
            big = max(shape.bbox[2] - shape.bbox[0], shape.bbox[3] - shape.bbox[1]) > SMALL_FILL_MM
            if big and shape.stroke:
                self.add_stroked(shape)  # a large outlined fill: its outline is the geometry
                continue
            if len(shape.subs) == 1:  # a lone simple fill: a dot, a filled mark, a solid section
                sub = shape.subs[0]
                points = _polygon(sub, max(1, min(_FLATTEN, 190 // max(1, sum(len(p) == 4 for p in sub.pieces)))))
                if 3 <= len(points) <= 200:
                    self.filled.append(FilledP(id=self.gid(), source_ref=shape.ref, points=points))
                    continue
            box = shape.bbox  # a glyph with holes, read with a glyph's margin; a large shape is its own box
            boxes.append(box if big else _margin(box, min(box[2] - box[0], box[3] - box[1])))
        for box in _region_boxes(boxes):
            self.add_glyph_region(box)
        if self.glyph_regions:
            self.warnings.append(f"glyph_outline_text: {len(self.glyph_regions)} region(s) of text drawn as filled "
                                 "outlines are kept out of the geometry and routed to OCR")

    def add_glyph_region(self, box: BBox) -> None:
        clipped = _clip(box, self.width, self.height)
        if clipped is not None:
            self.glyph_regions.append(RasterRegion(kind="glyph_outline", bbox=clipped))

    def add_text(self, chars: list[_Ch | None]) -> None:
        """PDF text runs. Unmapped runs are not text of record: only their region goes to OCR. Invisible runs (an OCR
        layer, a searchable copy of drawn text) stay as unagreed candidates and their regions go to OCR as well."""
        unmapped = hidden = 0
        for run in _group_runs(chars):
            real = [c for c in run if not c.generated]
            box = _clip(_union(c.box for c in real), self.width, self.height)
            if any(c.unmapped for c in real):
                unmapped += 1
                if box is not None:
                    self.text_regions.append(RasterRegion(kind="unmapped_text", bbox=box))
                continue
            text = _text_run(run, self.gid())
            if not text.agreed:
                hidden += 1
                if box is not None:
                    self.text_regions.append(RasterRegion(kind="hidden_text", bbox=box))
            self.texts.append(text)
        if unmapped:
            self.warnings.append(f"text_unicode_unmapped: {unmapped} text run(s) without a Unicode mapping are "
                                 "routed to OCR")
        if hidden:
            self.warnings.append(f"hidden_text: {hidden} invisible text run(s) kept as unagreed candidates and "
                                 "routed to OCR")

    def drop_outside(self) -> None:
        """Content PDFium keeps outside the visible box (the CropBox hides it) is not on the drawing."""
        def visible(box: BBox) -> bool:
            return box[0] <= self.width and box[2] >= 0.0 and box[1] <= self.height and box[3] >= 0.0

        before = len(self.segments) + len(self.arcs) + len(self.curves) + len(self.filled) + len(self.arrows) \
            + len(self.texts)
        self.segments = [p for p in self.segments if visible(_bbox((p.p1, p.p2)))]
        self.arcs = [p for p in self.arcs if visible((p.center[0] - p.radius, p.center[1] - p.radius,
                                                      p.center[0] + p.radius, p.center[1] + p.radius))]
        self.curves = [p for p in self.curves if visible(_bbox(p.points))]
        self.filled = [p for p in self.filled if visible(_bbox(p.points))]
        self.arrows = [p for p in self.arrows if visible((*p.tip, *p.tip))]
        self.texts = [p for p in self.texts if visible(p.bbox)]
        dropped = before - (len(self.segments) + len(self.arcs) + len(self.curves) + len(self.filled)
                            + len(self.arrows) + len(self.texts))
        if dropped:
            self.warnings.append(f"outside_visible_page: {dropped} primitive(s) outside the visible page dropped")

    @property
    def has_vector(self) -> bool:
        return bool(self.segments or self.arcs or self.curves or self.filled or self.arrows or self.glyph_regions
                    or any(t.agreed for t in self.texts))


def extract_vector_page(source: Source, index: int, *, check: Callable[[], None] | None = None) -> PageIR:
    """The page's geometry and text in paper mm. Raises :class:`~app.recognition.source.SourceError` for a failed
    page; ``check()`` runs while waiting for PDFium and during the object walk (it raises to cancel)."""
    entry = source.page(index)
    if entry.pdf is None or entry.width_mm is None or entry.height_mm is None:
        raise ValueError("extract_vector_page needs a PDF page")
    to_mm = pdf_to_paper(entry.pdf)
    page_hash = source.page_hash(index)
    paths: list[_Path] = []
    image_boxes: list[BBox] = []
    texts: list[Any] = []
    objects: dict[int, tuple[int, BBox]] = {}  # text object → (z-order, box)
    painters: list[tuple[int, BBox]] = []  # (z-order, box) of each opaque fill and image
    quant = _Quantisation()
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    with open_pdf_page(source, index, check=check) as pdf_page:
        for n, (obj, kind, matrix, _depth) in enumerate(iter_page_objects(pdf_page, check)):
            m = _to_paper(to_mm, matrix)
            if kind == pdfium_c.FPDF_PAGEOBJ_PATH:
                path = _read_path(obj, m, f"obj {n}", quant)
                if path is not None:
                    paths.append(path)
                fill_mode, stroke = ctypes.c_int(), ctypes.c_int()
                pdfium_c.FPDFPath_GetDrawMode(obj, fill_mode, stroke)
                if fill_mode.value != pdfium_c.FPDF_FILLMODE_NONE and \
                        pdfium_c.FPDFPageObj_GetFillColor(obj, r, g, b, a) and a.value == 255:
                    box = path.bbox if path is not None else _object_box(obj, m)
                    if box is not None:
                        painters.append((n, box))
            elif kind == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                box = _clip(_bbox(_apply(m, x, y) for x in (0.0, 1.0) for y in (0.0, 1.0)), entry.width_mm,
                            entry.height_mm)
                if box is not None:
                    image_boxes.append(box)
                    painters.append((n, box))
            elif kind == pdfium_c.FPDF_PAGEOBJ_TEXT:
                texts.append(obj)
                box = _object_box(obj, m)
                if box is not None:
                    objects[_address(obj)] = (n, box)
        textpage = pdf_page.get_textpage()
        try:
            chars = _read_chars(textpage, to_mm)
        finally:
            textpage.close()
        painted_over = _overpainted(chars, objects, painters)
        painted_over += _unseen(pdf_page, entry, chars, texts)  # last: it turns the page's text invisible
        _hide_spaces(chars)

    page = _Page(entry.width_mm, entry.height_mm, warnings=list(entry.warnings))
    small: list[list[_Path]] = []
    large: list[_Path] = []
    stroked: list[_Path] = []
    tints = 0
    for path in paths:  # ink fills are symbols, glyphs, rules or filled shapes; outlines are geometry
        if not path.fill:
            stroked.append(path)
            continue
        shapes = _shapes(path)
        little = [q for q in shapes if max(q.bbox[2] - q.bbox[0], q.bbox[3] - q.bbox[1]) <= SMALL_FILL_MM]
        big = [q for q in shapes if q not in little]
        if path.light and big:  # a tint behind the drawing: no geometry (its outline still is), but never unsaid
            tints += len(big)
            stroked += [replace(q, fill=False) for q in big if path.stroke]
            big = []
        if len(little) == len(shapes):
            small.append(shapes if len(shapes) > 1 else [path])
        else:
            if little:
                small.append(little)
            large += big
    geometry, lettering = _lettering(stroked)
    for path in geometry:
        page.add_stroked(path)
    page.add_fills(small, large)
    for box in lettering:
        page.add_glyph_region(box)
    if lettering:
        page.warnings.append(f"stroked_lettering: {len(lettering)} line(s) of text drawn as strokes are kept out of "
                             "the geometry and routed to OCR")
    if tints:
        page.warnings.append(f"tint_fills: {tints} large light fill(s) are read as tints behind the drawing, not "
                             "geometry")
    if painted_over:
        page.warnings.append(f"text_painted_over: {painted_over} character(s) the page does not show as read (covered "
                             "in whole or part by a later fill or image, in paper colour, clipped, or merged with text "
                             "written over them) are invisible text")
    page.add_text(chars)
    page.drop_outside()

    images = [RasterRegion(kind="image", bbox=b) for b in image_boxes]
    regions = _merge_regions(images + page.text_regions) + page.glyph_regions
    if len(regions) > _MAX_REGIONS:
        page.warnings.append(f"raster_regions_merged: {len(regions)} regions merged into their bounding box")
        glyphs = [r for r in regions if r.kind == "glyph_outline"]  # outlined text stays outlined text (N30)
        rest = [r for r in regions if r.kind != "glyph_outline"]
        regions = [RasterRegion(kind=min((r.kind for r in rest), key=_REGION_RANK.__getitem__),
                                bbox=_union(r.bbox for r in rest))] if rest else []
        regions += [RasterRegion(kind="glyph_outline", bbox=_union(r.bbox for r in glyphs))] if glyphs else []
    kind: PageKind = ("mixed" if page.has_vector else "raster") if image_boxes else \
        ("vector" if page.has_vector else "empty")
    uncertainty, how = quant.uncertainty_mm()
    if any(w.startswith("user_unit_unresolved") for w in entry.warnings):
        scale = PaperScale(status="unknown", note="/UserUnit could not be read")
    else:
        scale = PaperScale(status="exact", uncertainty_mm=uncertainty, note=f"PDF units; {how}"[:200])
    spec = PageSpec(page_id=entry.page_id, index=index, page_hash=page_hash, kind=kind, width_mm=entry.width_mm,
                    height_mm=entry.height_mm, pdf=entry.pdf,
                    transforms=[pdf_transform(entry.pdf), render_transform(source, index, VECTOR_RENDER_DPI)],
                    paper_scale=scale, raster_regions=regions, warnings=page.warnings[:50])
    return PageIR(page=spec, segments=page.segments, arcs=page.arcs, curves=page.curves, filled=page.filled,
                  arrows=page.arrows, texts=page.texts, uncertainty_mm=uncertainty,
                  versions={"pdfium": PDFIUM_VERSION, "pypdfium2": PYPDFIUM_VERSION, "extractor": EXTRACTOR_VERSION},
                  warnings=page.warnings[:200])


# --------------------------------------------------------------------------------------------------------------------
# OCR merge
# --------------------------------------------------------------------------------------------------------------------

def merge_ocr_texts(ir: PageIR, runs: Sequence[TextRun], conditions: Sequence[PageCondition] = ()) -> PageIR:
    """Add the OCR runs read inside the page's raster regions without counting any text twice (A02), and the
    regions' reading conditions (``ocr.read_region``'s ``paper_conditions``: a reader failed or no reader read there)
    to the page's. Each run carries the ``source`` of the region it was read in (``glyph_outline`` for outlined text,
    else ``ocr``).

    Pairing is by position; the text decides nothing about who wins, so a misreading never adds a phantom run:

    - an OCR run lying mostly on visible PDF text is a re-reading of it (the region render shows vector text drawn
      over an image too): the PDF run stays, and stays exact unless the re-reading contradicts it — exact OCR text (two
      readers agreeing) that is neither the PDF text nor part of it. A contradiction puts the OCR readings beside the
      PDF's (two readings that differ: not exact); one reader's misreading is no evidence against visible text;
    - an OCR run overlapping invisible PDF text (an OCR layer) replaces those runs and keeps their readings;
    - an OCR run overlapping an earlier OCR run with the same canonical text (tile overlap) is dropped;
    - an OCR run outside every raster region is not added."""
    texts = list(ir.texts)
    next_id = 1 + max((int(p.id[1:]) for p in ir.primitives()), default=0)
    counts = {"outside": 0, "vector": 0, "contradicted": 0, "hidden": 0, "duplicate": 0}
    for run in runs:
        cx, cy = (run.bbox[0] + run.bbox[2]) / 2, (run.bbox[1] + run.bbox[3]) / 2
        if not any(r.bbox[0] <= cx <= r.bbox[2] and r.bbox[1] <= cy <= r.bbox[3] for r in ir.page.raster_regions):
            counts["outside"] += 1
            continue
        vector = next((i for i, t in enumerate(texts) if t.source == "pdf_text" and t.agreed
                       and _cover(t.bbox, run.bbox) >= _DUP_OVERLAP), None)
        if vector is not None:
            pdf, ocr_text = canonical(texts[vector].text), canonical(run.text)
            if run.exact and ocr_text and ocr_text not in pdf and pdf not in ocr_text:
                texts[vector] = texts[vector].model_copy(update={"readers": (texts[vector].readers + run.readers)[:8]})
                counts["contradicted"] += 1
            else:
                counts["vector"] += 1
            continue
        hidden = [i for i, t in enumerate(texts) if t.source == "pdf_text" and not t.agreed
                  and _overlap(t.bbox, run.bbox) >= _DUP_OVERLAP]
        if hidden:
            evidence = [r for i in hidden for r in texts[i].readers]
            texts[hidden[0]] = run.model_copy(update={"id": texts[hidden[0]].id,
                                                      "readers": (run.readers + evidence)[:8]})
            texts = [t for i, t in enumerate(texts) if i not in hidden[1:]]
            counts["hidden"] += 1
            continue
        key = canonical(run.text)
        if any(t.source != "pdf_text" and _overlap(t.bbox, run.bbox) >= _DUP_OVERLAP and canonical(t.text) == key
               for t in texts):
            counts["duplicate"] += 1
            continue
        texts.append(run.model_copy(update={"id": f"g{next_id}"}))
        next_id += 1
    warnings = list(ir.warnings)
    if counts["vector"]:
        warnings.append(f"ocr_on_vector_text: {counts['vector']} OCR run(s) re-read visible PDF text without "
                        "contradicting it")
    if counts["contradicted"]:
        warnings.append(f"ocr_contradicts_vector_text: {counts['contradicted']} PDF text run(s) read otherwise by two "
                        "agreeing OCR readers; both readings kept (not exact)")
    if counts["hidden"]:
        warnings.append(f"ocr_replaced_hidden_text: {counts['hidden']} OCR run(s) replaced invisible PDF text")
    if counts["duplicate"]:
        warnings.append(f"ocr_duplicates: {counts['duplicate']} repeated OCR run(s) dropped")
    if counts["outside"]:
        warnings.append(f"ocr_outside_regions: {counts['outside']} OCR run(s) outside the raster regions not added")
    return ir.model_copy(update={"texts": texts, "warnings": warnings[:200],
                                 "conditions": coalesce_conditions([*ir.conditions, *conditions])})
