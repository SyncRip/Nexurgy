"""Explicit, exact stock for a new machined part; never a cross-part history parent."""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from ..ai.modeling_agent import CurrentModel
from ..cad.ops import BODY_TYPES, ModelSpec, StepBase
from ..errors import AppError
from ..models import ModelRevision, Part, User
from ..storage import read_blob
from .assistant_refs import AiRefInput, normalize_ref


@dataclass(frozen=True)
class ManufacturingSeed:
    current: CurrentModel
    step_bytes: bytes
    provenance: dict[str, Any]


def revision(db: Session, user: User, project_id: uuid.UUID, revision_id: Any,
             references: list[dict]) -> ModelRevision:
    """The exact selected revision must already be among the request's frozen references."""
    try:
        identity = uuid.UUID(str(revision_id))
    except (TypeError, ValueError, AttributeError):
        raise AppError(422, "manufacturing_base_invalid", "Select an exact referenced model revision as manufacturing stock.") from None
    matching = [r for r in references if isinstance(r, dict) and r.get("kind") == "part_revision"
                and str(r.get("object_id")) == str(identity)]
    if not matching:
        raise AppError(422, "manufacturing_base_not_referenced", "The manufacturing base must be an exact part revision referenced by this request.")
    normalize_ref(db, user, project_id, AiRefInput(kind="part_revision", object_id=identity))
    rev = db.get(ModelRevision, identity)
    if rev is None or rev.status != "ready" or rev.mesh_only or not rev.step_sha or rev.errors:
        raise AppError(422, "manufacturing_base_unavailable", "The selected manufacturing base needs a successfully built exact STEP solid.")
    from .revisions import require_solid

    require_solid(rev, "manufacturing_base")
    if isinstance(rev.checks, dict) and any(isinstance(rev.checks.get(key), dict)
            and rev.checks[key].get("status") == "failed" for key in ("conformance", "source_fidelity")):
        raise AppError(422, "manufacturing_base_unavailable", "A model with a failed geometry or source check cannot be manufacturing stock.")
    return rev


def prepare(db: Session, user: User, operation: Any, part: Part) -> ManufacturingSeed | None:
    request = operation.request or {}
    identity = (request.get("tool_input") or {}).get("manufacturing_base_revision_id")
    if identity is None:
        return None
    if operation.kind != "model_create":
        raise AppError(422, "manufacturing_base_invalid", "Manufacturing stock is an explicit input to creating a new part.")
    rev = revision(db, user, operation.project_id, identity, list(request.get("references") or []))
    try:
        data, _ = read_blob(db, rev.step_sha)
    except FileNotFoundError:
        raise AppError(422, "manufacturing_base_unavailable", "The exact manufacturing base STEP is unavailable.") from None
    if hashlib.sha256(data).hexdigest() != rev.step_sha:
        raise AppError(422, "manufacturing_base_invalid", "The manufacturing stock differs from the selected revision's exact STEP.")
    record = {"revision_id": str(rev.id), "part_id": str(rev.part_id), "rev_no": rev.rev_no,
              "step_sha256": rev.step_sha, "selection": "explicit_exact_reference", "history_parent": False}
    from .verification import revision_assumptions, revision_verification
    upstream = revision_verification(rev, db)
    record["upstream_verification"] = {k: upstream[k] for k in ("status", "unverified", "pending_checks") if k in upstream}
    record["upstream_assumptions"] = revision_assumptions(rev)
    if isinstance(rev.checks, dict) and rev.checks.get("source_fidelity") is not None:
        record["upstream_source_fidelity"] = rev.checks["source_fidelity"]
    current = CurrentModel(spec=ModelSpec(base=StepBase(blob_sha256=rev.step_sha), ops=[]), metrics=rev.metrics,
                           holes=rev.holes or [], part_name=part.name, material=rev.material,
                           used_ids=["F-00", *[f"F-{n:02d}" for n in range(1, int(part.op_counter or 0) + 1)]])
    return ManufacturingSeed(current=current, step_bytes=data, provenance=record)


def problems(spec: ModelSpec, seed: ManufacturingSeed) -> list[str]:
    """A fixed stock may only lose material through the supported machining operations."""
    errors = []
    if spec.base != seed.current.spec.base:
        errors.append("The exact manufacturing STEP base must remain unchanged.")
    for op in spec.ops:
        if op.suppressed:
            continue
        if op.type in ("hole", "cut", "chamfer") or (op.type in BODY_TYPES and op.mode == "subtract"):
            continue
        errors.append(f"{op.id}: manufacturing stock supports material removal only; use holes, cuts, chamfers or subtract bodies.")
    return errors
