"""Measured facts of a change's base STEP (C1a, task ``11-19-step-base-facts`` ``design.md`` §3).

When the modeling model changes an existing part, ``services.ai_modeling.change_frame`` (with the ``base_facts`` option)
measures the base's exact stored STEP once and puts a :class:`BaseFacts` into ``CurrentModel.base_facts``; the prompt
renders it as one versioned block of numbers (``ai/prompts.base_facts_lines``), labelled "measured, heuristic".

- :func:`measure` (kernel work; the caller holds ``revisions.KERNEL_LOCK``): the detected hole groups
  (``occ.features.detect_holes``), the inner outlines of horizontal faces (``conformance.survey_features``) and the planar
  faces (``conformance.planar_faces``: unit normal, plane offset, area, extent), feature faces first. Numbers and the codes
  below only: nothing from the file's text (product names, originating system, colours) enters a :class:`BaseFacts`.
- :func:`datum_names` (pure Python): the plane datums the base's ops define (``datums.op_datums``), for any base.

Caps, order and rounding are fixed (the stored and the benchmark path must send the same bytes, gate G-CHG). A failure is a
code in ``error`` (``too_many_faces``, ``step_unreadable``, ``measure_failed``), never an exception: the request continues.
CAD layer: OCP loads lazily inside :func:`measure`, no ``app.models``, no ``app.db``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

log = logging.getLogger("partroute.base_facts")

#: In the rendered block, the process cache key, the prompt-version suffix and ``evaluation.versions.prompt_versions()``.
VERSION = "base-facts-1"

MAX_HOLE_GROUPS = 30
MAX_POSITIONS = 24
MAX_OUTLINES = 20
MAX_FACES = 40
MAX_DATUMS = 80
#: Above this many faces (the base's metrics) nothing is loaded: ``too_many_faces``.
FACE_LIMIT = 3000
#: A plane within this distance (mm) of the bounding box's extreme on its axis is a bounding-box plane.
BBOX_PLANE_TOL = 0.001

ERRORS = ("too_many_faces", "step_unreadable", "measure_failed")


class FactHole(BaseModel):
    """One ``detect_holes`` group: Ø, through (true / false / null = unknown), axis (into the material when decided),
    length, count and the entry positions (at most :data:`MAX_POSITIONS`; ``count`` is the full count)."""

    model_config = ConfigDict(extra="forbid")
    diameter: float
    through: bool | None
    axis: list[float]
    length: float
    count: int
    positions: list[list[float]]


class FactOutline(BaseModel):
    """One non-circular inner outline of a horizontal planar face: the face's Z and the XY box ``[x0, y0, x1, y1]``."""

    model_config = ConfigDict(extra="forbid")
    z: float
    bbox: list[float]


class FactFace(BaseModel):
    """One planar face: outward unit normal, plane offset ``d = n . p``, area, and the extent of its bounding box."""

    model_config = ConfigDict(extra="forbid")
    normal: list[float]
    offset: float
    area: float
    min: list[float]
    max: list[float]


class BaseFacts(BaseModel):
    """What the server measured on a base. ``measured``: :func:`measure` ran (an imported base); with ``error`` set
    nothing else of the measurement is. ``*_total`` is how many were found, the list holds at most its cap."""

    model_config = ConfigDict(extra="forbid")
    version: str = VERSION
    measured: bool = False
    error: str | None = None
    holes: list[FactHole] = Field(default_factory=list)
    holes_total: int = 0
    outlines: list[FactOutline] = Field(default_factory=list)
    outlines_total: int = 0
    faces: list[FactFace] = Field(default_factory=list)
    faces_total: int = 0
    datums: list[str] = Field(default_factory=list)
    datums_total: int = 0


# --- rounding (deterministic on both benchmark paths) -------------------------------------------------------------------

def _mm(x: float) -> float:
    """A length or a position: 0.001 mm; ``-0.0`` is ``0.0``."""
    return round(float(x), 3) + 0.0


def _area(x: float) -> float:
    return round(float(x), 1) + 0.0


def _unit(x: float) -> float:
    """A normal or axis component: values within 1e-9 of 0 or ±1 snapped, then 0.0001."""
    x = float(x)
    for target in (0.0, 1.0, -1.0):
        if abs(x - target) < 1e-9:
            x = target
    return round(x, 4) + 0.0


def _vec(xs: Iterable[float], f: Any) -> list[float]:
    return [f(x) for x in xs]


# --- measurement -------------------------------------------------------------------------------------------------------

def _holes(shape: Any) -> tuple[list[FactHole], int]:
    from .occ.features import detect_holes

    found = detect_holes(shape)
    out = [FactHole(diameter=_mm(h.diameter), through=h.through, axis=_vec(h.axis, _unit), length=_mm(h.length),
                    count=int(h.count), positions=[_vec(p, _mm) for p in h.positions[:MAX_POSITIONS]])
           for h in found[:MAX_HOLE_GROUPS]]
    return out, len(found)


