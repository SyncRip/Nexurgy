"""Source intake (task 10-29 design §0, §4): the format by magic bytes, the complete PDF page catalog, image metadata,
the profile limits, page identity hashes, page renders and the PDF-space transforms.

- The format comes from the leading bytes only (PDF, PNG, JPEG, TIFF); the file name is a display label and never
  decides anything. Unknown bytes → ``unsupported_drawing_source``.
- A PDF is catalogued page by page with no page cut: each page's visible box (CropBox clipped to MediaBox, as PDFium
  resolves it), MediaBox, /Rotate and /UserUnit. A page PDFium cannot load is a ``failed`` entry; the others stay.
- A page is always used with its annotations flattened into its content (in memory), so renders, hashes and
  extraction agree with what a viewer shows; a page with more than ``MAX_PAGE_ITEMS`` objects + path segments fails
  with ``page_too_complex``.
- ``page_hash`` (design §0) = sha256 of the page boxes + the page's extracted content (every page object, through Form
  XObjects: matrices, path segments, text, image data) + a fixed 36 dpi grayscale render, tagged with the PDFium
  version. Same content → same hash whatever the file name or page order; a changed object → a different hash.
  Hashes are computed on first use.
- Coordinates: paper mm with the origin at the lower-left of the visible page after /Rotate, y up.
  :func:`pdf_transform` maps PDF user space (pt) to paper mm, :func:`render_transform` maps the pixels of a page
  render to paper mm; both are stored with their exact inverses.
- Every PDFium call runs under the process-wide lock (:mod:`app.recognition.pdfium_lock`) and closes its handles
  before releasing it.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import math
import re
import struct
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

import PIL
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field

from ..cad.annotation_spec import BBox
from .ir import ImageInfo, PdfPageInfo, Transform, affine, make_transform, matmul
from .pdfium_lock import pdfium_locked
from .profile import (
    HASH_RENDER_DPI,
    MAX_PAGE_ITEMS,
    MAX_PAGE_MM,
    MAX_PDF_PAGES,
    MAX_RASTER_PIXELS,
    MAX_SOURCE_BYTES,
    THUMBNAIL_MAX_PX,
)

MM_PER_PT = 25.4 / 72.0
PDFIUM_VERSION = str(pdfium.version.PDFIUM_INFO)
PYPDFIUM_VERSION = str(pdfium.version.PYPDFIUM_INFO)

SourceFormat = Literal["pdf", "png", "jpeg", "tiff"]

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)
_PIL_FORMATS = {"png": ("PNG",), "jpeg": ("JPEG", "MPO"), "tiff": ("TIFF",)}  # MPO = a JPEG with extra pictures


class SourceError(Exception):
    """An input (or one page of it) that cannot be read: ``code`` is a stable snake_case identifier."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class PageError(BaseModel):
    model_config = _CFG
    code: str = Field(max_length=60)
    message: str = Field(max_length=300)


class SourcePage(BaseModel):
    """One catalogued page. ``pdf.crop_box`` is the visible box PDFium renders (CropBox clipped to MediaBox).
    ``width_mm`` / ``height_mm`` are the visible paper size after /Rotate (PDF); an image has no paper size until its
    paper scale is known."""

    model_config = _CFG
    index: int = Field(ge=0)
    page_id: str = Field(pattern=r"^P-\d{1,4}$")
    status: Literal["ok", "failed"]
    width_mm: float | None = None
    height_mm: float | None = None
    pdf: PdfPageInfo | None = None
    image: ImageInfo | None = None
    warnings: list[str] = Field(default_factory=list, max_length=20)
    error: PageError | None = None


@dataclass(frozen=True, eq=False)
class Source:
    """An opened input: the bytes, their sha256, the format from the magic bytes and the complete page catalog."""

    data: bytes = field(repr=False)
    name: str
    format: SourceFormat
    sha256: str
    pages: tuple[SourcePage, ...]
    _hashes: dict[int, str] = field(default_factory=dict, repr=False)

    @property
    def kind(self) -> Literal["pdf", "image"]:
        return "pdf" if self.format == "pdf" else "image"

    @property
    def versions(self) -> dict[str, str]:
        return {"pdfium": PDFIUM_VERSION, "pypdfium2": PYPDFIUM_VERSION, "pillow": PIL.__version__}

    def page(self, index: int) -> SourcePage:
        """The catalogued page; a failed page raises its own error."""
        if not 0 <= index < len(self.pages):
            raise SourceError("page_out_of_range", f"Page index {index} is outside 0–{len(self.pages) - 1}.",
                              {"page_index": index})
        entry = self.pages[index]
        if entry.error is not None:
            raise SourceError(entry.error.code, entry.error.message, {"page_index": index})
        return entry

    def page_hash(self, index: int) -> str:
        """The page identity (design §0), computed once per source."""
        if index not in self._hashes:
            entry = self.page(index)
            self._hashes[index] = _pdf_page_hash(self, entry) if self.format == "pdf" else _image_page_hash(self, entry)
        return self._hashes[index]

    def catalog(self, *, with_hashes: bool = True) -> dict[str, Any]:
        """The JSON page catalog (the file name is a label only, never identity)."""
        pages = []
        for entry in self.pages:
            row = entry.model_dump(mode="json")
            row["page_hash"] = self.page_hash(entry.index) if with_hashes and entry.status == "ok" else None
            pages.append(row)
        return {"name": self.name, "format": self.format, "kind": self.kind, "sha256": self.sha256,
                "size_bytes": len(self.data), "page_count": len(self.pages), "pages": pages,
                "versions": self.versions}


