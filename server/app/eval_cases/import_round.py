"""PK1 importer: a past whole-flow ``validation/cad-ai`` round as a benchmark run directory (E3 design §13).

Standard library only (with the run-file writer of ``app.evaluation.benchmark_files``, itself standard library only)::

    cd server && python -m app.eval_cases.import_round --round <round dir> (--ratings <file> | --dry-run) --out <dir>

It reads the round's ``run.json``, ``grade.json``, ``ledger.jsonl`` and ``tasks/*.json`` and writes ``<out>`` as a run
in ``benchmark-run/1``: ``purpose: imported``, ``arm: A``, entry ``whole_flow``, class ``imported``, k = the round's
repeats, model ids from the ledger's ``model_id_returned``, tokens from its ``call`` rows (unknown where any is absent,
never 0). A task whose call read was incomplete (``tasks/<id>.json`` ``ai_calls_source.db_error``: the harness could
not read the database, so the main agent's own calls are missing) keeps its recorded call count as a lower bound
(``calls_complete: false``) and unknown tokens and model time. Each result line carries ``imported: true`` and no call
lines exist (the round's call ids belong to a database that is gone), so the reader does not demand them.

Verdicts come only from a ratings file (the parent task's blind rating, fix C3); the harness's own pass / fail is not a
verdict on the model's geometry and is not copied. Without ``--ratings`` the importer refuses unless ``--dry-run``,
which writes every result without a grade (the report shows them as not rated).

Ratings file (provisional until C3 delivers; ``pk1-ratings/1``)::

    {"format": "pk1-ratings/1", "round": "<round name>", "ratings": [{"task_id": "<task id>", "verdict": "pass"}]}

``verdict`` is ``pass``, ``fail`` or ``unknown``; a task the file does not name keeps no grade.

What is never copied: the server or gateway URL, the configuration label and secret reference, project and node ids,
the request text (only its sha256, as ``inputs_sha256``) and the reply text. Refusals exit 2 with one JSON line
``{code, detail}`` on stderr: ``ratings_required``, ``round_invalid``, ``ratings_invalid``, ``out_not_empty``,
``out_inside_repository``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from ..evaluation import benchmark_files as bf
from ..evaluation.cases import NS

RATINGS_FORMAT = "pk1-ratings/1"
FAMILY = "pk1"
GRADER = "pk1-rating"


class RoundError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RoundError("round_invalid", f"{path.name}: {type(exc).__name__}") from None


def _ms_between(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    try:
        return int(round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000))
    except ValueError:
        return None


def _repeat(value: Any) -> int:
    text = str(value or "k1")
    return int(text[1:]) if text[:1] == "k" and text[1:].isdigit() else int(text)


def _sum(values: list[Any]) -> int | None:
    return None if any(v is None for v in values) else sum(int(v) for v in values)


def read_ratings(path: Path, round_name: str, task_ids: set[str]) -> tuple[dict[str, str], str]:
    raw = path.read_bytes() if path.is_file() else None
    if raw is None:
        raise RoundError("ratings_invalid", f"{path.name} is not a file")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise RoundError("ratings_invalid", f"{path.name} does not parse") from None
    if not isinstance(obj, dict) or obj.get("format") != RATINGS_FORMAT:
        raise RoundError("ratings_invalid", f"{path.name} is not {RATINGS_FORMAT}")
    if obj.get("round") != round_name:
        raise RoundError("ratings_invalid", f"the ratings are for round {obj.get('round')!r}, not {round_name!r}")
    out: dict[str, str] = {}
    for item in obj.get("ratings") or []:
        tid, verdict = (item or {}).get("task_id"), (item or {}).get("verdict")
        if tid not in task_ids:
            raise RoundError("ratings_invalid", f"task {tid!r} is not in the round")
        if verdict not in bf.VERDICTS:
            raise RoundError("ratings_invalid", f"task {tid}: verdict {verdict!r} is not one of {bf.VERDICTS}")
        if tid in out:
            raise RoundError("ratings_invalid", f"task {tid} is rated twice")
        out[tid] = verdict
    return out, _sha(raw)


def build_run(round_dir: Path, ratings: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(run.json, result lines) of the round; nothing is written."""
    meta = _load_json(round_dir / "run.json")
    grade = _load_json(round_dir / "grade.json")
    if not isinstance(meta, dict) or not isinstance(grade, dict) or not isinstance(grade.get("tasks"), list):
        raise RoundError("round_invalid", "run.json or grade.json has no task list")
    round_name = str(meta.get("round") or round_dir.name)
    if grade.get("round") != round_name:
        raise RoundError("round_invalid", f"grade.json is for round {grade.get('round')!r}")
    ledger = bf.read_lines(round_dir / "ledger.jsonl")
    if ledger.cut is not None:
        raise RoundError("round_invalid", "ledger.jsonl ends with a line that does not parse")
    calls_of: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ledger.rows:
        if row.get("type") == "call":
            calls_of[str(row.get("task_id"))].append(row)
    graded = sorted(grade["tasks"], key=lambda t: (str(t.get("case_id")), str(t.get("repeat"))))
    task_ids = {str(t.get("task_id")) for t in graded}
    verdicts, ratings_sha = read_ratings(ratings, round_name, task_ids) if ratings else ({}, None)

    run_id = str(uuid.uuid5(NS, f"imported-run:{round_name}:{meta.get('manifest_sha256')}:{ratings_sha or 'none'}"))
    results, policies, simulated, reported_all, incomplete = [], set(), False, set(), 0
    for t in graded:
        tid, case_id = str(t["task_id"]), str(t["case_id"])
        task = _load_json(round_dir / "tasks" / f"{tid}.json")
        if not isinstance(task, dict):
            raise RoundError("round_invalid", f"tasks/{tid}.json is not an object")
        policies.add(task.get("policy"))
        repeat = _repeat(t.get("repeat"))
        case_key = f"{FAMILY}/{case_id}"
        key = str(uuid.uuid5(NS, f"result:{run_id}:{case_key}:{repeat}"))
        sent = "\n".join(str(turn.get("text_sent") or "") for turn in task.get("turns") or [] if turn.get("sent"))
        calls = calls_of.get(tid, [])
        sim = bool(task.get("simulated")) or any(bool(c.get("simulated")) for c in calls)
        simulated = simulated or sim
        reported = sorted({str(c["model_id_returned"]) for c in calls if c.get("model_id_returned")})
        reported_all.update(reported)
        # The harness reads the calls of a whole-flow task from the API (calls of a workflow run) and from the database
        # (every call of the task's operations); when the database read failed, the main agent's own calls are missing,
        # so the counts are a lower bound and the tokens and model time are unknown, never the partial sums.
        complete = not (task.get("ai_calls_source") or {}).get("db_error")
        incomplete += 0 if complete else 1
        tin = _sum([c.get("tokens_in") for c in calls]) if complete else None
        tout = _sum([c.get("tokens_out") for c in calls]) if complete else None
        latencies = [c.get("latency_ms") for c in calls]
        completed = t.get("execution_status") == "completed"
        verdict = verdicts.get(tid)
        results.append({
            "type": "result", "result_key": key, "run_id": run_id, "case_key": case_key, "entry": "whole_flow",
            "class": "imported", "repeat": repeat, "attempt": 1, "imported": True,
            "inputs_sha256": _sha(sent.encode("utf-8")), "truth_sha256": None,
            "status": "succeeded" if completed else "failed",
            "outcome_class": "ok" if completed else "system_failure",
            "error_code": None if completed else f"execution_{t.get('execution_status') or 'unknown'}",
            "steps": [], "check_status": None,
            "grade": None if verdict is None else {"verdict": verdict, "grader": GRADER, "grader_sha256": ratings_sha,
                                                   "items_total": None, "items_failed": None, "grade_ms": None},
            "calls": len(calls), "calls_complete": complete, "tokens_in": tin, "tokens_out": tout,
            "tokens_unknown": tin is None or tout is None,
            "simulated": sim, "cost_fen": None, "cost_status": "unknown",
            "wall_ms": _ms_between(task.get("started_at"), task.get("terminal_at")),
            "model_ms": (_sum(latencies) if calls else 0) if complete else None,
            "model_ids_reported": reported,
            "prompt_versions": sorted({str(c["prompt_version"]) for c in calls if c.get("prompt_version")}),
            "code_tree_sha256": None, "artifacts": [],
            "harness": {"task_id": tid, "outcome": t.get("outcome"), "execution_status": t.get("execution_status")},
            "started_at": task.get("started_at"), "finished_at": task.get("terminal_at"),
        })
    if len(policies) != 1:
        raise RoundError("round_invalid", f"the round's tasks have {len(policies)} execution policies")
    all_calls = [c for rows in calls_of.values() for c in rows]
    snapshot = ((meta.get("model_config") or {}).get("snapshot") or {})
    commit = meta.get("commit")
    run = {
        "format": bf.RUN_FORMAT, "run_id": run_id, "batch_id": None,
        "case_sets": [{"family": FAMILY, "version": round_name, "manifest_sha256": meta.get("manifest_sha256"),
                       "bundle_sha256": None}],
        "kind": "part_model", "execution_policy": policies.pop(),
        "case_keys": sorted({r["case_key"] for r in results}),
        "k": max((r["repeat"] for r in results), default=0), "arm": "A", "variant": {}, "purpose": "imported",
        "model": {"provider": snapshot.get("provider"),
                  "model_id": next(iter(reported_all)) if len(reported_all) == 1 else None,
                  "model_ids_reported": sorted(reported_all), "config_version": None},
        "simulated": simulated, "price": None,
        "versions": {"code_version": (f"{commit}-dirty" if meta.get("dirty") else commit) if commit else None,
                     "code_tree_sha256": None, "prompt_versions": {},
                     "cad_versions": {"kernel": meta.get("kernel_version")}},
        "caches_not_cleared": [],
        "status": "completed" if meta.get("status") == "finished" else "interrupted",
        "started_at": meta.get("started_at"), "finished_at": meta.get("finished_at"),
        "spend": {"calls": len(all_calls), "calls_complete": not incomplete,
                  "tokens_in": None if incomplete else _sum([c.get("tokens_in") for c in all_calls]),
                  "tokens_out": None if incomplete else _sum([c.get("tokens_out") for c in all_calls])},
        "source": {"round": round_name, "harness_version": meta.get("harness_version"),
                   "grader_version": grade.get("grader_version"), "round_status": meta.get("status")},
        "ratings": None if ratings is None else {"format": RATINGS_FORMAT, "sha256": ratings_sha, "rated": len(verdicts)},
        "dry_run": ratings is None,
    }
    return run, results


