"""Evaluation executors (scoring E2, design section 6): the contract, the registry and the run of one claimed job.

* An executor (:class:`Executor`) names the slot its job's model is frozen under (``purpose_of``; None: no model) and runs
  one claimed job (``run``) to an :class:`ExecResult` (re-exported from ``queue``). It holds no database session across
  slow work, polls :meth:`ExecContext.check` between steps and before each model request, records every model request
  through ``ctx.record_call`` (Tracer calls reach the same sink) and never writes a user's record. Its result reaches the
  database only through ``ExecResult.write``, inside the fenced write-back (``queue.complete``): a stale attempt writes
  nothing.
* ``REGISTRY`` maps a job kind to its executor; :func:`load` fills it (E4 ``redo``, E5 ``review`` and ``reviewer_test``;
  fixed cases run as a command, never a job), so a real job is claimed only by a process whose
  image has its executor (:func:`real_kinds`). Test-only jobs (``params.test``) run the executors of ``test_jobs``.
* :func:`run_claimed` starts the job's monitor (a thread: ``queue.monitor_tick`` every ``eval_check_s``), freezes the named
  model at first claim (an unusable, simulated or other configuration, or a configuration that is gone, ends the job
  ``not_run`` / ``model_unavailable``: an evaluation job never substitutes a model), runs the executor inside a non-live
  call scope with the durable call sink,
  and maps the outcome: a result -> the fenced write-back; an interrupt -> nothing to write; any other exception, also one
  raised by the result's ``write`` -> ``failed`` / ``internal_error`` (the trace is logged, never stored; a database error
  is logged by its class and SQLSTATE only, since its message carries the statement's parameters).
* :func:`run_until_idle` claims and runs jobs one after another in the calling thread: the synchronous drain of tests.

Calls are written as they finish, each in its own short transaction, with ``call_scope`` of the job kind and the job's id
(``ck_ai_calls_scope_links``: no node run, operation or execution link) and ``request.eval_attempt`` /
``request.eval_lease`` (the claim's token: the calls of a yielded run and of the run after it are told apart), and never
the whole text of a user turn the audit cut (no ``blobs`` row). Contract: ``.trellis/spec/backend/evaluation-queue.md``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session

from ..ai import call_identity, trace
from ..ai.trace import AiCallRecord
from ..config import get_settings
from ..db import session_scope
from ..models import AI_REQUEST_KINDS, EVAL_JOB_KINDS, EXECUTION_POLICIES
from . import expiry, queue, test_jobs
from .queue import ClaimedJob, ExecResult

__all__ = ["ExecContext", "ExecResult", "Executor", "Interrupted", "REGISTRY", "SCOPE_OF_KIND", "executor_for", "load",
           "real_kinds", "register", "run_claimed", "run_until_idle", "worker_id_for"]

log = logging.getLogger("partroute.evaluation")

#: The ``ai_calls.call_scope`` of a job kind's calls (never ``live``).
SCOPE_OF_KIND = {"redo": "evaluation", "review": "review", "fixed_case": "fixed_case", "reviewer_test": "reviewer_test"}
#: ``error`` of a job whose executor or write-back raised (the trace is logged, never stored).
INTERNAL_ERROR = {"code": "internal_error", "class": "system"}
#: ``error`` of a claimed job no executor of this process runs (a test job of an unknown name).
NO_EXECUTOR_ERROR = {"code": "no_executor", "class": "system"}
#: How long the end of a run waits for its monitor's last tick (a tick is bounded by the control pool's 2 s timeouts).
MONITOR_JOIN_S = 10.0


def _db_error(exc: BaseException | None) -> BaseException | None:
    """The database error in ``exc`` or its chain (cause, context), or None."""
    for _ in range(8):
        if exc is None:
            return None
        if isinstance(exc, StatementError) or type(exc).__module__.split(".")[0] == "psycopg":
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def _log_failure(level: int, message: str, *args: Any) -> None:
    """Log the exception being handled. A database error anywhere in its chain is logged by its class and SQLSTATE only,
    never its message or trace: SQLAlchemy's message carries the statement and its parameters (a call's request and
    response, the rows a result writes) and PostgreSQL's detail may hold the failing row. Anything else with its trace."""
    exc = sys.exc_info()[1]
    db_error = _db_error(exc)
    if db_error is None:
        log.log(level, message, *args, exc_info=True)
        return
    orig = getattr(db_error, "orig", None) or db_error
    log.log(level, message + " (%s; database error %s, sqlstate %s)", *args, type(exc).__name__, type(orig).__name__,
            getattr(orig, "sqlstate", None))


