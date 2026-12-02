"""Routing R3: the chain steps of one assembly build (``.trellis/tasks/11-18-routing-assembly-and-spec-takeover/design.md``
§4.2; AC25, Q2-Q4). ``orchestration.build_assembly`` asks a :class:`BuildSteps` for every provider it uses, on the build's
own thread only: worker threads receive a provider and never touch this object (gate U9), so it holds no lock; every
entry point that changes its state checks the thread (:meth:`BuildSteps._own`).

**Legacy** (the chain is None or does not take over: a version-1 run, the flag ``routing`` or ``takeover_enabled`` off, a
pinned node, the collaboration tool): one selection of ``model_ref`` (``ai_modeling.select_provider``, looked up when it
is called) and one ``DefinitionServiceGuard``, exactly as the build did before routing R3; nothing takes over and no
call is stamped. The caller evaluates ``model_ref`` itself, eagerly, only on this path (AC22).

**Routed**: every definition a model builds is a ``routing_takeover.Unit`` keyed ``definition:<owner>:<key>`` (owner
``<node run>:<attempt>``; a definition key over :data:`KEY_CHARS` characters is ``k`` + its sha256 prefix), linked to the
request, sharing the build's set of dead routes. The build keeps ``current``, the step new definitions start on: the
first definition that needs a model starts the chain (``Unit.start``: the at-start row when step 1 was frozen unusable,
AC19); every later one begins on ``current`` with no row (``Unit.begin_at``). ``current`` only moves forward, to the step
a definition moved to when that step is later (Q2: an in-flight definition that succeeds on an older step never moves it
back); each move, and a first start on a later step, calls ``on_step(cfg)`` once the step's provider is built (the
operation's context build recorded again for it). A selection refusal the trigger table names moves the definition on
(``Failure.of_error``); a result's provider failure does through :meth:`BuildSteps.after` (``Failure.of_result``); an
exhausted chain ends the definition with the last refusal, and when that was the build's first selection every later
definition fails with it, as before. Each definition builds its own provider per step (one client each), so part B's
``Unit.covered`` holds per definition; it is stamped with its ``chain_step``. While covered, a bounded definition
keeps ``routing_rules.HANG_RESERVE_S`` of its time for the next step (:meth:`BuildSteps.kept_until`, routing R3 design §7).

**Guards** (Q4): one ``DefinitionServiceGuard`` per step, made from that step's first provider. A definition's final
outcome is observed by the guard of the step it ended on (:meth:`BuildSteps.guard_of`); only the guard of ``current``
defers new work (:meth:`BuildSteps.defers`); a guard of a step the build left never does. Placement runs on ``current``
without a takeover (:meth:`BuildSteps.placement_provider`).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from ..ai.providers.base import ModelConfig, ModelProvider, ProviderError
from . import routing_takeover as takeover
from .assembly_service_guard import DefinitionServiceGuard

log = logging.getLogger("partroute.routing")

#: The longest definition key a unit key carries as it is; a longer one becomes ``k`` + :data:`HASH_CHARS` characters of
#: its sha256 (unit keys stay within ``ai_takeovers.unit_key``'s 120 characters).
KEY_CHARS = 40
HASH_CHARS = 16
#: The message of the placement refused once the serving step's guard opened (as the build words it).
PLACEMENT_DEFERRED = ("AI placement was not started: model work was deferred after exhausted service retries. "
                      "Last observed modeling service failure: ")
#: The step a legacy build's one selection and guard count as.
_LEGACY_STEP = 1

Selected = tuple[ModelProvider, ModelConfig | None]


def unit_key(owner: str, key: str) -> str:
    """The unit key of a build's definition (design §4.2, Q3): ``definition:<owner>:<key>``, a long key hashed."""
    k = str(key)
    if len(k) > KEY_CHARS:
        k = "k" + hashlib.sha256(k.encode("utf-8")).hexdigest()[:HASH_CHARS]
    return f"definition:{owner}:{k}"


