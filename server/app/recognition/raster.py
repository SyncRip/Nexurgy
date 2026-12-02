"""Raster front-end of drawing recognition (task 10-29 design §0 "Coordinates" / "Paper scale", §3, §4 ``raster.py``).

:func:`analyze_raster` turns one raster page (a scan or a photo of a drawing) into a :class:`~app.recognition.ir.PageIR`
in paper millimetres. The coordinate chain is stored in ``PageSpec.transforms``:

``image_px → oriented_px`` (EXIF orientation) → ``rectified_px`` (scan: the deskew rotation; photo: the homography of
the detected sheet quad, landscape or portrait as its frame verifies, :func:`rectified`; either then turned upright by
quarter turns, :func:`read_orientation`) → ``paper_mm`` (mm
per pixel, origin at the lower-left corner of the **sheet**, y up). Pixel centres are at integer coordinates in every
pixel space (OpenCV's convention).

Sheet registration (:func:`register`, one verdict per page): the paper is located by what the image shows of it,
never by its pixel count or a DPI tag. The sheet border is the brightness step from the sheet to its surroundings (a
scanner bed, a table; :func:`find_sheet`); the drawing frame is the first long line inward from each side, traced end
to end (:func:`find_frame`). The border gives the sheet's origin and aspect, which is √2 for every A size, so it
names no size; a size is trusted only from evidence that nothing contradicts (contract R1). Paper scale
(``PageSpec.paper_scale``):

- ``paper_size`` — a size is trusted: the stated one (the person's) with the sheet border measured, or the one size
  the frame's insets, measured on the border, identify by themselves (:func:`identify_sheet`; :data:`SHEET_FRAMES_MM`,
  ISO 5457 / GB/T 14689). A frame that identifies another size than the stated one is a ``stated_size_contradicted``
  condition, a scan's DPI tag off the registered sheet a ``dpi_tag_contradicts`` one (a tag contradicts, never
  names). A photo's rectified quad has the aspect it was given, so only a standard frame of its size shows the quad
  is that sheet, whole and flat; that frame is also the landmark the homography was not fitted to, its misfit the
  rectification's residual (:func:`planarity`).
- ``metadata`` — only the DPI tag gives the scale: an assumption, never verified (N10). The origin is still the
  sheet's corner when the border was found, else the image's.
- ``assumed`` — no tag: :data:`DEFAULT_ASSUMED_DPI`.
- ``unknown`` — a photo whose scale is refused (``Registration.refusals``, the page's first warning says why, N11):
  no sheet quad, a mirrored image, a sheet that is not flat (its border or frame lines off a flat sheet beyond
  :data:`PHOTO_MAX_RESIDUAL_MM`: a ``non_planar`` condition over the bent band), an orientation or a planarity the
  page does not show, no standard frame to verify the stated size, or no size at all.

Profile limits met on the page are ``PageIR.conditions`` (the gate acts on them; warnings are for people):
``skew_over_limit``, ``non_planar``, ``stated_size_contradicted``, ``dpi_tag_contradicts``,
``orientation_unverified``, ``resolution_out_of_profile`` and the readers' (:mod:`app.recognition.ocr`), a photo's
``glyph_below_min`` judged in the camera's own pixels (:func:`photo_small_glyphs`). The capture faults are whole-page
conditions too, so no calibration of the scale settles them: ``mirrored`` (a scan's or a photo's image reads only
mirrored), and a photo's ``no_sheet`` and ``planarity_unverified``.

Vision: the page is flattened (background divided out) and binarized. Circles come from a Hough transform verified
and refined on the stroke pixels (round to a fraction of a pixel; ``fit_error_mm``); they and the text are decided
together on one ink accounting (:class:`~app.recognition.ocr.GlyphInk`; :func:`separate_text_and_circles`): a circle
is a glyph only by evidence about itself — a run read on it at its lettering's size, its own loop or tail (an 8, a 6),
a line of letters it sits in at their height — and a reader's "OO" on two holes is line art. The text's glyph ink
(never a reader's box) is masked; filled arrowheads — tapers narrowing linearly to a tip where their sub-pixel flanks
meet, found above the thin line width they sit on — become :class:`Arrow` (other filled blobs :class:`FilledP`);
straight lines come from LSD, grouped by stroke centre and width class into lines whose centre line is refitted on
the pixels, joined across gaps that are inked (junctions) and kept apart at real gaps; regular gap patterns become
dashed / centre lines (``dash``); a line is verified straight by its fitted bow, never by its pixel length; arcs are
fitted by RANSAC on the edge chains left over (round, covered by their stroke along their span) and extended along
their stroke. Where the geometry says exactly where a line ends (tangent into an arc, into an arrowhead's tip) the
line is ended there.
Large pages are processed in tiles (:data:`TILE_PX`, :data:`TILE_OVERLAP_PX`): lines are merged, circles verified
and arrows / arcs deduplicated on the whole page, so a feature on a seam comes out once (A12). Working memory is a
few full-page 8-bit images; the page is refused above :data:`MAX_RASTER_PIXELS`.

Pure library: no ORM / DB / service / provider imports. The OCR engine is passed in (:mod:`app.recognition.ocr`).
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

import cv2
import numpy as np

from .ir import (
    ArcP,
    Arrow,
    FilledP,
    ImageInfo,
    P2,
    PageCondition,
    PageIR,
    PageSpec,
    PaperScale,
    PaperScaleStatus,
    Seg,
    Transform,
    affine,
    inverse3,
    make_transform,
    matmul,
)
from .ocr import (MIN_TEXT_PX, SMALL_MARK, WORD_SPACE, GlyphInk, OcrCondition, OcrEngine, OcrResult, OcrRun, Tile,
                  cap_height, coalesce_conditions, conditions_in_mm, connected, encode_png, glyph_ink, glyph_ring,
                  in_words, ink_extent, text_run, tile_grid)
from .profile import (
    DEFAULT_ASSUMED_DPI,
    FRAME_INSET_TOL_REL,
    GLYPH_MAX_MM,
    ISO_A_MM,
    MAX_RASTER_PIXELS,
    PAPER_SIZE_AGREE_REL,
    PHOTO_MAX_RESIDUAL_MM,
    PHOTO_MIN_GLYPH_PX,
    RASTER_UNCERTAINTY_PX,
    SCAN_DPI_RANGE,
    SCAN_MAX_SKEW_DEG,
    SCAN_MIN_GLYPH_PX,
    SHEET_FRAMES_MM,
    TILE_OVERLAP_PX,
    TILE_PX,
    VECTOR_RENDER_DPI,
    match_iso,
)

RASTER_VERSION = "dr-raster/5"

ISO_A_ASPECT = math.sqrt(2.0)

# Vision tuning (pixels unless named _MM).
_BG_KERNEL_MM = 2.6  # background estimate: wider than any ink feature (filled arrowheads included)
_MIN_CIRCLE_MM = 0.4
_CIRCLE_SUPPORT = 0.8  # full circle: stroke found on this share of the circumference
# a drawn circle is round to a fraction of a pixel (measured ≤ 1 % of r on scans and photos); glyphs of a font
# (O, 0, 6, 9) are 5 % out or worse
_ROUND_PX, _ROUND_REL = 0.5, 0.02
_DASH_GAP_MAX_MM = 3.0
_DASH_MAX_MM = 30.0
_DOT_MAX_MM = 1.0  # a centre line's dot (ISO 128: about half the line width; generous)
_ARROW_MAX_MM = 10.0  # an arrowhead's length at most (ISO 129: about 2.5–5 mm on drawing lines)
_MIN_ARC_SPAN_DEG = 25.0

Mode = Literal["scan", "photo"]


class RasterError(ValueError):
    """A page that cannot be analysed: ``code`` is the page error (``page_too_large``, ``image_unreadable``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# pixels in, orientation
# --------------------------------------------------------------------------- #


def to_gray(image: Any) -> np.ndarray:
    """8-bit grayscale of a PIL image or a numpy array (gray, RGB or RGBA; transparency composited on white)."""
    if not isinstance(image, np.ndarray) and hasattr(image, "convert"):
        alpha = image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info
        image = np.asarray(image.convert("RGBA" if alpha else "L"))
    a = np.asarray(image)
    if a.dtype == np.uint16:
        a = (a >> 8).astype(np.uint8)
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or a.size == 0 or (a.ndim == 3 and a.shape[2] not in (1, 3, 4)):
        raise RasterError("image_unreadable", f"unsupported pixel array {a.dtype} {a.shape}")
    if a.ndim == 2:
        return a
    if a.shape[2] == 1:
        return np.ascontiguousarray(a[..., 0])
    gray = cv2.cvtColor(np.ascontiguousarray(a[..., :3]), cv2.COLOR_RGB2GRAY)
    if a.shape[2] == 3:
        return gray
    al = a[..., 3].astype(np.uint16)  # transparent → paper white
    return ((gray * al + 255 * (255 - al) + 127) // 255).astype(np.uint8)


def exif_matrix(orientation: int, w: int, h: int) -> list[float]:
    """stored image px → displayed (oriented) px for an EXIF orientation (1–8), pixel centres at integers."""
    return {
        1: affine(1, 0, 0, 0, 1, 0),
        2: affine(-1, 0, w - 1, 0, 1, 0),
        3: affine(-1, 0, w - 1, 0, -1, h - 1),
        4: affine(1, 0, 0, 0, -1, h - 1),
        5: affine(0, 1, 0, 1, 0, 0),
        6: affine(0, -1, h - 1, 1, 0, 0),
        7: affine(0, -1, h - 1, -1, 0, w - 1),
        8: affine(0, 1, 0, -1, 0, w - 1),
    }[orientation]


def orient(gray: np.ndarray, orientation: int) -> np.ndarray:
    """The stored pixels turned the way EXIF says they are displayed (same mapping as :func:`exif_matrix`)."""
    op = {
        1: lambda a: a, 2: np.fliplr, 3: lambda a: np.rot90(a, 2), 4: np.flipud, 5: lambda a: a.T,
        6: lambda a: np.rot90(a, -1), 7: lambda a: np.fliplr(np.rot90(a, 1)), 8: lambda a: np.rot90(a, 1),
    }[orientation]
    return np.ascontiguousarray(op(gray))


# --------------------------------------------------------------------------- #
# small fits and sampling
# --------------------------------------------------------------------------- #


def fit_line(pts: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Total-least-squares line: (a point, unit direction, signed residuals)."""
    c = pts.mean(axis=0)
    _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
    return c, vt[0], (pts - c) @ vt[1]


def fit_line_robust(pts: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """TLS line refitted twice without points beyond 3 robust sigmas (at least 1 px)."""
    keep = np.ones(len(pts), bool)
    c, u, res = fit_line(pts)
    for _ in range(2):
        r = np.abs(res)
        sigma = 1.4826 * float(np.median(r)) if len(r) else 0.0
        keep = r <= max(3.0 * sigma, 1.0)
        if keep.sum() < 2:
            break
        c, u, _ = fit_line(pts[keep])
        res = (pts - c) @ np.array([-u[1], u[0]])
    return c, u, res


def fit_circle(pts: np.ndarray) -> tuple[float, float, float, np.ndarray]:
    """Geometric least-squares circle (algebraic start, Gauss-Newton): (cx, cy, r, radial residuals)."""
    m = pts.mean(axis=0)
    x, y = pts[:, 0] - m[0], pts[:, 1] - m[1]
    a = np.c_[x, y, np.ones_like(x)]
    d, e, f = np.linalg.lstsq(a, -(x * x + y * y), rcond=None)[0]
    cx, cy = -d / 2, -e / 2
    r = math.sqrt(max(cx * cx + cy * cy - f, 1e-12))
    for _ in range(20):
        dx, dy = x - cx, y - cy
        dist = np.maximum(np.hypot(dx, dy), 1e-12)
        res = dist - r
        jac = np.c_[-dx / dist, -dy / dist, -np.ones_like(dist)]
        step = np.linalg.lstsq(jac, -res, rcond=None)[0]
        cx, cy, r = cx + step[0], cy + step[1], r + step[2]
        if float(np.abs(step).max()) < 1e-7:
            break
    res = np.hypot(x - cx, y - cy) - r
    return float(cx + m[0]), float(cy + m[1]), float(abs(r)), res


def sample(img: np.ndarray, xs: np.ndarray, ys: np.ndarray, outside: int = 255) -> np.ndarray:
    """Bilinear samples of an 8-bit image at float positions (``outside`` beyond the image)."""
    mx, my = xs.astype(np.float32), ys.astype(np.float32)
    return cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                     borderValue=outside).astype(np.float32)


def _ink_runs(dark: np.ndarray, centre: int) -> tuple[int, int] | None:
    """The inked run (True stretch) of a 1-D profile nearest to index ``centre``."""
    idx = np.flatnonzero(dark)
    if not len(idx):
        return None
    k = int(idx[np.argmin(np.abs(idx - centre))])
    lo = hi = k
    while lo > 0 and dark[lo - 1]:
        lo -= 1
    while hi < len(dark) - 1 and dark[hi + 1]:
        hi += 1
    return lo, hi


# --------------------------------------------------------------------------- #
# rectification
# --------------------------------------------------------------------------- #

Box4 = tuple[float, float, float, float]  # x0, y0, x1, y1 in rectified px (pixel centres at integers, y down)


@dataclass
class Rectified:
    image: np.ndarray
    m: list[float]  # oriented px → rectified px
    residual_px: float  # in rectified px
    #: the sheet's edges in rectified px (photo: the rectified quad; scan: the levelled border, None when not visible)
    sheet: Box4 | None
    note: str = ""
    refusals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conditions: list[PageCondition] = field(default_factory=list)
    #: photo: the sheet border's points in rectified px, one array per side (planarity evidence, :func:`planarity`)
    border: list[np.ndarray] = field(default_factory=list)


def _shrink(gray: np.ndarray, long_side: int) -> tuple[np.ndarray, float]:
    """A reduced copy for coarse, global measurements (skew, sheet outline), never for reading; and its factor."""
    h, w = gray.shape
    f = min(1.0, long_side / max(h, w))
    if f == 1.0:
        return gray, f
    return cv2.resize(gray, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA), f


def estimate_skew(gray: np.ndarray) -> tuple[float, float, int] | None:
    """The page's turn read from the drawing's straight lines: the dominant line angle (deg, image y down; positive =
    clockwise as seen; folded modulo 90°, so horizontal and vertical lines agree), its standard error and the number
    of lines at it. The page's axes are the dominant mode within ±(:data:`SCAN_MAX_SKEW_DEG` + 0.5°): lines beyond it
    are the drawing's content as much as a page turned beyond the profile (a section hatched at 45°), so the content
    never measures such a turn (the sheet's own edges do, :func:`rectify_scan`). None without enough straight lines
    in that window."""
    small, _ = _shrink(gray, 2048)
    segs = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(small)[0]
    if segs is None:
        return None
    s = segs[:, 0, :].astype(np.float64)
    length = np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1])
    ang = (np.degrees(np.arctan2(s[:, 3] - s[:, 1], s[:, 2] - s[:, 0])) + 45.0) % 90.0 - 45.0
    keep = length >= 40
    ang, length = ang[keep], length[keep]
    sel = np.abs(ang) <= SCAN_MAX_SKEW_DEG + 0.5
    if length[sel].sum() < 200 or sel.sum() < 3:
        return None
    bins = np.arange(-45.0, 45.0001, 0.1)
    peak = bins[int(np.argmax(np.histogram(ang[sel], bins=bins, weights=length[sel])[0]))] + 0.05
    near = sel & (np.abs(ang - peak) <= 0.3)
    wts = length[near]
    a = float(np.average(ang[near], weights=wts))
    var = float(np.average((ang[near] - a) ** 2, weights=wts))
    n_eff = float(wts.sum() ** 2 / (wts ** 2).sum())
    return a, math.sqrt(var / max(n_eff, 1.0)), int(near.sum())


def rotate(gray: np.ndarray, deg: float) -> tuple[np.ndarray, list[float]]:
    """The image turned ``deg`` counter-clockwise as seen (a clockwise skew of ``deg`` levelled), the canvas grown so
    no corner is cut (filled with paper white); and the 3×3 map from its pixels to the turned ones."""
    h, w = gray.shape
    centre = ((w - 1) / 2.0, (h - 1) / 2.0)
    m = cv2.getRotationMatrix2D(centre, deg, 1.0)
    c, s = abs(math.cos(math.radians(deg))), abs(math.sin(math.radians(deg)))
    nw, nh = math.ceil(w * c + h * s), math.ceil(h * c + w * s)
    m[0, 2] += (nw - 1) / 2.0 - centre[0]
    m[1, 2] += (nh - 1) / 2.0 - centre[1]
    out = cv2.warpAffine(gray, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    return out, [*m[0].tolist(), *m[1].tolist(), 0.0, 0.0, 1.0]


def _edge_angle(corners: np.ndarray) -> float:
    """The rotation (deg, clockwise as seen) of a quad's sides from upright, length-weighted over the four sides."""
    tl, tr, br, bl = corners
    angs, wts = [], []
    for p, q, vertical in ((tl, tr, False), (bl, br, False), (tl, bl, True), (tr, br, True)):
        dx, dy = q - p
        angs.append(math.degrees(math.atan2(-dx, dy) if vertical else math.atan2(dy, dx)))
        wts.append(math.hypot(dx, dy))
    return float(np.average(angs, weights=wts))


def rectify_scan(gray: np.ndarray) -> Rectified:
    """Level a scan and locate its sheet on the scanner bed. The page's turn is measured on the sheet's own edges when
    its border is visible — the paper's axes, whatever the drawing holds — else on the drawing's straight lines
    (:func:`estimate_skew`). A turn beyond :data:`SCAN_MAX_SKEW_DEG` is a whole-page ``skew_over_limit`` condition
    (the page is outside the scan profile); a measured turn is levelled all the same, so the draft and the sheet's
    registration are not skewed. Residual = the angle's standard error over half the page diagonal, or — with a
    sheet border — the largest distance of the levelled sheet's corners from its axis-aligned box."""
    h, w = gray.shape
    warnings: list[str] = []
    conditions: list[PageCondition] = []
    found = find_sheet(gray)
    corners = None if isinstance(found, str) else found[0]
    est = None
    if corners is None:
        warnings.append(f"scan_no_sheet_border: {found}; paper coordinates start at the image corner")
        est = estimate_skew(gray)
    if corners is not None:
        a, residual, how = _edge_angle(corners), 0.0, "the sheet's edges"
    elif est is not None:
        a, se, n = est
        residual, how = math.radians(se) * math.hypot(w, h) / 2, f"{n} straight lines, ± {se:.3f}°"
    else:
        a, residual, how = 0.0, 0.0, ""
        warnings.append(f"deskew: no sheet border and too few straight lines within {SCAN_MAX_SKEW_DEG:g}° of the "
                        "page's axes to measure the skew; not rotated")
    if abs(a) > SCAN_MAX_SKEW_DEG:
        conditions.append(PageCondition(code="skew_over_limit", detail=(
            f"the page is turned {a:.1f}° (measured on {how}), beyond the scan profile ({SCAN_MAX_SKEW_DEG:g}°); "
            "levelled for the draft")))
    if abs(a) < 0.02:
        out, m = gray, affine(1, 0, 0, 0, 1, 0)
        note = f"deskew: {a:.3f}° ({how or 'not measured'}) below 0.02°; not rotated"
    else:
        out, m = rotate(gray, a)
        note = f"deskew {a:.3f}° ({how})"
    sheet = None
    if corners is not None:
        q = np.c_[corners, np.ones(4)] @ np.array(m).reshape(3, 3).T
        tl, tr, br, bl = q[:, :2]
        sheet = ((tl[0] + bl[0]) / 2, (tl[1] + tr[1]) / 2, (tr[0] + br[0]) / 2, (bl[1] + br[1]) / 2)
        box = np.array([(sheet[0], sheet[1]), (sheet[2], sheet[1]), (sheet[2], sheet[3]), (sheet[0], sheet[3])])
        residual = max(residual, float(np.abs(q[:, :2] - box).max()))
        note += f"; sheet border found ({sheet[2] - sheet[0]:.1f} × {sheet[3] - sheet[1]:.1f} px)"
    return Rectified(out, m, residual, sheet, note=note, warnings=warnings, conditions=conditions)


def _order_corners(q: np.ndarray) -> np.ndarray:
    """TL, TR, BR, BL."""
    s, d = q.sum(axis=1), q[:, 1] - q[:, 0]
    return np.array([q[np.argmin(s)], q[np.argmin(d)], q[np.argmax(s)], q[np.argmax(d)]], dtype=np.float64)


#: A sheet border needs this much brightness step from the sheet to its surroundings (8-bit levels, smoothed).
_MIN_SHEET_CONTRAST = 8.0
#: The widest line a drawing carries (mm; ISO 128-20's 1.4 mm; ISO 5457 frames and centring marks are at least
#: 0.7 mm, GB/T 14689 ones a thick line of at least 0.5 mm). A dark stretch no wider is a line on the sheet, not the
#: bed beyond it (:func:`find_sheet`); a traced line's gap no longer is where another line joins or crosses it, not a
#: kink (:func:`planarity`).
_LINE_MAX_MM = 1.4


def _levels(blur: np.ndarray) -> tuple[float, float]:
    """(surroundings, sheet) brightness: medians of the image's outer 2 % band and of its central half."""
    h, w = blur.shape
    b = max(2, round(0.02 * min(h, w)))
    band = np.concatenate([blur[:b].ravel(), blur[-b:].ravel(), blur[:, :b].ravel(), blur[:, -b:].ravel()])
    return float(np.median(band)), float(np.median(blur[h // 4:3 * h // 4, w // 4:3 * w // 4]))


def find_sheet(gray: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]] | str:
    """The sheet quad (corners TL, TR, BR, BL from straight-line fits of the four borders) and the sub-pixel border
    points of each side, sampled into its corners — or the reason none was found. The sheet must be brighter than
    what surrounds it (a photo's table, a scanner's bed) and its four borders visible; the step between the two is
    measured, not assumed. One rule tells a line drawn on the sheet from the bed beyond it: a dark stretch no wider
    than :data:`_LINE_MAX_MM` at the most pixels per mm the image can hold (the sheet lies whole in it and is an A4 at
    least) is a line. So the sheet is the largest bright region with such lines bridged (centring marks run from the
    trimmed edge into the frame and would cut its margin into pieces), and along each side its border is where the
    innermost wider dark stretch begins (past the frame line and the marks; before a lighter feature of the bed, a lid
    edge or a glass strip, that a wider gap parts from the sheet)."""
    small, f = _shrink(gray, 1000)
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    around, paper = _levels(blur)
    contrast = paper - around
    if contrast < _MIN_SHEET_CONTRAST:
        return "the sheet is not brighter than its surroundings (it fills the image, or lies on a white ground)"
    bright = ((blur > (around + paper) / 2) * 255).astype(np.uint8)
    line_px = _LINE_MAX_MM * math.hypot(*small.shape) / min(max(v) for v in ISO_A_MM.values())
    k = 2 * math.floor((line_px + 1) / 2) + 1  # the smallest odd width above the line's
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    contours, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return "no bright sheet region against the background"
    big = max(contours, key=cv2.contourArea)
    if cv2.contourArea(big) < 0.15 * small.shape[0] * small.shape[1]:
        return "no sheet: the brightest region covers under 15 % of the image"
    hull = cv2.convexHull(big)
    quad = None
    for eps in (0.01, 0.02, 0.03, 0.05):
        approx = cv2.approxPolyDP(hull, eps * cv2.arcLength(hull, True), True)
        if len(approx) == 4:
            quad = approx[:, 0, :].astype(np.float64) / f
            break
    if quad is None:
        return "the sheet outline is not a quadrilateral"
    quad = _order_corners(quad)
    centroid = quad.mean(axis=0)
    sides: list[np.ndarray] = []
    lines = []
    for i in range(4):
        p, q = quad[i], quad[(i + 1) % 4]
        length = float(np.linalg.norm(q - p))
        u = (q - p) / length
        n = np.array([-u[1], u[0]])
        if np.dot(n, (p + q) / 2 - centroid) < 0:
            n = -n  # outward
        # the band searched: the coarse outline's error, or a border bowed by up to 2 % of its length (a curled sheet
        # must be found to be judged); sampled into the corners, where an edge curl lifts the sheet
        margin = max(3.0 / f + 6.0, 0.02 * length)
        offs = np.arange(-margin, margin + 0.25, 0.5)
        ts = np.linspace(0.03, 0.97, int(np.clip(length / 6, 24, 600)))
        base = p + np.outer(ts, q - p)
        xs = base[:, 0:1] + np.outer(np.ones(len(ts)), offs) * n[0]
        ys = base[:, 1:2] + np.outer(np.ones(len(ts)), offs) * n[1]
        # neighbouring profiles averaged: a faint border (a white sheet on a light scanner bed) under pixel noise
        prof = cv2.blur(sample(gray, xs, ys), (3, 7))
        grad = np.diff(prof, axis=1)  # outward: sheet (bright) → surroundings (darker) is negative
        drop = prof.max(axis=1) - prof.min(axis=1)
        beyond = (xs < -0.5) | (ys < -0.5) | (xs > gray.shape[1] - 0.5) | (ys > gray.shape[0] - 0.5)
        pts = []
        for j in range(len(ts)):
            if drop[j] < 0.5 * contrast:
                continue
            # the border is where the innermost dark stretch that is no line drawn on the sheet begins: darker than the
            # profile's mid level for wider than the widest line, or on to the band's end or the image's edge; at the
            # steepest descent into it (an ink line is sharper and darker than the sheet's edge: never a rival)
            dark = (prof[j] < (prof[j].max() + prof[j].min()) / 2) & ~beyond[j]
            cut = [0, *(np.flatnonzero(np.diff(dark.astype(np.int8))) + 1).tolist(), len(dark)]  # stretches [a, b)
            i0 = next((i for i in range(1, len(cut) - 1) if dark[cut[i]] and (
                cut[i + 1] == len(dark) or beyond[j, cut[i + 1]] or 0.5 * (cut[i + 1] - cut[i]) > line_px / f)), None)
            if i0 is None:
                continue
            lo, hi = max(cut[i0 - 1], cut[i0] - 8), min(cut[i0] + 4, grad.shape[1])  # the step: within a few px
            kk = lo + int(np.argmin(grad[j, lo:hi]))
            if kk == 0 or kk >= grad.shape[1] - 1:
                continue
            g0, g1, g2 = grad[j, kk - 1], grad[j, kk], grad[j, kk + 1]
            den = g0 - 2 * g1 + g2
            delta = 0.5 * (g0 - g2) / den if abs(den) > 1e-9 else 0.0
            off = offs[kk] + 0.25 + float(np.clip(delta, -0.5, 0.5)) * 0.5
            pts.append((ts[j], *(base[j] + off * n)))
        if len(pts) < 0.6 * len(ts):
            return f"sheet border {('top', 'right', 'bottom', 'left')[i]} is not visible along its length"
        arr = np.array(pts)
        # the side's line from its middle, away from the corners a curl lifts; every point is planarity evidence
        c, d, _ = fit_line_robust(arr[(arr[:, 0] >= 0.08) & (arr[:, 0] <= 0.92), 1:])
        sides.append(arr[:, 1:])
        lines.append((c, d))
    corners = []
    for i in range(4):
        (c1, d1), (c2, d2) = lines[i - 1], lines[i]
        t = np.linalg.solve(np.c_[d1, -d2], c2 - c1)
        corners.append(c1 + t[0] * d1)
    return np.array(corners), sides


def estimate_aspect(corners: np.ndarray, w: int, h: int) -> tuple[float, str]:
    """Physical width / height of a rectangle seen in perspective (Zhang & He, whiteboard rectification): focal length
    from the two vanishing points, principal point at the image centre, square pixels. When the focal length is not
    identifiable (sides parallel in the image) a typical phone focal length (0.6 × diagonal) is assumed. Only as good
    as that camera model: a cropped photo (principal point off centre) or a re-projected image breaks it, so it only
    decides whether the quad lies landscape or portrait (:func:`_landscape`); it never verifies a sheet (every A size
    has the same √2)."""
    tl, tr, br, bl = corners
    u0, v0 = (w - 1) / 2.0, (h - 1) / 2.0
    m1, m2, m3, m4 = (np.array([p[0], p[1], 1.0]) for p in (tl, tr, bl, br))
    k2 = np.dot(np.cross(m1, m4), m3) / np.dot(np.cross(m2, m4), m3)
    k3 = np.dot(np.cross(m1, m4), m2) / np.dot(np.cross(m3, m4), m2)
    n2, n3 = k2 * m2 - m1, k3 * m3 - m1
    diag = math.hypot(w, h)
    focal, how = 0.6 * diag, "focal assumed"
    den = n2[2] * n3[2]
    if abs(den) > 1e-12:
        f2 = -((n2[0] * n3[0] - (n2[0] * n3[2] + n2[2] * n3[0]) * u0 + n2[2] * n3[2] * u0 * u0)
               + (n2[1] * n3[1] - (n2[1] * n3[2] + n2[2] * n3[1]) * v0 + n2[2] * n3[2] * v0 * v0)) / den
        if f2 > 0 and 0.2 * diag <= math.sqrt(f2) <= 20 * diag:
            focal, how = math.sqrt(f2), "focal from vanishing points"
    a_inv = np.linalg.inv(np.array([[focal, 0, u0], [0, focal, v0], [0, 0, 1.0]]))
    b = a_inv.T @ a_inv
    return float(math.sqrt((n2 @ b @ n2) / (n3 @ b @ n3))), f"{how} ({focal:.0f} px)"


def _landscape(corners: np.ndarray, camera_aspect: float) -> bool:
    """The first guess at whether the photographed sheet lies landscape; the page's frame then verifies it
    (:func:`rectified`). The camera model measures the physical aspect, which the image's side lengths do not (a sheet
    seen at a steep angle is foreshortened past √2), but only where it is well conditioned: an aspect within 2^±¼ of
    an A sheet's (√2 either way) is a measurement; anything else (near-parallel sides leave the focal length
    ill-conditioned: a landscape sheet seen at a steep pure pitch reads 0.12) leaves the guess to the side lengths."""
    if abs(abs(math.log(camera_aspect)) - math.log(ISO_A_ASPECT)) <= math.log(2.0) / 4:
        return camera_aspect > 1.0
    tl, tr, br, bl = corners
    return bool(np.linalg.norm(tr - tl) + np.linalg.norm(br - bl) >= np.linalg.norm(bl - tl) + np.linalg.norm(br - tr))


def rectify_photo(gray: np.ndarray, sheet_size: str | None, landscape: bool | None = None) -> Rectified:
    """Detect the sheet quad and map it to an upright rectangle of the stated sheet's aspect (an A sheet's √2 when none
    is stated: the hypothesis :func:`register` verifies), landscape or portrait as given (``landscape``: the
    hypothesis the frame verified) or as first guessed (:func:`_landscape`); keep the border's points in the rectangle
    (how straight the sheet lies, :func:`planarity`)."""
    h, w = gray.shape
    found = find_sheet(gray)
    if isinstance(found, str):
        return Rectified(gray, affine(1, 0, 0, 0, 1, 0), 0.0, None, note="photo: no sheet found; not rectified",
                         refusals=[f"photo_no_sheet: {found}"],
                         conditions=[PageCondition(code="no_sheet", detail=f"no sheet in the photo: {found}"[:200])])
    corners, sides = found
    camera = estimate_aspect(corners, w, h)
    if landscape is None:
        landscape = _landscape(corners, camera[0])
    tl, tr, br, bl = corners
    if sheet_size is not None:
        sw, sh = ISO_A_MM[sheet_size]
        aspect = sh / sw if landscape else sw / sh
    else:
        aspect = ISO_A_ASPECT if landscape else 1 / ISO_A_ASPECT
    k = max(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)) / aspect,
            max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    if k * k * aspect > MAX_RASTER_PIXELS:
        k = math.sqrt(MAX_RASTER_PIXELS / aspect)
    rw, rh = max(2, round(k * aspect)), max(2, round(k))
    dst = np.array([(-0.5, -0.5), (rw - 0.5, -0.5), (rw - 0.5, rh - 0.5), (-0.5, rh - 0.5)], dtype=np.float64)
    hom, _ = cv2.findHomography(corners, dst, 0)
    out = cv2.warpPerspective(gray, hom, (rw, rh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                              borderValue=255)
    border = [cv2.perspectiveTransform(pts.reshape(-1, 1, 2), hom)[:, 0, :] for pts in sides]
    return Rectified(out, hom.reshape(-1).tolist(), 0.0, (-0.5, -0.5, rw - 0.5, rh - 0.5), border=border,
                     note=f"photo homography to aspect {rw / rh:.4f}; camera model {camera[0]:.4f} ({camera[1]})")


# --------------------------------------------------------------------------- #
# orientation
# --------------------------------------------------------------------------- #

#: Text reads in a direction when it reads at least this many times better (characters read with confidence) than in
#: the directions it is weighed against, and at least :data:`MIN_LEGIBLE_CHARS`.
ORIENTATION_RATIO = 2.0
MIN_LEGIBLE_CHARS = 6
#: The page's text is read for its orientation in windows of this size (px), the most text first, at most
#: :data:`ORIENTATION_MAX_WINDOWS` of them.
ORIENTATION_WINDOW_PX = 1024
ORIENTATION_MAX_WINDOWS = 12
#: The eight ways a page can lie, as the reading of it that undoes them: ``(turn, mirrored)``, :func:`_variant`.
_VARIANTS = [(k, m) for m in (False, True) for k in range(4)]


@dataclass
class Orientation:
    """Which way up the page is (contract R2): ``turn`` quarter turns counter-clockwise bring it upright, ``mirrored``
    when it reads only mirrored; ``verified`` False when the evidence does not decide (``note`` says why)."""

    turn: int
    mirrored: bool
    verified: bool
    note: str


def _variant(img: np.ndarray, turn: int, mirrored: bool) -> np.ndarray:
    out = np.rot90(img, turn)
    return np.ascontiguousarray(np.fliplr(out) if mirrored else out)


def _rules(edge: np.ndarray) -> int:
    """The separate ruled lines crossing one edge of a corner square (its inked runs)."""
    on = np.r_[0, (edge > 0).astype(np.int8), 0]
    return int((np.diff(on) == 1).sum())


def title_block_turn(norm: np.ndarray, thr: int, frame: Frame | None) -> int | None:
    """The quarter turns (counter-clockwise) that bring the title block to its standard corner, the frame's bottom
    right (ISO 7200), or None when no corner clearly holds one. A title block is a ruled table against the frame:
    in a corner's square (0.3 × the frame's short side), rules end on both frame lines, at least two on one of them
    (its rows or its columns, as the page lies) — a part's outline inside the frame meets neither. Of
    the corners that hold such a table, the one with :data:`ORIENTATION_RATIO` × the ruled ink of any other is its
    corner."""
    if frame is None:
        return None
    left, top, right, bottom = frame.box
    a = 0.3 * min(right - left, bottom - top)
    ink = (norm < thr).astype(np.uint8)
    k = max(3, int(a / 10))  # a ruled line: longer than a glyph's stroke (a cell divider spans one row: ~8 mm)
    across =cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, k), np.uint8))
    down = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((k, 1), np.uint8))
    e = max(2, int(0.02 * a))  # the square's edge band along the frame line (the frame's own line lies outside it)
    held = []
    for cx, cy, sx, sy in ((right, bottom, -1, -1), (right, top, -1, 1), (left, top, 1, 1), (left, bottom, 1, -1)):
        (x0, x1), (y0, y1) = sorted((cx + sx * 0.02 * a, cx + sx * a)), sorted((cy + sy * 0.02 * a, cy + sy * a))
        box = (slice(max(0, int(y0)), max(0, int(y1))), slice(max(0, int(x0)), max(0, int(x1))))
        h, v = across[box], down[box]
        if h.size == 0:
            held.append(0)
            continue
        meets_side = _rules((h[:, :e] if sx > 0 else h[:, -e:]).max(axis=1))
        meets_base = _rules((v[:e] if sy > 0 else v[-e:]).max(axis=0))
        table = min(meets_side, meets_base) >= 1 and max(meets_side, meets_base) >= 2  # in any quarter turn
        held.append(int(h.sum() + v.sum()) if table else 0)
    i = int(np.argmax(held))
    if held[i] == 0 or held[i] <= ORIENTATION_RATIO * max(v for j, v in enumerate(held) if j != i):
        return None  # no table against the frame, or not clearly one corner's
    return -i % 4  # bottom right, top right, top left, bottom left: 0, 3, 2, 1 quarter turns


def _text_windows(norm: np.ndarray, thr: int) -> list[Tile]:
    """The page cut into windows of :data:`ORIENTATION_WINDOW_PX`, those holding the most glyph-sized ink components
    (MIN_TEXT_PX to a quarter of the window: text) first: only the order the page is read in for its orientation,
    never the verdict."""
    h, w = norm.shape
    _, _, stats, centres = cv2.connectedComponentsWithStats((norm < thr).astype(np.uint8), connectivity=8)
    size = np.maximum(stats[1:, cv2.CC_STAT_WIDTH], stats[1:, cv2.CC_STAT_HEIGHT])
    c = centres[1:][(size >= MIN_TEXT_PX) & (size <= ORIENTATION_WINDOW_PX // 4)]
    held = [(int(((c[:, 0] >= t.x0) & (c[:, 0] < t.x1) & (c[:, 1] >= t.y0) & (c[:, 1] < t.y1)).sum()), t)
            for t in tile_grid(w, h, ORIENTATION_WINDOW_PX, 0)]
    return [t for _, t in sorted(held, key=lambda p: -p[0])]


def _upward(h: tuple[int, bool]) -> tuple[int, bool]:
    """The reading that makes a page's upward text (ISO 129 aligned: read from the bottom) read, when ``h`` makes its
    horizontal text read: a further quarter turn clockwise, or anticlockwise for a mirror image."""
    k, m = h
    return ((k + 1) % 4, True) if m else ((k + 3) % 4, False)


def _upward_of(v: tuple[int, bool]) -> tuple[int, bool]:
    """The reading of a page whose upward text reads at ``v`` (the inverse of :func:`_upward`)."""
    k, m = v
    return ((k + 3) % 4, True) if m else ((k + 1) % 4, False)


def _title_turn(km: tuple[int, bool]) -> int:
    """Where the reading ``km`` puts the title block, as :func:`title_block_turn` names corners: a mirror image shows
    it in the neighbouring corner (bottom left for a plain mirror image)."""
    k, m = km
    return (k + 1) % 4 if m else k


def _turned(km: tuple[int, bool]) -> str:
    return f"turned {90 * km[0]}°" + (" and mirrored" if km[1] else "")


def read_orientation(norm: np.ndarray, thr: int, ocr: OcrEngine, *, title_turn: int | None, tile_px: int,
                     overlap_px: int) -> Orientation:
    """The page's orientation (DR-A07 step 1, 识别方向) from two independent pieces of evidence (contract R2).

    The text's reading direction: the reader's legibility of the page in each of its eight readings (four quarter
    turns, each mirrored too: a phone, a film scanned from the back or software may store a mirror image). Text reads
    with confidence only right way up, but an upright drawing reads in two directions — horizontal, and upward
    (:func:`_upward`) — never upside down or downward. So the reading that reads best (``b``) is either the page's
    horizontal text or its upward text (:func:`_upward_of`: then that reading's turn is the page's); ``b`` must read
    :data:`ORIENTATION_RATIO` × better than every reading neither allows. The page is read window by window, the most
    text first (:func:`_text_windows`), until that holds.

    The title block's corner (``title_turn``, :func:`title_block_turn`) is the other piece. When it lies where one
    of the two readings puts it (:func:`_title_turn`), it tells them apart. Otherwise the text must: each further
    window reads only ``b``, the two readings that tell its horizontal from its upward text, and ``b`` turned half
    round — what the reader makes of the page's own text upside down (symmetric digits and capitals) is the noise a
    second direction must rise above — until one of the two reads :data:`ORIENTATION_RATIO` × the other and the
    noise, or :data:`ORIENTATION_MAX_WINDOWS` are read. Text that reads in no second direction above the noise is the
    page's horizontal text (every title block reads so); a second direction that does not decide leaves the page
    unverified, and so does a title block in another corner. Without decisive text the title block turns the page,
    unverified (it cannot tell a mirror image). With neither the page is unverified — never assumed upright. A
    mirror image is never flipped silently (``mirrored``)."""
    read = dict.fromkeys(_VARIANTS, 0.0)
    ask, b = _VARIANTS, None
    text, why = None, f"under {MIN_LEGIBLE_CHARS} legible characters in any orientation"
    for t in _text_windows(norm, thr)[:ORIENTATION_MAX_WINDOWS]:
        crop = norm[t.y0:t.y1, t.x0:t.x1]
        got = [ocr.legibility(_variant(crop, *km), tile_px=tile_px, overlap_px=overlap_px) for km in ask]
        if any(v is None for v in got):
            why = "no text reader to read the page's orientation"
            break
        for km, v in zip(ask, got, strict=True):
            read[km] += v or 0.0
        if b is None:
            best = max(read, key=lambda km: (read[km], km == (0, False)))
            rest = max(v for km, v in read.items() if km not in (best, _upward(best), _upward_of(best)))
            if read[best] < max(MIN_LEGIBLE_CHARS, ORIENTATION_RATIO * rest):
                if read[best] >= MIN_LEGIBLE_CHARS:
                    why = (f"no orientation reads clearly best ({read[best]:.0f} characters {_turned(best)}, "
                           f"{rest:.0f} in an orientation no upright page reads)")
                continue
            b, ask = best, [_upward(best), _upward_of(best), ((best[0] + 2) % 4, best[1]), best]
            told = next((km for km in (b, _upward_of(b)) if _title_turn(km) == title_turn), None)
            if told is not None:
                return Orientation(*told, True, f"the text reads {read[b]:.0f} characters {_turned(b)} vs "
                                   f"{rest:.0f} in any orientation no upright page reads; the title block's corner "
                                   f"tells its horizontal from its upward text: {_turned(told)}")
        up, side, noise, _ = (read[km] for km in ask)
        if side >= max(MIN_LEGIBLE_CHARS, ORIENTATION_RATIO * max(up, noise)):
            text = Orientation(*_upward_of(b), True, f"the text reads {side:.0f} characters {_turned(_upward_of(b))} "
                               f"and {read[b]:.0f} upward ({up:.0f} the other way, {noise:.0f} upside down)")
            break
        if up >= max(MIN_LEGIBLE_CHARS, ORIENTATION_RATIO * max(side, noise)):
            text = Orientation(*b, True, f"the text reads {read[b]:.0f} characters {_turned(b)} and {up:.0f} upward "
                               f"({side:.0f} the other way, {noise:.0f} upside down)")
            break
    if text is None and b is not None:
        up, side, noise, _ = (read[km] for km in ask)
        if max(up, side) < max(MIN_LEGIBLE_CHARS, noise):  # one direction above the noise: the horizontal one
            text = Orientation(*b, True, f"the text reads {read[b]:.0f} characters {_turned(b)}, in no other "
                               f"direction above the {noise:.0f} it reads upside down")
        else:
            why = (f"the text reads {read[b]:.0f} characters {_turned(b)} but {up:.0f} and {side:.0f} in the two "
                   f"directions that tell its horizontal from its upward text ({noise:.0f} upside down)")
    if text is not None:
        if title_turn is None or title_turn == _title_turn((text.turn, text.mirrored)):
            return text if title_turn is None else Orientation(text.turn, text.mirrored, True,
                                                              f"{text.note}; the title block agrees")
        return Orientation(0, False, False, f"{text.note}, but the title block sits where a {90 * title_turn}° turn "
                                            "puts it")
    if title_turn is not None:
        return Orientation(title_turn, False, False, f"{why}; the title block is in its corner turned "
                                                     f"{90 * title_turn}° (it cannot tell a mirror image)")
    return Orientation(0, False, False, why)


def _quarter_turn(w: int, h: int, k: int) -> list[float]:
    """px → px of ``np.rot90(image, k)`` (``k`` quarter turns counter-clockwise as seen) of a ``w`` × ``h`` image."""
    m = affine(1, 0, 0, 0, 1, 0)
    for _ in range(k % 4):
        m = matmul(affine(0, 1, 0, -1, 0, w - 1), m)
        w, h = h, w
    return m


def turn_upright(rect: Rectified, norm: np.ndarray, turn: int) -> tuple[Rectified, np.ndarray]:
    """The rectified page turned ``turn`` quarter turns counter-clockwise: the turn is part of ``oriented_px →
    rectified_px`` (the page's own transform chain), its sheet box and border points go with it."""
    h, w = norm.shape
    q = _quarter_turn(w, h, turn)
    qm = np.array(q).reshape(3, 3)

    def move(pts: np.ndarray) -> np.ndarray:
        return (np.c_[pts, np.ones(len(pts))] @ qm.T)[:, :2]

    sheet = None
    if rect.sheet is not None:
        c = move(np.array([(rect.sheet[0], rect.sheet[1]), (rect.sheet[2], rect.sheet[3])]))
        sheet = (float(c[:, 0].min()), float(c[:, 1].min()), float(c[:, 0].max()), float(c[:, 1].max()))
    out = Rectified(_variant(rect.image, turn, False), matmul(q, rect.m), rect.residual_px, sheet,
                    note=f"{rect.note}; turned {90 * turn}° upright", refusals=rect.refusals, warnings=rect.warnings,
                    conditions=rect.conditions, border=[move(p) for p in rect.border])
    return out, _variant(norm, turn, False)


# --------------------------------------------------------------------------- #
# sheet registration: paper origin and paper scale
# --------------------------------------------------------------------------- #


@dataclass
class Frame:
    """The drawing frame in rectified px: its four lines (centre positions at the middle of each side) and, per side,
    the traced line's centre points (along, across) away from the corners — where the sheet's landmarks lie."""

    box: Box4  # left x, top y, right x, bottom y
    lines: dict[str, np.ndarray]


def _first_long_line(ink: np.ndarray, area: Box4, side: str) -> float | None:
    """Inward from one side of ``area``: the first line parallel to it that inks the middle fifth of that side (a
    vertical slack of ±3 px for a residual tilt), as its centre position across; None within a quarter of the area."""
    x0, y0, x1, y1 = (int(round(v)) for v in area)
    horizontal = side in ("top", "bottom")
    img = ink if horizontal else ink.T
    a0, a1, c0, c1 = (x0, x1, y0, y1) if horizontal else (y0, y1, x0, x1)
    mid, span = (a0 + a1) // 2, (a1 - a0) // 10
    lo, hi = max(0, c0), min(img.shape[0], c1 + 1)
    band = img[lo:hi, max(0, mid - span):mid + span]
    if band.size == 0:
        return None
    reach = cv2.dilate(band.astype(np.uint8), np.ones((7, 1), np.uint8)) > 0
    cover = reach.mean(axis=1)
    depth, skip = (hi - lo) // 4, max(3, (hi - lo) // 200)  # the outermost rows may hold the sheet's own edge
    rows = range(skip, depth) if side in ("top", "left") else range(hi - lo - 1 - skip, hi - lo - 1 - depth, -1)
    for r in rows:
        if cover[r] >= 0.95:
            # the line's own rows (without the slack): the most inked row within the slack, and its inked run
            hit = band.mean(axis=1)
            near = range(max(0, r - 7), min(len(hit), r + 8))
            k = max(near, key=lambda i: hit[i])
            k0 = k1 = k
            while k0 > 0 and hit[k0 - 1] >= 0.5 * hit[k]:
                k0 -= 1
            while k1 < len(hit) - 1 and hit[k1 + 1] >= 0.5 * hit[k]:
                k1 += 1
            return lo + (k0 + k1) / 2.0
    return None


#: A traced line is sampled every this many px along it.
_TRACE_STEP = 2


def _trace(dark: np.ndarray, thr: int, horizontal: bool, pos: float, lo: int, hi: int,
           half: int) -> np.ndarray | None:
    """A long line followed from the middle of [lo, hi) both ways, every :data:`_TRACE_STEP` px: the darkness centroid
    of the inked run nearest to its last position (bends are followed, crossing lines skipped, gaps up to 2 % of the
    span bridged). Returns the (along, across) centre points, or None for a line that does not run. [lo, hi) is
    clipped to the image: a line running on to its edge ends there."""
    img = dark if horizontal else dark.T
    n_across = img.shape[0]
    lo, hi = max(0, lo), min(hi, img.shape[1])
    gap_max = max(8, (hi - lo) // 50)
    pts: list[tuple[float, float]] = []
    widths: list[float] = []
    for step in (_TRACE_STEP, -_TRACE_STEP):
        cur, gap = pos, 0
        a = (lo + hi) // 2 if step > 0 else (lo + hi) // 2 - _TRACE_STEP
        while lo <= a < hi and gap <= gap_max:
            c0, c1 = max(0, int(cur) - half), min(n_across, int(cur) + half + 1)
            prof = img[c0:c1, a].astype(np.float32)
            run = _ink_runs(prof > 255 - thr, int(round(cur)) - c0)
            # a run cut by the window is a line joining this one (a T or a corner): not a centre sample
            ok = (run is not None and run[0] > 0 and run[1] < len(prof) - 1
                  and abs((run[0] + run[1]) / 2 + c0 - cur) <= 3)
            if ok:
                width = run[1] - run[0] + 1
                if widths and width > 2.5 * float(np.median(widths)) + 2:
                    ok = False  # a line crossing this one
                else:
                    w8 = prof[run[0]:run[1] + 1]
                    cur = c0 + float(np.dot(np.arange(run[0], run[1] + 1), w8) / w8.sum())
                    pts.append((float(a), cur))
                    widths.append(width)
            gap = 0 if ok else gap + abs(step)
            a += step
    if len(pts) < 0.5 * (hi - lo) / _TRACE_STEP:
        return None
    return np.array(sorted(pts))


def find_frame(norm: np.ndarray, thr: int, area: Box4) -> Frame | None:
    """The drawing frame: from each side of ``area`` (the sheet, or the image when no sheet border was found) the
    first line inward that runs along it, traced end to end; the four must close a rectangle (each runs from its
    neighbours' line to its other neighbour's, within a few px)."""
    ink = norm < thr
    dark = 255 - norm
    found: dict[str, float] = {}
    for side in ("top", "bottom", "left", "right"):
        p = _first_long_line(ink, area, side)
        if p is None:
            return None
        found[side] = p
    traces: dict[str, np.ndarray] = {}
    for side in ("top", "bottom", "left", "right"):
        horizontal = side in ("top", "bottom")
        lo, hi = (found["left"], found["right"]) if horizontal else (found["top"], found["bottom"])
        span = hi - lo
        half = max(8, round(0.004 * span))
        tr = _trace(dark, thr, horizontal, found[side], int(lo - 0.05 * span), int(hi + 0.05 * span), half)
        if tr is None or tr[0, 0] > lo + half + 4 or tr[-1, 0] < hi - half - 4:
            return None  # the frame does not close
        traces[side] = tr[(tr[:, 0] >= lo) & (tr[:, 0] <= hi)]
    lines: dict[str, np.ndarray] = {}
    pos: dict[str, float] = {}
    for side, tr in traces.items():
        c, u, _ = fit_line_robust(tr)  # a bent stretch is the minority: it stands out from the straight rest
        mid = (tr[0, 0] + tr[-1, 0]) / 2
        pos[side] = float(c[1] + (mid - c[0]) * u[1] / u[0]) if abs(u[0]) > 1e-9 else float(c[1])
        span = tr[-1, 0] - tr[0, 0]  # away from the corners, where the neighbouring sides join
        lines[side] = tr[(tr[:, 0] >= tr[0, 0] + 0.03 * span) & (tr[:, 0] <= tr[-1, 0] - 0.03 * span)]
    return Frame((pos["left"], pos["top"], pos["right"], pos["bottom"]), lines)


def _sheet_scale(name: str, w_px: float, h_px: float) -> float:
    a, b = ISO_A_MM[name]
    sw, sh = (a, b) if w_px <= h_px else (b, a)
    return (sw / w_px + sh / h_px) / 2


def _oriented(name: str, landscape: bool) -> tuple[float, float]:
    a, b = ISO_A_MM[name]
    return (b, a) if landscape else (a, b)


class SheetFit(NamedTuple):
    """A standard sheet the frame identifies on the sheet border: its A size, the frame standard, mm per px, the
    rectified px of the sheet's lower-left corner and the standard's insets as the page lies (mm; left, bottom, right,
    top)."""

    name: str
    standard: str
    s: float
    origin: tuple[float, float]
    insets: tuple[float, float, float, float]


def identify_sheet(sheet: Box4 | None, frame: Box4 | None, *, aspect_measured: bool) -> list[SheetFit]:
    """Every standard sheet that the drawing frame, measured on the sheet border, identifies from the page alone —
    never from a statement or a DPI tag. Every A size has the same √2, so the border names no size; the frame's four
    insets do: each, as a fraction of the sheet's short side, must be the standard's (:data:`SHEET_FRAMES_MM`) within
    :data:`FRAME_INSET_TOL_REL`, the page lying in any quarter turn (which way up it lies is not a question of its
    size). The test is dimensionless, so standards that are similar figures (GB/T 14689: A3 at 10 mm and A1 at 20 mm)
    fit or fail together, however far off the frame lies. A scan's border must have an A sheet's aspect
    (``aspect_measured``; a photo's rectified quad has the aspect it was given). Without a border a frame cannot
    measure its own insets, and names nothing."""
    if sheet is None or frame is None:
        return []
    w, h = sheet[2] - sheet[0], sheet[3] - sheet[1]
    insets = (frame[0] - sheet[0], sheet[3] - frame[3], sheet[2] - frame[2], frame[1] - sheet[1])
    out: list[SheetFit] = []
    for name, (short_mm, _) in ISO_A_MM.items():
        s = _sheet_scale(name, w, h)
        if aspect_measured and match_iso(w * s, h * s) != name:
            continue
        for std, table in SHEET_FRAMES_MM.items():
            turns = sorted({table[name][k:] + table[name][:k] for k in range(4)})
            out += [SheetFit(name, std, s, (sheet[0], sheet[3]), t) for t in turns
                    if all(abs(v / min(w, h) - x / short_mm) <= FRAME_INSET_TOL_REL
                           for v, x in zip(insets, t, strict=True))]
    return out


#: A photo's refusals, the measured faults before the missing evidence: the first one present is the page's reason.
_REFUSALS = ("photo_no_sheet", "photo_mirrored", "photo_non_planar", "photo_orientation_unverified",
             "photo_planarity_unverified", "photo_size_unverified", "photo_no_scale")


@dataclass
class Registration:
    """The sheet's verdict (module docstring, "Paper scale"): where the paper is in the rectified image and how big
    (``origin`` = rectified px of its lower-left corner, ``s`` mm per px, ``size_mm`` its width and height), the
    scale's status and positional uncertainty, the page conditions met registering it and, for a photo, why its
    scale is refused (``refusals`` in :data:`_REFUSALS` order: ``refusal`` is the page's reason)."""

    s: float
    origin: tuple[float, float]
    size_mm: tuple[float, float]
    status: PaperScaleStatus
    note: str
    uncertainty_mm: float = 0.0
    residual_mm: float = 0.0  # the rectification's: a scan's deskew, a photo's landmark residual
    conditions: list[PageCondition] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)

    @property
    def refusal(self) -> str | None:
        return self.refusals[0] if self.refusals else None


def trusted_size(border: Box4 | None, fits: list[SheetFit], stated: str | None, mode: Mode, *, framed: bool = False
                 ) -> tuple[str | None, SheetFit | None, str, list[PageCondition], list[str]]:
    """Contract R1: the sheet size the page's evidence trusts — the stated one (the person's) on a measured border, or
    the one size the frame identifies by itself — with the standard frame that fits it (None when none does), how it
    was decided, and the conditions and warnings met deciding it. A frame that identifies another size than the
    stated one is a ``stated_size_contradicted`` condition; a frame that fits the stated size and another alike
    leaves the size resting on the statement, and says so. A scan's border has every A size's aspect, so on a
    border whose drawing frame (``framed``) fits no standard at all the border is not shown to be the stated sheet
    (a drawing on a larger sheet, a strip beside it): the statement is not measured. Only a frameless sheet rests on
    the statement and the border alone (a photo's quad never does: :func:`register`)."""
    named = sorted({f.name for f in fits}, key=list(ISO_A_MM).index)
    if stated is None:
        if len(named) == 1:
            return named[0], fits[0], f"{fits[0].standard} frame identifies {named[0]}", [], []
        return None, None, "", [], [f"the sheet border and frame fit {' or '.join(named)}: the size is ambiguous "
                                    "(state the sheet size)"] if named else []
    if border is None:
        return None, None, "", [], [f"the stated sheet {stated} is not measured: no sheet border is visible (a frame "
                                    "cannot measure its own insets)"]
    w, h = border[2] - border[0], border[3] - border[1]
    s = _sheet_scale(stated, w, h)
    if mode == "scan" and match_iso(w * s, h * s) != stated:
        return None, None, "", [], [f"the stated sheet {stated} does not fit the sheet border {w:.0f} × {h:.0f} px"]
    fit = next((f for f in fits if f.name == stated), None)
    others = " or ".join(n for n in named if n != stated)
    if mode == "scan" and framed and not fits:
        return None, None, "", [], [f"the drawing frame fits no standard sheet on the sheet border {w:.0f} × {h:.0f} "
                                    f"px: the border is not shown to be the stated {stated} (state no size or "
                                    "calibrate two points)"]
    if fit is None:
        return stated, None, f"sheet border of the stated {stated}", [PageCondition(
            code="stated_size_contradicted", detail=f"the {fits[0].standard} frame on the sheet identifies {others}, "
            f"not the stated {stated}")] if others else [], []
    if others:
        alike = f"its {fit.standard} frame fits {' or '.join(named)} alike"
        return stated, fit, f"sheet border of the stated {stated} ({alike})", [], [
            f"{alike}: the sheet size rests on the statement ({stated})"]
    return stated, fit, f"{fit.standard} frame of the stated {stated}", [], []


def _untrusted_scale(rect: Rectified, stated: str | None, info: ImageInfo, mode: Mode
                     ) -> tuple[float, tuple[float, float], tuple[float, float], PaperScaleStatus, str, list[str]]:
    """The scale without a trusted size — (mm per px, origin, size, status, note, warnings): a photo's is refused
    (``unknown``; the stated size's scale, or a placeholder, kept for the draft); a scan's is its DPI tag's
    (``metadata``, an assumption, N10) or the assumed one (``assumed``), from the sheet's corner when its border was
    found, else the image's."""
    rh, rw = rect.image.shape
    if mode == "photo":
        s = _sheet_scale(stated, rw, rh) if stated else 25.4 / DEFAULT_ASSUMED_DPI
        return (s, (-0.5, rh - 0.5), _oriented(stated, rw >= rh) if stated else (rw * s, rh * s), "unknown",
                f"scale of the stated {stated} kept for the draft" if stated
                else f"a {DEFAULT_ASSUMED_DPI:g} px/inch placeholder", [])
    warnings = []
    if info.dpi and min(info.dpi) > 0:
        dx, dy = info.dpi
        if abs(dx / dy - 1) > 0.01:
            warnings.append(f"non-square DPI tag {dx:g} × {dy:g}; the mean is used")
        s, status, note = 25.4 / ((dx + dy) / 2), "metadata", f"DPI tag {dx:g} (an assumption, not verified)"
    else:
        s, status, note = 25.4 / DEFAULT_ASSUMED_DPI, "assumed", f"no DPI tag; {DEFAULT_ASSUMED_DPI:g} dpi assumed " \
                                                                 "(not verified)"
    b = rect.sheet
    if b is not None:
        return s, (b[0], b[3]), ((b[2] - b[0]) * s, (b[3] - b[1]) * s), status, f"{note}; origin at the sheet " \
                                                                                "border", warnings
    return s, (-0.5, rh - 0.5), (rw * s, rh * s), status, f"{note}; origin at the image corner", warnings


def _scan_profile(s: float, status: PaperScaleStatus, name: str | None, info: ImageInfo) -> list[PageCondition]:
    """A scan's limits met registering it: a DPI tag off the registered sheet (``dpi_tag_contradicts``: a tag may
    contradict a size, never name one, N10) and a resolution outside :data:`SCAN_DPI_RANGE`
    (``resolution_out_of_profile``; measured on the sheet, or the tag's when only the tag gives the scale)."""
    out = []
    tag = sum(info.dpi) / 2 if info.dpi and min(info.dpi) > 0 else None
    if name is not None and tag and abs(25.4 / s / tag - 1) > PAPER_SIZE_AGREE_REL:
        out.append(PageCondition(code="dpi_tag_contradicts", detail=(
            f"the DPI tag {tag:g} disagrees with the registered {name} sheet ({25.4 / s:.0f} px/inch)")))
    lo, hi = SCAN_DPI_RANGE
    if status in ("paper_size", "metadata") and not lo * (1 - PAPER_SIZE_AGREE_REL) <= 25.4 / s <= \
            hi * (1 + PAPER_SIZE_AGREE_REL):
        out.append(PageCondition(code="resolution_out_of_profile", detail=(
            f"{25.4 / s:.0f} px/inch ({'registered on the sheet' if status == 'paper_size' else 'by the DPI tag'}) "
            f"is outside the scan profile ({lo}–{hi} dpi)")))
    return out


def register(rect: Rectified, frame: Frame | None, upright: Orientation | None, stated: str | None, info: ImageInfo,
             mode: Mode) -> Registration:
    """The sheet's verdict: its size and scale from evidence that agrees (:func:`trusted_size`, contract R1), its
    orientation (R2) and, for a photo, that the quad is the sheet of that size (a standard frame of it fits) and lies
    flat (:func:`planarity`); the profile limits met become page conditions, a photo's missing evidence refusals."""
    border = rect.sheet
    fits = identify_sheet(border, frame.box if frame is not None else None, aspect_measured=mode == "scan")
    name, fit, how, conditions, warnings = trusted_size(border, fits, stated, mode, framed=frame is not None)
    conditions, warnings, refusals = [*rect.conditions, *conditions], [*rect.warnings, *warnings], list(rect.refusals)
    status: PaperScaleStatus
    misfit = 0.0  # mm: the measured border against the trusted size, which one scale cannot explain
    if name is not None:
        assert border is not None
        w, h = border[2] - border[0], border[3] - border[1]
        s, origin, size = _sheet_scale(name, w, h), (border[0], border[3]), _oriented(name, w >= h)
        misfit = abs(w * s - size[0]) + abs(h * s - size[1])  # a trim or a bed artefact moves positions this much
        status, note = "paper_size", f"{how}: {s:.6f} mm/px"
    else:
        s, origin, size, status, note, more = _untrusted_scale(rect, stated, info, mode)
        warnings += more
        if mode == "photo" and stated is None:
            refusals.append("photo_no_scale: the sheet size is not stated and no standard frame identifies one size "
                            "(state the sheet size or calibrate two points)")
    ox, oy = origin

    def to_mm(p: Any) -> P2:
        return (float((p[0] - ox) * s), float((oy - p[1]) * s))

    if mode == "scan":
        conditions += _scan_profile(s, status, name, info)
    if upright is not None and not upright.verified:
        conditions.append(PageCondition(code="orientation_unverified", detail=upright.note[:200]))
        if mode == "photo":
            refusals.append(f"photo_orientation_unverified: {upright.note}")
    elif upright is not None and upright.mirrored:  # a capture fault: every coordinate mirrored, never flipped silently
        conditions.append(PageCondition(code="mirrored", detail=f"the image is mirrored: {upright.note}"[:200]))
        if mode == "photo":
            refusals.append(f"photo_mirrored: {upright.note}; the image is mirrored (not silently flipped)")
    resolution, residual = 1.0, rect.residual_px * s  # source px per rectified px where the page is coarsest
    if mode == "photo" and border is not None:
        if name is not None and fit is None:
            refusals.append(f"photo_size_unverified: no standard frame of the {name} on the sheet shows that the quad "
                            "is that sheet, flat and whole (not a drawing on a larger sheet, a cut or curled one); "
                            "calibrate two points")
        bent, unverified, residual = planarity(rect, frame, s, to_mm, fit)
        conditions += bent
        refusals += unverified
        resolution = min(float(np.linalg.svd(source_jacobian(rect.m, p), compute_uv=False)[-1])
                         for p in ((border[0], border[1]), (border[2], border[1]), (border[2], border[3]),
                                   (border[0], border[3])))
    refusals.sort(key=lambda r: next((i for i, c in enumerate(_REFUSALS) if r.startswith(c)), len(_REFUSALS)))
    if refusals:
        status, note = "unknown", f"refused: {refusals[0].split(':')[0]}; {note}"
    if upright is not None and upright.turn and not upright.mirrored:
        note += f"; turned {90 * upright.turn}° upright" + ("" if upright.verified else " (unverified)")
    uncertainty = RASTER_UNCERTAINTY_PX * s / max(resolution, 1e-9) + residual + misfit
    return Registration(s, origin, size, status, note, round(uncertainty, 6), round(residual, 6), conditions,
                        warnings, refusals)


def source_jacobian(m: list[float], p: tuple[float, float]) -> np.ndarray:
    """2 × 2: how a step in rectified px at ``p`` moves in the source's own px (``m``: source → rectified). A photo's
    far side is upsampled by the rectification; its actual pixels are this many times coarser there."""
    inv = np.array(inverse3(m)).reshape(3, 3)
    q = inv @ np.array([p[0], p[1], 1.0])
    return (inv[:2, :2] - np.outer(q[:2] / q[2], inv[2, :2])) / q[2]


def _border_lines(border: list[np.ndarray], box: Box4) -> dict[str, np.ndarray]:
    """Each sheet border side's points (rectified px) as (along, offset from its side of ``box``)."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    out: dict[str, np.ndarray] = {}
    for pts in border:
        if np.ptp(pts[:, 0]) >= np.ptp(pts[:, 1]):
            side = "top" if pts[:, 1].mean() < cy else "bottom"
            out[side] = np.c_[pts[:, 0], pts[:, 1] - (box[1] if side == "top" else box[3])]
        else:
            side = "left" if pts[:, 0].mean() < cx else "right"
            out[side] = np.c_[pts[:, 1], pts[:, 0] - (box[0] if side == "left" else box[2])]
    return out


def _bend_mm(line: np.ndarray, s: float) -> np.ndarray:
    """(along px, offset mm) of a line's points, the offset a running median over twice :data:`_LINE_MAX_MM` of the
    line: a junction (a line joining it) is never that long, a bend is."""
    line = line[np.argsort(line[:, 0])]
    spacing = float(np.median(np.diff(line[:, 0]))) if len(line) > 1 else 1.0
    k = max(3, round(2 * _LINE_MAX_MM / s / max(spacing, 1e-9))) | 1
    off = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(line[:, 1], k // 2, mode="edge"), k), axis=1)
    return np.c_[line[:, 0], off * s]


def _centring_marks(rect: Rectified, frame: Frame, s: float, fit: SheetFit | None) -> dict[str, float]:
    """Each centring mark (ISO 5457 / GB/T 14689: a line across the margin at the middle of each side, where a sheet
    folded in half creases) found in the margin between the sheet border and the frame, as its offset along that side
    (mm) from the sheet's middle — as the identified standard's frame places the sheet (``fit``), else as its border
    does. A frame line's own offsets are perpendicular to it; only a landmark at a known place along it sees the paper
    moved along it. A side without a mark across its whole margin has none."""
    assert rect.sheet is not None
    img = rect.image
    x0, y0, x1, y1 = rect.sheet
    left, top, right, bottom = frame.box
    if fit is not None:  # the sheet's edges where the frame lines put them (a trimmed edge does not move the middle)
        il, ib, ir, it = (v / s for v in fit.insets)
        x0, y0, x1, y1 = left - il, top - it, right + ir, bottom + ib
    reach = 10.0 / s  # px either side of the middle
    out: dict[str, float] = {}
    for side, outer, inner in (("bottom", y1, bottom), ("top", y0, top), ("left", x0, left), ("right", x1, right)):
        horizontal = side in ("top", "bottom")
        mid = (x0 + x1) / 2 if horizontal else (y0 + y1) / 2
        lo, hi = sorted((outer + 0.25 * (inner - outer), inner - 0.25 * (inner - outer)))  # the margin's middle half
        a0, a1 = int(round(mid - reach)), int(round(mid + reach)) + 1
        band = (img[int(lo):int(hi) + 1, max(0, a0):a1] if horizontal else img[max(0, a0):a1, int(lo):int(hi) + 1].T)
        if band.shape[0] < 2 or band.shape[1] < 3:
            continue
        band = band.astype(np.float32)
        paper = float(np.median(band))
        across = (band < 0.6 * paper).mean(axis=0) >= 0.9  # a column inked across the whole margin
        if not across.any():
            continue
        cols = np.flatnonzero(across)
        runs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
        run = min(runs, key=lambda r: abs(r.mean() + max(0, a0) - mid))
        c = np.arange(max(0, run[0] - 2), min(band.shape[1], run[-1] + 3))
        dark = np.clip(paper - band[:, c], 0, None).sum(axis=0)
        pos = float(np.dot(c, dark) / dark.sum()) + max(0, a0)
        out[side] = (pos - mid) * s
    return out


def planarity(rect: Rectified, frame: Frame | None, s: float, to_mm: Any,
              fit: SheetFit | None) -> tuple[list[PageCondition], list[str], float]:
    """A photo's sheet must show that it lies flat (DR-P1: a curled or folded sheet is out of the profile, never forced
    flat by a homography). The homography is fixed by the sheet border's four lines; every landmark must lie where a
    flat sheet puts it, within :data:`PHOTO_MAX_RESIDUAL_MM` along its whole length: the border's points, sampled into
    the corners, on the rectified sheet's sides; the frame's four lines on the insets of the standard that identified
    the sheet (``fit``) or, without one, on their own straight lines. The largest misfit is the rectification's
    landmark residual (returned, mm; it enters the page's uncertainty), and a line beyond the budget is a
    ``non_planar`` condition over its band of the sheet. The border alone cannot see a crease inside the sheet:
    without a frame traced end to end — none drawn, one a crease broke, or one unseen over a stretch longer than a line
    joining it (:data:`_LINE_MAX_MM`), where a sharp kink hides — the interior is not shown flat and the scale is
    refused (``photo_planarity_unverified``): not seeing the frame is never taken for flatness. Returns the
    conditions, the refusals and the landmark residual."""
    assert rect.sheet is not None
    x0, y0, x1, y1 = rect.sheet
    lines = {f"sheet border {k}": v for k, v in _border_lines(rect.border, rect.sheet).items()}
    if frame is not None:
        at: dict[str, float] = {}
        if fit is not None:
            left, bottom, right, top = (v / s for v in fit.insets)
            at = {"left": x0 + left, "right": x1 - right, "top": y0 + top, "bottom": y1 - bottom}
        lines |= {f"frame {k}": np.c_[v[:, 0], v[:, 1] - at[k] if at else fit_line_robust(v)[2]]
                  for k, v in frame.lines.items() if len(v) > 1}
    conditions, bent, worst = [], [], 0.0
    for name, line in lines.items():
        if len(line) < 2:
            continue
        bend = _bend_mm(line, s)
        off = np.abs(bend[:, 1])
        worst = max(worst, float(off.max()))
        if off.max() > PHOTO_MAX_RESIDUAL_MM:
            stretch = bend[off > PHOTO_MAX_RESIDUAL_MM / 2, 0]
            bent.append(f"{name} {off.max():.2f} mm")
            conditions.append(PageCondition(code="non_planar", bbox=_band_mm(
                rect.sheet, name.split()[-1], (float(stretch.min()), float(stretch.max())), to_mm),
                detail=f"the {name} line lies {off.max():.2f} mm from where a flat sheet puts it"))
    for side, off in (_centring_marks(rect, frame, s, fit) if frame is not None else {}).items():
        worst = max(worst, abs(off))
        if abs(off) > PHOTO_MAX_RESIDUAL_MM:  # a crease across the sheet's middle moves the paper along the frame
            bent.append(f"{side} centring mark {abs(off):.2f} mm")
            conditions.append(PageCondition(code="non_planar", detail=(
                f"the {side} centring mark lies {abs(off):.2f} mm along the frame from where a flat sheet puts it")))
    refusals = []
    if bent:
        refusals.append(f"photo_non_planar: {', '.join(bent)} off a flat sheet (budget {PHOTO_MAX_RESIDUAL_MM:g} mm): "
                        "curled, folded or creased")
    # a stretch between two seen samples hides at most that gap less a sampling step at each end
    unseen = [f"{k} {g:.1f} mm" for k, v in (frame.lines.items() if frame is not None else ())
              if len(v) > 1 and (g := (float(np.diff(v[:, 0]).max()) - 2 * _TRACE_STEP) * s) > _LINE_MAX_MM]
    if frame is None:
        refusals.append("photo_planarity_unverified: no drawing frame traced end to end inside the sheet, so a crease "
                        "or fold inside it cannot be measured (the sheet border alone does not see one)")
    elif unseen:
        refusals.append(f"photo_planarity_unverified: the drawing frame is not seen over a stretch longer than a line "
                        f"joining it ({', '.join(unseen)}): a crease there would not be measured")
    if frame is None or unseen:  # a capture fault: no calibration of the scale shows the sheet flat
        conditions.append(PageCondition(code="planarity_unverified", detail=refusals[-1].split(": ", 1)[1][:200]))
    return conditions, refusals, worst


# --------------------------------------------------------------------------- #
# vision
# --------------------------------------------------------------------------- #


def flatten(gray: np.ndarray, kernel_px: int) -> tuple[np.ndarray, int]:
    """Background-flattened image (paper ≈ 255; the background is the closing by a kernel wider than any ink feature)
    and its ink threshold."""
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_px, kernel_px))
    bg = cv2.blur(cv2.morphologyEx(gray, cv2.MORPH_CLOSE, k), (kernel_px, kernel_px))
    norm = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    del bg
    step = max(1, int(math.sqrt(norm.size / 4_000_000)))
    otsu, _ = cv2.threshold(np.ascontiguousarray(norm[::step, ::step]), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return norm, int(np.clip(otsu, 100, 200))


def stroke_widths(ink: np.ndarray, tiles: list[Tile]) -> tuple[float, float, float]:
    """Thin, median and 95th-percentile stroke width (px) from distance-transform ridges of the most inked tiles. The
    thin width is the dimension / extension lines' (ISO 128: the thinnest class on a drawing, half the thick one): the
    10th percentile, and never above half the thick width — a page drawn mostly in thick lines has few thin ones, so
    its 10th percentile is a thick line's width."""
    order = sorted(tiles, key=lambda t: -int(cv2.countNonZero(ink[t.y0:t.y1, t.x0:t.x1])))[:4]
    vals = []
    for t in order:
        dt = cv2.distanceTransform(ink[t.y0:t.y1, t.x0:t.x1], cv2.DIST_L2, 5)
        ridge = (dt > 0) & (dt >= cv2.dilate(dt, np.ones((3, 3), np.uint8)))
        vals.append(dt[ridge])
    v = np.concatenate(vals) if vals else np.array([])
    if not len(v):
        return 2.0, 2.0, 3.0
    w_max = max(1.5, 2 * float(np.percentile(v, 95)) - 0.5)
    w_thin = max(1.0, min(2 * float(np.percentile(v, 10)) - 0.5, w_max / 2))
    return w_thin, max(1.0, 2 * float(np.median(v)) - 0.5), w_max


def _too_wide(width: float, w_max: float) -> bool:
    """A stroke cross-section wider than any line's: another shape crossing it (a line crossing radially, a blob)."""
    return width > 2.5 * w_max + 2


def _touches_seam(x0: float, y0: float, x1: float, y1: float, t: Tile) -> bool:
    return ((t.cut_left and x0 <= t.x0 + 1) or (t.cut_top and y0 <= t.y0 + 1)
            or (t.cut_right and x1 >= t.x1 - 2) or (t.cut_bottom and y1 >= t.y1 - 2))


@dataclass
class _Blob:
    kind: Literal["arrow", "filled"]
    points: np.ndarray  # polygon, page px
    tip: np.ndarray | None = None
    direction: np.ndarray | None = None
    size: float = 0.0


def _edges(gray: np.ndarray, lo: int, hi: int, offs: np.ndarray) -> tuple[float, float]:
    """Sub-pixel edges of the ink run ``lo..hi`` of a grayscale cross-section: where the profile crosses half way
    between the paper and the run's darkest value (blur and the binarization threshold move them by nothing; a
    symmetric spread of the ink moves both edges outward alike)."""
    level = (255.0 + float(gray[lo:hi + 1].min())) / 2

    def cross(k: int, step: int) -> float:  # from inside the run (k) outward to the first sample at paper side
        while 0 <= k + step < len(gray) and gray[k + step] < level:
            k += step
        j = k + step
        if not 0 <= j < len(gray):
            return float(offs[k])
        f = (level - gray[k]) / max(gray[j] - gray[k], 1e-6)
        return float(offs[k] + f * (offs[j] - offs[k]))

    return cross(lo, -1), cross(hi, +1)


def refine_arrow(norm: np.ndarray, work: np.ndarray, tip: np.ndarray, base_mid: np.ndarray, base_w: float,
                 arrow_max: float) -> _Blob | None:
    """The whole arrowhead from its core, located by its geometry: along the axis the filled width falls linearly to
    zero at the tip, so its two flanks — sub-pixel edges of the grayscale cross-sections (:func:`_edges`, independent
    of the binarization) — are fitted as lines and meet at the tip; the centres of the cross-sections give the axis.
    The walk toward the tip ends where the width stops falling along that line: a plateau is the stroke the arrow
    sits on (whatever its width), never part of the taper. An arrowhead ends a line: behind its base, a stroke
    narrower than the base and centred on its axis (within 1.5 px) runs on for most of half its length (two strokes
    meeting at an acute angle make a wedge of ink that narrows to a point too, but behind it they part: the axis runs
    over paper or off one stroke's centre). It is at most
    ``arrow_max`` long, longer than its base is wide, and narrows to a point at most 50° wide; anything else is not
    one."""
    u = tip - base_mid
    length = float(np.linalg.norm(u))
    if length <= 0:
        return None
    u /= length
    origin = base_mid
    for _ in range(2):
        nrm = np.array([-u[1], u[0]])
        ts = np.arange(-0.5 * length, 1.5 * length + 4, 0.5)
        half = 2 * base_w + 6
        offs = np.arange(-half, half + 0.25, 0.25)
        base = origin + np.outer(ts, u)
        xs = base[:, 0:1] + np.outer(np.ones(len(ts)), offs) * nrm[0]
        ys = base[:, 1:2] + np.outer(np.ones(len(ts)), offs) * nrm[1]
        inked = sample(work, xs, ys, outside=0) > 127
        gray = sample(norm, xs, ys)
        cross: list[tuple[float, float] | None] = []  # (left, right) sub-pixel edge of each cross-section
        for j in range(len(ts)):
            run = _ink_runs(inked[j], len(offs) // 2)
            if run is None or run[0] == 0 or run[1] == len(offs) - 1:
                cross.append(None)
                continue
            left, right = _edges(gray[j], run[0], run[1], offs)
            cross.append((left, right) if right - left <= 1.3 * base_w + 2 else None)
        near_base = [j for j in range(len(ts)) if cross[j] and ts[j] <= 0.5 * length]
        if not near_base:
            return None
        j = max(near_base, key=lambda k: cross[k][1] - cross[k][0])  # type: ignore[index]
        # the stroke the arrowhead sits on, measured behind its base: where the head is no wider than that stroke,
        # its width is the stroke's, not the taper's
        behind = [cross[k][1] - cross[k][0] for k in range(j) if cross[k] is not None  # type: ignore[index]
                  and ts[k] < ts[j] - 1.0 and cross[k][1] - cross[k][0] < 0.6 * base_w  # type: ignore[index]
                  and abs(cross[k][0] + cross[k][1]) <= 3.0]  # type: ignore[index]  # centred on the axis
        ends_line = 2 * len(behind) >= sum(ts[k] < ts[j] - 1.0 for k in range(j))
        w_line = float(np.median(behind)) if behind else 0.0
        keep: list[int] = []
        low = float("inf")
        while j < len(ts) and cross[j] is not None:
            w = cross[j][1] - cross[j][0]  # type: ignore[index]
            if w > low + 1.0:
                break  # widening again: another shape
            low = min(low, w)
            if w >= w_line + 1.0:
                keep.append(j)
            j += 1
        while len(keep) >= 6:  # the taper: drop the plateau at its tip end (the line it sits on)
            t_arr = ts[keep]
            w_arr = np.array([cross[k][1] - cross[k][0] for k in keep])  # type: ignore[index]
            slope, icpt = np.polyfit(t_arr, w_arr, 1)
            res = w_arr - (icpt + slope * t_arr)
            if res[-1] <= 0.75 or slope >= 0:
                break
            keep.pop()
        if len(keep) < 6:
            return None
        t_arr = ts[keep]
        lefts = np.array([cross[k][0] for k in keep])  # type: ignore[index]
        rights = np.array([cross[k][1] for k in keep])  # type: ignore[index]
        sl, il = np.polyfit(t_arr, lefts, 1)
        sr, ir = np.polyfit(t_arr, rights, 1)
        if sr - sl >= 0:
            return None  # the flanks do not converge
        t_tip = (il - ir) / (sr - sl)
        t_base = float(t_arr.min())
        c_tip = il + sl * t_tip
        new_tip = origin + t_tip * u + c_tip * nrm
        new_base = origin + t_base * u + ((il + ir) / 2 + (sl + sr) / 2 * t_base) * nrm
        base_w = float((ir - il) + (sr - sl) * t_base)
        u = new_tip - new_base
        length = float(np.linalg.norm(u))
        if not 0 < length <= arrow_max or not 0 < base_w < length:
            return None  # longer than any arrowhead, or wider than long: not one
        u /= length
        origin = new_base
    if not ends_line:
        return None  # an arrowhead ends a line (ISO 129): its stroke runs on behind the base, along the axis
    if math.degrees(2 * math.atan2(base_w / 2, length)) > 50:
        return None  # a blunt triangle (a datum triangle) is a filled shape
    nrm = np.array([-u[1], u[0]])
    poly = np.array([origin + length * u, origin + nrm * base_w / 2, origin - nrm * base_w / 2])
    return _Blob("arrow", poly, origin + length * u, u, length)


def _triangle_tip(pts: np.ndarray) -> tuple[float, np.ndarray, np.ndarray, float, float] | None:
    """The smallest triangle around a contour: (contour area / triangle area, its sharpest vertex, the midpoint and
    length of the opposite side, the vertex angle in degrees); None for a degenerate contour."""
    tri_area, tri = cv2.minEnclosingTriangle(pts.astype(np.float32).reshape(-1, 1, 2))
    if tri is None or not 0 < tri_area < math.inf:  # OpenCV gives (DBL_MAX, None) for some contours
        return None
    tri = tri[:, 0, :].astype(np.float64)
    angles = []
    for i in range(3):
        a, b = tri[i - 1] - tri[i], tri[(i + 1) % 3] - tri[i]
        angles.append(math.degrees(math.acos(np.clip(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)), -1, 1))))
    i_tip = int(np.argmin(angles))
    b0, b1 = tri[i_tip - 1], tri[(i_tip + 1) % 3]
    return (cv2.contourArea(pts.astype(np.float32)) / tri_area, tri[i_tip], (b0 + b1) / 2,
            float(np.linalg.norm(b1 - b0)), angles[i_tip])


def find_filled(norm: np.ndarray, work: np.ndarray, tiles: list[Tile], w_thin: float, w_max: float,
                arrow_max_px: float) -> list[_Blob]:
    """Filled shapes, at two widths. What is thicker than any line (an opening by the widest stroke) is a filled
    blob, or an arrowhead when its geometry is one (:func:`refine_arrow`: a taper narrowing linearly to a sharp tip).
    An arrowhead is only thicker than the thin line it sits on — often thinner than the page's widest lines — so the
    page is opened again just above the thin width, and the arrowheads there are measured too; the rest of that
    opening (thick lines) is left alone. Every blob of an opening is its own connected component, so an arrowhead
    inside a closed outline is found like any other; the opened core only proposes a candidate (a roughly triangular
    core), the arrowhead's own geometry decides."""
    blobs: list[_Blob] = []
    k_max, k_thin = int(w_max + 3) | 1, int(w_thin + 3) | 1
    for k, arrows_only in ((k_max, False), (k_thin, True)):
        if arrows_only and k_thin >= k_max:
            break
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        for t in tiles:
            opened = cv2.morphologyEx(work[t.y0:t.y1, t.x0:t.x1], cv2.MORPH_OPEN, kernel)
            n, lab, st, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
            for c_id in range(1, n):
                x, y, bw, bh, area = (int(v) for v in st[c_id])
                if area < k * k / 2:
                    continue
                if _touches_seam(x + t.x0, y + t.y0, x + bw + t.x0, y + bh + t.y0, t):
                    continue  # whole in a neighbour tile (blobs are far smaller than the overlap)
                mask = (lab[y:y + bh, x:x + bw] == c_id).astype(np.uint8)
                contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
                c = max(contours, key=cv2.contourArea)
                pts = c[:, 0, :].astype(np.float64) + (x + t.x0, y + t.y0)
                tri = _triangle_tip(pts)
                arrow = None
                if tri is not None and tri[0] >= 0.5 and tri[4] <= 65 and max(bw, bh) <= arrow_max_px:
                    arrow = refine_arrow(norm, work, tri[1], tri[2], tri[3], arrow_max_px)
                if arrow is not None:
                    blobs.append(arrow)
                elif not arrows_only:
                    poly = cv2.approxPolyDP(pts.astype(np.float32).reshape(-1, 1, 2), 1.0, True)[:, 0, :]
                    blobs.append(_Blob("filled", poly.astype(np.float64)[:200]))

    def same(a: _Blob, b: _Blob) -> bool:  # two arrowheads may share a tip back to back (chained dimensions)
        ka = a.tip if a.tip is not None else a.points.mean(axis=0)
        kb = b.tip if b.tip is not None else b.points.mean(axis=0)
        if np.linalg.norm(ka - kb) > 3:
            return False
        return a.direction is None or b.direction is None or float(np.dot(a.direction, b.direction)) > 0

    out: list[_Blob] = []
    for b in blobs:
        if not any(same(b, o) for o in out):
            out.append(b)
    return out


@dataclass
class _Circle:
    cx: float
    cy: float
    r: float
    support: float
    fit_px: float  # largest radial residual of the stroke centres
    width: float
    fit95_px: float = 0.0  # 95th percentile: the roundness test (a font's O / 0 / 6 is not a drawn circle)


def round_enough(fit95_px: float, r: float) -> bool:
    """A drawn circle or arc is round to a fraction of a pixel (measured ≤ 1 % of r on scans and photos); glyphs of a
    font (O, 0, 6, 9, the bow of a C) are 5 % out or worse."""
    return fit95_px <= max(_ROUND_PX, _ROUND_REL * r)


def same_circle(ax: float, ay: float, ar: float, bx: float, by: float, br: float) -> bool:
    """Two fits of one circle (tile duplicates, pieces of one arc, an arc on a found circle)."""
    tol = max(2.0, 0.05 * max(ar, br))
    return math.hypot(ax - bx, ay - by) <= tol and abs(ar - br) <= tol


def refine_circle(norm: np.ndarray, thr: int, cx: float, cy: float, r: float, w_max: float,
                  span: tuple[float, float] = (0.0, 2 * math.pi)) -> _Circle | None:
    """Fit a circle to the stroke centres found along radial profiles around a candidate (twice). ``span`` = (start,
    extent) in radians, paper orientation (CCW, y up): the part of the circle sampled (an arc's inner part)."""
    start, extent = span
    for _ in range(2):
        n_ang = int(np.clip(extent * r / 2, 24, 720))
        phi = start + np.linspace(0, extent, n_ang, endpoint=extent < 2 * math.pi - 1e-9)
        band = max(3.0, 1.5 * w_max + 2.0)
        offs = np.arange(-band, band + 0.25, 0.5)
        rr = r + offs
        xs = cx + np.outer(np.cos(phi), rr)
        ys = cy - np.outer(np.sin(phi), rr)
        prof = 255.0 - sample(norm, xs, ys)
        dark = prof > 255 - thr
        centre = len(offs) // 2
        pts, widths = [], []
        for j in range(n_ang):
            run = _ink_runs(dark[j], centre)
            if run is None:
                continue
            lo, hi = run
            width = (hi - lo + 1) * 0.5
            if _too_wide(width, w_max) or lo == 0 or hi == len(offs) - 1:
                continue  # a line crossing radially, or the stroke runs off the band
            wts = prof[j, lo:hi + 1]
            rad = r + float(np.dot(offs[lo:hi + 1], wts) / wts.sum())
            pts.append((cx + rad * math.cos(phi[j]), cy - rad * math.sin(phi[j])))
            widths.append(width)
        support = len(pts) / n_ang
        if support < 0.5:
            return None
        arr = np.array(pts)
        wd = np.array(widths)
        # a cross-section wider than the stroke is another stroke joining it (a tangent line, a crossing): not the
        # circle's centre
        own = wd <= float(np.median(wd)) + max(1.5, 0.25 * float(np.median(wd)))
        keep = own.copy()
        for _ in range(2):
            cx, cy, r, res = fit_circle(arr[keep])
            full = np.hypot(arr[:, 0] - cx, arr[:, 1] - cy) - r
            sigma = 1.4826 * float(np.median(np.abs(full[keep])))
            inl = np.abs(full) <= max(3 * sigma, 1.0)
            keep = inl & own if (inl & own).sum() >= 3 else inl
        res = np.abs(full[keep]) if keep.any() else np.array([np.inf])
    return _Circle(cx, cy, r, support * inl.mean(), float(res.max()), float(np.median(widths)),
                   float(np.percentile(res, 95)))


def find_circles(work: np.ndarray, norm: np.ndarray, thr: int, tiles: list[Tile], w_max: float,
                 r_min: float) -> list[_Circle]:
    cands: list[tuple[float, float, float]] = []
    for t in tiles:
        tile = 255 - work[t.y0:t.y1, t.x0:t.x1]
        r_max = int(min(t.x1 - t.x0, t.y1 - t.y0) / 2)
        if r_max <= r_min:
            continue
        found = cv2.HoughCircles(cv2.GaussianBlur(tile, (3, 3), 0), cv2.HOUGH_GRADIENT_ALT, 1.5, max(4.0, r_min),
                                 param1=300, param2=0.7, minRadius=int(r_min), maxRadius=r_max)
        if found is not None:
            cands += [(float(x) + t.x0, float(y) + t.y0, float(r)) for x, y, r in found[0]]
    circles: list[_Circle] = []
    for cx, cy, r in cands:
        c = refine_circle(norm, thr, cx, cy, r, w_max)
        if c is None or c.support < _CIRCLE_SUPPORT or not round_enough(c.fit95_px, c.r):
            continue
        circles.append(c)
    out: list[_Circle] = []
    for c in sorted(circles, key=lambda c: (-c.support, c.fit_px)):
        if not any(same_circle(c.cx, c.cy, c.r, o.cx, o.cy, o.r) for o in out):
            out.append(c)
    return out


@dataclass
class _Line:
    p1: np.ndarray
    p2: np.ndarray
    width: float
    dash: list[float] | None = None  # px
    #: its stroke centre is verified straight (:func:`_bow`; a chord of a curve, or a piece too short to tell, is not)
    straight: bool = True


def _lsd(work: np.ndarray, tiles: list[Tile], min_len: float) -> np.ndarray:
    lsd = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
    out = []
    for t in tiles:
        segs = lsd.detect(255 - work[t.y0:t.y1, t.x0:t.x1])[0]
        if segs is None:
            continue
        s = segs[:, 0, :].astype(np.float64) + (t.x0, t.y0, t.x0, t.y0)
        out.append(s[np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1]) >= min_len])
    return np.concatenate(out) if out else np.zeros((0, 4))


def _cross_sections(work: np.ndarray, p: np.ndarray, nrm: np.ndarray, half: float) -> tuple[np.ndarray, np.ndarray]:
    """The stroke across each point ``p`` (rows) along ``nrm``: its centre's offset and its width (px; NaN where no
    ink run reaches within 1.5 px of the point)."""
    offs = np.arange(-half, half + 0.25, 0.5)
    c = len(offs) // 2
    centre, width = np.full(len(p), np.nan), np.full(len(p), np.nan)
    j = np.arange(len(offs))
    for s0 in range(0, len(p), 16384):  # remap maps stay below its size limit
        sl = slice(s0, s0 + 16384)
        on = sample(work, p[sl, 0:1] + offs[None, :] * nrm[sl, 0:1], p[sl, 1:2] + offs[None, :] * nrm[sl, 1:2],
                    outside=0) > 127
        start = np.full(len(on), -1)
        for k in (0, -1, 1, -2, 2, -3, 3):  # the run holding the point, or the nearest within 1.5 px
            start = np.where((start < 0) & on[:, c + k], c + k, start)
        ok = start >= 0
        lo = np.where(~on & (j[None, :] < start[:, None]), j[None, :], -1).max(axis=1) + 1
        hi = np.where(~on & (j[None, :] > start[:, None]), j[None, :], len(offs)).min(axis=1) - 1
        centre[sl] = np.where(ok, (offs[np.clip(lo, 0, len(offs) - 1)] + offs[np.clip(hi, 0, len(offs) - 1)]) / 2,
                              np.nan)
        width[sl] = np.where(ok, (hi - lo + 1) * 0.5, np.nan)
    return centre, width


def _width_split(widths: np.ndarray) -> float:
    """The page's own boundary between thin and thick strokes (px): ISO 128 draws two width classes a factor of two
    apart, so the measured widths (one per cross-section, so per length of line) split in two at the threshold that
    best separates their logarithms (Otsu). One class only — no split a factor of 1.5 wide — gives infinity."""
    w = np.log(np.asarray(widths, dtype=np.float64)[np.asarray(widths) > 0])
    if len(w) < 16:
        return math.inf
    hist, edges = np.histogram(w, bins=64)
    mids = (edges[:-1] + edges[1:]) / 2
    n0, s0 = np.cumsum(hist)[:-1], np.cumsum(hist * mids)[:-1]
    n1, s1 = hist.sum() - n0, (hist * mids).sum() - s0
    ok = (n0 > 0) & (n1 > 0)
    if not ok.any():
        return math.inf
    m0, m1 = np.where(ok, s0 / np.maximum(n0, 1), 0), np.where(ok, s1 / np.maximum(n1, 1), 0)
    k = int(np.argmax(np.where(ok, n0 * n1 * (m1 - m0) ** 2, -1)))
    return float(math.exp(edges[k + 1])) if m1[k] - m0[k] >= math.log(1.5) else math.inf


def _same_width(a: float, b: float, split: float) -> bool:
    """Two stroke widths (px) of one width class: on one side of the page's thin / thick boundary."""
    return (a > split) == (b > split)


def _strokes(segs: np.ndarray, work: np.ndarray, w_max: float) -> tuple[np.ndarray, np.ndarray, float]:
    """The LSD segments (edges of strokes, or their centres) as stroke pieces: each moved onto its stroke's centre
    line with that stroke's own width (px), from cross-sections every few px along it. A segment is cut where the
    stroke under it changes width class for longer than the widest stroke (a line detector runs a thin extension line
    on into the thick edge it continues) or has no ink (a paper gap it bridged); a shorter change is a crossing, a
    corner or a junction and goes with its neighbour."""
    if not len(segs):
        return segs, np.zeros(0), math.inf
    step = 3.0
    d = segs[:, 2:] - segs[:, :2]
    length = np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-9)
    u = d / length[:, None]
    nrm = np.c_[-u[:, 1], u[:, 0]]
    counts = np.maximum(3, np.floor(length / step).astype(int))
    owner = np.repeat(np.arange(len(segs)), counts)
    frac = np.concatenate([(np.arange(k) + 0.5) / k for k in counts])
    centre, width = _cross_sections(work, segs[owner, :2] + frac[:, None] * d[owner], nrm[owner], w_max + 3)
    too_wide = _too_wide(width, w_max)  # type: ignore[arg-type]
    split = _width_split(width[~np.isnan(width) & ~too_wide])
    out_s, out_w = [], []
    first = np.r_[0, np.cumsum(counts)[:-1]]
    for i in range(len(segs)):
        ks = range(first[i], first[i] + counts[i])
        runs: list[list[int]] = []
        run: list[int] = []
        for n, k in enumerate(ks):
            if np.isnan(width[k]):
                if run:
                    runs.append(run)
                run = []
                continue
            if too_wide[k]:
                continue
            if run and not _same_width(width[k], float(np.median(width[run])), split):
                nxt = ks[n + 1] if n + 1 < len(ks) else None
                if nxt is not None and not np.isnan(width[nxt]) and not _same_width(width[nxt],
                                                                                    float(np.median(width[run])), split):
                    runs.append(run)
                    run = []
                else:
                    continue
            run.append(k)
        if run:
            runs.append(run)
        for n in range(len(runs) - 1, -1, -1):  # a change no longer than the widest stroke is a corner or a junction
            if len(runs) > 1 and len(runs[n]) * step <= w_max + 2:
                near = [m for m in (n - 1, n + 1) if 0 <= m < len(runs)
                        and min(abs(runs[m][-1] - runs[n][0]), abs(runs[n][-1] - runs[m][0])) == 1]
                if near:
                    runs[near[0]] = sorted(runs[near[0]] + runs[n])
                del runs[n]
        if not runs:  # no stroke under it: kept as it lies (a thin line at its own edge)
            out_s.append(segs[i])
            out_w.append(1.0)
            continue
        for run in runs:
            t0 = max(0.0, (frac[run[0]] * length[i] - step / 2)) if run[0] != first[i] else 0.0
            t1 = min(length[i], frac[run[-1]] * length[i] + step / 2) if run[-1] != first[i] + counts[i] - 1 \
                else length[i]
            c = float(np.median(centre[run]))
            out_s.append(np.r_[segs[i, :2] + t0 * u[i] + c * nrm[i], segs[i, :2] + t1 * u[i] + c * nrm[i]])
            out_w.append(float(np.median(width[run])))
    return np.array(out_s).reshape(-1, 4), np.array(out_w), split


