"""Routing R4: the hourly proposal check (task ``11-18-routing-proposals``, ``design.md`` §6.1, §6.2, §6.4; AC27, AC28).

:func:`register` (called by ``evaluation.executors.load``) adds the sweep ``routing_proposals`` to the evaluation pool:
dedicated and fallback roles, every :data:`CHECK_EVERY_S`, flag ``evaluation`` on only. :func:`check` is one pass:

1. Flags ``routing`` and ``evaluation`` both on, else ``off`` (no statement).
2. One transaction (``statement_timeout`` 60 s, ``lock_timeout`` 2 s); ``pg_try_advisory_xact_lock(ROUTING_PROPOSALS_LOCK)``
   else ``locked``.
3. The newest settings' ``proposals_enabled`` false, or no settings, → ``disabled``.
4. Unless ``force``, a ``routing_proposal_checks`` row started within :data:`DUE_AFTER_S` → ``not_due``.
5. **Compute** (reads only, no routing lock): per routed kind first the facts a ``ROUTING_LOCK`` writer moves (list
   version, newest reset, ``eval_kinds.version``; the configurations' versions and the settings version once per pass),
   then the list, the open proposal and the four rankings (``scoreboard.rankings``, the board's own; a policy with no fixed
   source and a kind outside ``LIVE_KINDS`` skip that ranking: ``not_ranked``, no events read), the rule
   (``routing_proposal_rule.decide``) and, for an open proposal, the rankings part again: ``withdrawn``
   (``list_changed``) when the list version changed, ``superseded`` (the code) when the rankings part no longer names
   its type and model, else kept open (also when its model is not ready now).
6. **Write**: ``pg_advisory_xact_lock(ROUTING_LOCK)`` (``busy`` when ``lock_timeout`` ends the wait: nothing is written,
   the next tick retries), then per kind the re-read of every fact step 5 read first plus the open proposal ``FOR UPDATE``
   (``populate_existing``) and F's and M's ``config_version``, and before an insert the proposed model's readiness (a
   configuration write that bumps no version, such as ``enabled``, moves only it); a kind where any moved is skipped
   (``moved``). Then the
   close, the insert (``ON CONFLICT (kind) WHERE status = 'open' DO NOTHING``) and one ``routing_proposal_checks`` row.

Step 5 (design §6.3; AC32, AC33) adds what the rule reads of the answered proposals: the ``quiet_until`` of the kind's
newest approval (:func:`quiet_until` sets it on an answer: the settings' ``quiet_period_s``, else the kind's window), the
newest decline per proposed model with the live pair counts its evidence froze (the hold ends at its ``quiet_until`` or
with new evidence), and the return context: the newest approval when it is a ``change`` whose model is still first and
whose former first is still listed (S11), judged over ``scoreboard.rankings(after = its answer time)``.

Step 6 (design §7, §9; AC30, AC31): :func:`approve` and :func:`decline` (the 409s in their order; only the supersede is
committed before its 409, :class:`ProposalRefused` ``commit``) and the administrators' replies :func:`proposals_out`,
:func:`proposal_view` (with ``now``; step 11, F5: its outcome is the newest check row's, never a rankings read).

The check writes proposal and check rows only: never a list version, settings, an audit row (AC30's "never a list
version"). Logs on ``partroute.routing`` hold the state, counts and duration only.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..db import session_scope
from ..errors import AppError, not_found
from ..evaluation import live_scores, scoreboard
from ..evaluation import settings as eval_settings
from ..evaluation.locks import ROUTING_LOCK, ROUTING_PROPOSALS_LOCK
from ..models import (EXECUTION_POLICIES, ROUTING_KINDS, ROUTING_PROPOSAL_STATUSES, EvalKind, EvalRun, ModelConfigRow,
                      RoutingListVersion, RoutingProposal, RoutingProposalCheck, RoutingSettings, ScoreEvent, User)
from . import actors, feature_flags, routing_lists
from . import routing_proposal_rule as rule
from .audit import audit

log = logging.getLogger("partroute.routing")

SWEEP = "routing_proposals"
#: How often a pool's sweeps thread asks whether a check is due.
CHECK_EVERY_S = 600.0
#: A pass runs only when the newest check row is at least this old (an hour less half a tick, as the score export).
DUE_AFTER_S = 3600 - int(CHECK_EVERY_S) // 2
#: The states of a pass; ``checked`` is the only one that writes (a check row, maybe proposals).
STATES = ("off", "locked", "disabled", "not_due", "busy", "checked")
MOVED = "moved"
_LOCK_NOT_AVAILABLE = "55P03"


@dataclass(frozen=True)
class CheckPass:
    state: str
    recorded: int = 0
    closed: int = 0
    check_id: str | None = None


class _Busy(Exception):
    """The routing lock was not granted within ``lock_timeout``."""


# --- the sweep ------------------------------------------------------------------------------------------------------------

def register() -> None:
    """Register the sweep once per process (``executors.load`` may run again: a test that replaced the registry)."""
    from ..evaluation import pool

    if SWEEP not in pool._SWEEPS:
        pool.register_sweep(SWEEP, sweep, every_s=CHECK_EVERY_S)


def sweep() -> None:
    """The registered sweep: one pass when due. A failure reaches ``pool.run_sweeps_once``, which logs a database error by
    its class and SQLSTATE only."""
    check()


# --- facts ----------------------------------------------------------------------------------------------------------------

def _moving(db: Session, kind: str) -> tuple[int, str | None, int | None]:
    """The kind's facts another writer moves under ``ROUTING_LOCK``: its newest list version, newest reset id and
    ``eval_kinds.version`` (None: no row). Column reads, never the identity map."""
    list_version = db.scalar(select(func.max(RoutingListVersion.version)).where(RoutingListVersion.kind == kind)) or 0
    reset = db.scalar(select(ScoreEvent.id).where(ScoreEvent.event_type == "reset", ScoreEvent.kind == kind)
                      .order_by(ScoreEvent.occurred_at.desc(), ScoreEvent.idempotency_key.desc(), ScoreEvent.id.desc())
                      .limit(1))
    kind_version = db.scalar(select(EvalKind.version).where(EvalKind.kind == kind))
    return int(list_version), str(reset) if reset is not None else None, kind_version


def _versions(db: Session, ids: Any = None) -> dict[str, int]:
    """Configuration id -> current ``config_version`` (all, or ``ids``); a configuration that is gone is missing."""
    query = select(ModelConfigRow.id, ModelConfigRow.config_version)
    if ids is not None:
        query = query.where(ModelConfigRow.id.in_([uuid.UUID(str(i)) for i in ids]))
    return {str(cid): int(version) for cid, version in db.execute(query)}


def _settings_version(db: Session) -> int:
    return int(db.scalar(select(func.max(RoutingSettings.version))) or 0)


def _open(db: Session, kind: str, *, lock: bool = False) -> RoutingProposal | None:
    query = select(RoutingProposal).where(RoutingProposal.kind == kind, RoutingProposal.status == "open")
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalars(query).first()


def _not_ranked(min_live: int) -> dict[str, Any]:
    return {"period": None, "reset": None, "fixed": {"source": False, "state": rule.NOT_RANKED, "min_cases": rule.MIN_CASES},
            "live": {"source": False, "state": rule.NOT_RANKED, "min_results": min_live}}


def _ranked(db: Session, kind: str, policy: str, now: datetime, min_live: int, *,
            after: datetime | None = None) -> dict[str, Any]:
    """``scoreboard.rankings`` of one kind and policy, without reading events where nothing can rank (plan review S10):
    a kind outside ``LIVE_KINDS`` gets the Fixed half alone (``scoreboard.fixed_rankings``), and none when the policy has
    no case family and no loaded run (``fixed_object``'s own source rule)."""
    if kind in scoreboard.LIVE_KINDS:
        return scoreboard.rankings(db, kind, policy, now=now, after=after)
    runs = exists().where(EvalRun.kind == kind, EvalRun.execution_policy == policy, EvalRun.removed_at.is_(None))
    if not scoreboard.fixed_families(kind, policy) and not db.scalar(select(runs)):
        return _not_ranked(min_live)
    return {**_not_ranked(min_live), **scoreboard.fixed_rankings(db, kind, policy, now=now, after=after)}


def _normalized(ranked: Mapping[str, Mapping[str, Any]], current: Mapping[str, int]) -> list[rule.Ranking]:
    return ([rule.normalize_fixed(ranked[p]["fixed"], p) for p in EXECUTION_POLICIES]
            + [rule.normalize_live(ranked[p]["live"], p, current) for p in EXECUTION_POLICIES])


def _when(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


# --- the answers (design §6.3) --------------------------------------------------------------------------------------------

def quiet_until(db: Session, kind: str, at: datetime) -> datetime:
    """The end of the quiet period (approval) or of the hold (decline) answered at ``at``: the newest settings'
    ``quiet_period_s``, else the kind's window (``eval_kinds.window_s``; 30 days without a row)."""
    settings = routing_lists.newest_settings(db)
    if settings is not None and settings.quiet_period_s is not None:
        seconds = int(settings.quiet_period_s)
    else:
        seconds = scoreboard.window_s(db, kind)
    return at + timedelta(seconds=seconds)


def _live_pairs(evidence: Any, proposed: str, first: str) -> dict[str, int]:
    """Per policy, the live (proposed, first) pair count a declined proposal's evidence froze (Q11; 0 without one)."""
    out: dict[str, int] = {}
    rankings = (evidence or {}).get("rankings") or {}
    for policy in EXECUTION_POLICIES:
        summary = rankings.get(f"{rule.LIVE}/{policy}") or {}
        config = {str(i.get("identity")): str(i.get("config_id")) for i in summary.get("identities") or []}
        counts = [int(p.get("count") or 0) for p in summary.get("pairs") or []
                  if config.get(str(p.get("a"))) == proposed and config.get(str(p.get("b"))) == first]
        out[policy] = max(counts, default=0)
    return out


@dataclass(frozen=True)
class _Answers:
    """What the rule reads of a kind's answered proposals: the newest approval's ``quiet_until``, the newest decline per
    proposed model, and the newest approval itself when it is a ``change`` (the return context's candidate; a ``return``
    approved since ends it, Q10)."""

    quiet_until: datetime | None = None
    declined: Mapping[str, rule.Declined] = field(default_factory=dict)
    approval: rule.Approval | None = None


def _answers(db: Session, kind: str) -> _Answers:
    """Column reads (never the identity map): one for the newest approval, one ``DISTINCT ON`` for the declines."""
    P = RoutingProposal
    approved = db.execute(select(P.id, P.type, P.current_config_id, P.proposed_config_id, P.answered_at, P.quiet_until)
                          .where(P.kind == kind, P.status == "approved")
                          .order_by(P.answered_at.desc(), P.id.desc()).limit(1)).first()
    declined: dict[str, rule.Declined] = {}
    rows = db.execute(select(P.proposed_config_id, P.current_config_id, P.answered_at, P.quiet_until, P.evidence)
                      .where(P.kind == kind, P.status == "declined", P.proposed_config_id.is_not(None))
                      .distinct(P.proposed_config_id)
                      .order_by(P.proposed_config_id, P.answered_at.desc(), P.id.desc()))
    for r in rows:
        proposed = str(r.proposed_config_id)
        declined[proposed] = rule.Declined(answered_at=r.answered_at, quiet_until=r.quiet_until,
                                           live_pairs=_live_pairs(r.evidence, proposed, str(r.current_config_id)))
    approval = None
    if (approved is not None and approved.type == rule.CHANGE and approved.current_config_id is not None
            and approved.proposed_config_id is not None):
        approval = rule.Approval(proposal_id=str(approved.id), first=str(approved.current_config_id),
                                 proposed=str(approved.proposed_config_id), answered_at=approved.answered_at)
    return _Answers(quiet_until=approved.quiet_until if approved is not None else None, declined=declined,
                    approval=approval)


# --- one kind -------------------------------------------------------------------------------------------------------------

@dataclass
class _Pass:
    """What compute read once per pass."""

    now: datetime
    settings_version: int
    current: dict[str, int]
    models: dict[str, dict[str, Any]]
    checks: routing_lists.EntryChecks


@dataclass
class _Plan:
    """One kind's compute result: what it saw, the codes, what to close and what to insert."""

    kind: str
    seen: tuple[int, str | None, int | None]
    open_id: uuid.UUID | None
    configs: dict[str, int | None]
    outcome: dict[str, Any]
    close: tuple[str, str] | None = None
    insert: dict[str, Any] | None = None
    closed: list[dict[str, Any]] = field(default_factory=list)


def _compute(db: Session, kind: str, p: _Pass) -> _Plan:
    seen = _moving(db, kind)  # first: anything that moves after this read is found by the write phase
    row = routing_lists.newest_list(db, kind)
    list_version = row.version if row is not None else 0
    entries = [str(e.get("config_id")) for e in (row.entries if row is not None else []) if e.get("config_id")]
    kind_row = db.execute(select(EvalKind.min_results).where(EvalKind.kind == kind)).first()
    min_live = int(kind_row.min_results) if kind_row is not None else live_scores.MIN_RESULTS
    open_row = _open(db, kind)
    answers = _answers(db, kind)
    ranked = {policy: _ranked(db, kind, policy, p.now, min_live) for policy in EXECUTION_POLICIES}
    rankings = _normalized(ranked, p.current)
    after_ranked: dict[datetime, dict[str, Any]] = {}

    def ranked_after(after: datetime | None) -> dict[str, Any]:
        """The rankings over results produced and runs finished after ``after`` (a return), read once per time."""
        if after is None:
            return ranked
        if after not in after_ranked:
            after_ranked[after] = {policy: _ranked(db, kind, policy, p.now, min_live, after=after)
                                   for policy in EXECUTION_POLICIES}
        return after_ranked[after]

    close, kept = None, None
    if open_row is not None:
        proposed = str(open_row.proposed_config_id) if open_row.proposed_config_id else ""
        if open_row.list_version != list_version:
            close = ("withdrawn", "list_changed")
        else:
            part = rankings
            if open_row.type == rule.RETURN:  # a return is judged over the results after its approval
                part = _normalized(ranked_after(_when((open_row.evidence or {}).get("after"))), p.current)
            code, deciding = rule.rankings_part(part, entries[0] if entries else "", min_live, target=proposed)
            if deciding is None:
                close = ("superseded", str(code))
            else:
                kept = rule.OpenProposal(id=str(open_row.id), type=open_row.type, proposed=proposed)
    usable = {cid: p.checks.check(cid, kind).usable for cid in entries}
    facts = rule.Facts(kind=kind, list_version=list_version, entries=entries, current_versions=p.current, usable=usable,
                       rankings=rankings, now=p.now, min_live=min_live, open=kept, quiet_until=answers.quiet_until,
                       declined=answers.declined, approval=answers.approval)
    approval = rule.return_context(facts)  # the rule's own list part (S11), before a ranking after the approval is read
    if approval is not None:
        approval = replace(approval, rankings=_normalized(ranked_after(approval.answered_at), p.current))
    facts = replace(facts, approval=approval)
    decision = rule.decide(facts)
    outcome = {"change": decision.outcome, "return": decision.return_outcome,
               "states": {r.key: r.state for r in rankings}, "proposal_id": None, "closed": []}
    ids = {entries[0]} if entries else set()
    if open_row is not None and open_row.proposed_config_id is not None:
        ids.add(str(open_row.proposed_config_id))
    insert = None
    if decision.proposal is not None:
        prop = decision.proposal
        ids |= {prop.first, prop.proposed}
        after = approval.answered_at if prop.type == rule.RETURN and approval is not None else None
        ev = rule.evidence(kind, prop, list_version, ranked_after(after), models=p.models, computed_at=p.now, after=after)
        insert = {"id": uuid.uuid4(), "kind": kind, "type": prop.type, "policy": prop.policy, "source": prop.source,
                  "current_config_id": uuid.UUID(prop.first), "current_config_version": prop.first_version,
                  "current_model": dict(p.models.get(prop.first) or {}),
                  "proposed_config_id": uuid.UUID(prop.proposed), "proposed_config_version": prop.proposed_version,
                  "proposed_model": dict(p.models.get(prop.proposed) or {}), "list_version": list_version,
                  "evidence": ev, "evidence_hash": rule.evidence_hash(ev), "status": "open", "created_at": p.now}
    return _Plan(kind=kind, seen=seen, open_id=open_row.id if open_row is not None else None,
                 configs={cid: p.current.get(cid) for cid in ids}, outcome=outcome, close=close, insert=insert)


def _between_phases() -> None:
    """Called between compute and write (tests commit a concurrent write here)."""


def _ready_now(db: Session, kind: str, config_id: Any) -> bool:
    """Whether the configuration a plan would propose may serve the kind now, its row read again (rule 4, AC27): a
    configuration write that bumps no version (``enabled``, a test result) moves its readiness only."""
    row = db.scalars(select(ModelConfigRow).where(ModelConfigRow.id == config_id)
                     .execution_options(populate_existing=True)).first()
    return routing_lists.check_entry(db, row, kind, config_id=config_id).usable


def _write(db: Session, plan: _Plan, now: datetime, settings_moved: bool) -> tuple[int, int]:
    """Close, then insert, for one kind, unless a fact moved since compute (``moved``; for an insert also the proposed
    model's readiness). ``(recorded, closed)``."""
    open_row = _open(db, plan.kind, lock=True)
    current = _versions(db, plan.configs) if plan.configs else {}
    if (settings_moved or _moving(db, plan.kind) != plan.seen
            or (open_row.id if open_row is not None else None) != plan.open_id
            or {cid: current.get(cid) for cid in plan.configs} != plan.configs
            or (plan.insert is not None and not _ready_now(db, plan.kind, plan.insert["proposed_config_id"]))):
        plan.outcome.update(change=MOVED, **({"return": MOVED} if plan.outcome["return"] is not None else {}),
                            proposal_id=str(open_row.id) if open_row is not None else None)
        return 0, 0
    closed = 0
    if plan.close is not None and open_row is not None:
        open_row.status, open_row.closed_reason = plan.close
        open_row.closed_at = now
        plan.outcome["closed"].append({"id": str(open_row.id), "status": open_row.status,
                                       "reason": open_row.closed_reason})
        db.flush()
        closed, open_row = 1, None
    recorded = 0
    if plan.insert is not None:
        new = db.execute(pg_insert(RoutingProposal).values(**plan.insert).on_conflict_do_nothing(
            index_elements=["kind"], index_where=text("status = 'open'")).returning(RoutingProposal.id)).scalar_one_or_none()
        if new is not None:
            recorded, plan.outcome["proposal_id"] = 1, str(new)
        else:  # another open proposal holds the kind (the unique index; not reachable under the two locks)
            plan.outcome["change"] = "open_exists"
    if plan.outcome["proposal_id"] is None and open_row is not None:
        plan.outcome["proposal_id"] = str(open_row.id)
    return recorded, closed


# --- the pass -------------------------------------------------------------------------------------------------------------

def _due(db: Session, now: datetime) -> bool:
    recent = RoutingProposalCheck.started_at > now - timedelta(seconds=DUE_AFTER_S)
    return not db.scalar(select(exists().where(recent)))


def _routing_lock(db: Session) -> None:
    try:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ROUTING_LOCK})
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
            raise _Busy() from None
        raise


