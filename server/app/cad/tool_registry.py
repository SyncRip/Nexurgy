"""CAD tool registry: environments, real health, capability table and per-operation tool order (cad_engines/README.md).

The complementary tools ``cadquery`` (CadQuery 2.8), ``build123d`` (build123d 0.12), ``ocp`` (bare OCP 7.9) and
``simplecadapi`` (SimpleCADAPI 2.2.7, its own static OCCT 7.9.3) run as isolated worker processes from the environments
under ``engine_env_root``; each one creates and edits. A tool
is available only when a real probe inside its own environment passed (``cad_engines/probe.py``: the target profile —
one OCP distribution at 7.9.3.1.1, binding 7.9.3.1, OCCT 7.9.3 libraries, the exact library version —, a box smoke
test, the route module and its ``CAPABILITIES``). Probe results are cached per environment until ``refresh`` or until
the environment's files change; probes run outside the registry lock, at most one per environment at a time.

:func:`order` is pure given a health snapshot: for one operation (``create`` or ``edit``) it keeps the tools the
policy allows that are available and whose ``CAPABILITIES`` cover the operation's feature tokens (:func:`plan_needs`),
puts the preferred tool first when it is usable (a preference, never a lock: an unusable preferred tool is skipped
with its reason) and orders the rest by the frozen :data:`PREFERENCE` table, with the rule as reason.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cad_engines.protocol import TOOLS

from ..config import SERVER_DIR, get_settings

LABELS = {"cadquery": "CadQuery 2.8 · OCP 7.9", "build123d": "Build123d 0.12 · OCP 7.9", "ocp": "OCP 7.9 (OCCT 7.9.3)",
          "simplecadapi": "SimpleCADAPI 2.2.7 · OCCT 7.9.3"}
#: Environment folder of each tool under engine_env_root.
ENVS = {"build123d": "b123d", "cadquery": "cq", "ocp": "ocp", "simplecadapi": "scad"}
KINDS = ("create", "edit")
RUN_PY = SERVER_DIR / "cad_engines" / "run.py"
PROBE_PY = SERVER_DIR / "cad_engines" / "probe.py"
#: Feature token prefix -> the CAPABILITIES list that must name it.
TOKEN_KINDS = {"op": "ops", "loop": "loops", "seg": "segments", "path": "paths", "mode": "modes", "loft": "lofts",
               "select": "selects", "hole": "holes", "shell": "shells", "input": "inputs"}
#: Auto order per operation kind: the first rule whose tokens meet the operation's needs (an empty set always matches)
#: orders the tools; its code and detail are the decision's reason. Frozen: changing it changes recorded scheduling.
#: ``simplecadapi`` is last in every rule until race data justifies another place.
PREFERENCE: dict[str, tuple[tuple[str, frozenset[str], tuple[str, ...], str], ...]] = {
    "create": (
        ("exact_curves", frozenset({"seg:bspline_rational", "seg:bspline_multispan", "loop:ellipse"}),
         ("ocp", "build123d", "cadquery", "simplecadapi"),
         "rational / multi-span B-splines or ellipses: bare OCP builds them directly as Geom curves"),
        ("curved_bodies", frozenset({"op:loft", "op:sweep", "op:revolve"}),
         ("build123d", "cadquery", "ocp", "simplecadapi"),
         "lofts, sweeps and revolves: build123d's topology API"),
        ("prismatic", frozenset(), ("cadquery", "build123d", "ocp", "simplecadapi"),
         "boxes, prisms, holes and edge rounds: CadQuery's parametric solid API"),
    ),
    "edit": (
        ("curved_edit", frozenset({"op:loft", "op:sweep", "op:revolve"}),
         ("build123d", "cadquery", "ocp", "simplecadapi"),
         "an edit that rebuilds lofted, swept or revolved material: build123d's topology API"),
        ("edge_round_edit", frozenset({"op:fillet", "op:chamfer"}), ("cadquery", "build123d", "ocp", "simplecadapi"),
         "an edit that rounds or bevels edges: CadQuery's fillet / chamfer API"),
        ("local_edit", frozenset(), ("ocp", "build123d", "cadquery", "simplecadapi"),
         "a local boolean edit of an exact part: bare OCP booleans and anchors"),
    ),
}

_CACHE: dict[Path, tuple[tuple, dict[str, Any]]] = {}  # env dir -> (stamp, probe outcome)
_INFLIGHT: dict[Path, Future] = {}  # env dir -> its running probe
_LOCK = threading.Lock()  # guards _CACHE and _INFLIGHT only; never held during a probe


@dataclass(frozen=True)
class ToolHealth:
    """What a real probe of one tool's environment found; ``reason`` is None exactly when ``available``."""

    tool: str
    available: bool
    reason: dict[str, str] | None
    runtime: dict[str, Any] | None
    capabilities: dict[str, Any]
    checked_at: str
    versions: dict[str, Any] = field(default_factory=dict)

    def missing(self, needs: Iterable[str]) -> list[str]:
        """The feature tokens this tool's CAPABILITIES do not name (an unknown token kind is never supported)."""
        out = []
        for token in needs:
            kind, _, name = token.partition(":")
            if name not in (self.capabilities.get(TOKEN_KINDS.get(kind, "")) or ()):
                out.append(token)
        return sorted(out)


