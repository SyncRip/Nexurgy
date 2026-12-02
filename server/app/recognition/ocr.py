"""Raster text readers of drawing recognition (task 10-29 design §0 "Text readers", §3.4, §4 ``ocr.py``).

Two independent readers read the text of a raster page:

- :class:`TesseractEngine` — the local Tesseract CLI (Apache-2.0) run as a subprocess with TSV output. It finds the
  words and their boxes. Every tile is read at 0°, 90° and 270° so vertical dimension text is read upright; tiles are
  cut at native resolution (never downscaled), words cut by a tile edge are dropped and the same word seen by two
  tiles or two rotations is kept once. Its version and the languages it actually has are recorded; a missing binary
  makes the reader ``unavailable`` (no text, a warning), never a silent pass.
- :class:`ModelCropReader` — the configured vision model reading **crops only**: contact sheets of numbered crops (at
  most :data:`MODEL_CROPS_PER_CALL` per call, each at most :data:`MODEL_CROP_MAX_PX`), a strict JSON schema and one
  repair turn. The model call is injected by the service (``call(images, system, user, schema, crops=n) -> dict``), so this
  module never imports a provider; each call is recorded (crop count, bytes), never the image data.

The readers are independent (fix round 2, R5): a crop is cut from the **ink** of its line, not from Tesseract's box,
and shown as it lies on the page; the model gives its own reading direction, and two readings agree only when their
text and their direction agree. Neither reader decides the direction alone (and the drawing convention, ISO 129, breaks
a near tie between the two vertical directions).

The ink is accounted once (:class:`GlyphInk`): the connected components left when the straight strokes longer than any
glyph — judged by each stroke's whole inked run, not the pieces a line detector cuts it into at a glyph — are taken out
of the binarized image (so a glyph touching a line is still its own component), grouped into lines of text by the one
grouping primitive :func:`text_lines` (also used for words, for outlined text and by the vector front end; its groups
come from the one union-find, :func:`connected`). That accounting filters Tesseract's words, makes the runs on one line
one run, gives each line its extent and its capital height (:func:`capitals`: brackets and slashes reaching past the
baseline never count), and finds the lines of glyph ink no word was read on: those go to the model reader, and with no
reading they are ``region_unread`` conditions — glyph ink never vanishes. :func:`in_words` and :func:`glyph_ring` tell
the rings in a line that belong to its words (an O, a °) from holes beside them, on both front ends.

:func:`reconcile` compares the two readings with the fixed canonicalization of design §3.4
(:func:`app.recognition.ir.agree`) and sets ``agreed`` only when the canonical strings are equal. Tesseract's
systematic symbol misses (``@`` for ``Ø``, ``+`` for ``±``) are not patched: they stay disagreements. The geometric
corroboration of a ``Ø`` / ``R`` prefix belongs to the assembler, which gets the per-reader strings
(``TextRun.readers``) and :func:`app.recognition.ir.symbol_slot_agreement`.

:func:`read_region` reads one rendered region of a vector page (an image XObject, outlined or unmapped text) into
:class:`TextRun` s in paper mm through the region's ``px → paper`` transform.

Pure library: no ORM / DB / service / provider imports.
"""

from __future__ import annotations

import math
import os
import subprocess
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Literal, Protocol

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..cad.annotation_spec import BBox, ReaderOutput
from .ir import P2, PageCondition, TextRun, Transform, agree
from .profile import (
    DEFAULT_ASSUMED_DPI,
    GLYPH_MAX_MM,
    GLYPH_MIN_MM,
    MODEL_CROP_MAX_PX,
    MODEL_CROPS_PER_CALL,
    SCAN_MIN_GLYPH_PX,
    TILE_OVERLAP_PX,
    TILE_PX,
)

OCR_VERSION = "dr-ocr/5"

#: Languages asked of Tesseract; the ones it does not have are reported, never silently assumed.
TESSERACT_LANGUAGES = ("eng", "chi_sim")
#: Page segmentation "sparse text": drawings have scattered labels, not paragraphs.
TESSERACT_PSM = 11
#: Nominal resolution passed to Tesseract (its heuristics need one; geometry never uses it).
TESSERACT_DPI = 300
#: Rotations read: 0° plus the two vertical reading directions (90 = bottom to top, 270 = top to bottom).
ROTATIONS = (0, 90, 270)
#: A word is kept when Tesseract's confidence (0..1) plus the share of its box ink that is glyph-shaped reaches 1:
#: symbols (Ø, ±, ×) lower Tesseract's confidence on real dimension text, while line art read as letters (dashes,
#: circles) has confident-looking words but no glyph-shaped ink. Below MIN_WORD_CONF or MIN_TEXT_PX it is noise.
MIN_WORD_CONF = 10.0
MIN_TEXT_PX = 8.0
#: Confidence of a word that counts toward :meth:`TesseractEngine.legibility`.
LEGIBLE_WORD_CONF = 70.0
#: Lines of text (:func:`text_lines`): two glyphs (words) of one line overlap across it by at least LINE_OVERLAP of the
#: smaller, are of one text size (heights within LINE_HEIGHT_RATIO) and lie within WORD_GAP × the smaller height of
#: each other along it; a smaller mark (°, ., ', -) belongs to a line it sits in, inside its band grown by LINE_BAND ×
#: its height.
LINE_OVERLAP = 0.5
LINE_HEIGHT_RATIO = 1.6
LINE_BAND = 0.25
WORD_GAP = 1.2
#: ISO 3098 word spacing (type B: at least 0.6 × the capital height): a line of glyph ink is text only with two
#: glyphs no further apart than this (a word)
WORD_SPACE = 0.6
#: A ring is a glyph's size when it is a capital's — an O, a 0, the ring of a Ø: its height within RING_MATCH of the
#: line's capital height — or a small mark's (an o, a °: at most SMALL_MARK of it); a hole is whatever size it is
RING_MATCH = 0.1
SMALL_MARK = 0.75
#: A CJK character's cell is near-square: at most this × the line's height wide (fonts draw a little wider than tall;
#: two characters side by side are twice as wide)
CJK_CELL = 1.2
#: ISO 129: text on a vertical line reads from the right (90°). A 90° reading at least this share of a 270° reading's
#: score wins the place (a symmetric value such as 608 / 809 reads either way about equally well).
VERTICAL_CONVENTION = 0.9
#: A straight stroke: its ink spreads across its axis by at most this share of its spread along it (a dash, a hatch
#: line, a centre-line piece); lines of glyph ink need glyphs that are not straight strokes.
STROKE_SPREAD = 0.15
#: Crop margins around a line's ink, × its glyph height (at least 4 px): along the line up to half a word gap (a
#: neighbour glyph of the same line shows at the crop's edge, cut, and the model marks it), across it less.
CROP_REACH = 0.6
CROP_PAD = 0.3

_DRAWING_SYMBOLS = set("ØøΦφ⌀±°µμ×%#@⊥∥⌖◎○⌭⏥⌒⌓∠↗⌰")

Axis = Literal["row", "column"]


class ModelReaderError(Exception):
    """The model reader's call failed (provider unreachable, refused, unusable reply): the page carries on with
    Tesseract only, every run then has one reader (needs review), and the page result must not be cached. The
    pipeline adapter raises it for the service's call; a ``Stopped`` is never turned into one."""


def has_cjk(text: str) -> bool:
    return any("㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿" for ch in text)


# --------------------------------------------------------------------------- #
# words, runs, results
# --------------------------------------------------------------------------- #

Box = tuple[float, float, float, float]  # x0, y0, x1, y1: pixel edges (pixel centres at integers), y down


@dataclass(frozen=True)
class OcrWord:
    text: str
    conf: float
    box: Box  # in the page image
    angle: int  # reading direction, degrees CCW in paper space (y up): 0, 90 or 270
    tile: int = 0
    edge_margin: float = 0.0  # distance of the box from its tile's interior edges (dedup preference)

    @property
    def height(self) -> float:
        """Glyph-line height across the reading direction."""
        x0, y0, x1, y1 = self.box
        return (y1 - y0) if self.angle in (0, 180) else (x1 - x0)

    @property
    def score(self) -> float:
        return self.conf * sum(ch.isalnum() or ch in _DRAWING_SYMBOLS for ch in self.text)


@dataclass
class OcrRun:
    """One line run read in one direction, the unit both readers read and compare."""

    angle: int
    words: list[OcrWord]
    box: Box
    height_px: float
    tesseract: str
    tesseract_conf: float
    model: str | None = None
    #: the reading direction the model gave (0 / 90 / 180 / 270); agreement needs it equal to ``angle``
    model_angle: int | None = None
    readers: list[ReaderOutput] = field(default_factory=list)
    agreed: bool = False
    text: str = ""
    #: the line's ink (:func:`ink_extent`, the glyph components of its line); None = the box
    ink_box: Box | None = None
    #: the capital height of the line's glyph ink (px); None = not measured (the box height stands)
    cap_px: float | None = None
    #: ``ink``: a line of glyph ink no Tesseract word was read on (only the model reads it)
    found_by: Literal["tesseract", "ink"] = "tesseract"


@dataclass(frozen=True)
class OcrCondition:
    """A profile limit met while reading (:class:`~app.recognition.ir.PageCondition` codes), ``box`` in the read
    image's px or None for the whole image."""

    code: str
    box: Box | None = None
    detail: str = ""


@dataclass
class OcrResult:
    runs: list[OcrRun]
    versions: dict[str, str]
    calls: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)  # for people
    conditions: list[OcrCondition] = field(default_factory=list)  # for the gate
    #: :func:`read_region` only: ``conditions`` in paper mm (a whole-image condition covers the region)
    paper_conditions: list[PageCondition] = field(default_factory=list)
    #: the ink accounting the reading used (the raster front end masks the same glyph ink); None = not computed
    glyphs: GlyphInk | None = None


