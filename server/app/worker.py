"""Workflow workers.

Inline: the API process starts a WorkerPool (PARTROUTE_INLINE_WORKER=true).
Standalone: `python -m app.worker` runs the same loop as its own service.
The first thread also dispatches outbox events into notifications.
Agent attempts (collaboration queue) run only on their own threads (PARTROUTE_AGENT_THREADS, default 1): a
multi-step agent never holds a workflow thread, and workflow threads never claim agent attempts.
AI native: main-agent turns of the AI workspace run on their own threads too (PARTROUTE_ASSISTANT_THREADS, default 1);
the first one also follows active sub-agents, so a finished one wakes its main agent with no page open.
Drawing recognition pages run on their own threads (PARTROUTE_RECOGNITION_THREADS, default 1): claim one page, work it
with no database session, write it back; the first workflow thread fails pages whose lease expired.
"""

from __future__ import annotations

import logging
import signal
import threading
import time

from . import log_setup
from .config import get_settings
from .db import control_scope, session_scope
from .workflow import engine

log = logging.getLogger("partroute.worker")

OUTBOX_EVERY_SECONDS = 2.0
#: How often the first assistant thread follows the runs of active sub-agents (design §2.6).
FOLLOW_EVERY_SECONDS = 2.0
#: How often the first workflow thread deletes expired model stage previews (services/engine_previews.py).
PRUNE_EVERY_SECONDS = 3600.0


def dispatch_outbox(limit: int = 100) -> int:
    """One outbox pass in its own transaction; never raises into the loop."""
    from .services.outbox import dispatch_pending

    try:
        with session_scope() as db:
            return dispatch_pending(db, limit)
    except Exception:  # noqa: BLE001 - notifications must not stop the workers
        log.exception("outbox dispatch failed")
        return 0


def run_one_agent() -> bool:
    """One agent execution / review from the collaboration queue; False when idle.
    The attempt records its own failures; this never raises into the loop."""
    from .services import agent_runtime

    try:
        return agent_runtime.claim_and_run_one()
    except Exception:  # noqa: BLE001
        log.exception("agent runtime step failed")
        return False


def prune_previews() -> int:
    """Delete model stage previews past their retention (also while the flag is off); never raises into the loop."""
    from .services import engine_previews

    try:
        return engine_previews.prune()
    except Exception:  # noqa: BLE001
        log.exception("model stage preview retention failed")
        return 0


def recover_agent_leases() -> int:
    from .services import agent_runtime

    try:
        with session_scope() as db:
            n = agent_runtime.recover_expired(db)
        if n:
            log.warning("recovered %d expired agent executions", n)
        return n
    except Exception:  # noqa: BLE001
        log.exception("agent lease recovery failed")
        return 0


def recover_recognition_leases() -> int:
    from .services import drawing_recognition

    try:
        with session_scope() as db:
            n = drawing_recognition.recover_expired(db)
        if n:
            log.warning("failed %d recognition pages whose lease expired", n)
        return n
    except Exception:  # noqa: BLE001
        log.exception("recognition lease recovery failed")
        return 0


def _handlers():
    from .workflow.handlers import HANDLERS

    return HANDLERS


def _sweep_engine_jobs() -> None:
    """Remove the CAD job folders a dead supervisor left (``engine_runner.sweep_orphans``); never stops start-up."""
    try:
        from .cad import engine_runner

        engine_runner.sweep_orphans()
    except Exception:  # noqa: BLE001
        log.exception("engine job sweep failed")


