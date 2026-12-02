"""Scope contract of a part (task 11-11 AC21; ``services/scope_contracts.py``): read it, save its items (e.g. a run's
requirement table), and let a person grant or revoke item-level estimates / omissions. Every change names the head it
was made on (``expected_sha256``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ..cad import scope_contract as S
from ..db import get_db
from ..errors import bad_request
from ..models import User
from ..security import current_user
from ..services import scope_contracts as svc
from .parts import load_part

router = APIRouter(tags=["parts"])


class ItemsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_sha256: str | None = None
    items: list[dict[str, Any]] | None = None
    #: Take the items of the requirement table this modeling request of the part recorded, and the drawing it read as
    #: ``source``, instead of ``items`` / ``source``.
    operation_id: uuid.UUID | None = None
    #: The drawing the items cite (``services/scope_contracts.source_of``: ``{"file_version_ids": [...]}``).
    source: dict[str, Any] | None = None
    label: str | None = Field(default=None, max_length=300)
    general_tolerance: dict[str, str] | None = None


class AuthorizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_sha256: str
    statement: str = Field(min_length=1, max_length=1000)
    dispositions: dict[str, Literal["keep", "estimate", "omit", "non_negotiable"]] = Field(min_length=1)


class RevokeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_sha256: str
    statement: str = Field(min_length=1, max_length=1000)
    item_ids: list[str] = Field(min_length=1)


def _out(sealed: dict[str, Any] | None) -> dict[str, Any]:
    return {"contract": sealed, "effective": S.effective(sealed), "waivers": S.waivers(sealed),
            "mode": S.prompt_view(sealed)["mode"]}


@router.get("/parts/{part_id}/scope-contract")
def get_scope_contract(part_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    part, _ = load_part(db, user, part_id)
    return _out(svc.head(part))


@router.put("/parts/{part_id}/scope-contract")
def put_scope_contract(part_id: uuid.UUID, body: ItemsIn, user: User = Depends(current_user),
                       db: Session = Depends(get_db)) -> dict:
    if (body.items is None) == (body.operation_id is None) or (body.operation_id and body.source is not None):
        raise bad_request("scope_items_required", "give either items and their source, or the operation whose "
                          "requirement table (and the drawing it read) to use")
    items, source = body.items, body.source
    if body.operation_id is not None:
        table = svc.table_of_operation(db, user, body.operation_id, part_id)
        items, source = table["items"], table.get("source") or {}
    sealed = svc.save_items(db, user, part_id, expected_sha256=body.expected_sha256, items=items, source=source,
                            label=body.label, general_tolerance=body.general_tolerance)
    db.commit()
    return _out(sealed)


@router.post("/parts/{part_id}/scope-contract/authorizations")
def authorize_scope(part_id: uuid.UUID, body: AuthorizeIn, user: User = Depends(current_user),
                    db: Session = Depends(get_db)) -> dict:
    sealed = svc.authorize(db, user, part_id, expected_sha256=body.expected_sha256, statement=body.statement,
                           dispositions=body.dispositions)
    db.commit()
    return _out(sealed)


@router.post("/parts/{part_id}/scope-contract/revocations")
def revoke_scope(part_id: uuid.UUID, body: RevokeIn, user: User = Depends(current_user),
                 db: Session = Depends(get_db)) -> dict:
    sealed = svc.revoke(db, user, part_id, expected_sha256=body.expected_sha256, statement=body.statement,
                        item_ids=body.item_ids)
    db.commit()
    return _out(sealed)
