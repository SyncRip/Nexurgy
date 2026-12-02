"""The routing-readiness report as Markdown, and the command that produces it (routing phase R0, design §6).

Standard library only at module level: ``--from-json`` renders a saved reply of ``GET
/api/v1/admin/diagnostics/routing-readiness`` (or of ``--format json``) on any Python 3.11+ without the API
dependencies or a database; only the database path imports ``app.db`` and ``services.routing_readiness``, inside
:func:`main`::

    python -m app.services.routing_readiness_report [--measure NAME ...] [--days 30] [--freeze-repeats 50]
        [--freeze-configs N] [--operator NAME] [--commit SHA] [--edition TEXT] [--format md|json] [--summary]
    python -m app.services.routing_readiness_report --from-json reply.json [--measure NAME ...] [--operator NAME]
        [--commit SHA] [--edition TEXT] [--summary]

Markdown per measure: title, header lines (date, commit, environment and edition, database, operator, how it ran,
window, elapsed), the measure's tables, notes, its decision facts and the decision line the owner answers (seven
measures; routing R5 added ``first-token``, and a reply saved before it renders the other six). ``--summary`` prints
``m0-summary.md``. Exit 0 when every rendered measure is ``ok``, 1 when one is not, 2 on a usage error (one JSON
line ``{code, detail}`` on stderr). The output holds ids, codes, counts, timings, labels and hosts only; the text is
ASCII except labels as stored, and stdout always gets UTF-8 bytes with ``\\n`` line ends.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: Equal to ``routing_readiness.MEASURES`` (``tests/test_routing_readiness_report.py`` pins it).
MEASURES = ("hangs", "takeover-codes", "routes", "freeze-cost", "administrators", "running-requests", "first-token")
SCHEMA = "routing-readiness/1"

TITLES = {
    "hangs": "Hangs per kind of task and week",
    "takeover-codes": "Takeover trigger codes per kind of task and week",
    "routes": "Route identity of every model configuration",
    "freeze-cost": "Time of today's freeze_model_bundle",
    "administrators": "Administrators",
    "running-requests": "Requests not finished, and how long finished ones took",
    "first-token": "First-token times per kind of task, chain step and route",
}

#: The question each measure's file ends with (parent prd.md G6, G1 / G8, RT4 / Q8, §4.1, G7, §4.5; R2 Q9 for R5's).
QUESTIONS = {
    "hangs": ("G6: cover hangs in phase L-R2 (a shorter wait for the first model and time kept for the fallback, "
              "parent design 8.2), or leave a hang ending the request as today?"),
    "takeover-codes": ("Do these counts justify building takeover for refusals and fast failures as designed (phase R2, "
                       "G1, G6), and does the route-failure share make the same-route skip (G8) matter?"),
    "routes": ("Which route identity does phase R1 use for the same-route skip and warning: by host only (parent design "
               "3.6) or by host and key (RT4, Q8)?"),
    "freeze-cost": ("Is this freeze time acceptable for freezing chains of up to three steps per kind (5-15 snapshots "
                    "per root, parent design 4.1), or must the chain freeze be cheaper?"),
    "administrators": ("G7: does the proposal notice go to every administrator as designed, or to a named subset?"),
    "running-requests": ("How long must requests that froze a version-1 bundle keep running unchanged after phase R2 "
                         "deploys (parent design 4.5), and may R2 deploy while these requests are open?"),
    "first-token": ("R2 Q9 (with RT7, RT9): keep hang cover's first-token wait of 180 s (half a call's own limit when "
                    "that limit is 180 s or less) and the time kept for the next step (300 s for the modeling kinds, "
                    "60 s for the others), or change them before `hang_cover_enabled` is switched on in production?"),
}

EDITIONS = {"dev": "local, development data", "test": "test data", "prod": "production data"}


class UsageError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


# --- formatting -------------------------------------------------------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.2f}"
    if isinstance(value, (list, tuple)):
        return ", ".join(_cell(v) for v in value) if value else "-"
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _share(value: Any) -> str:
    return "-" if value is None else f"{float(value) * 100:.2f} %"


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    if not rows:
        return ["(none)"]
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    lines += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]
    return lines


def _edition(report: dict, edition: str | None) -> str:
    return edition or EDITIONS.get(str(report.get("env")), "unknown")


def _header(report: dict, measure: str | None, edition: str | None) -> list[str]:
    run_by = report.get("run_by") or {}
    window = report.get("window") or {}
    how = str(run_by.get("via") or "-")
    if run_by.get("user_id"):
        how += f" (administrator {run_by['user_id']})"
    lines = [f"- Date: {_cell(report.get('generated_at'))}",
             f"- Commit: {report.get('code_version') or 'not recorded'}",
             f"- Environment: {_cell(report.get('env'))} ({_edition(report, edition)})",
             f"- Database: {_cell(report.get('database'))}",
             f"- Run by: {run_by.get('operator') or 'not named'}; via {how}",
             f"- Window: {_cell(window.get('from'))} to {_cell(window.get('to'))} ({_cell(window.get('days'))} days, UTC)",
             f"- Report elapsed: {_cell(report.get('elapsed_ms'))} ms"]
    if measure is not None:
        m = (report.get("measures") or {}).get(measure) or {}
        status = str(m.get("status") or "missing")
        if m.get("error_class"):
            status += f" ({m['error_class']})"
        lines.append(f"- Measure: {measure}, status {status}, {_cell(m.get('elapsed_ms'))} ms")
    lines.append("- Schema: " + _cell(report.get("schema")) + "; codes, counts, timings, labels and hosts only")
    return lines


def _facts(facts: dict | None) -> list[str]:
    if not facts:
        return ["Facts: none (the measure did not finish)."]
    return ["Facts: " + _facts_line(facts) + "."]


def _facts_line(facts: dict) -> str:
    parts = []
    for key, value in facts.items():
        if isinstance(value, dict):
            inner = "; ".join(f"{k} {_facts_value(k, v)}" for k, v in value.items())
            parts.append(f"{key} ({inner or '-'})")
        else:
            parts.append(f"{key} {_facts_value(key, value)}")
    return ", ".join(parts)


def _facts_value(key: str, value: Any) -> str:
    """A fact; a share (a key ending in ``share``) as a percentage, so a small share does not round to 0."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} {_facts_value(k, v)}" for k, v in value.items()) + "}"
    if key.endswith("share") and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value) * 100:.4g} %"
    return _cell(value)


