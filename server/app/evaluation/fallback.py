"""The API's evaluation fallback threads (scoring E2, design section 7.4): when no dedicated evaluation worker runs, the API's
own pool (role ``fallback``) takes redo and review jobs, and only while no user work waits.

* :func:`gate` is asked before every fallback claim: a ``dedicated`` presence row seen within :data:`WORKER_FRESH_S` ->
  ``worker_seen`` (the thread sleeps :data:`WORKER_SEEN_SLEEP_S`); else user work -> ``user_work`` (one fallback poll);
  else None: claim (``queue.claim(role="fallback")`` takes redo and review only).
* :func:`user_work_pending` is one statement of ``EXISTS`` sub-queries; the monitor of a running fallback job asks it every
  tick (``queue.monitor_tick``), and the job yields (back to the queue, its attempt given back) once user work appears.
  User work: a node run ``ready`` in a run neither paused nor cancel-requested, a node run ``running`` with a live lease,
  an operation ``pending`` or ``running`` refreshed within :data:`OPERATION_LIVE_S` (live turns beat every 30 s; one a
  crash left ``running`` stops blocking after 10 minutes), a recognition page ``queued`` or ``running`` with a live lease,
  a collaboration execution ``running`` with a live lease. Not work: an operation ``waiting_input``, a node run
  ``waiting_human`` or ``pending`` (it waits on upstream, maybe for good), a ``ready`` node of a paused or cancelled run.
* :func:`seen_worker` is the dedicated worker the gate sees (also the ``worker`` of ``GET /admin/evaluation/settings``).

Every function takes the caller's session (the pool and the monitor pass a control-pool session: 2 s statement timeout) and
writes nothing. Indexes: ``ix_node_runs_ready``, ``ix_drawing_recognition_pages_claim``, ``ix_ai_operations_active_updated``,
``ix_eval_workers_role_seen``; ``agent_executions`` is small and has no status index. Tests call these functions, the claim
and the monitor directly; no fallback thread starts under test.
"""

from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

#: A dedicated worker seen within this many seconds holds the fallback threads back (the health endpoint's freshness too).
WORKER_FRESH_S = 60.0
#: How long a fallback thread sleeps once it saw a dedicated worker.
WORKER_SEEN_SLEEP_S = 30.0
#: An operation ``pending`` or ``running`` refreshed within this many seconds is user work.
OPERATION_LIVE_S = 600.0

Gate = Literal["worker_seen", "user_work"]

_SEEN_WORKER = text(
    "SELECT worker_id, threads, cad_slots, GREATEST(extract(epoch FROM now() - seen_at), 0) AS seen_s FROM eval_workers"
    " WHERE role = 'dedicated' AND seen_at > now() - make_interval(secs => CAST(:fresh AS double precision))"
    " ORDER BY seen_at DESC, worker_id LIMIT 1")

_USER_WORK = text(
    "SELECT EXISTS (SELECT 1 FROM node_runs nr JOIN workflow_runs r ON r.id = nr.run_id"
    "               WHERE nr.status = 'ready' AND NOT r.paused AND NOT r.cancel_requested)"
    " OR EXISTS (SELECT 1 FROM node_runs WHERE status = 'running' AND lease_until > now())"
    " OR EXISTS (SELECT 1 FROM ai_operations WHERE status IN ('pending', 'running')"
    "            AND updated_at > now() - make_interval(secs => CAST(:live AS double precision)))"
    " OR EXISTS (SELECT 1 FROM drawing_recognition_pages"
    "            WHERE status = 'queued' OR (status = 'running' AND lease_until > now()))"
    " OR EXISTS (SELECT 1 FROM agent_executions WHERE status = 'running' AND lease_until > now())")


def seen_worker(db: Session) -> dict[str, Any] | None:
    """The newest ``dedicated`` presence row seen within :data:`WORKER_FRESH_S`: ``{worker_id, threads, cad_slots, seen_s}``
    (seconds since it was seen, by the database's clock); None when no dedicated worker is seen."""
    row = db.execute(_SEEN_WORKER, {"fresh": WORKER_FRESH_S}).mappings().one_or_none()
    if row is None:
        return None
    return {"worker_id": row["worker_id"], "threads": row["threads"], "cad_slots": row["cad_slots"],
            "seen_s": round(float(row["seen_s"]), 1)}


def user_work_pending(db: Session) -> bool:
    """Whether user work waits or runs anywhere in the deployment (the module docstring lists what counts). One statement."""
    return bool(db.scalar(_USER_WORK, {"live": OPERATION_LIVE_S}))


def gate(db: Session) -> Gate | None:
    """Before a fallback claim: ``worker_seen`` while a dedicated worker is seen, else ``user_work`` while user work waits,
    else None (claim)."""
    if seen_worker(db) is not None:
        return "worker_seen"
    if user_work_pending(db):
        return "user_work"
    return None
