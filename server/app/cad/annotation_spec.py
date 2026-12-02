"""Manufacturing annotation semantics shared by drafting, recognition, export and checks (task 10-29 design §2).

Values of record are decimal strings as written (``"20"``, ``"20.000"``, ``"+0.021"``, ``"0"``); comparisons go through
:class:`decimal.Decimal`, never floats, so ``0.021`` and ``0.21`` or ``20`` and ``20.000`` never collapse. A missing
field stays ``None``: nothing defaults to 0 and nothing is taken from "the last number". Fit codes keep their case
(``H7`` is a hole, ``h7`` a shaft); without an authorised ISO 286 table a fit code never turns into numbers. Ra and Rz
are different parameters and are never converted into each other.

The entity models that carry these semantics live in :mod:`app.cad.drafting` (``Dimension`` fields, ``Fcf``,
``Roughness``, ``Datum``); this module holds the value types, the field record of a recognised annotation and the
signature that invalidates an acceptance when its content changes.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

SPEC_VERSION = "partroute-annotation/1"

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)

DEC_PATTERN = r"^[+-]?(\d+(\.\d*)?|\.\d+)$"


def dec(s: str) -> Decimal:
    """The exact value of a decimal string (raises ValueError on anything else)."""
    try:
        v = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"not a decimal: {s!r}") from exc
    if not v.is_finite():
        raise ValueError(f"not a finite decimal: {s!r}")
    return v


def _check_dec(s: str) -> str:
    dec(s)
    return s


Dec = Annotated[str, Field(pattern=DEC_PATTERN, max_length=24), AfterValidator(_check_dec)]

FIT_PATTERN = r"^[A-Za-z]{1,2}\d{1,2}(/[A-Za-z]{1,2}\d{1,2})?$"


class Tolerance(BaseModel):
    """The tolerance of a size.

    - ``symmetric``: ``±t`` — ``upper = "+t"``, ``lower = "-t"``, t > 0;
    - ``deviation``: ``+0.021/0``, ``+0.033/+0.020``, ``-0.020/-0.041`` — signed ``upper`` ≥ ``lower`` (both may share a sign);
    - ``limits``: ``20.000–20.021`` — ``limit_upper`` > ``limit_lower`` as written (a reversed pair is invalid);
    - ``fit``: a fit code (case kept: ``H7``, ``h6``, ``H7/g6``), optionally with stated deviations in ``upper`` / ``lower``.
    """

    model_config = _CFG
    kind: Literal["symmetric", "deviation", "limits", "fit"]
    upper: Dec | None = None
    lower: Dec | None = None
    limit_upper: Dec | None = None
    limit_lower: Dec | None = None
    fit: str | None = Field(None, pattern=FIT_PATTERN)
    raw: str = Field("", max_length=200)

    @model_validator(mode="after")
    def _shape(self) -> Tolerance:
        k = self.kind
        has_dev = self.upper is not None or self.lower is not None
        has_lim = self.limit_upper is not None or self.limit_lower is not None
        if k in ("symmetric", "deviation"):
            if self.upper is None or self.lower is None or has_lim or self.fit is not None:
                raise ValueError(f"a {k} tolerance needs upper and lower deviations only")
            up, lo = dec(self.upper), dec(self.lower)
            if k == "symmetric" and not (up > 0 and lo == -up):
                raise ValueError("a symmetric tolerance needs upper = -lower > 0")
            if k == "deviation" and up < lo:
                raise ValueError("the upper deviation is below the lower deviation")
        elif k == "limits":
            if self.limit_upper is None or self.limit_lower is None or has_dev or self.fit is not None:
                raise ValueError("a limits tolerance needs limit_upper and limit_lower only")
            if dec(self.limit_upper) <= dec(self.limit_lower):
                raise ValueError("limit_upper must be above limit_lower")
        else:
            if self.fit is None or has_lim:
                raise ValueError("a fit tolerance needs a fit code (and optionally both deviations)")
            if has_dev:
                if self.upper is None or self.lower is None or dec(self.upper) < dec(self.lower):
                    raise ValueError("stated fit deviations need upper >= lower")
        return self


DimPrefix = Literal["", "Ø", "R", "SØ", "SR", "□", "M"]
DimUnit = Literal["mm", "in", "deg"]

GDT_SYMBOLS = ("straightness", "flatness", "circularity", "cylindricity", "profile_line", "profile_surface",
               "parallelism", "perpendicularity", "angularity", "position", "concentricity", "symmetry",
               "circular_runout", "total_runout")
GdtSymbol = Literal["straightness", "flatness", "circularity", "cylindricity", "profile_line", "profile_surface",
                    "parallelism", "perpendicularity", "angularity", "position", "concentricity", "symmetry",
                    "circular_runout", "total_runout"]
#: ISO 1101 glyphs (display / parsing aid; the symbol name is the value of record).
GDT_GLYPHS: dict[str, str] = {
    "straightness": "⏤", "flatness": "⏥", "circularity": "○", "cylindricity": "⌭", "profile_line": "⌒",
    "profile_surface": "⌓", "parallelism": "∥", "perpendicularity": "⟂", "angularity": "∠", "position": "⌖",
    "concentricity": "◎", "symmetry": "⌯", "circular_runout": "↗", "total_runout": "⌰",
}
MaterialCondition = Literal["M", "L"]
GDT_MODIFIERS = ("P", "F", "T", "U", "E", "CZ", "ST")
GdtStandard = Literal["ISO1101", "ASME_Y14.5", "unknown"]


class DatumRef(BaseModel):
    """One datum of a feature control frame, in frame order (A|B|C ≠ B|A|C)."""

    model_config = _CFG
    letter: str = Field(pattern=r"^[A-Z](-[A-Z])?$")
    material: MaterialCondition | None = None


ROUGHNESS_PARAMETER_PATTERN = r"^R(a|z|q|t|p|v|sm|max|y)$"
RoughnessProcess = Literal["any", "removal_required", "removal_prohibited"]
RoughnessLay = Literal["=", "⊥", "X", "M", "C", "R", "P"]
RoughnessStandard = Literal["ISO1302", "ISO21920", "GB/T131", "unknown"]

# --------------------------------------------------------------------------- #
# recognition field records
# --------------------------------------------------------------------------- #

FieldKind = Literal["dimension", "fcf", "roughness", "datum", "text", "title", "bom", "view_label", "scale"]
Binding = Literal["resolved", "ambiguous", "unbound", "stale", "unsupported", "not_applicable"]
FieldStatus = Literal["auto_accepted", "needs_review", "confirmed", "corrected", "rejected", "unsupported", "stale"]
#: Statuses whose content was accepted (by the gate or a person); a changed signature makes them ``stale``.
ACCEPTED = ("auto_accepted", "confirmed", "corrected")
TargetSub = Literal["circle", "arc", "edge", "start", "end", "center"]

BBox = tuple[float, float, float, float]


class ReaderOutput(BaseModel):
    """What one reader saw for a field: ``pdf_text`` (vector characters), ``tesseract``, ``model`` or ``person``."""

    model_config = _CFG
    reader: str = Field(max_length=40)
    version: str = Field("", max_length=120)
    text: str = Field("", max_length=400)
    score: float | None = None


class FieldEvidence(BaseModel):
    model_config = _CFG
    source_id: str = Field(max_length=40)
    page_id: str = Field(max_length=40)
    page_hash: str = Field("", max_length=64)
    view_id: str | None = Field(None, max_length=40)
    bbox: BBox  # paper mm of the page (origin lower-left of the visible page, y up)
    readers: list[ReaderOutput] = Field(default_factory=list, max_length=8)
    primitives: list[str] = Field(default_factory=list, max_length=64)  # PageIR primitive ids used (arrows, lines, text)


class TargetRef(BaseModel):
    """One target of a field: the entity, the sub-object it stands for (a line's ``start`` / ``end``, a circle, an
    edge) and the target's geometry signature as of the last save. Never an index (N18)."""

    model_config = _CFG
    entity_id: str = Field(max_length=40)
    sub: TargetSub | None = None
    signature: str = Field("", max_length=64)


