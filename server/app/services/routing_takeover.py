"""Model routing R2: the unit runner every converted place shares (``.trellis/tasks/11-18-routing-frozen-chains-and-takeover/
design.md`` §4.1, §4.2, §4.5, §5.2). A place reads its kind's frozen chain (:func:`chain_of` for a request's bundle,
:func:`run_chain` for a workflow run, :func:`chain_from` for another frozen bundle), starts a :class:`Unit` on its first
usable step, builds that step's provider (:meth:`Unit.provider`) and runs its unit of work. When the unit ends with a
provider failure, the place asks :meth:`Unit.take_over` with the failure (:class:`Failure`); a step is returned only when
every rule holds:

(a) ``routing_rules.takeover_reason`` gives a reason (R0's trigger table, the one the ledger diagnostic reads: a person's
    stop, budget and lease stops, the server's own failures, content errors and any stop ``deadline`` never take over);
(b) the unit is still alive (the attempt's control, cancel flag or operation status; a check that raises is "no");
(c) the unit has at least ``retry.MIN_ATTEMPT_S`` plus the kind's ``routing_rules.MIN_START_S`` left;
(d) a later usable step exists that is neither a configuration this unit already called (at most three, never back) nor on
    a route that had a route failure in this unit (``routing_rules.is_route_failure``: ``ROUTE_FAILURE_CODES`` except a
    first-token cut after the gateway answered, RT7; compared by the snapshots' ``route_id``; after any other trigger a
    step on the same route is tried);
(e) one ``ai_takeovers`` row is written for it in its own short transaction (``ON CONFLICT (unit_key, from_step) DO
    NOTHING``, never through the request's session). A row that cannot be written means no takeover: never silent.

A unit whose first usable step is not step 1 writes the same row at its start (``at_start``, the frozen error's code or the
skip as its reason, AC19); without that row it fails with step 1's refusal. The place then restarts its unit on the
returned step with a fresh provider inside the same budgets; nothing of the earlier step's conversation is carried.

Part B (hang cover, design §4.6; switch ``routing_settings.hang_cover_enabled``, frozen as ``routing.hang_cover``): while a
unit still serves the step it started on and a next step could take over a first-token cut (:meth:`Unit.covered`), that
step's provider waits at most ``routing_rules.FIRST_TOKEN_WAIT_S`` for a request's first output
(``ModelProvider.first_token_wait_s``); the cut is never sent again and takes over by its own row of the trigger table.
That step also leaves the next one ``routing_rules.HANG_RESERVE_S`` of the unit's time (:meth:`Unit.kept_time` around a
modeling run, :meth:`Unit.kept_s` off the turn's ``max_duration_s``).

A version-1 bundle, the flag ``routing`` off, a kind without a chain (``other``), a person's explicit choice and a pinned
node give a chain of one step from today's reference (``services.ai.bundle_model_ref`` / ``run_model_ref``) that never
takes over and stamps no ``chain_step``: the place behaves as before routing R2 (AC20-AC22). A routed chain with no
usable step fails with step 1's refusal, except that with simulation on today's simulated reference serves (as the
freeze gives the root's own kind; a chain step itself is never simulated).

Rows hold ids, versions, model ids, route ids, codes and times; never content, a key, a URL or a host. A refusal of a
later step (its frozen error, its provider's build or its live guard: :func:`built`) keeps its code and class but carries
a neutral message and no provider (routing R3 D25): a requester never reads the configuration of a step that did not run.
"""

from __future__ import annotations

import logging
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..ai import retry, routing_rules
from ..ai.providers.base import ModelConfig, ModelProvider, ProviderError
from ..db import session_scope
from ..models import AiTakeover, ModelConfigRow
from . import ai as ai_svc
from . import feature_flags, routing_chains, routing_lists

log = logging.getLogger("partroute.routing")

#: The request links an ``ai_takeovers`` row carries (plain UUIDs, design §5.2).
LINKS = ("root_op_id", "operation_id", "run_id", "node_run_id")
#: The kind of the node step a place adds for each row (:func:`node_step`).
NODE_STEP_KIND = "routing_takeover"
#: Column lengths of ``ai_takeovers`` a value is cut to (an over-long code must not make the row unwritable).
_LENGTHS = {"unit_key": 120, "from_model_id": 120, "to_model_id": 120, "reason_code": 40, "failure_class": 20,
            "stop_reason": 30, "from_route_id": 16, "to_route_id": 16}


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _error_of(error: dict[str, Any]) -> ProviderError:
    """A frozen error dict as the ProviderError ``services.ai.bundle_model_ref`` raises for it."""
    return ProviderError(error.get("code") or "model_snapshot_missing", error.get("message") or "model selection failed",
                         retryable=bool(error.get("retryable")), provider=error.get("provider"))


