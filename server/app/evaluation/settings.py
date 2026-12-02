"""Evaluation settings store (scoring E2, design section 4): versioned settings, the per-kind lists of models that take part,
and model prices.

* ``eval_settings`` is append-only: the row with the highest ``version`` rules, every write names the version it replaces
  (``expected_version``) and adds one row plus one audit row. The table can be empty (tests truncate the migration's seed
  row after every test, and a fresh install has it from the migration): readers fall back to :data:`SEED`, writers call
  :func:`ensure_seed` first, and a GET never writes.
* Writes take the routing advisory lock (``locks.ROUTING_LOCK``), the lock model configurations are written under, so a
  settings write, a kind-list write, a price write and a configuration change are serial.
* A kind's list is written as the whole desired list; rows are never deleted (``priority_position`` is written by routing
  only and survives a removal). Rows named get ``takes_part`` as given, rows of the kind not named get ``takes_part =
  false``.

The functions never commit: the route (or the test) does. Responses hold ids, codes, numbers and configuration labels; never
request or reply text.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..errors import AppError, not_found
from ..models import EvalKind, EvalKindModel, EvalPrice, EvalSettings, ModelConfigRow, User
from ..services import actors
from ..services.audit import audit
from . import kinds as kind_table
from .locks import ROUTING_LOCK

#: The scoreboard window and minimum an administrator may set (the ``eval_kinds`` CHECKs; ``live_scores.WINDOW_MIN_S`` /
#: ``WINDOW_MAX_S``, AC30).
WINDOW_RANGE = (3600, 2592000)
MIN_RESULTS_RANGE = (1, 1000)
#: What the settings view marks "stored, used by a later slice" so no control implies a capability that is not built yet:
#: none since scoring E6 (``reviewers_per_result`` since E5; ``detail_days`` and ``expiry_dry_run`` since E6's expiry).
INACTIVE: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvalSettingsView:
    """One version of the settings. ``id`` is None for the seed that stands in for an empty table."""

    version: int
    mode: str
    parallel_limit: int
    reviewers_per_result: int
    max_wait_redo_s: int
    max_wait_review_s: int
    detail_days: int
    expiry_dry_run: bool
    id: uuid.UUID | None = None
    author_kind: str | None = None
    author_user_id: uuid.UUID | None = None
    author_agent_id: uuid.UUID | None = None
    created_at: datetime | None = None

    def values(self) -> dict[str, Any]:
        """The writable fields, as audited (numbers and codes only)."""
        return {"mode": self.mode, "parallel_limit": self.parallel_limit, "reviewers_per_result": self.reviewers_per_result,
                "max_wait_redo_s": self.max_wait_redo_s, "max_wait_review_s": self.max_wait_review_s,
                "detail_days": self.detail_days, "expiry_dry_run": self.expiry_dry_run}


#: Version 1; pinned to the migration's seed row by ``tests/test_eval_migration.py``. The parallel limit is 2 (owner decision
#: O1, 2026-11-19): inert while no model is listed and no executor exists.
SEED = EvalSettingsView(version=1, mode="primary_and_fallback", parallel_limit=2, reviewers_per_result=2,
                        max_wait_redo_s=21600, max_wait_review_s=86400, detail_days=14, expiry_dry_run=True)


def _view(row: EvalSettings) -> EvalSettingsView:
    return EvalSettingsView(
        id=row.id, version=row.version, mode=row.mode, parallel_limit=row.parallel_limit,
        reviewers_per_result=row.reviewers_per_result, max_wait_redo_s=row.max_wait_redo_s,
        max_wait_review_s=row.max_wait_review_s, detail_days=row.detail_days, expiry_dry_run=row.expiry_dry_run,
        author_kind=row.author_kind, author_user_id=row.author_user_id, author_agent_id=row.author_agent_id,
        created_at=row.created_at)


def _routing_lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ROUTING_LOCK})


def _newest(db: Session) -> EvalSettings | None:
    return db.scalar(select(EvalSettings).order_by(EvalSettings.version.desc()).limit(1))


def current(db: Session) -> EvalSettingsView:
    """The settings that rule now: the newest row, or the seed when the table is empty. Writes nothing."""
    row = _newest(db)
    return _view(row) if row is not None else SEED


def ensure_seed(db: Session) -> None:
    """Version 1 into an empty table (the migration seeds it; tests truncate it). A table that has any row is left alone."""
    db.execute(text(
        "INSERT INTO eval_settings (id, version, mode, parallel_limit, reviewers_per_result, max_wait_redo_s, "
        "max_wait_review_s, detail_days, expiry_dry_run) "
        "SELECT :id, :version, :mode, :limit, :reviewers, :redo, :review, :days, :dry "
        "WHERE NOT EXISTS (SELECT 1 FROM eval_settings) ON CONFLICT (version) DO NOTHING"),
        {"id": uuid.uuid4(), "version": SEED.version, "mode": SEED.mode, "limit": SEED.parallel_limit,
         "reviewers": SEED.reviewers_per_result, "redo": SEED.max_wait_redo_s, "review": SEED.max_wait_review_s,
         "days": SEED.detail_days, "dry": SEED.expiry_dry_run})


def author_out(db: Session, kind: str | None, user_id: uuid.UUID | None, agent_id: uuid.UUID | None) -> dict[str, Any] | None:
    """Who wrote a row: kind, the user id or null, the agent id or null and the name; null for the seed and for a person who
    was removed (the kind stays on the row, the id is gone)."""
    if kind is None:
        return None
    who = actors.out(db, kind, user_id, agent_id)
    name = None
    if who is not None:
        name = (who["user"] or {}).get("name") if who["kind"] == "human" else (who["agent"] or {}).get("name")
    return {"kind": kind, "user_id": str(user_id) if user_id else None, "agent_id": str(agent_id) if agent_id else None,
            "name": name}


def _version_conflict(message: str, **details: Any) -> AppError:
    return AppError(409, "version_conflict", message, details)


# ----------------------------------------------------------------------------------------------------------- settings

def settings_out(db: Session, view: EvalSettingsView) -> dict[str, Any]:
    """The settings as ``GET /admin/evaluation/settings`` returns them (``worker`` is added by the route)."""
    return {
        "version": view.version, "mode": view.mode, "parallel_limit": view.parallel_limit,
        "reviewers_per_result": view.reviewers_per_result, "max_wait_redo_s": view.max_wait_redo_s,
        "max_wait_review_s": view.max_wait_review_s, "detail_days": view.detail_days, "expiry_dry_run": view.expiry_dry_run,
        "author": author_out(db, view.author_kind, view.author_user_id, view.author_agent_id),
        "created_at": view.created_at.isoformat() if view.created_at else None,
        "inactive": list(INACTIVE),
    }


def write(db: Session, actor: User, *, expected_version: int, mode: str, parallel_limit: int, reviewers_per_result: int,
          max_wait_redo_s: int, max_wait_review_s: int, detail_days: int,
          expiry_dry_run: bool | None = None) -> EvalSettingsView:
    """Insert version n + 1 when ``expected_version`` is the newest version n; else 409 ``version_conflict`` and nothing is
    written. ``expiry_dry_run`` is written when given, else copied from n (scoring E6). A write that repeats the current
    values still adds a version: an explicit save is history. When the mode written is ``primary_and_fallback`` the
    queued redo jobs end ``not_run`` / ``settings_off`` in this transaction (review, fixed-case, reviewer-test and running
    jobs are untouched; lowering the limit, to 0 included, touches no job)."""
    _routing_lock(db)
    ensure_seed(db)
    db.flush()
    newest = _newest(db)
    assert newest is not None  # ensure_seed ran under the lock
    if expected_version != newest.version:
        raise _version_conflict("the evaluation settings changed; reload them", current_version=newest.version)
    before = _view(newest)
    ref = actors.of_user(actor)
    row = EvalSettings(
        id=uuid.uuid4(), version=newest.version + 1, mode=mode, parallel_limit=parallel_limit,
        reviewers_per_result=reviewers_per_result, max_wait_redo_s=max_wait_redo_s, max_wait_review_s=max_wait_review_s,
        detail_days=detail_days, expiry_dry_run=newest.expiry_dry_run if expiry_dry_run is None else expiry_dry_run)
    actors.assign(row, "author", ref)
    db.add(row)
    db.flush()
    cancelled = 0
    if mode == "primary_and_fallback":
        from . import queue  # the queue imports this module

        cancelled = queue.end_queued_redo(db, "settings_off")
    after = _view(row)
    audit(db, action="evaluation.settings.update", subject_type="eval_settings", subject_id=row.id, user_id=actor.id,
          data={"version": row.version, "before": before.values(), "after": after.values(), "cancelled": cancelled})
    db.flush()
    db.refresh(row)
    return _view(row)


def write_dry_run(db: Session, actor: User, *, expected_version: int, expiry_dry_run: bool) -> EvalSettingsView:
    """The expiry switch (``PUT /admin/evaluation/expiry``, scoring E6 P4): :func:`write` with every other value copied from
    the newest version, read under the routing lock :func:`write` takes again (409 ``version_conflict`` as there)."""
    _routing_lock(db)
    ensure_seed(db)
    db.flush()
    newest = _newest(db)
    assert newest is not None  # ensure_seed ran under the lock
    v = _view(newest)
    return write(db, actor, expected_version=expected_version, mode=v.mode, parallel_limit=v.parallel_limit,
                 reviewers_per_result=v.reviewers_per_result, max_wait_redo_s=v.max_wait_redo_s,
                 max_wait_review_s=v.max_wait_review_s, detail_days=v.detail_days, expiry_dry_run=expiry_dry_run)


# ----------------------------------------------------------------------------------------------------- kind lists

def lock_kind(db: Session, kind: str) -> EvalKind:
    """The kind's row, created with its defaults when missing (a database reset or truncation), locked ``FOR UPDATE``. Used by
    the list write and the window write below, and by a reset of the kind's scores (``scoreboard``)."""
    if kind not in kind_table.KINDS:
        raise not_found("evaluation kind")
    db.execute(text("INSERT INTO eval_kinds (kind) VALUES (:kind) ON CONFLICT (kind) DO NOTHING"), {"kind": kind})
    row = db.scalar(select(EvalKind).where(EvalKind.kind == kind).with_for_update().execution_options(populate_existing=True))
    assert row is not None
    return row


