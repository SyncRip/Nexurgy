"""Fixed-case runs (scoring E3, ``design.md`` section 6): the change path of ``design()`` without a stored revision.

A change of a stored revision is made of that revision's spec, metrics, holes and exact STEP (``ai_modeling.run_modeling``).
A fixed case has no part and no revision: its base is a STEP of the case's inputs (an imported edit) or the result of the
chain's first step. Both become a *transient* :class:`~app.models.ModelRevision`: built like the stored revision they stand
for, never added to a session, so a revision without a session reads as the root of its history
(``parent_contract.contract``) and nothing is written. ``ai_modeling.change_frame`` turns it into the inputs of ``design()``;
gate G-CHG (``tests/test_eval_change_path.py``) compares that path with ``run_modeling`` on a stored base.

Never ``result_state.project(...)`` for a fixed result (E0 check 7): the executor reads the unsaved result's report, scope and
feature check directly.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..cad.ops import OP_ID_RE, ModelSpec, StepBase
from ..models import ModelRevision
from ..services import revisions as rev_svc
from ..services.ai_modeling import ChangeFrame, ModelingResult, PartBrief, change_frame
from .cases import NS


class TransientBaseError(ValueError):
    """A case's base STEP is not a base the product would import (the case is defective, never the model's fault)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TransientBase:
    """A base revision that was never stored, with the bytes a stored one keeps in blobs: ``step`` the stored-form STEP the
    race compares with (``ParentModel.step``; ``revision.step_sha`` is its hash), ``imported`` the imported STEP the spec's base
    names (None for a design without an imported base)."""

    revision: ModelRevision
    step: bytes
    imported: bytes | None

    def frame(self, part: PartBrief, *, text: str, answers: list[dict[str, str]] | None = None, context: str | None = None,
              private: dict[str, Any] | None = None, base_facts: bool = False) -> ChangeFrame:
        """The inputs of ``design()`` for a change of this base (:func:`ai_modeling.change_frame`); the base is the head of its
        one-revision history, as a stored base is when nothing was saved after it. ``base_facts``: the run's option (C1a)."""
        return change_frame(self.revision, part, base_step=self.step, base_bytes=self.imported, text=text, answers=answers,
                            context=context, private=private, head=self.revision, base_facts=base_facts)


def transient_import_base(case_id: uuid.UUID | str, base: bytes) -> TransientBase:
    """The revision ``POST /parts/{id}/revisions/import`` would store for the STEP ``base`` (``revisions.import_file_version``):
    the audited, built import, with its metrics, features, holes and detected holes as ``create_revision`` stores them, no
    ops and no requirements. ``id`` is ``uuid5(NS, "base:<case id>")``; ``rev_no`` 1."""
    audit = rev_svc.audit_step_bytes(base)
    if not audit.accepted:
        raise TransientBaseError(audit.code or "base_audit_refused", f"the base STEP is refused by the source audit: {audit.message}")
    spec = ModelSpec(base=StepBase(blob_sha256=hashlib.sha256(base).hexdigest()), ops=[])
    result = rev_svc.build(spec, base)
    if not result.ok:
        raise TransientBaseError("base_import_failed", "the base STEP could not be imported: "
                                 + "; ".join(e.message for e in result.errors[:3]))
    rev_svc.checked_step(result)  # the stored STEP reads back as the built solid, as at a save
    rev = _revision(uuid.uuid5(NS, f"base:{case_id}"), spec, result, source="import", requirements=None,
                    checks={"step_audit": audit.model_dump(mode="json")})
    return TransientBase(rev, result.artifacts.step, base)


