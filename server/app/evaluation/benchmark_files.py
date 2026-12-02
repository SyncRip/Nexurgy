"""A benchmark batch is a directory of files (E3 design §3): formats, value lists, the writer and the reader.

Standard library only (plus the value lists of ``app.eval_cases``): the report reads runs from a checkout with no
database and no API dependencies. Files hold ids, numbers and codes; never a key, a gateway URL, a truth file, request
text or a user, project or conversation id.

Writing: one writer per file at a time; a line is one ``write`` then ``flush`` and ``os.fsync``; ``run.json`` and
``batch.json`` are rewritten whole through a temporary file and ``os.replace``. Reading: a last line that does not parse
(a crash mid-write) is ignored and reported; an unknown ``format`` is refused; unknown keys are ignored; the newest
attempt of a ``result_key`` is the result; a result's calls and tokens (and ``tokens_in_cached`` when the result has the
key) are recomputed from its call lines (one owner per call) and a disagreement is refused (``totals_mismatch``).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..eval_cases.bundle import CASE_CLASSES, CASE_ENTRIES  # noqa: F401 - re-exported value lists (design §3.6)

BATCH_FORMAT = "benchmark-batch/1"
RUN_FORMAT = "benchmark-run/1"
ARMS = ("plain", "A", "A_plus", "B", "C")
RUNNABLE_ARMS = ("plain", "A")
#: The modeling options a run may set as its variant (``--variant``, arm A only), each value ``true``; equal to
#: ``app.ai.modeling_options.OPTION_NAMES`` (a test pins it; this module stays standard library, so it is a literal).
VARIANTS = ("base_facts", "repair_feedback", "prompt_cleanup", "orientation", "repair_admission", "prompt_cache")
PURPOSES = ("baseline", "manual", "imported")
RESULT_STATUSES = ("succeeded", "failed", "asked")
STEP_STATUSES = ("built", "failed", "not_reached")
VERDICTS = ("pass", "fail", "unknown")
RUN_STATUSES = ("running", "completed", "stopped_cap", "interrupted", "refused")


def find_repository(start: Path) -> Path | None:
    """The checkout this module belongs to: the nearest folder above ``start`` holding ``server/pyproject.toml``; None
    when there is none, as in the API image (code at ``/app/app/...``: no checkout to protect). A fixed ``parents[n]``
    gave ``/`` there, and every output folder was refused as inside the repository (gate G-REHEARSAL, 2026-11-21)."""
    for folder in start.resolve().parents:
        if (folder / "server" / "pyproject.toml").is_file():
            return folder
    return None


REPO = find_repository(Path(__file__))


class FilesError(ValueError):
    """A refusal; ``code`` is ``unknown_format``, ``totals_mismatch`` or ``out_inside_repository``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def inside_repository(path: Path, repo: Path | None = REPO) -> bool:
    """Whether ``path`` is in the checkout (run outputs and kit bytes never go there); never, without a checkout."""
    if repo is None:
        return False
    path, repo = path.expanduser().resolve(), repo.resolve()
    return path == repo or repo in path.parents


# --- writing -------------------------------------------------------------------------------------------------------------

def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_json(path: Path, obj: dict[str, Any]) -> None:
    """Rewrite ``path`` whole: a temporary file in the same folder, fsync, ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _drop_cut_tail(path: Path) -> None:
    """A crash mid-write leaves a last line with no newline; the next line would be glued to it and no line would parse.
    The cut line is dropped (it was never a record: the reader ignores it as well)."""
    if not path.is_file() or path.stat().st_size == 0:
        return
    with path.open("rb+") as f:
        data = f.read()
        if data.endswith(b"\n"):
            return
        f.truncate(data.rfind(b"\n") + 1)


def append_line(path: Path, obj: dict[str, Any]) -> None:
    """Append one JSON line: one write, then flush and fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _drop_cut_tail(path)
    with path.open("a", encoding="utf-8") as f:
        f.write(dumps(obj) + "\n")
        f.flush()
        os.fsync(f.fileno())


# --- reading -------------------------------------------------------------------------------------------------------------

@dataclass
class Lines:
    rows: list[dict[str, Any]]
    cut: str | None = None  # the text of a last line that did not parse


def read_lines(path: Path) -> Lines:
    if not path.is_file():
        return Lines([])
    raw = path.read_text(encoding="utf-8", errors="replace").split("\n")
    filled = [i for i, line in enumerate(raw) if line.strip()]
    rows, cut = [], None
    for i in filled:
        try:
            obj = json.loads(raw[i])
        except ValueError:
            if i != filled[-1]:  # only the last line can be a write cut short
                raise FilesError("unknown_format", f"{path.name} line {i + 1} does not parse") from None
            cut = raw[i][:200]
            break
        if isinstance(obj, dict):
            rows.append(obj)
    return Lines(rows, cut)


