"""Model routing R1: the versioned allowed list of each routed kind, the final fallback, the one rule that decides whether a
model may serve a kind, the chain preview routing R2 will freeze, and the route warning
(``.trellis/tasks/11-18-routing-lists-and-settings/design.md`` §4-§8).

* ``routing_list_versions`` and ``routing_settings`` are append-only: the highest ``version`` rules; a kind (or the settings)
  with no row is version 0: no list, no final fallback, switches off. A version with zero entries means "no list".
* :func:`check_entry` is the one rule for list writes, the final fallback, undo, the views and (R2) freeze: a model is usable
  for a kind when it is ready (``registry.config_status``, no probe is run) for at least one slot the kind uses, the kind's
  own needs hold (``routing_rules.KIND_NEEDS``) and its last detection was not simulated. A model usable for only some of a
  kind's slots carries the warning ``partial_slots``; a key-routed one without a route class of its current version
  ``route_unknown``.
* An entry (:func:`entry_of`) is frozen at write: configuration id and version, provider kind, model id, label and route
  id. Never a ``base_url``, a host, a ``secret_ref``, a variable name, a key or a key prefix.
* The reads write nothing to the routing tables (``services.ai.to_config`` may record the environment fingerprint salt once,
  as every model-configuration read does; a route that only reads never commits).

The writes (further below) are refused while the flag ``routing`` is off, take the routing advisory lock and never commit:
the route (or the test) does.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..ai import routing_rules
from ..errors import AppError, not_found
from ..evaluation import kinds as kind_table
from ..evaluation import settings as eval_settings
from ..evaluation.locks import ROUTING_LOCK
from ..models import MODEL_SLOTS, EvalKindModel, ModelConfigRow, RoutingListVersion, RoutingSettings, User
from . import actors, feature_flags, model_assignments
from .audit import audit

#: The settings columns stored and shown but never written: none since routing R4 (R2 made ``takeover_enabled`` writable,
#: R2 part B ``hang_cover_enabled``, R4 ``proposals_enabled`` and ``quiet_period_s``; :func:`write_settings`). Kept in the
#: settings view as ``inactive`` (an empty list) so a reader of R1's shape still finds it.
INACTIVE: tuple[str, ...] = ()
#: ``quiet_period_s`` in seconds (the ``routing_settings`` CHECK); None means the kind's window.
QUIET_PERIOD_MIN_S, QUIET_PERIOD_MAX_S = 3600, 2592000
#: :func:`write_settings`: a switch argument left at this keeps version n's value (``quiet_period_s`` may be set to None).
KEEP: Any = ...
#: Positions 1 and 2 of a list are chain steps 1 and 2; positions 3 and beyond are allowed but never in a chain.
CHAIN_POSITIONS = 2
#: The final fallback is step 3 of every chain (parent design §3.3).
FALLBACK_STEP = 3
#: At most this many entries in one list (``eval_kind_models`` position CHECK, ``ck_routing_list_versions_entries``).
MAX_ENTRIES = 32
#: The ``history`` subject of the settings (any other subject is a routed kind).
SETTINGS = "settings"
#: kind -> the slot whose ``default_for`` its list sets (the inverse of ``routing_rules.SLOT_OWNER``).
OWNED_SLOT: dict[str, str] = {kind: slot for slot, kind in routing_rules.SLOT_OWNER.items()}


def require_kind(kind: str) -> None:
    """404 ``not_found`` for a kind that is unknown or gets no list (``collab_review``, ``other``)."""
    if kind not in routing_rules.ROUTED_KINDS:
        raise not_found("routing kind")


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------------------------- configurations


def route_id_of(row: ModelConfigRow) -> str:
    """The route id of a configuration (host or route class and key reference, design §6). Hashes non-secret parts only."""
    return routing_rules.config_route_id(row.provider, row.base_url, row.last_test, row.config_version,
                                         source=row.credential_source, secret_ref=row.secret_ref, config_id=str(row.id))


def entry_of(row: ModelConfigRow) -> dict[str, Any]:
    """A list entry (or the final fallback's), frozen at write and never updated (design §4.2)."""
    return {"config_id": str(row.id), "config_version": row.config_version, "provider": row.provider,
            "model_id": row.model_id, "label": row.label, "route_id": route_id_of(row)}


@dataclass
class _Facts:
    """One configuration as the checks read it: its row, its offline mirror (``services.ai.to_config``), whether its last
    detection ran on the simulated provider and its route id; the registry status per slot is computed once."""

    row: ModelConfigRow
    cfg: Any
    simulated: bool
    route_id: str
    _status: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, row: ModelConfigRow) -> _Facts:
        from . import ai as ai_svc

        cfg = ai_svc.to_config(row)
        probe = cfg.probe if isinstance(cfg.probe, dict) else {}
        return cls(row=row, cfg=cfg, simulated=bool(probe.get("simulated")), route_id=route_id_of(row))

    def status(self, slot: str) -> Any:
        if slot not in self._status:
            from ..ai import registry

            self._status[slot] = registry.config_status(self.cfg, purpose=slot)  # type: ignore[arg-type]
        return self._status[slot]


