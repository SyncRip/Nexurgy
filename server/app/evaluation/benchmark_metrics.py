"""Benchmark metrics over result lines (E3 design §8; AC24 fixed rows, AC29, AC36, AC37).

Pure and standard library only: the benchmark report imports it from a checkout with no database and no API
dependencies. Its inputs are the result lines of a run's ``results.jsonl`` (design §3.3). The live rows (marks, peer
reviews, epochs) arrive with E4 and E5.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

PASSED, FAILED = "PASSED", "FAILED"
#: ``models.OUTCOME_CLASSES`` (a test pins the two together).
OUTCOME_CLASSES = ("ok", "model_failure", "provider_failure", "system_failure", "stopped_by_user", "budget_stop",
                   "needs_clarification", "not_run")
#: Classes that say nothing about the model: availability, never in a pass rate's denominator.
AVAILABILITY = ("provider_failure", "system_failure", "stopped_by_user", "budget_stop", "not_run")
#: Classes in a pass rate's denominator (a question in Turbo is the model's: counted, never passed).
JUDGED = ("ok", "model_failure", "needs_clarification")
Z95 = 1.96
MIN_CASES = 10
MIN_TIMES = 5
CLEAR, NOT_SEPARABLE, NOT_ENOUGH = "clear", "not_separable", "not_enough_results"


class MetricsError(ValueError):
    """A refusal; ``code`` is one of ``policy_mismatch``, ``kind_mismatch``, ``simulated_mixed``, ``totals_mismatch``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


# --- repairs (P1 design §10.2) -------------------------------------------------------------------------------------------

#: The repair kinds a result step counts (``repair`` trace steps of the modeling agent, by ``detail.reason``).
REPAIR_KINDS = ("validation", "build", "check", "check_error")