def _readiness(config: Any, slots: tuple[str, ...]) -> tuple[dict[str, bool], bool]:
    """Per slot of the kind: is the configuration usable (``registry.config_status``, no probe is run); and whether its last
    detection ran on the simulated provider. ``config`` is ``services.ai.to_config(row)``."""
    from ..ai import registry

    ready = {slot: registry.config_status(config, purpose=slot).ready for slot in slots}
    simulated = bool(isinstance(config.probe, dict) and config.probe.get("simulated"))
    return ready, simulated


def _model_out(row: ModelConfigRow, config: Any, entry: EvalKindModel | None, slots: tuple[str, ...]) -> dict[str, Any]:
    ready, simulated = _readiness(config, slots)
    return {"config_id": str(row.id), "label": row.label, "provider": row.provider, "model_id": row.model_id,
            "takes_part": bool(entry and entry.takes_part),
            "priority_position": entry.priority_position if entry is not None else None,
            "enabled": row.enabled, "simulated": simulated, "ready": ready}


def kinds_out(db: Session) -> list[dict[str, Any]]:
    """The ten kinds, in the order of ``kinds.KINDS``: their roles and slots, window, minimum, version and every model
    configuration with whether it takes part. Defaults stand in for a kind row that is missing. Writes nothing; no probe runs."""
    rows = {k.kind: k for k in db.scalars(select(EvalKind))}
    entries: dict[str, dict[uuid.UUID, EvalKindModel]] = {}
    for e in db.scalars(select(EvalKindModel)):
        entries.setdefault(e.kind, {})[e.model_config_id] = e
    from ..services import ai as ai_svc

    configs = [(c, ai_svc.to_config(c)) for c in db.scalars(select(ModelConfigRow).order_by(ModelConfigRow.label, ModelConfigRow.id))]
    out = []
    for kind in kind_table.KINDS:
        row = rows.get(kind)
        slots = kind_table.SLOTS_OF_KIND[kind]
        out.append({
            "kind": kind, "roles": list(kind_table.ROLES_OF_KIND[kind]), "slots": list(slots),
            "window_s": row.window_s if row else 2592000, "min_results": row.min_results if row else 20,
            "version": row.version if row else 1,
            "models": [_model_out(c, cfg, entries.get(kind, {}).get(c.id), slots) for c, cfg in configs],
        })
    return out


