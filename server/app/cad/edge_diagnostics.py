"""Bounded observations of an edge operation's actual input; never a repair or source fact.

Indices only identify topology in this input snapshot. Sampling does not certify global continuity.
Geometry imports stay local so the closed transport contract can be checked without loading OCCT.
"""
from __future__ import annotations

import math
import hashlib
import json
import time
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .native_fillet_faults import NativeFilletFault

Number = Annotated[float, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]
Nonnegative = Annotated[float, Field(allow_inf_nan=False, ge=0, le=1e15)]
Vector = Annotated[list[Number], Field(min_length=3, max_length=3)]
Index = Annotated[int, Field(ge=0, le=1000000)]
Short = Annotated[str, Field(max_length=80)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Bounds(_Closed):
    min: Vector
    max: Vector
    method: Literal["conservative_BRep_bounds"] = "conservative_BRep_bounds"

    @model_validator(mode="after")
    def _ordered(self) -> _Bounds:
        if any(a > b for a, b in zip(self.min, self.max)):
            raise ValueError("reversed bounds")
        return self


class _Selector(_Closed):
    group: Literal["all", "vertical", "top", "bottom", "top_outer", "bottom_outer"]
    near: Vector | None
    max_count: Annotated[int, Field(ge=1, le=500)] | None


class _Parameter(_Closed):
    name: Literal["radius", "distance"]
    value: Annotated[float, Field(gt=0, le=12000, allow_inf_nan=False)]


class _Input(_Closed):
    faces: Index
    edges: Index
    solids: Index
    bbox: _Bounds | None = None


class _Face(_Closed):
    index: Index
    surface_kind: Short
    origin_op_id: Short | None = None
    source_group: Index | None = None
    sub_label: Short | None = None


class _Sample(_Closed):
    fraction: Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]
    status: Literal["measured", "not_evaluated"]
    point: Vector | None = None
    normals: list[Vector] = Field(default_factory=list, max_length=2)
    normal_angle_deg: Annotated[float, Field(ge=0, le=180, allow_inf_nan=False)] | None = None
    gap_mm: Nonnegative | None = None
    reason: Literal["not_two_distinct_faces", "singular_or_missing_pcurve", "diagnostic_budget"] | None = None

    @model_validator(mode="after")
    def _measurement(self) -> _Sample:
        if self.status == "measured" and (self.point is None or len(self.normals) != 2
                or self.normal_angle_deg is None or self.gap_mm is None or self.reason is not None):
            raise ValueError("incomplete normal measurement")
        if self.status == "not_evaluated" and (self.point is not None or self.normals or self.gap_mm is not None
                or self.normal_angle_deg is not None or self.reason is None):
            raise ValueError("unevaluated sample must retain its reason")
        return self


class _Edge(_Closed):
    index: Index
    rank: Annotated[int, Field(ge=1, le=500)] | None = None
    curve_kind: Short
    start: Vector
    end: Vector
    center: Vector
    length_mm: Nonnegative
    bbox: _Bounds | None = None
    face_indices: list[Index] = Field(max_length=16)
    adjacency: Literal["periodic_seam", "single_face_boundary", "two_face_join", "nonmanifold", "no_faces"]
    near_distance_mm: Nonnegative | None = None
    near_sort_key: Annotated[list[Number], Field(min_length=4, max_length=4)] | None = None
    endpoint_distance_mm: Nonnegative | None = None
    shares_selected_vertex: bool | None = None
    same_parameter: bool | None = None
    native_continuity: Short | None = None
    samples: list[_Sample] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def _adjacency(self) -> _Edge:
        count = len(self.face_indices)
        expected = {"no_faces": 0, "single_face_boundary": 1, "two_face_join": 2}
        if len(set(self.face_indices)) != count or (self.adjacency in expected and count != expected[self.adjacency]):
            raise ValueError("inconsistent edge-face adjacency")
        if (self.adjacency == "nonmanifold" and count < 3) or (self.adjacency == "periodic_seam" and count == 0):
            raise ValueError("inconsistent edge-face adjacency")
        return self


class _BuiltFrame(_Closed):
    spec_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    pre_operation_spec_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    op_id: Short
    last_committed_op_id: Short | None
    offset: Annotated[int, Field(gt=0, le=1000000)]