def write_run(out: Path, run: dict[str, Any], results: list[dict[str, Any]]) -> None:
    if bf.inside_repository(out):
        raise RoundError("out_inside_repository", "write the run outside the repository")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise RoundError("out_not_empty", f"{out.name} exists and is not an empty directory")
    out.mkdir(parents=True, exist_ok=True)
    for r in results:
        bf.append_line(out / "results.jsonl", r)
    bf.write_json(out / "run.json", run)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.eval_cases.import_round",
                                 description="Import a past whole-flow round as a benchmark run (E3 design §13).")
    ap.add_argument("--round", required=True, type=Path, dest="round_dir")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--ratings", type=Path, help=f"the round's ratings ({RATINGS_FORMAT})")
    group.add_argument("--dry-run", action="store_true", help="write the run without ratings (no verdicts)")
    ap.add_argument("--out", required=True, type=Path, help="the run directory to write (new or empty)")
    args = ap.parse_args(argv)
    try:
        if args.ratings is None and not args.dry_run:
            raise RoundError("ratings_required", "pass --ratings <file>, or --dry-run to import without verdicts")
        if bf.inside_repository(args.out):
            raise RoundError("out_inside_repository", "write the run outside the repository")
        run, results = build_run(args.round_dir, args.ratings)
        write_run(args.out, run, results)
    except RoundError as exc:
        sys.stderr.write(json.dumps({"code": exc.code, "detail": exc.detail}, ensure_ascii=False) + "\n")
        return 2
    sys.stdout.write(json.dumps({"run_id": run["run_id"], "results": len(results), "out": str(args.out)}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