class Interrupted(Exception):
    """Raised by :meth:`ExecContext.check` once the job's interrupt is set: its monitor ended or lost the job (cancelled,
    yielded, hard cap, another attempt holds it), or the process is stopping."""


@dataclass(frozen=True)
class ExecContext:
    job: ClaimedJob
    interrupt: threading.Event
    record_call: Callable[[AiCallRecord], None]  # the job's durable sink; Tracer calls in this run reach it too

    def check(self) -> None:
        """Raise :class:`Interrupted` when the run must stop (call between steps and before each model request)."""
        if self.interrupt.is_set():
            raise Interrupted()


class Executor(Protocol):
    def purpose_of(self, job: ClaimedJob) -> str | None:
        """The slot to freeze the job's named model under; None: the job names no model to freeze."""

    def run(self, ctx: ExecContext) -> ExecResult:
        """Run the job; return its result (``write`` runs inside the fenced write-back)."""


#: kind -> executor (filled by :func:`load`: E4 redo; E5 review and reviewer_test).
REGISTRY: dict[str, Executor] = {}


def register(kind: str, executor: Executor) -> None:
    """Register the executor of a job kind (at import of the slice that brings it). Another executor for a kind that has
    one is refused; the same one again is a no-op."""
    if kind not in EVAL_JOB_KINDS:
        raise ValueError(f"job kind {kind!r}")
    if REGISTRY.get(kind) not in (None, executor):
        raise ValueError(f"an executor for {kind!r} is already registered")
    REGISTRY[kind] = executor


def executor_for(job: ClaimedJob) -> Executor | None:
    """The executor of a claimed job: a test job's by its ``params.test`` name, else the registered one of its kind."""
    if job.test is not None:
        return test_jobs.TEST_EXECUTORS.get(job.test)
    return REGISTRY.get(job.kind)


def real_kinds() -> tuple[str, ...]:
    """The job kinds this process has an executor for: the only real jobs its claims take (``queue.claim(real_kinds=)``)."""
    return tuple(REGISTRY)


def load() -> tuple[str, ...]:
    """Register every executor this image brings (E4: ``redo``, :mod:`app.evaluation.redo`; E5: ``review``,
    :mod:`app.evaluation.review`, and ``reviewer_test``, :mod:`app.evaluation.reviewer_test`) and its sweeps (E4: the
    hourly score export, :mod:`app.evaluation.score_export`; E5: ``reviewer_tests``; E6: ``detail_expiry``,
    :mod:`app.evaluation.expiry`, which runs with the flag off too; routing R4: ``routing_proposals``,
    :mod:`app.services.routing_proposals`), and return :func:`real_kinds`. Called by the worker and the API before their pool starts, and by tests; registration is
    explicit (never a side effect of an import), so a test that replaced ``REGISTRY`` / ``pool._SWEEPS`` gets them by
    calling it again."""
    from ..services import routing_proposals
    from . import expiry, redo, review, reviewer_test, score_export

    register("redo", redo.EXECUTOR)
    register("review", review.EXECUTOR)
    register("reviewer_test", reviewer_test.EXECUTOR)
    score_export.register()
    reviewer_test.register()
    expiry.register()
    routing_proposals.register()
    return real_kinds()