#: Routing R3 D25: the message of a later step's refusal (its own can name its configuration: ``services/ai.py``
#: disabled, key cleared, revoked or changed, no usable key, a missing capability).
LATER_STEP_REFUSED = "the model configuration this request moved to is not usable now"


def unnamed(exc: ProviderError) -> ProviderError:
    """``exc`` with the neutral message and no provider; its code, class, retry facts and every other attribute kept. The
    original stays the ``__cause__`` of the raise (server logs only)."""
    out = ProviderError(exc.code, LATER_STEP_REFUSED, retryable=exc.retryable)
    out.__dict__.update({k: v for k, v in vars(exc).items() if k not in ("message", "provider")})
    out.provider = None
    return out


def built(step: Step, make: Callable[[], tuple[ModelProvider, ModelConfig | None]]) -> tuple[ModelProvider, ModelConfig | None]:
    """``make()``, the provider of ``step``. Step 1 (every one-step chain) as it is; a later step's refusal at its build or
    by its live guard before a request is :func:`unnamed` (D25)."""
    if step.n <= 1:
        return make()
    try:
        provider, cfg = make()
    except ProviderError as exc:
        raise unnamed(exc) from exc
    inner = provider._guard
    if inner is not None:
        def guard() -> Any:
            try:
                return inner()
            except ProviderError as exc:
                raise unnamed(exc) from exc
        provider.bind_guard(guard)
    return provider, cfg


# --- the chain a place reads ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    """One step of a chain: ``n`` 1-3; a usable step holds its ``snapshot``, an unusable one its frozen ``error`` or
    ``skip`` (``codes``). ``raised`` is the exact error today's reference raised (a one-step chain), re-raised as it was."""

    n: int
    snapshot: dict[str, Any] | None = None
    config_id: str | None = None
    error: dict[str, Any] | None = None
    skip: str | None = None
    codes: tuple[str, ...] = ()
    source: str | None = None
    explicit: bool = False
    raised: ProviderError | None = field(default=None, compare=False, repr=False)

    @property
    def usable(self) -> bool:
        return self.snapshot is not None

    @property
    def route_id(self) -> str | None:
        return (self.snapshot or {}).get("route_id") if self.snapshot is not None else None

    @property
    def model_id(self) -> str | None:
        return (self.snapshot or {}).get("model_id") if self.snapshot is not None else None

    @property
    def config_version(self) -> int | None:
        return _int((self.snapshot or {}).get("config_version")) if self.snapshot is not None else None

    @property
    def simulated(self) -> bool:
        return bool((self.snapshot or {}).get("simulated"))

    @property
    def reason(self) -> str:
        """Why the step cannot serve (the reason of an at-start row): its frozen error's code, else its skip."""
        if self.error:
            return str(self.error.get("code") or "model_snapshot_missing")
        return str(self.skip or "absent")

    def refusal(self, kind: str) -> ProviderError:
        """The error a unit that cannot start here fails with: the one today's reference raised, the frozen error, or a
        skip's error as the freeze names it (``routing_chains._skip_error``)."""
        if self.raised is not None:
            return self.raised
        if self.error:
            exc = _error_of(self.error)
        else:
            exc = _error_of(routing_chains._skip_error(kind, {"skip": self.skip, "codes": list(self.codes)}))
        return unnamed(exc) if self.n > 1 else exc


@dataclass(frozen=True)
class Chain:
    """A (kind, slot) chain as a place serves it. ``chained``: read from a version-2 bundle's chains (its providers stamp
    ``chain_step``); ``routed``: it may take over (not explicit, frozen with takeover on, the flag on)."""

    kind: str
    slot: str
    steps: tuple[Step, ...]
    chained: bool = False
    routed: bool = False
    routing: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def settings_version(self) -> int | None:
        return _int(self.routing.get("settings_version"))

    @property
    def list_version(self) -> int | None:
        return _int((self.routing.get("list_versions") or {}).get(self.kind))

    @property
    def hang_cover(self) -> bool:
        return bool(self.routing.get("hang_cover"))

    def first_usable(self) -> Step | None:
        return next((s for s in self.steps if s.usable), None)


