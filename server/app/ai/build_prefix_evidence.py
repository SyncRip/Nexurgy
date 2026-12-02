"""Images of an immutable failed-build prefix, exclusively for repair diagnostics.

This type cannot satisfy checked-candidate/source-review evidence. No geometry is
built here: the service owns the captured shape, STEP export and renderer.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import io
import json
import math
from typing import Annotated, Any, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from ..cad.edge_diagnostics import (
    EdgeOperationFailure, edge_failure_matches_spec, pre_operation_spec_sha256, shifted_spec_ids,
)
from ..cad.ops import ModelSpec
from ..cad.requirements import requirements_sha256
from .drawing_model_plan import candidate_sha256, spec_sha256
from .providers.base import ImagePart


@dataclass(frozen=True)
class BuildPrefixEvidence:
    images: list[ImagePart]
    manifest: dict[str, Any]


BuildPrefixEvidenceFn = Callable[[ModelSpec, list[Any], dict[str, Any]], BuildPrefixEvidence]
MAX_MANIFEST_BYTES = 128_000
MAX_IMAGE_BYTES = 12 << 20
_SHA = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_ID = Annotated[str, Field(min_length=1, max_length=100)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _BuiltFrame(_Closed):
    spec_sha256: _SHA
    pre_operation_spec_sha256: _SHA
    op_id: _ID
    last_committed_op_id: _ID | None
    offset: Annotated[int, Field(ge=0, le=1_000_000)]


class _Receipt(_Closed):
    schema_name: Literal["build-prefix-receipt/1"] = Field(alias="schema")
    capture_method: Literal["deep_geometry_copy_before_edge_operation"]
    status: Literal["available"]
    built_spec_sha256: _SHA
    pre_operation_spec_sha256: _SHA
    op_id: _ID
    op_type: Literal["fillet", "chamfer"]
    last_committed_op_id: _ID | None
    error_code: _ID
    phase: Literal["selection", "native_operation", "result_validation", "commit"]
    reason: None


class _ImageRecord(_Closed):
    name: Annotated[str, Field(min_length=1, max_length=240)]
    mime_type: Literal["image/png"]
    kind: Literal["orthographic", "section"]
    width: Annotated[int, Field(gt=0, le=8192)]
    height: Annotated[int, Field(gt=0, le=8192)]
    sha256: _SHA
    bytes: Annotated[int, Field(gt=0, le=MAX_IMAGE_BYTES)]


class _Manifest(_Closed):
    schema_name: Literal["build-prefix-geometry-evidence/1"] = Field(alias="schema")
    status: Literal["available"]
    purpose: Literal["failed_build_prefix_diagnostic"]
    diagnostic_only: Literal[True]
    build_status: Literal["failed"]
    geometry_origin: Literal["immutable_pre_operation_snapshot_step_readback"]
    spec_sha256: _SHA
    requirements_sha256: _SHA
    failure_report_sha256: _SHA
    failed_op_id: _ID
    last_committed_op_id: _ID | None
    pre_operation_spec_sha256: _SHA
    error_code: _ID
    built_frame: _BuiltFrame
    prefix_receipt: _Receipt
    prefix_step_sha256: _SHA
    images: Annotated[list[_ImageRecord], Field(min_length=2, max_length=2)]
    actual_geometry: dict[str, Any]


def _finite_json(value: Any, *, normalize_zero: bool = False, depth: int = 0) -> Any:
    """Closed JSON/finite guard; signed-zero normalization is scoped to the new report digest."""
    if depth > 40:
        raise ValueError("prefix diagnostic JSON is too deep")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("prefix diagnostic JSON is nonfinite")
        return 0.0 if normalize_zero and value == 0.0 else value
    if isinstance(value, list):
        return [_finite_json(v, normalize_zero=normalize_zero, depth=depth + 1) for v in value]
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return {k: _finite_json(v, normalize_zero=normalize_zero, depth=depth + 1) for k, v in value.items()}
    raise ValueError("prefix diagnostic value is not JSON")


def failure_report_sha256(feedback: Mapping[str, Any]) -> str:
    """Only this new diagnostic digest normalizes finite signed zero, never the original feedback."""
    return candidate_sha256(_finite_json(dict(feedback), normalize_zero=True))


def validate_build_prefix_evidence(value: Any, spec: ModelSpec, reqs: list[Any],
                                   feedback: Mapping[str, Any]) -> BuildPrefixEvidence:
    """Check the exact error/frame/receipt/STEP/PNG chain before any repair provider I/O."""
    if not isinstance(value, BuildPrefixEvidence) or type(value.manifest) is not dict:
        raise ValueError("a separate build-prefix diagnostic packet is required")
    _finite_json(value.manifest)
    if len(json.dumps(value.manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()) > MAX_MANIFEST_BYTES:
        raise ValueError("build-prefix manifest exceeds its bounded metadata size")
    m = _Manifest.model_validate(value.manifest)
    if (feedback.get("ok") is not False or value.manifest.get("diagnostic_only") is not True
            or m.spec_sha256 != spec_sha256(spec) or m.requirements_sha256 != requirements_sha256(reqs)
            or m.failure_report_sha256 != failure_report_sha256(feedback)):
        raise ValueError("build-prefix evidence does not match this failed spec/requirements/report")
    matching = [e for e in feedback.get("errors", []) if isinstance(e, Mapping)
                and e.get("op_id") == m.failed_op_id and e.get("code") == m.error_code]
    if len(matching) != 1:
        raise ValueError("build-prefix evidence has no unique exact failed operation")
    # Images are only enabled for the existing authenticated edge diagnostic contract.
    # Other native failures retain their original text diagnostics, never fabricated bindings.
    edge = EdgeOperationFailure.model_validate(matching[0].get("details"))
    if (not edge_failure_matches_spec(edge, spec, m.failed_op_id, m.error_code)
            or edge.last_committed_op_id != m.last_committed_op_id
            or edge.pre_operation_spec_sha256 != m.pre_operation_spec_sha256):
        raise ValueError("build-prefix failure/prefix/selector is stale or foreign")
    built = shifted_spec_ids(spec, m.built_frame.offset)
    mapping = {a.id: b.id for a, b in zip(spec.ops, built.ops)} | {"F-00": "F-00", None: None}
    frame = m.built_frame
    if (frame.spec_sha256 != spec_sha256(built) or frame.op_id != mapping[m.failed_op_id]
            or frame.pre_operation_spec_sha256 != pre_operation_spec_sha256(built, frame.op_id)
            or frame.last_committed_op_id != mapping[m.last_committed_op_id]):
        raise ValueError("build-prefix built frame is not the exact declared ID bijection")
    if frame.offset:
        if edge.built_frame is None or edge.built_frame.model_dump(mode="json") != frame.model_dump(mode="json"):
            raise ValueError("build-prefix offset differs from the authenticated edge diagnostic")
    elif edge.built_frame is not None:
        raise ValueError("build-prefix zero-offset frame conflicts with built edge metadata")
    receipt = m.prefix_receipt
    if (receipt.built_spec_sha256 != frame.spec_sha256 or receipt.op_id != frame.op_id
            or receipt.pre_operation_spec_sha256 != frame.pre_operation_spec_sha256
            or receipt.last_committed_op_id != frame.last_committed_op_id
            or receipt.op_type != edge.op_type or receipt.error_code != m.error_code or receipt.phase != edge.phase):
        raise ValueError("immutable build-prefix receipt does not match the actual failed frame")
    actual = m.actual_geometry
    if (actual.get("schema") != "partroute.candidate_geometry_evidence/1"
            or actual.get("step_sha256") != m.prefix_step_sha256
            or actual.get("geometry_origin") != "exact_exported_step_readback"):
        raise ValueError("build-prefix renderer evidence is not the exact captured STEP readback")
    records = actual.get("images")
    if not isinstance(value.images, list) or any(not isinstance(image, ImagePart) for image in value.images):
        raise ValueError("build-prefix image attachments have the wrong type")
    if not isinstance(records, list) or len(records) != 2 or len(value.images) != 2:
        raise ValueError("build-prefix diagnostic images are incomplete")
    if {r.kind for r in m.images} != {"orthographic", "section"}:
        raise ValueError("build-prefix needs actual views and sections")
    if sum(len(image.data) for image in value.images) > MAX_IMAGE_BYTES:
        raise ValueError("build-prefix PNGs exceed the existing renderer byte limit")
    for image, record, original in zip(value.images, m.images, records):
        if (not isinstance(image, ImagePart) or image.mime_type != "image/png" or image.name != record.name
                or not image.data.startswith(b"\x89PNG\r\n\x1a\n") or len(image.data) != record.bytes
                or hashlib.sha256(image.data).hexdigest() != record.sha256 or not isinstance(original, dict)
                or any(original.get(k) != getattr(record, k) for k in ("sha256", "bytes", "width", "height", "mime_type"))):
            raise ValueError("build-prefix PNG bytes do not match both image manifests")
        try:
            with Image.open(io.BytesIO(image.data)) as decoded:
                if decoded.format != "PNG" or decoded.size != (record.width, record.height):
                    raise ValueError("build-prefix PNG dimensions differ")
                decoded.verify()
        except (ValueError, OSError, SyntaxError) as exc:
            raise ValueError("build-prefix projection could not be decoded") from exc
    return value