def _group_collinear(segs: np.ndarray, widths: np.ndarray, split: float) -> list[np.ndarray]:
    """Union of stroke-centred segments (:func:`_strokes`) on one infinite line and of one width class (both edges of
    a stroke, its pieces, tile duplicates). Two pieces belong together when their centre lines coincide within their
    own half widths (a parallel line a millimetre away is another line however wide the page's widest stroke) and
    their widths are one class (a thin extension line collinear with a thick outline stays apart)."""
    n = len(segs)
    d = segs[:, 2:] - segs[:, :2]
    length = np.hypot(d[:, 0], d[:, 1])
    theta = np.mod(np.arctan2(d[:, 1], d[:, 0]), math.pi)
    tbin = np.floor(np.degrees(theta)).astype(int) % 180
    mid = (segs[:, :2] + segs[:, 2:]) / 2
    by_bin: dict[int, list[int]] = {}
    for i in range(n):
        by_bin.setdefault(int(tbin[i]), []).append(i)
    extent = float(np.abs(segs).max()) if n else 0.0
    w_top = float(widths.max()) if n else 0.0

    def dist(i: int, j: int) -> float:
        u = d[i] / length[i]
        nrm = np.array([-u[1], u[0]])
        return max(abs(float(np.dot(segs[j, :2] - segs[i, :2], nrm))),
                   abs(float(np.dot(segs[j, 2:] - segs[i, :2], nrm))))

    def pairs() -> Iterator[tuple[int, int]]:
        for b, members in by_bin.items():
            # candidates within ±2° of direction; rho of every midpoint at this bin's angle (no wrap or sign issue), so
            # a collinear partner lies within the tolerance plus the drift of half a bin's angle over the page
            near = np.array([k for db in range(-2, 3) for k in by_bin.get((b + db) % 180, [])])
            tc = math.radians(b + 0.5)
            nb = np.array([-math.sin(tc), math.cos(tc)])
            rho = mid[near] @ nb
            order = np.argsort(rho)
            near, rho = near[order], rho[order]
            window = max(1.5, 0.5 * w_top) + extent * math.sin(math.radians(0.5))
            for i in members:
                ri = float(mid[i] @ nb)
                lo, hi = np.searchsorted(rho, [ri - window, ri + window])
                for j in near[lo:hi]:
                    j = int(j)
                    if j <= i:
                        continue
                    dth = abs(theta[i] - theta[j])
                    dth = min(dth, math.pi - dth)
                    if dth > max(math.radians(1.0), math.atan2(2.0, min(length[i], length[j]))):
                        continue
                    wi, wj = widths[i], widths[j]
                    if not _same_width(wi, wj, split):
                        continue  # another width class
                    if max(dist(i, j), dist(j, i)) <= max(1.0, 0.25 * (wi + wj)):
                        yield i, j

    return [segs[g] for g in connected(n, pairs())]