def kind_out(db: Session, kind: str) -> dict[str, Any]:
    return next(k for k in kinds_out(db) if k["kind"] == kind)


def write_kind_models(db: Session, actor: User, kind: str, *, expected_version: int,
                      models: list[dict[str, Any]]) -> dict[str, Any]:
    """Replace the kind's list with ``models`` (``[{config_id, takes_part}]``, the whole desired list). 404 for an unknown kind
    or configuration, 409 ``version_conflict`` for a stale ``expected_version`` (nothing is written). The kind's version
    goes up by one on every write. Configurations that stop taking part end their queued jobs of this kind ``not_run`` /
    ``model_removed`` in this transaction. A simulated or disabled configuration may be listed (preparing ahead is allowed):
    a job naming it ends ``not_run`` / ``model_unavailable`` at claim."""
    if kind not in kind_table.KINDS:
        raise not_found("evaluation kind")
    _routing_lock(db)
    row = lock_kind(db, kind)
    if expected_version != row.version:
        raise _version_conflict("the model list of this kind changed; reload it", current_version=row.version)
    wanted: dict[uuid.UUID, bool] = {}
    for item in models:
        config_id = item["config_id"]
        if config_id in wanted:
            raise AppError(422, "duplicate_model_config", "a model configuration is named twice", {"config_id": str(config_id)})
        wanted[config_id] = bool(item["takes_part"])
    if wanted:
        known = set(db.scalars(select(ModelConfigRow.id).where(ModelConfigRow.id.in_(list(wanted)))))
        missing = sorted(str(c) for c in set(wanted) - known)
        if missing:
            raise AppError(404, "model_config_not_found", "a model configuration does not exist", {"config_ids": missing})
    existing = {e.model_config_id: e for e in db.scalars(
        select(EvalKindModel).where(EvalKindModel.kind == kind).with_for_update().execution_options(populate_existing=True))}
    before = sorted(str(c) for c, e in existing.items() if e.takes_part)
    ref = actors.of_user(actor)
    removed: list[uuid.UUID] = []
    for config_id, entry in existing.items():
        takes_part = wanted.get(config_id, False)
        if entry.takes_part and not takes_part:
            removed.append(config_id)
        if entry.takes_part != takes_part:
            entry.takes_part = takes_part
            actors.assign(entry, "author", ref)
    for config_id, takes_part in wanted.items():
        if config_id not in existing and takes_part:
            entry = EvalKindModel(id=uuid.uuid4(), kind=kind, model_config_id=config_id, takes_part=True)
            actors.assign(entry, "author", ref)
            db.add(entry)
    row.version += 1
    actors.assign(row, "author", ref)
    db.flush()
    after = sorted(str(c) for c in db.scalars(
        select(EvalKindModel.model_config_id).where(EvalKindModel.kind == kind, EvalKindModel.takes_part.is_(True))))
    cancelled = 0
    if removed:
        from . import queue  # the queue imports this module

        cancelled = queue.end_queued_for_model(db, kind, removed, "model_removed")
    audit(db, action="evaluation.kind_models.update", subject_type="eval_kind", subject_id=kind, user_id=actor.id,
          data={"kind": kind, "version": row.version, "before": before, "after": after, "cancelled": cancelled})
    db.flush()
    return kind_out(db, kind)


