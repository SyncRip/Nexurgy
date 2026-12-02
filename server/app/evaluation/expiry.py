"""Expiry of evaluation details (scoring E6; the task's ``design.md`` §3-§7).

A subject's details (its ``eval_details`` rows, every key under ``eval/live/<subject>/`` and the bodies of its redo and
review calls) go once the subject is **due**; its scores never do (subjects, results, outcomes, call rows, score events
and jobs stay). This module holds the one due rule (:func:`due_reason`; the pass's SQL mirrors it), the one key rule
(:func:`assert_live_key`: expiry deletes nothing outside the subject's own folder) and the constants of the hourly pass
(sweep :data:`SWEEP`) and the daily orphan pass (sweep :data:`ORPHAN_SWEEP`) under ``DETAIL_EXPIRY_LOCK``.

**The pass** (:func:`run_pass`, design §4), on the database's clock unless one is given; each transaction sets short lock
and statement timeouts and takes the try-lock ``DETAIL_EXPIRY_LOCK`` (held elsewhere: that phase does nothing); no
transaction is open during storage I/O:

1. **Open jobs**: the due subjects with a queued or running job have them cancelled (``queue.cancel_jobs(subject_ids=)``:
   queued -> ``cancelled``, running -> ``cancel_requested``, a running one whose lease passed -> ``cancelled``, its late
   write-back fenced); they wait for a later pass.
2. **Rows**: up to :data:`BATCH` due subjects with no open job, oldest due first, locked ``FOR NO KEY UPDATE SKIP LOCKED``:
   their ``eval_details`` rows deleted and the bodies of their redo and review calls blanked (:func:`_blank_bodies`), one
   transaction.
3. **Keys**: per subject, every key under its folder listed, each checked by :func:`assert_live_key` (a key outside stops
   the pass, nothing of that subject deleted), then deleted; then listed again. A store failure leaves the subject for the
   next pass (WARNING, its class only).
4. **Mark**: the subjects whose second listing came back empty are locked again (``SKIP LOCKED``), their ``eval_details``
   deleted and bodies blanked again (a mark comment, a stale attempt's call) and ``details_deleted_at`` set. One audit row
   ``evaluation.expiry.pass`` per pass that changed anything.

Every phase is idempotent, so a crash anywhere is finished by a later pass, and a mark is set only after an empty listing
(AC33). With the stored ``expiry_dry_run`` (or ``dry_run=True``) the pass reads only and logs one line per due subject
(design §5). The sweep opts out of the ``evaluation`` flag (Q3): the dry run, or stopping the worker, is the stop.

**The orphan pass** (:func:`run_orphans`, design §7, daily, same lock and dry run): ``eval/live/`` listed once (within
the budget), keys grouped by folder; a folder goes when it is named by a subject id, its subject row is absent or already
marked, and its newest key is older than :data:`ORPHAN_AFTER`. A folder of an unmarked subject never goes by this pass;
nothing outside ``eval/live/`` is deleted (a listed key outside it raises before any delete), every key is checked by
:func:`assert_live_key`. One audit row per orphan pass, dry or not (its counts are the report's, P5).

**Report** (:func:`report`, ``GET /admin/evaluation/expiry``, answered with the flag off too, P4): database counts only.
Command: ``python -m app.evaluation.expiry run|orphans [--report] [--as-of ISO]`` (:func:`main`).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..storage import blob_store
from .locks import DETAIL_EXPIRY_LOCK

log = logging.getLogger("partroute.evaluation")

#: Why a subject is due, in precedence order: the first that holds is the one reported (design §3).
#: ``lifetime``: ``details_expire_at <= now`` (capture time plus the ``detail_days`` read then; never rewritten);
#: ``project_removed`` / ``requester_removed``: the link is null, which only a database delete of the row does
#: (``ON DELETE SET NULL``; a subject always has both links at capture), whatever ``details_expire_at`` says (P18, AC43).
REASONS = ("lifetime", "project_removed", "requester_removed")

#: The hourly pass (S12) and the daily orphan pass, registered by ``executors.load`` for both pool roles, flag off too.
SWEEP = "detail_expiry"
ORPHAN_SWEEP = "detail_orphans"
EVERY_S = 3600
ORPHAN_EVERY_S = 86400
#: Subjects per row transaction, and the wall time one pass may spend (the rest goes next pass).
BATCH = 200
PASS_BUDGET_S = 60
#: A folder under ``eval/live/`` whose subject is absent or expired goes only once its newest key is older than this: the
#: longest lifetime (``detail_days`` at most 30, ``ck_eval_settings_detail_days``) plus one day.
ORPHAN_AFTER = timedelta(days=31)

#: The one prefix expiry deletes under; a subject's folder is ``eval/live/<subject id>/``.
LIVE_PREFIX = "eval/live/"

#: Subject ids looked up per statement by the orphan pass.
ORPHAN_LOOKUP = 1000

#: What an expired call's ``request`` (and non-null ``response``) reads.
EXPIRED = {"expired": True}
#: The detail kinds a report counts (``packet`` is unused, E5 §8).
DETAIL_KINDS = ("inputs", "check_report", "review_text", "mark_comment", "packet")
AUDIT_ACTION = "evaluation.expiry.pass"
#: The audit row's subject type: the hourly pass's, the orphan pass's (the report reads the newest of the latter).
PASS_SUBJECT, ORPHAN_SUBJECT = "eval_expiry_pass", "eval_orphan_pass"

#: :func:`due_reason` in SQL over ``eval_subjects s`` and ``:now``: the condition, and the reason in ``REASONS`` order.
_DUE = ("s.details_deleted_at IS NULL AND (s.details_expire_at <= :now OR s.project_id IS NULL"
        " OR s.requester_user_id IS NULL)")
_REASON = ("CASE WHEN s.details_expire_at <= :now THEN 'lifetime' WHEN s.project_id IS NULL THEN 'project_removed'"
           " ELSE 'requester_removed' END")
_OPEN = "SELECT 1 FROM eval_jobs j WHERE j.subject_id = s.id AND j.status IN ('queued', 'running')"


def subject_prefix(subject_id: uuid.UUID) -> str:
    """``eval/live/<subject id>/``: the folder of one subject's files (redo results, review packets, whole call turns)."""
    return f"{LIVE_PREFIX}{subject_id}/"