class WorkerPool:
    def __init__(self, threads: int = 2, poll_seconds: float | None = None, agent_threads: int | None = None,
                 assistant_threads: int | None = None, recognition_threads: int | None = None):
        self.threads = max(1, threads)
        self.agent_threads = max(0, get_settings().agent_threads if agent_threads is None else agent_threads)
        self.assistant_threads = max(0, get_settings().assistant_threads if assistant_threads is None else assistant_threads)
        self.recognition_threads = max(0, get_settings().recognition_threads if recognition_threads is None else recognition_threads)
        self.poll = poll_seconds or get_settings().worker_poll_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        from .services.feature_flags import record_rollout

        get_settings().validate_runtime_environment()
        with session_scope() as db:
            record_rollout(db, source="worker")
        _sweep_engine_jobs()  # before its threads start any CAD job
        handlers = _handlers()
        for i in range(self.threads):
            t = threading.Thread(target=self._loop, args=(handlers, i), name=f"partroute-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        for i in range(self.agent_threads):
            t = threading.Thread(target=self._agent_loop, name=f"partroute-agent-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        for i in range(self.assistant_threads):
            t = threading.Thread(target=self._assistant_loop, name=f"partroute-assistant-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        if self.assistant_threads:
            # Its own thread: a turn that runs for minutes never delays the wake-up of another conversation's main agent.
            t = threading.Thread(target=self._follow_loop, name="partroute-assistant-follow", daemon=True)
            t.start()
            self._threads.append(t)
        for i in range(self.recognition_threads):
            t = threading.Thread(target=self._recognition_loop, name=f"partroute-recognition-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("worker pool started with %d workflow, %d agent, %d assistant and %d recognition threads", self.threads,
                 self.agent_threads, self.assistant_threads, self.recognition_threads)

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=timeout)

    def _loop(self, handlers, index: int) -> None:
        last_recover = 0.0
        last_outbox = 0.0
        last_prune = 0.0
        while not self._stop.is_set():
            try:
                if index == 0 and time.monotonic() - last_recover > 15:
                    with control_scope() as db:  # C10: claim / recover on the control pool, never behind long work
                        n = engine.recover_expired(db)
                    if n:
                        log.warning("recovered %d expired node runs", n)
                    recover_agent_leases()
                    recover_recognition_leases()  # here, not on a recognition thread: that one may be the hung one
                    last_recover = time.monotonic()
                if index == 0 and time.monotonic() - last_prune > PRUNE_EVERY_SECONDS:
                    prune_previews()
                    last_prune = time.monotonic()
                if index == 0 and time.monotonic() - last_outbox > OUTBOX_EVERY_SECONDS:
                    dispatch_outbox()
                    last_outbox = time.monotonic()
                with control_scope() as db:
                    nr = engine.claim_next(db)
                    nid = nr.id if nr else None
                if nid is None:
                    self._stop.wait(self.poll)
                    continue
                engine.execute_claimed(nid, handlers)
            except Exception:  # keep the loop alive; the node itself records failures
                log.exception("worker loop error")
                self._stop.wait(self.poll)

    def _agent_loop(self) -> None:
        """Agent attempts only (design §6.6): claim one, run it to its write-back, repeat; idle → wait."""
        while not self._stop.is_set():
            if not run_one_agent():
                self._stop.wait(self.poll)

    def _assistant_loop(self) -> None:
        """AI native (design §2.6): main-agent turns only — claim one, run it to its end, repeat; idle → wait (never raises)."""
        from .services import orchestrator

        while not self._stop.is_set():
            if not orchestrator.run_next_turn():
                self._stop.wait(self.poll)

    def _recognition_loop(self) -> None:
        """Drawing recognition pages only: claim → work (no session) → write back, one page at a time; idle → wait (never
        raises). Expired leases are failed by the first workflow thread."""
        from .services import drawing_recognition

        while not self._stop.is_set():
            if not drawing_recognition.run_next():
                self._stop.wait(self.poll)

    def _follow_loop(self) -> None:
        """AI native: follow the active sub-agents every FOLLOW_EVERY_SECONDS, so a finished one wakes its main agent with no
        page open (never raises)."""
        from .services import orchestrator

        while not self._stop.wait(FOLLOW_EVERY_SECONDS):
            orchestrator.follow_children()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log_setup.quiet_http_clients()  # no model request's URL (the gateway host) in the log
    from .cad import runtime_profile

    runtime_profile.require()  # background jobs build, check and export on the same CAD stack as the API
    runtime_profile.require_worker()  # ... and build on the same ocp worker
    s = get_settings()
    from .cad.dwg import dwg_runtime

    dwg_runtime(s.libredwg_bin_dir)  # AC05: probed before any step, never inside a drawing step's transaction
    pool = WorkerPool(threads=s.worker_threads, agent_threads=s.agent_threads, assistant_threads=s.assistant_threads,
                      recognition_threads=s.recognition_threads)
    pool.start()
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    done.wait()
    pool.stop()


if __name__ == "__main__":
    main()
