"""Standalone 2D drafting (W6): entity model, edit commands, rule checks, DXF export and DXF import.

A drawing document version holds a :class:`DraftState`: sheets (paper size, scale, title block, BOM table),
layers, entities with stable ids, block definitions, image underlays with their calibration, per-annotation
provenance, conflicts, assumptions and open questions. Model space is in millimetres, y up; a sheet border is
drawn at ``origin`` and covers ``paper size / scale`` model millimetres (1:2 → scale 0.5).

Entities (``type``): line, polyline (optional bulges), circle, arc, text, mtext, leader, dimension (linear /
aligned / angular / diameter / radius), hatch (closed loops, pattern or solid), insert (block reference) and the
manufacturing symbols fcf (GD&T frame), roughness and datum. Every entity has an ``origin``: ``source`` (faithfully
redrawn from a source file), ``ai`` (proposed by a model from text), ``person`` (drawn by a person) or
``generated``; ``modified`` marks a source / AI entity a person changed afterwards, so a faithful re-drawing and an
inferred reconstruction stay distinguishable.

Manufacturing semantics (version 2, task 10-29; value types in ``cad/annotation_spec``): a dimension carries its
nominal, prefix, ``n×`` count, tolerance (deviations / symmetric / limits / fit code, exact decimal strings), basic /
reference flags, suffix and unit; its label (``2×Ø<>H7 THRU``) and displayed text are composed from them, and an
explicit ``text_override`` stays a display override. Symbols and dimensions bind their targets by ``refs`` (ids,
never list positions). Version-1 content reads unchanged (every new field defaults empty; a dimension leaves its
semantic fields out of its dump while they are empty).

Annotation provenance (dimensions) keeps four things apart: the ``original`` reading displayed in the source
drawing (never rewritten), the ``measured`` value of the definition points (recomputed for every version), the
current ``override`` text and who set it (source / person / ai), and the ``assumption`` id when Turbo adopted a
value. A displayed number (or a nominal) that disagrees with the measurement is flagged ``reading_mismatch``.

Recognition records (``DraftState.recognition``, one field record per recognised entity, and the page ledger
``recognition_pages``): a field's targets are its entity's ``refs`` — annotations, texts and leaders alike (the
record's ``targets`` are rebuilt from them); :func:`refresh_recognition` runs on every save, stamps each record's
``revision``, turns an accepted record whose signature (content + full dimension definition or symbol anchor + refs
with their geometry + DIMLFAC and sheet scale) changed into ``stale`` and a binding whose target is gone into
``stale``; :func:`recognition_summary` says ``exact`` / ``draft`` (pages with their paper scale and unacknowledged
conditions, open conflicts, critical fields — every view's scale among them). The commands ``edit_annotation`` (source
correction, or a person's statement of a scale through any record that states one), ``drive_dimension`` (the one
geometry-driving edit: a diameter / radius sets its bound circles / arcs), ``set_targets`` (rebind: the one way refs
change), ``review_fields`` (a person's explicit confirm / reject per field) and ``acknowledge_condition`` (a person's
decision on a page condition) record review events; a command settles only what it touched, a decision may name the
field revision it was made on (a changed field is refused), and one function maps reasons and the deciding action to
a status (``annotation_spec.field_status``). When a person settles a fact fields were judged on — a page's paper
scale (``calibrate``, each time compared with the scale the page was read at) or a view's scale — the fields only the
gate decided are decided again on it (:func:`_settled`). A person's deletion of a recognised entity rejects its field or leaves a
tombstone on its sheet, and the sheet keeps what edits set on it (``Sheet.modified``), so a recognition merge never
undoes either.

Edit commands (:data:`Command`) are pure functions of the state; the service applies them to the base version
and saves the result as a new immutable version. :func:`check_rules` is the ``drafting.rules`` business check
(standard only; the service calls it through ``policy.run_check``). Structural validity
(:func:`validate_structure`: unique ids, known layers / blocks, finite coordinates, existing symbol targets) always
applies.

DXF export (:func:`export_dxf`, R2010, deterministic bytes) writes native editable entities. All five dimension
types are native DIMENSIONs; tolerances are DIMTOL / DIMTP / DIMTM / DIMTDEC or DIMLIM, a fit code is in the text
(``<>H7``); a GD&T frame is a native TOLERANCE (GDT font codes) with its LEADER; roughness / datum are inserts of
versioned symbol blocks (``PR_RGH_<process>``, ``PR_DATUM``) with one attribute per field. Every annotation carries
its exact spec as XDATA (base64 JSON), and a recognition draft a visible ``RECOGNITION DRAFT`` note. Constraints of
the DXF → DWG R2000 pipeline (``cad/dwg.py`` and its LibreDWG + ezdwg readbacks, verified empirically for W6 and
2026-10-29) are met by construction and reported in ``encoding``: hidden layers are written frozen (an "off" layer
does not read back in ezdwg), angular dimensions are two-line angular DIMENSIONs whose second line ends on the
dimension arc, per-dimension style variables go into derived dimension styles (LibreDWG keeps one XDATA application
per entity, so DSTYLE overrides would drop our ids), a rendered ``±`` is the ``%%p`` code, and title-block / BOM
values are plain TEXT. ATTRIB crashes the converter: the DWG is converted from a variant (``dwg_variant``) that
writes symbol attributes as TEXT tied by XDATA and names beyond ASCII as aliases. Our own entity ids and the sheet /
title-block / BOM roles travel as XDATA (application ``PARTROUTE``) so a re-import restores them.

DXF import (:func:`import_dxf`) maps supported entities (LINE, LWPOLYLINE / 2D POLYLINE, CIRCLE, ARC, TEXT,
MTEXT, LEADER, DIMENSION, HATCH, INSERT + block definitions, SOLID / TRACE as solid hatch, SPLINE / ELLIPSE as
flagged polyline approximations, ATTRIB values as texts, TOLERANCE as fcf, our symbol inserts as roughness / datum)
and lists every other object with its count as preserved / not preserved. Dimension readings come from
``cad/drawing_evidence`` (displayed text, measurement, DIMLFAC) so the redraw keeps the source reading next to the
measured value. A DIMTOL / DIMLIM tolerance becomes a structured tolerance whose decimal strings are derived from the
floats at DIMTDEC / DIMDEC digits (said in the reading); our XDATA spec restores the exact strings when writing it
reproduces the file's native representation (else the native reading is kept and listed).

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import base64
import io
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Literal, Union

import ezdxf
from ezdxf import const as dxfconst
from ezdxf.enums import TextEntityAlignment
from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_serializer,
                      model_validator)

from ..ai import limits
from . import annotation_spec as spec
from .dxf_write import fixed_metadata

DRAFTING_VERSION = "partroute-drafting/2"
APPID = "PARTROUTE"
MAX_COORD = 1.0e7
MAX_ENTITIES = 20_000
MAX_BLOCKS = 500
MAX_COMMANDS = 500
#: Sheets (and underlays: one page render per sheet) of one document. A recognition run places at most this many pages
#: (``recognition.profile.MAX_RUN_PAGES`` is this number).
MAX_SHEETS = 50
TOL = 1e-6
ATTACH_TOL = 0.05  # mm: a dimension definition point counts as attached within this distance of geometry
#: A person's calibration verifies the scale a page was read at only when its own resolution (a pixel at each of its
#: two points: 2 / their distance in px) is this fine — two scales agree within it (``recognition.profile``
#: ``SCALE_AGREE_REL``). A coarser one cannot tell the reading right from wrong.
CALIBRATION_RESOLUTION_REL = 0.005
DIMSTYLE = "PR_DRAFT"
TEXT_STYLE_NAME = "PR_TEXT"

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)

# DWG R2000 (code page ANSI_1252) cannot hold layer / block names beyond ASCII: the pipeline writes them as \U+
# escapes that neither reader decodes. The DWG therefore gets reversible ASCII aliases ("PRU$" + one "$XXXXX" per
# non-ASCII character); the DXF keeps the real names and the import decodes aliases back.
ALIAS_PREFIX = "PRU$"


def encode_name(name: str) -> str:
    if all(ord(ch) < 128 for ch in name):
        return name
    return ALIAS_PREFIX + "".join(ch if ord(ch) < 128 and ch != "$" else f"${ord(ch):05X}" for ch in name)


def decode_name(name: str) -> str:
    if not name.startswith(ALIAS_PREFIX):
        return name
    return re.sub(r"\$([0-9A-F]{5})", lambda m: chr(int(m.group(1), 16)), name[len(ALIAS_PREFIX):])


def needs_ascii_names(state: DraftState) -> bool:
    names = [lay.name for lay in state.layers] + [b.name for b in state.blocks]
    return any(encode_name(n) != n for n in names)


class DraftingError(ValueError):
    """A command or input that cannot be applied (structure, unknown id, invalid geometry). ``status``: the HTTP status
    it means — 422 (the input), 409 (the input was made on content that has changed since)."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None, *, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status = status


# --------------------------------------------------------------------------- #
# Entity model
# --------------------------------------------------------------------------- #


def _check_point(p: tuple[float, float]) -> tuple[float, float]:
    x, y = float(p[0]), float(p[1])
    if not (math.isfinite(x) and math.isfinite(y)) or abs(x) > MAX_COORD or abs(y) > MAX_COORD:
        raise ValueError(f"coordinate out of range: {p}")
    return (x, y)


Point = Annotated[tuple[float, float], AfterValidator(_check_point)]
Origin = Literal["source", "ai", "person", "generated"]
EntityId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:-]{0,39}$")]
_NAME_RE = r"^[^\s*<>/\\\":;?|=`,][^<>/\\\":;?*|=`,]{0,63}$"

LINETYPES: dict[str, tuple[list[float], str]] = {
    "CENTER": ([12.0, 8.0, -1.5, 1.0, -1.5], "Center ____ _ ____"),
    "HIDDEN": ([3.0, 2.0, -1.0], "Hidden __ __ __"),
    "DASHED": ([9.0, 6.0, -3.0], "Dashed ______  ______"),
    "PHANTOM": ([20.0, 12.0, -2.0, 2.0, -2.0, 2.0, -2.0], "Phantom ____ _ _ ____"),
    "DOT": ([2.0, 0.0, -2.0], "Dot . . . ."),
}
LINETYPE_NAMES = ("CONTINUOUS", *LINETYPES)
LINEWEIGHTS = (-3, -2, -1, 0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100, 106, 120, 140, 158, 200, 211)
HATCH_PATTERNS = ("ANSI31", "ANSI32", "ANSI33", "ANSI34", "ANSI35", "ANSI36", "ANSI37", "ANSI38", "NET", "DOTS")
FRAME_LAYERS = {"PR_FRAME": 7, "PR_TITLE": 7, "PR_BOM": 7}
NOTES_LAYER = "PR_NOTES"  # conflict notes (generated from the document's conflicts)


def _linetype(v: str | None) -> str | None:
    if v is None:
        return None
    up = v.strip().upper() or "CONTINUOUS"
    if up in ("BYLAYER", "BYBLOCK"):
        return None
    if up not in LINETYPE_NAMES:
        raise ValueError(f"linetype {v!r} is not one of {', '.join(LINETYPE_NAMES)}")
    return up


class Layer(BaseModel):
    model_config = _CFG
    name: str = Field(min_length=1, max_length=64, pattern=_NAME_RE)
    color: int = Field(7, ge=1, le=255)
    linetype: str = "CONTINUOUS"
    lineweight: int = -3
    visible: bool = True
    locked: bool = False
    description: str = Field("", max_length=200)

    @model_validator(mode="after")
    def _norm(self) -> Layer:
        self.linetype = _linetype(self.linetype) or "CONTINUOUS"
        if self.lineweight not in LINEWEIGHTS:
            raise ValueError(f"lineweight {self.lineweight} is not a DXF lineweight")
        return self


class _Ent(BaseModel):
    model_config = _CFG
    id: EntityId
    layer: str = Field("0", min_length=1, max_length=64)
    color: int | None = Field(None, ge=1, le=256)  # None = BYLAYER
    linetype: str | None = None  # None = BYLAYER
    origin: Origin = "person"
    modified: bool = False
    source_ref: str | None = Field(None, max_length=120)

    @model_validator(mode="after")
    def _lt(self) -> _Ent:
        self.linetype = _linetype(self.linetype)
        return self


class Line(_Ent):
    type: Literal["line"] = "line"
    p1: Point
    p2: Point


class Polyline(_Ent):
    type: Literal["polyline"] = "polyline"
    points: list[Point] = Field(min_length=2, max_length=5000)
    bulges: list[float] | None = None
    closed: bool = False

    @model_validator(mode="after")
    def _b(self) -> Polyline:
        if self.bulges is not None:
            if len(self.bulges) != len(self.points):
                raise ValueError("bulges must have one value per point")
            if not all(math.isfinite(b) and abs(b) <= 1e3 for b in self.bulges):
                raise ValueError("bulge out of range")
            if not any(self.bulges):
                self.bulges = None
        return self


class Circle(_Ent):
    type: Literal["circle"] = "circle"
    center: Point
    radius: float = Field(ge=0, le=MAX_COORD)


class Arc(_Ent):
    type: Literal["arc"] = "arc"
    center: Point
    radius: float = Field(ge=0, le=MAX_COORD)
    start_angle: float = Field(ge=-1e6, le=1e6)
    end_angle: float = Field(ge=-1e6, le=1e6)


class _Written(_Ent):
    """A text, mtext or leader. One that carries a recognised field (a note with manufacturing tokens, a size text
    without dimension lines, a leader's text) keeps its targets in ``refs`` like an annotation: the one store of a
    field's targets. A text without targets dumps exactly as in version 1."""

    refs: list[str] = Field(default_factory=list, max_length=64)

    @model_serializer(mode="wrap")
    def _lean_refs(self, handler: Any) -> dict[str, Any]:
        d = handler(self)
        if not d.get("refs"):
            d.pop("refs", None)
        return d


class Text(_Written):
    type: Literal["text"] = "text"
    insert: Point
    text: str = Field(max_length=limits.DRAFTING_TEXT_CHARS)
    height: float = Field(3.5, gt=0, le=10_000)
    rotation: float = Field(0.0, ge=-1e6, le=1e6)
    align: Literal["left", "center", "right"] = "left"


class MText(_Written):
    type: Literal["mtext"] = "mtext"
    insert: Point
    text: str = Field(max_length=limits.DRAFTING_MTEXT_CHARS)
    height: float = Field(3.5, gt=0, le=10_000)
    width: float | None = Field(None, gt=0, le=MAX_COORD)
    rotation: float = Field(0.0, ge=-1e6, le=1e6)


class Leader(_Written):
    """Arrow at ``points[0]``; the text (MTEXT in the DXF) sits at the last point."""

    type: Literal["leader"] = "leader"
    points: list[Point] = Field(min_length=2, max_length=50)
    text: str = Field("", max_length=limits.DRAFTING_TEXT_CHARS)
    height: float = Field(3.5, gt=0, le=10_000)


DimType = Literal["linear", "aligned", "angular", "diameter", "radius"]


class Dimension(_Ent):
    """A native dimension. Fields by ``dimtype``:

    - linear: ``p1``, ``p2`` measured along ``angle`` (0 horizontal, 90 vertical); ``location`` on the dim line;
    - aligned: ``p1``, ``p2`` measured along their direction; ``location`` on the dim line;
    - angular: vertex ``center``, ``p1`` on the first ray, ``p2`` on the second ray, ``location`` on the arc;
    - diameter / radius: ``center``, ``radius`` and ``angle`` (direction of the dimension line, degrees).

    ``text_override`` None = the measured value; ``"<>"`` inside it stands for the measured value
    (``"4×Ø<>"``); a literal number that differs from the measurement is kept and flagged."""

    type: Literal["dimension"] = "dimension"
    dimtype: DimType
    p1: Point | None = None
    p2: Point | None = None
    center: Point | None = None
    radius: float | None = Field(None, gt=0, le=MAX_COORD)
    angle: float = Field(0.0, ge=-1e6, le=1e6)
    location: Point | None = None
    text_override: str | None = Field(None, max_length=200)
    dimlfac: float = Field(1.0, gt=0, le=1e4)  # displayed = measured × dimlfac (scaled detail views)
    refs: list[str] = Field(default_factory=list, max_length=64)
    # Manufacturing semantics (task 10-29 design §2, annotation_spec): exact decimal strings, a missing field is None.
    nominal: spec.Dec | None = None  # the value as written; None = the measured value is shown
    prefix: spec.DimPrefix = ""
    count: int | None = Field(None, ge=2, le=999)  # "2×"
    tolerance: spec.Tolerance | None = None
    basic: bool = False  # boxed (theoretically exact)
    reference: bool = False  # parenthesised
    suffix: str = Field("", max_length=80)  # "THRU", "深10", "EQS": kept verbatim
    unit: spec.DimUnit | None = None  # None = mm (linear) / deg (angular)

    @model_validator(mode="after")
    def _fields(self) -> Dimension:
        need = {
            "linear": ("p1", "p2", "location"),
            "aligned": ("p1", "p2", "location"),
            "angular": ("center", "p1", "p2", "location"),
            "diameter": ("center", "radius"),
            "radius": ("center", "radius"),
        }[self.dimtype]
        missing = [f for f in need if getattr(self, f) is None]
        if missing:
            raise ValueError(f"{self.dimtype} dimension needs {', '.join(missing)}")
        if self.unit is not None and (self.unit == "deg") != (self.dimtype == "angular"):
            raise ValueError(f"unit {self.unit} does not fit a {self.dimtype} dimension")
        return self

    @model_serializer(mode="wrap")
    def _lean(self, handler: Any) -> dict[str, Any]:
        """Semantic fields at their defaults are left out, so version-1 content dumps exactly as before."""
        d = handler(self)
        for k, default in _DIM_SEMANTIC_DEFAULTS.items():
            if k in d and d[k] == default:
                del d[k]
        return d


DIM_SEMANTIC_FIELDS = ("nominal", "prefix", "count", "tolerance", "basic", "reference", "suffix", "unit")
_DIM_SEMANTIC_DEFAULTS: dict[str, Any] = {"nominal": None, "prefix": "", "count": None, "tolerance": None, "basic": False,
                                          "reference": False, "suffix": "", "unit": None}


def has_semantics(dim: Dimension) -> bool:
    """The dimension carries structured semantics (else its text is the override or the measured default)."""
    return any(getattr(dim, k) != v for k, v in _DIM_SEMANTIC_DEFAULTS.items())


class _Symbol(_Ent):
    """A manufacturing symbol. The point semantics every writer, reader and renderer follows (DXF export and read-back,
    recognition replica, web canvas):

    - ``insert`` is the anchor on the drawing — fcf: the frame's lower-left corner; roughness: the vertex of the check
      mark, on the surface; datum: the midpoint of the filled triangle's base, on the feature;
    - ``rotation`` (degrees CCW) turns the symbol's own frame: x along the reading direction, y "up", away from the
      surface (roughness legs, datum stem and box);
    - ``height`` is the lettering height h: a frame row is 2 h high; the datum triangle is 1.2 h wide and h high, its
      stem runs from h to 2 h and its letter box spans 2 h × 2 h above it; the roughness legs are 1.4 h and 2.8 h;
    - ``leader`` (optional): the arrow at ``leader[0]`` on the target, the last point at the symbol;
    - ``refs``: the target entities (never rebound by index)."""

    insert: Point
    height: float = Field(3.5, gt=0, le=10_000)
    rotation: float = Field(0.0, ge=-1e6, le=1e6)
    leader: list[Point] | None = Field(None, min_length=2, max_length=50)
    refs: list[str] = Field(default_factory=list, max_length=64)


class Fcf(_Symbol):
    """A GD&T feature control frame (ISO 1101 / ASME Y14.5 by ``standard``); datums keep their frame order."""

    type: Literal["fcf"] = "fcf"
    symbol: spec.GdtSymbol
    zone_diameter: bool = False
    value: spec.Dec
    material: spec.MaterialCondition | None = None
    modifiers: list[str] = Field(default_factory=list, max_length=4)
    datums: list[spec.DatumRef] = Field(default_factory=list, max_length=3)
    standard: spec.GdtStandard = "unknown"

    @model_validator(mode="after")
    def _mods(self) -> Fcf:
        if any(m not in spec.GDT_MODIFIERS for m in self.modifiers) or len(set(self.modifiers)) != len(self.modifiers):
            raise ValueError(f"modifiers are distinct values of {', '.join(spec.GDT_MODIFIERS)}")
        return self


class Roughness(_Symbol):
    """A surface texture symbol (ISO 1302 graphical symbol by ``process``); Ra and Rz are never converted."""

    type: Literal["roughness"] = "roughness"
    parameter: str = Field(pattern=spec.ROUGHNESS_PARAMETER_PATTERN)
    value: spec.Dec
    unit: Literal["µm", "mm"] = "µm"
    process: spec.RoughnessProcess = "any"
    lay: spec.RoughnessLay | None = None
    cutoff: spec.Dec | None = None
    limit: Literal["U", "L"] | None = None
    method: str = Field("", max_length=80)
    all_around: bool = False
    standard: spec.RoughnessStandard = "unknown"


class Datum(_Symbol):
    """A datum feature symbol: the filled triangle sits on the feature at ``insert``."""

    type: Literal["datum"] = "datum"
    letter: str = Field(pattern=r"^[A-Z]{1,2}$")


class HatchLoop(BaseModel):
    """A closed boundary: a polygon (``points`` + optional ``bulges``) or a full circle (``center`` + ``radius``)."""

    model_config = _CFG
    points: list[Point] | None = Field(None, max_length=5000)
    bulges: list[float] | None = None
    center: Point | None = None
    radius: float | None = Field(None, ge=0, le=MAX_COORD)

    @model_validator(mode="after")
    def _form(self) -> HatchLoop:
        if (self.points is None) == (self.center is None):
            raise ValueError("a hatch loop is either points or a circle (center + radius)")
        if self.center is not None and self.radius is None:
            raise ValueError("a circular hatch loop needs a radius")
        if self.points is not None and self.bulges is not None and len(self.bulges) != len(self.points):
            raise ValueError("bulges must have one value per point")
        return self


class Hatch(_Ent):
    type: Literal["hatch"] = "hatch"
    loops: list[HatchLoop] = Field(min_length=1, max_length=200)
    pattern: str = "ANSI31"
    scale: float = Field(1.0, gt=0, le=1000)
    angle: float = Field(0.0, ge=-360, le=360)
    solid: bool = False
    boundary_refs: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _pat(self) -> Hatch:
        self.pattern = (self.pattern or "ANSI31").upper()
        if self.pattern == "SOLID":
            self.solid = True
            self.pattern = "ANSI31"
        if self.pattern not in HATCH_PATTERNS:
            raise ValueError(f"hatch pattern {self.pattern!r} is not one of {', '.join(HATCH_PATTERNS)} / SOLID")
        return self


class Insert(_Ent):
    type: Literal["insert"] = "insert"
    block: str = Field(min_length=1, max_length=64)
    insert: Point
    rotation: float = Field(0.0, ge=-1e6, le=1e6)
    xscale: float = Field(1.0, ge=-1e4, le=1e4)
    yscale: float = Field(1.0, ge=-1e4, le=1e4)

    @model_validator(mode="after")
    def _scale(self) -> Insert:
        if abs(self.xscale) < 1e-9 or abs(self.yscale) < 1e-9:
            raise ValueError("block scale must not be zero")
        return self


Entity = Annotated[Union[Line, Polyline, Circle, Arc, Text, MText, Leader, Dimension, Hatch, Insert, Fcf, Roughness, Datum],
                   Field(discriminator="type")]
BlockEntity = Annotated[Union[Line, Polyline, Circle, Arc, Text, MText, Hatch], Field(discriminator="type")]
ENTITY_TYPES = ("line", "polyline", "circle", "arc", "text", "mtext", "leader", "dimension", "hatch", "insert", "fcf",
                "roughness", "datum")
GEOMETRY_TYPES = ("line", "polyline", "circle", "arc")
SYMBOL_TYPES = ("fcf", "roughness", "datum")
#: Entities whose manufacturing semantics are written natively and read back (``drawing.annotation_semantic``).
ANNOTATION_TYPES = ("dimension", *SYMBOL_TYPES)
TEXT_TYPES = ("text", "mtext", "leader")
#: Entities whose targets are their ``refs`` (the one store of a field's targets, changed only by ``set_targets``).
TARGETED_TYPES = (*ANNOTATION_TYPES, *TEXT_TYPES)
#: The semantic fields of an entity (what an acceptance signs; layout such as positions and leaders is not in it).
SEMANTIC_FIELDS: dict[str, tuple[str, ...]] = {
    "dimension": ("dimtype", *DIM_SEMANTIC_FIELDS, "text_override"),
    "fcf": ("symbol", "zone_diameter", "value", "material", "modifiers", "datums", "standard"),
    "roughness": ("parameter", "value", "unit", "process", "lay", "cutoff", "limit", "method", "all_around", "standard"),
    "datum": ("letter",),
    "text": ("text",),
    "mtext": ("text",),
    "leader": ("text",),
}
#: Fields ``edit_annotation`` corrects (source corrections; a display override is ``edit_dimension``): an edit that
#: states all of them states the field's whole content.
EDITABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "dimension": DIM_SEMANTIC_FIELDS, "fcf": SEMANTIC_FIELDS["fcf"], "roughness": SEMANTIC_FIELDS["roughness"],
    "datum": SEMANTIC_FIELDS["datum"], "text": ("text",), "mtext": ("text",), "leader": ("text",),
}
_ENTITY_ADAPTER: TypeAdapter[Any] = TypeAdapter(Entity)


class Block(BaseModel):
    model_config = _CFG
    name: str = Field(min_length=1, max_length=64, pattern=_NAME_RE)
    base: Point = (0.0, 0.0)
    entities: list[BlockEntity] = Field(default_factory=list, max_length=5000)
    description: str = Field("", max_length=200)
    origin: Origin = "person"


# Title block fields (paper layout in _TITLE_ROWS) and BOM columns.
TITLE_FIELDS = ("title", "drawing_number", "material", "scale", "sheet", "revision", "drawn_by", "checked_by", "date",
                "company", "project", "units", "weight", "notes")
BOM_COLUMNS = ("item", "number", "name", "qty", "material", "note")
SHEET_SIZES: dict[str, tuple[float, float]] = {"A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0),
                                               "A1": (841.0, 594.0), "A0": (1189.0, 841.0)}


class Reading(BaseModel):
    """A value as displayed in a source (drawing text, dimension text, request sentence)."""

    model_config = _CFG
    text: str = Field(max_length=400)
    value: float | None = None
    source: str | None = None  # source id, e.g. "S-1"
    locator: str | None = Field(None, max_length=200)  # e.g. "handle 2F"