def _decision(measure: str) -> str:
    return f"**Decision (owner):** {QUESTIONS[measure]} - answer: ____"


# --- per measure --------------------------------------------------------------------------------------------------------------


def _legacy_note(data: dict) -> str | None:
    legacy = data.get("legacy") or {}
    if not legacy:
        return None
    note = (f"Failed calls without a stored role (written before roles were stored): {legacy.get('rows', 0)} rows, "
            f"{legacy.get('rows_resolved', 0)} resolved to a kind through the role map from "
            f"{legacy.get('signatures_resolved', 0)} of {legacy.get('signatures', 0)} signatures")
    return note + (" (signature list capped: truncated)" if legacy.get("truncated") else "")


def _hangs(data: dict) -> list[str]:
    lines = ["## Per kind of task", ""]
    lines += _table(("kind", "hangs", "live calls", "share"),
                    [(r["kind"], r["hangs"], r["calls"], _share(r["share"])) for r in data.get("by_kind", [])])
    lines += ["", "## Per week (attempts that ended with code timeout, class no_response or stream_broken)", ""]
    lines += _table(("week", "kind", "class", "attempts", "live calls", "share", "class inferred", "p50 ms", "p90 ms",
                     "p99 ms", "max ms"),
                    [(r["week"], r["kind"], r["class"], r["count"], r.get("calls"), _share(r.get("share")),
                      r["class_inferred"], r["latency_ms"]["p50"], r["latency_ms"]["p90"], r["latency_ms"]["p99"],
                      r["latency_ms"]["max"]) for r in data.get("rows", [])])
    totals = data.get("turn_totals") or {}
    lines += ["", "## Main-agent turns", ""]
    lines += _table(("week", "turns", "ended with timeout"), [(r["week"], r["turns"], r["timeouts"]) for r in data.get("turns", [])])
    lines += ["", f"Turns in the window: {_cell(totals.get('turns'))}, ended with timeout: {_cell(totals.get('timeouts'))} "
              f"({_share(totals.get('share'))})."]
    notes = ["Counted per attempt row (each retried request is its own row); weeks are ISO weeks in UTC.",
             f"Rows without a stored failure class, classified from their code (timeout -> no_response): "
             f"{_cell(data.get('class_inferred'))}.",
             f"Live calls whose kind is not recorded: {_cell(data.get('not_recorded_calls'))}.",
             "A main-agent turn's timeout mixes a provider hang with the turn's own deadline; the call-level count "
             "(class no_response) is the hang figure."]
    if _legacy_note(data):
        notes.append(_legacy_note(data) + ".")
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


