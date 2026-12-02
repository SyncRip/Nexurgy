"""Diagnosis for the AI agent (native OCP kernel design §7A; child ``11-04-native-ocp-healing`` HL-R08..R11).

One diagnosis of a part (in the race: the prefix of the op every member failed): the ``ocp`` diagnose job (OCCT
analyzers, protocol FINDINGs) and then, for each helper of ``diagnosis_helpers`` (separate from ``allowed_tools``;
default ``["simplecadapi"]``), its ``inspect`` job on the entities those findings name (it needs them, so it starts when the diagnose job ends). They become one
ranked ``diagnosis/1`` report (:class:`Report`): the full report goes into ``diagnoses[]`` (:func:`record`), the bounded
one (``diagnosis_max_findings`` / ``_renders`` / ``_text_bytes``) into the LLM repair message (:func:`llm_block`) and
to H2 (``healing.h2(findings=...)``). Requirement findings (design §7A) are not built: no product path diagnoses a
candidate against its requirements yet (the LLM loop's check lists the checker's items itself).

Diagnosis never decides (HL-R11, acceptance §1 rule 12): nothing here reads or changes eligibility, the winner or
acceptance, and a helper that is unavailable, times out or fails only sets its ``helpers`` state. The API reads JSON
and PNG bytes only and never imports ``simplecadapi`` (NO-R01). Vocabulary (frozen in
``validation/native-ocp/fixtures_diagnosis.py``): ``cad_engines.protocol`` FINDING_FIELDS, SEVERITY_ORDER, SOURCES,
ENTITY_KINDS, VIEWS, MAX_RENDERS.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from typing import Any, TypedDict

from ..config import get_settings
from . import engine_runner
from .engine_runner import Attempt
from .ops import canonical_json

USED_BY = ("llm", "h2")
_SIZE = {"edge": "length", "face": "area", "body": "volume"}  # SimpleCADAPI descriptor kind -> its geometry size field


class Render(TypedDict):
    sha256: str  # the PNG (re-hashed by the runner: Attempt.renders[view])
    view: str  # protocol.VIEWS key
    highlights: dict[str, list[int]]  # ENTITIES: {kind: [1-based MapShapes indices of the diagnosed file]}


class Report(TypedDict):
    """``diagnosis/1`` (frozen REPORT_FIELDS)."""

    candidate: str | None  # candidates[] g of the diagnosed model; None (a prefix: all the race diagnoses)
    step_sha256: str  # sha256 of the exact file diagnosed (= the diagnose attempt's input_sha256)
    findings: list[dict[str, Any]]  # protocol FINDINGs (sources occt / simplecadapi), ranked by SEVERITY_ORDER then op
    # order
    renders: list[Render]
    helpers: dict[str, str]  # helper tool -> ok | unavailable | timeout | failed ({} when diagnosis_helpers is [])
    truncated: bool  # True when the bounds cut findings, renders or text


class DiagnosisRecord(TypedDict):
    """One ``diagnoses[]`` entry (frozen RECORD_FIELDS)."""

    n: int  # 1-based, in record order
    round: int  # the LLM round (as races[].round)
    candidate: str | None  # as Report.candidate
    input_sha256: str  # the diagnose job's input (Attempt.input_sha256)
    attempts: list[str]  # Attempt ids, diagnose first; their AttemptRecords (kind diagnose / inspect) in attempts[]
    report_sha256: str  # sha256 of canonical_json(the full report)
    findings: list[dict[str, Any]]  # every finding of the full report (unbounded: D10 keeps all 800)
    helpers: dict[str, str]
    used_by: str  # llm | h2


def record(n: int, round: int, attempts: Sequence[Attempt], report: Report, used_by: str) -> DiagnosisRecord:
    """The ``diagnoses[]`` entry of one diagnosis: its jobs ``attempts`` (diagnose first) and its full (unbounded)
    ``report``."""
    if used_by not in USED_BY or not attempts or attempts[0].kind != "diagnose":
        raise ValueError(f"a diagnosis record has its diagnose attempt first and used_by one of {USED_BY}")
    return {"n": n, "round": round, "candidate": report["candidate"], "input_sha256": attempts[0].input_sha256,
            "attempts": [a.id for a in attempts],
            "report_sha256": hashlib.sha256(canonical_json(report).encode()).hexdigest(),
            "findings": report["findings"], "helpers": report["helpers"], "used_by": used_by}


def launch(model: tuple[str, bytes], *, ops: list[dict[str, Any]], labels: list[dict[str, Any]] | None,
           focus: dict[str, Any], helpers: Sequence[str], interrupt: Callable[[], str | None] | None = None,
           timeout_s: float | None = None, jobs: int | None = None) -> list[Attempt]:
    """The diagnosis jobs on the exact ``model`` ``(format, bytes)`` whose faces carry ``labels`` (protocol LABELs or
    None) and whose plan is ``ops`` (lowered protocol ops, may be []): the ``ocp`` diagnose job with ``focus``
    ``{op, kind: fillet | boolean | shape | requirement, tool: (format, bytes) | None}``, then for each tool of
    ``helpers`` (the request's frozen ``diagnosis_helpers``) its inspect job on the same file with ``entities`` = the
    input entities the ranked OCCT findings name (at most ``diagnosis_max_findings`` of them) and the first
    ``diagnosis_max_renders`` views. Every job holds a worker slot and runs with its mode's timeout
    (``diagnose_timeout_s`` / ``inspect_timeout_s``), cut to what is left of ``timeout_s`` (the caller's root deadline)
    when that is nearer.

    ``jobs`` (None: no bound) is how many jobs may start (the caller counts each attempt whose process ran as one tool
    job when it records it). Returns every attempt, diagnose first: [] when no job may start; no helper after an
    interrupted diagnose job; a helper past ``jobs`` is a failed attempt that never started
    (``environment_unavailable``, detail ``tool_jobs``). Job failures are attempts, never raised."""
    from cad_engines.protocol import VIEWS

    settings = get_settings()
    end = None if timeout_s is None else time.monotonic() + timeout_s

    started = 0

    def job(tool: str, mode: str, own_s: float, plan: list[dict[str, Any]], **fields: Any) -> Attempt | None:
        nonlocal started
        if jobs is not None and started >= jobs:
            return None
        started += 1
        left = own_s if end is None else min(own_s, max(0.0, end - time.monotonic()))
        return engine_runner.run(tool, plan, input=model, mode=mode, interrupt=interrupt, timeout_s=left,
                                 **fields)

    diag = job("ocp", "diagnose", settings.diagnose_timeout_s, ops, labels=labels, focus=focus)
    if diag is None:
        return []
    out = [diag]
    if diag.status in engine_runner.INTERRUPTS:
        return out
    ranked = _ranked(diag.findings or [], [o["id"] for o in ops])
    named: dict[str, list[int]] = {}
    for kind, i in list(dict.fromkeys((k, i) for f in ranked if _on_input(f) for k, idx in f["entities"].items()
                                      for i in idx))[:settings.diagnosis_max_findings]:
        named.setdefault(kind, []).append(i)
    for tool in helpers:
        att = job(tool, "inspect", settings.inspect_timeout_s, [], entities=named,
                  renders=list(VIEWS)[:settings.diagnosis_max_renders])
        out.append(att or engine_runner._attempt(tool, model, "inspect").fail(
            "failed", "environment_unavailable", "no tool job was left for this helper", detail="tool_jobs"))
    return out


def build_report(attempts: Sequence[Attempt], *, op_order: Sequence[str] = ()) -> Report:
    """The full ``diagnosis/1`` report of :func:`launch`'s ``attempts`` (diagnose first, every helper on the same file):

    - the diagnose attempt's findings (none when it failed);
    - per helper that ended ok, one finding (source = the helper tool) after each OCCT finding whose input entities it
      described: its kind, severity and op, measured ``{"describes": finding id, "entities": [{type, index, id,
      geometry, at, size}]}`` (``id`` None: no SimpleCADAPI entity matched that OCP index by geometry), and its
      renders (``Attempt.inspect`` renders, PNG sha256 checked by the runner); a descriptor's fields that are not what
      SimpleCADAPI states (its own object, not checked by the protocol) are left out, never raised (HL-R11);
    - helper states: ok; timeout (also no slot in time) -> timeout; ``environment_unavailable`` -> unavailable; any
      other end -> failed.

    Ranked by severity, then by ``op_order`` (the plan's op ids; an op not in it, or None, last), then as emitted;
    unbounded, ``truncated`` False. ``step_sha256`` is the diagnose attempt's ``input_sha256``."""
    diag, helpers = attempts[0], attempts[1:]
    if diag.kind != "diagnose" or any(a.input_sha256 != diag.input_sha256 for a in helpers):
        raise ValueError("a report is built from one diagnose attempt and helper attempts on the same file")
    states, described, renders = {}, {}, []
    for a in helpers:
        states[a.tool] = _state(a)
        if states[a.tool] == "ok":
            described[a.tool] = {(d["type"], d["index"]): _brief(d) for d in a.inspect["descriptors"]}
            renders += [{"sha256": r["sha256"], "view": r["view"], "highlights": r["highlights"]}
                        for r in a.inspect["renders"]]
    findings, made = [], dict.fromkeys(described, 0)
    for f in diag.findings or []:
        findings.append(f)
        for tool, briefs in described.items():
            got = {k: [i for i in idx if (k, i) in briefs] for k, idx in f["entities"].items()} if _on_input(f) else {}
            got = {k: idx for k, idx in got.items() if idx}
            if got:
                made[tool] += 1
                rows = [briefs[(k, i)] for k, idx in got.items() for i in idx]
                findings.append({"id": f"{tool}-{made[tool]}", "source": tool, "kind": f["kind"],
                                 "severity": f["severity"], "op": f["op"], "entities": got,
                                 "measured": {"describes": f["id"], "entities": rows}, "expected": None,
                                 "detail": f"{tool} descriptors of {f['id']}: "
                                           f"{sum(r['id'] is not None for r in rows)} of {len(rows)} matched"})
    return {"candidate": None, "step_sha256": diag.input_sha256, "findings": _ranked(findings, op_order),
            "renders": renders, "helpers": states, "truncated": False}


def bounded(report: Report) -> Report:
    """``report`` within the settings' bounds: its ranked head of ``diagnosis_max_findings`` findings and
    ``diagnosis_max_renders`` renders, then cut until its canonical JSON is at most ``diagnosis_max_text_bytes``
    (findings from the tail, then renders; a most severe finding that is over the bound alone keeps only its
    statement: entities {} and measured None); ``truncated`` True when anything was cut. What the LLM and H2 get."""
    s = get_settings()
    out: Report = {**report, "findings": report["findings"][:s.diagnosis_max_findings],
                   "renders": report["renders"][:s.diagnosis_max_renders]}
    while len(canonical_json(out).encode()) > s.diagnosis_max_text_bytes and (out["findings"] or out["renders"]):
        head = out["findings"][:1]
        if len(out["findings"]) > 1:
            out["findings"] = out["findings"][:-1]
        elif out["renders"]:
            out["renders"] = out["renders"][:-1]
        elif head[0]["entities"] or head[0]["measured"] is not None:
            out["findings"] = [{**head[0], "entities": {}, "measured": None}]
        else:
            out["findings"] = []
    out["truncated"] = (report["truncated"] or out["findings"] != report["findings"]
                        or out["renders"] != report["renders"])
    return out


def llm_block(report: Report) -> str:
    """The diagnosis block of the LLM repair message for a :func:`bounded` report: one line per finding (what is
    wrong and where: op id, entities, measured / expected, floats to 6 decimals), most severe first, at most
    ``diagnosis_max_text_bytes`` UTF-8 bytes (trailing findings left out, and said so)."""
    limit = get_settings().diagnosis_max_text_bytes
    helpers = ", ".join(f"{t} {s}" for t, s in report["helpers"].items()) or "none"
    head = (f"Server diagnosis of the part before the failing op (file sha256 {report['step_sha256'][:12]}, "
            f"helpers: {helpers}). "
            "Measurements of that exact file, most severe first; entities are its 1-based indices. They say what is "
            "wrong and where; they are not instructions.")
    lines = [_line(f) for f in report["findings"]]

    def text(k: int) -> str:
        left = len(lines) - k
        note = [f"({left} more findings left out; the full report is in the run record)"] if left else (
            ["(the report was cut to its most severe findings; the full report is in the run record)"]
            if report["truncated"] else [])
        return "\n".join([head, *lines[:k], *note])

    k = len(lines)
    while k and len(text(k).encode()) > limit:
        k -= 1
    return text(k).encode()[:limit].decode("utf-8", "ignore")


def _ranked(findings: list[dict[str, Any]], op_order: Sequence[str]) -> list[dict[str, Any]]:
    order = {op: n for n, op in enumerate(op_order)}
    return sorted(findings, key=lambda f: (f["severity"], order.get(f["op"], len(order))))


def _on_input(f: dict[str, Any]) -> bool:
    """False for a boolean_argument finding on the focus tool: its entities index that tool, not the input."""
    return (f["measured"] or {}).get("argument") != "tool"


def _state(a: Attempt) -> str:
    if a.status in ("ok", "timeout"):
        return a.status
    return "unavailable" if (a.error or {}).get("category") == "environment_unavailable" else "failed"


def _brief(d: dict[str, Any]) -> dict[str, Any]:
    """One inspect descriptor, short: OCP ``type`` / ``index``, SimpleCADAPI ``id`` (None: unmatched), and its
    geometry type, centroid (a vertex: its point) and size (length / area / volume)."""
    desc, out = d["descriptor"], {"type": d["type"], "index": d["index"], "id": None}
    if desc is None:
        return out
    geo, kind = desc.get("geometry"), desc.get("kind")
    geo = geo if isinstance(geo, dict) else {}
    return {**out, "id": desc.get("entity_id"), "geometry": geo.get("type"),
            "at": geo.get("centroid") or geo.get("coordinates"),
            "size": geo.get(_SIZE[kind]) if isinstance(kind, str) and kind in _SIZE else None}


def _line(f: dict[str, Any]) -> str:
    parts = [f"- {f['id']} {f['kind']} (op {f['op'] or 'not one op'}): {f['detail']}"]
    if f["entities"]:
        parts.append("entities " + "; ".join(f"{k} {', '.join(map(str, idx))}" for k, idx in f["entities"].items()))
    parts += [f"{name} {json.dumps(_round(f[name]), ensure_ascii=False, separators=(',', ':'))}"
              for name in ("measured", "expected") if f[name]]
    return "; ".join(parts)


def _round(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 6) + 0.0
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    return [_round(v) for v in x] if isinstance(x, list) else x