def due_reason(subject: Any, now: datetime) -> str | None:
    """Why ``subject`` (an ``EvalSubject``, or anything with its ``details_deleted_at``, ``details_expire_at``,
    ``project_id`` and ``requester_user_id``) is due at ``now``: the first of :data:`REASONS` that holds, or None. A
    subject whose ``details_deleted_at`` is set is never due again. ``now`` must carry a time zone (the column is
    ``timestamptz``; the pass reads the database's ``now()``), else ``ValueError``."""
    _aware(now)
    if subject.details_deleted_at is not None:
        return None
    if subject.details_expire_at <= now:
        return "lifetime"
    if subject.project_id is None:
        return "project_removed"
    if subject.requester_user_id is None:
        return "requester_removed"
    return None


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now needs a time zone")
    return now


def assert_live_key(subject_id: uuid.UUID | str, key: str) -> str:
    """``key`` when it lies in the subject's own folder ``eval/live/<subject id>/`` (the folder's own key included: a
    store may list a placeholder for it), else ``ValueError``: a ``subject_id`` that is not a UUID in its canonical
    form (keys are written from ``str(uuid)``), a key of another subject or outside ``eval/live/``, a key naming the
    folder without its slash, a ``.`` or ``..`` segment or a backslash. Checked before every delete of a key."""
    try:
        sid = subject_id if isinstance(subject_id, uuid.UUID) else uuid.UUID(subject_id)
    except (AttributeError, TypeError, ValueError):
        raise ValueError("not a subject id") from None
    if not isinstance(subject_id, uuid.UUID) and subject_id != str(sid):
        raise ValueError("not a subject id")
    prefix = subject_prefix(sid)
    if not isinstance(key, str) or not key.startswith(prefix):
        raise ValueError("a key outside the subject's folder")
    rest = key[len(prefix):]
    if "\\" in rest or any(part in (".", "..") for part in rest.split("/")):
        raise ValueError("a key outside the subject's folder")
    return key


# --- the pass --------------------------------------------------------------------------------------------------------------

@dataclass
class ExpiryPass:
    """What one pass did (dry: would do), as counts. ``state``: ``done``, ``dry_run``, or ``locked`` (a phase found the
    try-lock held and the pass stopped there). ``subjects`` and ``reasons``: the subjects this pass marked; ``due``: the
    due subjects it met; ``waiting``: those left for a later pass (open jobs, keys left, held by a reader)."""

    state: str
    dry_run: bool
    as_of: datetime
    due: int = 0
    subjects: int = 0
    reasons: Counter = field(default_factory=Counter)
    details: Counter = field(default_factory=Counter)
    call_bodies: int = 0
    keys: int = 0
    open_jobs: int = 0
    jobs_cancelled: int = 0
    jobs_requested: int = 0
    waiting: int = 0
    oldest_expire_at: datetime | None = None

    @property
    def changed(self) -> bool:
        return bool(self.subjects or sum(self.details.values()) or self.call_bodies or self.keys or self.jobs_cancelled
                    or self.jobs_requested)

    def counts(self) -> dict[str, Any]:
        """Numbers and codes only (the command's line; the audit row's data is :meth:`audit_data`)."""
        return {"state": self.state, "dry_run": self.dry_run, "as_of": self.as_of.isoformat(), "due": self.due,
                "subjects": self.subjects, **{r: self.reasons[r] for r in REASONS},
                "details": {k: self.details[k] for k in DETAIL_KINDS}, "call_bodies": self.call_bodies, "keys": self.keys,
                "open_jobs": self.open_jobs, "jobs_cancelled": self.jobs_cancelled, "jobs_requested": self.jobs_requested,
                "waiting": self.waiting,
                "oldest_expire_at": self.oldest_expire_at.isoformat() if self.oldest_expire_at else None}

    def audit_data(self) -> dict[str, Any]:
        return {"dry_run": False, "subjects": self.subjects, **{r: self.reasons[r] for r in REASONS},
                "details": sum(self.details.values()), "call_bodies": self.call_bodies, "keys": self.keys,
                "jobs_cancelled": self.jobs_cancelled, "jobs_requested": self.jobs_requested, "orphans": 0}


