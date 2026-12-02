"""Model routing R2: the chain a root request freezes (``.trellis/tasks/11-18-routing-frozen-chains-and-takeover/design.md``
§3). With the flag ``routing`` on and ``takeover_enabled`` in the newest routing settings, ``services.ai.freeze_model_bundle``
returns model bundle **version 2** from :func:`freeze_bundle`; otherwise today's version 1, unchanged::

    {"v": 2,
     "entries": {slot: {"snapshot": S} | {"error": E}},       # the v1 shape; chain-derived ones add "chain" (and "step")
     "routing": {"settings_version", "list_versions": {kind: n}, "takeover": true, "hang_cover"},
     "snapshots": [S0, S1, ...],                               # one per distinct (configuration, slot)
     "chains": {"<kind>/<slot>": [step 1, step 2, step 3]}}    # every routed kind x its slots

A step is ``{"step", "source", "s"}`` (usable: an index into ``snapshots``), ``{"step", "source", "config_id", "error"}``
(the freeze refused it: re-resolved by a retry, :func:`refreeze_steps`) or ``{"step", "source", "config_id"?, "skip",
"codes"}`` (``absent``, ``duplicate``, ``capability``, ``not_ready``: never re-resolved). ``source`` is ``list``,
``default_for`` (a kind with no list: the slot's current assignment), ``final_fallback`` or ``explicit`` (a person's choice,
or the simulated model when nothing of the root's own kind is usable; such a chain is one step with ``"explicit": true``
and never takes over). A snapshot S is ``services.ai._snapshot_of`` with no requested id plus the ``route_id`` of the current
row (routing R1 §6); snapshot ``v`` stays 1. Steps hold ids, codes and an error dict, never a key, key prefix or URL.

Rules (design §3.3): steps 1 and 2 are positions 1 and 2 of the kind's newest list, step 3 the final fallback, positions
3+ never; a kind with no list takes step 1 from the slot's current assignment (R1's preview rule). Per step, R1's order:
``duplicate``, ``capability`` (``routing_lists.chain_skip``, the one rule with the preview and ``check_entry``), a deleted or
simulated configuration ``not_ready``, then :func:`freeze_config` (``registry.select_config`` by id, so the current
version must be ready; its refusal is an ``error`` step). **Never the simulated model**: :func:`freeze_config` has no
simulation fallback. ``entries`` keep their readers: the root's own (kind, slot) holds that chain's first usable step (or
step 1's error), every other slot today's ``freeze_model``.

Routing R3 (``.trellis/tasks/11-18-routing-assembly-and-spec-takeover/design.md`` §3): a root that keeps a single chain (a
spec version, a document drawing) holds the same shape with that chain alone, ``{"v": 2, "routing", "snapshots",
"chains": {one key}}`` and no ``entries`` (:func:`chain_bundle` copies it from a bundle, :func:`freeze_chain` freezes it).
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from ..ai import registry, routing_rules
from ..ai.providers.base import ProviderError
from ..config import get_settings
from ..evaluation import kinds as kind_table
from ..models import RoutingListVersion, RoutingSettings
from . import ai as ai_svc
from . import feature_flags, routing_lists

#: The shape version of a bundle with chains (``services.ai.SNAPSHOT_VERSION`` 1 is a bundle without).
BUNDLE_VERSION = 2
#: The keys a version-2 bundle adds beside ``entries``; the requester never receives them (:func:`public_bundle`).
ROUTING_KEYS = ("routing", "snapshots", "chains")
#: The sources of a chain step.
SOURCES = ("list", "default_for", "final_fallback", "explicit")
#: slot -> the first routed kind that uses it: the chain an explicit entry names (every chain of the slot holds the same
#: explicit step).
_SLOT_KIND: dict[str, str] = {}
for _kind in routing_rules.ROUTED_KINDS:
    for _slot in kind_table.SLOTS_OF_KIND[_kind]:
        _SLOT_KIND.setdefault(_slot, _kind)


def chain_key(kind: str, slot: str) -> str:
    return f"{kind}/{slot}"


def is_chained(bundle: Any) -> bool:
    """A version-2 bundle (it carries chains)."""
    return isinstance(bundle, dict) and bundle.get("v") == BUNDLE_VERSION and isinstance(bundle.get("chains"), dict)


def takeover_settings(db: Session | None) -> RoutingSettings | None:
    """The newest routing settings row when new roots freeze version 2: the flag ``routing`` on and ``takeover_enabled``.
    None otherwise (the flag is read first: with it off nothing is read)."""
    if not feature_flags.enabled("routing") or db is None:
        return None
    row = routing_lists.newest_settings(db)
    return row if row is not None and row.takeover_enabled else None


def _newest_lists(db: Session) -> dict[str, RoutingListVersion]:
    """The newest list version of every kind that has one, in one read."""
    newest = (select(RoutingListVersion.kind, func.max(RoutingListVersion.version).label("version"))
              .group_by(RoutingListVersion.kind).subquery())
    rows = db.scalars(select(RoutingListVersion).join(newest, and_(RoutingListVersion.kind == newest.c.kind,
                                                                  RoutingListVersion.version == newest.c.version))).all()
    return {row.kind: row for row in rows}


def _step_config_id(step: dict[str, Any], snapshots: list[Any]) -> str | None:
    if isinstance(step.get("s"), int) and 0 <= step["s"] < len(snapshots):
        cid = (snapshots[step["s"]] or {}).get("config_id")
        return str(cid) if cid else None
    return str(step["config_id"]) if step.get("config_id") else None


class _Freezer:
    """One freeze (or one re-resolution): one read of the configurations (``routing_lists.EntryChecks``), one credential
    bookkeeping per distinct configuration, one snapshot per distinct (configuration, slot) appended to ``snapshots``."""

    def __init__(self, db: Session, snapshots: list[Any] | None = None) -> None:
        self.db = db
        self.checks = routing_lists.EntryChecks(db)
        self.configs = self.checks.configs()
        self.snapshots: list[Any] = list(snapshots or [])
        self._index: dict[tuple[str, str], int] = {}
        self._base: dict[str, dict[str, Any] | ProviderError] = {}
        self._explicit: dict[tuple[str, str | None], dict[str, Any]] = {}

    def add(self, snap: dict[str, Any]) -> int:
        self.snapshots.append(snap)
        return len(self.snapshots) - 1

    def snapshot(self, slot: str, config_id: str) -> int:
        """The index of the snapshot of ``config_id`` for ``slot`` (:func:`freeze_config`); ProviderError when it cannot
        serve the slot now."""
        key = (config_id, slot)
        if key in self._index:
            return self._index[key]
        cfg = registry.select_config(self.configs, purpose=slot, preferred_id=config_id)  # type: ignore[arg-type]
        base = self._base.get(config_id)
        if isinstance(base, ProviderError):
            raise base
        if base is None:
            try:
                snap = ai_svc._snapshot_of(self.db, cfg, slot, None)
            except ProviderError as exc:
                self._base[config_id] = exc
                raise
            snap["route_id"] = self.checks.route_id(config_id)
            self._base[config_id] = snap
        else:  # the same configuration for another slot: the credential was recorded once
            snap = {**deepcopy(base), "purpose": slot}
        self._index[key] = self.add(snap)
        return self._index[key]

    def holder(self, slot: str) -> str | None:
        """The slot's current assignment as ``registry.select_config`` resolves it with no id: the ``default_for`` holder,
        else the global default (each is unique)."""
        chosen = (next((c for c in self.configs if slot in c.default_for), None)
                  or next((c for c in self.configs if c.is_default), None))
        return str(chosen.id) if chosen is not None and chosen.id else None

    def step(self, n: int, source: str, kind: str, slot: str, config_id: Any, seen: set[str]) -> dict[str, Any]:
        """One chain step under R1's order (design §3.3)."""
        out: dict[str, Any] = {"step": n, "source": source}
        if config_id is None:
            if source == "default_for":  # no assignment: the freeze refuses as select_config does (re-resolved later)
                try:
                    registry.select_config(self.configs, purpose=slot)  # type: ignore[arg-type]
                except ProviderError as exc:
                    return {**out, "config_id": None, "error": exc.to_dict()}
            return {**out, "skip": "absent", "codes": []}
        cid = str(config_id)
        skip, codes = routing_lists.chain_skip(self.checks.check(cid, kind), slot, seen, at_freeze=True)
        seen.add(cid)
        if skip is not None:
            return {**out, "config_id": cid, "skip": skip, "codes": codes}
        try:
            return {**out, "s": self.snapshot(slot, cid)}
        except ProviderError as exc:
            return {**out, "config_id": cid, "error": exc.to_dict()}

    def chain(self, kind: str, slot: str, listed: RoutingListVersion | None, fallback: dict[str, Any] | None) -> list[dict]:
        """Steps 1-3 of one (kind, slot): positions 1 and 2 of the list (with no list, the slot's assignment, then
        ``absent``), then the final fallback."""
        entries = [e for e in (listed.entries or []) if isinstance(e, dict)] if listed is not None else []
        seen: set[str] = set()
        if entries:
            steps = [self.step(n, "list", kind, slot, entries[n - 1].get("config_id") if n <= len(entries) else None, seen)
                     for n in range(1, routing_lists.CHAIN_POSITIONS + 1)]
        else:
            steps = [self.step(1, "default_for", kind, slot, self.holder(slot), seen),
                     self.step(2, "list", kind, slot, None, seen)]
        steps.append(self.step(routing_lists.FALLBACK_STEP, "final_fallback", kind, slot,
                               fallback.get("config_id") if isinstance(fallback, dict) else None, seen))
        return steps

    def explicit(self, slot: str, config_id: str | None) -> dict[str, Any]:
        """A one-step chain of today's ``freeze_model`` for ``slot`` (a person's choice; its simulation fallback included):
        the same step for every chain of the slot, frozen once."""
        key = (slot, config_id)
        if key not in self._explicit:
            out: dict[str, Any] = {"step": 1, "source": "explicit", "explicit": True}
            try:
                snap = ai_svc.freeze_model(self.db, slot, config_id)
                if snap.get("config_id"):
                    snap = {**snap, "route_id": self.checks.route_id(snap["config_id"])}
                out["s"] = self.add(snap)
            except ProviderError as exc:
                out.update(config_id=config_id, error=exc.to_dict())
            self._explicit[key] = out
        return dict(self._explicit[key])

    def simulated(self, slot: str) -> dict[str, Any]:
        """The labelled simulated model as a one-step explicit chain (simulation on, nothing usable for the root's kind)."""
        return {"step": 1, "source": "explicit", "explicit": True, "s": self.add(ai_svc._simulated_snapshot(slot, None))}


