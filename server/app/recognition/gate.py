"""The auto-accept gate (task 10-29 design §0, review D1): positive evidence, six typed conditions per field.

The assembler establishes what it knows about a field once (:class:`Evidence`: the text runs it consumed, the parse,
the candidates each target was chosen from, the measurement, the scales it rests on, unsupported constructs and the
page conditions under it); :func:`evaluate` decides which conditions apply to the field (from its kind, its
criticality and whether it is a general requirement — never from flags a caller sets) and turns the evidence into six
:class:`Condition` results:

1. ``text`` — every consumed run is exact (:attr:`~app.recognition.ir.TextRun.exact`: visible PDF text, or two raster
   readers agreeing), or the one disagreement geometry may settle (§3.4: a Ø / R prefix, corroborated by the circle /
   arc the dimension measures);
2. ``parse`` — the grammar explains the whole text (no residue, ambiguity, error); a critical note never carries
   manufacturing tokens, and a text never carries a reading only a symbol carries (a roughness without its symbol);
   no unexplained text touches the structure;
3. ``binding`` — every target was chosen from real candidates with a margin over the runner-up (:class:`Choice`), is
   emitted geometry, and an ``n×`` count found exactly n equal features;
4. ``measure`` — a dimension's measured value (geometry ÷ view scale) equals its nominal within the bound;
5. ``scale`` — the paper scale is trusted, and so is the view scale for every field whose value or target is read on
   the geometry (``stated`` / ``derived`` on a preferred ratio / ``calibrated``, no stated-vs-derived conflict);
6. ``support`` — no unsupported construct, and no page condition (a profile limit the front end found) meets the
   field's evidence.

A field is ``auto_accepted`` iff all six hold. Every condition is a positive check: it holds only on stated evidence
("not applicable" is a fact of the field kind, :func:`applies`), so nothing missing ever reads as acceptance. Reasons
are namespaced by the condition that failed (``text:``, ``parse:``, ``binding:``, ``measure:``, ``scale:``,
``support:``), plus ``info:`` notes that do not block. Model self-reported confidence never enters (N25).

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from ..cad.annotation_grammar import Parsed, semantic_tokens
from ..cad.annotation_spec import TRUSTED_PAPER_SCALE, TRUSTED_VIEW_SCALE, BBox, field_status
from .ir import PageCondition, TextRun
from .result import View

#: Field kinds bound to geometry (their targets are part of the value of record).
GEOMETRIC_KINDS = ("dimension", "fcf", "roughness", "datum")
#: Kinds whose content is critical by definition (design §0 "Critical fields").
CRITICAL_KINDS = ("dimension", "fcf", "roughness", "datum", "scale")
#: Evidence kind of a view's scale that no text states (derived from its dimensions, or unknown): its evidence is
#: those dimensions, not text — the text and parse conditions do not apply. Its record is a ``scale`` field.
VIEW_SCALE = "view_scale"
#: Kinds whose subject is not a feature: a scale statement and a view label scale views; a title-block or parts-list
#: cell states a requirement by its place (a general tolerance, a general roughness), like a general requirement.
UNTARGETED_KINDS = ("scale", "view_label", "title", "bom", VIEW_SCALE)
#: Readings only a symbol / frame carries: on a plain text (a leader, a free note) they are not that semantic.
_SYMBOL_ONLY = {"roughness": "roughness_without_symbol", "fcf": "fcf_without_frame"}

Status = Literal["auto_accepted", "needs_review", "unsupported"]


@dataclass(frozen=True)
class Condition:
    name: str
    ok: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Choice:
    """One choice a binder made among real candidates: what was chosen (``code``: ``extension_origin``,
    ``angular_ray``, ``surface``, ``text_assignment``, ``feature_of_size``, …), its cost and the runner-up's (paper mm:
    a geometric distance, or a text's placement cost), and the margin by which the runner-up must lose. ``cost`` None:
    no candidate at all (unbound)."""

    code: str
    cost: float | None
    runner_up: float | None = None
    margin: float = 0.0

    @property
    def unique(self) -> bool:
        return self.cost is not None and (self.runner_up is None or self.runner_up - self.cost > self.margin)


@dataclass(frozen=True)
class Binding:
    """What binding established: one :class:`Choice` per target (and per text assignment), structural ``issues``
    (an inconsistent dimension line, targets in several views, …) and ``count``: (stated n, equal features found) of
    an ``n×`` dimension."""

    choices: tuple[Choice, ...] = ()
    issues: tuple[str, ...] = ()
    count: tuple[int, int] | None = None


def binding_state(b: Binding) -> str:
    """``unbound`` when a target found no candidate (or nothing was chosen at all); ``ambiguous`` when a runner-up is
    within the margin of a choice, or an ``n×`` count is not met; else ``resolved``. The one definition: the gate's
    binding condition, the record's binding and the scale samples all read it."""
    if not b.choices or any(c.cost is None for c in b.choices):
        return "unbound"
    if any(not c.unique for c in b.choices) or (b.count is not None and b.count[0] != b.count[1]):
        return "ambiguous"
    return "resolved"