@dataclass
class OrphanPass:
    """What one orphan pass did (dry: would do), as counts. ``state``: ``done``, ``dry_run``, ``locked`` (the try-lock was
    held: nothing deleted) or ``store_error`` (the listing failed). ``folders`` / ``keys``: the folders and keys deleted
    (dry: that would be); kept: ``young`` (newest key within :data:`ORPHAN_AFTER`), ``unexpired`` (an unmarked subject's)
    and ``not_subject`` (a folder or key under ``eval/live/`` not named by a subject id); ``cut``: the budget ended the
    listing or the deletes (the rest waits for the next pass)."""

    state: str
    dry_run: bool
    as_of: datetime
    folders: int = 0
    keys: int = 0
    young: int = 0
    unexpired: int = 0
    not_subject: int = 0
    cut: bool = False

    def found(self) -> dict[str, Any]:
        return {"folders": self.folders, "keys": self.keys, "young": self.young, "unexpired": self.unexpired,
                "not_subject": self.not_subject, "cut": self.cut}

    def counts(self) -> dict[str, Any]:
        """Numbers and codes only (the command's line)."""
        return {"state": self.state, "dry_run": self.dry_run, "as_of": self.as_of.isoformat(), **self.found()}

    def audit_data(self) -> dict[str, Any]:
        """The hourly pass's fields (zero but ``keys``; ``orphans`` = folders), then the orphan counts."""
        return {"dry_run": self.dry_run, "subjects": 0, **{r: 0 for r in REASONS}, "details": 0, "call_bodies": 0,
                "keys": self.keys, "jobs_cancelled": 0, "jobs_requested": 0, "orphans": self.folders, **self.found()}


def register() -> None:
    """Register both sweeps once per process (``executors.load`` may run again), for both pool roles and with the flag off
    (Q3: the lifetime is a promise to the person; the dry run is the stop switch)."""
    from . import pool

    if SWEEP not in pool._SWEEPS:
        pool.register_sweep(SWEEP, sweep, every_s=EVERY_S, with_flag_off=True)
    if ORPHAN_SWEEP not in pool._SWEEPS:
        pool.register_sweep(ORPHAN_SWEEP, orphan_sweep, every_s=ORPHAN_EVERY_S, with_flag_off=True)


def sweep() -> None:
    """The registered sweep: one pass. A failure reaches ``pool.run_sweeps_once``, which logs a database error by its class
    and SQLSTATE only."""
    run_pass()


def orphan_sweep() -> None:
    """The registered daily sweep: one orphan pass (a failure as :func:`sweep`)."""
    run_orphans()


def _clock(db: Session, now: datetime | None) -> datetime:
    """The pass's clock: ``now`` (it must carry a time zone) or the database's ``now()`` (P2: ``details_expire_at`` was
    written on the database's clock; a worker's skewed clock must not delete early)."""
    return _aware(now) if now is not None else db.scalar(select(func.now()))


def _locked(db: Session) -> bool:
    """The transaction's timeouts and the expiry try-lock; False when another transaction holds it."""
    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    db.execute(text("SET LOCAL statement_timeout = '30s'"))
    return bool(db.scalar(select(func.pg_try_advisory_xact_lock(DETAIL_EXPIRY_LOCK))))