class EdgeOperationFailure(_Closed):
    schema_name: Literal["edge-op-failure/1"] = Field(default="edge-op-failure/1", alias="schema")
    phase: Literal["selection", "native_operation", "result_validation"]
    op_id: Short
    op_type: Literal["fillet", "chamfer"]
    parameter: _Parameter
    selector: _Selector
    last_committed_op_id: Short | None
    pre_operation_spec_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    built_frame: _BuiltFrame | None = None
    prefix_scope: Literal["normalized spec before failed op; full spec binding also required"] = (
        "normalized spec before failed op; full spec binding also required")
    pre_operation: _Input | None = None
    selected_count: Annotated[int, Field(ge=0, le=1000000)]
    omitted_selected_count: Annotated[int, Field(ge=0, le=1000000)]
    selected_edges: list[_Edge] = Field(default_factory=list, max_length=4)
    adjacent_faces: list[_Face] = Field(default_factory=list, max_length=16)
    neighborhood: list[_Edge] = Field(default_factory=list, max_length=4)
    neighborhood_scanned_edges: Annotated[int, Field(ge=0, le=96)] = 0
    neighborhood_scan_complete: bool = False
    diagnostic_status: Literal["measured", "partial", "not_evaluated"]
    reason: Literal["diagnostic_budget", "diagnostic_exception", "record_limit", "measurement_unavailable"] | None = None
    exception_type: Short | None = None
    native_fault: NativeFilletFault | None = Field(default=None, exclude_if=lambda value: value is None)
    authority: Literal["server pre-operation observations; not source facts, persistent selectors or acceptance"] = (
        "server pre-operation observations; not source facts, persistent selectors or acceptance")

    @model_validator(mode="after")
    def _indices(self) -> EdgeOperationFailure:
        faces = [f.index for f in self.adjacent_faces]
        selected = [e.index for e in self.selected_edges]
        neighbors = [e.index for e in self.neighborhood]
        if len(set(faces)) != len(faces) or len(set(selected)) != len(selected) or len(set(neighbors)) != len(neighbors):
            raise ValueError("duplicate topology index")
        if set(selected) & set(neighbors) or self.selected_count != len(selected) + self.omitted_selected_count:
            raise ValueError("inconsistent selection counts")
        if any(set(e.face_indices) - set(faces) for e in [*self.selected_edges, *self.neighborhood]):
            raise ValueError("unknown adjacent face index")
        if [e.rank for e in self.selected_edges] != list(range(1, len(selected) + 1)) or any(e.rank is not None for e in self.neighborhood):
            raise ValueError("inconsistent selected-edge ranks")
        if self.pre_operation is not None and (any(i >= self.pre_operation.faces for i in faces)
                or any(i >= self.pre_operation.edges for i in selected + neighbors)):
            raise ValueError("topology index outside input")
        if self.native_fault is not None:
            fault = self.native_fault
            if self.op_type != "fillet" or self.phase != "native_operation":
                raise ValueError("native fillet localization belongs only to its failing native call")
            if (self.pre_operation is not None and fault.input_edge_count is not None
                    and fault.input_edge_count != self.pre_operation.edges):
                raise ValueError("native topology count differs from input snapshot")
            recorded_ranks = {edge.rank: edge.index for edge in self.selected_edges}
            recorded_indices = {edge.index: edge.rank for edge in self.selected_edges}
            for contour in fault.contours:
                for edge in contour.edges:
                    if edge.selection_rank is not None and (edge.selection_rank > self.selected_count
                            or (edge.selection_rank in recorded_ranks and recorded_ranks[edge.selection_rank] != edge.body_edge_index)):
                        raise ValueError("native selected-edge rank differs from the original input selection")
                    if edge.body_edge_index in recorded_indices and recorded_indices[edge.body_edge_index] != edge.selection_rank:
                        raise ValueError("native input edge cannot change its original selection rank")
        return self


def shifted_spec_ids(spec: Any, offset: int) -> Any:
    """One exact ID transformation shared by saved construction and its diagnostic identity checks."""
    from .ops import ModelSpec, remap_refs
    mapping = {op.id: f"F-{int(op.id[2:]) + offset:02d}" for op in spec.ops}
    data = spec.model_dump(mode="json")
    for op in data["ops"]:
        op["id"] = mapping[op["id"]]
        remap_refs(op, mapping)
    return ModelSpec.model_validate(data)