_TOTAL_HEAD = ("final", "yes", "no", "depends", "stop not recorded", "intermediate", "stopped by a person",
               "yes on a route failure")


def _total_cells(t: dict) -> tuple:
    """A totals row; ``cancelled`` is absent (``-``) from a reply made before a person's stops were counted apart."""
    return (t["final"], t["yes"], t["no"], t["depends"], t["stop_unrecorded"], t["intermediate"], t.get("cancelled"),
            t["route_failure_yes"])


def _takeover_codes(data: dict, facts: dict | None) -> list[str]:
    lines = ["## Totals per week and kind of task", ""]
    lines += _table(("week", "kind", *_TOTAL_HEAD), [(t["week"], t["kind"], *_total_cells(t)) for t in data.get("totals", [])])
    per_kind = (facts or {}).get("per_kind") or {}
    lines += ["", "## Takeovers per kind of task (decision yes)", ""]
    lines += _table(("kind", "yes", "weekly median", "weekly max"),
                    [(k, v["yes"], v["median_weekly_yes"], v["max_weekly_yes"]) for k, v in per_kind.items()])
    lines += ["", "## Groups (last attempt of a call; intermediate attempts and a person's stops are counted, never "
              "classified)", ""]
    lines += _table(("week", "kind", "code", "class", "stop", "attempts", "takeover"),
                    [(g["week"], g["kind"], g["code"], g["class"] + (" (inferred)" if g["class_inferred"] else ""),
                      g["stop"], g["count"], g["decision"]) for g in data.get("groups", [])])
    lines += ["", "## Per route (host-only route id of the configuration that served the call)", ""]
    lines += _table(("route id", "week", "configurations", *_TOTAL_HEAD),
                    [(r["route_id"], r["week"], r["configs"], *_total_cells(r)) for r in data.get("by_route", [])])
    taken = data.get("taken")
    if isinstance(taken, dict):  # routing R2's ai_takeovers rows (absent from a reply made before them)
        lines += ["", "## Takeovers made (routing R2: rows of ai_takeovers)", ""]
        lines += _table(("week", "kind", "taken", "at start", "on a route failure", "stopped by a person"),
                        [(t["week"], t["kind"], t["taken"], t["at_start"], t["route_failure"], t["cancelled"])
                         for t in taken.get("totals", [])])
    notes = ["Takeover decision per the trigger table of parent design 5.1 (app/ai/routing_rules.py): yes, no, depends "
             "(permission_denied: the ledger keeps no HTTP status) or stop not recorded.",
             "A person's stop (code cancelled) is counted apart as stopped by a person (takeover column: cancelled), "
             "never as a final failure, so it does not lower the yes share (RT5). A report made before that shows - "
             "in that column, and its final failures include them.",
             "Route failures (G8): network, rate_limited, timeout, gateway_not_configured; a timeout stopped "
             "first_token_wait (cut after the gateway answered) is the model's failure (RT7).",
             "Route id none: the call names no configuration (none recorded, or the configuration was deleted)."]
    if data.get("truncated"):
        notes.append("Group list capped: truncated (the smallest groups are missing).")
    if _legacy_note(data):
        notes.append(_legacy_note(data) + ".")
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


