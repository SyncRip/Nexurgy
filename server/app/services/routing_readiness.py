"""The routing-readiness diagnostic (routing phase R0, owner decision RT2): seven read-only measures of model routing,
computed by the system itself and returned to an administrator as one JSON report.

Measures (``.trellis/tasks/11-18-routing-r0-measurements/design.md`` §5): ``hangs`` (model calls that ended with code
``timeout`` and class ``no_response`` / ``stream_broken``, and main-agent turns that timed out), ``takeover-codes`` (final
failures by code, class and stop reason, each classified by the takeover table of ``ai/routing_rules.py``; a person's
stops counted apart),
``routes`` (the route identity of every model configuration, by host and by host and key), ``freeze-cost`` (the time
of today's ``freeze_model_bundle``), ``administrators`` (how many, how many signed in), ``running-requests`` (the
age of unfinished requests and how long finished ones took) and ``first-token`` (routing R5, task
``11-18-routing-rules-and-local-path`` design §3: the time to a call's first token per kind, chain step and route, read
against hang cover's wait).

Read-only (Q4): :func:`report` puts the caller's session in a read-only transaction with a statement timeout and runs
each SQL measure in its own savepoint, so a cancelled or failing measure does not hide the others; it rolls the session
back at the end. ``routes`` and ``freeze-cost`` go through product code that may write credential bookkeeping rows (the
environment-fingerprint salt, an environment credential version): they run in a second session that is always rolled
back, with a lock timeout. Nothing is ever committed.

Privacy (Q5): only codes, counts, timings, kinds, roles, configuration ids and labels, provider kinds, model ids,
``base_url`` hosts, environment variable names and route classes / ids leave this module (``first-token``: route ids
only, never a configuration id, label, model id or host); never request or reply text,
an error message, a key, a key prefix, a gateway URL, a user's or a project's name, or a conversation id. Every read of
``ai_calls`` filters ``call_scope = 'live'`` (``.trellis/spec/backend/evaluation.md`` §3.4). Contract:
``.trellis/spec/backend/routing-readiness.md``.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from .. import db as database
from ..ai import roles, routing_rules
from ..ai.providers.base import classify
from ..config import get_settings
from ..evaluation.kinds import ROLES_OF_KIND, kind_of_role
from ..models import ModelConfigRow

log = logging.getLogger("partroute.routing_readiness")

SCHEMA = "routing-readiness/1"
#: The seven measures, in report order (``routing_readiness_report.MEASURES`` repeats them; a test pins the two).
MEASURES = ("hangs", "takeover-codes", "routes", "freeze-cost", "administrators", "running-requests", "first-token")
#: Every statement of a measure is cancelled after this long (Q6; the precedent is ``services/todos.py``).
STATEMENT_TIMEOUT_MS = 10_000
#: The rolled-back second session waits at most this long for a lock (a credential row another request is writing).
LOCK_TIMEOUT_MS = 2_000
#: Distinct (purpose, schema, prompt version) signatures of failed rows without a role resolved through the role map.
LEGACY_SIGNATURE_CAP = 500
#: Groups a takeover-codes statement returns at most (the smallest are dropped first, ``truncated``); first-token's
#: detail groups (kind, step, route) too, after its per-kind and total rows.
GROUP_CAP = 2_000
#: The kinds first-token can report (every kind and ``not_recorded``), and its summary rows ahead of its detail groups
#: (those and the total).
_FT_KINDS = len(ROLES_OF_KIND) + 1
_SUMMARY_ROWS = _FT_KINDS + 1
#: first-token reads at most this many calls **per kind**, the most recent of the window (its own narrower window,
#: stated in its data): it de-TOASTs the response and request JSON of each, which no index bounds. Per kind, so a kind
#: called rarely is never pushed out by the dominant one; 90 x the 11 kinds it can report (``ROLES_OF_KIND`` and
#: ``not_recorded``) = 990 calls at most, inside the 1,000 R5's volume check timed at 2.5 s cold (decisions 1 and 2 of
#: ``research/r5-first-token-volume.md``, task ``11-18-routing-rules-and-local-path``: 990 took 3.3 s cold, 0.3 s warm;
#: a test pins the product).
FIRST_TOKEN_ROW_CAP = 90
MAX_DAYS = 90
MAX_FREEZE_REPEATS = 50
#: ``--freeze-configs`` pads the enabled configurations to at most this many.
MAX_FREEZE_CONFIGS = 50
#: Administrators "signed in" = an ``auth_tokens`` row created within this many days.
SIGNED_IN_DAYS = 30
NOT_RECORDED = "not_recorded"
#: ``request.runtime`` of a main-agent turn (``services.orchestrator.RUNTIME``, ``orchestrator.is_turn``; a test pins the
#: two equal): importing that module here would load the agent stack for one string.
TURN_RUNTIME = "orchestrator"
#: The kind of a call's role, for the SQL measures (``peer_reviewer`` has none: not recorded).
_ROLE_KIND = json.dumps({role: kind for kind, kind_roles in ROLES_OF_KIND.items() for role in kind_roles}, sort_keys=True)
#: SQLSTATEs of a cancelled statement (``statement_timeout``) and a lock wait given up (``lock_timeout``).
_TIMEOUT_STATES = frozenset({"57014", "55P03"})

#: The unfinished statuses of the three request roots, and their table.
_OPEN_ROOTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("ai_operations", "ai_operations", ("pending", "running", "waiting_input")),
    ("workflow_runs", "workflow_runs", ("queued", "running", "waiting")),
    ("spec_versions", "engineering_spec_versions", ("extracting",)),
)


class Refused(Exception):
    """A request the diagnostic refuses before measuring (a usage error of the command: exit 2)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Context:
    db: Session
    now: datetime
    since: datetime
    days: int
    freeze_repeats: int
    freeze_configs: int
    legacy: dict[str, Any] | None = None
    weeks: list[date] = field(default_factory=list)


# --- SQL ------------------------------------------------------------------------------------------------------------------
# Every statement over ai_calls is bounded by the indexed created_at window and counts only call_scope = 'live',
# real (not simulated) rows. The request JSON is read only for failed rows without a role (pre-E1), and then only the
# schema name and the prompt version (internal names, never content); ``first-token`` alone reads ``first_token_ms`` of
# ok rows' response JSON and, for those with one, the request's ``timeout_s``. A failed row is one whose ``error`` is a JSON
# object: the ORM stores a successful call's ``error=None`` as the JSON value null, which ``IS NOT NULL`` would count.