class Sheet(BaseModel):
    model_config = _CFG
    id: str = Field(pattern=r"^S\d{1,3}$")
    name: str = Field("", max_length=120)
    size: Literal["A4", "A3", "A2", "A1", "A0", "custom"] = "A3"
    orientation: Literal["landscape", "portrait"] = "landscape"
    width: float | None = Field(None, gt=0, le=10_000)  # paper mm (custom size; else derived)
    height: float | None = Field(None, gt=0, le=10_000)
    scale: float = Field(1.0, gt=0, le=1000)  # paper mm per model mm (1:2 -> 0.5)
    origin: Point = (0.0, 0.0)  # model-space lower-left corner of the border
    draw_frame: bool = True  # False: the source drawing's own border / title block are kept as entities
    title_block: dict[str, str] = Field(default_factory=dict)
    title_readings: dict[str, Reading] = Field(default_factory=dict)
    bom_columns: list[str] = Field(default_factory=lambda: list(BOM_COLUMNS), max_length=8)
    bom: list[dict[str, str]] = Field(default_factory=list, max_length=200)
    #: What an edit command set on this recognised sheet (``title_block.<field>``, ``bom``, a ``set_sheet`` key): a
    #: recognition merge never overwrites it (N17), and a reading that differs comes back as a conflict.
    modified: list[str] = Field(default_factory=list, max_length=100)
    #: Recognised entities a person deleted from this sheet: a merge onto the sheet, from any source, never brings
    #: them back (N17).
    deleted: list[spec.Tombstone] = Field(default_factory=list, max_length=limits.DRAWING_TOMBSTONES_MAX)
    #: The recognised views placed on this sheet, under the document's ids (a later run's views are matched to them by
    #: region, so a record's view id names the same view across runs).
    views: list[spec.SheetView] = Field(default_factory=list, max_length=200)

    @model_serializer(mode="wrap")
    def _lean(self, handler: Any) -> dict[str, Any]:
        """A sheet without recognised views and nobody edited after recognition dumps as before."""
        d = handler(self)
        for k in ("modified", "deleted", "views"):
            if not d.get(k):
                d.pop(k, None)
        return d

    @model_validator(mode="after")
    def _size(self) -> Sheet:
        if self.size != "custom":
            w, h = SHEET_SIZES[self.size]
            if self.orientation == "portrait":
                w, h = h, w
            self.width, self.height = w, h
        elif self.width is None or self.height is None:
            raise ValueError("a custom sheet needs width and height")
        unknown = set(self.title_block) - set(TITLE_FIELDS)
        if unknown:
            raise ValueError(f"unknown title block field(s): {', '.join(sorted(unknown))}")
        if any(len(v) > 200 for v in self.title_block.values()):
            raise ValueError("title block values are at most 200 characters")
        for row in self.bom:
            bad = set(row) - set(self.bom_columns)
            if bad:
                raise ValueError(f"BOM row has unknown column(s): {', '.join(sorted(bad))}")
            if any(len(v) > 200 for v in row.values()):
                raise ValueError("BOM cells are at most 200 characters")
        return self

    @property
    def model_size(self) -> tuple[float, float]:
        assert self.width is not None and self.height is not None
        return self.width / self.scale, self.height / self.scale


class Calibration(BaseModel):
    """An underlay's scale. ``author`` says whose it is: ``recognition`` (the exact render transform of a recognised
    page), ``person`` (two points and a distance; the one calibration that counts as a person's) or ``ai`` (an AI's
    calibration is an assumption, never ``calibrated``)."""

    model_config = _CFG
    status: Literal["unknown", "calibrated", "assumed"] = "unknown"
    p1_px: Point | None = None
    p2_px: Point | None = None
    distance_mm: float | None = Field(None, gt=0, le=MAX_COORD)
    mm_per_px: float | None = Field(None, gt=0, le=1e4)
    assumption_id: str | None = None
    by: str | None = None
    at: str | None = None
    author: Literal["recognition", "person", "ai"] | None = None

    @model_validator(mode="after")
    def _author(self) -> Calibration:
        """Content saved before the author was recorded: the replica wrote ``by="recognition"``, a person's
        calibration names the person."""
        if self.author is None and self.by is not None:
            self.author = "recognition" if self.by == "recognition" else "person" if self.status == "calibrated" else None
        return self

    @property
    def by_person(self) -> bool:
        return self.status == "calibrated" and self.author == "person"


class Underlay(BaseModel):
    """An image placed in model space as located evidence (never exported as drawing geometry). ``modified``: an edit
    command set its display or placement (a recognition merge of the same render keeps it)."""

    model_config = _CFG
    id: str = Field(pattern=r"^U-\d{1,4}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field("", max_length=300)
    content_type: str = Field("image/png", max_length=80)
    width_px: int = Field(gt=0, le=100_000)
    height_px: int = Field(gt=0, le=100_000)
    file_version_id: str | None = None
    origin: Point = (0.0, 0.0)  # model-space position of the image's lower-left corner
    rotation: float = Field(0.0, ge=-360, le=360)
    opacity: float = Field(0.5, ge=0, le=1)
    visible: bool = True
    modified: bool = False
    calibration: Calibration = Field(default_factory=Calibration)
    # The sheet whose source page this image renders (recognition replica): a person's calibration of the underlay
    # is the calibrated paper scale of that page in ``DraftState.recognition_pages``.
    sheet_id: str | None = Field(None, pattern=r"^S\d{1,3}$")


class OverrideRecord(BaseModel):
    model_config = _CFG
    text: str | None
    author: Literal["source", "person", "ai"]
    by: str | None = None
    at: str | None = None


class AnnotationProvenance(BaseModel):
    """Where an annotation's value comes from; the four origins are never merged."""

    model_config = _CFG
    original: Reading | None = None  # displayed in the source drawing (import); never rewritten
    override: OverrideRecord | None = None  # current text override and who set it
    assumption: str | None = None  # assumption id when Turbo adopted the value
    measured: float | None = None  # native measurement of the definition points (this version)
    unit: Literal["mm", "deg"] = "mm"
    displayed: str = ""
    consistent: bool | None = None  # a displayed number equals the measurement (None: nothing to compare)
    flags: list[str] = Field(default_factory=list)


class ConflictValue(BaseModel):
    model_config = _CFG
    value: float | str | None = None
    text: str = Field("", max_length=400)
    kind: Literal["displayed", "measured", "stated", "source"] = "stated"
    source: str | None = None
    locator: str | None = Field(None, max_length=200)


class Conflict(BaseModel):
    model_config = _CFG
    id: str = Field(pattern=r"^C-\d{1,4}$")
    subject: str = Field(max_length=120)
    kind: Literal["reading_mismatch", "duplicate_reading", "source_conflict"] = "source_conflict"
    values: list[ConflictValue] = Field(min_length=2, max_length=20)
    note: str = Field("", max_length=500)
    status: Literal["open", "resolved"] = "open"
    resolution: dict[str, Any] | None = None


class DraftState(BaseModel):
    model_config = _CFG
    units: Literal["mm"] = "mm"
    sheets: list[Sheet] = Field(default_factory=list, max_length=MAX_SHEETS)
    layers: list[Layer] = Field(default_factory=list, max_length=500)
    entities: list[Entity] = Field(default_factory=list, max_length=MAX_ENTITIES)
    blocks: list[Block] = Field(default_factory=list, max_length=MAX_BLOCKS)
    underlays: list[Underlay] = Field(default_factory=list, max_length=MAX_SHEETS)
    next_entity_no: int = Field(1, ge=1)
    provenance: dict[str, AnnotationProvenance] = Field(default_factory=dict)
    conflicts: list[Conflict] = Field(default_factory=list, max_length=500)
    assumptions: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    open_questions: list[str] = Field(default_factory=list, max_length=100)
    # Recognition (task 10-29): one field record per recognised entity (keyed by entity id) and the source page ledger.
    recognition: dict[str, spec.FieldRecord] = Field(default_factory=dict)
    recognition_pages: list[spec.PageLedgerEntry] = Field(default_factory=list, max_length=500)

    @model_validator(mode="before")
    @classmethod
    def _legacy_tombstones(cls, data: Any) -> Any:
        """Content saved before fix round 2 kept a person's deletions on the page's ledger entry: they belong to the
        sheet the page was placed on."""
        pages = [p for p in (data.get("recognition_pages") or []) if isinstance(p, dict) and p.get("deleted")] \
            if isinstance(data, dict) else []
        if not pages:
            return data
        sheets = [dict(s) if isinstance(s, dict) else s for s in data.get("sheets") or []]
        for p in pages:
            sheet = next((s for s in sheets if isinstance(s, dict) and s.get("id") == p.get("sheet_id")), None)
            if sheet is not None:
                seen = {t["entity"].get("id") for t in sheet.get("deleted") or []}
                sheet["deleted"] = [*(sheet.get("deleted") or []), *(t for t in p["deleted"] if t["entity"].get("id") not in seen)]
        return {**data, "sheets": sheets}

    @model_validator(mode="after")
    def _legacy_records(self) -> DraftState:
        """Records saved before fix round 2 (no ``revision`` yet): a text's or leader's targets lived on its record —
        they move into its entity's ``refs``, the one store (C4). An acceptance signed under an older rule is never
        re-signed: it goes stale on the next save and a person looks at it again."""
        ents = {e.id: e for e in self.entities}
        for rec in self.recognition.values():
            e = ents.get(rec.entity_id)
            if rec.revision is None and e is not None and e.type in TEXT_TYPES and not e.refs and rec.targets:
                e.refs = [t for t in dict.fromkeys(t.entity_id for t in rec.targets) if t in ents and t != e.id]
        return self

    def entity(self, entity_id: str) -> Any:
        for e in self.entities:
            if e.id == entity_id:
                return e
        raise DraftingError("entity_not_found", f"no entity {entity_id!r}", {"id": entity_id})

    def layer(self, name: str) -> Layer | None:
        return next((lay for lay in self.layers if lay.name == name), None)

    def block(self, name: str) -> Block | None:
        return next((b for b in self.blocks if b.name == name), None)

    def sheet(self, sheet_id: str) -> Sheet:
        for s in self.sheets:
            if s.id == sheet_id:
                return s
        raise DraftingError("sheet_not_found", f"no sheet {sheet_id!r}", {"id": sheet_id})


DEFAULT_LAYERS = (
    Layer(name="0"),
    Layer(name="OUTLINE", color=7, lineweight=50),
    Layer(name="CENTER", color=1, linetype="CENTER", lineweight=18),
    Layer(name="HIDDEN", color=8, linetype="HIDDEN", lineweight=25),
    Layer(name="DIM", color=3, lineweight=18),
    Layer(name="TEXT", color=7, lineweight=25),
    Layer(name="HATCH", color=8, lineweight=18),
)


def new_state(sheet: Sheet | None = None) -> DraftState:
    return DraftState(sheets=[sheet or Sheet(id="S1")], layers=[lay.model_copy() for lay in DEFAULT_LAYERS])


def parse_entity(data: dict[str, Any]) -> Any:
    try:
        return _ENTITY_ADAPTER.validate_python(data)
    except ValidationError as exc:
        raise DraftingError("invalid_entity", _first_error(exc), {"errors": _errors(exc)}) from exc


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(str(p) for p in err.get("loc", ()))
    return f"{loc}: {err.get('msg', 'invalid')}" if loc else str(err.get("msg", "invalid"))


def _errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}" for e in exc.errors()[:12]]


def next_id(state: DraftState) -> str:
    taken = {e.id for e in state.entities}
    while True:
        eid = f"E-{state.next_entity_no:04d}"
        state.next_entity_no += 1
        if eid not in taken:
            return eid


# --------------------------------------------------------------------------- #
# Geometry helpers
# --------------------------------------------------------------------------- #

P2 = tuple[float, float]


def _sub(a: P2, b: P2) -> P2:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: P2, b: P2) -> P2:
    return (a[0] + b[0], a[1] + b[1])


def _len(v: P2) -> float:
    return math.hypot(v[0], v[1])


def _dist(a: P2, b: P2) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _unit(deg: float) -> P2:
    r = math.radians(deg)
    return (math.cos(r), math.sin(r))


def _rot(p: P2, c: P2, deg: float) -> P2:
    if not deg:
        return p
    r = math.radians(deg)
    cs, sn = math.cos(r), math.sin(r)
    x, y = p[0] - c[0], p[1] - c[1]
    return (c[0] + x * cs - y * sn, c[1] + x * sn + y * cs)


def _clean(v: float) -> float:
    """Round float noise from transforms (1e-9) so stored coordinates stay readable and hash stably."""
    r = round(v, 9)
    return 0.0 if r == 0 else r


def _cp(p: P2) -> P2:
    return (_clean(p[0]), _clean(p[1]))


def _norm_angle(a: float) -> float:
    return a % 360.0


def _arc_sweep(start: float, end: float) -> float:
    s = (end - start) % 360.0
    return 360.0 if abs(s) < 1e-12 and start != end else s


def _on_arc(angle: float, start: float, end: float) -> bool:
    sweep = _arc_sweep(start, end)
    return (angle - start) % 360.0 <= sweep + 1e-9


def _seg_dist(p: P2, a: P2, b: P2) -> float:
    ab = _sub(b, a)
    L2 = ab[0] ** 2 + ab[1] ** 2
    if L2 < 1e-18:
        return _dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / L2))
    return _dist(p, (a[0] + t * ab[0], a[1] + t * ab[1]))


def _bulge_arc(a: P2, b: P2, bulge: float) -> tuple[P2, float, float, float]:
    """(center, radius, start angle, end angle) of a bulged segment from a to b (CCW for bulge > 0)."""
    chord = _dist(a, b)
    theta = 4.0 * math.atan(bulge)
    r = chord / (2.0 * math.sin(abs(theta) / 2.0))
    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    d = math.sqrt(max(r * r - (chord / 2.0) ** 2, 0.0))
    ux, uy = (b[0] - a[0]) / chord, (b[1] - a[1]) / chord
    sign = 1.0 if bulge > 0 else -1.0
    if abs(theta) > math.pi:
        sign = -sign
    c = (mid[0] - uy * d * sign, mid[1] + ux * d * sign)
    sa = math.degrees(math.atan2(a[1] - c[1], a[0] - c[0]))
    ea = math.degrees(math.atan2(b[1] - c[1], b[0] - c[0]))
    if bulge < 0:
        sa, ea = ea, sa
    return c, r, sa, ea


def _poly_segments(points: list[P2], bulges: list[float] | None, closed: bool):
    n = len(points)
    last = n if closed else n - 1
    for i in range(last):
        a, b = points[i], points[(i + 1) % n]
        bulge = bulges[i] if bulges else 0.0
        yield a, b, bulge


def _poly_length(points: list[P2], bulges: list[float] | None, closed: bool) -> float:
    total = 0.0
    for a, b, bulge in _poly_segments(points, bulges, closed):
        chord = _dist(a, b)
        if bulge and chord > TOL:
            theta = 4.0 * math.atan(bulge)
            r = chord / (2.0 * math.sin(abs(theta) / 2.0))
            total += abs(theta) * r
        else:
            total += chord
    return total


def _polygon_area(points: list[P2]) -> float:
    n = len(points)
    return 0.5 * sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n))


def distance_to(e: Any, p: P2) -> float:
    """Distance from ``p`` to a geometry entity (line / polyline / circle / arc) or to a symbol's anchor and leader
    (fcf / roughness / datum, for selection); inf for other types."""
    if e.type in SYMBOL_TYPES:
        return min([_dist(p, e.insert)] + [_seg_dist(p, a, b) for a, b in zip(e.leader or [], (e.leader or [])[1:])])
    if e.type == "line":
        return _seg_dist(p, e.p1, e.p2)
    if e.type == "circle":
        return abs(_dist(p, e.center) - e.radius)
    if e.type == "arc":
        ang = math.degrees(math.atan2(p[1] - e.center[1], p[0] - e.center[0]))
        if _on_arc(ang, e.start_angle, e.end_angle):
            return abs(_dist(p, e.center) - e.radius)
        ends = [_add(e.center, (e.radius * math.cos(math.radians(a)), e.radius * math.sin(math.radians(a))))
                for a in (e.start_angle, e.end_angle)]
        return min(_dist(p, q) for q in ends)
    if e.type == "polyline":
        best = math.inf
        for a, b, bulge in _poly_segments(list(e.points), e.bulges, e.closed):
            if bulge and _dist(a, b) > TOL:
                c, r, sa, ea = _bulge_arc(a, b, bulge)
                ang = math.degrees(math.atan2(p[1] - c[1], p[0] - c[0]))
                d = abs(_dist(p, c) - r) if _on_arc(ang, sa, ea) else min(_dist(p, a), _dist(p, b))
            else:
                d = _seg_dist(p, a, b)
            best = min(best, d)
        return best
    return math.inf


def snap_points(e: Any) -> list[tuple[str, P2]]:
    """Object snaps of an entity: endpoint, midpoint, center (line / polyline / circle / arc); a symbol's anchor
    (``insert``) and leader ends."""
    out: list[tuple[str, P2]] = []
    if e.type in SYMBOL_TYPES:
        out.append(("insert", e.insert))
        if e.leader:
            out += [("endpoint", e.leader[0]), ("endpoint", e.leader[-1])]
    elif e.type == "line":
        out += [("endpoint", e.p1), ("endpoint", e.p2), ("midpoint", ((e.p1[0] + e.p2[0]) / 2, (e.p1[1] + e.p2[1]) / 2))]
    elif e.type == "polyline":
        pts = list(e.points)
        out += [("endpoint", p) for p in pts]
        for a, b, bulge in _poly_segments(pts, e.bulges, e.closed):
            if not bulge:
                out.append(("midpoint", ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)))
    elif e.type == "circle":
        out.append(("center", e.center))
        out += [("quadrant", _add(e.center, (e.radius * c, e.radius * s))) for c, s in ((1, 0), (0, 1), (-1, 0), (0, -1))]
    elif e.type == "arc":
        out.append(("center", e.center))
        for a in (e.start_angle, e.end_angle):
            out.append(("endpoint", _add(e.center, (e.radius * math.cos(math.radians(a)), e.radius * math.sin(math.radians(a))))))
    return out


