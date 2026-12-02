"""Grade the STEP files of one benchmark attempt against the case's truth (E3 design §5).

A grade is a verdict about the bytes only; the product's own check is reported apart. Every grader runs in a subprocess
of this interpreter (``sys.executable``, which has OCP, numpy and scipy) under ``-I -B``, so no grader can import the
product, and no database connection is held while it runs:

- the vendored unified-cad oracles through ``server/eval_graders/run.py`` (one JSON line);
- the evaluation kit's two scorers, read from the unpacked bundle's ``kit/`` directory, each file checked against the
  kit manifest (whose own sha256 must be :data:`KIT_MANIFEST_SHA256`) and copied into a fresh directory, run as the kit
  harness runs them (``validation/cad-ai/harness/kit16.py`` ``run_oracle``).

The grader call of a case is its ``truth/truth.json`` (written by the packer, ``app.eval_cases``):
``{"grader": "unified-cad", "oracle": <path under eval_graders>, "func": "check", "steps": [{"args": [...],
"kwargs": {...}}, ...]}`` (``"$STEP"`` marks the file) or ``{"grader": "kit16", "scorer": "references" | "composites",
"case": <kit id>}``. A result with no valid report (timeout, exit 2, no JSON, a refused import, a hash mismatch) is
tried once more inside the attempt, then gives no grade (``valid`` false, ``error.code = grader_error``).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import SERVER_DIR
from ..eval_cases.kit import KIT_MANIFEST_SHA256, SCORERS

GRADERS_DIR = SERVER_DIR / "eval_graders"
RUNNER = GRADERS_DIR / "run.py"
TIMEOUT_S = 600
GRADER_ERROR = "grader_error"

#: scorer -> (kit script, report file)
KIT_SCORERS = {name: (script, report) for name, (script, report, _) in SCORERS.items()}
#: How the kit harness starts a scorer under -I (``kit16.RUNNER``): the script's directory is appended, so
#: ``verify_composites`` finds its sibling ``verify_references``.
KIT_RUNNER = ("import os, runpy, sys; script = sys.argv[1]; sys.argv = sys.argv[1:]; "
              "sys.path.append(os.path.dirname(script)); runpy.run_path(script, run_name='__main__')")

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"


@dataclass(frozen=True)
class Grade:
    """``verdict`` is ``pass`` / ``fail`` / ``unknown`` when ``valid``; None when no grader gave a valid report."""

    verdict: str | None
    valid: bool
    items: dict[str, Any] = field(default_factory=dict)  # {total, failed: [ids]} summed over the steps
    details: dict[str, Any] = field(default_factory=dict)  # per step: version, ok, elapsed_s; or the error


class _NoReport(Exception):
    """The grader gave no valid report (the cause is the message)."""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def chain_verdict(states: list[bool | None]) -> str:
    """Every step passed -> pass; any step failed -> fail; otherwise (a step the grader could not decide) unknown."""
    if states and all(s is True for s in states):
        return PASS
    if any(s is False for s in states):
        return FAIL
    return UNKNOWN


def _unified(truth: dict[str, Any], step: Path, index: int, timeout_s: float) -> dict[str, Any]:
    calls = truth.get("steps") or [{}]
    if index >= len(calls):
        raise _NoReport(f"the truth names {len(calls)} step(s), not step {index + 1}")
    call = {"oracle": truth["oracle"], "func": truth.get("func", "check"), "args": calls[index].get("args") or ["$STEP"],
            "kwargs": calls[index].get("kwargs") or {}, "step": str(step)}
    try:
        cp = subprocess.run([sys.executable, "-I", "-B", str(RUNNER), json.dumps(call)], capture_output=True, text=True,
                            timeout=timeout_s, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        raise _NoReport(f"timeout after {timeout_s:g} s") from None
    lines = [ln for ln in cp.stdout.splitlines() if ln.strip()]
    try:
        report = json.loads(lines[-1]) if lines else None
    except ValueError:
        report = None
    if cp.returncode != 0 or not isinstance(report, dict) or "ok" not in report:
        why = (report or {}).get("error") if isinstance(report, dict) else None
        raise _NoReport(f"exit {cp.returncode}: {why or (cp.stderr or '')[-400:] or 'no report'}")
    return {"ok": report["ok"], "items_total": int(report.get("items_total") or 0),
            "items_failed": list(report.get("items_failed") or []), "version": report.get("version")}


def _kit_root(bundle_dir: Path, work: Path) -> Path:
    """A fresh copy of the bundle's ``kit/`` files, each checked against the kit manifest."""
    kit = bundle_dir / "kit"
    manifest_bytes = (kit / "manifest.json").read_bytes()
    if hashlib.sha256(manifest_bytes).hexdigest() != KIT_MANIFEST_SHA256:
        raise _NoReport("the kit manifest is not the frozen one")
    listed = {f["path"]: f["sha256"] for f in json.loads(manifest_bytes).get("files") or []}
    root = work / "kit"
    for path in sorted(p for p in kit.rglob("*") if p.is_file()):
        rel = path.relative_to(kit).as_posix()
        if rel in ("manifest.json", "manifest.sha256"):
            pass
        elif listed.get(rel) != sha256_file(path):
            raise _NoReport(f"kit file {rel} is not the one the kit manifest lists")
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, root / rel)
    return root


