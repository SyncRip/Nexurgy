"""The requester's comparison of live evaluation results (scoring E4, design sections 7 and 10; AC21, AC22).

Separate from the administrator's ``/admin/evaluation`` routes: here only the **requester** of a subject may read it,
while they can view its project and the flag ``evaluation`` is on. Anyone else, administrators included, gets 404, as does
every caller while the flag is off (never 409: the routes do not exist then); the requester gets 410
``evaluation_expired`` once the subject's details expired. Replies hold ids, labels, codes and numbers, never a model,
provider, configuration or which result served (``evaluation/compare.py``). Reads write nothing; a mark or a skip writes
only ``score_events`` rows and a ``mark_comment`` detail (step 8, AC23).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..db import get_db
from ..evaluation import compare
from ..models import User
from ..security import current_user

router = APIRouter(prefix="/evaluations", tags=["evaluations"])


class MarkIn(BaseModel):
    """A mark of one labelled result. ``value`` and the comment's length are checked after access (404 / 410 first)."""

    model_config = ConfigDict(extra="forbid")

    value: str
    comment: str | None = None
    token: str
    client_request_id: uuid.UUID


class SkipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: uuid.UUID


@router.get("/requests")
def list_requests(conversation_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """``{items: [{root_op_id, subjects: [subject id]}]}``: the requests of one of the user's conversations whose
    comparison is ready and waits for the user's marks (two or more results, one unmarked)."""
    return compare.conversation_requests(db, user, conversation_id)


@router.get("/requests/{root_op_id}")
def get_request(root_op_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """``{root_op_id, subjects: [{id, task_kind, request_kind, operation_id, state, expires_at, results, marked,
    reviews}]}``; a ready subject's ``results`` are ``[{label, status, check, files, mark, token}]`` in label order;
    ``reviews`` is null until every result has the user's mark (``skipped`` counts), then ``[{label, text}]``."""
    return compare.request_view(db, user, root_op_id)


@router.get("/subjects/{subject_id}/results/{label}/{name}")
def get_result_file(subject_id: uuid.UUID, label: str, name: str, user: User = Depends(current_user),
                    db: Session = Depends(get_db)) -> Response:
    """One file of a labelled result (``mesh.json``, ``model.glb``, ``model.step``; any other name 404, as an unknown
    label). The download name is ``result-<label>.<suffix>`` (the mesh is inline); no ``ETag`` (it would carry the
    content digest)."""
    f = compare.result_file(db, user, subject_id, label, name)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if f.download_name:
        headers["Content-Disposition"] = f'attachment; filename="{f.download_name}"'
    return Response(content=f.data, media_type=f.content_type, headers=headers)


@router.post("/subjects/{subject_id}/results/{label}/marks", status_code=201)
def post_mark(subject_id: uuid.UUID, label: str, body: MarkIn, response: Response, user: User = Depends(current_user),
              db: Session = Depends(get_db)) -> dict:
    """Mark a labelled result ``acceptable``, ``not_acceptable`` or ``cannot_tell`` (comment at most 500 characters):
    ``{mark: {label, value}, subject}``. 201 new; 200 when the ``client_request_id`` was already used for this result (the
    first mark; another value 409 ``idempotency_conflict``). 409 ``not_ready`` before the results are all in, 409
    ``subject_changed`` when ``token`` is not the result's; 422 ``invalid_mark`` / ``comment_too_long``."""
    out, created = compare.mark(db, user, subject_id, label, value=body.value, comment=body.comment, token=body.token,
                                client_request_id=body.client_request_id)
    db.commit()
    response.status_code = 201 if created else 200
    return out


@router.post("/subjects/{subject_id}/skip", status_code=201)
def post_skip(subject_id: uuid.UUID, body: SkipIn, response: Response, user: User = Depends(current_user),
              db: Session = Depends(get_db)) -> dict:
    """Mark every result the user has not marked ``skipped``: ``{skipped: [label], subject}``. 201 when one was written,
    200 when none was left (a repeat); 409 ``not_ready`` before the results are all in."""
    out, created = compare.skip(db, user, subject_id, client_request_id=body.client_request_id)
    db.commit()
    response.status_code = 201 if created else 200
    return out
