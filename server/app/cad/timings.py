"""Where the time of one modeling request goes (task 11-19-modeling-speed-quick-wins, design §4): ``request-timings/1``.

Standard library only (no ``app.models``, ``app.db`` or service import), so any layer may import it. It measures and
records; it never decides anything, and nothing a request does depends on it.

- :func:`scope` opens the request's :class:`Scope` in the current context (``ai_modeling.design()`` around its whole
  body). A scope opened inside another one (a nested ``design()`` in the same context) is a scope of its own whose
  figures also go to the outer one, so each entry's summary covers exactly its own time.
- :func:`stage` times a named in-process stage (:data:`STAGES`); without a scope it does nothing, an unknown name is a
  programming error (``ValueError``). Stages nest: an outer stage's time includes what it contains; a stage already open
  in this context is not timed again inside itself.
- ``services.kernel_lock.MeteredLock`` reports every acquisition's wait and hold to :func:`current` (its own process
  counters are unchanged). A thread that did not open the scope (the model-stage preview thread, a race member's
  supervisor thread) has no scope: nothing it does is attributed to the request.
- ``RaceBuilder.check_step`` reports each requirement check with its exact key and origin (:data:`ORIGINS`); the scope
  keeps the keys in memory only, to count exact repeats.
- :meth:`Scope.summary` is a fixed-shape dict of numbers and fixed names (seconds rounded to milliseconds); worker,
  race and preview totals are derived from the engine record's existing entries, never measured here.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, ContextManager

SCHEMA = "request-timings/1"
STAGES = ("lower", "readback", "agreement", "check", "describe", "export_step", "export_mesh", "export_glb",
          "heal_review", "publish", "evidence_render", "prefix_render", "audit")
#: Where a requirement check came from: a race member's review (settle), the H1 heal output's review, the round's
#: result (the agent's check), a final winner other than the checked one, the engine stage's stored STEP.
ORIGINS = ("member", "heal", "result", "final", "stored")
#: At most this many tools are listed under ``workers.by_tool``; the rest are counted in ``omitted_tools``.
MAX_TOOLS = 4

_STAGE_SET = frozenset(STAGES)
_CURRENT: ContextVar[Scope | None] = ContextVar("partroute_request_timings", default=None)
_OPEN: ContextVar[tuple[str, ...]] = ContextVar("partroute_request_timing_stages", default=())


def _r(seconds: float) -> float:
    return round(float(seconds), 3)


class Scope:
    """The timings of one request (one ``design()`` entry). Every method is thread-safe; figures also go to ``parent``."""

    def __init__(self, parent: Scope | None = None) -> None:
        self.parent = parent
        self.started = time.monotonic()
        self._lock = threading.Lock()
        self._stages = {name: [0, 0.0, 0.0] for name in STAGES}  # n, seconds, lock wait inside it
        self._lock_fig = {"acquisitions": 0, "not_acquired": 0, "wait_s": 0.0, "max_wait_s": 0.0, "hold_s": 0.0,
                          "max_hold_s": 0.0}
        self._checks = {"n": 0, "repeats": 0, "s": 0.0, "repeat_s": 0.0}
        self._origins = dict.fromkeys(ORIGINS, 0)
        self._seen: set[tuple[str, ...]] = set()

    def _chain(self) -> Iterator[Scope]:
        s: Scope | None = self
        while s is not None:
            yield s
            s = s.parent

    def add_stage(self, name: str, seconds: float) -> None:
        for s in self._chain():
            with s._lock:
                st = s._stages[name]
                st[0] += 1
                st[1] += seconds

    def lock(self, waited_s: float | None = None, held_s: float | None = None, *, acquired: bool = True) -> None:
        """One acquire of the kernel lock (``waited_s``; ``acquired`` False: a timed attempt that did not get it) or one
        release (``held_s``). A wait also goes to every stage open in this context."""
        open_stages = set(_OPEN.get())
        for s in self._chain():
            with s._lock:
                f = s._lock_fig
                if waited_s is not None:
                    f["wait_s"] += waited_s
                    if acquired:
                        f["acquisitions"] += 1
                        f["max_wait_s"] = max(f["max_wait_s"], waited_s)
                    else:
                        f["not_acquired"] += 1
                    for name in open_stages:
                        s._stages[name][2] += waited_s
                if held_s is not None:
                    f["hold_s"] += held_s
                    f["max_hold_s"] = max(f["max_hold_s"], held_s)

    def check(self, key: tuple[str, ...], origin: str, seconds: float) -> None:
        """One requirement check of exact ``key`` (STEP sha256, requirements sha256, mode, parent sha256, checker
        version) from ``origin``; a key seen before in this scope is an exact repeat."""
        if origin not in self._origins:
            raise ValueError(f"unknown check origin {origin!r}")
        for s in self._chain():
            with s._lock:
                c = s._checks
                c["n"] += 1
                c["s"] += seconds
                s._origins[origin] += 1
                if key in s._seen:
                    c["repeats"] += 1
                    c["repeat_s"] += seconds
                else:
                    s._seen.add(key)

    def summary(self, *, attempts: Iterable[Mapping[str, Any]] = (), races: Iterable[Mapping[str, Any]] = (),
                previews: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
        """The bounded ``request-timings/1`` dict: this scope's figures, plus worker / race / preview totals derived from
        the engine record's ``attempts[]``, ``races[]`` and preview references (``mesh_ms``)."""
        with self._lock:
            stages = {name: {"n": v[0], "s": _r(v[1]), "lock_wait_s": _r(v[2])} for name, v in self._stages.items()}
            lk = {k: (v if isinstance(v, int) else _r(v)) for k, v in self._lock_fig.items()}
            c = dict(self._checks)
            origins = dict(self._origins)
        wall = time.monotonic() - self.started
        return {"schema": SCHEMA, "wall_s": _r(wall), "lock": lk, "stages": stages,
                "checks": {"n": c["n"], "distinct": c["n"] - c["repeats"], "repeats": c["repeats"], "s": _r(c["s"]),
                           "repeat_s": _r(c["repeat_s"]), "by_origin": origins},
                **derived(attempts, races, previews)}


