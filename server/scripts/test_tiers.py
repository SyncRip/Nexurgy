"""Maintain ``tests/tiers.json`` from a run record (``test-record/1``, written by ``--record-tiers``). Standard library.

    python scripts/test_tiers.py refresh <record.json> [--threshold S] [--tiers tests/tiers.json]
    python scripts/test_tiers.py summary <record.json> [--top 50] [--threshold S] [--tiers tests/tiers.json]

``refresh`` refuses a record of a filtered or interrupted run (exit 2) and rewrites the measured lists: ``slow`` = test
functions whose slowest instance took at least the threshold (setup + call + teardown), ``cad`` = functions with any
instance that started a CAD worker, ``known_failures`` = functions with a failed or errored instance, or a listed one
that still fails (xfailed); an existing reason is kept, a new one reads ``baseline <date>: <first error line>``. The
output depends only on the record and the previous file (no clock), so two refreshes write the same bytes. A record
merged from a run split into sessions (``run_tests.py --sessions N``) is read the same way; its ``load_max`` also covers
each session's load and its command is the ``run_tests.py`` invocation.

``summary`` prints, per tier (markers as they would be after a refresh with the threshold), the item count and summed
duration, then the outcome counts, the slowest tests, every failure with its first line and the skips by reason (and,
for a merged record, one line per session and why it is incomplete).
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from tests._infra import record as record_mod  # noqa: E402  (standard library modules)
from tests._infra import tiers as tiers_mod  # noqa: E402

FAILED = ("failed", "error")


def _refuse(message: str) -> int:
    print(f"refused: {message}", file=sys.stderr)
    return 2


def _by_base(items: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for nodeid, item in items.items():
        out[tiers_mod.base_id(nodeid)].append(item)
    return out


def _machine(platform: dict) -> str:
    mem = platform.get("memory_bytes")
    gb = f", {mem / 1e9:.1f} GB" if mem else ""
    return f"{str(platform.get('system', '?')).lower()} {platform.get('machine', '?')}, {platform.get('cores', '?')} cores{gb}"


def refreshed(rec: dict, previous: tiers_mod.Tiers, threshold: float) -> dict:
    groups = _by_base(rec["items"])
    date = str(rec.get("finished_at") or "")[:10]
    slow = sorted(b for b, its in groups.items() if max(i["duration_s"] for i in its) >= threshold)
    cad = sorted(b for b, its in groups.items() if any(i.get("cad_worker_starts") for i in its))
    known: dict[str, str] = {}
    for b, its in sorted(groups.items()):
        failing = [i for i in its if i["outcome"] in FAILED]
        still = b in previous.known_failures and any(i["outcome"] == "xfailed" for i in its)
        if not failing and not still:
            continue
        if b in previous.known_failures:
            known[b] = previous.known_failures[b]
        else:
            message = next((i.get("message") for i in failing if i.get("message")), None) or "no message"
            known[b] = f"baseline {date}: {message}"
    sessions = rec.get("sessions") or []  # a run split by run_tests.py --sessions: its args are run_tests.py's
    loads = [v for load in [rec.get("load"), *(s.get("load") for s in sessions)] for v in (load or {}).values()
             if isinstance(v, (int, float))]
    measured = {"commit": rec.get("commit"), "date": date, "machine": _machine(rec.get("platform") or {}),
                "command": ("python " if sessions else "pytest ") + " ".join(rec.get("args") or []),
                "workers": rec.get("workers"), "load_max": max(loads) if loads else None}
    return {"format": tiers_mod.FORMAT, "measured": measured, "slow_threshold_s": threshold, "slow": slow, "cad": cad,
            "known_failures": known}


def projected_markers(nodeid: str, item: dict, slow_bases: set[str]) -> set[str]:
    markers = set(item.get("markers") or ()) - {"slow"}
    if item.get("cad_worker_starts"):
        markers.add("cad")
    if tiers_mod.base_id(nodeid) in slow_bases:
        markers.add("slow")
    return markers


def summary_text(rec: dict, threshold: float, top: int) -> str:
    items = rec["items"]
    groups = _by_base(items)
    slow_bases = {b for b, its in groups.items() if max(i["duration_s"] for i in its) >= threshold}
    lines = [f"record: commit {rec.get('commit')}, {rec.get('started_at')} .. {rec.get('finished_at')}, "
             f"workers {rec.get('workers')}, exit {rec.get('exitstatus')}, complete {rec.get('complete')}",
             f"machine: {_machine(rec.get('platform') or {})}; load {rec.get('load')}",
             f"args: {' '.join(rec.get('args') or [])}"]
    for i, part in enumerate(rec.get("sessions") or [], 1):
        lines.append(f"session {i}: {part.get('files')} files, {part.get('items')} items, "
                     f"exit {part.get('exitstatus')}, "
                     f"{part.get('started_at')} .. {part.get('finished_at')}, load {part.get('load')}")
    if rec.get("incomplete_reasons"):
        lines.append("incomplete: " + "; ".join(rec["incomplete_reasons"]))
    lines += ["", f"Tiers (slow threshold {threshold:g} s)", "", "| Tier | Items | Summed duration (s) |",
              "|---|---|---|"]
    for tier in tiers_mod.TIERS:
        sel = [i for n, i in items.items() if tiers_mod.in_tier(tier, projected_markers(n, i, slow_bases))]
        lines.append(f"| {tier} | {len(sel)} | {sum(i['duration_s'] for i in sel):.1f} |")
    counts = Counter(i["outcome"] for i in items.values())
    lines += ["", "Outcomes: " + ", ".join(f"{k} {counts.get(k, 0)}" for k in record_mod.OUTCOMES),
              f"Summed duration: {sum(i['duration_s'] for i in items.values()):.1f} s", "",
              f"Slowest {top}", "", "| Duration (s) | Test |", "|---|---|"]
    for nodeid, item in sorted(items.items(), key=lambda kv: (-kv[1]["duration_s"], kv[0]))[:top]:
        lines.append(f"| {item['duration_s']:.2f} | `{nodeid}` |")
    failures = sorted((n, i) for n, i in items.items() if i["outcome"] in FAILED)
    lines += ["", f"Failures ({len(failures)})", ""]
    lines += [f"- `{n}` ({i['outcome']}): {i.get('message') or ''}" for n, i in failures]
    skips = Counter(i.get("message") or "no reason" for i in items.values() if i["outcome"] == "skipped")
    lines += ["", f"Skips by reason ({sum(skips.values())})", ""]
    lines += [f"- {n} x {reason}" for reason, n in sorted(skips.items(), key=lambda kv: (-kv[1], kv[0]))]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="test_tiers.py")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("refresh", "summary"):
        p = sub.add_parser(name)
        p.add_argument("record")
        p.add_argument("--threshold", type=float, default=None, help="slow threshold in seconds (default: tiers.json)")
        p.add_argument("--tiers", default=str(tiers_mod.TIERS_FILE))
        if name == "summary":
            p.add_argument("--top", type=int, default=50)
    args = ap.parse_args(argv)
    try:
        rec = record_mod.read(args.record)
    except (OSError, ValueError) as e:
        return _refuse(str(e))
    try:
        previous = tiers_mod.load(Path(args.tiers))
    except tiers_mod.TiersError as e:
        return _refuse(str(e))
    threshold = args.threshold if args.threshold is not None else previous.slow_threshold_s
    if threshold <= 0:
        return _refuse("the threshold must be positive")
    if args.command == "summary":
        sys.stdout.write(summary_text(rec, threshold, args.top))
        return 0
    if not rec.get("complete"):
        return _refuse("the record is of a filtered or interrupted run (complete: false); "
                       "record a whole-suite run: scripts/run_tests.py full")
    data = refreshed(rec, previous, threshold)
    Path(args.tiers).write_text(tiers_mod.dumps(data), encoding="utf-8")
    print(f"{args.tiers}: slow {len(data['slow'])}, cad {len(data['cad'])}, known failures "
          f"{len(data['known_failures'])} (threshold {threshold:g} s)")
    return 0


if __name__ == "__main__":
    # Test ids carry non-ASCII names (Chinese parameters): a Windows console (cp1252) cannot encode them. As a script,
    # write UTF-8 whatever the locale (on Linux and macOS stdout is UTF-8 already: nothing changes).
    if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8":
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
