"""Manufacturing annotation grammar (task 10-29 design §2): one text — or one feature control frame's ordered cells —
becomes a ``kind`` plus exact semantic fields.

``parse_annotation(text, context=...)`` returns a :class:`Parsed` with:

- ``kind``: dimension | fcf | roughness | datum | thread | material | note | quantity | date | view_label | scale | unknown;
- ``fields``: the semantics, values of record as **decimal strings exactly as written** (``"20.000"`` stays
  ``"20.000"``; a comma decimal ``0,021`` becomes ``"0.021"`` with the reason ``comma_decimal``);
- ``residue``: text the grammar did not consume, ``ambiguities`` (two readings possible), ``errors`` (a reading that is
  invalid as written, e.g. reversed limits), informational ``reasons`` and ``unsupported`` (a construct recognised but
  outside this profile; its reason ends in ``_unsupported``).

**Readings, not rule order.** Every production — size, roughness, chamfer, view label, scale, thread, material,
quantity, date — is tried on the whole text and returns its readings. The context only removes productions that cannot
apply where the text was found (a dimension's text states a size, a chamfer or a thread; a title-block or BOM cell is
classified, never parsed into a size; a material field is material, a scale field a scale or unreadable as one); it
never reorders them. One reading is the result; several different ones are the ambiguity ``several_readings``
(``6H11``: alloy grade, or 6 with fit H11; ``Rp 3``: pipe thread or roughness; ``Ø20x10``: fit x10, or Ø20 × 10).
Which reading is shown first (the fewest errors, unsupported constructs and ambiguities of its own, then sizes before
classifications) never decides whether the text is complete. When no reading explains the whole text, the reading
that explains most leaves the rest as residue, or the text is a note.

A size text is read as tokens (:func:`_tokens`) and a few productions over them (:func:`_size`): ``[n×] [prefix] value
[suffix]``, every alternative kept — a token with two meanings gives two readings (``x`` between two numbers is a shaft
letter or a times sign; a written count may be no count), or carries its ambiguity (``1,000``: 1.000 or 1000). The
same productions run at every token offset are a text's manufacturing tokens (:func:`semantic_tokens`), and so is any
number no plain production (a list index, a standard's year, a date, …) explains: a note carrying one is never complete
— it may be a requirement nothing recognised (``其余Ra=6.3``, ``平面度0.02``, ``孔 H7``, ``TIR 0.02``).

The grammar never guesses manufacturing facts: a fit code never turns into numbers (no ISO 286 table, only its
definitions: an H hole has EI = 0, an h shaft es = 0, JS / js are symmetric), Ra and Rz are never converted, a missing
deviation stays ``None`` (never 0), a legacy roughness grade (``N7``, ``▽▽``) keeps its raw text as unsupported, and
thread / material / date / BOM quantity texts are classified only, never parsed into a fit or a roughness. ``4×Ø8`` is a
count of 4 of Ø8. The :class:`GrammarContext` carries what the geometry says (attached to a diameter dimension, inside
a frame cell, a title-block field, the roughness symbol's process); it can reject a reading, never invent characters.
(The reader canonicalization of design §3.4 that decides whether two raster readings agree is not a grammar rule: it
is :func:`app.recognition.ir.canonical`.)

Pure library: no ORM / DB / service imports.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .annotation_spec import GDT_GLYPHS, GDT_MODIFIERS, GDT_SYMBOLS, Dec, RoughnessProcess, Tolerance, dec

GRAMMAR_VERSION = "partroute-annotation-grammar/3"

_CFG = ConfigDict(extra="forbid", allow_inf_nan=False)

Kind = Literal["dimension", "fcf", "roughness", "datum", "thread", "material", "note", "quantity", "date", "view_label",
               "scale", "unknown"]

Role = Literal["free", "dimension", "leader", "fcf", "roughness", "datum", "view_label", "title", "bom"]
Marker = Literal["section_marker", "detail_marker"]


class GrammarContext(BaseModel):
    """What the geometry around a text says. It narrows or rejects readings; it never adds characters. Its strings are
    observed text and have no length limit: what the grammar cannot read is residue, never an exception."""

    model_config = _CFG
    role: Role = "free"
    #: Title-block field (``drafting.TITLE_FIELDS``) or BOM column (``drafting.BOM_COLUMNS``) the text was read from.
    field: str | None = Field(None, max_length=40)
    #: The dimension the text belongs to, as drawn (a radius text on a diameter dimension is rejected).
    dimtype: Literal["linear", "aligned", "angular", "diameter", "radius"] | None = None
    #: Stacked deviation / limit runs to the right of the nominal: (upper, lower) as read.
    stacked: tuple[str, str] | None = None
    #: Text on the main baseline after the stacked runs (``Ø20H7(`` + stack + ``)``).
    tail: str | None = None
    #: A view-label letter placed by a cutting-plane arrow or beside a detail circle (role ``view_label``).
    marker: Marker | None = None
    boxed: bool = False  # the text sits in its own rectangle (basic dimension)
    process: RoughnessProcess | None = None  # from the roughness symbol geometry (bar / circle / none)
    all_around: bool = False
    lay: str | None = None  # text at the lay position of a roughness symbol
    method: str | None = None  # text above the roughness symbol's extension line


class Parsed(BaseModel):
    model_config = _CFG
    kind: Kind
    raw: str
    fields: dict[str, Any] = Field(default_factory=dict)
    residue: str = ""
    ambiguities: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    #: The constructs read but outside this profile (``*_unsupported``, a legacy grade kept raw, not to scale).
    constructs: list[str] = Field(default_factory=list)

    @property
    def unsupported(self) -> bool:
        return bool(self.constructs)

    @property
    def complete(self) -> bool:
        """Parsed completely: a known kind, nothing left over, no ambiguity, no error, nothing unsupported."""
        return (self.kind != "unknown" and not self.residue and not self.ambiguities and not self.errors
                and not self.unsupported)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #

_DIAMETER_VARIANTS = "⌀φΦ∅ø"
_DASHES = "−‐‑–—"
_FULLWIDTH = str.maketrans({"：": ":", "∶": ":", "（": "(", "）": ")", "／": "/", "＋": "+", "－": "-", "，": ",",
                            "　": " ", "º": "°", "˚": "°", "μ": "µ", "｜": "|"})


def _normalize(text: str) -> str:
    """Glyph variants of the same symbol → one code point (the ratio sign ``∶`` U+2236 is ``:``); whitespace
    collapsed. Never adds or drops characters of meaning (``±`` and ``+``, ``H`` and ``h``, ``.`` and ``,`` stay
    apart)."""
    s = unicodedata.normalize("NFC", text).translate(_FULLWIDTH)
    s = "".join("Ø" if c in _DIAMETER_VARIANTS else "-" if c in _DASHES else c for c in s)
    s = re.sub(r"\+\s*/?\s*-(?=\s*[\d.])", "±", s)  # "+/-0.1", "+-0.1" are the ASCII spelling of ±
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------------- #
# Alphabet
# --------------------------------------------------------------------------- #

#: A number fits the drafting contract's decimal (``annotation_spec.Dec``, with room for a deviation's sign): a longer
#: digit run is no number of this grammar — residue, never a value the drafting state rejects.
_DIGITS = TypeAdapter(Dec).json_schema()["maxLength"] - 1
_FITS = rf"(?=[\d.,]{{1,{_DIGITS}}}(?![\d.,]))"
_NUM = rf"(?:{_FITS}(?:\d+(?:[.,]\d+)?|\.\d+))"
_DEV = rf"(?:[+\-]\s?{_NUM}|{_FITS}0(?:[.,]0+)?)"  # a signed deviation, or an unsigned zero
CIRCLED = {"Ⓜ": "M", "Ⓛ": "L", "Ⓟ": "P", "Ⓕ": "F", "Ⓣ": "T", "Ⓤ": "U", "Ⓔ": "E"}
_LETTER = re.compile(r"[A-Za-z一-鿿]")

#: ISO 286 fundamental-deviation identifiers (the alphabet of a fit code — not a table of values).
_HOLE_LETTERS = {"A", "B", "C", "CD", "D", "E", "EF", "F", "FG", "G", "H", "J", "JS", "K", "M", "N", "P", "R", "S",
                 "T", "U", "V", "X", "Y", "Z", "ZA", "ZB", "ZC"}
_SHAFT_LETTERS = {x.lower() for x in _HOLE_LETTERS}
#: ISO 286-1 standard tolerance grades IT01, IT0, IT1 … IT18 (``07`` or ``00`` is no grade).
_IT_GRADES = ("01", *(str(g) for g in range(19)))

#: Dimension suffixes kept verbatim (anything else after a dimension is residue).
_SUFFIX_WORDS = ("THRU", "EQS", "TYP", "通孔", "通", "均布")
_DEPTH_WORDS = ("深", "DEEP", "DP", "DEPTH", "↧")

_GDT_ALIASES: dict[str, str] = {**{g: n for n, g in GDT_GLYPHS.items()}, **{n: n for n in GDT_SYMBOLS},
                                "⊥": "perpendicularity", "//": "parallelism", "⫽": "parallelism", "⊕": "position",
                                "◯": "circularity", "⌯": "symmetry", "⏤": "straightness", "↗": "circular_runout"}
#: Characteristic names, and the adjectives a worded requirement uses (``FLAT WITHIN 0.02``), as notes and frame cells
#: write them (ISO 1101 / GB/T 1182, EN and CN) → symbol; None: the word does not say which of two symbols it is (a
#: note using it states a geometric tolerance all the same).
_GDT_NAMES: dict[str, str | None] = {
    "STRAIGHTNESS": "straightness", "STRAIGHT": "straightness", "FLATNESS": "flatness", "FLAT": "flatness",
    "CIRCULARITY": "circularity", "ROUNDNESS": "circularity", "ROUND": "circularity", "CIRCULAR": None,
    "CYLINDRICITY": "cylindricity", "CYLINDRICAL": "cylindricity", "PROFILE": None, "PARALLELISM": "parallelism",
    "PARALLEL": "parallelism", "PERPENDICULARITY": "perpendicularity", "PERPENDICULAR": "perpendicularity",
    "SQUARENESS": "perpendicularity", "ANGULARITY": "angularity", "ANGULAR": "angularity", "POSITION": "position",
    "CONCENTRICITY": "concentricity", "CONCENTRIC": "concentricity", "COAXIALITY": "concentricity",
    "COAXIAL": "concentricity", "SYMMETRY": "symmetry", "SYMMETRIC": "symmetry", "SYMMETRICAL": "symmetry",
    "RUNOUT": None,
    "直线度": "straightness", "平面度": "flatness", "圆度": "circularity", "圆柱度": "cylindricity",
    "线轮廓度": "profile_line", "面轮廓度": "profile_surface", "轮廓度": None, "平行度": "parallelism",
    "垂直度": "perpendicularity", "倾斜度": "angularity", "位置度": "position", "同轴度": "concentricity",
    "同心度": "concentricity", "对称度": "symmetry", "圆跳动": "circular_runout", "全跳动": "total_runout", "跳动": None}
#: ISO 1101 per characteristic: a datum is required (True), allowed (False) or never stated (None); and whether its
#: tolerance zone can be a cylinder (Ø).
_CHARACTERISTICS: dict[str, tuple[bool | None, bool]] = {
    "straightness": (None, True), "flatness": (None, False), "circularity": (None, False),
    "cylindricity": (None, False), "profile_line": (False, False), "profile_surface": (False, False),
    "parallelism": (True, True), "perpendicularity": (True, True), "angularity": (True, True),
    "position": (False, True), "concentricity": (True, True), "symmetry": (True, False),
    "circular_runout": (True, False), "total_runout": (True, False)}

#: Tokens that are manufacturing content by themselves (a size symbol and ± are token kinds ``sym`` / ``pm``): a
#: geometric characteristic (every glyph the frame parser accepts, ``//`` too), a hole's extent, a limit (``MAX 20`` as
#: well as ``20 MAX``).
_MARK_GLYPHS = {"√", *CIRCLED, *(g for g in _GDT_ALIASES if not re.search(r"\w", g))}
_MARK_WORDS = {*_GDT_NAMES, "THRU", *_DEPTH_WORDS, "MAX", "MIN"}

LAY = ("=", "⊥", "X", "M", "C", "R", "P")
_METHOD_MAX = 80  # the roughness ``method`` field (``drafting.Roughness``)
#: Roughness parameters of this profile (``annotation_spec.ROUGHNESS_PARAMETER_PATTERN``).
_ROUGHNESS_PARAMETERS = ("Rsm", "Rmax", "Ra", "Rz", "Rq", "Rt", "Rp", "Rv", "Ry")
#: Recognised, outside the profile: other ISO 4287 / ISO 21920-2 parameters, and RSm as ISO 4287 writes it.
_ROUGHNESS_OTHER = ("RSm", "Rsk", "Rku", "Rmr", "Rdq", "Rc")
#: Ra / Rz / Rq in capitals: no parameter as written (case is never changed), still a roughness requirement in a note.
_ROUGHNESS_CAPS = ("RA", "RZ", "RQ")

_RATIO = rf"(?P<n>{_NUM})\s?:\s?(?P<d>{_NUM})"
_RATIO_RX = re.compile(_RATIO)  # a scale, a taper or a slope
_DATE = re.compile(r"(?:(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})|(?P<d2>\d{1,2})[-/.](?P<m2>\d{1,2})[-/.]"
                   r"(?P<y2>\d{4})|(?P<y3>\d{4})年(?P<m3>\d{1,2})月(?:(?P<d3>\d{1,2})日)?)")
_SCALE = re.compile(rf"(?:(?P<label>SCALE|Scale|比例)\s?:?\s?)?{_RATIO}")
_NOT_TO_SCALE = re.compile(r"NTS|N\.\s?T\.\s?S\.?|(?i:NOT TO SCALE)|不按比例")
#: ISO 228-1 / ISO 7-1 pipe sizes (inch fractions, whole sizes 1 to 6): ``G7`` or ``Rp 25`` is no pipe thread.
_PIPE_SIZE = r"(?:[1-6]\s)?\d{1,2}/(?:2|4|8|16)|[1-6]"
_THREAD = re.compile(rf"(?:(?P<count>\d{{1,3}})\s?[×xX*]\s?)?"
                     rf"(?P<des>M{_NUM}(?:\s?[×xX*]\s?{_NUM})?(?:\s?-\s?\d[A-Za-z](?:\d[A-Za-z])?)?(?:\s?(?:LH|RH))?"  # metric
                     rf"|(?:G|Rc|Rp|NPT|NPSM?)\s?(?:{_PIPE_SIZE})[AB]?"  # pipe threads
                     rf"|\d+(?:/\d+)?\s?-\s?\d+\s?UN[CFE]?(?:-\d[AB])?)"  # unified
                     rf"(?P<tail>(?:\s?(?:{'|'.join(_DEPTH_WORDS)})\s?{_NUM}|\s?THRU|\s?通)?)")
#: ``\d[A-Z]\d{2}`` (7A04, 2A12) excludes X: ``2X20`` / ``4X12`` are counts, not alloy grades.
_MATERIAL = re.compile(r"\d{4}-[TOHF]\d{0,4}|\d[A-WYZ]\d{2}(?:-[TOHF]\d{0,4})?|\d{2}#|\d{2}钢|Q\d{3}[A-E]?|HT\d{3}|"
                       r"QT\d{3}-\d{1,2}|\d{2}(?:Cr|Mn|Mo|Ni|Si|CrMo|CrNiMo|MnB|CrMnTi)[A-Za-z0-9]*|SUS\d{3}L?|"
                       r"(?:AL|Al)\s?\d{4}(?:-[TOHF]\d{0,4})?")
_QUANTITY = re.compile(r"(?:QTY|Qty|数量)\s?[:：]?\s?(?P<a>\d{1,6})|(?P<b>\d{1,6})\s?(?:件|个|套|PCS|pcs|PC|pc)")
_CHAMFER = re.compile(rf"C\s?{_NUM}|{_NUM}\s?[×xX*]\s?{_NUM}\s?°")
_LEGACY_ROUGHNESS = re.compile(r"N\d{1,2}|[▽∇]{1,4}(?:\s?\d{1,2})?|~")
_ROUGHNESS = re.compile(
    rf"(?:(?P<band>{_NUM}-{_NUM})\s?/\s?|(?P<cut>-?{_NUM})\s?/\s?)?(?:(?P<lim>[UL])\s)?"
    rf"(?P<par>{'|'.join(sorted(_ROUGHNESS_PARAMETERS + _ROUGHNESS_OTHER + _ROUGHNESS_CAPS, key=len, reverse=True))})"
    rf"(?P<rel>\s?[=≤≥<>:]\s?|\s?)(?P<max>max\s?)?(?P<val>{_NUM})(?:\s?(?P<unit>µm|um|mm))?"
    rf"(?:\s(?P<lay>[{''.join(LAY)}]))?")
_SECTION_WORDS = r"SECTION|SECT\.?|剖面|剖视图?|断面"
_DETAIL_WORDS = r"DETAIL|详图|局部放大图?|放大图|局部视图"
_VIEW_WORDS = r"VIEW|向视图|视图"
_VIEW_LABEL = re.compile(
    rf"(?:(?P<words>{_SECTION_WORDS}|{_DETAIL_WORDS}|{_VIEW_WORDS})\s?)?(?P<a>[A-Z]{{1,2}})(?:\s?-\s?(?P<b>[A-Z]{{1,2}}))?"
    rf"(?P<dir>\s?向)?(?:\s?\(?\s?(?:(?:SCALE|比例)\s?:?\s?)?{_RATIO}\s?\)?)?")


def _decimal(token: str, reasons: list[str]) -> str:
    """A number token as an exact decimal string; a comma decimal is recorded as its own reading."""
    t = token.replace(" ", "")
    if "," in t:
        reasons.append("comma_decimal")
        t = t.replace(",", ".")
    dec(t)
    return t


def _grouped(*tokens: str) -> list[str]:
    """The ambiguity of a comma before exactly three digits: it may group thousands (``1,000`` is 1.000 or 1000;
    ``0,021`` is a decimal)."""
    split = [t.partition(",") for t in tokens]
    return ["comma_thousands_or_decimal"] if any(c and len(f) == 3 and w.strip("0") for w, c, f in split) else []


def _deviation(token: str, reasons: list[str]) -> str:
    t = token.replace(" ", "")
    sign = t[0] if t[0] in "+-" else ""
    body = _decimal(t[1:] if sign else t, reasons)
    return f"{sign}{body}"


def _fit_code(letters: str, grade: str) -> str | None:
    """A tolerance class: a fundamental-deviation letter and a standard tolerance grade (the alphabet, no table)."""
    return letters + grade if (letters in _HOLE_LETTERS or letters in _SHAFT_LETTERS) and grade in _IT_GRADES else None


_TOLERANCE_ERRORS = {"limits": "limits_reversed", "deviation": "deviations_reversed", "fit": "deviations_reversed",
                     "symmetric": "symmetric_not_positive"}
#: ISO 286-1 definitions that need no table, as (upper, lower) → holds: an H hole has EI = 0, an h shaft es = 0, JS / js
#: are symmetric. Other letters' deviations depend on the size (a table): never checked, never derived.
_LETTER_DEFINITIONS: dict[str, Callable[[Decimal, Decimal], bool]] = {
    "H": lambda up, lo: lo == 0, "h": lambda up, lo: up == 0,
    "JS": lambda up, lo: up == -lo, "js": lambda up, lo: up == -lo}


def _tolerance(errors: list[str], **kw: Any) -> dict[str, Any] | None:
    """A validated tolerance, or None with the error (a reversed pair is reported, never swapped); deviations written
    with a tolerance class that contradict its letter's definition are an error."""
    try:
        tol = Tolerance(**kw).model_dump(mode="json")
    except ValidationError:
        errors.append(_TOLERANCE_ERRORS[kw["kind"]])
        return None
    holds = _LETTER_DEFINITIONS.get((tol["fit"] or "").rstrip("0123456789"))
    if holds is not None and tol["upper"] is not None and not holds(dec(tol["upper"]), dec(tol["lower"])):
        errors.append("fit_letter_contradicts_deviations")
    return tol