class _Configs:
    """The configurations of one read, each turned into its facts once."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._by_id: dict[uuid.UUID, _Facts | None] = {}
        self._all: list[_Facts] | None = None

    def get(self, config_id: Any) -> _Facts | None:
        cid = _uuid(config_id)
        if cid is None:
            return None
        if cid not in self._by_id:
            row = self.db.get(ModelConfigRow, cid)
            self._by_id[cid] = _Facts.of(row) if row is not None else None
        return self._by_id[cid]

    def all(self) -> list[_Facts]:
        """Every configuration, by label then id (read once per view)."""
        if self._all is None:
            rows = self.db.scalars(select(ModelConfigRow).order_by(ModelConfigRow.label, ModelConfigRow.id)).all()
            for row in rows:
                if self._by_id.get(row.id) is None:
                    self._by_id[row.id] = _Facts.of(row)
            self._all = [self._by_id[row.id] for row in rows]  # type: ignore[misc]
        return self._all


# ------------------------------------------------------------------------------------------------------- checks


@dataclass(frozen=True)
class EntryCheck:
    """Whether one configuration may serve one kind (design §5).

    ``slots``: per slot of the kind, the registry's readiness and its issue codes. ``usable_slots``: the slots that are
    ready while no kind need is missing and the last detection was not simulated. ``issue_codes``: every reason it cannot
    serve a slot of the kind (``config_gone``, the registry's codes, ``kind_needs_*``, ``simulated``), which a refusal names."""

    config_id: str
    kind: str
    exists: bool
    slots: dict[str, dict[str, Any]]
    needs_missing: tuple[str, ...]
    simulated: bool
    usable_slots: tuple[str, ...]
    warnings: tuple[str, ...]
    issue_codes: tuple[str, ...]

    @property
    def usable(self) -> bool:
        """Usable for at least one slot of the kind."""
        return bool(self.usable_slots)

    def slot_codes(self, slot: str) -> list[str]:
        """Why the configuration cannot serve ``slot`` (empty when it can)."""
        if slot in self.usable_slots:
            return []
        codes = [] if self.exists else ["config_gone"]
        codes += self.slots.get(slot, {}).get("issue_codes", [])
        codes += list(self.needs_missing)
        if self.simulated:
            codes.append("simulated")
        return list(dict.fromkeys(codes))

    def out(self) -> dict[str, Any]:
        return {"slots": {s: dict(v) for s, v in self.slots.items()}, "needs_missing": list(self.needs_missing),
                "simulated": self.simulated, "usable": self.usable, "warnings": list(self.warnings),
                "issue_codes": list(self.issue_codes)}

    def fit_out(self) -> dict[str, Any]:
        return {"usable": self.usable, "issue_codes": list(self.issue_codes)}


def _check(facts: _Facts | None, kind: str, config_id: Any) -> EntryCheck:
    if facts is None:
        return EntryCheck(config_id=str(config_id), kind=kind, exists=False, slots={}, needs_missing=(), simulated=False,
                          usable_slots=(), warnings=(), issue_codes=("config_gone",))
    row = facts.row
    slots: dict[str, dict[str, Any]] = {}
    codes: list[str] = []
    for slot in kind_table.SLOTS_OF_KIND[kind]:
        status = facts.status(slot)
        slots[slot] = {"ready": bool(status.ready), "issue_codes": list(status.issue_codes)}
        codes += status.issue_codes
    needs = tuple(routing_rules.kind_needs_missing(kind, row.provider, row.capabilities))
    codes += needs
    if facts.simulated:
        codes.append("simulated")
    usable_slots = () if needs or facts.simulated else tuple(s for s, v in slots.items() if v["ready"])
    warnings = []
    if usable_slots and len(usable_slots) < len(slots):
        warnings.append("partial_slots")
    if row.provider == routing_rules.ROUTED_KIND and routing_rules.current_route_class(row.last_test, row.config_version) is None:
        warnings.append("route_unknown")
    return EntryCheck(config_id=str(row.id), kind=kind, exists=True, slots=slots, needs_missing=needs,
                      simulated=facts.simulated, usable_slots=usable_slots, warnings=tuple(warnings),
                      issue_codes=tuple(dict.fromkeys(codes)))


def check_entry(db: Session, row: ModelConfigRow | None, kind: str, *, config_id: Any = None) -> EntryCheck:
    """Whether ``row`` may serve ``kind`` (design §5): one rule for list writes, the final fallback, undo, the views and R2's
    freeze. ``row`` None (a configuration deleted since) is ``config_gone``. Reads current rows; runs no probe."""
    require_kind(kind)
    return _check(_Facts.of(row) if row is not None else None, kind, row.id if row is not None else config_id)


class EntryChecks:
    """:func:`check_entry` for many (configuration, kind) pairs of one read (routing R2's freeze): the configurations are read
    once, each turned into its facts once (``services.ai.to_config``), and the rows stay held for the read (the session's
    identity map keeps them only while something does)."""

    def __init__(self, db: Session) -> None:
        self._configs = _Configs(db)

    def configs(self) -> list[Any]:
        """Every configuration's offline mirror (``ModelConfig``), by label then id: what ``registry.select_config`` reads."""
        return [facts.cfg for facts in self._configs.all()]

    def route_id(self, config_id: Any) -> str | None:
        """The route id of a configuration from its current row (None when it does not exist)."""
        facts = self._configs.get(config_id)
        return facts.route_id if facts is not None else None

    def check(self, config_id: Any, kind: str) -> EntryCheck:
        require_kind(kind)
        return _check(self._configs.get(config_id), kind, config_id)


def chain_skip(check: EntryCheck, slot: str, seen: set[str], *, at_freeze: bool = False) -> tuple[str | None, list[str]]:
    """Why a chain step is skipped, in the preview's order (design §6): ``duplicate`` (the configuration is already earlier in
    the chain, ``seen``), ``capability`` (codes: the kind's missing needs), ``not_ready`` (codes: why it cannot serve the
    slot); ``(None, [])`` when it serves. ``at_freeze`` (routing R2's freeze, R2 design §3.3): ``not_ready`` only for a
    deleted (``config_gone``) or a simulated (``simulated``) configuration; the slot's registry readiness is decided by the
    freeze itself (``routing_chains.freeze_config``), whose refusal is an error step that a retry resolves again."""
    if check.config_id in seen:
        return "duplicate", []
    if check.needs_missing:
        return "capability", list(check.needs_missing)
    if at_freeze:
        if not check.exists:
            return "not_ready", ["config_gone"]
        if check.simulated:
            return "not_ready", ["simulated"]
        return None, []
    if slot not in check.usable_slots:
        return "not_ready", check.slot_codes(slot)
    return None, []


def fallback_fit(db: Session, row: ModelConfigRow | None, *, config_id: Any = None) -> dict[str, EntryCheck]:
    """The final fallback's check per routed kind; it may be set when it is usable for at least one (parent design §3.3)."""
    facts = _Facts.of(row) if row is not None else None
    cid = row.id if row is not None else config_id
    return {kind: _check(facts, kind, cid) for kind in routing_rules.ROUTED_KINDS}


# ---------------------------------------------------------------------------------------------------- versions


def newest_list(db: Session, kind: str) -> RoutingListVersion | None:
    """The kind's newest list version (None: version 0, no list)."""
    return db.scalar(select(RoutingListVersion).where(RoutingListVersion.kind == kind)
                     .order_by(RoutingListVersion.version.desc()).limit(1))


def newest_settings(db: Session) -> RoutingSettings | None:
    """The newest settings version (None: version 0)."""
    return db.scalar(select(RoutingSettings).order_by(RoutingSettings.version.desc()).limit(1))


def _meta(db: Session, row: RoutingListVersion | RoutingSettings | None) -> dict[str, Any]:
    """Version, source, the version an undo undid, reason, author and time; version 0 when there is no row."""
    if row is None:
        return {"version": 0, "source": None, "undo_of_version": None, "reason": None, "author": None, "created_at": None}
    return {"version": row.version, "source": row.source, "undo_of_version": row.undo_of_version, "reason": row.reason,
            "author": eval_settings.author_out(db, row.author_kind, row.author_user_id, row.author_agent_id),
            "created_at": row.created_at.isoformat() if row.created_at else None}


def list_version_out(db: Session, row: RoutingListVersion) -> dict[str, Any]:
    """One version of a kind's list as history shows it."""
    return {**_meta(db, row), "kind": row.kind, "entries": list(row.entries or [])}


def settings_version_out(db: Session, row: RoutingSettings) -> dict[str, Any]:
    """One version of the settings as history shows it."""
    return {**_meta(db, row), "final_fallback": row.final_fallback_entry, "takeover_enabled": row.takeover_enabled,
            "hang_cover_enabled": row.hang_cover_enabled, "proposals_enabled": row.proposals_enabled,
            "quiet_period_s": row.quiet_period_s}


def history(db: Session, subject: str, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """The versions of a kind's list, or of the settings (``subject`` :data:`SETTINGS`), newest first."""
    if subject == SETTINGS:
        total = db.scalar(select(func.count()).select_from(RoutingSettings)) or 0
        rows = db.scalars(select(RoutingSettings).order_by(RoutingSettings.version.desc()).limit(limit).offset(offset)).all()
        return {"items": [settings_version_out(db, r) for r in rows], "total": total}
    require_kind(subject)
    total = db.scalar(select(func.count()).select_from(RoutingListVersion).where(RoutingListVersion.kind == subject)) or 0
    rows = db.scalars(select(RoutingListVersion).where(RoutingListVersion.kind == subject)
                      .order_by(RoutingListVersion.version.desc()).limit(limit).offset(offset)).all()
    return {"items": [list_version_out(db, r) for r in rows], "total": total}


def _entries(row: RoutingListVersion | None) -> list[dict[str, Any]]:
    return [e for e in (row.entries or []) if isinstance(e, dict)] if row is not None else []


# ------------------------------------------------------------------------------------------- chain preview, warning


def _slot_holder(configs: _Configs, slot: str) -> _Facts | None:
    """The slot's current assignment, as ``registry.select_config`` resolves it with no explicit id: the ``default_for``
    holder, else the global default."""
    rows = configs.all()
    return (next((f for f in rows if slot in (f.row.default_for or [])), None)
            or next((f for f in rows if f.row.is_default), None))


def _step(n: int, source: str, kind: str, slot: str, configs: _Configs, *, facts: _Facts | None = None,
          entry: dict[str, Any] | None = None, seen: set[str]) -> dict[str, Any]:
    """One step of a (kind, slot) chain: the configuration and why R2 would skip it (``absent``, ``duplicate``,
    ``capability`` for a missing kind need, ``not_ready`` with its codes), or ``skip`` null when it can serve."""
    if facts is None and entry is not None:
        facts = configs.get(entry.get("config_id"))
    if facts is None and entry is None:
        return {"step": n, "source": source, "config_id": None, "label": None, "model_id": None, "route_id": None,
                "usable": False, "skip": "absent", "issue_codes": []}
    config_id = str(facts.row.id) if facts is not None else str(entry.get("config_id"))  # type: ignore[union-attr]
    check = _check(facts, kind, config_id)
    skip, codes = chain_skip(check, slot, seen)
    seen.add(config_id)
    return {"step": n, "source": source, "config_id": config_id,
            "label": facts.row.label if facts is not None else entry.get("label"),  # type: ignore[union-attr]
            "model_id": facts.row.model_id if facts is not None else entry.get("model_id"),  # type: ignore[union-attr]
            "route_id": facts.route_id if facts is not None else entry.get("route_id"),  # type: ignore[union-attr]
            "usable": skip is None, "skip": skip, "issue_codes": codes}


def _chains(configs: _Configs, kind: str, version: RoutingListVersion | None,
            settings_row: RoutingSettings | None) -> dict[str, list[dict[str, Any]]]:
    entries = _entries(version)
    fallback = settings_row.final_fallback_entry if settings_row is not None else None
    chains: dict[str, list[dict[str, Any]]] = {}
    for slot in kind_table.SLOTS_OF_KIND[kind]:
        seen: set[str] = set()
        if entries:
            steps = [_step(i + 1, "list", kind, slot, configs, entry=entries[i] if i < len(entries) else None, seen=seen)
                     for i in range(CHAIN_POSITIONS)]
        else:  # no list: today's assignment of the slot, then nothing
            steps = [_step(1, "default_for", kind, slot, configs, facts=_slot_holder(configs, slot), seen=seen),
                     _step(2, "list", kind, slot, configs, seen=seen)]
        steps.append(_step(FALLBACK_STEP, "final_fallback", kind, slot, configs,
                           entry=fallback if isinstance(fallback, dict) else None, seen=seen))
        chains[slot] = steps
    return chains


def chain_preview(db: Session, kind: str) -> dict[str, list[dict[str, Any]]]:
    """Per slot of the kind, the chain R2 would freeze from the saved list (design §6): steps 1 and 2 are positions 1 and 2
    (a kind with no list: step 1 is the slot's current assignment, ``source: default_for``), step 3 the final fallback.
    Reads rows; never calls ``freeze_model`` (which writes credential rows and invents a simulated step)."""
    require_kind(kind)
    return _chains(_Configs(db), kind, newest_list(db, kind), newest_settings(db))


def route_warning(steps: list[dict[str, Any]]) -> str | None:
    """Over the usable steps of one chain: ``no_step`` (none), ``single_step`` (one), ``single_route`` (two or more on one
    route id), None when they span two or more routes (AC6)."""
    usable = [s for s in steps if s["usable"]]
    if not usable:
        return "no_step"
    if len(usable) == 1:
        return "single_step"
    return "single_route" if len({s["route_id"] for s in usable}) == 1 else None


def route_warnings(chains: dict[str, list[dict[str, Any]]]) -> dict[str, str | None]:
    return {slot: route_warning(steps) for slot, steps in chains.items()}


# --------------------------------------------------------------------------------------------------------- views


def locked_slots(db: Session) -> dict[str, dict[str, Any] | None]:
    """Per slot: the list that sets its ``default_for`` (``{kind, list_version, config_id, label, applied}``), or None when
    the slot stays editable. A slot is locked while the flag ``routing`` is on and its owner kind's newest version has an
    entry. ``applied``: the list's first model holds the slot now. It is false only when ``default_for`` was changed while
    the flag was off (or the first model was deleted): the slot stays locked, and writing the list again re-applies it."""
    out: dict[str, dict[str, Any] | None] = {slot: None for slot in MODEL_SLOTS}
    if not feature_flags.enabled("routing"):
        return out
    for slot, kind in routing_rules.SLOT_OWNER.items():
        version = newest_list(db, kind)
        entries = _entries(version)
        if entries:
            assert version is not None
            holder = db.scalar(select(ModelConfigRow.id).where(ModelConfigRow.default_for.contains([slot])).limit(1))
            first = entries[0].get("config_id")
            out[slot] = {"kind": kind, "list_version": version.version, "config_id": first,
                         "label": entries[0].get("label"), "applied": holder is not None and str(holder) == first}
    return out


def refuse_locked_slot_change(db: Session, *, before: Any, after: Any) -> None:
    """The guard of ``POST`` / ``PATCH /model-configs`` (design §8, AC7): 409 ``slot_set_by_routing`` when a write would add or
    remove a slot that a routing list sets (:func:`locked_slots`) to or from a configuration; ``before`` / ``after`` are the
    configuration's ``default_for`` without and with the write (``[]`` before a create). An unchanged membership passes, as
    does every slot with the flag off. The caller holds the routing lock. The refusal names the list (kind, version, first
    model) and whether that model holds the slot now; only a write of that list moves the slot (writing it again re-applies
    a slot moved while the flag was off)."""
    had, has = set(before or []), set(after or [])
    for slot, lock in locked_slots(db).items():
        if lock is not None and (slot in had) != (slot in has):
            raise AppError(409, "slot_set_by_routing",
                           f"the {slot} slot is set by the routing list of {lock['kind']}; change that list instead "
                           "(writing it again re-applies its first model)", {"slot": slot, **lock})


def _kind_view(db: Session, kind: str, configs: _Configs, settings_row: RoutingSettings | None) -> dict[str, Any]:
    version = newest_list(db, kind)
    entries = []
    for i, entry in enumerate(_entries(version)):
        check = _check(configs.get(entry.get("config_id")), kind, entry.get("config_id"))
        entries.append({**entry, "position": i + 1, "in_chain": i < CHAIN_POSITIONS, **check.out()})
    chains = _chains(configs, kind, version, settings_row)
    fallback = settings_row.final_fallback_entry if settings_row is not None else None
    fit = None
    if isinstance(fallback, dict):
        fit = _check(configs.get(fallback.get("config_id")), kind, fallback.get("config_id")).fit_out()
    owned = OWNED_SLOT.get(kind)
    return {"kind": kind, "slots": list(kind_table.SLOTS_OF_KIND[kind]), "owns_slot": owned,
            "effect": "default_for" if owned else "after_takeover", **_meta(db, version), "entries": entries,
            "chains": chains, "route_warnings": route_warnings(chains), "final_fallback_fit": fit}


def kind_view(db: Session, kind: str) -> dict[str, Any]:
    """One routed kind: its slots and what its list sets, the newest version with every entry checked now (readiness per
    slot, needs, simulated, usable, warnings), the chain preview per slot, the route warning per slot and the final
    fallback's fit. Writes nothing."""
    require_kind(kind)
    return _kind_view(db, kind, _Configs(db), newest_settings(db))


def kinds_view(db: Session) -> dict[str, Any]:
    """Every routed kind (:func:`kind_view`) and every configuration with its usability per kind, for the add selects."""
    configs = _Configs(db)
    settings_row = newest_settings(db)
    kinds = [_kind_view(db, kind, configs, settings_row) for kind in routing_rules.ROUTED_KINDS]
    models = []
    for facts in configs.all():
        checks = {kind: _check(facts, kind, facts.row.id) for kind in routing_rules.ROUTED_KINDS}
        models.append({"config_id": str(facts.row.id), "label": facts.row.label, "provider": facts.row.provider,
                       "model_id": facts.row.model_id, "enabled": facts.row.enabled, "simulated": facts.simulated,
                       "route_id": facts.route_id, "usable_for": {k: c.usable for k, c in checks.items()},
                       "issue_codes_for": {k: list(c.issue_codes) for k, c in checks.items()}})
    return {"kinds": kinds, "models": models}


def settings_view(db: Session) -> dict[str, Any]:
    """The newest settings (version 0 when none): the final fallback with its fit per kind, the takeover switch (written
    since routing R2), the hang-cover switch (R2 part B), the proposal switch and the quiet period (R4; ``inactive`` is
    empty since), the version's source, reason, author and time, and the locked slots (:func:`locked_slots`)."""
    row = newest_settings(db)
    configs = _Configs(db)
    entry = row.final_fallback_entry if row is not None else None
    fallback = None
    if isinstance(entry, dict):
        facts = configs.get(entry.get("config_id"))
        fit = {kind: _check(facts, kind, entry.get("config_id")) for kind in routing_rules.ROUTED_KINDS}
        fallback = {"entry": entry, "exists": facts is not None, "usable": any(c.usable for c in fit.values()),
                    "fit": {kind: c.fit_out() for kind, c in fit.items()}}
    return {**_meta(db, row), "final_fallback": fallback,
            "takeover_enabled": row.takeover_enabled if row is not None else False,
            "hang_cover_enabled": row.hang_cover_enabled if row is not None else False,
            "proposals_enabled": row.proposals_enabled if row is not None else False,
            "quiet_period_s": row.quiet_period_s if row is not None else None,
            "inactive": list(INACTIVE), "slots": locked_slots(db)}


# ---------------------------------------------------------------------------------------------------------- writes
#
# Every write: the flag ``routing`` (409 ``feature_disabled`` while it is off, before anything is read or written: with the
# flag off nothing is versioned or projected, whoever calls), the routing advisory lock (the lock model configurations and
# evaluation settings are written under), the version the caller saw (``expected_version``; 409 ``version_conflict`` and
# nothing written otherwise), one new version row, one audit row with ids and codes (the reason stays on the version row).
# A list write also projects onto ``eval_kind_models.priority_position`` and, for a slot's owner kind, onto
# ``model_configs.default_for`` in the same transaction. Nothing here commits.

#: Audit actions of the four writes.
LIST_UPDATE, LIST_UNDO = "routing.list.update", "routing.list.undo"
SETTINGS_UPDATE, SETTINGS_UNDO = "routing.settings.update", "routing.settings.undo"


def _require_flag() -> None:
    """409 ``feature_disabled`` while the flag ``routing`` is off. The admin routes check it too (after the administrator
    check); here it holds for every caller, so a write with the flag off never moves a position or a ``default_for`` that
    the next request would freeze (design §1, §11)."""
    feature_flags.require_enabled("routing")


def _routing_lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ROUTING_LOCK})


