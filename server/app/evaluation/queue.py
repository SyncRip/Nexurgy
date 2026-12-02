"""The evaluation queue (scoring E2, design section 5): a hand-written PostgreSQL queue of evaluation jobs (``eval_jobs``).

* **Enqueue** (:func:`enqueue`) runs in the caller's transaction: one ``INSERT ... ON CONFLICT (dedupe_key) DO NOTHING``, so
  a repeated enqueue writes nothing. Times come from ``clock_timestamp()`` (the statement's time), and the claim orders by
  ``(priority, enqueued_at, seq)``, so jobs enqueued one after another, also inside one transaction, are claimed in that
  order within a priority.
* **Claim** (:func:`claim`) is one short transaction on the control pool under the advisory try-lock
  ``locks.EVAL_CLAIM_LOCK``: count-then-claim is serial across processes, so the global parallel limit holds for the whole
  deployment; the limit is read at every claim. ``attempt + 1``, a new ``lease_token``.
* **Running**: a monitor (:class:`MonitorState`, :func:`monitor_tick`, one step with the clock passed in) reads the row,
  ends a cancel-requested job, yields a fallback job when user work appears, ends a job past its hard cap ``failed`` /
  ``hard_cap`` (never requeued: its executor may still run) and renews the lease. Every write of a running job is fenced on
  ``status = 'running'`` and its ``lease_token``: a write-back of a reclaimed or yielded attempt writes nothing.
* **Write-back** (:func:`complete`) runs the executor's ``write`` callback in the fenced transaction (business pool).
* **Yield** gives the claim's attempt back (``attempt - 1``): a yielded run is not an attempt; the third yield ends the job
  ``not_run`` / ``yielded``. Reclaim of an expired lease counts only runs that ended without a clean release.
* **Sweeps** (reclaim, maximum wait, presence pruning) use ``FOR UPDATE SKIP LOCKED`` sub-selects on the control pool.
* **Cancellation**: a settings write to ``primary_and_fallback`` ends queued redo jobs ``not_run`` / ``settings_off``; a
  model taken off a kind's list ends its queued redo and review jobs of that kind ``not_run`` / ``model_removed``; an
  administrator's cancel (or the expiry pass's, by subject) ends queued jobs ``cancelled``, asks running ones to stop and
  ends a running one whose lease passed. Lowering the limit touches no row.
* **Views** (:func:`job_out`, :func:`jobs_out`, :func:`queue_out`, :func:`workers_out`) are what the administrator's queue
  routes return: ids, numbers, codes and configuration labels, never ``params`` or the dedupe key.

No ``not_run`` reason is a model failure. ``params``, ``summary`` and ``error`` hold ids, numbers and codes only (strings at
most 200 characters), never request or reply text. Contract: ``.trellis/spec/backend/evaluation-queue.md``.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import control_scope, session_scope
from ..models import (
    EVAL_JOB_KINDS,
    EVAL_JOB_STATUSES,
    EVAL_KINDS,
    EVAL_NOT_RUN_REASONS,
    EVAL_WORKER_ROLES,
    EvalJob,
    ModelConfigRow,
    User,
)
from ..services.audit import audit
from . import settings as eval_settings
from .locks import EVAL_CLAIM_LOCK

log = logging.getLogger("partroute.evaluation")

#: Default priority per job kind, lower first (SD §6: served reviews 10 and reassessment 45 are passed by their callers).
PRIORITY = {"redo": 30, "review": 20, "fixed_case": 40, "reviewer_test": 50}
#: Hard cap per kind in seconds; a fixed case's is per step (``params.steps``, clamped 1-4, absent = 1).
HARD_CAP_S = {"redo": 1800, "review": 600, "fixed_case": 2400, "reviewer_test": 600}
MAX_STEPS = 4
#: Kinds a failed attempt may return to the queue for (``ExecResult.requeue_after_s``).
REQUEUE_KINDS = ("fixed_case", "reviewer_test")
#: Kinds that hold the process's CAD slot for their whole run (a test job holds it when ``params.cad`` is true).
CAD_KINDS = ("redo", "fixed_case")
#: The kinds the API's fallback threads may claim.
FALLBACK_KINDS = ("redo", "review")
#: The yield that makes ``yields`` reach this ends the job ``not_run`` / ``yielded``.
MAX_YIELDS = 3
#: ``deadline_at`` of a job that never expires (fixed cases, reviewer tests).
FAR_FUTURE = datetime(9999, 12, 31, tzinfo=UTC)
#: The longest string ``params`` and ``summary`` may hold.
MAX_PARAM_STRING = 200
#: ``eval_workers`` rows not seen for this long are pruned.
PRUNE_AFTER_S = 86400
#: Why a monitor stopped and interrupted its executor.
CAUSES = ("lost", "cancelled", "yielded", "hard_cap")
RESULT_STATUSES = ("succeeded", "failed", "not_run")

HARD_CAP_ERROR = {"code": "hard_cap", "class": "system"}
LEASE_EXPIRED_ERROR = {"code": "lease_expired", "class": "system"}

_LEASE_CLEARED = "lease_token = NULL, lease_until = NULL, heartbeat_at = NULL, worker_id = NULL"


# ------------------------------------------------------------------------------------------------------------ values

def check_params(value: Any, path: str = "params") -> None:
    """``params`` and ``summary`` hold JSON scalars and lists and objects of them; strings at most 200 characters, finite
    numbers, string keys. Anything else is a programming error (``ValueError``): request or reply text never goes here."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path}: not a finite number")
        return
    if isinstance(value, str):
        if len(value) > MAX_PARAM_STRING:
            raise ValueError(f"{path}: a string longer than {MAX_PARAM_STRING} characters")
        return
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            check_params(item, f"{path}[{i}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > MAX_PARAM_STRING:
                raise ValueError(f"{path}: a key that is not a short string")
            check_params(item, f"{path}.{key}")
        return
    raise ValueError(f"{path}: {type(value).__name__} is not a JSON value")


@dataclass(frozen=True)
class ClaimedJob:
    """The row of a job as its claim returned it (``lease_token`` is this attempt's fence)."""

    id: uuid.UUID
    kind: str
    status: str
    priority: int
    dedupe_key: str
    task_kind: str | None
    model_config_id: uuid.UUID | None
    model_snapshot: dict | None
    reviewer_prompt_version: str | None
    subject_id: uuid.UUID | None
    result_id: uuid.UUID | None
    run_id: uuid.UUID | None
    case_id: uuid.UUID | None
    params: dict
    summary: dict
    enqueued_at: datetime
    not_before: datetime
    deadline_at: datetime
    seq: int
    attempt: int
    max_attempts: int
    yields: int
    lease_token: uuid.UUID | None
    lease_until: datetime | None
    heartbeat_at: datetime | None
    worker_id: str | None
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool
    not_run_reason: str | None
    error: dict | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> ClaimedJob:
        return cls(**{f.name: row[f.name] for f in fields(cls)})

    @property
    def test(self) -> str | None:
        """The test executor's name (``params.test``) of a test-only job, else None."""
        value = (self.params or {}).get("test")
        return value if isinstance(value, str) else None


def holds_cad(job: ClaimedJob) -> bool:
    """Whether the job holds the process's CAD slot while it runs."""
    if job.test is not None:
        return (job.params or {}).get("cad") is True
    return job.kind in CAD_KINDS


def _steps(params: Mapping[str, Any] | None) -> int:
    raw = (params or {}).get("steps")
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 1
    return min(max(raw, 1), MAX_STEPS)


def hard_cap(job: Any, *, test_jobs: bool = False) -> float:
    """The job's hard cap in seconds: ``HARD_CAP_S`` of its kind, a fixed case's times ``params.steps`` (clamped 1-4, absent =
    1; other kinds ignore ``steps``). A test job's ``params.cap_s`` wins, only while test jobs are on."""
    params = job.params or {}
    if test_jobs and params.get("test") is not None:
        cap = params.get("cap_s")
        if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap > 0:
            return cap
    base = HARD_CAP_S[job.kind]
    return base * _steps(params) if job.kind == "fixed_case" else base


@dataclass
class ExecResult:
    """What an executor returns. ``write`` runs inside :func:`complete`'s fenced transaction (a stale attempt never reaches
    it); ``requeue_after_s`` asks for another attempt of a ``REQUEUE_KINDS`` job and carries no ``write``. ``summary``
    holds counts and codes, ``error`` ``{code, class}``, never message text."""

    status: Literal["succeeded", "failed", "not_run"]
    summary: dict = field(default_factory=dict)
    error: dict | None = None
    not_run_reason: str | None = None
    write: Callable[[Session, EvalJob], None] | None = None
    requeue_after_s: int | None = None

    def __post_init__(self) -> None:
        if self.status not in RESULT_STATUSES:
            raise ValueError(f"result status {self.status!r}")
        if (self.status == "not_run") != (self.not_run_reason is not None):
            raise ValueError("a not_run result names its reason, and only a not_run result does")
        if self.not_run_reason is not None and self.not_run_reason not in EVAL_NOT_RUN_REASONS:
            raise ValueError(f"not_run reason {self.not_run_reason!r}")
        if self.requeue_after_s is not None and (self.write is not None or self.requeue_after_s < 0):
            raise ValueError("a requeue carries no write and a delay of at least 0 s")
        check_params(self.summary, "summary")
        if self.error is not None:
            if not isinstance(self.error, Mapping) or set(self.error) - {"code", "class"}:
                raise ValueError("error holds code and class only")
            check_params(self.error, "error")


# ----------------------------------------------------------------------------------------------------------- enqueue

def enqueue(db: Session, *, kind: str, dedupe_key: str, task_kind: str | None = None,
            model_config_id: uuid.UUID | None = None, priority: int | None = None, params: Mapping[str, Any] | None = None,
            subject_id: uuid.UUID | None = None, result_id: uuid.UUID | None = None, run_id: uuid.UUID | None = None,
            case_id: uuid.UUID | None = None, reviewer_prompt_version: str | None = None, max_wait_s: float | None = None,
            not_before: datetime | None = None, max_attempts: int = 2) -> uuid.UUID | None:
    """Queue one job in the caller's transaction (no commit, no lock); None when ``dedupe_key`` is already queued or was.
    ``priority`` defaults to ``PRIORITY[kind]``. ``deadline_at`` is ``enqueued_at + max_wait_s``; without ``max_wait_s`` a
    redo or review job waits the current settings' maximum, any other kind forever. ``params`` is checked
    (:func:`check_params`)."""
    if kind not in EVAL_JOB_KINDS:
        raise ValueError(f"job kind {kind!r}")
    if not dedupe_key or len(dedupe_key) > 200:
        raise ValueError("dedupe_key is 1-200 characters")
    if task_kind is not None and task_kind not in EVAL_KINDS:
        raise ValueError(f"task kind {task_kind!r}")
    values = dict(params or {})
    check_params(values)
    if max_wait_s is None and kind in ("redo", "review"):
        now = eval_settings.current(db)
        max_wait_s = now.max_wait_redo_s if kind == "redo" else now.max_wait_review_s
    # the statement's time, not the transaction's: one transaction's jobs get increasing times (seq breaks a tie)
    at = db.scalar(select(func.clock_timestamp()))
    stmt = postgresql.insert(EvalJob).values(
        id=uuid.uuid4(), kind=kind, status="queued", priority=PRIORITY[kind] if priority is None else priority,
        dedupe_key=dedupe_key, task_kind=task_kind, model_config_id=model_config_id,
        reviewer_prompt_version=reviewer_prompt_version, subject_id=subject_id, result_id=result_id, run_id=run_id,
        case_id=case_id, params=values, summary={}, enqueued_at=at, not_before=not_before or at,
        deadline_at=FAR_FUTURE if max_wait_s is None else at + timedelta(seconds=max_wait_s), max_attempts=max_attempts,
    ).on_conflict_do_nothing(constraint="uq_eval_jobs_dedupe_key").returning(EvalJob.id)
    return db.execute(stmt).scalar_one_or_none()  # a repeat returns no row


# ------------------------------------------------------------------------------------------------------------- claim

_CLAIM_SELECT = text(
    "SELECT id FROM eval_jobs"
    " WHERE status = 'queued' AND NOT cancel_requested AND not_before <= now() AND deadline_at > now()"
    "   AND kind = ANY(CAST(:kinds AS varchar[]))"
    "   AND ((params->>'test' IS NULL AND kind = ANY(CAST(:real_kinds AS varchar[])))"
    "        OR (params->>'test' IS NOT NULL AND CAST(:test_jobs AS boolean)))"
    "   AND (CAST(:cad_free AS boolean)"
    "        OR (params->>'test' IS NULL AND kind <> ALL(CAST(:cad_kinds AS varchar[])))"
    "        OR (params->>'test' IS NOT NULL AND NOT coalesce(params->'cad' = CAST('true' AS jsonb), false)))"
    " ORDER BY priority, enqueued_at, seq LIMIT 1 FOR UPDATE SKIP LOCKED")

_CLAIM_UPDATE = text(
    "UPDATE eval_jobs SET status = 'running', attempt = attempt + 1, lease_token = gen_random_uuid(),"
    " lease_until = now() + make_interval(secs => CAST(:lease_s AS double precision)), heartbeat_at = now(),"
    " started_at = now(), finished_at = NULL, worker_id = :me, updated_at = now()"
    " WHERE id = :id RETURNING *")


def claim(*, worker_id: str, role: str, cad_free: bool, test_jobs: bool,
          real_kinds: Sequence[str] = ()) -> ClaimedJob | None:
    """Claim the next job this process can run, or None: another process holds the claim lock (try at the next poll), the
    running jobs reach the current parallel limit (0 claims nothing), or no queued job is claimable. Claimable: not
    cancelled, ``not_before`` reached, ``deadline_at`` not reached, a kind of the role (the fallback role: redo and review
    only), a real job only of a kind in ``real_kinds`` (the kinds with an executor in this process), a test job only with
    ``test_jobs``, a CAD-holding job only with ``cad_free``. Lowest priority first, then the oldest, then insertion order.
    One transaction on the control pool."""
    if role not in EVAL_WORKER_ROLES:
        raise ValueError(f"worker role {role!r}")
    if not worker_id or len(worker_id) > 80:
        raise ValueError("worker_id is 1-80 characters")
    kinds = list(FALLBACK_KINDS if role == "fallback" else EVAL_JOB_KINDS)
    with control_scope() as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": EVAL_CLAIM_LOCK}):
            return None
        limit = db.scalar(text("SELECT parallel_limit FROM eval_settings ORDER BY version DESC LIMIT 1"))
        limit = eval_settings.SEED.parallel_limit if limit is None else limit
        if db.scalar(text("SELECT count(*) FROM eval_jobs WHERE status = 'running'")) >= limit:
            return None
        job_id = db.scalar(_CLAIM_SELECT, {"kinds": kinds, "real_kinds": list(real_kinds), "test_jobs": bool(test_jobs),
                                           "cad_free": bool(cad_free), "cad_kinds": list(CAD_KINDS)})
        if job_id is None:
            return None
        row = db.execute(_CLAIM_UPDATE, {"id": job_id, "me": worker_id,
                                         "lease_s": float(get_settings().eval_lease_s)}).mappings().one()
        return ClaimedJob.from_row(row)


# ------------------------------------------------------------------------------------------------ fenced job writes

def _fenced(where: str = "id = :id AND lease_token = :token") -> str:
    return f"status = 'running' AND {where}"


def _beat(db: Session, job: ClaimedJob) -> bool:
    return db.execute(text(
        "UPDATE eval_jobs SET lease_until = now() + make_interval(secs => CAST(:lease_s AS double precision)),"
        f" heartbeat_at = now(), updated_at = now() WHERE {_fenced()}"),
        {"id": job.id, "token": job.lease_token, "lease_s": float(get_settings().eval_lease_s)}).rowcount == 1


def heartbeat(job: ClaimedJob) -> bool:
    """Renew the lease of this attempt (control pool). False when the job is no longer running under this token: the
    attempt lost its job and must stop."""
    with control_scope() as db:
        return _beat(db, job)


def _end_running(db: Session, job: ClaimedJob, status: str, *, error: dict | None = None) -> bool:
    """A running job of this attempt ends ``status`` (``cancelled`` or ``failed``), lease cleared."""
    return db.execute(text(
        f"UPDATE eval_jobs SET status = :status, error = coalesce(CAST(:error AS jsonb), error), finished_at = now(),"
        f" {_LEASE_CLEARED}, updated_at = now() WHERE {_fenced()}"),
        {"id": job.id, "token": job.lease_token, "status": status,
         "error": json.dumps(error) if error is not None else None}).rowcount == 1


def _yield_sql(where: str) -> str:
    # every expression reads the row before the update: yields + 1 is the count after this yield
    return (
        "UPDATE eval_jobs SET"
        " status = CASE WHEN cancel_requested THEN 'cancelled' WHEN yields + 1 >= :max THEN 'not_run' ELSE 'queued' END,"
        " not_run_reason = CASE WHEN NOT cancel_requested AND yields + 1 >= :max THEN 'yielded' END,"
        " finished_at = CASE WHEN cancel_requested OR yields + 1 >= :max THEN now() END,"
        " yields = yields + 1, attempt = GREATEST(attempt - 1, 0), started_at = NULL,"
        f" {_LEASE_CLEARED}, updated_at = now() WHERE {_fenced(where)}")


def _yield(db: Session, job: ClaimedJob) -> bool:
    return db.execute(text(_yield_sql("id = :id AND lease_token = :token")),
                      {"id": job.id, "token": job.lease_token, "max": MAX_YIELDS}).rowcount == 1


def yield_job(job: ClaimedJob, *, cause: str) -> bool:
    """Give a running job back to the queue (shutdown, the fallback's user work, a claim that raced the stop): ``yields +
    1``, the claim's attempt given back, lease and ``started_at`` cleared; the yield that makes ``yields`` reach
    ``MAX_YIELDS`` ends it ``not_run`` / ``yielded``, and a cancel-requested job ends ``cancelled``. Fenced on this
    attempt's token; False when it no longer holds the job. Control pool."""
    with control_scope() as db:
        done = _yield(db, job)
    if done:
        log.info("evaluation job %s yielded (%s)", job.id, cause)
    return done


def release_worker(worker_id: str) -> int:
    """At shutdown: yield every running job of this process in one statement (control pool); the number released."""
    with control_scope() as db:
        released = db.execute(text(_yield_sql("worker_id = :me")), {"me": worker_id, "max": MAX_YIELDS}).rowcount
    if released:
        log.info("evaluation worker %s released %d running job(s)", worker_id, released)
    return released


def _clear_lease(row: EvalJob) -> None:
    row.lease_token = row.lease_until = row.heartbeat_at = row.worker_id = None


def complete(job: ClaimedJob, result: ExecResult) -> bool:
    """The fenced write-back of one attempt (business pool, one transaction). The row is locked only while it is still
    running under this attempt's token; otherwise nothing is written, ``result.write`` is never called and False is returned
    (the attempt is discarded). A cancel-requested job ends ``cancelled`` without its write. A requeue (``requeue_after_s``)
    of a ``REQUEUE_KINDS`` job with attempts left returns it to the queue after the delay and writes nothing; otherwise the
    job ends with the result's status, after ``result.write(db, row)`` when given."""
    with session_scope() as db:
        row = db.scalar(select(EvalJob).where(EvalJob.id == job.id, EvalJob.status == "running",
                                              EvalJob.lease_token == job.lease_token)
                        .with_for_update().execution_options(populate_existing=True))
        if row is None:
            log.info("evaluation job %s attempt %s discarded: the job is no longer this attempt's", job.id, job.attempt)
            return False
        if row.cancel_requested:
            row.status, row.finished_at = "cancelled", func.now()
            _clear_lease(row)
            log.info("evaluation job %s attempt %s discarded: cancelled", job.id, job.attempt)
            return False
        if result.requeue_after_s is not None and row.kind in REQUEUE_KINDS and row.attempt < row.max_attempts:
            row.status, row.finished_at = "queued", None
            row.not_before = func.now() + timedelta(seconds=result.requeue_after_s)
            row.summary, row.error = dict(result.summary), result.error
            _clear_lease(row)
            return True
        if result.write is not None:
            result.write(db, row)
        row.status, row.not_run_reason, row.finished_at = result.status, result.not_run_reason, func.now()
        row.summary, row.error = dict(result.summary), result.error
        _clear_lease(row)
    return True


# ----------------------------------------------------------------------------------------------------------- monitor

@dataclass
class MonitorState:
    """The monitor of one running job: :func:`monitor_tick` advances it. ``interrupt`` is the executor's; ``cause`` is set
    (one of ``CAUSES``) once the monitor stopped. ``user_work`` (the fallback role only) says whether user work waits."""

    job: ClaimedJob
    started_mono: float
    cap_s: float
    heartbeat_s: float
    interrupt: threading.Event = field(default_factory=threading.Event)
    user_work: Callable[[Session], bool] | None = None
    last_beat_mono: float | None = None
    cause: str | None = None

    def __post_init__(self) -> None:
        if self.last_beat_mono is None:
            self.last_beat_mono = self.started_mono

    @property
    def stopped(self) -> bool:
        return self.cause is not None


def monitor_state(job: ClaimedJob, *, now_mono: float, test_jobs: bool = False,
                  user_work: Callable[[Session], bool] | None = None) -> MonitorState:
    """A monitor for a job claimed at ``now_mono`` (its hard cap from :func:`hard_cap`, the heartbeat from the settings)."""
    return MonitorState(job=job, started_mono=now_mono, cap_s=hard_cap(job, test_jobs=test_jobs),
                        heartbeat_s=get_settings().eval_heartbeat_s, user_work=user_work)


def _tick(db: Session, state: MonitorState, now_mono: float) -> str | None:
    job = state.job
    row = db.execute(text("SELECT status, lease_token, cancel_requested FROM eval_jobs WHERE id = :id"),
                     {"id": job.id}).one_or_none()
    if row is None or row.status != "running" or row.lease_token != job.lease_token:
        return "lost"
    if row.cancel_requested:
        return "cancelled" if _end_running(db, job, "cancelled") else "lost"
    if state.user_work is not None and state.user_work(db):
        return "yielded" if _yield(db, job) else "lost"
    if now_mono - state.started_mono >= state.cap_s:
        return "hard_cap" if _end_running(db, job, "failed", error=HARD_CAP_ERROR) else "lost"
    if now_mono - state.last_beat_mono >= state.heartbeat_s:
        if not _beat(db, job):
            return "lost"
        state.last_beat_mono = now_mono
    return None


def monitor_tick(state: MonitorState, now_mono: float) -> bool:
    """One monitor step, with the clock passed in (control pool): the job lost (another token or not running) -> stop; a
    cancel request -> ``cancelled``; the fallback's user work -> yield; ``now_mono - started_mono >= cap_s`` -> ``failed`` /
    ``hard_cap`` (never requeued); a heartbeat when one is due (0 rows: lost). On every stop the executor's interrupt is set
    with its cause, after the write committed. True while the monitor keeps running. A tick that fails (pool busy, database
    away) is logged and changes nothing: the next one retries (a missed beat only shortens the lease)."""
    if state.cause is not None:
        return False
    try:
        with control_scope() as db:
            cause = _tick(db, state, now_mono)
    except Exception:  # noqa: BLE001 - retried at the next tick; never manufactures liveness
        log.warning("evaluation job %s: a monitor tick failed; retried at the next one", state.job.id, exc_info=True)
        return True
    if cause is None:
        return True
    state.cause = cause
    state.interrupt.set()
    if cause != "lost":
        log.info("evaluation job %s attempt %s stopped by its monitor: %s", state.job.id, state.job.attempt, cause)
    return False


# ------------------------------------------------------------------------------------------------------------ sweeps

def reclaim_expired() -> int:
    """Running jobs whose lease ran out (their process died or lost the database): back to the queue while ``attempt <
    max_attempts``, else ``failed`` / ``lease_expired``; a cancel-requested one ends ``cancelled``. Control pool."""
    with control_scope() as db:
        rows = db.execute(text(
            "UPDATE eval_jobs SET"
            " status = CASE WHEN cancel_requested THEN 'cancelled' WHEN attempt < max_attempts THEN 'queued' ELSE 'failed' END,"
            " error = CASE WHEN NOT cancel_requested AND attempt >= max_attempts THEN CAST(:error AS jsonb) ELSE error END,"
            " finished_at = CASE WHEN cancel_requested OR attempt >= max_attempts THEN now() END,"
            f" {_LEASE_CLEARED}, updated_at = now()"
            " WHERE status = 'running' AND id IN (SELECT id FROM eval_jobs WHERE status = 'running' AND lease_until < now()"
            " FOR UPDATE SKIP LOCKED) RETURNING status"), {"error": json.dumps(LEASE_EXPIRED_ERROR)}).scalars().all()
    if rows:
        log.info("evaluation queue: %d expired lease(s) reclaimed (%d queued again)", len(rows), rows.count("queued"))
    return len(rows)


def expire_waits() -> int:
    """Queued jobs past ``deadline_at`` end ``not_run`` / ``max_wait`` (never a model failure). Control pool."""
    with control_scope() as db:
        n = db.execute(text(
            "UPDATE eval_jobs SET status = 'not_run', not_run_reason = 'max_wait', finished_at = now(), updated_at = now()"
            " WHERE status = 'queued' AND id IN (SELECT id FROM eval_jobs WHERE status = 'queued' AND deadline_at <= now()"
            " FOR UPDATE SKIP LOCKED)")).rowcount
    if n:
        log.info("evaluation queue: %d job(s) waited past their maximum and were not run", n)
    return n


def prune_workers() -> int:
    """Presence rows not seen for a day are removed. Control pool."""
    with control_scope() as db:
        return db.execute(text(
            "DELETE FROM eval_workers WHERE worker_id IN (SELECT worker_id FROM eval_workers"
            " WHERE seen_at < now() - make_interval(secs => CAST(:age AS double precision)) FOR UPDATE SKIP LOCKED)"),
            {"age": float(PRUNE_AFTER_S)}).rowcount


# ------------------------------------------------------------------------------------------------------ cancellation

def _check_reason(reason: str) -> None:
    if reason not in EVAL_NOT_RUN_REASONS:
        raise ValueError(f"not_run reason {reason!r}")


def end_queued_redo(db: Session, reason: str) -> int:
    """In the caller's transaction (the settings write to ``primary_and_fallback``): every queued redo job ends ``not_run``
    with ``reason``. Review, fixed-case and reviewer-test jobs and running jobs are untouched."""
    _check_reason(reason)
    return db.execute(text(
        "UPDATE eval_jobs SET status = 'not_run', not_run_reason = :reason, finished_at = now(), updated_at = now()"
        " WHERE status = 'queued' AND kind = 'redo'"), {"reason": reason}).rowcount


def end_queued_for_model(db: Session, kind: str, config_ids: Sequence[uuid.UUID], reason: str) -> int:
    """In the caller's transaction (a kind-list write): the queued redo and review jobs of task kind ``kind`` naming one
    of ``config_ids`` end ``not_run`` with ``reason``. Other job kinds (a fixed-case or reviewer-test job names its model
    explicitly: a list removal does not end it, E2 follow-up E3-1), other task kinds, other models and running jobs are
    untouched."""
    _check_reason(reason)
    if not config_ids:
        return 0
    return db.execute(text(
        "UPDATE eval_jobs SET status = 'not_run', not_run_reason = :reason, finished_at = now(), updated_at = now()"
        " WHERE status = 'queued' AND kind IN ('redo', 'review') AND task_kind = :kind"
        " AND model_config_id = ANY(CAST(:ids AS uuid[]))"),
        {"reason": reason, "kind": kind, "ids": list(config_ids)}).rowcount


def cancel_jobs(db: Session, actor: User | None, *, job_ids: Sequence[uuid.UUID] | None = None,
                run_id: uuid.UUID | None = None, subject_ids: Sequence[uuid.UUID] | None = None) -> tuple[int, int]:
    """An administrator's (or a run's, or the expiry pass's) cancel, in the caller's transaction: the named jobs
    (``job_ids``), the jobs of a run (``run_id``) or every job of the named subjects (``subject_ids``, scoring E6); name
    exactly one. Queued jobs end ``cancelled`` now; running ones get ``cancel_requested`` (their monitor ends them within
    one tick, and their write-back writes nothing), but a running one whose lease has passed (its worker is gone, and with
    the flag off no reclaim runs) ends ``cancelled`` now with its lease cleared, as a reclaim would, so its late write-back
    is fenced out; finished ones are untouched. One audit row ``evaluation.jobs.cancel`` with the counts. Returns
    ``(cancelled, requested)``."""
    if sum(selector is not None for selector in (job_ids, run_id, subject_ids)) != 1:
        raise ValueError("name job_ids, run_id or subject_ids")
    if run_id is not None:
        where, bind = "run_id = :run_id", {"run_id": run_id}
    else:
        ids = list(dict.fromkeys(job_ids if job_ids is not None else subject_ids))
        if not ids:
            return 0, 0
        where, bind = f"{'id' if job_ids is not None else 'subject_id'} = ANY(CAST(:ids AS uuid[]))", {"ids": ids}
    # one statement for queued and running rows: a row another transaction holds (a claim: queued -> running; a yield,
    # reclaim or requeue: running -> queued) is waited for and the CASE is evaluated on the version that transaction
    # committed, so the cancel is never lost between two statements (Review G2). ``lapsed``: a running row whose lease
    # passed (a queued row holds no lease)
    lapsed = "lease_until < now()"
    statuses = db.execute(text(
        f"UPDATE eval_jobs SET status = CASE WHEN status = 'queued' OR {lapsed} THEN 'cancelled' ELSE status END,"
        f" finished_at = CASE WHEN status = 'queued' OR {lapsed} THEN now() ELSE finished_at END,"
        f" lease_token = CASE WHEN {lapsed} THEN NULL ELSE lease_token END,"
        f" heartbeat_at = CASE WHEN {lapsed} THEN NULL ELSE heartbeat_at END,"
        f" worker_id = CASE WHEN {lapsed} THEN NULL ELSE worker_id END,"
        f" lease_until = CASE WHEN {lapsed} THEN NULL ELSE lease_until END,"
        f" cancel_requested = true, updated_at = now() WHERE status IN ('queued', 'running') AND {where}"
        " RETURNING status"), bind).scalars().all()
    cancelled, requested = statuses.count("cancelled"), statuses.count("running")
    data: dict[str, Any] = {"cancelled": cancelled, "requested": requested}
    if run_id is not None:
        subject_type, subject_id = "eval_run", run_id
        data["run_id"] = str(run_id)
    elif job_ids is not None:
        subject_type, subject_id = "eval_job", ids[0]
        data["job_ids"] = [str(i) for i in ids]
    else:
        subject_type, subject_id = "eval_subject", ids[0]
        data["subject_ids"] = [str(i) for i in ids]
    audit(db, action="evaluation.jobs.cancel", subject_type=subject_type, subject_id=subject_id,
          user_id=actor.id if actor is not None else None, data=data)
    db.flush()
    return cancelled, requested


# ------------------------------------------------------------------------------------------------------------- views

#: Page size of ``GET /admin/evaluation/jobs``: default and maximum.
JOBS_PAGE = 50
JOBS_PAGE_MAX = 200


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _models_of(db: Session, rows: Sequence[EvalJob]) -> dict[uuid.UUID, ModelConfigRow]:
    ids = {r.model_config_id for r in rows if r.model_config_id is not None}
    if not ids:
        return {}
    return {c.id: c for c in db.scalars(select(ModelConfigRow).where(ModelConfigRow.id.in_(ids)))}


def job_out(row: EvalJob, models: Mapping[uuid.UUID, ModelConfigRow]) -> dict[str, Any]:
    """One job as the administrator's views show it (design section 10; ``models``: the named configurations by id): ids,
    numbers, codes and the named model's label. ``deadline_at`` is null for a job that never expires, ``test`` the test
    executor's name of a test-only job, ``cancel_requested`` true once a cancel asked a running job to stop. Never
    ``params``, ``summary``, the dedupe key or the model snapshot."""
    config = models.get(row.model_config_id) if row.model_config_id is not None else None
    code = row.error.get("code") if isinstance(row.error, Mapping) else None
    test = (row.params or {}).get("test")
    return {
        "id": str(row.id), "kind": row.kind, "task_kind": row.task_kind, "status": row.status, "priority": row.priority,
        "attempt": row.attempt, "max_attempts": row.max_attempts, "yields": row.yields,
        "cancel_requested": row.cancel_requested,
        "enqueued_at": _iso(row.enqueued_at),
        "deadline_at": None if row.deadline_at >= FAR_FUTURE else _iso(row.deadline_at),
        "started_at": _iso(row.started_at), "finished_at": _iso(row.finished_at),
        "not_run_reason": row.not_run_reason, "error_code": code if isinstance(code, str) else None,
        "worker_id": row.worker_id,
        "model": ({"config_id": str(config.id), "label": config.label, "model_id": config.model_id}
                  if config is not None else None),
        "test": test if isinstance(test, str) else None,
        "subject_id": str(row.subject_id) if row.subject_id is not None else None,
        "run_id": str(row.run_id) if row.run_id is not None else None,
    }


def job_view(db: Session, job_id: uuid.UUID) -> dict[str, Any] | None:
    """One job (:func:`job_out`) read again from the database, or None when there is no such job."""
    row = db.get(EvalJob, job_id, populate_existing=True)
    return None if row is None else job_out(row, _models_of(db, [row]))


def jobs_out(db: Session, *, status: str | None = None, kind: str | None = None, limit: int = JOBS_PAGE,
             offset: int = 0) -> dict[str, Any]:
    """``GET /admin/evaluation/jobs``: one page of the jobs of ``status`` and ``kind`` (each optional), newest first, and
    ``total``, the number of jobs the filters match."""
    where = []
    if status is not None:
        where.append(EvalJob.status == status)
    if kind is not None:
        where.append(EvalJob.kind == kind)
    total = db.scalar(select(func.count()).select_from(EvalJob).where(*where))
    rows = list(db.scalars(select(EvalJob).where(*where).order_by(EvalJob.enqueued_at.desc(), EvalJob.seq.desc())
                           .limit(limit).offset(offset)))
    models = _models_of(db, rows)
    return {"items": [job_out(r, models) for r in rows], "total": total}


def workers_out(db: Session) -> list[dict[str, Any]]:
    """Every presence row (pruned after a day), the most recently seen first; ``seen_s`` by the database's clock."""
    rows = db.execute(text(
        "SELECT worker_id, role, GREATEST(extract(epoch FROM now() - seen_at), 0) AS seen_s, code_version, threads,"
        " cad_slots FROM eval_workers ORDER BY seen_at DESC, worker_id")).mappings()
    return [{"worker_id": r["worker_id"], "role": r["role"], "seen_s": round(float(r["seen_s"]), 1),
             "code_version": r["code_version"], "threads": r["threads"], "cad_slots": r["cad_slots"]} for r in rows]


def queue_out(db: Session) -> dict[str, Any]:
    """``GET /admin/evaluation/queue``: the parallel limit now; the jobs counted by kind and status (every kind and status
    named, 0 when none); per kind the seconds the oldest queued job has waited (null when none waits); the ``not_run`` jobs
    by reason (every reason named); the running jobs (oldest start first); the presence rows."""
    counts = {kind: dict.fromkeys(EVAL_JOB_STATUSES, 0) for kind in EVAL_JOB_KINDS}
    for kind, status, n in db.execute(select(EvalJob.kind, EvalJob.status, func.count())
                                      .group_by(EvalJob.kind, EvalJob.status)):
        counts[kind][status] = n
    oldest: dict[str, float | None] = dict.fromkeys(EVAL_JOB_KINDS)
    for kind, waited in db.execute(text(
            "SELECT kind, GREATEST(extract(epoch FROM now() - min(enqueued_at)), 0) FROM eval_jobs WHERE status = 'queued'"
            " GROUP BY kind")):
        oldest[kind] = round(float(waited), 1)
    not_run = dict.fromkeys(EVAL_NOT_RUN_REASONS, 0)
    for reason, n in db.execute(select(EvalJob.not_run_reason, func.count()).where(EvalJob.status == "not_run")
                                .group_by(EvalJob.not_run_reason)):
        not_run[reason] = n
    running = list(db.scalars(select(EvalJob).where(EvalJob.status == "running")
                              .order_by(EvalJob.started_at, EvalJob.seq)))
    models = _models_of(db, running)
    return {"limit_now": eval_settings.current(db).parallel_limit, "counts": counts, "oldest_wait_s": oldest,
            "not_run": not_run, "running": [job_out(r, models) for r in running], "workers": workers_out(db)}
