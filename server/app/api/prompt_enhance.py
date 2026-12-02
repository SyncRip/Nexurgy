"""Prompt enhancer API (task 11-05-prompt-enhancer, parent design §5): thin routes over services/prompt_enhance.py.

Behind the ``prompt_enhancer`` feature. Neither route sends a request: they write only an enhancement record. The send
itself is the ordinary ``POST /ai/conversations/{id}/messages`` with ``enhancement_id`` / ``scope_choices``
(:class:`ScopeChoicesIn`).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from ..ai import limits
from ..ai.tool_registry import ScopeOrientationArgs
from ..db import get_db
from ..models import User
from ..security import current_user
from ..services import prompt_enhance as svc
from ..services.assistant import MAX_REFERENCES, UNSET

router = APIRouter(tags=["assistant"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EnhanceIn(_Body):
    text: str = Field(min_length=1, max_length=limits.CHAT_TEXT_CHARS)
    # Omitted = the composer's target / every composer reference (as a send); null = none.
    target_key: str | None = Field(default=None, max_length=500)
    reference_keys: list[str] | None = Field(default=None, max_length=MAX_REFERENCES)
    # The interface language of questions and labels (the prompt follows the request's own language).
    locale: Literal["zh", "en"] | None = None


class ChooseIn(_Body):
    choice_id: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=80)


#: A length in mm: a finite number above zero (a string — "30 cm", "12 in" — another unit or a non-number is refused).
_Mm = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]


class ScopeChoicesIn(_Body):
    """The person's structured scope choices on a send (services/scope.py reads ``request["scope_choices"]``). RC-05
    (D5 / D6): the overall size L × W × H, the orientation (front and up axes of the model frame, Z up), a solid's
    thickness (never with a surface) and the material; an invalid value is a 422 before anything is written."""

    fidelity: Literal["display_concept", "functional_concept", "engineering"] | None = None
    structure: Literal["single_part", "assembly"] | None = None
    topology: Literal["solid", "surface"] | None = None
    deliverables: dict[Literal["drawings", "process", "quote"], Literal["included", "excluded"]] | None = None
    scale_mm: list[_Mm] | None = Field(default=None, min_length=3, max_length=3)
    orientation: ScopeOrientationArgs | None = None
    thickness_mm: _Mm | None = None
    material: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)] | None = None

    @model_validator(mode="after")
    def _solid_thickness(self) -> ScopeChoicesIn:
        if self.thickness_mm is not None and self.topology == "surface":
            raise ValueError("thickness_mm belongs to a solid; a surface is never thickened")
        return self


@router.post("/ai/conversations/{conversation_id}/enhance", status_code=201)
def enhance(conversation_id: uuid.UUID, body: EnhanceIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """enhancement/1 of the composer text: the rewritten prompt, its spans, up to three quick choices, the scope preview
    and warnings. Writes the enhancement record and its model calls only; nothing is sent."""
    out = svc.enhance(db, user, conversation_id, text=body.text,
                      target_key=body.target_key if "target_key" in body.model_fields_set else UNSET,
                      reference_keys=(body.reference_keys or []) if "reference_keys" in body.model_fields_set else UNSET,
                      locale=body.locale)
    db.commit()
    return out


@router.post("/ai/enhancements/{enhancement_id}/choose", status_code=201)
def choose(enhancement_id: uuid.UUID, body: ChooseIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """A quick choice: only the sentences it affects are rewritten; a new enhancement/1 (new id, ``parent_id``)."""
    out = svc.choose(db, user, enhancement_id, choice_id=body.choice_id, value=body.value)
    db.commit()
    return out