def _config_rows(configs: list[dict]) -> list[tuple]:
    out = []
    for c in configs:
        cred = c.get("credential") or {}
        lt = c.get("last_test") or {}
        test = ("none" if not lt.get("present") else
                f"route {lt.get('route') or '-'}, {'current' if lt.get('current') else 'stale'}, ok {_cell(lt.get('ok'))}")
        key = f"{cred.get('source')}" + (f" {cred['env_name']}" if cred.get("env_name") else "")
        out.append((c["label"], c["provider"], c["model_id"], c["ready"], c["issue_codes"], c["base_url_host"], key,
                    cred.get("status"), test, c["route_id"], c["route_id_by_key"]))
    return out


_CONFIG_HEAD = ("label", "provider", "model", "ready", "issue codes", "base_url host", "key", "key status",
                "last connection test", "route id (host)", "route id (host and key)")


def _routes(data: dict) -> list[str]:
    configs = data.get("configs", [])
    lines = []
    for title, enabled in (("Enabled configurations", True), ("Disabled configurations", False)):
        group = data.get("enabled" if enabled else "disabled") or {}
        lines += [f"## {title}", ""]
        lines += _table(_CONFIG_HEAD, _config_rows([c for c in configs if c["enabled"] is enabled]))
        lines += ["", f"Configurations: {_cell(group.get('count'))}; distinct routes by host: "
                  f"{_cell(group.get('routes_by_host'))}; by host and key: {_cell(group.get('routes_by_key'))}.", ""]
    missing = data.get("routed_without_current_route") or []
    lines += [f"Routed gateway setting configured: {_cell((data.get('gateway') or {}).get('configured'))} (a boolean only).",
              "", "## Enabled gemini_openai_compatible configurations without a route class of their current version", ""]
    lines += _table(("label", "id"), [(m["label"], m["id"]) for m in missing])
    notes = ["Route id = first 16 hex characters of SHA-256 over non-secret parts: the provider kind and the base_url "
             "host (or vendor), or the route class official / gateway of a key-routed configuration (unknown without a "
             "current connection test); the second id adds the key reference (environment variable name, or direct:<id>).",
             "Only the base_url host is shown, never its scheme, port, path or user info; never a key or the gateway URL.",
             "Two direct keys are never compared (no fingerprint is read): each is its own route by key."]
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


def _freeze_cost(data: dict) -> list[str]:
    warm = data.get("warm_ms") or {}
    lines = ["## Timing", ""]
    lines += _table(("enabled configurations", "padding copies", "repeats", "first ms", "warm p50 ms", "warm p95 ms",
                     "warm max ms", "simulation on"),
                    [(data.get("enabled_configs"), data.get("padding"), data.get("repeats"), data.get("first_ms"),
                      warm.get("p50"), warm.get("p95"), warm.get("max"), data.get("simulated"))])
    lines += ["", "## Entry per slot (last run)", ""]
    lines += _table(("slot", "outcome"), list((data.get("slots") or {}).items()))
    notes = ["Timed in process with time.perf_counter_ns, in a session that is always rolled back (nothing committed).",
             "The first run is apart: it may record credential bookkeeping rows the warm runs then read."]
    if data.get("padding"):
        notes.append("Padded with copies of one configuration (never a default) inside the rolled-back transaction.")
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


