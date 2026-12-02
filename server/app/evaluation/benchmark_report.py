"""The benchmark report (E3 design §9): figures of one run, or a comparison of several, read from run directories only.

Standard library only (plus ``benchmark_files`` and ``benchmark_metrics``, both standard library only): it runs from a
checkout on any Python 3.11+ with no database, no Docker and no API dependencies::

    cd server && python -m app.evaluation.benchmark_report <run dir> [<run dir> ...] [--seed 0] [--resamples 2000]
        [--md <file>]

One run: the figures of design §8.2, per case and in total. Two or more: the per-case pass shares, d(c), the paired
bootstrap interval and its state (§8.3; ``rank_runs`` for more than two), a table of what differs between the runs,
speed, tokens and cost. Imported runs (``purpose: imported``) are reported, never paired with ``design()`` runs.

Refusals exit 2 with one JSON line ``{code, detail}`` on stderr: ``policy_mismatch``, ``kind_mismatch``,
``simulated_mixed``, ``unknown_format``, ``totals_mismatch``. The report prints ids, codes and numbers only; an unknown
count or cost prints as ``unknown``, never 0. Runs are ordered by run id, so the output does not depend on the order of
the arguments; the same runs and seed give the same bytes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import benchmark_files as bf
from . import benchmark_metrics as bm

REFUSALS = ("policy_mismatch", "kind_mismatch", "simulated_mixed", "unknown_format", "totals_mismatch")
UNKNOWN = "unknown"
_SHA = re.compile(r"^[0-9a-f]{64}$")


class ReportError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# --- the document: one model, two renderings ----------------------------------------------------------------------------

@dataclass
class Doc:
    blocks: list[tuple[Any, ...]] = field(default_factory=list)

    def h(self, level: int, text: str) -> None:
        self.blocks.append(("h", level, text))

    def p(self, text: str) -> None:
        self.blocks.append(("p", text))

    def table(self, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
        self.blocks.append(("table", [str(h) for h in headers], [[_cell(c) for c in r] for r in rows]))


def _cell(value: Any) -> str:
    return UNKNOWN if value is None else str(value)


def render_text(doc: Doc) -> str:
    out: list[str] = []
    for block in doc.blocks:
        if block[0] == "h":
            _, level, text = block
            out += [text, ("=" if level <= 1 else "-") * len(text)] if level <= 2 else [f"[{text}]"]
        elif block[0] == "p":
            out.append(block[1])
        else:
            _, headers, rows = block
            widths = [max(len(r[i]) for r in [headers, *rows]) for i in range(len(headers))]
            line = lambda r: "  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip()  # noqa: E731
            out += [line(headers), line(["-" * w for w in widths]), *[line(r) for r in rows]]
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def render_md(doc: Doc) -> str:
    out: list[str] = []
    esc = lambda c: c.replace("|", "\\|")  # noqa: E731
    for block in doc.blocks:
        if block[0] == "h":
            out.append("#" * min(block[1], 6) + " " + block[2])
        elif block[0] == "p":
            out.append(block[1])
        else:
            _, headers, rows = block
            out.append("| " + " | ".join(esc(h) for h in headers) + " |")
            out.append("|" + "|".join(" --- " for _ in headers) + "|")
            out += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


# --- formatting ----------------------------------------------------------------------------------------------------------

def _f(value: float | None, digits: int = 3) -> str:
    return UNKNOWN if value is None else f"{value:.{digits}f}"


def _signed(value: float | None) -> str:
    if value is None:
        return UNKNOWN
    return "0.000" if abs(value) < 5e-13 else f"{value:+.3f}"


def _ms(value: float | None) -> str:
    return UNKNOWN if value is None else f"{value:.0f}"


def _msu(value: float | None) -> str:
    return UNKNOWN if value is None else f"{value:.0f} ms"


def _interval(iv: Sequence[float] | None) -> str:
    return "none" if not iv else f"[{iv[0]:.3f}, {iv[1]:.3f}]"


def _rate(fig: Mapping[str, Any]) -> str:
    if not fig.get("judged"):
        return f"{fig.get('passed', 0)}/0 (no judged result)"
    return f"{fig['passed']}/{fig['judged']} = {fig['rate']:.3f}, Wilson 95 % {_interval(fig.get('wilson'))}"


def _short(value: Any) -> str:
    if value is None:
        return "absent"
    if isinstance(value, str):
        return value[:12] if _SHA.match(value) else value
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _price(price: Any) -> str:
    if not isinstance(price, Mapping):
        return "none"
    return f"in {_cell(price.get('in_fen_per_mtok'))} / out {_cell(price.get('out_fen_per_mtok'))} fen per Mtok"


def _fen(value: int | None) -> str:
    return UNKNOWN if value is None else f"{value} fen"


def _counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"


# --- reading and refusing ------------------------------------------------------------------------------------------------

def load(paths: Sequence[Path]) -> list[bf.Run]:
    """Read every run directory; the runs come back ordered by run id (then path), whatever the argument order."""
    runs = []
    for path in paths:
        try:
            runs.append(bf.read_run(Path(path)))
        except bf.FilesError as exc:
            raise ReportError(exc.code if exc.code in REFUSALS else "unknown_format", f"{Path(path).name}: {exc}") \
                from None
        except (OSError, ValueError) as exc:
            raise ReportError("unknown_format", f"{Path(path).name}: {type(exc).__name__}") from None
    return sorted(runs, key=lambda r: (r.run_id, str(r.path)))


def check(runs: Sequence[bf.Run]) -> None:
    """One policy, one kind and no simulated run beside a real one (AC36, E3-AC8)."""
    named = {_name(r, runs): r.run for r in runs}
    for key, code in (("execution_policy", "policy_mismatch"), ("kind", "kind_mismatch"),
                      ("simulated", "simulated_mixed")):
        try:
            bm.same_or_refuse({n: (bool(run.get(key)) if key == "simulated" else run.get(key))
                               for n, run in named.items()}, code)
        except bm.MetricsError as exc:
            raise ReportError(exc.code, str(exc).split(": ", 1)[-1]) from None


def _name(run: bf.Run, runs: Sequence[bf.Run]) -> str:
    """The run id's first 8 characters, or the whole id when two runs share them."""
    short = run.run_id[:8]
    return short if sum(1 for r in runs if r.run_id[:8] == short) == 1 else run.run_id


