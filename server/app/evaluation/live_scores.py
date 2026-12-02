"""Live scores (scoring E4, design §8; AC24 live rows, AC28 / AC30 / AC36 / AC37 pure parts).

Pure and standard library only, beside ``benchmark_metrics`` (whose ``wilson``, ``paired_bootstrap``, ``median`` and
``cost_of`` it reuses): no database, no ``app.models``, no clock. Its inputs are ``score_events`` rows as mappings (the
table arrives with migration ``a1c0ffee0053``; every event copies the kind, policy, origin, production time and model
identity of its result) and, for availability, ended ``eval_jobs`` rows. The scoreboard and routing R4 call the same
functions (parent design §22), so a proposal says what the board says.

* :func:`live_verdict` - the final verdict of one live result from its events (parent design §10.1 rows 2-5): a failed
  check or class ``model_failure`` -> FAILED; else the newest mark no other mark supersedes (``acceptable`` /
  ``not_acceptable``; ``cannot_tell`` and ``skipped`` fall through); else the majority of the reviews flagged
  ``counted`` (``unknown`` and ``invalid`` left out; a tie gives none); else none (``passed_limited`` alone is none).
  Availability classes give none and count as availability; a question (``asked``) gives none and is counted apart.
  Fixed-case results keep ``benchmark_metrics.fixed_verdict`` (the grader alone decides).
* :func:`live_results` - one :class:`LiveResult` per ``result_key`` that has an ``outcome`` event, with its verdict.
* :func:`window_start` - ``max(now - window, the kind's last reset)`` and that reset (the epoch), AC30.
* :func:`live_figures` - the figures per (kind, policy, configuration id, configuration version), never across policies
  (AC36); unknown tokens or a missing price make tokens and cost unknown, never 0 (AC37).
* :func:`rank_live` - the live ranking of one kind and policy (S16): pairwise over subjects where both models have a
  verdict, a bootstrap over subjects, ``not_enough_results`` below the kind's minimum, a single model ranks nothing.
* :func:`labels` - the blind labels A, B, C of a subject's results, ordered by ``sha256(seed:result id)``.

A review's ``counted`` flag is the caller's (E5: a qualified reviewer of another model); E4 passes none, so before E5 a
live verdict rests on check failures and marks. The ``check`` event of a served result already holds the projected check
(conformance and feature check; save-gate-only findings never decide, design §5), so it is read like a redo's.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .benchmark_metrics import (
    AVAILABILITY,
    CLEAR,
    FAILED,
    MIN_TIMES,
    NOT_ENOUGH,
    NOT_SEPARABLE,
    PASSED,
    cost_of,
    median,
    paired_bootstrap,
    wilson,
)

__all__ = ["AVAILABILITY", "BASES", "CLEAR", "FAILED", "LiveResult", "MIN_RESULTS", "NOT_ENOUGH", "NOT_RANKED",
           "NOT_RUN_AVAILABILITY", "NOT_SEPARABLE", "PASSED", "Verdict", "current_mark", "labels", "live_figures",
           "live_results", "live_verdict", "rank_live", "window_start"]

#: ``score_events.event_type`` values (``models.SCORE_EVENT_TYPES``; ``tests/test_eval_live_migration.py`` pins the three lists).
EVENT_TYPES = ("outcome", "check", "mark", "review", "reset")
#: ``score_events.mark_value`` values: the first two decide, the others fall through.
MARK_VALUES = ("acceptable", "not_acceptable", "cannot_tell", "skipped")
#: A review's verdict (E5); ``unknown`` and ``invalid`` never count.
REVIEW_VERDICTS = ("pass", "fail", "unknown", "invalid")
#: Where a verdict came from (``availability``, ``asked``: no verdict, counted apart; ``unjudged``: no verdict yet).
BASES = ("check", "mark", "review", "unjudged", "availability", "asked")
#: ``eval_jobs.not_run_reason`` values that count as the named model's availability (``evaluation-queue.md`` §3.7, plus
#: E4's ``over_budget``: the request does not fit the redo model's limits). ``yielded``, ``settings_off``,
#: ``model_removed``, ``uncommitted_base``, ``inputs_unavailable`` and ``test_jobs_disabled`` say nothing of the model.
NOT_RUN_AVAILABILITY = ("max_wait", "model_unavailable", "over_budget")
#: The default of ``eval_kinds.min_results``: judged results (figures) or judged pairs (ranking) below it are "not
#: enough results".
MIN_RESULTS = 20
#: The window an administrator may set (``eval_kinds.window_s``): 1 hour to 30 days (AC30).
WINDOW_MIN_S, WINDOW_MAX_S = 3600, 2592000
NOT_RANKED = "not_ranked"
OK = "ok"


# --- one result ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Verdict:
    """``verdict``: PASSED, FAILED or None; ``basis``: one of :data:`BASES`."""

    verdict: str | None
    basis: str


def _order(event: Mapping[str, Any]) -> tuple:
    """Newest last: ``occurred_at`` (an event without one sorts first), then the idempotency key and id (a stable tie)."""
    when = event.get("occurred_at")
    return (when is not None, when if when is not None else 0, str(event.get("idempotency_key") or ""),
            str(event.get("id") or ""))


def _newest(events: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    return max(events, key=_order, default=None)


def _of_type(events: Iterable[Mapping[str, Any]], event_type: str) -> list[Mapping[str, Any]]:
    return [e for e in events if e.get("event_type") == event_type]


def current_mark(events: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The newest ``mark`` event of a result that no other mark of it names in ``supersedes_id``; None without a mark."""
    marks = _of_type(events, "mark")
    replaced = {str(m["supersedes_id"]) for m in marks if m.get("supersedes_id") is not None}
    return _newest(m for m in marks if m.get("id") is None or str(m["id"]) not in replaced)


