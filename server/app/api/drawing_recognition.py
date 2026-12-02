"""Drawing recognition (task 10-29-drawing-recognition, design §5): page catalog, runs, page results, apply.

Everything is project-scoped: a non-member gets 404 for every id, including another project's file version, run or
document (A39); create / cancel / retry / apply need ``design``. GETs never start work and never write (N27); page
renders and results are private downloads. With the ``drawing_recognition`` flag off, create / retry / apply are 409
``feature_disabled`` while every read keeps working (A40).
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..errors import not_found
from ..models import DrawingDocument, DrawingRecognitionRun, User
from ..recognition import pipeline
from ..security import current_user, project_access
from ..services import drawing_documents as docs
from ..services import drawing_recognition as svc
from ..services import execution_policy as policy_svc
from ..services import feature_flags as features

router = APIRouter(tags=["drawing-recognition"])

PRIVATE = {"Cache-Control": "private, no-store"}


class ReadersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: bool = True


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_version_id: uuid.UUID
    pages: list[int] | None = Field(None, min_length=1, max_length=1000)  # page indexes; None = every page
    readers: ReadersIn = Field(default_factory=ReadersIn)
    execution_policy: Literal["standard", "turbo"] | None = None  # None: the project default
    # image sources only: a flat scan (default) or a photo, and the sheet size the person states (a photo needs one
    # for a trusted paper scale; without it the photo stays a draft)
    capture: pipeline.Capture | None = None
    sheet_size: pipeline.SheetSize | None = None


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pages: list[int] = Field(min_length=1, max_length=1000)


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: uuid.UUID | None = None
    base_version_id: uuid.UUID | None = None
    title: str | None = Field(None, min_length=1, max_length=200)
    number: str | None = Field(None, min_length=1, max_length=80)


def _run(db: Session, user: User, run_id: uuid.UUID, action: str = "view") -> DrawingRecognitionRun:
    run = db.get(DrawingRecognitionRun, run_id)
    if run is None:
        raise not_found("drawing recognition")
    project_access(db, user, run.project_id, action)  # non-members: 404 before anything is read
    return run


@router.get("/capabilities/drawing-recognition")
def capabilities(_: User = Depends(current_user)) -> dict:
    """The recognition profile (``profile.PROFILE_VERSION``; limits read from the code's constants) and the deployment flag."""
    return {**pipeline.get().profile(), "enabled": features.enabled(svc.FEATURE)}


@router.get("/projects/{project_id}/file-versions/{file_version_id}/drawing-pages")
def page_catalog(project_id: uuid.UUID, file_version_id: uuid.UUID, user: User = Depends(current_user),
                 db: Session = Depends(get_db)) -> dict:
    project_access(db, user, project_id)
    return svc.catalog(db, project_id, file_version_id)


@router.get("/projects/{project_id}/file-versions/{file_version_id}/drawing-pages/{index}.png")
def page_thumbnail(project_id: uuid.UUID, file_version_id: uuid.UUID, index: int, w: int = Query(320, ge=32, le=2048),
                   user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    project_access(db, user, project_id)
    return Response(content=svc.thumbnail(db, project_id, file_version_id, index, w), media_type="image/png", headers=PRIVATE)


@router.post("/projects/{project_id}/drawing-recognitions", status_code=201)
def create_run(project_id: uuid.UUID, body: RunIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    access = project_access(db, user, project_id, "design")
    features.require_choices(execution_policy=body.execution_policy)
    choice = policy_svc.resolve(db, project_id, body.execution_policy)
    run = svc.create_run(db, access, file_version_id=body.file_version_id, pages=body.pages, model_reader=body.readers.model,
                         execution_policy=choice.policy, capture=body.capture, sheet_size=body.sheet_size)
    policy_svc.record(db, user, project_id, choice, subject_type="drawing_recognition", subject_id=run.id,
                      action="drawing_recognition.create")
    db.commit()
    return svc.run_out(run, svc.pages_of(db, run))


@router.get("/projects/{project_id}/drawing-recognitions")
def list_runs(project_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    project_access(db, user, project_id)
    return svc.list_runs(db, project_id)


@router.get("/drawing-recognitions/{run_id}")
def get_run(run_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = _run(db, user, run_id)
    return svc.run_out(run, svc.pages_of(db, run))


@router.post("/drawing-recognitions/{run_id}/cancel")
def cancel_run(run_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = svc.cancel(db, _run(db, user, run_id, "design"), user)  # stopping work stays allowed with the flag off
    db.commit()
    return svc.run_out(run, svc.pages_of(db, run))


@router.post("/drawing-recognitions/{run_id}/retry")
def retry_pages(run_id: uuid.UUID, body: RetryIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = svc.retry(db, _run(db, user, run_id, "design"), user, body.pages)
    db.commit()
    return svc.run_out(run, svc.pages_of(db, run))


@router.get("/drawing-recognitions/{run_id}/pages/{index}/result")
def page_result(run_id: uuid.UUID, index: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    data = svc.public_result(svc.page_file(db, _run(db, user, run_id), index, "result"))  # F-P1: a reader's failure text
    return Response(content=data, media_type="application/json", headers=PRIVATE)


@router.get("/drawing-recognitions/{run_id}/pages/{index}/render.png")
def page_render(run_id: uuid.UUID, index: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    data = svc.page_file(db, _run(db, user, run_id), index, "render")
    return Response(content=data, media_type="image/png", headers=PRIVATE)


@router.post("/drawing-recognitions/{run_id}/apply", status_code=201)
def apply_run(run_id: uuid.UUID, body: ApplyIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = _run(db, user, run_id, "design")
    v, conflicts = svc.apply(db, run, user, document_id=body.document_id, base_version_id=body.base_version_id, title=body.title,
                             number=body.number)
    db.commit()
    doc = db.get(DrawingDocument, v.document_id)
    assert doc is not None
    return {**docs.document_out(db, doc, head=v, full=True), "recognition": {"run_id": str(run.id), "conflicts": conflicts}}