def env_dir(tool: str) -> Path:
    return Path(get_settings().engine_env_root) / ENVS[tool]


def command(tool: str) -> list[str]:
    """argv prefix that runs one job of ``tool`` (the runner appends the job folder)."""
    if tool not in TOOLS:
        raise ValueError(f"unknown CAD tool {tool!r}")
    return [str(env_dir(tool) / "bin" / "python"), "-I", str(RUN_PY)]


def worker_env(home: Path) -> dict[str, str]:
    """Environment of worker and probe processes: no API secrets, no inherited library search path, temp at home."""
    return {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "HOME": str(home), "TMPDIR": str(home)}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def health(refresh: bool = False) -> dict[str, ToolHealth]:
    """Health of every tool from a cached real probe per environment. An environment whose files changed is re-probed
    in the background while callers keep its cached entry; a caller waits only for an environment it has no entry for,
    or, with ``refresh``, for a probe of every environment (joining one already running)."""
    keys = {t: (env_dir(t), _stamp(t)) for t in TOOLS}
    found, waits = {}, {}
    with _LOCK:
        for tool, (root, stamp) in keys.items():
            cached = None if refresh else _CACHE.get(root)
            if cached and cached[0] == stamp:
                found[tool] = cached[1]
                continue
            if root not in _INFLIGHT:
                _INFLIGHT[root] = Future()
                threading.Thread(target=_probe_into_cache, args=(tool, root, stamp, _INFLIGHT[root]),
                                 name=f"cad-tool-probe-{tool}", daemon=True).start()
            if cached:
                found[tool] = cached[1]  # stale: served while its re-probe runs
            else:
                waits[tool] = _INFLIGHT[root]
    found |= {tool: running.result() for tool, running in waits.items()}
    return {t: ToolHealth(t, **found[t]) for t in TOOLS}


def catalog(refresh: bool = False) -> dict[str, Any]:
    """The tool table of ``GET /cad/tools``: each tool's label, availability, reason, versions and capabilities, the
    API process's own runtime profile, and ``checked_at`` (the oldest probe time)."""
    from .runtime_profile import api_profile

    snap = health(refresh)
    return {"tools": [{"id": t, "label": LABELS[t], "available": h.available, "reason": h.reason,
                       "versions": h.versions, "capabilities": h.capabilities} for t, h in snap.items()],
            "api": api_profile(), "checked_at": min(h.checked_at for h in snap.values())}