def _spec_sha256(spec: Any) -> str:
    from .ops import canonical_json, spec_dump
    return hashlib.sha256(canonical_json(spec_dump(spec)).encode("utf-8")).hexdigest()


def edge_failure_matches_spec(parsed: EdgeOperationFailure, spec: Any, op_id: str, code: str) -> bool:
    """Recompute bindings from the supplied normalized spec, never infer an offset from an error ID."""
    op = next((op for op in spec.ops if op.id == op_id), None)
    if (op is None or parsed.op_id != op.id or parsed.op_type != op.type
            or parsed.parameter.name != ("radius" if op.type == "fillet" else "distance")
            or parsed.parameter.value != getattr(op, parsed.parameter.name, None)
            or parsed.selector.model_dump(mode="json") != op.edges.model_dump(mode="json")
            or parsed.pre_operation_spec_sha256 != pre_operation_spec_sha256(spec, op.id)
            or (parsed.phase == "selection" and (code != "no_edges_selected" or parsed.selected_count != 0))
            or (parsed.phase != "selection" and (code != f"{op.type}_failed" or parsed.selected_count == 0))):
        return False
    prior = {item.id for item in spec.ops[:next(i for i, item in enumerate(spec.ops) if item.id == op_id)]}
    allowed = prior | ({"F-00"} if spec.base is not None else set()) | {None}
    if parsed.last_committed_op_id not in allowed or any(face.origin_op_id not in allowed for face in parsed.adjacent_faces):
        return False
    if parsed.built_frame is not None:
        frame = parsed.built_frame
        built = shifted_spec_ids(spec, frame.offset)
        mapping = {a.id: b.id for a, b in zip(spec.ops, built.ops)} | {"F-00": "F-00", None: None}
        if (frame.spec_sha256 != _spec_sha256(built) or frame.op_id != mapping[op.id]
                or frame.pre_operation_spec_sha256 != pre_operation_spec_sha256(built, mapping[op.id])
                or frame.last_committed_op_id != mapping[parsed.last_committed_op_id]):
            return False
    return True


def edge_failure_in_ai_frame(details: dict[str, Any], ai_spec: Any, built_spec: Any, offset: int,
                             error_op_id: str, code: str) -> dict[str, Any] | None:
    """Validate the actual built packet first, then apply the server's exact bijection to diagnostic IDs only."""
    try:
        raw = EdgeOperationFailure.model_validate(details)
        if (raw.built_frame is not None or offset <= 0 or _spec_sha256(shifted_spec_ids(ai_spec, offset)) != _spec_sha256(built_spec)
                or not edge_failure_matches_spec(raw, built_spec, error_op_id, code)):
            return None
        inverse = {b.id: a.id for a, b in zip(ai_spec.ops, built_spec.ops)} | {"F-00": "F-00", None: None}
        packet = raw.model_dump(mode="json", by_alias=True)
        packet["built_frame"] = {"spec_sha256": _spec_sha256(built_spec),
            "pre_operation_spec_sha256": raw.pre_operation_spec_sha256, "op_id": raw.op_id,
            "last_committed_op_id": raw.last_committed_op_id, "offset": offset}
        packet["op_id"] = inverse[raw.op_id]
        packet["last_committed_op_id"] = inverse[raw.last_committed_op_id]
        for face in packet["adjacent_faces"]:
            face["origin_op_id"] = inverse[face["origin_op_id"]]
        packet["pre_operation_spec_sha256"] = pre_operation_spec_sha256(ai_spec, packet["op_id"])
        rebound = EdgeOperationFailure.model_validate(packet)
        return packet if edge_failure_matches_spec(rebound, ai_spec, packet["op_id"], code) else None
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def pre_operation_spec_sha256(spec: Any, op_id: str) -> str:
    """An operation-prefix identity, not BRep bytes; later transforms still require the full spec binding."""
    from .ops import canonical_json, spec_dump
    index = next(i for i, op in enumerate(spec.ops) if op.id == op_id)
    prefix = spec.model_copy(update={"ops": spec.ops[:index]})
    return hashlib.sha256(canonical_json(spec_dump(prefix)).encode("utf-8")).hexdigest()