def _frozen_step(raw: dict[str, Any], snapshots: list[Any], slot: str) -> Step:
    n = _int(raw.get("step")) or 1
    s = raw.get("s")
    if isinstance(s, int) and not isinstance(s, bool) and 0 <= s < len(snapshots) and ai_svc.is_snapshot(snapshots[s]):
        snap = {**snapshots[s], "purpose": slot}
        cid = snap.get("config_id")
        return Step(n=n, snapshot=snap, config_id=str(cid) if cid else None, source=raw.get("source"),
                    explicit=bool(raw.get("explicit")))
    cid = raw.get("config_id")
    error = raw.get("error") if isinstance(raw.get("error"), dict) else None
    skip = None if error is not None else (raw.get("skip") or "absent")
    return Step(n=n, config_id=str(cid) if cid else None, error=error, skip=skip,
                codes=tuple(str(c) for c in raw.get("codes") or ()), source=raw.get("source"), explicit=bool(raw.get("explicit")))


def _frozen_chain(bundle: Any, kind: str, slot: str) -> Chain | None:
    """The (kind, slot) chain of a version-2 bundle (or run snapshot) while the flag is on; None otherwise."""
    if not routing_chains.is_chained(bundle) or not feature_flags.enabled("routing"):
        return None
    raw = bundle["chains"].get(routing_chains.chain_key(kind, slot))
    if not isinstance(raw, list):
        return None
    snapshots = bundle.get("snapshots") or []
    steps = tuple(_frozen_step(st, snapshots, slot) for st in raw if isinstance(st, dict))
    if not steps:
        return None
    routing = bundle.get("routing") if isinstance(bundle.get("routing"), dict) else {}
    explicit = any(s.explicit for s in steps)
    return Chain(kind=kind, slot=slot, steps=steps, chained=True, routed=not explicit and bool(routing.get("takeover")),
                 routing=routing)


def _one_step(kind: str, slot: str, ref: Callable[[], dict[str, Any]]) -> Chain:
    """Today's reference as a chain of one step that never takes over (its error re-raised exactly)."""
    try:
        snap = ref()
    except ProviderError as exc:
        return Chain(kind=kind, slot=slot, steps=(Step(n=1, error=exc.to_dict(), raised=exc),))
    cid = snap.get("config_id") if isinstance(snap, dict) else None
    return Chain(kind=kind, slot=slot, steps=(Step(n=1, snapshot=snap, config_id=str(cid) if cid else None),))


def _choose(frozen: Chain | None, kind: str, slot: str, ref: Callable[[], dict[str, Any]]) -> Chain:
    if frozen is None:
        return _one_step(kind, slot, ref)
    if frozen.first_usable() is None:
        today = _one_step(kind, slot, ref)
        if today.steps[0].simulated:  # simulation on: the labelled simulated model serves, as the freeze's own kind does
            return today
    return frozen


def chain_from(bundle: Any, kind: str, slot: str, today: Callable[[], dict[str, Any]]) -> Chain:
    """The chain a unit serves from any frozen bundle (routing R3 design §3: a spec version's ``planning.chain``, a
    document's one-chain bundle): its (kind, slot) chain while it is version 2 and the flag ``routing`` is on, else one
    step of ``today()`` (a callable returning today's snapshot or raising its ``ProviderError``, which the unit re-raises
    exactly). :func:`chain_of` and :func:`run_chain` read a request's and a run's bundle by the same rule."""
    return _choose(_frozen_chain(bundle, kind, slot), kind, slot, today)


def chain_of(bundle: Any, kind: str, slot: str, *, legacy_snapshot: Any = None) -> Chain:
    """The chain a request's unit serves: the (kind, slot) chain of its version-2 bundle (``model_snapshots``), else one
    step from today's reference ``services.ai.bundle_model_ref(bundle, slot, legacy_snapshot=...)``."""
    return _choose(_frozen_chain(bundle, kind, slot), kind, slot,
                   lambda: ai_svc.bundle_model_ref(bundle, slot, legacy_snapshot=legacy_snapshot))