def _inked(ink: np.ndarray, p: np.ndarray, u: np.ndarray, a: float, b: float) -> tuple[np.ndarray, np.ndarray]:
    """Abscissae a..b (1 px steps) of the centre line and whether each is inked (±1 px across)."""
    ts = np.arange(a, b, 1.0)
    nrm = np.array([-u[1], u[0]])
    hit = np.zeros(len(ts), bool)
    h, w = ink.shape
    for off in (-1.0, 0.0, 1.0):
        q = p + np.outer(ts, u) + off * nrm
        xi, yi = np.rint(q[:, 0]).astype(int), np.rint(q[:, 1]).astype(int)
        ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
        hit[ok] |= ink[yi[ok], xi[ok]] > 0
    return ts, hit


def _coverage(ink: np.ndarray, p: np.ndarray, u: np.ndarray, a: float, b: float) -> float:
    """Share of the centre line between abscissae a..b that is inked."""
    _, hit = _inked(ink, p, u, a, b)
    return float(hit.mean()) if len(hit) else 1.0


def _foreign(work: np.ndarray, p: np.ndarray, u: np.ndarray, a: float, b: float, width: float, w_max: float,
             split: float) -> bool:
    """Whether the inked gap a..b of a line is another stroke's: longer than any crossing, and along most of it the
    line work under the centre line (``work``: text, arrowheads and filled shapes taken out) is a stroke of another
    width class — a thick edge two thin extension lines continue. Ink is accounted once: a gap held by another
    stroke never joins this one."""
    ts = np.arange(a + 1.5, b - 1.0, 3.0)
    if b - a <= w_max + 2 or not len(ts):
        return False
    nrm = np.array([-u[1], u[0]])
    _, wd = _cross_sections(work, p + np.outer(ts, u), np.tile(nrm, (len(ts), 1)), w_max + 3)
    valid = wd[~np.isnan(wd) & ~_too_wide(wd, w_max)]  # type: ignore[arg-type]
    return 2 * len(valid) >= len(ts) and 2 * sum(not _same_width(float(v), width, split) for v in valid) > len(valid)


