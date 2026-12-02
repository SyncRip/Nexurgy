"""Bounded defaults for long CAD requests; enclosing and explicit limits still win."""
from __future__ import annotations

#: One model request, and one main-agent turn (raised 2026-11-17 from 15 / 60 minutes). Through a slow gateway a
#: whole-design request of 10–40k output tokens took 5–15 minutes, and production turns ended with "the model request
#: exceeded its 900 s time limit" before the design was saved. Token, cost and step budgets still bound the work.
CAD_MODEL_CALL_S = 30 * 60
MAIN_TURN_S = 2 * 60 * 60
SPEC_EXTRACTION_S = 55 * 60
MAIN_QUEUE_STALE_S = 2 * MAIN_TURN_S
SHORT_STREAM_IDLE_S = 60.0
HEARTBEAT_S = 30.0


def stream_idle_seconds(timeout_s: float, override_s: float | None = None, *,
                        short_idle_s: float = SHORT_STREAM_IDLE_S) -> float:
    """Long reasoning can pause after metadata; a shorter request/idle override remains authoritative."""
    idle = override_s if override_s is not None else (CAD_MODEL_CALL_S if timeout_s > 10 * 60 else short_idle_s)
    return min(timeout_s, idle)


def first_token_seconds(wait_s: float | None, timeout_s: float) -> float | None:
    """Routing part B's first-token wait for a request capped at ``timeout_s`` (RT9): the covered step's wait
    (``ModelProvider.first_token_wait_s``) while the request's own limit is longer, else half that limit, so the cut
    fires before the plain timeout and the next step gets the rest. None (no hang cover): None, as before."""
    if wait_s is None:
        return None
    return wait_s if timeout_s > wait_s else timeout_s / 2