def attach_native_fillet_fault(snapshot: dict[str, Any], fault: dict[str, Any]) -> dict[str, Any]:
    """Add same-attempt localization within the old bounded transport envelope.

    Original selected ranks retain their meaning.  Native contour links have a
    separate actual selection_rank and never become persistent selectors.
    """
    packet = EdgeOperationFailure.model_validate({**snapshot, "native_fault": fault}).model_dump(mode="json", by_alias=True)
    while len(json.dumps(packet, allow_nan=False, separators=(",", ":")).encode()) > 10_800:
        native = packet["native_fault"]
        if packet["neighborhood"]:
            packet["neighborhood"].pop()
            kept = {i for edge in packet["selected_edges"] + packet["neighborhood"] for i in edge["face_indices"]}
            packet["adjacent_faces"] = [face for face in packet["adjacent_faces"] if face["index"] in kept]
        elif native["fault_edges"]:
            native["fault_edges"].pop()
            native["omitted_fault_edge_geometry_count"] += 1
            native.update(status="partial", reason="record_limit")
        elif native["vertices"]:
            native["vertices"].pop()
            native["omitted_vertex_count"] += 1
            native.update(status="partial", reason="record_limit")
        elif native["contours"]:
            native["contours"].pop()
            native["omitted_contour_count"] += 1
            native["omitted_fault_edge_geometry_count"] = len({e["body_edge_index"] for c in native["contours"]
                for e in c["edges"] if e["body_edge_index"] is not None})
            native.update(status="partial", reason="record_limit")
        elif packet["selected_edges"]:
            packet["selected_edges"].pop()
            packet["omitted_selected_count"] += 1
            kept = {i for edge in packet["selected_edges"] for i in edge["face_indices"]}
            packet["adjacent_faces"] = [face for face in packet["adjacent_faces"] if face["index"] in kept]
        else:
            raise ValueError("bounded native fault packet has no removable observations")
        packet.update(diagnostic_status="partial", reason="record_limit")
    return EdgeOperationFailure.model_validate(packet).model_dump(mode="json", by_alias=True)


def edge_operation_snapshot(shape: Any, edges: list[Any], op: Any, last_committed_op_id: str | None,
                            prefix_sha256: str,
                            labels: dict[Any, Any] | None = None, *, deadline: float | None = None) -> dict[str, Any]:
    """Capture before the native operation. A cooperative bound cannot preempt a single OCCT call."""
    deadline = time.monotonic() + 0.35 if deadline is None else deadline
    data: dict[str, Any] = {
        "schema": "edge-op-failure/1", "phase": "native_operation", "op_id": op.id, "op_type": op.type,
        "parameter": {"name": "radius" if op.type == "fillet" else "distance",
                      "value": float(op.radius if op.type == "fillet" else op.distance)},
        "selector": op.edges.model_dump(mode="json"), "last_committed_op_id": last_committed_op_id,
        "pre_operation_spec_sha256": prefix_sha256,
        "selected_count": len(edges), "omitted_selected_count": len(edges), "selected_edges": [],
        "adjacent_faces": [], "neighborhood": [], "neighborhood_scanned_edges": 0,
        "neighborhood_scan_complete": False, "diagnostic_status": "not_evaluated", "reason": None,
    }
    try:
        _capture(shape, edges, op, labels or {}, deadline, data)
    except Exception as exc:  # Observations must never mask the real operation's failure.
        data.update(diagnostic_status="partial" if data["selected_edges"] else "not_evaluated",
                    reason="diagnostic_exception", exception_type=type(exc).__name__[:80])
    data["omitted_selected_count"] = len(edges) - len(data["selected_edges"])
    try:
        packet = EdgeOperationFailure.model_validate(data).model_dump(mode="json", by_alias=True)
    except (ValueError, TypeError):
        # No partially malformed nested packet is promoted by the downstream transport allow-list.
        packet = EdgeOperationFailure.model_validate({**data, "pre_operation": None, "selected_edges": [],
            "omitted_selected_count": len(edges), "adjacent_faces": [], "neighborhood": [],
            "diagnostic_status": "not_evaluated", "reason": "diagnostic_exception"}).model_dump(mode="json", by_alias=True)
    # Bound records structurally rather than clipping serialized JSON or implying omitted topology was measured.
    while len(json.dumps(packet, allow_nan=False, separators=(",", ":")).encode()) > 10_800:
        if packet["neighborhood"]:
            packet["neighborhood"].pop()
        elif packet["selected_edges"]:
            packet["selected_edges"].pop()
            packet["omitted_selected_count"] += 1
        else:
            break
        kept = {i for edge in packet["selected_edges"] + packet["neighborhood"] for i in edge["face_indices"]}
        packet["adjacent_faces"] = [f for f in packet["adjacent_faces"] if f["index"] in kept]
        packet.update(diagnostic_status="partial", reason="record_limit")
    return packet