def live_verdict(events: Iterable[Mapping[str, Any]]) -> Verdict:
    """The final verdict of one live result from its events (parent design §10.1 rows 2-5; AC24). The class and status
    are the ``outcome`` event's, the check status the ``check`` event's."""
    evs = list(events)
    outcome = _newest(_of_type(evs, "outcome")) or {}
    check = _newest(_of_type(evs, "check")) or {}
    klass = outcome.get("outcome_class")
    if klass in AVAILABILITY:
        return Verdict(None, "availability")
    if outcome.get("status") == "asked" or klass == "needs_clarification":
        return Verdict(None, "asked")
    if klass == "model_failure" or check.get("check_status") == "failed":
        return Verdict(FAILED, "check")
    mark = current_mark(evs)
    if mark is not None and mark.get("mark_value") in ("acceptable", "not_acceptable"):
        return Verdict(PASSED if mark["mark_value"] == "acceptable" else FAILED, "mark")
    votes = [e.get("verdict") for e in _of_type(evs, "review") if e.get("counted") is True]
    passes, fails = votes.count("pass"), votes.count("fail")
    if passes != fails:
        return Verdict(PASSED if passes > fails else FAILED, "review")
    return Verdict(None, "unjudged")


@dataclass(frozen=True)
class LiveResult:
    """One live result as its events describe it (the ``outcome`` event's copies; the ``check`` event's status)."""

    result_key: str
    subject_key: str | None
    origin: str | None
    kind: str | None
    policy: str | None
    produced_at: Any
    config_id: str | None
    config_version: int | None
    provider: str | None
    model_id_reported: str | None
    status: str | None
    outcome_class: str | None
    check_status: str | None
    check_scope: str | None
    tokens_in: int | None
    tokens_out: int | None
    wall_ms: float | None
    verdict: Verdict

    @property
    def identity(self) -> tuple[str | None, int | None]:
        return self.config_id, self.config_version


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def live_results(events: Iterable[Mapping[str, Any]]) -> list[LiveResult]:
    """One result per ``result_key`` that has an ``outcome`` event (written with the result in one transaction), in
    ``result_key`` order. ``reset`` events and events without a result key are not results."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for e in events:
        if e.get("event_type") != "reset" and e.get("result_key") is not None:
            groups[str(e["result_key"])].append(e)
    out = []
    for key in sorted(groups):
        evs = groups[key]
        outcome = _newest(_of_type(evs, "outcome"))
        if outcome is None:
            continue
        check = _newest(_of_type(evs, "check")) or {}
        version = outcome.get("config_version")
        out.append(LiveResult(
            result_key=key, subject_key=_str(outcome.get("subject_key")), origin=outcome.get("origin"),
            kind=outcome.get("kind"), policy=outcome.get("execution_policy"), produced_at=outcome.get("result_produced_at"),
            config_id=_str(outcome.get("model_config_id")), config_version=None if version is None else int(version),
            provider=outcome.get("provider"), model_id_reported=outcome.get("model_id_reported"),
            status=outcome.get("status"), outcome_class=outcome.get("outcome_class"),
            check_status=check.get("check_status"), check_scope=check.get("check_scope"),
            tokens_in=outcome.get("tokens_in"), tokens_out=outcome.get("tokens_out"), wall_ms=outcome.get("wall_ms"),
            verdict=live_verdict(evs)))
    return out


# --- window and epoch (AC30) ---------------------------------------------------------------------------------------------

def window_start(now: datetime, window_s: int, resets: Iterable[Mapping[str, Any]] = (), *,
                 kind: str | None = None) -> tuple[datetime, Mapping[str, Any] | None]:
    """``(start, reset)``: live figures count results produced at or after ``start`` = ``max(now - window_s, the newest
    reset)``; ``reset`` is the kind's newest ``reset`` event (the epoch), None without one. ``kind`` keeps only that
    kind's resets. A window outside 1 hour to 30 days is refused (``ValueError``)."""
    if isinstance(window_s, bool) or not isinstance(window_s, int) or not WINDOW_MIN_S <= window_s <= WINDOW_MAX_S:
        raise ValueError(f"window_s {window_s!r} is outside {WINDOW_MIN_S}-{WINDOW_MAX_S}")
    start = now - timedelta(seconds=window_s)
    reset = _newest(r for r in resets if r.get("event_type", "reset") == "reset" and r.get("occurred_at") is not None
                    and (kind is None or r.get("kind") == kind))
    if reset is not None and reset["occurred_at"] > start:
        start = reset["occurred_at"]
    return start, reset


