"""Source-bound drawing interpretation and lossless candidate repair contracts.

The plan is AI interpretation, never human authority or new native drawing evidence.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator
from PIL import Image

from ..cad.ops import ModelSpec, Operation, canonical_json, spec_dump
from ..cad.requirements import GEOMETRIC_KINDS, Requirement, RequirementList, requirements_sha256
from .providers.base import ImagePart


@dataclass(frozen=True)
class CandidateGeometryEvidence:
    images: list[ImagePart]
    manifest: dict[str, Any]


GeometryEvidenceFn = Callable[[ModelSpec, list[Any]], CandidateGeometryEvidence]


def source_evidence_catalog(source_values: Mapping[str, str], images: list[ImagePart],
                            documents: Any = None) -> dict[str, Any]:
    """Explicit visual identity is separate from the unchanged text/numeric grounding index.

    Document aliases come only from the service's resolved frozen source metadata. Image identity
    uses its actual bytes and attachment position; neither page numbers nor aliases are guessed.
    """
    visuals = [{"id": f"VIS-{index:04d}", "kind": "original_visual", "attachment_index": index,
                "name": image.name, "sha256": hashlib.sha256(image.data).hexdigest()}
               for index, image in enumerate(images, 1)]
    doc_records = []
    known = set(source_values) | {v["id"] for v in visuals}
    if documents is not None and not isinstance(documents, list):
        raise ValueError("resolved source document metadata must be a list")
    for document in documents or []:
        if not isinstance(document, dict):
            raise ValueError("resolved source document metadata is invalid")
        identity, sha, indices = document.get("id"), document.get("sha256"), document.get("attachment_indices")
        if (not isinstance(identity, str) or not identity or identity in known
                or not isinstance(document.get("name"), str) or not document["name"]
                or not isinstance(sha, str) or not _is_sha256(sha)
                or not isinstance(indices, list) or not indices
                or any(type(i) is not int or i < 1 or i > len(images) for i in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError("resolved source document identity/hash/attachment positions are invalid")
        known.add(identity)
        doc_records.append({"id": identity, "kind": "original_document_visual", "name": document["name"],
                            "sha256": sha, "attachment_indices": indices})
    return {"schema": "drawing-source-evidence-catalog/1", "text_ids": list(source_values),
            "images": visuals, "documents": doc_records,
            "visual_authority": "Visual IDs locate supplied source pixels only; they are not text or numeric grounding evidence."}


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def visual_evidence_ids(catalog: Mapping[str, Any]) -> set[str]:
    return {v["id"] for key in ("images", "documents") for v in catalog.get(key, [])}


class PlanValidationError(ValueError):
    def __init__(self, problems: list[dict[str, Any]]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p['path']}: {p['message']}" for p in problems[:8]))


def spec_sha256(spec: ModelSpec) -> str:
    return hashlib.sha256(canonical_json(spec_dump(spec)).encode("utf-8")).hexdigest()


def candidate_sha256(candidate: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(candidate, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def check_report_sha256(report: Mapping[str, Any]) -> str:
    """Canonical identity of the complete report, including failed/pending items and measurements."""
    return candidate_sha256(dict(report))


def geometry_check_binding(check_report: Mapping[str, Any], spec: ModelSpec, reqs: list[Any], *,
                           purpose: Literal["source_review", "failed_check_diagnostic"]) -> dict[str, Any]:
    """Bind projections to a completed check; diagnostic identity never upgrades its verdict."""
    expected_status = "failed" if purpose == "failed_check_diagnostic" else "passed"
    if purpose not in {"source_review", "failed_check_diagnostic"} or check_report.get("status") != expected_status:
        raise ValueError("candidate geometry purpose does not match the completed check verdict")
    if (check_report.get("requirements_sha256") != requirements_sha256(reqs)
            or not isinstance(check_report.get("step_sha256"), str)
            or not _is_sha256(check_report["step_sha256"])):
        raise ValueError("candidate geometry check is not bound to these requirements and STEP")
    return {"purpose": purpose, "diagnostic_only": purpose == "failed_check_diagnostic",
            "check_status": expected_status, "check_report_sha256": check_report_sha256(check_report),
            "step_sha256": check_report["step_sha256"], "spec_sha256": spec_sha256(spec),
            "requirements_sha256": requirements_sha256(reqs)}


def _failed_check_items(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    failed: list[dict[str, Any]] = []
    for category, rows in (("items", report.get("items", [])), ("unrequested", report.get("unrequested", []))):
        if not isinstance(rows, list):
            raise ValueError("check repair requires complete structured check items")
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                raise ValueError("check repair item is not a structured object")
            if category == "items" and row.get("status") != "failed":
                continue
            item = copy.deepcopy(dict(row))
            path = f"{category}.{index}"
            digest = candidate_sha256({"path": path, "item": item})[:16]
            failed.append({"item_id": f"CHK-{digest}", "path": path, "kind": item.get("kind"),
                           "requirement_id": item.get("requirement_id") if category == "items" else None,
                           "item": item})
    if not failed:
        raise ValueError("a failed check has no actionable structured failed item or unrequested feature")
    return failed


def check_repair_evidence(report: Mapping[str, Any], candidate: dict[str, Any],
                          spec: ModelSpec, reqs: list[Any]) -> dict[str, Any]:
    """Select one actual failed check item while retaining the complete report as pending constraints."""
    binding = geometry_check_binding(report, spec, reqs, purpose="failed_check_diagnostic")
    failed = _failed_check_items(report)
    return {"schema": "check-repair-evidence/1", "base_candidate_sha256": candidate_sha256(candidate),
            **binding, "check_report": copy.deepcopy(dict(report)), "all_failed_items": failed,
            "active_item_ids": [failed[0]["item_id"]], "pending_item_ids": [i["item_id"] for i in failed[1:]],
            "selection_basis": "first failed CheckItem in report order, then unrequested; scheduling only, not CAD dependency proof",
            "authority": "server check diagnosis only; pending items still constrain the whole candidate, never source facts or acceptance"}


def validate_check_repair_evidence(value: Any, candidate: dict[str, Any], geometry: CandidateGeometryEvidence | None, *,
                                   spec: ModelSpec, reqs: list[Any], report_sha256: str) -> None:
    """A retry must retain the exact failed report, selected item and already validated diagnostic images."""
    if (not isinstance(value, dict) or value.get("schema") != "check-repair-evidence/1"
            or value.get("base_candidate_sha256") != candidate_sha256(candidate)
            or geometry is None or not isinstance(value.get("check_report"), dict)):
        raise ValueError("check repair evidence does not match this candidate and diagnostic geometry")
    report = value["check_report"]
    if not _is_sha256(report_sha256) or check_report_sha256(report) != report_sha256:
        raise ValueError("check repair report differs from the server's original independently checked report")
    expected = check_repair_evidence(report, candidate, spec, reqs)
    # A canonical comparison also distinguishes bools from numeric values and forbids unrecognized fields.
    if set(value) != set(expected) or candidate_sha256(value) != candidate_sha256(expected):
        raise ValueError("check repair lost or changed the failed report, active item or pending constraints")
    validate_geometry_evidence(geometry, spec, reqs, purpose="failed_check_diagnostic", check_report=report)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AppliedCandidateAttempt(_Strict):
    """Server-observed edits and bounded outcome summaries, never source or acceptance authority."""
    attempt_id: str = Field(pattern=r"^ATP-[0-9]{3}-[0-9a-f]{16}$")
    sequence: int = Field(ge=1, le=64)
    failure_stage: Literal["validation", "build", "check", "check_error", "source_review"]
    source_work_stage: int | None = Field(default=None, ge=1, le=6)
    base_candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    active_findings: list[dict[str, Any]] = Field(max_length=128)
    historical_ancestor_finding_ids: list[str] = Field(max_length=256)
    allowed_target_feature_ids: list[str] = Field(max_length=128)
    operation_order_before: list[str] = Field(max_length=256)
    operation_order_after: list[str] = Field(max_length=256)
    operation_changes: list[dict[str, Any]] = Field(max_length=256)
    requirement_changes: list[dict[str, Any]] = Field(max_length=256)
    binding_changes: list[dict[str, Any]] = Field(max_length=128)
    ai_intent: dict[str, Any]
    observations: list[dict[str, Any]] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def identity(self):
        identity = {"sequence": self.sequence, "failure_stage": self.failure_stage,
                    "base_candidate_sha256": self.base_candidate_sha256, "candidate_sha256": self.candidate_sha256}
        if self.attempt_id != f"ATP-{self.sequence:03d}-" + candidate_sha256(identity)[:16]:
            raise ValueError("applied candidate attempt identity changed")
        # Also reject non-finite values inside exact operation/requirement snapshots.
        candidate_sha256(self.model_dump(mode="python"))
        return self


def _entity_changes(before: list[dict[str, Any]], after: list[dict[str, Any]], *, key: str) -> list[dict[str, Any]]:
    old, new = {r[key]: r for r in before}, {r[key]: r for r in after}
    result = []
    for identity in dict.fromkeys([*old, *new]):
        a, b = old.get(identity), new.get(identity)
        if a is not None and b is not None and candidate_sha256(a) == candidate_sha256(b):
            continue
        result.append({"id": identity, "action": "insert" if a is None else "delete" if b is None else "replace",
                       "before": copy.deepcopy(a), "after": copy.deepcopy(b)})
    return result


def applied_candidate_attempt(before: dict[str, Any], after: dict[str, Any], patch: dict[str, Any],
                              findings: list[dict[str, Any]], *, failure_stage: str,
                              sequence: int, source_work: SourceRepairWork | None = None) -> dict[str, Any]:
    """Only call after the server has authorized and actually merged the complete patch."""
    identity = {"sequence": sequence, "failure_stage": failure_stage,
                "base_candidate_sha256": candidate_sha256(before), "candidate_sha256": candidate_sha256(after)}
    ancestors = [] if source_work is None else next(r["historical_ancestor_finding_ids"]
        for r in source_work.selection_basis["ranking"] if r["finding_id"] in source_work.active_finding_ids)
    return AppliedCandidateAttempt(attempt_id=f"ATP-{sequence:03d}-" + candidate_sha256(identity)[:16], **identity,
        source_work_stage=source_work.stage if source_work else None,
        active_findings=copy.deepcopy(findings), historical_ancestor_finding_ids=list(ancestors),
        allowed_target_feature_ids=list(patch["target_feature_ids"]),
        operation_order_before=[r["id"] for r in before["ops"]], operation_order_after=[r["id"] for r in after["ops"]],
        operation_changes=_entity_changes(before["ops"], after["ops"], key="id"),
        requirement_changes=_entity_changes(before["requirements"], after["requirements"], key="id"),
        binding_changes=_entity_changes(before["source_feature_map"], after["source_feature_map"], key="feature_id"),
        ai_intent={key: copy.deepcopy(patch[key]) for key in ("finding_coverage", "changes", "assumptions_append")}
    ).model_dump(mode="json")


def _geometry_history_binding(manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    if manifest is None:
        return None
    return {"manifest_sha256": candidate_sha256(manifest), **{key: copy.deepcopy(manifest.get(key)) for key in (
        "schema", "purpose", "diagnostic_only", "check_status", "spec_sha256", "built_spec_sha256",
        "requirements_sha256", "step_sha256", "check_report_sha256", "images")}}


def candidate_attempt_observation(attempt: dict[str, Any], kind: str, report: dict[str, Any], *,
                                  geometry_manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize actual server results; full reports remain separately bound in the trace."""
    if kind not in {"validation", "build", "check", "geometry_evidence", "source_review"}:
        raise ValueError("unknown applied candidate outcome kind")
    parsed = AppliedCandidateAttempt.model_validate(attempt)
    if kind == "source_review" and report.get("reviewed_candidate_sha256") != parsed.candidate_sha256:
        raise ValueError("attempt outcome is not the actual review of this candidate")
    status = str(report.get("status", "passed" if report.get("ok") else "failed"))
    summary: dict[str, Any]
    if kind == "source_review":
        ids = {f["finding_id"] for f in parsed.active_findings} | set(parsed.historical_ancestor_finding_ids)
        related = [r for r in report.get("prior_finding_review", []) if r["finding_id"] in ids]
        successors = [f for f in report.get("findings", []) if ids.intersection(f.get("prior_finding_ids", []))]
        summary = {"active_lineage_disposition": copy.deepcopy(related), "successor_findings": copy.deepcopy(successors),
                   "feature_coverage": copy.deepcopy(report.get("feature_coverage", [])),
                   "limitations": copy.deepcopy(report.get("limitations", [])), "review_error": report.get("error")}
    elif kind == "check":
        failed = [{"path": f"{category}.{i}", **{key: copy.deepcopy(row.get(key)) for key in (
            "requirement_id", "kind", "status")}, "message": str(row.get("message") or "")[:400],
            "message_omitted_chars": max(0, len(str(row.get("message") or "")) - 400)}
            for category in ("items", "unrequested") for i, row in enumerate(report.get(category, []))
            if category == "unrequested" or row.get("status") != "passed"]
        summary = {"validator_version": report.get("validator_version"), "step_sha256": report.get("step_sha256"),
                   "requirements_sha256": report.get("requirements_sha256"), "counts": copy.deepcopy(report.get("summary")),
                   "accounting_status": (report.get("accounting") or {}).get("status"),
                   "checker_error": str(report.get("error") or "")[:400],
                   "checker_error_omitted_chars": max(0, len(str(report.get("error") or "")) - 400),
                   "failed_or_unevaluated_items": failed[:8], "omitted_failed_item_count": max(0, len(failed) - 8)}
    else:
        problems = report.get("problems", report.get("errors", []))
        compact = ([{**{key: copy.deepcopy(row.get(key)) for key in ("op_id", "code")},
                     "message": str(row.get("message") or "")[:400],
                     "message_omitted_chars": max(0, len(str(row.get("message") or "")) - 400)} for row in problems]
                   if kind == "build" else [{"message": str(p)[:400], "message_omitted_chars": max(0, len(str(p)) - 400)}
                                              for p in problems])
        summary = {"problems": copy.deepcopy(compact[:8]), "omitted_problem_count": max(0, len(problems) - 8)}
        if kind == "build":
            summary["metrics"] = copy.deepcopy(report.get("metrics"))
    observation = {"kind": kind, "status": status, "full_report_sha256": candidate_sha256(report),
                   "summary_scope": "bounded server result summary, not the complete report or source authority",
                   "summary": summary, "actual_geometry_binding": _geometry_history_binding(geometry_manifest)}
    value = parsed.model_dump(mode="json")
    value["observations"].append(observation)
    attempt.clear()
    attempt.update(AppliedCandidateAttempt.model_validate(value).model_dump(mode="json"))
    return copy.deepcopy(observation)