class BuildSteps:
    """The steps, units and guards of one build (module docstring). ``chain``: the run's (``assembly``, ``modeling``)
    chain (``routing_takeover.run_chain``), None for a caller with no chain; ``owner``: ``<node run>:<attempt>``;
    ``links``: the request's (``routing_takeover.LINKS``); ``model_ref``: today's reference, used on the legacy path only.
    ``build(db, ref)``: the provider builder (default ``ai_modeling.select_provider``, looked up at call time);
    ``on_step(cfg)``: called when the build serves a later step; ``remaining(key)``: a definition's seconds left (default
    the current limits); ``alive()``: whether the build may start a step (default always); ``write``: the row writer
    (default ``routing_takeover.write_takeover``)."""

    def __init__(self, db: Session, chain: takeover.Chain | None, owner: Any, links: dict[str, Any] | None = None, *,
                 model_ref: Any = None, build: Callable[[Session, Any], Selected] | None = None,
                 on_step: Callable[[ModelConfig | None], None] | None = None,
                 remaining: Callable[[str], float | None] | None = None, alive: Callable[[], bool] | None = None,
                 write: Callable[[dict[str, Any]], bool] | None = None) -> None:
        self.db = db
        self.chain = chain
        self.routed = chain is not None and chain.routed
        self.owner = str(owner)
        self.links = dict(links or {})
        self.model_ref = model_ref
        self._build = build
        self.on_step = on_step
        self.remaining = remaining
        self.alive = alive
        self.write = write
        self.routes: set[str] = set()  # dead routes, shared by every unit of the build
        self.units: dict[str, takeover.Unit] = {}
        self.current: takeover.Step | None = None
        self.error: ProviderError | None = None  # the first selection's refusal: every later definition's
        self.takeovers: list[takeover.Takeover] = []  # every unit's rows, in the order written
        self._first: Selected | None = None
        self._ready: dict[str, tuple[int, Selected]] = {}  # a provider built before its definition was submitted
        self._guards: dict[int, DefinitionServiceGuard] = {}
        self._noted: set[int] = set()
        self._placement: dict[int, ModelProvider] = {}
        self._thread = threading.get_ident()  # the build's own thread (gate U9, :meth:`_own`)

    # --- what the build and the handler read -------------------------------------------------------------------------

    @property
    def legacy(self) -> bool:
        return not self.routed

    @property
    def moved(self) -> bool:
        """A row was written for a definition of this build (a takeover or an at-start): the requester's note."""
        return bool(self.takeovers)

    @property
    def first(self) -> tuple[ModelProvider | None, ModelConfig | None]:
        """The build's first selection, ``(None, None)`` before one succeeded (what a compiled definition is handed)."""
        return self._first if self._first is not None else (None, None)

    def node_steps(self) -> list[dict[str, Any]]:
        """One ``routing_takeover`` node step per row (``routing_takeover.node_step``)."""
        return [takeover.node_step(t) for t in self.takeovers]

    def step_of(self, key: str) -> int | None:
        """The chain step a routed definition is on (its outcome's ``chain_step``); None on the legacy path or before it
        started."""
        unit = self.units.get(key) if self.routed else None
        return unit.step.n if unit is not None and unit.step is not None else None

    def _own(self) -> None:
        """Gate U9, enforced: every entry point that changes the build's routing state (a unit's start or takeover, the
        shared route set, ``current``, a guard, a placement provider) runs on the thread that made this object, the
        build's own; a worker thread only ever holds a provider it was handed."""
        if threading.get_ident() != self._thread:
            raise RuntimeError(f"routing build {self.owner}: its steps are changed only on the build's own thread (U9)")

    # --- selection ---------------------------------------------------------------------------------------------------

    def _select(self, ref: Any) -> Selected:
        build = self._build
        if build is None:
            from . import ai_modeling

            build = ai_modeling.select_provider
        return build(self.db, ref)

    def ensure_started(self, key: str) -> Selected:
        """The build's first selection, for the first definition a model builds (the settle loop: its vision reads the
        drawing evidence). Later calls return it, or raise its refusal again: every later definition fails with it."""
        self._own()
        if self.error is not None:
            raise self.error
        if self._first is not None:
            return self._first
        if self.legacy:
            try:
                self._first = self._select(self.model_ref)
            except ProviderError as exc:
                self.error = exc
                raise
            self._guard(_LEGACY_STEP, self._first[0])
            return self._first
        unit, selected = self._selection(key)
        assert unit.step is not None
        self._ready[key] = (unit.step.n, selected)
        return selected

    def select(self, key: str) -> Selected:
        """The provider definition ``key`` is submitted with (again after a takeover): the legacy one, else its unit's step
        (started on ``current``), moving on after a selection refusal the trigger table names. Raises the last refusal."""
        self._own()
        if self.legacy:
            return self.ensure_started(key)
        if self.error is not None:
            raise self.error
        return self._selection(key)[1]

    def _selection(self, key: str) -> tuple[takeover.Unit, Selected]:
        unit = self._unit(key)
        first = self.current is None
        try:
            if unit.step is None:
                if first:
                    before = len(unit.takeovers)
                    try:
                        step = unit.start()
                    finally:
                        self.takeovers.extend(unit.takeovers[before:])
                    self.current = step
                else:
                    unit.begin_at(self.current)  # type: ignore[arg-type]
            selected = self._provide(key, unit)
        except ProviderError as exc:
            if first:
                self.error = exc
            raise
        if self._first is None:
            self._first = selected
        return unit, selected

    def _unit(self, key: str) -> takeover.Unit:
        unit = self.units.get(key)
        if unit is None:
            remaining = self.remaining
            unit = takeover.Unit(self.chain, unit_key(self.owner, key), self.links,  # type: ignore[arg-type]
                                 remaining=(lambda: remaining(key)) if remaining is not None else None,
                                 alive=self.alive, write=self.write, routes=self.routes)
            self.units[key] = unit
        return unit

    def _provide(self, key: str, unit: takeover.Unit) -> Selected:
        while True:
            step = unit.step
            assert step is not None
            ready = self._ready.pop(key, None)
            if ready is not None and ready[0] == step.n:
                return ready[1]
            try:
                provider, cfg = unit.provider(self.db, build=self._select)
            except ProviderError as exc:
                if self._take_over(unit, takeover.Failure.of_error(exc)) is None:
                    raise
                continue
            self._guard(step.n, provider)
            self._note(step, cfg)
            return provider, cfg

    def _take_over(self, unit: takeover.Unit, failure: takeover.Failure) -> takeover.Step | None:
        before = len(unit.takeovers)
        nxt = unit.take_over(failure)
        self.takeovers.extend(unit.takeovers[before:])
        if nxt is not None and (self.current is None or nxt.n > self.current.n):
            self.current = nxt  # forward only (Q2)
        return nxt

    def _note(self, step: takeover.Step, cfg: ModelConfig | None) -> None:
        """``on_step(cfg)`` once per step the build serves after step 1 (a move of ``current`` or an at-start)."""
        if (self.on_step is None or step.n in self._noted or self.current is None or step.n != self.current.n
                or step is self.chain.steps[0]):  # type: ignore[union-attr]
            return
        self._noted.add(step.n)
        try:
            self.on_step(cfg)
        except Exception as exc:  # noqa: BLE001 - a note that cannot be written never fails the build
            log.warning("routing build %s: the serving step's note was not recorded (%s)", self.owner, type(exc).__name__)

    def after(self, key: str, error: Any) -> takeover.Step | None:
        """A definition's modeling came back with ``error`` (its result's, None when it succeeded): the step it moves to
        (its row written; ``current`` moved forward when that step is later), else None: the outcome is final. Only a
        provider failure the trigger table names moves (``Failure.of_result``); never on the legacy path."""
        self._own()
        unit = self.units.get(key) if self.routed else None
        if unit is None or unit.step is None:
            return None
        return self._take_over(unit, takeover.Failure.of_result(error))

    # --- guards and placement ----------------------------------------------------------------------------------------

    def _guard(self, n: int, provider: ModelProvider) -> None:
        if n not in self._guards:
            self._guards[n] = DefinitionServiceGuard(provider.provider_name, provider.model_id, provider.config_id)

    def guard(self, n: int) -> DefinitionServiceGuard | None:
        """The service guard of step ``n`` (the legacy path's one guard is step 1's); None before its first provider."""
        return self._guards.get(n)

    def guard_of(self, key: str) -> DefinitionServiceGuard | None:
        """The guard that observes definition ``key``'s final outcome: that of the step it ended on; a definition with no
        unit (a compiled part: no model call) is observed by the serving step's, as the build's one guard did (D6)."""
        n = self.step_of(key) if self.routed and key in self.units else self._serving()
        return self._guards.get(n) if n is not None else None

    def kept_until(self, key: str) -> float | None:
        """Part B (routing R3 design §7), at submission on the build's thread: the monotonic end of definition ``key``'s
        current step when it keeps time for the next one (``Unit.kept_s``: hang cover holds for the step it started on,
        it is bounded and enough is left), so its window less ``routing_rules.HANG_RESERVE_S``; else None (the step has
        the whole window, as today: the legacy path, a step reached by a takeover, the switch off, no next step)."""
        self._own()
        unit = self.units.get(key) if self.routed else None
        if unit is None or unit.step is None:
            return None
        kept = unit.kept_s()
        left = unit.remaining() if kept else None
        return None if left is None else time.monotonic() + float(left) - kept

    def _serving(self) -> int | None:
        return _LEGACY_STEP if self.legacy else (self.current.n if self.current is not None else None)

    def defers(self) -> bool:
        """Whether new work is deferred (Q4): the guard of the step the build serves opened."""
        n = self._serving()
        guard = self._guards.get(n) if n is not None else None
        return guard is not None and guard.opened

    def placement_provider(self) -> ModelProvider:
        """The provider AI placement runs on: the step the build serves, without a takeover (stamped on the routed path);
        the serving step's guard error once it opened; the first selection's refusal when it failed. A routed build where
        no definition needed a model places on its chain's first usable step, with no row (no unit)."""
        self._own()
        n = self._serving()
        guard = self._guards.get(n) if n is not None else None
        if guard is not None and guard.error is not None:
            err = guard.error
            raise ProviderError(err["code"], PLACEMENT_DEFERRED + (err.get("message") or "the model service failed"),
                                retryable=True, failure_class=err["failure_class"], provider=guard.provider)
        if self.legacy and self._first is not None:
            return self._first[0]
        if self.error is not None:
            raise ProviderError(self.error.code, self.error.message, retryable=bool(self.error.retryable))
        if self.legacy:
            return self._select(self.model_ref)[0]
        assert self.chain is not None
        step = self.current or self.chain.first_usable()
        if step is None:
            raise self.chain.steps[0].refusal(self.chain.kind)
        if step.n not in self._placement:
            provider, _ = takeover.built(step, lambda: self._select(step.snapshot))  # a later step's refusal unnamed (D25)
            provider.chain_step = step.n
            self._placement[step.n] = provider
        return self._placement[step.n]