def _inside(when: Any, since: Any, until: Any) -> bool:
    if since is None and until is None:
        return True
    if when is None:
        return False
    return (since is None or when >= since) and (until is None or when < until)


# --- figures (parent design §10.2, live rows) ----------------------------------------------------------------------------

def _rate(count: int, of: int, min_results: int) -> dict[str, Any]:
    iv = wilson(count, of)
    return {"count": count, "of": of, "rate": (count / of) if of else None, "wilson": list(iv) if iv else None,
            "state": OK if of >= min_results else NOT_ENOUGH}


def _tokens(results: list[LiveResult]) -> dict[str, Any]:
    tin = None if any(r.tokens_in is None for r in results) else sum(int(r.tokens_in) for r in results)  # type: ignore[arg-type]
    tout = None if any(r.tokens_out is None for r in results) else sum(int(r.tokens_out) for r in results)  # type: ignore[arg-type]
    return {"in": tin, "out": tout, "status": "known" if tin is not None and tout is not None else "unknown"}


def _time(results: list[LiveResult]) -> dict[str, Any]:
    walls = [float(r.wall_ms) for r in results if r.wall_ms is not None]
    return {"median_wall_ms": median(walls) if len(walls) >= MIN_TIMES else None, "timed": len(walls)}


def _key(kind: Any, policy: Any, config_id: Any, version: Any) -> tuple[str, str, str, str]:
    return (str(kind), str(policy), str(config_id), str(version))