def _reason(reason: str | None) -> str:
    value = (reason or "").strip()
    if not 1 <= len(value) <= 500:
        raise AppError(422, "invalid_reason", "a reason of 1 to 500 characters is required")
    return value


def _version_conflict(current: int) -> AppError:
    return AppError(409, "version_conflict", "changed by someone else; reload to see the current values",
                    {"current_version": current})


def _nothing_to_undo() -> AppError:
    return AppError(409, "nothing_to_undo", "there is no version to undo")


def _refused(code: str, message: str, kind: str | None, entries: list[tuple[str, str | None, list[str]]]) -> AppError:
    """409 naming every entry that cannot serve, with its issue codes (AC4, AC5)."""
    return AppError(409, code, message, {"kind": kind, "entries": [
        {"config_id": config_id, "label": label, "issue_codes": codes} for config_id, label, codes in entries]})


def _ids(config_ids: list[Any]) -> list[uuid.UUID]:
    ids = [c if isinstance(c, uuid.UUID) else uuid.UUID(str(c)) for c in config_ids]
    if len(set(ids)) != len(ids):
        raise AppError(422, "duplicate_model_config", "a model configuration is named twice")
    if len(ids) > MAX_ENTRIES:
        raise AppError(422, "too_many_entries", f"a list holds at most {MAX_ENTRIES} models", {"max": MAX_ENTRIES})
    return ids