def run_pass(now: datetime | None = None, dry_run: bool | None = None, *, budget_s: float = PASS_BUDGET_S,
             batch: int = BATCH) -> ExpiryPass:
    """One expiry pass (module docstring) at ``now`` (default: the database's clock). ``dry_run`` None reads the stored
    ``expiry_dry_run``; True reports only. Returns its counts; logs one summary line."""
    from . import settings as eval_settings

    started = time.monotonic()
    with session_scope() as db:
        now = _clock(db, now)
        if dry_run is None:
            dry_run = eval_settings.current(db).expiry_dry_run
    if dry_run:
        return _dry_pass(now, started, budget_s, batch)
    out = ExpiryPass("done", False, now)
    try:
        seen = set(_settle_jobs(now, batch, out) or ())  # held elsewhere: this phase does nothing
        while time.monotonic() - started < budget_s:
            rows = _delete_rows(now, batch, seen, out)
            if rows is None:  # another pass is in its row phase: the rest is its, or the next pass's
                out.state = "locked"
                break
            if not rows:
                break
            seen.update(rows)
            emptied = [sid for sid in rows if _delete_keys(sid, out)]
            out.waiting += len(rows) - _mark(emptied, rows, out)
    finally:  # what was deleted is audited, also when a phase raised
        _audit(out)
    if out.changed or out.due:
        log.info("detail expiry: subjects %d (lifetime %d, project_removed %d, requester_removed %d) details %d"
                 " call_bodies %d keys %d jobs_cancelled %d jobs_requested %d waiting %d", out.subjects,
                 *(out.reasons[r] for r in REASONS), sum(out.details.values()), out.call_bodies, out.keys,
                 out.jobs_cancelled, out.jobs_requested, out.waiting)
    return out


def _audit(out: ExpiryPass | OrphanPass) -> None:
    """One ``evaluation.expiry.pass`` row (counts only: no key, no person): for an hourly pass that changed anything, and
    for every orphan pass that looked its folders up, dry or not (the report's orphan counts, P5; daily)."""
    from ..services.audit import audit

    if isinstance(out, ExpiryPass) and not out.changed:
        return
    try:
        with session_scope() as db:
            audit(db, action=AUDIT_ACTION, subject_type=PASS_SUBJECT if isinstance(out, ExpiryPass) else ORPHAN_SUBJECT,
                  subject_id=uuid.uuid4(), user_id=None, data=out.audit_data())
    except Exception as exc:  # noqa: BLE001 - never hides the pass's own error; the counts are in the log line
        log.warning("detail expiry: the pass's audit row was not written (%s)", type(exc).__name__)


def _settle_jobs(now: datetime, batch: int, out: ExpiryPass) -> list[uuid.UUID] | None:
    """Phase 1 (tx A): the due subjects with an open job (at most ``batch``) wait for a later pass; those with a queued job,
    a running one not yet asked to stop or one whose lease passed have their jobs cancelled (a running job already asked
    is left to its monitor: no second audit row each hour). None when the lock is held."""
    from . import queue

    with session_scope() as db:
        if not _locked(db):
            return None
        rows = db.execute(text(
            f"SELECT s.id, EXISTS (SELECT 1 FROM eval_jobs j WHERE j.subject_id = s.id AND (j.status = 'queued'"
            " OR (j.status = 'running' AND (NOT j.cancel_requested OR j.lease_until < now())))) AS to_cancel"
            f" FROM eval_subjects s WHERE {_DUE} AND EXISTS ({_OPEN}) ORDER BY s.details_expire_at, s.id LIMIT :batch"),
            {"now": now, "batch": batch}).all()
        if to_cancel := [r.id for r in rows if r.to_cancel]:
            cancelled, requested = queue.cancel_jobs(db, None, subject_ids=to_cancel)
            out.jobs_cancelled += cancelled
            out.jobs_requested += requested
    out.due += len(rows)
    out.waiting += len(rows)
    return [r.id for r in rows]


def _delete_rows(now: datetime, batch: int, seen: set[uuid.UUID], out: ExpiryPass) -> dict[uuid.UUID, str] | None:
    """Phase 2 (tx B): up to ``batch`` due subjects with no open job and not met yet in this pass, oldest due first, locked
    ``FOR NO KEY UPDATE SKIP LOCKED`` (a mark holds that lock); their ``eval_details`` deleted and their call bodies
    blanked. ``{subject: reason}``; None when the lock is held."""
    with session_scope() as db:
        if not _locked(db):
            return None
        rows = db.execute(text(
            f"SELECT s.id, {_REASON} AS reason FROM eval_subjects s WHERE {_DUE} AND NOT EXISTS ({_OPEN})"
            " AND s.id <> ALL(CAST(:seen AS uuid[])) ORDER BY s.details_expire_at, s.id LIMIT :batch"
            " FOR NO KEY UPDATE OF s SKIP LOCKED"), {"now": now, "seen": list(seen), "batch": batch}).all()
        if not rows:
            return {}
        ids = [r.id for r in rows]
        out.details.update(db.execute(text(
            "DELETE FROM eval_details WHERE subject_id = ANY(CAST(:ids AS uuid[])) RETURNING kind"), {"ids": ids}).scalars())
        out.call_bodies += _blank_bodies(db, ids)
    out.due += len(rows)
    return {r.id: r.reason for r in rows}