def run_chain(run: Any, kind: str, slot: str, preferred: Any = None) -> Chain:
    """The chain a workflow node's unit serves: a pinned node (``preferred``, its ``params.model_config_id``) is one step of
    ``services.ai.run_model_ref`` (D7, AC20); else the (kind, slot) chain of the run's version-2 ``model_snapshot``, else
    one step of ``run_model_ref``. Run entries keep their keys, so unconverted readers are unchanged (design §3.5)."""
    if preferred:
        return _one_step(kind, slot, lambda: ai_svc.run_model_ref(run, slot, preferred))
    return _choose(_frozen_chain(getattr(run, "model_snapshot", None), kind, slot), kind, slot,
                   lambda: ai_svc.run_model_ref(run, slot, None))


# --- failures ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Failure:
    """What ended a step, as the trigger table reads it: the provider code, its failure class, why the retries stopped
    (``retry.next_delay``) and the provider's HTTP status. ``code`` None: not a provider failure (never a takeover)."""

    code: str | None
    failure_class: str | None = None
    stop: str | None = None
    http_status: int | None = None

    @classmethod
    def of_error(cls, exc: BaseException) -> Failure:
        """A raised error: a ``ProviderError`` with its ``retry_stop`` (set by the tracer where it gave up); anything else is
        not a provider failure."""
        if not isinstance(exc, ProviderError):
            return cls(None)
        return cls(exc.code, exc.failure_class, getattr(exc, "retry_stop", None), _int(exc.http_status))

    @classmethod
    def of_result(cls, error: Any) -> Failure:
        """A modeling request's ``error`` of kind ``provider`` (``ai_modeling.provider_failure``). Kind ``local`` (the
        server's own control read failed: never the provider's, AC04) and every other kind (``outcome``: a failed check or
        an unparsable reply; ``service``; ``source``) is a server, content or service failure: not a provider failure."""
        if not isinstance(error, dict) or error.get("kind") != "provider":
            return cls(None)
        return cls(error.get("code"), error.get("failure_class"), error.get("retry_stop"), _int(error.get("http_status")))

    @classmethod
    def of_calls(cls, error: Any, calls: Any) -> Failure:
        """An outcome's error dict with its call records: the code from the error; the class and stop of the last failed
        record with that code (``AiCallRecord.failure_class`` and ``retry.stopped``; an adapter's recovered request is
        skipped); the HTTP status when the error dict carries one."""
        if not isinstance(error, dict) or not error.get("code"):
            return cls(None)
        code = error["code"]
        klass, stop = error.get("failure_class"), error.get("retry_stop")

        def get(rec: Any, key: str) -> Any:
            return rec.get(key) if isinstance(rec, dict) else getattr(rec, key, None)

        for rec in reversed(list(calls or [])):
            retry_info = get(rec, "retry")
            if get(rec, "status") == "ok" or get(rec, "error_code") != code:
                continue
            if isinstance(retry_info, dict) and "fallback" in retry_info:
                continue
            klass = get(rec, "failure_class") or klass
            if isinstance(retry_info, dict) and retry_info.get("stopped"):
                stop = retry_info["stopped"]
            break
        return cls(code, klass, stop, _int(error.get("http_status")))

    @classmethod
    def of_attempt(cls, result: Any) -> Failure:
        """A harness attempt (``AttemptResult``) that ended ``failed`` on a provider failure (``failure``), only while it
        did nothing yet: no model response completed and no tool was called (design §4.4, AC15). The place adds its own
        conditions (no step saved, no handoff)."""
        failure = getattr(result, "failure", None)
        if getattr(result, "status", None) != "failed" or not isinstance(failure, dict):
            return cls(None)
        if (getattr(result, "requests_completed", 0) or 0) > 0 or getattr(result, "tool_calls", None):
            return cls(None)
        return cls(failure.get("code"), failure.get("failure_class"), failure.get("retry_stop"),
                   _int(failure.get("http_status")))


# --- the takeover row -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Takeover:
    """One ``ai_takeovers`` row as the unit decided it (``values``: the columns) and when (``at``)."""

    values: dict[str, Any]
    at: str


def _log_failure(message: str, *args: Any) -> None:
    """A row that could not be written: a database error by its class and SQLSTATE only (its message carries the
    statement's parameters); anything else with its trace."""
    exc = sys.exc_info()[1]
    orig = getattr(exc, "orig", None)
    if orig is not None or type(exc).__module__.startswith("sqlalchemy"):
        log.warning(message + " (%s; database error %s, sqlstate %s)", *args, type(exc).__name__, type(orig).__name__,
                    getattr(orig, "sqlstate", None))
    else:
        log.warning(message, *args, exc_info=True)


