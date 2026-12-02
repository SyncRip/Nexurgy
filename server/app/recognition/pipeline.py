"""The one seam between the recognition service and the recognition library (task 10-29 design §4, §5).

``services/drawing_recognition`` reaches the front-ends and the assembler only through :func:`get` (a
:class:`Pipeline`): source intake and the page catalog (``source``, ``profile``), one page's work and the replica
that turns page results into drawing content (``replica``). A page result crosses the seam as its JSON bytes: the
service stores them as a blob, never looks inside.

One page (:meth:`Pipeline.open_page` → :meth:`OpenPage.process`), by what the page is:

- **vector PDF page** — ``pdf_vector`` extracts geometry and text; each raster region (an image, text drawn as
  outlines, unmapped or invisible text) is rendered at :data:`~app.recognition.profile.RASTER_REGION_DPI`, read by the
  raster text readers through its exact ``render_px → paper_mm`` transform (``ocr.read_region``) and merged
  (``pdf_vector.merge_ocr_texts``); the underlay is the page render at ``VECTOR_RENDER_DPI``;
- **scanned PDF page** (one raster image and nothing drawn) — rendered at its image's own resolution (within the
  pixel budget) and analysed as a scan (``raster.analyze_raster(mode="scan")``): the page box is the scanner's
  metadata, never the sheet's size; the sheet is registered by its border and frame, or by the ``sheet_size`` the
  person states (R3);
- **image** — the stored pixels (before EXIF orientation) analysed as a ``scan`` or ``photo`` (run option
  ``capture``), with the stated ``sheet_size`` (a photo needs one for a ``paper_size`` scale);

then ``assemble`` builds the page result. A raster page's underlay is its pixels resampled through its own transform
chain onto a paper raster (``raster.render_underlay``), so every page's render is placed by a ``render_px →
paper_mm`` transform.

Nothing here touches the database: every call is CPU work that the worker runs with no session open. The model text
reader is handed in as a :class:`ModelCall` (built by the service on the run's frozen model snapshot) and every stage
boundary calls the service's :data:`StageCheck`, which raises :class:`Stopped` when the run was canceled, the lease was
lost or the page budget is spent. A :class:`Stopped` always propagates; any other failure of the model call degrades
the page to the local reader only (``ocr.ModelReaderError``) and puts a whole-page ``reader_failed:model`` condition on
its IR. A page with any ``reader_failed:*`` condition (this one, or a front-end's own: a tile error, an invalid reply,
a missing reader) is ``degraded``: never cached, retryable, and its conditions go to the page ledger (from the page
result, the one source). Tests replace :func:`get` with a fake.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Literal, Protocol

from ..cad.annotation_spec import READER_FAILED

#: ``check(stage)``: called at every stage boundary; raises :class:`Stopped`.
StageCheck = Callable[[str], None]

Capture = Literal["scan", "photo"]
SheetSize = Literal["A0", "A1", "A2", "A3", "A4"]


class ModelCall(Protocol):
    """``call(images, system, user, schema, crops=n) -> dict``: one structured model call on crop images (never a full
    page; ``crops``: how many text crops the images hold, for the run's data flow); ``version`` names the provider /
    model the readings come from."""

    version: str

    def __call__(self, images: list[bytes], system: str, user: str, schema: dict[str, Any], *,
                 crops: int) -> dict[str, Any]: ...


class SourceRejected(Exception):
    """The source cannot be recognised at all (an explicit 422): ``pdf_encrypted``, ``multi_frame_tiff_unsupported``,
    ``unsupported_drawing_source``, a profile limit, …"""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


#: :class:`PageFailed` code of a page index outside the source.
PAGE_NOT_FOUND = "page_not_found"


class PageFailed(Exception):
    """One page cannot be processed (``page_too_large``, ``page_unreadable``, …): that page fails, the others go on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


StopReason = Literal["canceled", "lease_lost", "budget_exceeded"]


class Stopped(Exception):
    """Raised by the stage check: the page must stop now (its result, if any, is not written)."""

    def __init__(self, reason: StopReason, stage: str) -> None:
        super().__init__(f"{reason} at {stage}")
        self.reason, self.stage = reason, stage


@dataclass(frozen=True)
class CatalogPage:
    index: int
    page_id: str  # "P-<index+1>": a label inside this source version only; identity is the page hash
    width_mm: float | None = None
    height_mm: float | None = None
    status: Literal["ok", "failed"] = "ok"
    error: dict[str, str] | None = None  # {code, message} of a page that cannot be read


@dataclass(frozen=True)
class Catalog:
    """Every page of the source (no cut: any subset may be chosen)."""

    kind: Literal["pdf", "image"]
    format: str  # pdf | png | jpeg | tiff
    pages: list[CatalogPage]


@dataclass(frozen=True)
class Limits:
    profile: str
    max_source_bytes: int
    max_run_pages: int
    page_budget_s: float


@dataclass(frozen=True)
class PageOptions:
    """The run options that change a page's result (part of the page cache key). ``capture`` applies to image sources;
    ``sheet_size`` to every page read as a scan or a photo (an image, a scanned PDF page). A vector page's own boxes
    say what it is."""

    capture: Capture = "scan"
    sheet_size: SheetSize | None = None

    def key(self) -> dict[str, Any]:
        return {"capture": self.capture, "sheet_size": self.sheet_size}


@dataclass(frozen=True)
class Render:
    """The page render that becomes the sheet's underlay."""

    png: bytes
    dpi: float
    width_px: int
    height_px: int


@dataclass
class PageOutput:
    status: Literal["succeeded", "needs_review"]
    result: bytes  # PageResult JSON
    render: Render
    #: Small: counts, paper scale status, warnings and the codes of the page's front-end conditions
    #: (``PageResult.summary()``; the conditions themselves, with their boxes, are in the result).
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def conditions(self) -> list[str]:
        return list(self.summary.get("conditions") or [])

    @property
    def degraded(self) -> bool:
        """A reader failed or did not run on this page (a ``reader_failed:*`` condition): the result is never cached
        and the page can be retried."""
        return degraded(self.conditions)


def degraded(conditions: list[str]) -> bool:
    """A page some reader did not read completely (a ``reader_failed:*`` condition code)."""
    return any(c.startswith(READER_FAILED) for c in conditions)


class OpenPage(Protocol):
    """One opened page: its content identity is known before any recognition work (the cache is looked up on it)."""

    page_hash: str

    def process(self, *, model: ModelCall | None, check: StageCheck) -> PageOutput: ...


@dataclass(frozen=True)
class PageInput:
    """One completed page handed to the replica. Its identity in this source (``page_index`` / ``page_id`` /
    ``page_hash``) wins over whatever the result carries: a cached result may come from an equal page at another index or
    in another source. ``underlay`` is the render blob (sha256, content type, pixel size, dpi, name, file version)."""

    page_index: int
    page_id: str
    page_hash: str
    result: bytes  # PageResult JSON
    underlay: dict[str, Any]


def _png_size(png: bytes) -> tuple[int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        return im.size


def _decode(png: bytes) -> Any:
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        im.load()
        return im.copy()


def _fit_width(png: bytes, width: int) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        if im.width != width:
            im = im.resize((width, max(1, round(im.height * width / im.width))))
        out = io.BytesIO()
        im.save(out, format="PNG", optimize=True)
        return out.getvalue()


def _raster_dpi(width_mm: float, height_mm: float) -> float:
    """``RASTER_REGION_DPI``, lowered to the largest resolution within the pixel budget for a very large area."""
    from .profile import MAX_RASTER_PIXELS, RASTER_REGION_DPI

    fit = math.sqrt(MAX_RASTER_PIXELS / max(width_mm / 25.4 * height_mm / 25.4, 1e-9)) * 0.999
    return min(float(RASTER_REGION_DPI), math.floor(fit))


# --------------------------------------------------------------------------- #
# the real pipeline
# --------------------------------------------------------------------------- #


class _GuardedModel:
    """The service's model call as the crop reader uses it: a :class:`Stopped` propagates; any other failure becomes
    ``ocr.ModelReaderError`` (the page carries on with Tesseract only) and is remembered, so the page's later regions
    do not call the failing reader again and the page carries a ``reader_failed:model`` condition."""

    def __init__(self, call: ModelCall) -> None:
        self.call, self.failed = call, False

    def __call__(self, images: list[bytes], system: str, user: str, schema: dict[str, Any], *,
                 crops: int) -> dict[str, Any]:
        from .ocr import ModelReaderError

        if self.failed:
            raise ModelReaderError("the model reader already failed on this page")
        try:
            return self.call(images, system, user, schema, crops=crops)
        except Stopped:
            raise
        except Exception as exc:  # noqa: BLE001 - a remote reader's failure degrades the page, never fails it
            self.failed = True
            raise ModelReaderError(f"{type(exc).__name__}: {exc}"[:300]) from exc


class _RealPage:
    def __init__(self, pipe: Pipeline, src: Any, index: int, page_hash: str, options: PageOptions) -> None:
        self.pipe, self.src, self.index, self.page_hash, self.options = pipe, src, index, page_hash, options

    def process(self, *, model: ModelCall | None, check: StageCheck) -> PageOutput:
        from . import assemble, ocr, raster, source
        from .ir import PageCondition

        guarded = _GuardedModel(model) if model is not None else None
        reader = ocr.RasterOcr(self.pipe.tesseract,
                               ocr.ModelCropReader(guarded, version=guarded.call.version) if guarded else None)
        try:
            check("extract")
            if self.src.kind == "image":
                ir, render = self._image(reader, check)
            else:
                ir, render = self._pdf(reader, check)
            if guarded is not None and guarded.failed:  # once failed, the model read none of the page's later crops
                ir = ir.model_copy(update={"conditions": [*ir.conditions, PageCondition(
                    code=f"{READER_FAILED}model", detail="the model reader failed on this page; read by Tesseract only")]})
            check("assemble")
            result = assemble.assemble(ir)
        except source.SourceError as exc:
            raise PageFailed(exc.code, exc.message) from exc
        except raster.RasterError as exc:
            raise PageFailed(exc.code, str(exc)) from exc
        return PageOutput(status=result.status, result=result.model_dump_json().encode("utf-8"), render=render,
                          summary=result.summary())

    # -- image sources ------------------------------------------------------------------------------------------------

    def _image(self, reader: Any, check: StageCheck) -> tuple[Any, Render]:
        from . import raster, source

        image = source.load_image(self.src)  # the stored pixels: EXIF orientation is a transform of the page
        info = self.src.page(0).image
        ir = raster.analyze_raster(image, page_index=0, page_hash=self.page_hash, image_info=info,
                                   mode=self.options.capture, ocr=reader, sheet_size=self.options.sheet_size)
        check("render")
        return self._raster_underlay(ir, image)

    @staticmethod
    def _raster_underlay(ir: Any, image: Any) -> tuple[Any, Render]:
        from . import raster
        from .profile import VECTOR_RENDER_DPI

        png, t, w, h = raster.render_underlay(image, ir.page, VECTOR_RENDER_DPI)
        page = ir.page.model_copy(update={"transforms": [*ir.page.transforms, t]})
        return ir.model_copy(update={"page": page}), Render(png=png, dpi=float(VECTOR_RENDER_DPI), width_px=w, height_px=h)

    # -- PDF pages ----------------------------------------------------------------------------------------------------

    def _pdf(self, reader: Any, check: StageCheck) -> tuple[Any, Render]:
        from . import pdf_vector, source
        from .profile import VECTOR_RENDER_DPI

        ir = pdf_vector.extract_vector_page(self.src, self.index, check=lambda: check("extract"))
        if ir.page.kind == "raster":  # a scanned page: one image, nothing drawn
            check("ocr")
            return self._scanned(ir, reader, check)
        if ir.page.raster_regions:
            check("ocr")
            ir = self._regions(ir, reader, check)
        check("render")
        dpi = float(VECTOR_RENDER_DPI)
        png = source.render_page(self.src, self.index, dpi)
        w, h = _png_size(png)
        return ir, Render(png=png, dpi=dpi, width_px=w, height_px=h)

    def _regions(self, ir: Any, reader: Any, check: StageCheck) -> Any:
        """OCR of every raster region through its exact render transform, merged into the vector page's text."""
        from . import ocr, pdf_vector, source

        runs: list[Any] = []
        calls, warnings, versions = list(ir.calls), list(ir.warnings), dict(ir.versions)
        conditions: list[Any] = []  # each region's reading conditions (``region_unread`` unless exact text covers it)
        next_id = 1 + max((int(p.id[1:]) for p in ir.primitives()), default=0)
        for region in ir.page.raster_regions:
            check("ocr")
            box = region.bbox
            dpi = _raster_dpi(box[2] - box[0], box[3] - box[1])
            png = source.render_page(self.src, self.index, dpi, region_mm=box, grayscale=True)
            t = source.render_transform(self.src, self.index, dpi, region_mm=box)
            found, res = ocr.read_region(reader, _decode(png), t, first_id=next_id + len(runs), source=region.text_source)
            runs += found
            calls += res.calls
            conditions += res.paper_conditions
            warnings += [f"{region.kind} region: {w}" for w in res.warnings]
            versions |= res.versions
        merged = pdf_vector.merge_ocr_texts(ir.model_copy(update={"warnings": warnings[:200]}), runs, conditions)
        return merged.model_copy(update={"calls": calls, "versions": versions})

    def _scanned(self, ir: Any, reader: Any, check: StageCheck) -> tuple[Any, Render]:
        """A page that is one raster image (a scanner's PDF), analysed as a scan of that image: rendered at the image's
        own resolution (within the pixel budget), so every profile limit — glyph height, scan resolution — is measured
        on the pixels the scanner took, never on an upsampled render. The page box is the scanner's metadata (its scan
        area, which the render DPI already carries as an unverified tag), never the sheet's size: the sheet is
        registered by what the image shows (its border, its frame) or by the size the person states (run option
        ``sheet_size``), exactly like an image upload (contract R3)."""
        import ctypes

        import pypdfium2.raw as pdfium_c

        from . import raster, source
        from .ir import ImageInfo

        spec = ir.page
        placed: list[tuple[float, float]] = []  # (area in square inches, px per inch) of each image as placed
        unit = spec.pdf.user_unit if spec.pdf is not None else 1.0
        with source.open_pdf_page(self.src, self.index, check=lambda: check("ocr")) as pdf_page:
            for obj, kind, matrix, _depth in source.iter_page_objects(pdf_page):
                wpx, hpx = ctypes.c_uint(), ctypes.c_uint()
                if kind != pdfium_c.FPDF_PAGEOBJ_IMAGE or not pdfium_c.FPDFImageObj_GetImagePixelSize(
                        obj, ctypes.byref(wpx), ctypes.byref(hpx)):
                    continue
                w_in, h_in = (math.hypot(matrix[0], matrix[1]) * unit / 72, math.hypot(matrix[2], matrix[3]) * unit / 72)
                if wpx.value and hpx.value and w_in * h_in > 0:
                    placed.append((w_in * h_in, min(wpx.value / w_in, hpx.value / h_in)))
        # a scanner's compact (MRC) page layers a low-resolution background under a full-resolution mask over the same
        # box: the scan's resolution is the finest among the images covering most of what the largest one covers
        top = max((a for a, _ in placed), default=0.0)
        native = max((ppi for a, ppi in placed if a >= 0.5 * top), default=None)
        budget = _raster_dpi(spec.width_mm, spec.height_mm)
        dpi = float(min(budget, round(native))) if native else budget
        image = _decode(source.render_page(self.src, self.index, dpi, grayscale=True))
        info = ImageInfo(width_px=image.width, height_px=image.height, format="png", dpi=(dpi, dpi), dpi_trusted=False)
        scan = raster.analyze_raster(image, page_index=self.index, page_hash=self.page_hash, image_info=info, mode="scan",
                                     ocr=reader, sheet_size=self.options.sheet_size)
        hidden = sum(1 for t in ir.texts if not t.agreed)
        held = f"its image of {native:.0f} px/inch " if native else ""
        page = scan.page.model_copy(update={"pdf": spec.pdf, "warnings": [
            *scan.page.warnings, f"scanned_pdf_page: {held}rendered at {dpi:g} dpi and read as a scan"][:50]})
        notes = [f"hidden_text_ignored: {hidden} invisible text run(s) of the scanned page; the scan is read by the "
                 "raster readers"] if hidden else []
        check("render")
        return self._raster_underlay(scan.model_copy(update={"page": page, "warnings": [*scan.warnings, *notes][:200]}),
                                     image)


class Pipeline:
    """The adapter onto the recognition library (every method is CPU work, no database)."""

    def profile(self) -> dict[str, Any]:
        from . import profile

        return profile.profile()

    def limits(self) -> Limits:
        from . import profile as p

        return Limits(profile=p.PROFILE_VERSION, max_source_bytes=int(p.MAX_SOURCE_BYTES), max_run_pages=int(p.MAX_RUN_PAGES),
                      page_budget_s=float(p.PAGE_BUDGET_S))

    @cached_property
    def tesseract(self) -> Any:
        """The local text reader of this process (its version and languages are read once)."""
        from ..config import get_settings
        from .ocr import TesseractEngine

        s = get_settings()
        return TesseractEngine(s.recognition_tesseract_cmd, s.recognition_tessdata_dir)

    def versions(self) -> dict[str, str]:
        """What a page result depends on besides the page content (part of the cache key, recorded on the run)."""
        return dict(self._versions)

    @cached_property
    def _versions(self) -> dict[str, str]:
        import cv2

        from ..cad import annotation_grammar, annotation_spec
        from . import assemble, ir, ocr, pdf_vector, profile, raster, replica, result, source

        return {"profile": profile.PROFILE_VERSION, "ir": ir.IR_VERSION, "annotation": annotation_spec.SPEC_VERSION,
                "pdfium": source.PDFIUM_VERSION, "pdf_vector": pdf_vector.EXTRACTOR_VERSION, "raster": raster.RASTER_VERSION,
                "opencv": cv2.__version__, "ocr": ocr.OCR_VERSION, "tesseract": self.tesseract.describe(),
                "model_prompt": ocr.CROPS_PROMPT_VERSION, "grammar": annotation_grammar.GRAMMAR_VERSION,
                "assemble": assemble.ASSEMBLER_VERSION, "result": result.RESULT_VERSION, "replica": replica.REPLICA_VERSION}

    def _open(self, data: bytes, name: str) -> Any:
        from . import source

        try:
            return source.open_source(data, name)
        except source.SourceError as exc:
            raise SourceRejected(exc.code, exc.message, **exc.details) from exc

    def catalog(self, data: bytes, name: str) -> Catalog:
        src = self._open(data, name)
        return Catalog(kind=src.kind, format=src.format,
                       pages=[CatalogPage(index=p.index, page_id=p.page_id, width_mm=p.width_mm, height_mm=p.height_mm,
                                          status=p.status, error=p.error.model_dump() if p.error else None)
                              for p in src.pages])

    def thumbnail(self, data: bytes, name: str, index: int, width: int) -> bytes:
        from . import source

        src = self._open(data, name)
        if not 0 <= index < len(src.pages):
            raise PageFailed(PAGE_NOT_FOUND, f"the source has {len(src.pages)} pages")
        try:
            entry = src.page(index)
            if entry.pdf is not None:
                w, h = entry.width_mm or 1.0, entry.height_mm or 1.0
            else:  # the upright image (EXIF 5–8 turn it a quarter)
                w, h = entry.image.width_px, entry.image.height_px
                w, h = (h, w) if entry.image.exif_orientation >= 5 else (w, h)
            return _fit_width(source.thumbnail(src, index, math.ceil(width * max(w, h) / w)), width)
        except source.SourceError as exc:
            raise PageFailed(exc.code, exc.message) from exc

    def open_page(self, data: bytes, name: str, index: int, options: PageOptions | None = None) -> OpenPage:
        from . import source

        src = self._open(data, name)
        if not 0 <= index < len(src.pages):
            raise PageFailed(PAGE_NOT_FOUND, f"the source has {len(src.pages)} pages")
        try:  # a page the catalog marked failed raises its own error here
            return _RealPage(self, src, index, src.page_hash(index), options or PageOptions())
        except source.SourceError as exc:
            raise PageFailed(exc.code, exc.message) from exc

    @staticmethod
    def _replica_args(pages: list[PageInput]) -> tuple[list[Any], dict[str, Any]]:
        from .replica import PageRender, relabel
        from .result import PageResult

        results = [relabel(PageResult.model_validate_json(p.result), page_index=p.page_index, page_id=p.page_id)
                   for p in pages]
        renders = {p.page_hash: PageRender(**{k: p.underlay[k] for k in ("sha256", "width_px", "height_px", "content_type",
                                                                         "name", "file_version_id")})
                   for p in pages if p.underlay.get("sha256")}
        return results, renders

    def build_state(self, pages: list[PageInput], *, source_id: str, run_id: str,
                    ledger: list[dict[str, Any]]) -> dict[str, Any]:
        """Drawing content (``DraftState`` JSON) of a first apply: one sheet per page, its render as the underlay, the
        source's complete page ledger."""
        from . import replica

        results, renders = self._replica_args(pages)
        return replica.build_state(results, source_id=source_id, underlays=renders, run_id=run_id, ledger=ledger)

    def merge_into(self, content: dict[str, Any], pages: list[PageInput], *, source_id: str, run_id: str,
                   ledger: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """A newer run merged into existing content: an entity a person modified, corrected, confirmed or rebound is never
        replaced; each such disagreement comes back as a conflict (N17)."""
        from . import replica

        results, renders = self._replica_args(pages)
        return replica.merge_into(content, results, source_id=source_id, underlays=renders, run_id=run_id, ledger=ledger)


_PIPELINE = Pipeline()


def get() -> Pipeline:
    return _PIPELINE