def _imported(run: bf.Run) -> bool:
    return run.run.get("purpose") == "imported"


def _expected(run: Mapping[str, Any]) -> int | None:
    keys, k = run.get("case_keys"), run.get("k")
    return len(keys) * int(k) if isinstance(keys, list) and isinstance(k, int) else None


def _median_of(rows: Sequence[Mapping[str, Any]], key: str, minimum: int = 1) -> tuple[float | None, int]:
    values = [float(r[key]) for r in rows if r.get(key) is not None]
    return (bm.median(values) if len(values) >= minimum else None), len(values)


def _spend(run: bf.Run) -> dict[str, Any]:
    """Every call line of every attempt; an imported run has no call lines and keeps its ledger's spend."""
    if _imported(run) and not run.calls:
        s = run.run.get("spend") or {}
        return {"calls": s.get("calls"), "tokens_in": s.get("tokens_in"), "tokens_out": s.get("tokens_out")}
    return bf.spend(run.calls)


# --- the sections --------------------------------------------------------------------------------------------------------

def _run_header(doc: Doc, run: bf.Run, name: str) -> None:
    r = run.run
    model = r.get("model") or {}
    reported = sorted({m for x in run.results for m in (x.get("model_ids_reported") or [])})
    doc.p(f"run_id {run.run_id}; purpose {_cell(r.get('purpose'))}; arm {_cell(r.get('arm'))}; kind "
          f"{_cell(r.get('kind'))}; policy {_cell(r.get('execution_policy'))}; simulated {bool(r.get('simulated'))}; "
          f"status {_cell(r.get('status'))}; k {_cell(r.get('k'))}; cases {len(r.get('case_keys') or [])}.")
    doc.p(f"Model: provider {_cell(model.get('provider'))}, model id {_cell(model.get('model_id'))}, configuration "
          f"version {_cell(model.get('config_version'))}; reported by the provider: {', '.join(reported) or 'none'}; "
          f"price {_price(r.get('price'))}.")
    if run.cut:
        doc.p("Ignored a last line that did not parse (a write cut short) in: " + ", ".join(sorted(run.cut)) + ".")


