"""Model routing R2: the administrators' served view (``GET /admin/routing/served``; design §7.2, AC18).

Rows of ``ai_takeovers`` (one per takeover, or per unit that started on a later step) left-joined to the outcome the
writer linked them to (``outcome_id``: the step that served, the request's duration) and to ``model_configs`` (the
configurations' **current** labels; a deleted configuration has none), newest first and paged; and per routed kind the
totals over the period's request outcomes (kind by ``evaluation.kinds.kind_of_role(primary_role)``).

**An allow-list serializer** (:data:`ROW_KEYS`, :data:`STEP_KEYS`, :data:`TOTAL_KEYS`, pinned by the API test): codes, step numbers, model ids,
labels, route ids, times and counts; the takeover row's own id and its outcome's id. Never request or reply text, a
project or user name, a conversation, operation, run or node id, or a link (D10): the columns that hold them are never
selected. A person's stop (``routing_rules.is_person_stop``, RT5) is counted apart: outcomes ``stopped_by_user`` and rows
naming one never count as served, exhausted or taken over.

Reads only, bounded: one page of rows (at most :data:`PAGE_MAX`), one count, two grouped reads over a period of at most
:data:`PERIOD_MAX` (default :data:`PERIOD_DEFAULT`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from ..ai import routing_rules
from ..errors import AppError
from ..evaluation import kinds as kind_table
from ..models import AiRequestOutcome, AiTakeover, ModelConfigRow

#: Rows per page: default and largest.
PAGE, PAGE_MAX = 50, 100
#: The period: default and longest.
PERIOD_DEFAULT, PERIOD_MAX = timedelta(days=7), timedelta(days=92)
#: A ``from`` sent without ``to`` was computed on the caller's clock, which the server's ``now`` passes by the request's
#: transit (and any clock skew): a period over :data:`PERIOD_MAX` by at most this much is cut to it, never refused (the
#: view's "Last 92 days" sends ``from`` only).
PERIOD_SLACK = timedelta(hours=1)

#: The keys of one row, one step (``from`` / ``to``) and one kind's totals: the whole reply (the allow-list test).
ROW_KEYS = ("id", "outcome_id", "at", "kind", "slot", "from_step", "to_step", "at_start", "from", "to", "reason_code",
            "failure_class", "stop_reason", "person_stop", "lost_ms", "served_rank", "duration_ms")
STEP_KEYS = ("label", "model_id", "route_id")
TOTAL_KEYS = ("kind", "requests", "served", "started_later", "stopped_by_user", "exhausted", "takeovers", "person_stops")
#: ``served_rank`` -> the step that served.
STEP_OF_RANK = {"first": 1, "fallback": 2, "final": 3}
#: The outcome class of a request stopped by a person (RT5: apart) and of one no step could serve (the chain exhausted).
STOPPED_CLASS, EXHAUSTED_CLASS = "stopped_by_user", "provider_failure"


def period(start: datetime | None, end: datetime | None, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    """``[start, end)``: ``end`` defaults to now, ``start`` to ``end`` minus :data:`PERIOD_DEFAULT`; a naive time is UTC.
    With ``end`` defaulted, a ``start`` at most :data:`PERIOD_SLACK` before ``end`` minus :data:`PERIOD_MAX` is cut to it.
    422 ``invalid_period`` when ``start`` is not before ``end`` or the period is longer than :data:`PERIOD_MAX`."""
    def utc(value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

    open_end = end is None
    end = utc(end) if end is not None else (now or datetime.now(timezone.utc))
    start = utc(start) if start is not None else end - PERIOD_DEFAULT
    if open_end and PERIOD_MAX < end - start <= PERIOD_MAX + PERIOD_SLACK:
        start = end - PERIOD_MAX
    if start >= end or end - start > PERIOD_MAX:
        raise AppError(422, "invalid_period", "the period must start before it ends and last at most 92 days",
                       {"max_days": PERIOD_MAX.days})
    return start, end


def _step(label: str | None, model_id: str | None, route_id: str | None) -> dict[str, Any]:
    return {"label": label, "model_id": model_id, "route_id": route_id}


def _row_out(r: Any) -> dict[str, Any]:
    return {"id": str(r.id), "outcome_id": str(r.outcome_id) if r.outcome_id else None, "at": r.created_at.isoformat(),
           "kind": r.kind, "slot": r.slot, "from_step": r.from_step, "to_step": r.to_step, "at_start": bool(r.at_start),
           "from": _step(r.from_label, r.from_model_id, r.from_route_id), "to": _step(r.to_label, r.to_model_id, r.to_route_id),
           "reason_code": r.reason_code, "failure_class": r.failure_class, "stop_reason": r.stop_reason,
           "person_stop": routing_rules.is_person_stop(r.reason_code), "lost_ms": r.lost_ms, "served_rank": r.served_rank,
           "duration_ms": r.duration_ms}


def _empty_totals(kind: str) -> dict[str, Any]:
    return {"kind": kind, "requests": 0, "served": {rank: 0 for rank in STEP_OF_RANK}, "started_later": 0,
            "stopped_by_user": 0, "exhausted": 0, "takeovers": 0, "person_stops": 0}


def _totals(db: Session, kinds: tuple[str, ...], start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Per kind: ``requests`` (outcomes written in the period whose primary role belongs to the kind); ``served`` by the
    step that served (``served_rank``), counting neither a person's stop nor an exhausted chain, so ``requests`` = the
    three + ``stopped_by_user`` + ``exhausted``; ``started_later`` (an ``at_start`` row is linked to the outcome);
    ``exhausted`` (class ``provider_failure``: no step of the chain, or its only step, could serve); and over the rows
    written in the period, ``takeovers`` and, apart, ``person_stops``."""
    totals = {kind: _empty_totals(kind) for kind in kinds}
    roles = [role for kind in kinds for role in kind_table.ROLES_OF_KIND.get(kind, ())]
    later = (select(AiTakeover.outcome_id)
             .where(AiTakeover.at_start.is_(True), AiTakeover.outcome_id.is_not(None), AiTakeover.created_at < end)
             .distinct().subquery())
    started_later = later.c.outcome_id.is_not(None)
    groups = db.execute(
        select(AiRequestOutcome.primary_role, AiRequestOutcome.served_rank, AiRequestOutcome.outcome_class,
               started_later, func.count())
        .outerjoin(later, later.c.outcome_id == AiRequestOutcome.id)
        .where(AiRequestOutcome.created_at >= start, AiRequestOutcome.created_at < end,
               AiRequestOutcome.primary_role.in_(roles))
        .group_by(AiRequestOutcome.primary_role, AiRequestOutcome.served_rank, AiRequestOutcome.outcome_class, started_later)
    ).all()
    for role, rank, cls, is_later, n in groups:
        t = totals.get(kind_table.kind_of_role(role) or "")
        if t is None:
            continue
        t["requests"] += n
        t["started_later"] += n if is_later else 0
        if cls == STOPPED_CLASS:
            t["stopped_by_user"] += n
        elif cls == EXHAUSTED_CLASS:
            t["exhausted"] += n
        elif rank in STEP_OF_RANK:
            t["served"][rank] += n
    rows = db.execute(
        select(AiTakeover.kind, AiTakeover.reason_code, func.count())
        .where(AiTakeover.created_at >= start, AiTakeover.created_at < end, AiTakeover.kind.in_(kinds))
        .group_by(AiTakeover.kind, AiTakeover.reason_code)
    ).all()
    for kind, code, n in rows:
        t = totals[kind]
        t["person_stops" if routing_rules.is_person_stop(code) else "takeovers"] += n
    return [totals[kind] for kind in kinds]