#: Tells apart processes that share a host name and a pid (Review G2): container instances may report the same host name
#: (Cloud Run's is ``localhost``) and run their entry point as the same pid, and ``queue.release_worker`` yields the running
#: jobs of exactly one worker id at shutdown. Drawn once per process (a forked child differs by its pid).
_PROCESS_TOKEN = uuid.uuid4().hex[:8]


def worker_id_for(role: str) -> str:
    """``<hostname>-<token>:<pid>:<role>``, at most 80 characters (the host name is cut, never the token, the pid or the
    role). The token is drawn once per process, so the id names one live process even where host names and pids repeat."""
    tail = f"-{_PROCESS_TOKEN}:{os.getpid()}:{role}"
    return socket.gethostname()[: max(0, 80 - len(tail))] + tail


# ----------------------------------------------------------------------------------------------------------- monitor

class _Monitor:
    """The monitor thread of one running job: ``queue.monitor_tick`` every ``check_s`` until it stops the job (setting the
    executor's interrupt) or the run ends."""

    def __init__(self, state: queue.MonitorState, check_s: float) -> None:
        self.state = state
        self.check_s = check_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"partroute-eval-monitor-{state.job.id.hex[:8]}", daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.check_s):
            if not queue.monitor_tick(self.state, time.monotonic()):
                return

    def __enter__(self) -> _Monitor:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._thread.join(timeout=MONITOR_JOIN_S)


# --------------------------------------------------------------------------------------------------------- call sink

def _eval_calls(job: ClaimedJob) -> Callable[[AiCallRecord], None]:
    """The durable sink of one attempt (the pattern of the engine's ``_durable_calls``): each finished request is written at
    once in its own transaction, redacted as every stored record, with the job's non-live scope and id whatever scope the
    executor's own code entered, and the attempt and lease in its request. A write that fails is logged and left: an
    evaluation executor records only through this sink. A stale attempt's calls are written too (the spend was real).

    The whole text of a user turn the audit cut (``AiCallRecord.full_messages``) is never a ``blobs`` row (a shared row,
    which an evaluation never writes: AC17). A ``redo`` or ``review`` call stores it under its subject's folder,
    ``eval/live/<subject>/calls/<sha256>`` (``full_key``), which expires with the subject (scoring E6); a ``fixed_case`` or
    ``reviewer_test`` call (no subject; team-owned or file-based content), or a job whose subject link is gone, drops it as
    the benchmark's sink does, and so does a store that fails: the row keeps the cut turn, its length and SHA-256
    (``reconstruction: unknown``)."""
    call_scope = SCOPE_OF_KIND[job.kind]
    full_prefix = (f"{expiry.subject_prefix(job.subject_id)}calls/"
                   if job.kind in ("redo", "review") and job.subject_id is not None else None)

    def record(call: AiCallRecord) -> None:
        from ..services import ai as ai_svc
        from ..services.ai_modeling import redact_calls

        call.request["eval_attempt"] = job.attempt  # kept by every later copy of the record
        call.request["eval_lease"] = str(job.lease_token)
        if full_prefix is None:
            call.full_messages = {}  # no subject folder to keep it in
        try:
            identity = dict(call.identity or call_identity.stamp_record(call.model_dump()))
            identity.update(call_scope=call_scope, eval_job_id=job.id)
            (stored,) = redact_calls([call])
            stored.identity = identity
            with session_scope() as db:
                db.execute(text("SET LOCAL lock_timeout = '3s'"))
                ai_svc.record_calls(db, [stored], None, full_prefix=full_prefix)
        except Exception:  # noqa: BLE001 - never breaks the run
            _log_failure(logging.WARNING, "evaluation job %s attempt %s: a model call was not written as it finished",
                         job.id, job.attempt)

    return record


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