# --------------------------------------------------------------------------------------------------------------------
# intake
# --------------------------------------------------------------------------------------------------------------------


def sniff_format(data: bytes) -> SourceFormat | None:
    """The source format from its leading bytes (PDFium itself accepts a ``%PDF-`` header within the first 1 KiB)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "tiff"
    if b"%PDF-" in data[:1024]:
        return "pdf"
    return None


def open_source(data: bytes, name: str) -> Source:
    """Open an uploaded drawing. Whole-source problems raise :class:`SourceError`; page problems become failed pages."""
    if len(data) > MAX_SOURCE_BYTES:
        raise SourceError("source_too_large", f"The file exceeds the {MAX_SOURCE_BYTES // (1024 * 1024)} MB limit.",
                          {"size_bytes": len(data), "max_bytes": MAX_SOURCE_BYTES})
    fmt = sniff_format(data)
    if fmt is None:
        raise SourceError("unsupported_drawing_source",
                          "The file content is not a PDF, PNG, JPEG or TIFF drawing (the file name is not used).")
    pages = _pdf_catalog(data) if fmt == "pdf" else (_image_entry(data, fmt),)
    return Source(data=data, name=name[:255], format=fmt, sha256=hashlib.sha256(data).hexdigest(), pages=pages)


def _page_id(index: int) -> str:
    return f"P-{index + 1}"


def _failed(index: int, code: str, message: str, **kw: Any) -> SourcePage:
    return SourcePage(index=index, page_id=_page_id(index), status="failed", error=PageError(code=code,
                      message=message), **kw)


def _open_document(data: bytes) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if getattr(exc, "err_code", None) in (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY):
            raise SourceError("pdf_encrypted", "The PDF is encrypted; provide an unlocked copy.") from None
        raise SourceError("pdf_unreadable", "The PDF is corrupt or cannot be read.") from None


def _pdf_catalog(data: bytes) -> tuple[SourcePage, ...]:
    with pdfium_locked():
        doc = _open_document(data)
        try:
            count = len(doc)
            if count < 1:
                raise SourceError("pdf_unreadable", "The PDF has no pages.")
            if count > MAX_PDF_PAGES:
                raise SourceError("pdf_too_many_pages", f"The PDF has {count} pages; the limit is {MAX_PDF_PAGES}.",
                                  {"page_count": count, "max_pages": MAX_PDF_PAGES})
            units = _read_user_units(doc, count)
            return tuple(_pdf_entry(doc, i, None if units is None else units[i]) for i in range(count))
        finally:
            doc.close()


def _pdf_entry(doc: pdfium.PdfDocument, index: int, user_unit: float | None) -> SourcePage:
    try:
        page = doc[index]
    except pdfium.PdfiumError:
        return _failed(index, "page_unreadable", "PDFium cannot load this page.")
    try:
        rotate = page.get_rotation() % 360
        visible = _norm_box(page.get_bbox())
        media = _norm_box(page.get_mediabox())
    finally:
        page.close()
    if visible[2] - visible[0] <= 0 or visible[3] - visible[1] <= 0:
        return _failed(index, "page_unreadable", "The page has an empty visible box.")
    warnings_: list[str] = []
    if user_unit is None:
        warnings_.append("user_unit_unresolved: /UserUnit could not be read; the page is taken as 1/72 inch per "
                         "unit and its paper scale is unknown")
    info = PdfPageInfo(media_box=media, crop_box=visible, rotate=rotate, user_unit=user_unit or 1.0)
    w_mm, h_mm = paper_size_mm(info)
    if max(w_mm, h_mm) > MAX_PAGE_MM[0] or min(w_mm, h_mm) > MAX_PAGE_MM[1]:
        return _failed(index, "page_too_large", f"The page is {w_mm:.0f} × {h_mm:.0f} mm, larger than A0 + 5 %.",
                       pdf=info, width_mm=w_mm, height_mm=h_mm)
    return SourcePage(index=index, page_id=_page_id(index), status="ok", width_mm=w_mm, height_mm=h_mm, pdf=info,
                      warnings=warnings_)


def _norm_box(box: tuple[float, ...]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = (float(v) for v in box)
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


# --------------------------------------------------------------------------------------------------------------------
# PDF space → paper mm
# --------------------------------------------------------------------------------------------------------------------


def paper_size_mm(info: PdfPageInfo) -> tuple[float, float]:
    x0, y0, x1, y1 = info.crop_box
    w, h = (x1 - x0, y1 - y0) if info.rotate in (0, 180) else (y1 - y0, x1 - x0)
    s = info.user_unit * MM_PER_PT
    return (w * s, h * s)


def pdf_to_paper(info: PdfPageInfo) -> list[float]:
    """PDF user space (pt) → paper mm: shift the visible box to the origin, turn it clockwise by /Rotate as a viewer
    shows it, scale by UserUnit × 25.4 / 72."""
    x0, y0, x1, y1 = info.crop_box
    w, h = x1 - x0, y1 - y0
    turn = {0: affine(1, 0, 0, 0, 1, 0), 90: affine(0, 1, 0, -1, 0, w), 180: affine(-1, 0, w, 0, -1, h),
            270: affine(0, -1, h, 1, 0, 0)}[info.rotate]
    s = info.user_unit * MM_PER_PT
    return matmul(affine(s, 0, 0, 0, s, 0), matmul(turn, affine(1, 0, -x0, 0, 1, -y0)))


def pdf_transform(info: PdfPageInfo) -> Transform:
    return make_transform("pdf_pt", "paper_mm", pdf_to_paper(info), version="pdf/1",
                          note=f"rotate {info.rotate}, user_unit {info.user_unit:g}, visible box origin "
                               f"{info.crop_box[0]:g},{info.crop_box[1]:g}")


class _RenderPlan(NamedTuple):
    full_w: int  # pixels of the whole visible page; PDFium stretches the page onto exactly full_w × full_h
    full_h: int
    left: int  # rendered window inside the whole page (pixels, top-left origin)
    top: int
    width: int
    height: int


def _render_plan(entry: SourcePage, dpi: float, region_mm: BBox | None) -> _RenderPlan:
    """The pixel window of a render at ``dpi`` of paper. The pixel size follows from the paper size in mm, which
    already includes /UserUnit (PDFium itself ignores it)."""
    assert entry.pdf is not None and entry.width_mm is not None and entry.height_mm is not None
    if not (math.isfinite(dpi) and dpi > 0):
        raise ValueError("dpi must be positive")
    full_w = max(1, math.ceil(entry.width_mm / 25.4 * dpi - 1e-9))
    full_h = max(1, math.ceil(entry.height_mm / 25.4 * dpi - 1e-9))
    left, top, right, bottom = 0, 0, full_w, full_h
    if region_mm is not None:
        x0, y0, x1, y1 = region_mm
        sx, sy = full_w / entry.width_mm, full_h / entry.height_mm
        left = min(max(math.floor(min(x0, x1) * sx), 0), full_w - 1)
        right = max(min(math.ceil(max(x0, x1) * sx), full_w), left + 1)
        top = min(max(math.floor((entry.height_mm - max(y0, y1)) * sy), 0), full_h - 1)
        bottom = max(min(math.ceil((entry.height_mm - min(y0, y1)) * sy), full_h), top + 1)
    width, height = right - left, bottom - top
    if width * height > MAX_RASTER_PIXELS:
        raise SourceError("page_too_large", f"A {dpi:g} dpi render of this page needs {width * height} pixels; the "
                          f"limit is {MAX_RASTER_PIXELS}.", {"page_index": entry.index, "dpi": dpi})
    return _RenderPlan(full_w, full_h, left, top, width, height)


def _plan_matrix(entry: SourcePage, plan: _RenderPlan) -> list[float]:
    assert entry.width_mm is not None and entry.height_mm is not None
    a, e = entry.width_mm / plan.full_w, entry.height_mm / plan.full_h
    return affine(a, 0, plan.left * a, 0, -e, entry.height_mm - plan.top * e)


def render_transform(source: Source, index: int, dpi: float, *, region_mm: BBox | None = None) -> Transform:
    """Pixels of :func:`render_page` (same arguments; top-left origin, y down) → paper mm. PDFium stretches the visible
    page onto exactly ``full_w × full_h`` pixels, so the mapping is exact."""
    entry = source.page(index)
    if entry.pdf is None:
        raise ValueError("render_transform needs a PDF page")
    plan = _render_plan(entry, dpi, region_mm)
    return make_transform("render_px", "paper_mm", _plan_matrix(entry, plan), version="render/1",
                          note=f"{dpi:g} dpi, window {plan.left},{plan.top} {plan.width}x{plan.height} of "
                               f"{plan.full_w}x{plan.full_h} px")


@contextmanager
def open_pdf_page(source: Source, index: int, *,
                  check: Callable[[], None] | None = None) -> Iterator[pdfium.PdfPage]:
    """Load one catalogued page with the PDFium lock held for the whole block; everything is closed on exit.

    The page's annotations (their normal appearances, also form fields) are flattened into the page content of the
    in-memory document first, so the render, the page hash and the extraction all see the marks a viewer shows. The
    block must not call another locking function of this module (the lock is not re-entrant)."""
    source.page(index)
    if source.format != "pdf":
        raise ValueError("not a PDF source")
    with pdfium_locked(check):
        doc = _open_document(source.data)
        try:
            try:
                page = doc[index]
                if pdfium_c.FPDFPage_Flatten(page, pdfium_c.FLAT_NORMALDISPLAY) == pdfium_c.FLATTEN_SUCCESS:
                    page.close()
                    page = doc[index]  # PDFium needs a reload to see the flattened content
            except pdfium.PdfiumError:
                raise SourceError("page_unreadable", "PDFium cannot load this page.", {"page_index": index}) from None
            try:
                yield page
            finally:
                page.close()
        finally:
            doc.close()


def _render(page: pdfium.PdfPage, plan: _RenderPlan, *, grayscale: bool) -> Image.Image:
    fmt = pdfium_c.FPDFBitmap_Gray if grayscale else pdfium_c.FPDFBitmap_BGR
    flags = pdfium_c.FPDF_GRAYSCALE if grayscale else 0  # annotations are already flattened into the page
    bitmap = pdfium.PdfBitmap.new_native(plan.width, plan.height, fmt)
    try:
        bitmap.fill_rect((255, 255, 255, 255), 0, 0, plan.width, plan.height)
        pdfium_c.FPDF_RenderPageBitmap(bitmap, page, -plan.left, -plan.top, plan.full_w, plan.full_h, 0, flags)
        return bitmap.to_pil().copy()  # detach from the native buffer before it is freed
    finally:
        bitmap.close()


def render_page(source: Source, index: int, dpi: float, *, region_mm: BBox | None = None,
                grayscale: bool = False) -> bytes:
    """A PNG of the visible page (or of ``region_mm`` of it) at ``dpi`` physical dots per inch of paper."""
    entry = source.page(index)
    if entry.pdf is None:
        raise ValueError("render_page needs a PDF page")
    plan = _render_plan(entry, dpi, region_mm)
    with open_pdf_page(source, index) as page:
        image = _render(page, plan, grayscale=grayscale)
    return _png(image)


def thumbnail(source: Source, index: int, max_px: int = THUMBNAIL_MAX_PX) -> bytes:
    """A PNG whose longest side is at most ``max_px``: the rendered PDF page or the upright (EXIF-oriented) image."""
    entry = source.page(index)
    if entry.pdf is not None:
        assert entry.width_mm is not None and entry.height_mm is not None
        return render_page(source, index, (max_px - 1) * 25.4 / max(entry.width_mm, entry.height_mm))
    assert entry.image is not None
    with _opened(source.data) as image:
        image.draft("RGB", (max_px, max_px))  # JPEG: decode at a reduced scale
        try:
            image.thumbnail((max_px, max_px))
        except _DECODE_ERRORS:
            raise SourceError("image_unreadable", "The image data is truncated or corrupt.") from None
        return _png(oriented(image, entry.image.exif_orientation))


def _png(image: Image.Image) -> bytes:
    if image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"):
        image = image.convert("RGB")  # e.g. CMYK JPEG
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


# --------------------------------------------------------------------------------------------------------------------
# PDF page objects and page hash
# --------------------------------------------------------------------------------------------------------------------

#: PDF matrix order ``a b c d e f``: x' = a·x + c·y + e, y' = b·x + d·y + f.
Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_MAX_FORM_DEPTH = 32


def compose(parent: Matrix, child: Matrix) -> Matrix:
    """``child`` then ``parent`` (PDF row-vector order: child × parent)."""
    a, b, c, d, e, f = child
    pa, pb, pc, pd, pe, pf = parent
    return (a * pa + b * pc, a * pb + b * pd, c * pa + d * pc, c * pb + d * pd, e * pa + f * pc + pe,
            e * pb + f * pd + pf)


def object_matrix(obj: Any) -> Matrix:
    m = pdfium_c.FS_MATRIX()
    if not pdfium_c.FPDFPageObj_GetMatrix(obj, m):
        return IDENTITY
    return (m.a, m.b, m.c, m.d, m.e, m.f)


def iter_page_objects(page: pdfium.PdfPage, check: Callable[[], None] | None = None,
                      ) -> Iterator[tuple[Any, int, Matrix, int]]:
    """Every page object depth-first through Form XObjects: ``(handle, type, matrix to page user space, depth)``.
    PDFium folds a form's /Matrix into its children, so composing the chain of object matrices is exact.

    Bounded: more than :data:`MAX_PAGE_ITEMS` objects + path segments (nested forms multiply quickly) fail the page
    with ``page_too_complex``; ``check()`` runs every few thousand items so a caller can cancel or enforce a budget."""
    budget = MAX_PAGE_ITEMS
    since_check = 0

    def walk(count: int, get: Any, parent: Matrix, depth: int) -> Iterator[tuple[Any, int, Matrix, int]]:
        nonlocal budget, since_check
        for i in range(count):
            obj = get(i)
            kind = pdfium_c.FPDFPageObj_GetType(obj)
            items = 1 + (pdfium_c.FPDFPath_CountSegments(obj) if kind == pdfium_c.FPDF_PAGEOBJ_PATH else 0)
            budget -= items
            if budget < 0:
                raise SourceError("page_too_complex", f"The page has more than {MAX_PAGE_ITEMS} objects and path "
                                  "segments.", {"max_items": MAX_PAGE_ITEMS})
            since_check += items
            if check is not None and since_check >= 4096:
                since_check = 0
                check()
            matrix = compose(parent, object_matrix(obj))
            yield obj, kind, matrix, depth
            if kind == pdfium_c.FPDF_PAGEOBJ_FORM and depth < _MAX_FORM_DEPTH:
                yield from walk(pdfium_c.FPDFFormObj_CountObjects(obj),
                                lambda j, o=obj: pdfium_c.FPDFFormObj_GetObject(o, j), matrix, depth + 1)

    yield from walk(pdfium_c.FPDFPage_CountObjects(page), lambda j: pdfium_c.FPDFPage_GetObject(page, j), IDENTITY, 0)


def text_object_text(obj: Any, textpage: Any) -> str:
    n = pdfium_c.FPDFTextObj_GetText(obj, textpage, None, 0)
    if n <= 2:
        return ""
    buf = ctypes.create_string_buffer(n)
    pdfium_c.FPDFTextObj_GetText(obj, textpage, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), n)
    return buf.raw[: n - 2].decode("utf-16-le", errors="replace")


def _digest_objects(h: Any, page: pdfium.PdfPage, textpage: Any) -> None:
    x, y = ctypes.c_float(), ctypes.c_float()
    for obj, kind, matrix, depth in iter_page_objects(page):
        h.update(struct.pack("<2i6d", kind, depth, *matrix))
        if kind == pdfium_c.FPDF_PAGEOBJ_PATH:
            fill, stroke = ctypes.c_int(), ctypes.c_int()
            pdfium_c.FPDFPath_GetDrawMode(obj, fill, stroke)
            width = ctypes.c_float()
            pdfium_c.FPDFPageObj_GetStrokeWidth(obj, width)
            h.update(struct.pack("<2if", fill.value, stroke.value, width.value))
            for k in range(pdfium_c.FPDFPath_CountSegments(obj)):
                seg = pdfium_c.FPDFPath_GetPathSegment(obj, k)
                pdfium_c.FPDFPathSegment_GetPoint(seg, x, y)
                h.update(struct.pack("<2i2f", pdfium_c.FPDFPathSegment_GetType(seg),
                                     pdfium_c.FPDFPathSegment_GetClose(seg), x.value, y.value))
        elif kind == pdfium_c.FPDF_PAGEOBJ_TEXT:
            size = ctypes.c_float()
            pdfium_c.FPDFTextObj_GetFontSize(obj, size)
            h.update(struct.pack("<fi", size.value, pdfium_c.FPDFTextObj_GetTextRenderMode(obj)))
            h.update(text_object_text(obj, textpage).encode("utf-8"))
        elif kind == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            n = pdfium_c.FPDFImageObj_GetImageDataRaw(obj, None, 0)
            buf = ctypes.create_string_buffer(max(n, 1))
            pdfium_c.FPDFImageObj_GetImageDataRaw(obj, buf, n)
            h.update(struct.pack("<q", n) + buf.raw[:n])


def _pdf_page_hash(source: Source, entry: SourcePage) -> str:
    assert entry.pdf is not None
    h = hashlib.sha256(f"page_hash/1 pdfium {PDFIUM_VERSION}\n".encode())  # the render depends on the renderer
    h.update(entry.pdf.model_dump_json().encode())
    plan = _render_plan(entry, HASH_RENDER_DPI, None)
    with open_pdf_page(source, entry.index) as page:
        textpage = page.get_textpage()
        try:
            _digest_objects(h, page, textpage)
        finally:
            textpage.close()
        image = _render(page, plan, grayscale=True)
    h.update(f"render {HASH_RENDER_DPI} {image.width}x{image.height}\n".encode())
    h.update(image.tobytes())
    return h.hexdigest()


# --------------------------------------------------------------------------------------------------------------------
# images
# --------------------------------------------------------------------------------------------------------------------

#: EXIF orientation → the transpose that shows the image upright (the same table as ``PIL.ImageOps.exif_transpose``).
_ORIENT_OPS = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
               5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
               8: Image.Transpose.ROTATE_90}


#: What Pillow raises on undecodable or truncated data (it is not consistent across formats).
_DECODE_ERRORS = (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError, IndexError, struct.error)


@contextmanager
def _opened(data: bytes) -> Iterator[Image.Image]:
    """The lazily opened image (header only). Pillow's bomb warning starts below the profile budget, which is checked
    from the header before any decoding; Pillow's hard bomb limit maps to ``page_too_large``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        try:
            image = Image.open(io.BytesIO(data))
        except Image.DecompressionBombError:
            raise SourceError("page_too_large", f"The image exceeds {MAX_RASTER_PIXELS} pixels.") from None
        except _DECODE_ERRORS:
            raise SourceError("image_unreadable", "The image cannot be decoded.") from None
        try:
            yield image
        finally:
            image.close()


