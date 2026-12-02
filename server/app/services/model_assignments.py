"""Which model configuration holds each slot's ``default_for`` and the global default.

Moved from ``api/ai.py`` (``_set_routing``, routing R1 step 4) so a service can call it: ``services`` never imports
``app.api`` (the ``layers`` contract of ``server/pyproject.toml``). ``POST`` / ``PATCH /model-configs`` call
:func:`set_routing`; routing R1 calls :func:`claim_slot` when the list of a slot's owner kind is written
(``services/routing_lists.py``, design §8).

Lock order: the caller holds the routing advisory lock (``evaluation.locks.ROUTING_LOCK``) first; then the row being changed,
then every other configuration in id order. Old owners are cleared and flushed before the row claims a slot, so the partial
unique indexes (``uq_model_configs_default_<slot>``, ``uq_model_configs_global_default``) never see two owners. Neither
function bumps ``config_version`` or queues a probe: an assignment is not a connection change.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ModelConfigRow


def set_routing(db: Session, row: ModelConfigRow, *, default_for: Iterable[str] | None = None,
                is_default: bool | None = None) -> None:
    """Global advisory lock precedes row locks. Clear old owners before unique-index writes."""
    claimed = sorted(set(default_for)) if default_for is not None else list(row.default_for or [])
    others = db.scalars(select(ModelConfigRow).where(ModelConfigRow.id != row.id)
                        .order_by(ModelConfigRow.id).with_for_update()).all()
    for other in others:
        if is_default is True:
            other.is_default = False
        if default_for is not None:
            other.default_for = [p for p in (other.default_for or []) if p not in claimed]
    db.flush()
    row.default_for = claimed
    if is_default is not None:
        row.is_default = is_default


def claim_slot(db: Session, row: ModelConfigRow, slot: str) -> bool:
    """Move ``slot`` to ``row`` (``row.default_for`` gains it, its holder loses it). The caller holds the routing lock.
    Returns False and changes nothing when the row already holds the slot."""
    locked = db.scalar(select(ModelConfigRow).where(ModelConfigRow.id == row.id).with_for_update()
                       .execution_options(populate_existing=True))
    assert locked is not None
    current = list(locked.default_for or [])
    if slot in current:
        return False
    set_routing(db, locked, default_for=[*current, slot])
    return True