def _capture(shape: Any, selected: list[Any], op: Any, labels: dict[Any, Any], deadline: float,
             data: dict[str, Any]) -> None:
    """Fill ``data`` from the input ``shape`` and its ``selected`` edges (plain OCP shapes; indices are
    positions in :func:`app.cad.occ.topo.edges` / ``faces``, the ``mesh_json`` ids)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from .occ import props, topo
    from .occ.vec import vec as p3

    def live() -> bool:
        return time.monotonic() < deadline

    def vec(p: Any) -> list[float]:
        values = [float(c) for c in p3(p)]
        if not all(math.isfinite(v) for v in values):
            raise ValueError("nonfinite observation")
        return [round(v, 8) + 0.0 for v in values]

    shape, selected = topo.shape_of(shape), [topo.shape_of(e) for e in selected]
    all_edges, all_faces = topo.edges(shape), topo.faces(shape)
    edge_indices = {topo.key(e): i for i, e in enumerate(all_edges)}
    face_indices = {topo.key(f): i for i, f in enumerate(all_faces)}
    data["pre_operation"] = {"faces": len(all_faces), "edges": len(all_edges), "solids": len(topo.solids(shape)),
                             "bbox": _bounds(shape)}
    if len(all_faces) > 1024 or len(all_edges) > 4096:
        data.update(reason="record_limit")
        return
    if not live():
        data.update(reason="diagnostic_budget")
        return
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    known_faces: dict[int, dict[str, Any]] = {}

    def incident(edge: Any) -> tuple[list[Any], list[int]]:
        faces = [TopoDS.Face(f) for f in emap.FindFromKey(edge)]
        unique = {topo.key(f): f for f in faces}
        ids = [face_indices[k] for k in unique]
        for key, face in unique.items():
            i = face_indices[key]
            if i not in known_faces:
                if len(known_faces) >= 16:
                    raise ValueError("face record limit")
                origin, source, sub = labels.get(key, (None, None, None))
                known_faces[i] = {"index": i, "surface_kind": topo.geom_name(face),
                                  "origin_op_id": origin, "source_group": source, "sub_label": sub}
        data["adjacent_faces"] = list(known_faces.values())
        return list(unique.values()), ids

    def record(edge: Any, rank: int | None = None) -> dict[str, Any]:
        faces, ids = incident(edge)
        periodic = any(BRep_Tool.IsClosed_s(edge, f) for f in faces)
        row: dict[str, Any] = {"index": edge_indices[topo.key(edge)], "rank": rank,
            "curve_kind": topo.geom_name(edge), "start": vec(topo.start_point(edge)), "end": vec(topo.end_point(edge)),
            "center": vec(topo.midpoint(edge)), "length_mm": round(float(props.length(edge)), 8), "bbox": _bounds(edge),
            "face_indices": ids, "adjacency": "periodic_seam" if periodic else "no_faces" if not faces else
                "single_face_boundary" if len(faces) == 1 else "two_face_join" if len(faces) == 2 else "nonmanifold",
            "samples": []}
        if rank is not None and op.edges.near is not None:
            distance, center = float(props.distance(edge, op.edges.near)), topo.midpoint(edge)
            row.update(near_distance_mm=round(distance, 8), near_sort_key=[round(v, 6) for v in
                       (distance, float(center[0]), float(center[1]), float(center[2]))])
        if rank is None:
            return row
        row["same_parameter"] = bool(BRep_Tool.SameParameter_s(edge))
        if len(faces) == 2:
            try:
                row["native_continuity"] = BRep_Tool.Continuity_s(edge, faces[0], faces[1]).name
            except Exception:
                pass
        curve = BRepAdaptor_Curve(edge)
        a, b = curve.FirstParameter(), curve.LastParameter()
        for fraction in (0.2, 0.5, 0.8):
            sample: dict[str, Any] = {"fraction": fraction, "status": "not_evaluated"}
            if not live():
                sample["reason"] = "diagnostic_budget"
            elif len(faces) != 2:
                sample["reason"] = "not_two_distinct_faces"
            else:
                try:
                    t = a + (b - a) * fraction
                    point, got = curve.Value(t), []
                    for face in faces:
                        uv = BRepAdaptor_Curve2d(edge, face).Value(t)
                        p, n = gp_Pnt(), gp_Vec()
                        BRepGProp_Face(face).Normal(uv.X(), uv.Y(), p, n)
                        if n.Magnitude() <= 1e-12:
                            raise ValueError("singular normal")
                        got.append((p, n.Normalized()))
                    angle = math.degrees(math.acos(max(-1.0, min(1.0, got[0][1].Dot(got[1][1])))))
                    sample.update(status="measured", point=vec(point), normals=[vec(n) for _, n in got],
                                  normal_angle_deg=round(angle, 6), gap_mm=round(max(point.Distance(p) for p, _ in got), 8))
                except Exception:
                    sample["reason"] = "singular_or_missing_pcurve"
            row["samples"].append(sample)
        return row

    for rank, edge in enumerate(selected[:4], 1):
        if not live():
            break
        data["selected_edges"].append(record(edge, rank))
    # End-point neighborhoods expose short adjacent edges/blend terminations, not only the selected edge's midpoint.
    # Scan order is explicit and bounded; a partial scan never claims globally nearest geometry.
    endpoint_vectors = list({tuple(float(v) for v in p): p for e in selected[:4]
                             for p in (topo.start_point(e), topo.end_point(e))}.values())
    selected_vertices = {topo.key(v) for e in selected[:4] for v in topo.vertices(e)}
    selected_keys = {topo.key(e) for e in selected}
    candidates = []
    for edge in all_edges[:96]:
        if not live():
            break
        data["neighborhood_scanned_edges"] += 1
        if topo.key(edge) in selected_keys or not endpoint_vectors:
            continue
        distance = min(float(props.distance(edge, p)) for p in endpoint_vectors)
        candidates.append((distance, edge_indices[topo.key(edge)], edge))
    data["neighborhood_scan_complete"] = data["neighborhood_scanned_edges"] == len(all_edges)
    for distance, _, edge in sorted(candidates, key=lambda x: (x[0], x[1]))[:4]:
        if not live():
            break
        row = record(edge)
        row.update(endpoint_distance_mm=round(distance, 8), shares_selected_vertex=any(
            topo.key(v) in selected_vertices for v in topo.vertices(edge)))
        data["neighborhood"].append(row)
    samples_available = all(sample["status"] == "measured" for row in data["selected_edges"] for sample in row["samples"])
    complete = len(data["selected_edges"]) == len(selected) and data["neighborhood_scan_complete"] and samples_available
    data.update(diagnostic_status="measured" if complete else "partial",
                reason=None if complete else "diagnostic_budget" if not live() else
                       "measurement_unavailable" if not samples_available else "record_limit")


def _bounds(shape: Any) -> dict[str, Any] | None:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    lo, hi = box.CornerMin(), box.CornerMax()
    return {"min": [round(lo.X(), 8), round(lo.Y(), 8), round(lo.Z(), 8)],
            "max": [round(hi.X(), 8), round(hi.Y(), 8), round(hi.Z(), 8)],
            "method": "conservative_BRep_bounds"}


# --------------------------------------------------------------------------- #
# Prefix entry points (worker race, native OCP kernel design §6.5): the same packets from the failing op's input as a
# worker returned it (``Attempt.prefix``), not from a live in-process part.
# --------------------------------------------------------------------------- #


def prefix_edge_failure(prefix: Any, edges: list[Any], op: Any, last_committed_op_id: str | None, phase: str,
                        labels: dict[Any, Any] | None = None, spec: Any = None,
                        faults: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """``edge-op-failure/1`` of a failed fillet / chamfer measured on ``prefix`` (raw OCP: the body before the op) with
    the edges the worker selected on it (``edges``, raw OCP, in selection order), its face ``labels`` (shape key ->
    (origin, source, sub)) and the failure ``phase``. A fillet that failed in its native call also gets ``native_fault``
    from the worker's report of that failed builder (:func:`native_fault_from_report`). None for a phase the kernel
    gives no packet (``commit``); the packet's spec digest is :func:`pre_operation_spec_sha256` of ``spec``."""
    if phase not in ("selection", "native_operation", "result_validation"):
        return None
    from .occ import topo

    shape = topo.shape_of(prefix)
    own = topo.edges(shape)  # each selected edge as the input lists it (its orientation there, as the kernel's)
    selected = [next((x for x in own if x.IsSame(raw)), raw) for raw in (topo.shape_of(e) for e in edges)]
    digest = pre_operation_spec_sha256(spec, op.id)
    packet = {**edge_operation_snapshot(shape, selected, op, last_committed_op_id, digest, labels), "phase": phase}
    if op.type == "fillet" and phase == "native_operation":
        try:
            packet = attach_native_fillet_fault(packet, native_fault_from_report(faults, shape))
        except Exception:  # optional localization never masks the failure itself
            pass
    return packet