def freeze_config(db: Session, slot: str, config_id: Any) -> dict[str, Any]:
    """The snapshot of exactly one configuration for ``slot`` (design §3.3): ``registry.select_config`` by id (a disabled
    configuration, a missing key, a detection not passed for its current version or a slot capability missing raise their
    ``ProviderError``) and ``services.ai._snapshot_of`` with no requested id, plus the route id of the current row. Never the
    simulated model. Writes only credential bookkeeping rows; the caller commits."""
    freezer = _Freezer(db)
    return freezer.snapshots[freezer.snapshot(slot, str(config_id))]


def _skip_error(kind: str, step: dict[str, Any]) -> dict[str, Any]:
    """The error a request meets when step 1 of its chain is a skip and no later step is usable (design §3.4)."""
    skip, codes = step.get("skip"), step.get("codes") or []
    if skip == "capability":
        exc = ProviderError("unsupported_capability", f"the first model of {kind} lacks what the kind needs ({', '.join(codes)})",
                            retryable=False)
    elif skip == "not_ready" and "simulated" in codes:
        exc = ProviderError("model_probe_required", f"the first model of {kind} was last detected on the simulated provider; "
                            "run detection again", retryable=False)
    elif skip == "not_ready":
        exc = ProviderError("config_disabled", f"the first model of {kind} no longer exists", retryable=False)
    else:
        exc = ProviderError("model_default_missing", f"no model is configured for {kind}", retryable=False)
    return exc.to_dict()


