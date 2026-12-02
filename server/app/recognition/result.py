"""The recognition result of one page (``PageResult``): what the assembler made of a :class:`~app.recognition.ir.PageIR`.

Stored as JSON by the run service (one blob per page) and turned into a drawing document by
:mod:`app.recognition.replica`, so it is self-contained and versioned:

- ``page``: the page spec (identity ``page_hash``, transforms, paper scale and its status);
- ``sheet``: sheet scale (= the main view's), paper size, title block and BOM as read;
- ``views``: object-geometry clusters with their label, per-view scale + ``scale_source`` + evidence, ``dimlfac``
  relative to the sheet scale and the paper → true-size model transform;
- ``entities``: DraftState entity dicts (``partroute-drafting/2`` field names) in **page-local model coordinates**
  (paper mm ÷ sheet scale, origin at the page's lower-left corner) with provisional ids ``R<n>``; the replica places
  them on their sheet and renumbers them;
- ``records``: one :class:`~app.cad.annotation_spec.FieldRecord` per recognised annotation / text, keyed to its
  entity by the provisional id, plus one ``scale`` record per view whose scale no text governs, keyed by the view id
  (``signature`` is set by the replica, after placement); every record stating a scale names the views it governs
  (``normalized.governs``, page view ids);
- ``conflicts`` (both values kept), ``open_questions``, ``unsupported`` constructs, ``warnings``;
- ``stats``: counts by status / kind / critical; ``versions``: assembler, grammar, contracts and front-end versions.

A result describes page content only, so a cached result serves any upload of an equal page: it carries no document
source id (``evidence.source_id`` is empty, conflict values have no source) and its page index / label are those of
the page it was computed for. The replica sets all three for the document it places the page in.

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..cad.annotation_spec import BBox, FieldRecord, ViewScaleSource
from .ir import PageCondition, PageSpec

RESULT_VERSION = "partroute-page-result/4"

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)

#: The view-scale sources and the trusted ones are defined once, with the page ledger that carries them.
ScaleSource = ViewScaleSource


class ScaleEvidence(BaseModel):
    """Why a view has its scale: the stated label / title-block text, the dimensions that derive it, or the view it
    inherits from (an unlabelled view is drawn at the sheet scale). ``conflict`` = stated and derived disagree."""

    model_config = _CFG
    stated_text: str | None = None
    stated_from: Literal["view_label", "title_block", "note"] | None = None
    stated_record: str | None = None  # provisional entity id of the stating text
    stated: float | None = None  # None with a stating text: nobody read it exactly, so it states nothing
    derived: float | None = None
    derived_support: list[str] = Field(default_factory=list)  # provisional dimension entity ids
    derived_residual: float | None = None  # max relative deviation of the supporting ratios
    inherited_from: str | None = None
    conflict: bool = False
    #: 25.4 × a preferred scale explains the dimensions of this view, whose scale is not stated: inch sizes written
    #: without a unit (a stated view needs no flag — an inch drawing contradicts its statement, ``conflict``).
    unit_ambiguous: bool = False
    #: Scale questions about this view that the page cannot settle (:mod:`app.recognition.views`):
    #: ``sheet_statements_disagree``, ``label_scale_unattached``, ``stated_scale_contradicted``. Each fails the gate's
    #: scale condition as ``scale:<code>`` for every field the view scales; an open question string is for people only.
    ambiguities: list[str] = Field(default_factory=list, max_length=20)


class View(BaseModel):
    model_config = _CFG
    id: str = Field(pattern=r"^V\d{1,3}$")
    kind: Literal["view", "section", "detail"] = "view"
    name: str | None = None  # label letters ("A", "B")
    label: str | None = None  # the label text as read
    bbox: BBox  # paper mm
    primitive_ids: list[str] = Field(default_factory=list)
    scale: float | None = Field(None, gt=0)  # paper mm per model mm (1:2 → 0.5); None = unknown
    ratio: tuple[str, str] | None = None  # exact stated / preferred ratio (num, den) when there is one
    scale_source: ScaleSource = "unknown"
    evidence: ScaleEvidence = Field(default_factory=ScaleEvidence)
    dimlfac: float = Field(1.0, gt=0)  # sheet scale ÷ view scale (displayed = measured × dimlfac)
    #: Paper mm → true-size model mm of this view (origin at the view bbox's lower-left corner), and its inverse.
    paper_to_model: list[float] = Field(min_length=9, max_length=9)
    model_to_paper: list[float] = Field(min_length=9, max_length=9)
    physical_subject: str | None = None  # never guessed across views in this profile


class SheetInfo(BaseModel):
    model_config = _CFG
    scale: float = Field(gt=0)  # used to place the page (1.0 when unknown)
    ratio: tuple[str, str] | None = None
    scale_source: ScaleSource = "unknown"
    main_view: str | None = None
    size: Literal["A4", "A3", "A2", "A1", "A0", "custom"] = "custom"
    orientation: Literal["landscape", "portrait"] = "landscape"
    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)
    title_block: dict[str, str] = Field(default_factory=dict)
    title_entities: dict[str, str] = Field(default_factory=dict)  # title field → provisional text entity id
    bom_columns: list[str] = Field(default_factory=list)
    bom: list[dict[str, str]] = Field(default_factory=list)


class PageResult(BaseModel):
    model_config = _CFG
    version: str = RESULT_VERSION
    page: PageSpec
    uncertainty_mm: float = Field(ge=0)
    sheet: SheetInfo
    views: list[View] = Field(default_factory=list)
    entities: list[dict[str, Any]] = Field(default_factory=list)
    records: list[FieldRecord] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    unsupported: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    #: The profile limits the front end found (``PageIR.conditions``): each one blocks the fields it meets.
    conditions: list[PageCondition] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    versions: dict[str, str] = Field(default_factory=dict)

    @property
    def needs_review(self) -> bool:
        """A critical field is not accepted, or the page could not be read completely: an unsupported construct, or a
        page condition (a profile limit; a whole-page one such as a reader that did not run blocks the page even
        when no field lies under it)."""
        return (any(r.critical and r.status != "auto_accepted" for r in self.records) or bool(self.unsupported)
                or bool(self.conditions))

    @property
    def status(self) -> Literal["succeeded", "needs_review"]:
        """The page's status in the run and in the page ledger (the one mapping from :attr:`needs_review`)."""
        return "needs_review" if self.needs_review else "succeeded"

    def summary(self) -> dict[str, Any]:
        """What the run keeps about the page besides the result blob (small, JSON)."""
        return {"kind": self.page.kind, "paper_scale_status": self.page.paper_scale.status,
                "sheet_scale_source": self.sheet.scale_source, "views": len(self.views), **self.stats,
                "unsupported": len(self.unsupported), "conflicts": len(self.conflicts), "warnings": len(self.warnings),
                "conditions": sorted({c.code for c in self.conditions})}


def page_stats(records: list[FieldRecord], entities: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts by status, kind and criticality (critical not accepted = the fields that keep the page a draft)."""
    return {
        "records": len(records),
        "entities": len(entities),
        "by_status": dict(sorted(Counter(r.status for r in records).items())),
        "by_kind": dict(sorted(Counter(r.kind for r in records).items())),
        "by_binding": dict(sorted(Counter(r.binding for r in records).items())),
        "entities_by_type": dict(sorted(Counter(str(e.get("type")) for e in entities).items())),
        "critical": sum(r.critical for r in records),
        "critical_open": sum(r.critical and r.status != "auto_accepted" for r in records),
    }
