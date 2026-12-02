"""Closed diagnostic records for an already rejected sketch, never geometry or source authority."""
from __future__ import annotations

import json
import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictInt, model_validator

SKETCH_PREFLIGHT_CODE = "sketch_loop_interference"
MAX_DIAGNOSTIC_EDGES = 8192
MAX_DIAGNOSTIC_BYTES = 8192
UV = tuple[FiniteFloat, FiniteFloat]
DIAGNOSTIC_LOOP_BASIS = "resolved loop after existing closing and snap rules; diagnostic float zeros canonicalized"


def diagnostic_float_zeros(value: Any) -> Any:
    """Producer-only JSONB-stable zeros; never normalize a received record or candidate geometry."""
    if isinstance(value, float) and value == 0.0:
        return 0.0
    if isinstance(value, dict):
        return {key: diagnostic_float_zeros(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(diagnostic_float_zeros(item) for item in value)
    return value


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SketchDiagnosticEdge(_Record):
    segment_index: Annotated[StrictInt, Field(ge=1, le=257)]
    input_segment_index: Annotated[StrictInt, Field(ge=1, le=256)] | None
    segment_kind: Literal["line", "arc", "bezier", "bspline"]
    flattened_edge_index: Annotated[StrictInt, Field(ge=0, lt=MAX_DIAGNOSTIC_EDGES)]
    parameter_interval: tuple[FiniteFloat, FiniteFloat]
    chord: tuple[UV, UV]

    @model_validator(mode="after")
    def ordered(self) -> "SketchDiagnosticEdge":
        if self.parameter_interval[0] >= self.parameter_interval[1]:
            raise ValueError("source parameter interval must increase")
        return self


class SketchInterferenceWitness(_Record):
    event: Literal["proper_crossing", "near_contact"]
    edges: tuple[SketchDiagnosticEdge, SketchDiagnosticEdge]
    closest_chord_points: tuple[UV, UV]
    chord_distance_mm: Annotated[FiniteFloat, Field(ge=0)]
    shorter_path_gap_mm: Annotated[FiniteFloat, Field(ge=0)] | None


class SketchPreflightDiagnostic(_Record):
    schema_: Literal["sketch-preflight-failure/1"] = Field(default="sketch-preflight-failure/1", alias="schema")
    authority: Literal["candidate validity diagnosis only; not source facts, corrected geometry or acceptance"] = (
        "candidate validity diagnosis only; not source facts, corrected geometry or acceptance")
    status: Literal["measured", "unavailable"]
    method: Literal["existing_flattening_sweep_first_rejecting_pair"] = "existing_flattening_sweep_first_rejecting_pair"
    loop: Annotated[str, Field(min_length=1, max_length=80)]
    index_and_hash_basis: Literal["resolved loop after existing closing and snap rules; diagnostic float zeros canonicalized"] = DIAGNOSTIC_LOOP_BASIS
    loop_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None
    input_segment_count: Annotated[StrictInt, Field(ge=1, le=256)]
    segment_count: Annotated[StrictInt, Field(ge=1, le=257)]
    implicit_closing_segment: Annotated[StrictInt, Field(ge=2, le=257)] | None
    flattened_edge_count: Annotated[StrictInt, Field(ge=0)]
    flattening_epsilon_mm: Annotated[FiniteFloat, Field(gt=0)]
    distance_guard_mm: Annotated[FiniteFloat, Field(ge=0)]
    path_exclusion_mm: Annotated[FiniteFloat, Field(gt=0)] | None
    witness: SketchInterferenceWitness | None
    unavailable_reason: Literal["record_limit", "measurement_failed", "no_corresponding_hit"] | None
    later_pairs_evaluated: Literal[False] = False
    max_flattened_edges: Literal[8192] = MAX_DIAGNOSTIC_EDGES
    max_bytes: Literal[8192] = MAX_DIAGNOSTIC_BYTES

    @model_validator(mode="after")
    def consistent(self) -> "SketchPreflightDiagnostic":
        if self.status == "unavailable":
            if self.witness is not None or self.unavailable_reason is None:
                raise ValueError("unavailable diagnosis cannot contain a measured witness")
            return self
        if self.witness is None or self.unavailable_reason is not None:
            raise ValueError("measured diagnosis needs its complete first witness")
        if self.loop_sha256 is None or self.segment_count not in {self.input_segment_count, self.input_segment_count + 1}:
            raise ValueError("measured diagnosis needs its resolved loop identity")
        if self.implicit_closing_segment != (self.segment_count if self.segment_count > self.input_segment_count else None):
            raise ValueError("implicit closing segment must identify the server-added closer")
        if self.flattened_edge_count > MAX_DIAGNOSTIC_EDGES:
            raise ValueError("measured diagnosis exceeds the edge limit")
        witness = self.witness
        if any(e.segment_index > self.segment_count or e.flattened_edge_index >= self.flattened_edge_count
               for e in witness.edges):
            raise ValueError("witness indices must belong to the measured loop")
        if any(e.input_segment_index != (e.segment_index if e.segment_index <= self.input_segment_count else None)
               for e in witness.edges):
            raise ValueError("resolved segment indices must distinguish the implicit closing segment")
        if witness.edges[0].flattened_edge_index == witness.edges[1].flattened_edge_index:
            raise ValueError("a witness needs distinct flattened edges")
        if witness.event == "near_contact":
            if (self.distance_guard_mm <= 0 or witness.chord_distance_mm > self.distance_guard_mm
                    or self.path_exclusion_mm is None or witness.shorter_path_gap_mm is None
                    or witness.shorter_path_gap_mm < self.path_exclusion_mm):
                raise ValueError("near contact must satisfy the unchanged distance and path guards")
        if not math.isclose(math.dist(*witness.closest_chord_points), witness.chord_distance_mm,
                            rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError("witness points must explain the reported chord distance")
        return self


def validate_sketch_diagnostic(value: object) -> dict:
    """Strict server-error context boundary; JSON conversion must not turn NaN into null."""
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_DIAGNOSTIC_BYTES:
        raise ValueError("sketch preflight diagnosis exceeds its byte limit")
    record = SketchPreflightDiagnostic.model_validate_json(encoded)
    return record.model_dump(mode="python", by_alias=True)