def _dots(work: np.ndarray, p: np.ndarray, u: np.ndarray, a: float, b: float, dot_max: float) -> list[list[float]]:
    """Short inked specks strictly inside a gap, clear of both its ends: the dots of a centre line (too short for a
    line detector)."""
    ts, hit = _inked(work, p, u, a, b)
    dots: list[list[float]] = []
    k = 0
    while k < len(ts):
        if hit[k]:
            e = k
            while e + 1 < len(ts) and hit[e + 1]:
                e += 1
            if k >= 2 and e <= len(ts) - 3 and ts[e] - ts[k] + 1 <= dot_max:
                dots.append([float(ts[k]), float(ts[e]) + 1.0])
            k = e + 1
        else:
            k += 1
    return dots


def _refine_line(norm: np.ndarray, thr: int, group: np.ndarray, w_max: float
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Centre line of a stroke from darkness profiles across it: (point, unit direction, abscissae of the profiles
    along the line, stroke width at each, the centre's offset from the fitted line at each)."""
    pts = np.r_[group[:, :2], group[:, 2:]]
    d = group[:, 2:] - group[:, :2]
    lw = np.hypot(d[:, 0], d[:, 1])
    ang = np.arctan2(d[:, 1], d[:, 0]) * 2
    u0 = np.array([np.average(np.cos(ang), weights=lw), np.average(np.sin(ang), weights=lw)])
    a0 = math.atan2(u0[1], u0[0]) / 2
    u = np.array([math.cos(a0), math.sin(a0)])
    c = pts.mean(axis=0)
    nrm = np.array([-u[1], u[0]])
    ts = []
    for s in group:
        t1, t2 = sorted((float(np.dot(s[:2] - c, u)), float(np.dot(s[2:] - c, u))))
        ts.append(np.arange(t1, t2, 3.0))
    tk = np.unique(np.round(np.concatenate(ts))) if ts else np.array([])
    if len(tk) > 600:
        tk = tk[np.linspace(0, len(tk) - 1, 600).astype(int)]
    if len(tk) < 2:
        return None
    half = w_max / 2 + 4
    offs = np.arange(-half, half + 0.25, 0.5)
    base = c + np.outer(tk, u)
    prof = 255.0 - sample(norm, base[:, 0:1] + np.outer(np.ones(len(tk)), offs) * nrm[0],
                          base[:, 1:2] + np.outer(np.ones(len(tk)), offs) * nrm[1])
    dark = prof > 255 - thr
    centres, widths = [], []
    for j in range(len(tk)):
        run = _ink_runs(dark[j], len(offs) // 2)
        if run is None:
            continue
        lo, hi = run
        width = (hi - lo + 1) * 0.5
        if _too_wide(width, w_max) or lo == 0 or hi == len(offs) - 1:
            continue
        wts = prof[j, lo:hi + 1]
        centres.append(base[j] + float(np.dot(offs[lo:hi + 1], wts) / wts.sum()) * nrm)
        widths.append(width)
    if len(centres) < 2:
        return None
    arr = np.array(centres)
    p, ud, res = fit_line_robust(arr)
    if np.dot(ud, u) < 0:
        ud, res = -ud, -res
    return p, ud, (arr - p) @ ud, np.array(widths), res


#: A stroke is straight when its centre line bows by at most this from its chord (px, the sub-pixel precision of a
#: stroke centre) or by no more than its noise shows. A chord of an arc of radius r bows by L²/8r, so a piece of a
#: curve is told by its bow at any length, and a straight line passes at any length (a fixed "long line" length is a
#: property of neither, and of no resolution).
_STRAIGHT_PX = 0.5
#: A straight piece is only verified when it is long enough that the arcs drawings are made of (fillets, slot ends,
#: bends up to this radius) would bow it by _STRAIGHT_PX: sqrt(8 · R · _STRAIGHT_PX); a shorter piece may be a chord
#: of one and stays for the arc search.
_ARC_RADIUS_MM = 25.0


def _bow(ts: np.ndarray, res: np.ndarray, a: float, b: float) -> float | None:
    """How far a stroke's centre bows from its chord over abscissae a..b (px): the sagitta of a parabola fitted to the
    centres' offsets from the line, 0 when within :data:`_STRAIGHT_PX` or three standard errors of it; None when the
    piece is too short to tell (fewer than five cross-sections)."""
    sel = (ts >= a) & (ts <= b)
    if sel.sum() < 5:
        return None
    u, y = ts[sel] - (a + b) / 2, res[sel]
    m = np.c_[u * u, u, np.ones_like(u)]
    coef, *_ = np.linalg.lstsq(m, y, rcond=None)
    half2 = ((b - a) / 2) ** 2
    sag = abs(float(coef[0])) * half2
    sigma = float(np.std(y - m @ coef))
    spread = float(np.sqrt(((u * u - (u * u).mean()) ** 2).sum()))
    se = sigma / max(spread, 1e-9) * half2
    return sag if sag > max(_STRAIGHT_PX, 3 * se) else 0.0


def build_lines(segs: np.ndarray, norm: np.ndarray, ink: np.ndarray, work: np.ndarray, thr: int, w_max: float,
                mm_per_px: float, r_max: float = float(TILE_PX)) -> list[_Line]:
    """Collinear LSD pieces of one stroke width (:func:`_group_collinear`) → refitted lines. A gap inked in the page
    (``ink``: a junction, a crossing, text) is joined unless another stroke holds it (:func:`_foreign`); a real gap
    stays, with the dots found in it (``work``: other shapes removed); a regular run of dashes (and dots) becomes one
    dashed line. Each line carries its own width and
    whether its centre is straight (:func:`_bow`; a bow so slight that its circle is larger than ``r_max``, the
    largest arc looked for, is straight too)."""
    gap_max = _DASH_GAP_MAX_MM / mm_per_px
    dash_max = _DASH_MAX_MM / mm_per_px
    chord_min = math.sqrt(8 * _ARC_RADIUS_MM / mm_per_px * _STRAIGHT_PX)
    dot_max = _DOT_MAX_MM / mm_per_px
    min_len = max(6.0, 2.0 * w_max)
    lines: list[_Line] = []
    centred, widths, split = _strokes(segs, work, w_max)
    for group in _group_collinear(centred, widths, split):
        fit = _refine_line(norm, thr, group, w_max)
        if fit is None:
            continue
        p, u, ts, wd, res = fit

        def width(a: float, b: float) -> float:
            inside = wd[(ts >= a) & (ts <= b)]
            return float(np.median(inside if len(inside) else wd))

        def straight(a: float, b: float) -> bool:  # or so slightly bowed that no arc searched for could hold it
            trim = min(w_max + 3, (b - a) / 4)  # its ends may run on into a tangent arc
            if b - a - 2 * trim < chord_min:
                return False  # too short to show the bow of a fillet or a slot end: not verified
            bow = _bow(ts, res, a + trim, b - trim)
            return bow is not None and (bow == 0.0 or (b - a - 2 * trim) ** 2 / (8 * bow) > r_max)

        iv = sorted(tuple(sorted((float(np.dot(s[:2] - p, u)), float(np.dot(s[2:] - p, u))))) for s in group)
        pieces = [list(iv[0])]
        w_group = float(np.median(wd))
        for a, b in iv[1:]:
            last = pieces[-1]
            if a <= last[1] + 1.0 or (_coverage(ink, p, u, last[1], a) >= 0.8
                                      and not _foreign(work, p, u, last[1], a, w_group, w_max, split)):
                last[1] = max(last[1], b)
            else:
                if a - last[1] <= gap_max * 2 + dot_max:
                    pieces += _dots(work, p, u, last[1], a, dot_max)
                pieces.append([a, b])
        i = 0
        while i < len(pieces):
            j = i
            while (j + 1 < len(pieces) and pieces[j + 1][0] - pieces[j][1] <= gap_max
                   and pieces[j][1] - pieces[j][0] <= dash_max and pieces[j + 1][1] - pieces[j + 1][0] <= dash_max):
                j += 1
            chain = pieces[i:j + 1]
            gaps = [chain[k + 1][0] - chain[k][1] for k in range(len(chain) - 1)]
            if len(chain) >= 3 and max(gaps) <= 3 * max(min(gaps), 1.0):
                lines.append(_Line(p + chain[0][0] * u, p + chain[-1][1] * u, width(chain[0][0], chain[-1][1]),
                                   _dash_pattern(chain, gaps)))
                i = j + 1
                continue
            a, b = pieces[i]
            if b - a >= min_len:
                lines.append(_Line(p + a * u, p + b * u, width(a, b), straight=straight(a, b)))
            i += 1
    return lines


def _dash_pattern(chain: list[list[float]], gaps: list[float]) -> list[float]:
    """On/off lengths (px): ``[dash, gap]``, or ``[long, gap, short, gap]`` for a centre line (long dashes and dots).
    The end pieces of a longer chain may be cut short and are left out."""
    lengths = [b - a for a, b in (chain[1:-1] if len(chain) >= 5 else chain)]
    gap = float(np.median(gaps))
    longest = max(lengths)
    short = [x for x in lengths if x < 0.4 * longest]
    if short and len(short) < len(lengths):
        return [float(np.median([x for x in lengths if x >= 0.4 * longest])), gap, float(np.median(short)), gap]
    return [float(np.median(lengths)), gap]


@dataclass
class _Arc:
    cx: float
    cy: float
    r: float
    phis: np.ndarray  # inlier angles, paper orientation (CCW, y up), radians
    fit_px: float
    width: float = 0.0
    start: float = 0.0  # covered range, paper orientation, radians (set by :func:`refine_arc`)
    end: float = 0.0
    fit95_px: float = 0.0


#: RANSAC inlier distance from the circle, on stroke centre points (px): the raster uncertainty. An arc must bow at
#: least _MIN_SAGITTA_PX from its chord (beyond a pixel's noise) to be told from a straight piece.
_ARC_TOL_PX = RASTER_UNCERTAINTY_PX
_MIN_SAGITTA_PX = 2.0


def find_arcs(residual: np.ndarray, tiles: list[Tile], w_max: float, r_min: float) -> list[_Arc]:
    """RANSAC circles on the leftover edge chains (lines and circles already removed; stroke centre points from the
    distance-transform ridge), roughly merged across tiles (:func:`merge_arcs` again after refinement)."""
    rng = np.random.default_rng(0)
    found: list[_Arc] = []
    for t in tiles:
        tile = residual[t.y0:t.y1, t.x0:t.x1]
        n, labels, stats, _ = cv2.connectedComponentsWithStats(tile, connectivity=8)
        dt = cv2.distanceTransform(tile, cv2.DIST_L2, 5)
        ridge = (dt > 0) & (dt >= cv2.dilate(dt, np.ones((3, 3), np.uint8)))
        for lab in range(1, n):
            x, y, bw, bh, _ = stats[lab]
            if math.hypot(bw, bh) < max(12.0, 4 * w_max):
                continue
            ys, xs = np.nonzero((labels[y:y + bh, x:x + bw] == lab) & ridge[y:y + bh, x:x + bw])
            pts = np.c_[xs + x + t.x0, ys + y + t.y0].astype(np.float64)
            if len(pts) > 1500:
                pts = pts[rng.choice(len(pts), 1500, replace=False)]
            for _ in range(3):
                if len(pts) < 12:
                    break
                arc = _ransac_arc(pts, rng, r_min, max(t.x1 - t.x0, t.y1 - t.y0), w_max)
                if arc is None:
                    break
                found.append(arc[0])
                pts = pts[~arc[1]]
    return merge_arcs(found)


def merge_arcs(arcs: list[_Arc]) -> list[_Arc]:
    """One arc per circle: pieces of the same circle (a tile seam, a crossing line) are joined, their angles united."""
    merged: list[_Arc] = []
    for a in sorted(arcs, key=lambda a: -len(a.phis)):
        for m in merged:
            if same_circle(a.cx, a.cy, a.r, m.cx, m.cy, m.r):
                m.phis = np.r_[m.phis, a.phis]
                m.fit_px = max(m.fit_px, a.fit_px)
                m.start, extent = _arc_range(m.phis)
                m.end = (m.start + extent) % (2 * math.pi)
                break
        else:
            merged.append(a)
    return merged


def _ransac_arc(pts: np.ndarray, rng: np.random.Generator, r_min: float, r_max: float,
                w_max: float) -> tuple[_Arc, np.ndarray] | None:
    """The best supported arc among a chain's stroke-centre points. Only a circle that is an arc on its own counts:
    wide enough, long enough against the stroke, visibly bowed (a straight piece fits a huge circle) and covered
    by its points along its span (a circle through a few crossings is not) — so an arc is found in a chain that
    also holds straight strokes (a slot's sides, a fillet's tangent lines), however many points those have."""
    tol = _ARC_TOL_PX

    def arc_of(inl: np.ndarray, cx: float, cy: float, r: float) -> np.ndarray | None:
        if inl.sum() < 12 or not r_min <= r <= r_max:
            return None
        phis = np.arctan2(-(pts[inl, 1] - cy), pts[inl, 0] - cx)
        start, span = _arc_range(phis)
        if (math.degrees(span) < _MIN_ARC_SPAN_DEG or r * span < max(12.0, 4 * w_max)
                or r * (1 - math.cos(min(span, math.pi) / 2)) < _MIN_SAGITTA_PX):
            return None
        bins = max(1, int(r * span / 2))  # 2 px of arc per bin: its stroke points cover most of them
        hit = np.unique(np.minimum((np.mod(phis - start, 2 * math.pi) / span * bins).astype(int), bins - 1))
        return phis if len(hit) >= 0.6 * bins else None

    best: np.ndarray | None = None
    for _ in range(150):
        a, b, c = pts[rng.choice(len(pts), 3, replace=False)]
        d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-9:
            continue
        sa, sb, sc = a @ a, b @ b, c @ c
        ux = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d
        uy = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d
        r = math.hypot(a[0] - ux, a[1] - uy)
        if not r_min <= r <= r_max:
            continue
        inl = np.abs(np.hypot(pts[:, 0] - ux, pts[:, 1] - uy) - r) <= tol
        if (best is None or inl.sum() > best.sum()) and arc_of(inl, ux, uy, r) is not None:
            best = inl
    if best is None:
        return None
    cx, cy, r, _ = fit_circle(pts[best])
    inl = np.abs(np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r) <= tol
    phis = arc_of(inl, cx, cy, r)
    if phis is None:
        return None
    fit = float(np.abs(np.hypot(pts[inl, 0] - cx, pts[inl, 1] - cy) - r).max())
    return _Arc(cx, cy, r, phis, fit), inl


def _arc_range(phis: np.ndarray) -> tuple[float, float]:
    """(start, extent) in radians, CCW, of the arc covering the angles: the complement of their largest gap."""
    s = np.sort(np.mod(phis, 2 * math.pi))
    gaps = np.diff(np.r_[s, s[0] + 2 * math.pi])
    k = int(np.argmax(gaps))
    return float(s[(k + 1) % len(s)]), float(2 * math.pi - gaps[k])


def _wrap(a: float) -> float:
    """An angle difference in (-π, π]."""
    return (a + math.pi) % (2 * math.pi) - math.pi


def refine_arc(norm: np.ndarray, thr: int, arc: _Arc, w_max: float) -> _Arc | None:
    """Centre and radius refitted on the stroke pixels of the arc's inner 80 % (its ends blend into tangent lines);
    the covered range is the RANSAC one until :func:`snap_tangents` fixes the ends. An arc is round like a drawn
    circle (:func:`round_enough`) — the bow of a letter is not — whatever its size, up to the page's: a flatter
    "arc" is a straight stroke."""
    start, extent = _arc_range(arc.phis)
    c = refine_circle(norm, thr, arc.cx, arc.cy, arc.r, w_max, span=(start + 0.1 * extent, 0.8 * extent))
    if c is None or c.support < 0.6 or not round_enough(c.fit95_px, c.r) or c.r > max(norm.shape):
        return None
    return _Arc(c.cx, c.cy, c.r, arc.phis, c.fit_px, c.width, start, (start + extent) % (2 * math.pi), c.fit95_px)


def ink_range(norm: np.ndarray, thr: int, a: _Arc, w_max: float) -> None:
    """The arc's covered range as its ink shows it: from the range the fit found, on along the circle in both
    directions while the stroke's centre stays on it (within the raster uncertainty). The fit's own range is whatever
    its random sample covered; the stroke is the arc. (A tangent line's centre stays that close for a few pixels past
    the tangent point; :func:`snap_tangents` puts the end there.)"""
    start, extent = a.start, (a.end - a.start) % (2 * math.pi)
    step = 1.0 / max(a.r, 1.0)
    n = int(2 * math.pi / step)
    phi = start + np.arange(n) * step
    band = max(3.0, 1.5 * w_max + 2.0)
    offs = np.arange(-band, band + 0.25, 0.5)
    rr = a.r + offs
    prof = 255.0 - sample(norm, a.cx + np.outer(np.cos(phi), rr), a.cy - np.outer(np.sin(phi), rr))
    dark = prof > 255 - thr
    on = np.zeros(n, bool)
    for j in range(n):
        run = _ink_runs(dark[j], len(offs) // 2)
        if run is None or run[0] == 0 or run[1] == len(offs) - 1 or _too_wide((run[1] - run[0] + 1) * 0.5, w_max):
            continue
        wts = prof[j, run[0]:run[1] + 1]
        on[j] = abs(float(np.dot(offs[run[0]:run[1] + 1], wts) / wts.sum())) <= RASTER_UNCERTAINTY_PX
    k0, k1 = 0, min(int(extent / step), n - 1)
    while k1 + 1 < n and on[k1 + 1]:
        k1 += 1
    while k0 - 1 > k1 - n and on[k0 - 1]:
        k0 -= 1
    if k1 - k0 < n - 1:  # on the circle all round: the fit's range stands
        a.start, a.end = (start + k0 * step) % (2 * math.pi), (start + k1 * step) % (2 * math.pi)


def snap_tangents(lines: list[_Line], arcs: list[_Arc], w_max: float) -> None:
    """Where a line runs tangent into an arc, both end at the exact tangent point (the foot of the arc centre on the
    line): pixels cannot locate a tangency, the geometry can."""
    tol = w_max / 2 + 1.0
    for a in arcs:
        c = np.array([a.cx, a.cy])
        for ln in lines:
            if ln.dash is not None:
                continue
            d = ln.p2 - ln.p1
            u = d / np.linalg.norm(d)
            if abs(abs(float(np.dot(c - ln.p1, np.array([-u[1], u[0]])))) - a.r) > tol:
                continue
            foot = ln.p1 + float(np.dot(c - ln.p1, u)) * u
            phi = math.atan2(-(foot[1] - a.cy), foot[0] - a.cx)
            ds, de = _wrap(phi - a.start), _wrap(phi - a.end)
            if min(abs(ds), abs(de)) > math.radians(25):
                continue
            ends = [np.linalg.norm(ln.p1 - foot), np.linalg.norm(ln.p2 - foot)]
            k = int(np.argmin(ends))
            far = ln.p2 if k == 0 else ln.p1
            if ends[k] > max(3 * w_max, 0.5 * a.r) or abs(float(np.linalg.norm(far - c)) - a.r) <= tol:
                continue  # not near the tangent point, or a chord of the arc (both ends on the circle)
            if k == 0:
                ln.p1 = foot
            else:
                ln.p2 = foot
            if abs(ds) <= abs(de):
                a.start = phi % (2 * math.pi)
            else:
                a.end = phi % (2 * math.pi)


def snap_arrows(lines: list[_Line], blobs: list[_Blob], w_max: float) -> None:
    """An arrowhead whose tip meets a line across its axis (an extension line, the outline a leader points at) ends on
    that line's centre line, which is where the geometry says it ends: a tip located on the ink alone moves outward
    with any spread of the ink (by the spread over the sine of the half angle), a fitted centre line does not. Then
    a line that runs into an arrowhead along its axis ends at the arrow's tip (it runs under the arrowhead in the
    drawing; the arrowhead was taken out of the ink before the lines were found)."""
    for b in blobs:
        if b.kind != "arrow" or b.tip is None or b.direction is None:
            continue
        base = b.tip - b.size * b.direction
        best: tuple[float, np.ndarray] | None = None
        for ln in lines:
            d = ln.p2 - ln.p1
            length = float(np.linalg.norm(d))
            if length <= 0:
                continue
            u = d / length
            cross = float(u[0] * b.direction[1] - u[1] * b.direction[0])
            if abs(cross) < math.sin(math.radians(30)):
                continue  # along the arrow, not across it
            w = ln.p1 - base
            t = float(w[0] * u[1] - w[1] * u[0]) / -cross  # along the axis from the base to the line's centre
            along = float(np.dot(base + t * b.direction - ln.p1, u))
            if not 0.5 * b.size <= t <= b.size + w_max / 2 + 1 or not -w_max <= along <= length + w_max:
                continue
            if best is None or abs(t - b.size) < abs(best[0] - b.size):
                best = (t, base + t * b.direction)
        if best is not None:
            b.tip, b.size = best[1], best[0]
        for ln in lines:
            if ln.dash is not None:
                continue
            d = ln.p2 - ln.p1
            u = d / np.linalg.norm(d)
            if abs(u[0] * b.direction[1] - u[1] * b.direction[0]) > math.sin(math.radians(3)):
                continue
            foot = ln.p1 + float(np.dot(b.tip - ln.p1, u)) * u
            if np.linalg.norm(foot - b.tip) > w_max / 2 + 1:
                continue
            k = int(np.argmin([np.linalg.norm(ln.p1 - b.tip), np.linalg.norm(ln.p2 - b.tip)]))
            end = ln.p1 if k == 0 else ln.p2
            if (np.linalg.norm(end - b.tip) <= b.size + w_max + 2
                    and float(np.dot(end - base, b.direction)) >= -(w_max + 2)):
                if k == 0:
                    ln.p1 = foot
                else:
                    ln.p2 = foot


def _on_arc(p: np.ndarray, arc: _Arc, tol: float) -> bool:
    if abs(math.hypot(p[0] - arc.cx, p[1] - arc.cy) - arc.r) > tol:
        return False
    phi = math.atan2(-(p[1] - arc.cy), p[0] - arc.cx)
    margin = math.radians(10) + tol / arc.r  # LSD chords near a tangent point run a little past it
    extent = (arc.end - arc.start) % (2 * math.pi)
    return (phi - arc.start + margin) % (2 * math.pi) <= extent + 2 * margin


# --------------------------------------------------------------------------- #
# the page
# --------------------------------------------------------------------------- #


def _bg_kernel(s: float, w: int, h: int) -> int:
    """The flattening kernel: wider than any ink feature at ``s`` mm/px, and never under 1 % of the page (so a lying
    DPI tag cannot shrink it below the strokes)."""
    return max(int(_BG_KERNEL_MM / s), int(0.01 * max(w, h))) | 1


def _band_mm(sheet: Box4, side: str, stretch: tuple[float, float], to_mm: Any) -> tuple[float, float, float, float]:
    """The band of the sheet across a bent stretch of one frame side, in paper mm."""
    a0, a1 = stretch
    if side in ("top", "bottom"):
        corners = [(a0, sheet[1]), (a1, sheet[3])]
    else:
        corners = [(sheet[0], a0), (sheet[2], a1)]
    (x0, y0), (x1, y1) = (to_mm(p) for p in corners)
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _frame_on(rect: Rectified, norm: np.ndarray, thr: int) -> Frame | None:
    """The frame inside the sheet's border, or inside the image when no border was found."""
    rh, rw = norm.shape
    return find_frame(norm, thr, rect.sheet or (-0.5, -0.5, rw - 0.5, rh - 0.5))


def rectified(gray: np.ndarray, mode: Mode, sheet_size: str | None, info: ImageInfo
              ) -> tuple[Rectified, np.ndarray, int, Frame | None, float]:
    """The page rectified, flattened and its frame found: (page, flattened image, ink threshold, frame, the provisional
    mm per px the flattening used — refined once registered; the flattening only needs to be wide enough). A scan is
    levelled. A photo's quad is mapped to an A sheet's rectangle, landscape or portrait as its frame verifies: when no
    standard frame identifies a sheet on the first guess (:func:`_landscape`), the quad is rectified the other way too
    and kept so if a frame identifies one there. A photo without its sheet has no frame looked for: it is refused for
    that."""
    def flattened(rect: Rectified) -> tuple[Rectified, np.ndarray, int, Frame | None, float]:
        rh, rw = rect.image.shape
        dpi = info.dpi[0] if info.dpi and info.dpi[0] > 0 else DEFAULT_ASSUMED_DPI
        s0 = _sheet_scale(sheet_size, rw, rh) if mode == "photo" and sheet_size else 25.4 / dpi
        norm, thr = flatten(rect.image, _bg_kernel(s0, rw, rh))
        return rect, norm, thr, _frame_on(rect, norm, thr) if rect.sheet is not None or mode == "scan" else None, s0

    def verified(page: tuple[Rectified, np.ndarray, int, Frame | None, float]) -> bool:
        frame = page[3]
        return frame is not None and bool(identify_sheet(page[0].sheet, frame.box, aspect_measured=False))

    if mode == "scan":
        return flattened(rectify_scan(gray))
    page = flattened(rectify_photo(gray, sheet_size))
    sheet = page[0].sheet
    if sheet is not None and not verified(page):
        other = flattened(rectify_photo(gray, sheet_size, landscape=sheet[2] - sheet[0] < sheet[3] - sheet[1]))
        if verified(other):
            other[0].note += "; landscape or portrait as the frame verifies"
            page = other
    return page


def analyze_raster(image: Any, *, page_index: int, page_hash: str, image_info: ImageInfo, mode: Mode,
                   ocr: OcrEngine, sheet_size: str | None = None, tile_px: int = TILE_PX,
                   overlap_px: int = TILE_OVERLAP_PX) -> PageIR:
    """One raster page → :class:`PageIR` in paper mm: rectify (:func:`rectified`: level a scan, undo a photo's
    perspective), turn it upright (:func:`read_orientation`), register the sheet (:func:`register`: its size, scale,
    origin, orientation and planarity verdict), read the text, find the geometry, and put both in paper mm.

    ``image``: the decoded pixels as stored in the file (EXIF orientation not applied; ``image_info`` carries it and
    the DPI tag). ``mode``: ``scan`` (flat, possibly skewed) or ``photo`` (perspective; needs a visible sheet).
    ``sheet_size``: an ISO A sheet stated by the person (run option); a sheet registered by its border and a standard
    frame needs none. Profile limits met on the page are ``PageIR.conditions``. Raises :class:`RasterError` for a
    page that cannot be analysed (``page_too_large``)."""
    if sheet_size is not None and sheet_size not in ISO_A_MM:
        raise ValueError(f"sheet_size must be one of {', '.join(ISO_A_MM)}")
    gray = to_gray(image)
    h0, w0 = gray.shape
    if h0 * w0 > MAX_RASTER_PIXELS:
        raise RasterError("page_too_large", f"{w0} × {h0} px is above the {MAX_RASTER_PIXELS // 1_000_000} MP limit")
    t_orient = make_transform("image_px", "oriented_px", exif_matrix(image_info.exif_orientation, w0, h0),
                              version=RASTER_VERSION, note=f"EXIF orientation {image_info.exif_orientation}")
    rect, norm, thr, frame, s0 = rectified(orient(gray, image_info.exif_orientation), mode, sheet_size, image_info)
    del gray
    upright = None
    if rect.sheet is not None or mode == "scan":  # a photo without its sheet is refused for that
        upright = read_orientation(norm, thr, ocr, tile_px=tile_px, overlap_px=overlap_px,
                                   title_turn=title_block_turn(norm, thr, frame))
        if upright.turn and not upright.mirrored:
            rect, norm = turn_upright(rect, norm, upright.turn)
            frame = _frame_on(rect, norm, thr)
    rh, rw = rect.image.shape
    reg = register(rect, frame, upright, sheet_size, image_info, mode)
    s, (ox, oy) = reg.s, reg.origin
    if _bg_kernel(s, rw, rh) != _bg_kernel(s0, rw, rh):
        norm, thr = flatten(rect.image, _bg_kernel(s, rw, rh))
    del rect.image

    def to_mm(p: Any) -> P2:
        return (float((p[0] - ox) * s), float((oy - p[1]) * s))

    # text first: its boxes mask the ink the geometry is read from. A scan's glyphs are judged in its own pixels; a
    # photo's in the camera's (the rectification upsamples its far side)
    text: OcrResult = ocr.read(norm, min_glyph_px=SCAN_MIN_GLYPH_PX if mode == "scan" else 0, tile_px=tile_px,
                               overlap_px=overlap_px, mm_per_px=s)
    small, small_warnings = ([], []) if mode == "scan" else photo_small_glyphs(text.runs, rect.m)
    runs, lines, circles, arcs, blobs, unsure = _geometry(norm, thr, text.runs, tile_grid(rw, rh, tile_px, overlap_px),
                                                          s, text.glyphs)
    conditions = [*reg.conditions, *conditions_in_mm([*text.conditions, *small, *unsure], to_mm, None)]
    t_rect = make_transform("oriented_px", "rectified_px", rect.m, version=RASTER_VERSION,
                            residual_mm=reg.residual_mm, note=rect.note[:200])
    t_paper = make_transform("rectified_px", "paper_mm", affine(s, 0, -ox * s, 0, -s, oy * s),
                             version=RASTER_VERSION, note=f"{s:.6f} mm/px ({reg.status}), origin px {ox:.2f}, {oy:.2f}")
    paper = PaperScale(mm_per_px=s, status=reg.status, uncertainty_mm=reg.uncertainty_mm, note=reg.note[:200])
    spec = PageSpec(page_id=f"P-{page_index + 1}", index=page_index, page_hash=page_hash, kind="raster",
                    width_mm=reg.size_mm[0], height_mm=reg.size_mm[1], image=image_info,
                    transforms=[t_orient, t_rect, t_paper], paper_scale=paper,
                    warnings=_cap([*reg.refusals, *reg.warnings], 50))
    ir = _primitives(spec, to_mm, s, runs, lines, circles, arcs, blobs)
    return ir.model_copy(update={
        "uncertainty_mm": reg.uncertainty_mm, "conditions": coalesce_conditions(conditions), "calls": text.calls,
        "warnings": _cap([*text.warnings, *small_warnings], 200),
        "versions": {"raster": RASTER_VERSION, "opencv": cv2.__version__, **text.versions}})


def photo_small_glyphs(runs: list[OcrRun], m: list[float]) -> tuple[list[OcrCondition], list[str]]:
    """DR-P1 wants a photo's key glyphs at least :data:`PHOTO_MIN_GLYPH_PX` *actual* pixels high. The rectified page
    upsamples the photo's far side, so each run's height is taken back to the camera's pixels through the
    rectification's local scale across its reading direction (``m``: oriented px → rectified px), and a run below
    the limit is a ``glyph_below_min`` condition over it. The height is the run's capital height from its glyph ink
    (``cap_px``, as a scan's), never the reader's box, which brackets and descenders make taller."""
    small = []
    for r in runs:
        x0, y0, x1, y1 = r.box
        across = np.array([0.0, 1.0]) if r.angle == 0 else np.array([1.0, 0.0])
        local = float(np.linalg.norm(source_jacobian(m, ((x0 + x1) / 2, (y0 + y1) / 2)) @ across))
        h = (r.cap_px or r.height_px) * local
        if h < PHOTO_MIN_GLYPH_PX:
            small.append(OcrCondition("glyph_below_min", r.box, f"{h:.0f} camera px < {PHOTO_MIN_GLYPH_PX} px"))
    return small, ([f"{len(small)} text run(s) below the minimum glyph height {PHOTO_MIN_GLYPH_PX} px in the photo's "
                    "own pixels: outside the profile"] if small else [])


def _primitives(spec: PageSpec, to_mm: Any, s: float, runs: list[OcrRun], lines: list[_Line],
                circles: list[_Circle], arcs: list[_Arc], blobs: list[_Blob]) -> PageIR:
    """The page's text and geometry (rectified px) as IR primitives in paper mm, ids in a stable order."""
    ids = iter(range(1, 10_000_000))
    segments = []
    for ln in sorted(lines, key=lambda ln: (round(float(min(ln.p1[1], ln.p2[1])), 1),
                                            round(float(min(ln.p1[0], ln.p2[0])), 1))):
        segments.append(Seg(id=f"g{next(ids)}", origin="raster", p1=to_mm(ln.p1), p2=to_mm(ln.p2),
                            width_mm=round(ln.width * s, 4),
                            dash=[round(v * s, 3) for v in ln.dash] if ln.dash else None,
                            source_ref=f"px {ln.p1[0]:.0f},{ln.p1[1]:.0f}-{ln.p2[0]:.0f},{ln.p2[1]:.0f}"))
    arc_prims = []
    for c in sorted(circles, key=lambda c: (round(c.cy, 1), round(c.cx, 1))):
        arc_prims.append(ArcP(id=f"g{next(ids)}", origin="raster", center=to_mm((c.cx, c.cy)), radius=c.r * s,
                              full=True, width_mm=round(c.width * s, 4), fit_error_mm=round(c.fit_px * s, 4),
                              source_ref=f"px circle {c.cx:.1f},{c.cy:.1f} r{c.r:.1f}"))
    for a in sorted(arcs, key=lambda a: (round(a.cy, 1), round(a.cx, 1))):
        arc_prims.append(ArcP(id=f"g{next(ids)}", origin="raster", center=to_mm((a.cx, a.cy)), radius=a.r * s,
                              start_deg=round(math.degrees(a.start) % 360, 3),
                              end_deg=round(math.degrees(a.end) % 360, 3), width_mm=round(a.width * s, 4),
                              fit_error_mm=round(a.fit_px * s, 4),
                              source_ref=f"px arc {a.cx:.1f},{a.cy:.1f} r{a.r:.1f}"))
    filled, arrows = [], []
    for b in sorted(blobs, key=lambda b: tuple(np.round(b.points.mean(axis=0), 1)[::-1])):
        if b.kind == "arrow":
            assert b.tip is not None and b.direction is not None
            arrows.append(Arrow(id=f"g{next(ids)}", origin="raster", tip=to_mm(b.tip),
                                direction=(float(b.direction[0]), float(-b.direction[1])), size_mm=b.size * s,
                                source_ref=f"px arrow {b.tip[0]:.1f},{b.tip[1]:.1f}"))
        else:
            filled.append(FilledP(id=f"g{next(ids)}", origin="raster", points=[to_mm(p) for p in b.points]))
    texts = [text_run(r, f"g{next(ids)}", to_mm, s) for r in runs]
    return PageIR(page=spec, segments=segments, arcs=arc_prims, filled=filled, arrows=arrows, texts=texts)


def render_underlay(image: Any, page: PageSpec, dpi: float = VECTOR_RENDER_DPI) -> tuple[bytes, Transform, int, int]:
    """The page as its sheet's underlay: the stored pixels (``image`` as given to :func:`analyze_raster`) resampled
    through the page's own transform chain (EXIF orientation, deskew / photo homography, mm per px) onto a grayscale
    paper raster at ``dpi``, so the underlay of a raster page is placed exactly like a vector page's render. Returns
    the PNG, the ``render_px → paper_mm`` transform (pixel edges at integers, top-left origin, like
    :func:`app.recognition.source.render_transform`) and the pixel size."""
    to_paper = page.transform("image_px", "paper_mm")
    if to_paper is None:
        raise ValueError("the page has no image_px → paper_mm transform")
    a = 25.4 / dpi
    w, h = max(1, math.ceil(page.width_mm / a - 1e-9)), max(1, math.ceil(page.height_mm / a - 1e-9))
    if w * h > MAX_RASTER_PIXELS:
        raise RasterError("page_too_large", f"a {dpi:g} dpi underlay needs {w * h} pixels")
    render = make_transform("render_px", "paper_mm", affine(a, 0, 0, 0, -a, page.height_mm), version=RASTER_VERSION,
                            note=f"{dpi:g} dpi underlay of the rectified page")
    centre = affine(1, 0, 0.5, 0, 1, 0.5)  # OpenCV destination pixel centres → render_px pixel edges
    m = np.array(matmul(to_paper.inverse, matmul(render.m, centre)), dtype=np.float64).reshape(3, 3)
    out = cv2.warpPerspective(to_gray(image), m, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    return encode_png(out), render, w, h


def _box_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _covers(box: tuple[float, float, float, float], parts: np.ndarray) -> bool:
    """Whether a reader's box holds the middle of every box of ``parts`` ((n, 4) px)."""
    mx, my = (parts[:, 0] + parts[:, 2]) / 2, (parts[:, 1] + parts[:, 3]) / 2
    return bool(((mx >= box[0]) & (mx <= box[2]) & (my >= box[1]) & (my <= box[3])).all())


def _ring_label(labels: np.ndarray, c: _Circle) -> int:
    """The ink component the circle's stroke belongs to (the one holding most of it), 0 when none does."""
    phi = np.linspace(0, 2 * math.pi, 72, endpoint=False)
    xs = np.clip(np.rint(c.cx + c.r * np.cos(phi)).astype(int), 0, labels.shape[1] - 1)
    ys = np.clip(np.rint(c.cy - c.r * np.sin(phi)).astype(int), 0, labels.shape[0] - 1)
    found = labels[ys, xs]
    found = found[found > 0]
    if not len(found):
        return 0
    vals, counts = np.unique(found, return_counts=True)
    k = int(np.argmax(counts))
    return int(vals[k]) if counts[k] >= 0.5 * len(phi) else 0


#: The characters a reader writes for a ring-shaped glyph: a reading covers a ring as a glyph only with one of them
RING_CHARS = frozenset("OoØø⌀0°º")
#: A ring's centre is marked when ink runs along this share of a ray from its centre to its rim (a dashed centre line
#: may cross the centre in a gap), on all four rays at right angles: two centre lines crossing (a slash through a Ø
#: is two rays, an O none)
_CENTRE_RAY_INK = 0.25


def _centre_rays(ink: np.ndarray, c: _Circle) -> int:
    """How many of four rays at right angles from the ring's centre to its rim carry ink (the best turn of the four):
    a drawn hole's centre lines cross there, a glyph's ring is empty or slashed."""
    t = np.linspace(0.1, 0.9, 16) * max(c.r - c.width / 2, 1.0)
    best = 0
    for turn in np.radians(np.arange(0.0, 90.0, 5.0)):
        rays = 0
        for k in range(4):
            a = turn + k * math.pi / 2
            xs = np.clip(np.rint(c.cx + t * math.cos(a)).astype(int), 0, ink.shape[1] - 1)
            ys = np.clip(np.rint(c.cy - t * math.sin(a)).astype(int), 0, ink.shape[0] - 1)
            rays += float((ink[ys, xs] > 0).mean()) >= _CENTRE_RAY_INK
        best = max(best, rays)
    return best


def _in_pattern(circles: list[_Circle]) -> list[bool]:
    """Per circle: whether it is one of three or more equal rings at one pitch along a line, set apart by at least
    half a ring (a row of holes; the letters of a word stand closer and are not all rings)."""
    if len(circles) < 3:
        return [False] * len(circles)
    xy = np.array([(c.cx, c.cy) for c in circles], dtype=np.float64)
    r = np.array([c.r for c in circles], dtype=np.float64)
    out = np.zeros(len(circles), bool)
    for i in range(len(circles)):
        same = np.abs(r - r[i]) <= 0.1 * r[i]
        dist = np.hypot(*(xy - xy[i]).T)
        for j in np.flatnonzero(same & (dist >= 3.0 * r[i]) & (dist <= 10.0 * r[i])):
            gap = np.hypot(*(xy - (2 * xy[j] - xy[i])).T)  # the next one at the same pitch
            k = int(np.argmin(np.where(same, gap, np.inf)))
            if gap[k] <= 0.3 * r[i]:
                out[[i, j, k]] = True
    return out.tolist()


def _loop_or_tail(glyphs: GlyphInk, lab: int, c: _Circle) -> bool:
    """The ring's own ink says it is a glyph: curved ink leaving it tangentially within about a loop's size (an 8's
    other loop is up to half again as large) — the other loop of an 8, the tail of a 6 or a 9. What a drawn circle has attached leaves it radially (an arrowhead and
    its leader, a centre line), is a straight stroke (an extension line tangent to it) or runs on far beyond it (a
    leader's landing), and is judged by its own shape, not by everything joined to it."""
    x0, y0, x1, y1 = glyphs.boxes[lab]
    ix0, iy0, ix1, iy1 = int(x0 + 0.5), int(y0 + 0.5), int(x1 + 0.5), int(y1 + 0.5)
    comp = glyphs.labels[iy0:iy1, ix0:ix1] == lab
    yy, xx = np.mgrid[iy0:iy1, ix0:ix1]
    rr = np.hypot(xx - c.cx, yy - c.cy)
    band = c.width / 2 + 1.5
    n, pieces, st, _ = cv2.connectedComponentsWithStats((comp & (np.abs(rr - c.r) > band)).astype(np.uint8),
                                                        connectivity=8)
    centre = np.array([c.cx, c.cy])
    for k in range(1, n):
        if st[k, cv2.CC_STAT_AREA] < 2 * c.width * c.width:
            continue
        sel = pieces == k
        pr = rr[sel]
        if np.median(pr) < c.r or pr.max() > 4.0 * c.r:
            continue  # inside the ring (a slash, a centre line), or running on beyond the other loop's size
        pts = np.c_[xx[sel], yy[sel]].astype(np.float64)
        if math.sqrt(max(float(np.linalg.eigvalsh(np.cov(pts.T))[0]), 0.0)) <= 0.35 * c.width + 0.7:
            continue  # a straight stroke (spread w / √12 across its axis)
        near = pts[pr <= c.r + band + max(2.0, 0.3 * c.r)]
        if len(near) < 3:
            continue
        radial = near.mean(axis=0) - centre
        radial /= max(float(np.linalg.norm(radial)), 1e-9)
        axis = np.linalg.eigh(np.cov(near.T))[1][:, -1]
        if abs(float(axis @ radial)) < 0.5:
            return True  # leaves the ring along its tangent
    return False


def separate_text_and_circles(ink: np.ndarray, runs: list[OcrRun], circles: list[_Circle], w_max: float, s: float,
                              glyphs: GlyphInk | None = None, line_work: np.ndarray | None = None
                              ) -> tuple[list[OcrRun], list[_Circle], np.ndarray, list[OcrCondition]]:
    """Text and circles decided together, each by evidence about itself (one ink accounting: :class:`GlyphInk`):

    - a circle larger than any glyph (the profile's glyph range), one whose centre lines cross in it
      (:func:`_centre_rays`) or one of a row of rings at one pitch (:func:`_in_pattern`) — drawn holes — is never
      one, whatever a reader read over it (a reading of a ring over a hole leaves a ``ring_read_as_text``
      condition);
    - a circle is a glyph when a reader's run covers it, reads a ring there (:data:`RING_CHARS`: a box that merely
      spans it is no reading of it) and it is no larger than the run's lettering (a Ø, an O, a °
      read), when its own ink says so (:func:`_loop_or_tail`: a loop of an 8, a 6 or a 9), or when it sits in a line
      of glyph ink beside two letters that are not rings, of a glyph's size (:func:`~app.recognition.ocr.glyph_ring`:
      a capital's or a small mark's) and tied to their words (:func:`~app.recognition.ocr.in_words`: the ° of 45°,
      an unread O) — unless a reader read that line whole without it (its box holds the letters, not the ring). A
      hole beside its label, a row of holes with a tag stay circles: what merely lies near a circle never decides it;
    - a run is line art a reader took for letters ("OO" on two holes) when its glyph ink is only bare rings (rings
      with no glyph content) — two or more, or one larger than the page's other lettering;
    - the text ink — the glyph components of the runs kept, of every line of glyph ink (:meth:`GlyphInk.text`) and of
      the glyph rings — is returned as a mask (one pixel of rim): no line, arc or arrowhead is looked for in it, and a
      kept circle's ink is never in it. Masking is by ink, never by a reader's box, so a line or an arrowhead passing
      through a word's box survives;
    - a plain ring (no centre lines, no slash) made a glyph without its own ink saying so is as much a hole beside the
      text as a letter, unless it is placed as only a glyph is (a small mark off its line's middle — a ° high, an o
      low — or a ring between letters of one word): it leaves a ``ring_read_as_text`` condition over it (returned
      last), so no hole is erased unsaid.

    ``glyphs``: the reader's glyph ink when the caller has it (else measured on ``ink``); ``line_work``: ink the
    geometry already owns (arrowheads): a glyph component touching it is the line it ends, never text."""
    if glyphs is None or glyphs.labels.shape != ink.shape:
        glyphs = glyph_ink(ink, mm_per_px=s, ink=ink)

    def cbox(c: _Circle) -> tuple[float, float, float, float]:
        return (c.cx - c.r, c.cy - c.r, c.cx + c.r, c.cy + c.r)

    rings = [_ring_label(glyphs.labels, c) for c in circles]
    rays = [_centre_rays(ink, c) for c in circles]
    drawn = [n == 4 or row for n, row in zip(rays, _in_pattern(circles), strict=True)]
    content = [bool(lab) and 2 * c.r * s <= GLYPH_MAX_MM and _loop_or_tail(glyphs, lab, c)
               for c, lab in zip(circles, rings, strict=True)]
    bare = {lab for lab, own in zip(rings, content, strict=True) if lab and not own}
    diameter = {lab: 2 * c.r for c, lab in zip(circles, rings, strict=True) if lab}
    extents = [ink_extent(glyphs, r) for r in runs]
    caps = [ext[2] or r.height_px for r, ext in zip(runs, extents, strict=True)]
    line_art: set[int] = set()
    for i, (r, ext) in enumerate(zip(runs, extents, strict=True)):
        on = [m for m in ext[3] if m in bare]
        if not on or len(on) < len(ext[3]):
            continue
        others = [h for k, h in enumerate(caps) if k != i]
        if len(on) >= 2 or (others and max(diameter[m] for m in on) > SMALL_MARK * float(np.median(others))):
            line_art.add(i)
    text = [r for i, r in enumerate(runs) if i not in line_art]
    text_caps = [h for i, h in enumerate(caps) if i not in line_art]
    glyph_circles: set[int] = set()
    unsure: list[OcrCondition] = []

    def unsure_ring(i: int, mid: float, cap: float, row: bool) -> None:
        """A plain ring made a glyph without its own ink saying so leaves a condition, unless it is placed as a glyph
        only is: a small mark off its line's middle (a ° high, an o low) or a ring between letters of one word."""
        c, k = circles[i], 0 if row else 1
        if rays[i] or (2 * c.r <= SMALL_MARK * cap and abs((c.cx, c.cy)[1 - k] - mid) >= 0.2 * cap):
            return
        box, b = cbox(c), glyphs.boxes
        others = (b[:, 2] - b[:, 0] <= 1.5 * cap) & (b[:, 3] - b[:, 1] <= 1.5 * cap)  # glyphs and marks (a full
        others[[0, rings[i]]] = False  # stop, a hyphen) on its line, not the ring's own ink
        on = others & (b[:, 1 - k] < mid + cap) & (b[:, 3 - k] > mid - cap)
        before, after = box[k] - b[on, k + 2], b[on, k] - box[k + 2]
        if ((before > -0.2 * cap) & (before < WORD_SPACE * cap)).any() and \
                ((after > -0.2 * cap) & (after < WORD_SPACE * cap)).any():
            return
        unsure.append(OcrCondition("ring_read_as_text", cbox(c), f"a plain ring of Ø{2 * c.r * s:.1f} mm at the "
                                   "edge of a word: a hole beside the text or a letter"))

    for i, c in enumerate(circles):
        d, lab = 2 * c.r, rings[i]
        if d * s > GLYPH_MAX_MM:
            continue  # larger than any glyph: a reading over it is a misreading of line art
        covering = [(r, h) for r, h in zip(text, text_caps, strict=True)
                    if _box_overlap(r.box, cbox(c)) >= 0.8 * d * d and d <= 1.5 * h]
        ring_read = next(((r, h) for r, h in covering if RING_CHARS & set(f"{r.tesseract}{r.model or ''}")), None)
        if drawn[i]:  # a hole (centre lines, a row); a reading of a ring over it took the hole for a letter
            if ring_read is not None:
                unsure.append(OcrCondition("ring_read_as_text", cbox(c), f"a hole of Ø{d * s:.1f} mm read as text"))
            continue
        if content[i]:
            glyph_circles.add(i)
            continue
        # a ring joined to more glyph ink (the bowl of a 5) is part of the glyph a covering reading read; a bare ring
        # is read only by a ring character
        joined = bool(lab) and bool((np.abs(glyphs.boxes[lab] - np.array(cbox(c))) > 0.25 * c.r + 1).any())
        reader = covering[0] if joined and covering else ring_read
        if reader is not None:
            glyph_circles.add(i)
            r, h = reader
            row = r.angle in (0, 180)
            if not joined:
                unsure_ring(i, (r.box[int(row)] + r.box[int(row) + 2]) / 2, h, row)
            continue
        for axis in ("row", "column"):
            g = int(glyphs.line_of[axis][lab]) if lab else -1
            if g < 0:
                continue
            line = glyphs.lines[axis][g]
            letters = [m for m in line if m != lab and m not in bare]
            cap = cap_height(glyphs, letters, axis) if len(letters) >= 2 else None  # type: ignore[arg-type]
            if cap is None or not glyph_ring(d, cap):
                continue  # no glyph's size: a hole beside the text
            a0, a1 = (glyphs.boxes[line, 0], glyphs.boxes[line, 2]) if axis == "row" else \
                (glyphs.boxes[line, 1], glyphs.boxes[line, 3])
            holes = np.array([m in bare and m != lab and not glyph_ring(diameter[m], cap) for m in line])
            if not in_words(a0, a1, np.array([m in letters for m in line]), cap, holes)[line.index(lab)]:
                continue  # not tied to a letter: beside the text, not in it
            if any((r.angle in (0, 180)) is (axis == "row") and _covers(r.box, glyphs.boxes[letters])
                   and not _covers(r.box, glyphs.boxes[[lab]]) for r in text):
                continue  # its line was read whole without it: the ring beside the text is graphics
            glyph_circles.add(i)
            k = int(axis == "row")
            unsure_ring(i, float(np.median((glyphs.boxes[letters, k] + glyphs.boxes[letters, k + 2]) / 2)), cap,
                        axis == "row")
            break
    kept = [c for i, c in enumerate(circles) if i not in glyph_circles]
    holes = {rings[i] for i in range(len(circles)) if i not in glyph_circles and rings[i]}
    text_labels: set[int] = {rings[i] for i in glyph_circles if rings[i]}
    for i, ext in enumerate(extents):
        if i not in line_art:
            text_labels |= ext[3]
    for axis in ("row", "column"):
        for g in glyphs.text(axis):  # type: ignore[arg-type]
            text_labels.update(g)
    text_labels -= holes
    if line_work is not None:
        text_labels -= set(np.unique(glyphs.labels[line_work]).tolist())
    mask = np.isin(glyphs.labels, np.array(sorted(text_labels), dtype=np.int64)).astype(np.uint8)
    return text, kept, cv2.dilate(mask, np.ones((3, 3), np.uint8)) > 0, unsure


def _geometry(norm: np.ndarray, thr: int, runs: list[OcrRun], tiles: list[Tile], s: float,
              glyphs: GlyphInk | None = None) -> tuple[list[OcrRun], list[_Line], list[_Circle], list[_Arc],
                                                       list[_Blob], list[OcrCondition]]:
    """The text runs kept, and the lines, circles, arcs and filled shapes of the flattened page. Circles are found
    first and settle which runs are text (:func:`separate_text_and_circles`); arrowheads are found next, on the ink
    before the text's glyph ink is masked (the mask never covers an arrowhead); then each kind found is taken out of
    the working ink before the next is looked for: lines, the arcs left over. ``glyphs``: the reader's glyph ink of
    this image, when it has one. Returns as well the conditions over rings read as text (a hole or a letter)."""
    ink = cv2.threshold(norm, thr - 1, 255, cv2.THRESH_BINARY_INV)[1]  # norm < thr
    w_thin, w_med, w_max = stroke_widths(ink, tiles)
    r_min = max(4.0, _MIN_CIRCLE_MM / s)
    erase = int(math.ceil(w_max)) + 3
    found = find_circles(ink, norm, thr, tiles, w_max, r_min)
    work = ink.copy()
    for c in found:
        cv2.circle(work, (round(c.cx * 16), round(c.cy * 16)), round(c.r * 16), 0, erase, cv2.LINE_8, 4)
    # arrowheads before the text: two arrowheads tip to tip are glyph-sized ink side by side like a word, but their
    # own geometry (a taper ending a line) says what they are, so no text mask covers one or the line it ends; a
    # filled blob in the text is the text's
    blobs = find_filled(norm, work, tiles, w_thin, w_max, _ARROW_MAX_MM / s)
    heads = np.zeros_like(work)
    for b in blobs:
        if b.kind == "arrow":
            cv2.fillPoly(heads, [np.round(b.points * 16).astype(np.int32)], 255, cv2.LINE_8, 4)
    runs, circles, text_ink, unsure = separate_text_and_circles(ink, runs, found, w_max, s, glyphs,
                                                                line_work=heads > 0)
    del heads
    work = ink.copy()
    for c in circles:
        cv2.circle(work, (round(c.cx * 16), round(c.cy * 16)), round(c.r * 16), 0, erase, cv2.LINE_8, 4)
    blobs = [b for b in blobs if b.kind == "arrow" or not text_ink[
        np.clip(np.round(b.points[:, 1]).astype(int), 0, work.shape[0] - 1),
        np.clip(np.round(b.points[:, 0]).astype(int), 0, work.shape[1] - 1)].any()]
    work[text_ink] = 0
    del text_ink
    for b in blobs:  # the line inside an arrowhead's thin tip goes with it
        poly = [np.round(b.points * 16).astype(np.int32)]
        cv2.fillPoly(work, poly, 0, cv2.LINE_8, 4)
        cv2.polylines(work, poly, True, 0, int(math.ceil(w_med)) + 2, cv2.LINE_8, 4)
    lines = build_lines(_lsd(work, tiles, max(6.0, 2.0 * w_med)), norm, ink, work, thr, w_max, s,
                        r_max=max(max(t.x1 - t.x0, t.y1 - t.y0) for t in tiles))
    del ink
    # what is left once the straight lines are out are arc chains (a solid line's ends stay: an arc may run tangent
    # out of it); a piece that is not straight may be a chord of an arc and stays for the arc search
    for ln in lines:
        length = float(np.linalg.norm(ln.p2 - ln.p1))
        if ln.dash is not None or ln.straight:
            trim = (ln.p2 - ln.p1) * (0.0 if ln.dash is not None else min(erase, length / 2) / length)
            cv2.line(work, _fixed(ln.p1 + trim), _fixed(ln.p2 - trim), 0, erase, cv2.LINE_8, 4)
    arcs = merge_arcs([a for raw in find_arcs(work, tiles, w_max, r_min)
                       if not any(same_circle(raw.cx, raw.cy, raw.r, c.cx, c.cy, c.r) for c in circles)
                       and (a := refine_arc(norm, thr, raw, w_max)) is not None])
    for a in arcs:  # the range its stroke covers and the circle refitted on it, until they agree (not a sample's)
        for _ in range(2):
            ink_range(norm, thr, a, w_max)
            extent = (a.end - a.start) % (2 * math.pi)
            c = refine_circle(norm, thr, a.cx, a.cy, a.r, w_max, span=(a.start + 0.1 * extent, 0.8 * extent))
            if c is None or c.support < 0.6 or c.r > max(norm.shape):
                break
            a.cx, a.cy, a.r, a.fit_px, a.width, a.fit95_px = c.cx, c.cy, c.r, c.fit_px, c.width, c.fit95_px
        ink_range(norm, thr, a, w_max)
    del work
    snap_tangents(lines, arcs, w_max)
    snap_arrows(lines, blobs, w_max)
    return runs, _without_chords(lines, arcs, w_max / 2 + 1.5), circles, arcs, blobs, unsure


def _without_chords(lines: list[_Line], arcs: list[_Arc], tol: float) -> list[_Line]:
    """The lines without the pieces of an arc's stroke a line detector cut out of it: a solid piece that meets an
    arc and whose ends and middle all lie on that arc or on a longer line (a chord across the tangent point) is part
    of them, not a line of its own. A geometric test: a line of any length is kept unless the arc holds it."""
    def on_line(q: np.ndarray, o: _Line) -> bool:
        d = o.p2 - o.p1
        t = float(np.clip(np.dot(q - o.p1, d) / max(float(d @ d), 1e-9), 0.0, 1.0))
        return float(np.linalg.norm(o.p1 + t * d - q)) <= tol

    out = []
    for ln in lines:
        pts = (ln.p1, ln.p2, (ln.p1 + ln.p2) / 2)
        near = [a for a in arcs if any(_on_arc(q, a, tol) for q in pts)]
        if ln.dash is None and near:
            length = float(np.linalg.norm(ln.p2 - ln.p1))
            longer = [o for o in lines if o is not ln and o.dash is None and float(np.linalg.norm(o.p2 - o.p1)) > length]
            if all(any(_on_arc(q, a, tol) for a in near) or any(on_line(q, o) for o in longer) for q in pts):
                continue
        out.append(ln)
    return out


def _fixed(p: np.ndarray) -> tuple[int, int]:
    """A point in OpenCV's 4-bit fixed point (drawing with ``shift=4``)."""
    return int(round(float(p[0]) * 16)), int(round(float(p[1]) * 16))




def _cap(items: list[str], limit: int) -> list[str]:
    items = [i[:500] for i in items]
    return items if len(items) <= limit else items[:limit - 1] + [f"... {len(items) - limit + 1} more"]