def check(*, now: datetime | None = None, force: bool = False) -> CheckPass:
    """One pass (module docstring). ``now`` replaces the database clock (tests: the window's end, the check row's
    ``started_at``, a proposal's ``created_at``); ``force`` skips the due check, never the lock or the switches."""
    if not (feature_flags.enabled("routing") and feature_flags.enabled("evaluation")):
        return CheckPass("off")
    started = time.monotonic()
    try:
        with session_scope() as db:
            db.execute(text("SET LOCAL statement_timeout = '60s'"))
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            if not db.scalar(select(func.pg_try_advisory_xact_lock(ROUTING_PROPOSALS_LOCK))):
                return CheckPass("locked")
            settings = routing_lists.newest_settings(db)
            if settings is None or not settings.proposals_enabled:
                return CheckPass("disabled")
            now = now if now is not None else db.scalar(select(func.now()))
            if not force and not _due(db, now):
                return CheckPass("not_due")
            configs = db.execute(select(ModelConfigRow.id, ModelConfigRow.config_version, ModelConfigRow.label,
                                        ModelConfigRow.provider, ModelConfigRow.model_id)).all()
            p = _Pass(now=now, settings_version=settings.version,
                      current={str(c.id): int(c.config_version) for c in configs},
                      models={str(c.id): {"label": c.label, "provider": c.provider, "model_id": c.model_id}
                              for c in configs},
                      checks=routing_lists.EntryChecks(db))
            plans = [_compute(db, kind, p) for kind in ROUTING_KINDS]
            _between_phases()
            _routing_lock(db)
            settings_moved = _settings_version(db) != p.settings_version
            recorded = closed = 0
            for plan in plans:
                r, c = _write(db, plan, now, settings_moved)
                recorded, closed = recorded + r, closed + c
            duration_ms = int((time.monotonic() - started) * 1000)
            row = RoutingProposalCheck(id=uuid.uuid4(), started_at=now, finished_at=now + timedelta(milliseconds=duration_ms),
                                       duration_ms=duration_ms, recorded=recorded, closed=closed,
                                       outcomes={plan.kind: plan.outcome for plan in plans})
            db.add(row)
            db.flush()
            out = CheckPass("checked", recorded, closed, str(row.id))
    except _Busy:
        out = CheckPass("busy")
    log.info("routing proposals: %s, %d recorded, %d closed, %d ms", out.state, out.recorded, out.closed,
             int((time.monotonic() - started) * 1000))
    return out


