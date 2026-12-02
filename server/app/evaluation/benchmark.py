"""The benchmark command: run fixed cases of packed bundles for frozen model configurations (E3 design §6.1, §6.6, §6.7).

    python -m app.evaluation.benchmark run --bundle <file.tar.gz> [--bundle ...] (--config <id> [--config ...] | --simulated)
        --k <1-10> --arm plain|A --purpose baseline|manual [--cases <family>/<key>,...] --out <dir>
        [--variant <option> ...] [--max-calls <n>] [--retry-after-s 600]
    python -m app.evaluation.benchmark run --resume <dir>
    python -m app.evaluation.benchmark case <attempt job file>        (internal: one attempt in a child process)

One run per configuration, all in one batch; one frozen snapshot and price per run; attempts interleave case x repeat x
configuration; each attempt runs in its own child process (one at a time) and is killed at the hard cap; provider and
system failures run once more after the main pass; ``--max-calls`` is the batch's hard cap on model requests. Every
refusal comes before any model call: exit 2, one JSON line ``{code, detail}`` on stderr, ``batch.json`` with status
``refused`` when the output directory could be used. Throwaway local databases only (refused when ``PARTROUTE_ENV`` is
``prod``). ``--variant`` (repeatable, arm A only) turns on a modeling option of ``ai/modeling_options.py`` for every attempt
of the batch (``run.json`` ``variant``, the job file, ``--resume`` reads it from ``run.json``); an unknown name or another
arm is refused ``variant_unavailable``. The files are described in ``benchmark_files``; the report is ``benchmark_report``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import SERVER_DIR, get_settings
from ..eval_cases.bundle import DESIGN_ENTRIES, PackError, verify_tree
from . import benchmark_files as bf
from .cases import NS

HARD_CAP_S_PER_STEP = 2400
MAX_ATTEMPTS = 2
KILL_GRACE_S = 30
EXIT_REFUSED, EXIT_INTERRUPTED = 2, 130
RETRY_CLASSES = ("provider_failure", "system_failure")


class Refused(Exception):
    def __init__(self, code: str, detail: Any = None) -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- bundles -------------------------------------------------------------------------------------------------------------

def unpack(bundle: Path, into: Path, expected_sha256: str | None = None) -> tuple[Path, dict[str, Any], str]:
    """Unpack a bundle archive into ``into`` and check it; (its ``<family>/<version>`` root, manifest, archive sha256)."""
    if not bundle.is_file():
        raise Refused("bundle_mismatch", f"{bundle.name}: no such file")
    digest = _sha(bundle)
    if expected_sha256 is not None and digest != expected_sha256:
        raise Refused("bundle_mismatch", f"{bundle.name}: not the bundle the batch started with")
    try:
        with tarfile.open(bundle, "r:gz") as tar:
            members = tar.getmembers()
            for m in members:
                if m.name.startswith(("/", "..")) or ".." in Path(m.name).parts or not (m.isfile() or m.isdir()):
                    raise Refused("bundle_mismatch", f"{bundle.name}: unsafe member {m.name}")
            tar.extractall(into, members=members, filter="data")
        roots = {Path(m.name).parts[:2] for m in members if len(Path(m.name).parts) >= 2}
        if len(roots) != 1:
            raise Refused("bundle_mismatch", f"{bundle.name}: not one case set")
        root = into.joinpath(*next(iter(roots)))
        manifest = verify_tree(root)
    except (tarfile.TarError, OSError, ValueError, PackError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused("bundle_mismatch", f"{bundle.name}: {exc}") from None
    return root, manifest, digest


# --- the batch -----------------------------------------------------------------------------------------------------------

def result_key(run_id: str, case_key: str, repeat: int) -> str:
    return str(uuid.uuid5(NS, f"result:{run_id}:{case_key}:{repeat}"))


class Batch:
    """The state of one batch while it runs (its files are the record)."""

    def __init__(self, out: Path, batch: dict[str, Any], roots: dict[str, Path], manifests: dict[str, dict[str, Any]],
                 runs: dict[str, dict[str, Any]], snapshots: dict[str, dict[str, Any]]) -> None:
        self.out, self.batch, self.roots, self.manifests = out, batch, roots, manifests
        self.runs, self.snapshots = runs, snapshots
        self.stop_reason: str | None = None
        self.child: subprocess.Popen | None = None
        self.interrupted = threading.Event()

    # files
    def save_batch(self) -> None:
        self.batch["calls_so_far"] = self.used_calls()
        bf.write_json(self.out / "batch.json", self.batch)

    def save_run(self, run_id: str) -> None:
        bf.write_json(self.out / run_id / "run.json", self.runs[run_id])

    def used_calls(self) -> int:
        return sum(len(bf.read_lines(self.out / r / "calls.jsonl").rows) for r in self.runs)

    def attempts(self, run_id: str) -> list[dict[str, Any]]:
        return [r for r in bf.read_lines(self.out / run_id / "results.jsonl").rows if r.get("type") == "result"]

    def cases(self) -> list[tuple[str, dict[str, Any]]]:
        """(case key, manifest entry) in bundle and manifest order, the selected ones only."""
        selected = self.batch["case_keys"]
        out = []
        for family_version in self.batch["bundle_order"]:
            manifest = self.manifests[family_version]
            for case in manifest["cases"]:
                key = f"{manifest['family']}/{case['key']}"
                if key in selected:
                    out.append((key, case))
        return out


def _refuse(code: str, detail: Any, out: Path | None = None, batch: dict[str, Any] | None = None) -> int:
    print(json.dumps({"code": code, "detail": detail}, ensure_ascii=False, default=str), file=sys.stderr)
    if out is not None and out.is_dir() and batch is not None:
        bf.write_json(out / "batch.json", {**batch, "status": "refused", "refusal": {"code": code, "detail": detail}})
    return EXIT_REFUSED


def _freeze(config_ids: list[str], simulated: bool) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    """One snapshot and price per configuration, in one short transaction each; refusals before any model call."""
    from ..ai.providers.base import ProviderError
    from ..db import session_scope
    from ..services import ai as ai_svc
    from .settings import prices_out

    settings = get_settings()
    out = []
    if simulated:
        if not settings.ai_simulation:
            raise Refused("simulated_model", "--simulated needs PARTROUTE_AI_SIMULATION=true")
        with session_scope() as db:
            try:
                ai_svc.require_simulation_allowed()
                snap = ai_svc.freeze_model(db, "modeling", None)
            except ProviderError as exc:
                raise Refused("model_unavailable", exc.code) from None
        if not snap.get("simulated"):
            raise Refused("simulated_model", "a real configuration would freeze; --simulated runs only the simulated model")
        return [(snap, None)]
    for cid in config_ids:
        with session_scope() as db:
            try:
                snap = ai_svc.freeze_model(db, "modeling", cid)
            except ProviderError as exc:
                raise Refused("model_unavailable", {"config": cid, "code": exc.code}) from None
            if snap.get("simulated"):
                raise Refused("simulated_model", {"config": cid})
            if snap.get("config_id") != str(cid):
                raise Refused("model_unavailable", {"config": cid, "code": "substituted"})
            price = next((p for p in prices_out(db) if p["config_id"] == str(cid)), None)
        price = ({"price_id": price["price_id"], "in_fen_per_mtok": price["in_fen_per_mtok"],
                  "out_fen_per_mtok": price["out_fen_per_mtok"]} if price and price.get("price_id") else None)
        out.append((snap, price))
    return out


def public_model(snap: dict[str, Any]) -> dict[str, Any]:
    """The snapshot as a run records it: no credential, no base URL."""
    return {k: v for k, v in snap.items() if k not in ("credential", "base_url")}


def _start(args: argparse.Namespace) -> tuple[Batch | None, int | None]:
    from . import versions

    out = Path(args.out).expanduser()
    settings = get_settings()
    batch: dict[str, Any] = {"format": bf.BATCH_FORMAT, "batch_id": str(uuid.uuid4()), "status": "running",
                             "started_at": _now(), "arguments": {
                                 "bundles": [Path(b).name for b in args.bundle], "configs": list(args.config or []),
                                 "simulated": bool(args.simulated), "k": args.k, "arm": args.arm, "purpose": args.purpose,
                                 "cases": args.cases, "max_calls": args.max_calls, "retry_after_s": args.retry_after_s,
                                 "variants": list(getattr(args, "variant", None) or [])}}
    if settings.env == "prod":
        return None, _refuse("env_not_allowed", "PARTROUTE_ENV is prod: throwaway local stacks only")
    if bf.inside_repository(out):
        return None, _refuse("out_inside_repository", str(out))
    if out.exists() and any(out.iterdir()):
        return None, _refuse("out_not_empty", str(out))
    out.mkdir(parents=True, exist_ok=True)
    try:
        if args.arm not in bf.RUNNABLE_ARMS:
            raise Refused("arm_unavailable", args.arm)
        if args.purpose not in ("baseline", "manual"):
            raise Refused("purpose_unavailable", args.purpose)
        variants = list(getattr(args, "variant", None) or [])
        if unknown := [v for v in variants if v not in bf.VARIANTS]:
            raise Refused("variant_unavailable", {"unknown": unknown, "known": list(bf.VARIANTS)})
        if variants and args.arm != "A":
            raise Refused("variant_unavailable", {"arm": args.arm, "detail": "a variant runs on arm A only"})
        if not 1 <= int(args.k) <= 10:
            raise Refused("k_out_of_range", args.k)
        if args.max_calls is not None and int(args.max_calls) < 1:
            raise Refused("cap_too_low", args.max_calls)
        if bool(args.simulated) == bool(args.config):
            raise Refused("model_unavailable", "give --config (one or more) or --simulated")
        tmp = Path(tempfile.mkdtemp(prefix="e3-bundles-"))
        roots, manifests, order, sets = {}, {}, [], []
        for b in args.bundle:
            root, manifest, digest = unpack(Path(b), tmp / str(len(order)))
            fv = f"{manifest['family']}/{manifest['version']}"
            roots[fv], manifests[fv] = root, manifest
            order.append(fv)
            sets.append({"family": manifest["family"], "version": manifest["version"], "file": Path(b).name,
                         "bundle_sha256": digest,
                         "manifest_sha256": hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()})
        if len({m["execution_policy"] for m in manifests.values()}) != 1:
            raise Refused("policy_mismatch", {fv: m["execution_policy"] for fv, m in manifests.items()})
        if len({m["kind"] for m in manifests.values()}) != 1:
            raise Refused("kind_mismatch", {fv: m["kind"] for fv, m in manifests.items()})
        all_keys = {f"{m['family']}/{c['key']}": c for m in manifests.values() for c in m["cases"]}
        wanted = [k.strip() for k in (args.cases or "").split(",") if k.strip()] or list(all_keys)
        if unknown := [k for k in wanted if k not in all_keys]:
            raise Refused("unknown_case", unknown)
        if bad := [k for k in wanted if all_keys[k]["entry"] not in DESIGN_ENTRIES]:
            raise Refused("entry_not_runnable", bad)
        frozen = _freeze(list(args.config or []), bool(args.simulated))
    except Refused as exc:
        return None, _refuse(exc.code, exc.detail, out, {**batch, "bundles": []})
    policy = next(iter(manifests.values()))["execution_policy"]
    kind = next(iter(manifests.values()))["kind"]
    vers = {"code_version": settings.code_version, "code_tree_sha256": versions.code_tree_sha256(),
            "prompt_versions": versions.prompt_versions(), "cad_versions": versions.cad_versions()}
    runs, snapshots = {}, {}
    for snap, price in frozen:
        run_id = str(uuid.uuid4())
        snapshots[run_id] = snap
        runs[run_id] = {"format": bf.RUN_FORMAT, "run_id": run_id, "batch_id": batch["batch_id"], "case_sets": sets,
                        "kind": kind, "execution_policy": policy, "case_keys": wanted, "k": int(args.k), "arm": args.arm,
                        "variant": {v: True for v in bf.VARIANTS if v in variants}, "purpose": args.purpose,
                        "model": public_model(snap),
                        "simulated": bool(snap.get("simulated")), "price": price, "versions": vers,
                        "caches_not_cleared": ["provider_prompt_cache"], "status": "running", "started_at": _now(),
                        "finished_at": None, "spend": {"calls": 0, "tokens_in": 0, "tokens_out": 0}}
    batch.update(bundles=sets, bundle_paths=[str(Path(b).resolve()) for b in args.bundle], bundle_order=order,
                 run_ids=list(runs), case_keys=wanted, max_calls=args.max_calls, k=int(args.k),
                 retry_after_s=float(args.retry_after_s))
    state = Batch(out, batch, roots, manifests, runs, snapshots)
    for run_id in runs:
        (out / run_id / "attempts").mkdir(parents=True, exist_ok=True)
        bf.write_json(out / run_id / "attempts" / "snapshot.json", snapshots[run_id])  # never committed (design §3.7)
        state.save_run(run_id)
    state.save_batch()
    return state, None


def _resume(out: Path) -> tuple[Batch | None, int | None]:
    from ..ai.providers.base import ProviderError
    from ..db import session_scope
    from ..services import ai as ai_svc
    from . import versions

    try:
        batch = bf.read_json(out / "batch.json", bf.BATCH_FORMAT)
    except (OSError, ValueError) as exc:
        return None, _refuse("unknown_format", str(exc))
    if batch.get("status") == "refused":
        return None, _refuse("not_resumable", "the batch was refused")
    if get_settings().env == "prod":
        return None, _refuse("env_not_allowed", "PARTROUTE_ENV is prod")
    try:
        tmp = Path(tempfile.mkdtemp(prefix="e3-bundles-"))
        roots, manifests = {}, {}
        for i, (path, meta) in enumerate(zip(batch["bundle_paths"], batch["bundles"], strict=True)):
            root, manifest, _ = unpack(Path(path), tmp / str(i), meta["bundle_sha256"])
            fv = f"{manifest['family']}/{manifest['version']}"
            roots[fv], manifests[fv] = root, manifest
        runs, snapshots = {}, {}
        for run_id in batch["run_ids"]:
            runs[run_id] = bf.read_json(out / run_id / "run.json", bf.RUN_FORMAT)
            snapshots[run_id] = json.loads((out / run_id / "attempts" / "snapshot.json").read_text(encoding="utf-8"))
            if runs[run_id]["versions"]["code_tree_sha256"] != versions.code_tree_sha256():
                raise Refused("code_changed", run_id)
            with session_scope() as db:
                try:
                    ai_svc.provider_from_snapshot(db, snapshots[run_id], "modeling")
                except ProviderError as exc:
                    raise Refused("model_unavailable", {"run": run_id, "code": exc.code}) from None
    except Refused as exc:
        return None, _refuse(exc.code, exc.detail)
    batch["status"] = "running"
    for run in runs.values():
        run["status"] = "running"
    state = Batch(out, batch, roots, manifests, runs, snapshots)
    for run_id in runs:
        state.save_run(run_id)
    state.save_batch()
    return state, None


# --- attempts ------------------------------------------------------------------------------------------------------------

def _final(result: dict[str, Any] | None) -> bool:
    """A result that is not run again: a model class, a grade, a budget stop, or the last allowed availability attempt."""
    if result is None:
        return False
    return result.get("outcome_class") not in RETRY_CLASSES or int(result.get("attempt") or 1) >= MAX_ATTEMPTS


def _job(state: Batch, run_id: str, case_key: str, case: dict[str, Any], repeat: int, attempt: int) -> dict[str, Any]:
    fv = next(fv for fv, m in state.manifests.items() if case_key.startswith(m["family"] + "/"))
    grader = next((g for g in state.manifests[fv]["graders"] if g["id"] == case.get("grader")), {})
    return {"run_id": run_id, "batch_id": state.batch["batch_id"], "result_key": result_key(run_id, case_key, repeat),
            "case_key": case_key, "case": case, "bundle_dir": str(state.roots[fv]), "repeat": repeat, "attempt": attempt,
            "execution_policy": state.runs[run_id]["execution_policy"], "snapshot": state.snapshots[run_id],
            "price": state.runs[run_id]["price"], "max_calls": state.batch.get("max_calls"),
            "used_calls": state.used_calls(), "run_dir": str(state.out / run_id), "grader_sha256": grader.get("sha256"),
            "variant": dict(state.runs[run_id].get("variant") or {})}


def _failed(job: dict[str, Any], code: str, started: str) -> dict[str, Any]:
    case = job["case"]
    return {"type": "result", "result_key": job["result_key"], "run_id": job["run_id"], "case_key": job["case_key"],
            "entry": case["entry"], "class": case["class"], "repeat": job["repeat"], "attempt": job["attempt"],
            "inputs_sha256": hashlib.sha256(json.dumps(case.get("inputs"), sort_keys=True).encode()).hexdigest(),
            "truth_sha256": (case.get("truth") or {}).get("truth.json"), "status": "failed",
            "outcome_class": "system_failure", "error_code": code, "steps": [], "check_status": None, "grade": None,
            "calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_unknown": 0, "simulated": bool(job["snapshot"].get("simulated")),
            "cost_fen": None, "cost_status": "unknown", "wall_ms": 0, "model_ms": 0, "model_ids_reported": [],
            "prompt_versions": [], "code_tree_sha256": None, "artifacts": [], "started_at": started, "finished_at": _now()}


def _with_call_totals(state: Batch, job: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """A result the parent wrote (a crash or a timeout) owns the call lines its child left (one owner per call)."""
    lines = [c for c in bf.read_lines(state.out / job["run_id"] / "calls.jsonl").rows
             if c.get("result_key") == job["result_key"] and int(c.get("attempt") or 1) == job["attempt"]]
    t = bf.totals(lines).get((job["result_key"], job["attempt"]), {"calls": 0, "tokens_in": 0, "tokens_out": 0})
    return {**result, **t, "tokens_unknown": sum(1 for c in lines if c.get("tokens_in") is None or c.get("tokens_out") is None),
            "model_ms": sum(int(c.get("latency_ms") or 0) for c in lines)}


def _run_attempt(state: Batch, job: dict[str, Any], *, spawn: bool, child_command: list[str] | None,
                 hard_cap_s: float | None) -> dict[str, Any] | None:
    """One attempt; its result line, or None when the batch was interrupted during it (no result line)."""
    from . import fixed_runs

    started = _now()
    attempts_dir = state.out / job["run_id"] / "attempts"
    stem = f"{job['result_key']}-{job['attempt']}"
    if not spawn:
        result = fixed_runs.run_case(job, interrupt=state.interrupted.is_set)
        result["pid"] = os.getpid()
        bf.write_json(attempts_dir / f"{stem}.json", result)
        return None if state.interrupted.is_set() else result
    job_file = attempts_dir / f"{stem}.job.json"
    result_file = attempts_dir / f"{stem}.json"
    bf.write_json(job_file, {**job, "result_file": str(result_file)})
    cmd = (child_command or [sys.executable, "-m", "app.evaluation.benchmark", "case"]) + [str(job_file)]
    cap = hard_cap_s if hard_cap_s is not None else HARD_CAP_S_PER_STEP * int(job["case"].get("steps") or 1)
    proc = subprocess.Popen(cmd, cwd=SERVER_DIR, start_new_session=True)
    state.child = proc
    deadline = time.monotonic() + cap
    code = None
    try:
        while proc.poll() is None:
            if state.interrupted.is_set():
                _stop_child(proc)
                return None
            if time.monotonic() > deadline:
                _stop_child(proc, grace=5)
                code = fixed_runs.CASE_TIMEOUT
                break
            time.sleep(0.2)
    finally:
        if proc.poll() is None:  # an exception of the parent must not leave a child making model calls
            _stop_child(proc, grace=5)
        state.child = None
        job_file.unlink(missing_ok=True)  # it holds the snapshot; the result file holds ids and numbers only
    if state.interrupted.is_set():
        return None
    if code is None and result_file.is_file():
        try:
            return json.loads(result_file.read_text(encoding="utf-8"))
        except ValueError:
            pass
    result = _with_call_totals(state, job, _failed(job, code or fixed_runs.CASE_CRASHED, started))
    bf.write_json(result_file, result)
    return result


def _stop_child(proc: subprocess.Popen, grace: float = KILL_GRACE_S) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def _record(state: Batch, result: dict[str, Any]) -> None:
    bf.append_line(state.out / result["run_id"] / "results.jsonl", result)
    if result.get("outcome_class") == "budget_stop" or (
            state.batch.get("max_calls") and state.used_calls() >= int(state.batch["max_calls"])):
        state.stop_reason = "stopped_cap"


def _pending(state: Batch) -> list[tuple[str, str, dict[str, Any], int, int, dict[str, Any] | None]]:
    """(run, case key, case, repeat, next attempt, newest result) of every result not final, in the interleaved order."""
    newest: dict[str, dict[str, Any]] = {}
    for run_id in state.runs:
        for r in bf.newest_results(state.attempts(run_id)):
            newest[r["result_key"]] = r
    out = []
    for case_key, case in state.cases():
        for repeat in range(1, int(state.batch["k"]) + 1):
            for run_id in state.runs:
                key = result_key(run_id, case_key, repeat)
                last = newest.get(key)
                if not _final(last):
                    attempt = max(int(last["attempt"]) if last else 0, _used_attempt(state, run_id, key)) + 1
                    out.append((run_id, case_key, case, repeat, attempt, last))
    return out


def _used_attempt(state: Batch, run_id: str, key: str) -> int:
    """The highest attempt number any call line of ``key`` carries (0 when none): an interrupted attempt has call lines
    and no result line, and its number is never reused, or a result would own the call lines of two attempts."""
    return max((int(c.get("attempt") or 1) for c in bf.read_lines(state.out / run_id / "calls.jsonl").rows
                if c.get("result_key") == key), default=0)


def _execute(state: Batch, *, spawn: bool, child_command: list[str] | None, hard_cap_s: float | None,
             sleep: Callable[[float], None] = time.sleep) -> str:
    """The main pass, then one more attempt of each availability failure; the batch's final status."""
    for retry_pass in (False, True):
        for run_id, case_key, case, repeat, attempt, last in _pending(state):
            if state.stop_reason or state.interrupted.is_set():
                break
            if last is None and retry_pass:
                continue
            if last is not None and not retry_pass:
                continue  # an availability failure runs again after the main pass
            if last is not None:
                ended = datetime.fromisoformat(last["finished_at"]).timestamp()
                wait = ended + float(state.batch.get("retry_after_s") or 0) - time.time()
                while wait > 0 and not state.interrupted.is_set():  # a signal does not end a plain sleep early
                    step = min(wait, 1.0)
                    sleep(step)
                    wait -= step
                if state.interrupted.is_set():
                    break
            result = _run_attempt(state, _job(state, run_id, case_key, case, repeat, attempt), spawn=spawn,
                                  child_command=child_command, hard_cap_s=hard_cap_s)
            if result is None:
                break
            _record(state, result)
            state.save_batch()
    if state.interrupted.is_set():
        return "interrupted"
    return state.stop_reason or "completed"