def entity_points(e: Any) -> list[P2]:
    """Characteristic points of any entity (bounding boxes, selection)."""
    t = e.type
    if t == "line":
        return [e.p1, e.p2]
    if t in ("polyline", "leader"):
        return list(e.points)
    if t in ("circle", "arc"):
        c, r = e.center, e.radius
        return [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    if t in ("text", "mtext"):
        return [e.insert]
    if t == "insert":
        return [e.insert]
    if t in SYMBOL_TYPES:
        return [e.insert, *(e.leader or [])]
    if t == "dimension":
        pts = [p for p in (e.p1, e.p2, e.center, e.location) if p is not None]
        if e.center is not None and e.radius:
            pts += [(e.center[0] - e.radius, e.center[1] - e.radius), (e.center[0] + e.radius, e.center[1] + e.radius)]
        return pts
    if t == "hatch":
        pts: list[P2] = []
        for lp in e.loops:
            if lp.points is not None:
                pts += list(lp.points)
            elif lp.center is not None and lp.radius is not None:
                pts += [(lp.center[0] - lp.radius, lp.center[1] - lp.radius), (lp.center[0] + lp.radius, lp.center[1] + lp.radius)]
        return pts
    return []


def bbox(state: DraftState) -> tuple[float, float, float, float] | None:
    pts = [p for e in state.entities for p in entity_points(e)]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


# --------------------------------------------------------------------------- #
# Dimensions: measured value, displayed text, consistency
# --------------------------------------------------------------------------- #


def measure(dim: Dimension) -> tuple[float, Literal["mm", "deg"]]:
    """Native measurement of the definition points (mm, or degrees for angular), before DIMLFAC."""
    if dim.dimtype == "linear":
        assert dim.p1 is not None and dim.p2 is not None
        u = _unit(dim.angle)
        d = _sub(dim.p2, dim.p1)
        return abs(d[0] * u[0] + d[1] * u[1]), "mm"
    if dim.dimtype == "aligned":
        assert dim.p1 is not None and dim.p2 is not None
        return _dist(dim.p1, dim.p2), "mm"
    if dim.dimtype == "diameter":
        assert dim.radius is not None
        return 2.0 * dim.radius, "mm"
    if dim.dimtype == "radius":
        assert dim.radius is not None
        return dim.radius, "mm"
    assert dim.center is not None and dim.p1 is not None and dim.p2 is not None
    a1 = math.atan2(dim.p1[1] - dim.center[1], dim.p1[0] - dim.center[0])
    a2 = math.atan2(dim.p2[1] - dim.center[1], dim.p2[0] - dim.center[0])
    ang = abs(math.degrees(a2 - a1)) % 360.0
    return (360.0 - ang if ang > 180.0 else ang), "deg"


def fmt(v: float, decimals: int = 2) -> str:
    s = f"{round(v, decimals):.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


#: The text a native DIMENSION of this type shows for its "<>" (the CAD adds the symbol itself).
IMPLICIT_TEXT = {"diameter": "Ø<>", "radius": "R<>", "angular": "<>°"}


def _default_text(dim: Dimension) -> str:
    return IMPLICIT_TEXT.get(dim.dimtype, "<>")


def shown_value(dim: Dimension) -> float:
    """The measured value as displayed: × DIMLFAC (not for angles), in inches for ``unit="in"``."""
    value, _ = measure(dim)
    if dim.dimtype == "angular":
        return value
    return value * dim.dimlfac / (25.4 if dim.unit == "in" else 1.0)


def decimals(s: str) -> int:
    """Digits after the decimal point of a decimal string as written ("0.020" → 3, "20" → 0)."""
    return len(s.split(".", 1)[1]) if "." in s else 0


def _value_token(dim: Dimension) -> str:
    """"<>" when the measured value displays exactly as the nominal (or there is no nominal, or limits replace the
    value), else the nominal as written: the file always shows the value of record."""
    if dim.nominal is None or (dim.tolerance is not None and dim.tolerance.kind == "limits"):
        return "<>"
    return "<>" if fmt(shown_value(dim)) == dim.nominal else dim.nominal


def _label_parts(dim: Dimension, value: str) -> tuple[str, str]:
    """A structured label around its tolerance: ``[(][n×][prefix]value[°][fit]`` and ``[)][ suffix]``. The prefix is
    the one read (a diameter written ``20`` stays ``20``)."""
    t = dim.tolerance
    degree = "°" if dim.dimtype == "angular" and dim.unit in (None, "deg") else ""
    head = ("(" if dim.reference else "") + (f"{dim.count}×" if dim.count else "") + dim.prefix + value + degree
    head += t.fit if t is not None and t.kind == "fit" and t.fit else ""
    return head, (")" if dim.reference else "") + (f" {dim.suffix}" if dim.suffix else "")


def dimension_label(dim: Dimension) -> str:
    """The dimension's text with "<>" for the measured value: the explicit display override, else the structured
    semantics (``2×Ø<>H7 THRU``), else the type's default (``Ø<>``, ``R<>``, ``<>°``, ``<>``). Tolerances are not in
    the label: they are the DIMTOL / DIMLIM variables of the native dimension."""
    if dim.text_override not in (None, ""):
        return dim.text_override
    if not has_semantics(dim):
        return _default_text(dim)
    head, tail = _label_parts(dim, _value_token(dim))
    return head + tail


def signed_deviation(s: str) -> str:
    """A deviation as shown next to a size: a positive value carries ``+``, zero no sign, digits as written."""
    body = s.lstrip("+-")
    return body if spec.dec(s) == 0 else ("-" if s.startswith("-") else "+") + body


def tolerance_text(t: spec.Tolerance | None) -> str:
    """How a tolerance reads after the value: ``±0.021``, `` +0.021/0``, ``(+0.021/0)`` after a fit code; limits
    replace the value itself (see :func:`displayed_text`)."""
    if t is None or t.kind == "limits" or (t.kind == "fit" and t.upper is None):
        return ""
    assert t.upper is not None and t.lower is not None
    if t.kind == "symmetric":
        return f"±{t.upper.lstrip('+')}"
    dev = f"{signed_deviation(t.upper)}/{signed_deviation(t.lower)}"
    return f"({dev})" if t.kind == "fit" else f" {dev}"


def displayed_text(dim: Dimension) -> str:
    """The text as displayed (the cases are pinned in ``tests/cad/dimension_text_cases.json``, shared with the web
    canvas). The tolerance always follows the value: a display override shows "<>" as the measured value (the limits
    under DIMLIM) with the tolerance right after the first "<>" (at the end when it has none); the structured label
    shows the value of record (the nominal as written, else the measured value; limits in its place), its fit code and
    the tolerance, then the closing parenthesis and the suffix."""
    t = dim.tolerance
    limits = f"{t.limit_lower}–{t.limit_upper}" if t is not None and t.kind == "limits" else None
    shown = limits or fmt(shown_value(dim))
    if dim.text_override not in (None, ""):
        head, mark, tail = dim.text_override.partition("<>")
        head = head + shown if mark else head
        return head + tolerance_text(t) + tail.replace("<>", shown)
    if not has_semantics(dim):
        return _default_text(dim).replace("<>", shown)
    head, tail = _label_parts(dim, limits or (dim.nominal if dim.nominal is not None else shown))
    return head + tolerance_text(t) + tail


def nominal_consistent(dim: Dimension) -> bool | None:
    """The value of record agrees with the geometry: the nominal equals measured × DIMLFAC within half a unit of its
    last written digit. None without a nominal (limits alone state no size the geometry is drawn at: a shaft with
    limits 24.959–24.980 is drawn at 25)."""
    if dim.nominal is None:
        return None
    shown = Decimal(repr(shown_value(dim)))
    return abs(spec.dec(dim.nominal) - shown) <= Decimal(5).scaleb(-decimals(dim.nominal) - 1)


_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|\.\d+")


def numbers_in(text: str) -> list[tuple[float, int]]:
    """Numbers of a displayed text with their written decimals, skipping tolerance parts (+0.1, ±0.05)."""
    out: list[tuple[float, int]] = []
    for m in _NUMBER_RE.finditer(text):
        start = m.start()
        prev = text[start - 1] if start > 0 else ""
        if prev and prev in "+±":
            continue
        if prev and prev in "-−" and (start < 2 or text[start - 2] in " \t(/"):
            continue
        g = m.group(0)
        out.append((float(g), len(g.split(".")[1]) if "." in g else 0))
    return out


def reading_consistent(text: str, value: float) -> bool | None:
    nums = numbers_in(text)
    if not nums:
        return None
    return any(abs(n - value) <= 0.5 * 10 ** (-dec) + 1e-9 for n, dec in nums)


def refresh_provenance(state: DraftState) -> None:
    """Recompute measured / displayed / consistent for every dimension; drop records of deleted entities."""
    out: dict[str, AnnotationProvenance] = {}
    for e in state.entities:
        if e.type != "dimension":
            continue
        rec = state.provenance.get(e.id) or AnnotationProvenance()
        value, unit = measure(e)
        rec.measured = _clean(value)
        rec.unit = unit
        rec.displayed = displayed_text(e)
        shown = value * (e.dimlfac if unit == "mm" else 1.0)
        # an explicit display override is judged by its text; structured semantics by the value of record itself
        structured = e.text_override in (None, "") and has_semantics(e)
        rec.consistent = nominal_consistent(e) if structured else reading_consistent(rec.displayed, shown)
        if e.text_override in (None, "") and rec.override is not None and rec.override.text not in (None, ""):
            rec.override = OverrideRecord(text=None, author=rec.override.author, by=rec.override.by, at=rec.override.at)
        flags = [f for f in rec.flags if f not in ("reading_mismatch", "original_mismatch")]
        if rec.consistent is False:
            flags.append("reading_mismatch")
        if rec.original is not None and rec.original.value is not None and \
                reading_consistent(rec.original.text, shown) is False:
            flags.append("original_mismatch")
        rec.flags = flags
        out[e.id] = rec
    state.provenance = out


# --------------------------------------------------------------------------- #
# Recognition records: signatures, invalidation, summary (task 10-29 design §2, §0 "Invalidation", "Gate")
# --------------------------------------------------------------------------- #

_IDENTITY_KEYS = ("id", "layer", "color", "linetype", "origin", "modified", "source_ref")
_LAYOUT_KEYS = ("location", "insert", "height", "rotation", "leader", "align", "width")
#: What an entity is bound to (signed as a record's targets, never as its geometry or semantics).
_TARGET_KEYS = ("refs",)
#: Field kinds whose record belongs to an entity of the drawing (a confirmation needs that entity).
ENTITY_KINDS = ("dimension", "fcf", "roughness", "datum", "text")
#: Bindings a critical field cannot be confirmed with (bind it first with ``set_targets``).
UNBOUND = ("unbound", "ambiguous", "stale")
#: What a dimension measures, by type (an acceptance signs it): the definition points and, for a linear dimension,
#: its measuring direction. The text and dimension-line placement (``location``, a diameter's ``angle``) is layout.
DIM_DEFINITION: dict[str, tuple[str, ...]] = {
    "linear": ("p1", "p2", "angle"), "aligned": ("p1", "p2"), "angular": ("center", "p1", "p2"),
    "diameter": ("center", "radius"), "radius": ("center", "radius"),
}


def states_scale(rec: spec.FieldRecord) -> bool:
    """The record carries a view's scale (design §0 "View scale"): a ``scale`` field (a stated sheet scale, or the
    scale of a view no text states, keyed ``<sheet>/<view>``) or a view label that states one. Every view's scale is
    one of these critical records — the one store of view-scale trust — so an unknown / assumed scale keeps the
    version a draft until a person confirms or restates it (:func:`_state_scale`); it cannot be rejected away."""
    return rec.kind == "scale" or (rec.kind == "view_label" and rec.critical)


def _json(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if isinstance(v, (list, tuple)):
        return [_json(x) for x in v]
    return v


def semantics(e: Any) -> dict[str, Any]:
    """An entity's semantic fields (a dimension adds its measured value), or for geometry its definition without
    identity, style and layout."""
    keys = SEMANTIC_FIELDS.get(e.type)
    if keys is None:
        return geometry_definition(e)
    out = {k: _json(getattr(e, k)) for k in keys}
    if e.type == "dimension":
        out["measured"] = round(measure(e)[0], 6)
    return out


def symbol_anchor(e: Any) -> P2 | None:
    """Where an annotation stands on its target: a leader's arrow (a leader entity's ``points[0]``, a symbol's
    ``leader[0]``), else a roughness / datum symbol's ``insert`` on the surface (the ``_Symbol`` point semantics); a
    frame without a leader and a text have none (their place is layout)."""
    if e.type == "leader":
        return e.points[0]
    if e.type not in SYMBOL_TYPES:
        return None
    if e.leader:
        return e.leader[0]
    return e.insert if e.type in ("roughness", "datum") else None


def definition(e: Any) -> dict[str, Any] | None:
    """What an annotation stands on, signed with it: a dimension's full definition (:data:`DIM_DEFINITION`), a
    symbol's or a leader's anchor on its target (:func:`symbol_anchor`); None for other entities."""
    if e.type == "dimension":
        return {k: _json(getattr(e, k)) for k in DIM_DEFINITION[e.dimtype]}
    if (anchor := symbol_anchor(e)) is not None:
        return {"anchor": list(anchor)}
    return None


def geometry_definition(e: Any) -> dict[str, Any]:
    """An entity's dump without identity, style and targets; an annotation also without its layout (text position,
    leader)."""
    drop = _IDENTITY_KEYS + _TARGET_KEYS + (_LAYOUT_KEYS if e.type in ANNOTATION_TYPES else ())
    return {k: v for k, v in e.model_dump(mode="json").items() if k not in drop}


def geometry_signature(e: Any) -> str:
    """The identity of a target's geometry (what a binding was made against): moving or resizing it changes it."""
    return spec.signature(geometry_definition(e))


def _target_sub(e: Any) -> str | None:
    return {"circle": "circle", "arc": "arc", "line": "edge", "polyline": "edge"}.get(e.type)


def targets_of(rec: spec.FieldRecord, e: Any, ents: dict[str, Any]) -> list[spec.TargetRef]:
    """A record's targets now: its entity's ``refs`` (the one store of every field-bearing entity — annotations,
    texts, leaders — changed only by ``set_targets`` and by deleting a target). A ref keeps the sub-objects the record
    gave it (a line's ``start`` and ``end``), a new ref gets its type's, a target no longer referenced is gone. A record
    without such an entity (a view's scale, a deleted entity) has none. Each carries its target's current geometry
    signature."""
    refs = list(e.refs) if e is not None and e.type in TARGETED_TYPES else []
    subs: dict[str, list[Any]] = defaultdict(list)
    for t in rec.targets:
        subs[t.entity_id].append(t.sub)
    out = []
    for r in refs:
        t = ents.get(r)
        sig = geometry_signature(t) if t is not None else ""
        for sub in subs.get(r) or [_target_sub(t) if t is not None else None]:
            out.append(spec.TargetRef(entity_id=r, sub=sub, signature=sig))
    return out[:64]


def record_page(state: DraftState, rec: spec.FieldRecord) -> spec.PageLedgerEntry | None:
    """The ledger page of a record's evidence: same source and page label, and the same page content when both state
    a page hash."""
    ev = rec.evidence
    return next((p for p in state.recognition_pages if p.source_id == ev.source_id and p.page_id == ev.page_id
                 and (not ev.page_hash or not p.page_hash or p.page_hash == ev.page_hash)), None)


def record_sheet(state: DraftState, rec: spec.FieldRecord) -> Sheet | None:
    """The sheet a record's source page was placed on (through the page ledger); None when the page has no sheet in
    this content."""
    page = record_page(state, rec)
    return next((s for s in state.sheets if page is not None and s.id == page.sheet_id), None)


def record_signature(state: DraftState, rec: spec.FieldRecord, ents: dict[str, Any] | None = None) -> str:
    """sha256 of what an acceptance (``auto_accepted`` / ``confirmed`` / ``corrected``) is bound to: the field's
    content (its entity's semantic fields; a record without an entity, such as a view's scale, its own content), a
    dimension's full definition (:data:`DIM_DEFINITION`), its targets (the entity's refs, each with its current
    geometry signature) and its view scale (a dimension's DIMLFAC and the scale of the sheet its page is on; view
    scale = sheet scale ÷ DIMLFAC). Moving a dimension off its features, changing its refs or moving a target makes the
    acceptance stale (N29). The one signature function: recognition stamps it when it auto-accepts a field, every
    save re-checks it (:func:`refresh_recognition`)."""
    ents = ents if ents is not None else {e.id: e for e in state.entities}
    e = ents.get(rec.entity_id)
    sheet = record_sheet(state, rec)
    return spec.signature({
        "semantic": semantics(e) if e is not None else rec.normalized,
        "definition": definition(e) if e is not None else None,
        "targets": [[t.entity_id, t.sub, t.signature or None] for t in targets_of(rec, e, ents)],
        "dimlfac": e.dimlfac if e is not None and e.type == "dimension" else None,
        "sheet_scale": sheet.scale if sheet is not None else None,
    })


def stamp_signatures(state: DraftState, keys: Any = None) -> None:
    """Bind recognised records to the content they were placed in: their targets from their entities' refs, their
    revision and the record signature of an auto-accepted field (``keys``: only these records; default all)."""
    ents = {e.id: e for e in state.entities}
    for key, rec in state.recognition.items():
        if keys is not None and key not in keys:
            continue
        rec.targets = targets_of(rec, ents.get(rec.entity_id), ents)
        rec.revision = record_signature(state, rec, ents)
        if rec.status == "auto_accepted":
            rec.signature = rec.revision


def _log(rec: spec.FieldRecord, event: spec.ReviewEvent) -> None:
    rec.review = [*rec.review[-199:], event]  # the record keeps its last 200 events (older versions keep theirs)


def _set_reasons(rec: spec.FieldRecord, reasons: list[str]) -> None:
    rec.reasons = list(dict.fromkeys(reasons))[-20:]


def _invalidate(rec: spec.FieldRecord, why: str, *, at: str | None, current: str | None = None,
                stale_binding: bool = False) -> None:
    """An acceptance (and with ``stale_binding`` the binding: a target is gone) that no longer holds: ``stale``, with
    an ``invalidate`` event."""
    old = {"status": rec.status, "binding": rec.binding, "signature": rec.signature}
    if stale_binding:
        rec.binding = "stale"
        _set_reasons(rec, [*rec.reasons, "binding:target_deleted"])
    if rec.status in spec.ACCEPTED:
        rec.status = "stale"
    _log(rec, spec.ReviewEvent(action="invalidate", at=at, reason=why, old=old,
                               new={"status": rec.status, "binding": rec.binding, "signature": current}))


def refresh_recognition(state: DraftState, *, at: str | None = None) -> None:
    """Runs on every save, next to :func:`refresh_provenance`: every record's targets are rebuilt from its entity's
    refs (:func:`targets_of`); a ref to an entity that is gone makes the binding ``stale`` (nothing is ever rebound,
    by index or otherwise); an accepted field whose signature changed since its acceptance becomes ``stale`` with an
    ``invalidate`` event (old / new signature); every record's ``revision`` is its signature in this content."""
    ents = {e.id: e for e in state.entities}
    for rec in state.recognition.values():
        e = ents.get(rec.entity_id)
        missing = sorted({t.entity_id for t in targets_of(rec, e, ents) if t.entity_id not in ents})
        if missing and rec.binding != "stale" and rec.status != "rejected":
            _invalidate(rec, f"target missing: {', '.join(missing)}", at=at, stale_binding=True)
        if e is not None:
            rec.targets = targets_of(rec, e, ents)
        rec.revision = record_signature(state, rec, ents)
        if rec.status in spec.ACCEPTED and rec.revision != rec.signature:
            what = ("the entity was deleted" if e is None and rec.kind in ENTITY_KINDS else
                    "its content, definition, targets or scale changed")
            _invalidate(rec, f"acceptance no longer current: {what}", at=at, current=rec.revision)


def _field_open(rec: spec.FieldRecord, current: str) -> bool:
    return not (rec.status in spec.ACCEPTED and rec.signature == current and rec.binding not in UNBOUND)


def page_issues(p: spec.PageLedgerEntry) -> list[str]:
    """Why one page of the ledger keeps the replica a draft (empty: it does not). A page the run did not choose is
    counted, never an issue. A chosen page must be done, with a paper scale that counts and no front-end condition a
    person has not acknowledged (a reader that failed or did not run, a profile limit). A view's scale is its critical
    scale record (:func:`states_scale`), judged with the fields."""
    if p.status == "not_selected":
        return []
    if p.status not in ("succeeded", "needs_review"):
        return [p.status]
    issues = [] if p.paper_scale_status in spec.TRUSTED_PAPER_SCALE else [f"paper_scale:{p.paper_scale_status or 'unknown'}"]
    return issues + [f"condition:{c.code}" for c in p.open_conditions]


def recognition_summary(state: DraftState) -> dict[str, Any]:
    """``exact`` when every chosen page of the ledger is done, with a paper scale that counts and every front-end
    condition acknowledged (:func:`page_issues`), every critical field — every view's scale among them — is accepted
    with a current signature and a binding, and no conflict is open (confirming a field does not settle its
    measured-vs-nominal conflict); ``draft`` otherwise, with the open items; ``not_recognition`` for a drawing without
    recognition records. Pages the run did not choose are counted (``pages.not_selected``) and do not block."""
    if not state.recognition and not state.recognition_pages:
        return {"status": "not_recognition"}
    ents = {e.id: e for e in state.entities}
    open_items, views = [], Counter()
    for eid, rec in sorted(state.recognition.items()):
        is_open = rec.status != "rejected" and _field_open(rec, record_signature(state, rec, ents))
        if rec.critical and is_open:
            open_items.append({"entity_id": eid, "field_id": rec.field_id, "kind": rec.kind, "status": rec.status,
                               "binding": rec.binding, "reasons": rec.reasons[:5]})
        if states_scale(rec) and rec.status != "rejected":
            views["open" if is_open else "calibrated" if rec.status in ("confirmed", "corrected") else "trusted"] += 1
    conflicts = [{"id": c.id, "subject": c.subject, "kind": c.kind} for c in state.conflicts if c.status == "open"]
    ledger = state.recognition_pages
    chosen = [p for p in ledger if p.status != "not_selected"]
    pages = [{"source_id": p.source_id, "page_id": p.page_id, "page_index": p.page_index, "issues": issues}
             for p in ledger if (issues := page_issues(p))]
    records = list(state.recognition.values())
    return {
        "status": "draft" if open_items or pages or conflicts else "exact",
        "fields": len(records),
        "critical": sum(1 for r in records if r.critical),
        "by_status": dict(sorted(Counter(r.status for r in records).items())),
        "by_binding": dict(sorted(Counter(r.binding for r in records).items())),
        "open_critical": len(open_items),
        "open_items": open_items[:50],
        "open_conflicts": len(conflicts),
        "conflicts": conflicts[:50],
        "view_scales": {k: views.get(k, 0) for k in ("trusted", "calibrated", "open")},
        "pages": {"total": len(ledger), "selected": len(chosen), "not_selected": len(ledger) - len(chosen),
                  "by_status": dict(sorted(Counter(p.status for p in ledger).items())),
                  "readers_failed": sum(1 for p in chosen if p.readers_failed),
                  "conditions": {"open": sum(len(p.open_conditions) for p in chosen),
                                 "acknowledged": sum(len(p.conditions) - len(p.open_conditions) for p in chosen)},
                  "status": "incomplete" if pages else "complete", "open": pages[:50]},
    }


# --------------------------------------------------------------------------- #
# Structure (always enforced, standard and Turbo)
# --------------------------------------------------------------------------- #


def check_size(entities: int, blocks: int = 0, **extra: Any) -> None:
    """The document size limits (``DraftState`` would refuse the stored version later): 422 ``too_many_entities``
    with the counts, before anything is converted further or saved."""
    if entities > MAX_ENTITIES or blocks > MAX_BLOCKS:
        what = f"{entities} entities (at most {MAX_ENTITIES})" if entities > MAX_ENTITIES else f"{blocks} blocks (at most {MAX_BLOCKS})"
        raise DraftingError("too_many_entities", f"the drawing has {what}; split it into several documents",
                            {"entities": entities, "max_entities": MAX_ENTITIES, "blocks": blocks, "max_blocks": MAX_BLOCKS, **extra})


def validate_structure(state: DraftState) -> list[str]:
    """Normalise and check structure. Missing layers referenced by entities are created (reported);
    duplicate ids, unknown blocks, duplicate names and more than :data:`MAX_ENTITIES` entities / :data:`MAX_BLOCKS`
    blocks raise :class:`DraftingError`. Returns notes."""
    notes: list[str] = []
    check_size(len(state.entities), len(state.blocks))
    dup = sorted(i for i, n in Counter(e.id for e in state.entities).items() if n > 1)
    if dup:
        raise DraftingError("duplicate_entity_id", f"duplicate entity id(s): {', '.join(dup[:10])}", {"ids": dup[:50]})
    names = [lay.name.upper() for lay in state.layers]
    if len(set(names)) != len(names):
        raise DraftingError("duplicate_layer", "layer names must be unique (case-insensitive)")
    if not any(lay.name == "0" for lay in state.layers):
        state.layers.insert(0, Layer(name="0"))
    bnames = [b.name.upper() for b in state.blocks]
    if len(set(bnames)) != len(bnames):
        raise DraftingError("duplicate_block", "block names must be unique (case-insensitive)")
    sids = [s.id for s in state.sheets]
    if len(set(sids)) != len(sids):
        raise DraftingError("duplicate_sheet", "sheet ids must be unique")
    uids = [u.id for u in state.underlays]
    if len(set(uids)) != len(uids):
        raise DraftingError("duplicate_underlay", "underlay ids must be unique")
    known = {lay.name for lay in state.layers}
    used = [e.layer for e in state.entities] + [be.layer for b in state.blocks for be in b.entities]
    for name in used:
        if name not in known:
            try:
                state.layers.append(Layer(name=name))
            except ValidationError as exc:
                raise DraftingError("invalid_layer", f"invalid layer name {name!r}", {"errors": _errors(exc)}) from exc
            known.add(name)
            notes.append(f"layer {name} created")
    blocks = {b.name for b in state.blocks}
    missing = sorted({e.block for e in state.entities if e.type == "insert" and e.block not in blocks})
    if missing:
        raise DraftingError("unknown_block", f"block(s) not defined: {', '.join(missing)}", {"blocks": missing})
    # A symbol's or text's targets must exist (deleting a target removes it from refs; the field record keeps it as
    # stale). Dimensions keep the version-1 rule: a missing ref is reported by drafting.rules (dimension.attached).
    ids = {e.id for e in state.entities}
    dangling = sorted({f"{e.id}->{r}" for e in state.entities if e.type in (*SYMBOL_TYPES, *TEXT_TYPES)
                       for r in e.refs if r not in ids or r == e.id})
    if dangling:
        raise DraftingError("unknown_ref", f"annotation target(s) not in the drawing: {', '.join(dangling[:10])}", {"refs": dangling[:50]})
    for e in state.entities:
        if e.id.startswith("E-"):
            m = re.fullmatch(r"E-(\d+)", e.id)
            if m:
                state.next_entity_no = max(state.next_entity_no, int(m.group(1)) + 1)
    return notes


# --------------------------------------------------------------------------- #
# Edit commands
# --------------------------------------------------------------------------- #


class _Cmd(BaseModel):
    model_config = _CFG


class AddEntities(_Cmd):
    op: Literal["add_entities"]
    entities: list[dict[str, Any]] = Field(min_length=1, max_length=2000)


class DeleteEntities(_Cmd):
    op: Literal["delete_entities"]
    ids: list[str] = Field(min_length=1, max_length=5000)


class Transform(_Cmd):
    """Rigid transform (move and / or rotate; no scaling) of entities; ``copy`` keeps the originals."""

    op: Literal["transform"]
    ids: list[str] = Field(min_length=1, max_length=5000)
    dx: float = Field(0.0, ge=-MAX_COORD, le=MAX_COORD)
    dy: float = Field(0.0, ge=-MAX_COORD, le=MAX_COORD)
    rotate: float = Field(0.0, ge=-3600, le=3600)
    center: Point | None = None
    copy_: bool = Field(False, alias="copy")


class UpdateEntity(_Cmd):
    """Change fields of one entity (geometry, text, style); ``id`` and ``type`` stay, and the targets (``refs``) of an
    annotation, text or leader change only through ``set_targets``."""

    op: Literal["update_entity"]
    id: str
    set: dict[str, Any] = Field(min_length=1)


class SetEntityLayer(_Cmd):
    op: Literal["set_entity_layer"]
    ids: list[str] = Field(min_length=1, max_length=5000)
    layer: str = Field(min_length=1, max_length=64)


class UpsertLayer(_Cmd):
    op: Literal["upsert_layer"]
    layer: Layer


class SetLayerVisibility(_Cmd):
    op: Literal["set_layer_visibility"]
    name: str
    visible: bool


class EditText(_Cmd):
    op: Literal["edit_text"]
    id: str
    text: str = Field(max_length=limits.DRAFTING_MTEXT_CHARS)
    height: float | None = Field(None, gt=0, le=10_000)


class EditDimension(_Cmd):
    """Set (or clear with null) a dimension's text override; the original reading stays in provenance."""

    op: Literal["edit_dimension"]
    id: str
    text_override: str | None = Field(None, max_length=200)


class DefineBlock(_Cmd):
    op: Literal["define_block"]
    block: Block


class InsertBlock(_Cmd):
    op: Literal["insert_block"]
    block: str
    insert: Point
    rotation: float = 0.0
    xscale: float = 1.0
    yscale: float = 1.0
    layer: str = "0"


class SetTitleBlock(_Cmd):
    op: Literal["set_title_block"]
    sheet_id: str = "S1"
    fields: dict[str, str]


class SetBom(_Cmd):
    op: Literal["set_bom"]
    sheet_id: str = "S1"
    rows: list[dict[str, str]] = Field(max_length=200)
    columns: list[str] | None = Field(None, max_length=8)


class SetSheet(_Cmd):
    op: Literal["set_sheet"]
    sheet_id: str = "S1"
    set: dict[str, Any]


class SetUnderlay(_Cmd):
    op: Literal["set_underlay"]
    id: str
    set: dict[str, Any]


class Calibrate(_Cmd):
    """Two image points (pixels) and their known distance (mm) fix the underlay scale."""

    op: Literal["calibrate"]
    underlay_id: str
    p1_px: Point
    p2_px: Point
    distance_mm: float = Field(gt=0, le=MAX_COORD)


class ResolveConflict(_Cmd):
    op: Literal["resolve_conflict"]
    conflict_id: str
    value: float | str | None = None
    note: str = Field("", max_length=500)


class ConfirmAssumption(_Cmd):
    """A person's decision on an AI / rule assumption (W0 §2.2): without ``value`` the adopted value is confirmed; a
    different value records a correction, made by the edits saved in the same version."""

    op: Literal["confirm_assumption"]
    assumption_id: str
    value: float | str | list[float] | None = None
    note: str = Field("", max_length=500)


class EditAnnotation(_Cmd):
    """A source correction of a field's content (dimension semantics, fcf / roughness / datum fields, the text of a
    text / leader field), or a person's statement of a scale (any record that states one: ``fields``
    ``{"value": "2:1"}``; the views it governs follow). The edit settles what it states: ``text:`` / ``parse:`` only when
    it states every content field of its kind (those reasons name no single field), and a person's edit the page
    conditions under the field (they read the source there); ``measure:`` is recomputed. The record is ``corrected``
    (old / new) when nothing else is open, else it stays open. ``signature``: the field revision the person saw. A
    display override is ``edit_dimension``; layout (positions, leader) is ``update_entity`` / ``transform``."""

    op: Literal["edit_annotation"]
    id: str
    fields: dict[str, Any] = Field(min_length=1)
    signature: str | None = Field(None, max_length=64)  # the field revision the person saw (C2)


class DriveDimension(_Cmd):
    """The one geometry-driving edit: a diameter / radius dimension's value sets the radius of the circles / arcs it
    is bound to (``refs``) and its nominal. It states the nominal only, so it settles no content reason."""

    op: Literal["drive_dimension"]
    id: str
    value: spec.Dec
    signature: str | None = Field(None, max_length=64)  # the field revision the person saw (C2)


class SetTargets(_Cmd):
    """Rebind a field's entity (an annotation, a text or a leader) to explicit target entities: the one way its
    ``refs`` change. Its record gets a rebind event and the binding facts of the new targets (none: ``unbound``; a
    diameter / radius: each target a circle / arc of its size, as many as its ``n×`` count); it is never accepted by a
    rebind (acceptance stays an explicit confirm)."""

    op: Literal["set_targets"]
    id: str
    refs: list[str] = Field(max_length=64)
    signature: str | None = Field(None, max_length=64)  # the field revision the person saw (C2)


class ReviewDecision(BaseModel):
    model_config = _CFG
    id: str  # entity id = field record key
    action: Literal["confirm", "reject"]
    reason: str = Field("", max_length=500)
    signature: str | None = Field(None, max_length=64)  # the field revision the person saw (C2)


class ReviewFields(_Cmd):
    """A person's explicit decision per field: confirm (the field as it is; refused for a critical annotation that is
    not bound, while a text field with no target is confirmed as the note it is) or reject (the entity is deleted, the
    record stays ``rejected``; a scale cannot be rejected)."""

    op: Literal["review_fields"]
    decisions: list[ReviewDecision] = Field(min_length=1, max_length=500)


class AcknowledgeCondition(_Cmd):
    """A person acknowledges one front-end condition of a recognised page (``code`` and ``bbox`` as the ledger lists
    it): they looked at the page there. The condition stays a page fact; it no longer keeps the replica a draft."""

    op: Literal["acknowledge_condition"]
    source_id: str = Field(max_length=40)
    page_index: int = Field(ge=0)
    code: str = Field(max_length=60)
    bbox: spec.BBox | None = None
    note: str = Field("", max_length=500)


Command = Annotated[
    Union[AddEntities, DeleteEntities, Transform, UpdateEntity, SetEntityLayer, UpsertLayer, SetLayerVisibility, EditText,
          EditDimension, DefineBlock, InsertBlock, SetTitleBlock, SetBom, SetSheet, SetUnderlay, Calibrate, ResolveConflict,
          ConfirmAssumption, EditAnnotation, DriveDimension, SetTargets, ReviewFields, AcknowledgeCondition],
    Field(discriminator="op"),
]
_COMMANDS_ADAPTER: TypeAdapter[Any] = TypeAdapter(list[Command])


def parse_commands(raw: list[dict[str, Any]]) -> list[Any]:
    if len(raw) > MAX_COMMANDS:
        raise DraftingError("too_many_commands", f"at most {MAX_COMMANDS} commands per save")
    try:
        return _COMMANDS_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise DraftingError("invalid_command", _first_error(exc), {"errors": _errors(exc)}) from exc


def transform_entity(e: Any, dx: float, dy: float, rotate: float, center: P2) -> Any:
    """A rigidly moved copy of ``e`` (rotation about ``center``, then translation)."""

    def tp(p: P2 | None) -> P2 | None:
        if p is None:
            return None
        q = _rot(p, center, rotate)
        return _cp((q[0] + dx, q[1] + dy))

    d = e.model_dump()
    t = e.type
    if t == "line":
        d.update(p1=tp(e.p1), p2=tp(e.p2))
    elif t in ("polyline", "leader"):
        d["points"] = [tp(p) for p in e.points]
    elif t == "circle":
        d["center"] = tp(e.center)
    elif t == "arc":
        d.update(center=tp(e.center), start_angle=_clean(_norm_angle(e.start_angle + rotate)),
                 end_angle=_clean(_norm_angle(e.end_angle + rotate)))
    elif t in ("text", "mtext"):
        d.update(insert=tp(e.insert), rotation=_clean(_norm_angle(e.rotation + rotate)) if rotate else e.rotation)
    elif t == "insert":
        d.update(insert=tp(e.insert), rotation=_clean(_norm_angle(e.rotation + rotate)) if rotate else e.rotation)
    elif t in SYMBOL_TYPES:
        d.update(insert=tp(e.insert), rotation=_clean(_norm_angle(e.rotation + rotate)) if rotate else e.rotation,
                 leader=[tp(p) for p in e.leader] if e.leader else None)
    elif t == "dimension":
        d.update(p1=tp(e.p1), p2=tp(e.p2), center=tp(e.center), location=tp(e.location))
        if rotate and e.dimtype in ("linear", "diameter", "radius"):
            d["angle"] = _clean(_norm_angle(e.angle + rotate))
    elif t == "hatch":
        loops = []
        for lp in e.loops:
            ld = lp.model_dump()
            if lp.points is not None:
                ld["points"] = [tp(p) for p in lp.points]
            else:
                ld["center"] = tp(lp.center)
            loops.append(ld)
        d["loops"] = loops
    return parse_entity(d)


def _mark_modified(e: Any) -> Any:
    if e.origin in ("source", "ai") and not e.modified:
        return e.model_copy(update={"modified": True})
    return e


def _selection_center(ents: list[Any]) -> P2:
    pts = [p for e in ents for p in entity_points(e)]
    if not pts:
        return (0.0, 0.0)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def apply_commands(state: DraftState, commands: list[Any], *, actor: str | None = None, at: str | None = None,
                   actor_kind: Literal["person", "ai"] = "person") -> tuple[DraftState, list[str]]:
    """Apply parsed commands to a copy of ``state``. Returns (new state, change notes). Raises DraftingError."""
    _check_revisions(state, commands)
    s = state.model_copy(deep=True)
    notes: list[str] = []
    for i, cmd in enumerate(commands):
        try:
            notes += _apply_one(s, cmd, actor=actor, at=at, actor_kind=actor_kind)
        except DraftingError as exc:
            exc.details.setdefault("command_index", i)
            exc.details.setdefault("op", getattr(cmd, "op", None))
            raise
        except ValidationError as exc:
            raise DraftingError("invalid_command", _first_error(exc), {"command_index": i, "op": cmd.op, "errors": _errors(exc)}) from exc
    notes += validate_structure(s)
    refresh_provenance(s)
    refresh_recognition(s, at=at)
    return s, notes


def _check_revisions(state: DraftState, commands: list[Any]) -> None:
    """C2: a decision on a field (confirm, reject, correction, rebind) may name the field revision the person saw; one
    made on a field that has changed since (another save in between) is refused with the field ids — never applied to
    content nobody looked at."""
    seen = [(d.id, d.signature) for c in commands if c.op == "review_fields" for d in c.decisions]
    seen += [(c.id, c.signature) for c in commands if c.op in ("edit_annotation", "drive_dimension", "set_targets")]
    changed = sorted({fid for fid, revision in seen if revision is not None and (rec := state.recognition.get(fid)) is not None
                      and revision != (rec.revision or record_signature(state, rec))})
    if changed:
        raise DraftingError("field_changed", f"{', '.join(changed[:10])} changed after you looked at it; review it again",
                            {"ids": changed}, status=409)


def _replace(s: DraftState, new: Any) -> None:
    for i, e in enumerate(s.entities):
        if e.id == new.id:
            s.entities[i] = new
            return
    raise DraftingError("entity_not_found", f"no entity {new.id!r}", {"id": new.id})


def _apply_one(s: DraftState, cmd: Any, *, actor: str | None, at: str | None, actor_kind: str) -> list[str]:
    op = cmd.op
    origin = "ai" if actor_kind == "ai" else "person"
    if op == "add_entities":
        added = []
        for raw in cmd.entities:
            data = dict(raw)
            if not data.get("id"):
                data["id"] = next_id(s)
            # A new entity is the actor's: nobody can claim it was read from a source file.
            data.update(origin=origin, modified=False, source_ref=None)
            e = parse_entity(data)
            if any(x.id == e.id for x in s.entities):
                raise DraftingError("duplicate_entity_id", f"entity id {e.id} already exists", {"id": e.id})
            if e.type == "dimension" and e.text_override not in (None, ""):
                s.provenance[e.id] = AnnotationProvenance(
                    override=OverrideRecord(text=e.text_override, author="ai" if origin == "ai" else "person", by=actor, at=at))
            s.entities.append(e)
            added.append(e.id)
        return [f"added {', '.join(added)}"]
    if op == "delete_entities":
        ids = set(cmd.ids)
        missing = ids - {e.id for e in s.entities}
        if missing:
            raise DraftingError("entity_not_found", f"no entity {sorted(missing)[0]!r}", {"ids": sorted(missing)})
        _delete(s, ids, origin=origin, actor=actor, at=at)
        return [f"deleted {len(ids)} entit{'y' if len(ids) == 1 else 'ies'}"]
    if op == "transform":
        ents = [s.entity(i) for i in cmd.ids]
        center = cmd.center if cmd.center is not None else _selection_center(ents)
        if cmd.copy_:
            new_ids = []
            for e in ents:
                moved = transform_entity(e, cmd.dx, cmd.dy, cmd.rotate, center)
                copy = moved.model_copy(update={"id": next_id(s), "origin": origin, "modified": False, "source_ref": None})
                s.entities.append(copy)
                new_ids.append(copy.id)
            return [f"copied {len(new_ids)} → {', '.join(new_ids[:20])}"]
        for e in ents:
            _replace(s, _mark_modified(transform_entity(e, cmd.dx, cmd.dy, cmd.rotate, center)))
        return [f"moved {len(ents)}"]
    if op == "update_entity":
        e = s.entity(cmd.id)
        fixed = {"id", "type", "origin", "modified", "source_ref"} & set(cmd.set)
        if fixed:
            raise DraftingError("invalid_command", f"update_entity cannot change {', '.join(sorted(fixed))}")
        if "refs" in cmd.set and e.type in TARGETED_TYPES:
            raise DraftingError("invalid_command", "an entity's targets change only through set_targets", {"id": cmd.id})
        if (rec := s.recognition.get(cmd.id)) is not None and states_scale(rec) and cmd.set.get("text", e.text) != e.text:
            raise DraftingError("scale_text", f"{cmd.id} states a scale: restate it with edit_text or edit_annotation "
                                '{"value": "n:m"}', {"id": cmd.id})
        data = {**e.model_dump(), **cmd.set}
        new = _mark_modified(parse_entity(data))
        if new.type == "dimension" and "text_override" in cmd.set:
            _record_override(s, new.id, new.text_override, author=origin, actor=actor, at=at)
        _replace(s, new)
        return [f"updated {cmd.id}"]
    if op == "set_entity_layer":
        for i in cmd.ids:
            e = s.entity(i)
            _replace(s, _mark_modified(e.model_copy(update={"layer": cmd.layer})))
        return [f"layer {cmd.layer} for {len(cmd.ids)}"]
    if op == "upsert_layer":
        lay = cmd.layer
        for i, old in enumerate(s.layers):
            if old.name.upper() == lay.name.upper():
                s.layers[i] = lay
                return [f"layer {lay.name} updated"]
        s.layers.append(lay)
        return [f"layer {lay.name} added"]
    if op == "set_layer_visibility":
        lay = s.layer(cmd.name)
        if lay is None:
            raise DraftingError("layer_not_found", f"no layer {cmd.name!r}", {"name": cmd.name})
        lay.visible = cmd.visible
        return [f"layer {cmd.name} {'shown' if cmd.visible else 'hidden'}"]
    if op == "edit_text":
        e = s.entity(cmd.id)
        if e.type not in TEXT_TYPES:
            raise DraftingError("not_text", f"{cmd.id} is a {e.type}, not a text", {"id": cmd.id})
        if (rec := s.recognition.get(cmd.id)) is not None and states_scale(rec) and cmd.text != e.text:
            # one way to restate a scale (C3): the corrected text restates the one ratio it states, with its views
            found = _RATIO_IN_TEXT.findall(cmd.text)
            if len(found) != 1:
                raise DraftingError("scale_text", f"{cmd.id} states a scale: its corrected text states it once (n:m)",
                                    {"id": cmd.id})
            notes = _state_scale(s, EditAnnotation(op="edit_annotation", id=cmd.id, fields={
                "value": f"{found[0][0]}:{found[0][1]}", "text": cmd.text}), rec, origin=origin, actor=actor, at=at)
            if cmd.height is not None:
                _replace(s, parse_entity({**s.entity(cmd.id).model_dump(), "height": cmd.height}))
            return notes
        upd: dict[str, Any] = {"text": cmd.text}
        if cmd.height is not None:
            upd["height"] = cmd.height
        _replace(s, _mark_modified(parse_entity({**e.model_dump(), **upd})))
        if cmd.text != e.text:  # a recognised text's reading corrected (C4): its text is its whole content
            _decided(s, cmd.id, "correct", {"text": e.text}, {"text": cmd.text}, settles=spec.CONTENT_REASONS,
                     origin=origin, actor=actor, at=at)
        return [f"text {cmd.id}"]
    if op == "edit_dimension":
        e = s.entity(cmd.id)
        if e.type != "dimension":
            raise DraftingError("not_dimension", f"{cmd.id} is a {e.type}, not a dimension", {"id": cmd.id})
        _replace(s, _mark_modified(e.model_copy(update={"text_override": cmd.text_override or None})))
        _record_override(s, e.id, cmd.text_override or None, author=origin, actor=actor, at=at)
        return [f"dimension {cmd.id} text {'override' if cmd.text_override else 'measured'}"]
    if op == "define_block":
        b = cmd.block
        if b.name.upper().startswith("PR_") or b.name.startswith("*"):
            raise DraftingError("reserved_block_name", f"block name {b.name!r} is reserved")
        for i, old in enumerate(s.blocks):
            if old.name.upper() == b.name.upper():
                s.blocks[i] = b
                return [f"block {b.name} redefined"]
        s.blocks.append(b)
        return [f"block {b.name} defined"]
    if op == "insert_block":
        if s.block(cmd.block) is None:
            raise DraftingError("unknown_block", f"block {cmd.block!r} is not defined", {"block": cmd.block})
        e = parse_entity({"id": next_id(s), "type": "insert", "block": cmd.block, "insert": cmd.insert, "rotation": cmd.rotation,
                          "xscale": cmd.xscale, "yscale": cmd.yscale, "layer": cmd.layer, "origin": origin})
        s.entities.append(e)
        return [f"inserted {cmd.block} as {e.id}"]
    if op == "set_title_block":
        sh = s.sheet(cmd.sheet_id)
        if cmd.fields.get("scale", sh.title_block.get("scale", "")) != sh.title_block.get("scale", "") and _recognised(s, sh):
            raise DraftingError("recognised_sheet_scale", f"{sh.id} holds a recognised page: its scale is stated through "
                                "its scale record", {"sheet_id": sh.id})
        fields = {**sh.title_block, **{k: v for k, v in cmd.fields.items()}}
        fields = {k: v for k, v in fields.items() if v != ""}
        _edit_sheet(s, sh, {"title_block": fields})
        return [f"title block {cmd.sheet_id}: {', '.join(sorted(cmd.fields))}"]
    if op == "set_bom":
        sh = s.sheet(cmd.sheet_id)
        upd = {"bom": cmd.rows}
        if cmd.columns is not None:
            upd["bom_columns"] = cmd.columns
        _edit_sheet(s, sh, upd)
        return [f"BOM {cmd.sheet_id}: {len(cmd.rows)} row(s)"]
    if op == "set_sheet":
        sh = s.sheet(cmd.sheet_id)
        fixed = {"id", "modified", "deleted", "views"} & set(cmd.set)
        if fixed:
            raise DraftingError("invalid_command", f"set_sheet cannot change {', '.join(sorted(fixed))}")
        if "scale" in cmd.set and cmd.set["scale"] != sh.scale and _recognised(s, sh):
            # a recognised sheet's scale is the frame its content was placed in (paper ÷ model, the main view's)
            raise DraftingError("recognised_sheet_scale", f"{sh.id} holds a recognised page drawn at {sh.scale:g}; state "
                                "a view's scale through its scale record instead", {"sheet_id": sh.id})
        upd = dict(cmd.set)
        if "size" in upd and upd["size"] != "custom":
            upd.update(width=None, height=None)  # derived from the size
        _edit_sheet(s, sh, upd)
        return [f"sheet {cmd.sheet_id}: {', '.join(sorted(cmd.set))}"]
    if op == "set_underlay":
        u = _underlay(s, cmd.id)
        allowed = {"visible", "opacity", "origin", "rotation"}
        bad = set(cmd.set) - allowed
        if bad:
            raise DraftingError("invalid_command", f"underlay fields that can be set: {', '.join(sorted(allowed))}")
        _replace_underlay(s, Underlay.model_validate(u.model_dump() | cmd.set | {"modified": True}))
        return [f"underlay {cmd.id}"]
    if op in _FIELD_OPS:
        return _FIELD_OPS[op](s, cmd, origin=origin, actor=actor, at=at)
    if op == "resolve_conflict":
        for i, c in enumerate(s.conflicts):
            if c.id == cmd.conflict_id:
                prior = (c.resolution or {}).get("assumption_id")
                s.conflicts[i] = c.model_copy(update={"status": "resolved", "resolution": {
                    "by": "person" if origin == "person" else "ai", "value": cmd.value, "note": cmd.note, "user_id": actor, "at": at}})
                if origin == "person":  # an AI's choice among the readings is now a person's decision
                    _decide(s, [a for a in s.assumptions if a.get("id") == prior or c.id in (a.get("affected") or [])], cmd.value,
                            via="resolve_conflict", actor=actor, at=at, note=cmd.note)
                return [f"conflict {c.id} resolved"]
        raise DraftingError("conflict_not_found", f"no conflict {cmd.conflict_id!r}", {"id": cmd.conflict_id})
    if op == "confirm_assumption":
        if origin != "person":
            raise DraftingError("person_required", "only a person can confirm an assumption")
        found = [a for a in s.assumptions if a.get("id") == cmd.assumption_id]
        if not found:
            raise DraftingError("assumption_not_found", f"no assumption {cmd.assumption_id!r}", {"id": cmd.assumption_id})
        if (found[0].get("author") or "ai_turbo") == "person":
            raise DraftingError("not_an_ai_assumption", f"{cmd.assumption_id} was stated by a person; there is nothing to confirm")
        value = found[0].get("adopted") if "value" not in cmd.model_fields_set else cmd.value
        _decide(s, found, value, via="confirm_assumption", actor=actor, at=at, note=cmd.note)
        return [f"assumption {cmd.assumption_id} {found[0]['confirmation']['decision']}"]
    raise DraftingError("invalid_command", f"unknown op {op!r}")  # pragma: no cover - the union rejects it first


def _within(sheet: Sheet, p: P2) -> bool:
    w, h = sheet.model_size
    return sheet.origin[0] - TOL <= p[0] <= sheet.origin[0] + w + TOL and sheet.origin[1] - TOL <= p[1] <= sheet.origin[1] + h + TOL


def _placed_sheet(s: DraftState, e: Any, rec: spec.FieldRecord | None) -> Sheet | None:
    """The sheet a recognised entity was placed on: its record's page's sheet, else the one sheet holding the page
    whose hash its ``source_ref`` (``rec/<hash16>/<primitives>``) names, wherever the entity was moved since; equal
    pages sit on several sheets, and then it is the one it lies on."""
    if rec is not None:
        return record_sheet(s, rec)
    ref = str(e.source_ref or "")
    if not ref.startswith("rec/"):
        return None
    ids = {p.sheet_id for p in s.recognition_pages if p.sheet_id and p.page_hash[:16] == ref[4:20]}
    pts = entity_points(e)
    return next((x for x in s.sheets if x.id in ids and (len(ids) == 1 or not pts or _within(x, pts[0]))), None)


def _reject(rec: spec.FieldRecord, *, by: str | None, at: str | None, reason: str) -> None:
    old = {"status": rec.status, "signature": rec.signature}
    rec.status = "rejected"
    _log(rec, spec.ReviewEvent(action="reject", by=by, at=at, reason=reason, old=old,
                               new={"status": rec.status, "signature": rec.signature}))


def _delete(s: DraftState, ids: set[str], *, origin: str, actor: str | None, at: str | None, reason: str = "") -> None:
    """Remove entities. Every field-bearing entity drops them from its refs, and a field record bound to one gets a
    ``stale`` binding (nothing is rebound to whatever comes next in the list, N18). A person's deletion of a recognised
    entity is kept, so that a later recognition merge never undoes it (N17): its field record becomes ``rejected``
    (deleting a field's entity rejects the field); recognised geometry, and the entity of a record that states a scale
    (it cannot be rejected), leave a tombstone on the sheet they were placed on."""
    ents = {e.id: e for e in s.entities}
    gone = [e for e in s.entities if e.id in ids]
    s.entities = [e for e in s.entities if e.id not in ids]
    for i, e in enumerate(s.entities):
        if e.type in TARGETED_TYPES and any(r in ids for r in e.refs):
            s.entities[i] = _mark_modified(e.model_copy(update={"refs": [r for r in e.refs if r not in ids]}))
    for key, rec in s.recognition.items():
        lost = sorted({t.entity_id for t in targets_of(rec, ents.get(rec.entity_id), ents)} & ids)
        if lost and key not in ids and rec.status != "rejected":
            _invalidate(rec, f"target deleted: {', '.join(lost)}", at=at, stale_binding=True)
    if origin != "person":
        return
    for e in gone:
        rec = s.recognition.get(e.id)
        if rec is not None and rec.status != "rejected" and not states_scale(rec):
            _reject(rec, by=actor, at=at, reason=reason or "deleted by a person")
            continue
        sheet = _placed_sheet(s, e, rec)
        if sheet is not None:
            sheet.deleted = [*sheet.deleted, spec.Tombstone(entity=e.model_dump(mode="json"), by=actor, at=at)]


def _remeasured(s: DraftState, eid: str, reasons: list[str], *, actor: str | None, at: str | None,
                rescaled: bool = False) -> list[str]:
    """``measure:`` recomputed from the geometry where it can be decided here: a dimension whose nominal equals its
    measured value × DIMLFAC to float precision agrees under any uncertainty bound, so it has no measurement issue
    left and its open measured-vs-nominal conflict is settled. Anything else keeps the recognition's finding: the
    drafting model does not know the page's geometry uncertainty, so it never clears a near miss. A dimension whose
    DIMLFAC changed since the recognition measured it (``rescaled``: a stated view scale) has no finding left to keep:
    it conflicts when its nominal is off its written precision (:func:`nominal_consistent`), else it is unverifiable."""
    e = next((x for x in s.entities if x.id == eid), None)
    if e is None or e.type != "dimension":
        return reasons
    shown = shown_value(e)
    if e.nominal is None or abs(float(spec.dec(e.nominal)) - shown) > 1e-6 * max(1.0, abs(shown)):
        if not rescaled:
            return reasons
        found = "measured_conflicts_nominal" if nominal_consistent(e) is False else "measurement_unverifiable"
        return [*spec.without(reasons, spec.MEASURE_REASONS), f"measure:{found}"]
    for i, c in enumerate(s.conflicts):
        if c.subject == eid and c.kind == "reading_mismatch" and c.status == "open":
            s.conflicts[i] = c.model_copy(update={"status": "resolved", "resolution": {
                "by": "person", "user_id": actor, "at": at, "value": e.nominal,
                "note": "the corrected nominal agrees with the measured geometry"}})
    return spec.without(reasons, spec.MEASURE_REASONS)


def _binding_facts(s: DraftState, e: Any) -> tuple[spec.Binding, list[str]]:
    """What a rebind establishes from the targets alone (gate condition 3, as far as the drafting model decides it):
    no targets — ``unbound``; a diameter / radius dimension — each target a circle / arc of its size (else
    ``inconsistent``), as many as its ``n×`` count (else ``count_mismatch``); another counted dimension — the count is
    not verifiable here. The person chose the targets, so the binding is resolved and these facts stay open reasons."""
    if not e.refs:
        return "unbound", ["binding:unbound"]
    if e.type != "dimension":
        return "resolved", []
    out = []
    if e.dimtype in ("diameter", "radius"):
        ents = {x.id: x for x in s.entities}
        sized = [r for r in e.refs if ents[r].type in ("circle", "arc") and abs(ents[r].radius - e.radius) <= ATTACH_TOL]
        if len(sized) < len(e.refs):
            out.append("binding:inconsistent")
        if len(sized) != (e.count or 1):
            out.append("binding:count_mismatch")
    elif e.count is not None:
        out.append("binding:count_not_verifiable")
    return "resolved", out


_BY_AI = {"correct": "text:correct_by_ai", "rebind": "binding:rebind_by_ai"}


def _decided(s: DraftState, eid: str, action: Literal["correct", "rebind"], old: dict[str, Any], new: dict[str, Any], *,
             origin: str, actor: str | None, at: str | None, settles: tuple[str, ...] = (),
             binding: list[str] | None = None) -> None:
    """Record a command's change on the field record (if there is one). A command settles only what it touched: the
    reason prefixes in ``settles``, the binding facts a rebind recomputed (``binding``), ``measure:`` recomputed
    (:func:`_remeasured`), and a person's correction the page conditions under the field (they read the source there).
    The status is :func:`annotation_spec.field_status` of what is left: a person's correction with nothing open is
    ``corrected`` with its new signature; a rebind never accepts; an AI's change keeps a reason for a person."""
    rec = s.recognition.get(eid)
    if rec is None:
        return
    person = origin == "person"
    _log(rec, spec.ReviewEvent(action=action, by=actor if person else "ai", at=at, old=old, new=new))
    if person and action == "correct":
        settles = (*settles, *spec.PAGE_CONDITION_REASONS)
    reasons = spec.without(rec.reasons, settles)
    if binding is not None:
        reasons = spec.without(reasons, spec.BINDING_REASONS) + binding
    reasons = _remeasured(s, eid, reasons, actor=actor, at=at)
    _set_reasons(rec, reasons if person else [*reasons, _BY_AI[action]])
    rec.status = spec.field_status(rec.reasons, action if person else "ai")
    rec.signature = record_signature(s, rec) if rec.status in spec.ACCEPTED else None


def _edit_annotation(s: DraftState, cmd: EditAnnotation, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    rec = s.recognition.get(cmd.id)
    if rec is not None and states_scale(rec):
        return _state_scale(s, cmd, rec, origin=origin, actor=actor, at=at)
    e = s.entity(cmd.id)
    allowed = EDITABLE_FIELDS.get(e.type)
    if allowed is None:
        raise DraftingError("not_annotation", f"{cmd.id} is a {e.type}, not an annotation or a text", {"id": cmd.id})
    bad = sorted(set(cmd.fields) - set(allowed))
    if bad:
        raise DraftingError("invalid_command", f"{e.type} fields that edit_annotation corrects: {', '.join(allowed)}",
                            {"fields": bad})
    new = _mark_modified(parse_entity({**e.model_dump(), **cmd.fields}))
    _replace(s, new)
    whole = set(allowed) <= set(cmd.fields)  # the edit states the field's whole content
    _decided(s, cmd.id, "correct", {k: _json(getattr(e, k)) for k in cmd.fields},
             {k: _json(getattr(new, k)) for k in cmd.fields}, settles=spec.CONTENT_REASONS if whole else (),
             origin=origin, actor=actor, at=at)
    return [f"annotation {cmd.id}: {', '.join(sorted(cmd.fields))}"]


_RATIO = r"(\d+(?:\.\d+)?)\s*[:：∶]\s*(\d+(?:\.\d+)?)"
_RATIO_RE = re.compile(rf"^\s*{_RATIO}\s*$")
_RATIO_IN_TEXT = re.compile(_RATIO)


def governed_views(rec: spec.FieldRecord, *, has_entity: bool) -> list[str]:
    """The views a scale record scales (C3): ``normalized.governs`` (every record that states a scale: a view label, a
    title-block scale, a view's own scale record; the sheet's view ids); a view's own record saved before it carried
    one, keyed by the view and without an entity, scales its view."""
    governs = rec.normalized.get("governs")
    if isinstance(governs, list):
        return [str(v) for v in governs]
    return [rec.evidence.view_id] if not has_entity and rec.evidence.view_id else []


def _states_ratio(text: str, scale: Decimal) -> bool:
    """The text states one scale, and it is this one."""
    found = _RATIO_IN_TEXT.findall(text)
    return len(found) == 1 and all(Decimal(x) > 0 for x in found[0]) and Decimal(found[0][0]) / Decimal(found[0][1]) == scale


def _state_scale(s: DraftState, cmd: EditAnnotation, rec: spec.FieldRecord, *, origin: str, actor: str | None,
                 at: str | None) -> list[str]:
    """A person restates a scale through any record that states one (``{"value": "2:1"}``, C3). A record that is a
    text keeps stating what the record says: its ``"text"`` as corrected, or its one written ratio replaced by the new
    one; a text that would not state exactly that scale is refused (``scale_text``). The views it governs on its sheet
    follow: their dimensions' DIMLFAC = sheet scale ÷ view scale, so they display true size (their geometry stays at
    its paper position, like a detail view's), and the fields read in them have their view-scale reasons settled
    (:func:`_settled`). The record's content is the scale: it is the person's (``scale_source`` ``calibrated``) and
    settles its content and ``scale:`` reasons."""
    if origin != "person":
        raise DraftingError("person_required", "only a person can state a view's scale")
    ents = {e.id: e for e in s.entities}
    entity = ents.get(cmd.id)
    m = _RATIO_RE.match(str(cmd.fields.get("value", "")))
    keys = {"value", "text"} if entity is not None and entity.type in TEXT_TYPES else {"value"}
    if not {"value"} <= set(cmd.fields) <= keys or m is None or Decimal(m[1]) <= 0 or Decimal(m[2]) <= 0:
        raise DraftingError("invalid_command", 'a scale record takes {"value": "n:m"} (2:1, 1:2.5) and, when it is a '
                            'text, its corrected "text"', {"id": cmd.id})
    views = governed_views(rec, has_entity=entity is not None)
    sheet = record_sheet(s, rec)
    if sheet is None or not views:
        raise DraftingError("view_not_placed", f"{cmd.id} does not state the scale of a view placed on a sheet", {"id": cmd.id})
    ratio, exact = f"{m[1]}:{m[2]}", Decimal(m[1]) / Decimal(m[2])
    dimlfac = round(sheet.scale / float(exact), 12)
    if not 0 < dimlfac <= 1e4:
        raise DraftingError("invalid_command", f"scale {ratio} does not fit the sheet scale {sheet.scale:g}", {"id": cmd.id})
    text = None
    if "text" in keys:
        text = cmd.fields.get("text")
        if text is None and len(_RATIO_IN_TEXT.findall(entity.text)) == 1:  # type: ignore[union-attr]
            text = _RATIO_IN_TEXT.sub(ratio, entity.text)  # type: ignore[union-attr]
        if text is None or not _states_ratio(text, exact):
            raise DraftingError("scale_text", f"{cmd.id} is the text that states this scale: give its corrected text, "
                                f"stating {ratio} once", {"id": cmd.id})
    followed = _follow_scale(s, sheet, views, dimlfac, why=f"view scale stated ({ratio})", actor=actor, at=at)
    stated = {"scale": ratio} if rec.kind == "view_label" else {"value": ratio, "scale": float(exact), "dimlfac": dimlfac}
    old = {k: rec.normalized.get(k) for k in (*stated, "scale_source")}
    if text is not None and text != entity.text:  # type: ignore[union-attr]
        old["text"] = entity.text  # type: ignore[union-attr]
        _replace(s, _mark_modified(parse_entity({**entity.model_dump(), "text": text})))  # type: ignore[union-attr]
        if sheet.title_block.get("scale") == entity.text:  # type: ignore[union-attr]  # the title block's scale cell
            _edit_sheet(s, sheet, {"title_block": {**sheet.title_block, "scale": text}})
    rec.normalized = {**rec.normalized, **stated, "scale_source": "calibrated"}
    _decided(s, cmd.id, "correct", old, {**stated, **({"text": text} if text is not None else {}),
                                         "scale_source": "calibrated", "views": views, "dimensions": followed},
             settles=(*spec.CONTENT_REASONS, *spec.SCALE_REASONS), origin=origin, actor=actor, at=at)
    return [f"scale {cmd.id}: {ratio} ({', '.join(views)}; {len(followed)} dimension(s) follow)"]


def _follow_scale(s: DraftState, sheet: Sheet, views: list[str], dimlfac: float, *, why: str, actor: str | None,
                  at: str | None, keys: Any = None, person: bool = True) -> list[str]:
    """The fields read in views a person stated the scale of (``keys``: only these records) follow it: their
    dimensions' DIMLFAC (a person's command marks them modified; a recognition merge places its reading at the person's
    scale), and their reasons are decided again (:func:`_settled`): the view-scale reasons go (paper-scale ones stay)
    and ``measure:`` is recomputed — at the new DIMLFAC the recognition's measurement no longer holds. Returns the
    dimensions whose DIMLFAC changed."""
    ents = {e.id: e for e in s.entities}
    read = [r for k, r in s.recognition.items()  # the fields read in those views (a scale record is settled by its own)
            if (keys is None or k in keys) and r.evidence.view_id in views and not states_scale(r)
            and record_sheet(s, r) is sheet]
    saved = {r.entity_id for r in read if r.revision in (None, record_signature(s, r, ents))}
    followed = []
    for r in read:
        dim = ents.get(r.entity_id)
        if dim is not None and dim.type == "dimension" and dim.dimtype != "angular" and dim.dimlfac != dimlfac:
            new = dim.model_copy(update={"dimlfac": dimlfac})
            _replace(s, _mark_modified(new) if person else new)
            followed.append(dim.id)
    _settled(s, read, lambda r: _remeasured(s, r.entity_id, [x for x in r.reasons if not x.startswith(spec.SCALE_REASONS)
                                                             or x.startswith(spec.PAPER_SCALE_REASONS)],
                                            actor=actor, at=at, rescaled=r.entity_id in followed),
             why=why, actor=actor, at=at, saved=saved)
    return followed


def settle_stated_scales(s: DraftState, keys: Any) -> None:
    """After a recognition merge: the records it wrote (``keys``) in a view whose scale a person stated (a scale record
    they restated, :func:`_state_scale`) are placed and judged at the person's scale, never at the run's."""
    ents = {e.id for e in s.entities}
    for rec in list(s.recognition.values()):
        if not (states_scale(rec) and rec.normalized.get("scale_source") == "calibrated"
                and any(ev.action == "correct" for ev in rec.review)):
            continue
        m = _RATIO_RE.match(str(rec.normalized.get("scale" if rec.kind == "view_label" else "value") or ""))
        sheet = record_sheet(s, rec)
        views = governed_views(rec, has_entity=rec.entity_id in ents)
        if m is None or sheet is None or not views or Decimal(m[1]) <= 0 or Decimal(m[2]) <= 0:
            continue
        _follow_scale(s, sheet, views, round(sheet.scale / float(Decimal(m[1]) / Decimal(m[2])), 12),
                      why=f"view scale stated ({m[1]}:{m[2]})", actor=None, at=None, keys=keys, person=False)


def _drive(s: DraftState, cmd: DriveDimension, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    dim = s.entity(cmd.id)
    if dim.type != "dimension" or dim.dimtype not in ("diameter", "radius"):
        raise DraftingError("not_drivable", "only a diameter or radius dimension drives geometry", {"id": cmd.id})
    bound = [s.entity(r) for r in dim.refs] if all(r in {e.id for e in s.entities} for r in dim.refs) else []
    if not bound or any(t.type not in ("circle", "arc") or abs(t.radius - dim.radius) > ATTACH_TOL for t in bound):
        raise DraftingError("dimension_not_bound", f"{cmd.id} must be bound to the circle(s) / arc(s) it measures "
                            "(set_targets) before it can drive them", {"id": cmd.id, "refs": dim.refs})
    radius = float(spec.dec(cmd.value)) / dim.dimlfac / (2.0 if dim.dimtype == "diameter" else 1.0)
    if not 0 < radius <= MAX_COORD:
        raise DraftingError("invalid_command", f"value {cmd.value} gives no valid radius", {"id": cmd.id})
    for t in bound:
        _replace(s, _mark_modified(t.model_copy(update={"radius": _clean(radius)})))
    _replace(s, _mark_modified(dim.model_copy(update={"radius": _clean(radius), "nominal": cmd.value})))
    _decided(s, cmd.id, "correct", {"nominal": dim.nominal, "radius": dim.radius},
             {"nominal": cmd.value, "radius": _clean(radius), "driven": [t.id for t in bound]},
             origin=origin, actor=actor, at=at)
    return [f"dimension {cmd.id} drives {', '.join(t.id for t in bound)} to {cmd.value}"]


def _set_targets(s: DraftState, cmd: SetTargets, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    e = s.entity(cmd.id)
    if e.type not in TARGETED_TYPES:
        raise DraftingError("not_annotation", f"{cmd.id} is a {e.type}, which has no targets", {"id": cmd.id})
    refs = list(dict.fromkeys(cmd.refs))
    for r in refs:
        s.entity(r)  # entity_not_found for an unknown id
    if cmd.id in refs:
        raise DraftingError("invalid_command", "an entity cannot target itself", {"id": cmd.id})
    new = _mark_modified(e.model_copy(update={"refs": refs}))
    _replace(s, new)
    binding, facts = _binding_facts(s, new)
    if cmd.id in s.recognition:
        s.recognition[cmd.id].binding = binding
    _decided(s, cmd.id, "rebind", {"refs": list(e.refs)}, {"refs": refs}, binding=facts, origin=origin, actor=actor,
             at=at)
    return [f"targets {cmd.id}: {', '.join(refs) or 'none'}"]


def _review_fields(s: DraftState, cmd: ReviewFields, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    if origin != "person":
        raise DraftingError("person_required", "only a person can confirm or reject recognised fields")
    ids = [d.id for d in cmd.decisions]
    if len(set(ids)) != len(ids):
        raise DraftingError("invalid_command", "one decision per field")
    for d in cmd.decisions:
        _review(s, d, actor=actor, at=at)
    done = Counter(d.action for d in cmd.decisions)
    return [f"fields {', '.join(f'{n} {a}ed' for a, n in sorted(done.items()))}"]


def _review(s: DraftState, d: ReviewDecision, *, actor: str | None, at: str | None) -> None:
    rec = s.recognition.get(d.id)
    if rec is None:
        raise DraftingError("field_not_found", f"no recognised field for {d.id!r}", {"id": d.id})
    ents = {e.id: e for e in s.entities}
    if d.action == "reject":
        if states_scale(rec):
            raise DraftingError("scale_not_rejectable", f"{d.id} states a view scale; a scale cannot be rejected (state "
                                "the right scale or confirm it)", {"id": d.id})
        if d.id in ents:
            _delete(s, {d.id}, origin="person", actor=actor, at=at, reason=d.reason)  # rejects the record
        else:
            _reject(rec, by=actor, at=at, reason=d.reason)
        return
    e = ents.get(d.id)
    targets = targets_of(rec, e, ents)
    binding = "stale" if any(t.entity_id not in ents for t in targets) else rec.binding
    if binding in ("unbound", "ambiguous") and e is not None and e.type in TEXT_TYPES:  # a text, a size text or a
        binding = "resolved" if targets else "not_applicable"  # leader is confirmed as the text it is (C4); a stale one
        # lost a target: rebind or reject it
    if rec.critical and binding in UNBOUND:
        raise DraftingError("field_not_bound", f"{d.id} is a critical field with a {binding} binding; bind it "
                            "(set_targets) before confirming", {"id": d.id, "binding": binding})
    if e is None and rec.kind in ENTITY_KINDS:
        raise DraftingError("field_entity_missing", f"{d.id} is no longer in the drawing; reject the field instead", {"id": d.id})
    old = {"status": rec.status, "binding": rec.binding, "signature": rec.signature}
    rec.targets, rec.binding = targets, binding
    rec.status = spec.field_status(rec.reasons, "confirm")
    rec.signature = record_signature(s, rec, ents)
    _log(rec, spec.ReviewEvent(action="confirm", by=actor, at=at, reason=d.reason, old=old,
                               new={"status": rec.status, "binding": rec.binding, "signature": rec.signature}))


def _acknowledge(s: DraftState, cmd: AcknowledgeCondition, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    """C1: a person's decision on one condition of a page (who / when); the first decision stands."""
    if origin != "person":
        raise DraftingError("person_required", "only a person can acknowledge a page condition")
    page = next((p for p in s.recognition_pages if (p.source_id, p.page_index) == (cmd.source_id, cmd.page_index)), None)
    wanted = spec.LedgerCondition(code=cmd.code, bbox=cmd.bbox)
    cond = next((c for c in page.conditions if c.same(wanted)), None) if page is not None else None
    if cond is None:
        raise DraftingError("condition_not_found", f"page {cmd.source_id}/{cmd.page_index} has no condition {cmd.code} "
                            "there", {"source_id": cmd.source_id, "page_index": cmd.page_index, "code": cmd.code})
    if cond.acknowledged is None:
        cond.acknowledged = spec.Acknowledgement(by=actor, at=at, note=cmd.note)
    return [f"condition {cmd.code} of {cmd.source_id}/{cmd.page_index} acknowledged"]


def _calibrate(s: DraftState, cmd: Calibrate, *, origin: str, actor: str | None, at: str | None) -> list[str]:
    """Two image points and their distance fix an underlay's scale. A person's calibration is ``calibrated``: it
    settles the matching assumptions and, for a recognised page's render, the page's paper scale
    (:func:`settle_paper_scale`). An AI's is an assumption (``assumed``) and never replaces a person's (N17)."""
    u = _underlay(s, cmd.underlay_id)
    px = _dist(cmd.p1_px, cmd.p2_px)
    if px < 1.0:
        raise DraftingError("calibration_points_too_close", "the two calibration points must be at least 1 px apart")
    person = origin == "person"
    if not person and u.calibration.by_person:
        raise DraftingError("person_required", f"{u.id} carries a person's calibration; only a person changes it",
                            {"id": u.id})
    cal = Calibration(status="calibrated" if person else "assumed", p1_px=cmd.p1_px, p2_px=cmd.p2_px,
                      distance_mm=cmd.distance_mm, mm_per_px=cmd.distance_mm / px, by=actor if person else None, at=at,
                      author="person" if person else "ai")
    sheet = next((x for x in s.sheets if x.id == u.sheet_id), None)
    if person and sheet is not None and u.calibration.author == "recognition" and u.calibration.mm_per_px:
        for p in s.recognition_pages:  # content saved before the ledger kept the scale a page was read at
            if p.sheet_id == sheet.id and p.read_mm_per_px is None:
                p.read_mm_per_px = u.calibration.mm_per_px * sheet.scale
    _replace_underlay(s, u.model_copy(update={"calibration": cal}))
    if person:
        _decide(s, [a for a in s.assumptions if a.get("id") == u.calibration.assumption_id or u.id in (a.get("affected") or [])],
                cal.mm_per_px, via="calibrate", actor=actor, at=at)
        if sheet is not None:
            settle_paper_scale(s, sheet.id, actor=actor, at=at)
    return [f"underlay {u.id} {cal.status}: {fmt(cal.mm_per_px or 0, 6)} mm/px"]


def settle_paper_scale(s: DraftState, sheet_id: str, *, keys: Any = None, actor: str | None = None,
                       at: str | None = None) -> None:
    """The recognised page(s) on this sheet whose render a person calibrated (R2-37): their paper scale is
    ``calibrated``, and every field read there (``keys``: only these records) has its paper-scale reasons decided
    again against the scale the page was read at (``read_mm_per_px``): none when the person's scale agrees with it to
    a pixel at each calibration point and those points resolve :data:`CALIBRATION_RESOLUTION_REL`, else
    ``scale:read_before_calibration`` — its geometry and measurements were made at another scale, or at one the
    calibration cannot verify. Each calibration is compared with the reading, never with an earlier calibration. Runs on a
    person's calibration and after a recognition merge onto such a page."""
    u = next((x for x in s.underlays if x.sheet_id == sheet_id and x.calibration.by_person), None)
    sheet = next((x for x in s.sheets if x.id == sheet_id), None)
    if u is None or sheet is None:
        return
    cal = u.calibration
    px = _dist(cal.p1_px, cal.p2_px) if cal.p1_px is not None and cal.p2_px is not None else 0.0
    for p in (p for p in s.recognition_pages if p.sheet_id == sheet_id):
        p.paper_scale_status = "calibrated"
        agrees = (px > 0 and 2.0 / px <= CALIBRATION_RESOLUTION_REL and p.read_mm_per_px is not None
                  and cal.mm_per_px is not None
                  and abs(cal.mm_per_px * sheet.scale / p.read_mm_per_px - 1.0) <= 2.0 / px)
        recs = [r for k, r in s.recognition.items() if (keys is None or k in keys) and record_page(s, r) is p]
        _settled(s, recs, lambda r: [*spec.without(r.reasons, spec.PAPER_SCALE_REASONS),
                                     *([] if agrees else ["scale:read_before_calibration"])],
                 why="page calibrated", actor=actor, at=at)


def _settled(s: DraftState, recs: list[spec.FieldRecord], reasons_of: Any, *, why: str, actor: str | None,
             at: str | None, saved: set[str] | None = None) -> None:
    """A person settled a fact the gate judged these fields on (a page's paper scale, a view's scale): each gets the
    reasons ``reasons_of`` gives. A field only the gate decided, whose content is still as saved (``saved``: their
    keys, taken before the settling command changed any content; else checked now against ``revision``), is decided
    by the gate again on them: accepted with its current signature, or open again (logged as the gate's
    ``auto_accept`` event either way). A person's decision stands, and so does a change no save has judged yet."""
    for rec in recs:
        reasons = list(dict.fromkeys(reasons_of(rec)))[-20:]
        as_saved = rec.entity_id in saved if saved is not None else rec.revision in (None, record_signature(s, rec))
        gate = as_saved and all(ev.action == "auto_accept" for ev in rec.review)
        status = spec.field_status(reasons) if gate else rec.status
        signature = (record_signature(s, rec) if status in spec.ACCEPTED else None) if gate else rec.signature
        if (reasons, status, signature) == (rec.reasons, rec.status, rec.signature):
            continue
        old = {"status": rec.status, "reasons": list(rec.reasons)}
        rec.reasons, rec.status, rec.signature = reasons, status, signature
        if gate:
            _log(rec, spec.ReviewEvent(action="auto_accept", by=actor, at=at, reason=f"recognition gate: {why}", old=old,
                                       new={"status": status, "reasons": reasons, "signature": signature}))


#: The commands on recognised fields and pages (kept out of :func:`_apply_one`'s dispatch).
_FIELD_OPS: dict[str, Any] = {"edit_annotation": _edit_annotation, "drive_dimension": _drive, "set_targets": _set_targets,
                              "review_fields": _review_fields, "acknowledge_condition": _acknowledge,
                              "calibrate": _calibrate}


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(a)), abs(float(b)))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same_value(x, y) for x, y in zip(a, b))
    return str(a) == str(b) if a is not None and b is not None else a is b


def _decide(s: DraftState, found: list[dict[str, Any]], value: Any, *, via: str, actor: str | None, at: str | None, note: str = "") -> None:
    """Record a person's decision on AI / rule assumptions of this new version (W0 §2.2): the assumption stays as the
    AI / rule wrote it and carries ``confirmation`` (author person, who, when, value; confirmed = the adopted value,
    corrected = another value, made by this version). Earlier versions keep their undecided record."""
    for a in found:
        if (a.get("author") or "ai_turbo") == "person":
            continue
        decision = "confirmed" if _same_value(value, a.get("adopted")) else "corrected"
        a["confirmation"] = {"author": "person", "by": actor, "at": at, "value": value, "decision": decision, "via": via,
                             "note": note[:500]}


def _record_override(s: DraftState, eid: str, text: str | None, *, author: str, actor: str | None, at: str | None) -> None:
    rec = s.provenance.get(eid) or AnnotationProvenance()
    rec.override = OverrideRecord(text=text, author="ai" if author == "ai" else "person", by=actor, at=at)
    s.provenance[eid] = rec


def _recognised(s: DraftState, sh: Sheet) -> bool:
    """The sheet holds a recognised page (the page ledger placed one on it)."""
    return any(p.sheet_id == sh.id for p in s.recognition_pages)


def _edit_sheet(s: DraftState, sh: Sheet, update: dict[str, Any]) -> None:
    """An edit command's change of a sheet. On a recognised sheet what it changed is recorded (``Sheet.modified``: a
    title-block field ``title_block.<field>``, ``bom``, another sheet key; as ``modified`` marks an edited entity read
    from a source) so a recognition merge keeps it; a value set to what it was is no change."""
    try:
        new = Sheet.model_validate(sh.model_dump() | update)
    except ValidationError as exc:
        raise DraftingError("invalid_sheet", _first_error(exc), {"errors": _errors(exc)}) from exc
    if _recognised(s, sh):
        old_d, new_d = sh.model_dump(), new.model_dump()
        changed = [f"title_block.{k}" for k in {*sh.title_block, *new.title_block} if sh.title_block.get(k) != new.title_block.get(k)]
        changed += ["bom"] if (sh.bom, sh.bom_columns) != (new.bom, new.bom_columns) else []
        changed += [k for k in update if k not in ("title_block", "bom", "bom_columns") and old_d.get(k) != new_d.get(k)]
        new.modified = sorted({*sh.modified, *changed})
    s.sheets = [new if x.id == new.id else x for x in s.sheets]


def _underlay(s: DraftState, uid: str) -> Underlay:
    for u in s.underlays:
        if u.id == uid:
            return u
    raise DraftingError("underlay_not_found", f"no underlay {uid!r}", {"id": uid})


def _replace_underlay(s: DraftState, new: Underlay) -> None:
    s.underlays = [new if u.id == new.id else u for u in s.underlays]


def scale_status(state: DraftState, *, units_known: bool = True) -> str:
    """unknown (an underlay is not calibrated, or the source had no units), assumed, calibrated or native."""
    statuses = [u.calibration.status for u in state.underlays]
    if "unknown" in statuses or not units_known:
        return "unknown"
    if "assumed" in statuses:
        return "assumed"
    if statuses:
        return "calibrated"
    return "native"


# --------------------------------------------------------------------------- #
# drafting.rules: structure / rule checks (standard only, via policy.run_check)
# --------------------------------------------------------------------------- #

RULES_VERSION = "drafting-rules/1"


def _item(rule: str, status: str, message: str, ids: list[str] | None = None, **details: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"rule": rule, "status": status, "message": message}
    if ids:
        out["ids"] = ids[:50]
    if details:
        out["details"] = details
    return out


def check_rules(state: DraftState, *, units_known: bool = True) -> dict[str, Any]:
    """The ``drafting.rules`` report: closed hatch boundaries, dimensions attached to existing geometry, title
    block present, no zero-length entities, readings vs measurement, calibration, open conflicts, unsupported
    objects. ``status`` is failed when any item failed (warnings do not fail)."""
    items: list[dict[str, Any]] = []
    ents = {e.id: e for e in state.entities}
    geometry = [e for e in state.entities if e.type in GEOMETRY_TYPES]

    zero = []
    for e in state.entities:
        if e.type == "line" and _dist(e.p1, e.p2) < TOL:
            zero.append(e.id)
        elif e.type == "polyline" and _poly_length(list(e.points), e.bulges, e.closed) < TOL:
            zero.append(e.id)
        elif e.type in ("circle", "arc") and e.radius < TOL:
            zero.append(e.id)
        elif e.type == "arc" and abs(_arc_sweep(e.start_angle, e.end_angle)) < 1e-9:
            zero.append(e.id)
        elif e.type in ("text", "mtext") and not e.text.strip():
            zero.append(e.id)
        elif e.type == "dimension" and measure(e)[0] < TOL:
            zero.append(e.id)
    items.append(_item("entity.zero_length", "failed" if zero else "passed",
                       f"{len(zero)} zero-length / empty entit{'y' if len(zero) == 1 else 'ies'}" if zero else "no zero-length entities",
                       zero))

    open_loops = []
    for e in state.entities:
        if e.type != "hatch":
            continue
        bad = False
        for lp in e.loops:
            if lp.points is not None:
                pts = list(lp.points)
                if len(pts) >= 2 and _dist(pts[0], pts[-1]) < TOL:
                    pts = pts[:-1]
                if len(pts) < 3 or (not lp.bulges and abs(_polygon_area(pts)) < TOL):
                    bad = True
            elif not lp.radius or lp.radius < TOL:
                bad = True
        for ref in e.boundary_refs:
            b = ents.get(ref)
            if b is None or not ((b.type == "polyline" and b.closed) or b.type == "circle"):
                bad = True
        if bad:
            open_loops.append(e.id)
    items.append(_item("hatch.closed_boundary", "failed" if open_loops else "passed",
                       f"{len(open_loops)} hatch(es) without a closed boundary" if open_loops else "every hatch boundary is closed",
                       open_loops))

    detached: list[str] = []
    for e in state.entities:
        if e.type != "dimension":
            continue
        if any(r not in ents for r in e.refs):
            detached.append(e.id)
            continue
        if e.dimtype in ("diameter", "radius"):
            assert e.center is not None and e.radius is not None
            ok = any(g.type in ("circle", "arc") and _dist(g.center, e.center) <= ATTACH_TOL and abs(g.radius - e.radius) <= ATTACH_TOL
                     for g in geometry) or any(
                g.type == "polyline" and g.bulges and distance_to(g, (e.center[0] + e.radius, e.center[1])) <= ATTACH_TOL
                for g in geometry)
        else:
            pts = [e.p1, e.p2]
            ok = all(any(distance_to(g, p) <= ATTACH_TOL for g in geometry) for p in pts if p is not None)
        if not ok:
            detached.append(e.id)
    items.append(_item("dimension.attached", "failed" if detached else "passed",
                       f"{len(detached)} dimension(s) not on existing geometry" if detached else "every dimension is attached to geometry",
                       detached))

    missing_title = []
    for sh in state.sheets:
        if sh.draw_frame:
            if not (sh.title_block.get("title") and sh.title_block.get("drawing_number")):
                missing_title.append(sh.id)
        elif not sh.title_readings:
            missing_title.append(sh.id)
    if not state.sheets:
        missing_title.append("(no sheet)")
    items.append(_item("title_block.present", "failed" if missing_title else "passed",
                       f"title block without title / drawing number on {', '.join(missing_title)}" if missing_title
                       else "every sheet has a title block", missing_title))

    # An assumed scale (Turbo / rule) is no calibration: the rule fails until a person calibrates the underlay.
    uncal = [u.id for u in state.underlays if u.calibration.status != "calibrated"]
    assumed = [u.id for u in state.underlays if u.calibration.status == "assumed"]
    if state.underlays:
        items.append(_item("underlay.calibrated", "failed" if uncal else "passed",
                           f"image underlay(s) {', '.join(uncal)} not calibrated by a person (two points + a known distance)"
                           + (f"; {', '.join(assumed)} only has an assumed scale" if assumed else "") if uncal
                           else "every underlay was calibrated by a person", uncal))
    if not units_known:
        items.append(_item("units.known", "warning", "the source declares no drawing units; values are shown as stored"))

    mismatch = [eid for eid, p in state.provenance.items() if "reading_mismatch" in p.flags]
    items.append(_item("reading.matches_geometry", "warning" if mismatch else "passed",
                       f"{len(mismatch)} dimension text(s) differ from the measured geometry (kept and flagged)" if mismatch
                       else "displayed dimension values match the geometry", mismatch))
    open_c = [c.id for c in state.conflicts if c.status == "open"]
    if open_c:
        items.append(_item("conflict.open", "warning", f"{len(open_c)} open conflict note(s)", open_c))
    status = "failed" if any(i["status"] == "failed" for i in items) else "passed"
    return {"check": "drafting.rules", "status": status, "rules_version": RULES_VERSION, "items": items,
            "failed": sum(1 for i in items if i["status"] == "failed"),
            "warnings": sum(1 for i in items if i["status"] == "warning")}


# --------------------------------------------------------------------------- #
# Native annotation representation (DXF / DWG): shared by the writer, the import and the read-back
# --------------------------------------------------------------------------- #

#: AutoCAD GDT font (gdt.shx) characters of the ISO 1101 symbols and modifiers (``{\Fgdt;j}`` = position).
GDT_CODES: dict[str, str] = {
    "straightness": "u", "flatness": "c", "circularity": "e", "cylindricity": "g", "profile_line": "k",
    "profile_surface": "d", "parallelism": "f", "perpendicularity": "b", "angularity": "a", "position": "j",
    "concentricity": "r", "symmetry": "i", "circular_runout": "h", "total_runout": "t",
}
GDT_DIAMETER = "n"
GDT_MATERIAL = {"M": "m", "L": "l"}
GDT_GLYPH_MODIFIERS = {"P": "p"}  # the other modifiers have no GDT character: written as "(F)", "(CZ)", ...
#: Symbol blocks (ISO 1302 roughness graphical symbols, datum feature symbol), drawn at text height 1 and inserted at
#: ``height``; their attribute tags are the semantic fields. The version is recorded in every insert's spec.
SYMBOL_BLOCKS_VERSION = "partroute-symbols/1"
ROUGHNESS_BLOCKS = {"any": "PR_RGH_ANY", "removal_required": "PR_RGH_REMOVAL_REQUIRED", "removal_prohibited": "PR_RGH_REMOVAL_PROHIBITED"}
DATUM_BLOCK = "PR_DATUM"
SYMBOL_BLOCKS = (*ROUGHNESS_BLOCKS.values(), DATUM_BLOCK)
# (tag, position in block units, visible): position "a" under the bar (parameter, value), "b" below it (limit,
# cutoff), "c" above the bar (method), "d" at the tip (lay); unit / all-around / standard as invisible attributes.
_TAN30 = math.tan(math.radians(30.0))
_RGH_SHORT, _RGH_LONG = 1.4, 2.8  # leg heights (ISO 1302: H1 = 1.4 h, H2 ≈ 2 H1)
ROUGHNESS_ATTRIBS: tuple[tuple[str, P2, bool], ...] = (
    ("PARAM", (1.9, 1.5), True), ("VALUE", (3.9, 1.5), True), ("LIMIT", (1.9, 0.2), True), ("CUTOFF", (3.9, 0.2), True),
    ("METHOD", (1.9, 3.1), True), ("LAY", (-2.2, 0.0), True), ("UNIT", (6.2, 1.5), False), ("ALL_AROUND", (6.2, 0.2), False),
    ("STANDARD", (6.2, 3.1), False),
)
DATUM_ATTRIBS: tuple[tuple[str, P2, bool], ...] = (("LETTER", (-0.4, 2.5), True),)


def tolerance_vars(t: spec.Tolerance | None, shown: float) -> dict[str, Any]:
    """DIMSTYLE variables of a tolerance: deviations → DIMTOL + DIMTP / DIMTM (= -lower) + DIMTDEC (digits as written,
    DIMTZIN 8 unless a written value keeps trailing zeros); limits → DIMLIM with DIMTP / DIMTM relative to the shown
    measurement and DIMDEC; a fit code alone has none (it is in the text)."""
    if t is None or (t.kind == "fit" and t.upper is None):
        return {}
    if t.kind == "limits":
        assert t.limit_upper is not None and t.limit_lower is not None
        vals = (t.limit_upper, t.limit_lower)
        digits = max(decimals(v) for v in vals)
        zin = 0 if any(decimals(v) and v.endswith("0") for v in vals) else 8
        return {"dimlim": 1, "dimtol": 0, "dimtp": float(spec.dec(t.limit_upper)) - shown, "dimtm": shown - float(spec.dec(t.limit_lower)),
                "dimdec": digits, "dimtdec": digits, "dimzin": zin}
    assert t.upper is not None and t.lower is not None
    vals = (t.upper, t.lower)
    digits = max(decimals(v) for v in vals)
    zin = 0 if any(decimals(v) and v.endswith("0") for v in vals) else 8
    return {"dimtol": 1, "dimlim": 0, "dimtp": float(spec.dec(t.upper)), "dimtm": -float(spec.dec(t.lower)), "dimtdec": digits,
            "dimtzin": zin}


def dim_overrides(dim: Dimension, dimgap: float) -> dict[str, Any]:
    """The DIMSTYLE variables a dimension needs beyond the drawing's style: DIMLFAC, its tolerance, a negative DIMGAP
    for a basic (boxed) dimension."""
    out: dict[str, Any] = {}
    if abs(dim.dimlfac - 1.0) > 1e-12 and dim.dimtype != "angular":
        out["dimlfac"] = dim.dimlfac
    out.update(tolerance_vars(dim.tolerance, shown_value(dim)))
    if dim.basic:
        out["dimgap"] = -abs(dimgap)
    return out


def _dxf_dim_text(text: str) -> str:
    """Ø ° ± as their DXF codes and every other non-ASCII character as its ``\\U+XXXX`` escape: the portable form of
    DIMENSION text (LibreDWG's R2000 converter drops ``×Ø20`` of a raw ``2×Ø20``; :func:`unescape` reads it back)."""
    s = text.replace("Ø", "%%c").replace("°", "%%d").replace("±", "%%p")
    return "".join(c if ord(c) < 128 or ord(c) > 0xFFFF else f"\\U+{ord(c):04X}" for c in s)


def native_dim_text(dim: Dimension) -> str:
    """The DIMENSION text group: the label with its symbols as DXF codes. A native diameter / radius / angular
    dimension shows its own symbol with "<>", so ``Ø<>`` is written ``<>``; a label that wants the value without the
    symbol gets the value as a literal."""
    label = dimension_label(dim)
    token = IMPLICIT_TEXT.get(dim.dimtype)
    if token is not None:
        label = label.replace(token, "<>") if token in label else label.replace("<>", fmt(shown_value(dim)))
    return _dxf_dim_text(label)


_U_ESCAPE = re.compile(r"\\U\+([0-9A-Fa-f]{4})")


def unescape(text: str) -> str:
    """``\\U+XXXX`` escapes (DXF R2000 / the DWG readback) as characters."""
    return _U_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text or "")


def label_from_native(raw: str, dimtype: str) -> str:
    """The label of a DIMENSION text group (inverse of :func:`native_dim_text`): DXF codes as symbols, and the native
    type's own symbol put back around "<>" (unless the text already writes it)."""
    s = _dim_override(unescape(raw)) or "<>"
    token = IMPLICIT_TEXT.get(dimtype)
    if token is not None and "<>" in s and token not in s:
        s = s.replace("<>", token)
    return s


def fcf_content(e: Fcf) -> str:
    """The TOLERANCE content: ``{\\Fgdt;j}%%v{\\Fgdt;n}0.02{\\Fgdt;m}%%vA%%vB%%vC`` (cells split by ``%%v``)."""

    def g(c: str) -> str:
        return "{\\Fgdt;" + c + "}"

    tol = (g(GDT_DIAMETER) if e.zone_diameter else "") + e.value
    tol += "".join(g(GDT_GLYPH_MODIFIERS[m]) if m in GDT_GLYPH_MODIFIERS else f"({m})" for m in e.modifiers)
    tol += g(GDT_MATERIAL[e.material]) if e.material else ""
    datums = [dr.letter + (g(GDT_MATERIAL[dr.material]) if dr.material else "") for dr in e.datums]
    return "%%v".join([g(GDT_CODES[e.symbol]), tol, *datums])


_GDT_TOKEN = re.compile(r"\{\\Fgdt;([a-z])\}", re.I)
_FCF_TOL = re.compile(r"^(?P<dia>\{\\Fgdt;n\})?(?P<value>[+-]?(\d+(\.\d*)?|\.\d+))(?P<rest>(\{\\Fgdt;[a-z]\}|\([A-Z]{1,2}\))*)$", re.I)
_FCF_DATUM = re.compile(r"^(?P<letter>[A-Z](-[A-Z])?)(?P<mat>\{\\Fgdt;[ml]\})?$")


def parse_fcf_content(text: str) -> dict[str, Any] | None:
    """The semantic fields of a single-frame TOLERANCE content (inverse of :func:`fcf_content`); None for anything it
    cannot read completely (composite frames, unknown characters, residue)."""
    cells = re.split(r"%%v", unescape(text).strip(), flags=re.I)
    if len(cells) < 2 or len(cells) > 5 or "^J" in text:
        return None
    m = _GDT_TOKEN.fullmatch(cells[0].strip())
    symbol = next((k for k, c in GDT_CODES.items() if m and c == m.group(1).lower()), None)
    t = _FCF_TOL.match(cells[1].strip())
    if symbol is None or t is None:
        return None
    material, modifiers = None, []
    for tok in re.findall(r"\{\\Fgdt;([a-z])\}|\(([A-Z]{1,2})\)", t.group("rest"), flags=re.I):
        code, plain = tok[0].lower(), tok[1]
        mat = next((k for k, c in GDT_MATERIAL.items() if c == code), None) if code else None
        if mat is not None:
            material = mat
        elif code:
            mod = next((k for k, c in GDT_GLYPH_MODIFIERS.items() if c == code), None)
            if mod is None:
                return None
            modifiers.append(mod)
        else:
            modifiers.append(plain)
    datums = []
    for cell in cells[2:]:
        dm = _FCF_DATUM.match(cell.strip())
        if dm is None:
            return None
        mat = dm.group("mat")
        datums.append({"letter": dm.group("letter"), "material": "M" if mat and mat.lower().endswith("m}") else "L" if mat else None})
    return {"symbol": symbol, "zone_diameter": bool(t.group("dia")), "value": t.group("value"), "material": material,
            "modifiers": modifiers, "datums": datums}


def symbol_block(e: Any) -> str:
    return ROUGHNESS_BLOCKS[e.process] if e.type == "roughness" else DATUM_BLOCK


def symbol_attribs(e: Any) -> dict[str, str]:
    """The attribute values of a roughness / datum insert (empty values are not written)."""
    if e.type == "datum":
        vals = {"LETTER": e.letter}
    else:
        vals = {"PARAM": e.parameter, "VALUE": e.value, "LIMIT": e.limit or "", "CUTOFF": e.cutoff or "", "METHOD": e.method,
                "LAY": e.lay or "", "UNIT": e.unit, "ALL_AROUND": "1" if e.all_around else "", "STANDARD": e.standard}
    return {k: v for k, v in vals.items() if v}


def symbol_fields(block: str, attribs: dict[str, str]) -> dict[str, Any] | None:
    """The semantic fields of a roughness / datum insert from its block name and attribute values (inverse of
    :func:`symbol_attribs`); None when a required attribute is missing."""
    if block == DATUM_BLOCK:
        return {"type": "datum", "letter": attribs["LETTER"]} if attribs.get("LETTER") else None
    process = next((k for k, v in ROUGHNESS_BLOCKS.items() if v == block), None)
    if process is None or not attribs.get("PARAM") or not attribs.get("VALUE"):
        return None
    return {"type": "roughness", "process": process, "parameter": attribs["PARAM"], "value": attribs["VALUE"],
            "limit": attribs.get("LIMIT") or None, "cutoff": attribs.get("CUTOFF") or None, "method": attribs.get("METHOD", ""),
            "lay": attribs.get("LAY") or None, "unit": attribs.get("UNIT") or "µm", "all_around": attribs.get("ALL_AROUND") == "1",
            "standard": attribs.get("STANDARD") or "unknown"}


def spec_payload(e: Any) -> dict[str, Any]:
    """The exact semantics of an annotation entity as its XDATA spec: decimal strings as written and the target ids
    (for a re-import; the read-back never trusts them)."""
    return {"v": spec.SPEC_VERSION, "type": e.type, **{k: _json(getattr(e, k)) for k in SEMANTIC_FIELDS[e.type]}, "refs": list(e.refs),
            **({"blocks": SYMBOL_BLOCKS_VERSION} if e.type in ("roughness", "datum") else {})}


def read_spec(x: dict[str, str]) -> dict[str, Any] | None:
    """The XDATA spec of an annotation (``role=annotation``, base64 JSON chunks), None when absent or unreadable."""
    if not x.get("j") or x.get("role") != "annotation":
        return None
    try:
        data = json.loads(base64.b64decode(x["j"]).decode())
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) and data.get("v") == spec.SPEC_VERSION else None


def _symbol_point(insert: P2, rotation: float, scale: float, p: P2) -> P2:
    return _cp(_add(insert, _rot((p[0] * scale, p[1] * scale), (0.0, 0.0), rotation)))


# --------------------------------------------------------------------------- #
# DXF export
# --------------------------------------------------------------------------- #

# Title block layout in paper mm: rows bottom-up, (width, field, label).
TITLE_W, TITLE_ROW_H = 180.0, 8.0
_TITLE_ROWS: list[list[tuple[float, str, str]]] = [
    [(60.0, "company", "单位 COMPANY"), (60.0, "project", "项目 PROJECT"), (60.0, "units", "单位制 UNITS")],
    [(45.0, "drawn_by", "设计 DRAWN"), (45.0, "checked_by", "审核 CHECKED"), (45.0, "date", "日期 DATE"), (45.0, "revision", "版次 REV")],
    [(60.0, "material", "材料 MATERIAL"), (40.0, "scale", "比例 SCALE"), (40.0, "sheet", "张次 SHEET"), (40.0, "weight", "重量 WEIGHT")],
    [(110.0, "title", "名称 TITLE"), (70.0, "drawing_number", "图号 DWG NO.")],
    # every TITLE_FIELDS key must have a cell, else its value is silently missing from the DXF / DWG
    [(180.0, "notes", "备注 NOTES")],
]
TITLE_H = TITLE_ROW_H * len(_TITLE_ROWS)
BOM_ROW_H = 7.0
BOM_WIDTHS = {"item": 12.0, "number": 38.0, "name": 50.0, "qty": 12.0, "material": 34.0, "note": 34.0}
BOM_LABELS = {"item": "序号", "number": "代号", "name": "名称", "qty": "数量", "material": "材料", "note": "备注"}
FRAME_MARGIN = 10.0


def scale_text(scale: float) -> str:
    if scale >= 1:
        return f"{fmt(scale, 3)}:1"
    return f"1:{fmt(1.0 / scale, 3)}"


@dataclass
class DxfExport:
    dxf: bytes
    encoding: list[dict[str, Any]] = field(default_factory=list)  # how model entities were written (DWG constraints)
    counts: dict[str, int] = field(default_factory=dict)


class _Writer:
    def __init__(self, state: DraftState, *, dwg_variant: bool = False):
        self.state = state
        self.dwg_variant = dwg_variant
        self.nm = encode_name if dwg_variant else (lambda n: n)
        doc = ezdxf.new("R2010", setup=False)
        doc.ezdxf_metadata()["CREATED_BY_EZDXF"] = f"{ezdxf.__version__} @ 2000-01-01T00:00:00+00:00"
        doc.units = ezdxf.units.MM
        doc.header["$MEASUREMENT"] = 1
        doc.header["$LTSCALE"] = 1.0
        for name, (pattern, desc) in LINETYPES.items():
            doc.linetypes.add(name, pattern=pattern, description=desc)
        from .drawing import TEXT_STYLE  # same TTF face as the model-driven drawing package (CJK, Ø, °)

        style = doc.styles.add(TEXT_STYLE_NAME, font=TEXT_STYLE["font_file"])
        style.set_extended_font_data(family=TEXT_STYLE["family"])
        doc.appids.new(APPID)
        sheet_scale = state.sheets[0].scale if state.sheets else 1.0
        k = 1.0 / sheet_scale
        dimvars = {"dimscale": k, "dimtxt": 3.0, "dimasz": 2.5, "dimexo": 1.0, "dimexe": 1.5, "dimgap": 0.8, "dimtad": 1,
                   "dimjust": 0, "dimtih": 0, "dimtoh": 0, "dimtix": 1, "dimatfit": 3, "dimdec": 2, "dimzin": 8,
                   "dimdsep": ord("."), "dimlunit": 2, "dimtxsty": TEXT_STYLE_NAME}
        doc.dimstyles.new(DIMSTYLE, dxfattribs=dimvars)
        doc.header["$DIMSTYLE"] = DIMSTYLE
        doc.header["$TEXTSTYLE"] = TEXT_STYLE_NAME
        self.doc = doc
        self.msp = doc.modelspace()
        self.k = k
        self.dimvars = dimvars
        self.derived: dict[str, str] = {}  # variables (JSON) -> derived dimension style name
        self.encoding: list[dict[str, Any]] = []
        self.counts: Counter[str] = Counter()

    def dimstyle(self, overrides: dict[str, Any]) -> str:
        """The drawing's dimension style, or a derived one with ``overrides`` (``PR_DRAFT_001`` …, by first use).
        Per-entity DSTYLE overrides would be ACAD XDATA, and DWG R2000 through LibreDWG keeps only one XDATA
        application per entity (probe 2026-10-29): the PARTROUTE id and spec would be lost."""
        if not overrides:
            return DIMSTYLE
        key = json.dumps(sorted(overrides.items()))
        if key not in self.derived:
            self.derived[key] = name = f"{DIMSTYLE}_{len(self.derived) + 1:03d}"
            self.doc.dimstyles.new(name, dxfattribs={**self.dimvars, **overrides})
        return self.derived[key]

    def _attribs(self, e: Any) -> dict[str, Any]:
        a: dict[str, Any] = {"layer": self.nm(e.layer)}
        if e.color is not None:
            a["color"] = e.color
        if e.linetype is not None:
            a["linetype"] = e.linetype if e.linetype != "CONTINUOUS" else "Continuous"
        return a

    @staticmethod
    def _tag(entity: Any, eid: str, role: str, line: int | None = None, payload: dict[str, Any] | None = None,
             extra: list[str] = ()) -> None:
        tags = [(1000, f"id={eid}"), (1000, f"role={role}")] + [(1000, x) for x in extra]
        if line is not None:
            tags.append((1000, f"line={line}"))
        if payload is not None:
            # base64: LibreDWG rewrites backslash escapes inside XDATA strings (\u -> \U+), so no backslashes here
            blob = base64.b64encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).decode()
            tags += [(1000, "j=" + blob[j:j + 200]) for j in range(0, len(blob), 200)]
        entity.set_xdata(APPID, tags)

    def _mtext(self, layout: Any, text: str, attrs: dict[str, Any], *, eid: str | None, role: str) -> list[Any]:
        """One MTEXT, or one per line when the text has line breaks and characters beyond Latin-1: an MTEXT
        holding both does not read back from DWG R2000 (verified for W6). Lines keep their id + line number."""
        lines = text.split("\n")
        if len(lines) == 1 or all(ord(ch) < 256 for ch in text):
            mt = layout.add_mtext(text.replace("\n", "\\P"), dxfattribs=attrs)
            if eid is not None:
                self._tag(mt, eid, role)
            return [mt]
        out = []
        h = float(attrs.get("char_height", 3.5))
        ins = attrs["insert"]
        rot = math.radians(float(attrs.get("rotation", 0.0)))
        for i, ln in enumerate(lines):
            if not ln.strip() and i:
                continue  # a blank line is its line number (rebuilt on import); an empty MTEXT does not read back
            off = i * h * 5.0 / 3.0  # MTEXT default line spacing
            at = (ins[0] + off * math.sin(rot), ins[1] - off * math.cos(rot))
            mt = layout.add_mtext(ln, dxfattribs={**attrs, "insert": at})
            if eid is not None:
                self._tag(mt, eid, role if i == 0 else "mtext_line", line=i)
            out.append(mt)
        if eid is not None:
            self.encoding.append({"id": eid, "what": "multi-line text with CJK characters", "written_as": f"{len(lines)} MTEXT lines",
                                  "reason": "an MTEXT with line breaks and non-Latin-1 characters does not read back from DWG R2000"})
        return out

    def layers(self) -> None:
        doc = self.doc
        for lay in self.state.layers:
            lt = "Continuous" if lay.linetype == "CONTINUOUS" else lay.linetype
            if lay.name == "0":
                row = doc.layers.get("0")
                row.dxf.color = lay.color
                row.dxf.linetype = lt
                row.dxf.lineweight = lay.lineweight
            else:
                row = doc.layers.add(self.nm(lay.name), color=lay.color, linetype=lt, lineweight=lay.lineweight)
            if not lay.visible:
                row.freeze()  # an "off" layer (negative colour) does not read back from DWG R2000; frozen does
            if lay.locked:
                row.lock()
        if any(not lay.visible for lay in self.state.layers):
            self.encoding.append({"what": "hidden layers", "written_as": "frozen layers",
                                  "reason": "an off layer (negative colour) does not read back from DWG R2000"})
        if any(s.draw_frame for s in self.state.sheets):
            for name, color in FRAME_LAYERS.items():
                if name not in doc.layers:
                    doc.layers.add(name, color=color, lineweight=35 if name == "PR_FRAME" else 18)

    def write(self, layout: Any, e: Any, tag: bool = True) -> None:
        a = self._attribs(e)
        t = e.type
        out: list[Any] = []
        if t in ("text", "mtext") and not e.text.strip():
            self.encoding.append({"id": e.id, "what": "empty text", "written_as": "nothing", "reason": "an empty text shows nothing "
                                  "and does not read back from DWG R2000"})
            return
        if t == "line":
            out.append(layout.add_line(e.p1, e.p2, dxfattribs=a))
        elif t == "polyline":
            bul = e.bulges or [0.0] * len(e.points)
            out.append(layout.add_lwpolyline([(p[0], p[1], b) for p, b in zip(e.points, bul)], format="xyb", close=e.closed, dxfattribs=a))
        elif t == "circle":
            out.append(layout.add_circle(e.center, e.radius, dxfattribs=a))
        elif t == "arc":
            out.append(layout.add_arc(e.center, e.radius, e.start_angle, e.end_angle, dxfattribs=a))
        elif t == "text":
            txt = layout.add_text(e.text, height=e.height, rotation=e.rotation, dxfattribs={**a, "style": TEXT_STYLE_NAME})
            align = {"left": TextEntityAlignment.LEFT, "center": TextEntityAlignment.CENTER, "right": TextEntityAlignment.RIGHT}[e.align]
            txt.set_placement(e.insert, align=align)
            out.append(txt)
        elif t == "mtext":
            attrs = {**a, "style": TEXT_STYLE_NAME, "char_height": e.height, "insert": e.insert,
                     "attachment_point": dxfconst.MTEXT_TOP_LEFT}
            if e.width:
                attrs["width"] = e.width
            if e.rotation:
                attrs["rotation"] = e.rotation
            self._mtext(layout, e.text, attrs, eid=e.id if tag else None, role="entity")
        elif t == "leader":
            ld = layout.add_leader([tuple(p) for p in e.points], dimstyle=DIMSTYLE, dxfattribs=a)
            out.append(ld)
            if e.text:
                end = e.points[-1]
                prev = e.points[-2]
                right = end[0] >= prev[0]
                gap = e.height * 0.5
                self._mtext(layout, e.text, {
                    **a, "style": TEXT_STYLE_NAME, "char_height": e.height,
                    "insert": (end[0] + (gap if right else -gap), end[1] + e.height / 2.0),
                    "attachment_point": dxfconst.MTEXT_TOP_LEFT if right else dxfconst.MTEXT_TOP_RIGHT},
                    eid=e.id if tag else None, role="leader_text")
        elif t == "dimension":
            out.append(self._dimension(layout, e, a))
        elif t in SYMBOL_TYPES:
            out.append(self._symbol(layout, e, a))
        elif t == "hatch":
            out.append(self._hatch(layout, e, a))
        elif t == "insert":
            out.append(layout.add_blockref(self.nm(e.block), e.insert, dxfattribs={**a, "rotation": e.rotation, "xscale": e.xscale,
                                                                          "yscale": e.yscale}))
        self.counts[t] += 1
        if tag:
            for o in out:
                if t in ANNOTATION_TYPES:
                    self._tag(o, e.id, "annotation", payload=spec_payload(e))
                else:
                    self._tag(o, e.id, "entity")

    def _dimension(self, layout: Any, e: Dimension, a: dict[str, Any]) -> Any:
        """All five types as native DIMENSIONs; tolerances / DIMLFAC / basic through a derived dimension style."""
        text = native_dim_text(e)
        style = self.dimstyle(dim_overrides(e, self.dimvars["dimgap"]))
        if e.dimtype == "linear":
            assert e.p1 and e.p2 and e.location
            dim = layout.add_linear_dim(base=e.location, p1=e.p1, p2=e.p2, angle=e.angle, text=text, dimstyle=style, dxfattribs=a)
        elif e.dimtype == "aligned":
            assert e.p1 and e.p2 and e.location
            dim = layout.add_aligned_dim(p1=e.p1, p2=e.p2, distance=_aligned_distance(e.p1, e.p2, e.location), text=text,
                                         dimstyle=style, dxfattribs=a)
        elif e.dimtype == "diameter":
            assert e.center and e.radius
            dim = layout.add_diameter_dim(center=e.center, radius=e.radius, angle=e.angle, text=text, dimstyle=style, dxfattribs=a)
        elif e.dimtype == "radius":
            assert e.center and e.radius
            dim = layout.add_radius_dim(center=e.center, radius=e.radius, angle=e.angle, text=text, dimstyle=style, dxfattribs=a)
        else:
            assert e.center and e.p1 and e.p2 and e.location
            r = max(_dist(e.location, e.center), 1e-3)
            a2 = math.atan2(e.p2[1] - e.center[1], e.p2[0] - e.center[0])
            on_arc = (e.center[0] + r * math.cos(a2), e.center[1] + r * math.sin(a2))
            dim = layout.add_angular_dim_2l(base=on_arc, line1=(e.center, e.p1), line2=(e.center, on_arc), text=text,
                                            dimstyle=style, dxfattribs=a)
            self.encoding.append({"id": e.id, "what": "angular dimension", "written_as": "two-line angular DIMENSION whose second "
                                  "line ends on the dimension arc", "reason": "DWG R2000 reads the arc location as the second line's end"})
        dim.render()
        # The rendered symmetric tolerance "{\H0.50x;±0.05}": LibreDWG loses a Latin-1 character right after an MTEXT
        # format code (probe 2026-10-29); the ASCII control code %%p is the same ± in CAD.
        for part in self.doc.blocks.get(dim.dimension.dxf.geometry):
            if part.dxftype() == "MTEXT" and "±" in part.text:
                part.text = part.text.replace("±", "%%p")
        return dim.dimension

    def _symbol(self, layout: Any, e: Any, a: dict[str, Any]) -> Any:
        """fcf → native TOLERANCE (GDT font codes); roughness / datum → insert of a versioned symbol block with one
        attribute per field (the DWG variant writes each attribute as a TEXT at the same place, tied by XDATA). A
        leader is a LEADER tied to the symbol by XDATA."""
        if e.leader:
            ld = layout.add_leader([tuple(p) for p in e.leader], dimstyle=DIMSTYLE, dxfattribs=a)
            self._tag(ld, e.id, "annotation_leader")
        if e.type == "fcf":
            style = self.dimstyle({"dimtxt": e.height / self.k} if abs(e.height / self.k - self.dimvars["dimtxt"]) > 1e-9 else {})
            u = _unit(e.rotation)
            return layout.new_entity("TOLERANCE", dxfattribs={**a, "insert": e.insert, "content": fcf_content(e), "dimstyle": style,
                                                              "x_axis_vector": (u[0], u[1], 0.0)})
        block = symbol_block(e)
        ins = layout.add_blockref(block, e.insert, dxfattribs={**a, "rotation": e.rotation, "xscale": e.height, "yscale": e.height})
        layout_defs = {tag: (pos, visible) for tag, pos, visible in (DATUM_ATTRIBS if e.type == "datum" else ROUGHNESS_ATTRIBS)}
        for tag, value in symbol_attribs(e).items():
            pos, visible = layout_defs[tag]
            attrs = {**a, "height": e.height, "rotation": e.rotation, "style": TEXT_STYLE_NAME}
            at = _symbol_point(e.insert, e.rotation, e.height, pos)
            if self.dwg_variant:  # an invisible attribute is an invisible TEXT (group 60)
                txt = layout.add_text(value, dxfattribs={**attrs, "insert": at, "invisible": 0 if visible else 1})
                self._tag(txt, e.id, "attrib", extra=[f"tag={tag}"])
            else:
                ins.add_attrib(tag, value, at, dxfattribs={**attrs, "flags": 0 if visible else dxfconst.ATTRIB_INVISIBLE})
        if self.dwg_variant and symbol_attribs(e):
            self.encoding.append({"id": e.id, "what": f"{e.type} symbol attributes", "written_as": "TEXT entities at the attribute "
                                  "places, tied to the insert by XDATA (id, tag)", "reason": "ATTRIB crashes the LibreDWG DXF to DWG "
                                  "R2000 converter (dxf2dwg exit -11, probe 2026-10-29)"})
        return ins

    def symbol_blocks(self) -> None:
        """The versioned symbol blocks the drawing uses (ISO 1302: any process = open V, removal required = bar,
        removal prohibited = circle; the datum triangle, stem and frame)."""
        used = sorted({symbol_block(e) for e in self.state.entities if e.type in ("roughness", "datum")})
        for name in used:
            blk = self.doc.blocks.new(name, base_point=(0, 0))
            if name == DATUM_BLOCK:
                blk.add_solid([(-0.6, 0.0), (0.6, 0.0), (0.0, 1.0)])
                blk.add_line((0.0, 1.0), (0.0, 2.0))
                blk.add_lwpolyline([(-1.0, 2.0), (1.0, 2.0), (1.0, 4.0), (-1.0, 4.0)], close=True)
                defs = DATUM_ATTRIBS
            else:
                short, long_ = (-_RGH_SHORT * _TAN30, _RGH_SHORT), (_RGH_LONG * _TAN30, _RGH_LONG)
                blk.add_line((0.0, 0.0), short)
                blk.add_line((0.0, 0.0), long_)
                blk.add_line(long_, (long_[0] + 5.5, long_[1]))
                if name == ROUGHNESS_BLOCKS["removal_required"]:
                    blk.add_line(short, (_RGH_SHORT * _TAN30, _RGH_SHORT))
                elif name == ROUGHNESS_BLOCKS["removal_prohibited"]:
                    blk.add_circle((0.0, 0.8), 0.4)  # tangent to both 60° legs
                defs = ROUGHNESS_ATTRIBS
            if not self.dwg_variant:  # the attribute schema (ATTDEF also crashes the DWG converter)
                for tag, pos, visible in defs:
                    blk.add_attdef(tag, pos, dxfattribs={"height": 1.0, "style": TEXT_STYLE_NAME,
                                                         "flags": 0 if visible else dxfconst.ATTRIB_INVISIBLE})

    def recognition_note(self) -> None:
        """A recognition draft says so in the file: a visible note on PR_NOTES (regenerated, never imported)."""
        summ = recognition_summary(self.state)
        if summ["status"] != "draft":
            return
        if NOTES_LAYER not in self.doc.layers:
            self.doc.layers.add(NOTES_LAYER, color=1, lineweight=18)
        sh = self.state.sheets[0] if self.state.sheets else None
        k = 1.0 / sh.scale if sh else 1.0
        ox, oy = sh.origin if sh else (0.0, 0.0)
        top = (sh.height or 297.0) if sh else 297.0
        text = (f"RECOGNITION DRAFT - not an exact replica: {summ['open_critical']} critical field(s) open, "
                f"pages {summ['pages']['status']}")
        t = self.msp.add_text(text, height=3.5 * k, dxfattribs={"layer": NOTES_LAYER, "style": TEXT_STYLE_NAME})
        t.set_placement((ox + 15.0 * k, oy + (top - 9.0) * k), align=TextEntityAlignment.LEFT)
        self._tag(t, "recognition", "recognition_note")

    def _hatch(self, layout: Any, e: Hatch, a: dict[str, Any]) -> Any:
        h = layout.add_hatch(color=e.color or 256, dxfattribs={"layer": self.nm(e.layer)})
        for i, lp in enumerate(e.loops):
            flags = dxfconst.BOUNDARY_PATH_EXTERNAL if i == 0 else dxfconst.BOUNDARY_PATH_OUTERMOST
            if lp.points is not None:
                bul = lp.bulges or [0.0] * len(lp.points)
                h.paths.add_polyline_path([(p[0], p[1], b) for p, b in zip(lp.points, bul)], is_closed=True, flags=flags)
            else:
                assert lp.center is not None and lp.radius is not None
                ep = h.paths.add_edge_path(flags=flags)
                ep.add_arc(lp.center, lp.radius, 0.0, 360.0)
        if e.solid:
            h.set_solid_fill(color=e.color or 256, style=0)
        else:
            h.set_pattern_fill(e.pattern, color=e.color or 256, scale=e.scale, angle=e.angle, style=0)
        return h

    def blocks(self) -> None:
        for b in self.state.blocks:
            blk = self.doc.blocks.new(self.nm(b.name), base_point=b.base)
            for be in b.entities:
                self.write(blk, be, tag=False)

    def frames(self) -> None:
        for sh in self.state.sheets:
            if sh.draw_frame:
                self._frame(sh)

    def conflict_notes(self) -> None:
        """Every conflict as a one-line note on layer PR_NOTES (kept visible in CAD); its JSON travels as base64 XDATA so a
        re-import restores the conflict with all readings and sources."""
        if not self.state.conflicts:
            return
        if NOTES_LAYER not in self.doc.layers:
            self.doc.layers.add(NOTES_LAYER, color=1, lineweight=18)
        sh = self.state.sheets[0] if self.state.sheets else None
        k = 1.0 / sh.scale if sh else 1.0
        ox, oy = sh.origin if sh else (0.0, 0.0)
        top = (sh.height or 297.0) if sh else 297.0
        for i, c in enumerate(self.state.conflicts):
            parts = [f"{v.text or v.value}" + (f" ({v.kind}, {v.source})" if v.source else f" ({v.kind})") for v in c.values]
            line = f"{c.id} {c.subject}: " + " / ".join(parts) + (" [open]" if c.status == "open" else " [resolved]")
            t = self.msp.add_text(line[:250], height=2.5 * k, dxfattribs={"layer": NOTES_LAYER, "style": TEXT_STYLE_NAME})
            t.set_placement((ox + 15.0 * k, oy + (top - 15.0 - 5.0 * i) * k), align=TextEntityAlignment.LEFT)
            # base64: LibreDWG rewrites backslash escapes inside XDATA strings (\u -> \U+), so no backslashes here
            blob = base64.b64encode(json.dumps(c.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")).encode()).decode()
            tags = [(1000, f"id={c.id}"), (1000, "role=conflict")] + [(1000, "j=" + blob[j:j + 200]) for j in range(0, len(blob), 200)]
            t.set_xdata(APPID, tags)

    def _frame(self, sh: Sheet) -> None:
        assert sh.width is not None and sh.height is not None
        k = 1.0 / sh.scale
        ox, oy = sh.origin

        def P(x: float, y: float) -> P2:
            return (ox + x * k, oy + y * k)

        def line(x0: float, y0: float, x1: float, y1: float, layer: str, role: str) -> None:
            ln = self.msp.add_line(P(x0, y0), P(x1, y1), dxfattribs={"layer": layer})
            self._tag(ln, f"{sh.id}.grid", role)

        def text(s: str, x: float, y: float, h: float, layer: str, role: str, eid: str) -> None:
            t = self.msp.add_text(s, height=h * k, dxfattribs={"layer": layer, "style": TEXT_STYLE_NAME})
            t.set_placement(P(x, y), align=TextEntityAlignment.LEFT)
            self._tag(t, eid, role)

        w, h = sh.width, sh.height
        border = self.msp.add_lwpolyline([P(0, 0), P(w, 0), P(w, h), P(0, h)], close=True, dxfattribs={"layer": "PR_FRAME"})
        self._tag(border, f"{sh.id}.border", f"sheet:{sh.id}:{sh.size}:{sh.orientation}:{fmt(sh.scale, 9)}:{fmt(w, 6)}:{fmt(h, 6)}")
        m = FRAME_MARGIN
        inner = self.msp.add_lwpolyline([P(m, m), P(w - m, m), P(w - m, h - m), P(m, h - m)], close=True,
                                        dxfattribs={"layer": "PR_FRAME", "lineweight": 50})
        self._tag(inner, f"{sh.id}.frame", f"frame:{sh.id}")
        x0, y0 = w - m - TITLE_W, m
        fields = dict(sh.title_block)
        derived = {key for key in ("scale", "units") if key not in fields}  # shown, but not stored as entered values
        fields.setdefault("scale", scale_text(sh.scale))
        fields.setdefault("units", "mm")
        line(x0, y0 + TITLE_H, x0 + TITLE_W, y0 + TITLE_H, "PR_TITLE", f"frame:{sh.id}")
        line(x0, y0, x0, y0 + TITLE_H, "PR_TITLE", f"frame:{sh.id}")
        for ri, row in enumerate(_TITLE_ROWS):
            yb = y0 + ri * TITLE_ROW_H
            if ri:
                line(x0, yb, x0 + TITLE_W, yb, "PR_TITLE", f"frame:{sh.id}")
            xc = x0
            for ci, (cw, key, label) in enumerate(row):
                if ci:
                    line(xc, yb, xc, yb + TITLE_ROW_H, "PR_TITLE", f"frame:{sh.id}")
                text(label, xc + 1.0, yb + TITLE_ROW_H - 2.6, 1.8, "PR_TITLE", f"frame:{sh.id}", f"{sh.id}.label")
                value = fields.get(key, "")
                if value:
                    text(value, xc + 1.0, yb + 1.2, 3.0 if key in ("title", "drawing_number") else 2.5, "PR_TITLE",
                         f"frame:{sh.id}" if key in derived else f"title:{sh.id}:{key}", f"{sh.id}.title.{key}")
                xc += cw
        if sh.bom:
            cols = [c for c in sh.bom_columns if c in BOM_WIDTHS] or list(BOM_COLUMNS)
            widths = [BOM_WIDTHS[c] for c in cols]
            total = sum(widths)
            xb = x0 + TITLE_W - total
            yb = y0 + TITLE_H
            rows = len(sh.bom) + 1
            for r in range(rows + 1):
                line(xb, yb + r * BOM_ROW_H, xb + total, yb + r * BOM_ROW_H, "PR_BOM", f"frame:{sh.id}")
            xc = xb
            for cw in [0.0, *widths]:
                xc += cw
                line(xc, yb, xc, yb + rows * BOM_ROW_H, "PR_BOM", f"frame:{sh.id}")
            xc = xb
            for c, cw in zip(cols, widths):
                text(BOM_LABELS.get(c, c), xc + 1.0, yb + 2.0, 2.5, "PR_BOM", f"frame:{sh.id}", f"{sh.id}.label")
                xc += cw
            for ri, row in enumerate(sh.bom, start=1):
                xc = xb
                for c, cw in zip(cols, widths):
                    v = row.get(c, "")
                    if v:
                        text(v, xc + 1.0, yb + ri * BOM_ROW_H + 2.0, 2.5, "PR_BOM", f"bom:{sh.id}:{ri}:{c}", f"{sh.id}.bom.{ri}.{c}")
                    xc += cw
        self.counts["frame"] += 1

    def bytes(self) -> bytes:
        stream = io.StringIO()
        with fixed_metadata():
            self.doc.write(stream)
        return stream.getvalue().encode("utf-8")


def _aligned_distance(p1: P2, p2: P2, loc: P2) -> float:
    """Signed offset of ``loc`` from the p1→p2 line (positive to the left), as ezdxf's aligned dims expect."""
    d = _sub(p2, p1)
    L = _len(d) or 1.0
    return ((loc[0] - p1[0]) * -d[1] + (loc[1] - p1[1]) * d[0]) / L or 0.0001


def needs_dwg_variant(state: DraftState) -> bool:
    """The DWG is converted from its own DXF variant: names beyond ASCII (aliases) or symbol attributes (TEXT)."""
    return needs_ascii_names(state) or any(e.type in ("roughness", "datum") for e in state.entities)


def export_dxf(state: DraftState, *, dwg_variant: bool = False) -> DxfExport:
    """Native DXF R2010 of the state (deterministic bytes for the same state). ``dwg_variant`` is the source of the DWG
    R2000: layer / block names beyond ASCII as reversible aliases, symbol attributes as tied TEXT entities."""
    w = _Writer(state, dwg_variant=dwg_variant)
    if dwg_variant and needs_ascii_names(state):
        w.encoding.append({"what": "layer / block names beyond ASCII", "written_as": f"{ALIAS_PREFIX}… aliases in the DWG",
                           "reason": "DWG R2000 (ANSI_1252) cannot hold them; the DXF keeps the real names, import decodes the aliases"})
    w.layers()
    w.blocks()
    w.symbol_blocks()
    for e in state.entities:
        w.write(w.msp, e)
    w.frames()
    w.conflict_notes()
    w.recognition_note()
    return DxfExport(dxf=w.bytes(), encoding=w.encoding, counts=dict(sorted(w.counts.items())))


# --------------------------------------------------------------------------- #
# DXF import
# --------------------------------------------------------------------------- #

_INSUNITS_MM = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0, 8: 0.0000254, 9: 0.0254, 10: 914.4, 13: 0.001, 14: 100.0}


@dataclass
class DxfImport:
    state: DraftState
    units: dict[str, Any]
    units_known: bool
    unsupported: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    counts: dict[str, int]
    own_file: bool  # written by this module (XDATA ids)


class _Inventory:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}

    def add(self, dxftype: str, preserved: bool, handling: str, handle: str | None = None, where: str = "model space") -> None:
        key = (dxftype, handling)
        row = self.rows.setdefault(key, {"type": dxftype, "count": 0, "preserved": preserved, "handling": handling,
                                         "where": where, "handles": []})
        row["count"] += 1
        if handle and len(row["handles"]) < 10:
            row["handles"].append(handle)

    def out(self) -> list[dict[str, Any]]:
        return sorted(self.rows.values(), key=lambda r: (r["preserved"], r["type"], r["handling"]))


def xdata_tags(e: Any) -> dict[str, str]:
    try:
        if not e.has_xdata(APPID):
            return {}
        out: dict[str, str] = {}
        for code, value in e.get_xdata(APPID):
            if code == 1000 and isinstance(value, str) and "=" in value:
                k, v = value.split("=", 1)
                out[k] = out.get(k, "") + v if k == "j" else v
        return out
    except Exception:  # noqa: BLE001 — malformed XDATA is ignored, the entity is imported by content
        return {}


def _plain(raw: str, *, mtext: bool) -> str:
    from .drawing_evidence import clean_text

    return clean_text(raw or "", mtext=mtext)[0]


def _dim_override(raw: str) -> str | None:
    """A DIMENSION's text group as our override (None = measured value)."""
    if raw in ("", "<>"):
        return None
    from .drawing_evidence import clean_text

    s, _ = clean_text(raw.replace("<>", _PLACEHOLDER), mtext=True)
    s = s.replace(_PLACEHOLDER, "<>")
    return s or None


_PLACEHOLDER = "\ue000"  # private-use character: survives text cleaning (control bytes do not)


def dim_vars(e: Any, *names: str) -> dict[str, Any]:
    """A DIMENSION's effective DIMSTYLE variables: its own override (XDATA ``ACAD DSTYLE``) wins over its style's
    value; a variable set in neither is left out (the DXF default applies)."""
    out: dict[str, Any] = {}
    try:
        style = e.get_dim_style()
        out.update({n: style.dxf.get(n) for n in names if style.dxf.hasattr(n)})
    except Exception:  # noqa: BLE001 — a missing / unreadable style: the override alone counts
        pass
    try:
        out.update({n: v for n, v in e.override().dimstyle_attribs.items() if n in names})
    except Exception:  # noqa: BLE001 — unreadable override data: the style values stand
        pass
    return out


#: DIMSTYLE variables a tolerance is read from (with the DXF defaults ezdxf applies when a style leaves them out).
TOLERANCE_VARS = ("dimtol", "dimlim", "dimtp", "dimtm", "dimtdec", "dimtzin", "dimdec", "dimzin")
_VAR_DEFAULTS = {"dimtol": 0, "dimlim": 0, "dimtp": 0.0, "dimtm": 0.0, "dimtdec": 2, "dimtzin": 8, "dimdec": 2, "dimzin": 8}


def var_decimal(x: float, digits: int, zin: int, *, signed: bool = False) -> str:
    """A float of a DIMSTYLE variable as the decimal string the CAD shows: ``digits`` places, trailing zeros removed
    when the zero-suppression bit 8 is set, ``+`` on a positive deviation."""
    q = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-digits))
    s = format(q, "f")
    if zin & 8 and "." in s:
        s = s.rstrip("0").rstrip(".")
    if s.lstrip("+-").strip("0.") == "":
        return "0"
    return f"+{s}" if signed and q > 0 else s