# --- approve and decline (design §7; AC30, AC31) ----------------------------------------------------------------------------
#
# Under ``routing_admin`` (401 / 403, then the flag ``routing``). Both take the routing lock and read the proposal only then,
# ``FOR UPDATE`` with ``populate_existing`` (plan review S4: a row this session loaded earlier keeps a stale ``open`` and
# would let a second approve write a second version); approve also locks the kind's ``eval_kinds`` row as a list write
# does, between the lock and the proposal (the kind is read as a column first). Nothing here commits: the route does, and
# for :class:`ProposalRefused` with ``commit`` (the supersede) it commits before the 409 leaves it.

APPROVE, DECLINE, SUPERSEDE = "routing.proposal.approve", "routing.proposal.decline", "routing.proposal.supersede"
#: The list version's source per proposal type.
LIST_SOURCE = {rule.CHANGE: "approval", rule.RETURN: "return"}
#: ``GET proposals?status=``: open, answered (approved or declined), all.
STATUS_FILTER = {"open": ("open",), "answered": ("approved", "declined"), "all": ROUTING_PROPOSAL_STATUSES}
PAGE, PAGE_MAX = 20, 100


class ProposalRefused(AppError):
    """A 409 of an answer. ``commit``: the route commits the session before the error leaves it (only the supersede of
    approve's step 4, Q8: the to-do disappears at once); every other refusal is rolled back with the request."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None, *, commit: bool = False) -> None:
        super().__init__(409, code, message, details)
        self.commit = commit


def _pid(proposal_id: Any) -> uuid.UUID:
    try:
        return proposal_id if isinstance(proposal_id, uuid.UUID) else uuid.UUID(str(proposal_id))
    except ValueError:
        raise not_found("routing proposal") from None


def _locked(db: Session, proposal_id: Any, *, kind_lock: bool) -> RoutingProposal:
    """The routing lock, (approve) the kind's ``eval_kinds`` row, then the proposal ``FOR UPDATE``; 404 when unknown."""
    pid = _pid(proposal_id)
    routing_lists._routing_lock(db)
    kind = db.scalar(select(RoutingProposal.kind).where(RoutingProposal.id == pid))
    if kind is None:
        raise not_found("routing proposal")
    if kind_lock:
        eval_settings.lock_kind(db, kind)
    return db.scalars(select(RoutingProposal).where(RoutingProposal.id == pid).with_for_update()
                      .execution_options(populate_existing=True)).one()


