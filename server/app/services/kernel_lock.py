"""A process-wide lock that meters how long callers wait for it and hold it.

:class:`MeteredLock` wraps one :class:`threading.Lock` with the same API (``acquire(blocking, timeout)``,
``release()``, ``locked()``, context manager) and the same semantics: not re-entrant, a timed or non-blocking acquire
returns False without taking it, ``release`` of an unlocked lock raises ``RuntimeError``, the block of a ``with``
releases it when it raises. Locking never depends on the counters: an exception raised by the metering (the clock, the
counters, the slow-wait log) after the lock was taken releases it again before propagating, and ``release`` frees the
lock before it meters the hold.

Asynchronous exceptions (``KeyboardInterrupt`` or another exception raised by a signal handler, which runs in the main
thread between bytecodes) are the one difference. :class:`threading.Lock` takes and frees itself in C, so such an
exception never leaves it held. This Python wrapper still has bytecode boundaries where it can: right after the
underlying ``acquire`` returned True and before the result is stored, and at the entry of ``__exit__`` / ``release``
before the underlying ``release`` runs. The lock then stays held and every later ``with`` blocks. Signal handlers only
run in the main thread, and the worker's SIGTERM / SIGINT handlers only set an event (uvicorn's request a shutdown),
so this needs main-thread code holding the lock when a raising handler runs: a script or a pytest run interrupted
by Ctrl+C.

Counters are cumulative since the process started (this process only; another worker process has its own): successful
acquisitions, acquires that returned False (``not_acquired``: a timed or non-blocking attempt), total / max wait,
total / max hold, and the waits longer than :data:`SLOW_WAIT_S`, each of which is also logged at WARNING. Every
acquire call is metered on its own: a caller that polls with short timeouts (``acquire(timeout=0.05)`` in a loop)
shows as several attempts that were not acquired, whose waits are in ``total_wait_s`` but are not merged into one
wait for ``max_wait_s`` or the warning.

Request attribution (task 11-19-modeling-speed-quick-wins, design §4.2): after its own metering, each acquire reports
its wait and each release its hold to the request timing scope of the calling context (``app.cad.timings.current()``),
when there is one. That report is guarded: an exception it raises is logged once and changes nothing about the lock or
the process counters; a thread without a scope reports nothing.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ..cad import timings

log = logging.getLogger("partroute.kernel_lock")

#: A single wait longer than this (seconds) is logged at WARNING.
SLOW_WAIT_S = 2.0

_report_failed = False  # the first failed request report is logged, later ones are not


def _report(waited_s: float | None = None, held_s: float | None = None, *, acquired: bool = True) -> None:
    """Attribute a wait or a hold to the calling context's request scope; never raises (``Exception``)."""
    global _report_failed
    try:
        sc = timings.current()
        if sc is not None:
            sc.lock(waited_s, held_s, acquired=acquired)
    except Exception:  # noqa: BLE001 - locking never depends on the request record
        if not _report_failed:
            _report_failed = True
            log.warning("kernel lock: the request timing report failed (logged once)", exc_info=True)


class MeteredLock:
    """:class:`threading.Lock` with wait / hold metering (see the module doc)."""

    def __init__(self, name: str, *, slow_wait_s: float = SLOW_WAIT_S) -> None:
        self.name = name
        self.slow_wait_s = slow_wait_s
        self._lock = threading.Lock()
        self._meter = threading.Lock()
        self._acquired_at: float | None = None  # written by the holder only
        self._acquisitions = 0
        self._not_acquired = 0
        self._slow_waits = 0
        self._wait_total = 0.0
        self._wait_max = 0.0
        self._hold_total = 0.0
        self._hold_max = 0.0

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        started = time.monotonic()
        acquired = False
        try:
            acquired = self._lock.acquire(blocking, timeout)
            now = time.monotonic()
            if acquired:
                self._acquired_at = now
            waited = now - started
            with self._meter:
                self._wait_total += waited
                if acquired:
                    self._acquisitions += 1
                    self._wait_max = max(self._wait_max, waited)
                else:
                    self._not_acquired += 1
                slow = acquired and waited > self.slow_wait_s
                if slow:
                    self._slow_waits += 1
            if slow:
                log.warning("%s lock: waited %.2f s (threshold %.1f s, thread %s)", self.name, waited, self.slow_wait_s,
                            threading.current_thread().name)
            _report(waited, acquired=acquired)
        except BaseException:
            # The caller never learns it got the lock, so it must not stay held (counters already updated stay).
            if acquired:
                self._acquired_at = None
                self._lock.release()
            raise
        return acquired

    #: ``with`` calls acquire itself (no wrapper frame in between), as threading.Lock's ``__enter__`` is its acquire.
    __enter__ = acquire

    def release(self) -> None:
        started, self._acquired_at = self._acquired_at, None
        self._lock.release()  # before any metering: nothing that can raise runs between here and the release
        if started is not None:
            held = time.monotonic() - started
            with self._meter:
                self._hold_total += held
                self._hold_max = max(self._hold_max, held)
            _report(held_s=held)

    def locked(self) -> bool:
        return self._lock.locked()

    def __exit__(self, *exc: Any) -> None:
        self.release()

    def stats(self) -> dict[str, Any]:
        """A snapshot of the counters (seconds), plus whether the lock is held now and for how long."""
        started = self._acquired_at
        with self._meter:
            out: dict[str, Any] = {
                "name": self.name, "scope": "process", "acquisitions": self._acquisitions, "not_acquired": self._not_acquired,
                "total_wait_s": round(self._wait_total, 6), "max_wait_s": round(self._wait_max, 6),
                "total_hold_s": round(self._hold_total, 6), "max_hold_s": round(self._hold_max, 6),
                "slow_waits": self._slow_waits, "slow_wait_threshold_s": self.slow_wait_s,
            }
        out["held"] = self._lock.locked()
        out["held_for_s"] = round(time.monotonic() - started, 6) if out["held"] and started is not None else None
        return out

    def __repr__(self) -> str:
        return f"<MeteredLock {self.name} {'locked' if self.locked() else 'unlocked'}>"