# --------------------------------------------------------------------------- #
# Tokens
# --------------------------------------------------------------------------- #


@dataclass
class _Tok:
    kind: str  # num long dms glyph pm sign lp rp slash times deg inch sym word other stack
    text: str
    sp: bool = False  # whitespace before it
    pos: int = 0  # where it starts in the text (a character production runs at a token's offset)
    stack: tuple[str, str] | None = None  # kind "stack": the stacked (upper, lower) runs as read


#: ``dms``: an angle in degrees and minutes (45°30', 30', 45°30'15"). ``x`` / ``X`` right after a digit and before a
#: radius / sphere / chamfer / thread is the count's times sign (4XR5, 4xSR10, 2XC1), not the start of a word. A CJK run
#: is split at each CJK word of the grammar, as an ASCII run is at a space (``孔深10``: 孔 深 10). ``long``: a digit run
#: beyond the contract (:data:`_NUM`). ``glyph``: a GD&T alias of several characters (``//``).
_CJK_WORDS = "|".join(sorted({w for w in (*_SUFFIX_WORDS, *_DEPTH_WORDS, *_GDT_NAMES, "不按比例")
                              if re.fullmatch(r"[一-鿿]+", w)}, key=len, reverse=True))
_TOKEN = re.compile(
    r"(?P<ws>\s+)|(?P<dms>(?:\d+(?:[.,]\d+)?°\s?)?\d+(?:[.,]\d+)?['′](?:\s?\d+(?:[.,]\d+)?[″\"])?)"
    rf"|(?P<num>{_FITS}(?:\d+(?:[.,]\d+)?|[.,]\d+))|(?P<long>\d[\d.,]*)"
    rf"|(?P<glyph>{'|'.join(re.escape(g) for g in _MARK_GLYPHS if len(g) > 1)})"
    r"|(?P<pm>±)|(?P<sign>[+\-])|(?P<lp>\()|(?P<rp>\))|(?P<slash>/)|(?P<times>[×*])"
    r"|(?P<deg>°)|(?P<inch>\")|(?P<sym>SØ|SR(?=\s?[\d.])|Ø|□)"
    rf"|(?P<word>(?<=\d)[xX](?=S?R\s?[\d.]|SØ|[CM]\s?\d)|[A-Za-z]+|{_CJK_WORDS}|(?:(?!{_CJK_WORDS})[一-鿿])+|↧)"
    r"|(?P<other>.)")
