"""Administrator diagnostics (routing phase R0, owner decision RT2): the routing-readiness report.

``GET /admin/diagnostics/routing-readiness`` runs the seven read-only measures of ``services/routing_readiness.py`` and
returns them as one JSON object (envelope ``routing-readiness/1``), each measure with its own status. Administrators
only (401 without a token, 403 for anyone else); no feature flag (read-only; rollback is an image revert). The route
writes nothing: the report runs in a read-only transaction that is rolled back, and its second session is always
rolled back. No reply holds request or reply text, a key, a URL beyond a ``base_url`` host, a user's or a project's
name or a conversation id. Contract: ``.trellis/spec/backend/routing-readiness.md``.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import require_admin
from ..services import routing_readiness

router = APIRouter(prefix="/admin/diagnostics", tags=["diagnostics"])

#: Equal to ``routing_readiness.MEASURES`` (``tests/test_routing_readiness_api.py`` pins it).
Measure = Literal["hangs", "takeover-codes", "routes", "freeze-cost", "administrators", "running-requests",
                  "first-token"]


@router.get("/routing-readiness")
def routing_readiness_report(
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    measure: list[Measure] | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=routing_readiness.MAX_DAYS),
    freeze_repeats: int = Query(default=10, ge=0, le=routing_readiness.MAX_FREEZE_REPEATS),
) -> dict:
    """The report; a measure that timed out or failed is reported with its status, and the reply is still 200."""
    return routing_readiness.report(db, measures=measure, days=days, freeze_repeats=freeze_repeats,
                                    actor={"via": "api", "user_id": str(user.id)})