def _administrators(data: dict) -> list[str]:
    lines = ["## Counts", ""] + _table(("administrators", f"signed in within {data.get('signed_in_days', 30)} days"),
                                       [(data.get("administrators"), data.get("signed_in_30d"))])
    return lines + ["", "## Notes", "", "- Signed in = an auth token created in that period. Never an id, a name or an email."]


def _running_requests(data: dict) -> list[str]:
    lines = ["## Not finished", ""]
    rows = []
    for root, v in (data.get("open") or {}).items():
        statuses = ", ".join(f"{s} {n}" for s, n in (v.get("statuses") or {}).items())
        age = v.get("age_s") or {}
        rows.append((root, v.get("count"), statuses, age.get("p50"), age.get("p90"), age.get("max")))
    lines += _table(("root", "count", "by status", "age p50 s", "age p90 s", "oldest s"), rows)
    lines += ["", "## Finished in the window (duration = finished_at - created_at)", ""]
    rows = []
    for root, v in (data.get("finished") or {}).items():
        d = v.get("duration_s") or {}
        rows.append((root, v.get("count"), d.get("p50"), d.get("p90"), d.get("p95"), d.get("max")))
    lines += _table(("root", "count", "p50 s", "p90 s", "p95 s", "max s"), rows)
    notes = ["Roots: ai_operations (pending, running, waiting_input), workflow_runs (queued, running, waiting), spec "
             "versions (extracting). Ages are seconds since created_at at the report's date."]
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


_FT_HEAD = ("calls", "ok", "measured", "first token p50 ms", "p90 ms", "max ms", "late", "hangs", "cut", "not streamed",
            "ok latency p50 ms", "ok latency p90 ms")


def _ft_cells(row: dict) -> tuple:
    ft = row.get("first_token_ms") or {}
    lat = row.get("ok_latency_ms") or {}
    return (row.get("calls"), row.get("ok"), row.get("measured"), ft.get("p50"), ft.get("p90"), ft.get("max"),
            row.get("late"), row.get("hangs"), row.get("cut"), row.get("unmeasured"), lat.get("p50"), lat.get("p90"))


def _first_token(data: dict) -> list[str]:
    wait = _cell(data.get("wait_s"))
    kept = data.get("kept_s") or {}
    lines = ["## Per kind of task", ""]
    rows = [(k.get("kind"), kept.get(k.get("kind")), *_ft_cells(k)) for k in data.get("by_kind") or []]
    capped_kinds = "; ".join(f"{_cell(k.get('kind'))} from {_cell(k.get('read_from'))}"
                             for k in data.get("by_kind") or [] if k.get("capped"))
    capped_kinds = f": {capped_kinds} (the oldest call read of each)" if capped_kinds else ""
    if data.get("total"):
        rows.append(("total", None, *_ft_cells(data["total"])))
    lines += _table(("kind", "time kept s", *_FT_HEAD), rows)
    lines += ["", "## Per kind, chain step and route", ""]
    lines += _table(("kind", "step", "route id", *_FT_HEAD),
                    [(g.get("kind"), g.get("step"), g.get("route_id"), *_ft_cells(g)) for g in data.get("groups") or []])
    notes = ["Two writers of first_token_ms: ai/trace.py records it only for a streamed call, as the time to the first "
             "text piece; the tool agent records it on every call, as the time to the first stream event (null when "
             "nothing came). An ok call without a number is not streamed (unmeasured).",
             f"Late: an ok call whose first token came after the wait hang cover would have applied: {wait} s, or half "
             f"the call's own limit (request timeout_s) when that limit is {wait} s or less (RT9); a call with no stored "
             f"limit (the tool agent's) is read at {wait} s.",
             "Late is not exact: an upper bound for trace rows (hang cover cuts on the first output of any kind, which "
             "may come before the first text, and every call is counted as covered); either way for tool-agent rows "
             "(the wait holds for an attempt's first request only, and their real limit may be shorter).",
             "Hangs: code timeout of class no_response (stored, or inferred when none was stored); cut: those stopped "
             "by hang cover (first_token_wait, response_wait). A broken stream is not counted: a first token may have "
             "come.",
             "Step -: outside a frozen chain (takeover off, an explicit choice, a version-1 bundle, or a reader not "
             "converted to the chain). Time kept s: what hang cover leaves for the next step, read against ok latency.",
             "Route id: the route routing stores (provider kind, host or route class, and key reference) of the call's "
             "configuration as it is now, not as it was at the call; none = no configuration named, or deleted since. "
             "Route ids only: whoever "
             "guesses a host can confirm it, so a production edition of this file is kept like the other production "
             "files (spec routing-readiness.md 3.8).",
             f"Read: at most the {_cell(data.get('row_cap'))} most recent calls of each kind of the window (the "
             "measure's own narrower window: it reads the JSON of each, R5's volume check; the kind of the role, else "
             "of the purpose, never of a legacy signature); "
             + (f"capped{capped_kinds}; every call from {_cell(data.get('read_from'))} on was read."
                if data.get("capped") else f"not capped: the whole window from {_cell(data.get('read_from'))}."),
             f"Counts are per attempt row. Calls of no recorded kind: {_cell(data.get('not_recorded_calls'))}."]
    if data.get("truncated"):
        notes.append("Detail groups capped at 2,000 (truncated); the per-kind and total rows are whole.")
    return lines + ["", "## Notes", ""] + [f"- {n}" for n in notes]