def transient_design_base(case_id: uuid.UUID | str, res: ModelingResult, *, step_no: int = 1,
                          imported: bytes | None = None) -> TransientBase:
    """The revision ``ai_modeling.save`` would store for the built design in ``res`` (``res.design`` set, as ``design()``
    returns it): its final spec, its requirements and the engine stage's check of the stored-form STEP
    (``checks.conformance``, ``requirements_sha256``, ``mode``: what ``parent_contract.contract`` reads), metrics and holes of
    the stored result (``res.design.engine.result``). ``imported``: the imported STEP of the design's own base, when it had
    one. ``rev_no`` 1; ``id`` is ``uuid5(NS, "base:<case id>:<step_no>")``."""
    d, outcome = res.design, res.outcome
    if d is None or outcome is None or d.engine is None:
        raise ValueError("a transient base needs a built design with its engine result")
    rev = _revision(uuid.uuid5(NS, f"base:{case_id}:{step_no}"), d.spec, d.engine.result, source="ai",
                    requirements=outcome.requirements,
                    checks={"conformance": d.engine_report, "requirements_sha256": outcome.requirements_sha256, "mode": outcome.mode})
    return TransientBase(rev, d.engine.result.artifacts.step, imported if d.spec.base is not None else None)


def op_counter_of(rev: ModelRevision) -> int:
    """The highest op number a revision's ops use: the ``Part.op_counter`` a part holds once it is saved (ids never come back),
    so the ``PartBrief`` of a chain's next step."""
    return max((int(o["id"][2:]) for o in rev.ops or [] if isinstance(o, dict) and OP_ID_RE.match(o.get("id", ""))), default=0)


def stored_form(value: Any) -> Any:
    """``value`` as a JSONB column hands it back: Postgres keeps the keys of an object ordered by length, then by bytes, drops
    the sign of a zero (``-0.0`` is ``0.0``) and reads a float of 1e16 or more as the integer it spells. The modeling agent's
    prompt prints the base's metrics and holes as JSON text, so a transient base must carry what a stored revision has, or
    the model would read other bytes than the product sends for the same change (gate G-CHG compares the requests;
    ``tests/test_eval_change_path.py`` pins this function against a real JSONB round trip)."""
    if isinstance(value, dict):
        return {k: stored_form(value[k]) for k in sorted(value, key=lambda k: (len(k.encode()), k.encode()))}
    if isinstance(value, list):
        return [stored_form(v) for v in value]
    if isinstance(value, float):
        if value == 0.0:
            return 0.0
        if abs(value) >= 1e16 and value.is_integer():
            return int(Decimal(repr(value)))
    return value


def _revision(rev_id: uuid.UUID, spec: ModelSpec, result: Any, *, source: str, requirements: list[Any] | None,
              checks: dict[str, Any]) -> ModelRevision:
    """A revision of ``spec`` built as ``result``, with the columns ``create_revision`` fills from a build (``revisions.py``,
    ``rev = ModelRevision(...)``); never added to a session. ``step_sha`` is the sha256 of the stored-form STEP, as a stored
    revision's blob key is; every JSON column is in :func:`stored_form`, as a stored revision reads back."""
    data = result.model_dump(mode="json")
    return ModelRevision(
        id=rev_id, rev_no=1, source=source, status="ready",
        base=stored_form(spec.base.model_dump(mode="json")) if spec.base else None,
        ops=stored_form([o.model_dump(mode="json") for o in spec.ops]),
        build_key=result.build_key, kernel_version=result.kernel_version,
        metrics=stored_form(data["metrics"]), features=stored_form(data["features"]), holes=stored_form(data["holes"]),
        detected_holes=stored_form(data.get("detected_holes", [])),
        errors=[], warnings=stored_form(data["warnings"]), step_sha=hashlib.sha256(result.artifacts.step).hexdigest(),
        body_kind=rev_svc.body_kind_of(result), requirements=stored_form(requirements), checks=stored_form(checks))


# --- one attempt of a fixed case (E3 design §6.2-6.5) ----------------------------------------------------------------------

#: The material of every fixed case's part (the value of every real-model validation run's part; G-CHG used it too), so a
#: recorded run and the change-path gate send the same ``<part>`` line.
FIXED_MATERIAL = "AL6061-T651"
#: The save-only checks a fixed result never gets (E0 check 7): reported as not run, never as passed.
NOT_RUN_CHECKS = ["part_metadata", "scope_contract", "modify_report", "parent_contract_check", "formal_grade",
                  "engine_equivalence", "verification"]