def _identity(job: ClaimedJob) -> call_identity.CallIdentity:
    """The request the job's calls belong to: ``params.request_kind`` / ``execution_policy`` when they are known values,
    ``params.root_request_id`` (else the job's own id), in the job kind's non-live scope."""
    params = job.params or {}
    kind = params.get("request_kind")
    policy = params.get("execution_policy")
    return call_identity.CallIdentity(
        request_kind=kind if kind in AI_REQUEST_KINDS else None,
        root_request_id=_uuid(params.get("root_request_id")) or job.id,
        execution_policy=policy if policy in EXECUTION_POLICIES else None,
        call_scope=SCOPE_OF_KIND[job.kind], eval_job_id=job.id)


# ---------------------------------------------------------------------------------------------------- claim-time freeze

def _model_unavailable() -> ExecResult:
    return ExecResult(status="not_run", not_run_reason="model_unavailable")


def _freeze(job: ClaimedJob, executor: Executor) -> ClaimedJob | ExecResult | None:
    """Freeze the job's named model at its first claim (a retry reuses the stored snapshot): ``services.ai.freeze_model``
    under the executor's slot, accepted only as a real snapshot of exactly that configuration, then stored with a fenced
    update. A ``ProviderError``, a simulated snapshot or another configuration -> ``not_run`` / ``model_unavailable`` (the
    job never runs on a substitute). A job whose executor names a slot but whose configuration is gone
    (``model_config_id`` null: the row was deleted, ``ON DELETE SET NULL``, before or after a snapshot was stored) ends
    the same way: a stored snapshot of a deleted configuration is never run, and nothing names another model (E2
    follow-up 5). None: the attempt no longer holds the job."""
    purpose = executor.purpose_of(job)
    if purpose is None:
        return job
    if job.model_config_id is None:
        log.info("evaluation job %s: the configuration it named is gone; not run", job.id)
        return _model_unavailable()
    if job.model_snapshot is not None:
        return job
    from ..ai.providers.base import ProviderError
    from ..services import ai as ai_svc

    with session_scope() as db:
        nested = db.begin_nested()
        try:
            snapshot = ai_svc.freeze_model(db, purpose, job.model_config_id)
        except ProviderError as exc:
            nested.rollback()
            log.info("evaluation job %s: its model %s is not usable at claim (%s)", job.id, job.model_config_id, exc.code)
            return _model_unavailable()
        if snapshot.get("simulated") is True or snapshot.get("config_id") != str(job.model_config_id):
            nested.rollback()
            log.info("evaluation job %s: its model %s resolved to %s at claim; not run", job.id, job.model_config_id,
                     "the simulated model" if snapshot.get("simulated") is True else "another configuration")
            return _model_unavailable()
        nested.commit()
        stored = _store_snapshot(db, job, snapshot)
    if not stored:
        log.info("evaluation job %s attempt %s: lost before its model was frozen", job.id, job.attempt)
        return None
    return dataclasses.replace(job, model_snapshot=snapshot)


def _store_snapshot(db: Session, job: ClaimedJob, snapshot: dict) -> bool:
    return db.execute(text(
        "UPDATE eval_jobs SET model_snapshot = CAST(:snapshot AS jsonb), updated_at = now()"
        " WHERE status = 'running' AND id = :id AND lease_token = :token"),
        {"snapshot": json.dumps(snapshot), "id": job.id, "token": job.lease_token}).rowcount == 1


# ------------------------------------------------------------------------------------------------------------- runs

def _finish(job: ClaimedJob, result: ExecResult) -> bool:
    """The fenced write-back; one that raises (the result's ``write``, or the database) rolls back and the job then ends
    ``failed`` / ``internal_error`` in a fresh fenced transaction. False: nothing of this attempt was written."""
    try:
        return queue.complete(job, result)
    except Exception:  # noqa: BLE001 - the trace goes to the log, never into the job
        _log_failure(logging.ERROR, "evaluation job %s attempt %s: the write-back failed; the job ends failed", job.id,
                     job.attempt)
    try:
        return queue.complete(job, ExecResult(status="failed", error=dict(INTERNAL_ERROR)))
    except Exception:  # noqa: BLE001 - left to the lease reclaim
        _log_failure(logging.ERROR, "evaluation job %s attempt %s: its failure was not written; the lease reclaim ends it",
                     job.id, job.attempt)
        return False