def render(report: dict, measure: str, *, edition: str | None = None) -> str:
    """One measure as a Markdown file: header, tables, notes, facts and the decision line."""
    if measure not in MEASURES:
        raise UsageError("unknown_measure", measure)
    m = (report.get("measures") or {}).get(measure)
    if m is None:
        raise UsageError("measure_absent", measure)
    lines = [f"# Routing readiness: {TITLES[measure]}", ""] + _header(report, measure, edition) + [""]
    data = m.get("data")
    if m.get("status") != "ok" or data is None:
        lines += [f"The measure did not finish (status {m.get('status')}); it has no figures. Run it again, alone, "
                  "with a narrower window if it timed out.", ""]
    elif measure == "hangs":
        lines += _hangs(data) + [""]
    elif measure == "takeover-codes":
        lines += _takeover_codes(data, m.get("decision")) + [""]
    elif measure == "routes":
        lines += _routes(data) + [""]
    elif measure == "freeze-cost":
        lines += _freeze_cost(data) + [""]
    elif measure == "administrators":
        lines += _administrators(data) + [""]
    elif measure == "running-requests":
        lines += _running_requests(data) + [""]
    elif measure == "first-token":
        lines += _first_token(data) + [""]
    lines += ["## Decision", ""] + _facts(m.get("decision") if m.get("status") == "ok" else None) + ["", _decision(measure)]
    return "\n".join(lines) + "\n"


def summary(report: dict, *, edition: str | None = None) -> str:
    """``m0-summary.md``: one line per measure with its status and decision facts, the questions, unanswered."""
    lines = ["# Routing readiness: summary (m0)", ""] + _header(report, None, edition) + ["", "## Measures", ""]
    measures = report.get("measures") or {}
    for name in MEASURES:
        m = measures.get(name)
        if m is None:
            continue
        facts = _facts_line(m.get("decision") or {}) if m.get("status") == "ok" and m.get("decision") else "no figures"
        lines.append(f"- `m0-{name}.md` ({m.get('status')}): {facts}.")
    lines += ["", "## Decisions (owner), unanswered", ""]
    lines += [f"- {name}: {QUESTIONS[name]} - answer: ____" for name in MEASURES if name in measures]
    lines += ["", "## Design changes it forces", "", "(filled by hand once the decisions are answered)"]
    return "\n".join(lines) + "\n"


