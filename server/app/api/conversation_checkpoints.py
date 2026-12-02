"""Conversation checkpoints, rewind, edit-and-rerun and branches (task 11-05-conversation-checkpoints, parent design §7).

Thin routes over ``services/checkpoints.py``; owner-only like every conversation route (anyone else gets 404). Writes
need the ``conversation_checkpoints`` feature (409 ``feature_disabled`` after authorization); reads stay.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..ai import limits
from ..db import get_db
from ..errors import bad_request
from ..models import AiConversation, User
from ..security import current_user
from ..services import assistant as asst
from ..services import checkpoints as svc

router = APIRouter(tags=["assistant"])


class _MoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["models_and_conversation", "conversation_only"] = "models_and_conversation"
    # "<object_type>:<object_id>" → the head the person saw (a 409 rewind_conflict lists them); a moved head is a conflict.
    expected_heads: dict[str, str | None] | None = Field(default=None, max_length=500)
    # "<object_type>:<object_id>" → keep (current version) / restore (anyway) / skip, for objects changed elsewhere.
    choices: dict[str, Literal["keep", "restore", "skip"]] | None = Field(default=None, max_length=500)
    # RC09-A01: the preview's plan_sha256; 409 rewind_plan_changed (nothing stopped or written) when what the move would
    # change is no longer what the person was shown.
    expected_plan: str | None = Field(default=None, max_length=64)
    idempotency_key: str = Field(min_length=8, max_length=80)


class RewindIn(_MoveIn):
    to_seq: int = Field(ge=1)


class RerunIn(_MoveIn):
    text: str = Field(min_length=1, max_length=limits.MATERIAL_TEXT_CHARS)
    client_request_id: uuid.UUID
    execution_policy: Literal["standard", "turbo"] | None = None


def _out(db: Session, conversation_id: uuid.UUID, result: dict, **extra: object) -> dict:
    conv = db.get(AiConversation, conversation_id, populate_existing=True)
    assert conv is not None
    return {"result": result, **extra, "detail": asst.detail_out(db, conv)}


@router.post("/ai/conversations/{conversation_id}/rewind")
def rewind(conversation_id: uuid.UUID, body: RewindIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Back to before user message ``to_seq``: models (new versions) and conversation, or the conversation only.
    409 ``rewind_conflict`` (per-object choices), ``rewind_busy`` (stopped work still ending: send it again),
    ``rewind_plan_changed`` (not what the preview showed), ``message_not_in_view``, ``idempotency_conflict``."""
    result = svc.rewind(db, user, conversation_id, to_seq=body.to_seq, mode=body.mode, idempotency_key=body.idempotency_key,
                        choices=body.choices, expected_heads=body.expected_heads, expected_plan=body.expected_plan)
    db.commit()
    return _out(db, conversation_id, result)


@router.get("/ai/conversations/{conversation_id}/move-preview")
def move_preview(conversation_id: uuid.UUID, to_seq: int | None = Query(default=None, ge=1), branch: str | None = Query(default=None, max_length=40),
                 mode: Literal["models_and_conversation", "conversation_only"] = "models_and_conversation",
                 user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """RC09-A01: what a rewind to before ``to_seq`` (or a return to ``branch``; exactly one) would change, keep and ask
    about, its side effects and ``plan_sha256`` (the move's ``expected_plan``). Writes nothing."""
    if (to_seq is None) == (branch is None):
        raise bad_request("invalid_preview", "give exactly one of to_seq and branch")
    return svc.preview_move(db, user, conversation_id, mode=mode, to_seq=to_seq, branch=branch)


@router.post("/ai/conversations/{conversation_id}/messages/{seq}/rerun", status_code=201)
def rerun(conversation_id: uuid.UUID, seq: int, body: RerunIn, response: Response, user: User = Depends(current_user),
          db: Session = Depends(get_db)) -> dict:
    """Edit and rerun: rewind to before message ``seq``, then send the edited text on the new branch with that
    message's operation, references (following restored versions) and frozen options. Both steps are idempotent by key."""
    result, sent, created = svc.rerun(db, user, conversation_id, seq, text=body.text, client_request_id=body.client_request_id,
                                      execution_policy=body.execution_policy, mode=body.mode,
                                      idempotency_key=body.idempotency_key, choices=body.choices,
                                      expected_heads=body.expected_heads, expected_plan=body.expected_plan)
    response.status_code = 201 if created else 200
    return _out(db, conversation_id, result, send=sent)


@router.post("/ai/conversations/{conversation_id}/branches/{key}/activate")
def activate_branch(conversation_id: uuid.UUID, key: str, body: _MoveIn, user: User = Depends(current_user),
                    db: Session = Depends(get_db)) -> dict:
    """Return to a folded branch: its messages show again and its objects move to that branch's end state."""
    result = svc.activate(db, user, conversation_id, key[:40], mode=body.mode, idempotency_key=body.idempotency_key,
                          choices=body.choices, expected_heads=body.expected_heads, expected_plan=body.expected_plan)
    db.commit()
    return _out(db, conversation_id, result)


@router.get("/ai/conversations/{conversation_id}/branches/{key}")
def read_branch(conversation_id: uuid.UUID, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """A branch's messages as its view shows them (folded branches stay readable)."""
    return {"key": key, "messages": svc.branch_messages(db, user, conversation_id, key[:40])}
