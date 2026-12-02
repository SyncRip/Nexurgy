"""The hourly score export to ``eval-scores/`` and its reload (scoring E4 step 11; the task's ``design.md`` §9).

**Export.** :func:`register` (called by ``executors.load``) registers the sweep ``score_export`` for the dedicated and the
fallback pool, flag on only, checked every :data:`EXPORT_CHECK_S`. A pass is one short transaction on the business pool:

1. ``pg_try_advisory_xact_lock(SCORE_EXPORT_LOCK)``; held elsewhere → nothing (``locked``);
2. unless forced, nothing while the newest ``eval_exports`` row is younger than :data:`DUE_AFTER_S` (``not_due``), so a
   deployment with a worker and an API pool still exports about once an hour;
3. the watermark is the newest ``eval_exports.last_occurred_at`` (none before the first pass); the events with
   ``occurred_at`` above it and at most ``now - 15 min`` are the new ones. Without one, nothing is written
   (``nothing_new``); else the new events (at most :data:`EXPORT_CHUNK` per file) and those of the hour before the
   watermark go, ordered by ``occurred_at``, to a **new key** ``eval-scores/<yyyy-mm-dd>/<hh>-<sha16>.jsonl`` (UTC hour
   of the pass; sha16 of the first and the last idempotency key; ``put`` never replaces), then one ``eval_exports`` row.

The hour of overlap re-exports the events of transactions that committed late; the 15-minute lag keeps a pass from
running ahead of open ones. The reload drops the repeats. Every event type goes, ``reset`` included.

**File format** ``score-event/1``: UTF-8 JSON Lines, one event per line, keys sorted, a null column left out; columns as
:data:`EXPORTED` plus ``"format": "score-event/1"``. **Never in a line** (:data:`DROPPED`): ``result_id`` (a row link; the
reload leaves it null, readers group on ``result_key``) and the author's user and agent ids (the author kind stays).
Score events hold numbers, codes, opaque ids and a reset's reason, never request or reply text (mark comments and review
texts are ``eval_details``), never a credential or an address.

**Closed reviewer tests** (E5, design §8): the same pass writes the tests closed since their own watermark (``kind =
'reviewer_tests'``, on ``finished_at``; the same lag, no overlap: each closed test goes once, decision B17) to
``eval-scores/reviewer-tests/<yyyy-mm-dd>/<hh>-<sha16>.jsonl``, format ``reviewer-test/1`` (:data:`TEST_EXPORTED`: numbers
and codes; never the actor's ids or the item-set row link, :data:`TEST_DROPPED`). A running test is never exported. Reloaded by id (``ON CONFLICT DO NOTHING``; a configuration that is gone becomes null, the copies stay), so
reviews keep counting after a database reset without new tests.

**Ended redo jobs ``not_run``** (E6, its design §10): the same pass writes the redo jobs that ended ``not_run`` for a reason
the board counts as availability (``live_scores.NOT_RUN_AVAILABILITY``) since their own watermark (``kind =
'redo_not_run'``, on ``finished_at``; the lag, no overlap: each job once) to
``eval-scores/not-run/<yyyy-mm-dd>/<hh>-<sha16>.jsonl``, format ``redo-not-run/1`` (:data:`NOT_RUN_EXPORTED`: the job's
id, kind, policy, configuration and the snapshot's version, provider and model id, null for a job never claimed; the
reason and the end; numbers and codes only). Reloaded as ended jobs by id (``ON CONFLICT DO NOTHING``): ``kind 'redo'``,
``status 'not_run'``, ``priority 30`` (the redo's), ``subject_id`` null, ``dedupe_key 'reload:<id>'``, the snapshot when
it had a version (else none: the board reads the configuration's version, as before the reset), ``not_before =
deadline_at = finished_at``, ``summary {"reloaded": true}``; a configuration that is gone becomes null. The board's
availability is then the same after a reset.

**Reload** (:func:`reload_scores`, ``POST /admin/evaluation/scores/reload``): every ``.jsonl`` key under ``eval-scores/``
outside ``reviewer-tests/`` and ``not-run/``, each line parsed and checked, repeats dropped by idempotency key and id,
inserted oldest first with their own ``id`` and ``occurred_at`` (epochs and the period start read them) and ``ON CONFLICT
DO NOTHING``; a ``supersedes_id`` whose event is absent becomes null; a line the table refuses is counted, never fatal.
The ``eval_exports`` row of every file read comes back too, so the watermark survives a database reset. Then the tests
files (their counts under ``reviewer_tests``) and the ended jobs (under ``not_run``). A second reload adds nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, exists, func, null, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from ..db import session_scope
from ..errors import AppError
from ..models import EvalExport, EvalJob, EvalReviewerTest, ModelConfigRow, ScoreEvent, User
from ..services.audit import audit
from ..storage import blob_store
from .live_scores import NOT_RUN_AVAILABILITY
from .locks import SCORE_EXPORT_LOCK

log = logging.getLogger("partroute.evaluation")

FORMAT = "score-event/1"
PREFIX = "eval-scores/"
CONTENT_TYPE = "application/x-ndjson"
SWEEP = "score_export"
#: How often a pool's sweeps thread asks whether an export is due.
EXPORT_CHECK_S = 600.0
#: The export's period, deployment-wide.
EXPORT_EVERY_S = 3600
#: A pass writes only when the newest export is at least this old (the period less half a check).
DUE_AFTER_S = EXPORT_EVERY_S - int(EXPORT_CHECK_S) // 2
#: Events younger than this stay for the next pass (transactions still open).
EXPORT_LAG_S = 900
#: The hour before the watermark that every pass exports again.
EXPORT_OVERLAP_S = 3600
#: At most this many new events per file (a ``not_run`` file adds the rest of its last ``finished_at``), and at most this
#: many files per pass (a backlog continues next pass).
EXPORT_CHUNK = 20_000
EXPORT_MAX_FILES = 10

#: The columns a line holds, in table order (E5 added ``model_id`` and the reviewer's ``reviewer_provider``,
#: ``reviewer_model_id``, ``reviewer_model_id_reported``, ``packet_mode``: strings, and ``model_ids_reported``: a list of
#: strings, B24; an older line lacks them, read as null).
EXPORTED = ("id", "event_type", "idempotency_key", "occurred_at", "result_key", "subject_key", "origin", "kind",
            "execution_policy", "result_produced_at", "model_config_id", "config_version", "provider", "model_id",
            "model_id_reported", "model_ids_reported", "status", "outcome_class", "tokens_in", "tokens_out", "wall_ms",
            "check_status", "check_scope", "mark_value", "supersedes_id", "author_kind", "verdict", "reviewer_config_id",
            "reviewer_config_version", "reviewer_prompt_version", "reviewer_provider", "reviewer_model_id",
            "reviewer_model_id_reported", "packet_mode", "reassessment_id", "reason")
#: The columns that never leave the database: a row link and the person or agent who wrote the event.
DROPPED = ("result_id", "author_user_id", "author_agent_id")

_UUIDS = frozenset({"id", "result_key", "subject_key", "model_config_id", "supersedes_id", "reviewer_config_id",
                    "reassessment_id"})
_TIMES = frozenset({"occurred_at", "result_produced_at"})
_INTS = frozenset({"config_version", "tokens_in", "tokens_out", "wall_ms", "reviewer_config_version"})
_REQUIRED = ("id", "event_type", "idempotency_key", "occurred_at", "kind")
_COLUMNS = tuple(getattr(ScoreEvent, name) for name in EXPORTED)
#: ``eval_exports.kind`` of each record type (one watermark each).
SCORES, TESTS, NOT_RUN = "scores", "reviewer_tests", "redo_not_run"

#: Closed reviewer tests (E5): their own format, prefix and columns, in table order.
TEST_FORMAT = "reviewer-test/1"
TEST_PREFIX = f"{PREFIX}reviewer-tests/"
TEST_EXPORTED = ("id", "kind", "config_id", "config_version", "reviewer_prompt_version", "packet_mode", "provider",
                 "model_id", "item_set_sha256", "trigger", "status", "items", "wrong_items", "wrong_caught",
                 "right_items", "right_failed", "unknown", "invalid", "check_items", "check_caught", "lower_bound",
                 "by_class", "rule_version", "tokens_in", "tokens_out", "actor_kind", "created_at", "finished_at")
#: A row link (item sets are loaded again under new ids) and the person or agent who started a manual test.
TEST_DROPPED = ("item_set_id", "actor_user_id", "actor_agent_id")
TEST_CLOSED = ("passed", "failed", "incomplete", "cancelled")
_TEST_UUIDS = frozenset({"id", "config_id"})
_TEST_TIMES = frozenset({"created_at", "finished_at"})
_TEST_INTS = frozenset({"config_version", "items", "wrong_items", "wrong_caught", "right_items", "right_failed",
                        "unknown", "invalid", "check_items", "check_caught", "tokens_in", "tokens_out"})
_TEST_REQUIRED = ("id", "kind", "config_version", "reviewer_prompt_version", "packet_mode", "provider", "model_id",
                  "item_set_sha256", "trigger", "status", "items", "created_at", "finished_at")
_TEST_COLUMNS = tuple(getattr(EvalReviewerTest, name) for name in TEST_EXPORTED)
#: Ended redo jobs ``not_run`` (E6): their format, prefix and fields (the snapshot's ``config_version``, ``provider`` and
#: ``model_id``; ``execution_policy`` from ``params``); a reloaded job takes the redo's priority.
NOT_RUN_FORMAT = "redo-not-run/1"
NOT_RUN_PREFIX = f"{PREFIX}not-run/"
NOT_RUN_EXPORTED = ("id", "task_kind", "execution_policy", "model_config_id", "config_version", "provider", "model_id",
                    "not_run_reason", "finished_at")
_NOT_RUN_REQUIRED = ("id", "task_kind", "execution_policy", "not_run_reason", "finished_at")
_NOT_RUN_SNAPSHOT = ("config_version", "provider", "model_id")
NOT_RUN_PRIORITY = 30
_NOT_RUN_COLUMNS = (EvalJob.id, EvalJob.task_kind, EvalJob.params["execution_policy"].astext.label("execution_policy"),
                    EvalJob.model_config_id,
                    EvalJob.model_snapshot["config_version"].astext.cast(Integer).label("config_version"),
                    EvalJob.model_snapshot["provider"].astext.label("provider"),
                    EvalJob.model_snapshot["model_id"].astext.label("model_id"), EvalJob.not_run_reason,
                    EvalJob.finished_at)
_ORDER = (ScoreEvent.occurred_at, ScoreEvent.idempotency_key)
#: Existing keys and ids are read in batches of this size.
_READ_BATCH = 1000


@dataclass(frozen=True)
class ExportPass:
    """What one pass did: ``exported``, ``nothing_new``, ``not_due`` or ``locked``; the keys written and their lines."""

    state: str
    keys: tuple[str, ...] = ()
    events: int = 0
    tests: int = 0
    not_run: int = 0


# --- export ----------------------------------------------------------------------------------------------------------------

def register() -> None:
    """Register the sweep once per process (``executors.load`` may run again: a test that replaced the registry)."""
    from . import pool

    if SWEEP not in pool._SWEEPS:
        pool.register_sweep(SWEEP, sweep, every_s=EXPORT_CHECK_S)


def sweep() -> None:
    """The registered sweep: one pass when due. A failure reaches ``pool.run_sweeps_once``, which logs a database error by
    its class and SQLSTATE only."""
    out = export_scores()
    if out.keys:
        log.info("score export: %d event line(s) in %d new file(s) under %s", out.events, len(out.keys), PREFIX)


def export_scores(*, now: datetime | None = None, force: bool = False) -> ExportPass:
    """One export pass (module docstring). ``now`` replaces the database clock for the window (tests); ``force`` skips the
    due check, never the lock."""
    with session_scope() as db:
        db.execute(text("SET LOCAL statement_timeout = '60s'"))
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        if not db.scalar(select(func.pg_try_advisory_xact_lock(SCORE_EXPORT_LOCK))):
            return ExportPass("locked")
        if not force and not _due(db):
            return ExportPass("not_due")
        now = now or db.scalar(select(func.now()))
        upper = now - timedelta(seconds=EXPORT_LAG_S)
        keys: list[str] = []
        lines = {SCORES: 0, TESTS: 0, NOT_RUN: 0}
        for kind, export_file in ((SCORES, _export_file), (TESTS, _export_tests_file), (NOT_RUN, _export_not_run_file)):
            for _ in range(EXPORT_MAX_FILES):
                written = export_file(db, now, upper)
                if written is None:
                    break
                key, count, full = written
                keys.append(key)
                lines[kind] += count
                if not full:
                    break
        return ExportPass("exported" if keys else "nothing_new", tuple(keys), lines[SCORES], lines[TESTS], lines[NOT_RUN])


def _due(db: Session) -> bool:
    recent = EvalExport.created_at > func.now() - timedelta(seconds=DUE_AFTER_S)
    return not db.scalar(select(exists().where(recent)))


def _export_file(db: Session, now: datetime, upper: datetime) -> tuple[str, int, bool] | None:
    """One file and its ``eval_exports`` row; None when no event is newer than the watermark."""
    mark = db.scalar(select(func.max(EvalExport.last_occurred_at)).where(EvalExport.kind == SCORES))
    new_q = select(*_COLUMNS).where(ScoreEvent.occurred_at <= upper)
    if mark is not None:
        new_q = new_q.where(ScoreEvent.occurred_at > mark)
    new = db.execute(new_q.order_by(*_ORDER).limit(EXPORT_CHUNK)).all()
    if not new:
        return None
    overlap = [] if mark is None else db.execute(select(*_COLUMNS).where(
        ScoreEvent.occurred_at > mark - timedelta(seconds=EXPORT_OVERLAP_S), ScoreEvent.occurred_at <= mark,
    ).order_by(*_ORDER)).all()
    rows = [*overlap, *new]
    digest = hashlib.sha256(f"{rows[0].idempotency_key}\n{rows[-1].idempotency_key}".encode()).hexdigest()[:16]
    when = now.astimezone(UTC)
    key = f"{PREFIX}{when:%Y-%m-%d}/{when:%H}-{digest}.jsonl"
    blob_store().put(key, "".join(line(r._mapping) + "\n" for r in rows).encode("utf-8"), CONTENT_TYPE)
    db.execute(pg_insert(EvalExport).values(
        id=uuid.uuid4(), kind=SCORES, last_occurred_at=new[-1].occurred_at, key=key, events=len(rows),
    ).on_conflict_do_nothing(constraint="uq_eval_exports_key"))
    db.flush()
    return key, len(rows), len(new) == EXPORT_CHUNK


def _export_tests_file(db: Session, now: datetime, upper: datetime) -> tuple[str, int, bool] | None:
    """One file of the reviewer tests closed above the watermark and at most ``upper`` (each exported once: no overlap,
    decision B17) and its ``eval_exports`` row (``reviewer_tests``); None when there is none."""
    t = EvalReviewerTest
    mark = db.scalar(select(func.max(EvalExport.last_occurred_at)).where(EvalExport.kind == TESTS))
    new_q = select(*_TEST_COLUMNS).where(t.status.in_(TEST_CLOSED), t.finished_at <= upper)
    if mark is not None:
        new_q = new_q.where(t.finished_at > mark)
    rows = new = db.execute(new_q.order_by(t.finished_at, t.id).limit(EXPORT_CHUNK)).all()
    if not new:
        return None
    digest = hashlib.sha256(f"{rows[0].id}\n{rows[-1].id}".encode()).hexdigest()[:16]
    when = now.astimezone(UTC)
    key = f"{TEST_PREFIX}{when:%Y-%m-%d}/{when:%H}-{digest}.jsonl"
    blob_store().put(key, "".join(test_line(r._mapping) + "\n" for r in rows).encode("utf-8"), CONTENT_TYPE)
    db.execute(pg_insert(EvalExport).values(
        id=uuid.uuid4(), kind=TESTS, last_occurred_at=new[-1].finished_at, key=key, events=len(rows),
    ).on_conflict_do_nothing(constraint="uq_eval_exports_key"))
    db.flush()
    return key, len(rows), len(new) == EXPORT_CHUNK


def _export_not_run_file(db: Session, now: datetime, upper: datetime) -> tuple[str, int, bool] | None:
    """One file of the redo jobs that ended ``not_run`` for a counted reason above the watermark and at most ``upper``
    (each once: no overlap) and its ``eval_exports`` row (``redo_not_run``); None when there is none. A full file also takes
    the rest of its last ``finished_at``: ``expire_waits`` ends many jobs at one ``now()``, and the next file's ``>
    watermark`` would skip them (Gate G2)."""
    j = EvalJob
    mark = db.scalar(select(func.max(EvalExport.last_occurred_at)).where(EvalExport.kind == NOT_RUN))
    ended = select(*_NOT_RUN_COLUMNS).where(j.kind == "redo", j.status == "not_run",
                                            j.not_run_reason.in_(NOT_RUN_AVAILABILITY), j.finished_at <= upper)
    new_q = ended if mark is None else ended.where(j.finished_at > mark)
    rows = new = db.execute(new_q.order_by(j.finished_at, j.id).limit(EXPORT_CHUNK)).all()
    if not new:
        return None
    full = len(new) == EXPORT_CHUNK
    if full:
        rows = new = [*new, *db.execute(ended.where(j.finished_at == new[-1].finished_at, j.id > new[-1].id)
                                        .order_by(j.id)).all()]
    digest = hashlib.sha256(f"{rows[0].id}\n{rows[-1].id}".encode()).hexdigest()[:16]
    when = now.astimezone(UTC)
    key = f"{NOT_RUN_PREFIX}{when:%Y-%m-%d}/{when:%H}-{digest}.jsonl"
    blob_store().put(key, "".join(not_run_line(r._mapping) + "\n" for r in rows).encode("utf-8"), CONTENT_TYPE)
    db.execute(pg_insert(EvalExport).values(
        id=uuid.uuid4(), kind=NOT_RUN, last_occurred_at=new[-1].finished_at, key=key, events=len(rows),
    ).on_conflict_do_nothing(constraint="uq_eval_exports_key"))
    db.flush()
    return key, len(rows), full


def line(event: Any) -> str:
    """One event (a mapping of at least :data:`EXPORTED`) as its line, without the newline."""
    out: dict[str, Any] = {"format": FORMAT}
    for name in EXPORTED:
        value = event[name]
        if value is None:
            continue
        if isinstance(value, uuid.UUID):
            value = str(value)
        elif isinstance(value, datetime):
            value = value.astimezone(UTC).isoformat()
        out[name] = value
    return json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def test_line(test: Any) -> str:
    """One closed reviewer test (a mapping of at least :data:`TEST_EXPORTED`) as its line, without the newline."""
    out: dict[str, Any] = {"format": TEST_FORMAT}
    for name in TEST_EXPORTED:
        value = test[name]
        if value is None:
            continue
        if isinstance(value, uuid.UUID):
            value = str(value)
        elif isinstance(value, datetime):
            value = value.astimezone(UTC).isoformat()
        elif isinstance(value, Decimal):
            value = float(value)
        out[name] = value
    return json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def not_run_line(job: Any) -> str:
    """One ended job (a mapping of at least :data:`NOT_RUN_EXPORTED`) as its line, without the newline."""
    out: dict[str, Any] = {"format": NOT_RUN_FORMAT}
    for name in NOT_RUN_EXPORTED:
        value = job[name]
        if value is None:
            continue
        if isinstance(value, uuid.UUID):
            value = str(value)
        elif isinstance(value, datetime):
            value = value.astimezone(UTC).isoformat()
        out[name] = value
    return json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# --- reload ----------------------------------------------------------------------------------------------------------------

def parse(raw: str) -> dict[str, Any] | None:
    """One line back to column values (every :data:`EXPORTED` name, null when absent); None for a line that is not a
    ``score-event/1`` event (bad JSON, another format, an unknown key, a wrong type, a required column missing)."""
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("format") != FORMAT or set(obj) - {"format", *EXPORTED}:
        return None
    out: dict[str, Any] = {}
    for name in EXPORTED:
        value = obj.get(name)
        if value is not None:
            value = _value(name, value)
            if value is None:
                return None
        out[name] = value
    return None if any(out[name] is None for name in _REQUIRED) else out


def _value(name: str, value: Any) -> Any:
    try:
        if name in _UUIDS:
            return uuid.UUID(value) if isinstance(value, str) else None
        if name in _TIMES:
            when = datetime.fromisoformat(value) if isinstance(value, str) else None
            return when if when is not None and when.tzinfo is not None else None
    except ValueError:
        return None
    if name in _INTS:
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    if name == "check_scope":
        return value if isinstance(value, dict) else None
    if name == "model_ids_reported":
        return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else None
    return value if isinstance(value, str) else None


def reload_scores(db: Session, actor: User) -> dict[str, int]:
    """Load every exported file back (module docstring) in the caller's transaction; the counts. 409 ``export_running``
    while an export pass or another reload holds the lock."""
    if not db.scalar(select(func.pg_try_advisory_xact_lock(SCORE_EXPORT_LOCK))):
        raise AppError(409, "export_running", "A score export or reload is running; try again in a minute.")
    store = blob_store()
    counts = {"files": 0, "bad_files": 0, "lines": 0, "bad_lines": 0, "repeats": 0, "inserted": 0, "present": 0,
              "refused": 0, "exports_restored": 0}
    events: dict[str, dict[str, Any]] = {}
    ids: set[uuid.UUID] = set()
    files: list[tuple[str, datetime, datetime, int]] = []
    for key, written in sorted(store.listing(PREFIX)):
        if not key.endswith(".jsonl") or key.startswith((TEST_PREFIX, NOT_RUN_PREFIX)):
            continue
        try:
            raw_lines = store.get(key).decode("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            counts["bad_files"] += 1
            continue
        counts["files"] += 1
        newest: datetime | None = None
        good = 0
        for raw in raw_lines:
            if not raw.strip():
                continue
            counts["lines"] += 1
            event = parse(raw)
            if event is None:
                counts["bad_lines"] += 1
                continue
            good += 1
            newest = event["occurred_at"] if newest is None else max(newest, event["occurred_at"])
            if event["idempotency_key"] in events or event["id"] in ids:
                counts["repeats"] += 1  # the overlap of the next file, or a file loaded twice
                continue
            events[event["idempotency_key"]] = event
            ids.add(event["id"])
        if newest is not None:
            files.append((key, written, newest, good))
    present = _present(db, events)
    for event in sorted(events.values(), key=lambda e: (e["occurred_at"], e["idempotency_key"])):
        if event["idempotency_key"] in present:
            counts["present"] += 1
            continue
        counts[_insert(db, event)] += 1
    for key, written, newest, good in files:
        restored = db.execute(pg_insert(EvalExport).values(
            id=uuid.uuid4(), kind=SCORES, last_occurred_at=newest, key=key, events=good, created_at=written,
        ).on_conflict_do_nothing(constraint="uq_eval_exports_key").returning(EvalExport.id)).scalar_one_or_none()
        counts["exports_restored"] += restored is not None
    out: dict[str, Any] = {**counts, "reviewer_tests": _reload_tests(db, store), "not_run": _reload_not_run(db, store)}
    audit(db, action="evaluation.scores.reload", subject_type="score_export", subject_id=PREFIX.rstrip("/"),
          user_id=actor.id, data=out)
    db.flush()
    return out


def parse_test(raw: str) -> dict[str, Any] | None:
    """One ``reviewer-test/1`` line back to column values (every :data:`TEST_EXPORTED` name, null when absent); None for
    a line that is not one (bad JSON, another format, an unknown key, a wrong type, a required column missing, a test
    that is not closed)."""
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("format") != TEST_FORMAT or set(obj) - {"format", *TEST_EXPORTED}:
        return None
    out: dict[str, Any] = {}
    for name in TEST_EXPORTED:
        value = obj.get(name)
        if value is not None:
            value = _test_value(name, value)
            if value is None:
                return None
        out[name] = value
    if any(out[name] is None for name in _TEST_REQUIRED) or out["status"] not in TEST_CLOSED:
        return None
    return out


def _test_value(name: str, value: Any) -> Any:
    if name in _TEST_UUIDS or name in _TEST_TIMES:
        return _value("id" if name in _TEST_UUIDS else "occurred_at", value)
    if name in _TEST_INTS:
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    if name == "lower_bound":
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        return Decimal(str(value)) if ok else None
    if name == "by_class":
        return value if isinstance(value, dict) else None
    return value if isinstance(value, str) else None


def _reload_tests(db: Session, store: Any) -> dict[str, int]:
    """The closed reviewer tests of every file under :data:`TEST_PREFIX`, inserted by id (``ON CONFLICT DO NOTHING``, a
    savepoint each: a row the table refuses is counted); their ``eval_exports`` rows (``reviewer_tests``) return."""
    counts = {"files": 0, "bad_files": 0, "lines": 0, "bad_lines": 0, "repeats": 0, "inserted": 0, "present": 0,
              "refused": 0, "exports_restored": 0}
    tests: dict[uuid.UUID, dict[str, Any]] = {}
    files: list[tuple[str, datetime, datetime, int]] = []
    for key, written in sorted(store.listing(TEST_PREFIX)):
        if not key.endswith(".jsonl"):
            continue
        try:
            raw_lines = store.get(key).decode("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            counts["bad_files"] += 1
            continue
        counts["files"] += 1
        newest: datetime | None = None
        good = 0
        for raw in raw_lines:
            if not raw.strip():
                continue
            counts["lines"] += 1
            test = parse_test(raw)
            if test is None:
                counts["bad_lines"] += 1
                continue
            good += 1
            newest = test["finished_at"] if newest is None else max(newest, test["finished_at"])
            if test["id"] in tests:
                counts["repeats"] += 1
                continue
            tests[test["id"]] = test
        if newest is not None:
            files.append((key, written, newest, good))
    present = (set(db.scalars(select(EvalReviewerTest.id).where(EvalReviewerTest.id.in_(list(tests)))))
               if tests else set())
    for test in sorted(tests.values(), key=lambda t: (t["finished_at"], str(t["id"]))):
        if test["id"] in present:
            counts["present"] += 1
            continue
        values = dict(test)
        config = values.pop("config_id")
        if config is not None:  # a configuration that is gone: null, as its deletion would have left it
            values["config_id"] = select(ModelConfigRow.id).where(ModelConfigRow.id == config).scalar_subquery()
        try:
            with db.begin_nested():
                got = db.execute(pg_insert(EvalReviewerTest).values(**values).on_conflict_do_nothing()
                                 .returning(EvalReviewerTest.id)).scalar_one_or_none()
        except (IntegrityError, DataError):
            counts["refused"] += 1
            continue
        counts["inserted" if got is not None else "present"] += 1
    for key, written, newest, good in files:
        restored = db.execute(pg_insert(EvalExport).values(
            id=uuid.uuid4(), kind=TESTS, last_occurred_at=newest, key=key, events=good, created_at=written,
        ).on_conflict_do_nothing(constraint="uq_eval_exports_key").returning(EvalExport.id)).scalar_one_or_none()
        counts["exports_restored"] += restored is not None
    return counts


def parse_not_run(raw: str) -> dict[str, Any] | None:
    """One ``redo-not-run/1`` line back to values (every :data:`NOT_RUN_EXPORTED` name, null when absent); None for a line
    that is not one (bad JSON, another format, an unknown key, a wrong type, a required field missing, a reason the board
    does not count)."""
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("format") != NOT_RUN_FORMAT or set(obj) - {"format", *NOT_RUN_EXPORTED}:
        return None
    out: dict[str, Any] = {}
    for name in NOT_RUN_EXPORTED:
        value = obj.get(name)
        if value is not None:
            if name in ("id", "model_config_id", "finished_at"):
                value = _value("id" if name != "finished_at" else "occurred_at", value)
            elif name == "config_version":
                value = value if isinstance(value, int) and not isinstance(value, bool) else None
            elif not isinstance(value, str):
                value = None
            if value is None:
                return None
        out[name] = value
    if any(out[name] is None for name in _NOT_RUN_REQUIRED) or out["not_run_reason"] not in NOT_RUN_AVAILABILITY:
        return None
    return out


def _reload_not_run(db: Session, store: Any) -> dict[str, int]:
    """The ended jobs of every file under :data:`NOT_RUN_PREFIX`, inserted by id as ended redo jobs (module docstring;
    ``ON CONFLICT DO NOTHING``, a savepoint each: a row the table refuses is counted); their ``eval_exports`` rows
    (``redo_not_run``) return."""
    counts = {"files": 0, "bad_files": 0, "lines": 0, "bad_lines": 0, "repeats": 0, "inserted": 0, "present": 0,
              "refused": 0, "exports_restored": 0}
    jobs: dict[uuid.UUID, dict[str, Any]] = {}
    files: list[tuple[str, datetime, datetime, int]] = []
    for key, written in sorted(store.listing(NOT_RUN_PREFIX)):
        if not key.endswith(".jsonl"):
            continue
        try:
            raw_lines = store.get(key).decode("utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            counts["bad_files"] += 1
            continue
        counts["files"] += 1
        newest: datetime | None = None
        good = 0
        for raw in raw_lines:
            if not raw.strip():
                continue
            counts["lines"] += 1
            job = parse_not_run(raw)
            if job is None:
                counts["bad_lines"] += 1
                continue
            good += 1
            newest = job["finished_at"] if newest is None else max(newest, job["finished_at"])
            if job["id"] in jobs:
                counts["repeats"] += 1
                continue
            jobs[job["id"]] = job
        if newest is not None:
            files.append((key, written, newest, good))
    present = set(db.scalars(select(EvalJob.id).where(EvalJob.id.in_(list(jobs))))) if jobs else set()
    for job in sorted(jobs.values(), key=lambda j: (j["finished_at"], str(j["id"]))):
        if job["id"] in present:
            counts["present"] += 1
            continue
        # the snapshot when it had a version; else SQL NULL (Core would write JSON null), as for a job never claimed
        snapshot = {k: job[k] for k in _NOT_RUN_SNAPSHOT} if job["config_version"] is not None else null()
        values: dict[str, Any] = {
            "id": job["id"], "kind": "redo", "status": "not_run", "priority": NOT_RUN_PRIORITY,
            "dedupe_key": f"reload:{job['id']}", "task_kind": job["task_kind"], "model_snapshot": snapshot,
            "subject_id": None, "params": {"execution_policy": job["execution_policy"]}, "summary": {"reloaded": True},
            "not_before": job["finished_at"], "deadline_at": job["finished_at"], "finished_at": job["finished_at"],
            "not_run_reason": job["not_run_reason"]}
        if job["model_config_id"] is not None:  # a configuration that is gone: null, as its deletion would have left it
            values["model_config_id"] = (select(ModelConfigRow.id).where(ModelConfigRow.id == job["model_config_id"])
                                         .scalar_subquery())
        try:
            with db.begin_nested():
                got = db.execute(pg_insert(EvalJob).values(**values).on_conflict_do_nothing()
                                 .returning(EvalJob.id)).scalar_one_or_none()
        except (IntegrityError, DataError):
            counts["refused"] += 1
            continue
        counts["inserted" if got is not None else "present"] += 1
    for key, written, newest, good in files:
        restored = db.execute(pg_insert(EvalExport).values(
            id=uuid.uuid4(), kind=NOT_RUN, last_occurred_at=newest, key=key, events=good, created_at=written,
        ).on_conflict_do_nothing(constraint="uq_eval_exports_key").returning(EvalExport.id)).scalar_one_or_none()
        counts["exports_restored"] += restored is not None
    return counts


def _present(db: Session, events: dict[str, dict[str, Any]]) -> set[str]:
    """The idempotency keys of ``events`` the table holds already (by key, or by the event's id)."""
    keys = list(events)
    found: set[str] = set()
    for i in range(0, len(keys), _READ_BATCH):
        batch = keys[i:i + _READ_BATCH]
        by_id = {events[k]["id"]: k for k in batch}
        found.update(db.scalars(select(ScoreEvent.idempotency_key).where(ScoreEvent.idempotency_key.in_(batch))))
        found.update(by_id[eid] for eid in db.scalars(select(ScoreEvent.id).where(ScoreEvent.id.in_(list(by_id)))))
    return found


def _insert(db: Session, event: dict[str, Any]) -> str:
    """One event in its own savepoint; ``inserted``, ``present`` (a conflict) or ``refused`` (the table's checks)."""
    earlier = ScoreEvent.__table__.alias("earlier")
    values = dict(event)
    supersedes = values.pop("supersedes_id")
    if supersedes is not None:
        values["supersedes_id"] = select(earlier.c.id).where(earlier.c.id == supersedes).scalar_subquery()
    try:
        with db.begin_nested():
            got = db.execute(pg_insert(ScoreEvent).values(**values).on_conflict_do_nothing()
                             .returning(ScoreEvent.id)).scalar_one_or_none()
    except (IntegrityError, DataError):
        return "refused"
    return "inserted" if got is not None else "present"