def tolerance_from_vars(v: dict[str, Any], shown: float) -> tuple[spec.Tolerance | None, str | None]:
    """The tolerance a dimension shows by its DIMSTYLE variables (DIMTOL wins over DIMLIM, as in CAD), with the
    decimal strings derived from the floats at DIMTDEC (deviations) / DIMDEC (limits) digits, and a description of
    the reading; (None, None) when neither is on, (None, why) when the values make no valid tolerance."""
    g = {k: v.get(k, _VAR_DEFAULTS[k]) if v.get(k) is not None else _VAR_DEFAULTS[k] for k in TOLERANCE_VARS}
    tp, tm = float(g["dimtp"] or 0.0), float(g["dimtm"] or 0.0)
    try:
        if g["dimtol"]:
            n, zin = int(g["dimtdec"]), int(g["dimtzin"])
            up, lo = var_decimal(tp, n, zin, signed=True), var_decimal(-tm, n, zin, signed=True)
            sym = up == var_decimal(tm, n, zin, signed=True) and up != "0"
            t = spec.Tolerance(kind="symmetric" if sym else "deviation", upper=up, lower=f"-{up[1:]}" if sym else lo,
                               raw=f"DIMTOL DIMTP={tp:g} DIMTM={tm:g} DIMTDEC={n}")
            return t, f"DIMTOL {('±' + up[1:]) if sym else up + '/' + lo}, decimals from DIMTDEC {n}"
        if g["dimlim"]:
            n, zin = int(g["dimdec"]), int(g["dimzin"])
            hi, lo = var_decimal(shown + tp, n, zin), var_decimal(shown - tm, n, zin)
            t = spec.Tolerance(kind="limits", limit_upper=hi, limit_lower=lo, raw=f"DIMLIM DIMTP={tp:g} DIMTM={tm:g} DIMDEC={n}")
            return t, f"DIMLIM {lo}–{hi}, decimals from DIMDEC {n}"
    except (ValueError, ValidationError) as exc:
        return None, f"DIMTOL / DIMLIM values make no valid tolerance (DIMTP={tp:g}, DIMTM={tm:g}): {str(exc)[:80]}"
    return None, None


