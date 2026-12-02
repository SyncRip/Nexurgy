"""Database engine and session helpers (SQLAlchemy 2, psycopg 3).

Two pools (WP03): the business pool (``engine`` / ``new_session`` / ``session_scope``: requests, steps, workers) and the
control pool (``control_scope``: a step's cancel flag, lease renewal and live guard, the worker's claim / recover sweep),
small and with short checkout and statement timeouts, so a business pool held by slow work never delays a control read.
A third, the capture pool (``capture_scope``, scoring E4), holds one connection (plus one overflow) for the evaluation
capture on a user's modeling path: a 0.2 s checkout, 250 ms statements and 100 ms lock waits, created only when the first
capture runs. All report who holds their connections (:func:`holders`, the hold log) and their load (:func:`pool_stats`)."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import QueuePool

from .config import get_settings

log = logging.getLogger("partroute.db")


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal: sessionmaker[Session] | None = None
_control_engine = None
_ControlSession: sessionmaker[Session] | None = None
_capture_engine = None

#: The capture pool (scoring E4, design §4): one connection plus one overflow, a 0.2 s checkout, and server-side statement
#: and lock timeouts that fit the capture's 0.5 s budget on the user's path.
CAPTURE_POOL_SIZE, CAPTURE_MAX_OVERFLOW, CAPTURE_POOL_TIMEOUT_S = 1, 1, 0.2
CAPTURE_STATEMENT_TIMEOUT_MS, CAPTURE_LOCK_TIMEOUT_MS = 250, 100


@dataclass
class Owner:
    """Who checks connections out — the HTTP request (method and path) or the workflow step (``node_run <id>``) — and
    what it is doing now (``phase``, set by :func:`phase`); read live by :func:`holders` and the hold log."""

    name: str
    phase: str | None = None

    def __str__(self) -> str:
        return self.name


#: AC05: the owner of the connections checked out in this context, else the thread's name. Read at checkout and kept
#: with the connection until its checkin.
_OWNER: ContextVar[Owner | None] = ContextVar("db_owner", default=None)


@dataclass
class _Hold:
    since: float
    owner: Owner
    pid: int | None
    pool: str


_HELD: dict[int, _Hold] = {}  # connection record -> hold
_HELD_LOCK = threading.Lock()
_PEAK: dict[str, int] = {}  # pool -> most connections lent out at once (since start / reset_engine)


class _Pool(QueuePool):
    """QueuePool that counts the threads waiting for one of its connections (C14 ``waiters``)."""

    waiting = 0

    def _do_get(self):  # type: ignore[no-untyped-def]
        with _HELD_LOCK:
            self.waiting += 1
        try:
            return super()._do_get()
        finally:
            with _HELD_LOCK:
                self.waiting -= 1


def engine():
    global _engine, _SessionLocal
    if _engine is None:
        s = get_settings()
        _engine = create_engine(s.database_url, pool_pre_ping=True, future=True, poolclass=_Pool, pool_size=s.database_pool_size,
                                max_overflow=s.database_max_overflow, pool_timeout=s.database_pool_timeout_s)
        _attribute(_engine)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def control_engine():
    """C10: the control pool — its own connections, a checkout timeout and a server-side statement / lock timeout of a
    few seconds (``control_*`` settings); its sessions carry ``info["control"]`` (never business writes)."""
    global _control_engine, _ControlSession
    if _control_engine is None:
        s = get_settings()
        ms = int(s.control_statement_timeout_s * 1000)
        _control_engine = create_engine(
            s.database_url, pool_pre_ping=True, future=True, poolclass=_Pool, pool_size=s.control_pool_size,
            max_overflow=s.control_max_overflow, pool_timeout=s.control_pool_timeout_s,
            connect_args={"connect_timeout": max(2, math.ceil(s.control_pool_timeout_s)),
                          "options": f"-c statement_timeout={ms} -c lock_timeout={ms}"})
        _attribute(_control_engine, "control")
        _ControlSession = sessionmaker(bind=_control_engine, expire_on_commit=False, future=True, info={"control": True})
    return _control_engine


def capture_engine():
    """The capture pool (scoring E4): never the business pool (its checkout waits 30 s) nor the control pool (claims and
    leases). Created at the first capture, so a process whose flag is off never opens it."""
    global _capture_engine
    if _capture_engine is None:
        s = get_settings()
        _capture_engine = create_engine(
            s.database_url, pool_pre_ping=True, future=True, poolclass=_Pool, pool_size=CAPTURE_POOL_SIZE,
            max_overflow=CAPTURE_MAX_OVERFLOW, pool_timeout=CAPTURE_POOL_TIMEOUT_S,
            connect_args={"connect_timeout": 2,  # libpq's minimum
                          "options": f"-c statement_timeout={CAPTURE_STATEMENT_TIMEOUT_MS} "
                                     f"-c lock_timeout={CAPTURE_LOCK_TIMEOUT_MS}"})
        _attribute(_capture_engine, "capture")
    return _capture_engine


def capture_created() -> bool:
    """Whether this process opened the capture pool (tests: the flag off creates none)."""
    return _capture_engine is not None


def reset_engine() -> None:
    """Drop the cached engines (tests switch databases)."""
    global _engine, _SessionLocal, _control_engine, _ControlSession, _capture_engine
    for e in (_engine, _control_engine, _capture_engine):
        if e is not None:
            e.dispose()
    _engine = _SessionLocal = _control_engine = _ControlSession = _capture_engine = None
    with _HELD_LOCK:
        _HELD.clear()
        _PEAK.clear()


@contextmanager
def owner(tag: str) -> Iterator[None]:
    """The owner the connections checked out inside this block are attributed to (:func:`holders`, the hold log)."""
    token = _OWNER.set(Owner(tag))
    try:
        yield
    finally:
        _OWNER.reset(token)


@contextmanager
def phase(name: str) -> Iterator[None]:
    """C14: what the current owner is doing inside this block (``drawing.draw``, ``delivery.package`` …), shown with
    its held connections; nothing without an owner."""
    who = _OWNER.get()
    if who is None:
        yield
        return
    before, who.phase = who.phase, name
    try:
        yield
    finally:
        who.phase = before


def holders() -> list[dict[str, Any]]:
    """AC05 / C14: the connections lent out now by both pools, longest held first — owner, PostgreSQL backend pid,
    seconds held, pool and the owner's current phase (never the SQL, its parameters or the URL)."""
    now = time.monotonic()
    with _HELD_LOCK:
        held = sorted(_HELD.values(), key=lambda h: h.since)
    return [{"owner": h.owner.name, "pid": h.pid, "held_s": round(now - h.since, 1), "pool": h.pool, "phase": h.owner.phase}
            for h in held]