def live_figures(events: Iterable[Mapping[str, Any]], *, jobs: Iterable[Mapping[str, Any]] = (), since: Any = None,
                 until: Any = None, prices: Mapping[str, Mapping[str, Any]] | None = None,
                 min_results: int = MIN_RESULTS) -> list[dict[str, Any]]:
    """The live figures of every (kind, policy, configuration id, configuration version) with a result produced in
    ``[since, until)`` or a counted ``not_run`` job that ended in it; never across policies (AC36).

    ``jobs``: ended ``eval_jobs`` rows as mappings with ``task_kind``, ``execution_policy``, ``model_config_id``,
    ``config_version`` (the caller's: the snapshot's, else the configuration's), ``not_run_reason`` and ``finished_at``;
    only the reasons of :data:`NOT_RUN_AVAILABILITY` count. ``prices``: configuration id -> its newest price
    (``in_fen_per_mtok`` / ``out_fen_per_mtok``); a missing price or an unknown token count makes the cost unknown.

    Per group: results (served / extra), availability (classes and ``not_run`` reasons), asked, the check-fail rate
    (FAILED by check / results outside availability and questions), the judged, marked and reviewed pass rates
    (PASSED / judged by a mark or a counted review), coverage (judged by a mark or review / results that passed or were
    unknown at the check), limited passes, served and evaluation tokens and cost, the median wall time of served and of
    redo results (the board says they are timed from node start and from claim) and the verdicts by basis. A rate whose
    denominator is below ``min_results`` says ``not_enough_results``; its numbers stay."""
    if min_results < 1:
        raise ValueError("min_results is at least 1")
    price_of = {str(k): v for k, v in (prices or {}).items()}
    groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def group(kind: Any, policy: Any, config_id: Any, version: Any) -> dict[str, Any]:
        key = _key(kind, policy, config_id, version)
        if key not in groups:
            groups[key] = {"kind": kind, "policy": policy, "config_id": _str(config_id),
                           "config_version": None if version is None else int(version), "results": [],
                           "not_run": defaultdict(int)}
        return groups[key]

    for r in live_results(events):
        if _inside(r.produced_at, since, until):
            group(r.kind, r.policy, r.config_id, r.config_version)["results"].append(r)
    for j in jobs:
        if j.get("not_run_reason") in NOT_RUN_AVAILABILITY and _inside(j.get("finished_at"), since, until):
            group(j.get("task_kind"), j.get("execution_policy"), j.get("model_config_id"),
                  j.get("config_version"))["not_run"][j["not_run_reason"]] += 1

    out = []
    for key in sorted(groups):
        g = groups[key]
        rs: list[LiveResult] = g["results"]
        bases: dict[str, int] = dict.fromkeys(BASES, 0)
        for r in rs:
            bases[r.verdict.basis] += 1
        classes: dict[str, int] = defaultdict(int)
        for r in rs:
            if r.verdict.basis == "availability":
                classes[str(r.outcome_class)] += 1
        quality = [r for r in rs if r.verdict.basis not in ("availability", "asked")]
        judged = [r for r in quality if r.verdict.basis in ("mark", "review")]
        marked = [r for r in judged if r.verdict.basis == "mark"]
        reviewed = [r for r in judged if r.verdict.basis == "review"]
        not_failed = [r for r in quality if r.verdict.basis != "check"]
        served = [r for r in rs if r.origin == "served"]
        extra = [r for r in rs if r.origin == "extra"]
        price = price_of.get(g["config_id"]) if g["config_id"] is not None else None
        tokens = {"served": _tokens(served), "evaluation": _tokens(extra)}
        cost = {name: dict(zip(("fen", "status"), cost_of(t["in"], t["out"], price), strict=True))
                for name, t in tokens.items()}
        not_run = dict(sorted(g["not_run"].items()))
        out.append({
            "kind": g["kind"], "policy": g["policy"], "config_id": g["config_id"], "config_version": g["config_version"],
            "providers": sorted({r.provider for r in rs if r.provider}),
            "model_ids_reported": sorted({r.model_id_reported for r in rs if r.model_id_reported}),
            "results": len(rs), "served": len(served), "extra": len(extra),
            "availability": {"classes": dict(sorted(classes.items())), "not_run": not_run,
                             "total": sum(classes.values()) + sum(not_run.values())},
            "asked": bases["asked"],
            "check_fail_rate": _rate(bases["check"], len(quality), min_results),
            "judged_pass_rate": _rate(sum(1 for r in judged if r.verdict.verdict == PASSED), len(judged), min_results),
            "marked_pass_rate": _rate(sum(1 for r in marked if r.verdict.verdict == PASSED), len(marked), min_results),
            "reviewed_pass_rate": _rate(sum(1 for r in reviewed if r.verdict.verdict == PASSED), len(reviewed),
                                        min_results),
            "coverage": {"judged": len(judged), "of": len(not_failed),
                         "share": (len(judged) / len(not_failed)) if not_failed else None},
            "limited_passes": sum(1 for r in quality if r.verdict.basis == "unjudged"
                                  and r.check_status == "passed_limited"),
            "tokens": tokens, "cost": cost,
            "time": {"served": _time(served), "evaluation": _time(extra)},
            "verdicts": bases,
        })
    return out