def conditions_in_mm(conditions: Sequence[OcrCondition], to_mm: Callable[[P2], P2],
                     whole: BBox | None) -> list[PageCondition]:
    """The reading's conditions in paper mm (``to_mm``: image px → paper mm); a whole-image condition covers
    ``whole`` (a region of a vector page) or the whole page (None)."""
    out = []
    for c in conditions:
        if c.box is None:
            bbox = whole
        else:
            x0, y0, x1, y1 = c.box
            pts = [to_mm(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            bbox = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        out.append(PageCondition(code=c.code, bbox=bbox, detail=c.detail[:200]))
    return out


#: ``PageIR.conditions`` holds at most this many conditions; more are merged (:func:`coalesce_conditions`), never cut.
MAX_CONDITIONS = 200


def coalesce_conditions(conditions: Sequence[PageCondition], limit: int = MAX_CONDITIONS) -> list[PageCondition]:
    """R4: a page's conditions fit its bound without dropping one. The same condition twice is kept once, and a
    whole-page condition of a code covers that code's boxed ones. While there are still more than ``limit``, the code
    with the most entries is merged into covering boxes — the union of its boxes in each cell of a grid over its
    extent, a coarser grid each round, at last one box — so every code stays and every merged box covers the boxes it
    replaces (it blocks at least every field they blocked)."""
    whole = {c.code for c in conditions if c.bbox is None}
    out: list[PageCondition] = []
    seen: set[tuple[str, Any]] = set()
    for c in conditions:
        key = (c.code, c.bbox)
        if key in seen or (c.bbox is not None and c.code in whole):
            continue
        seen.add(key)
        out.append(c)
    cells = 8
    while len(out) > limit:
        by_code: dict[str, list[PageCondition]] = {}
        for c in out:
            by_code.setdefault(c.code, []).append(c)
        code, items = max(by_code.items(), key=lambda kv: len(kv[1]))
        if len(items) == 1:
            break  # one condition per code: never above the bound in practice (codes are few)
        merged = _merge_cells(items, cells)
        if len(merged) == len(items):
            cells = max(1, cells // 2)
            continue
        out = [c for c in out if c.code != code] + merged
    return out


def _merge_cells(items: list[PageCondition], cells: int) -> list[PageCondition]:
    boxes = np.array([c.bbox for c in items], dtype=np.float64)
    x0, y0 = boxes[:, 0].min(), boxes[:, 1].min()
    sx = max(boxes[:, 2].max() - x0, 1e-9) / cells
    sy = max(boxes[:, 3].max() - y0, 1e-9) / cells
    cx = np.minimum(((boxes[:, 0] + boxes[:, 2]) / 2 - x0) // sx, cells - 1)
    cy = np.minimum(((boxes[:, 1] + boxes[:, 3]) / 2 - y0) // sy, cells - 1)
    groups: dict[tuple[float, float], list[int]] = {}
    for i, key in enumerate(zip(cx, cy, strict=True)):
        groups.setdefault(key, []).append(i)
    out = []
    for members in groups.values():
        if len(members) == 1:
            out.append(items[members[0]])
            continue
        b = boxes[members]
        out.append(PageCondition(code=items[members[0]].code,
                                 bbox=(float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()),
                                       float(b[:, 3].max())),
                                 detail=f"{len(members)} merged: {items[members[0]].detail}"[:200]))
    return out


class OcrEngine(Protocol):
    """What the raster front-end needs from the text readers. ``mm_per_px``: the read image's scale (glyph sizes are
    in mm), None = :data:`DEFAULT_ASSUMED_DPI`."""

    def read(self, image: np.ndarray, *, min_glyph_px: int, tile_px: int, overlap_px: int,
             mm_per_px: float | None = None) -> OcrResult: ...

    def legibility(self, image: np.ndarray, *, tile_px: int, overlap_px: int) -> float | None: ...


# --------------------------------------------------------------------------- #
# tiles
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Tile:
    index: int
    x0: int
    y0: int
    x1: int
    y1: int
    #: interior edges (shared with a neighbour) — content touching them is cut
    cut_left: bool
    cut_top: bool
    cut_right: bool
    cut_bottom: bool


def _starts(n_px: int, tile_px: int, overlap_px: int) -> list[int]:
    if n_px <= tile_px:
        return [0]
    n = -(-(n_px - overlap_px) // (tile_px - overlap_px))
    return [round(i * (n_px - tile_px) / (n - 1)) for i in range(n)]


def tile_grid(width: int, height: int, tile_px: int, overlap_px: int) -> list[Tile]:
    """Tiles of at most ``tile_px`` covering the image, neighbours overlapping by at least ``overlap_px``."""
    if not 0 <= overlap_px < tile_px:
        raise ValueError("tile overlap must be below the tile size")
    xs, ys = _starts(width, tile_px, overlap_px), _starts(height, tile_px, overlap_px)
    tiles = []
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            tiles.append(Tile(len(tiles), x, y, min(x + tile_px, width), min(y + tile_px, height),
                              i > 0, j > 0, i < len(xs) - 1, j < len(ys) - 1))
    return tiles


def edge_margin(box: Box, tile: Tile) -> float:
    """Distance of a box (page px) from the tile's interior edges; ≤ 1 px means the content is cut by the tile."""
    x0, y0, x1, y1 = box
    m = [float("inf")]
    if tile.cut_left:
        m.append(x0 - (tile.x0 - 0.5))
    if tile.cut_top:
        m.append(y0 - (tile.y0 - 0.5))
    if tile.cut_right:
        m.append((tile.x1 - 0.5) - x1)
    if tile.cut_bottom:
        m.append((tile.y1 - 0.5) - y1)
    return min(m)


def overlap_ratio(a: Box, b: Box) -> float:
    """Intersection area / the smaller box's area."""
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / small if small > 0 else 0.0


def dedup_words(words: list[OcrWord]) -> list[OcrWord]:
    """One word per place and reading direction: the same word seen by two overlapping tiles is kept once (the
    better-scoring, more interior reading). Different directions are resolved per run (:func:`select_runs`)."""
    kept: list[OcrWord] = []
    for w in sorted(words, key=lambda w: (-w.score, -w.edge_margin, w.tile, w.box)):
        if all(k.angle != w.angle or overlap_ratio(w.box, k.box) < 0.5 for k in kept):
            kept.append(w)
    return kept


# --------------------------------------------------------------------------- #
# lines of text: the one grouping primitive
# --------------------------------------------------------------------------- #


def connected(n: int, pairs: Iterable[tuple[int, int]]) -> list[list[int]]:
    """The groups of ``n`` items joined by ``pairs`` (connected components, each sorted; singletons included): the one
    union-find of the recognition front ends."""
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in pairs:
        ri, rj = find(int(i)), find(int(j))
        if ri != rj:
            parent[ri] = rj
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def text_lines(boxes: Any, *, axis: Axis = "row", gap: float = WORD_GAP, ratio: float = LINE_HEIGHT_RATIO,
               attach: bool = True) -> list[list[int]]:
    """Which boxes (glyph components, glyph outlines, words) form one line of text — the one grouping every front end
    uses. ``boxes``: (n, 4) ``x0, y0, x1, y1``; ``axis``: ``row`` (a horizontal line, height = the box's height) or
    ``column`` (vertical text, height = its width).

    Two boxes are on one line when they overlap across it by at least :data:`LINE_OVERLAP` of the smaller, are of one
    text size (heights within ``ratio``) and lie within ``gap`` × the **smaller** height along it — a hole beside a
    label is measured with the label's height, never its own. A mark smaller than a line's glyphs (°, ., ', -) then
    joins the line it sits in (inside its band grown by :data:`LINE_BAND` × its height, within the same gap). Returns
    every box's group, singletons included, each sorted along the line."""
    b = np.asarray(boxes, dtype=np.float64).reshape(-1, 4)
    n = len(b)
    if n == 0:
        return []
    a0, a1, c0, c1 = (b[:, 0], b[:, 2], b[:, 1], b[:, 3]) if axis == "row" else (b[:, 1], b[:, 3], b[:, 0], b[:, 2])
    h = np.maximum(c1 - c0, 1e-9)
    order = np.argsort(a0, kind="stable")
    sa0 = a0[order]

    def pairs() -> Iterator[tuple[int, int]]:
        for k in range(n):
            i = int(order[k])
            stop = int(np.searchsorted(sa0, a1[i] + gap * h[i], side="right"))
            if stop <= k + 1:
                continue
            js = order[k + 1:stop]
            hm = np.minimum(h[i], h[js])
            ok = ((np.minimum(c1[i], c1[js]) - np.maximum(c0[i], c0[js]) >= LINE_OVERLAP * hm)
                  & (np.maximum(h[i], h[js]) <= ratio * hm)
                  & (np.maximum(a0[i], a0[js]) - np.minimum(a1[i], a1[js]) <= gap * hm))
            yield from ((i, int(j)) for j in js[ok])

    out = connected(n, pairs())
    if attach:
        lines = [g for g in out if len(g) >= 2]
        singles = np.array([g[0] for g in out if len(g) == 1], dtype=np.int64)
        if lines and len(singles):
            free = np.ones(len(singles), bool)
            for g in sorted(lines, key=len, reverse=True):
                gh = float(np.median(h[g]))
                lo, hi = c0[g].min() - LINE_BAND * gh, c1[g].max() + LINE_BAND * gh
                s = singles
                ok = (free & (h[s] < gh) & (c0[s] >= lo) & (c1[s] <= hi)
                      & (np.maximum(a0[s], a0[g].min()) - np.minimum(a1[s], a1[g].max()) <= gap * gh))
                if ok.any():
                    g.extend(int(i) for i in s[ok])
                    free &= ~ok
            out = lines + [[int(i)] for i in singles[free]]
    return [sorted(g, key=lambda i: (a0[i], i)) for g in out]


# --------------------------------------------------------------------------- #
# glyph ink: the one ink accounting of raster text
# --------------------------------------------------------------------------- #


@dataclass
class GlyphInk:
    """The ink of an image as glyph candidates: the connected components left once the straight strokes longer than
    any glyph are taken out (a glyph touching a line, a leader or a hatch is still its own component), and their lines
    of text (:func:`text_lines`, rows and columns). Labels index ``boxes`` / ``sized`` / ``straight``; 0 is no ink."""

    labels: np.ndarray  # int32 label image of the glyph ink
    boxes: np.ndarray  # (n, 4) pixel-edge boxes per label
    sized: np.ndarray  # (n,) glyph-sized: GLYPH_MIN_MM .. GLYPH_MAX_MM
    straight: np.ndarray  # (n,) a straight stroke (dash, hatch line, centre-line piece; also a 1 or an I)
    lines: dict[str, list[list[int]]]  # axis → the lines of glyph-sized labels
    line_of: dict[str, np.ndarray]  # axis → (n,) the label's line index, −1 for none
    _framed: list[int] | None = None

    def text(self, axis: Axis) -> list[list[int]]:
        """The lines that are text: two glyphs or more, at least half of them not straight strokes (a row of
        parallel strokes is hatching or a dashed line), with a word in them — two glyphs a word space apart at most
        (ISO 3098; shapes a glyph height apart are line work in a row: two extension lines with their arrowheads);
        and, as lines of one, the glyphs in a frame of their own (:meth:`framed`: a datum letter in its box, an item
        number in its balloon, a letter in a frame cell)."""
        lines = [g for g in self.lines[axis] if len(g) >= 2 and 2 * int((~self.straight[g]).sum()) >= len(g)
                 and self._has_word(g, axis)]
        return lines + [[k] for k in self.framed() if (axis == "row") is (_glyph_axis(self.boxes[k]) == "row")]

    def _has_word(self, line: list[int], axis: Axis) -> bool:
        a0, a1 = _along(self.boxes[line], axis)
        o = np.argsort(a0)
        gaps = a0[o][1:] - np.maximum.accumulate(a1[o])[:-1]
        return bool(len(gaps)) and float(gaps.min()) <= WORD_SPACE * (cap_height(self, line, axis) or 0.0)

    def framed(self) -> list[int]:
        """The glyphs on a line of their own enclosed by a frame of other ink: looking out from the glyph to the four
        sides, the same component is met within the glyph's size, and its box holds the glyph's with room (a frame
        1.5 to 3.5 times the glyph: a datum box, an FCF cell, a balloon — not a concentric circle of a hole)."""
        if self._framed is not None:
            return self._framed
        alone = [k for k in np.flatnonzero(self.sized) if all(
            self.line_of[a][k] < 0 or len(self.lines[a][self.line_of[a][k]]) == 1 for a in ("row", "column"))]
        out = []
        h, w = self.labels.shape
        for k in alone:
            x0, y0, x1, y1 = self.boxes[k]
            size = max(x1 - x0, y1 - y0)
            cx, cy = int((x0 + x1) / 2), int((y0 + y1) / 2)
            reach = int(1.5 * size) + 2
            rays = (self.labels[cy, int(x1 + 0.5):min(w, int(x1 + 0.5) + reach)],
                    self.labels[cy, max(0, int(x0 + 0.5) - reach):max(0, int(x0 + 0.5))][::-1],
                    self.labels[int(y1 + 0.5):min(h, int(y1 + 0.5) + reach), cx],
                    self.labels[max(0, int(y0 + 0.5) - reach):max(0, int(y0 + 0.5)), cx][::-1])
            hits = {int(r[r > 0][0]) if (r > 0).any() else 0 for r in rays}
            if len(hits) != 1 or 0 in hits:
                continue
            j = hits.pop()
            fx0, fy0, fx1, fy1 = self.boxes[j]
            if (fx0 < x0 and fy0 < y0 and fx1 > x1 and fy1 > y1
                    and 1.5 * size <= max(fx1 - fx0, fy1 - fy0) <= 3.5 * size):
                out.append(int(k))
        self._framed = out
        return out

    def under(self, box: Box) -> np.ndarray:
        """The glyph-sized labels with ink inside a box."""
        x0, y0, x1, y1 = box
        sub = self.labels[max(0, int(y0 + 0.5)):max(0, int(y1 + 0.5)) + 1,
                          max(0, int(x0 + 0.5)):max(0, int(x1 + 0.5)) + 1]
        ids = np.unique(sub[sub > 0])
        return ids[self.sized[ids]]


def glyph_ink(image: np.ndarray, *, mm_per_px: float, ink: np.ndarray | None = None, tile_px: int = TILE_PX,
              overlap_px: int = TILE_OVERLAP_PX, strokes: bool = True) -> GlyphInk:
    """The glyph ink of a grayscale image (paper white); ``ink``: its binarization when the caller has one (255 = ink),
    else Otsu's. ``strokes=False`` keeps the long straight strokes (a quick look: the legibility count)."""
    if ink is None:
        ink = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    lo = max(MIN_TEXT_PX, GLYPH_MIN_MM / mm_per_px)
    hi = max(lo + 1.0, GLYPH_MAX_MM / mm_per_px)
    letters = without_long_strokes(ink, hi, tile_px=tile_px, overlap_px=overlap_px, glyph_px=lo) if strokes else ink
    n, labels, st, _ = cv2.connectedComponentsWithStats(letters, connectivity=8)
    x0, y0 = st[:, 0] - 0.5, st[:, 1] - 0.5
    boxes = np.c_[x0, y0, x0 + st[:, 2], y0 + st[:, 3]].astype(np.float64)
    sized = (np.maximum(st[:, 2], st[:, 3]) >= lo) & (st[:, 2] <= hi) & (st[:, 3] <= hi)
    sized[0] = False
    straight = _straight_strokes(labels, n)
    lines: dict[str, list[list[int]]] = {}
    line_of: dict[str, np.ndarray] = {}
    idx = np.flatnonzero(sized)
    for axis in ("row", "column"):
        groups = [[int(idx[k]) for k in g] for g in text_lines(boxes[idx], axis=axis)]  # type: ignore[arg-type]
        of = np.full(n, -1, np.int64)
        for gi, g in enumerate(groups):
            of[g] = gi
        lines[axis], line_of[axis] = groups, of
    return GlyphInk(labels, boxes, sized, straight, lines, line_of)


def without_long_strokes(ink: np.ndarray, length_px: float, *, tile_px: int = TILE_PX,
                         overlap_px: int = TILE_OVERLAP_PX, glyph_px: float = MIN_TEXT_PX) -> np.ndarray:
    """The ink without its straight strokes longer than ``length_px`` (no glyph has one: they are line work). A stroke
    is judged by its whole inked run along its own line, not by the piece a line detector returns: a line crossing a
    glyph comes back as short pieces either side of it and inside it, and is still one long stroke
    (:func:`_inked_extent`). Each stroke is cut out over that whole run (the stretches between and inside the glyphs it
    crosses, too short for the detector, included) across its own measured width, so a glyph beside it keeps its ink
    and a line through "10" leaves a 1 and a 0, never one blob of both. A piece the cut left smaller than a glyph
    (``glyph_px``) is bridged back across the cut to the ink it meets straight across it: a glyph's stroke the line
    crossed, not a scrap (two glyphs touching the line from either side stay two)."""
    out = ink.copy()
    h, w = ink.shape[:2]
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    segs = []
    for t in tile_grid(w, h, tile_px, overlap_px):
        found = lsd.detect(255 - ink[t.y0:t.y1, t.x0:t.x1])[0]
        if found is not None:
            s = found[:, 0, :].astype(np.float64) + (t.x0, t.y0, t.x0, t.y0)
            segs.append(s[np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) >= MIN_TEXT_PX / 2])
    if not segs or not sum(len(s) for s in segs):
        return out
    s = np.concatenate(segs)
    ends = _inked_extent(ink, s[:, :2], s[:, 2:], length_px)  # an edge of the stroke: its ink is in reach
    keep = np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) + ends.sum(axis=1) >= length_px
    s, ends = s[keep], ends[keep]
    d = s[:, 2:] - s[:, :2]
    u = d / np.hypot(d[:, 0], d[:, 1])[:, None]
    nrm = np.c_[-u[:, 1], u[:, 0]]
    reach = int(min(0.25 * length_px, 40)) + 2  # the widest stroke looked for, each side of the edge
    offs = np.arange(-reach, reach + 1, dtype=np.float64)
    start = s[:, :2] - ends[:, 0:1] * u  # the stroke's whole run: its width is measured along all of it
    span = d + ends.sum(axis=1)[:, None] * u
    fracs = np.linspace(0.05, 0.95, 9)
    across = np.full((len(s), len(fracs), 2), np.nan)  # (centre, width) of the stroke's ink run at places along it
    for q, frac in enumerate(fracs):
        p = start + frac * span
        xs = np.rint(p[:, 0:1] + offs[None, :] * nrm[:, 0:1]).astype(int)
        ys = np.rint(p[:, 1:2] + offs[None, :] * nrm[:, 1:2]).astype(int)
        inside = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
        on = np.zeros(xs.shape, bool)
        on[inside] = ink[ys[inside], xs[inside]] > 0
        for k in range(len(s)):
            run = _edge_run(on[k], reach)
            if run is not None:
                across[k, q] = ((offs[run[0]] + offs[run[1]]) / 2, run[1] - run[0] + 1)
    cuts = []
    for k in range(len(s)):
        if np.isnan(across[k, :, 1]).all():
            continue
        c, width = across[k, int(np.nanargmin(across[k, :, 1]))]  # the narrowest: a crossing only widens a run
        q0, q1 = s[k, :2] - ends[k, 0] * u[k] + c * nrm[k], s[k, 2:] + ends[k, 1] * u[k] + c * nrm[k]
        cv2.line(out, (int(round(q0[0] * 16)), int(round(q0[1] * 16))),
                 (int(round(q1[0] * 16)), int(round(q1[1] * 16))), 0, int(width) + 2, cv2.LINE_8, 4)
        cuts.append((q0, q1, k, width / 2 + 2.0))
    bridge = np.zeros_like(out)
    _, pieces, st, _ = cv2.connectedComponentsWithStats(out, connectivity=8)
    scrap = np.maximum(st[:, cv2.CC_STAT_WIDTH], st[:, cv2.CC_STAT_HEIGHT]) < glyph_px
    for q0, q1, k, half in cuts:  # a glyph the cut split: its ink meets the cut from both sides at one place
        t = np.arange(0.0, float(np.hypot(*(q1 - q0))) + 1.0)
        p = q0[None, :] + t[:, None] * u[k][None, :]

        def side(sign: float) -> np.ndarray:  # the first ink just beyond the cut (overlapping cuts of one line
            first = np.full(len(p), np.nan)       # widen it a little): its offset, NaN for none
            for off in np.arange(half, half + 4.0):
                q = np.rint(p + sign * off * nrm[k]).astype(int)
                ok = (q[:, 0] >= 0) & (q[:, 0] < w) & (q[:, 1] >= 0) & (q[:, 1] < h)
                hit = np.zeros(len(q), bool)
                hit[ok] = out[q[ok, 1], q[ok, 0]] > 0
                first[hit & np.isnan(first)] = off
            return first

        a, b = side(1.0), side(-1.0)
        for i in np.flatnonzero(~np.isnan(a) & ~np.isnan(b)):  # straight across: a stroke crossing the cut
            pa, pb = np.rint(p[i] + a[i] * nrm[k]).astype(int), np.rint(p[i] - b[i] * nrm[k]).astype(int)
            la, lb = pieces[pa[1], pa[0]], pieces[pb[1], pb[0]]
            if la != lb and (scrap[la] or scrap[lb]):
                cv2.line(bridge, (int(pa[0]), int(pa[1])), (int(pb[0]), int(pb[1])), 255, 1, cv2.LINE_8)
    return out | bridge


def _inked_extent(ink: np.ndarray, q0: np.ndarray, q1: np.ndarray, reach: float) -> np.ndarray:
    """Per piece ``q0 → q1`` of a stroke (its centre or an edge): how far the inked run along its line that holds it
    goes on beyond ``q0`` and beyond ``q1`` ((n, 2) px), looked for up to ``reach`` (inked: ink within a pixel of the
    line, so a glyph the line crosses carries it on and a paper gap ends it)."""
    d = q1 - q0
    length = np.hypot(d[:, 0], d[:, 1])
    u = d / np.maximum(length, 1e-9)[:, None]
    nrm = np.c_[-u[:, 1], u[:, 0]]
    steps = np.arange(1.0, math.ceil(reach) + 1.0)
    h, w = ink.shape[:2]
    out = np.zeros((len(q0), 2))
    for b0 in range(0, len(q0), 4096):
        sl = slice(b0, b0 + 4096)
        for side, start, sign in ((1, q1[sl], 1.0), (0, q0[sl], -1.0)):
            hit = np.zeros((len(start), len(steps)), bool)
            for off in (-1.0, 0.0, 1.0):
                xs = np.rint(start[:, 0:1] + sign * steps[None, :] * u[sl, 0:1] + off * nrm[sl, 0:1]).astype(np.int32)
                ys = np.rint(start[:, 1:2] + sign * steps[None, :] * u[sl, 1:2] + off * nrm[sl, 1:2]).astype(np.int32)
                ok = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
                hit[ok] |= ink[ys[ok], xs[ok]] > 0
            out[sl, side] = np.where(hit.all(axis=1), len(steps), np.argmin(hit, axis=1))  # inked before the first gap
    return out


def _edge_run(dark: np.ndarray, centre: int) -> tuple[int, int] | None:
    """The run of ink containing (or within 2 samples of) ``centre`` of a 1-D profile: (first, last) index."""
    hits = [c for c in (centre, centre - 1, centre + 1, centre - 2, centre + 2) if 0 <= c < len(dark) and dark[c]]
    if not hits:
        return None
    lo = hi = hits[0]
    while lo > 0 and dark[lo - 1]:
        lo -= 1
    while hi < len(dark) - 1 and dark[hi + 1]:
        hi += 1
    return lo, hi


def _straight_strokes(labels: np.ndarray, n: int) -> np.ndarray:
    """Per label: its ink is one straight stroke (spread across its principal axis ≤ :data:`STROKE_SPREAD` × along it,
    from the second moments of its pixels)."""
    ys, xs = np.nonzero(labels)
    lab = labels[ys, xs]
    cnt = np.maximum(np.bincount(lab, minlength=n), 1).astype(np.float64)
    mx, my = np.bincount(lab, xs, n) / cnt, np.bincount(lab, ys, n) / cnt
    sxx = np.bincount(lab, xs.astype(np.float64) ** 2, n) / cnt - mx ** 2
    syy = np.bincount(lab, ys.astype(np.float64) ** 2, n) / cnt - my ** 2
    sxy = np.bincount(lab, xs.astype(np.float64) * ys, n) / cnt - mx * my
    mid, dev = (sxx + syy) / 2, np.sqrt(((sxx - syy) / 2) ** 2 + sxy ** 2)
    minor, major = np.sqrt(np.maximum(mid - dev, 0)), np.sqrt(np.maximum(mid + dev, 0))
    return minor <= np.maximum(0.6, STROKE_SPREAD * major)


def _glyph_axis(box: np.ndarray) -> Axis:
    """The axis a lone glyph is read along: a row unless it is wider than tall (a letter on its side)."""
    return "column" if box[2] - box[0] > 1.2 * (box[3] - box[1]) else "row"


def _axis(angle: int) -> Axis:
    return "row" if angle in (0, 180) else "column"


def _across(boxes: np.ndarray, axis: Axis) -> tuple[np.ndarray, np.ndarray]:
    return (boxes[..., 1], boxes[..., 3]) if axis == "row" else (boxes[..., 0], boxes[..., 2])


def _along(boxes: np.ndarray, axis: Axis) -> tuple[np.ndarray, np.ndarray]:
    return (boxes[..., 0], boxes[..., 2]) if axis == "row" else (boxes[..., 1], boxes[..., 3])


def cap_height(glyphs: GlyphInk, members: Sequence[int], axis: Axis, angle: int | None = None) -> float | None:
    """ISO 3098 lettering height of a line from its glyph ink: the median height of its glyphs that reach the line's
    full height (digits and capitals), not counting the marks below it (dots, x-height letters) nor the glyphs that
    drop below another full-height glyph's baseline without starting lower (a bracket, a slash, a Ø or a descender
    reaching from the capital line down past the baseline) — in ``(5)`` the 5 is the lettering, however few
    capitals the line has. ``angle``: the reading direction (its baseline side); None for a line of glyph ink not
    read yet: a row reads at 0 (ISO 129), a column either way (the smaller height of the two)."""
    if not len(members):
        return None
    c0, c1 = _across(glyphs.boxes[list(members)], axis)
    return capitals(c0, c1, None if angle is None and axis == "column" else +1 if angle in (None, 0, 90) else -1)


def capitals(c0: np.ndarray, c1: np.ndarray, down: int | None, tol: float = 1.0) -> float:
    """The capital height of a line of glyphs from their extents ``c0..c1`` across it: the median height of the
    full-height glyphs (at least 0.6 of the tallest) that sit on the baseline — none drops below another's baseline
    without starting lower (a bracket, a slash, a Ø reaching past it). ``down``: +1 = the baseline is the high
    coordinate, −1 the low one, None either (the smaller); ``tol``: the measurement's own spread (a pixel)."""
    c0, c1 = np.asarray(c0, dtype=np.float64), np.asarray(c1, dtype=np.float64)
    if down is None:
        return min(capitals(c0, c1, +1, tol), capitals(c0, c1, -1, tol))
    if down < 0:
        c0, c1 = -c1, -c0
    hs = c1 - c0
    full = np.flatnonzero(hs >= 0.6 * hs.max())
    sits = [k for k in full if not any(c1[k] > c1[j] + tol and c0[k] <= c0[j] + tol for j in full if j != k)]
    return float(np.median(hs[sits or list(full)]))


def glyph_ring(d: float, cap: float) -> bool:
    """Whether a ring of height ``d`` is a glyph's size on a line of capital height ``cap`` (:data:`RING_MATCH`,
    :data:`SMALL_MARK`)."""
    return abs(d - cap) <= RING_MATCH * cap or d <= SMALL_MARK * cap


def in_words(a0: np.ndarray, a1: np.ndarray, letter: np.ndarray, cap: float,
             drawn: np.ndarray | None = None) -> np.ndarray:
    """Per member of one line of text (extents ``a0..a1`` along it): whether it belongs to the words of its letters —
    a letter, or a mark its neighbours tie to a letter with no gap wider than the line's own (:data:`WORD_GAP` × the
    capital height ``cap``). A member that is not a glyph (``drawn``: a hole with its centre lines, a ring of no
    glyph's size) is never tied and ties nothing beyond it, so a row of holes beside a tag is not lettering, however
    the line grouping reached it."""
    order = np.argsort(a0, kind="stable")
    out = np.asarray(letter, bool).copy()
    barrier = np.zeros(len(a0), bool) if drawn is None else np.asarray(drawn, bool)
    space = WORD_GAP * cap
    for seq in (order, order[::-1]):  # tied from the left, then from the right
        tied = False
        for k, i in enumerate(seq):
            if letter[i]:
                tied = True
                continue
            j = seq[k - 1] if k else i
            tied = tied and not barrier[i] and max(a0[i], a0[j]) - min(a1[i], a1[j]) <= space
            out[i] |= tied
    return out


def _union(boxes: Sequence[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


# --------------------------------------------------------------------------- #
# Tesseract
# --------------------------------------------------------------------------- #


def _rotate(img: np.ndarray, angle: int) -> np.ndarray:
    """The image turned so text of reading direction ``angle`` reads left to right."""
    if angle == 0:
        return img
    return np.ascontiguousarray(np.rot90(img, k=-1 if angle == 90 else 1))


def _unrotate_box(box: Box, angle: int, w: int, h: int) -> Box:
    """A box of the turned image (:func:`_rotate`) back in the image of size ``w`` × ``h``."""
    u0, v0, u1, v1 = box
    if angle == 0:
        return box
    if angle == 90:  # turned clockwise: (u, v) -> (x = v, y = h - 1 - u)
        return (v0, h - 1 - u1, v1, h - 1 - u0)
    return (w - 1 - v1, u0, w - 1 - v0, u1)  # counter-clockwise: (u, v) -> (x = w - 1 - v, y = u)


def _has_content(text: str) -> bool:
    return any(ch.isalnum() or ch in _DRAWING_SYMBOLS or has_cjk(ch) for ch in text)


def glyph_share(glyphs: GlyphInk, box: Box, angle: int) -> float:
    """Share of the glyph ink in a word box (page px) made of glyph-shaped components: glyph-sized (the profile's
    glyph range: a ring larger than any glyph is no letter however a reader reads it), whole inside the box (a
    quarter of the text height of slack) and at least a third of the text height across the reading direction.
    Shapes running through or past the box are not glyphs; straight line work is no longer in the glyph ink at all
    (:func:`without_long_strokes`), so a glyph touching a line still counts."""
    x0, y0, x1, y1 = box
    hgt = (y1 - y0) if angle == 0 else (x1 - x0)
    pad = 0.25 * hgt
    sub = glyphs.labels[max(0, int(y0 + 0.5)):int(y1 + 0.5) + 1, max(0, int(x0 + 0.5)):int(x1 + 0.5) + 1]
    ids, counts = np.unique(sub[sub > 0], return_counts=True)
    if not len(ids):
        return 0.0
    b = glyphs.boxes[ids]
    across = (b[:, 3] - b[:, 1]) if angle == 0 else (b[:, 2] - b[:, 0])
    inside = (b[:, 0] >= x0 - pad) & (b[:, 1] >= y0 - pad) & (b[:, 2] <= x1 + pad + 1) & (b[:, 3] <= y1 + pad + 1)
    glyph = inside & (across >= hgt / 3) & glyphs.sized[ids]
    return float(counts[glyph].sum() / counts.sum())


def encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise ValueError("could not encode a PNG")
    return buf.tobytes()


class TesseractEngine:
    """The Tesseract CLI as a reader. ``available`` is False (with ``reason``) when the binary or every requested
    language is missing; reads then return nothing and say so."""

    reader = "tesseract"

    def __init__(self, cmd: str = "tesseract", tessdata_dir: str | Path | None = None, *,
                 languages: Sequence[str] = TESSERACT_LANGUAGES, timeout_s: float = 120.0,
                 workers: int | None = None) -> None:
        self.cmd = cmd
        self.tessdata_dir = str(tessdata_dir) if tessdata_dir else None
        self.timeout_s = timeout_s
        self.workers = workers or max(1, min(4, os.cpu_count() or 1))
        self.version = ""
        self.languages: tuple[str, ...] = ()
        self.missing_languages: tuple[str, ...] = ()
        self.reason = ""
        try:
            ver = subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=30)
            listed = subprocess.run([cmd, *self._datadir(), "--list-langs"], capture_output=True, text=True,
                                    timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            self.reason = f"tesseract not runnable ({cmd}): {type(exc).__name__}"
            return
        first = (ver.stdout or ver.stderr).strip().splitlines()
        if ver.returncode != 0 or not first or not first[0].startswith("tesseract"):
            self.reason = f"tesseract --version failed ({cmd}, exit {ver.returncode})"
            return
        self.version = first[0].split()[1] if len(first[0].split()) > 1 else "unknown"
        have = {ln.strip() for ln in listed.stdout.splitlines()[1:] if ln.strip()}
        self.languages = tuple(lang for lang in languages if lang in have)
        self.missing_languages = tuple(lang for lang in languages if lang not in have)
        if not self.languages:
            self.reason = f"tesseract has none of the languages {', '.join(languages)}"

    @property
    def available(self) -> bool:
        return not self.reason

    def describe(self) -> str:
        if not self.available:
            return "unavailable"
        missing = f"; missing {','.join(self.missing_languages)}" if self.missing_languages else ""
        return f"tesseract {self.version} ({'+'.join(self.languages)}{missing}; psm {TESSERACT_PSM})"

    def _datadir(self) -> list[str]:
        return ["--tessdata-dir", self.tessdata_dir] if self.tessdata_dir else []

    def _run(self, img: np.ndarray) -> tuple[list[tuple[str, float, Box]], str | None]:
        """Words (text, conf, box in ``img`` px) of one image, or an error."""
        args = [self.cmd, "stdin", "stdout", *self._datadir(), "-l", "+".join(self.languages),
                "--psm", str(TESSERACT_PSM), "--dpi", str(TESSERACT_DPI), "tsv"]
        try:
            res = subprocess.run(args, input=encode_png(img), capture_output=True, timeout=self.timeout_s,
                                 env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        except subprocess.TimeoutExpired:
            return [], f"timed out after {self.timeout_s:g} s"
        except OSError as exc:
            return [], f"not runnable: {type(exc).__name__}"
        if res.returncode != 0:
            return [], f"exit {res.returncode}"
        words = []
        for line in res.stdout.decode("utf-8", "replace").splitlines()[1:]:
            col = line.split("\t")
            if len(col) != 12 or col[0] != "5" or not col[11].strip():
                continue
            left, top, width, height = (int(v) for v in col[6:10])
            words.append((col[11].strip(), float(col[10]),
                          (left - 0.5, top - 0.5, left + width - 0.5, top + height - 0.5)))
        return words, None

    def read_words(self, image: np.ndarray, *, tile_px: int, overlap_px: int, rotations: Sequence[int] = ROTATIONS,
                   glyphs: GlyphInk | None = None) -> tuple[list[OcrWord], list[str], list[OcrCondition]]:
        """All words of the image (deduplicated across tiles and rotations), the warnings of the read and where it
        failed (``reader_failed:tesseract`` over each tile that failed or timed out; the whole image when the reader
        is unavailable). ``glyphs``: the image's glyph ink (computed at the assumed scale when not given)."""
        if not self.available:
            return [], [f"reader_unavailable: {self.reason}; no raster text was read"], [
                OcrCondition("reader_failed:tesseract", None, f"unavailable: {self.reason}")]
        h, w = image.shape[:2]
        tiles = tile_grid(w, h, tile_px, overlap_px)
        jobs = [(t, a) for t in tiles for a in rotations]

        def run(job: tuple[Tile, int]) -> tuple[Tile, int, list[tuple[str, float, Box]], str | None]:
            t, a = job
            crop = image[t.y0:t.y1, t.x0:t.x1]
            words, err = self._run(_rotate(crop, a))
            tw, th = t.x1 - t.x0, t.y1 - t.y0
            return t, a, [(s, c, _unrotate_box(b, a, tw, th)) for s, c, b in words], err

        with ThreadPoolExecutor(self.workers) as pool:
            results = list(pool.map(run, jobs))
        if glyphs is None:  # a quick look (the legibility count): line work stays in the ink
            glyphs = glyph_ink(image, mm_per_px=25.4 / DEFAULT_ASSUMED_DPI, tile_px=tile_px, overlap_px=overlap_px,
                               strokes=False)
        words: list[OcrWord] = []
        cut: list[Box] = []
        warnings: list[str] = []
        failed: list[OcrCondition] = []
        for t, a, found, err in results:
            if err:
                warnings.append(f"tesseract failed on tile {t.index} at {a}°: {err}; text there was not read")
                failed.append(OcrCondition("reader_failed:tesseract", (t.x0 - 0.5, t.y0 - 0.5, t.x1 - 0.5, t.y1 - 0.5),
                                           f"tile {t.index} at {a}°: {err}"))
            for s, c, tbox in found:
                hgt = (tbox[3] - tbox[1]) if a == 0 else (tbox[2] - tbox[0])
                if c < MIN_WORD_CONF or hgt < MIN_TEXT_PX or not _has_content(s):
                    continue
                x0, y0, x1, y1 = tbox
                box = (x0 + t.x0, y0 + t.y0, x1 + t.x0, y1 + t.y0)
                if c / 100 + glyph_share(glyphs, box, a) < 1.0:
                    continue
                m = edge_margin(box, t)
                if m > 1.0:
                    words.append(OcrWord(s, c, box, a, t.index, m))
                elif c >= LEGIBLE_WORD_CONF:  # cut by the tile: a neighbour sees it whole if it fits the overlap
                    cut.append(box)
        kept = dedup_words(words)
        lost = sum(all(overlap_ratio(b, k.box) < 0.3 for k in kept) for b in cut)
        if lost:
            warnings.append(f"{lost} word(s) longer than the tile overlap were cut by a seam in every tile; not read")
        return kept, warnings, failed

    def legibility(self, image: np.ndarray, *, tile_px: int, overlap_px: int) -> float | None:
        """Characters read with confidence ≥ :data:`LEGIBLE_WORD_CONF` at 0° (orientation / mirror checks)."""
        if not self.available:
            return None
        words, _, _ = self.read_words(image, tile_px=tile_px, overlap_px=overlap_px, rotations=(0,))
        return float(sum(sum(ch.isalnum() for ch in w.text) for w in words if w.conf >= LEGIBLE_WORD_CONF))


# --------------------------------------------------------------------------- #
# runs
# --------------------------------------------------------------------------- #


def _frame(box: Box, angle: int) -> tuple[float, float, float, float]:
    """(along0, along1, across0, across1) of a box in its reading frame."""
    x0, y0, x1, y1 = box
    if angle == 0:
        return x0, x1, y0, y1
    if angle == 90:  # reads upward: along = -y
        return -y1, -y0, x0, x1
    return y0, y1, -x1, -x0  # reads downward: along = y, across = -x


def _make_run(words: list[OcrWord]) -> OcrRun:
    words = sorted(words, key=lambda w: _frame(w.box, w.angle)[0])
    return OcrRun(angle=words[0].angle, words=words, box=_union([w.box for w in words]),
                  height_px=median(w.height for w in words), tesseract=" ".join(w.text for w in words),
                  tesseract_conf=sum(w.conf for w in words) / len(words))


def group_runs(words: list[OcrWord]) -> list[OcrRun]:
    """Words → line runs: per reading direction, the words :func:`text_lines` puts on one line (in the words' reading
    frame). A run is never split to fit a reader's crop (a long crop is wrapped instead: :func:`crop_run`), so a
    dimension's tolerance stays with its value."""
    runs: list[OcrRun] = []
    for angle in ROTATIONS:
        ws = [w for w in words if w.angle == angle]
        if not ws:
            continue
        frames = np.array([_frame(w.box, angle) for w in ws])
        for g in text_lines(frames[:, [0, 2, 1, 3]], axis="row"):
            runs.append(_make_run([ws[i] for i in g]))
    return sorted(runs, key=lambda r: (r.box[1], r.box[0]))


def run_score(run: OcrRun) -> float:
    return sum(w.score for w in run.words)


def select_runs(runs: list[OcrRun]) -> list[OcrRun]:
    """One reading direction per place, decided per run, not per word: text read in the wrong direction gives a
    few confident symmetric words (an upside-down ``60`` reads ``09``) but loses on the whole line. Between the two
    vertical directions the drawing convention breaks a near tie (ISO 129: vertical text reads from the right, 90°):
    a 90° reading scoring at least :data:`VERTICAL_CONVENTION` of the 270° one keeps the place. The model reader
    decides the direction on its own (:func:`crop_run` shows it the page's orientation), so a wrong choice here is a
    disagreement, never an agreement by construction."""
    kept: list[OcrRun] = []
    for r in sorted(runs, key=lambda r: (-run_score(r), r.box)):
        rivals = [k for k in kept if k.angle != r.angle and overlap_ratio(r.box, k.box) >= 0.3]
        if not rivals:
            kept.append(r)
        elif r.angle == 90 and all(k.angle == 270 and run_score(r) >= VERTICAL_CONVENTION * run_score(k)
                                   for k in rivals):
            gone = {id(k) for k in rivals}
            kept = [k for k in kept if id(k) not in gone] + [r]
    return sorted(kept, key=lambda r: (r.box[1], r.box[0]))


def ink_extent(glyphs: GlyphInk, run: OcrRun) -> tuple[Box, bool, float | None, set[int]]:
    """The run's line as its glyph ink shows it, independent of the reader's box: the lines of glyphs
    (:func:`text_lines`, along the run's axis) on the box's band, whole — a glyph joined to a leader or a crossing
    line included, the line work is not in the glyph ink; a blob that merely lies in a loose box is not. Returns the extent (image px, the box included),
    whether the ink runs on beyond the box along the line by more than a third of the glyph height (a glyph the reader
    dropped: the reading may be truncated), the line's capital height (:func:`cap_height`) and the labels taken."""
    axis = _axis(run.angle)
    ids = glyphs.under(run.box)
    if not len(ids):
        return run.box, False, None, set()
    bc0, bc1 = _across(np.asarray(run.box, dtype=np.float64), axis)
    c0, c1 = _across(glyphs.boxes[ids], axis)
    on = np.minimum(c1, bc1) - np.maximum(c0, bc0) >= 0.5 * np.minimum(c1 - c0, bc1 - bc0)
    ids = ids[on]
    if not len(ids):
        return run.box, False, None, set()
    # the run is one line of text: the lines of glyphs under its box, not every blob a loose box holds (an
    # arrowhead, a dot); a run of one glyph is the glyph nearest its box's middle
    lines = glyphs.lines[axis]
    groups = {int(glyphs.line_of[axis][i]) for i in ids}
    chosen = [g for g in groups if len(lines[g]) >= 2]
    if not chosen:
        mid = np.array([(run.box[0] + run.box[2]) / 2, (run.box[1] + run.box[3]) / 2])
        b = glyphs.boxes[ids]
        near = int(ids[np.argmin(np.hypot((b[:, 0] + b[:, 2]) / 2 - mid[0], (b[:, 1] + b[:, 3]) / 2 - mid[1]))])
        chosen = [int(glyphs.line_of[axis][near])]
    members = sorted({int(m) for g in chosen for m in lines[g]})
    cap = cap_height(glyphs, members, axis, run.angle)
    ext = glyphs.boxes[members]
    ink = (float(ext[:, 0].min()), float(ext[:, 1].min()), float(ext[:, 2].max()), float(ext[:, 3].max()))
    a0, a1 = _along(np.asarray(run.box, dtype=np.float64), axis)
    e0, e1 = _along(np.asarray(ink, dtype=np.float64), axis)
    hgt = cap or run.height_px
    beyond = bool(e0 < a0 - hgt / 3 or e1 > a1 + hgt / 3)
    return _union([run.box, ink]), beyond, cap, set(members)


def _one_run_per_line(glyphs: GlyphInk, runs: list[OcrRun]) -> list[OcrRun]:
    """Runs of one direction on one line of glyph ink (:func:`ink_extent`) are one run: a line is read whole, however
    the reader's boxes split it (a glyph a line crosses may fall outside its word's box and push the next word beyond
    the word gap)."""
    lines = [ink_extent(glyphs, r)[3] for r in runs]
    groups = connected(len(runs), ((i, j) for i in range(len(runs)) for j in range(i + 1, len(runs))
                                   if runs[i].angle == runs[j].angle and lines[i] & lines[j]))
    out = [runs[g[0]] if len(g) == 1 else _make_run([w for i in g for w in runs[i].words]) for g in groups]
    return sorted(out, key=lambda r: (r.box[1], r.box[0]))


def _ink_run(glyphs: GlyphInk, axis: Axis, members: list[int]) -> OcrRun:
    """A line of glyph ink no Tesseract word was read on, as a run only the model reads (direction: its axis until
    the model gives one)."""
    b = glyphs.boxes[members]
    box = (float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max()))
    cap = cap_height(glyphs, members, axis)
    c0, c1 = _across(b, axis)
    return OcrRun(angle=0 if axis == "row" else 90, words=[], box=box, height_px=float(np.median(c1 - c0)),
                  tesseract="", tesseract_conf=0.0, ink_box=box, cap_px=cap, found_by="ink")


# --------------------------------------------------------------------------- #
# model crop reader
# --------------------------------------------------------------------------- #

#: ``call(images, system, user, schema, crops=n) -> dict``: one structured vision request (provider, model snapshot,
#: tracing and errors are the caller's); ``images`` are PNG bytes holding ``crops`` text crops
#: (``pipeline.ModelCall``).
CropCall = Callable[..., Any]

CROPS_PROMPT_VERSION = "dr-crops/3"

CROPS_SYSTEM = (
    "You transcribe text crops cut from a mechanical engineering drawing. The image is a contact sheet: every row "
    "starts with a grey label box '#n' (the crop number, not part of the text) followed by one crop.\n"
    "Each crop is shown exactly as it lies on the drawing, never turned: its text may read left to right, bottom to "
    "top, top to bottom or upside down. For each number, write the characters of the text line through the middle of "
    "its crop as they read with the text turned upright, and give the direction the text reads on the sheet: 0 = left "
    "to right, 90 = bottom to top (turned a quarter turn counter-clockwise), 180 = upside down, 270 = top to bottom. "
    "Decide the direction from the glyphs themselves. A long line is wrapped: its crop then holds several pieces "
    "separated by dotted rules; with the text turned upright, read them from the top piece to the bottom piece as one "
    "line. If a character of that line is cut off at the crop's edge, write '?' for it.\n"
    "Rules: copy, never correct, complete, translate or normalise. Keep letter case (H7 and h7 differ). Keep the "
    "decimal separator as printed (0.021 and 0,021 differ; 0.21 and 0.021 differ). Write symbols as printed: "
    "Ø diameter, ± plus-minus, ° degree, µ micro, × times, R radius, M thread. Write a character you cannot read "
    "with certainty as '?'. Return an empty string (direction 0) for a crop without readable text. Answer only with "
    "the JSON object."
)

CROPS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"n": {"type": "integer"}, "text": {"type": "string"},
                               "direction": {"type": "integer", "enum": [0, 90, 180, 270]}},
                "required": ["n", "text", "direction"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")
    n: int
    text: str = Field(max_length=400)
    direction: Literal[0, 90, 180, 270]


class _Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    items: list[_Item]


def validate_reply(data: Any, count: int) -> tuple[dict[int, tuple[str, int]], list[str]]:
    """The readings of a reply (crop number → (text, direction)) and the problems that call for a repair. A reply
    with problems is never partly used (:meth:`ModelCropReader.read`)."""
    try:
        reply = _Reply.model_validate(data)
    except ValidationError as exc:
        return {}, [f"{'.'.join(str(x) for x in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()[:10]]
    seen: dict[int, list[tuple[str, int]]] = {}
    for item in reply.items:
        seen.setdefault(item.n, []).append((item.text, item.direction))
    problems = []
    if bad := sorted(n for n in seen if not 1 <= n <= count):
        problems.append(f"numbers outside 1..{count}: {bad[:10]}")
    if dup := sorted(n for n, v in seen.items() if len(v) > 1):
        problems.append(f"numbers given more than once: {dup[:10]}")
    if missing := [n for n in range(1, count + 1) if n not in seen]:
        problems.append(f"numbers missing: {missing[:20]}")
    return {n: v[0] for n, v in seen.items() if 1 <= n <= count and len(v) == 1}, problems


_WRAP_GAP = 6  # px between the pieces of a wrapped crop (a dotted rule in the middle)


def crop_run(image: np.ndarray, run: OcrRun) -> tuple[np.ndarray, int]:
    """The run's crop as it lies on the page (never turned: the model decides the reading direction itself), cut from
    the line's ink (:func:`ink_extent`) with the reader's box, at native resolution: :data:`CROP_REACH` × the glyph
    height along the line (a neighbouring glyph shows cut at the edge and the model marks it ``?``), :data:`CROP_PAD`
    across it. A crop longer than :data:`MODEL_CROP_MAX_PX` along its line is wrapped — cut at the emptiest places
    between glyphs into pieces, never split into separate runs and never shrunk below its resolution (only a crop
    thicker than the limit is downscaled). A horizontal line's pieces are stacked top to bottom (left piece first), a
    vertical line's stand side by side (bottom piece first), so turned upright either way they read top to bottom.
    Returns the crop and its number of pieces."""
    h, w = image.shape[:2]
    hgt = run.cap_px or run.height_px
    along, across = max(4.0, CROP_REACH * hgt), max(4.0, CROP_PAD * hgt)
    vertical = run.angle in (90, 270)
    px, py = (across, along) if vertical else (along, across)
    x0, y0, x1, y1 = _union([run.box, run.ink_box or run.box])
    crop = image[max(0, int(y0 - py)):min(h, int(np.ceil(y1 + py)) + 1),
                 max(0, int(x0 - px)):min(w, int(np.ceil(x1 + px)) + 1)]
    if vertical:  # wrap in the frame where the line runs left to right (page bottom on the left), then turn back
        flat, pieces = _wrap(np.ascontiguousarray(np.rot90(crop, -1)))
        return np.ascontiguousarray(np.rot90(flat, 1)), pieces
    return _wrap(crop)


def _wrap(crop: np.ndarray) -> tuple[np.ndarray, int]:
    """A crop whose line runs left to right, wrapped into pieces stacked top to bottom when it is longer than the
    limit (downscaled only when it is taller than the limit)."""
    if crop.shape[0] > MODEL_CROP_MAX_PX:
        f = MODEL_CROP_MAX_PX / crop.shape[0]
        crop = cv2.resize(crop, (max(1, round(crop.shape[1] * f)), MODEL_CROP_MAX_PX), interpolation=cv2.INTER_AREA)
    if crop.shape[1] <= MODEL_CROP_MAX_PX:
        return crop, 1
    darkness = (255 - crop.astype(np.int32)).sum(axis=0)
    pieces, start = [], 0
    while crop.shape[1] - start > MODEL_CROP_MAX_PX:
        lo = start + MODEL_CROP_MAX_PX // 2
        cut = lo + int(np.argmin(darkness[lo:start + MODEL_CROP_MAX_PX]))
        pieces.append(crop[:, start:cut])
        start = cut
    pieces.append(crop[:, start:])
    width = max(p.shape[1] for p in pieces)
    rows = []
    for k, piece in enumerate(pieces):
        row = np.full((crop.shape[0], width), 255, np.uint8)
        row[:, :piece.shape[1]] = piece
        rows.append(row)
        if k < len(pieces) - 1:
            rule = np.full((_WRAP_GAP, width), 255, np.uint8)
            rule[_WRAP_GAP // 2, ::4] = 120
            rows.append(rule)
    return np.vstack(rows), len(pieces)


_LABEL_W = 84
_MARGIN = 8


def contact_sheet(crops: Sequence[np.ndarray]) -> np.ndarray:
    """One grayscale image: a row per crop, a grey ``#n`` label box at the left, mid-grey rules between rows."""
    width = _LABEL_W + 2 * _MARGIN + max(c.shape[1] for c in crops)
    rows = []
    for n, crop in enumerate(crops, start=1):
        rh = max(crop.shape[0], 40) + 2 * _MARGIN
        row = np.full((rh, width), 255, np.uint8)
        cv2.rectangle(row, (4, 4), (_LABEL_W - 4, rh - 5), 200, thickness=-1)
        cv2.putText(row, f"#{n}", (10, rh // 2 + 9), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 60, 2, cv2.LINE_AA)
        top = (rh - crop.shape[0]) // 2
        row[top:top + crop.shape[0], _LABEL_W + _MARGIN:_LABEL_W + _MARGIN + crop.shape[1]] = crop
        rows.append(row)
        rows.append(np.full((3, width), 150, np.uint8))
    return np.vstack(rows[:-1])


class ModelCropReader:
    """The second, independent reader: the configured vision model on crops of the lines found (by Tesseract's words
    or by the glyph ink alone), shown as they lie on the page."""

    reader = "model"

    def __init__(self, call: CropCall, *, version: str, max_repairs: int = 1) -> None:
        self.call = call
        self.version = f"{version}; prompt {CROPS_PROMPT_VERSION}"
        self.max_repairs = max_repairs

    def read(self, image: np.ndarray, runs: Sequence[OcrRun]) -> tuple[dict[int, tuple[str, int]],
                                                                       list[dict[str, Any]], list[str], list[int]]:
        """Readings by run index (text, direction), the call records, warnings and the runs left unread by a reply
        still invalid after repair. Such a reply is unusable as a whole — a model that lost its place numbers its
        items wrong, so even its valid-looking items may belong to another crop: none of its readings is used and every
        run of its contact sheet is unread."""
        readings: dict[int, tuple[str, int]] = {}
        calls: list[dict[str, Any]] = []
        warnings: list[str] = []
        invalid: list[int] = []
        for start in range(0, len(runs), MODEL_CROPS_PER_CALL):
            batch = list(range(start, min(start + MODEL_CROPS_PER_CALL, len(runs))))
            crops = [crop_run(image, runs[i])[0] for i in batch]
            png = encode_png(contact_sheet(crops))
            n = len(batch)
            user = (f"The contact sheet holds {n} crops numbered 1 to {n}. Return "
                    '{"items": [{"n": 1, "text": "...", "direction": 0}, ...]} with exactly one item for every number.')
            got: dict[int, tuple[str, int]] = {}
            problems: list[str] = []
            for attempt in range(self.max_repairs + 1):
                data = self.call([png], CROPS_SYSTEM, user, CROPS_SCHEMA, crops=n)
                got, problems = validate_reply(data, n)
                calls.append({"reader": self.reader, "version": self.version, "purpose": "drawing_text_crops",
                              "repair": attempt > 0, "crops": n, "image_bytes": len(png), "images": 1,
                              "problems": len(problems)})
                if not problems:
                    break
                user = (f"Your previous reply was not valid: {'; '.join(problems)}. Previous reply: "
                        f"{str(data)[:4000]}\nReturn the complete JSON again: one item for every number 1 to {n}.")
            if problems:
                warnings.append(f"model reader: crops {batch[0] + 1}-{batch[-1] + 1} still invalid after repair "
                                f"({'; '.join(problems)}); none of its readings is used, {n} run(s) have one reader")
                invalid += batch
                continue
            readings.update({batch[k - 1]: reading for k, reading in got.items()})
        return readings, calls, warnings, invalid


# --------------------------------------------------------------------------- #
# the two readers of a page
# --------------------------------------------------------------------------- #


def reconcile(run: OcrRun, *, tesseract_version: str, model_version: str | None, cjk_capable: bool) -> bool:
    """Set ``readers`` / ``agreed`` / ``text`` of a run from its readings: agreed when both texts agree (§3.4) **and**
    the model read the text in the run's direction. A line only the glyph ink found has the model's reading alone
    (in the model's direction). Returns True when the run is CJK text that Tesseract cannot read (it then has the
    model reading only)."""
    model = (ReaderOutput(reader="model", version=model_version or "", text=run.model[:400])
             if run.model is not None else None)
    if run.found_by == "ink":
        run.readers, run.agreed, run.text = ([model] if model else []), False, (model.text if model else "")
        if run.model_angle is not None:
            run.angle = run.model_angle
        return False
    tess = ReaderOutput(reader="tesseract", version=tesseract_version, text=run.tesseract[:400],
                        score=round(run.tesseract_conf / 100, 4))
    if model is not None and has_cjk(run.model or "") and not cjk_capable:
        run.readers, run.agreed, run.text = [model], False, model.text
        return True
    run.readers = [tess] + ([model] if model else [])
    run.agreed = agree(run.tesseract, run.model) and run.model_angle == run.angle
    # agreed: the model's reading (same characters, natural spacing and symbols); otherwise Tesseract's (it located
    # the run). Either way the readers carry both strings.
    run.text = (model.text if run.agreed and model else tess.text)
    return False


class RasterOcr:
    """Tesseract (word boxes + first reading) and, when given, the model crop reader (second reading)."""

    def __init__(self, tesseract: TesseractEngine, model: ModelCropReader | None = None) -> None:
        self.tesseract = tesseract
        self.model = model

    def versions(self) -> dict[str, str]:
        v = {"ocr": OCR_VERSION, "tesseract": self.tesseract.describe()}
        v["model_reader"] = self.model.version if self.model else "disabled"
        return v

    def legibility(self, image: np.ndarray, *, tile_px: int, overlap_px: int) -> float | None:
        return self.tesseract.legibility(image, tile_px=tile_px, overlap_px=overlap_px)

    def read(self, image: np.ndarray, *, min_glyph_px: int, tile_px: int, overlap_px: int,
             mm_per_px: float | None = None) -> OcrResult:
        """Both readers on one image. Every profile limit met is an :class:`OcrCondition` (the gate acts on those;
        the warnings are for people): text whose capital height (from its glyph ink) is below ``min_glyph_px``;
        Tesseract missing or failing on a tile; the model's reply still invalid after repair, over the runs it left
        unread (``reader_failed:model``); a line whose ink runs on beyond what Tesseract read (``text_cut``); a line
        of glyph ink no reader read (``region_unread``). ``reader_failed:*`` is only a real read failure: a model
        reader the run turned off is no condition (single-reader text is never exact by ``TextRun.exact``), and a
        model call that raised is recorded by the caller (``pipeline``), which owns that call."""
        glyphs = glyph_ink(image, mm_per_px=mm_per_px or 25.4 / DEFAULT_ASSUMED_DPI, tile_px=tile_px,
                           overlap_px=overlap_px)
        words, warnings, conditions = self.tesseract.read_words(image, tile_px=tile_px, overlap_px=overlap_px,
                                                                glyphs=glyphs)
        runs = _one_run_per_line(glyphs, select_runs(group_runs(words)))
        read: set[int] = set()
        for r in runs:
            r.ink_box, beyond, r.cap_px, members = ink_extent(glyphs, r)
            read |= members
            if beyond:
                conditions.append(OcrCondition("text_cut", r.ink_box,
                                               f"ink beyond the words read as {r.tesseract[:80]!r}"))
        found: list[OcrRun] = []  # lines of glyph ink no word was read on
        taken: set[int] = set(read)
        for axis in ("row", "column"):
            for g in glyphs.text(axis):  # type: ignore[arg-type]
                if not taken.intersection(g):
                    found.append(_ink_run(glyphs, axis, g))  # type: ignore[arg-type]
                    taken.update(g)
        calls: list[dict[str, Any]] = []
        model = self.model
        if model is None:
            if runs:
                warnings.append("model reader disabled: every raster text run has one reader (needs review)")
        elif runs or found:
            try:
                readings, calls, w, invalid = model.read(image, [*runs, *found])
            except ModelReaderError as exc:
                warnings.append(f"model_reader_failed: {str(exc)[:200]}; every raster text run has one reader "
                                "(needs review)")
                model = None
            else:
                warnings += w
                both = [*runs, *found]
                conditions += [OcrCondition("reader_failed:model", both[i].box, "reply invalid after repair")
                               for i in invalid]
                for i, (text, direction) in readings.items():
                    both[i].model, both[i].model_angle = text, direction
        tv = self.tesseract.describe()
        cjk_capable = "chi_sim" in self.tesseract.languages
        cjk_single = sum(reconcile(r, tesseract_version=tv, model_version=model.version if model else None,
                                   cjk_capable=cjk_capable) for r in runs)
        if self.tesseract.available and not cjk_capable:
            warnings.append("tesseract has no chi_sim: Chinese text is not read by tesseract"
                            + (f"; {cjk_single} Chinese run(s) have the model reading only" if cjk_single else ""))
        unread = 0
        for r in found:
            reconcile(r, tesseract_version=tv, model_version=model.version if model else None, cjk_capable=cjk_capable)
            if r.text.strip():
                runs.append(r)
            else:
                unread += 1
                conditions.append(OcrCondition("region_unread", r.box, "a line of glyph ink no reader read"))
        if unread:
            warnings.append(f"{unread} line(s) of glyph ink no reader read: region_unread")
        small = [r for r in runs if (r.cap_px or r.height_px) < min_glyph_px]
        if small:
            warnings.append(f"{len(small)} text run(s) below the minimum glyph height {min_glyph_px} px "
                            f"(smallest {min(r.cap_px or r.height_px for r in small):.0f} px): outside the profile")
            conditions += [OcrCondition("glyph_below_min", r.ink_box or r.box,
                                        f"capital height {r.cap_px or r.height_px:.0f} px < {min_glyph_px} px")
                           for r in small]
        runs.sort(key=lambda r: (r.box[1], r.box[0]))
        return OcrResult(runs=runs, versions=self.versions(), calls=calls, warnings=warnings, conditions=conditions,
                         glyphs=glyphs)


def text_run(run: OcrRun, prim_id: str, to_mm: Callable[[P2], P2], mm_per_px: float, *,
             source: Literal["ocr", "glyph_outline"] = "ocr") -> TextRun:
    """A run (page image px, pixel centres at integers) as an IR text run in paper mm (``to_mm``: px → paper mm, y
    up)."""
    x0, y0, x1, y1 = run.box
    corners = [to_mm(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    # origin: the start of the baseline — lower-left for 0°, lower-right px corner for 90°, upper-left for 270°,
    # upper-right for 180°
    origin_px = {0: (x0, y1), 90: (x1, y1), 270: (x0, y0), 180: (x1, y0)}[run.angle]
    along = (x1 - x0) if run.angle in (0, 180) else (y1 - y0)
    height = run.cap_px or run.height_px
    return TextRun(id=prim_id, origin="raster", source=source, text=run.text, origin_pt=to_mm(origin_px),
                   angle_deg=float(run.angle), height_mm=max(height * mm_per_px, 1e-6),
                   width_mm=along * mm_per_px, bbox=(min(xs), min(ys), max(xs), max(ys)),
                   readers=run.readers, agreed=run.agreed,
                   source_ref=f"px {x0:.0f},{y0:.0f}-{x1:.0f},{y1:.0f} @{run.angle}")


@dataclass
class _InkLines:
    """The ink of a rendered region as glyph-sized components (px boxes; not cut by the region's edge, not specks)
    grouped into horizontal lines (:func:`text_lines`)."""

    x0: np.ndarray
    y0: np.ndarray
    x1: np.ndarray
    y1: np.ndarray
    comps: list[int]
    lines: list[list[int]]
    cut: bool  # some ink is cut by the region's edge (a table line through it)


def _ink_lines(image: np.ndarray) -> _InkLines:
    _, ink = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    ih, iw = ink.shape
    x0, y0 = st[:, cv2.CC_STAT_LEFT].astype(float), st[:, cv2.CC_STAT_TOP].astype(float)
    x1, y1 = x0 + st[:, cv2.CC_STAT_WIDTH] - 1, y0 + st[:, cv2.CC_STAT_HEIGHT] - 1
    inside = [k for k in range(1, n) if x0[k] > 0 and y0[k] > 0 and x1[k] < iw - 1 and y1[k] < ih - 1]
    comps: list[int] = []
    if inside:
        tall = float(np.median([y1[k] - y0[k] + 1 for k in inside]))
        comps = [k for k in inside if max(y1[k] - y0[k], x1[k] - x0[k]) + 1 >= max(MIN_TEXT_PX / 2, 0.4 * tall)]
    boxes = np.array([[x0[k] - 0.5, y0[k] - 0.5, x1[k] + 0.5, y1[k] + 0.5] for k in comps]).reshape(-1, 4)
    lines = [[comps[i] for i in g] for g in text_lines(boxes, axis="row")]
    return _InkLines(x0, y0, x1, y1, comps, lines, len(inside) < n - 1)


def _reads_its_cells(text: str, under: list[int], a0: np.ndarray, a1: np.ndarray, glyph_h: float) -> bool:
    """Whether a reading has enough characters for the glyph ink under it, counted per script: at least one character
    per cell of the ink. Latin: a cell is the components overlapping along the line (touching is not one glyph) — a
    reader without the script returns fragments (``nit``, ``EE`` for 比例) that fail this. CJK: a character fills a
    near-square cell whatever its parts (比 is two components side by side, 例 three), so the components are taken in
    order into cells no wider than :data:`CJK_CELL` × the line's height — a reading short by a character fails like a
    Latin one."""
    chars = [ch for ch in text if not ch.isspace()]
    square = any(has_cjk(ch) for ch in chars)
    cells, cell = 0, None
    for k in sorted(under, key=lambda k: a0[k]):
        joins = cell is not None and (
            max(cell[1], a1[k]) - cell[0] + 1 <= CJK_CELL * glyph_h if square else
            min(cell[1], a1[k]) - max(cell[0], a0[k]) + 1 >= 0.3 * min(cell[1] - cell[0] + 1, a1[k] - a0[k] + 1))
        if joins:
            cell = (min(cell[0], a0[k]), max(cell[1], a1[k]))  # type: ignore[index]
        else:
            cells, cell = cells + 1, (a0[k], a1[k])
    return cells <= len(chars)


def unread_lines(image: np.ndarray, runs: Sequence[OcrRun]) -> tuple[list[OcrRun], list[Box]]:
    """Ink accounting of text drawn as outlines (every ink component there is a glyph: the vector file says so). A
    word read accounts for the glyph components under its box when it is a reading of them: its box is tight on them
    (no glyph taller than the word, the word not much taller than its glyphs), it reads in their direction (a line of
    glyphs side by side is not read by a vertical reading) and it has enough characters for them, counted per script
    (:func:`_reads_its_cells`). A line of glyphs with a component no word accounts for is unread: its runs are dropped
    and its box returned (image px)."""
    if image.size == 0:
        return list(runs), []
    il = _ink_lines(image)
    x0, y0, x1, y1, comps, lines = il.x0, il.y0, il.x1, il.y1, il.comps, il.lines
    if not comps:  # all of the ink joins lines cut by the region: no glyph to account for, nothing verified
        ih, iw = image.shape[:2]
        return [], ([(-0.5, -0.5, iw - 0.5, ih - 0.5)] if runs else [])
    words = [(w.box, w.text, r.angle) for r in runs for w in r.words] or [(r.box, r.tesseract, r.angle)
                                                                          for r in runs]
    accounted: set[int] = set()
    for (bx0, by0, bx1, by1), text, angle in words:
        under = [k for k in comps if (min(bx1, x1[k] + 0.5) - max(bx0, x0[k] - 0.5)) * (min(by1, y1[k] + 0.5)
                 - max(by0, y0[k] - 0.5)) >= 0.6 * (x1[k] - x0[k] + 1) * (y1[k] - y0[k] + 1)
                 and min(bx1, x1[k] + 0.5) > max(bx0, x0[k] - 0.5)]
        if not under:
            continue
        flat = angle == 0
        a0, a1 = (x0, x1) if flat else (y0, y1)  # along the reading direction
        c0, c1 = (y0, y1) if flat else (x0, x1)  # across it
        height = (by1 - by0) if flat else (bx1 - bx0)
        glyph_h = max(c1[k] - c0[k] + 1 for k in under)
        if glyph_h > 1.1 * height + 2 or height > 1.5 * glyph_h + 2:
            continue  # the word's box is not on these glyphs: a fragment or a box around several lines
        if _reads_its_cells(text, under, a0, a1, max(c1[k] for k in under) - min(c0[k] for k in under) + 1):
            accounted.update(under)
    unread: list[Box] = []
    for line in lines:
        horizontal = len(line) >= 2
        ok = all(k in accounted for k in line)
        if ok and horizontal:  # side by side glyphs are read only by readings along the line
            ok = all(any(angle == 0 and b[0] <= x0[k] + 0.5 and x1[k] - 0.5 <= b[2] for b, _, angle in words)
                     for k in line)
        if not ok:
            unread.append((float(min(x0[k] for k in line)) - 0.5, float(min(y0[k] for k in line)) - 0.5,
                           float(max(x1[k] for k in line)) + 0.5, float(max(y1[k] for k in line)) + 0.5))
    kept = [r for r in runs if not any(b[0] <= (r.box[0] + r.box[2]) / 2 <= b[2] and b[1] <= (r.box[1] + r.box[3]) / 2
                                       <= b[3] for b in unread)]
    return kept, unread


def read_region(reader: OcrEngine, image: Any, px_to_paper: Transform, *, first_id: int,
                source: Literal["ocr", "glyph_outline"]) -> tuple[list[TextRun], OcrResult]:
    """OCR of one rendered region of a vector page: ``image`` (a grayscale render) read by ``reader`` and its runs
    mapped to paper mm by ``px_to_paper`` (pixel edges at integers, top-left origin: the render transform of the
    region). Ids ``g<first_id>…``; ``source`` comes from the region's kind (outlined text → ``glyph_outline``).

    The result's ``paper_conditions`` are its conditions in paper mm (a whole-image one covers the region), plus
    ``region_unread`` over the whole region unless runs that are exact (``TextRun.exact``, the one definition) cover
    all of its ink — so with one reader every region is one, and so is a region where nothing, or only fragments,
    were read (the region may hide critical text the gate must not pass). In outlined text, readings that do not
    account for the glyphs (:func:`unread_lines`, a script the reader lacks) are not kept as text."""
    gray = np.asarray(image)
    m = px_to_paper.m
    mm_per_px = abs(m[0] * m[4] - m[1] * m[3]) ** 0.5

    def to_mm(p: P2) -> P2:  # pixel centres (OCR boxes) → pixel edges (the render transform)
        return px_to_paper.apply((float(p[0]) + 0.5, float(p[1]) + 0.5))

    h, w = gray.shape[:2]
    corners = [px_to_paper.apply((float(x), float(y))) for x in (0, w) for y in (0, h)]
    region = (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners),
              max(c[1] for c in corners))
    result = reader.read(gray, min_glyph_px=SCAN_MIN_GLYPH_PX, tile_px=TILE_PX, overlap_px=TILE_OVERLAP_PX,
                         mm_per_px=mm_per_px)
    conditions = list(result.conditions)
    unread: list[Box] = []
    if source == "glyph_outline":
        result.runs, unread = unread_lines(gray, result.runs)
    runs = [text_run(r, f"g{first_id + k}", to_mm, mm_per_px, source=source) for k, r in enumerate(result.runs)]
    exact = [r.ink_box or r.box for r, t in zip(result.runs, runs, strict=True) if t.exact]
    il = _ink_lines(gray)
    covered = not unread and not il.cut and all(
        any(b[0] <= (il.x0[k] + il.x1[k]) / 2 <= b[2] and b[1] <= (il.y0[k] + il.y1[k]) / 2 <= b[3] for b in exact)
        for k in il.comps)
    if not covered:
        why = ("outlined text no reading accounts for (a script the reader lacks?)" if unread
               else "ink not covered by text two readers agree on" if result.runs else "no text read")
        conditions.append(OcrCondition("region_unread", None, why))
    result.paper_conditions = conditions_in_mm(conditions, to_mm, region)
    return runs, result