def pool_stats() -> dict[str, dict[str, Any]]:
    """C14: per pool — its size and overflow, connections lent out now (``in_use``), threads waiting for one
    (``waiters``), the longest current hold (``max_hold_s``) and the most lent out at once (``peak_in_use``)."""
    now = time.monotonic()
    out: dict[str, dict[str, Any]] = {}
    for name, e in (("business", _engine), ("control", _control_engine), ("capture", _capture_engine)):
        if e is None:
            continue
        pool = e.pool
        with _HELD_LOCK:
            holds = [now - h.since for h in _HELD.values() if h.pool == name]
            out[name] = {"size": pool.size(), "max_overflow": getattr(pool, "_max_overflow", None), "in_use": pool.checkedout(),
                         "waiters": getattr(pool, "waiting", 0), "max_hold_s": round(max(holds, default=0.0), 1),
                         "peak_in_use": _PEAK.get(name, 0)}
    return out


def _attribute(target: Any, pool: str = "business") -> None:
    """Pool checkout / checkin attribution (AC05): a hold of ``database_hold_log_s`` or more is logged at checkin with its
    owner, phase and pool. A database error raised while no connection existed (the pool could not open one) is marked
    ``connect_failed`` (AC06, :func:`errors.database_phase`)."""

    @event.listens_for(target, "handle_error")
    def _no_connection(ctx: Any) -> None:
        if ctx.connection is None and ctx.sqlalchemy_exception is not None:
            ctx.sqlalchemy_exception.connect_failed = True

    @event.listens_for(target, "checkout")
    def _checkout(dbapi_conn: Any, record: Any, _proxy: Any) -> None:
        pid = getattr(getattr(dbapi_conn, "info", None), "backend_pid", None)
        who = _OWNER.get() or Owner(threading.current_thread().name)
        with _HELD_LOCK:
            _HELD[id(record)] = _Hold(time.monotonic(), who, pid, pool)
            _PEAK[pool] = max(_PEAK.get(pool, 0), sum(h.pool == pool for h in _HELD.values()))

    @event.listens_for(target, "checkin")
    def _checkin(_dbapi_conn: Any, record: Any) -> None:
        with _HELD_LOCK:
            held = _HELD.pop(id(record), None)
        if held is None:
            return
        seconds = time.monotonic() - held.since
        if seconds >= get_settings().database_hold_log_s:
            log.warning("database connection held %.1f s by %s (backend pid %s) in phase %s, %s pool", seconds,
                        held.owner.name, held.pid, held.owner.phase or "-", held.pool)


def new_session() -> Session:
    engine()
    assert _SessionLocal is not None
    return _SessionLocal()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed by the handler."""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


def end_request_session(db: Session) -> None:
    """Before a long response (server-sent events): end the request session's read-only transaction and give its
    connection back to the pool (``close`` rolls it back; loaded objects stay readable, detached). FastAPI closes a
    yield dependency only after the whole response was sent, so a stream would otherwise hold a connection idle in
    transaction (and its locks) for as long as it is open."""
    db.close()


def releaser(db: Session) -> Callable[[], bool]:
    """C13: the ``release`` a request passes to its long work (drawing, STEP export, delivery packaging): commit what the
    request wrote so far and give its connection back before the work that needs no database; the next statement checks
    one out again for a short transaction. Always True (a workflow step passes its checkpoint instead, False once it lost
    its claim)."""

    def release() -> bool:
        db.commit()
        return True

    return release


@contextmanager
def session_scope() -> Iterator[Session]:
    """Commit on success, roll back on error (workers, scripts)."""
    db = new_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def capture_scope() -> Iterator[Connection]:
    """One short transaction on the capture pool (a Core connection: no ORM session, so no session event such as the todos
    cache's sees it): committed when the block ends, rolled back when it raises. The checkout raises
    ``sqlalchemy.exc.TimeoutError`` after 0.2 s; the caller (``evaluation/capture.py``) swallows every failure."""
    with capture_engine().connect() as conn, conn.begin():
        yield conn


@contextmanager
def control_scope() -> Iterator[Session]:
    """C10: :func:`session_scope` on the control pool — one short read or update of the server's own control state."""
    control_engine()
    assert _ControlSession is not None
    db = _ControlSession()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