def _blank_bodies(db: Session, subject_ids: list[uuid.UUID]) -> int:
    """The bodies of the calls of the subjects' redo and review jobs (``call_scope`` ``evaluation`` / ``review``; a live call
    never names a job, ``ck_ai_calls_scope_links``): ``request`` and a non-null ``response`` read ``{"expired": true}``,
    ``error`` keeps code, class, request id and retry and loses the provider's ``message`` (Q5). Rows, tokens, status and
    identity stay. Only calls not blank yet are written; the number written."""
    return db.execute(text(
        "UPDATE ai_calls SET request = CAST(:expired AS jsonb),"
        " response = CASE WHEN response IS NULL OR response = CAST('null' AS jsonb) THEN response"
        " ELSE CAST(:expired AS jsonb) END,"
        " error = CASE WHEN jsonb_typeof(error) = 'object' THEN error - 'message' ELSE error END"
        " WHERE call_scope IN ('evaluation', 'review') AND eval_job_id IN (SELECT id FROM eval_jobs"
        " WHERE subject_id = ANY(CAST(:ids AS uuid[])) AND kind IN ('redo', 'review'))"
        " AND (request <> CAST(:expired AS jsonb)"
        " OR (response IS NOT NULL AND response NOT IN (CAST('null' AS jsonb), CAST(:expired AS jsonb)))"
        " OR error -> 'message' IS NOT NULL)"),
        {"ids": subject_ids, "expired": json.dumps(EXPIRED)}).rowcount


def _delete_keys(subject_id: uuid.UUID, out: ExpiryPass) -> bool:
    """Phase 3 (no transaction): every key under the subject's folder, collected first and each checked by
    :func:`assert_live_key` (``ValueError`` out of the pass before any of them is deleted), then deleted; True when a
    second listing is empty. A store failure: WARNING with its class only, False (the next pass retries)."""
    store, prefix = blob_store(), subject_prefix(subject_id)
    try:
        listed = [key for key, _ in store.listing(prefix)]
    except Exception as exc:  # noqa: BLE001 - the store's errors vary by backend; retried next pass
        log.warning("detail expiry: the files of subject %s were not listed (%s); retried next pass", subject_id,
                    type(exc).__name__)
        return False
    keys = [assert_live_key(subject_id, key) for key in listed]
    try:
        for key in keys:
            store.delete(assert_live_key(subject_id, key))
            out.keys += 1
        return next(iter(store.listing(prefix)), None) is None
    except Exception as exc:  # noqa: BLE001 - as above
        log.warning("detail expiry: the files of subject %s stay until the next pass (%s)", subject_id, type(exc).__name__)
        return False


def _mark(emptied: list[uuid.UUID], reasons: dict[uuid.UUID, str], out: ExpiryPass) -> int:
    """Phase 4 (tx C): the emptied subjects locked again (``SKIP LOCKED``: one a mark holds waits for the next pass), what
    came after phase 2 deleted or blanked again (a mark comment; a stale attempt's call) and ``details_deleted_at`` set
    once. The number this pass marked (held lock: none)."""
    if not emptied:
        return 0
    with session_scope() as db:
        if not _locked(db):
            return 0
        locked = list(db.execute(text(
            "SELECT id FROM eval_subjects WHERE id = ANY(CAST(:ids AS uuid[])) AND details_deleted_at IS NULL"
            " FOR NO KEY UPDATE SKIP LOCKED"), {"ids": emptied}).scalars())
        if not locked:
            return 0
        out.details.update(db.execute(text(
            "DELETE FROM eval_details WHERE subject_id = ANY(CAST(:ids AS uuid[])) RETURNING kind"), {"ids": locked}).scalars())
        out.call_bodies += _blank_bodies(db, locked)  # a call a stale attempt recorded after phase 2 (Gate G1)
        marked = list(db.execute(text(
            "UPDATE eval_subjects SET details_deleted_at = now() WHERE id = ANY(CAST(:ids AS uuid[]))"
            " AND details_deleted_at IS NULL RETURNING id"), {"ids": locked}).scalars())
    out.subjects += len(marked)
    out.reasons.update(reasons[sid] for sid in marked)
    return len(marked)


