"""The ``native-fillet-fault/1`` packet: read-only localization from the ``BRepFilletAPI_MakeFillet`` of one failed
fillet call (its faulty contours, their edges and the faulty vertices, mapped onto the input's own edges: positions in
:func:`app.cad.occ.topo.edges`), and its size bound.

No builder is constructed or executed here: the worker reads its failed builder and the API turns that report into
the packet (:func:`app.cad.edge_diagnostics.native_fault_from_report`). Topology indices refer to this input only; a
faulty contour is a group, not a verdict that each of its edges is defective.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Index = Annotated[int, Field(ge=0, le=1_000_000)]
Rank = Annotated[int, Field(ge=1, le=500)]
Point = Annotated[list[Annotated[float, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]],
                  Field(min_length=3, max_length=3)]
Reason = Literal["builder_unavailable", "query_unavailable", "topology_unavailable", "record_limit"]
Stripe = Literal["ChFiDS_Ok", "ChFiDS_StartsolFailure", "ChFiDS_TwistedSurface",
                 "ChFiDS_WalkingFailure", "ChFiDS_Error"]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _EdgeRef(_Closed):
    body_edge_index: Index | None
    selection_rank: Rank | None

    @model_validator(mode="after")
    def _mapped(self) -> _EdgeRef:
        if self.body_edge_index is None and self.selection_rank is not None:
            raise ValueError("an unmapped native edge has no input selection rank")
        return self


class _Contour(_Closed):
    contour_index: Annotated[int, Field(ge=1, le=1_000_000)]
    stripe_status: Stripe | None
    edge_count: Index
    omitted_edge_count: Index
    edges: list[_EdgeRef] = Field(max_length=12)

    @model_validator(mode="after")
    def _counts(self) -> _Contour:
        if self.edge_count != len(self.edges) + self.omitted_edge_count:
            raise ValueError("inconsistent native contour edge counts")
        return self


class _FaultEdge(_Closed):
    body_edge_index: Index
    selection_rank: Rank | None
    curve_kind: Annotated[str, Field(max_length=80)]
    start: Point
    end: Point


class _FaultVertex(_Closed):
    point: Point
    input_vertex_matched: bool
    incident_body_edge_indices: list[Index] = Field(max_length=8)
    incident_edges_truncated: bool

    @model_validator(mode="after")
    def _mapped(self) -> _FaultVertex:
        if (len(set(self.incident_body_edge_indices)) != len(self.incident_body_edge_indices)
                or (not self.input_vertex_matched and (self.incident_body_edge_indices or self.incident_edges_truncated))
                or (self.input_vertex_matched and not self.incident_body_edge_indices)):
            raise ValueError("inconsistent native vertex input mapping")
        return self


class NativeFilletFault(_Closed):
    schema_name: Literal["native-fillet-fault/1"] = Field(default="native-fillet-fault/1", alias="schema")
    capture_method: Literal["exact_bound_method_exception_frame"] = "exact_bound_method_exception_frame"
    status: Literal["measured", "partial", "unavailable"]
    reason: Reason | None
    exception_type: Annotated[str, Field(max_length=80)] | None = None
    is_done: bool | None = None
    has_result: bool | None = None
    input_edge_count: Index | None = None
    contour_count: Index | None = None
    faulty_contour_count: Index | None = None
    faulty_vertex_count: Index | None = None
    omitted_contour_count: Index = 0
    omitted_vertex_count: Index = 0
    omitted_fault_edge_geometry_count: Index = 0
    contours: list[_Contour] = Field(default_factory=list, max_length=4)
    fault_edges: list[_FaultEdge] = Field(default_factory=list, max_length=4)
    vertices: list[_FaultVertex] = Field(default_factory=list, max_length=4)
    coordinate_basis: Literal["failed builder input topology observed after failure"] = (
        "failed builder input topology observed after failure")
    authority: Literal["native group and vertex localization; membership does not prove each edge defective; not source facts or acceptance"] = (
        "native group and vertex localization; membership does not prove each edge defective; not source facts or acceptance")

    @model_validator(mode="after")
    def _consistent(self) -> NativeFilletFault:
        if ((self.status == "measured") != (self.reason is None)
                or (self.status == "unavailable" and (self.contours or self.fault_edges or self.vertices))):
            raise ValueError("inconsistent native diagnostic status")
        if self.status == "measured" and (any(value is None for value in (self.is_done, self.has_result,
                self.input_edge_count, self.contour_count, self.faulty_contour_count, self.faulty_vertex_count))
                or self.omitted_contour_count or self.omitted_vertex_count or self.omitted_fault_edge_geometry_count
                or any(c.omitted_edge_count or c.stripe_status is None
                       or any(e.body_edge_index is None for e in c.edges) for c in self.contours)
                or any(v.incident_edges_truncated or not v.input_vertex_matched for v in self.vertices)):
            raise ValueError("complete native localization cannot hide unknown or omitted observations")
        if (self.contour_count is not None and self.faulty_contour_count is not None
                and self.faulty_contour_count > self.contour_count):
            raise ValueError("faulty contour count exceeds builder contours")
        if self.faulty_contour_count is not None and self.faulty_contour_count != len(self.contours) + self.omitted_contour_count:
            raise ValueError("inconsistent faulty contour counts")
        if self.faulty_vertex_count is not None and self.faulty_vertex_count != len(self.vertices) + self.omitted_vertex_count:
            raise ValueError("inconsistent faulty vertex counts")
        if len({c.contour_index for c in self.contours}) != len(self.contours) or sum(len(c.edges) for c in self.contours) > 12:
            raise ValueError("duplicate or excessive native contour references")
        if self.contour_count is not None and any(c.contour_index > self.contour_count for c in self.contours):
            raise ValueError("native contour outside builder")
        refs: dict[int, int | None] = {}
        ranked: dict[int, int] = {}
        for contour in self.contours:
            for edge in contour.edges:
                if edge.body_edge_index is not None:
                    if edge.body_edge_index in refs and refs[edge.body_edge_index] != edge.selection_rank:
                        raise ValueError("inconsistent input selection mapping")
                    refs[edge.body_edge_index] = edge.selection_rank
                    if edge.selection_rank is not None:
                        if edge.selection_rank in ranked and ranked[edge.selection_rank] != edge.body_edge_index:
                            raise ValueError("one input selection rank cannot name different edges")
                        ranked[edge.selection_rank] = edge.body_edge_index
        if len({e.body_edge_index for e in self.fault_edges}) != len(self.fault_edges):
            raise ValueError("duplicate native fault edge geometry")
        if any(e.body_edge_index not in refs or refs[e.body_edge_index] != e.selection_rank for e in self.fault_edges):
            raise ValueError("fault edge geometry must belong to a reported native contour")
        if self.omitted_fault_edge_geometry_count != len(refs) - len(self.fault_edges):
            raise ValueError("inconsistent native fault edge geometry omissions")
        indices = [*refs, *(i for v in self.vertices for i in v.incident_body_edge_indices)]
        if indices and (self.input_edge_count is None or any(i >= self.input_edge_count for i in indices)):
            raise ValueError("native edge outside input")
        return self


def _unavailable(reason: Reason, exc: Exception | None = None) -> dict[str, Any]:
    return NativeFilletFault(status="unavailable", reason=reason,
        exception_type=type(exc).__name__[:80] if exc else None).model_dump(mode="json", by_alias=True)


def _bounded(data: dict[str, Any]) -> dict[str, Any]:
    """Bound localization itself before sharing the existing whole-packet cap."""
    def omissions() -> None:
        refs = {e["body_edge_index"] for c in data["contours"] for e in c["edges"] if e["body_edge_index"] is not None}
        data["omitted_fault_edge_geometry_count"] = len(refs) - len(data["fault_edges"])
        if data["omitted_fault_edge_geometry_count"] and data["status"] == "measured":
            data.update(status="partial", reason="record_limit")

    omissions()
    while len(json.dumps(data, allow_nan=False, separators=(",", ":")).encode()) > 3_200:
        if data["fault_edges"]:
            data["fault_edges"].pop()
        elif data["vertices"]:
            data["vertices"].pop()
            data["omitted_vertex_count"] += 1
        elif data["contours"]:
            data["contours"].pop()
            data["omitted_contour_count"] += 1
        else:
            return _unavailable("record_limit")
        data.update(status="partial", reason="record_limit")
        omissions()
    try:
        return NativeFilletFault.model_validate(data).model_dump(mode="json", by_alias=True)
    except (ValueError, TypeError) as exc:
        return _unavailable("query_unavailable", exc)