def derived(attempts: Iterable[Mapping[str, Any]], races: Iterable[Mapping[str, Any]],
            previews: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """``workers``, ``races`` and ``previews`` of the summary, from the record's existing entries (design §4.5)."""
    atts = [a for a in attempts if isinstance(a, Mapping)]
    by_id = {a.get("id"): a for a in atts}
    tools: dict[str, list[float]] = {}
    for a in atts:
        t = tools.setdefault(str(a.get("tool")), [0, 0.0])
        t[0] += 1
        t[1] += (a.get("ms") or 0) / 1000
    names = sorted(tools)
    memory = [a.get("memory") or {} for a in atts]
    workers = {"jobs": len(atts), "job_s": _r(sum((a.get("ms") or 0) for a in atts) / 1000),
               "slot_wait_s": _r(sum(float(a.get("waited_s") or 0.0) for a in atts)),
               "memory_waits": sum(1 for m in memory if isinstance(m, Mapping) and (m.get("waited_s") or 0) > 0),
               "memory_wait_s": _r(sum(float(m.get("waited_s") or 0.0) for m in memory if isinstance(m, Mapping))),
               "timeouts": sum(1 for a in atts if a.get("status") == "timeout"),
               "by_tool": {n: {"jobs": tools[n][0], "s": _r(tools[n][1])} for n in names[:MAX_TOOLS]},
               "omitted_tools": max(0, len(names) - MAX_TOOLS)}
    rs = [r for r in races if isinstance(r, Mapping)]
    slowest = []
    with_timeout = 0
    for r in rs:
        members = [by_id[i] for i in r.get("attempts") or [] if i in by_id]
        if members:
            slowest.append(max((m.get("ms") or 0) for m in members) / 1000)
        with_timeout += any(m.get("status") == "timeout" for m in members)
    race_fig = {"n": len(rs), "window_s": rs[-1].get("window_s") if rs else None,
                "waited_on_slowest_s": _r(sum(slowest)), "slowest_max_s": _r(max(slowest, default=0.0)),
                "slowest_over_60_s": sum(1 for s in slowest if s > 60), "with_timeout": with_timeout}
    refs = [p for p in previews if isinstance(p, Mapping)]
    meshed = [p for p in refs if isinstance(p.get("mesh_ms"), (int, float))]
    return {"workers": workers, "races": race_fig,
            "previews": {"n": len(refs), "meshed": len(meshed), "mesh_ms": int(sum(p["mesh_ms"] for p in meshed))}}


@contextmanager
def scope() -> Iterator[Scope]:
    """Open a request scope in this context (inside another one: a scope of its own reporting to the outer one too)."""
    sc = Scope(_CURRENT.get())
    token = _CURRENT.set(sc)
    try:
        yield sc
    finally:
        _CURRENT.reset(token)


def current() -> Scope | None:
    return _CURRENT.get()


@contextmanager
def _timed(sc: Scope, name: str) -> Iterator[None]:
    token = _OPEN.set((*_OPEN.get(), name))
    started = time.monotonic()
    try:
        yield
    finally:
        elapsed = time.monotonic() - started
        _OPEN.reset(token)
        try:
            sc.add_stage(name, elapsed)
        except Exception:  # noqa: BLE001 - a record never changes what the stage did
            pass


def stage(name: str) -> ContextManager[None]:
    """Time the block as stage ``name`` of the current scope (no-op without one, or when ``name`` is already open in
    this context). The block's return and exceptions are unchanged."""
    if name not in _STAGE_SET:
        raise ValueError(f"unknown timing stage {name!r}")
    sc = _CURRENT.get()
    if sc is None or name in _OPEN.get():
        return nullcontext()
    return _timed(sc, name)


def summary(sc: Scope | None, **record: Any) -> dict[str, Any] | None:
    """``sc.summary(**record)``, None without a scope."""
    return None if sc is None else sc.summary(**record)


__all__ = ["MAX_TOOLS", "ORIGINS", "SCHEMA", "STAGES", "Scope", "current", "derived", "scope", "stage", "summary"]