def write_kind_window(db: Session, actor: User, kind: str, *, expected_version: int, window_s: int | None = None,
                      min_results: int | None = None) -> dict[str, Any]:
    """Set the kind's scoring window (3600-2592000 s) and / or its minimum number of judged results (1-1000) for the
    scoreboard (scoring E4, AC30). Order as :func:`write_kind_models`: unknown kind 404, routing lock, ``lock_kind``,
    ``expected_version`` (409 ``version_conflict``, nothing written), then the values, ``version + 1`` and one audit row
    ``evaluation.kind_window.update`` (numbers only). A value out of range is 422 ``window_out_of_range`` (the route's
    model refuses it first); naming neither is 422 ``nothing_to_change``. Scores are read with the new values at once;
    no event changes."""
    if kind not in kind_table.KINDS:
        raise not_found("evaluation kind")
    if window_s is None and min_results is None:
        raise AppError(422, "nothing_to_change", "name window_s or min_results")
    if (window_s is not None and not WINDOW_RANGE[0] <= window_s <= WINDOW_RANGE[1]) or (
            min_results is not None and not MIN_RESULTS_RANGE[0] <= min_results <= MIN_RESULTS_RANGE[1]):
        raise AppError(422, "window_out_of_range", "the window is 1 hour to 30 days and the minimum 1 to 1000",
                       {"window_s": list(WINDOW_RANGE), "min_results": list(MIN_RESULTS_RANGE)})
    _routing_lock(db)
    row = lock_kind(db, kind)
    if expected_version != row.version:
        raise _version_conflict("the window of this kind changed; reload it", current_version=row.version)
    before = {"window_s": row.window_s, "min_results": row.min_results}
    if window_s is not None:
        row.window_s = window_s
    if min_results is not None:
        row.min_results = min_results
    row.version += 1
    actors.assign(row, "author", actors.of_user(actor))
    db.flush()
    audit(db, action="evaluation.kind_window.update", subject_type="eval_kind", subject_id=kind, user_id=actor.id,
          data={"kind": kind, "version": row.version, "before": before,
                "after": {"window_s": row.window_s, "min_results": row.min_results}})
    db.flush()
    return kind_out(db, kind)