def _fill_from(db: Session, values: dict[str, Any]) -> dict[str, Any]:
    """An unusable from-step holds only its configuration id: its model id, version and route id from the current row
    (null when the configuration is gone)."""
    cid = values.get("from_config_id")
    if cid is None or values.get("from_model_id") is not None:
        return values
    row = db.get(ModelConfigRow, cid)
    if row is None:
        return values
    return {**values, "from_model_id": (row.model_id or "")[:120] or None, "from_config_version": row.config_version,
            "from_route_id": values.get("from_route_id") or routing_lists.route_id_of(row)}


def write_takeover(values: dict[str, Any]) -> bool:
    """Insert one ``ai_takeovers`` row in its own short transaction (business pool, 3 s lock and 5 s statement timeouts),
    ``ON CONFLICT (unit_key, from_step) DO NOTHING``: a unit key repeated (a re-run of the same unit) writes once and the
    row it found records the takeover. False when it could not be written (logged): the caller then does not take over."""
    try:
        with session_scope() as db:
            db.execute(text("SET LOCAL lock_timeout = '3s'"))
            db.execute(text("SET LOCAL statement_timeout = '5s'"))
            row = _fill_from(db, values)
            db.execute(pg_insert(AiTakeover).values(**row).on_conflict_do_nothing(constraint="uq_ai_takeovers_unit_step"))
        return True
    except Exception:
        _log_failure("routing takeover row of unit %s not written; no takeover", values.get("unit_key"))
        return False


def node_step(takeover: Takeover) -> dict[str, Any]:
    """The step a workflow node adds to its steps for one takeover (design §4.3): from and to step, reason, class, stop,
    time lost and whether it was at the start; never a model, configuration or route."""
    v = takeover.values
    return {"kind": NODE_STEP_KIND, "ok": True, "started_at": takeover.at, "duration_ms": 0,
            "detail": {"from_step": v["from_step"], "to_step": v["to_step"], "reason_code": v["reason_code"],
                       "failure_class": v.get("failure_class"), "stop_reason": v.get("stop_reason"),
                       "lost_ms": v.get("lost_ms", 0), "at_start": bool(v.get("at_start"))}}


# --- the unit -----------------------------------------------------------------------------------------------------------


def _limits_remaining() -> float | None:
    """Seconds the current limits leave (the place's ``retry.limits_scope``); None when nothing bounds the unit."""
    limits = retry.current_limits()
    return limits.remaining_s() if limits is not None else None