_WEEK = "date_trunc('week', created_at AT TIME ZONE 'UTC')"
_SIGNATURE = ("concat(purpose, '|', coalesce(request->>'schema_name', ''), '|', "
              "coalesce(request->'system_prompt'->>'version', ''))")
#: The kind of a call (design §4): its role's kind; for a failed row without a role, the kind its legacy signature
#: resolved to (the only place the request JSON is read); for any row without a role, the kind of a purpose that names
#: one role; else not recorded. Numerators and denominators use this one rule, so a share never exceeds 1.
_KIND = (f"COALESCE(CAST(:role_kind AS jsonb) ->> role, "
         f"CASE WHEN role IS NULL AND jsonb_typeof(error) = 'object' THEN CAST(:legacy_kind AS jsonb) ->> {_SIGNATURE} END, "
         f"CASE WHEN role IS NULL THEN CAST(:purpose_kind AS jsonb) ->> purpose END, 'not_recorded')")
#: Why a failed row's call did not go on: ``stopped`` as recorded; ``retried`` (``retry.in_s``: sent again after a wait);
#: ``adapter_fallback`` (``retry.fallback``: a request the adapter answered by changing a parameter or the schema mode
#: and sending again, ``ai/trace.py`` ``_rejected``); else ``not_recorded``. The middle two are intermediate attempts.
_STOP = ("COALESCE(error->'retry'->>'stopped', CASE WHEN error->'retry'->>'in_s' IS NOT NULL THEN 'retried' "
         "WHEN error->'retry'->'fallback' IS NOT NULL THEN 'adapter_fallback' END, 'not_recorded')")
#: Stops of an attempt the call went on from: counted, never classified.
_INTERMEDIATE_STOPS = frozenset({"retried", "adapter_fallback"})

_LEGACY_SQL = (
    f"SELECT {_SIGNATURE} AS sig, purpose, request->>'schema_name' AS schema_name, "
    "request->'system_prompt'->>'version' AS prompt_version, count(*) AS n "
    "FROM ai_calls WHERE created_at >= :since AND created_at < :until AND call_scope = 'live' AND simulated = false "
    "AND role IS NULL AND jsonb_typeof(error) = 'object' "
    "GROUP BY 1, 2, 3, 4 ORDER BY n DESC, sig LIMIT :cap")

_HANGS_SQL = (
    f"WITH c AS (SELECT {_WEEK} AS week, {_KIND} AS kind, error->>'failure_class' AS stored_class, latency_ms "
    "FROM ai_calls WHERE created_at >= :since AND created_at < :until AND call_scope = 'live' AND simulated = false "
    "AND error->>'code' = 'timeout') "
    "SELECT week, kind, COALESCE(stored_class, 'no_response') AS cls, count(*) AS n, "
    "count(*) FILTER (WHERE stored_class IS NULL) AS inferred, "
    "percentile_cont(ARRAY[0.5, 0.9, 0.99]) WITHIN GROUP (ORDER BY CAST(latency_ms AS double precision)) AS pct, max(latency_ms) AS max_ms "
    "FROM c WHERE COALESCE(stored_class, 'no_response') IN ('no_response', 'stream_broken') "
    "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3")

#: All live calls per week and kind: the denominators (the JSON only for failed rows without a role, as in _KIND).
_CALLS_SQL = (
    f"WITH c AS (SELECT {_WEEK} AS week, {_KIND} AS kind "
    "FROM ai_calls WHERE created_at >= :since AND created_at < :until AND call_scope = 'live' AND simulated = false) "
    "SELECT week, kind, count(*) AS n FROM c GROUP BY 1, 2")

_TURNS_SQL = (
    f"SELECT {_WEEK} AS week, count(*) AS turns, count(*) FILTER (WHERE (CASE WHEN error->>'code' = 'ai_unavailable' "
    "AND coalesce(error->'details'->>'reason', '') <> '' THEN error->'details'->>'reason' ELSE error->>'code' END) "
    "= 'timeout') AS timeouts "
    "FROM ai_operations WHERE kind = 'ask' AND request->>'runtime' = :runtime AND simulated = false "
    "AND created_at >= :since AND created_at < :until GROUP BY 1 ORDER BY 1")

_CODES_BY_KIND_SQL = (
    f"WITH c AS (SELECT {_WEEK} AS week, {_KIND} AS kind, error->>'code' AS code, "
    f"error->>'failure_class' AS cls, {_STOP} AS stop "
    "FROM ai_calls WHERE created_at >= :since AND created_at < :until AND call_scope = 'live' AND simulated = false "
    "AND jsonb_typeof(error) = 'object') "
    "SELECT week, kind, code, cls, stop, count(*) AS n FROM c GROUP BY 1, 2, 3, 4, 5 "
    "ORDER BY n DESC, 1, 2, 3, 4, 5 LIMIT :cap")

_CODES_BY_CONFIG_SQL = (
    f"SELECT {_WEEK} AS week, model_config_id, error->>'code' AS code, error->>'failure_class' AS cls, {_STOP} AS stop, "
    "count(*) AS n "
    "FROM ai_calls WHERE created_at >= :since AND created_at < :until AND call_scope = 'live' AND simulated = false "
    "AND jsonb_typeof(error) = 'object' GROUP BY 1, 2, 3, 4, 5 ORDER BY n DESC, 1, 2, 3, 4, 5 LIMIT :cap")

#: Routing R2: the takeovers made (``ai_takeovers`` rows) in the window, by week, kind, reason, class and whether the unit
#: started on the later step; codes and counts only. The rows have no ``call_scope``: a unit is live work.
_TAKEN_SQL = (
    f"SELECT {_WEEK} AS week, kind, reason_code, failure_class, stop_reason, at_start, count(*) AS n "
    "FROM ai_takeovers WHERE created_at >= :since AND created_at < :until "
    "GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY n DESC, 1, 2, 3, 4, 5, 6 LIMIT :cap")

_ADMINS_SQL = (
    "SELECT count(*) FILTER (WHERE is_admin) AS admins, count(*) FILTER (WHERE is_admin AND EXISTS ("
    "SELECT 1 FROM auth_tokens t WHERE t.user_id = users.id AND t.created_at >= :signed_since)) AS signed_in FROM users")