def _figures(doc: Doc, run: bf.Run, name: str) -> None:
    r = run.run
    policy = _cell(r.get("execution_policy"))
    results = run.results
    rated = [x for x in results if x.get("grade")] if _imported(run) else results
    fig = bm.run_figures(results, expected=_expected(r), price=r.get("price"))
    judged_fig = bm.run_figures(rated, price=r.get("price")) if _imported(run) else fig
    doc.h(2, f"Run {name} (policy {policy})")
    _run_header(doc, run, name)
    for group in ("ranked", "smoke"):
        if not fig.get(group):
            continue
        g = judged_fig.get(group) or {"passed": 0, "judged": 0, "rate": None, "wilson": None, "asked": 0,
                                      "check_failed": {"failed": 0, "checked": 0}}
        label = "Ranked cases" if group == "ranked" else "Smoke cases (apart, never in a ranked pass rate)"
        line = f"{label}, policy {policy}: results {fig[group]['results']}; pass rate {_rate(g)}"
        if _imported(run):
            not_rated = sum(1 for x in results if not x.get("grade") and (x.get("class") == "smoke") == (group == "smoke"))
            line += f"; not rated {not_rated} (an imported result has a verdict only from its ratings file)"
        doc.p(line + f"; asked {g['asked']}; product check failed {g['check_failed']['failed']}/"
                     f"{g['check_failed']['checked']} (shown apart, never a verdict).")
    doc.p(f"Availability (outside every pass rate), policy {policy}: expected {_cell(fig['expected'])}, results "
          f"{fig['results']}; by "
          f"class: {_counts(fig['availability'])}; by code: {_counts(fig['availability_codes'])}.")
    rep = bm.repair_figures(results)
    if rep["counted"]:  # a run recorded before the per-step repair counts renders as before
        mean = ", ".join(f"{k} {_f(rep['mean'][k])}" for k in bm.REPAIR_KINDS)
        doc.p(f"Repairs, policy {policy}: results with a check repair {rep['with_check_repair']}/{rep['counted']}, cases "
              f"with such a result {rep['cases_with_check_repair']}/{rep['cases']}; mean per result: {mean}; results "
              f"without repair counts {rep['not_counted']}.")
    tokens, cost = fig["tokens"], fig["cost"]
    doc.p(f"Calls, policy {policy}: {fig['calls']['total']} (median {_f(fig['calls']['median_per_result'], 1)} per "
          f"result); tokens in "
          f"{_cell(tokens['in'])}, out {_cell(tokens['out'])}; cost {_fen(cost['fen'])}.")
    short = sum(1 for x in results if x.get("calls_complete") is False)
    if short:
        doc.p(f"Call counts are a lower bound: the source recorded the calls of {short} results incompletely; their "
              f"tokens and model time are unknown.")
    model_ms, _ = _median_of(results, "model_ms", bm.MIN_TIMES)
    doc.p(f"Time, policy {policy}: median wall {_msu(fig['time']['median_wall_ms'])}, median model {_msu(model_ms)}, "
          f"median model "
          f"share {_f(fig['time']['median_model_share'])} over {fig['time']['results_timed']} timed results "
          f"(unknown below {bm.MIN_TIMES}).")
    _cache_and_cad(doc, run, policy)
    s = _spend(run)
    doc.p(f"Spend (every attempt): calls {_cell(s['calls'])}, tokens in {_cell(s['tokens_in'])}, out "
          f"{_cell(s['tokens_out'])}.")
    rows = []
    for group in ("ranked", "smoke"):
        if not fig.get(group):
            continue
        rated_cases = (judged_fig.get(group) or {}).get("cases") or {}
        for key in fig[group]["cases"]:
            c = rated_cases.get(key) or {"passed": 0, "judged": 0, "rate": None, "wilson": None}
            mine = [x for x in results if x.get("case_key") == key]
            wall, n = _median_of(mine, "wall_ms")
            mdl, _ = _median_of(mine, "model_ms")
            rows.append([key, group, len(mine), f"{c['passed']}/{c['judged']}", _f(c["rate"]),
                         _interval(c["wilson"]), sum(1 for x in mine if x.get("outcome_class") in bm.AVAILABILITY),
                         _ms(wall), _ms(mdl), n])
    if rows:
        doc.table(["case", "group", "results", "passed/judged", "share", "Wilson 95 %", "availability",
                   "median wall ms", "median model ms", "timed"], rows)