@dataclass(frozen=True)
class Scales:
    paper: str  # PaperScaleStatus of the page
    view: View | None = None
    sheet_source: str = "unknown"  # the sheet's scale source, for a field outside every view
    #: The scale questions of the statement the field is (``views.Statement.issues``: a label attached to no view).
    statement: tuple[str, ...] = ()


@dataclass
class Evidence:
    """Everything the assembler established about one field, typed — the gate's only input."""

    kind: str  # the field kind, or VIEW_SCALE
    critical: bool
    runs: Sequence[TextRun]
    parsed: Parsed | None
    scales: Scales
    binding: Binding = field(default_factory=Binding)
    #: A dimension's measured value vs its nominal; None when there was nothing to compare (no scale, no measured
    #: length, no nominal, a limits band too wide to verify).
    consistent: bool | None = None
    #: A requirement stated on its own for the other surfaces (ISO 1302 general roughness): no target by definition.
    general: bool = False
    #: §3.4: the prefix symbol ("Ø" / "R") one raster reader saw, and whether the measured geometry confirms it.
    corroborate: str | None = None
    corroborated: bool = False
    #: Structural parse issues (several parameter texts in one symbol, a GD&T symbol read from geometry that is not
    #: one of the known shapes, …) and ids of free text runs touching the structure that nothing explains.
    parse_issues: Sequence[str] = ()
    unexplained: Sequence[str] = ()
    unsupported: Sequence[str] = ()
    #: The page conditions that meet the field's evidence (its text, its strokes, its measured geometry, its targets).
    conditions: Sequence[PageCondition] = ()
    info: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Applies:
    """Which conditions a field is judged on, a fact of its kind (:func:`applies`)."""

    text: bool  # text and parse: the field's evidence is text
    binding: bool  # its value includes targets
    measure: bool  # a measured value is compared with its nominal
    view_scale: bool  # its value or targets are read on the geometry


def applies(ev: Evidence) -> Applies:
    """Text and parse apply to every field read from text (not to a view scale derived from dimensions); targets are
    part of a geometric field's value (unless it is a general requirement) and of a critical text's (a size or a
    requirement written on a leader or in the open), never of a scale, a view label or a title-block / parts-list
    cell; a dimension is measured; the view scale counts for geometric and critical fields."""
    geometric = ev.kind in GEOMETRIC_KINDS
    return Applies(text=ev.kind != VIEW_SCALE,
                   binding=(geometric and not ev.general)
                   or (ev.critical and not geometric and ev.kind not in UNTARGETED_KINDS),
                   measure=ev.kind == "dimension",
                   view_scale=geometric or ev.critical)


@dataclass(frozen=True)
class Verdict:
    conditions: tuple[Condition, ...]
    info: tuple[str, ...]
    #: The field's binding: :func:`binding_state` when targets apply or were chosen, else ``not_applicable``.
    binding: str

    @property
    def status(self) -> Status:
        """The one status mapping every command uses too (``annotation_spec.field_status``, the gate deciding)."""
        return field_status(self.reasons)  # type: ignore[return-value]  # the gate never confirms or corrects

    @property
    def reasons(self) -> list[str]:
        """Failing reasons (condition order) followed by the non-blocking notes."""
        out = [r for c in self.conditions for r in c.reasons]
        return list(dict.fromkeys(out + list(self.info)))


