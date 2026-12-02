"""Recheck a request's kept candidate (task 11-11 AC23; ``services/candidate_checkpoints.py``): check the exact stored
bytes again, named by their SHA-256 and, when the caller gives them, the spec and scope contract it expects. An assembly
definition's kept candidate (BHD1 C29/C30) is read and rechecked by its build (the assembly step's node run) and key."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import current_user
from ..services import candidate_checkpoints as svc

router = APIRouter(tags=["ai"])


class RecheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_step_sha256: str = Field(min_length=64, max_length=64)
    expected_spec_sha256: str | None = None
    expected_scope_contract_sha256: str | None = None


class DefinitionRecheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_candidate_sha256: str = Field(min_length=64, max_length=64)


@router.get("/assembly-builds/{build_id}/definitions/{key}/candidate")
def definition_candidate(build_id: uuid.UUID, key: str, user: User = Depends(current_user),
                         db: Session = Depends(get_db)) -> Response:
    """BHD1 C29: the kept candidate STEP of a definition of the assembly build of node run ``build_id``."""
    data, sha = svc.definition_candidate(db, user, build_id, key)
    return Response(content=data, media_type="model/step", headers={
        "X-Content-SHA256": sha, "Cache-Control": "private, no-store",
        "Content-Disposition": f'attachment; filename="{"".join(c for c in key if c.isalnum() or c in "-_") or "definition"}-candidate.step"'})


@router.post("/assembly-builds/{build_id}/definitions/{key}/recheck")
def recheck_definition(build_id: uuid.UUID, key: str, body: DefinitionRecheckIn, user: User = Depends(current_user),
                       db: Session = Depends(get_db)) -> dict:
    """BHD1 C30: check the definition's kept candidate again (0 CAD modeling, 0 model calls; the run is appended)."""
    run = svc.recheck_definition(db, user, build_id, key, expected_sha256=body.expected_candidate_sha256)
    db.commit()
    return run


@router.post("/assembly-builds/{build_id}/definitions/{key}/promote")
def promote_definition(build_id: uuid.UUID, key: str, body: DefinitionRecheckIn, user: User = Depends(current_user),
                       db: Session = Depends(get_db)) -> dict:
    """BHD1 C30 (AC27-P3): save the definition's kept candidate as a new part revision (source ``recheck``) once its
    latest recheck passed: the stored bytes, 0 CAD modeling, 0 model calls; 409 ``recheck_not_passed`` otherwise."""
    saved = svc.promote_definition(db, user, build_id, key, expected_sha256=body.expected_candidate_sha256)
    db.commit()
    return saved


@router.post("/ai/operations/{operation_id}/engine/best/recheck")
def recheck_best(operation_id: uuid.UUID, body: RecheckIn, user: User = Depends(current_user),
                 db: Session = Depends(get_db)) -> dict:
    run = svc.recheck(db, user, operation_id, expected={
        "step_sha256": body.expected_step_sha256, "spec_sha256": body.expected_spec_sha256,
        "scope_contract": body.expected_scope_contract_sha256})
    db.commit()
    return run