def _load(image: Image.Image) -> None:
    try:
        image.load()
    except _DECODE_ERRORS:
        raise SourceError("image_unreadable", "The image data is truncated or corrupt.") from None


def load_image(source: Source, *, upright: bool = False) -> Image.Image:
    """The decoded image (``image_px`` space), or upright with its EXIF orientation applied (``oriented_px``)."""
    entry = source.page(0)
    assert entry.image is not None
    with _opened(source.data) as image:
        _load(image)
        out = image.copy()
    return oriented(out, entry.image.exif_orientation) if upright else out


def oriented(image: Image.Image, orientation: int) -> Image.Image:
    op = _ORIENT_OPS.get(orientation)
    return image if op is None else image.transpose(op)


def orientation_transform(info: ImageInfo) -> Transform:
    """``image_px`` → ``oriented_px`` (top-left origin, y down) for the EXIF orientation, matching :func:`oriented`."""
    w, h = info.width_px, info.height_px
    m = {1: affine(1, 0, 0, 0, 1, 0), 2: affine(-1, 0, w, 0, 1, 0), 3: affine(-1, 0, w, 0, -1, h),
         4: affine(1, 0, 0, 0, -1, h), 5: affine(0, 1, 0, 1, 0, 0), 6: affine(0, -1, h, 1, 0, 0),
         7: affine(0, -1, h, -1, 0, w), 8: affine(0, 1, 0, -1, 0, w)}[info.exif_orientation]
    return make_transform("image_px", "oriented_px", m, version="exif/1",
                          note=f"EXIF orientation {info.exif_orientation}")