def _clock(db: Session, now: datetime | None) -> datetime:
    return now if now is not None else db.scalar(select(func.now()))


def _target(row: RoutingProposal) -> str:
    """The proposed configuration's id (the evidence's copy when the row's key was set null by a delete)."""
    if row.proposed_config_id is not None:
        return str(row.proposed_config_id)
    return str(((row.evidence or {}).get("proposed") or {}).get("config_id"))


def _list_ids(version: RoutingListVersion | None) -> list[str]:
    return [str(e.get("config_id")) for e in (version.entries if version is not None else []) if e.get("config_id")]


def _recheck(db: Session, row: RoutingProposal, entries: list[str], now: datetime
             ) -> tuple[str | None, rule.Ranking | None, dict[str, Any], dict[str, int]]:
    """The rankings part again, now, for the proposal's model (a ``return`` over the results after the time its evidence
    froze): ``(code, deciding, the rankings read, current versions)``; ``deciding`` None when it no longer holds."""
    kind_row = db.execute(select(EvalKind.min_results).where(EvalKind.kind == row.kind)).first()
    min_live = int(kind_row.min_results) if kind_row is not None else live_scores.MIN_RESULTS
    after = _when((row.evidence or {}).get("after")) if row.type == rule.RETURN else None
    ranked = {policy: _ranked(db, row.kind, policy, now, min_live, after=after) for policy in EXECUTION_POLICIES}
    current = _versions(db)
    code, deciding = rule.rankings_part(_normalized(ranked, current), entries[0] if entries else "", min_live,
                                        target=_target(row))
    return code, deciding, ranked, current