def _outlines(step_bytes: bytes) -> tuple[list[FactOutline], int]:
    from .conformance import survey_features

    survey = survey_features(step_bytes)
    if survey.error is not None:
        raise _Unreadable(survey.error)
    out = [FactOutline(z=_mm(o.z), bbox=_vec(o.bbox, _mm)) for o in survey.outlines[:MAX_OUTLINES]]
    return out, len(survey.outlines)


def is_feature_face(normal: Sequence[float], point: Sequence[float], inner_wires: int, lo: Sequence[float],
                    hi: Sequence[float]) -> bool:
    """A face some feature opens in or bounds: it has an inner wire (a hole or an outline opens in it), or its plane is not a
    plane of the solid's bounding box (its normal is not axis-aligned, or it lies more than :data:`BBOX_PLANE_TOL` from the
    box's extreme on its axis): pocket floors, steps, inner walls."""
    if inner_wires > 0:
        return True
    axis = max(range(3), key=lambda i: abs(normal[i]))
    if abs(abs(normal[axis]) - 1.0) > 1e-6:
        return True
    extreme = hi[axis] if normal[axis] > 0 else lo[axis]
    return abs(point[axis] - extreme) > BBOX_PLANE_TOL


def _faces(step_bytes: bytes) -> tuple[list[FactFace], int]:
    from .conformance import PlanarFacesError, planar_faces

    try:
        lo, hi, found = planar_faces(step_bytes)
    except PlanarFacesError as exc:
        raise _Unreadable(str(exc)) from exc
    rows = []
    for normal, point, area, flo, fhi, inner in found:
        n = _vec(normal, _unit)
        offset = _mm(sum(a * b for a, b in zip(normal, point)))
        face = FactFace(normal=n, offset=offset, area=_area(area), min=_vec(flo, _mm), max=_vec(fhi, _mm))
        feature = is_feature_face(normal, point, inner, lo, hi)
        rows.append((0 if feature else 1, -face.area, tuple(face.normal), face.offset, tuple(face.min), face))
    rows.sort(key=lambda r: r[:5])
    return [r[5] for r in rows[:MAX_FACES]], len(rows)


class _Unreadable(Exception):
    """The STEP bytes do not load as one solid."""


def measure(step_bytes: bytes, *, faces: int | None = None) -> BaseFacts:
    """The measured facts of the solid in ``step_bytes`` (module doc). ``faces``: the base's face count from its metrics;
    above :data:`FACE_LIMIT` nothing is loaded (``too_many_faces``). Kernel work: the caller holds ``KERNEL_LOCK``.
    Never raises: a failure is ``error`` (``step_unreadable``, ``measure_failed``; the latter logged once on
    ``partroute.base_facts`` with the exception type only, never the bytes)."""
    if faces is not None and faces > FACE_LIMIT:
        return BaseFacts(measured=True, error="too_many_faces")
    try:
        from .occ.io import StepImportError, import_step_solid

        try:
            shape, _solids = import_step_solid(step_bytes)
        except StepImportError as exc:
            raise _Unreadable(type(exc).__name__) from exc
        holes, holes_total = _holes(shape)
        outlines, outlines_total = _outlines(step_bytes)
        face_list, faces_total = _faces(step_bytes)
    except _Unreadable:
        return BaseFacts(measured=True, error="step_unreadable")
    except Exception as exc:  # noqa: BLE001 - a measurement never fails the request
        log.warning("base facts not measured: %s", type(exc).__name__)
        return BaseFacts(measured=True, error="measure_failed")
    return BaseFacts(measured=True, holes=holes, holes_total=holes_total, outlines=outlines, outlines_total=outlines_total,
                     faces=face_list, faces_total=faces_total)


def datum_names(spec: Any) -> list[str]:
    """The plane datums the ops of ``spec`` define (``datums.op_datums``, op order, ``origin`` left out); pure Python."""
    from .datums import op_datums

    return [name for name, d in op_datums(spec).items() if d.kind == "plane" and name != "origin"]


def with_datums(facts: BaseFacts, names: Sequence[str]) -> BaseFacts:
    """``facts`` with the datum names (at most :data:`MAX_DATUMS`, ``datums_total`` the full count)."""
    return facts.model_copy(update={"datums": list(names[:MAX_DATUMS]), "datums_total": len(names)})


def has_measurement(facts: BaseFacts | None) -> bool:
    """A measurement without error (the citable ``F-00`` numbers of ``ai.modeling_agent.geometry_values``)."""
    return facts is not None and facts.measured and facts.error is None


__all__ = ["VERSION", "FactHole", "FactOutline", "FactFace", "BaseFacts", "measure", "datum_names", "with_datums",
           "has_measurement", "is_feature_face", "ERRORS", "FACE_LIMIT"]