class ReviewEvent(BaseModel):
    model_config = _CFG
    action: Literal["auto_accept", "confirm", "correct", "rebind", "reject", "invalidate"]
    by: str | None = None
    at: str | None = None
    reason: str = Field("", max_length=500)
    old: dict[str, Any] | None = None
    new: dict[str, Any] | None = None


class FieldRecord(BaseModel):
    """The recognition record of one annotation / text entity (``DraftState.recognition[entity_id]``)."""

    model_config = _CFG
    field_id: str = Field(pattern=r"^F-\d{1,6}$")
    entity_id: str = Field(max_length=40)
    kind: FieldKind
    raw: str = Field("", max_length=400)
    evidence: FieldEvidence
    normalized: dict[str, Any] = Field(default_factory=dict)
    candidates: list[dict[str, Any]] = Field(default_factory=list, max_length=8)
    #: The entity's ``refs`` with their sub-objects: the refs are the one store of targets of every field-bearing
    #: entity (annotations, texts, leaders), changed only by ``set_targets``; this list is rebuilt from them on every
    #: save (``drafting.refresh_recognition``) and never changed on its own. An unbound / ambiguous field has none.
    targets: list[TargetRef] = Field(default_factory=list, max_length=64)
    binding: Binding = "not_applicable"
    status: FieldStatus = "needs_review"
    critical: bool = False
    reasons: list[str] = Field(default_factory=list, max_length=20)
    #: The record signature its acceptance is bound to (None while it is not accepted).
    signature: str | None = Field(None, max_length=64)
    #: The record signature of the field as saved in this version (content, definition, targets, scale), refreshed on
    #: every save: a person's decision names the revision it was made on, and one made on a field that has changed
    #: since is refused (``field_changed``).
    revision: str | None = Field(None, max_length=64)
    review: list[ReviewEvent] = Field(default_factory=list, max_length=200)
    run_id: str | None = Field(None, max_length=40)