def _seconds(value: float | None) -> str:
    return UNKNOWN if value is None else f"{value:.3f} s"


def _step_number(step: Mapping[str, Any], *path: str) -> float | None:
    node: Any = step.get("timings")
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    return float(node) if isinstance(node, (int, float)) and not isinstance(node, bool) else None


def _cache_and_cad(doc: Doc, run: bf.Run, policy: str) -> None:
    """Cached input and first-token time (call lines with ``tokens_in_cached``), CAD in-process time (steps with
    ``timings``; task 11-19-modeling-speed-quick-wins). A run recorded before these keys prints neither line."""
    lines = [c for c in run.calls if "tokens_in_cached" in c]
    if lines:
        both = [c for c in lines if c.get("tokens_in_cached") is not None and c.get("tokens_in") is not None]
        total_in = sum(int(c["tokens_in"]) for c in both)
        share = sum(int(c["tokens_in_cached"]) for c in both) / total_in if both and total_in else None
        repair = [c for c in both if c.get("is_repair")]
        repair_in = sum(int(c["tokens_in"]) for c in repair)
        repair_share = sum(int(c["tokens_in_cached"]) for c in repair) / repair_in if repair and repair_in else None
        firsts = [float(c["first_token_ms"]) for c in lines
                  if c.get("status") == "ok" and isinstance(c.get("first_token_ms"), (int, float))]
        first = bm.median(firsts) if len(firsts) >= bm.MIN_TIMES else None
        doc.p(f"Cached input, policy {policy}: cached share of input tokens {_f(share)} over {len(both)} of "
              f"{len(lines)} calls that report it, on repair calls {_f(repair_share)} over {len(repair)}; median time to "
              f"first token {_msu(first)} over {len(firsts)} ok calls (unknown below {bm.MIN_TIMES}). Cost stays at the "
              f"full input price.")
    steps = [st for x in run.results for st in (x.get("steps") or []) if isinstance(st, Mapping) and "timings" in st]
    if not steps:
        return
    built = [st for st in steps if st.get("status") == "built" and isinstance(st.get("timings"), Mapping)]

    def med(values: list[float | None]) -> float | None:
        known = [v for v in values if v is not None]
        return bm.median(known) if len(known) >= bm.MIN_TIMES else None

    export = [None if a is None or b is None else a + b for a, b in
              ((_step_number(st, "stages", "export_mesh", "s"), _step_number(st, "stages", "export_glb", "s"))
               for st in built)]
    repeats = sum(1 for x in run.results if any((_step_number(st, "checks", "repeats") or 0) > 0
                                                for st in (x.get("steps") or []) if isinstance(st, Mapping)))
    doc.p(f"CAD in-process time, policy {policy} (medians over {len(built)} built steps, unknown below {bm.MIN_TIMES}): "
          f"kernel lock held {_seconds(med([_step_number(st, 'lock', 'hold_s') for st in built]))}, checks "
          f"{_seconds(med([_step_number(st, 'stages', 'check', 's') for st in built]))}, mesh + GLB export "
          f"{_seconds(med(export))}, worker jobs {_seconds(med([_step_number(st, 'workers', 'job_s') for st in built]))}, "
          f"waited on the slowest race member "
          f"{_seconds(med([_step_number(st, 'races', 'waited_on_slowest_s') for st in built]))}; results with an exact "
          f"repeat check {repeats}/{len(run.results)}.")