def _finish(state: Batch, status: str) -> None:
    if status == "stopped_cap" and not _pending(state):
        status = "completed"  # the cap was reached by the batch's last result: nothing was left unrun
    for run_id, run in state.runs.items():
        calls = bf.read_lines(state.out / run_id / "calls.jsonl").rows
        run.update(status=status, finished_at=_now(), spend=bf.spend(calls))
        if status == "stopped_cap":
            done = {r["result_key"] for r in bf.newest_results(state.attempts(run_id)) if _final(r)}
            run["not_run"] = [f"{ck}#{rep}" for ck, _ in state.cases() for rep in range(1, int(state.batch["k"]) + 1)
                              if result_key(run_id, ck, rep) not in done]
        state.save_run(run_id)
    state.batch.update(status=status, finished_at=_now())
    state.save_batch()


def run_batch(args: argparse.Namespace, *, spawn: bool = True, child_command: list[str] | None = None,
              hard_cap_s: float | None = None, sleep: Callable[[float], None] = time.sleep,
              on_state: Callable[[Batch], None] | None = None) -> int:
    """``run``: a new batch or ``--resume``. Test hooks are arguments of this function, never command-line options."""
    state, code = _resume(Path(args.resume).expanduser()) if args.resume else _start(args)
    if state is None:
        return code if code is not None else EXIT_REFUSED
    if on_state:
        on_state(state)

    def handle(signum, _frame):  # noqa: ANN001 - signal handler
        state.interrupted.set()

    old = {s: signal.signal(s, handle) for s in (signal.SIGTERM, signal.SIGINT)} \
        if threading.current_thread() is threading.main_thread() else {}
    try:
        status = _execute(state, spawn=spawn, child_command=child_command, hard_cap_s=hard_cap_s, sleep=sleep)
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    _finish(state, status)
    return EXIT_INTERRUPTED if status == "interrupted" else 0