_UNITS = {"mm": "mm", "in": "in", '"': "in", "°": "deg"}


def _tokens(s: str) -> list[_Tok]:
    out: list[_Tok] = []
    sp = False
    for m in _TOKEN.finditer(s):
        if m.lastgroup == "ws":
            sp = True
            continue
        out.append(_Tok(m.lastgroup or "other", m.group(0), sp, m.start()))
        sp = False
    return out


def _text(toks: list[_Tok]) -> str:
    return "".join((" " if t.sp and i else "") + (f"{t.stack[0]}/{t.stack[1]}" if t.stack else t.text)
                   for i, t in enumerate(toks)).strip()


def _at(toks: list[_Tok], i: int, kind: str, *, text: str | None = None, tight: bool = False) -> _Tok | None:
    """Token ``i`` when it is of ``kind`` (and ``text``; ``tight``: written without a space before it)."""
    t = toks[i] if i < len(toks) else None
    if t is None or t.kind != kind or (text is not None and t.text != text) or (tight and t.sp):
        return None
    return t


def _times(toks: list[_Tok], i: int) -> bool:
    return bool(_at(toks, i, "times") or _at(toks, i, "word", text="x") or _at(toks, i, "word", text="X"))


def _span(rx: re.Pattern[str], s: str, toks: list[_Tok], i: int) -> int | None:
    """The token end of a character production matched at token ``i`` (it must end where a token ends)."""
    m = rx.match(s, toks[i].pos)
    end = len(s[:m.end()].rstrip()) if m else -1
    return next((j + 1 for j in range(i, len(toks)) if toks[j].pos + len(toks[j].text) == end), None)