class Unit:
    """One unit of work over a chain (design §4.1): :meth:`start`, :meth:`provider`, :meth:`take_over`.

    ``unit_key`` names the unit (design §4.3: ``node:<node_run_id>:<attempt>``, ``op:<op_id>:<generation>``, ...);
    ``links`` the request (``root_op_id``, ``operation_id``, ``run_id``, ``node_run_id``). ``remaining()`` gives the
    seconds left (default: the current ``retry`` limits; None unbounded), ``min_start_s`` the kind's minimum start
    (default ``routing_rules.MIN_START_S``), ``alive()`` whether the unit may go on (default: always). ``write`` is the
    row writer (default :func:`write_takeover`). ``routes`` (routing R3 design §3) is a set of dead routes several units
    share (the definitions of one build, all on the build's thread): a route failure in one skips that route in every
    unit sharing it; default the unit's own set."""

    def __init__(self, chain: Chain, unit_key: str, links: dict[str, Any] | None = None, *,
                 remaining: Callable[[], float | None] | None = None, min_start_s: float | None = None,
                 alive: Callable[[], bool] | None = None, write: Callable[[dict[str, Any]], bool] | None = None,
                 routes: set[str] | None = None) -> None:
        self.chain = chain
        self.unit_key = str(unit_key)[:120]
        self.links = {k: _uuid((links or {}).get(k)) for k in LINKS}
        self.remaining = remaining if remaining is not None else _limits_remaining
        self.min_start_s = float(routing_rules.MIN_START_S.get(chain.kind, 5) if min_start_s is None else min_start_s)
        self.alive = alive
        self.write = write if write is not None else (lambda values: write_takeover(values))
        self.step: Step | None = None
        self.takeovers: list[Takeover] = []
        self._called: set[str] = set()  # configurations this unit started on
        # routes that had a route failure in this unit (or in a unit sharing ``routes``)
        self._dead_routes: set[str] = routes if routes is not None else set()
        self._since = time.monotonic()

    @property
    def moved(self) -> bool:
        """The unit serves a later step than step 1 (a takeover or a later start): the requester's note."""
        return bool(self.takeovers)

    def _begin(self, step: Step) -> Step:
        self.step = step
        if step.config_id:
            self._called.add(step.config_id)
        self._since = time.monotonic()
        return step

    def _values(self, frm: Step, to: Step, *, reason: str, failure_class: str | None, stop: str | None, at_start: bool,
                lost_ms: int) -> dict[str, Any]:
        values: dict[str, Any] = {
            **self.links, "kind": self.chain.kind, "slot": self.chain.slot, "unit_key": self.unit_key,
            "from_step": frm.n, "to_step": to.n,
            "from_config_id": _uuid(frm.config_id), "to_config_id": _uuid(to.config_id),
            "from_config_version": frm.config_version, "to_config_version": to.config_version,
            "from_model_id": frm.model_id, "to_model_id": to.model_id,
            "from_route_id": frm.route_id, "to_route_id": to.route_id,
            "reason_code": reason, "failure_class": failure_class, "stop_reason": stop, "at_start": at_start,
            "lost_ms": max(0, int(lost_ms)), "settings_version": self.chain.settings_version,
            "list_version": self.chain.list_version,
        }
        for key, size in _LENGTHS.items():
            if isinstance(values.get(key), str):
                values[key] = values[key][:size]
        return values

    def _record(self, values: dict[str, Any]) -> bool:
        try:
            written = bool(self.write(values))
        except Exception:
            _log_failure("routing takeover row of unit %s not written; no takeover", self.unit_key)
            written = False
        if written:
            self.takeovers.append(Takeover(values=values, at=datetime.now(UTC).isoformat(timespec="milliseconds")))
        return written

    def start(self) -> Step:
        """The step the unit starts on: step 1 of a chain that does not take over (its error raised as today), else the
        first usable step. A later start writes the at-start row first (AC19); with no usable step, or when that row
        cannot be written, the unit fails with step 1's refusal. Calling it again returns the current step."""
        if self.step is not None:
            return self.step
        first = self.chain.steps[0]
        usable = self.chain.first_usable() if self.chain.routed else (first if first.usable else None)
        if usable is None:
            raise first.refusal(self.chain.kind)
        if usable is not first:
            if usable.config_id is None or not self._record(self._values(
                    first, usable, reason=first.reason, failure_class=(first.error or {}).get("failure_class"), stop=None,
                    at_start=True, lost_ms=0)):
                raise first.refusal(self.chain.kind)
        return self._begin(usable)

    def begin_at(self, step: Step) -> Step:
        """Start on ``step``, a usable step of this chain its owner already moved to (routing R3 design §3: a build's later
        definitions start on the build's step), **without a row**: the unit that moved wrote it. Its configuration counts
        as called (never again in this unit). An unusable step is refused with its error. Calling it again (or after
        :meth:`start`) returns the current step."""
        if self.step is not None:
            return self.step
        if not step.usable:
            raise step.refusal(self.chain.kind)
        return self._begin(step)

    def provider(self, db: Session, step: Step | None = None, *,
                 build: Callable[[dict[str, Any]], tuple[ModelProvider, ModelConfig | None]] | None = None,
                 ) -> tuple[ModelProvider, ModelConfig | None]:
        """The provider of ``step`` (default the current one) through ``services.ai.provider_for`` (its live restrictions;
        a refusal raises its ProviderError, which the place hands to :meth:`take_over`), or through the place's own
        ``build(snapshot)`` when it has one (the modeling nodes pass ``ai_modeling.select_provider``, the function they
        called before routing R2). A step of a version-2 chain stamps its number on every call (``chain_step``)."""
        step = step or self.step or self.start()
        if not step.usable:
            raise step.refusal(self.chain.kind)
        provider, cfg = built(step, lambda: build(step.snapshot) if build is not None  # type: ignore[union-attr]
                              else ai_svc.provider_for(db, self.chain.slot, step.snapshot))
        if self.chain.chained:
            provider.chain_step = step.n
        if step is self.step and self.covered():  # part B: the first-token wait of a covered step
            provider.first_token_wait_s = routing_rules.FIRST_TOKEN_WAIT_S
        return provider, cfg

    def covered(self) -> bool:
        """Part B (design §4.6): whether hang cover holds for the current step. The bundle froze ``routing.hang_cover``,
        the chain may take over, the unit still serves the step it started on (no takeover at runtime yet; a later start
        counts as its start), and a next step could take over a first-token cut (:meth:`next_step` after a cut once the
        response opened: a later usable configuration on any route, RT7). With the switch off, a version-1 bundle, the
        flag or takeover off, an explicit or pinned choice, or no such step: False, and nothing changes."""
        if self.step is None or not (self.chain.routed and self.chain.hang_cover):
            return False
        if any(not t.values.get("at_start") for t in self.takeovers):
            return False
        return self.next_step(Failure("timeout", "no_response", "first_token_wait")) is not None

    def _kept(self) -> tuple[float, float | None]:
        """``(seconds kept, seconds left)`` for the current step (:meth:`kept_s`)."""
        if not self.covered():
            return 0.0, None
        left = self._time_left()
        if left is None:
            return 0.0, None
        reserve = float(routing_rules.HANG_RESERVE_S.get(self.chain.kind, 60))
        return (reserve if left - reserve >= retry.MIN_ATTEMPT_S + self.min_start_s else 0.0), left

    def kept_s(self) -> float:
        """Part B (design §4.6): the seconds the current step leaves for the next one: the kind's
        ``routing_rules.HANG_RESERVE_S`` while :meth:`covered` and the unit is bounded (``remaining()``) with at least
        ``retry.MIN_ATTEMPT_S`` + the kind's minimum start left after it; else 0 (the step has all the time, as today)."""
        return self._kept()[0]

    @contextmanager
    def kept_time(self) -> Iterator[None]:
        """Part B: run the current step inside ``retry.deadline_scope(now + remaining() - reserve)`` (:meth:`kept_s`): its
        requests, their retries and a modeling deadline (which reads ``retry.current_limits()``) end in time for the next
        step. Nothing changes when :meth:`kept_s` is 0."""
        kept, left = self._kept()
        if not kept or left is None:
            yield
            return
        with retry.deadline_scope(time.monotonic() + left - kept, deadline_kind="reserve"):
            yield

    def _is_alive(self) -> bool:
        if self.alive is None:
            return True
        try:
            return bool(self.alive())
        except Exception:
            log.warning("routing unit %s: the alive check failed; no takeover", self.unit_key, exc_info=True)
            return False

    def _time_left(self) -> float | None:
        try:
            left = self.remaining()
        except Exception:
            log.warning("routing unit %s: the time left could not be read; no takeover", self.unit_key, exc_info=True)
            return 0.0
        return None if left is None else float(left)

    def next_step(self, failure: Failure) -> Step | None:
        """The step a takeover would move to after ``failure`` (rule (d)), without writing anything."""
        current = self.step
        if current is None:
            return None
        dead = set(self._dead_routes)
        if routing_rules.is_route_failure(failure.code, failure.stop) and current.route_id:
            dead.add(current.route_id)
        return next((s for s in self.chain.steps
                     if s.n > current.n and s.usable and s.config_id and s.config_id not in self._called
                     and (s.route_id is None or s.route_id not in dead)), None)

    def take_over(self, failure: Failure) -> Step | None:
        """The next step after ``failure``, with its row written, or None: the unit ends as today (design §4.1 (a)-(e))."""
        current = self.step
        if current is None or not self.chain.routed:
            return None
        reason = routing_rules.takeover_reason(failure.code, failure.failure_class, failure.stop, failure.http_status,
                                               hang_cover=self.chain.hang_cover)
        if reason is None or not self._is_alive():
            return None
        left = self._time_left()
        if left is not None and left < retry.MIN_ATTEMPT_S + self.min_start_s:
            return None
        if routing_rules.is_route_failure(failure.code, failure.stop) and current.route_id:
            self._dead_routes.add(current.route_id)
        nxt = self.next_step(failure)
        if nxt is None:
            return None
        lost_ms = int((time.monotonic() - self._since) * 1000)
        if not self._record(self._values(current, nxt, reason=reason, failure_class=failure.failure_class,
                                         stop=failure.stop, at_start=False, lost_ms=lost_ms)):
            return None
        return self._begin(nxt)

    def node_steps(self) -> list[dict[str, Any]]:
        """The ``routing_takeover`` node steps of this unit's rows (:func:`node_step`)."""
        return [node_step(t) for t in self.takeovers]
