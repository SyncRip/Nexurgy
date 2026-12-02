"""Bind an untrusted repair candidate to the same failed request and exact drawings."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai import limits
from ..errors import AppError
from ..models import AiCall, AiOperation, FileVersion, NodeRun, User, WorkflowRun
from .assistant_refs import AiRefInput, normalize_ref

VISUAL = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def repair_limit(value: object) -> int | None:
    if value is not None and (type(value) is not int or not 0 <= value <= 2):
        raise AppError(422, "model_repair_invalid", "The checked draft repair limit must be an integer from 0 to 2.")
    return value


def candidate_hash(candidate: dict) -> str:
    try:
        encoded = json.dumps(candidate, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise AppError(422, "model_repair_invalid", "The repair candidate must be a finite JSON object.") from None
    if len(encoded) > limits.MATERIAL_TEXT_CHARS:
        raise AppError(422, "model_repair_too_large", "The complete repair candidate exceeds the input limit.",
                       {"max_chars": limits.MATERIAL_TEXT_CHARS, "chars": len(encoded)})
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _visual_refs(db: Session, user: User, project_id: uuid.UUID, target: dict | None, references: list[dict]) -> tuple[str, ...]:
    found = []
    for ref in [target, *references]:
        if not isinstance(ref, dict) or ref.get("kind") != "file_version":
            continue
        normalized = normalize_ref(db, user, project_id, AiRefInput.model_validate(ref))
        version = db.get(FileVersion, uuid.UUID(normalized["object_id"]))
        if version is not None and PurePath(version.original_name).suffix.lower() in VISUAL:
            if str(version.id) not in found:
                found.append(str(version.id))
    return tuple(found)  # source order fixes S1/S2 citation identities as well as exact versions


def bind(db: Session, user: User, project_id: uuid.UUID, target: dict | None, references: list[dict], repair: dict) -> dict:
    limit = repair_limit(repair.get("max_repairs"))
    try:
        identity = uuid.UUID(str(repair.get("source_operation_id")))
    except (ValueError, TypeError, AttributeError):
        raise AppError(422, "model_repair_invalid", "Select the exact failed modeling operation.") from None
    candidate = repair.get("candidate")
    if not isinstance(candidate, dict):
        raise AppError(422, "model_repair_invalid", "A complete untrusted modeling candidate is required.")
    digest = candidate_hash(candidate)
    old = db.get(AiOperation, identity)
    if old is None or old.user_id != user.id or old.project_id != project_id:
        raise AppError(404, "model_repair_unavailable", "The selected failed modeling operation is unavailable.")
    if (old.kind != "model_create" or old.status != "failed" or not target or target.get("kind") != "part"
            or str(target.get("object_id")) != str(old.part_id)
            or (old.request.get("target") or {}).get("kind") != "part"
            or str(old.request["target"].get("object_id")) != str(old.part_id)):
        raise AppError(422, "model_repair_scope_mismatch", "Repair must create a new result for the same failed model-create operation's part.")
    original = _visual_refs(db, user, project_id, old.request.get("target"), list(old.request.get("references") or []))
    current = _visual_refs(db, user, project_id, target, references)
    if not original or original != current:
        raise AppError(422, "model_repair_source_mismatch", "Repair must use exactly the same PDF/image file versions as the failed operation.")
    source = copy.deepcopy(old.request.get("human_source"))
    if not isinstance(source, dict) or not isinstance(source.get("text"), str):
        trigger = old.request.get("trigger") or {}
        if (old.request.get("parent_op_id") or old.request.get("root_op_id") not in (None, str(old.id))
                or trigger.get("type") in ("sub_agent", "confirmed", "design_choice")):
            raise AppError(422, "model_repair_source_unavailable", "The delegated request has no pinned original human source to repair.")
        source = {"operation_id": str(old.id), "message_id": str(old.message_id), "text": str(old.request.get("text") or "")}
    return {"source_operation_id": str(old.id), "candidate": copy.deepcopy(candidate), "draft_sha256": digest,
            "max_repairs": limit,
            "human_source": source,
            "manufacturing_base_revision_id": (old.request.get("tool_input") or {}).get("manufacturing_base_revision_id")}


def prepare(db: Session, user: User, operation: AiOperation) -> tuple[dict, dict, int | None] | None:
    repair = (operation.request.get("tool_input") or {}).get("model_repair")
    if repair is None:
        return None
    if operation.kind != "model_create":
        raise AppError(422, "model_repair_scope_mismatch", "Checked repair is an explicit model_create input.")
    bound = bind(db, user, operation.project_id, operation.request.get("target"), list(operation.request.get("references") or []), repair)
    if (operation.request.get("tool_input") or {}).get("manufacturing_base_revision_id") != bound["manufacturing_base_revision_id"]:
        raise AppError(422, "model_repair_scope_mismatch", "Repair must preserve the selected exact manufacturing stock.")
    if bound["draft_sha256"] != repair.get("draft_sha256"):
        raise AppError(422, "model_repair_invalid", "The repair candidate differs from its frozen hash.")
    return bound["candidate"], {"source_operation_id": bound["source_operation_id"], "draft_sha256": bound["draft_sha256"]}, bound["max_repairs"]


def last_failed_candidate(db: Session, user: User, operation: AiOperation) -> dict | None:
    """Select only a complete structured draft from this owned failed model node; never clipped text or review data."""
    if (operation.kind != "model_create" or operation.status != "failed" or operation.user_id != user.id
            or operation.run_id is None or operation.part_id is None):
        return None
    run = db.get(WorkflowRun, operation.run_id)
    nodes = ((run.graph_snapshot or {}).get("nodes") or []) if run is not None else []
    if (run is None or run.project_id != operation.project_id or run.created_by != user.id
            or run.part_id != operation.part_id or run.status != "failed"
            or len(nodes) != 1 or nodes[0].get("id") != "model" or nodes[0].get("type") != "model_3d"
            or (nodes[0].get("params") or {}).get("assistant_operation_id") != str(operation.id)
            or (run.graph_snapshot or {}).get("edges")):
        return None
    node = db.scalar(select(NodeRun).where(NodeRun.run_id == run.id, NodeRun.node_id == "model",
                                          NodeRun.node_type == "model_3d", NodeRun.status == "failed"))
    if node is None:
        return None
    calls = db.scalars(select(AiCall).where(AiCall.node_run_id == node.id,
        AiCall.purpose.in_(("reconstruct", "reconstruct_repair")), AiCall.status == "ok")
        .limit(13)).all()
    if len(calls) > 12:
        return None  # bounded selection cannot establish the newest call from a partial transaction batch
    from ..ai.modeling_agent import ReconstructReply
    from ..cad.sketch import normalize_reply_arcs
    complete = []
    for call in calls:
        response = call.response or {}
        candidate = response.get("data")
        finish = response.get("finish_reason")
        finish = finish.strip().lower() if isinstance(finish, str) else finish
        if (call.ai_operation_id not in (None, operation.id)
                or call.request.get("schema_name") != "partroute_reconstruct" or not call.request.get("attachments")
                or response.get("parse_error") or finish not in (None, "stop", "end_turn", "completed", "stop_sequence")
                or not isinstance(candidate, dict) or candidate.get("status") != "ops" or not candidate.get("requirements")):
            continue
        try:
            # malformed geometry JSON is regenerated; source disagreements are repaired; a rounding-level arc mismatch
            # is read as the agent reads it (normalized first, BHD1 WP08)
            ReconstructReply.model_validate(normalize_reply_arcs(candidate)[0])
        except (ValueError, TypeError):
            continue
        try:
            started = call.request.get("started_at")
            if not isinstance(started, str):
                return None
            timestamp = datetime.fromisoformat(started.replace("Z", "+00:00"))
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                return None
        except ValueError:
            return None
        complete.append((timestamp, call, candidate))
    if not complete or len({row[0] for row in complete}) != len(complete):
        return None  # created_at is transaction time and UUIDs are random: neither resolves missing/tied call times
    _, call, candidate = max(complete, key=lambda row: row[0])
    bound = bind(db, user, operation.project_id, operation.request.get("target"),
                 list(operation.request.get("references") or []),
                 {"source_operation_id": str(operation.id), "candidate": candidate})
    bound["source_ai_call_id"] = str(call.id)
    return bound