def _configs_or_404(db: Session, ids: list[uuid.UUID]) -> list[ModelConfigRow]:
    rows = {r.id: r for r in db.scalars(select(ModelConfigRow).where(ModelConfigRow.id.in_(ids)))} if ids else {}
    missing = [str(i) for i in ids if i not in rows]
    if missing:
        raise AppError(404, "model_config_not_found", "a model configuration does not exist", {"config_ids": missing})
    return [rows[i] for i in ids]


def _project(db: Session, actor: User, kind: str, ids: list[uuid.UUID]) -> None:
    """``eval_kind_models.priority_position`` = the new order (design §4.4): every row of the kind is cleared and flushed,
    then each listed configuration gets its position; a missing row is created with ``takes_part`` false. Rows are never
    deleted and ``takes_part`` is never changed: a routing list does not enrol a model in evaluation."""
    rows = db.scalars(select(EvalKindModel).where(EvalKindModel.kind == kind).with_for_update()
                      .execution_options(populate_existing=True)).all()
    for row in rows:
        row.priority_position = None
    db.flush()
    by_config = {row.model_config_id: row for row in rows}
    for position, config_id in enumerate(ids, start=1):
        row = by_config.get(config_id)
        if row is None:
            row = EvalKindModel(id=uuid.uuid4(), kind=kind, model_config_id=config_id, takes_part=False)
            actors.assign(row, "author", actors.of_user(actor))
            db.add(row)
        row.priority_position = position
    db.flush()