def _image_entry(data: bytes, fmt: SourceFormat) -> SourcePage:
    """The single page of an image source. Whole-file problems raise; an over-budget image is a failed page. The
    pixel budget is checked from the header before anything decodes (Pillow reads a PNG's EXIF by decoding it)."""
    try:
        with _opened(data) as image:
            if image.format not in _PIL_FORMATS[fmt]:
                raise SourceError("image_unreadable", f"The bytes start like {fmt.upper()} but do not decode as one.")
            frames = getattr(image, "n_frames", 1)
            if fmt == "tiff" and frames > 1:
                raise SourceError("multi_frame_tiff_unsupported", f"The TIFF has {frames} frames; only single-frame "
                                  "TIFF drawings are supported (no page is read silently).", {"frames": frames})
            if image.width * image.height > MAX_RASTER_PIXELS:
                raise SourceError("page_too_large", f"The image has {image.width} × {image.height} pixels; the limit "
                                  f"is {MAX_RASTER_PIXELS}.")
            warnings_: list[str] = []
            orientation = image.getexif().get(0x0112, 1)
            if orientation not in range(1, 9):
                warnings_.append(f"exif_orientation_invalid: {orientation!r} ignored")
                orientation = 1
            info = ImageInfo(width_px=image.width, height_px=image.height, format=fmt, exif_orientation=orientation,
                             dpi=_dpi(image.info.get("dpi")), dpi_trusted=False, frames=frames)
            _load(image)
    except _DECODE_ERRORS:
        raise SourceError("image_unreadable", "The image data is truncated or corrupt.") from None
    except SourceError as exc:
        if exc.code != "page_too_large":
            raise
        return _failed(0, exc.code, exc.message)
    return SourcePage(index=0, page_id=_page_id(0), status="ok", image=info, warnings=warnings_)