def _flat(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, Mapping):
        for k in sorted(value):
            _flat(f"{prefix}.{k}", value[k], out)
    else:
        out[prefix] = value


def _facts(run: Mapping[str, Any]) -> dict[str, Any]:
    """What a run was measured with: versions, configuration, price, case-set versions (design §9)."""
    out: dict[str, Any] = {}
    versions = run.get("versions") or {}
    out["code_version"] = versions.get("code_version")
    out["code_tree_sha256"] = versions.get("code_tree_sha256")
    _flat("variant", run.get("variant") or {}, out)  # P1 / C1 options; a run without one adds no key
    _flat("prompt_versions", versions.get("prompt_versions") or {}, out)
    _flat("cad_versions", versions.get("cad_versions") or {}, out)
    model = run.get("model") or {}
    for k in ("provider", "model_id", "config_version"):
        out[f"model.{k}"] = model.get(k)
    price = run.get("price")
    out["price"] = _price(price)
    for cs in sorted(run.get("case_sets") or [], key=lambda c: str(c.get("family"))):
        out[f"case_set.{cs.get('family')}"] = f"{cs.get('version')} {_short(cs.get('manifest_sha256'))}"
    return out


def _differences(doc: Doc, runs: Sequence[bf.Run], names: Sequence[str]) -> None:
    facts = [_facts(r.run) for r in runs]
    keys = sorted({k for f in facts for k in f})
    rows = [[k, *[_short(f.get(k)) for f in facts]] for k in keys
            if len({json.dumps(f.get(k), sort_keys=True) for f in facts}) > 1]
    doc.h(3, "What differs between the runs")
    if rows:
        doc.table(["field", *names], rows)
    else:
        doc.p(f"Nothing: the {len(keys)} recorded fields (versions, configuration, price, case sets) are equal.")


def _pair(doc: Doc, cmp: Mapping[str, Any], policy: str) -> None:
    a, b = cmp["runs"]
    rows = [[k, _f(c["a"]), _f(c["b"]), _signed(c["d"]), "+" if c["d"] > 0 else "-" if c["d"] < 0 else "0"]
            for k, c in cmp["cases"].items()]
    doc.h(3, f"{a} against {b} (policy {policy})")
    if rows:
        doc.table(["case", f"share {a}", f"share {b}", "d", "sign"], rows)
    state = cmp["state"] if cmp["state"] != bm.CLEAR else f"clear: {cmp['leader']}"
    doc.p(f"Common cases {len(cmp['cases'])} (minimum {cmp['min_cases']}); mean d {_signed(cmp['mean'])}; paired "
          f"bootstrap 95 % interval {_interval(cmp['interval'])} (seed {cmp['seed']}, {cmp['resamples']} resamples); "
          f"state {state}.")
    for label, keys in ((f"only in {a}", cmp["only_in_a"]), (f"only in {b}", cmp["only_in_b"]),
                        ("not paired, inputs or truth differ", cmp["not_paired_inputs_differ"])):
        if keys:
            doc.p(f"Apart ({label}): {', '.join(keys)}.")


def _speed_and_cost(doc: Doc, runs: Sequence[bf.Run], names: Sequence[str]) -> None:
    doc.h(3, "Speed")
    rows = []
    for run, name in zip(runs, names, strict=True):
        wall, n = _median_of(run.results, "wall_ms", bm.MIN_TIMES)
        mdl, _ = _median_of(run.results, "model_ms", bm.MIN_TIMES)
        rows.append([name, _ms(wall), _ms(mdl), n])
    doc.table(["run", "median wall ms", "median model ms", "timed results"], rows)
    cases = sorted({x["case_key"] for r in runs for x in r.results if x.get("case_key")})
    if cases:
        per = []
        for key in cases:
            row: list[Any] = [key]
            for run in runs:
                mine = [x for x in run.results if x.get("case_key") == key]
                row += [_ms(_median_of(mine, "wall_ms")[0]), _ms(_median_of(mine, "model_ms")[0])]
            per.append(row)
        doc.table(["case", *[f"{n} {c}" for n in names for c in ("wall ms", "model ms")]], per)
    doc.h(3, "Tokens and cost")
    rows = []
    for run, name in zip(runs, names, strict=True):
        fig = bm.run_figures(run.results, price=run.run.get("price"))
        rows.append([name, fig["calls"]["total"], _cell(fig["tokens"]["in"]), _cell(fig["tokens"]["out"]),
                     _fen(fig["cost"]["fen"]), _price(run.run.get("price"))])
    doc.table(["run", "calls", "tokens in", "tokens out", "cost", "price"], rows)