def read_json(path: Path, fmt: str) -> dict[str, Any]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict) or obj.get("format") != fmt:
        raise FilesError("unknown_format", f"{path} is not {fmt}")
    return obj


def newest_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = r.get("result_key")
        if key and (key not in best or int(r.get("attempt") or 1) >= int(best[key].get("attempt") or 1)):
            best[key] = r
    return sorted(best.values(), key=lambda r: (str(r.get("case_key")), int(r.get("repeat") or 0)))


def totals(calls: list[dict[str, Any]]) -> dict[tuple[str, int], dict[str, Any]]:
    """(result key, attempt) -> {calls, tokens_in, tokens_out} over the call lines (null tokens when any line's are)."""
    out: dict[tuple[str, int], dict[str, Any]] = defaultdict(lambda: {"calls": 0, "tokens_in": 0, "tokens_out": 0})
    for c in calls:
        t = out[(str(c.get("result_key")), int(c.get("attempt") or 1))]
        t["calls"] += 1
        for k in ("tokens_in", "tokens_out"):
            t[k] = None if t[k] is None or c.get(k) is None else t[k] + int(c[k])
    return out


def cached_totals(calls: list[dict[str, Any]]) -> dict[tuple[str, int], int | None]:
    """(result key, attempt) -> the sum of the call lines' ``tokens_in_cached`` (null when any line has none)."""
    out: dict[tuple[str, int], int | None] = defaultdict(int)
    for c in calls:
        key = (str(c.get("result_key")), int(c.get("attempt") or 1))
        value = c.get("tokens_in_cached")
        out[key] = None if out[key] is None or value is None else out[key] + int(value)
    return out


@dataclass
class Run:
    path: Path
    run: dict[str, Any]
    results: list[dict[str, Any]]  # the newest attempt per result key
    attempts: list[dict[str, Any]]  # every result line
    calls: list[dict[str, Any]]
    cut: dict[str, str] = field(default_factory=dict)  # file name -> a last line that did not parse

    @property
    def run_id(self) -> str:
        return str(self.run.get("run_id"))


def read_run(path: Path, *, check_totals: bool = True) -> Run:
    """A run directory: ``run.json``, its result lines and call lines (design §3.4 rules)."""
    run = read_json(path / "run.json", RUN_FORMAT)
    res, calls = read_lines(path / "results.jsonl"), read_lines(path / "calls.jsonl")
    cut = {name: lines.cut for name, lines in (("results.jsonl", res), ("calls.jsonl", calls)) if lines.cut}
    attempts = [r for r in res.rows if r.get("type", "result") == "result"]
    call_rows = [c for c in calls.rows if c.get("type", "call") == "call"]
    if check_totals:
        sums, cached = totals(call_rows), cached_totals(call_rows)
        for r in attempts:
            t = sums.get((str(r.get("result_key")), int(r.get("attempt") or 1)),
                         {"calls": 0, "tokens_in": 0, "tokens_out": 0})
            mine = {k: r.get(k) for k in ("calls", "tokens_in", "tokens_out")}
            if r.get("imported"):
                continue  # an imported run's numbers come from its ledger; it has no call lines
            if mine != t:
                raise FilesError("totals_mismatch", f"{r.get('result_key')} attempt {r.get('attempt')}: result {mine} "
                                                    f"!= call lines {t}")
            if "tokens_in_cached" in r:  # a result written before the cached count has no key: not checked
                lines = cached.get((str(r.get("result_key")), int(r.get("attempt") or 1)), 0)
                if r["tokens_in_cached"] != lines:
                    raise FilesError("totals_mismatch", f"{r.get('result_key')} attempt {r.get('attempt')}: result "
                                                        f"tokens_in_cached {r['tokens_in_cached']} != call lines {lines}")
    return Run(path, run, newest_results(attempts), attempts, call_rows, cut)


def spend(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """The run's spend over every call line of every attempt (interrupted ones included)."""
    t = totals([{**c, "result_key": "", "attempt": 1} for c in calls]).get(("", 1), {"calls": 0, "tokens_in": 0,
                                                                                    "tokens_out": 0})
    return {"calls": t["calls"], "tokens_in": t["tokens_in"], "tokens_out": t["tokens_out"]}