# --- the command --------------------------------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m app.services.routing_readiness_report",
                                 description="Render the routing-readiness diagnostic (routing R0) as Markdown.")
    ap.add_argument("--from-json", type=Path, help="render a saved report (the route's reply, or --format json output)")
    ap.add_argument("--measure", action="append", choices=MEASURES, help="a measure to run / render (repeatable; default all)")
    ap.add_argument("--days", type=int, default=30, help="window in days, 1-90 (database path)")
    ap.add_argument("--freeze-repeats", type=int, default=50, help="freeze_model_bundle runs, 0-50 (database path)")
    ap.add_argument("--freeze-configs", type=int, default=0,
                    help="pad the enabled configurations to N with copies, rolled back; refused in prod (database path)")
    ap.add_argument("--operator", help="who ran it (shown in the header)")
    ap.add_argument("--commit", help="the code version shown in the header")
    ap.add_argument("--edition", help="the edition shown in the header (default from the environment)")
    ap.add_argument("--format", choices=("md", "json"), default="md")
    ap.add_argument("--summary", action="store_true", help="print m0-summary.md instead of the measure files")
    return ap


def _load(path: Path) -> dict:
    try:
        # bytes: json detects UTF-8 (with or without a BOM) and UTF-16 / 32, e.g. a reply saved by Windows PowerShell
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise UsageError("unreadable_json", type(exc).__name__) from None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise UsageError("unknown_format", f"expected schema {SCHEMA}")
    return doc


def _measure(args: argparse.Namespace) -> dict:
    """The database path: run the measures in a read-only, rolled-back session (product imports only here)."""
    from app import db as database
    from app.services import routing_readiness

    session = database.new_session()
    try:
        return routing_readiness.report(session, measures=args.measure, days=args.days,
                                        freeze_repeats=args.freeze_repeats, freeze_configs=args.freeze_configs,
                                        actor={"via": "cli", "operator": args.operator}, code_version=args.commit)
    except routing_readiness.Refused as exc:
        raise UsageError(exc.code) from None
    except ValueError as exc:
        raise UsageError("invalid_parameter", str(exc)) from None
    finally:
        session.close()


def _write(out: str) -> None:
    """stdout as UTF-8 bytes with ``\\n`` line ends, whatever the console's or the locale's encoding: a file redirected
    on a Windows host would otherwise get the code page (e.g. GBK for a label it can hold) and ``\\r\\n``. A stream
    without a byte buffer gets the text."""
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        sys.stdout.write(out)
        return
    sys.stdout.flush()
    buffer.write(out.encode("utf-8"))
    buffer.flush()


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse: --help (0) or a usage error (2)
        return int(exc.code or 0)
    try:
        if args.from_json is not None:
            report = _load(args.from_json)
            if args.operator:
                report["run_by"] = {**(report.get("run_by") or {}), "operator": args.operator}
            if args.commit:
                report["code_version"] = args.commit
        else:
            report = _measure(args)
        names = [m for m in MEASURES if m in (args.measure or MEASURES) and m in (report.get("measures") or {})]
        missing = sorted(set(args.measure or ()) - set(report.get("measures") or {}))
        if missing:
            raise UsageError("measure_absent", ", ".join(missing))
        if args.format == "json":
            out = json.dumps(report, indent=2, sort_keys=False) + "\n"
        elif args.summary:
            out = summary(report, edition=args.edition)
        else:
            out = "\n---\n\n".join(render(report, name, edition=args.edition) for name in names)
    except UsageError as exc:
        sys.stderr.write(json.dumps({"code": exc.code, "detail": exc.detail}) + "\n")
        return 2
    _write(out)
    statuses = [((report.get("measures") or {}).get(n) or {}).get("status") for n in names]
    return 0 if all(s == "ok" for s in statuses) else 1


if __name__ == "__main__":
    raise SystemExit(main())
