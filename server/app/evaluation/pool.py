"""The evaluation pool (scoring E2, design section 7.2), shared by the worker process (role ``dedicated``) and the API's
fallback threads (role ``fallback``, design section 7.4: ``fallback.gate`` before every claim, redo and review only, and the
monitor of a running job yields it once ``fallback.user_work_pending``).

Threads of one pool:

* **maintenance** (``partroute-eval-maintenance``): the presence row (``eval_workers``) every ``eval_presence_s`` and at
  start (a dedicated pool, or a fallback pool with evaluation threads); with the ``evaluation`` flag on the queue's own
  quick sweeps (reclaim of expired leases and the maximum-wait sweep every ``eval_reclaim_s``, presence pruning hourly).
  Never an evaluation thread: those may hold a job for half an hour, presence must not wait.
* **sweeps** (``partroute-eval-sweeps``): the sweeps later slices register (:func:`register_sweep`), apart from the
  maintenance thread so a slow one never delays presence or reclaim; :func:`run_sweeps_once` is the step tests call.
* **evaluation threads** (``partroute-eval-<role>-<i>``, flag on only): a fallback thread first asks the gate
  (:meth:`EvalPool.gate_wait`: a dedicated worker seen -> wait 30 s, user work -> wait one fallback poll); then take the
  CAD slot if free, claim (``cad_free`` = whether the slot was taken), run the job to its end
  (:func:`executors.run_claimed`; a fallback job's monitor checks for user work), release the slot, then wait one poll
  before the next claim (so the processes of a deployment share the work); idle -> wait ``eval_poll_s`` (fallback:
  ``eval_fallback_poll_s``). A claim committed after the stop began is yielded at once.
* **health** (``partroute-eval-health``, only when a port is given: the worker on ``$PORT``): ``GET /healthz`` 200 while
  the last presence write succeeded within 60 s and the maintenance thread lives, else 503.

``shutdown`` stops claiming, waits for the claims already started, yields every running job of this process in one
statement (``queue.release_worker``: the attempt is given back), sets every running executor's interrupt and joins the
threads until the deadline. A release that
cannot run leaves the jobs to the lease reclaim (which spends an attempt). With the flag off a dedicated pool writes only its
presence: no claim, no sweep (unless a registered sweep opts out of the flag).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from sqlalchemy import text

from ..config import effective_features, get_settings
from ..db import control_scope
from ..models import EVAL_WORKER_ROLES
from . import executors, fallback, queue, test_jobs

log = logging.getLogger("partroute.evaluation")

#: ``/healthz`` answers 200 while the last presence write is at most this old (the fallback gate's freshness).
HEALTH_FRESH_S = fallback.WORKER_FRESH_S
PRUNE_EVERY_S = 3600.0
#: How often the sweeps thread looks for due sweeps.
SWEEP_TICK_S = 1.0
#: The longest the shutdown waits for claims already started before it releases the process's jobs.
CLAIM_WAIT_S = 5.0


# ---------------------------------------------------------------------------------------------------- sweep registry

@dataclass(frozen=True)
class Sweep:
    name: str
    fn: Callable[[], Any]
    every_s: float
    roles: tuple[str, ...]
    with_flag_off: bool


#: name -> sweep, registered at import by the slice that brings it (E3's run settlement, E6's expiry).
_SWEEPS: dict[str, Sweep] = {}
#: (role, name) -> the monotonic time it last ran.
_LAST_RUN: dict[tuple[str, str], float] = {}


def register_sweep(name: str, fn: Callable[[], Any], *, every_s: float, roles: tuple[str, ...] = ("dedicated", "fallback"),
                   with_flag_off: bool = False) -> None:
    """Add a periodic sweep: every pool whose role is in ``roles`` calls ``fn()`` every ``every_s`` seconds on its sweeps
    thread, only while the ``evaluation`` flag is on unless ``with_flag_off``. ``fn`` opens its own short sessions, takes its
    own try-lock (one process runs it at a time) and returns within seconds. A name already registered is refused."""
    if name in _SWEEPS:
        raise ValueError(f"a sweep named {name!r} is already registered")
    roles = tuple(roles)
    if not roles or set(roles) - set(EVAL_WORKER_ROLES):
        raise ValueError(f"sweep roles {roles!r}")
    if not every_s > 0:
        raise ValueError("every_s is positive")
    _SWEEPS[name] = Sweep(name=name, fn=fn, every_s=float(every_s), roles=roles, with_flag_off=bool(with_flag_off))


def run_sweeps_once(role: str, *, flag_on: bool, now_mono: float) -> list[str]:
    """Run, in registration order, every registered sweep of ``role`` that is due at ``now_mono`` (never run yet, or its
    interval passed) and allowed by the flag; the names run. A sweep that raises is logged and the next one still runs; a
    database error in it is logged by its class and SQLSTATE only (``executors._log_failure``: a sweep's statements may
    carry result rows or score events, which SQLAlchemy's message would repeat)."""
    ran: list[str] = []
    for sweep in list(_SWEEPS.values()):
        if role not in sweep.roles or not (flag_on or sweep.with_flag_off):
            continue
        last = _LAST_RUN.get((role, sweep.name))
        if last is not None and now_mono - last < sweep.every_s:
            continue
        _LAST_RUN[(role, sweep.name)] = now_mono
        ran.append(sweep.name)
        try:
            sweep.fn()
        except Exception:  # noqa: BLE001 - never reaches the loop
            executors._log_failure(logging.ERROR, "evaluation sweep %s failed; the next sweep still runs", sweep.name)
    return ran


# -------------------------------------------------------------------------------------------------------------- pool

_PRESENCE = text(
    "INSERT INTO eval_workers (worker_id, role, started_at, seen_at, code_version, threads, cad_slots)"
    " VALUES (:worker_id, :role, :started_at, now(), :code_version, :threads, :cad_slots)"
    " ON CONFLICT (worker_id) DO UPDATE SET role = EXCLUDED.role, started_at = EXCLUDED.started_at, seen_at = now(),"
    " code_version = EXCLUDED.code_version, threads = EXCLUDED.threads, cad_slots = EXCLUDED.cad_slots")


class EvalPool:
    """The evaluation threads of one process (see the module docstring). ``health_port``: serve ``/healthz`` there (the
    worker passes ``$PORT``; the API never does: uvicorn holds that port)."""

    def __init__(self, *, role: str, threads: int, cad_slots: int = 1, health_port: int | None = None) -> None:
        if role not in EVAL_WORKER_ROLES:
            raise ValueError(f"worker role {role!r}")
        self.role = role
        self.threads = max(0, int(threads))
        self.cad_slots = max(1, int(cad_slots))
        self.cad = threading.BoundedSemaphore(self.cad_slots)
        self.worker_id = executors.worker_id_for(role)
        self.health_port = health_port
        self.flag_on = False
        self.started_at = datetime.now(UTC)
        self._stopping = threading.Event()  # no new claim
        self._halt = threading.Event()  # maintenance and sweeps stop
        self._lock = threading.Condition()
        self._claiming = 0  # evaluation threads inside a claim
        self._running: dict[uuid.UUID, threading.Event] = {}  # job -> its executor's interrupt
        self._eval_threads: list[threading.Thread] = []
        self._service_threads: list[threading.Thread] = []
        self._maintenance: threading.Thread | None = None
        self._presence_ok_mono: float | None = None
        self._http: ThreadingHTTPServer | None = None

    @property
    def writes_presence(self) -> bool:
        return self.role == "dedicated" or self.threads > 0

    # ---------------------------------------------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Start the threads (the health listener first: a port that cannot be bound fails the start)."""
        self.flag_on = effective_features(get_settings())["evaluation"]
        if self.health_port is not None:
            self._start_health(self.health_port)
        self._maintenance = self._thread(self._maintenance_loop, "partroute-eval-maintenance", self._service_threads)
        self._thread(self._sweeps_loop, "partroute-eval-sweeps", self._service_threads)
        if self.flag_on:
            for i in range(self.threads):
                self._thread(self._eval_loop, f"partroute-eval-{self.role}-{i}", self._eval_threads)
        # flag off: no claim; presence, and the sweeps that opt out of the flag (scoring E6: the two expiry sweeps)
        off = [s.name for s in _SWEEPS.values() if s.with_flag_off and self.role in s.roles]
        state = "on" if self.flag_on else f"off (presence and sweeps {', '.join(off)} only)" if off else "off (presence only)"
        log.info("evaluation pool %s started: flag %s, %d evaluation thread(s), %d CAD slot(s)", self.worker_id, state,
                 len(self._eval_threads), self.cad_slots)

    def _thread(self, target: Callable[[], None], name: str, into: list[threading.Thread]) -> threading.Thread:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        into.append(t)
        return t

    def shutdown(self, deadline_s: float = 8.0) -> int:
        """Stop: no new claim; every running job of this process yielded in one statement (attempt given back); every running
        executor interrupted; the threads joined until ``deadline_s``. The number of jobs released."""
        end = time.monotonic() + deadline_s
        with self._lock:
            self._stopping.set()
            # a claim already started may still commit: release after it, so no job released here is claimed again by
            # this process (each such claim would cost the job a yield); claims are bounded by the control pool's timeouts
            self._lock.wait_for(lambda: self._claiming == 0, timeout=min(CLAIM_WAIT_S, deadline_s))
        released = 0
        if self._eval_threads:
            try:
                released = queue.release_worker(self.worker_id)
            except Exception:  # noqa: BLE001 - the lease reclaim returns them (an attempt is spent)
                log.exception("evaluation pool %s: the release at shutdown failed; the lease reclaim returns its jobs",
                              self.worker_id)
        with self._lock:
            for interrupt in self._running.values():
                interrupt.set()
        for t in self._eval_threads:
            t.join(timeout=max(0.0, end - time.monotonic()))
        self._halt.set()
        if self._http is not None:
            self._http.shutdown()  # returns once serve_forever stopped (it polls every 0.5 s)
            self._http.server_close()
        for t in self._service_threads:
            t.join(timeout=max(0.0, end - time.monotonic()))
        busy = [t.name for t in self._eval_threads if t.is_alive()]
        log.info("evaluation pool %s stopped: %d running job(s) released%s", self.worker_id, released,
                 f"; still running past the deadline: {', '.join(busy)}" if busy else "")
        return released

    # ----------------------------------------------------------------------------------------------- maintenance

    def write_presence(self) -> bool:
        """Upsert this process's presence row (control pool); False when the write failed (logged)."""
        s = get_settings()
        try:
            with control_scope() as db:
                db.execute(_PRESENCE, {"worker_id": self.worker_id, "role": self.role,
                                       "started_at": self.started_at,
                                       "code_version": s.code_version[:80] if s.code_version else None,
                                       "threads": self.threads, "cad_slots": self.cad_slots})
        except Exception:  # noqa: BLE001 - retried at the next interval; /healthz turns 503 once it is stale
            log.warning("evaluation pool %s: its presence was not written", self.worker_id, exc_info=True)
            return False
        self._presence_ok_mono = time.monotonic()
        return True

    @staticmethod
    def _guarded(name: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 - retried at the next interval
            log.warning("evaluation %s failed; retried at the next interval", name, exc_info=True)

    def _maintenance_loop(self) -> None:
        s = get_settings()
        next_presence = next_reclaim = next_prune = time.monotonic()
        while not self._halt.is_set():
            now = time.monotonic()
            due: list[float] = []
            if self.writes_presence:
                if now >= next_presence:
                    self.write_presence()
                    next_presence = now + s.eval_presence_s
                due.append(next_presence)
            if self.flag_on:
                if now >= next_reclaim:
                    self._guarded("lease reclaim", queue.reclaim_expired)
                    self._guarded("maximum-wait sweep", queue.expire_waits)
                    next_reclaim = now + s.eval_reclaim_s
                if now >= next_prune:
                    self._guarded("presence pruning", queue.prune_workers)
                    next_prune = now + PRUNE_EVERY_S
                due += [next_reclaim, next_prune]
            wait = (min(due) - time.monotonic()) if due else SWEEP_TICK_S
            self._halt.wait(max(0.05, min(wait, SWEEP_TICK_S)))

    def _sweeps_loop(self) -> None:
        while not self._halt.is_set():
            run_sweeps_once(self.role, flag_on=self.flag_on, now_mono=time.monotonic())
            self._halt.wait(SWEEP_TICK_S)

    # ------------------------------------------------------------------------------------------- evaluation threads

    def gate_wait(self) -> float | None:
        """The fallback gate before a claim (design section 7.4): None -> claim now; else the seconds to wait first (a
        dedicated worker seen within 60 s -> ``fallback.WORKER_SEEN_SLEEP_S``; user work, or a gate that could not be read
        -> one fallback poll). A dedicated pool never waits here. Control pool."""
        if self.role != "fallback":
            return None
        poll = get_settings().eval_fallback_poll_s
        try:
            with control_scope() as db:
                reason = fallback.gate(db)
        except Exception:  # noqa: BLE001 - no claim without the gate: try at the next poll
            log.warning("evaluation pool %s: the fallback gate could not be read", self.worker_id, exc_info=True)
            return poll
        if reason == "worker_seen":
            return fallback.WORKER_SEEN_SLEEP_S
        return poll if reason == "user_work" else None

    def _eval_loop(self) -> None:
        s = get_settings()
        poll = s.eval_fallback_poll_s if self.role == "fallback" else s.eval_poll_s
        while True:
            if self._stopping.is_set():
                return
            wait = self.gate_wait()
            if wait is not None:
                self._stopping.wait(wait)
                continue
            with self._lock:
                if self._stopping.is_set():
                    return
                self._claiming += 1
            slot = self.cad.acquire(blocking=False)
            try:
                job = queue.claim(worker_id=self.worker_id, role=self.role, cad_free=slot,
                                  test_jobs=test_jobs.test_jobs_enabled(), real_kinds=executors.real_kinds())
            except Exception:  # noqa: BLE001 - the database or the control pool is busy: try at the next poll
                log.warning("evaluation pool %s: a claim failed", self.worker_id, exc_info=True)
                job = None
            finally:
                with self._lock:
                    self._claiming -= 1
                    self._lock.notify_all()
            if job is None:
                if slot:
                    self.cad.release()
                self._stopping.wait(poll)
                continue
            try:
                if self._stopping.is_set():  # claimed after the stop began (its release may have yielded it already)
                    queue.yield_job(job, cause="stopping")
                    return
                if slot and not queue.holds_cad(job):
                    self.cad.release()
                    slot = False
                self._run(job)
            except Exception:  # noqa: BLE001 - the job itself records its failures; keep the thread alive
                log.exception("evaluation pool %s: running job %s failed", self.worker_id, job.id)
            finally:
                if slot:
                    self.cad.release()
            # one poll before the next claim: the processes of a deployment share the work (the thread that just finished
            # would otherwise win every next claim, since the others wait their poll)
            self._stopping.wait(poll)

    def _run(self, job: queue.ClaimedJob) -> None:
        interrupt = threading.Event()
        with self._lock:
            self._running[job.id] = interrupt
            if self._stopping.is_set():  # the stop began after the claim: interrupt at once
                interrupt.set()
        try:
            executors.run_claimed(job, role=self.role, interrupt=interrupt,
                                  user_work=fallback.user_work_pending if self.role == "fallback" else None)
        finally:
            with self._lock:
                self._running.pop(job.id, None)

    # ------------------------------------------------------------------------------------------------------- health

    def health(self) -> tuple[int, dict[str, Any]]:
        """``/healthz``: 200 while the last presence write succeeded within 60 s and the maintenance thread lives, else 503."""
        seen = None if self._presence_ok_mono is None else time.monotonic() - self._presence_ok_mono
        alive = self._maintenance is not None and self._maintenance.is_alive()
        ok = alive and seen is not None and seen < HEALTH_FRESH_S
        return (200 if ok else 503), {"ok": ok, "role": self.role, "seen_s": None if seen is None else round(seen, 1)}

    def _start_health(self, port: int) -> None:
        pool = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the http.server hook
                if self.path.split("?", 1)[0] == "/healthz":
                    status, body = pool.health()
                else:
                    status, body = 404, {"ok": False}
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet: probes every 10 s
                return

        self._http = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self._http.daemon_threads = True
        self._thread(lambda: self._http.serve_forever(poll_interval=0.5), "partroute-eval-health", self._service_threads)