def _dry_pass(now: datetime, started: float, budget_s: float, batch: int) -> ExpiryPass:
    """The dry run (design §5): phases 1-4 as reads only. Per due subject one INFO line with its reason and counts; one
    summary line with the total due and the oldest ``details_expire_at``. Nothing is cancelled, deleted, blanked or
    audited."""
    out = ExpiryPass("dry_run", True, now)
    with session_scope() as db:
        total, oldest = db.execute(text(f"SELECT count(*), min(s.details_expire_at) FROM eval_subjects s WHERE {_DUE}"),
                                   {"now": now}).one()
    out.oldest_expire_at = oldest
    after: tuple[datetime, uuid.UUID] | None = None
    while time.monotonic() - started < budget_s:
        page, params = "", {"now": now, "batch": batch}
        if after is not None:  # the next page: subjects after the last one reported
            page = " AND (s.details_expire_at, s.id) > (:after_at, :after_id)"
            params["after_at"], params["after_id"] = after
        with session_scope() as db:
            rows = db.execute(text(
                f"SELECT s.id, s.details_expire_at, {_REASON} AS reason,"
                " (SELECT count(*) FROM eval_jobs j WHERE j.subject_id = s.id AND j.status IN ('queued', 'running'))"
                f" AS open_jobs FROM eval_subjects s WHERE {_DUE}{page} ORDER BY s.details_expire_at, s.id LIMIT :batch"),
                params).all()
            if not rows:
                break
            details, bodies = _would_remove(db, [r.id for r in rows])
        for r in rows:
            mine = details.get(r.id, Counter())
            keys = _count_keys(r.id)
            log.info("detail expiry (dry run): subject %s reason %s details %d (inputs %d, check_report %d, review_text %d,"
                     " mark_comment %d) call_bodies %d keys %d open_jobs %d", r.id, r.reason, sum(mine.values()),
                     mine["inputs"], mine["check_report"], mine["review_text"], mine["mark_comment"], bodies.get(r.id, 0),
                     keys, r.open_jobs)
            out.due += 1
            out.reasons[r.reason] += 1
            out.details.update(mine)
            out.call_bodies += bodies.get(r.id, 0)
            out.keys += keys
            out.open_jobs += r.open_jobs
        after = (rows[-1].details_expire_at, rows[-1].id)
    log.info("detail expiry (dry run): %d subject(s) due (%d reported), the earliest stored expiry date among them %s;"
             " nothing changed", total, out.due, oldest.isoformat() if oldest else "-")
    return out


def _would_remove(db: Session, subject_ids: list[uuid.UUID]) -> tuple[dict[uuid.UUID, Counter], dict[uuid.UUID, int]]:
    """Per subject: its ``eval_details`` by kind and the bodies :func:`_blank_bodies` would blank (``call_scope``
    ``evaluation`` / ``review`` of its redo and review jobs, not blank yet)."""
    details: dict[uuid.UUID, Counter] = {}
    for sid, kind, n in db.execute(text(
            "SELECT subject_id, kind, count(*) FROM eval_details WHERE subject_id = ANY(CAST(:ids AS uuid[]))"
            " GROUP BY subject_id, kind"), {"ids": subject_ids}):
        details.setdefault(sid, Counter())[kind] = n
    bodies = dict(db.execute(text(
        "SELECT j.subject_id, count(*) FROM ai_calls c JOIN eval_jobs j ON j.id = c.eval_job_id"
        " WHERE c.call_scope IN ('evaluation', 'review') AND j.subject_id = ANY(CAST(:ids AS uuid[]))"
        " AND j.kind IN ('redo', 'review') AND (c.request <> CAST(:expired AS jsonb)"
        " OR (c.response IS NOT NULL AND c.response NOT IN (CAST('null' AS jsonb), CAST(:expired AS jsonb)))"
        " OR c.error -> 'message' IS NOT NULL) GROUP BY j.subject_id"),
        {"ids": subject_ids, "expired": json.dumps(EXPIRED)}).all())
    return details, bodies


def _count_keys(subject_id: uuid.UUID) -> int:
    """The keys under the subject's folder (a listing failure counts none and is logged by its class)."""
    try:
        return sum(1 for _ in blob_store().listing(subject_prefix(subject_id)))
    except Exception as exc:  # noqa: BLE001 - a report never fails on the store
        log.warning("detail expiry (dry run): the files of subject %s were not listed (%s)", subject_id, type(exc).__name__)
        return 0


# --- the report ------------------------------------------------------------------------------------------------------------

