"""Read-only pictures of a captured input to a failed edge operation.

The caller holds the kernel lock. These images describe an incomplete build and
can never replace normal checked-candidate evidence or become a revision base.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import time
from typing import Any, Mapping

from PIL import Image, ImageDraw, ImageFont

from ..ai.build_prefix_evidence import (
    BuildPrefixEvidence, failure_report_sha256, validate_build_prefix_evidence,
)
from ..ai.drawing_model_plan import spec_sha256
from ..ai.providers.base import ImagePart
from ..cad.build_prefix import export_build_prefix_step
from ..cad.candidate_evidence import MAX_IMAGE_BYTES, make_candidate_evidence
from ..cad.edge_diagnostics import EdgeOperationFailure, edge_failure_matches_spec
from ..cad.ops import ModelSpec
from ..cad.requirements import requirements_sha256


def _annotate(data: bytes, op_id: str) -> bytes:
    """Add a separate banner without cropping, covering or rescaling geometry."""
    with Image.open(io.BytesIO(data)) as source:
        source.load()
        canvas = Image.new("RGB", (source.width, source.height + 72), "white")
        canvas.paste(source, (0, 72))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, canvas.width, 71), fill="#fff1db")
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 22)
    except OSError:
        font = ImageFont.load_default()
    draw.text((24, 9), f"BUILD FAILED | INPUT BEFORE {op_id} | DIAGNOSTIC ONLY", fill="#802e14", font=font)
    draw.text((24, 39), "Failed operation and later steps are absent. This is not a complete or accepted model.",
              fill="#802e14", font=font)
    output = io.BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()


def make_build_prefix_geometry(result: Any, spec: ModelSpec, built_spec: ModelSpec, reqs: list[Any],
                               feedback: Mapping[str, Any], offset: int, *, deadline: float) -> BuildPrefixEvidence:
    """Render only the immutable snapshot associated with this exact failed build."""
    if result is None or result.ok or feedback.get("ok") is not False:
        raise ValueError("prefix diagnostic requires a failed build")
    receipt = getattr(result, "build_prefix", None)
    if receipt is None or receipt.status != "available":
        raise ValueError("immutable prefix snapshot is unavailable")
    metadata = receipt.metadata()
    if metadata["built_spec_sha256"] != spec_sha256(built_spec):
        raise ValueError("prefix snapshot does not match the built specification")
    matches = []
    for error in feedback.get("errors", []):
        if not isinstance(error, dict) or not isinstance(error.get("details"), dict):
            continue
        try:
            parsed = EdgeOperationFailure.model_validate(error["details"])
        except ValueError:
            continue
        if not edge_failure_matches_spec(parsed, spec, error.get("op_id"), error.get("code")):
            continue
        frame = (parsed.built_frame.model_dump(mode="json") if parsed.built_frame is not None else
                 {"spec_sha256": spec_sha256(spec), "pre_operation_spec_sha256": parsed.pre_operation_spec_sha256,
                  "op_id": parsed.op_id, "last_committed_op_id": parsed.last_committed_op_id, "offset": 0})
        if (frame["offset"] == offset and frame["spec_sha256"] == spec_sha256(built_spec)
                and frame["op_id"] == metadata["op_id"]
                and frame["last_committed_op_id"] == metadata["last_committed_op_id"]
                and frame["pre_operation_spec_sha256"] == metadata["pre_operation_spec_sha256"]
                and parsed.op_type == metadata["op_type"] and parsed.phase == metadata["phase"]
                and error.get("code") == metadata["error_code"]):
            matches.append((error, parsed, frame))
    if len(matches) != 1:
        raise ValueError("prefix snapshot has no unique matching failed operation")
    error, parsed, frame = matches[0]
    # This exports the deep copy captured before the native attempt, never the
    # failed BuildResult's residual artifact or a reconstruction of a prefix spec.
    step = export_build_prefix_step(receipt, built_spec, deadline=deadline)
    evidence = make_candidate_evidence(step, deadline=deadline)
    step_hash = hashlib.sha256(step).hexdigest()
    if evidence.manifest.get("step_sha256") != step_hash:
        raise ValueError("prefix renderer used different STEP bytes")
    images, records = [], []
    for index, (data, record) in enumerate(zip(evidence.images, evidence.manifest["images"], strict=True)):
        annotated = _annotate(data, parsed.op_id)
        name = "build_prefix_views.png" if index == 0 else "build_prefix_sections.png"
        images.append(ImagePart(data=annotated, mime_type="image/png", name=name))
        records.append({**record, "name": name, "height": record["height"] + 72,
                        "bytes": len(annotated), "sha256": hashlib.sha256(annotated).hexdigest(),
                        "kind": "orthographic" if index == 0 else "section"})
    if sum(len(image.data) for image in images) > MAX_IMAGE_BYTES or time.monotonic() >= deadline:
        raise ValueError("prefix diagnostic exceeded its output or time limit")
    # The renderer's in-memory section centroids are tuples. Materialize the
    # new packet's finite JSON arrays before its strict transport validation.
    geometry = json.loads(json.dumps(evidence.manifest, ensure_ascii=False, allow_nan=False))
    geometry["images"] = copy.deepcopy(records)
    geometry["diagnostic_annotation"] = {"schema": "build-prefix-banner/1", "added_header_pixels": 72,
        "failed_op_id": parsed.op_id, "geometry_rescaled": False, "geometry_cropped": False}
    packet = BuildPrefixEvidence(images=images, manifest={
        "schema": "build-prefix-geometry-evidence/1", "status": "available",
        "purpose": "failed_build_prefix_diagnostic", "diagnostic_only": True, "build_status": "failed",
        "geometry_origin": "immutable_pre_operation_snapshot_step_readback",
        "spec_sha256": spec_sha256(spec), "requirements_sha256": requirements_sha256(reqs),
        "failure_report_sha256": failure_report_sha256(feedback), "failed_op_id": parsed.op_id,
        "last_committed_op_id": parsed.last_committed_op_id,
        "pre_operation_spec_sha256": parsed.pre_operation_spec_sha256, "error_code": error["code"],
        "built_frame": frame, "prefix_receipt": metadata, "prefix_step_sha256": step_hash,
        "images": records, "actual_geometry": geometry,
    })
    return validate_build_prefix_evidence(packet, spec, reqs, feedback)