def _derive_default_for(db: Session, kind: str, ids: list[uuid.UUID]) -> dict[str, Any] | None:
    """For a slot's owner kind, the slot's ``default_for`` moves to the list's first model (design §8, D7); an empty list
    changes nothing (the slot becomes editable). Returns ``{slot, from, to}`` when it moved."""
    slot = OWNED_SLOT.get(kind)
    if slot is None or not ids:
        return None
    holder = db.scalar(select(ModelConfigRow.id).where(ModelConfigRow.default_for.contains([slot])))
    first = db.get(ModelConfigRow, ids[0])
    assert first is not None  # checked above, under the routing lock
    if not model_assignments.claim_slot(db, first, slot):
        return None
    return {"slot": slot, "from": str(holder) if holder is not None else None, "to": str(first.id)}


def _append_list(db: Session, actor: User, kind: str, *, previous: RoutingListVersion | None, entries: list[dict[str, Any]],
                 source: str, undo_of: int | None, reason: str, action: str, proposal_id: uuid.UUID | None = None,
                 proposal_type: str | None = None) -> dict[str, Any]:
    """Version n + 1 of the kind's list, its projection, the derived ``default_for`` and one audit row. ``proposal_id``:
    the approved proposal a version of source ``approval`` / ``return`` names (routing R4; the audit data adds it and
    ``proposal_type``)."""
    row = RoutingListVersion(id=uuid.uuid4(), kind=kind, version=(previous.version if previous is not None else 0) + 1,
                             entries=entries, source=source, undo_of_version=undo_of, reason=reason,
                             proposal_id=proposal_id)
    actors.assign(row, "author", actors.of_user(actor))
    db.add(row)
    db.flush()
    ids = [uuid.UUID(e["config_id"]) for e in entries]
    _project(db, actor, kind, ids)
    derived = _derive_default_for(db, kind, ids)
    data: dict[str, Any] = {"kind": kind, "version": row.version, "source": source,
                            "before": [str(e.get("config_id")) for e in _entries(previous)],
                            "after": [str(i) for i in ids], "default_for": derived}
    if undo_of is not None:
        data["undo_of_version"] = undo_of
    if proposal_id is not None:
        data.update(proposal_id=str(proposal_id), type=proposal_type)
    audit(db, action=action, subject_type="routing_list", subject_id=kind, user_id=actor.id, data=data)
    db.flush()
    return kind_view(db, kind)