def _model_rows(db: Session, ids: list[str]) -> dict[str, ModelConfigRow]:
    rows = db.scalars(select(ModelConfigRow).where(ModelConfigRow.id.in_([uuid.UUID(i) for i in ids]))) if ids else []
    return {str(r.id): r for r in rows}


def _answer(row: RoutingProposal, actor: User, status: str, reason: str, now: datetime, until: datetime) -> None:
    row.status = status
    actors.assign(row, "answered_by", actors.of_user(actor))
    row.answer_reason, row.answered_at, row.closed_at, row.quiet_until = reason, now, now, until


def approve(db: Session, actor: User, proposal_id: Any, *, expected_evidence_hash: str, expected_list_version: int,
            reason: str, now: datetime | None = None) -> dict[str, Any]:
    """Approve (design §7), in order: 409 ``feature_disabled`` while the flag ``evaluation`` is off (Q7); 404; approved
    already: the stored result (any body); another closed status: 409 ``proposal_closed``; 409 ``list_changed`` unless
    ``expected_list_version`` is the kind's newest version and the proposal's; 409 ``evidence_changed`` ``stale_page``
    for another hash; the rankings part again: no longer this type and model → ``superseded`` (one audit row) and 409
    ``evidence_changed`` with ``commit``; 409 ``model_not_ready`` when the model is not usable now or an entry's
    configuration is gone. Then one list version (the proposed model, the first, the rest in order; source ``approval``
    or ``return``, naming the proposal; one audit row, the derived ``default_for``) and the proposal ``approved`` with
    ``quiet_until``, the new version and the recheck. ``{proposal, kind}``."""
    routing_lists._require_flag()
    feature_flags.require_enabled("evaluation")
    reason = routing_lists._reason(reason)
    row = _locked(db, proposal_id, kind_lock=True)
    if row.status == "approved":  # the same answer again: the stored result, nothing written
        return {"proposal": proposal_out(db, row), "kind": routing_lists.kind_view(db, row.kind)}
    if row.status != "open":
        raise ProposalRefused("proposal_closed", "the proposal is closed", {"status": row.status})
    newest = routing_lists.newest_list(db, row.kind)
    current = newest.version if newest is not None else 0
    if expected_list_version != current or current != row.list_version:
        raise ProposalRefused("list_changed", "the list changed since the proposal", {"current_version": current})
    if expected_evidence_hash != row.evidence_hash:
        raise ProposalRefused("evidence_changed", "the page showed other evidence; reload", {"reason": "stale_page"})
    now = _clock(db, now)
    entries = _list_ids(newest)
    code, deciding, ranked, versions = _recheck(db, row, entries, now)
    if deciding is None:
        row.status, row.closed_reason, row.closed_at = "superseded", str(code), now
        audit(db, action=SUPERSEDE, subject_type="routing_proposal", subject_id=row.id, user_id=actor.id,
              data={"kind": row.kind, "type": row.type, "proposal_id": str(row.id), "reason": str(code)})
        db.flush()
        raise ProposalRefused("evidence_changed", "the rankings no longer support the proposal",
                              {"reason": str(code), "status": "superseded"}, commit=True)
    target, first = _target(row), entries[0]
    order = [target, first, *[e for e in entries if e not in (target, first)]]
    rows = _model_rows(db, order)
    frozen = {str(e.get("config_id")): e.get("label") for e in newest.entries or []}
    bad = []
    for cid in order:
        config = rows.get(cid)
        if cid == target or config is None:  # the proposed model must serve now; any other entry must exist (Q9)
            result = routing_lists.check_entry(db, config, row.kind, config_id=cid)
            if not result.usable:
                bad.append({"config_id": cid, "label": config.label if config is not None else frozen.get(cid),
                            "issue_codes": list(result.issue_codes)})
    if bad:
        raise ProposalRefused("model_not_ready", "a model cannot serve this kind now", {"entries": bad})
    view = routing_lists._append_list(db, actor, row.kind, previous=newest,
                                      entries=[routing_lists.entry_of(rows[cid]) for cid in order],
                                      source=LIST_SOURCE[row.type], undo_of=None, reason=reason, action=APPROVE,
                                      proposal_id=row.id, proposal_type=row.type)
    models = {cid: {"label": r.label, "provider": r.provider, "model_id": r.model_id} for cid, r in rows.items()}
    proposal = rule.Proposal(type=row.type, source=deciding.source, policy=deciding.policy, first=first,
                             first_version=versions[first], proposed=target, proposed_version=versions[target])
    after = (row.evidence or {}).get("after") if row.type == rule.RETURN else None
    _answer(row, actor, "approved", reason, now, quiet_until(db, row.kind, now))
    row.approved_list_version = current + 1
    row.recheck = rule.evidence(row.kind, proposal, current, ranked, models=models, computed_at=now, after=after)
    db.flush()
    return {"proposal": proposal_out(db, row), "kind": view}


