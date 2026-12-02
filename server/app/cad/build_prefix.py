"""Private, bounded pre-edge-operation geometry for failed-build diagnostics.

The copied BRep is never a successful build, a conformance result or a source
fact. A full spec identity is essential: the replay can apply later transform
operations while constructing an earlier body. No prefix is replayed here.
"""
from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer

from .edge_diagnostics import pre_operation_spec_sha256
from .occ import topo
from .occ.io import export_step_bytes, step_readback_problems
from .ops import ChamferOp, FilletOp, ModelSpec, canonical_json, spec_dump

SCHEMA = "build-prefix-receipt/1"
CAPTURE_METHOD = "deep_geometry_copy_before_edge_operation"
CAPTURE_SECONDS = 2.0
Phase = Literal["selection", "native_operation", "result_validation", "commit"]


class BuildPrefixUnavailable(ValueError):
    """The optional prefix cannot be exported; the original build error remains."""

    def __init__(self, code: str, stage: str) -> None:
        super().__init__(f"{code} ({stage})")
        self.code, self.stage = code, stage


@dataclass(frozen=True)
class BuildPrefixReceipt:
    status: Literal["available", "unavailable"]
    built_spec_sha256: str
    pre_operation_spec_sha256: str
    op_id: str
    op_type: Literal["fillet", "chamfer"]
    last_committed_op_id: str | None
    error_code: str | None = None
    phase: Phase | None = None
    reason: str | None = None
    _shape: Any = field(default=None, repr=False, compare=False)

    def metadata(self) -> dict[str, Any]:
        """Closed JSON metadata only; neither the shape nor artifact bytes escape."""
        return {"schema": SCHEMA, "capture_method": CAPTURE_METHOD,
                "status": self.status, "built_spec_sha256": self.built_spec_sha256,
                "pre_operation_spec_sha256": self.pre_operation_spec_sha256,
                "op_id": self.op_id, "op_type": self.op_type,
                "last_committed_op_id": self.last_committed_op_id,
                "error_code": self.error_code, "phase": self.phase, "reason": self.reason}


def _spec_sha256(spec: ModelSpec) -> str:
    # The existing spec/hash convention, not a second geometry or receipt digest.
    return hashlib.sha256(canonical_json(spec_dump(spec)).encode("utf-8")).hexdigest()


def _deadline(deadline: float | None, seconds: float) -> float:
    if deadline is not None and not math.isfinite(deadline):
        raise BuildPrefixUnavailable("prefix_deadline_invalid", "budget")
    return min(time.monotonic() + seconds, deadline) if deadline is not None else time.monotonic() + seconds


def _fence(deadline: float, stage: str) -> None:
    # Native calls are cooperative, not preemptible. Recheck after each call too.
    if time.monotonic() >= deadline:
        raise BuildPrefixUnavailable("prefix_deadline_exceeded", stage)


def _topology(shape: Any, deadline: float) -> None:
    # Import the renderer's existing limits only in the opt-in path. Default
    # builds do not import the image renderer or pay a snapshot cost.
    from .candidate_evidence import MAX_EDGES, MAX_FACES

    if shape is None or shape.IsNull():
        raise BuildPrefixUnavailable("prefix_no_shape", "topology")
    for kind, limit in ((TopAbs_SOLID, 1), (TopAbs_FACE, MAX_FACES), (TopAbs_EDGE, MAX_EDGES)):
        count = 0
        explorer = TopExp_Explorer(shape, kind)
        while explorer.More():
            _fence(deadline, "topology")
            count += 1
            if count > limit:
                raise BuildPrefixUnavailable("prefix_topology_limit", "topology")
            explorer.Next()
        if count == 0:
            raise BuildPrefixUnavailable("prefix_no_solid_topology", "topology")


def capture_build_prefix(spec: ModelSpec, op: FilletOp | ChamferOp, shape: Any,
                         last_committed_op_id: str | None, *, deadline: float | None = None) -> BuildPrefixReceipt:
    """Copy before an edge operation without modifying the current part or meshing.

    Capture failures are explicit optional diagnostics, never kernel errors. The
    caller supplies the actual replay shape, not a reconstructed prefix spec.
    """
    receipt = BuildPrefixReceipt(status="unavailable", built_spec_sha256=_spec_sha256(spec),
        pre_operation_spec_sha256=pre_operation_spec_sha256(spec, op.id), op_id=op.id, op_type=op.type,
        last_committed_op_id=last_committed_op_id, reason="prefix_not_captured")
    try:
        until = _deadline(deadline, CAPTURE_SECONDS)
        _fence(until, "capture")
        source = topo.shape_of(shape)
        _topology(source, until)
        # Copy topology AND underlying curves/surfaces; never share mesh caches.
        copier = BRepBuilderAPI_Copy(source, True, False)
        _fence(until, "capture")
        copied = copier.Shape()
        _topology(copied, until)
        return replace(receipt, status="available", reason=None, _shape=copied)
    except BuildPrefixUnavailable as exc:
        return replace(receipt, reason=exc.code)
    except Exception as exc:
        return replace(receipt, reason=f"prefix_capture_failed:{type(exc).__name__}")


def bind_build_prefix_failure(receipt: BuildPrefixReceipt, *, error_code: str, phase: Phase) -> BuildPrefixReceipt:
    """Attach the actual kernel failure only after the native attempt failed."""
    return replace(receipt, error_code=error_code, phase=phase)


def export_build_prefix_step(receipt: BuildPrefixReceipt, spec: ModelSpec, *, deadline: float | None = None) -> bytes:
    """Write/read back the immutable failed snapshot under the caller's kernel lock.

    No rebuild, cleaning, healing, geometry retries, mesh or GLB export. The
    existing writer's STEP-compatible representation and readback checks apply.
    """
    from .candidate_evidence import DEFAULT_SECONDS, MAX_STEP_BYTES

    until = _deadline(deadline, DEFAULT_SECONDS)
    _fence(until, "binding")
    op = next((op for op in spec.ops if op.id == receipt.op_id), None)
    prior = spec.ops[:next((i for i, op in enumerate(spec.ops) if op.id == receipt.op_id), 0)]
    allowed_last = {op.id for op in prior if not op.suppressed} | ({"F-00"} if spec.base is not None else set())
    if (receipt.status != "available" or receipt.reason is not None or receipt._shape is None
            or not isinstance(op, (FilletOp, ChamferOp)) or op.type != receipt.op_type or op.suppressed
            or receipt.built_spec_sha256 != _spec_sha256(spec)
            or receipt.pre_operation_spec_sha256 != pre_operation_spec_sha256(spec, op.id)
            or not receipt.error_code or receipt.phase not in {"selection", "native_operation", "result_validation", "commit"}
            or receipt.last_committed_op_id not in allowed_last):
        raise BuildPrefixUnavailable("prefix_binding_invalid", "binding")
    try:
        _topology(receipt._shape, until)
        if not BRepCheck_Analyzer(receipt._shape).IsValid():
            raise BuildPrefixUnavailable("prefix_invalid_solid", "validate")
        _fence(until, "validate")
        data = export_step_bytes(receipt._shape)
        _fence(until, "export")
        if not data or len(data) > MAX_STEP_BYTES:
            raise BuildPrefixUnavailable("prefix_step_size", "export")
        if step_readback_problems(receipt._shape, data):
            raise BuildPrefixUnavailable("prefix_step_readback_failed", "readback")
        _fence(until, "readback")
        return data
    except BuildPrefixUnavailable:
        raise
    except Exception as exc:
        raise BuildPrefixUnavailable(f"prefix_step_failed:{type(exc).__name__}", "export") from exc
