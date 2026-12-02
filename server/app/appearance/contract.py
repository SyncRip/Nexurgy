"""Appearance contract, profile ``ac-core/1`` (task 10-27-automatic-coloring design §1–§2).

An appearance is a list of :class:`Assignment` stored on its own immutable revision next to the geometry it colors; it
never changes that geometry. Colors are canonical 8-bit sRGB hex (``#RRGGBB``, upper case). Conversion to linear RGB
happens once at each boundary (three.js materials, OCCT ``Quantity_Color``) with the sRGB piecewise transfer function
below; alpha is a separate field and never part of the RGB comparison.

Targets name the semantic object, never a mesh or topology index: a part (``part_id``), an occurrence (``path``, the
instance ids from the assembly root) and optionally a face ``region`` of the part's face map (``op:F-02``,
``op:F-01.top``, ``src:3``). A region belongs to one part's face map, so an occurrence face target names that part too:
when the occurrence later holds another part, the region is stale, never another part's region of the same name.
Pure Python: no database, no kernel.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

PROFILE_VERSION = "ac-core/1"
SCHEMA_VERSION = 1
MAP_VERSION = "face_regions/1"
WRITER_VERSION = "xcaf-color/1"
NEUTRAL = "#A0A0A0"
#: Largest accepted per-channel difference between a read-back color and its canonical value (normalized sRGB).
RGB_TOLERANCE = 1 / 255

Source = Literal["manual", "source", "rule", "auto", "neutral"]
Scope = Literal["occurrence-face", "occurrence-body", "definition-face", "definition-body", "product-default"]
BindingState = Literal["resolved", "stale", "ambiguous", "missing", "unsupported"]
MergeMode = Literal["merge", "replace"]

#: Source is compared before granularity: an ordinary manual body color beats a finer source or automatic face color.
SOURCE_RANK: dict[str, int] = {"manual": 5, "source": 4, "rule": 3, "auto": 2, "neutral": 1}
SCOPE_RANK: dict[str, int] = {"occurrence-face": 5, "occurrence-body": 4, "definition-face": 3, "definition-body": 2,
                              "product-default": 1}
#: Assignments the automatic layer owns; ``auto`` and ``clear_auto`` never touch the others.
AUTOMATIC_SOURCES = frozenset({"rule", "auto", "neutral"})

_HEX = re.compile(r"^#?([0-9A-Fa-f]{6})$")
PATH_RE = re.compile(r"^I-\d{4,}(/I-\d{4,})*$")
#: ``op:<op id>`` (every face the op created), ``op:<op id>.<plane datum>`` (those on one named plane datum of that op,
#: e.g. ``op:F-01.top`` or ``op:F-02.hole[0].wall[1]``) and ``src:<n>`` (an imported source face group).
REGION_RE = re.compile(r"^(op:F-\d{2,}(\.[A-Za-z0-9_\[\].]+)?|src:\d+)$")


class AppearanceError(ValueError):
    """A request the appearance rules refuse; ``code`` is the API error code."""

    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code = code
        self.details = details


def canonical_srgb(value: str) -> str:
    """``#RRGGBB`` in upper case. Only 8-bit hex is accepted: one encoding per field, never floats here."""
    m = _HEX.match(value.strip()) if isinstance(value, str) else None
    if not m:
        raise AppearanceError("invalid_color", f"not an sRGB hex color: {value!r}", value=str(value))
    return "#" + m.group(1).upper()


def srgb_unit(hex_color: str) -> tuple[float, float, float]:
    """The normalized sRGB channels (0..1) of a canonical hex color."""
    h = canonical_srgb(hex_color)[1:]
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_to_srgb(c: float) -> float:
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def hex_of_unit(rgb: tuple[float, float, float]) -> str:
    """Canonical hex of normalized sRGB channels (rounded to the nearest 8-bit value)."""
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02X}" for c in rgb)


def channel_error(expected_hex: str, actual_srgb: tuple[float, float, float]) -> float:
    """``max_channel(|actual − expected|)`` in normalized sRGB."""
    return max(abs(a - e) for a, e in zip(actual_srgb, srgb_unit(expected_hex)))


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: Scope
    part_id: uuid.UUID | None = None
    path: str | None = None
    region: str | None = None

    @field_validator("path")
    @classmethod
    def _path(cls, v: str | None) -> str | None:
        if v is not None and not PATH_RE.match(v):
            raise ValueError(f"not an occurrence path: {v!r}")
        return v

    @field_validator("region")
    @classmethod
    def _region(cls, v: str | None) -> str | None:
        if v is not None and not REGION_RE.match(v):
            raise ValueError(f"not a face region id: {v!r}")
        return v

    @model_validator(mode="after")
    def _fields(self) -> Target:
        face = self.scope.endswith("-face")
        if face != (self.region is not None):
            raise ValueError(f"{self.scope} {'needs' if face else 'takes no'} region")
        if self.scope.startswith("occurrence") and (self.path is None or face != (self.part_id is not None)):
            raise ValueError(f"{self.scope} needs path " + ("and the part_id its region belongs to" if face else "and takes no part_id"))
        if self.scope.startswith("definition") and (self.part_id is None or self.path is not None):
            raise ValueError(f"{self.scope} needs part_id and takes no path")
        if self.scope == "product-default" and (self.part_id or self.path):
            raise ValueError("product-default takes no part_id or path")
        return self

    @property
    def key(self) -> str:
        return "|".join((self.scope, str(self.part_id or ""), self.path or "", self.region or ""))

    @property
    def specificity(self) -> int:
        """Ordering inside one scope: a longer path, then a datum/source region before a whole-op region."""
        depth = self.path.count("/") + 1 if self.path else 0
        region = 0 if self.region is None else (1 if re.fullmatch(r"op:F-\d{2,}", self.region) else 2)
        return depth * 4 + region


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: BindingState = "resolved"
    #: Geometry fingerprint the state was computed against.
    geometry: str | None = None
    detail: str | None = None


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Target
    source: Source
    srgb: str
    alpha: float | None = None
    role: str | None = None
    confidence: float | None = None
    rule_version: str | None = None
    intent_id: str
    merge_mode: MergeMode = "merge"
    binding: Binding = Binding()
    evidence: str | None = None

    @field_validator("srgb")
    @classmethod
    def _srgb(cls, v: str) -> str:
        try:
            return canonical_srgb(v)
        except AppearanceError as e:
            raise ValueError(str(e)) from None

    @field_validator("alpha")
    @classmethod
    def _alpha(cls, v: float | None) -> float | None:
        if v is not None and not 0.0 <= v <= 1.0:
            raise ValueError("alpha must be within 0..1")
        return None if v is None else round(v, 4)

    @property
    def key(self) -> tuple[str, str]:
        return (self.target.key, self.source)


def load(items: list[dict[str, Any]]) -> list[Assignment]:
    return [Assignment.model_validate(a) for a in items]


def dump(items: list[Assignment]) -> list[dict[str, Any]]:
    return [a.model_dump(mode="json", exclude_none=True) for a in items]


def appearance_sha(items: list[Assignment]) -> str:
    """Identity of an appearance: order-free (one assignment per target and source) and without binding details."""
    rows = sorted((a.model_dump(mode="json", exclude_none=True, exclude={"binding": {"detail", "geometry"}}) for a in items),
                  key=lambda r: (r["target"]["scope"], str(r["target"].get("part_id", "")), r["target"].get("path", ""),
                                 r["target"].get("region", ""), r["source"]))
    body = {"schema_version": SCHEMA_VERSION, "profile_version": PROFILE_VERSION, "assignments": rows}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