def decline(db: Session, actor: User, proposal_id: Any, *, reason: str, now: datetime | None = None) -> dict[str, Any]:
    """Decline (design §7; works with the flag ``evaluation`` off): 404; declined already: the stored result; another
    closed status: 409 ``proposal_closed``; else ``declined`` with ``quiet_until`` and one audit row. No list, no
    ``default_for``. ``{proposal}``."""
    routing_lists._require_flag()
    reason = routing_lists._reason(reason)
    row = _locked(db, proposal_id, kind_lock=False)
    if row.status == "declined":
        return {"proposal": proposal_out(db, row)}
    if row.status != "open":
        raise ProposalRefused("proposal_closed", "the proposal is closed", {"status": row.status})
    now = _clock(db, now)
    _answer(row, actor, "declined", reason, now, quiet_until(db, row.kind, now))
    audit(db, action=DECLINE, subject_type="routing_proposal", subject_id=row.id, user_id=actor.id,
          data={"kind": row.kind, "type": row.type, "proposal_id": str(row.id),
                "proposed_config_id": _target(row), "quiet_until": row.quiet_until.isoformat()})
    db.flush()
    return {"proposal": proposal_out(db, row)}


# --- the replies (design §9; administrators only: they name models) --------------------------------------------------------

def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _model_out(config_id: Any, version: int, model: Mapping[str, Any] | None) -> dict[str, Any]:
    m = model or {}
    return {"config_id": str(config_id) if config_id is not None else None, "config_version": version,
            "label": m.get("label"), "provider": m.get("provider"), "model_id": m.get("model_id")}