def write_list(db: Session, actor: User, kind: str, *, expected_version: int, config_ids: list[Any],
               reason: str) -> dict[str, Any]:
    """Write a kind's whole ordered allowed list as version n + 1 (design §7). 404 for an unknown or unrouted kind and for an
    unknown configuration; 409 ``version_conflict`` (``current_version``) when ``expected_version`` is not n; 409
    ``model_not_usable`` naming every entry usable for no slot of the kind, with its codes. Returns the kind view."""
    _require_flag()
    require_kind(kind)
    reason = _reason(reason)
    ids = _ids(config_ids)
    _routing_lock(db)
    eval_settings.lock_kind(db, kind)
    newest = newest_list(db, kind)
    current = newest.version if newest is not None else 0
    if expected_version != current:
        raise _version_conflict(current)
    rows = _configs_or_404(db, ids)
    bad = []
    for row in rows:
        result = _check(_Facts.of(row), kind, row.id)
        if not result.usable:
            bad.append((str(row.id), row.label, list(result.issue_codes)))
    if bad:
        raise _refused("model_not_usable", "a model cannot serve this kind", kind, bad)
    return _append_list(db, actor, kind, previous=newest, entries=[entry_of(r) for r in rows], source="edit",
                        undo_of=None, reason=reason, action=LIST_UPDATE)