# --------------------------------------------------------------------------- #
# The size grammar
# --------------------------------------------------------------------------- #


@dataclass
class _Reading:
    """One reading of a size, from its first token up to token ``end``."""

    end: int
    nominal: str | None = None
    unit: str | None = None
    tol: dict[str, Any] | None = None  # Tolerance keyword arguments (validated once the text is read)
    errors: list[str] = field(default_factory=list)
    ambiguities: list[str] = field(default_factory=list)
    unsupported: str | None = None  # the reason of a size construct outside this profile
    devs: tuple[str, ...] = ()  # the deviations as written (one alone has no tolerance)
    count: int | None = None
    prefix: str = ""
    suffix: str = ""

    def fork(self, end: int, **kw: Any) -> _Reading:
        return replace(self, end=end, errors=list(self.errors), ambiguities=list(self.ambiguities), **kw)

    def marked(self) -> bool:
        """States more than a bare number: a symbol, a count, a fit, ± or a deviation pair, an angle, a suffix, an
        unsupported construct — or limits / a lone deviation written with decimals (``1804-2000`` is a range or a
        standard's year; ``20.000-20.021`` a size)."""
        t = self.tol or {}
        written = [v for v in (t.get("limit_upper"), t.get("limit_lower"), *self.devs) if v]
        return bool(self.prefix or self.count is not None or self.suffix or self.unsupported or self.unit == "deg"
                    or t.get("kind") in ("fit", "symmetric", "deviation") or any("." in v for v in written))


def _dev(toks: list[_Tok], i: int, reasons: list[str]) -> tuple[str, int] | None:
    """A deviation: a signed number, or an unsigned zero."""
    if (s := _at(toks, i, "sign")) and (n := _at(toks, i + 1, "num")):
        return s.text + _decimal(n.text, reasons), i + 2
    if (n := _at(toks, i, "num")) and dec(n.text.replace(",", ".")) == 0:
        return _decimal(n.text, reasons), i + 1
    return None


def _unit(toks: list[_Tok], i: int) -> tuple[str, int] | None:
    t = toks[i] if i < len(toks) else None
    if t is not None and ((t.kind in ("deg", "inch") and not t.sp) or (t.kind == "word" and t.text in ("mm", "in"))):
        return _UNITS[t.text], i + 1
    return None


def _fit(toks: list[_Tok], i: int) -> tuple[str, int] | None:
    """``H7``, ``h6``, ``H7/g6``: letters and grade written together (the ISO 286 alphabet, never a table)."""
    w, g = _at(toks, i, "word"), _at(toks, i + 1, "num", tight=True)
    if w is None or g is None or not re.fullmatch(r"[A-Za-z]{1,2}", w.text):
        return None
    a = _fit_code(w.text, g.text)
    if a is None:
        return None
    w2, g2 = _at(toks, i + 3, "word", tight=True), _at(toks, i + 4, "num", tight=True)
    if _at(toks, i + 2, "slash", tight=True) and w2 and g2:
        b = _fit_code(w2.text, g2.text)
        return (f"{a}/{b}", i + 5) if b is not None and w.text.isupper() and w2.text.islower() else None
    return a, i + 2


def _stacked(stack: tuple[str, str], reasons: list[str]) -> tuple[str, str, str] | None:
    """The stacked runs as (shape, upper, lower): ``dev`` (two deviations, one signed) or ``lim`` (two numbers)."""
    up, lo = (_normalize(x) for x in stack)
    if re.fullmatch(_DEV, up) and re.fullmatch(_DEV, lo) and (up[0] in "+-" or lo[0] in "+-"):
        return "dev", _deviation(up, reasons), _deviation(lo, reasons)
    if re.fullmatch(_NUM, up) and re.fullmatch(_NUM, lo):
        return "lim", _decimal(up, reasons), _decimal(lo, reasons)
    return None


def _pair(toks: list[_Tok], i: int, reasons: list[str]) -> tuple[str, str | None, str, str | None, int] | None:
    """Two deviations ``+0.021/0`` / ``+0.033 +0.020`` (each may carry a unit): (upper, unit, lower, unit, end)."""
    d1 = _dev(toks, i, reasons)
    if d1 is None:
        return None
    u1 = _unit(toks, d1[1])
    j = u1[1] if u1 else d1[1]
    sep = toks[j] if j < len(toks) else None
    if sep is None or not (sep.kind == "slash" or sep.sp):
        return None
    d2 = _dev(toks, j + (sep.kind == "slash"), reasons)
    if d2 is None or not (d1[0][0] in "+-" or d2[0][0] in "+-"):
        return None
    u2 = _unit(toks, d2[1])
    return d1[0], u1[0] if u1 else None, d2[0], u2[0] if u2 else None, u2[1] if u2 else d2[1]