def report(db: Session) -> dict[str, Any]:
    """``GET /admin/evaluation/expiry`` (design §5, P4, P5), from the database only, on its clock (``as_of``): the settings'
    ``version`` (the switch's ``expected_version``), ``dry_run`` and ``detail_days``; the due subjects by reason and the
    oldest ``details_expire_at``; what the next pass would remove of them (details by kind, call bodies of their redo and
    review calls, ``call_scope`` ``evaluation`` / ``review``, not blank yet) and their open jobs; the expired subjects and
    the newest mark; the newest orphan pass's counts (its audit row, E20), null before the first. Counts, codes and times
    only: no text, no key, no id of a person or a subject."""
    from . import settings as eval_settings

    view = eval_settings.current(db)
    now = db.scalar(select(func.now()))
    due: Counter = Counter()
    oldest: datetime | None = None
    for reason, n, first in db.execute(text(
            f"SELECT {_REASON} AS reason, count(*), min(s.details_expire_at) FROM eval_subjects s WHERE {_DUE}"
            " GROUP BY 1"), {"now": now}):
        due[reason] = n
        oldest = first if oldest is None else min(oldest, first)
    details = Counter(dict(db.execute(text(
        f"SELECT d.kind, count(*) FROM eval_details d JOIN eval_subjects s ON s.id = d.subject_id WHERE {_DUE}"
        " GROUP BY d.kind"), {"now": now}).all()))
    bodies, open_jobs = db.execute(text(
        "SELECT (SELECT count(*) FROM ai_calls c JOIN eval_jobs j ON j.id = c.eval_job_id"
        f" JOIN eval_subjects s ON s.id = j.subject_id WHERE {_DUE} AND c.call_scope IN ('evaluation', 'review')"
        " AND j.kind IN ('redo', 'review') AND (c.request <> CAST(:expired AS jsonb)"
        " OR (c.response IS NOT NULL AND c.response NOT IN (CAST('null' AS jsonb), CAST(:expired AS jsonb)))"
        " OR c.error -> 'message' IS NOT NULL)),"
        f" (SELECT count(*) FROM eval_jobs j JOIN eval_subjects s ON s.id = j.subject_id WHERE {_DUE}"
        " AND j.status IN ('queued', 'running'))"), {"now": now, "expired": json.dumps(EXPIRED)}).one()
    expired, last_at = db.execute(text(
        "SELECT count(*), max(details_deleted_at) FROM eval_subjects WHERE details_deleted_at IS NOT NULL")).one()
    orphan = db.execute(text(
        "SELECT data, created_at FROM audit_log WHERE action = :action AND subject_type = :subject"
        " ORDER BY created_at DESC LIMIT 1"), {"action": AUDIT_ACTION, "subject": ORPHAN_SUBJECT}).first()
    orphans = None
    if orphan is not None:
        data = orphan.data or {}
        orphans = {"at": orphan.created_at.isoformat(), "dry_run": bool(data.get("dry_run")),
                   **{k: data.get(k) for k in ("folders", "keys", "young", "unexpired", "not_subject", "cut")}}
    return {
        "as_of": now.isoformat(), "version": view.version, "dry_run": view.expiry_dry_run, "detail_days": view.detail_days,
        "due": {"subjects": sum(due.values()), **{r: due[r] for r in REASONS},
                "oldest_expire_at": oldest.isoformat() if oldest else None},
        "would_remove": {"details": {k: details[k] for k in DETAIL_KINDS}, "call_bodies": bodies, "open_jobs": open_jobs},
        "expired": {"subjects": expired, "last_at": last_at.isoformat() if last_at else None},
        "orphans": orphans,
    }


# --- the orphan pass -------------------------------------------------------------------------------------------------------

def run_orphans(now: datetime | None = None, dry_run: bool | None = None, *,
                budget_s: float = PASS_BUDGET_S) -> OrphanPass:
    """One orphan pass (module docstring; design §7) at ``now`` (default: the database's clock); ``dry_run`` as
    :func:`run_pass`. The listing stops at ``budget_s`` (the folder being listed is dropped: more of its keys may follow
    the cut), the deletes at ``budget_s`` more. Returns its counts; logs one line per folder that goes (dry: would go; its
    subject id, why, its keys and the age of its newest key in days) and one summary line."""
    from . import settings as eval_settings

    started = time.monotonic()
    with session_scope() as db:
        now = _clock(db, now)
        if dry_run is None:
            dry_run = eval_settings.current(db).expiry_dry_run
    out = OrphanPass("dry_run" if dry_run else "done", bool(dry_run), now)
    try:
        folders = _list_folders(started, budget_s, out)
    except ValueError:  # a straying listing is a bug, not a retry
        raise
    except Exception as exc:  # noqa: BLE001 - the store's errors vary by backend; the next pass lists again
        log.warning("detail orphans: eval/live/ was not listed (%s); retried next pass", type(exc).__name__)
        out.state = "store_error"
        return out
    newest = {seg: max(at for _, at in keys) for seg, keys in folders.items()}
    old = sorted(seg for seg, at in newest.items() if at < now - ORPHAN_AFTER)
    out.young = len(folders) - len(old)
    gone = _gone_subjects(old)
    if gone is None:
        out.state = "locked"
        log.info("detail orphans: the expiry lock is held; nothing deleted, retried next pass")
        return out
    out.unexpired = len(old) - len(gone)
    # every key of every folder that goes is checked before the first delete
    doomed = {seg: [assert_live_key(seg, key) for key, _ in folders[seg]] for seg in old if seg in gone}
    store, deleting = blob_store(), time.monotonic()
    try:
        for seg, keys in doomed.items():
            if time.monotonic() - deleting >= budget_s:
                out.cut = True
                break
            days = (now - newest[seg]).days
            if not dry_run:
                try:
                    for key in keys:
                        store.delete(assert_live_key(seg, key))
                        out.keys += 1
                except Exception as exc:  # noqa: BLE001 - as the listing; the keys left stay old: the next pass
                    log.warning("detail orphans: folder %s stays until the next pass (%s)", seg, type(exc).__name__)
                    continue
            else:
                out.keys += len(keys)
            out.folders += 1
            log.info("detail orphans%s: folder %s subject %s keys %d newest %d days old", " (dry run)" if dry_run else "",
                     seg, gone[seg], len(keys), days)
    finally:  # the pass's counts (the report's), also when a delete raised
        _audit(out)
    log.info("detail orphans%s: folders %d keys %d; kept: young %d unexpired %d not_subject %d%s",
             " (dry run)" if dry_run else "", out.folders, out.keys, out.young, out.unexpired, out.not_subject,
             "; cut by the budget" if out.cut else "")
    return out