def candidate_attempt_history(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Never silently truncate applied work to fit model context; the normal prompt budget can refuse it."""
    if len(records) > 64:
        raise ValueError("applied candidate attempt history exceeds its bounded record limit")
    parsed = [AppliedCandidateAttempt.model_validate(r).model_dump(mode="json") for r in records]
    for index, row in enumerate(parsed):
        if (row["sequence"] != index + 1 or (index and row["base_candidate_sha256"] != parsed[index - 1]["candidate_sha256"])):
            raise ValueError("applied candidate attempt history lost its exact sequence or candidate chain")
    return {"schema": "candidate-attempt-history/1", "complete_applied_attempt_count": len(parsed), "records": parsed,
            "authority": "server-observed edit/result history; AI hypotheses and prior reviews are not drawing facts, repair permission or acceptance",
            "content_scope": "complete real entity diffs and AI intent; bounded outcome summaries with full-report/geometry hashes, not full historical reports or PNG bytes",
            "instruction": "Read what was actually changed and what the independent result still found. Reassess a previously unsuccessful physical hypothesis against the current local 3D union and original source. An extent adjustment can be valid, but repeating it is not evidence of a completed blend; consider a different source-consistent representation when the prior result contradicts the hypothesis. This history grants no dimensions, target ownership, new calls or repair slots."}


class SourceCoverageObligation(_Strict):
    """Server history of a coverage mismatch, without actionable repair or source authority."""
    obligation_id: str = Field(pattern=r"^COV-[0-9a-f]{16}$")
    origin: Literal["coverage_only"] = "coverage_only"
    feature_ids: list[str] = Field(min_length=1, max_length=1)
    origin_candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    origin_review_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    origin_coverage_status: Literal["mismatch"] = "mismatch"
    origin_geometry_evidence: dict[str, Any]
    status: Literal["unresolved", "resolved"]
    reason: str = Field(min_length=1, max_length=1200)
    assessed_candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    assessed_geometry_evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def exact_origin(self):
        expected = "COV-" + candidate_sha256({"candidate_sha256": self.origin_candidate_sha256,
            "review_sha256": self.origin_review_sha256, "feature_id": self.feature_ids[0]})[:16]
        if self.obligation_id != expected or not self.feature_ids[0].strip() or not self.reason.strip():
            raise ValueError("coverage obligation identity or assessment is invalid")
        binding = self.origin_geometry_evidence
        for key in ("manifest_sha256", "spec_sha256", "requirements_sha256", "step_sha256"):
            if not isinstance(binding.get(key), str) or not _is_sha256(binding[key]):
                raise ValueError("coverage obligation requires its exact original geometry binding")
        records = binding.get("images")
        if (not isinstance(records, list) or not records or any(not isinstance(row, dict)
                or not isinstance(row.get("sha256"), str) or not _is_sha256(row["sha256"])
                for row in records)):
            raise ValueError("coverage obligation requires original actual image identities")
        return self


def coverage_obligations(records: Any) -> list[dict[str, Any]]:
    if not isinstance(records, list) or len(records) > 128:
        raise ValueError("source coverage obligations must be a bounded server ledger")
    parsed = [SourceCoverageObligation.model_validate(row).model_dump(mode="json") for row in records]
    if (len({row["obligation_id"] for row in parsed}) != len(parsed)
            or len({row["feature_ids"][0] for row in parsed}) != len(parsed)):
        raise ValueError("source coverage obligations contain duplicate identities or features")
    return parsed


def coverage_obligation_origin(record: Mapping[str, Any]) -> dict[str, Any]:
    return {key: copy.deepcopy(record[key]) for key in ("obligation_id", "origin", "feature_ids",
        "origin_candidate_sha256", "origin_review_sha256", "origin_coverage_status", "origin_geometry_evidence")}


def new_coverage_obligation(feature_id: str, reviewed_candidate_sha256: str,
                            review: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    review_sha = candidate_sha256(review)
    identity = "COV-" + candidate_sha256({"candidate_sha256": reviewed_candidate_sha256,
        "review_sha256": review_sha, "feature_id": feature_id})[:16]
    binding = {key: manifest[key] for key in ("spec_sha256", "requirements_sha256", "step_sha256")}
    binding.update(manifest_sha256=candidate_sha256(manifest), images=[
        {key: image[key] for key in ("name", "sha256")} for image in manifest["images"]])
    if "check_report_sha256" in manifest:
        binding["check_report_sha256"] = manifest["check_report_sha256"]
    return SourceCoverageObligation(obligation_id=identity, feature_ids=[feature_id],
        origin_candidate_sha256=reviewed_candidate_sha256, origin_review_sha256=review_sha,
        origin_geometry_evidence=binding, status="unresolved",
        reason="Independent failed actual-source review marked this feature mismatch without an actionable finding.",
        assessed_candidate_sha256=reviewed_candidate_sha256,
        assessed_geometry_evidence_sha256=candidate_sha256(manifest)).model_dump(mode="json")


def open_review_items(review: Any) -> list[str]:
    """What a failed drawing review leaves open: its findings, and features it marked mismatch without a finding."""
    if not isinstance(review, dict) or review.get("status") == "passed":
        return []
    findings = [f for f in review.get("findings") or [] if isinstance(f, dict)]
    named = {i for f in findings for i in f.get("feature_ids") or []}
    return [str(f.get("message") or "") for f in findings] + [
        f"feature {row.get('feature_id')} marked mismatch by the drawing review" for row in review.get("feature_coverage") or []
        if isinstance(row, dict) and row.get("status") == "mismatch" and row.get("feature_id") not in named]


def source_coverage_obligations_closed(report: Any) -> bool:
    """Only explicit resolution on this exact actual review permits a design/save with coverage history."""
    if not isinstance(report, dict):
        return True
    try:
        rows = coverage_obligations(report.get("source_coverage_obligations", []))
        historical = [row for work in report.get("prior_source_repair_work_ledger", [])
                      for row in coverage_obligations(work.get("source_coverage_obligations", []))]
        known = {row["obligation_id"]: row for row in rows}
        if any(row["obligation_id"] not in known or coverage_obligation_origin(row)
               != coverage_obligation_origin(known[row["obligation_id"]]) for row in historical):
            return False
        if not rows:
            return True
        manifest = report["candidate_geometry_evidence"]
        coverage = {row["feature_id"]: row["status"] for row in report["feature_coverage"]}
        assessments = {row["finding_id"]: row for row in report["prior_finding_review"]}
        required = set(known) | {finding["finding_id"] for work in report.get("prior_source_repair_work_ledger", [])
                                for finding in work["all_findings"]}
        if (report["status"] != "passed" or report.get("findings") or not coverage
                or len(coverage) != len(report["feature_coverage"])
                or any(status != "matched" for status in coverage.values())
                or len(assessments) != len(report["prior_finding_review"]) or set(assessments) != required
                or any(row["status"] != "resolved" or not row["reason"].strip() for row in assessments.values())):
            return False
        current = report["reviewed_candidate_sha256"]
        if not isinstance(current, str) or not _is_sha256(current):
            return False
        for row in rows:
            assessment = assessments[row["obligation_id"]]
            if (row["status"] != "resolved" or assessment["status"] != "resolved"
                    or not assessment["reason"].strip() or assessment["reason"] != row["reason"]
                    or coverage.get(row["feature_ids"][0]) != "matched"
                    or current == row["origin_candidate_sha256"] or current != row["assessed_candidate_sha256"]
                    or row["assessed_geometry_evidence_sha256"] != candidate_sha256(manifest)):
                return False
        return True
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


class PlanView(_Strict):
    id: str = Field(min_length=1, max_length=60)
    label: str = Field(min_length=1, max_length=160)
    evidence_ids: list[str] = Field(min_length=1, max_length=32)
    physical_axes: str = Field(min_length=1, max_length=500)
    datum: str = Field(min_length=1, max_length=500)


class PlanDimension(_Strict):
    field: str = Field(min_length=1, max_length=120)
    physical_axis: Literal["x", "y", "z", "radial", "angular", "unresolved"]
    endpoints: str = Field(min_length=1, max_length=500)
    value: float | None
    unit: str = Field(min_length=1, max_length=40)
    status: Literal["source_text", "visual_unverified", "derived", "estimated", "unknown"]
    evidence_ids: list[str] = Field(min_length=1, max_length=32)
    basis: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def finite_value(self):
        if self.value is not None and not math.isfinite(self.value):
            raise ValueError("dimension value must be finite")
        if self.status == "unknown" and self.value is not None:
            raise ValueError("unknown dimension cannot claim a value")
        if self.status != "unknown" and self.value is None:
            raise ValueError("a read/adopted dimension needs a value")
        return self


class PlanFeature(_Strict):
    id: str = Field(min_length=1, max_length=60)
    kind: Literal["body", "step", "transition", "opening", "hole", "rib", "edge_round", "note", "other"]
    description: str = Field(min_length=1, max_length=1500)
    view_ids: list[str] = Field(min_length=1, max_length=16)
    evidence_ids: list[str] = Field(min_length=1, max_length=32)
    dimensions: list[PlanDimension] = Field(max_length=32)
    adopted_shape: str = Field(max_length=1500)


class DrawingModelPlan(_Strict):
    status: Literal["planned"]
    projection: str = Field(min_length=1, max_length=500)
    views: list[PlanView] = Field(min_length=1, max_length=32)
    features: list[PlanFeature] = Field(min_length=1, max_length=128)
    limitations: list[str] = Field(max_length=32)


class SourceFeatureBinding(_Strict):
    feature_id: str = Field(min_length=1, max_length=60)
    op_ids: list[str] = Field(max_length=64)
    requirement_ids: list[str] = Field(min_length=1, max_length=64)
    representation: str = Field(min_length=1, max_length=1000)


def validate_plan(raw: Any, source_values: Mapping[str, str], *, visual_ids: Iterable[str] = ()) -> DrawingModelPlan:
    plan = DrawingModelPlan.model_validate(raw)
    problems: list[dict[str, Any]] = []
    def problem(path: str, code: str, message: str, value: Any = None) -> None:
        problems.append({"path": path, "code": code, "message": message, "value": value})
    views, features = [v.id for v in plan.views], [f.id for f in plan.features]
    if len(set(views)) != len(views) or len(set(features)) != len(features):
        problem("views/features", "duplicate_id", "plan contains duplicate view/feature IDs")
    if not any(f.kind != "note" for f in plan.features):
        problem("features", "missing_geometry", "plan must inventory actual geometry")
    available = set(source_values) | set(visual_ids)
    located = [(f"views[{i}]", view) for i, view in enumerate(plan.views)]
    located += [(f"features[{i}]", feature) for i, feature in enumerate(plan.features)]
    located += [(f"features[{i}].dimensions[{j}]", dimension)
                for i, feature in enumerate(plan.features) for j, dimension in enumerate(feature.dimensions)]
    for path, item in located:
        for i, ref in enumerate(item.evidence_ids):
            if ref not in available:
                problem(f"{path}.evidence_ids[{i}]", "unknown_source_id", "unavailable original source ID: " + ref, ref)
    for i, feature in enumerate(plan.features):
        for j, ref in enumerate(feature.view_ids):
            if ref not in views:
                problem(f"features[{i}].view_ids[{j}]", "unknown_view", "plan feature cites an unknown view", ref)
        for j, dimension in enumerate(feature.dimensions):
            if (dimension.status in ("source_text", "derived")
                    and not any(ref in source_values for ref in dimension.evidence_ids)):
                problem(f"features[{i}].dimensions[{j}].evidence_ids", "text_evidence_required",
                        "source_text/derived numeric dimensions need an original text ID; visual IDs are not numeric authority")
    if problems:
        raise PlanValidationError(problems)
    return plan


def validate_bindings(raw: Any, plan: DrawingModelPlan, spec: ModelSpec, reqs: list[Any]) -> list[SourceFeatureBinding]:
    if not isinstance(raw, list):
        raise ValueError("source_feature_map must cover every interpreted feature")
    bindings = [SourceFeatureBinding.model_validate(item) for item in raw]
    if len({b.feature_id for b in bindings}) != len(bindings) or {b.feature_id for b in bindings} != {f.id for f in plan.features}:
        raise ValueError("source_feature_map has missing, duplicate or unknown plan features")
    op_ids = {op.id for op in spec.ops} | ({"F-00"} if spec.base is not None else set())
    req_ids = {r.id for r in reqs}
    geometric_req_ids = {r.id for r in reqs if r.kind in GEOMETRIC_KINDS}
    for binding in bindings:
        feature = next(f for f in plan.features if f.id == binding.feature_id)
        if any(i not in op_ids for i in binding.op_ids) or any(i not in req_ids for i in binding.requirement_ids):
            raise ValueError("source_feature_map cites unknown operations or requirements")
        if (len(set(binding.op_ids)) != len(binding.op_ids)
                or len(set(binding.requirement_ids)) != len(binding.requirement_ids)):
            raise ValueError("source_feature_map repeats an operation or requirement ID")
        if feature.kind != "note" and (not binding.op_ids or not geometric_req_ids.intersection(binding.requirement_ids)):
            raise ValueError("a visible geometric feature needs actual operations and geometric requirements")
    if {i for b in bindings for i in b.op_ids} != op_ids:
        raise ValueError("every candidate operation must belong to an interpreted feature")
    return bindings


def repair_feature_scope(targets: set[str], bindings: list[SourceFeatureBinding]) -> set[str]:
    """A shared operation/requirement is indivisible; include every owning interpreted feature."""
    result = set(targets)
    while True:
        owned = [b for b in bindings if b.feature_id in result]
        ops, reqs = {i for b in owned for i in b.op_ids}, {i for b in owned for i in b.requirement_ids}
        expanded = result | {b.feature_id for b in bindings if ops.intersection(b.op_ids) or reqs.intersection(b.requirement_ids)}
        if expanded == result:
            return result
        result = expanded


@dataclass(frozen=True)
class SourceRepairWork:
    stage: int
    remaining_source_repair_slots: int
    base_candidate_sha256: str
    all_findings: list[dict[str, Any]]
    active_finding_ids: list[str]
    pending_finding_ids: list[str]
    selection_basis: dict[str, Any]
    source_coverage_obligations: list[dict[str, Any]] = field(default_factory=list)

    def packet(self) -> dict[str, Any]:
        return {"stage": self.stage, "remaining_source_repair_slots": self.remaining_source_repair_slots,
                "base_candidate_sha256": self.base_candidate_sha256,
                "all_findings": copy.deepcopy(self.all_findings), "active_finding_ids": list(self.active_finding_ids),
                "pending_finding_ids": list(self.pending_finding_ids), "selection_basis": dict(self.selection_basis),
                "source_coverage_obligations": copy.deepcopy(self.source_coverage_obligations),
                "authority": "server work selection over AI findings; pending at this reviewed candidate, not resolved or source facts"}


def _source_finding_attempts(findings: list[dict[str, Any]], ledger: list[dict[str, Any]],
                            obligations: list[dict[str, Any]]) -> dict[str, tuple[int, list[str]]]:
    """Count actual active work through verified explicit history, never wording or shared owners."""
    catalog: dict[str, dict[str, Any]] = {}
    coverage_origins: dict[str, dict[str, Any]] = {}
    active_work: list[set[str]] = []
    for rows in [*(work.get("source_coverage_obligations", []) for work in ledger), obligations]:
        for row in coverage_obligations(rows):
            identity = row["obligation_id"]
            origin = coverage_obligation_origin(row)
            if identity in coverage_origins and coverage_origins[identity] != origin:
                raise ValueError("source scheduling changed a coverage obligation's origin")
            coverage_origins[identity] = origin
            # Coverage-only history can connect identities, but is never active
            # work, additional repair authority or a reason to increase quota.
            catalog[identity] = {"finding_id": identity, "feature_ids": row["feature_ids"], "prior_finding_ids": []}
    for work in ledger:
        for finding in work["all_findings"]:
            identity = finding["finding_id"]
            if identity in catalog and catalog[identity] != finding:
                raise ValueError("source work history changed an existing finding")
            catalog[identity] = finding
        active = set(work["active_finding_ids"])
        if not active or not active <= {f["finding_id"] for f in work["all_findings"]}:
            raise ValueError("source work has no valid historical active finding")
        active_work.append(active)

    def ancestry(finding: dict[str, Any]) -> set[str]:
        seen: set[str] = {finding["finding_id"]}
        pending = list(finding.get("prior_finding_ids", []))
        while pending:
            identity = pending.pop()
            if identity not in catalog:
                raise ValueError("source scheduling history contains an unknown prior finding")
            if identity not in seen:
                seen.add(identity)
                pending.extend(catalog[identity].get("prior_finding_ids", []))
        return seen

    for finding in [*catalog.values(), *findings]:
        for identity in finding.get("prior_finding_ids", []):
            if identity not in catalog or not set(finding["feature_ids"]) & set(catalog[identity]["feature_ids"]):
                raise ValueError("source scheduling requires verified, feature-related prior finding IDs")
    result = {}
    for finding in findings:
        ancestors = ancestry(finding)
        result[finding["finding_id"]] = (sum(bool(ancestors & active) for active in active_work),
                                         sorted(ancestors & set(catalog)))
    return result


def select_source_repair_work(review: dict[str, Any], candidate: dict[str, Any],
                              bindings: list[SourceFeatureBinding], *, stage: int, remaining_slots: int,
                              source_work_ledger: list[dict[str, Any]] | None = None) -> SourceRepairWork:
    """Select one least-attempted finding; owner closure authorizes edits, not coupled work."""
    findings = identified_findings(review["findings"])
    if not findings or remaining_slots < 1:
        raise ValueError("source repair needs an independently failed finding")
    obligations = coverage_obligations(review.get("source_coverage_obligations", []))
    attempts = _source_finding_attempts(findings, source_work_ledger or [], obligations)
    order = {op["id"]: i for i, op in enumerate(candidate["ops"])}
    ranks = []
    for index, finding in enumerate(findings):
        scope = repair_feature_scope(set(finding["feature_ids"]), bindings)
        owned = [b for b in bindings if b.feature_id in scope]
        ops = {i for b in owned for i in b.op_ids}
        reqs = {i for b in owned for i in b.requirement_ids}
        ranks.append((attempts[finding["finding_id"]][0], len(ops) + len(reqs), len(scope),
                      min((order.get(i, len(order)) for i in ops), default=len(order)), index))
    ranked = sorted(ranks)
    active = [findings[ranked[0][-1]]["finding_id"]]
    return SourceRepairWork(stage, remaining_slots, candidate_sha256(candidate), findings, active,
        [f["finding_id"] for f in findings if f["finding_id"] not in active],
        {"method": "single finding, least prior active attempts via verified prior IDs, then shared-owner entity footprint, owner count, operation order and review order",
         "batch_size": 1, "ranking": [{"finding_id": findings[r[-1]]["finding_id"],
             "prior_active_attempt_count": r[0], "historical_ancestor_finding_ids": attempts[findings[r[-1]]["finding_id"]][1],
             "authorized_entity_count": r[1], "authorized_owner_count": r[2], "earliest_operation_index": r[3]}
             for r in ranked], "cad_dependency_proof": False},
        obligations)


def validate_geometry_evidence(value: Any, spec: ModelSpec, reqs: list[Any], *,
                               purpose: Literal["source_review", "failed_check_diagnostic"] = "source_review",
                               check_report: Mapping[str, Any] | None = None) -> CandidateGeometryEvidence:
    if not isinstance(value, CandidateGeometryEvidence) or not value.images or not isinstance(value.manifest, dict):
        raise ValueError("actual candidate geometry images and manifest are required")
    manifest = value.manifest
    if (manifest.get("schema") != "candidate-geometry-evidence/1" or manifest.get("spec_sha256") != spec_sha256(spec)
            or manifest.get("requirements_sha256") != requirements_sha256(reqs)
            or not isinstance(manifest.get("step_sha256"), str) or len(manifest["step_sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in manifest["step_sha256"])):
        raise ValueError("candidate geometry evidence does not match this exact spec/requirements/STEP")
    binding_fields = {"purpose", "diagnostic_only", "check_status", "check_report_sha256"}
    has_binding = bool(binding_fields & set(manifest))
    if purpose == "failed_check_diagnostic":
        if check_report is None:
            raise ValueError("failed-check diagnostic projections require their complete check report")
        expected = geometry_check_binding(check_report, spec, reqs, purpose=purpose)
        if any(manifest.get(k) != v or type(manifest.get(k)) is not type(v) for k, v in expected.items()):
            raise ValueError("diagnostic geometry does not match the exact failed check report")
    elif purpose == "source_review":
        if (manifest.get("diagnostic_only") is True or manifest.get("purpose") not in (None, "source_review")
                or manifest.get("check_status") not in (None, "passed")):
            raise ValueError("failed-check diagnostic geometry cannot be used for source acceptance review")
        if check_report is not None:
            expected = geometry_check_binding(check_report, spec, reqs, purpose=purpose)
            keys = expected if has_binding else {"step_sha256", "requirements_sha256"}
            if any(manifest.get(k) != expected[k] or type(manifest.get(k)) is not type(expected[k]) for k in keys):
                raise ValueError("candidate geometry does not match the exact passed check report")
        elif has_binding and (set(manifest) & binding_fields != binding_fields
                or manifest.get("purpose") != "source_review" or manifest.get("diagnostic_only") is not False
                or manifest.get("check_status") != "passed" or not isinstance(manifest.get("check_report_sha256"), str)
                or not _is_sha256(manifest["check_report_sha256"])):
            raise ValueError("candidate geometry check binding is incomplete or invalid")
    else:
        raise ValueError("candidate geometry evidence purpose is invalid")
    records = manifest.get("images")
    if not isinstance(records, list) or len(records) != len(value.images):
        raise ValueError("candidate geometry image manifest is incomplete")
    for image, record in zip(value.images, records):
        if (image.mime_type != "image/png" or not image.data.startswith(b"\x89PNG\r\n\x1a\n") or not isinstance(record, dict)
                or record.get("name") != image.name or record.get("sha256") != hashlib.sha256(image.data).hexdigest()
                or record.get("kind") not in ("orthographic", "section", "isometric")):
            raise ValueError("candidate geometry image identity or projection kind is invalid")
        try:
            with Image.open(io.BytesIO(image.data)) as decoded:
                if decoded.format != "PNG" or min(decoded.size) <= 0:
                    raise ValueError("candidate projection is not a readable PNG")
                decoded.verify()
        except Exception as exc:
            raise ValueError("candidate projection PNG could not be decoded") from exc
    if not any(r["kind"] == "orthographic" for r in records):
        raise ValueError("candidate geometry evidence needs an actual orthographic view")
    return value


class PatchEdit(_Strict):
    action: Literal["replace", "insert", "delete"]
    id: str = Field(min_length=1, max_length=60)
    after_id: str | None = None
    value: dict[str, Any] | None = None


class FindingCoverage(_Strict):
    finding_id: str = Field(min_length=1, max_length=100)
    status: Literal["proposed", "trial", "blocked"] = Field(description=
        "proposed: complete repair intent; trial: executable targeted construction attempt, possibly incomplete; "
        "blocked: no executable attempt. For either executable intent, each finding needs a real edit related to "
        "its directly named features, not an edit to every feature. None is a resolution or acceptance verdict.")
    op_edit_ids: list[str] = Field(max_length=64)
    requirement_edit_ids: list[str] = Field(max_length=64)
    reason: str = Field(min_length=1, max_length=2000)


class DrawingCandidatePatch(_Strict):
    status: Literal["patch"]
    base_candidate_sha256: str = Field(min_length=64, max_length=64)
    target_feature_ids: list[str] = Field(min_length=1, max_length=32)
    op_edits: list[PatchEdit] = Field(max_length=64)
    requirement_edits: list[PatchEdit] = Field(max_length=64)
    feature_bindings: list[SourceFeatureBinding] = Field(max_length=32)
    assumptions_append: list[str] = Field(max_length=32)
    changes: list[str] = Field(max_length=64)
    # Legacy pure merging remains readable; the live source-patch gate requires full coverage.
    finding_coverage: list[FindingCoverage] = Field(default_factory=list, max_length=64)


class PatchFormatError(ValueError):
    """Malformed patch content, kept separate from rejected base/scope/ownership changes."""
    def __init__(self, problems: list[dict[str, Any]], rejected_patch: Any):
        self.problems = problems
        self.rejected_patch = rejected_patch
        super().__init__("; ".join(f"{p['path']}: {p['message']}" for p in problems[:12]))


class PatchBlockedError(PatchFormatError):
    """An authenticated empty blocker; existing corrective limits apply, but it is not malformed JSON."""


class PatchGeometryError(PatchFormatError):
    """All edit failures are complete server-measured geometric preflight diagnoses."""


def patch_format_problems(exc: ValidationError, prefix: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    from app.cad.sketch_diagnostics import SKETCH_PREFLIGHT_CODE, validate_sketch_diagnostic

    problems = []
    for error in exc.errors(include_url=False, include_input=False, include_context=True):
        problem = {"path": ".".join(map(str, prefix + tuple(error["loc"]))), "code": error["type"],
                   "message": error["msg"]}
        if error["type"] == SKETCH_PREFLIGHT_CODE:
            try:
                # Never propagate arbitrary exception context, model-authored objects or non-finite measurements.
                context = error.get("ctx")
                if not isinstance(context, dict) or set(context) != {"message", "diagnostic"}:
                    raise ValueError("unknown geometric preflight error context")
                problem["geometry_diagnostic"] = validate_sketch_diagnostic(context["diagnostic"])
            except (ValueError, TypeError):
                problem["geometry_diagnostic_unavailable"] = "invalid_server_context"
        problems.append(problem)
    return problems


def _raise_patch_validation(problems: list[dict[str, Any]], rejected_patch: Any) -> None:
    from app.cad.sketch_diagnostics import SKETCH_PREFLIGHT_CODE

    geometry = [p.get("geometry_diagnostic") for p in problems]
    # The complete errors remain visible. Only optional measurement records are withheld on overflow;
    # an overflow cannot qualify for a geometric correction or weaken the original validation result.
    if len(problems) > 4 or len(json.dumps(geometry, allow_nan=False).encode("utf-8")) > 16_384:
        for problem in problems:
            if "geometry_diagnostic" in problem:
                del problem["geometry_diagnostic"]
                problem["geometry_diagnostic_unavailable"] = "aggregate_record_limit"
    geometry_only = bool(problems) and all(p.get("code") == SKETCH_PREFLIGHT_CODE
        and p.get("geometry_diagnostic", {}).get("status") == "measured" for p in problems)
    raise (PatchGeometryError if geometry_only else PatchFormatError)(problems, rejected_patch)


def geometric_preflight_scope_problems(patch: DrawingCandidatePatch, candidate: dict[str, Any],
                                       merged: dict[str, Any], findings: list[dict[str, Any]],
                                       bindings: list[SourceFeatureBinding], *, plan: DrawingModelPlan,
                                       sequence_candidate: dict[str, Any] | None = None,
                                       prior_sequence_candidate: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Authenticate correction eligibility without pretending an invalid entity passed full coverage.

    The ordinary coverage gate still runs after a valid reply. This earlier check only prevents mixed
    ownership/coverage defects from borrowing a source slot because another field has a geometric error.
    """
    problems = []

    def problem(path: str, message: str) -> None:
        problems.append({"path": path, "code": "geometry_preflight_scope", "message": message})

    # A bad profile prevents Pydantic's enclosing after-validators from running. Reuse the
    # existing sequence/binding validators over metadata-only views; never substitute a
    # valid profile or construct a pretend ModelSpec/geometry for this rejected candidate.
    from types import SimpleNamespace
    from app.cad.ops import BODY_TYPES, MAX_OPS
    from app.cad.sketch import PlaneSpec

    sequence_candidate = sequence_candidate or merged
    sequence = []
    try:
        if len(sequence_candidate["ops"]) > MAX_OPS:
            raise ValueError("operation list exceeds the existing ModelSpec limit")
        for raw in sequence_candidate["ops"]:
            try:
                sequence.append(_PATCH_OPERATION.validate_python(raw))
            except ValidationError as exc:
                errors = patch_format_problems(exc)
                if not errors or not all(e.get("geometry_diagnostic", {}).get("status") == "measured" for e in errors):
                    raise ValueError("incomplete operation metadata for preflight scope") from exc
                suppressed = raw.get("suppressed", False)
                mode = raw.get("mode", "add")
                if type(suppressed) is not bool or (raw["type"] in BODY_TYPES and mode not in {"new", "add", "subtract", "intersect"}):
                    raise ValueError("ambiguous operation sequence metadata")
                plane = TypeAdapter(PlaneSpec).validate_python(raw["plane"]) if "plane" in raw else None
                sequence.append(SimpleNamespace(id=raw["id"], type=raw["type"], mode=mode,
                    suppressed=suppressed, plane=plane))
        structure = SimpleNamespace(base=sequence_candidate.get("base"), ops=sequence)
        ModelSpec._check_sequence(structure)
        req_metadata = []
        for raw in merged["requirements"]:
            try:
                req_metadata.append(_PATCH_REQUIREMENT.validate_python(raw))
            except ValidationError as exc:
                errors = patch_format_problems(exc)
                if not errors or not all(e.get("geometry_diagnostic", {}).get("status") == "measured" for e in errors):
                    raise ValueError("incomplete requirement metadata for preflight scope") from exc
                req_metadata.append(SimpleNamespace(id=raw["id"], kind=raw["kind"]))
        validate_bindings(merged["source_feature_map"], plan, structure, req_metadata)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        problem("merged_candidate", "Preflight correction has unresolved sequence or binding structure: " + str(exc))

    op_edits, req_edits = {e.id: e for e in patch.op_edits}, {e.id: e for e in patch.requirement_edits}
    old_ops = {o["id"]: o for o in candidate["ops"]}
    # Compare the same validation-only operation frame used by the normal validator. In a
    # fresh no-base run, omitted/add first-body mode is effectively new on both sides.
    # Raw candidate/patch objects still determine identity, authorization and actual edits.
    prior_comparison_ops = {o["id"]: o for o in (prior_sequence_candidate or candidate)["ops"]}
    comparison_ops = {o["id"]: o for o in sequence_candidate["ops"]}
    available_ops, available_reqs = {o["id"] for o in merged["ops"]}, {r["id"] for r in merged["requirements"]}
    for index, binding in enumerate(patch.feature_bindings):
        if (len(set(binding.op_ids)) != len(binding.op_ids) or len(set(binding.requirement_ids)) != len(binding.requirement_ids)
                or not set(binding.op_ids) <= available_ops or not set(binding.requirement_ids) <= available_reqs):
            problem(f"feature_bindings.{index}", "Preflight correction cannot retain unknown, deleted or duplicate entity references")
    coverage_ids = [c.finding_id for c in patch.finding_coverage]
    if len(set(coverage_ids)) != len(coverage_ids) or set(coverage_ids) != {f["finding_id"] for f in findings}:
        problem("finding_coverage", "Cover every active server finding exactly once")
    owners, updated = {b.feature_id: b for b in bindings}, {b.feature_id: b for b in patch.feature_bindings}
    by_id = {f["finding_id"]: f for f in findings}
    for index, coverage in enumerate(patch.finding_coverage):
        path = f"finding_coverage.{index}"
        if coverage.status not in {"proposed", "trial"} or not coverage.reason.strip():
            problem(path, "Only an explained geometric proposal or trial can receive preflight correction")
        if (len(set(coverage.op_edit_ids)) != len(coverage.op_edit_ids)
                or len(set(coverage.requirement_edit_ids)) != len(coverage.requirement_edit_ids)
                or not set(coverage.op_edit_ids) <= op_edits.keys()
                or not set(coverage.requirement_edit_ids) <= req_edits.keys()):
            problem(path, "Coverage links must name unique real edits in this rejected patch")
        finding = by_id.get(coverage.finding_id)
        if finding is None:
            continue
        related = set()
        for feature in finding["feature_ids"]:
            old = owners.get(feature)
            if old is None:
                problem(path, "Unavailable diagnosed feature owner")
                continue
            related.update(old.op_ids)
            new = updated.get(feature, old)
            related.update(i for i in new.op_ids if i not in old_ops and i in op_edits and op_edits[i].action == "insert")
        linked_change = False
        for ident in set(coverage.op_edit_ids) & related:
            edit = op_edits[ident]
            before = prior_comparison_ops.get(ident)
            after = comparison_ops.get(ident) if edit.action != "delete" else None

            def geometry(op: dict[str, Any] | None) -> Any:
                if op is None:
                    return None
                try:
                    normalized = _PATCH_OPERATION.validate_python(op).model_dump(mode="json")
                except ValidationError as exc:
                    errors = patch_format_problems(exc)
                    if not errors or not all(e.get("geometry_diagnostic", {}).get("status") == "measured" for e in errors):
                        problem(path, "A linked edit has unavailable or non-geometric validation errors")
                        return None
                    # A valid server base cannot contain this same invalid profile. The raw change is
                    # relevant only for an actually measured invalid operation, never a valid default/label edit.
                    return ("invalid_geometry", {k: v for k, v in op.items() if k not in {"id", "label"}})
                return ("valid", {k: v for k, v in normalized.items() if k not in {"id", "label"}})

            if geometry(before) != geometry(after):
                linked_change = True
        if not linked_change:
            problem(path, "A geometric preflight proposal needs an actual related geometric edit")
    return problems


_PATCH_OPERATION = TypeAdapter(Operation)
_PATCH_REQUIREMENT = TypeAdapter(Requirement)


def identified_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Server repair identifiers, deliberately separate from drawing evidence identifiers."""
    result = []
    for index, finding in enumerate(findings):
        content = {k: v for k, v in finding.items() if k != "finding_id"}
        content.setdefault("correction_kind", "geometry")
        content.setdefault("prior_finding_ids", [])
        digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()[:16]
        result.append({**content, "finding_id": f"FND-{index + 1:03d}-{digest}"})
    return result


MATERIAL_NEIGHBOUR_MM = 0.5
_MEASURED_AT = re.compile(r"\bat \((-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?), (-?\d+(?:\.\d+)?)\)")


def material_neighbours(message: str, candidate: dict[str, Any], bindings: Iterable[SourceFeatureBinding]) -> set[str]:
    """Features whose declared body or removal lies within ``MATERIAL_NEIGHBOUR_MM`` of a point the checker measured
    in ``message``: the material there depends on them. No measured point, or any geometry error, adds nothing."""
    points = [tuple(float(v) for v in m.groups()) for m in _MEASURED_AT.finditer(message or "")][:8]
    if not points:
        return set()
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from ..cad import conformance_w3 as w3
    from ..cad.requirements import parse_requirements

    reqs: dict[str, Any] = {}
    for raw in candidate.get("requirements") or []:
        try:
            req = parse_requirements([raw])[0]
        except Exception:  # noqa: BLE001 - an unparsable requirement gives no geometric evidence
            continue
        reqs[req.id] = req
    vertices = [BRepBuilderAPI_MakeVertex(gp_Pnt(*p)).Vertex() for p in points]
    near: set[str] = set()
    for binding in bindings:
        for rid in binding.requirement_ids:
            req = reqs.get(rid)
            if req is None or req.kind not in GEOMETRIC_KINDS or binding.feature_id in near:
                continue
            try:
                solids = ([BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*entry), gp_Dir(*req.direction)), req.diameter / 2,
                                                    req.depth if not req.through and req.depth else 1000.0).Shape()
                           for entry in req.entries] if req.kind == "hole"
                          else [shape.solid(1000.0) for shape in w3.shapes_of([req])])
            except Exception:  # noqa: BLE001 - a body the reference cannot build gives no evidence here
                continue
            for solid in solids:
                for vertex in vertices:
                    distance = BRepExtrema_DistShapeShape(vertex, solid)
                    if distance.IsDone() and distance.Value() <= MATERIAL_NEIGHBOUR_MM:
                        near.add(binding.feature_id)
    return near


def validate_finding_coverage(patch: DrawingCandidatePatch, findings: list[dict[str, Any]],
                              candidate: dict[str, Any], plan: DrawingModelPlan,
                              bindings: list[SourceFeatureBinding], *, failure_stage: str) -> None:
    """Every active item needs real repair intent; only actual full checks/review can resolve it."""
    problems: list[dict[str, Any]] = []

    def problem(path: str, message: str) -> None:
        problems.append({"path": path, "code": "finding_coverage", "message": message})

    expected = {f["finding_id"] for f in findings}
    coverage_ids = [c.finding_id for c in patch.finding_coverage]
    if len(set(coverage_ids)) != len(coverage_ids) or set(coverage_ids) != expected:
        problem("finding_coverage", "Cover every server finding_id exactly once; no missing, duplicate or unknown IDs")
    op_edits = {e.id: e for e in patch.op_edits}
    req_edits = {e.id: e for e in patch.requirement_edits}
    old_ops = {op["id"]: op for op in candidate["ops"]}
    old_reqs = {req["id"]: req for req in candidate["requirements"]}
    actual_req_edits = {ident for ident, edit in req_edits.items() if edit.action in {"delete", "insert"}
        or _PATCH_REQUIREMENT.validate_python(old_reqs[ident]).model_dump(mode="json")
        != _PATCH_REQUIREMENT.validate_python(edit.value).model_dump(mode="json")}

    def geometry(op: dict[str, Any]) -> dict[str, Any]:
        normalized = _PATCH_OPERATION.validate_python(op).model_dump(mode="json")
        return {k: v for k, v in normalized.items() if k not in {"id", "label"}}

    geometric_edits: set[str] = set()
    actual_op_edits: set[str] = set()
    for ident, edit in op_edits.items():
        before = old_ops.get(ident)
        after = edit.value if edit.action != "delete" else None
        before_active = before is not None and not before.get("suppressed", False)
        after_active = after is not None and not after.get("suppressed", False)
        if before is None or after is None or (_PATCH_OPERATION.validate_python(before).model_dump(mode="json")
                != _PATCH_OPERATION.validate_python(after).model_dump(mode="json")):
            actual_op_edits.add(ident)
        if (before_active != after_active or (before_active and after_active and geometry(before) != geometry(after))):
            geometric_edits.add(ident)
    owners = {b.feature_id: b for b in bindings}
    updated = {b.feature_id: b for b in patch.feature_bindings}
    feature_ids = {f.id for f in plan.features}
    by_id = {f["finding_id"]: f for f in findings}
    for index, coverage in enumerate(patch.finding_coverage):
        path = f"finding_coverage.{index}"
        if coverage.status == "blocked":
            problem(path + ".status", "A blocked finding cannot apply a partial candidate: " + coverage.reason)
        if not coverage.reason.strip():
            problem(path + ".reason", "Explain the proposed repair or blocker")
        if (len(set(coverage.op_edit_ids)) != len(coverage.op_edit_ids)
                or len(set(coverage.requirement_edit_ids)) != len(coverage.requirement_edit_ids)
                or not set(coverage.op_edit_ids) <= set(op_edits)
                or not set(coverage.requirement_edit_ids) <= set(req_edits)):
            problem(path, "Coverage must link unique real operation/requirement edits in this patch")
        if coverage.status in {"proposed", "trial"} and not (coverage.op_edit_ids or coverage.requirement_edit_ids):
            problem(path, "A repair proposal needs actual edited entity IDs")
        finding = by_id.get(coverage.finding_id)
        if finding is None or coverage.status == "blocked":
            continue
        if failure_stage != "source_review":
            # A model-wide gate failure can name all features as its allowed repair scope. That
            # does not diagnose a defect in every feature or require unrelated geometry changes.
            # A measured discrepancy is also related to the features whose declared material or removal
            # lies at the point the checker measured (e.g. a neighbouring body at a loft's end section).
            located = set(finding["feature_ids"]) | material_neighbours(finding.get("message", ""), candidate, bindings)
            affected = [b for b in list(bindings) + patch.feature_bindings if b.feature_id in located]
            related_ops = {i for b in affected for i in b.op_ids}
            related_reqs = {i for b in affected for i in b.requirement_ids}
            if not (set(coverage.op_edit_ids) & related_ops & actual_op_edits
                    or set(coverage.requirement_edit_ids) & related_reqs & actual_req_edits):
                problem(path, "Gate feedback needs at least one actual related operation or requirement edit in its allowed owner scope")
            continue
        # A finding can describe contact or obstruction between several features.
        # Changing one removal may fix their final shared material without changing
        # each positive body's generating op. Intent never resolves that finding:
        # full actual checks and source/history review still decide its outcome.
        diagnosed = set(finding["feature_ids"])
        if any(i not in feature_ids or i not in owners for i in diagnosed):
            problem(path, "Finding references an unavailable interpreted feature")
        related_ops: set[str] = set()
        related_reqs: set[str] = set()
        for feature_id in diagnosed & feature_ids & owners.keys():
            old, new = owners[feature_id], updated.get(feature_id, owners[feature_id])
            related_ops.update(old.op_ids)
            related_reqs.update(old.requirement_ids)
            # New entities may represent the directly diagnosed feature. Merely
            # relabeling another existing owner's entity cannot make its edit direct.
            related_ops.update(i for i in new.op_ids if i not in old_ops and i in op_edits and op_edits[i].action == "insert")
            related_reqs.update(i for i in new.requirement_ids if i not in old_reqs and i in req_edits and req_edits[i].action == "insert")
        if finding.get("correction_kind", "geometry") == "semantic_note":
            if not set(coverage.requirement_edit_ids) & related_reqs & actual_req_edits:
                problem(path + ".requirement_edit_ids", "A semantic source finding needs an actual requirement edit directly related to its named features")
        elif not set(coverage.op_edit_ids) & related_ops & geometric_edits:
            problem(path + ".op_edit_ids", "A visible geometric finding needs an actual geometric operation edit directly related to its named features")
    if problems:
        raise PatchFormatError(problems, patch.model_dump(mode="json"))


def validate_bound_empty_blocked_patch(patch: DrawingCandidatePatch, candidate: dict[str, Any],
                                        plan: DrawingModelPlan, bindings: list[SourceFeatureBinding]) -> None:
    """Authenticate an unapplied blocker before bounded feedback, without admitting ordinary no-ops."""
    if patch.op_edits or patch.requirement_edits or not any(c.status == "blocked" for c in patch.finding_coverage):
        raise ValueError("only an empty blocked proposal can use blocker feedback")
    if patch.base_candidate_sha256 != candidate_sha256(candidate):
        raise ValueError("patch base candidate hash is stale or incorrect")
    targets = set(patch.target_feature_ids)
    if len(targets) != len(patch.target_feature_ids) or not targets <= {f.id for f in plan.features}:
        raise ValueError("patch has duplicate or unknown target features")
    by_feature = {b.feature_id: b for b in patch.feature_bindings}
    if len(by_feature) != len(patch.feature_bindings) or set(by_feature) != targets:
        raise ValueError("blocked patch must retain exactly the targeted feature bindings")
    for old in bindings:
        if old.feature_id in targets:
            new = by_feature[old.feature_id]
            if old.op_ids != new.op_ids or old.requirement_ids != new.requirement_ids:
                raise ValueError("an empty blocked patch cannot change operation or requirement ownership")


def validate_patch_entity_formats(patch: DrawingCandidatePatch) -> None:
    """Validate without replacing/coercing the original edit values or accepting source facts."""
    problems = []
    for key, edits, adapter in (("op_edits", patch.op_edits, _PATCH_OPERATION),
                                 ("requirement_edits", patch.requirement_edits, _PATCH_REQUIREMENT)):
        for index, edit in enumerate(edits):
            if edit.action == "delete" or edit.value is None:
                continue  # The original ID/scope/value contract rejects invalid deletion/null separately.
            try:
                adapter.validate_python(edit.value)
            except ValidationError as exc:
                problems.extend(patch_format_problems(exc, (key, index, "value")))
    if problems:
        _raise_patch_validation(problems, patch.model_dump(mode="json"))


def validate_merged_candidate_format(merged: dict[str, Any], rejected_patch: Any) -> None:
    """Cross-entity structure is checked before abandoning the last valid patch base."""
    problems = []
    try:
        ModelSpec.model_validate({"ops": merged["ops"]})
    except ValidationError as exc:
        problems.extend(patch_format_problems(exc, ("merged_candidate",)))
    try:
        RequirementList.validate_python(merged["requirements"])
    except ValidationError as exc:
        problems.extend(patch_format_problems(exc, ("merged_candidate", "requirements")))
    if problems:
        _raise_patch_validation(problems, rejected_patch)


def apply_candidate_patch(raw: Any, candidate: dict[str, Any], plan: DrawingModelPlan,
                          bindings: list[SourceFeatureBinding]) -> dict[str, Any]:
    patch = DrawingCandidatePatch.model_validate(raw)
    if patch.base_candidate_sha256 != candidate_sha256(candidate):
        raise ValueError("patch base candidate hash is stale or incorrect")
    targets = set(patch.target_feature_ids)
    if len(targets) != len(patch.target_feature_ids) or not targets <= {f.id for f in plan.features}:
        raise ValueError("patch has duplicate or unknown target features")
    if not patch.op_edits and not patch.requirement_edits:
        raise ValueError("patch makes no geometric or requirement change")
    owned = [b for b in bindings if b.feature_id in targets]
    allowed_ops = {i for b in owned for i in b.op_ids}
    allowed_reqs = {i for b in owned for i in b.requirement_ids}
    # Shared entities may only change when all affected features are declared as repair targets.
    if any((set(b.op_ids) & {e.id for e in patch.op_edits} or set(b.requirement_ids) & {e.id for e in patch.requirement_edits})
           for b in bindings if b.feature_id not in targets):
        raise ValueError("patch changes an entity shared with an untargeted feature")
    merged = copy.deepcopy(candidate)
    changed = False
    for key, edits, allowed in (("ops", patch.op_edits, allowed_ops), ("requirements", patch.requirement_edits, allowed_reqs)):
        items = merged.get(key)
        if not isinstance(items, list) or len({v.get("id") for v in items}) != len(items):
            raise ValueError("candidate has no complete, unique operation/requirement list")
        if len({edit.id for edit in edits}) != len(edits):
            raise ValueError("patch repeats an operation/requirement edit")
        for edit in edits:
            index = next((i for i, v in enumerate(items) if v.get("id") == edit.id), None)
            if edit.action in ("replace", "delete") and (index is None or edit.id not in allowed):
                raise ValueError("patch edits an unknown or untargeted entity")
            if edit.action != "delete" and (edit.value is None or edit.value.get("id") != edit.id):
                raise ValueError("patch entity ID and complete replacement value differ")
            if edit.action == "replace":
                if edit.after_id is not None:
                    raise ValueError("replace patch cannot reorder an existing entity")
                changed |= items[index] != edit.value
                items[index] = copy.deepcopy(edit.value)
            elif edit.action == "delete":
                if edit.value is not None or edit.after_id is not None:
                    raise ValueError("delete patch cannot carry replacement data")
                items.pop(index)
                changed = True
            else:
                if index is not None:
                    raise ValueError("insert patch cannot reuse an existing entity ID")
                after = next((i for i, v in enumerate(items) if v.get("id") == edit.after_id), None)
                if edit.after_id is not None and after is None:
                    raise ValueError("insert patch has an unknown ordering anchor")
                items.insert(0 if edit.after_id is None else after + 1, copy.deepcopy(edit.value))
                changed = True
    if not changed:
        raise ValueError("patch did not change any operation or requirement")
    if len({b.feature_id for b in patch.feature_bindings}) != len(patch.feature_bindings):
        raise ValueError("patch repeats a feature binding")
    if {b.feature_id for b in patch.feature_bindings} != targets:
        raise ValueError("patch must update exactly the targeted feature bindings")
    by_feature = {b.feature_id: b.model_dump(mode="json") for b in bindings}
    by_feature.update({b.feature_id: b.model_dump(mode="json") for b in patch.feature_bindings})
    merged["source_feature_map"] = list(by_feature.values())
    merged["assumptions"] = list(merged.get("assumptions") or []) + patch.assumptions_append
    merged["changes"] = patch.changes
    inserted_ops = {edit.id for edit in patch.op_edits if edit.action == "insert"}
    inserted_reqs = {edit.id for edit in patch.requirement_edits if edit.action == "insert"}
    if (not inserted_ops <= {i for b in patch.feature_bindings for i in b.op_ids}
            or not inserted_reqs <= {i for b in patch.feature_bindings for i in b.requirement_ids}):
        raise ValueError("inserted entities must be bound to the declared repair features")
    if candidate_sha256(merged) == candidate_sha256(candidate):
        raise ValueError("patch did not change the candidate")
    return merged