def _tolerances(toks: list[_Tok], i: int, base: _Reading, reasons: list[str]) -> list[_Reading]:
    """The base reading (a nominal, or nothing for a fit pair) and every tolerance that may follow it at token ``i``: a
    fit code (one tolerance class may carry its deviations in parentheses or stacked; a hole / shaft pair carries
    none), ± t, a deviation pair, stacked deviations, or one deviation alone (ambiguous: the other one is not written,
    never 0)."""
    out = [base]
    length_unit = base.unit or "mm"

    def add(end: int, tol: dict[str, Any] | None, units: tuple[str | None, ...] = (), amb: str | None = None,
            devs: tuple[str, ...] = (), unsupported: str | None = None) -> None:
        devs = devs or tuple(tol[k] for k in ("upper", "lower") if tol and tol.get(k) is not None)
        if base.nominal is not None and dec(base.nominal) > 0 and any(abs(dec(d)) >= dec(base.nominal) for d in devs):
            return  # a deviation as large as the size is not a deviation of it: not a reading
        r = base.fork(end, tol=tol, devs=devs, unsupported=base.unsupported or unsupported)
        if any(u is not None and u != length_unit for u in units):
            r.errors.append("tolerance_unit_mismatch")  # 20±0.1°, 20 +0.1°/-0.1: a ° deviation of a length
        if amb:
            r.ambiguities.append(amb)
        out.append(r)

    fit = _fit(toks, i)
    if fit is not None:
        code, j = fit
        add(j, {"kind": "fit", "fit": code, "raw": code})
        if "/" in code:
            return out
        if _at(toks, j, "lp"):
            pair = _pair(toks, j + 1, reasons)
            if pair and not pair[1] and not pair[3] and _at(toks, pair[4], "rp"):
                add(pair[4] + 1, {"kind": "fit", "fit": code, "upper": pair[0], "lower": pair[2],
                                  "raw": _text(toks[i:pair[4] + 1])})
            if _at(toks, j + 1, "pm") and (n := _at(toks, j + 2, "num")) and _at(toks, j + 3, "rp"):
                t = _decimal(n.text, reasons)
                add(j + 4, {"kind": "fit", "fit": code, "upper": f"+{t}", "lower": f"-{t}", "raw": _text(toks[i:j + 4])})
        for k, close in ((j + 1, _at(toks, j, "lp") and _at(toks, j + 2, "rp")), (j, True)):
            st = _at(toks, k, "stack")  # Ø20H7( stacked ) or Ø20H7 stacked
            if st is not None and close and (sk := _stacked(st.stack or ("", ""), reasons)) and sk[0] == "dev":
                add(k + 1 + (k == j + 1), {"kind": "fit", "fit": code, "upper": sk[1], "lower": sk[2],
                                            "raw": f"{code} {sk[1]}/{sk[2]}"})
        return out
    if _at(toks, i, "pm") and _at(toks, i + 1, "dms"):
        add(i + 2, None, unsupported="angle_dms_unsupported")  # 30°±30': minutes are not an exact decimal of °
    elif _at(toks, i, "pm") and (n := _at(toks, i + 1, "num")):
        t = _decimal(n.text, reasons)
        u = _unit(toks, i + 2)
        end = u[1] if u else i + 2
        add(end, {"kind": "symmetric", "upper": f"+{t}", "lower": f"-{t}", "raw": _text(toks[i:end])},
            (u[0] if u else None,))
    pair = _pair(toks, i, reasons)
    if pair is not None:
        add(pair[4], {"kind": "deviation", "upper": pair[0], "lower": pair[2], "raw": _text(toks[i:pair[4]])},
            (pair[1], pair[3]))
    if (sg := _at(toks, i, "sign")) and (n := _at(toks, i + 1, "num")):
        add(i + 2, None, amb="single_deviation", devs=(sg.text + _decimal(n.text, reasons),))  # never 0
    st = _at(toks, i, "stack")
    if st is not None:
        sk = _stacked(st.stack or ("", ""), reasons)
        if sk is not None and sk[0] == "dev":
            add(i + 1, {"kind": "deviation", "upper": sk[1], "lower": sk[2], "raw": f"{sk[1]}/{sk[2]}"})
        else:
            add(i + 1, None, amb="stacked_limits_beside_a_nominal" if sk else "stacked_runs_unreadable")
    return out


def _with_stack(toks: list[_Tok], readings: list[_Reading]) -> list[_Reading]:
    """A tolerance with written values followed by stacked runs: both are written, which one holds is a question. (A
    fit code followed by stacked deviations is the fit-with-deviations reading of :func:`_tolerances`, not this.)"""
    for r in list(readings):
        t = r.tol or {}
        if _at(toks, r.end, "stack") and any(t.get(k) is not None for k in ("upper", "lower", "limit_upper",
                                                                             "limit_lower")):
            x = r.fork(r.end + 1)
            x.ambiguities.append("inline_and_stacked_tolerance")
            readings.append(x)
    return readings


def _values(toks: list[_Tok], i: int, reasons: list[str]) -> list[_Reading]:
    """The value productions at token ``i``: a nominal (with its unit) and every tolerance after it, a size × size
    (``Ø20×10``) or a single limit (``20 MAX``), both unsupported; limits ``lower-upper`` / ``upper/lower`` / stacked;
    an angle in degrees and minutes (unsupported: minutes are no exact decimal of a degree); a fit pair alone
    (``H7/g6`` — one tolerance class alone states no size: ``M6``, ``R5``, ``G1`` are no fit); or stacked deviations
    alone."""
    out: list[_Reading] = []
    if (n := _at(toks, i, "num")) is not None:
        u = _unit(toks, i + 1)
        end = u[1] if u else i + 1
        base = _Reading(end, _decimal(n.text, reasons), u[0] if u else None, ambiguities=_grouped(n.text))
        out = _tolerances(toks, end, base, reasons)
        if _times(toks, end) and _at(toks, end + 1, "num"):
            out.append(base.fork(end + 2, unsupported="size_times_size_unsupported"))
        if (w := _at(toks, end, "word")) is not None and w.text.upper() in ("MAX", "MIN"):
            out.append(base.fork(end + 1, unsupported="single_limit_unsupported"))
        if (m := _at(toks, i + 2, "num")) and (_at(toks, i + 1, "sign", text="-") or _at(toks, i + 1, "slash")):
            a, b = _decimal(n.text, reasons), _decimal(m.text, reasons)
            lo, up = (a, b) if toks[i + 1].kind == "sign" else (b, a)
            out.append(_Reading(i + 3, tol={"kind": "limits", "limit_upper": up, "limit_lower": lo,
                                            "raw": _text(toks[i:i + 3])}, ambiguities=_grouped(n.text, m.text)))
    elif _at(toks, i, "dms") is not None:
        out = _tolerances(toks, i + 1, _Reading(i + 1, unit="deg", unsupported="angle_dms_unsupported"), reasons)
    elif (f := _fit(toks, i)) is not None and "/" in f[0]:
        out = [r for r in _tolerances(toks, i, _Reading(i), reasons) if r.tol is not None]
    elif (st := _at(toks, i, "stack")) is not None:
        sk = _stacked(st.stack or ("", ""), reasons)
        if sk is not None and sk[0] == "lim":
            out = [_Reading(i + 1, tol={"kind": "limits", "limit_upper": sk[1], "limit_lower": sk[2],
                                        "raw": f"{sk[1]}/{sk[2]}"})]
        else:
            out = [_Reading(i + 1, ambiguities=["deviations_without_a_nominal" if sk else "stacked_runs_unreadable"])]
    return _with_stack(toks, out)


def _counts(toks: list[_Tok], i: int) -> list[tuple[int, int | None]]:
    """Where the feature starts, with its count: (i, no count) and, when ``n×`` / ``n-`` (before a symbol) is
    written, (after it, n) — ``2x10`` may be 2 of 10 or 2 with fit x10."""
    c = _at(toks, i, "num")
    dash = _at(toks, i + 1, "sign", text="-", tight=True) and (
        _at(toks, i + 2, "sym", tight=True) or _at(toks, i + 2, "word", text="R", tight=True))  # 2-Ø20, 2-R5
    if c is not None and re.fullmatch(r"[1-9]\d{0,2}", c.text) and (_times(toks, i + 1) or dash):  # never 02×
        return [(i, None), (i + 2, int(c.text))]
    return [(i, None)]


def _suffix(toks: list[_Tok], i: int) -> int | None:
    """A dimension suffix kept verbatim: THRU, EQS, EQ SP, TYP, 通孔, 通, 均布, or a depth (深10, DEEP 10, ↧10)."""
    w = _at(toks, i, "word")
    if w is None:
        return None
    if w.text in _DEPTH_WORDS:
        return i + 2 if _at(toks, i + 1, "num") else None
    if w.text == "EQ" and _at(toks, i + 1, "word", text="SP"):
        return i + 2
    if w.text == "TYP" and _at(toks, i + 1, "other", text=".", tight=True):
        return i + 2
    return i + 1 if w.text in _SUFFIX_WORDS else None