#: Paper-scale statuses that count toward an exact replica (design §0): vector ``exact``, a matched ISO ``paper_size``,
#: a person's ``calibrated``; ``metadata`` / ``assumed`` / ``unknown`` keep the page a draft.
TRUSTED_PAPER_SCALE = ("exact", "paper_size", "calibrated")
#: Where a view's scale comes from (design §0 "View scale"); ``calibrated`` = stated or confirmed by a person.
ViewScaleSource = Literal["stated", "derived", "calibrated", "assumed", "unknown"]
#: View-scale sources that count toward an exact replica.
TRUSTED_VIEW_SCALE = ("stated", "derived", "calibrated")

#: Reason namespaces (one per gate condition, fix-1 contract). A command settles only what it touched: an edit settles
#: ``text:`` / ``parse:`` when it states the field's whole content (the reasons name no single field), a rebind
#: recomputes ``binding:``; ``measure:`` is recomputed, ``scale:`` / ``support:`` stay (see :func:`field_status`).
#: ``info:`` notes never block.
CONTENT_REASONS = ("text:", "parse:")
BINDING_REASONS = ("binding:",)
MEASURE_REASONS = ("measure:",)
SCALE_REASONS = ("scale:",)
SUPPORT_REASONS = ("support:",)
INFO_REASONS = ("info:",)
#: ``support:page_<code>``: a page condition meets the field's evidence (the gate's condition 6). It is not an
#: unsupported construct: a person who confirms or corrects the field has read the source there and settles it.
PAGE_CONDITION_REASONS = ("support:page_",)
#: The page's paper scale as a field was read: ``scale:paper_scale_<status>`` (it did not count) and
#: ``scale:read_before_calibration`` (a person calibrated the page at another scale than it was read at). A person's
#: calibration of the page decides them again (``drafting.settle_paper_scale``).
PAPER_SCALE_REASONS = ("scale:paper_scale_", "scale:read_before_calibration")


def open_reasons(reasons: list[str]) -> list[str]:
    """The reasons that keep a field from acceptance (everything but ``info:`` notes)."""
    return [r for r in reasons if not r.startswith(INFO_REASONS)]


def without(reasons: list[str], prefixes: tuple[str, ...]) -> list[str]:
    return [r for r in reasons if not r.startswith(prefixes)]


def unsupported_constructs(reasons: list[str]) -> list[str]:
    """The ``support:`` reasons that name an unsupported construct (a page condition is not one)."""
    return [r for r in reasons if r.startswith(SUPPORT_REASONS) and not r.startswith(PAGE_CONDITION_REASONS)]


#: What last decided a field: the gate (recognition, or a page fact a person settled such as a calibration), or a
#: command — a person's confirm / correction / rebind, or any AI change (``ai``: never an acceptance).
Decider = Literal["gate", "confirm", "correct", "rebind", "ai"]


def field_status(reasons: list[str], decided_by: Decider = "gate") -> FieldStatus:
    """The one mapping from a field's reasons and what last decided it to its status (C1, used by the gate and every
    command). A person's confirm accepts the field as it is (``confirmed``). With nothing open, the gate's verdict is
    ``auto_accepted`` and a person's correction ``corrected``; a rebind never accepts (acceptance stays an explicit
    confirm), nor does an AI. An open field is ``unsupported`` while an unsupported construct is listed, else
    ``needs_review``."""
    if decided_by == "confirm":
        return "confirmed"
    if not open_reasons(reasons) and decided_by in ("gate", "correct"):
        return "auto_accepted" if decided_by == "gate" else "corrected"
    return "unsupported" if unsupported_constructs(reasons) else "needs_review"