def _fail(name: str, *reasons: str) -> Condition:
    return Condition(name, False, tuple(f"{name}:{r}" for r in dict.fromkeys(reasons)))


def _pass(name: str) -> Condition:
    return Condition(name, True)


def _text(ev: Evidence, info: list[str]) -> Condition:
    if not ev.runs:
        return _fail("text", "no_text")
    bad: list[str] = []
    for i, run in enumerate(ev.runs):
        if run.exact:
            continue
        if i == 0 and ev.corroborate is not None and ev.corroborated:
            info.append(f"info:symbol_{'diameter' if ev.corroborate == 'Ø' else 'radius'}_corroborated_by_geometry")
            continue
        names = {r.reader for r in run.readers}
        if run.source == "pdf_text":
            bad.append("hidden_pdf_text")  # invisible PDF text (an OCR layer) is one reader, never the drawing's
        elif len(names) < 2:
            bad.append("single_reader")
        else:
            bad.append("readers_disagree")
    return _fail("text", *bad) if bad else _pass("text")


def _parse(ev: Evidence) -> Condition:
    p = ev.parsed
    if p is None:
        return _fail("parse", "nothing_parsed")
    out: list[str] = []
    if p.kind == "unknown":
        out.append("unknown")
    if p.residue:
        out.append("residue")
    out += p.ambiguities + p.errors
    if ev.kind == "text" and p.kind in _SYMBOL_ONLY:
        out.append(_SYMBOL_ONLY[p.kind])
    if ev.critical and p.kind == "note" and semantic_tokens(p.raw):
        out.append("semantic_tokens_in_note")
    out += list(ev.parse_issues)
    if ev.unexplained:
        out.append("unexplained_text_nearby")
    return _fail("parse", *out) if out else _pass("parse")


def _binding(ev: Evidence) -> Condition:
    b = ev.binding
    out = list(b.issues) + [f"{c.code}_ambiguous" for c in b.choices if c.cost is not None and not c.unique]
    state = binding_state(b)
    if state != "resolved":
        out.append(state)
    if b.count is not None and b.count[0] != b.count[1]:
        out.append("count_mismatch")
    return _fail("binding", *out) if out else _pass("binding")


def _measure(ev: Evidence) -> Condition:
    if ev.consistent is None:
        return _fail("measure", "measurement_unverifiable")
    return _pass("measure") if ev.consistent else _fail("measure", "measured_conflicts_nominal")


def _scale(ev: Evidence, view_scale: bool) -> Condition:
    s = ev.scales
    out: list[str] = []
    if s.paper not in TRUSTED_PAPER_SCALE:
        out.append(f"paper_scale_{s.paper}")
    if view_scale:
        v = s.view
        src = v.scale_source if v is not None else s.sheet_source
        if src not in TRUSTED_VIEW_SCALE:
            out.append(f"view_scale_{src}")
        if v is not None:
            if v.evidence.conflict:
                out.append("view_scale_conflict")
            if v.evidence.unit_ambiguous:
                out.append("unit_ambiguous")
            out += v.evidence.ambiguities
        out += s.statement
    return _fail("scale", *out) if out else _pass("scale")


def _support(ev: Evidence) -> Condition:
    out = list(ev.unsupported) + [f"page_{c.code}" for c in ev.conditions]
    return _fail("support", *out) if out else _pass("support")


def meets(a: BBox, b: BBox | None) -> bool:
    """Whether a page condition's box meets an evidence box (None = the whole page)."""
    return b is None or not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def evaluate(ev: Evidence) -> Verdict:
    """The six conditions of one field and its status: ``auto_accepted`` iff all hold; ``unsupported`` when an
    unsupported construct is among the failures; else ``needs_review``."""
    info = list(ev.info)
    ap = applies(ev)
    results = (_text(ev, info) if ap.text else _pass("text"),
               _parse(ev) if ap.text else _pass("parse"),
               _binding(ev) if ap.binding else _pass("binding"),
               _measure(ev) if ap.measure else _pass("measure"),
               _scale(ev, ap.view_scale), _support(ev))
    binding = binding_state(ev.binding) if ap.binding or ev.binding.choices else "not_applicable"
    return Verdict(results, tuple(dict.fromkeys(info)), binding)