def plan_needs(ops: list[dict[str, Any]], *, edit: bool = False, prepare: bool = False,
               surface: bool = False) -> set[str]:
    """Feature tokens of a protocol plan in the vocabulary tools declare in CAPABILITIES: ``mode:create|edit``,
    ``op:<op>`` (a pattern's base shapes too), ``loop:<kind>``, ``seg:<kind>`` plus ``seg:bspline_rational`` (unequal
    weights) and ``seg:bspline_multispan`` (over two knots), ``path:segments|space`` of sweeps,
    ``loft:ordered|bounded_c1``, ``select:group`` (an edge GROUP), ``hole:flush``, ``shell:walls`` (per-face wall
    thickness), ``input:prepare`` (``prepare``: the edit input is an imported base the worker fuses / fixes first) and
    ``input:surface`` (``surface``: the edit input is a surface body, faces / shells outside every solid)."""
    needs: set[str] = ({"mode:edit" if edit else "mode:create"} | ({"input:prepare"} if prepare else set())
                       | ({"input:surface"} if edit and surface else set()))
    for op in ops:
        _op_needs(op, needs)
        base = op.get("base") if op["op"] == "pattern" else None
        for sh in [{"op": "hole", **base["hole"]}] if isinstance(base, dict) else base or ():
            _op_needs(sh, needs)
    return needs


def _op_needs(op: dict[str, Any], needs: set[str]) -> None:
    kind = op["op"]
    needs.add(f"op:{kind}")
    if kind == "sweep":
        needs.add("path:" + next(k for k in ("space", "segments") if k in op["path"]))
    if kind == "loft":
        needs |= {f"loft:{v}" for v in (op.get("pairing"), op.get("interpolation")) if v in ("ordered", "bounded_c1")}
    if "group" in (op.get("edges") or {}):
        needs.add("select:group")
    if kind == "hole" and op.get("flush"):
        needs.add("hole:flush")
    if kind == "shell" and op.get("walls"):
        needs.add("shell:walls")
    prof = op.get("profile") or {}
    loops = [prof.get("outer"), *(prof.get("inner") or ()), *(s.get("loop") for s in op.get("sections") or ()),
             (op.get("section") or {}).get("loop")]
    for lp in (lp for lp in loops if lp):
        (lkind, value), = lp.items()
        needs.add(f"loop:{lkind}")
        for seg in value if lkind == "segments" else ():
            (seg_kind, spec), = seg.items()
            needs.add(f"seg:{seg_kind}")
            if seg_kind == "bspline":
                if max(spec["weights"]) - min(spec["weights"]) > 1e-12 * max(spec["weights"]):
                    needs.add("seg:bspline_rational")
                if len(spec["knots"]) > 2:
                    needs.add("seg:bspline_multispan")


def order(kind: str, needs: Iterable[str], *, preferred: str = "auto", allowed: Sequence[str] = TOOLS,
          exclude: Iterable[str] = (), snapshot: dict[str, ToolHealth] | None = None) -> dict[str, Any]:
    """The scheduling decision for one operation: ``{kind, preferred, allowed, order, selected, reason, candidates}``.

    ``order`` lists the tools to try, serially; ``selected`` is its first entry or None. ``exclude`` drops tools this
    operation already ruled out (a tool-specific failure). ``snapshot`` defaults to the cached :func:`health`."""
    if kind not in KINDS or preferred not in ("auto", *TOOLS) or not set(allowed) <= set(TOOLS):
        raise ValueError(f"cannot schedule {kind!r} with preferred={preferred!r} allowed={list(allowed)!r}")
    snap = health() if snapshot is None else snapshot
    needs, excluded = set(needs), set(exclude)
    candidates, usable = [], []
    for tool in TOOLS:
        h = snap[tool]
        missing = h.missing(needs)
        supported = None if not (h.available or h.capabilities) else not missing
        reason = (_reason("not_allowed", f"{tool} is not in the allowed tools") if tool not in allowed
                  else h.reason or (_reason("unsupported", f"{tool} does not support {', '.join(missing)}")
                                    if missing else None)
                  or (_reason("ruled_out", f"{tool} already failed this operation") if tool in excluded else None))
        candidates.append({"tool": tool, "available": h.available, "supported": supported, "reason": reason,
                           "missing": missing if supported is False else []})  # the features it lacks (AC30)
        if reason is None:
            usable.append(tool)
    code, _, prefer, why = next(rule for rule in PREFERENCE[kind] if not rule[1] or rule[1] & needs)
    ranked = [t for t in prefer if t in usable]
    if preferred != "auto" and preferred in ranked:
        ranked.remove(preferred)
        ranked.insert(0, preferred)
        code, why = "preferred", f"{preferred} is the preferred tool; then {why}"
    elif preferred != "auto":
        cand = next(c for c in candidates if c["tool"] == preferred)
        why = f"the preferred {preferred} is skipped ({cand['reason']['detail']}); {why}"
    if ranked:
        skipped = [f"{c['tool']} ({c['reason']['code']})" for c in candidates if c["tool"] not in usable]
        reason = _reason(code, why + (f"; skipped {', '.join(skipped)}" if skipped else ""))
    else:
        none_support = all(c["supported"] is False for c in candidates if c["tool"] in allowed)
        reason = _reason("unsupported" if none_support else "unavailable",
                         "; ".join(f"{c['tool']}: {c['reason']['detail']}" for c in candidates))
    return {"kind": kind, "preferred": preferred, "allowed": list(allowed), "order": ranked,
            "selected": ranked[0] if ranked else None, "reason": reason, "candidates": candidates}


