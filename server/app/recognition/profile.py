"""Profile ``dr-2d`` limits and constants (task 10-29 design §1; version :data:`PROFILE_VERSION`): the single source
of these numbers.

The web client, the docs and the tests read them through :func:`profile` (served by
``GET /capabilities/drawing-recognition``); code imports the constants directly. Changing a number here is a profile
change and must bump :data:`PROFILE_VERSION`.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

from typing import Any

from ..cad.drafting import MAX_SHEETS, SHEET_SIZES

PROFILE_VERSION = "dr-2d/2"  # 2: per-page vector uncertainty, sheet frames, glyph sizes, cap-height limits

# --- inputs -------------------------------------------------------------------------------------------------------
SOURCE_FORMATS = ("pdf", "png", "jpeg", "tiff")  # decided by magic bytes, never by the file name
MAX_SOURCE_BYTES = 50 * 1024 * 1024  # the default upload limit; the service applies the smaller of the two
MAX_PDF_PAGES = 200  # every page is catalogued; a run may choose any subset
MAX_RUN_PAGES = MAX_SHEETS  # pages per run: every page becomes a sheet of one drawing document
#: Largest page (A0) in paper mm plus a 5 % margin; a larger page fails with ``page_too_large``.
MAX_PAGE_MM = (1189.0 * 1.05, 841.0 * 1.05)
#: Pixel budget of any decoded image or rendered bitmap (A0 @ 300 dpi ≈ 140 MP); larger → ``page_too_large``.
MAX_RASTER_PIXELS = 160_000_000
#: Page objects + path segments of one PDF page (through Form XObjects); more → ``page_too_complex``.
MAX_PAGE_ITEMS = 500_000

# --- rendering ----------------------------------------------------------------------------------------------------
VECTOR_RENDER_DPI = 150  # underlay / preview of vector pages
HASH_RENDER_DPI = 36  # the fixed grayscale render inside ``page_hash``
RASTER_REGION_DPI = 400  # OCR of raster regions inside vector pages and of outlined text
THUMBNAIL_MAX_PX = 1024  # longest side of a page thumbnail
TILE_PX = 2048
TILE_OVERLAP_PX = 256

# --- raster domains -----------------------------------------------------------------------------------------------
#: Candidate domain of a qualified scan (DR-S1): a scan registered outside it (or tagged outside it, when nothing measured
#: it) carries a ``resolution_out_of_profile`` condition.
SCAN_DPI_RANGE = (300, 600)
#: Smallest lettering read on a scan / a photo: the **capital height** of the text's ink (digits and capitals on the
#: baseline), never a reader's word box (brackets, descenders and the Ø stroke make that taller).
SCAN_MIN_GLYPH_PX = 16
SCAN_MAX_SKEW_DEG = 5.0
PHOTO_MIN_GLYPH_PX = 24  # capital height, as SCAN_MIN_GLYPH_PX
PHOTO_MAX_RESIDUAL_MM = 0.5  # landmark residual after rectification; mirrored / non-planar photos refuse exact
DEFAULT_ASSUMED_DPI = 300  # paper-scale status ``assumed`` (never verified)

# --- geometry / agreement -----------------------------------------------------------------------------------------
VECTOR_GEOM_TOL_MM = 0.01  # analytic fixtures; also the recognition tolerance of an arc's cubic encoding
#: Floor of a vector page's positional uncertainty; the page's own value is measured from the quantisation of its
#: content-stream coordinates (``pdf_vector``).
VECTOR_UNCERTAINTY_FLOOR_MM = 0.001
RASTER_UNCERTAINTY_PX = 1.5  # raster geometry uncertainty = 1.5 px × mm/px (+ residual)
SCALE_AGREE_REL = 0.005
PAPER_SIZE_AGREE_REL = 0.01  # detected sheet border vs an ISO A size
#: ISO 216 A sizes (short × long side, mm): the drawing sheet sizes of the drafting model.
ISO_A_MM: dict[str, tuple[float, float]] = {name: (h, w) for name, (w, h) in SHEET_SIZES.items()}
#: Drawing frames of the sheet standards: the frame line's inset from the trimmed sheet edge (mm; left, bottom, right,
#: top, the sheet in its drawn orientation). ISO 5457: a 20 mm filing margin on the left, 10 mm elsewhere. GB/T 14689
#: without a binding margin: e = 20 mm (A0, A1) / 10 mm (A2–A4); with one: a = 25 mm on the left, c = 10 mm (A0–A2) /
#: 5 mm (A3, A4). A raster sheet's size is identified by a frame whose insets, measured on the detected sheet, fit one
#: entry for exactly one size (or by the stated size, unless the frame identifies another) — never by the DPI.
SHEET_FRAMES_MM: dict[str, dict[str, tuple[float, float, float, float]]] = {
    "ISO 5457": {name: (20.0, 10.0, 10.0, 10.0) for name in ISO_A_MM},
    "GB/T 14689": {name: (e, e, e, e) for name, e in (("A0", 20.0), ("A1", 20.0), ("A2", 10.0), ("A3", 10.0),
                                                      ("A4", 10.0))},
    "GB/T 14689 binding": {name: (25.0, c, c, c) for name, c in (("A0", 10.0), ("A1", 10.0), ("A2", 10.0),
                                                                 ("A3", 5.0), ("A4", 5.0))},
}
#: A measured frame inset vs the standard's, as a fraction of the sheet's short side (0.5 mm on A4, 2 mm on A0: a
#: frame line is up to 0.7 mm wide, and a sheet's trim and plot registration grow with its size). Dimensionless, so
#: standards that are similar figures (GB/T 14689 A3 at 10 mm, A1 at 20 mm) fit or fail together, never one alone.
FRAME_INSET_TOL_REL = 0.0024

# --- text ink -----------------------------------------------------------------------------------------------------
#: The size of one glyph's ink (mm), raster and vector alike: a glyph is at most GLYPH_MAX_MM tall (ISO 3098 lettering
#: of a drawing's body and title block), so a straight stroke longer than that is line work; ink smaller than
#: GLYPH_MIN_MM (a dot, a comma, a degree sign) joins a line of glyphs, never starts one.
GLYPH_MIN_MM = 1.0
GLYPH_MAX_MM = 10.0

# --- model reader -------------------------------------------------------------------------------------------------
MODEL_CROPS_PER_CALL = 24
MODEL_CROP_MAX_PX = 512

# --- budgets ------------------------------------------------------------------------------------------------------
PAGE_BUDGET_S = 180  # one page, all stages


def match_iso(w_mm: float, h_mm: float) -> str | None:
    """The ISO A size a sheet of ``w_mm × h_mm`` is (either orientation), both sides within
    :data:`PAPER_SIZE_AGREE_REL`; None for any other size. The one rule for "this page is an A size"."""
    for name, (a, b) in ISO_A_MM.items():
        for sw, sh in ((a, b), (b, a)):
            if abs(w_mm / sw - 1) <= PAPER_SIZE_AGREE_REL and abs(h_mm / sh - 1) <= PAPER_SIZE_AGREE_REL:
                return name
    return None


def profile() -> dict[str, Any]:
    """The profile as served to clients (JSON-safe; tuples become lists)."""
    return {
        "version": PROFILE_VERSION,
        "inputs": {
            "formats": list(SOURCE_FORMATS),
            "max_source_bytes": MAX_SOURCE_BYTES,
            "max_pdf_pages": MAX_PDF_PAGES,
            "max_run_pages": MAX_RUN_PAGES,
            "max_page_mm": list(MAX_PAGE_MM),
            "max_raster_pixels": MAX_RASTER_PIXELS,
            "max_page_items": MAX_PAGE_ITEMS,
            "multi_frame_tiff": "unsupported",
            "encrypted_pdf": "unsupported",
        },
        "rendering": {
            "vector_render_dpi": VECTOR_RENDER_DPI,
            "hash_render_dpi": HASH_RENDER_DPI,
            "raster_region_dpi": RASTER_REGION_DPI,
            "thumbnail_max_px": THUMBNAIL_MAX_PX,
            "tile_px": TILE_PX,
            "tile_overlap_px": TILE_OVERLAP_PX,
        },
        "scan": {"dpi_range": list(SCAN_DPI_RANGE), "min_glyph_px": SCAN_MIN_GLYPH_PX,
                 "max_skew_deg": SCAN_MAX_SKEW_DEG},
        "photo": {"min_glyph_px": PHOTO_MIN_GLYPH_PX, "max_residual_mm": PHOTO_MAX_RESIDUAL_MM},
        "text": {"min_glyph_px_is": "capital_height", "glyph_mm": [GLYPH_MIN_MM, GLYPH_MAX_MM]},
        "paper_scale": {"default_assumed_dpi": DEFAULT_ASSUMED_DPI, "paper_size_agree_rel": PAPER_SIZE_AGREE_REL,
                        "sheet_frames_mm": {k: {n: list(v) for n, v in t.items()} for k, t in SHEET_FRAMES_MM.items()},
                        "frame_inset_tol_rel": FRAME_INSET_TOL_REL},
        "geometry": {
            "vector_geom_tol_mm": VECTOR_GEOM_TOL_MM,
            "vector_uncertainty_mm": VECTOR_UNCERTAINTY_FLOOR_MM,  # the floor; each page states its own
            "raster_uncertainty_px": RASTER_UNCERTAINTY_PX,
            "scale_agree_rel": SCALE_AGREE_REL,
        },
        "model": {"crops_per_call": MODEL_CROPS_PER_CALL, "crop_max_px": MODEL_CROP_MAX_PX},
        "budgets": {"page_s": PAGE_BUDGET_S},
    }