def _size(toks: list[_Tok], i: int, reasons: list[str]) -> list[_Reading]:
    """``[n× | n-] [SØ|SR|Ø|R|□] value [suffix]`` from token ``i``: every reading, each up to the token it explains.
    A count multiplies a feature of a size, never an angle: ``n × a°`` is the chamfer notation (:data:`_CHAMFER`)."""
    out: list[_Reading] = []
    for j, count in _counts(toks, i):
        sym = _at(toks, j, "sym") or (_at(toks, j, "word", text="R") if _at(toks, j + 1, "num") else None)
        for r in _values(toks, j + 1 if sym else j, reasons):
            if count is not None and r.unit == "deg":
                continue
            r.count, r.prefix = count, sym.text if sym else ""
            if count is not None and not sym:
                r.ambiguities.append("count_without_feature_symbol")
            if count is not None and not 2 <= count <= 999:
                r.errors.append("count_out_of_range")
            if (e := _suffix(toks, r.end)) is not None:
                r.suffix, r.end = _text(toks[r.end:e]), e
            out.append(r)
    return out


#: What a drawn dimension admits: the prefixes of its text and its units.
_DIMTYPES: dict[str, tuple[tuple[str, ...], tuple[str | None, ...]]] = {
    "diameter": (("Ø", "SØ"), (None, "mm", "in")), "radius": (("R", "SR"), (None, "mm", "in")),
    "linear": (("", "Ø", "SØ", "□"), (None, "mm", "in")), "aligned": (("", "Ø", "SØ", "□"), (None, "mm", "in")),
    "angular": (("",), (None, "deg"))}
_PREFIX_NAMES = {"Ø": "diameter", "SØ": "diameter", "R": "radius", "SR": "radius", "□": "square"}


def _check_against_geometry(p: Parsed, ctx: GrammarContext) -> None:
    """The drawn dimension may reject a reading, never add to it: a prefix it does not admit is an ambiguity (a size
    without its symbol on a diameter / radius dimension is the ``size_without_diameter_or_radius_symbol`` of a leader
    on a circle), a unit of the other kind an error."""
    if ctx.dimtype is None:
        return
    prefixes, units = _DIMTYPES[ctx.dimtype]
    prefix, unit = p.fields["prefix"], p.fields["unit"]
    if prefix not in prefixes:
        family = "linear" if ctx.dimtype == "aligned" else ctx.dimtype
        p.ambiguities.append(f"{_PREFIX_NAMES[prefix]}_text_on_{family}_dimension" if prefix
                             else "size_without_diameter_or_radius_symbol")
    if unit not in units:
        p.errors.append("length_unit_on_angular_dimension" if ctx.dimtype == "angular"
                        else "angle_unit_on_length_dimension")


# --------------------------------------------------------------------------- #
# Productions over the whole text: each returns its readings
# --------------------------------------------------------------------------- #

_Production = Callable[[str, GrammarContext, str], list[Parsed]]