def build(runs: Sequence[bf.Run], *, seed: int = 0, resamples: int = 2000) -> Doc:
    runs = sorted(runs, key=lambda r: (r.run_id, str(r.path)))
    check(runs)
    names = [_name(r, runs) for r in runs]
    policy = _cell(runs[0].run.get("execution_policy")) if runs else UNKNOWN
    doc = Doc()
    doc.h(1, "Benchmark report")
    doc.p(f"Runs {len(runs)}: {', '.join(names)}; policy {policy}; kind {_cell(runs[0].run.get('kind'))}; "
          f"simulated {bool(runs[0].run.get('simulated'))}. Seed {seed}, resamples {resamples}. A pass rate counts "
          f"results of class ok, model_failure and needs_clarification; every other class is availability.")
    doc.h(2, "Runs")
    doc.table(["run", "purpose", "arm", "provider", "model id", "config version", "status", "k", "cases"],
              [[n, _cell(r.run.get("purpose")), _cell(r.run.get("arm")), (r.run.get("model") or {}).get("provider"),
                (r.run.get("model") or {}).get("model_id"), (r.run.get("model") or {}).get("config_version"),
                _cell(r.run.get("status")), _cell(r.run.get("k")), len(r.run.get("case_keys") or [])]
               for r, n in zip(runs, names, strict=True)])
    for run, name in zip(runs, names, strict=True):
        _figures(doc, run, name)
    paired = [(r, n) for r, n in zip(runs, names, strict=True) if not _imported(r)]
    imported = [n for r, n in zip(runs, names, strict=True) if _imported(r)]
    if len(runs) >= 2:
        doc.h(2, f"Comparison (policy {policy})")
        if imported:
            doc.p(f"Imported runs, reported above and never paired with design() runs: {', '.join(imported)}.")
        prs, pns = [r for r, _ in paired], [n for _, n in paired]
        if len(prs) == 2:
            _pair(doc, bm.compare_runs(prs[0].results, prs[1].results, seed=seed, resamples=resamples,
                                       names=(pns[0], pns[1])), policy)
        elif len(prs) > 2:
            rank = bm.rank_runs({n: r.results for r, n in paired}, seed=seed, resamples=resamples)
            doc.h(3, f"Ranking (policy {policy})")
            doc.table(["rank", "run", "mean pass share"],
                      [[i + 1, n, _f(rank["means"][n])] for i, n in enumerate(rank["order"])])
            state = rank["state"] if rank["state"] != bm.CLEAR else f"clear: {rank['leader']}"
            doc.p(f"State {state} (the leader is clear only when its interval against every other run excludes 0).")
            for other in sorted(rank["pairs"]):
                _pair(doc, rank["pairs"][other], policy)
        else:
            doc.p("Fewer than two design() runs: nothing is paired.")
        _differences(doc, [r for r, _ in paired] + [r for r in runs if _imported(r)],
                     pns + imported)
        _speed_and_cost(doc, runs, names)
    return doc


# --- the command ---------------------------------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evaluation.benchmark_report",
                                 description="Report one benchmark run, or compare several (E3 design §9).")
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (each holds run.json)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--resamples", type=int, default=2000)
    ap.add_argument("--md", type=Path, help="also write the report as markdown to this file")
    args = ap.parse_args(argv)
    try:
        doc = build(load(args.runs), seed=args.seed, resamples=args.resamples)
    except ReportError as exc:
        sys.stderr.write(json.dumps({"code": exc.code, "detail": exc.detail}, ensure_ascii=False) + "\n")
        return 2
    sys.stdout.write(render_text(doc))
    if args.md:
        args.md.write_text(render_md(doc), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