def first_usable(bundle: Any, kind: str, slot: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(step, snapshot)`` of the first usable step of a frozen (kind, slot) chain; None when none is usable or the bundle
    has no such chain (version 1, an unrouted kind)."""
    if not is_chained(bundle):
        return None
    snapshots = bundle.get("snapshots") or []
    for step in bundle["chains"].get(chain_key(kind, slot)) or []:
        s = step.get("s") if isinstance(step, dict) else None
        if isinstance(s, int) and 0 <= s < len(snapshots) and ai_svc.is_snapshot(snapshots[s]):
            return step, snapshots[s]
    return None


def kind_entry(bundle: Any, kind: str, slot: str) -> dict[str, Any] | None:
    """A (kind, slot) chain in the ``entries`` form: ``{"snapshot", "chain", "step"}`` of its first usable step, else
    ``{"error", "chain"}`` of step 1 (a skip as its error: :func:`_skip_error`). None without such a chain."""
    if not is_chained(bundle):
        return None
    key = chain_key(kind, slot)
    steps = bundle["chains"].get(key)
    if not steps:
        return None
    found = first_usable(bundle, kind, slot)
    if found is not None:
        step, snap = found
        return {"snapshot": deepcopy(snap), "chain": key, "step": step["step"]}
    first = steps[0]
    return {"error": deepcopy(first["error"]) if first.get("error") else _skip_error(kind, first), "chain": key}


def child_bundle(bundle: Any, kind: str | None, slot: str | None) -> Any:
    """A sub-agent's copy of its root's bundle (design §3.5, AC8, AC9): a version-2 bundle with ``entries[slot]`` taken from
    the child's own routed ``kind`` (``routing_rules.kind_of_operation`` of the child operation; ``slot`` its
    ``assistant.OP_PURPOSE``): that chain's first usable step, else step 1's error (:func:`kind_entry`). Everything else
    stays the root's, so only data frozen at the root is used. A version-1 bundle, a kind ``other`` or a slot the kind has
    not are returned as they are (the child reads the root's entry, as before routing R2). The input is not modified."""
    if not is_chained(bundle) or kind not in routing_rules.ROUTED_KINDS or slot not in kind_table.SLOTS_OF_KIND[kind]:
        return bundle
    entry = kind_entry(bundle, kind, slot)  # type: ignore[arg-type]
    if entry is None:
        return bundle
    return {**bundle, "entries": {**(bundle.get("entries") or {}), slot: entry}}


def run_bundle(db: Session, bundle: Any) -> dict[str, Any] | None:
    """The chains a workflow run keeps beside its ``entries`` (design §3.5): the ``routing``, ``snapshots`` and ``chains`` of
    the operation's version-2 ``bundle`` that starts the run (copied), or, for a run with no operation (``bundle`` None,
    a workflow-page run), every routed kind's chains frozen now when new roots freeze version 2 (:func:`takeover_settings`;
    the run is a root, as a request is: Q3). None otherwise (the run stays version 1). Writes only credential bookkeeping
    rows."""
    if bundle is not None:
        return {k: deepcopy(bundle[k]) for k in ROUTING_KEYS} if is_chained(bundle) else None
    settings_row = takeover_settings(db)
    if settings_row is None:
        return None
    frozen = freeze_bundle(db, settings_row, purposes=())
    return {k: frozen[k] for k in ROUTING_KEYS}


def derived_entry(bundle: Any, entry: Any) -> dict[str, Any] | None:
    """The chain-derived form of an ``entries`` value (it names its ``chain``) read again from ``bundle``'s chains; None for
    an entry frozen by today's rule (version 1, a slot of no routed unit)."""
    if not is_chained(bundle) or not isinstance(entry, dict) or not isinstance(entry.get("chain"), str):
        return None
    kind, _, slot = entry["chain"].partition("/")
    return kind_entry(bundle, kind, slot)


def _routing_of(settings_row: RoutingSettings, lists: dict[str, RoutingListVersion]) -> dict[str, Any]:
    """A version-2 bundle's ``routing``: the settings and list versions it froze, takeover on, the hang cover switch."""
    return {"settings_version": settings_row.version,
            "list_versions": {k: lists[k].version if k in lists else 0 for k in routing_rules.ROUTED_KINDS},
            "takeover": True, "hang_cover": bool(settings_row.hang_cover_enabled)}


def freeze_bundle(db: Session, settings_row: RoutingSettings, *, purposes: Any = None, preferred: dict | None = None,
                  kind: str | None = None, slot: str | None = None) -> dict[str, Any]:
    """Model bundle version 2 (design §3.2-§3.4): every routed kind's chains frozen at the root, ``entries`` as today's
    readers expect. ``kind`` is the root's routed kind (``routing_rules.kind_of_operation``) and ``slot`` the entry its unit
    reads (``assistant.OP_PURPOSE``; default: the kind's first slot); a kind ``other`` or None has no chain of its own.
    ``preferred`` is ``{slot: config id}`` of a person's explicit choice (``model_choice``): every chain of that slot is one
    explicit step of the snapshot today's freeze gives (D7, AC20). Writes only credential bookkeeping rows."""
    purposes = tuple(ai_svc.CORE_PURPOSES if purposes is None else purposes)
    chosen = {p: str(v) for p, v in (preferred or {}).items() if v and p in purposes}
    own_slots = kind_table.SLOTS_OF_KIND.get(kind or "", ()) if kind in routing_rules.ROUTED_KINDS else ()
    own_slot = (slot or own_slots[0]) if own_slots else None
    if own_slot not in own_slots:
        own_slot = None
    freezer = _Freezer(db)
    lists = _newest_lists(db)
    fallback = settings_row.final_fallback_entry if isinstance(settings_row.final_fallback_entry, dict) else None
    chains: dict[str, list[dict[str, Any]]] = {}
    for k in routing_rules.ROUTED_KINDS:
        for s in kind_table.SLOTS_OF_KIND[k]:
            chains[chain_key(k, s)] = ([freezer.explicit(s, chosen[s])] if s in chosen
                                       else freezer.chain(k, s, lists.get(k), fallback))
    bundle: dict[str, Any] = {
        "v": BUNDLE_VERSION, "entries": {}, "routing": _routing_of(settings_row, lists),
        "snapshots": freezer.snapshots, "chains": chains,
    }
    if own_slot is not None and own_slot not in chosen and first_usable(bundle, kind, own_slot) is None \
            and get_settings().ai_simulation:
        try:  # today's freeze_model gives the labelled simulated model here; it is never a step of a routed chain
            bundle["chains"][chain_key(kind, own_slot)] = [freezer.simulated(own_slot)]  # type: ignore[arg-type]
        except ProviderError:  # simulation_forbidden (production): step 1's error stays the entry
            pass
    entries: dict[str, Any] = {}
    for purpose in purposes:
        if purpose == own_slot:
            entries[purpose] = kind_entry(bundle, kind, purpose)  # type: ignore[arg-type]
        elif purpose in chosen and purpose in _SLOT_KIND:
            entries[purpose] = kind_entry(bundle, _SLOT_KIND[purpose], purpose)
        else:
            try:
                entries[purpose] = {"snapshot": ai_svc.freeze_model(db, purpose, chosen.get(purpose))}
            except ProviderError as exc:
                entries[purpose] = {"error": exc.to_dict()}
    bundle["entries"] = entries
    return bundle


def chain_bundle(bundle: Any, kind: str, slot: str) -> dict[str, Any] | None:
    """A self-contained copy of one routed chain of a version-2 bundle (routing R3 design §3), for a root that keeps a
    single chain (a spec version's ``planning.chain``): ``{"v": 2, "routing", "snapshots": [the snapshots its steps use,
    at most three], "chains": {"<kind>/<slot>": its steps with ``s`` re-indexed}}``, which
    ``routing_takeover.chain_from`` / ``chain_of`` read as they read the source. None, so nothing new is stored, for a
    version-1 bundle, the flag ``routing`` off, no such chain, or a chain that does not take over (a person's explicit
    choice, a bundle frozen without takeover). The input is not modified."""
    if not is_chained(bundle) or not feature_flags.enabled("routing"):
        return None
    key = chain_key(kind, slot)
    steps = [st for st in bundle["chains"].get(key) or [] if isinstance(st, dict)]
    routing = bundle.get("routing") if isinstance(bundle.get("routing"), dict) else {}
    if not steps or not routing.get("takeover") or any(st.get("explicit") for st in steps):
        return None
    source = bundle.get("snapshots") or []
    snapshots: list[Any] = []
    index: dict[int, int] = {}
    out: list[dict[str, Any]] = []
    for st in steps:
        st = deepcopy(st)
        s = st.get("s")
        if isinstance(s, int) and not isinstance(s, bool) and 0 <= s < len(source):
            if s not in index:
                index[s] = len(snapshots)
                snapshots.append(deepcopy(source[s]))
            st["s"] = index[s]
        else:  # an index naming no snapshot is dropped: the step stays unusable, as in the source
            st.pop("s", None)
        out.append(st)
    return {"v": BUNDLE_VERSION, "routing": deepcopy(routing), "snapshots": snapshots, "chains": {key: out}}


def freeze_chain(db: Session, kind: str, slot: str) -> dict[str, Any] | None:
    """One routed (kind, slot) chain frozen now, in :func:`chain_bundle`'s shape (routing R3 design §3: a spec version the
    spec page creates with no model named is a root, Q6): steps 1-3 under :func:`freeze_bundle`'s rules (the kind's newest
    list, else the slot's assignment; the final fallback), with the bundle's ``routing``; 1-3 snapshots instead of a whole
    bundle's. None when new roots do not freeze version 2 (the flag ``routing`` or ``takeover_enabled`` off:
    :func:`takeover_settings`, the flag read first) or for a kind / slot with no chain. Writes only credential
    bookkeeping rows; the caller commits."""
    if kind not in routing_rules.ROUTED_KINDS or slot not in kind_table.SLOTS_OF_KIND[kind]:
        return None
    settings_row = takeover_settings(db)
    if settings_row is None:
        return None
    freezer = _Freezer(db)
    lists = _newest_lists(db)
    fallback = settings_row.final_fallback_entry if isinstance(settings_row.final_fallback_entry, dict) else None
    steps = freezer.chain(kind, slot, lists.get(kind), fallback)
    return chain_bundle({"v": BUNDLE_VERSION, "routing": _routing_of(settings_row, lists), "snapshots": freezer.snapshots,
                         "chains": {chain_key(kind, slot): steps}}, kind, slot)


def refreeze_steps(db: Session, bundle: Any) -> Any:
    """A copy of a version-2 bundle whose ``error`` steps are resolved again exactly as they were frozen (design §3.5): by
    their configuration id (a ``default_for`` step by the slot's current assignment, an explicit step by today's
    ``freeze_model``), under the same step rules; a new snapshot is appended to ``snapshots``. Skips, usable steps and
    snapshots never change, and the input is not modified. Any other bundle is returned as it is."""
    if not is_chained(bundle):
        return bundle
    snapshots = list(bundle.get("snapshots") or [])
    if not any(isinstance(st, dict) and st.get("error") for steps in bundle["chains"].values() for st in steps or []):
        return bundle
    freezer = _Freezer(db, snapshots)
    chains: dict[str, list[dict[str, Any]]] = {}
    for key, steps in bundle["chains"].items():
        kind, _, slot = key.partition("/")
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for step in steps or []:
            if isinstance(step, dict) and step.get("error"):
                source = step.get("source")
                if source == "explicit":
                    step = freezer.explicit(slot, step.get("config_id"))
                elif source == "default_for":
                    step = freezer.step(step["step"], source, kind, slot, freezer.holder(slot), seen)
                else:
                    step = freezer.step(step["step"], source or "list", kind, slot, step.get("config_id"), seen)
            cid = _step_config_id(step, freezer.snapshots) if isinstance(step, dict) else None
            if cid is not None:
                seen.add(cid)
            out.append(step)
        chains[key] = out
    return {**bundle, "snapshots": freezer.snapshots, "chains": chains}


def public_bundle(bundle: Any) -> Any:
    """A bundle as the requester may see it (design §7.1): without ``routing``, ``snapshots`` and ``chains``, which name every
    step's model; ``entries`` stay. Any other value is returned as it is."""
    if not isinstance(bundle, dict) or not any(k in bundle for k in ROUTING_KEYS):
        return bundle
    return {k: v for k, v in bundle.items() if k not in ROUTING_KEYS}