# -------------------------------------------------------------------------------------------------------------- prices

def _newest_prices(db: Session) -> dict[uuid.UUID, EvalPrice]:
    """The newest price row of every configuration that has one."""
    out: dict[uuid.UUID, EvalPrice] = {}
    for p in db.scalars(select(EvalPrice).order_by(EvalPrice.created_at.desc(), EvalPrice.id.desc())):
        out.setdefault(p.model_config_id, p)
    return out


def _price_out(config: ModelConfigRow, price: EvalPrice | None) -> dict[str, Any]:
    return {"config_id": str(config.id), "label": config.label, "model_id": config.model_id,
            "price_id": str(price.id) if price else None,
            "in_fen_per_mtok": price.in_fen_per_mtok if price else None,
            "out_fen_per_mtok": price.out_fen_per_mtok if price else None,
            "created_at": price.created_at.isoformat() if price else None}


def prices_out(db: Session) -> list[dict[str, Any]]:
    """Every model configuration with its newest price (fen per million tokens; null = unknown, never 0)."""
    newest = _newest_prices(db)
    return [_price_out(c, newest.get(c.id)) for c in db.scalars(select(ModelConfigRow).order_by(ModelConfigRow.label, ModelConfigRow.id))]


def write_price(db: Session, actor: User, config_id: uuid.UUID, *, expected_price_id: uuid.UUID | None,
                in_fen_per_mtok: int | None, out_fen_per_mtok: int | None) -> dict[str, Any]:
    """Append a price row. ``expected_price_id`` is the id of the newest row the caller saw (None: it saw none); another
    newest row is 409 ``version_conflict`` and nothing is written. 404 for an unknown configuration."""
    _routing_lock(db)
    config = db.get(ModelConfigRow, config_id)
    if config is None:
        raise not_found("model config")
    newest = db.scalar(select(EvalPrice).where(EvalPrice.model_config_id == config_id)
                       .order_by(EvalPrice.created_at.desc(), EvalPrice.id.desc()).limit(1))
    if (newest.id if newest is not None else None) != expected_price_id:
        raise _version_conflict("the price of this model changed; reload it",
                                current_price_id=str(newest.id) if newest is not None else None)
    ref = actors.of_user(actor)
    price = EvalPrice(id=uuid.uuid4(), model_config_id=config_id, in_fen_per_mtok=in_fen_per_mtok,
                      out_fen_per_mtok=out_fen_per_mtok,
                      created_at=func.clock_timestamp())  # the statement's time: two writes of one transaction still order
    actors.assign(price, "author", ref)
    db.add(price)
    db.flush()
    db.refresh(price)
    audit(db, action="evaluation.price.update", subject_type="eval_price", subject_id=price.id, user_id=actor.id,
          data={"config_id": str(config_id), "before": {"in_fen_per_mtok": newest.in_fen_per_mtok if newest else None,
                                                         "out_fen_per_mtok": newest.out_fen_per_mtok if newest else None},
                "after": {"in_fen_per_mtok": in_fen_per_mtok, "out_fen_per_mtok": out_fen_per_mtok}})
    db.flush()
    return _price_out(config, price)