def native_fault_from_report(report: dict[str, Any] | None, shape: Any) -> dict[str, Any]:
    """``native-fillet-fault/1`` from a worker's report of its failed ``BRepFilletAPI_MakeFillet``
    (``route_ocp.faults``: a failed fillet's error ``details["faults"]``, or the ``measured`` of a diagnose
    ``fillet_failure`` finding on the same prefix), read as a failed builder is recorded: the first 4 faulty contours
    with at most 12 edge links, 4 fault edges (curve and end points of the input's own edge) and 4 vertices with their
    incident edges, then the packet's size bound. The worker's 1-based MapShapes indices of ``shape`` (the input it
    read) are positions in :func:`app.cad.occ.topo.edges` of it (the same order, checked edge by edge: an index
    that does not name the same edge is unmapped, ``topology_unavailable``). No builder is run here."""
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from .native_fillet_faults import _bounded, _unavailable
    from .occ import topo

    if not isinstance(report, dict):
        return _unavailable("builder_unavailable")
    try:
        edges = topo.edges(shape)
        emap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(topo.shape_of(shape), TopAbs_EDGE, emap)

        def body(i: int) -> int | None:
            return i - 1 if 0 < i <= min(len(edges), emap.Extent()) and edges[i - 1].IsSame(
                emap.FindKey(i)) else None

        def point(p: Any) -> list[float]:
            return [round(float(c), 8) + 0.0 for c in p]

        faulty, verts = report.get("faulty") or [], report.get("vertices") or []
        data: dict[str, Any] = {
            "status": "measured", "reason": None, "is_done": False, "has_result": bool(report.get("has_result")),
            "input_edge_count": len(edges), "contour_count": report.get("contours"),
            "faulty_contour_count": len(faulty), "faulty_vertex_count": len(verts),
            "omitted_contour_count": len(faulty[4:]), "omitted_vertex_count": len(verts[4:]),
            "contours": [], "fault_edges": [], "vertices": []}
        links = 0
        for c in faulty[:4]:
            refs = [{"body_edge_index": j, "selection_rank": e.get("rank") if j is not None else None}
                    for e in c["edges"][:12 - links] for j in (body(e["index"]),)]
            links += len(refs)
            data["contours"].append({"contour_index": c["contour"], "stripe_status": c["status"],
                                     "edge_count": len(c["edges"]), "omitted_edge_count": len(c["edges"]) - len(refs),
                                     "edges": refs})
            for r in refs:
                j = r["body_edge_index"]
                if j is not None and len(data["fault_edges"]) < 4 and j not in {f["body_edge_index"]
                                                                               for f in data["fault_edges"]}:
                    data["fault_edges"].append({**r, "curve_kind": topo.geom_name(edges[j]),
                                                "start": point(topo.start_point(edges[j])),
                                                "end": point(topo.end_point(edges[j]))})
        for v in verts[:4]:
            incident = sorted(j for j in map(body, v.get("edges") or []) if j is not None)
            data["vertices"].append({"point": point(v["point"]), "input_vertex_matched": bool(incident),
                                     "incident_body_edge_indices": incident[:8],
                                     "incident_edges_truncated": len(incident) > 8})
        if any(r["body_edge_index"] is None for c in data["contours"] for r in c["edges"]) or not all(
                v["input_vertex_matched"] for v in data["vertices"]):
            data.update(status="partial", reason="topology_unavailable")
        if (data["omitted_contour_count"] or data["omitted_vertex_count"]
                or any(c["omitted_edge_count"] for c in data["contours"])
                or any(v["incident_edges_truncated"] for v in data["vertices"])):
            data.update(status="partial", reason="record_limit")
        return _bounded(data)
    except Exception as exc:  # a report of an unexpected shape is an unavailable localization, never a failure
        return _unavailable("query_unavailable", exc)
