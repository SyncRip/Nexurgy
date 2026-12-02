"""Administrator routes of model routing R1 (``.trellis/tasks/11-18-routing-lists-and-settings/design.md`` §9): the final
fallback and the settings versions, each routed kind's ordered allowed list, their history and undo; and of routing R2
(``.trellis/tasks/11-18-routing-frozen-chains-and-takeover/design.md`` §7.2): the takeover switch (and, with part B, the
hang-cover switch) in the settings write and the served view ``GET /served`` (``services/routing_served.py``: metadata only, an allow-list serializer);
and of routing R4 (``.trellis/tasks/archive/2026-11/11-18-routing-proposals/design.md`` §7-§9): the proposal switch and the quiet period
in the settings write, and the proposals (``services/routing_proposals.py``): their list, one with ``now``, approve and
decline.

Every route needs an administrator (401 / 403 first, with the flag on or off), then the flag ``routing`` (409
``feature_disabled``). The service (``services/routing_lists.py``) takes the routing lock, checks ``expected_version`` and the
models, writes one version and one audit row, and never commits: a write route commits once after it; a read route never
commits (``services.ai.to_config`` may create the environment fingerprint salt row in the request's session; it is rolled
back with it). A route loads no ``model_configs`` row before the service holds the lock (``model_assignments.set_routing``
locks the other rows without ``populate_existing``). Approve is the one route that commits before an error: the supersede
of its recheck (``ProposalRefused.commit``), then the 409.

The request models answer 422 (``validation_error``) for an extra field, a switch that is not a JSON boolean
(``takeover_enabled`` optional since R2, ``hang_cover_enabled`` since R2 part B, ``proposals_enabled`` since R4), a quiet
period that is not an integer of 3600-2592000 or null (R4; absent keeps version n's value, null sets "the kind's window"),
a missing or blank reason, more than 32 ids or the same id twice, before the service's own
``invalid_reason`` / ``too_many_entries`` / ``duplicate_model_config`` (kept for other callers). Replies hold ids, versions,
labels, provider kinds, model ids, route ids, codes, the author's name and the administrator's reason; never a key, a key
prefix, a ``base_url``, a host or an environment variable name. Model names reach administrators only (these routes).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import require_admin
from ..services import feature_flags as features
from ..services import routing_lists, routing_proposals, routing_served

router = APIRouter(prefix="/admin/routing", tags=["routing"])

#: The administrator's reason for a write: 1-500 characters once surrounding spaces are stripped (stored on the version).
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
#: History pages: ``limit`` 1-100 (default 20); ``offset`` from 0 (a negative offset is a database error in the service).
HISTORY_PAGE, HISTORY_PAGE_MAX, HISTORY_OFFSET_MAX = 20, 100, 2_147_483_647
#: The served view's kind filter: the routed kinds (``routing_rules.ROUTED_KINDS``, pinned by a test).
RoutedKind = Literal["part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                     "design_planning", "spec_extraction"]
#: The quiet period in seconds (the ``routing_settings`` CHECK): a JSON integer only.
QuietPeriod = Annotated[int, Field(strict=True, ge=routing_lists.QUIET_PERIOD_MIN_S, le=routing_lists.QUIET_PERIOD_MAX_S)]


def routing_admin(user: User = Depends(require_admin)) -> User:
    """An administrator (401 / 403 from ``require_admin``), then the flag: 409 ``feature_disabled`` while it is off."""
    features.require_enabled("routing")
    return user


class ListIn(BaseModel):
    """A kind's whole ordered list (positions 1 and 2 are chain steps 1 and 2); ``[]`` removes the list."""

    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    config_ids: list[uuid.UUID] = Field(max_length=routing_lists.MAX_ENTRIES)
    reason: Reason

    @field_validator("config_ids")
    @classmethod
    def _distinct(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("a model configuration is named twice")
        return value


class UndoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    reason: Reason


class SettingsIn(BaseModel):
    """The final fallback (null clears it). Always stated, so a body that forgets it cannot clear the fallback. The takeover
    switch (routing R2), the hang-cover switch (R2 part B) and the proposal switch (R4) are optional: absent, version n's
    value is kept; a JSON boolean only. The quiet period (R4): absent keeps version n's value, null sets "the kind's
    window", else an integer of 3600-2592000 (read through ``model_fields_set``, never ``is None``)."""

    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    final_fallback_config_id: uuid.UUID | None
    takeover_enabled: bool | None = Field(default=None, strict=True)
    hang_cover_enabled: bool | None = Field(default=None, strict=True)
    proposals_enabled: bool | None = Field(default=None, strict=True)
    quiet_period_s: QuietPeriod | None = None
    reason: Reason


class ApproveIn(BaseModel):
    """What the proposal page showed: its evidence hash and the list version (design §7 steps 2 and 3)."""

    model_config = ConfigDict(extra="forbid")
    expected_evidence_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    expected_list_version: int = Field(ge=0)
    reason: Reason


class DeclineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Reason


# ------------------------------------------------------------------------------------------- the final fallback


@router.get("/settings")
def get_settings_view(user: User = Depends(routing_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The newest settings (version 0 when none), the final fallback's fit per kind and the slots lists set."""
    return routing_lists.settings_view(db)


@router.put("/settings")
def put_settings(body: SettingsIn, user: User = Depends(routing_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    out = routing_lists.write_settings(db, user, expected_version=body.expected_version,
                                       final_fallback_config_id=body.final_fallback_config_id, reason=body.reason,
                                       takeover_enabled=body.takeover_enabled,
                                       hang_cover_enabled=body.hang_cover_enabled,
                                       proposals_enabled=body.proposals_enabled,
                                       quiet_period_s=body.quiet_period_s if "quiet_period_s" in body.model_fields_set
                                       else routing_lists.KEEP)
    db.commit()
    return out


@router.post("/settings/undo")
def undo_settings(body: UndoIn, user: User = Depends(routing_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    out = routing_lists.undo_settings(db, user, expected_version=body.expected_version, reason=body.reason)
    db.commit()
    return out


@router.get("/settings/history")
def settings_history(limit: int = Query(HISTORY_PAGE, ge=1, le=HISTORY_PAGE_MAX),
                     offset: int = Query(0, ge=0, le=HISTORY_OFFSET_MAX), user: User = Depends(routing_admin),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    return routing_lists.history(db, routing_lists.SETTINGS, limit=limit, offset=offset)


# --------------------------------------------------------------------------------------------- the routed kinds


@router.get("/kinds")
def get_kinds(user: User = Depends(routing_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every routed kind's view and every configuration with its usability per kind (for the add selects)."""
    return routing_lists.kinds_view(db)


@router.get("/kinds/{kind}")
def get_kind(kind: str, user: User = Depends(routing_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    return routing_lists.kind_view(db, kind)


@router.put("/kinds/{kind}/list")
def put_kind_list(kind: str, body: ListIn, user: User = Depends(routing_admin),
                  db: Session = Depends(get_db)) -> dict[str, Any]:
    out = routing_lists.write_list(db, user, kind, expected_version=body.expected_version, config_ids=body.config_ids,
                                   reason=body.reason)
    db.commit()
    return out


@router.post("/kinds/{kind}/undo")
def undo_kind_list(kind: str, body: UndoIn, user: User = Depends(routing_admin),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    out = routing_lists.undo_list(db, user, kind, expected_version=body.expected_version, reason=body.reason)
    db.commit()
    return out


@router.get("/kinds/{kind}/history")
def kind_history(kind: str, limit: int = Query(HISTORY_PAGE, ge=1, le=HISTORY_PAGE_MAX),
                 offset: int = Query(0, ge=0, le=HISTORY_OFFSET_MAX), user: User = Depends(routing_admin),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    routing_lists.require_kind(kind)  # before the history read: "settings" is the settings' subject, not a kind
    return routing_lists.history(db, kind, limit=limit, offset=offset)


# ------------------------------------------------------------------------------------- what served (routing R2)


@router.get("/served")
def get_served(kind: RoutedKind | None = None, from_: datetime | None = Query(None, alias="from"),
               to: datetime | None = None, step: int | None = Query(None, ge=2, le=3),
               reason: str | None = Query(None, min_length=1, max_length=40),
               limit: int = Query(routing_served.PAGE, ge=1, le=routing_served.PAGE_MAX),
               offset: int = Query(0, ge=0, le=HISTORY_OFFSET_MAX), user: User = Depends(routing_admin),
               db: Session = Depends(get_db)) -> dict[str, Any]:
    """The takeovers of a period (default the last 7 days, at most 92; 422 ``invalid_period``), newest first, and the
    totals per routed kind; ``step`` filters on the step that took over (2 or 3). Metadata only (AC18)."""
    return routing_served.served_view(db, kind=kind, start=from_, end=to, step=step, reason=reason, limit=limit,
                                      offset=offset)


# ---------------------------------------------------------------------------------------- proposals (routing R4)


@router.get("/proposals")
def get_proposals(status: Literal["open", "answered", "all"] = "open", kind: RoutedKind | None = None,
                  limit: int = Query(routing_proposals.PAGE, ge=1, le=routing_proposals.PAGE_MAX),
                  offset: int = Query(0, ge=0, le=HISTORY_OFFSET_MAX), user: User = Depends(routing_admin),
                  db: Session = Depends(get_db)) -> dict[str, Any]:
    """Proposals newest first (``answered``: approved or declined), without their evidence, the total and the last check."""
    return routing_proposals.proposals_out(db, status=status, kind=kind, limit=limit, offset=offset)


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: uuid.UUID, user: User = Depends(routing_admin),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    """One proposal with its frozen evidence and ``now`` (the list version, the first model, the outcome at the newest
    check and the proposed model's readiness). Reads only; never the rankings (step 11, F5)."""
    return routing_proposals.proposal_view(db, proposal_id)


@router.post("/proposals/{proposal_id}/approve")
def approve_proposal(proposal_id: uuid.UUID, body: ApproveIn, user: User = Depends(routing_admin),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        out = routing_proposals.approve(db, user, proposal_id, expected_evidence_hash=body.expected_evidence_hash,
                                        expected_list_version=body.expected_list_version, reason=body.reason)
    except routing_proposals.ProposalRefused as exc:
        if exc.commit:  # the supersede (Q8): committed, then the 409
            db.commit()
        raise
    db.commit()
    return out


@router.post("/proposals/{proposal_id}/decline")
def decline_proposal(proposal_id: uuid.UUID, body: DeclineIn, user: User = Depends(routing_admin),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    out = routing_proposals.decline(db, user, proposal_id, reason=body.reason)
    db.commit()
    return out