def _subject_segment(segment: str) -> bool:
    """A folder name :func:`subject_prefix` writes: a UUID in its canonical form."""
    try:
        return str(uuid.UUID(segment)) == segment
    except ValueError:
        return False


def _list_folders(started: float, budget_s: float, out: OrphanPass) -> dict[str, list[tuple[str, datetime]]]:
    """``eval/live/`` listed once: ``{folder: [(key, written at)]}`` of the folders named by a subject id; any other folder
    or key is counted (``not_subject``) and kept. A key outside ``eval/live/`` raises ``ValueError`` (nothing is deleted
    yet). Both stores list in key order, so a folder's keys come together: at the budget the listing stops and the folder
    being listed is dropped."""
    folders: dict[str, list[tuple[str, datetime]]] = {}
    strays: set[str] = set()
    last: str | None = None
    for key, at in blob_store().listing(LIVE_PREFIX):
        if not isinstance(key, str) or not key.startswith(LIVE_PREFIX):
            raise ValueError("a listed key outside eval/live/")
        if time.monotonic() - started >= budget_s:
            out.cut = True
            folders.pop(last, None)
            break
        segment, slash, _ = key[len(LIVE_PREFIX):].partition("/")
        if not slash or not _subject_segment(segment):
            strays.add(segment if slash else key)
            continue
        folders.setdefault(segment, []).append((key, at))
        last = segment
    out.not_subject = len(strays)
    return folders


def _gone_subjects(segments: list[str]) -> dict[str, str] | None:
    """Of the folders ``segments``, those whose subject row is absent or already marked: ``{folder: "absent" |
    "expired"}``; an unmarked subject's folder is never in it. None when the expiry try-lock is held."""
    gone: dict[str, str] = {}
    for i in range(0, len(segments), ORPHAN_LOOKUP):
        chunk = segments[i:i + ORPHAN_LOOKUP]
        with session_scope() as db:
            if not _locked(db):
                return None
            marked = dict(db.execute(text(
                "SELECT CAST(id AS text), details_deleted_at IS NOT NULL FROM eval_subjects"
                " WHERE id = ANY(CAST(:ids AS uuid[]))"), {"ids": chunk}).all())
        gone.update({seg: "absent" if seg not in marked else "expired" for seg in chunk if marked.get(seg, True)})
    return gone


# --- the command -----------------------------------------------------------------------------------------------------------

def _as_of(value: str) -> datetime:
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("an ISO 8601 time") from None
    if when.tzinfo is None or when.utcoffset() is None:
        raise argparse.ArgumentTypeError("the time needs a time-zone offset, e.g. 2026-12-10T00:00:00+00:00")
    return when


def main(argv: list[str] | None = None) -> int:
    """``run|orphans [--report] [--as-of ISO]``: one pass (``run``) or one orphan pass (``orphans``) now, one JSON line of
    counts; exit 0. It obeys the stored dry run; ``--report`` reports only; ``--as-of`` moves the pass's clock (never a row:
    the forced expiry of a drill; for ``orphans`` the 31-day floor too) and is refused (exit 2) with ``PARTROUTE_ENV=prod``
    or on the GCS store (P1): local throwaway stacks only."""
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.expiry",
                                     description="Expiry of evaluation details: one pass now.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, about in (("run", "one expiry pass (obeys the stored dry run)"),
                        ("orphans", "one pass over eval/live/ folders of absent or expired subjects (obeys the dry run)")):
        p = sub.add_parser(name, help=about)
        p.add_argument("--report", action="store_true", help="report only: nothing is changed")
        p.add_argument("--as-of", type=_as_of, help="the pass's clock, ISO 8601 with an offset (local throwaway stacks)")
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.as_of is not None and (settings.env == "prod" or settings.storage_backend == "gcs"):
        print(json.dumps({"code": "as_of_not_allowed",
                          "detail": "--as-of runs only on a local store outside prod (a throwaway stack)"}), file=sys.stderr)
        return 2
    one = run_pass if args.command == "run" else run_orphans
    out = one(now=args.as_of, dry_run=True if args.report else None)
    print(json.dumps(out.counts(), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command
    from .. import log_setup

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log_setup.quiet_http_clients()
    sys.exit(main())