def _last_check(db: Session, kind: str) -> tuple[datetime | None, Mapping[str, Any]]:
    """The newest check row's start and its codes for ``kind`` (one read; ``{}`` without a row or a code for the kind)."""
    row = db.execute(select(RoutingProposalCheck.started_at, RoutingProposalCheck.outcomes[kind].label("codes"))
                     .order_by(RoutingProposalCheck.started_at.desc(), RoutingProposalCheck.id.desc()).limit(1)).first()
    if row is None:
        return None, {}
    return row.started_at, row.codes if isinstance(row.codes, dict) else {}


def _now_out(db: Session, row: RoutingProposal) -> dict[str, Any]:
    """What holds now (read-only): the kind's newest list version and first model and the proposed model's readiness,
    read live; for an open proposal ``outcome`` is ``list_changed`` when the list moved since (approve's step 2), else what
    the newest check row says of it: ``proposal`` when that pass recorded or kept it (a pass that finds the rankings no
    longer hold closes it), null when it names another or skipped the kind (``moved``, G2); ``checked_at`` is that pass's
    start. No ranking is read on a page load (step 11, F5: one at 50k events took seconds); approve's step 4 reads them."""
    newest = routing_lists.newest_list(db, row.kind)
    current = newest.version if newest is not None else 0
    first = newest.entries[0] if newest is not None and newest.entries else None
    target = _target(row)
    config = _model_rows(db, [target]).get(target) if target not in ("", "None") else None
    check_ = routing_lists.check_entry(db, config, row.kind, config_id=target)
    outcome = checked_at = None
    if row.status == "open":
        if current != row.list_version:
            outcome = "list_changed"
        else:
            at, codes = _last_check(db, row.kind)
            checked_at = _iso(at)
            outcome = rule.PROPOSAL if codes.get("proposal_id") == str(row.id) and codes.get("change") != MOVED else None
    return {"list_version": current,
            "first": {"config_id": first.get("config_id"), "label": first.get("label")} if first else None,
            "outcome": outcome, "checked_at": checked_at,
            "readiness": {"usable": check_.usable, "issue_codes": list(check_.issue_codes)}}