def run_claimed(job: ClaimedJob, *, role: str, interrupt: threading.Event | None = None,
                user_work: Callable[[Session], bool] | None = None) -> bool:
    """Run one claimed job to its end in the calling thread (design section 6.2). ``interrupt``: the event the process sets
    when it stops (the pool passes one per job); ``user_work``: the fallback role's user-work check for the monitor.
    Returns True when this attempt's write-back was accepted; the caller releases the CAD slot after it returns. The thread
    is occupied until the executor returns, also after its monitor ended the job (a hard cap): one job per thread."""
    executor = executor_for(job)
    s = get_settings()
    state = queue.monitor_state(job, now_mono=time.monotonic(), test_jobs=test_jobs.test_jobs_enabled(), user_work=user_work)
    if interrupt is not None:
        state.interrupt = interrupt
    with _Monitor(state, s.eval_check_s):
        if executor is None:
            log.error("evaluation job %s (%s, test %s): no executor in this process", job.id, job.kind, job.test)
            return _finish(job, ExecResult(status="failed", error=dict(NO_EXECUTOR_ERROR)))
        try:
            frozen = _freeze(job, executor)
        except Exception:  # noqa: BLE001
            _log_failure(logging.ERROR, "evaluation job %s attempt %s: freezing its model failed", job.id, job.attempt)
            return _finish(job, ExecResult(status="failed", error=dict(INTERNAL_ERROR)))
        if frozen is None:
            return False
        if isinstance(frozen, ExecResult):
            return _finish(job, frozen)
        job = frozen
        ctx = ExecContext(job=job, interrupt=state.interrupt, record_call=_eval_calls(job))
        try:
            with call_identity.scope(_identity(job)), trace.record_scope(ctx.record_call):
                result = executor.run(ctx)
        except Interrupted:
            if state.cause is None:  # the process is stopping (its release may already have yielded the job)
                try:
                    queue.yield_job(job, cause="stopping")
                except Exception:  # noqa: BLE001 - left to the lease reclaim
                    log.warning("evaluation job %s: the yield of an interrupted run failed", job.id, exc_info=True)
            else:
                log.info("evaluation job %s attempt %s: interrupted (%s)", job.id, job.attempt, state.cause)
            return False
        except Exception:  # noqa: BLE001 - the trace goes to the log, never into the job
            _log_failure(logging.ERROR, "evaluation job %s attempt %s: the executor failed", job.id, job.attempt)
            return _finish(job, ExecResult(status="failed", error=dict(INTERNAL_ERROR)))
        if not isinstance(result, ExecResult):
            log.error("evaluation job %s: the executor returned %s, not an ExecResult", job.id, type(result).__name__)
            return _finish(job, ExecResult(status="failed", error=dict(INTERNAL_ERROR)))
        return _finish(job, result)


def run_until_idle(*, max_jobs: int = 100, role: str = "dedicated", worker_id: str | None = None) -> int:
    """Claim and run jobs one after another in the calling thread (no pool, no CAD slot) until none is claimable (or the
    claim lock is busy) or ``max_jobs`` ran; the number run. The synchronous drain of tests (as ``engine.run_until_idle``)."""
    me = worker_id or worker_id_for(role)
    ran = 0
    while ran < max_jobs:
        job = queue.claim(worker_id=me, role=role, cad_free=True, test_jobs=test_jobs.test_jobs_enabled(),
                          real_kinds=real_kinds())
        if job is None:
            break
        run_claimed(job, role=role)
        ran += 1
    return ran