CASE_INPUT_MISMATCH, CASE_TIMEOUT, CASE_CRASHED = "case_input_mismatch", "case_timeout", "case_crashed"


class CaseInputError(ValueError):
    """The case's inputs or truth are not what its manifest lists (or its base is not one the product would import)."""


def _utc() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def case_inputs(bundle_dir: str | Any, case: dict[str, Any]) -> dict[str, bytes]:
    """The case's input files from the unpacked bundle, each checked against the manifest (``case_input_mismatch``); the
    truth file is checked too but never returned (only the grader reads it)."""
    from pathlib import Path

    root = Path(bundle_dir) / "cases" / case["key"]
    out = {}
    for part in ("inputs", "truth"):
        for name, digest in (case.get(part) or {}).items():
            path = root / part / name
            data = path.read_bytes() if path.is_file() else None
            if data is None or hashlib.sha256(data).hexdigest() != digest:
                # a truth file is never named in a record (design AC40 e)
                raise CaseInputError(f"{part}/{name} is not the file the manifest lists" if part == "inputs"
                                     else "a truth file is not the one the manifest lists")
            if part == "inputs":
                out[name] = data
    return out


def check_of(d: Any) -> tuple[str, dict[str, Any]]:
    """The check of an unsaved result, read directly (design §6.4; never ``result_state.project``): the status (``passed``
    / ``passed_limited`` when the scope is not full / ``failed`` / ``unknown``) and its numbers."""
    from ..cad.conformance import report_scope

    report = d.engine_report or d.report or {}
    scope = report_scope(report)
    raw = report.get("status")
    status = ("passed" if scope.get("scope") == "full" else "passed_limited") if raw == "passed" else (
        "failed" if raw == "failed" else "unknown")
    items = [i for i in report.get("items") or [] if isinstance(i, dict)]
    try:
        features = rev_svc.feature_check(d.spec, d.result, execution_policy=d.policy)
    except Exception as exc:  # noqa: BLE001 - a feature-check crash is reported, never a verdict
        features = {"status": "error", "error": f"{type(exc).__name__}"}
    return status, {
        "items_total": len(items), "items_failed": sum(1 for i in items if i.get("status") == "failed"),
        "items_not_evaluated": sum(1 for i in items if i.get("status") == "not_evaluated"),
        "unrequested": len(report.get("unrequested") or []), "scope": scope.get("scope"),
        "scope_reasons": list(scope.get("scope_reasons") or []),
        "features": (features or {}).get("status") if isinstance(features, dict) else None,
        "not_run": list(NOT_RUN_CHECKS)}


class CallSink:
    """``trace.record_scope`` sink of one attempt (design §6.2): each finished request is written at once as its own
    ``ai_calls`` row (a short transaction, ``lock_timeout`` 3 s, redacted as every stored record, no ``blobs`` row: its
    whole turn is rebuilt from the bundle), then its call line is appended. A row that cannot be written is logged and its
    line still written."""

    def __init__(self, job: dict[str, Any], calls_path: Any, step: Any) -> None:
        self.job, self.calls_path, self.step = job, calls_path, step
        self.lines: list[dict[str, Any]] = []
        self.unwritten: list[str] = []

    def __call__(self, call: Any) -> None:
        import logging

        from sqlalchemy import text as sql

        from ..db import session_scope
        from ..services import ai as ai_svc
        from ..services.ai_modeling import redact_calls
        from . import benchmark_files as bf

        job = self.job
        call.request["benchmark"] = {"run": job["run_id"], "case": job["case_key"], "repeat": job["repeat"],
                                     "attempt": job["attempt"]}
        call.full_messages = {}
        try:
            with session_scope() as db:
                db.execute(sql("SET LOCAL lock_timeout = '3s'"))
                ai_svc.record_calls(db, redact_calls([call]), None)
        except Exception:  # noqa: BLE001 - the line is the record that lasts; the row is compared by the tests
            logging.getLogger(__name__).warning("benchmark call %s was not written as a row", call.id, exc_info=True)
            self.unwritten.append(str(call.id))
        ident = getattr(call, "identity", None) or {}
        response = call.response if isinstance(call.response, dict) else {}
        line = {"type": "call", "id": str(call.id), "result_key": job["result_key"], "attempt": job["attempt"],
                "step": self.step(), "role": ident.get("role"), "is_repair": ident.get("is_repair"),
                "purpose": call.purpose, "slot": ident.get("slot"), "config_version": ident.get("config_version"),
                "provider": call.provider, "model_id": call.model_id, "status": call.status,
                "failure_class": call.failure_class, "error_code": call.error_code, "latency_ms": call.latency_ms,
                "tokens_in": call.tokens_in, "tokens_out": call.tokens_out, "simulated": bool(call.simulated),
                "created_at": call.created_at,
                "prompt_version": ((call.request or {}).get("system_prompt") or {}).get("version"),
                # the cached part of tokens_in and the time to the first text piece, as the provider reported them
                "tokens_in_cached": _count(response.get("tokens_in_cached")),
                "first_token_ms": _count(response.get("first_token_ms"))}
        self.lines.append(line)
        bf.append_line(self.calls_path, line)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _brief(case: dict[str, Any], op_counter: int = 0) -> PartBrief:
    return PartBrief(case["key"], case.get("part_name") or case["key"], FIXED_MATERIAL, op_counter)