def undo_list(db: Session, actor: User, kind: str, *, expected_version: int, reason: str) -> dict[str, Any]:
    """Undo version n of a kind's list: version n + 1 holds the models of version n - 1 in their order (empty when n is 1),
    with entries rebuilt from the current rows, source ``undo``. 409 ``nothing_to_undo`` at version 0, ``version_conflict``
    when n is not the newest, ``undo_model_unusable`` naming each model of n - 1 that is gone or no longer usable."""
    _require_flag()
    require_kind(kind)
    reason = _reason(reason)
    _routing_lock(db)
    eval_settings.lock_kind(db, kind)
    newest = newest_list(db, kind)
    current = newest.version if newest is not None else 0
    if current == 0:
        raise _nothing_to_undo()
    if expected_version != current:
        raise _version_conflict(current)
    target = db.scalar(select(RoutingListVersion).where(RoutingListVersion.kind == kind,
                                                        RoutingListVersion.version == current - 1)) if current > 1 else None
    rows: list[ModelConfigRow] = []
    bad = []
    for entry in _entries(target):
        cid = _uuid(entry.get("config_id"))
        row = db.get(ModelConfigRow, cid) if cid is not None else None
        result = _check(_Facts.of(row) if row is not None else None, kind, entry.get("config_id"))
        if not result.usable:
            bad.append((str(entry.get("config_id")), row.label if row is not None else entry.get("label"),
                        list(result.issue_codes)))
        elif row is not None:
            rows.append(row)
    if bad:
        raise _refused("undo_model_unusable", "a model of the version before is no longer usable", kind, bad)
    return _append_list(db, actor, kind, previous=newest, entries=[entry_of(r) for r in rows], source="undo",
                        undo_of=current, reason=reason, action=LIST_UNDO)


def _switches(row: RoutingSettings | None) -> dict[str, Any]:
    """Every switch of a version (their defaults for version 0): a write copies them from version n (the ones it may set
    replaced when given), an undo from n - 1."""
    if row is None:
        return {"takeover_enabled": False, "hang_cover_enabled": False, "proposals_enabled": False, "quiet_period_s": None}
    return {"takeover_enabled": row.takeover_enabled, "hang_cover_enabled": row.hang_cover_enabled,
            "proposals_enabled": row.proposals_enabled, "quiet_period_s": row.quiet_period_s}


def _settings_values(row: RoutingSettings | None) -> dict[str, Any]:
    """A settings version as audited: ids and values only."""
    entry = row.final_fallback_entry if row is not None else None
    return {"final_fallback": entry.get("config_id") if isinstance(entry, dict) else None, **_switches(row)}


def _fallback_or_refuse(db: Session, entry_or_id: Any, code: str) -> tuple[ModelConfigRow, dict[str, Any]]:
    """The final fallback's row and entry when it is usable for at least one routed kind; else 409 ``code``."""
    config_id = entry_or_id.get("config_id") if isinstance(entry_or_id, dict) else entry_or_id
    cid = _uuid(config_id)
    row = db.get(ModelConfigRow, cid) if cid is not None else None
    fit = fallback_fit(db, row, config_id=config_id)
    if row is None or not any(c.usable for c in fit.values()):
        codes = list(dict.fromkeys(code_ for c in fit.values() for code_ in c.issue_codes))
        label = row.label if row is not None else (entry_or_id.get("label") if isinstance(entry_or_id, dict) else None)
        raise _refused(code, "the final fallback cannot serve any kind", None, [(str(config_id), label, codes)])
    return row, entry_of(row)