def import_dxf(data: bytes, *, source_id: str = "S-1", budget_s: float | None = None) -> DxfImport:
    """Map a DXF onto a :class:`DraftState` (see the module docstring). Raises DraftingError for unreadable files,
    ``too_many_entities`` (with the counts) as soon as more than :data:`MAX_ENTITIES` entities are converted, and
    ``import_budget_exceeded`` when the conversion takes longer than ``budget_s`` seconds."""
    import time

    from .drawing_evidence import DrawingEvidenceError, extract_evidence, read_dxf_bytes

    started = time.monotonic()

    def over(stage: str) -> None:
        spent = time.monotonic() - started
        if budget_s is not None and spent > budget_s:
            raise DraftingError("import_budget_exceeded", f"the import took longer than its budget of {budget_s:g} s ({stage}); nothing was saved",
                                {"budget_s": budget_s, "seconds": round(spent, 1), "stage": stage})

    try:
        loaded = read_dxf_bytes(data)
    except DrawingEvidenceError as exc:
        raise DraftingError(getattr(exc, "code", "dxf_unreadable"), str(exc)) from exc
    doc = loaded.doc
    model_space = sum(1 for e in doc.modelspace() if e.dxftype() != "VIEWPORT")
    over("read")
    warnings = [w.model_dump(mode="json") for w in loaded.warnings]
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    k = _INSUNITS_MM.get(insunits)
    units_known = k is not None
    if k is None:
        k = 1.0
        warnings.append({"code": "units_unknown", "message": f"$INSUNITS={insunits}: no drawing units; values kept as stored (scale unknown)"})
    elif insunits != 4:
        warnings.append({"code": "units_converted", "message": f"drawing units $INSUNITS={insunits} converted to mm (×{k})"})
    units = {"insunits": insunits, "mm_per_unit": k if units_known else None}

    evidence = None
    try:
        evidence = extract_evidence(data)
    except Exception as exc:  # noqa: BLE001 — readings are an extra; the geometry import still runs
        warnings.append({"code": "evidence_unavailable", "message": f"dimension readings not extracted: {type(exc).__name__}: {str(exc)[:200]}"})
    over("dimension readings")
    dim_ev = {d.id: d for d in (evidence.dimensions if evidence else [])}

    state = DraftState(sheets=[], layers=[], entities=[], blocks=[])
    inv = _Inventory()
    counts: Counter[str] = Counter()
    own = False

    def S(p: Any) -> P2:
        return _cp((float(p[0]) * k, float(p[1]) * k))

    # layers
    for lay in doc.layers:
        name = decode_name(lay.dxf.name)
        try:
            lt = str(lay.dxf.get("linetype", "Continuous")).upper()
            state.layers.append(Layer(name=name, color=min(max(abs(int(lay.dxf.get("color", 7) or 7)), 1), 255),
                                      linetype=lt if lt in LINETYPE_NAMES else "CONTINUOUS",
                                      lineweight=int(lay.dxf.get("lineweight", -3)) if int(lay.dxf.get("lineweight", -3)) in LINEWEIGHTS else -3,
                                      visible=not (lay.is_off() or lay.is_frozen()), locked=lay.is_locked()))
            if lt not in LINETYPE_NAMES:
                inv.add("LINETYPE", False, f"linetype {lt} shown as continuous", where=f"layer {name}")
        except ValidationError:
            inv.add("LAYER", False, "layer name not supported; its entities use layer 0", where=name)
    if not any(lay.name == "0" for lay in state.layers):
        state.layers.insert(0, Layer(name="0"))
    known_layers = {lay.name for lay in state.layers}
    # Our generated frame layers come back with the frame (re-created on export); kept only if entities use them.
    state.layers = [lay for lay in state.layers if lay.name.upper() not in (*FRAME_LAYERS, NOTES_LAYER, "DEFPOINTS")]

    def layer_of(e: Any) -> str:
        name = decode_name(e.dxf.get("layer", "0") or "0")
        return name if name in known_layers else "0"

    def common(e: Any, origin: Origin = "source") -> dict[str, Any]:
        d: dict[str, Any] = {"layer": layer_of(e), "origin": origin, "source_ref": f"{source_id}:{e.dxf.handle}"}
        color = e.dxf.get("color", 256)
        if color not in (0, 256, None) and 1 <= int(color) <= 255:
            d["color"] = int(color)
        lt = str(e.dxf.get("linetype", "BYLAYER")).upper()
        if lt not in ("BYLAYER", "BYBLOCK") and lt in LINETYPE_NAMES:
            d["linetype"] = lt
        return d

    sheets: dict[str, dict[str, Any]] = {}
    title_values: dict[str, dict[str, str]] = defaultdict(dict)
    bom_values: dict[str, dict[int, dict[str, str]]] = defaultdict(lambda: defaultdict(dict))
    leader_texts: dict[str, str] = {}
    dim_native: dict[str, tuple[str, dict[str, Any]]] = {}  # dimension handle -> (text group, DIMSTYLE variables)
    symbol_attrs: dict[str, dict[str, str]] = {}  # symbol insert handle -> its ATTRIB values by tag
    attrib_texts: dict[str, dict[str, str]] = defaultdict(dict)  # annotation id -> attribute TEXTs (DWG variant)
    annotation_leaders: dict[str, list[P2]] = {}  # annotation id -> its tied LEADER vertices
    specs: dict[str, dict[str, Any]] = {}  # entity handle -> our XDATA spec
    lfac_lost: dict[str, str] = {}  # dimension handle -> why its DIMLFAC could not be kept
    pending: list[dict[str, Any]] = []
    provenance: dict[str, AnnotationProvenance] = {}

    def convert(e: Any, *, in_block: bool = False) -> list[dict[str, Any]]:
        """DXF entity -> entity dicts (without ids); records the inventory."""
        t = e.dxftype()
        c = common(e)
        h = e.dxf.handle
        where = "block" if in_block else "model space"
        try:
            if t == "LINE":
                return [{**c, "type": "line", "p1": S(e.dxf.start), "p2": S(e.dxf.end)}]
            if t == "LWPOLYLINE":
                pts = list(e.get_points("xyb"))
                if len(pts) < 2:
                    inv.add(t, False, "fewer than two vertices", h, where)
                    return []
                bul = [float(p[2]) for p in pts]
                return [{**c, "type": "polyline", "points": [S(p) for p in pts], "bulges": bul if any(bul) else None,
                         "closed": bool(e.closed)}]
            if t == "POLYLINE":
                if not e.is_2d_polyline:
                    inv.add(t, False, "3D polyline / mesh not supported", h, where)
                    return []
                verts = list(e.vertices)
                if len(verts) < 2:
                    inv.add(t, False, "fewer than two vertices", h, where)
                    return []
                bul = [float(v.dxf.get("bulge", 0.0)) for v in verts]
                return [{**c, "type": "polyline", "points": [S(v.dxf.location) for v in verts], "bulges": bul if any(bul) else None,
                         "closed": bool(e.is_closed)}]
            if t == "CIRCLE":
                return [{**c, "type": "circle", "center": S(e.dxf.center), "radius": _clean(float(e.dxf.radius) * k)}]
            if t == "ARC":
                return [{**c, "type": "arc", "center": S(e.dxf.center), "radius": _clean(float(e.dxf.radius) * k),
                         "start_angle": float(e.dxf.start_angle), "end_angle": float(e.dxf.end_angle)}]
            if t in ("TEXT", "MTEXT") and not _plain(e.dxf.text if t == "TEXT" else e.text, mtext=t == "MTEXT").strip() \
                    and not xdata_tags(e).get("id"):
                inv.add(t, False, "empty text (shows nothing) not kept", h, where)
                return []
            if t == "TEXT":
                halign = int(e.dxf.get("halign", 0) or 0)
                align = {1: "center", 2: "right", 4: "center"}.get(halign, "left")
                at = e.dxf.align_point if (halign or e.dxf.get("valign", 0)) and e.dxf.hasattr("align_point") else e.dxf.insert
                return [{**c, "type": "text", "insert": S(at), "text": _plain(e.dxf.text, mtext=False), "height": float(e.dxf.height) * k,
                         "rotation": float(e.dxf.get("rotation", 0.0)), "align": align}]
            if t == "MTEXT":
                height = float(e.dxf.get("char_height", 0.0) or 0.0) * k
                if height <= 0:
                    height = 3.5
                    inv.add(t, True, "no text height in the source; 3.5 mm used", h, where)
                d = {**c, "type": "mtext", "insert": S(e.dxf.insert), "text": _plain(e.text, mtext=True),
                     "height": height, "rotation": float(e.get_rotation())}
                if e.dxf.get("width"):
                    d["width"] = float(e.dxf.width) * k
                return [d]
            if t == "LEADER":
                verts = [S(v) for v in e.vertices]
                if len(verts) < 2:
                    inv.add(t, False, "fewer than two vertices", h, where)
                    return []
                return [{**c, "type": "leader", "points": verts}]
            if t == "DIMENSION":
                return _dimension(e, c)
            if t == "HATCH":
                return _hatch(e, c)
            if t == "INSERT" and not in_block and decode_name(e.dxf.name).upper() in SYMBOL_BLOCKS:
                # a roughness / datum symbol: its fields come from the attributes (or tied TEXTs) once all are read
                symbol_attrs[h] = {att.dxf.tag.upper(): _plain(att.dxf.text, mtext=False) for att in e.attribs}
                return [{**c, "__symbol__": decode_name(e.dxf.name).upper(), "insert": S(e.dxf.insert),
                         "height": _clean(float(e.dxf.get("xscale", 1.0)) * k), "rotation": float(e.dxf.get("rotation", 0.0))}]
            if t == "TOLERANCE" and not in_block:
                fields = parse_fcf_content(e.dxf.get("content", ""))
                if fields is None:
                    inv.add(t, False, "feature control frame content not readable (composite or unknown symbols)", h, where)
                    return []
                style = doc.dimstyles.get(e.dxf.get("dimstyle", "Standard")) if e.dxf.get("dimstyle") in doc.dimstyles else None
                txt = float(style.dxf.get("dimtxt", 2.5)) * float(style.dxf.get("dimscale", 1.0) or 1.0) if style else 2.5
                xa = e.dxf.get("x_axis_vector", (1.0, 0.0, 0.0))
                return [{**c, "type": "fcf", "insert": S(e.dxf.insert), "height": _clean(txt * k),
                         "rotation": _clean(_norm_angle(math.degrees(math.atan2(xa[1], xa[0])))), **fields}]
            if t == "INSERT":
                out = [{**c, "type": "insert", "block": decode_name(e.dxf.name), "insert": S(e.dxf.insert), "rotation": float(e.dxf.get("rotation", 0.0)),
                        "xscale": float(e.dxf.get("xscale", 1.0)), "yscale": float(e.dxf.get("yscale", 1.0))}]
                for att in e.attribs:
                    out.append({**common(att), "type": "text", "insert": S(att.dxf.insert), "text": _plain(att.dxf.text, mtext=False),
                                "height": float(att.dxf.height) * k, "rotation": float(att.dxf.get("rotation", 0.0))})
                    inv.add("ATTRIB", True, "value kept as TEXT (attribute definition not kept)", att.dxf.handle, where)
                if e.dxf.get("column_count", 1) > 1 or e.dxf.get("row_count", 1) > 1:
                    inv.add("MINSERT", False, "array repetition not kept (one insert)", h, where)
                return out
            if t in ("SPLINE", "ELLIPSE"):
                pts = [S(p) for p in e.flattening(0.01 / k if k else 0.01)]
                if len(pts) < 2:
                    inv.add(t, False, "could not be approximated", h, where)
                    return []
                inv.add(t, True, "approximated as a polyline (not the native curve)", h, where)
                return [{**c, "type": "polyline", "points": pts, "closed": False, "origin": "source"}]
            if t in ("SOLID", "TRACE"):
                v = [S(e.dxf.get(f"vtx{i}", (0, 0))) for i in range(4)]
                loop = [v[0], v[1], v[3], v[2]] if _dist(v[2], v[3]) > TOL else [v[0], v[1], v[2]]
                inv.add(t, True, "kept as a solid-filled hatch", h, where)
                return [{**c, "type": "hatch", "loops": [{"points": loop}], "solid": True}]
            if t == "MULTILEADER":
                try:
                    ctx = e.context
                    lines = [S(v) for ld in ctx.leaders for ln in ld.lines for v in ln.vertices]
                    txt = _plain(ctx.mtext.default_content, mtext=True) if ctx.mtext else ""
                    if len(lines) >= 2:
                        inv.add(t, True, "kept as a leader with its text", h, where)
                        return [{**c, "type": "leader", "points": lines, "text": txt}]
                except Exception:  # noqa: BLE001
                    pass
                inv.add(t, False, "multileader layout not readable", h, where)
                return []
        except (ValidationError, ValueError, TypeError, AttributeError) as exc:
            inv.add(t, False, f"unreadable: {type(exc).__name__}", h, where)
            return []
        inv.add(t, False, "entity type not supported by the 2D editor", h, where)
        return []

    def _dimension(e: Any, c: dict[str, Any]) -> list[dict[str, Any]]:
        dt = e.dimtype
        dxf = e.dxf
        d: dict[str, Any] = {**c, "type": "dimension"}
        x = xdata_tags(e)
        role = x.get("role", "")
        sp = read_spec(x)
        dv = dim_vars(e, "dimlfac", "dimgap", *TOLERANCE_VARS)
        dim_native[dxf.handle] = (unescape(dxf.get("text", "") or ""), dv)
        native = float(dv.get("dimlfac", 1.0) or 1.0)
        if native < 0:  # a negative DIMLFAC applies in paper space only
            native = 1.0
        # DIMLFAC scales the measurement in drawing units, the model's dimlfac the measurement in mm (the geometry
        # above is converted by k): the same displayed reading needs DIMLFAC / k
        dimlfac = native / k
        if abs(dimlfac - 1.0) > 1e-12 and dt not in (2, 5):
            if dimlfac > 1e4:
                lfac_lost[dxf.handle] = f"DIMLFAC {native:g} out of range; shown unscaled"
            else:
                d["dimlfac"] = dimlfac
        if dt in (0, 1):
            p1, p2, loc = S(dxf.defpoint2), S(dxf.defpoint3), S(dxf.defpoint)
            if role in ("dim:diameter", "dim:radius"):  # version-1 files: diameter / radius written as aligned
                ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
                if role == "dim:diameter":
                    center = ((p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0)
                    radius = _dist(p1, p2) / 2.0
                else:
                    center, radius = p1, _dist(p1, p2)
                d.update(dimtype=role.split(":")[1], center=_cp(center), radius=_clean(radius), angle=_clean(_norm_angle(ang)))
            # ezdxf writes aligned dimensions as rotated linear ones (type 0); our XDATA restores the kind.
            elif dt == 1 or role == "dim:aligned" or (sp or {}).get("dimtype") == "aligned":
                d.update(dimtype="aligned", p1=p1, p2=p2, location=loc)
            else:
                d.update(dimtype="linear", p1=p1, p2=p2, location=loc, angle=float(dxf.get("angle", 0.0)))
        elif dt in (3, 4):
            far, near = S(dxf.defpoint), S(dxf.defpoint4)
            if dt == 3:  # group 10 and 15 are opposite points of the circle; the dimension line points at group 10
                center = ((far[0] + near[0]) / 2.0, (far[1] + near[1]) / 2.0)
                radius = _dist(far, near) / 2.0
                ang = math.degrees(math.atan2(far[1] - center[1], far[0] - center[0]))
            else:
                center, radius = far, _dist(far, near)
                ang = math.degrees(math.atan2(near[1] - far[1], near[0] - far[0]))
            d.update(dimtype="diameter" if dt == 3 else "radius", center=_cp(center), radius=_clean(radius), angle=_clean(_norm_angle(ang)))
        elif dt == 2:
            l1a, l1b, l2a, l2b = S(dxf.defpoint2), S(dxf.defpoint3), S(dxf.defpoint4), S(dxf.defpoint)
            vertex = _intersect(l1a, l1b, l2a, l2b)
            if vertex is None:
                inv.add("DIMENSION", False, "angular dimension with parallel lines", dxf.handle)
                return []
            p1 = l1b if _dist(l1b, vertex) >= _dist(l1a, vertex) else l1a
            p2 = l2b if _dist(l2b, vertex) >= _dist(l2a, vertex) else l2a
            loc = S(dxf.defpoint5) if dxf.hasattr("defpoint5") else p2
            d.update(dimtype="angular", center=_cp(vertex), p1=p1, p2=p2, location=loc)
        elif dt == 5:
            d.update(dimtype="angular", center=S(dxf.defpoint4), p1=S(dxf.defpoint2), p2=S(dxf.defpoint3), location=S(dxf.defpoint))
        else:
            inv.add("DIMENSION", False, f"dimension type {dt} (ordinate / arc length) not supported", dxf.handle)
            return []
        label = label_from_native(dxf.get("text", "") or "", d["dimtype"])
        if label != IMPLICIT_TEXT.get(d["dimtype"], "<>"):
            d["text_override"] = label
        return [d]

    def _hatch(e: Any, c: dict[str, Any]) -> list[dict[str, Any]]:
        from ezdxf import path as ezpath
        from ezdxf.entities.boundary_paths import EdgePath, PolylinePath

        loops: list[dict[str, Any]] = []
        approximated = False
        for path in e.paths:
            if isinstance(path, PolylinePath):
                verts = list(path.vertices)
                bul = [float(v[2]) for v in verts]
                loops.append({"points": [S(v) for v in verts], "bulges": bul if any(bul) else None})
            elif isinstance(path, EdgePath):
                edges = list(path.edges)
                if len(edges) == 1 and edges[0].type.name == "ARC" and abs(_arc_sweep(edges[0].start_angle, edges[0].end_angle) - 360.0) < 1e-6:
                    loops.append({"center": S(edges[0].center), "radius": float(edges[0].radius) * k})
                    continue
                if any(ed.type.name != "LINE" for ed in edges):
                    approximated = True
                pts: list[P2] = []
                try:
                    flat = list(ezpath.from_hatch_edge_path(path).flattening(0.01))
                except Exception:  # noqa: BLE001 — an unreadable edge path is reported below
                    flat = []
                for p in flat:
                    q = S(p)
                    if not pts or _dist(pts[-1], q) > TOL:
                        pts.append(q)
                if len(pts) >= 2 and _dist(pts[0], pts[-1]) < TOL:
                    pts = pts[:-1]
                if len(pts) >= 3:
                    loops.append({"points": pts})
        if not loops:
            inv.add("HATCH", False, "no readable boundary", e.dxf.handle)
            return []
        if approximated:
            inv.add("HATCH", True, "edge boundary approximated by a polygon", e.dxf.handle)
        pat = (e.dxf.get("pattern_name", "ANSI31") or "ANSI31").upper()
        solid = bool(e.dxf.get("solid_fill", 0)) or pat == "SOLID"
        if not solid and pat not in HATCH_PATTERNS:
            inv.add("HATCH", True, f"pattern {pat} shown as ANSI31", e.dxf.handle)
            pat = "ANSI31"
        return [{**c, "type": "hatch", "loops": loops, "pattern": pat if not solid else "ANSI31", "solid": solid,
                 "scale": float(e.dxf.get("pattern_scale", 1.0) or 1.0), "angle": float(e.dxf.get("pattern_angle", 0.0) or 0.0) % 360.0}]

    # blocks used by model-space inserts (not anonymous dimension blocks / layouts; our symbol blocks are re-created)
    used_blocks = {e.dxf.name for e in doc.modelspace() if e.dxftype() == "INSERT" and decode_name(e.dxf.name).upper() not in SYMBOL_BLOCKS}
    stack = list(used_blocks)
    seen_blocks: set[str] = set()
    while stack:
        name = stack.pop()
        if name in seen_blocks:
            continue
        seen_blocks.add(name)
        blk = doc.blocks.get(name)
        if blk is None:
            continue
        ents: list[Any] = []
        for be in blk:
            bt = be.dxftype()
            if bt == "INSERT":
                inv.add("INSERT", False, "nested block reference inside a block not kept", be.dxf.handle, f"block {name}")
                continue
            if bt in ("DIMENSION", "LEADER"):
                inv.add(bt, False, "annotation inside a block not kept", be.dxf.handle, f"block {name}")
                continue
            if bt == "ATTDEF":
                inv.add("ATTDEF", False, "attribute definition not kept (values of inserts are kept as text)", be.dxf.handle, f"block {name}")
                continue
            for d in convert(be, in_block=True):
                d.pop("source_ref", None)
                d["id"] = f"B{len(ents) + 1}"
                try:
                    ents.append(_ENTITY_ADAPTER.validate_python(d))
                except ValidationError:
                    inv.add(bt, False, "invalid geometry", be.dxf.handle, f"block {name}")
        try:
            base = blk.block.dxf.get("base_point", (0, 0))
            state.blocks.append(Block(name=decode_name(name), base=S(base), entities=[x for x in ents if x.type in
                                      ("line", "polyline", "circle", "arc", "text", "mtext", "hatch")], origin="source"))
        except ValidationError:
            inv.add("BLOCK", False, f"block name {name!r} not supported; its inserts are dropped", where=name)
    valid_blocks = {b.name for b in state.blocks}

    extra_lines: dict[str, dict[int, str]] = defaultdict(dict)  # our multi-line MTEXT written one line per MTEXT
    restored_conflicts: list[Conflict] = []
    over("blocks")
    for n_seen, e in enumerate(doc.modelspace()):
        if n_seen % 256 == 0:
            over("model space")
        if len(pending) > MAX_ENTITIES:  # stop converting: the document could not be stored anyway
            check_size(len(pending), len(state.blocks), model_space_entities=model_space)
        x = xdata_tags(e)
        role = x.get("role", "")
        if role == "mtext_line" and x.get("id") and e.dxftype() == "MTEXT":
            own = True
            extra_lines[x["id"]][int(x.get("line", "0") or 0)] = _plain(e.text, mtext=True)
            continue
        if role == "conflict":
            own = True
            try:
                restored_conflicts.append(Conflict.model_validate(json.loads(base64.b64decode(x.get("j", "")).decode())))
            except (ValueError, ValidationError):
                inv.add("TEXT", False, "conflict note with unreadable data (kept as text only)", e.dxf.handle)
                pending.append({"data": {**common(e), "type": "text", "insert": S(e.dxf.insert), "text": _plain(e.dxf.text, mtext=False),
                                         "height": float(e.dxf.height) * k}, "handle": e.dxf.handle, "dxftype": "TEXT"})
            continue
        if role.startswith(("sheet:", "frame:", "title:", "bom:")) or role == "leader_text":
            own = True
            if role.startswith("sheet:"):
                parts = role.split(":")
                try:
                    sid, size, orient, sc, w, h = parts[1], parts[2], parts[3], float(parts[4]), float(parts[5]), float(parts[6])
                    pts = list(e.get_points("xy"))
                    sheets[sid] = {"id": sid, "size": size, "orientation": orient, "scale": sc, "width": w, "height": h,
                                   "origin": S(pts[0]), "draw_frame": True}
                except (IndexError, ValueError):
                    pass
            elif role.startswith("title:"):
                _, sid, key = role.split(":", 2)
                title_values[sid][key] = _plain(e.dxf.text, mtext=False)
            elif role.startswith("bom:"):
                _, sid, r, col = role.split(":", 3)
                bom_values[sid][int(r)][col] = _plain(e.dxf.text, mtext=False)
            elif role == "leader_text" and x.get("id"):
                leader_texts[x["id"]] = _plain(e.text, mtext=True)
            continue
        t = e.dxftype()
        if role in ("annotation_leader", "attrib", "recognition_note") and (x.get("id") or role == "recognition_note"):
            own = True  # parts of an annotation (its leader, its attributes as TEXT) and the generated draft note
            if role == "annotation_leader" and t == "LEADER":
                annotation_leaders[x["id"]] = [S(v) for v in e.vertices]
            elif role == "attrib" and t == "TEXT" and x.get("tag"):
                attrib_texts[x["id"]][x["tag"].upper()] = _plain(e.dxf.text, mtext=False)
            continue
        if t == "INSERT" and decode_name(e.dxf.name) not in valid_blocks and decode_name(e.dxf.name).upper() not in SYMBOL_BLOCKS:
            inv.add("INSERT", False, f"reference to unsupported block {e.dxf.name!r}", e.dxf.handle)
            continue
        if t == "VIEWPORT":
            continue
        sp = read_spec(x)
        if sp is not None:
            specs[e.dxf.handle] = sp
        for i, d in enumerate(convert(e)):
            if i == 0 and x.get("id"):
                own = True
                d["id"] = x["id"]
            pending.append({"data": d, "handle": e.dxf.handle, "dxftype": t})
            counts[t] += 1

    # paper space: listed, not imported
    for layout in doc.layouts:
        if layout.is_modelspace:
            continue
        n = sum(1 for ent in layout if ent.dxftype() != "VIEWPORT")
        if n:
            inv.rows[("PAPER_SPACE", layout.name)] = {"type": "PAPER_SPACE", "count": n, "preserved": False,
                                                      "handling": f"layout {layout.name!r}: paper-space entities are not imported",
                                                      "where": "paper space", "handles": []}

    # Ids: our own XDATA ids are kept (first use wins); everything else gets the next free E-nnnn.
    explicit = {p["data"]["id"] for p in pending if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,39}", p["data"].get("id") or "")}
    used: set[str] = set()
    spec_refs: dict[str, list[str]] = {}
    check_size(len(pending), len(state.blocks), model_space_entities=model_space)
    for n_done, p in enumerate(pending):
        if n_done % 256 == 0:
            over("entities")
        d = p["data"]
        eid = d.get("id")
        if not eid or eid in used or eid not in explicit:
            eid = next_id(state)
            while eid in explicit or eid in used:
                eid = next_id(state)
            d["id"] = eid
        used.add(eid)
        if d.get("type") == "leader" and eid in leader_texts:
            d["text"] = _join_lines(leader_texts[eid], extra_lines.get(eid, {}))
        elif d.get("type") == "mtext" and eid in extra_lines:
            d["text"] = _join_lines(d["text"], extra_lines[eid])
        block = d.pop("__symbol__", None)
        if block is not None:  # attributes of the insert, else the TEXTs tied to it (DWG variant)
            fields = symbol_fields(block, symbol_attrs.get(p["handle"]) or attrib_texts.get(eid, {}))
            if fields is None:
                inv.add("INSERT", False, f"{block} symbol without readable attributes", p["handle"])
                continue
            d.update(fields)
        if d.get("type") in SYMBOL_TYPES and eid in annotation_leaders:
            d["leader"] = annotation_leaders[eid]
        try:
            ent = _ENTITY_ADAPTER.validate_python(d)
        except ValidationError as exc:
            inv.add(p["dxftype"], False, f"invalid geometry: {_first_error(exc)[:80]}", p["handle"])
            continue
        desc = None
        if ent.type == "dimension":
            raw, dv = dim_native.get(p["handle"], ("", {}))
            tol, desc = tolerance_from_vars(dv, shown_value(ent))
            if tol is None and desc is not None:  # unreadable values: listed, never dropped silently
                inv.add("DIMENSION", False, f"dimension tolerance not kept: {desc}", p["handle"])
            ent = ent.model_copy(update={"tolerance": tol}) if tol is not None else ent
            ent = _with_spec(ent, specs.get(p["handle"]), inv, p["handle"], raw=raw, dv=dv)
        elif ent.type in SYMBOL_TYPES:
            ent = _with_spec(ent, specs.get(p["handle"]), inv, p["handle"])
        if ent.type in ANNOTATION_TYPES and specs.get(p["handle"], {}).get("refs"):
            spec_refs[ent.id] = list(specs[p["handle"]]["refs"])
        state.entities.append(ent)
        if ent.type == "dimension":
            ev = dim_ev.get(p["handle"])
            rec = AnnotationProvenance()
            if ev is not None:
                # the displayed number closest to the dimension's value ("4×Ø8" reads 8, not the count)
                value = min(ev.numbers, key=lambda n: abs(n - ev.value)) if ev.numbers and ev.value is not None else \
                    (ev.numbers[0] if ev.numbers else None)
                text = f"{ev.displayed or ''} ({desc})".strip() if desc else ev.displayed or ""
                rec.original = Reading(text=text[:400], value=value, source=source_id, locator=f"handle {p['handle']}")
            if p["handle"] in lfac_lost:
                inv.add("DIMENSION", False, lfac_lost[p["handle"]], p["handle"])
            if ent.text_override is not None:
                rec.override = OverrideRecord(text=ent.text_override, author="source")
            provenance[ent.id] = rec
    # targets named by our specs, kept when the entity came back too (else listed)
    present = {e.id for e in state.entities}
    for i, e in enumerate(state.entities):
        if e.id in spec_refs:
            keep = [r for r in spec_refs[e.id] if r in present and r != e.id]
            if len(keep) != len(spec_refs[e.id]):
                warnings.append({"code": "annotation_targets_dropped",
                                 "message": f"{e.id}: target(s) {', '.join(r for r in spec_refs[e.id] if r not in keep)} not in the file"})
            state.entities[i] = e.model_copy(update={"refs": keep})

    for sid, sh in sorted(sheets.items()):
        sh["title_block"] = {kk: v for kk, v in title_values.get(sid, {}).items() if kk in TITLE_FIELDS}
        rows = bom_values.get(sid, {})
        sh["bom"] = [rows[r] for r in sorted(rows)]
        if sh["size"] != "custom":
            sh.pop("width")
            sh.pop("height")
        try:
            state.sheets.append(Sheet.model_validate(sh))
        except ValidationError as exc:
            warnings.append({"code": "sheet_unreadable", "message": f"sheet {sid}: {_first_error(exc)}"})
    if not state.sheets:
        state.sheets.append(_sheet_from_evidence(evidence, state, source_id))

    state.provenance = provenance
    try:
        validate_structure(state)
    except DraftingError as exc:
        raise DraftingError("dxf_structure", f"the imported drawing is not consistent: {exc.message}", exc.details) from exc
    refresh_provenance(state)
    state.conflicts = restored_conflicts
    _import_conflicts(state, source_id)
    return DxfImport(state=state, units=units, units_known=units_known, unsupported=inv.out(), warnings=warnings,
                     counts=dict(sorted(counts.items())), own_file=own)


def _close(a: Any, b: Any) -> bool:
    return abs(float(a or 0) - float(b or 0)) <= 1e-9 * max(1.0, abs(float(a or 0)), abs(float(b or 0)))


def _same_native(cand: Any, native: Any, raw: str | None, dv: dict[str, Any] | None) -> bool:
    """Writing ``cand`` gives the native representation ``native`` was read from (text group and DIMSTYLE variables
    of a dimension, TOLERANCE content, symbol block and attributes)."""
    if cand.type == "dimension":
        # value-bearing variables only: digits / zero suppression are presentation, and a DWG readback leaves out
        # values equal to its own defaults (which differ from ezdxf's)
        want = {"dimtol": 0, "dimlim": 0, "dimtp": 0.0, "dimtm": 0.0, **tolerance_vars(cand.tolerance, shown_value(cand))}
        basic = float((dv or {}).get("dimgap", 0.0) or 0.0) < 0
        # the file's text as read (a reader decodes the \U+ escapes the writer uses for non-ASCII characters)
        return unescape(native_dim_text(cand)) == unescape(raw or "") and basic == cand.basic and \
            all(_close(want[k], (dv or {}).get(k)) for k in ("dimtol", "dimlim", "dimtp", "dimtm"))
    if cand.type == "fcf":
        return fcf_content(cand) == fcf_content(native)
    return symbol_block(cand) == symbol_block(native) and symbol_attribs(cand) == symbol_attribs(native)


def _with_spec(native: Any, sp: dict[str, Any] | None, inv: _Inventory, handle: str, *, raw: str | None = None,
               dv: dict[str, Any] | None = None) -> Any:
    """The entity with the exact semantics of our XDATA spec (decimal strings as written, e.g. ``+0.020`` behind a
    DIMTP float) when writing it gives the file's native representation; else the native reading, listed."""
    if sp is None or sp.get("type") != native.type:
        return native
    try:
        cand = parse_entity({**native.model_dump(), **{k: sp[k] for k in SEMANTIC_FIELDS[native.type] if k in sp}})
    except DraftingError:
        cand = None
    if cand is not None and _same_native(cand, native, raw, dv):
        return cand
    inv.add({"dimension": "DIMENSION", "fcf": "TOLERANCE"}.get(native.type, "INSERT"), True,
            "annotation spec (XDATA) differs from the native entity; the native values are kept", handle)
    return native


def _join_lines(first: str, rest: dict[int, str]) -> str:
    """Multi-line text written one MTEXT per line (blank lines skipped, line numbers kept) joined back."""
    if not rest:
        return first
    return "\n".join([first, *(rest.get(i, "") for i in range(1, max(rest) + 1))])


def _intersect(a1: P2, a2: P2, b1: P2, b2: P2) -> P2 | None:
    d1, d2 = _sub(a2, a1), _sub(b2, b1)
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-12:
        return None
    t = ((b1[0] - a1[0]) * d2[1] - (b1[1] - a1[1]) * d2[0]) / den
    return (a1[0] + t * d1[0], a1[1] + t * d1[1])


def _sheet_from_evidence(evidence: Any, state: DraftState, source_id: str) -> Sheet:
    """A sheet for a foreign drawing: its own border / title block stay entities (draw_frame False); title
    readings are kept with their text ids."""
    readings: dict[str, Reading] = {}
    origin: P2 = (0.0, 0.0)
    size, orientation = "custom", "landscape"
    width = height = None
    if evidence is not None and evidence.frames:
        f = evidence.frames[0]
        k = evidence.units.mm_per_unit or 1.0
        origin = (f.bbox[0] * k, f.bbox[1] * k)
        width, height = (f.bbox[2] - f.bbox[0]) * k, (f.bbox[3] - f.bbox[1]) * k
        if f.paper in SHEET_SIZES and (f.paper_factor or 1.0) == 1.0:
            size = f.paper
            orientation = f.orientation or ("landscape" if width >= height else "portrait")
        mapping = {"number": "drawing_number", "name": "title", "material": "material", "scale": "scale"}
        for key, fld in mapping.items():
            tf = getattr(f.title, key)
            if tf is not None and tf.value:
                readings[fld] = Reading(text=tf.value[:400], source=source_id, locator=f"text {tf.text_id}" if tf.text_id else tf.method)
    if width is None or height is None or width <= 0 or height <= 0:
        bb = bbox(state)
        if bb is not None:
            origin = (bb[0], bb[1])
            width, height = max(bb[2] - bb[0], 1.0), max(bb[3] - bb[1], 1.0)
        else:
            width, height = SHEET_SIZES["A3"]
    scale = 1.0
    if size == "custom" and max(width, height) > 5000.0:  # very large extents: a reduced sheet scale keeps paper sizes sane
        scale = 5000.0 / max(width, height)
    return Sheet(id="S1", size=size, orientation=orientation, width=width * scale if size == "custom" else None,
                 height=height * scale if size == "custom" else None, scale=scale, origin=_cp(origin), draw_frame=False,
                 title_block={k: v.text[:200] for k, v in readings.items()}, title_readings=readings)


def _import_conflicts(state: DraftState, source_id: str) -> None:
    """Conflict notes of a source drawing: a displayed reading that differs from the measured geometry, and two
    dimensions of the same span / circle with different readings. Both readings are kept with their sources."""
    n = max([int(c.id[2:]) for c in state.conflicts] or [0])
    covered = {(c.kind, c.subject) for c in state.conflicts}  # restored from our own conflict notes
    by_key: dict[tuple[Any, ...], list[tuple[str, AnnotationProvenance]]] = defaultdict(list)
    for e in state.entities:
        if e.type != "dimension":
            continue
        rec = state.provenance.get(e.id)
        if rec is None:
            continue
        reading = rec.original
        if ("reading_mismatch", e.id) not in covered and reading is not None and reading.value is not None and rec.measured is not None and \
                reading_consistent(reading.text, rec.measured * (e.dimlfac if rec.unit == "mm" else 1.0)) is False:
            n += 1
            state.conflicts.append(Conflict(
                id=f"C-{n:02d}", subject=e.id, kind="reading_mismatch",
                values=[ConflictValue(value=reading.value, text=reading.text, kind="displayed", source=reading.source, locator=reading.locator),
                        ConflictValue(value=rec.measured, text=fmt(rec.measured), kind="measured", source=source_id,
                                      locator="definition points")],
                note=f"displayed {reading.text!r} but the geometry measures {fmt(rec.measured)}"))
        if e.dimtype in ("linear", "aligned") and e.p1 and e.p2:
            ends = tuple(sorted([(round(e.p1[0], 3), round(e.p1[1], 3)), (round(e.p2[0], 3), round(e.p2[1], 3))]))
            key: tuple[Any, ...] = ("span", e.dimtype, round(e.angle % 180.0, 3) if e.dimtype == "linear" else 0.0, ends)
        elif e.dimtype in ("diameter", "radius") and e.center and e.radius:
            key = ("circle", round(e.center[0], 3), round(e.center[1], 3), round(e.radius, 3))
        else:
            continue
        by_key[key].append((e.id, rec))
    for key, group in by_key.items():
        readings = [(eid, r.original) for eid, r in group if r.original is not None and r.original.value is not None]
        values = {round(rd.value, 6) for _, rd in readings if rd is not None and rd.value is not None}
        subject = ",".join(eid for eid, _ in readings)
        if len(values) > 1 and ("duplicate_reading", subject) not in covered:
            n += 1
            state.conflicts.append(Conflict(
                id=f"C-{n:02d}", subject=subject, kind="duplicate_reading",
                values=[ConflictValue(value=rd.value, text=rd.text, kind="displayed", source=rd.source, locator=rd.locator)
                        for _, rd in readings if rd is not None],
                note="dimensions of the same geometry show different values"))


# --------------------------------------------------------------------------- #
# Content identity
# --------------------------------------------------------------------------- #


def content_dict(state: DraftState) -> dict[str, Any]:
    """The JSON of the drawing content (what a version freezes)."""
    return state.model_dump(mode="json")


def summary(state: DraftState) -> dict[str, Any]:
    c = Counter(e.type for e in state.entities)
    dims = Counter(e.dimtype for e in state.entities if e.type == "dimension")
    return {"entities": len(state.entities), "types": dict(sorted(c.items())), "dimensions": dict(sorted(dims.items())),
            "layers": len(state.layers), "hidden_layers": [lay.name for lay in state.layers if not lay.visible],
            "blocks": len(state.blocks), "sheets": len(state.sheets), "underlays": len(state.underlays),
            "conflicts_open": sum(1 for c in state.conflicts if c.status == "open"),
            "reading_mismatches": sum(1 for p in state.provenance.values() if "reading_mismatch" in p.flags)}