# --- the live ranking (parent design §10.3 (2), S16) ---------------------------------------------------------------------

def _identity_key(identity: tuple[str | None, int | None]) -> str:
    return f"{identity[0]}@{identity[1]}"


def _identity_out(identity: tuple[str | None, int | None], current: Mapping[str, int]) -> dict[str, Any]:
    now = current.get(str(identity[0])) if identity[0] is not None else None
    return {"config_id": identity[0], "config_version": identity[1],
            "earlier_version": None if now is None else (identity[1] != int(now))}


def _pair(subjects: Mapping[str, Mapping[str, str | None]], a: str, b: str, *, min_results: int, seed: int,
          resamples: int) -> dict[str, Any]:
    """d(s) = +1 when ``a`` PASSED and ``b`` FAILED, -1 for the reverse, 0 otherwise, over the subjects where both have
    a verdict; the bootstrap interval of the mean d over subjects and the pair's state."""
    diffs: dict[str, float] = {}
    for subject, verdicts in subjects.items():
        va, vb = verdicts.get(a), verdicts.get(b)
        if va is None or vb is None:
            continue
        diffs[subject] = 1.0 if (va, vb) == (PASSED, FAILED) else -1.0 if (va, vb) == (FAILED, PASSED) else 0.0
    out: dict[str, Any] = {"a": a, "b": b, "pairs": len(diffs)}
    if len(diffs) < min_results:
        out.update(mean=(sum(diffs.values()) / len(diffs)) if diffs else None, interval=None, state=NOT_ENOUGH,
                   leader=None)
        return out
    mean, lo, hi = paired_bootstrap(diffs, seed=seed, resamples=resamples)
    leader = a if lo > 0 else b if hi < 0 else None
    out.update(mean=mean, interval=[lo, hi], state=CLEAR if leader else NOT_SEPARABLE, leader=leader)
    return out