def _append_settings(db: Session, actor: User, *, previous: RoutingSettings | None, fallback: ModelConfigRow | None,
                     entry: dict[str, Any] | None, switches: dict[str, Any], source: str, undo_of: int | None, reason: str,
                     action: str) -> dict[str, Any]:
    row = RoutingSettings(id=uuid.uuid4(), version=(previous.version if previous is not None else 0) + 1,
                          final_fallback_config_id=fallback.id if fallback is not None else None,
                          final_fallback_entry=entry, source=source, undo_of_version=undo_of, reason=reason, **switches)
    actors.assign(row, "author", actors.of_user(actor))
    db.add(row)
    db.flush()
    data: dict[str, Any] = {"version": row.version, "source": source, "before": _settings_values(previous),
                            "after": _settings_values(row)}
    if undo_of is not None:
        data["undo_of_version"] = undo_of
    audit(db, action=action, subject_type="routing_settings", subject_id=row.id, user_id=actor.id, data=data)
    db.flush()
    return settings_view(db)


def write_settings(db: Session, actor: User, *, expected_version: int, final_fallback_config_id: Any | None,
                   reason: str, takeover_enabled: bool | None = None, hang_cover_enabled: bool | None = None,
                   proposals_enabled: bool | None = None, quiet_period_s: Any = KEEP) -> dict[str, Any]:
    """Set (or, with None, clear) the final fallback as settings version n + 1, and ``takeover_enabled`` /
    ``hang_cover_enabled`` / ``proposals_enabled`` when given (routing R2 design §7.2, part B, R4 design §8; None copies
    it from n) and ``quiet_period_s`` unless :data:`KEEP` (None: the kind's window; else 3600-2592000, 422
    ``invalid_quiet_period``); every other switch is copied from n. 404 for an unknown configuration, 409
    ``version_conflict``, 409 ``model_not_usable`` when it can serve no routed kind (parent design §3.3). Repeating the
    current values still writes a version. The switch takes effect for roots that start after the commit (a running
    request keeps the chain it froze); the proposal switch and the quiet period at the next hourly check. Returns the
    settings view."""
    _require_flag()
    reason = _reason(reason)
    if quiet_period_s is not KEEP and quiet_period_s is not None and (
            isinstance(quiet_period_s, bool) or not isinstance(quiet_period_s, int)
            or not QUIET_PERIOD_MIN_S <= quiet_period_s <= QUIET_PERIOD_MAX_S):
        raise AppError(422, "invalid_quiet_period", "the quiet period is 3600 to 2592000 seconds, or null",
                       {"min": QUIET_PERIOD_MIN_S, "max": QUIET_PERIOD_MAX_S})
    _routing_lock(db)
    newest = newest_settings(db)
    current = newest.version if newest is not None else 0
    if expected_version != current:
        raise _version_conflict(current)
    fallback, entry = None, None
    if final_fallback_config_id is not None:
        cid = _uuid(final_fallback_config_id)
        if cid is None or db.get(ModelConfigRow, cid) is None:
            raise AppError(404, "model_config_not_found", "a model configuration does not exist",
                           {"config_ids": [str(final_fallback_config_id)]})
        fallback, entry = _fallback_or_refuse(db, cid, "model_not_usable")
    switches = _switches(newest)
    if takeover_enabled is not None:
        switches["takeover_enabled"] = bool(takeover_enabled)
    if hang_cover_enabled is not None:
        switches["hang_cover_enabled"] = bool(hang_cover_enabled)
    if proposals_enabled is not None:
        switches["proposals_enabled"] = bool(proposals_enabled)
    if quiet_period_s is not KEEP:
        switches["quiet_period_s"] = quiet_period_s
    return _append_settings(db, actor, previous=newest, fallback=fallback, entry=entry, switches=switches,
                            source="edit", undo_of=None, reason=reason, action=SETTINGS_UPDATE)


def undo_settings(db: Session, actor: User, *, expected_version: int, reason: str) -> dict[str, Any]:
    """Undo settings version n: version n + 1 copies every value of n - 1, ``takeover_enabled`` and ``hang_cover_enabled``
    included (version 0 for n = 1: no final fallback, switches off), its final fallback rebuilt from the current row, source ``undo``. 409 ``nothing_to_undo``, ``version_conflict``,
    ``undo_model_unusable`` when the final fallback of n - 1 is gone or can serve no kind."""
    _require_flag()
    reason = _reason(reason)
    _routing_lock(db)
    newest = newest_settings(db)
    current = newest.version if newest is not None else 0
    if current == 0:
        raise _nothing_to_undo()
    if expected_version != current:
        raise _version_conflict(current)
    target = db.scalar(select(RoutingSettings).where(RoutingSettings.version == current - 1)) if current > 1 else None
    fallback, entry = None, None
    if target is not None and isinstance(target.final_fallback_entry, dict):
        fallback, entry = _fallback_or_refuse(db, target.final_fallback_entry, "undo_model_unusable")
    return _append_settings(db, actor, previous=newest, fallback=fallback, entry=entry, switches=_switches(target),
                            source="undo", undo_of=current, reason=reason, action=SETTINGS_UNDO)