def run_case(job: dict[str, Any], *, interrupt: Any = None) -> dict[str, Any]:
    """One attempt of one fixed case (design §6.2): its result line (§3.3), with the artifacts and call lines written.

    ``job``: ``run_id``, ``result_key``, ``case_key`` (``<family>/<key>``), ``case`` (the manifest entry), ``bundle_dir``
    (the unpacked ``<family>/<version>`` root), ``repeat``, ``attempt``, ``execution_policy``, ``snapshot`` (the run's
    frozen model), ``price`` (or None), ``max_calls`` and ``used_calls`` (the batch's cap and its call lines so far),
    ``run_dir``, ``variant`` (the run's modeling options, ``{}`` or absent: all off; ``ModelingOptions.from_variant``).
    Each step with a ``design()`` result carries ``repairs`` by kind (``benchmark_metrics.step_repairs``) and ``timings``
    (``request-timings/1``, ``app/cad/timings.py``; null when ``design()`` gave none). ``interrupt``:
    a callable that returns True once the attempt must stop (SIGTERM in the child)."""
    import dataclasses
    import json
    import time
    from datetime import UTC, datetime
    from pathlib import Path

    from ..ai import call_identity, retry, trace
    from ..ai import outcome_class as oc
    from ..ai.modeling_options import ModelingOptions
    from ..ai.providers.base import ProviderError
    from ..db import session_scope
    from ..services import ai as ai_svc
    from ..services import ai_modeling
    from . import benchmark_metrics as bm
    from . import graders
    from .redo import documents_of
    from .versions import code_tree_sha256

    case, policy = job["case"], job["execution_policy"]
    run_dir = Path(job["run_dir"])
    family, key = job["case_key"].split("/", 1)
    art = run_dir / "cases" / family / key / str(job["repeat"]) / str(job["attempt"])
    started = _utc()
    current_step = [0]
    sink = CallSink(job, run_dir / "calls.jsonl", lambda: current_step[0])
    steps_out: list[dict[str, Any]] = []
    stopped = (lambda: bool(interrupt())) if interrupt else None

    def result(status: str, klass: str, code: str | None, grade: dict[str, Any] | None = None,
               check_status: str | None = None) -> dict[str, Any]:
        lines = sink.lines
        tokens_in = None if any(c["tokens_in"] is None for c in lines) else sum(c["tokens_in"] for c in lines)
        tokens_out = None if any(c["tokens_out"] is None for c in lines) else sum(c["tokens_out"] for c in lines)
        cached = [c.get("tokens_in_cached") for c in lines]
        cost, cost_status = bm.cost_of(tokens_in, tokens_out, job.get("price"))
        while len(steps_out) < int(case.get("steps") or 1):
            steps_out.append({"n": len(steps_out) + 1, "status": "not_reached"})
        return {
            "type": "result", "result_key": job["result_key"], "run_id": job["run_id"], "case_key": job["case_key"],
            "entry": case["entry"], "class": case["class"], "repeat": job["repeat"], "attempt": job["attempt"],
            "inputs_sha256": hashlib.sha256(json.dumps(case.get("inputs"), sort_keys=True).encode()).hexdigest(),
            "truth_sha256": (case.get("truth") or {}).get("truth.json"),
            "status": status, "outcome_class": klass, "error_code": code, "steps": steps_out,
            "check_status": check_status, "grade": grade,
            "calls": len(lines), "tokens_in": tokens_in, "tokens_out": tokens_out,
            "tokens_unknown": sum(1 for c in lines if c["tokens_in"] is None or c["tokens_out"] is None),
            "tokens_in_cached": None if None in cached else sum(cached),
            "cached_unknown": cached.count(None),
            "simulated": bool(job["snapshot"].get("simulated")) or any(c["simulated"] for c in lines),
            "cost_fen": cost, "cost_status": cost_status,
            "wall_ms": sum(int(s.get("design_ms") or 0) for s in steps_out),
            "model_ms": sum(int(c["latency_ms"] or 0) for c in lines),
            "model_ids_reported": sorted({c["model_id"] for c in lines if c["status"] == "ok" and c["model_id"]}),
            "prompt_versions": sorted({c["prompt_version"] for c in lines if c.get("prompt_version")}),
            "code_tree_sha256": code_tree_sha256(), "unwritten_rows": sink.unwritten,
            "artifacts": sorted(p.relative_to(run_dir).as_posix() for p in art.rglob("*") if p.is_file())
            if art.is_dir() else [],
            "started_at": started, "finished_at": _utc()}

    try:
        inputs = case_inputs(job["bundle_dir"], case)
    except (CaseInputError, OSError) as exc:
        return {**result("failed", oc.OUTCOME_SYSTEM, CASE_INPUT_MISMATCH), "error": str(exc)[:300]}
    try:
        with session_scope() as db:
            provider, cfg = ai_svc.provider_from_snapshot(db, job["snapshot"], "modeling")
    except ProviderError as exc:
        return result("failed", oc.classify("failed", exc.code)[0], exc.code)

    entry = case["entry"]
    if entry == "part_modify_chain":
        texts = [inputs[f"step{i}.txt"].decode("utf-8") for i in range(1, int(case["steps"]) + 1)]
    else:
        texts = [inputs["request.txt"].decode("utf-8")]
    context = inputs["context.txt"].decode("utf-8") if "context.txt" in inputs else None
    base = None
    if entry == "part_modify":
        try:
            base = transient_import_base(f"{family}/{key}", inputs["base.step"])
        except TransientBaseError as exc:
            return {**result("failed", oc.OUTCOME_SYSTEM, CASE_INPUT_MISMATCH), "error": f"{exc.code}: {exc}"[:300]}

    limits = retry.CallLimits(max_calls=job.get("max_calls"), used_calls=int(job.get("used_calls") or 0),
                              cancelled=stopped)
    options = ModelingOptions.from_variant(job.get("variant"))  # the run's variant (P1 / C1); {} or absent: all off
    brief = _brief(case)
    built: list[bytes] = []
    check_status = None
    res = None
    with retry.limits_scope(limits), trace.record_scope(sink):
        for n, text in enumerate(texts, 1):
            current_step[0] = n
            kind = "model_create" if base is None else "model_modify"
            identity = call_identity.CallIdentity(request_kind=kind, root_request_id=uuid.UUID(job["result_key"]),
                                                  execution_policy=policy, call_scope="fixed_case")
            engine = ai_modeling.EngineRun(ai_modeling.engine_request({}),
                                           interrupt=(lambda: "cancelled" if stopped and stopped() else None),
                                           t0=datetime.now(UTC))
            extra: dict[str, Any] = {}
            if base is not None:
                frame = base.frame(brief, text=text, context=context, base_facts=options.base_facts)  # C1a: the run's variant
                engine = dataclasses.replace(engine, parent=frame.parent)
                extra = {"current": frame.current, "base_bytes": frame.base_bytes, "contract": frame.basis}
            t0 = time.monotonic()
            try:
                with call_identity.scope(identity):
                    res = ai_modeling.design(provider=provider, cfg=cfg, part=brief, text=text, context=context,
                                             policy=policy, engine=engine, previews=False, options=options, **extra)
            except Exception as exc:  # noqa: BLE001 - a crash of the product is the system's, recorded with its type
                steps_out.append({"n": n, "request_kind": kind, "status": "failed",
                                  "design_ms": int((time.monotonic() - t0) * 1000)})
                return {**result("failed", oc.OUTCOME_SYSTEM, "internal_error"), "error": type(exc).__name__}
            ms = int((time.monotonic() - t0) * 1000)
            repairs = bm.step_repairs(res.steps)
            if res.status != "built" or res.design is None or res.design.engine is None:
                steps_out.append({"n": n, "request_kind": kind, "status": "failed", "design_ms": ms, "repairs": repairs,
                                  "timings": res.timings})
                err = res.error or {}
                code = oc.error_code(err) or ("needs_clarification" if res.status == "needs_clarification" else None)
                status_in = "needs_input" if res.status == "needs_clarification" else "failed"
                klass, _ = oc.classify(status_in, code, oc.error_failure_class(err), res.steps)
                asked = res.status == "needs_clarification" or code == "turbo_clarification_refused"
                return result("asked" if asked else "failed", klass, code, None, check_status)
            d = res.design
            step = d.engine.result.artifacts.step
            check_status, numbers = check_of(d)
            art.mkdir(parents=True, exist_ok=True)
            name = "model.step" if len(texts) == 1 else f"step{n}.step"
            (art / name).write_bytes(step)
            (art / (f"check{n}.json" if len(texts) > 1 else "check.json")).write_text(
                json.dumps({"status": check_status, **numbers}, sort_keys=True, indent=1), encoding="utf-8")
            # the spec and the requirement list it was checked under, as a redo stores them (scoring E5: a reviewer
            # item's packet rebuilds F from the spec and C from the list)
            (art / (f"spec{n}.json" if len(texts) > 1 else "spec.json")).write_text(
                json.dumps(documents_of(d, res.outcome)["spec"], sort_keys=True, indent=1), encoding="utf-8")
            steps_out.append({"n": n, "request_kind": kind, "status": "built", "design_ms": ms, "repairs": repairs,
                              "check_status": check_status, "check": numbers,
                              "step_sha256": hashlib.sha256(step).hexdigest(), "timings": res.timings})
            built.append(step)
            if n < len(texts):  # the chain's next step changes this step's design
                base = transient_design_base(f"{family}/{key}", res, step_no=n,
                                             imported=base.imported if base is not None else None)
                brief = _brief(case, op_counter_of(base.revision))
    t0 = time.monotonic()
    g = graders.grade_case(Path(job["bundle_dir"]) / "cases" / key, built, bundle_dir=Path(job["bundle_dir"]))
    grade_ms = int((time.monotonic() - t0) * 1000)
    art.mkdir(parents=True, exist_ok=True)
    (art / "grade.json").write_text(json.dumps({"verdict": g.verdict, "valid": g.valid, "items": g.items,
                                                "details": g.details}, sort_keys=True, indent=1, default=str),
                                    encoding="utf-8")
    if not g.valid:
        return result("failed", oc.OUTCOME_SYSTEM, graders.GRADER_ERROR, None, check_status)
    versions = {s.get("version") for s in g.details.get("steps") or [] if s.get("version")}
    grade = {"verdict": g.verdict, "grader": case.get("grader"), "grader_sha256": job.get("grader_sha256"),
             "grader_version": sorted(versions)[0] if len(versions) == 1 else sorted(versions),
             "items_total": g.items.get("total"), "items_failed": len(g.items.get("failed") or []),
             "items_failed_ids": list(g.items.get("failed") or [])[:20], "grade_ms": grade_ms}
    return result("succeeded", oc.OUTCOME_OK, None, grade, check_status)