def _dpi(value: Any) -> tuple[float, float] | None:
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return (x, y) if all(math.isfinite(v) and v > 0 for v in (x, y)) else None


def _image_page_hash(source: Source, entry: SourcePage) -> str:
    """Identity of an image page: its decoded pixels (format-independent), mode, palette, orientation and DPI tag."""
    assert entry.image is not None
    h = hashlib.sha256(f"page_hash/1 pillow {PIL.__version__}\n".encode())  # decoded pixels depend on the decoder
    h.update(entry.image.model_dump_json(exclude={"format"}).encode())
    with _opened(source.data) as image:
        _load(image)
        h.update(f"{image.mode} {image.width}x{image.height}\n".encode())
        h.update(bytes(image.getpalette() or ()))
        rows = max(1, 16_000_000 // max(1, image.width * len(image.getbands())))
        for top in range(0, image.height, rows):
            h.update(image.crop((0, top, image.width, min(image.height, top + rows))).tobytes())
    return h.hexdigest()


# --------------------------------------------------------------------------------------------------------------------
# /UserUnit — PDFium ignores it and has no API for it
# --------------------------------------------------------------------------------------------------------------------

_MAX_USER_UNIT = 75_000.0  # PDF / Acrobat bound on the page size in user units
_MAX_TREE_DEPTH = 64
_MAX_NESTING = 32
_MAX_TOKENS = 200_000


class _ParseError(Exception):
    pass


class _Ref(NamedTuple):
    num: int


def _read_user_units(doc: pdfium.PdfDocument, count: int) -> list[float | None] | None:
    """Each page's /UserUnit, in PDFium's page order.

    PDFium ignores /UserUnit and exposes no API for it, so the value is read from PDFium's own re-serialisation of the
    document: ``FPDF_SaveAsCopy`` with ``FPDF_REMOVE_SECURITY`` writes every object — also those inside compressed
    object streams and those of a permissions-only encrypted file — as a plain indirect object behind one classic
    xref table. Its page tree is walked from the trailer's /Root, leaves in order (a node with /Kids is an
    intermediate node, as PDFium decides). Bounded: nesting depth, token count and tree size are capped and cycles are
    refused. Returns ``None`` when the tree does not resolve to exactly ``count`` leaves (→ the caller marks every
    page unresolved); an entry is ``None`` when its value is not a number in (0, 75000]."""
    buf = io.BytesIO()
    try:
        doc.save(buf, flags=pdfium_c.FPDF_REMOVE_SECURITY)
    except pdfium.PdfiumError:
        return None
    data = buf.getvalue()
    if b"/UserUnit" not in data:
        return [1.0] * count
    try:
        leaves = _NormalizedPdf(data).page_leaves(count)
    except (_ParseError, ValueError, IndexError, KeyError, RecursionError):
        return None
    if len(leaves) != count:
        return None
    units: list[float | None] = []
    for leaf in leaves:
        value = leaf.get("UserUnit", 1.0) if isinstance(leaf, dict) else 1.0
        units.append(float(value) if isinstance(value, (int, float)) and 0 < value <= _MAX_USER_UNIT else None)
    return units


class _NormalizedPdf:
    """Reads objects of a PDF written by PDFium (classic xref table, no object streams, no encryption)."""

    _NUMBER = re.compile(rb"[+-]?(?:\d+\.?\d*|\.\d+)")
    _REF_TAIL = re.compile(rb"\s+(\d+)\s+R(?![^\s/<>\[\]()%])")
    _NAME_END = re.compile(rb"[\s/<>\[\]()%{}]")
    _XREF_HEAD = re.compile(rb"\s*(\d+)\s+(\d+)\s*|\s*trailer")
    _XREF_ENTRY = re.compile(rb"(\d{10}) (\d{5}) ([nf])\s*")
    _OBJ_HEAD = re.compile(rb"\s*\d+\s+\d+\s+obj")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.tokens = 0
        start = data.rfind(b"startxref")
        if start < 0:
            raise _ParseError("no startxref")
        offset = int(data[start + 9:start + 40].split()[0])
        if data[offset:offset + 4] != b"xref":
            raise _ParseError("not a classic xref table")
        self.offsets: dict[int, int] = {}
        pos = offset + 4
        while True:
            head = self._XREF_HEAD.match(data, pos)
            if head is None:
                raise _ParseError("bad xref")
            if head.group(1) is None:
                pos = head.end()
                break
            first, n = int(head.group(1)), int(head.group(2))
            pos = head.end()
            for i in range(n):
                entry = self._XREF_ENTRY.match(data, pos)
                if entry is None:
                    raise _ParseError("bad xref entry")
                if entry.group(3) == b"n":
                    self.offsets[first + i] = int(entry.group(1))
                pos = entry.end()
        self.trailer, _ = self._value(pos, 0)

    def page_leaves(self, count: int) -> list[Any]:
        catalog = self._resolve(self.trailer["Root"])
        leaves: list[Any] = []
        seen: set[int] = set()

        def visit(ref: Any, depth: int) -> None:
            if not isinstance(ref, _Ref) or ref.num in seen or depth > _MAX_TREE_DEPTH or len(seen) > 4 * count + 64:
                raise _ParseError("page tree is not a bounded tree")
            seen.add(ref.num)
            node = self._resolve(ref)
            if isinstance(node, dict) and isinstance(node.get("Kids"), list):
                for kid in node["Kids"]:
                    visit(kid, depth + 1)
            else:
                leaves.append(node)

        visit(catalog["Pages"], 0)
        return leaves

    def _resolve(self, value: Any) -> Any:
        if not isinstance(value, _Ref):
            return value
        if value.num not in self.offsets:
            return None
        pos = self.offsets[value.num]
        self.tokens = 0  # the token budget is per object
        head = self._OBJ_HEAD.match(self.data, pos)
        if head is None:
            raise _ParseError("object header")
        return self._value(head.end(), 0)[0]

    def _skip(self, pos: int) -> int:
        data = self.data
        while pos < len(data):
            c = data[pos]
            if c in b" \t\r\n\x0c\x00":
                pos += 1
            elif c == 0x25:  # % comment
                end = data.find(b"\n", pos)
                pos = len(data) if end < 0 else end + 1
            else:
                break
        return pos

    def _value(self, pos: int, depth: int) -> tuple[Any, int]:
        self.tokens += 1
        if depth > _MAX_NESTING or self.tokens > _MAX_TOKENS:
            raise _ParseError("object too deep or too large")
        data = self.data
        pos = self._skip(pos)
        if data.startswith(b"<<", pos):
            out: dict[str, Any] = {}
            pos += 2
            while True:
                pos = self._skip(pos)
                if data.startswith(b">>", pos):
                    return out, pos + 2
                key, pos = self._value(pos, depth + 1)
                if not isinstance(key, str):
                    raise _ParseError("dictionary key is not a name")
                out[key], pos = self._value(pos, depth + 1)
        c = data[pos:pos + 1]
        if c == b"[":
            items: list[Any] = []
            pos += 1
            while True:
                pos = self._skip(pos)
                if data.startswith(b"]", pos):
                    return items, pos + 1
                item, pos = self._value(pos, depth + 1)
                items.append(item)
        if c == b"/":
            end = self._NAME_END.search(data, pos + 1)
            stop = len(data) if end is None else end.start()
            raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), data[pos + 1:stop])
            return raw.decode("latin-1"), stop
        if c == b"(":
            level, pos = 1, pos + 1
            while level:
                ch = data[pos]
                pos += 2 if ch == 0x5C else 1  # backslash escapes the next byte
                level += (ch == 0x28) - (ch == 0x29)
            return b"", pos
        if c == b"<":
            end = data.index(b">", pos)
            return b"", end + 1
        number = self._NUMBER.match(data, pos)
        if number is not None:
            text = number.group()
            ref = self._REF_TAIL.match(data, number.end()) if text.isdigit() else None
            if ref is not None:
                return _Ref(int(text)), ref.end()
            return (float(text) if b"." in text else int(text)), number.end()
        for word, value in ((b"true", True), (b"false", False), (b"null", None)):
            if data.startswith(word, pos):
                return value, pos + len(word)
        raise _ParseError(f"unexpected byte at {pos}")
