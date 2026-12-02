"""Model stage (task 11-05-model-stage-layout): the preview GLBs a modeling record names (services/engine_previews.py)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import current_user
from ..services import engine_previews

router = APIRouter(tags=["ai"])


@router.get("/ai/operations/{operation_id}/engine/previews/{sha}.glb")
def engine_preview(operation_id: uuid.UUID, sha: str, user: User = Depends(current_user),
                   db: Session = Depends(get_db)) -> Response:
    """The bounded preview (GLB, face / edge ids = MapShapes numbers) of a candidate, heal output or diagnosed file the
    operation's modeling record names, with the operation's access; 409 feature_disabled while model_stage is off; 404
    for a hash the record does not name or a preview not stored (queued, or past its retention). A coarse level is
    replaced by the final one under the same hash: the client puts the reference's status in the query (``?v=``)."""
    data = engine_previews.serve(db, user, operation_id, sha)
    return Response(content=data, media_type=engine_previews.GLB,
                    headers={"Cache-Control": "private, max-age=31536000, immutable"})