def _p_size(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    """Size readings (:func:`_size`) of the whole text, parenthesised = reference, boxed = basic; a reading that does
    not reach the end keeps the rest as residue."""
    reasons: list[str] = []
    m = re.fullmatch(r"\((.+)\)", s) if ctx.stacked is None else None
    reference = bool(m and m.group(1).count("(") == m.group(1).count(")"))
    body = m.group(1).strip() if m and reference else s
    toks = _tokens(body)
    if ctx.stacked is not None:
        toks += [_Tok("stack", "", True, len(body), ctx.stacked), *_tokens(_normalize(ctx.tail or ""))]
    out = []
    for r in _size(toks, 0, reasons):
        tolerance = _tolerance(r.errors, **r.tol) if r.tol is not None else None
        if r.tol is not None and (ctx.boxed or reference):
            r.errors.append("tolerance_on_basic_or_reference")  # theoretically exact / reference: no tolerance
        extra = ["fit_code_kept_without_table"] if tolerance and tolerance["kind"] == "fit" else []
        p = Parsed(kind="dimension", raw=raw, residue=_text(toks[r.end:]), ambiguities=r.ambiguities, errors=r.errors,
                   reasons=list(dict.fromkeys(reasons + extra)), constructs=[r.unsupported] if r.unsupported else [],
                   fields={"nominal": r.nominal, "prefix": r.prefix, "count": r.count, "tolerance": tolerance,
                           "basic": ctx.boxed, "reference": reference, "suffix": r.suffix, "unit": r.unit})
        _check_against_geometry(p, ctx)
        out.append(p)
    return out


def _p_roughness(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    if _LEGACY_ROUGHNESS.fullmatch(s):
        return [Parsed(kind="roughness", raw=raw, fields={"raw": s}, constructs=["legacy_roughness_grade_kept_raw"])]
    m = _ROUGHNESS.fullmatch(s)
    if not m or m.group("par") in _ROUGHNESS_CAPS:
        return []
    p = Parsed(kind="roughness", raw=raw)
    if m.group("par") in _ROUGHNESS_OTHER or m.group("rel").strip():  # RSm 0.2, Rc 6.3, Ra=1.6, Ra≤3.2: kept raw
        p.fields = {"raw": s}
        p.constructs.append("roughness_parameter_unsupported" if m.group("par") in _ROUGHNESS_OTHER
                            else "roughness_relation_unsupported")
        return [p]
    reasons = p.reasons
    unit = m.group("unit")
    if unit == "um":
        reasons.append("micro_sign_spelt_um")
    if m.group("lay"):  # a lay symbol is drawn at its own place under the symbol, not appended to the value
        p.ambiguities.append("inline_lay_symbol")
    lay = m.group("lay") or (_normalize(ctx.lay) if ctx.lay else None)
    if lay is not None and lay not in LAY:
        p.errors.append("unknown_lay_symbol")
        lay = None
    method = (ctx.method or "").strip()
    if len(method) > _METHOD_MAX:  # more than a production method: text nothing explains
        p.residue, method = method, ""
    p.fields = {
        "parameter": m.group("par"), "value": _decimal(m.group("val"), reasons),
        "unit": {"µm": "µm", "um": "µm", "mm": "mm", None: None}[unit], "process": ctx.process, "lay": lay,
        "cutoff": _decimal(m.group("cut").lstrip("-"), reasons) if m.group("cut") else None,
        "limit": m.group("lim"), "method": method, "all_around": ctx.all_around, "standard": "unknown",
    }
    if m.group("band"):
        p.constructs.append("transmission_band_unsupported")
        p.fields["band"] = m.group("band")
    if m.group("max"):
        p.constructs.append("max_rule_unsupported")
    return [p]


def _p_chamfer(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    if not _CHAMFER.fullmatch(s):
        return []
    return [Parsed(kind="dimension", raw=raw, fields={"raw": s}, constructs=["chamfer_notation_unsupported"])]


def _scale_fields(n: str, d: str, p: Parsed) -> dict[str, str] | None:
    num, den = _decimal(n, p.reasons), _decimal(d, p.reasons)
    if dec(num) <= 0 or dec(den) <= 0:
        p.errors.append("scale_not_positive")
        return None
    return {"num": num, "den": den}


def _p_view_label(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    m = _VIEW_LABEL.fullmatch(s)
    if not m:
        return []
    words, a, b, scale_n = m.group("words") or "", m.group("a"), m.group("b"), m.group("n")
    stated = bool(words or b or m.group("dir") or scale_n)
    if not (stated or ctx.role == "view_label"):
        return []  # a bare letter is not a view label without context
    p = Parsed(kind="view_label", raw=raw)
    if ctx.marker is not None and not stated:  # a cutting-plane / detail-circle letter: it names the view it points to
        p.fields = {"name": a, "view_kind": ctx.marker, "scale": None}
        return [p]
    if re.match(_SECTION_WORDS, words) or (b and not re.match(_DETAIL_WORDS, words)):
        kind = "section"
    elif re.match(_DETAIL_WORDS, words) or (scale_n and not b):
        kind = "detail"
    else:
        kind = "view"
    p.fields = {"name": a if not b else f"{a}-{b}", "view_kind": kind, "scale": None}  # as written
    if b and a != b:
        p.ambiguities.append("section_letters_differ")
    if scale_n:
        p.fields["scale"] = _scale_fields(scale_n, m.group("d"), p)
    return [p]


def _p_scale(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    m = _SCALE.fullmatch(s)
    if not m:
        return []
    p = Parsed(kind="scale", raw=raw)
    p.fields = (_scale_fields(m.group("n"), m.group("d"), p) or {"num": None, "den": None}) | {
        "labelled": bool(m.group("label"))}
    if not m.group("label") and ctx.role != "title":
        p.ambiguities.append("unlabelled_ratio")  # a ratio alone: a scale, a taper or a slope
    return [p]


def _p_not_to_scale(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    """A statement that the drawing is not to scale, however worded (``NTS``, ``SCALE: NTS``, ``DRAWING NOT TO
    SCALE``, ``比例 不按比例``): the text's only manufacturing tokens state it."""
    tokens = semantic_tokens(s) if _NOT_TO_SCALE.search(s) else []
    if not tokens or not all(_NOT_TO_SCALE.fullmatch(t) for t in tokens):
        return []
    return [Parsed(kind="scale", raw=raw, fields={"num": None, "den": None}, constructs=["not_to_scale"])]


def _p_thread(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    m = _THREAD.fullmatch(s)
    if not m:
        return []
    return [Parsed(kind="thread", raw=raw, reasons=["thread_classified_only"], fields={
        "designation": m.group("des"), "count": int(m.group("count")) if m.group("count") else None,
        "suffix": m.group("tail").strip()})]


def _p_material(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    if ctx.field == "material" or (_MATERIAL.fullmatch(s) and not re.fullmatch(_NUM, s)):
        return [Parsed(kind="material", raw=raw, fields={"designation": s})]
    return []


def _p_quantity(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    m = _QUANTITY.fullmatch(s)
    if m or (ctx.role == "bom" and ctx.field == "qty" and re.fullmatch(r"\d{1,6}", s)):
        return [Parsed(kind="quantity", raw=raw, fields={"value": (m.group("a") or m.group("b")) if m else s})]
    return []


def _p_date(s: str, ctx: GrammarContext, raw: str) -> list[Parsed]:
    m = _DATE.fullmatch(s)
    if not m:
        return []
    mo = m.group("m") or m.group("m2") or m.group("m3")
    d = m.group("d") or m.group("d2") or m.group("d3") or "1"
    return [Parsed(kind="date", raw=raw, fields={"text": s})] if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31 else []


#: Every production, sizes before classifications (only the order a reading is shown in, never completeness).
_ALL: tuple[_Production, ...] = (_p_size, _p_roughness, _p_chamfer, _p_view_label, _p_scale, _p_not_to_scale, _p_thread,
                                _p_material, _p_quantity, _p_date)
_CLASSIFIED: tuple[_Production, ...] = (_p_scale, _p_not_to_scale, _p_thread, _p_material, _p_quantity, _p_date)


def _productions(ctx: GrammarContext) -> tuple[_Production, ...]:
    """The productions that can apply where the text was found: the context filters them, never reorders them. A
    dimension's text (a dimension line, or a leader the geometry made a diameter / radius dimension) states a size, a
    chamfer or a thread; a title-block or BOM cell is classified; a material field is material, a scale field a scale."""
    if ctx.role == "roughness":
        return (_p_roughness,)
    if ctx.field == "material":
        return (_p_material,)
    if ctx.field == "scale":
        return (_p_scale, _p_not_to_scale)
    if ctx.role in ("title", "bom"):
        return _CLASSIFIED
    if ctx.role == "dimension" or ctx.dimtype is not None:
        return (_p_size, _p_chamfer, _p_thread)
    return _ALL


def _choose(readings: list[Parsed]) -> Parsed | None:
    """The reading of the whole text, shown with its own fields and reasons; several different ones add the ambiguity
    ``several_readings`` to the one shown."""
    full: dict[str, Parsed] = {}
    for r in readings:
        if not r.residue:
            full.setdefault(json.dumps([r.kind, r.fields, r.constructs], sort_keys=True, ensure_ascii=False), r)
    if not full:
        return None
    best = min(full.values(), key=lambda r: (len(r.errors), r.unsupported, len(r.ambiguities)))
    if len(full) > 1:
        best.ambiguities.append("several_readings")
    return best


# --------------------------------------------------------------------------- #
# Feature control frames
# --------------------------------------------------------------------------- #


def _parse_fcf(cells: list[str], p: Parsed) -> None:
    """Symbol cell (glyph or name), tolerance cell, datum cells; ISO 1101 validity per characteristic
    (:data:`_CHARACTERISTICS`): datums required / never, a Ø zone only where the zone can be a cylinder, each datum
    letter once."""
    reasons = p.reasons
    cells = [_normalize(c) for c in cells]
    symbol = (_GDT_ALIASES.get(cells[0]) or _GDT_NAMES.get(cells[0].upper())) if cells else None
    f: dict[str, Any] = {"symbol": symbol, "zone_diameter": False, "value": None, "material": None, "modifiers": [],
                         "datums": [], "standard": "unknown"}
    p.fields = f
    if symbol is None:
        p.errors.append("unknown_gdt_symbol")
    if len(cells) < 2:
        p.errors.append("tolerance_cell_missing")
        return
    m = re.fullmatch(rf"(?P<zone>SØ|Ø)?\s?(?P<val>{_NUM})(?P<mods>(?:\s?(?:\([A-Z]{{1,2}}\)|[ⓂⓁⓅⒻⓉⓊⒺ]|CZ|ST))*)",
                     cells[1])
    if not m:
        p.errors.append("tolerance_cell_unreadable")
        p.residue = cells[1]
    else:
        if m.group("zone") == "SØ":
            p.constructs.append("spherical_zone_unsupported")
        f["zone_diameter"] = m.group("zone") is not None
        f["value"] = _decimal(m.group("val"), reasons)
        for tok in re.findall(r"\(([A-Z]{1,2})\)|([ⓂⓁⓅⒻⓉⓊⒺ])|(CZ|ST)", m.group("mods")):
            code = tok[0] or CIRCLED.get(tok[1], "") or tok[2]
            if code in ("M", "L"):
                if f["material"] is not None:
                    p.errors.append("material_condition_twice")
                f["material"] = code
            elif code in GDT_MODIFIERS:
                f["modifiers"].append(code)
            else:
                p.errors.append("unknown_modifier")
        if len(f["modifiers"]) > 4:
            p.errors.append("too_many_modifiers")
    datum_cells = cells[2:]
    if len(datum_cells) > 3:
        p.errors.append("too_many_datums")
    for c in datum_cells:
        md = re.fullmatch(r"(?P<l>[A-Z](?:-[A-Z])?)\s?(?:\((?P<m>[ML])\)|(?P<c>[ⓂⓁ]))?", c)
        if not md:
            p.errors.append("datum_cell_unreadable")
            p.residue = (p.residue + " " + c).strip()
            continue
        f["datums"].append({"letter": md.group("l"), "material": md.group("m") or CIRCLED.get(md.group("c") or "")})
    letters = [x for d in f["datums"] for x in d["letter"].split("-")]
    if len(set(letters)) < len(letters):
        p.errors.append("datum_repeated")
    if symbol is None:
        return
    datum, cylinder = _CHARACTERISTICS[symbol]
    if datum is None and datum_cells:
        p.errors.append("form_tolerance_with_datum")
    elif datum and not datum_cells:
        p.errors.append("datum_required")
    if f["zone_diameter"] and not cylinder:
        p.errors.append("diameter_zone_not_allowed")


# --------------------------------------------------------------------------- #
# Manufacturing tokens
# --------------------------------------------------------------------------- #


def _mark(t: _Tok) -> bool:
    """A token that is manufacturing content by itself: a size symbol, ±, a check mark, a circled modifier, a GD&T
    glyph or characteristic name, THRU or a depth word."""
    if t.kind in ("sym", "pm", "glyph"):
        return True
    if t.kind == "other":
        return t.text in _MARK_GLYPHS
    return t.kind == "word" and t.text.upper() in _MARK_WORDS


_STANDARD = r"(?:GB/T|GB/Z|GB|JB/T|JB|HB|QC/T|ISO|IEC|EN|DIN|JIS|ASME|ANSI|ASTM|SAE|BS)\s?[A-Z]?\d+(?:\.\d+)*"
#: The character productions that read a requirement: roughness (a legacy grade too), a chamfer, a ratio, a statement
#: that the drawing is not to scale, a tolerance grade (IT7) or a standard's tolerance class (ISO 2768-mK, GB/T 1804-m).
_REQUIREMENTS = (_ROUGHNESS, _LEGACY_ROUGHNESS, _CHAMFER, _RATIO_RX, _NOT_TO_SCALE,
                 re.compile(rf"(?i:IT)\s?(?:{'|'.join(sorted(_IT_GRADES, key=len, reverse=True))})(?!\d)"),
                 re.compile(rf"{_STANDARD}(?:\s?-\s?\d+)*\s?-\s?[A-Za-z]{{1,2}}(?![A-Za-z])"))
#: The productions that explain a number as no requirement: a standard's number, part and year, a sheet or page number,
#: a code (``DR-SYN-01``), a date, a BOM quantity, a material grade, a time, a temperature, a hardness. (A list index
#: is :func:`_plain`'s own rule.)
_PLAIN = (re.compile(rf"{_STANDARD}(?:\s?-\s?\d+)*(?:\s?:\s?\d{{4}})?"),
          re.compile(r"(?:SHEET|SHT\.?|PAGE|Page|[Pp]\.)\s?\d+(?:\s?(?:OF|of|/)\s?\d+)?"),
          re.compile(r"[A-Z]{2,}(?:-[A-Z0-9]+)*-\d+"), _DATE, _QUANTITY, _MATERIAL,
          re.compile(r"\d+(?:\.\d+)?\s?(?:h|hrs?|HRS?|min|MIN|小时|分钟)(?![A-Za-z])"), re.compile(r"\d+\s?(?:°C|℃|°F)"),
          re.compile(r"(?:HRC|HRB|HBW|HB|HV)\s?\d+(?:\s?[-~]\s?\d+)?|\d+(?:\s?[-~]\s?\d+)?\s?(?:HRC|HRB|HBW|HB|HV)"))


def _manufacturing(s: str, toks: list[_Tok], i: int) -> int | None:
    """End of the longest span at token ``i`` that a manufacturing production reads: a size stating more than a bare
    number, a tolerance or fit code without its size (never glued to a dash: 6061-T6 is a temper, not a class T6), a
    character production of :data:`_REQUIREMENTS`, or a mark."""
    readings = _size(toks, i, [])
    if not (i and _at(toks, i - 1, "sign") and not toks[i].sp):
        readings += _tolerances(toks, i, _Reading(i), [])[1:]
    ends = [r.end for r in readings if r.marked()]
    ends += [e for rx in _REQUIREMENTS if (e := _span(rx, s, toks, i)) is not None]
    if _mark(toks[i]):
        ends.append(i + 1)
    return max(ends, default=None)


def _plain(s: str, toks: list[_Tok], i: int) -> int | None:
    """End of the longest span at token ``i`` that explains its numbers as no requirement (:data:`_PLAIN`), or a list
    index (``1.`` / ``2、`` before a word, at the start or after anything but a word or number: ``FINISH 63.`` is none)."""
    ends = [e for rx in _PLAIN if (e := _span(rx, s, toks, i)) is not None]
    prev = toks[i - 1] if i else None
    if (re.match(r"\d{1,2}[.、)](?=\s?[A-Za-z一-鿿])", s[toks[i].pos:]) and toks[i].kind == "num"
            and (prev is None or prev.kind not in ("word", "num") or not prev.text.isascii())):
        ends.append(i + 2)
    return max(ends, default=None)


def semantic_tokens(text: str) -> list[str]:
    """The manufacturing tokens of a text (normalized first), in order: the spans the grammar's own productions read
    at any token offset, the longest reading winning (a requirement on a tie). It fails closed: a number no production
    explains as plain (:func:`_plain`) is a token too — words only label what was found, never decide it. Empty for
    plain notes (``1. 去毛刺``, ``SHEET 1 OF 2``, ``GB/T 1184-1996``, ``RT24h``)."""
    s = _normalize(text)
    toks = _tokens(s)
    out: list[str] = []
    i = 0
    while i < len(toks):
        end, plain = _manufacturing(s, toks, i), _plain(s, toks, i)
        if plain is not None and (end is None or plain > end):
            i = plain
            continue
        if end is None and toks[i].kind in ("num", "long", "dms"):
            end = i + 1  # a number nothing explains: a requirement until it is read
        if end is None:
            i += 1
            continue
        out.append(_text(toks[i:end]))
        i = end
    return out


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def parse_annotation(text: str | list[str], *, context: GrammarContext | None = None) -> Parsed:
    """Classify and parse one annotation text, or the ordered cells of one feature control frame (a list, first cell
    the characteristic — a glyph, a :data:`GDT_SYMBOLS` name or a written name — then the tolerance cell, then up to
    three datum cells; a single string with ``|`` separators is accepted too)."""
    ctx = context or GrammarContext()
    if isinstance(text, list) or ctx.role == "fcf" or ("|" in text and ctx.role in ("free", "fcf")):
        cells = text if isinstance(text, list) else [c.strip() for c in text.split("|")]
        p = Parsed(kind="fcf", raw=" | ".join(cells))
        _parse_fcf(cells, p)
        return p
    s = _normalize(text)
    if not s and ctx.stacked is None:
        return Parsed(kind="unknown", raw=text, ambiguities=["empty_text"])
    if ctx.role == "datum":
        if re.fullmatch(r"[A-Z]", s):
            return Parsed(kind="datum", raw=text, fields={"letter": s})
        return Parsed(kind="datum", raw=text, residue=s, errors=["datum_letter_unreadable"])
    readings = [r for production in _productions(ctx) for r in production(s, ctx, text)]
    chosen = _choose(readings)
    if chosen is not None:
        return chosen
    partial = min(readings, key=lambda r: len(r.residue), default=None)  # the reading that explains most
    if partial is not None and (ctx.role in ("dimension", "leader", "roughness")
                                or not _LETTER.search(partial.residue)):
        return partial
    if ctx.role == "roughness" or ctx.field == "scale":  # the place says what it is: unreadable as that
        kind: Kind = "roughness" if ctx.role == "roughness" else "scale"
        return Parsed(kind=kind, raw=text, residue=s, errors=[f"{kind}_text_unreadable"])
    if ctx.role in ("title", "bom"):
        return Parsed(kind="note", raw=text, fields={"text": s})
    if not _LETTER.search(s):
        return Parsed(kind="unknown", raw=text, residue=s)
    p = Parsed(kind="note", raw=text, fields={"text": s})
    tokens = semantic_tokens(s)
    if tokens:  # a requirement nothing recognised (Ø20 H7 THRU ALL, 其余 Ra3.2, 平面度0.02): never a complete note
        p.fields["semantic"] = tokens
        p.ambiguities.append("semantic_tokens_in_note")
    return p