def step_repairs(model_steps: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """``{kind: n}`` for every kind of :data:`REPAIR_KINDS`: the ``repair`` steps of one ``design()`` result (its
    ``steps``, as dicts) by ``detail.reason``; other reasons (a drawing route's source review) are not counted."""
    out = dict.fromkeys(REPAIR_KINDS, 0)
    for s in model_steps:
        reason = (s.get("detail") or {}).get("reason") if s.get("kind") == "repair" else None
        if reason in out:
            out[reason] += 1
    return out


def result_repairs(result: Mapping[str, Any]) -> dict[str, int] | None:
    """The sum of a result's step ``repairs``; None when no step carries the key (a run recorded before it existed, or
    an attempt that ended before any ``design()`` result)."""
    steps = [s.get("repairs") for s in result.get("steps") or [] if isinstance(s, Mapping)]
    counted = [r for r in steps if isinstance(r, Mapping)]
    if not counted:
        return None
    return {k: sum(int(r.get(k) or 0) for r in counted) for k in REPAIR_KINDS}


def repair_figures(results: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Results with at least one check repair, cases with at least one such result, and the mean repairs per result by
    kind, over the results that carry repair counts (``counted``; ``not_counted`` the others)."""
    results = list(results)
    per = [(r, result_repairs(r)) for r in results]
    counted = [(r, c) for r, c in per if c is not None]
    with_check = [r for r, c in counted if c["check"] > 0]
    cases = sorted({str(r.get("case_key")) for r, _ in counted})
    n = len(counted)
    return {"counted": n, "not_counted": len(results) - n, "with_check_repair": len(with_check),
            "cases": len(cases), "cases_with_check_repair": len({str(r.get("case_key")) for r in with_check}),
            "mean": {k: (sum(c[k] for _, c in counted) / n if n else None) for k in REPAIR_KINDS}}


# --- one result ----------------------------------------------------------------------------------------------------------

def fixed_verdict(result: Mapping[str, Any]) -> str | None:
    """PASSED / FAILED / None of one fixed-case result: a valid grade decides (``unknown`` is no verdict, not passed); with
    no grade a model failure is FAILED; any other class gives no verdict. The product's own check never decides."""
    grade = result.get("grade")
    if isinstance(grade, Mapping) and grade.get("verdict") in ("pass", "fail", "unknown"):
        return {"pass": PASSED, "fail": FAILED}.get(grade["verdict"])
    if result.get("outcome_class") == "model_failure":
        return FAILED
    return None


def newest(results: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The newest attempt of each ``result_key`` (the result); earlier attempts only count in the run's spend."""
    best: dict[str, Mapping[str, Any]] = {}
    for r in results:
        key = r["result_key"]
        if key not in best or int(r.get("attempt") or 1) >= int(best[key].get("attempt") or 1):
            best[key] = r
    return sorted(best.values(), key=lambda r: (r.get("case_key") or "", int(r.get("repeat") or 0)))


# --- intervals -----------------------------------------------------------------------------------------------------------

def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """The Wilson score interval of ``k`` successes in ``n``; None when ``n`` is 0."""
    if n <= 0:
        return None
    p = k / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - half) / (1 + z * z / n)), min(1.0, (centre + half) / (1 + z * z / n))


def _percentile(sorted_values: list[float], q: float) -> float:
    """Nearest rank."""
    rank = max(1, math.ceil(q / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def paired_bootstrap(diffs: Mapping[str, float], *, seed: int = 0, resamples: int = 2000) -> tuple[float, float, float]:
    """(mean, 2.5th, 97.5th percentile) of the mean of the per-case differences, resampled with replacement. Keys are
    sorted first, so the same differences and seed give the same interval whatever their order."""
    if not diffs:
        raise ValueError("no paired case")
    values = [diffs[k] for k in sorted(diffs)]
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    return sum(values) / n, _percentile(means, 2.5), _percentile(means, 97.5)


# --- figures of one run --------------------------------------------------------------------------------------------------

def median(values: Iterable[float]) -> float | None:
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return float(v[mid]) if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def cost_of(tokens_in: int | None, tokens_out: int | None, price: Mapping[str, Any] | None) -> tuple[int | None, str]:
    """Cost in fen at a per-million-token price; ``(None, "unknown")`` when a count or the price is missing, never 0."""
    if tokens_in is None or tokens_out is None or not price:
        return None, "unknown"
    pin, pout = price.get("in_fen_per_mtok"), price.get("out_fen_per_mtok")
    if pin is None or pout is None:
        return None, "unknown"
    return int(math.ceil(tokens_in * float(pin) / 1e6 + tokens_out * float(pout) / 1e6)), "known"


def _sum_known(values: list[int | None]) -> int | None:
    return None if any(v is None for v in values) else sum(int(v) for v in values)  # type: ignore[arg-type]


def _rate(passed: int, judged: int) -> dict[str, Any]:
    iv = wilson(passed, judged)
    return {"passed": passed, "judged": judged, "rate": (passed / judged) if judged else None,
            "wilson": list(iv) if iv else None}


def run_figures(results: Iterable[Mapping[str, Any]], *, expected: int | None = None,
                price: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The figures of one run (design §8.2): pass rate over the ranked cases with its Wilson interval, availability by
    class and code, questions, per-case pass shares, the product's check-fail rate (apart), calls, tokens, cost and
    times. Smoke cases are reported apart and never enter a ranked pass rate. ``expected`` (cases x k) counts results
    never written as ``not_run``."""
    rows = newest(results)
    out: dict[str, Any] = {}
    for group, members in (("ranked", [r for r in rows if r.get("class", "ranked") != "smoke"]),
                           ("smoke", [r for r in rows if r.get("class") == "smoke"])):
        if group == "smoke" and not members:
            continue
        verdicts = [fixed_verdict(r) for r in members]
        judged = [r for r in members if r.get("outcome_class") in JUDGED]
        passed = sum(1 for r, v in zip(members, verdicts, strict=True) if v == PASSED and r.get("outcome_class") in JUDGED)
        by_case: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for r in members:
            by_case[r["case_key"]].append(r)
        cases = {}
        for key, rs in sorted(by_case.items()):
            j = [r for r in rs if r.get("outcome_class") in JUDGED]
            p = sum(1 for r in j if fixed_verdict(r) == PASSED)
            cases[key] = {"results": len(rs), **_rate(p, len(j)),
                          "availability": sum(1 for r in rs if r.get("outcome_class") in AVAILABILITY)}
        checked = [r for r in members if r.get("check_status") in ("passed", "passed_limited", "failed")]
        out[group] = {"results": len(members), **_rate(passed, len(judged)), "cases": cases,
                      "asked": sum(1 for r in members if r.get("outcome_class") == "needs_clarification"
                                   or r.get("status") == "asked"),
                      "check_failed": {"failed": sum(1 for r in checked if r.get("check_status") == "failed"),
                                       "checked": len(checked)}}
    availability: dict[str, int] = defaultdict(int)
    codes: dict[str, int] = defaultdict(int)
    for r in rows:
        if r.get("outcome_class") in AVAILABILITY:
            availability[r["outcome_class"]] += 1
            codes[str(r.get("error_code") or "no_code")] += 1
    missing = max(0, (expected or 0) - len(rows))
    if missing:
        availability["not_run"] += missing
    tokens_in = _sum_known([r.get("tokens_in") for r in rows])
    tokens_out = _sum_known([r.get("tokens_out") for r in rows])
    cost, cost_status = cost_of(tokens_in, tokens_out, price) if rows else (None, "unknown")
    walls = [float(r["wall_ms"]) for r in rows if r.get("wall_ms") is not None]
    shares = [float(r["model_ms"]) / float(r["wall_ms"]) for r in rows
              if r.get("model_ms") is not None and r.get("wall_ms")]
    calls = [int(r.get("calls") or 0) for r in rows]
    out.update({
        "expected": expected, "results": len(rows), "availability": dict(sorted(availability.items())),
        "availability_codes": dict(sorted(codes.items())),
        "calls": {"total": sum(calls), "median_per_result": median(calls)},
        "tokens": {"in": tokens_in, "out": tokens_out, "status": "known" if tokens_in is not None and
                   tokens_out is not None else "unknown"},
        "cost": {"fen": cost, "status": cost_status},
        "time": {"median_wall_ms": median(walls) if len(walls) >= MIN_TIMES else None,
                 "median_model_share": median(shares) if len(shares) >= MIN_TIMES else None, "results_timed": len(walls)},
    })
    return out


# --- comparing runs ------------------------------------------------------------------------------------------------------

def _shares(results: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str, str], float]:
    """Per case (key, inputs sha256, truth sha256): pass share over its results outside availability."""
    groups: dict[tuple[str, str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in newest(results):
        if r.get("class", "ranked") == "smoke" or r.get("outcome_class") not in JUDGED:
            continue
        groups[(r["case_key"], str(r.get("inputs_sha256")), str(r.get("truth_sha256")))].append(r)
    return {k: sum(1 for r in rs if fixed_verdict(r) == PASSED) / len(rs) for k, rs in groups.items()}


def compare_runs(a: Iterable[Mapping[str, Any]], b: Iterable[Mapping[str, Any]], *, seed: int = 0,
                 resamples: int = 2000, min_cases: int = MIN_CASES, names: tuple[str, str] = ("A", "B")) -> dict[str, Any]:
    """Two runs paired by case: d(c) = pass share of A - pass share of B on the cases both judged with the same inputs
    and truth; the paired bootstrap interval of the mean d and the state (design §8.3). Cases whose inputs or truth
    differ between the runs are listed apart, never paired."""
    sa, sb = _shares(a), _shares(b)
    keys_a, keys_b = {k[0]: k for k in sa}, {k[0]: k for k in sb}
    common = sorted(k for k in keys_a if k in keys_b and keys_a[k] == keys_b[k])
    differ = sorted(k for k in keys_a if k in keys_b and keys_a[k] != keys_b[k])
    diffs = {k: sa[keys_a[k]] - sb[keys_b[k]] for k in common}
    out: dict[str, Any] = {"runs": list(names), "cases": {k: {"a": sa[keys_a[k]], "b": sb[keys_b[k]], "d": diffs[k]}
                                                         for k in common},
                           "not_paired_inputs_differ": differ,
                           "only_in_a": sorted(set(keys_a) - set(keys_b)), "only_in_b": sorted(set(keys_b) - set(keys_a)),
                           "seed": seed, "resamples": resamples, "min_cases": min_cases}
    if len(common) < min_cases:
        out.update(mean=(sum(diffs.values()) / len(diffs)) if diffs else None, interval=None, state=NOT_ENOUGH, leader=None)
        return out
    mean, lo, hi = paired_bootstrap(diffs, seed=seed, resamples=resamples)
    leader = names[0] if lo > 0 else names[1] if hi < 0 else None
    out.update(mean=mean, interval=[lo, hi], state=CLEAR if leader else NOT_SEPARABLE, leader=leader)
    return out


def rank_runs(runs: Mapping[str, Iterable[Mapping[str, Any]]], *, seed: int = 0, resamples: int = 2000,
              min_cases: int = MIN_CASES) -> dict[str, Any]:
    """The leader by mean pass share over each run's judged cases; ``clear`` only when its interval against every other
    run excludes 0 (and each pair has enough common cases)."""
    lists = {name: list(rs) for name, rs in runs.items()}
    means = {}
    for name, rs in lists.items():
        shares = _shares(rs)
        means[name] = (sum(shares.values()) / len(shares)) if shares else None
    ranked = sorted((n for n in means if means[n] is not None), key=lambda n: (-means[n], n))
    if len(ranked) < 2:
        return {"order": ranked, "means": means, "leader": None, "state": NOT_ENOUGH, "pairs": {}}
    leader = ranked[0]
    pairs = {other: compare_runs(lists[leader], lists[other], seed=seed, resamples=resamples, min_cases=min_cases,
                                 names=(leader, other)) for other in ranked[1:]}
    states = {p["state"] for p in pairs.values()}
    state = (NOT_ENOUGH if NOT_ENOUGH in states else
             CLEAR if all(p["leader"] == leader for p in pairs.values()) else NOT_SEPARABLE)
    return {"order": ranked, "means": means, "leader": leader if state == CLEAR else None, "state": state, "pairs": pairs}


def same_or_refuse(values: Mapping[str, Any], code: str) -> Any:
    """The one value every run shares (policy, kind, simulated); ``MetricsError(code)`` when they differ."""
    distinct = {repr(v) for v in values.values()}
    if len(distinct) > 1:
        raise MetricsError(code, ", ".join(f"{k}={v!r}" for k, v in sorted(values.items())))
    return next(iter(values.values()), None)