#: first-token's kind: ``_KIND`` without the legacy signature (the request JSON of every failed role-less row of the
#: window, which its per-kind cap would have to read first): such a row, written before E1, counts under its purpose's
#: kind or ``not_recorded``. Role and purpose columns only.
_FT_KIND = ("COALESCE(CAST(:role_kind AS jsonb) ->> role, "
            "CASE WHEN role IS NULL THEN CAST(:purpose_kind AS jsonb) ->> purpose END, 'not_recorded')")
#: Routing R5 (R0-FT, task design §3.3): first-token times per kind, chain step and current route (``:config_route``, the
#: JSON map config id -> ``routing_rules.config_route_id``; ``none`` when the call names no configuration), with the
#: per-kind and total rows of the same statement (``GROUPING SETS``), summary rows first so ``LIMIT`` keeps them. ``k``
#: keeps the ids of the most recent ``:row_cap`` calls of each kind of the window (``row_number()`` over id, time and
#: kind: no JSON), with ``capped`` when the kind had more; its ``LIMIT :row_limit`` (``:row_cap`` x the kinds) never
#: cuts and tells the planner how few rows it holds, so ``r`` fetches each call by its primary key. ``r`` reads each ok
#: row's response JSON once (``first_token_ms``, two writers: ``ai/trace.py`` only when streamed, the tool agent always,
#: JSON null when nothing came); ``c`` reads the request's ``timeout_s`` only for a row with a numeric
#: one. Both are materialized so neither JSON value is read again per aggregate. ``late``: a first token after the wait hang
#: cover would have applied, ``ai/timeouts.first_token_seconds`` mirrored (RT9: half the call's own limit when that is
#: ``:wait`` or less; no limit stored: ``:wait``). ``hangs``: code ``timeout`` of class ``no_response`` (stored or
#: inferred, as ``hangs``); ``cut``: those stopped by hang cover. ``stream_broken`` is not counted.
_FIRST_TOKEN_SQL = (
    "WITH k AS MATERIALIZED (SELECT id, kind, capped FROM (SELECT id, kind, "
    "row_number() OVER (PARTITION BY kind ORDER BY created_at DESC, id DESC) AS n, "
    "count(*) OVER (PARTITION BY kind) > :row_cap AS capped "
    f"FROM (SELECT id, created_at, {_FT_KIND} AS kind FROM ai_calls WHERE created_at >= :since AND created_at < :until "
    "AND call_scope = 'live' AND simulated = false) w) p WHERE n <= :row_cap LIMIT :row_limit), "
    "r AS MATERIALIZED (SELECT k.kind, k.capped, a.chain_step AS step, a.created_at, "
    "COALESCE(CAST(:config_route AS jsonb) ->> CAST(a.model_config_id AS text), 'none') AS route_id, "
    "a.status = 'ok' AS ok, CASE WHEN a.status = 'ok' THEN a.latency_ms END AS ok_ms, "
    "CASE WHEN a.status = 'ok' THEN a.response -> 'first_token_ms' END AS ft_json, a.request, "
    "COALESCE(a.error->>'code' = 'timeout' AND COALESCE(a.error->>'failure_class', 'no_response') = 'no_response', "
    "false) AS hang, a.error->'retry'->>'stopped' AS stop FROM k JOIN ai_calls a ON a.id = k.id), "
    "c AS MATERIALIZED (SELECT kind, capped, step, route_id, created_at, ok, ok_ms, hang, stop, "
    "CASE WHEN jsonb_typeof(ft_json) = 'number' THEN CAST(ft_json #>> '{}' AS double precision) END AS ft, "
    "CASE WHEN jsonb_typeof(ft_json) = 'number' THEN request -> 'timeout_s' END AS limit_json FROM r), "
    "m AS (SELECT kind, capped, step, route_id, created_at, ok, ok_ms, hang, stop, ft, "
    "CASE WHEN jsonb_typeof(limit_json) = 'number' THEN CAST(limit_json #>> '{}' AS double precision) END AS lim FROM c) "
    "SELECT GROUPING(kind, step, route_id) AS level, kind, step, route_id, count(*) AS calls, "
    "count(*) FILTER (WHERE ok) AS ok, count(ft) AS measured, "
    "percentile_cont(ARRAY[0.5, 0.9]) WITHIN GROUP (ORDER BY ft) AS ft_pct, max(ft) AS ft_max, "
    "count(*) FILTER (WHERE ft > 1000 * (CASE WHEN lim IS NULL OR lim > CAST(:wait AS double precision) "
    "THEN CAST(:wait AS double precision) ELSE lim / 2 END)) AS late, "
    "count(*) FILTER (WHERE hang) AS hangs, "
    "count(*) FILTER (WHERE hang AND stop IN ('first_token_wait', 'response_wait')) AS cut, "
    "count(*) FILTER (WHERE ok AND ft IS NULL) AS unmeasured, "
    "percentile_cont(ARRAY[0.5, 0.9]) WITHIN GROUP (ORDER BY CAST(ok_ms AS double precision)) AS ok_pct, "
    "bool_or(capped) AS capped, min(created_at) AS oldest "
    "FROM m GROUP BY GROUPING SETS ((kind, step, route_id), (kind), ()) "
    "ORDER BY GROUPING(kind, step, route_id) DESC, kind, step, route_id LIMIT :cap")


def _open_sql(table: str, statuses: tuple[str, ...]) -> tuple[str, str]:
    """Counts by status, then the ages (seconds) of the unfinished rows of one root table (names from constants)."""
    listed = ", ".join(f"'{s}'" for s in statuses)
    by_status = f"SELECT status, count(*) FROM {table} WHERE status IN ({listed}) GROUP BY status ORDER BY status"
    ages = (f"SELECT count(*), percentile_cont(ARRAY[0.5, 0.9]) WITHIN GROUP (ORDER BY "
            f"CAST(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - created_at)) AS double precision)), "
            f"max(EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - created_at))) FROM {table} WHERE status IN ({listed})")
    return by_status, ages


def _finished_sql(table: str, statuses: tuple[str, ...]) -> str:
    listed = ", ".join(f"'{s}'" for s in statuses)
    return (f"SELECT count(*), percentile_cont(ARRAY[0.5, 0.9, 0.95]) WITHIN GROUP (ORDER BY "
            f"CAST(EXTRACT(EPOCH FROM (finished_at - created_at)) AS double precision)), max(EXTRACT(EPOCH FROM (finished_at - created_at))) "
            f"FROM {table} WHERE status NOT IN ({listed}) AND finished_at IS NOT NULL "
            f"AND finished_at >= :since AND finished_at < :until")


# --- helpers ----------------------------------------------------------------------------------------------------------------