# --- the child -----------------------------------------------------------------------------------------------------------

def case_main(job_file: Path) -> int:
    """One attempt in this process: the product is imported before the attempt's clock starts."""
    from . import fixed_runs

    job = json.loads(job_file.read_text(encoding="utf-8"))
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    result = fixed_runs.run_case(job, interrupt=stop.is_set)
    result["pid"] = os.getpid()
    if stop.is_set():
        return EXIT_INTERRUPTED  # an interrupted attempt leaves no result
    bf.write_json(Path(job["result_file"]), result)
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.evaluation.benchmark", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--bundle", action="append", default=[])
    r.add_argument("--config", action="append", default=[])
    r.add_argument("--simulated", action="store_true")
    r.add_argument("--k", type=int, default=1)
    r.add_argument("--arm", default="plain")
    r.add_argument("--purpose", default="manual")
    r.add_argument("--cases", default="")
    r.add_argument("--out")
    r.add_argument("--max-calls", type=int, default=None)
    r.add_argument("--retry-after-s", type=float, default=600.0)
    r.add_argument("--variant", action="append", default=[])
    r.add_argument("--resume")
    c = sub.add_parser("case")
    c.add_argument("job_file")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "case":
        return case_main(Path(args.job_file))
    if not args.resume and (not args.out or not args.bundle):
        return _refuse("arguments", "run needs --bundle and --out (or --resume <dir>)")
    return run_batch(args)


if __name__ == "__main__":
    sys.exit(main())