def _kit(truth: dict[str, Any], step: Path, bundle_dir: Path, timeout_s: float, work: Path) -> dict[str, Any]:
    scorer, kid = truth["scorer"], truth["case"]
    script, report_name = KIT_SCORERS[scorer]
    root = _kit_root(bundle_dir, work)
    out_dir = work / "report"
    out_dir.mkdir()
    oracle_sha256 = sha256_file(root / script)
    cmd = [sys.executable, "-I", "-B", "-c", KIT_RUNNER, str(root / script), "--candidate", f"{kid}={step}",
           "--output-dir", str(out_dir)]
    try:
        cp = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise _NoReport(f"timeout after {timeout_s:g} s") from None
    try:
        report = json.loads((out_dir / report_name).read_text(encoding="utf-8"))
        case = next(c for c in report.get("cases") or [] if c.get("id") == kid)
    except (OSError, ValueError, StopIteration):
        raise _NoReport(f"exit {cp.returncode} without a valid report for {kid}: {(cp.stderr or '')[-400:]}") from None
    problem = ("the report scored other bytes" if case.get("sha256") != sha256_file(step) else
               "the report names another scorer than the frozen one" if report.get("oracle_sha256") != oracle_sha256 else
               "the exit code disagrees with the report" if cp.returncode != (0 if case.get("automatic_pass") else 1) else None)
    if problem:
        raise _NoReport(problem)
    checks = [c for c in case.get("checks") or [] if isinstance(c, dict)]
    return {"ok": bool(case.get("automatic_pass")), "items_total": len(checks),
            "items_failed": [str(c.get("id")) for c in checks if c.get("status") == "fail"][:50],
            "version": report.get("oracle_version"), "not_judged": list(case.get("manual_pending") or [])}


def _grade_once(truth: dict[str, Any], steps: list[bytes], bundle_dir: Path | None, timeout_s: float) -> Grade:
    per_step: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="e3-grade-") as tmp:
        for i, data in enumerate(steps):
            work = Path(tmp) / f"step{i + 1}"
            work.mkdir()
            step = work / "model.step"
            step.write_bytes(data)
            t0 = time.monotonic()
            if truth.get("grader") == "kit16":
                if bundle_dir is None:
                    raise _NoReport("a kit case needs its bundle directory")
                rep = _kit(truth, step, bundle_dir, timeout_s, work)
            elif truth.get("grader") == "unified-cad":
                rep = _unified(truth, step, i, timeout_s)
            else:
                raise _NoReport(f"unknown grader {truth.get('grader')!r}")
            per_step.append({**rep, "elapsed_s": round(time.monotonic() - t0, 2)})
    states = [s["ok"] for s in per_step]
    verdict = chain_verdict(states) if len(states) > 1 else {True: PASS, False: FAIL}.get(states[0], UNKNOWN)
    items = {"total": sum(s["items_total"] for s in per_step),
             "failed": [f"s{n + 1}:{i}" if len(per_step) > 1 else i for n, s in enumerate(per_step) for i in s["items_failed"]]}
    return Grade(verdict, True, items, {"steps": per_step})


def grade(truth: dict[str, Any], steps: list[bytes], *, bundle_dir: Path | None = None,
          timeout_s: float = TIMEOUT_S, tries: int = 2) -> Grade:
    """The grade of one attempt's STEP files (one per step of the case). No valid report after ``tries`` tries: no
    grade, with ``details.error = {code: grader_error, message}``."""
    if not steps:
        return Grade(None, False, {}, {"error": {"code": GRADER_ERROR, "message": "no STEP to grade"}})
    last = ""
    for _ in range(max(1, tries)):
        try:
            return _grade_once(truth, steps, bundle_dir, timeout_s)
        except _NoReport as exc:
            last = str(exc)
        except (OSError, KeyError, ValueError) as exc:
            last = f"{type(exc).__name__}: {exc}"
    return Grade(None, False, {}, {"error": {"code": GRADER_ERROR, "message": last[:2000]}})


def grade_case(case_dir: Path, steps: list[bytes], *, bundle_dir: Path, timeout_s: float = TIMEOUT_S) -> Grade:
    """:func:`grade` with the truth read from a packed case (``<bundle>/cases/<key>/truth/truth.json``)."""
    truth = json.loads((case_dir / "truth" / "truth.json").read_text(encoding="utf-8"))
    return grade(truth, steps, bundle_dir=bundle_dir, timeout_s=timeout_s)