def _reason(code: str, detail: str) -> dict[str, str]:
    return {"code": code, "detail": detail}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _stamp(tool: str) -> tuple:
    """Cheap change marker of an environment (file sizes and mtimes); a change makes the cached probe stale."""
    root = env_dir(tool)
    files = [root / "pyvenv.cfg", root / "bin" / "python", *sorted(root.glob("lib/python*/site-packages"))]
    return tuple((p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in files)


def _probe_into_cache(tool: str, root: Path, stamp: tuple, done: Future) -> None:
    """Thread body of one probe: caches the outcome under ``root`` unless the probe raised (its waiters re-raise)."""
    try:
        outcome = _probe(tool, root)
    except BaseException as e:
        with _LOCK:
            del _INFLIGHT[root]
        done.set_exception(e)
        return
    with _LOCK:
        _CACHE[root] = (stamp, outcome)
        del _INFLIGHT[root]
    done.set_result(outcome)


def _probe(tool: str, root: Path) -> dict[str, Any]:
    """The real probe of the environment at ``root``: the keyword arguments of a ToolHealth (minus the tool)."""
    checked_at = _now()

    def down(code: str, detail: str, runtime: dict | None = None) -> dict[str, Any]:
        return {"available": False, "reason": _reason(code, detail), "runtime": runtime, "capabilities": {},
                "checked_at": checked_at}

    if not (root / "bin" / "python").exists():
        return down("env_missing", f"{root / 'bin' / 'python'} is not installed")
    code, report, err = _run_json([str(root / "bin" / "python"), "-I", str(PROBE_PY), tool])
    if code != 0 or not report or not report.get("healthy"):
        problems = (report or {}).get("problems") or [f"probe exited {code}: {err}"]
        return down("unhealthy", "; ".join(problems), (report or {}).get("runtime"))
    runtime = report["runtime"]
    versions = {"python": runtime.get("python"), "ocp": runtime.get("ocp_version"), **runtime.get("distributions", {})}
    return {"available": True, "reason": None, "runtime": runtime, "capabilities": report.get("capabilities") or {},
            "checked_at": checked_at, "versions": versions}


def _run_json(argv: list[str]) -> tuple[int | None, dict | None, str]:
    """(exit code, stdout JSON or None, stderr tail) of a probe run in its own session under the job time limit."""
    with tempfile.TemporaryDirectory(prefix="cad-tool-probe-") as home:
        try:
            proc = subprocess.Popen(argv, cwd=home, env=worker_env(Path(home)), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError as e:
            return None, None, str(e)
        try:
            out, err = proc.communicate(timeout=get_settings().engine_job_timeout_s)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            return None, None, "probe timed out"
    try:
        report = json.loads(out)
    except ValueError:
        report = None
    return proc.returncode, report if isinstance(report, dict) else None, err.decode("utf-8", "replace")[-800:]


__all__ = ["ENVS", "KINDS", "LABELS", "PREFERENCE", "TOOLS", "ToolHealth", "catalog", "command", "env_dir", "health",
           "order", "plan_needs", "sha256_file", "worker_env"]