def proposal_out(db: Session, row: RoutingProposal, *, full: bool = True, now: bool = False) -> dict[str, Any]:
    """One proposal as an administrator sees it; ``full``: with its evidence and recheck (a page lists without them);
    ``now``: with :func:`_now_out`."""
    out: dict[str, Any] = {
        "id": str(row.id), "kind": row.kind, "type": row.type, "policy": row.policy, "source": row.source,
        "status": row.status, "closed_reason": row.closed_reason,
        "current": _model_out(row.current_config_id, row.current_config_version, row.current_model),
        "proposed": _model_out(row.proposed_config_id, row.proposed_config_version, row.proposed_model),
        "list_version": row.list_version, "approved_list_version": row.approved_list_version,
        "evidence_hash": row.evidence_hash, "created_at": _iso(row.created_at), "closed_at": _iso(row.closed_at),
        "answered_at": _iso(row.answered_at), "answered_by": eval_settings.author_out(
            db, row.answered_by_kind, row.answered_by_user_id, row.answered_by_agent_id),
        "answer_reason": row.answer_reason, "quiet_until": _iso(row.quiet_until),
    }
    if full:
        out.update(evidence=row.evidence, recheck=row.recheck)
    if now:
        out["now"] = _now_out(db, row)
    return out


def _check_out(row: RoutingProposalCheck | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"id": str(row.id), "started_at": _iso(row.started_at), "finished_at": _iso(row.finished_at),
            "duration_ms": row.duration_ms, "recorded": row.recorded, "closed": row.closed, "outcomes": row.outcomes}


def proposals_out(db: Session, *, status: str = "open", kind: str | None = None, limit: int = PAGE,
                  offset: int = 0) -> dict[str, Any]:
    """``GET proposals``: newest first, without evidence; ``total``; ``last_check`` (the newest check row: when, how
    long, counts, the outcome codes per kind)."""
    where = [RoutingProposal.status.in_(STATUS_FILTER[status])]
    if kind is not None:
        routing_lists.require_kind(kind)
        where.append(RoutingProposal.kind == kind)
    total = db.scalar(select(func.count()).select_from(RoutingProposal).where(*where)) or 0
    rows = db.scalars(select(RoutingProposal).where(*where).order_by(RoutingProposal.created_at.desc(),
                                                                       RoutingProposal.id.desc())
                      .limit(limit).offset(offset)).all()
    last = db.scalars(select(RoutingProposalCheck).order_by(RoutingProposalCheck.started_at.desc()).limit(1)).first()
    return {"items": [proposal_out(db, r, full=False) for r in rows], "total": int(total), "last_check": _check_out(last)}


def proposal_view(db: Session, proposal_id: Any) -> dict[str, Any]:
    """``GET proposals/{id}``: the record with its evidence and ``now``; 404 when unknown. Reads only."""
    row = db.get(RoutingProposal, _pid(proposal_id))
    if row is None:
        raise not_found("routing proposal")
    return proposal_out(db, row, now=True)