#: Page-condition code prefix of a reader that failed or did not run (``recognition.ir.PageCondition``).
READER_FAILED = "reader_failed:"


class Tombstone(BaseModel):
    """A recognised entity a person deleted from a sheet's replica (``drafting.Sheet.deleted``): a later recognition
    merge onto that sheet, from any source, never brings it back (N17). ``entity`` is its dump as deleted, matched like
    a live entity (geometry, source primitive)."""

    model_config = _CFG
    entity: dict[str, Any]
    by: str | None = Field(None, max_length=120)
    at: str | None = Field(None, max_length=40)


class Acknowledgement(BaseModel):
    """A person's decision on a page condition: they looked at the page there and accept what was read under it."""

    model_config = _CFG
    by: str | None = Field(None, max_length=120)
    at: str | None = Field(None, max_length=40)
    note: str = Field("", max_length=500)


class LedgerCondition(BaseModel):
    """One front-end condition of a page (``PageIR.conditions``: a profile limit, a reader that failed or did not run —
    ``reader_failed:<reader>``), its box in paper mm (None: the whole page) and a person's acknowledgement. A page fact:
    it stays in the ledger; while it is not acknowledged it keeps the replica a draft."""

    model_config = _CFG
    code: str = Field(max_length=60)
    bbox: BBox | None = None
    detail: str = Field("", max_length=200)
    acknowledged: Acknowledgement | None = None

    def same(self, other: LedgerCondition) -> bool:
        """The same condition: the same code and box (an acknowledgement is kept only for that one, C1)."""
        if self.code != other.code or (self.bbox is None) != (other.bbox is None):
            return False
        return self.bbox is None or all(abs(a - b) <= 1e-6 for a, b in zip(self.bbox, other.bbox or ()))


class SheetView(BaseModel):
    """A recognised view placed on a sheet (``drafting.Sheet.views``) under the document's id, and the region it covers
    (paper mm). A view is its region: a later recognition run's views are matched to these by region, so a view id in
    the records (``evidence.view_id``, ``normalized.governs``, a view's scale record ``<sheet>/<view>``) names the same
    view across runs."""

    model_config = _CFG
    id: str = Field(pattern=r"^V\d{1,4}$")
    bbox: BBox


class PageLedgerEntry(BaseModel):
    """One page of a recognised source in a drawing version (``DraftState.recognition_pages``): its status in the run
    that placed it, the sheet it was placed on, its paper-scale status, the scale it was read at (``read_mm_per_px``:
    paper mm per pixel of its render, which a person's calibration of the render is compared with) and its front-end
    ``conditions``. What people did on the placed page (deletions, title / BOM edits) belongs to its sheet; a view's
    scale is its scale record."""

    model_config = _CFG
    source_id: str = Field(max_length=40)
    run_id: str | None = Field(None, max_length=40)
    page_index: int = Field(ge=0)
    page_id: str = Field(max_length=40)
    page_hash: str = Field("", max_length=64)
    status: Literal["succeeded", "needs_review", "failed", "canceled", "not_selected"]
    sheet_id: str | None = None
    paper_scale_status: str | None = Field(None, max_length=20)
    read_mm_per_px: float | None = Field(None, gt=0, le=1e4)
    error: str | None = Field(None, max_length=400)
    conditions: list[LedgerCondition] = Field(default_factory=list, max_length=200)

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        """Content saved before fix round 2: conditions were bare codes; view statuses lived here (now the scale
        records) and deletions too (moved onto the sheet by ``drafting.DraftState``)."""
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k not in ("views", "deleted")}
            data["conditions"] = [{"code": c} if isinstance(c, str) else c for c in data.get("conditions") or []]
        return data

    @property
    def readers_failed(self) -> list[str]:
        """The readers that failed or did not run on this page (from its conditions)."""
        return sorted({c.code[len(READER_FAILED):] for c in self.conditions if c.code.startswith(READER_FAILED)})

    @property
    def open_conditions(self) -> list[LedgerCondition]:
        """The conditions no person acknowledged (they keep the replica a draft)."""
        return [c for c in self.conditions if c.acknowledged is None]


def signature(data: Any) -> str:
    """sha256 of canonical JSON (sorted keys, no whitespace) — the content identity an acceptance is bound to."""
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
