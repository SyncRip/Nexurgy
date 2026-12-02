"""Page intermediate representation: the contract between the recognition front-ends and the assembler
(task 10-29 design §3).

A front-end (vector PDF: :mod:`app.recognition.pdf_vector`; raster: :mod:`app.recognition.raster` +
:mod:`app.recognition.ocr`) turns one page into a :class:`PageIR` in **paper millimetres** — origin at the lower-left
corner of the visible page (CropBox after /Rotate for PDF; the rectified sheet for images), x right, y up. The
assembler (:mod:`app.recognition.assemble`) reads nothing else.

Every change of space is a :class:`Transform` (3×3, row-major, homogeneous) with its inverse, a version and the
residual of its fit, so a point can be traced from paper mm back to the PDF user space or to the pixel of the original
image (and the review overlay can draw evidence boxes exactly). Primitive ids (``g<n>``) are stable within one PageIR.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..cad.annotation_spec import BBox, ReaderOutput

IR_VERSION = "partroute-page-ir/2"

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)

P2 = tuple[float, float]

Space = Literal["pdf_pt", "render_px", "image_px", "oriented_px", "rectified_px", "paper_mm"]


class Transform(BaseModel):
    """Maps homogeneous points of ``from_space`` to ``to_space``: ``[x', y', w'] = m · [x, y, 1]``, then divide by w'."""

    model_config = _CFG
    from_space: Space
    to_space: Space
    m: list[float] = Field(min_length=9, max_length=9)
    inverse: list[float] = Field(min_length=9, max_length=9)
    version: str = Field("1", max_length=40)
    residual_mm: float | None = None  # fit residual (photo landmarks / deskew), None = exact by construction
    note: str = Field("", max_length=200)

    def apply(self, p: P2) -> P2:
        return _apply(self.m, p)

    def invert(self, p: P2) -> P2:
        return _apply(self.inverse, p)


def _apply(m: list[float], p: P2) -> P2:
    x, y = p
    w = m[6] * x + m[7] * y + m[8]
    if abs(w) < 1e-15:
        raise ValueError("point maps to infinity")
    return ((m[0] * x + m[1] * y + m[2]) / w, (m[3] * x + m[4] * y + m[5]) / w)


def matmul(a: list[float], b: list[float]) -> list[float]:
    """a · b (apply b first)."""
    return [sum(a[r * 3 + k] * b[k * 3 + c] for k in range(3)) for r in range(3) for c in range(3)]


def inverse3(m: list[float]) -> list[float]:
    a, b, c, d, e, f, g, h, i = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-18:
        raise ValueError("singular transform")
    inv = [e * i - f * h, c * h - b * i, b * f - c * e,
           f * g - d * i, a * i - c * g, c * d - a * f,
           d * h - e * g, b * g - a * h, a * e - b * d]
    return [v / det for v in inv]


def affine(a: float, b: float, c: float, d: float, e: float, f: float) -> list[float]:
    """x' = a·x + b·y + c, y' = d·x + e·y + f."""
    return [a, b, c, d, e, f, 0.0, 0.0, 1.0]


def make_transform(from_space: Space, to_space: Space, m: list[float], **kw: object) -> Transform:
    return Transform(from_space=from_space, to_space=to_space, m=m, inverse=inverse3(m), **kw)  # type: ignore[arg-type]


PaperScaleStatus = Literal["exact", "paper_size", "calibrated", "metadata", "assumed", "unknown"]


class PaperScale(BaseModel):
    model_config = _CFG
    mm_per_px: float | None = Field(None, gt=0)  # raster pages; None for vector pages (exact by the PDF units)
    status: PaperScaleStatus = "unknown"
    uncertainty_mm: float = Field(0.0, ge=0)
    note: str = Field("", max_length=200)


class PdfPageInfo(BaseModel):
    model_config = _CFG
    media_box: tuple[float, float, float, float]
    crop_box: tuple[float, float, float, float]
    rotate: Literal[0, 90, 180, 270] = 0
    user_unit: float = Field(1.0, gt=0)


class ImageInfo(BaseModel):
    model_config = _CFG
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    format: str = Field(max_length=20)
    exif_orientation: int = Field(1, ge=1, le=8)
    dpi: tuple[float, float] | None = None
    dpi_trusted: bool = False  # DPI metadata is never a verified scale
    frames: int = Field(1, ge=1)


PageKind = Literal["vector", "raster", "mixed", "empty"]

#: What a raster region of a vector page holds; the OCR runs read in it take their ``TextRun.source`` from it
#: (``glyph_outline`` → ``glyph_outline``, every other kind → ``ocr``): ``image`` an image XObject, ``glyph_outline``
#: text drawn as filled outlines (N30), ``unmapped_text`` PDF text without a Unicode mapping, ``hidden_text`` invisible
#: PDF text (an OCR layer or a searchable copy of drawn text).
RasterRegionKind = Literal["image", "glyph_outline", "unmapped_text", "hidden_text"]


class RasterRegion(BaseModel):
    model_config = _CFG
    kind: RasterRegionKind
    bbox: BBox  # paper mm

    @property
    def text_source(self) -> Literal["ocr", "glyph_outline"]:
        return "glyph_outline" if self.kind == "glyph_outline" else "ocr"


class PageSpec(BaseModel):
    model_config = _CFG
    page_id: str = Field(pattern=r"^P-\d{1,4}$")  # label inside one source version; identity is page_hash
    index: int = Field(ge=0)
    page_hash: str = Field(min_length=64, max_length=64)
    kind: PageKind
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    pdf: PdfPageInfo | None = None
    image: ImageInfo | None = None
    transforms: list[Transform] = Field(default_factory=list, max_length=8)
    paper_scale: PaperScale = Field(default_factory=PaperScale)
    raster_regions: list[RasterRegion] = Field(default_factory=list, max_length=200)
    warnings: list[str] = Field(default_factory=list, max_length=50)

    def transform(self, from_space: Space, to_space: Space) -> Transform | None:
        """The stored transform, or the composition of a chain of stored transforms, from one space to another."""
        direct = {(t.from_space, t.to_space): t for t in self.transforms}
        if (from_space, to_space) in direct:
            return direct[(from_space, to_space)]
        # breadth-first over the stored edges (both directions)
        edges: dict[str, list[tuple[str, list[float]]]] = {}
        for t in self.transforms:
            edges.setdefault(t.from_space, []).append((t.to_space, t.m))
            edges.setdefault(t.to_space, []).append((t.from_space, t.inverse))
        frontier: list[tuple[str, list[float]]] = [(from_space, affine(1, 0, 0, 0, 1, 0))]
        seen = {from_space}
        while frontier:
            nxt: list[tuple[str, list[float]]] = []
            for space, m in frontier:
                for to, step in edges.get(space, []):
                    if to in seen:
                        continue
                    acc = matmul(step, m)
                    if to == to_space:
                        return make_transform(from_space, to_space, acc, version="composed")
                    seen.add(to)
                    nxt.append((to, acc))
            frontier = nxt
        return None


# --------------------------------------------------------------------------- #
# primitives (paper mm)
# --------------------------------------------------------------------------- #

Origin = Literal["vector", "raster"]


class _Prim(BaseModel):
    model_config = _CFG
    id: str = Field(pattern=r"^g\d{1,7}$")
    origin: Origin = "vector"
    source_ref: str | None = Field(None, max_length=120)  # e.g. "obj 12 seg 3" (PDF) or "px 120,340-560,342" (raster)


class Seg(_Prim):
    kind: Literal["seg"] = "seg"
    p1: P2
    p2: P2
    width_mm: float = Field(0.0, ge=0)
    dash: list[float] | None = None  # on/off lengths in paper mm (None = continuous)
    color: tuple[int, int, int] | None = None

    @property
    def length(self) -> float:
        return math.dist(self.p1, self.p2)


class ArcP(_Prim):
    """A circular arc, CCW from ``start_deg`` to ``end_deg``; ``full`` = a whole circle (angles then ignored)."""

    kind: Literal["arc"] = "arc"
    center: P2
    radius: float = Field(gt=0)
    start_deg: float = 0.0
    end_deg: float = 360.0
    full: bool = False
    width_mm: float = Field(0.0, ge=0)
    dash: list[float] | None = None
    #: Vector: the largest control-point distance of the source cubics from the standard cubic encoding of this fitted
    #: arc (pieces of at most a quarter turn), which bounds the source curve's deviation from that encoding; raster: the
    #: fit residual of the stroke pixels.
    fit_error_mm: float = Field(0.0, ge=0)


class CurveP(_Prim):
    """A cubic Bezier that is not a circular arc (kept exactly; the assembler may report it unsupported)."""

    kind: Literal["curve"] = "curve"
    points: list[P2] = Field(min_length=4, max_length=4)
    width_mm: float = Field(0.0, ge=0)
    dash: list[float] | None = None


class FilledP(_Prim):
    """A small filled polygon that is not an arrowhead (dots, filled datum triangles, solid regions)."""

    kind: Literal["filled"] = "filled"
    points: list[P2] = Field(min_length=3, max_length=200)


class Arrow(_Prim):
    """An arrowhead: ``tip`` and the unit ``direction`` pointing toward the tip (from the arrow's base)."""

    kind: Literal["arrow"] = "arrow"
    tip: P2
    direction: P2
    size_mm: float = Field(gt=0)
    filled: bool = True

    @model_validator(mode="after")
    def _unit(self) -> Arrow:
        n = math.hypot(*self.direction)
        if n < 1e-9:
            raise ValueError("arrow direction is zero")
        self.direction = (self.direction[0] / n, self.direction[1] / n)
        return self


class Char(BaseModel):
    model_config = _CFG
    c: str = Field(min_length=1, max_length=4)
    bbox: BBox


class TextRun(_Prim):
    """One line of text: ``origin`` is the lower-left of the run's baseline box, ``angle_deg`` its reading direction
    (0 = left to right, 90 = bottom to top), ``height_mm`` the glyph height. ``text`` is the run as read; ``readers``
    the independent readings (raster: tesseract + model; vector: pdf_text), ``agreed`` whether they agree after the
    fixed canonicalization (design §3.4; vector text is agreed by construction)."""

    kind: Literal["text"] = "text"
    text: str = Field(max_length=400)
    origin_pt: P2
    angle_deg: float = 0.0
    height_mm: float = Field(gt=0)
    width_mm: float = Field(ge=0)
    bbox: BBox  # axis-aligned bounding box in paper mm
    chars: list[Char] = Field(default_factory=list, max_length=400)
    readers: list[ReaderOutput] = Field(default_factory=list, max_length=8)
    agreed: bool = False
    #: ``glyph_outline``: OCR of a region of text drawn as filled outlines (its strokes are never geometry, N30);
    #: ``ocr``: OCR of a raster page or of another raster region.
    source: Literal["pdf_text", "ocr", "glyph_outline"] = "pdf_text"
    font: str | None = Field(None, max_length=120)

    @property
    def exact(self) -> bool:
        """Gate condition 1 (design §0), the one definition: visible PDF text (its characters are the drawing's), or a
        raster / outline reading on which two independent readers agree after canonicalization. Invisible PDF text
        (reader ``pdf_hidden_text``: an OCR layer) and a single reader are never exact."""
        names = {r.reader for r in self.readers}
        if self.source == "pdf_text":
            return names == {"pdf_text"}
        return self.agreed and len(names) >= 2


Primitive = Seg | ArcP | CurveP | FilledP | Arrow | TextRun


class PageCondition(BaseModel):
    """A profile limit the front-end found on the page (design §1), typed so the gate can act on it (a ``warnings``
    string is for people only). Gate condition 6 fails for every field whose evidence box meets ``bbox`` — the whole
    page when ``bbox`` is None — so nothing read under a limit is auto-accepted. Codes:

    - ``glyph_below_min``: text smaller than ``MIN_GLYPH_PX`` in the source's own pixels (a photo's: the camera's, not
      the rectified page's);
    - ``skew_over_limit``: a scan turned more than ``SCAN_MAX_SKEW_DEG`` (levelled for the draft when measured);
    - ``non_planar``: a photo's sheet border or drawing frame line bent beyond ``PHOTO_MAX_RESIDUAL_MM`` (a fold, a
      curl), over its band of the sheet;
    - ``stated_size_contradicted``: the drawing frame identifies another sheet size than the stated one (fix round 2,
      F5a; contract R1);
    - ``dpi_tag_contradicts``: a scan's DPI tag disagrees with the registered sheet beyond ``PAPER_SIZE_AGREE_REL`` (a
      tag may contradict a size, never name one: N10; R1);
    - ``orientation_unverified``: nothing shows which way up the page is (too little legible text, none reading
      clearly best); R2;
    - ``resolution_out_of_profile``: a scan registered (or, unmeasured, tagged) outside ``SCAN_DPI_RANGE`` (DR-S1);
    - ``reader_failed:<reader>``: a reader could not read there (tile / crop error, timeout, invalid reply after
      repair), or did not run at all (``bbox`` None);
    - ``region_unread``: a raster region of a vector page that no reader read, or a line of glyph ink on a raster
      page no reader read (fix round 2, F5b: glyph ink never vanishes);
    - ``text_cut``: a text line's ink runs on beyond the words a reader read there (a glyph it dropped): the reading
      may be truncated (added by package P3, fix round 1);
    - ``mirrored`` / ``no_sheet`` / ``planarity_unverified``: a capture fault a person's calibration never settles (a
      mirrored image, a photo with no sheet, a photo whose flatness the frame cannot show); fix round 3;
    - ``ring_read_as_text``: a plain ring a reader read as a letter (``O``) at the edge of a word: it may be a hole."""

    model_config = _CFG
    code: str = Field(pattern=r"^[a-z_]+(:[a-z0-9_]+)?$", max_length=60)
    bbox: BBox | None = None  # paper mm
    detail: str = Field("", max_length=200)


class PageIR(BaseModel):
    model_config = _CFG
    version: str = IR_VERSION
    page: PageSpec
    segments: list[Seg] = Field(default_factory=list)
    arcs: list[ArcP] = Field(default_factory=list)
    curves: list[CurveP] = Field(default_factory=list)
    filled: list[FilledP] = Field(default_factory=list)
    arrows: list[Arrow] = Field(default_factory=list)
    texts: list[TextRun] = Field(default_factory=list)
    uncertainty_mm: float = Field(0.001, ge=0)
    #: Front-end versions (extractor, renderer, readers, models) — part of the page cache key.
    versions: dict[str, str] = Field(default_factory=dict)
    #: Reader / model calls made for this page (for the run's data-flow record); no image bytes.
    calls: list[dict[str, object]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list, max_length=200)
    conditions: list[PageCondition] = Field(default_factory=list, max_length=200)

    def primitives(self) -> list[Primitive]:
        return [*self.segments, *self.arcs, *self.curves, *self.filled, *self.arrows, *self.texts]


# --------------------------------------------------------------------------- #
# reader canonicalization (design §3.4): the one definition every comparison of two readings uses
# (raster reader agreement, OCR dedup in vector pages, the assembler's evidence check)
# --------------------------------------------------------------------------- #

_CANON = str.maketrans({"−": "-", "‐": "-", "–": "-", "⌀": "Ø", "φ": "Ø", "Φ": "Ø", "μ": "µ", "∶": ":", "：": ":"})
_TIMES = re.compile(r"(?<=\d)[x×](?=\d)")


def canonical(text: str) -> str:
    """The fixed canonical form two readings are compared in, nothing else: Unicode NFC; whitespace removed; ``−`` /
    ``‐`` / ``–`` → ``-``; ``⌀`` / ``φ`` / ``Φ`` → ``Ø``; ``μ`` → ``µ``; the ratio sign ``∶`` and ``：`` → ``:`` (as the
    grammar reads them); ``x`` / ``×`` between digits → ``×``. ``±`` vs
    ``+``, ``H`` vs ``h``, ``.`` vs ``,``, ``Ra`` vs ``Rz`` and ``0`` vs ``O`` stay distinct."""
    s = "".join(unicodedata.normalize("NFC", text).split()).translate(_CANON)
    return _TIMES.sub("×", s)


def agree(a: str | None, b: str | None) -> bool:
    """Two readings agree when both exist and their canonical strings are equal and not empty."""
    if a is None or b is None:
        return False
    ca = canonical(a)
    return bool(ca) and ca == canonical(b)


_SYMBOL_SLOT_PREFIX = re.compile(r"^\(?(?:\d{1,3}×)?S?$")
_NOT_A_SYMBOL_MISS = set("0123456789.,+-±/()×")


def symbol_slot_agreement(a: str, b: str) -> str | None:
    """The one disagreement geometry may settle (§3.4), on two canonical readings: they differ only in the dimension
    prefix slot, where one reads ``Ø`` or ``R`` and the other a single non-numeric character (``@20`` for ``Ø20``) or
    nothing. Returns the reading with the symbol (always one of the two inputs), else None; the assembler then needs
    the geometry to corroborate it (a Ø on a full circle's diameter, an R on an arc radius). ``±`` and any digit / sign
    / separator difference never qualify."""
    if a == b:
        return None
    for x, y in ((a, b), (b, a)):
        for sym in ("Ø", "R"):
            for i in [m.start() for m in re.finditer(sym, x)]:
                if not _SYMBOL_SLOT_PREFIX.match(x[:i]):
                    continue
                head, tail = x[:i], x[i + len(sym):]
                if not tail or not (tail[0].isdigit() or tail[0] == "."):
                    continue
                if y == head + tail:
                    return x
                if len(y) == len(head) + 1 + len(tail) and y.startswith(head) and y.endswith(tail):
                    c = y[len(head)]
                    if c not in _NOT_A_SYMBOL_MISS and c not in ("Ø", "R"):
                        return x
    return None