def served_view(db: Session, *, kind: str | None = None, start: datetime | None = None, end: datetime | None = None,
                step: int | None = None, reason: str | None = None, limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
    """One page of takeover rows in ``[start, end)`` (filters: kind, the step that took over ``to_step``, the reason code)
    and the totals per routed kind (``kind`` alone filters them; step and reason filter the rows only)."""
    if kind is not None and kind not in routing_rules.ROUTED_KINDS:
        raise AppError(422, "invalid_kind", "not a routed kind", {"kind": kind})
    start, end = period(start, end)
    where = [AiTakeover.created_at >= start, AiTakeover.created_at < end]
    if kind is not None:
        where.append(AiTakeover.kind == kind)
    if step is not None:
        where.append(AiTakeover.to_step == step)
    if reason is not None:
        where.append(AiTakeover.reason_code == reason)
    fc, tc = aliased(ModelConfigRow), aliased(ModelConfigRow)
    rows = db.execute(
        select(AiTakeover.id, AiTakeover.outcome_id, AiTakeover.created_at, AiTakeover.kind, AiTakeover.slot,
               AiTakeover.from_step, AiTakeover.to_step, AiTakeover.at_start,
               fc.label.label("from_label"), AiTakeover.from_model_id, AiTakeover.from_route_id,
               tc.label.label("to_label"), AiTakeover.to_model_id, AiTakeover.to_route_id,
               AiTakeover.reason_code, AiTakeover.failure_class, AiTakeover.stop_reason, AiTakeover.lost_ms,
               AiRequestOutcome.served_rank, AiRequestOutcome.duration_ms)
        .select_from(AiTakeover)
        .outerjoin(AiRequestOutcome, AiRequestOutcome.id == AiTakeover.outcome_id)
        .outerjoin(fc, fc.id == AiTakeover.from_config_id)
        .outerjoin(tc, tc.id == AiTakeover.to_config_id)
        .where(and_(*where))
        .order_by(AiTakeover.created_at.desc(), AiTakeover.id.desc())
        .limit(limit).offset(offset)
    ).all()
    total = db.scalar(select(func.count()).select_from(AiTakeover).where(and_(*where))) or 0
    kinds = (kind,) if kind is not None else routing_rules.ROUTED_KINDS
    return {"period": {"from": start.isoformat(), "to": end.isoformat()},
            "filters": {"kind": kind, "step": step, "reason": reason},
            "items": [_row_out(r) for r in rows], "total": total, "limit": limit, "offset": offset,
            "totals": _totals(db, kinds, start, end)}