def rank_live(events: Iterable[Mapping[str, Any]], *, kind: str, policy: str, since: Any = None, until: Any = None,
              min_results: int = MIN_RESULTS, current_versions: Mapping[str, int] | None = None,
              reset: Mapping[str, Any] | None = None, seed: int = 0, resamples: int = 2000) -> dict[str, Any]:
    """The live ranking of ``kind`` under ``policy`` over results produced in ``[since, until)`` (S16; one function for
    the board and routing R4, parent design §22).

    Identities are (configuration id, configuration version); ``current_versions`` (configuration id -> its current
    version) flags evidence of an earlier version (``earlier_version``; None when the configuration is not given). The
    candidate is the identity with the highest judged pass rate among those with at least ``min_results`` judged
    results (a rate the board shows as "not enough results" picks no leader; ties: more judged results, then the
    identity). Each other identity is paired with it over the subjects where both have a verdict. State:
    ``not_ranked`` without a result; ``not_enough_results`` for a single model (it ranks nothing), without a candidate,
    or when no pair reaches ``min_results`` judged pairs; ``clear`` when every pair that reaches it has an interval
    that excludes 0 in the candidate's favour (``leader`` set only then); else ``not_separable``. A pair below the
    minimum is left out only when its other identity has no rate of its own; a rival with a rate but too few pairs with
    the candidate has no interval, so nothing is clear over it: ``not_enough_results`` (design section 8, "every interval
    against it excludes 0"; Review G1). ``reset`` is the epoch the window starts from (:func:`window_start`), returned
    as given."""
    if min_results < 1:
        raise ValueError("min_results is at least 1")
    current = {str(k): v for k, v in (current_versions or {}).items()}
    results = [r for r in live_results(events)
               if r.kind == kind and r.policy == policy and _inside(r.produced_at, since, until)]
    by_identity: dict[tuple[str | None, int | None], list[LiveResult]] = defaultdict(list)
    for r in results:
        by_identity[r.identity].append(r)
    keys = {_identity_key(i): i for i in by_identity}

    identities = []
    rates: dict[str, tuple[float, int]] = {}
    for key in sorted(keys):
        rs = by_identity[keys[key]]
        bases = dict.fromkeys(BASES, 0)
        for r in rs:
            bases[r.verdict.basis] += 1
        judged = [r for r in rs if r.verdict.basis in ("mark", "review")]
        passed = sum(1 for r in judged if r.verdict.verdict == PASSED)
        if len(judged) >= min_results:
            rates[key] = (passed / len(judged), len(judged))
        identities.append({"key": key, **_identity_out(keys[key], current), "results": len(rs),
                           "with_verdict": sum(1 for r in rs if r.verdict.verdict is not None),
                           "passed": sum(1 for r in rs if r.verdict.verdict == PASSED),
                           "failed": sum(1 for r in rs if r.verdict.verdict == FAILED),
                           "verdicts": bases,
                           "judged_pass_rate": _rate(passed, len(judged), min_results)})

    out: dict[str, Any] = {"kind": kind, "policy": policy, "since": since, "until": until, "reset": reset,
                           "min_results": min_results, "seed": seed, "resamples": resamples,
                           "identities": identities, "candidate": None, "leader": None, "pairs": [],
                           "single_model": len(keys) == 1}
    if not keys:
        return {**out, "state": NOT_RANKED}
    if len(keys) < 2 or not rates:  # a single model ranks nothing; without a candidate nothing leads
        return {**out, "state": NOT_ENOUGH}
    candidate = sorted(rates, key=lambda k: (-rates[k][0], -rates[k][1], k))[0]
    subjects: dict[str, dict[str, str | None]] = defaultdict(dict)
    for key, identity in keys.items():
        for r in sorted(by_identity[identity], key=lambda r: r.result_key):
            if r.subject_key is not None:
                subjects[r.subject_key].setdefault(key, r.verdict.verdict)
    pairs = [_pair(subjects, candidate, other, min_results=min_results, seed=seed, resamples=resamples)
             for other in sorted(keys) if other != candidate]
    enough = [p for p in pairs if p["state"] != NOT_ENOUGH]
    unpaired = [p for p in pairs if p["state"] == NOT_ENOUGH and p["b"] in rates]  # a rated rival without an interval
    state = (NOT_ENOUGH if not enough or unpaired else
             CLEAR if all(p["leader"] == candidate for p in enough) else NOT_SEPARABLE)
    return {**out, "state": state, "candidate": candidate, "leader": candidate if state == CLEAR else None,
            "pairs": pairs}


# --- blind labels (design §7) --------------------------------------------------------------------------------------------

def _label(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    out, n = "", index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def labels(seed: int, result_ids: Iterable[Any]) -> dict[str, str]:
    """``{result id: label}``: the results ordered by ``sha256("<seed>:<result id>")`` (then the id), labelled A, B, C...
    The order depends only on the seed and the ids, never on the input order or on which result served."""
    ids = sorted({str(r) for r in result_ids},
                 key=lambda r: (hashlib.sha256(f"{seed}:{r}".encode()).hexdigest(), r))
    return {r: _label(i) for i, r in enumerate(ids)}