def _utc_z(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _iso_week(week: datetime | date) -> str:
    year, number, _ = week.isocalendar()
    return f"{year}-W{number:02d}"


def _week_start(week: datetime | date) -> str:
    return (week.date() if isinstance(week, datetime) else week).isoformat()


def _window_weeks(since: datetime, now: datetime) -> list[date]:
    """The Mondays (UTC) of every week the window touches, oldest first."""
    first = since.astimezone(UTC).date()
    first -= timedelta(days=first.weekday())
    last = now.astimezone(UTC).date()
    out = []
    while first <= last:
        out.append(first)
        first += timedelta(days=7)
    return out


def _ms(value: Any) -> int | None:
    return None if value is None else int(round(float(value)))


def _s(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 6) if whole else None


def _pct(values: Sequence[Any] | None, names: Sequence[str], conv: Callable[[Any], Any]) -> dict[str, Any]:
    vals = list(values or [])
    return {name: conv(vals[i]) if i < len(vals) else None for i, name in enumerate(names)}


def _percentile(values: Sequence[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (``percentile_cont``)."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _purpose_kinds() -> dict[str, str]:
    """purpose -> kind for the purposes that name one role whatever the schema (``roles._BY_PURPOSE``, the role map's
    own table, read only); a purpose shared by several roles (``assistant``, ``planning``) is absent."""
    out = {}
    for purpose, (role, _) in roles._BY_PURPOSE.items():
        kind = kind_of_role(role)
        if kind:
            out[purpose] = kind
    return out


def _params(ctx: _Context, **extra: Any) -> dict[str, Any]:
    return {"since": ctx.since, "until": ctx.now, **extra}


def _legacy(ctx: _Context) -> dict[str, Any]:
    """Statement 1 (design §4), shared by ``hangs`` and ``takeover-codes``: the signatures of the window's failed rows
    without a role, resolved by the role map; an unresolved signature stays ``not_recorded``."""
    if ctx.legacy is None:
        rows = ctx.db.execute(text(_LEGACY_SQL), _params(ctx, cap=LEGACY_SIGNATURE_CAP + 1)).all()
        truncated = len(rows) > LEGACY_SIGNATURE_CAP
        mapping: dict[str, str] = {}
        rows_resolved = rows_total = 0
        for sig, purpose, schema_name, prompt_version, n in rows[:LEGACY_SIGNATURE_CAP]:
            role, _ = roles.resolve(purpose, schema_name=schema_name, prompt_version=prompt_version)
            kind = kind_of_role(role)
            rows_total += n
            if kind:
                mapping[sig] = kind
                rows_resolved += n
        ctx.legacy = {"map": mapping, "signatures": min(len(rows), LEGACY_SIGNATURE_CAP),
                      "signatures_resolved": len(mapping), "rows": rows_total, "rows_resolved": rows_resolved,
                      "truncated": truncated}
    return ctx.legacy


def _legacy_out(ctx: _Context) -> dict[str, Any]:
    return {k: v for k, v in _legacy(ctx).items() if k != "map"}


def _kind_params(ctx: _Context) -> dict[str, Any]:
    return {"role_kind": _ROLE_KIND, "legacy_kind": json.dumps(_legacy(ctx)["map"], sort_keys=True),
            "purpose_kind": json.dumps(_purpose_kinds(), sort_keys=True)}


def _host_route_id(provider: str, base_url: str | None, last_test: Any, config_version: int | None) -> str:
    """The host-only route id (parent design §3.6), kept beside routing's host-and-key id for comparison."""
    route_class = routing_rules.current_route_class(last_test, config_version)
    return routing_rules.route_id(routing_rules.route_parts(provider, base_url, route_class))


# --- measures ---------------------------------------------------------------------------------------------------------------


def _hangs(ctx: _Context) -> tuple[dict, dict]:
    """AC1: hangs per kind and ISO week, their latency, the kind's live calls; main-agent turns that timed out."""
    db = ctx.db
    rows = []
    hangs_by_kind: dict[str, int] = defaultdict(int)
    hangs_by_week: dict[str, int] = defaultdict(int)
    inferred = 0
    for week, kind, cls, n, n_inferred, pct, max_ms in db.execute(text(_HANGS_SQL), _params(ctx, **_kind_params(ctx))):
        rows.append({"week": _iso_week(week), "week_start": _week_start(week), "kind": kind, "class": cls, "count": n,
                     "class_inferred": n_inferred, "latency_ms": {**_pct(pct, ("p50", "p90", "p99"), _ms), "max": _ms(max_ms)}})
        hangs_by_kind[kind] += n
        hangs_by_week[_iso_week(week)] += n
        inferred += n_inferred
    calls: dict[tuple[str, str], int] = defaultdict(int)
    for week, kind, n in db.execute(text(_CALLS_SQL), _params(ctx, **_kind_params(ctx))):
        calls[(_iso_week(week), kind)] += n
    calls_by_kind: dict[str, int] = defaultdict(int)
    for (_, kind), n in calls.items():
        calls_by_kind[kind] += n
    for row in rows:  # AC1: the kind's live calls in that week, and the share of this class
        row["calls"] = calls.get((row["week"], row["kind"]), 0)
        row["share"] = _share(row["count"], row["calls"])
    turns = []
    turn_total = turn_timeouts = 0
    for week, n, timeouts in db.execute(text(_TURNS_SQL), _params(ctx, runtime=TURN_RUNTIME)):
        turns.append({"week": _iso_week(week), "week_start": _week_start(week), "turns": n, "timeouts": timeouts})
        turn_total += n
        turn_timeouts += timeouts
    kinds = sorted(set(hangs_by_kind) | set(calls_by_kind))
    by_kind = [{"kind": k, "hangs": hangs_by_kind.get(k, 0), "calls": calls_by_kind.get(k, 0),
                "share": _share(hangs_by_kind.get(k, 0), calls_by_kind.get(k, 0))} for k in kinds]
    total_hangs, total_calls = sum(hangs_by_kind.values()), sum(calls_by_kind.values())
    top_week = max(hangs_by_week.items(), key=lambda kv: (kv[1], kv[0]), default=(None, 0))
    data = {"rows": rows,
            "calls": [{"week": w, "kind": k, "count": n} for (w, k), n in sorted(calls.items())],
            "by_kind": by_kind,
            "turns": turns, "turn_totals": {"turns": turn_total, "timeouts": turn_timeouts,
                                            "share": _share(turn_timeouts, turn_total)},
            "class_inferred": inferred, "not_recorded_calls": calls_by_kind.get(NOT_RECORDED, 0),
            "legacy": _legacy_out(ctx)}
    decision = {"hangs": total_hangs, "calls": total_calls, "share": _share(total_hangs, total_calls),
                "by_kind": {row["kind"]: {"hangs": row["hangs"], "share": row["share"]} for row in by_kind if row["hangs"]},
                "max_weekly": {"week": top_week[0], "count": top_week[1]},
                "turns": turn_total, "turn_timeouts": turn_timeouts, "turn_timeout_share": _share(turn_timeouts, turn_total)}
    return data, decision


def _classified(code: str | None, stored_class: str | None, stop: str) -> tuple[str, bool, str]:
    """``(class, class inferred, decision)`` of one ledger group; an intermediate attempt is not classified, and a
    person's stop (``routing_rules.PERSON_STOP_CODES``, RT5) is ``cancelled``: counted apart, never a final failure."""
    cls = stored_class or classify(code)
    if stop in _INTERMEDIATE_STOPS:
        return cls, stored_class is None, "intermediate"
    if routing_rules.is_person_stop(code):
        return cls, stored_class is None, "cancelled"
    decision = routing_rules.classify_failure(code, cls, None if stop == NOT_RECORDED else stop)
    return cls, stored_class is None, decision


_DECISIONS = ("yes", "no", "depends", "stop_unrecorded")
#: Decisions counted apart from the final failures: an attempt the call went on from, and a person's stop.
_APART = ("intermediate", "cancelled")


def _empty_totals() -> dict[str, int]:
    return {"final": 0, **{a: 0 for a in _APART}, **{d: 0 for d in _DECISIONS}, "route_failure_yes": 0}


def _count(t: dict[str, int], code: str | None, stop: str | None, decision: str, n: int) -> None:
    """Adds one classified group to a totals row: apart (intermediate, cancelled) or a final failure."""
    if decision in _APART:
        t[decision] += n
        return
    t["final"] += n
    t[decision] += n
    if decision == "yes" and routing_rules.is_route_failure(code, stop):
        t["route_failure_yes"] += n


def _takeover_codes(ctx: _Context) -> tuple[dict, dict]:
    """AC2a: final failures by kind, week, code, class and stop, each classified by the takeover table; by route too.
    A person's stops are counted apart (``cancelled``), so they do not lower the share of takeovers (RT5)."""
    db = ctx.db
    rows = db.execute(text(_CODES_BY_KIND_SQL), _params(ctx, cap=GROUP_CAP + 1, **_kind_params(ctx))).all()
    truncated = len(rows) > GROUP_CAP
    groups = []
    totals: dict[tuple[str, str], dict[str, int]] = {}
    for week, kind, code, stored, stop, n in rows[:GROUP_CAP]:
        cls, inferred, decision = _classified(code, stored, stop)
        groups.append({"week": _iso_week(week), "week_start": _week_start(week), "kind": kind, "code": code,
                       "class": cls, "class_inferred": inferred, "stop": stop, "count": n, "decision": decision,
                       "route_failure": routing_rules.is_route_failure(code, stop)})
        _count(totals.setdefault((_iso_week(week), kind), _empty_totals()), code, stop, decision, n)
    groups.sort(key=lambda g: (g["week"], g["kind"], -g["count"], g["code"] or "", g["class"] or "", g["stop"]))
    by_route, route_truncated = _codes_by_route(ctx)
    weeks = [_iso_week(w) for w in ctx.weeks]
    per_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted({k for _, k in totals}):
        weekly = [totals.get((w, kind), {}).get("yes", 0) for w in weeks]
        per_kind[kind] = {"yes": sum(weekly), "median_weekly_yes": statistics.median(weekly) if weekly else 0,
                          "max_weekly_yes": max(weekly, default=0)}
    final = sum(t["final"] for t in totals.values())
    yes = sum(t["yes"] for t in totals.values())
    route_yes = sum(t["route_failure_yes"] for t in totals.values())
    taken, taken_facts, taken_truncated = _taken(ctx)
    data = {"groups": groups,
            "totals": [{"week": w, "kind": k, **t} for (w, k), t in sorted(totals.items())],
            "by_route": by_route, "taken": taken, "truncated": truncated or route_truncated or taken_truncated,
            "legacy": _legacy_out(ctx)}
    decision = {"final_failures": final, "cancelled": sum(t["cancelled"] for t in totals.values()),
                "yes": yes, "yes_share": _share(yes, final),
                "depends": sum(t["depends"] for t in totals.values()),
                "stop_unrecorded": sum(t["stop_unrecorded"] for t in totals.values()),
                "route_failure_yes": route_yes, "route_failure_share": _share(route_yes, yes), "per_kind": per_kind,
                **taken_facts}
    return data, decision


def _taken(ctx: _Context) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Routing R2: the takeovers made in the window, read from the ``ai_takeovers`` rows (beside the ledger's would-be
    ``yes``): groups by week, kind, reason, class, stop and at start; totals per week and kind (``taken``, ``at_start``,
    ``route_failure``: ``routing_rules.is_route_failure`` of reason and stop, RT7). A row naming a person's stop
    (``routing_rules.is_person_stop``; a unit never moves on one) is counted apart as ``cancelled``, never as a takeover
    (RT5)."""
    rows = ctx.db.execute(text(_TAKEN_SQL), _params(ctx, cap=GROUP_CAP + 1)).all()
    groups = []
    totals: dict[tuple[str, str], dict[str, int]] = {}
    for week, kind, code, cls, stop, at_start, n in rows[:GROUP_CAP]:
        person = routing_rules.is_person_stop(code)
        route_failure = routing_rules.is_route_failure(code, stop)
        groups.append({"week": _iso_week(week), "week_start": _week_start(week), "kind": kind, "reason_code": code,
                       "class": cls, "stop": stop, "at_start": bool(at_start), "count": n, "cancelled": person,
                       "route_failure": route_failure})
        t = totals.setdefault((_iso_week(week), kind), {"taken": 0, "at_start": 0, "route_failure": 0, "cancelled": 0})
        if person:
            t["cancelled"] += n
            continue
        t["taken"] += n
        t["at_start"] += n if at_start else 0
        t["route_failure"] += n if route_failure else 0
    groups.sort(key=lambda g: (g["week"], g["kind"], -g["count"], g["reason_code"] or "", g["class"] or "", g["stop"] or "",
                               g["at_start"]))
    per_kind: dict[str, int] = {}
    for (_, kind), t in totals.items():
        per_kind[kind] = per_kind.get(kind, 0) + t["taken"]
    data = {"groups": groups, "totals": [{"week": w, "kind": k, **t} for (w, k), t in sorted(totals.items())]}
    facts = {"taken": sum(t["taken"] for t in totals.values()),
             "taken_at_start": sum(t["at_start"] for t in totals.values()),
             "taken_route_failure": sum(t["route_failure"] for t in totals.values()),
             "taken_cancelled": sum(t["cancelled"] for t in totals.values()),
             "taken_per_kind": dict(sorted(per_kind.items()))}
    return data, facts, len(rows) > GROUP_CAP


def _codes_by_route(ctx: _Context) -> tuple[list[dict], bool]:
    """The same final failures keyed by the host-only route id of the configuration that served the call."""
    db = ctx.db
    configs = {cid: (provider, base_url, last_test, version, label) for cid, provider, base_url, last_test, version, label in
               db.execute(select(ModelConfigRow.id, ModelConfigRow.provider, ModelConfigRow.base_url,
                                 ModelConfigRow.last_test, ModelConfigRow.config_version, ModelConfigRow.label))}
    rows = db.execute(text(_CODES_BY_CONFIG_SQL), _params(ctx, cap=GROUP_CAP + 1)).all()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for week, config_id, code, stored, stop, n in rows[:GROUP_CAP]:
        cfg = configs.get(config_id) if config_id is not None else None
        rid = _host_route_id(cfg[0], cfg[1], cfg[2], cfg[3]) if cfg is not None else "none"
        entry = out.setdefault((rid, _iso_week(week)), {"route_id": rid, "week": _iso_week(week), "configs": set(),
                                                        **_empty_totals()})
        if cfg is not None:
            entry["configs"].add(cfg[4])
        _, _, decision = _classified(code, stored, stop)
        _count(entry, code, stop, decision, n)
    result = [{**e, "configs": sorted(e["configs"])} for _, e in sorted(out.items(), key=lambda kv: (kv[0][1], kv[0][0]))]
    return result, len(rows) > GROUP_CAP


@contextmanager
def _scratch() -> Iterator[Session]:
    """The second session (design §7): product code may write bookkeeping rows here; it is always rolled back."""
    s = database.new_session()
    try:
        s.execute(text(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}"))
        s.execute(text(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}"))
        yield s
    finally:
        try:
            s.rollback()
        finally:
            s.close()


def _routes(ctx: _Context) -> tuple[dict, dict]:
    """AC2b: per configuration, readiness, host, credential reference, last connection test and both route ids."""
    from . import ai as ai_service  # config_out: readiness exactly as the models settings tab shows it
    from ..ai.providers.gemini_routing import gateway_base_url

    out = []
    with _scratch() as s:
        for row in s.scalars(select(ModelConfigRow).order_by(ModelConfigRow.enabled.desc(), ModelConfigRow.label,
                                                             ModelConfigRow.id)):
            view = ai_service.config_out(row, db=s)
            lt = row.last_test if isinstance(row.last_test, dict) else None
            current = lt is not None and lt.get("config_version") == row.config_version
            route_class = routing_rules.current_route_class(lt, row.config_version)
            credential = routing_rules.credential_ref(row.credential_source, row.secret_ref, str(row.id))
            out.append({
                "id": str(row.id), "label": row.label, "provider": row.provider, "model_id": row.model_id,
                "enabled": row.enabled, "ready": bool(view["ready"]), "ready_for": dict(view["ready_for"]),
                "issue_codes": list(view["issue_codes"]),
                "base_url_host": routing_rules.base_url_host(row.base_url),
                "credential": {"source": row.credential_source, "status": row.credential_status,
                               "env_name": routing_rules.env_name(row.secret_ref),
                               "reference": credential.partition(":")[0]},
                "last_test": {"present": lt is not None, "route": lt.get("route") if lt else None,
                              "current": current, "ok": bool(lt.get("ok")) if lt else None},
                "route_id": routing_rules.route_id(routing_rules.route_parts(row.provider, row.base_url, route_class)),
                # the id routing R1 stores in a list entry (host and key reference): one function computes both
                "route_id_by_key": routing_rules.config_route_id(
                    row.provider, row.base_url, lt, row.config_version, source=row.credential_source,
                    secret_ref=row.secret_ref, config_id=str(row.id)),
            })

    def group(enabled: bool) -> dict[str, int]:
        rows = [c for c in out if c["enabled"] is enabled]
        return {"count": len(rows), "routes_by_host": len({c["route_id"] for c in rows}),
                "routes_by_key": len({c["route_id_by_key"] for c in rows})}

    missing = [{"id": c["id"], "label": c["label"]} for c in out if c["enabled"]
               and c["provider"] == routing_rules.ROUTED_KIND and not (c["last_test"]["current"] and c["last_test"]["route"])]
    gateway = gateway_base_url() is not None
    data = {"configs": out, "enabled": group(True), "disabled": group(False), "gateway": {"configured": gateway},
            "routed_without_current_route": missing}
    enabled = group(True)
    decision = {"enabled": enabled["count"], "routes_by_host": enabled["routes_by_host"],
                "routes_by_key": enabled["routes_by_key"], "routed_without_current_route": len(missing),
                "gateway_configured": gateway}
    return data, decision


def _pad(s: Session, target: int) -> int:
    """``--freeze-configs N``: copies of the first enabled configuration (never a default) until N are enabled, inside
    the rolled-back session. Refused in production and when no configuration exists."""
    if get_settings().env == "prod":
        raise Refused("padding_refused_in_prod")
    template = s.scalar(select(ModelConfigRow).order_by(ModelConfigRow.enabled.desc(), ModelConfigRow.created_at,
                                                        ModelConfigRow.id).limit(1))
    if template is None:
        raise Refused("no_configuration")
    enabled = s.scalar(select(func.count()).select_from(ModelConfigRow).where(ModelConfigRow.enabled.is_(True))) or 0
    added = 0
    for i in range(max(0, target - enabled)):
        s.add(ModelConfigRow(
            label=f"{template.label} (padding {i + 1})"[:120], provider=template.provider, model_id=template.model_id,
            base_url=template.base_url, secret_ref=template.secret_ref, capabilities=dict(template.capabilities or {}),
            is_default=False, default_for=[], enabled=True, last_test=template.last_test,
            last_diagnose=template.last_diagnose, credential_source=template.credential_source,
            credential_status=template.credential_status, credential_version=template.credential_version,
            config_version=template.config_version))
        added += 1
    s.flush()
    return added


def _slot_outcome(entry: Any) -> str:
    if isinstance(entry, dict) and isinstance(entry.get("snapshot"), dict):
        return "simulated" if entry["snapshot"].get("simulated") else "snapshot"
    error = entry.get("error") if isinstance(entry, dict) else None
    return str(error.get("code") or "error") if isinstance(error, dict) else "error"


def _freeze_cost(ctx: _Context) -> tuple[dict, dict]:
    """AC2c: the time of today's ``freeze_model_bundle``, in the rolled-back second session."""
    from . import ai as ai_service

    with _scratch() as s:
        padding = _pad(s, ctx.freeze_configs) if ctx.freeze_configs else 0
        enabled = s.scalar(select(func.count()).select_from(ModelConfigRow).where(ModelConfigRow.enabled.is_(True))) or 0
        times: list[float] = []
        bundle: dict[str, Any] | None = None
        for _ in range(ctx.freeze_repeats):
            t0 = time.perf_counter_ns()
            bundle = ai_service.freeze_model_bundle(s)
            times.append((time.perf_counter_ns() - t0) / 1e6)
    warm = times[1:]
    slots = {slot: _slot_outcome(entry) for slot, entry in (bundle or {}).get("entries", {}).items()}
    data = {"enabled_configs": enabled, "padding": padding, "repeats": len(times),
            "first_ms": round(times[0], 2) if times else None,
            "warm_ms": {"n": len(warm), "p50": _round2(_percentile(warm, 0.5)), "p95": _round2(_percentile(warm, 0.95)),
                        "max": _round2(max(warm) if warm else None)},
            "slots": slots, "simulated": bool(get_settings().ai_simulation)}
    decision = {"enabled_configs": enabled, "padding": padding, "first_ms": data["first_ms"],
                "warm_p95_ms": data["warm_ms"]["p95"], "repeats": len(times)}
    return data, decision


def _round2(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _administrators(ctx: _Context) -> tuple[dict, dict]:
    """AC2d: how many administrators, and how many signed in within 30 days. Never an id, a name or an email."""
    admins, signed_in = ctx.db.execute(text(_ADMINS_SQL),
                                       {"signed_since": ctx.now - timedelta(days=SIGNED_IN_DAYS)}).one()
    data = {"administrators": admins, "signed_in_30d": signed_in, "signed_in_days": SIGNED_IN_DAYS}
    return data, {"administrators": admins, "signed_in_30d": signed_in}


def _running_requests(ctx: _Context) -> tuple[dict, dict]:
    """AC2e: unfinished requests of the three roots (count by status, ages), and how long finished ones took."""
    db = ctx.db
    open_out: dict[str, Any] = {}
    finished_out: dict[str, Any] = {}
    for name, table, statuses in _OPEN_ROOTS:
        by_status_sql, ages_sql = _open_sql(table, statuses)
        by_status = {status: n for status, n in db.execute(text(by_status_sql))}
        count, pct, max_age = db.execute(text(ages_sql), {"now": ctx.now}).one()
        open_out[name] = {"statuses": {s: by_status.get(s, 0) for s in statuses}, "count": count,
                          "age_s": {**_pct(pct, ("p50", "p90"), _s), "max": _s(max_age)}, "oldest_s": _s(max_age)}
        n, pct, max_d = db.execute(text(_finished_sql(table, statuses)), _params(ctx)).one()
        finished_out[name] = {"count": n, "duration_s": {**_pct(pct, ("p50", "p90", "p95"), _s), "max": _s(max_d)}}
    oldest = max((v["oldest_s"] for v in open_out.values() if v["oldest_s"] is not None), default=None)
    data = {"open": open_out, "finished": finished_out}
    decision = {"open": sum(v["count"] for v in open_out.values()), "oldest_open_s": oldest,
                "finished_p90_s": {k: v["duration_s"]["p90"] for k, v in finished_out.items()}}
    return data, decision


def _config_routes(ctx: _Context) -> str:
    """The JSON map configuration id -> the route id routing stores (``routing_rules.config_route_id``, as ``routes``'
    ``route_id_by_key``), read in the measure's own session: a call's **current** route, not the one it had then."""
    rows = ctx.db.execute(select(ModelConfigRow.id, ModelConfigRow.provider, ModelConfigRow.base_url,
                                 ModelConfigRow.last_test, ModelConfigRow.config_version,
                                 ModelConfigRow.credential_source, ModelConfigRow.secret_ref))
    return json.dumps({str(cid): routing_rules.config_route_id(provider, base_url, last_test, version, source=source,
                                                               secret_ref=secret_ref, config_id=str(cid))
                       for cid, provider, base_url, last_test, version, source, secret_ref in rows}, sort_keys=True)


def _first_token_fields(calls: int, ok: int, measured: int, ft_pct: Any, ft_max: Any, late: int, hangs: int, cut: int,
                        unmeasured: int, ok_pct: Any) -> dict[str, Any]:
    return {"calls": calls, "ok": ok, "measured": measured,
            "first_token_ms": {**_pct(ft_pct, ("p50", "p90"), _ms), "max": _ms(ft_max)},
            "late": late, "hangs": hangs, "cut": cut, "unmeasured": unmeasured,
            "ok_latency_ms": _pct(ok_pct, ("p50", "p90"), _ms)}


def _first_token(ctx: _Context) -> tuple[dict, dict]:
    """Routing R5 (R0-FT): first-token times per kind, chain step and route id, per kind and in total, against the wait
    hang cover would apply (R2 Q9's values, re-read here). Codes, kinds, steps, route ids, counts and milliseconds only:
    never a configuration id, label, model id or host."""
    wait = routing_rules.FIRST_TOKEN_WAIT_S
    rows = ctx.db.execute(text(_FIRST_TOKEN_SQL), _params(
        ctx, config_route=_config_routes(ctx), wait=wait, row_cap=FIRST_TOKEN_ROW_CAP,
        row_limit=FIRST_TOKEN_ROW_CAP * _FT_KINDS, cap=GROUP_CAP + 1 + _SUMMARY_ROWS, role_kind=_ROLE_KIND,
        purpose_kind=json.dumps(_purpose_kinds(), sort_keys=True))).all()
    groups: list[dict[str, Any]] = []
    by_kind: list[dict[str, Any]] = []
    total = _first_token_fields(0, 0, 0, None, None, 0, 0, 0, 0, None)
    capped_from: list[datetime] = []  # the oldest call read of each capped kind
    detail = 0
    for level, kind, step, route_id, *figures, capped, first in rows:
        fields = _first_token_fields(*figures)
        if level == 0:  # GROUPING() decides the level: the kind is never null (not_recorded), a step may be
            detail += 1
            if detail <= GROUP_CAP:
                groups.append({"kind": kind, "step": step, "route_id": route_id, **fields})
        elif level == 7:
            total = fields
        else:
            if capped:
                capped_from.append(first)
            by_kind.append({"kind": kind, **fields, "capped": bool(capped),
                            "read_from": _utc_z(first if capped else ctx.since)})
    capped = bool(capped_from)
    # every call of the window from read_from on was read: the latest of the capped kinds' oldest calls read
    data = {"wait_s": wait, "kept_s": dict(routing_rules.HANG_RESERVE_S), "row_cap": FIRST_TOKEN_ROW_CAP,
            "capped": capped, "read_from": _utc_z(max(capped_from) if capped else ctx.since),
            "groups": groups, "by_kind": by_kind, "total": total,
            "not_recorded_calls": next((k["calls"] for k in by_kind if k["kind"] == NOT_RECORDED), 0),
            "truncated": detail > GROUP_CAP}
    ft = total["first_token_ms"]
    decision = {"calls": total["calls"], "measured": total["measured"], "first_token_p50_ms": ft["p50"],
                "first_token_p90_ms": ft["p90"], "first_token_max_ms": ft["max"], "late": total["late"],
                "late_share": _share(total["late"], total["measured"]), "hangs": total["hangs"], "cut": total["cut"],
                "wait_s": wait, "capped": capped,
                "by_kind": {k["kind"]: {"p90_ms": k["first_token_ms"]["p90"], "max_ms": k["first_token_ms"]["max"],
                                        "late": k["late"], "hangs": k["hangs"]}
                            for k in by_kind if k["measured"] or k["hangs"]}}
    return data, decision


#: name -> measure; each returns ``(data, decision facts)``.
MEASURE_FUNCS: dict[str, Callable[[_Context], tuple[dict, dict]]] = {
    "hangs": _hangs, "takeover-codes": _takeover_codes, "routes": _routes, "freeze-cost": _freeze_cost,
    "administrators": _administrators, "running-requests": _running_requests, "first-token": _first_token}


# --- the report -------------------------------------------------------------------------------------------------------------


def _database_name() -> str | None:
    """The database name only (never host, user or password)."""
    try:
        return make_url(get_settings().database_url).database
    except Exception:  # noqa: BLE001 - an unparsable URL: the name is unknown, the report goes on
        return None


def _run(name: str, ctx: _Context) -> dict[str, Any]:
    """One measure in its own savepoint with its statement timeout; its failure is its status, never the report's."""
    t0 = time.perf_counter()
    status, error_class, data, decision = "ok", None, None, None
    try:
        with ctx.db.begin_nested():
            ctx.db.execute(text(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}"))
            data, decision = MEASURE_FUNCS[name](ctx)
    except Refused:
        raise
    except DBAPIError as exc:
        # Class and SQLSTATE only, never the traceback: SQLAlchemy's message carries the statement and its parameters
        # (routing-readiness.md §3.7), and in the scratch session those are product code's.
        orig = getattr(exc, "orig", None)
        error_class = type(orig).__name__ if orig is not None else type(exc).__name__
        sqlstate = getattr(orig, "sqlstate", None)
        if sqlstate in _TIMEOUT_STATES:
            status = "timed_out"
            log.warning("routing readiness: measure %s timed out (%s)", name, error_class)
        else:
            status = "error"
            log.error("routing readiness: measure %s failed (%s, sqlstate %s)", name, error_class, sqlstate)
    except Exception as exc:  # noqa: BLE001 - one failed measure must not hide the others
        status, error_class = "error", type(exc).__name__
        log.exception("routing readiness: measure %s failed (%s)", name, error_class)
    return {"status": status, "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)), "error_class": error_class,
            "data": data, "decision": decision}


def report(db: Session, *, measures: Sequence[str] | None = None, days: int = 30, freeze_repeats: int = 10,
           freeze_configs: int = 0, actor: dict[str, Any] | None = None, code_version: str | None = None,
           now: datetime | None = None) -> dict[str, Any]:
    """The routing-readiness report (envelope ``routing-readiness/1``). ``db`` is put in a read-only transaction and
    rolled back at the end; nothing is committed. Raises :class:`Refused` for padding in production or without any
    configuration, ``ValueError`` for parameters outside their bounds."""
    chosen = [m for m in MEASURES if measures is None or m in set(measures)]
    unknown = sorted(set(measures or ()) - set(MEASURES))
    if unknown:
        raise ValueError(f"unknown measure: {', '.join(unknown)}")
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days must be 1-{MAX_DAYS}")
    if not 0 <= freeze_repeats <= MAX_FREEZE_REPEATS:
        raise ValueError(f"freeze_repeats must be 0-{MAX_FREEZE_REPEATS}")
    if not 0 <= freeze_configs <= MAX_FREEZE_CONFIGS:
        raise ValueError(f"freeze_configs must be 0-{MAX_FREEZE_CONFIGS}")
    settings = get_settings()
    if freeze_configs and settings.env == "prod":
        raise Refused("padding_refused_in_prod")
    started = time.perf_counter()
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    ctx = _Context(db=db, now=now, since=since, days=days, freeze_repeats=freeze_repeats, freeze_configs=freeze_configs,
                   weeks=_window_weeks(since, now))
    results: dict[str, Any] = {}
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        db.execute(text(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}"))
        for name in chosen:
            results[name] = _run(name, ctx)
    finally:
        db.rollback()
    run_by = {"via": "api", "user_id": None, "operator": None, **(actor or {})}
    out = {"schema": SCHEMA, "generated_at": now.isoformat().replace("+00:00", "Z"), "env": settings.env,
           "code_version": code_version or settings.code_version, "database": _database_name(),
           "run_by": {k: run_by.get(k) for k in ("via", "user_id", "operator")},
           "window": {"days": days, "from": since.isoformat().replace("+00:00", "Z"),
                      "to": now.isoformat().replace("+00:00", "Z")},
           "measures": results, "elapsed_ms": int(round((time.perf_counter() - started) * 1000))}
    log.info("routing readiness report: measures=%s elapsed_ms=%s", ",".join(chosen), out["elapsed_ms"])
    return out

