"""The redo executor (scoring E4, design section 6; AC11, AC17; E2 follow-ups 1, 3, 5): one live part job made again, on
another model, from the inputs capture copied (``evaluation/capture.py``), never saved.

Registered for job kind ``redo`` by :func:`executors.load` (purpose ``modeling``: the job's named configuration is frozen at
claim, ``executors._freeze``; a configuration that is gone or not usable ends the job ``not_run`` / ``model_unavailable``,
never another model). One run:

1. **Inputs**, in one short session closed before any model call: the subject and its ``inputs`` detail, the model from
   the job's snapshot (``services.ai.provider_from_snapshot``; a ``ProviderError`` -> ``model_unavailable``), and, for a
   change, the base revision with its exact STEP (sha checked), its imported bytes and the head capture recorded, through
   ``ai_modeling.change_frame``, the function the served job used. The frame's input digest and the digest of what the
   base owes (``capture._sha256``) must equal the captured ones. Private context is read from the context build the
   subject names (``assistant_context.private_context_of``, the parse the served job used); answers are passed exactly as
   stored. A missing, unreadable or different input ends the job ``not_run`` / ``inputs_unavailable`` (the code in its
   summary): a redo never runs on other inputs. A base the served node imported and never committed:
   ``uncommitted_base``. A subject that is due for expiry or expired (``expiry.due_reason``, scoring E6):
   ``subject_expired``, nothing written.
2. **Budget**: a design-bound request asks ``ai_modeling.design_budget_error`` with the redo model's limits ->
   ``not_run`` / ``over_budget`` (availability, not quality).
3. **Run**: ``ai_modeling.design(previews=False)`` inside the captured team snapshot, with call limits and a CAD
   interrupt wired to the job's interrupt: a cancel, a yield (fallback user work, shutdown) or the hard cap stops the
   race (the runner kills its workers' process groups within about 0.1 s) and a streamed model request (within
   ``retry.CANCEL_POLL_S``), and the run ends :class:`~app.evaluation.executors.Interrupted` (nothing written). Calls are
   counted in memory as they reach the job's sink (one owner per call: no ``ai_calls`` read).
4. **Checks** of the unsaved result as the benchmark reads them (``fixed_runs.check_of``: report, scope, feature check;
   never ``result_state.project``); scope reasons as codes only.
5. **Artifacts** written **before** the write-back: ``model.step``, ``model.glb``, ``mesh.json``, then (scoring E5, the
   review packet's material) ``spec.json`` (the design's spec and its requirement list) and ``check.json`` (the full
   conformance report) under ``eval/live/<subject>/<result>/`` (no ``blobs`` row), one after another.
6. **Write-back** (``ExecResult.write``, inside the fenced ``queue.complete``): four inserts and no I/O: the ``extra``
   result, its ``outcome`` and ``check`` events (``live.insert_result``) and a ``check_report`` detail; and (scoring E5)
   one multi-row insert of its review jobs when reviewers were chosen, in a short session before the write-back
   (``reviewers.extra_jobs``: a result that built and whose check did not fail). The job ends
   ``succeeded`` for a model's result (built, model failure, asked) and ``failed`` with ``{code, class}`` for a provider or
   system outcome, whose result row is still written (availability per model).

The run opens no conversation, operation, run, node run, revision or message (AC17); its calls carry the job's
``evaluation`` scope and id (``executors._eval_calls``). Contract: the E4 task's design section 6 and
``.trellis/spec/backend/evaluation-queue.md``.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import reviewers
from .queue import ClaimedJob, ExecResult

log = logging.getLogger("partroute.evaluation")

#: The slot a redo's model is frozen under.
PURPOSE = "modeling"
#: Where a redo's artifacts live in the blob store (no ``blobs`` row; E6 deletes them with the subject's details).
LIVE_PREFIX = "eval/live/"
#: ``(artifact_keys name, file name, content type, BuildArtifacts attribute)``, written in this order.
ARTIFACTS = (("step", "model.step", "model/step", "step"), ("glb", "model.glb", "model/gltf-binary", "glb"),
             ("mesh", "mesh.json", "application/json", "mesh_json"))
#: ``(artifact_keys name, file name)`` of the JSON documents a review packet is built from (scoring E5), written after
#: :data:`ARTIFACTS`.
DOCUMENTS = (("spec", "spec.json"), ("check", "check.json"))
#: The classes whose result is the model's own (the job ``succeeded``); any other class ends the job ``failed``.
MODEL_RESULT_CLASSES = ("ok", "model_failure", "needs_clarification")


class _NotRun(Exception):
    """The redo cannot run: the job ends ``not_run`` with ``reason``; ``code`` says why (its summary)."""

    def __init__(self, reason: str, code: str) -> None:
        super().__init__(code)
        self.reason, self.code = reason, code


@dataclass(frozen=True)
class _Subject:
    id: uuid.UUID
    kind: str
    policy: str


@dataclass(frozen=True)
class Inputs:
    """What ``design()`` is given, rebuilt from the captured payload and immutable references (no ORM object)."""

    text: str
    context: str | None
    answers: list | None
    policy: str | None
    max_repairs: int | None
    part: Any  # ai_modeling.PartBrief
    options: Any  # ModelingOptions
    design_context: Any  # DesignDefinitionContext | None
    request: Any  # EngineRequest
    suggested: Any  # parameter_ledger.Accepted | None
    team_snapshot: dict | None
    private: dict | None
    frame: Any  # ai_modeling.ChangeFrame | None (a change)


class _Tally:
    """The nested call sink of one run: counts calls, tokens, reported model ids and prompt versions, then forwards each
    record to the job's durable sink. Calls may finish on the race's threads: counted under a lock."""

    def __init__(self, forward: Callable[[Any], None]) -> None:
        self.forward = forward
        self.calls = 0
        self.tokens_in: int | None = 0
        self.tokens_out: int | None = 0
        self.unknown = False
        self.models: set[str] = set()
        self.prompts: set[str] = set()
        self._lock = threading.Lock()

    def __call__(self, call: Any) -> None:
        try:
            with self._lock:
                self.calls += 1
                if call.tokens_in is None or call.tokens_out is None:
                    self.unknown = True
                self.tokens_in = None if self.tokens_in is None or call.tokens_in is None else self.tokens_in + call.tokens_in
                self.tokens_out = (None if self.tokens_out is None or call.tokens_out is None
                                   else self.tokens_out + call.tokens_out)
                if call.status == "ok" and call.model_id:
                    self.models.add(str(call.model_id)[:120])
                version = ((call.request or {}).get("system_prompt") or {}).get("version")
                if isinstance(version, str) and version:
                    self.prompts.add(version)
        finally:
            self.forward(call)


# --- the executor ------------------------------------------------------------------------------------------------------------

class RedoExecutor:
    """The ``redo`` job kind (module doc)."""

    def purpose_of(self, job: ClaimedJob) -> str | None:
        return PURPOSE

    def run(self, ctx: Any) -> ExecResult:
        ctx.check()
        try:
            subject, inputs, provider, cfg = load_inputs(ctx.job)
            _budget(inputs, cfg)
        except _NotRun as stop:
            log.info("evaluation redo %s: not run (%s: %s)", ctx.job.id, stop.reason, stop.code)
            return ExecResult(status="not_run", not_run_reason=stop.reason, summary={"code": stop.code})
        ctx.check()
        tally = _Tally(ctx.record_call)
        started = time.monotonic()
        res = _design(ctx, inputs, provider, cfg, tally)
        wall_ms = int((time.monotonic() - started) * 1000)
        produced = datetime.now(UTC)
        ctx.check()
        return _result(ctx, subject, res, tally, wall_ms=wall_ms, produced_at=produced)


EXECUTOR = RedoExecutor()


# --- 1. inputs ---------------------------------------------------------------------------------------------------------------

def load_inputs(job: ClaimedJob) -> tuple[_Subject, Inputs, Any, Any]:
    """The subject, the rebuilt inputs and the job's frozen model, read in one short session; :class:`_NotRun` when the
    model is not usable or an input is missing or differs from the captured one."""
    from sqlalchemy import func, select

    from ..ai.providers.base import ProviderError
    from ..db import session_scope
    from ..models import EvalDetail, EvalSubject
    from ..services import ai as ai_svc
    from . import expiry

    with session_scope() as db:
        try:
            provider, cfg = ai_svc.provider_from_snapshot(db, job.model_snapshot or {}, PURPOSE)
        except ProviderError as exc:
            raise _NotRun("model_unavailable", exc.code) from None
        subject = db.get(EvalSubject, job.subject_id) if job.subject_id is not None else None
        if subject is None or subject.task_kind != "part_model":
            raise _NotRun("inputs_unavailable", "subject_gone")
        # scoring E6: a subject that is due (by the database's clock) or already expired is never redone: its details go
        # in the next pass, and a redo writes files under its folder (design section 4, races)
        if subject.details_deleted_at is not None or expiry.due_reason(subject, db.scalar(select(func.now()))):
            raise _NotRun("inputs_unavailable", "subject_expired")
        payload = db.scalar(select(EvalDetail.payload).where(EvalDetail.subject_id == subject.id, EvalDetail.kind == "inputs")
                            .order_by(EvalDetail.created_at).limit(1))
        if not isinstance(payload, dict):
            raise _NotRun("inputs_unavailable", "inputs_gone")
        inputs = rebuild(db, subject, payload)
        return _Subject(subject.id, subject.task_kind, subject.execution_policy), inputs, provider, cfg


def rebuild(db: Any, subject: Any, payload: dict) -> Inputs:
    """The inputs of ``design()`` from the captured ``payload`` (``capture.payload_of``) and the references of ``subject``,
    checked against the captured digests; :class:`_NotRun` otherwise."""
    from ..ai.modeling_options import ModelingOptions
    from ..cad.requirements import DesignDefinitionContext
    from ..cad.tool_policy import ToolPolicy
    from ..services import ai_modeling
    from ..services.engine_pipeline import EngineRequest
    from .capture import INPUTS_VERSION

    if payload.get("v") != INPUTS_VERSION:
        raise _NotRun("inputs_unavailable", "inputs_version")
    try:
        options = ModelingOptions.from_variant(payload.get("options"))
    except (TypeError, ValueError):  # an option this image does not know: never dropped, never run without it
        raise _NotRun("inputs_unavailable", "options_unknown") from None
    try:
        part = payload["part"]
        brief = ai_modeling.PartBrief(str(part["number"]), str(part["name"]), part.get("material"),
                                      int(part.get("op_counter") or 0))
        raw_design = payload.get("design_context")
        design = DesignDefinitionContext.model_validate_json(raw_design) if raw_design is not None else None
        tools = payload.get("tools")
        if tools is None:
            request = EngineRequest()
        elif isinstance(tools, dict) and tools.get("v") == 3:
            request = EngineRequest(policy=ToolPolicy.of(tools), budget=dict(tools.get("budget") or {}),
                                    requested_outputs=tuple(tools["requested_outputs"]), units=tools["units"])
        else:
            raise ValueError("tools")
        suggested = _accepted(payload.get("suggested"))
        text, context, answers = payload["text"], payload.get("context"), payload.get("answers")
        if not isinstance(text, str) or (answers is not None and not isinstance(answers, list)):
            raise ValueError("text")
        team = payload.get("team_snapshot")
        max_repairs = payload.get("max_repairs")
    except (KeyError, TypeError, ValueError):  # pydantic's ValidationError is a ValueError
        raise _NotRun("inputs_unavailable", "inputs_unreadable") from None
    private = _private(db, subject, payload.get("private"))
    frame = _frame(db, subject, payload, brief, text=text, context=context, answers=answers, private=private,
                   base_facts=options.base_facts)
    if ai_modeling.compiler_builds(design, current=frame.current if frame is not None else None, drawing=None):
        raise _NotRun("inputs_unavailable", "compiler_builds")  # no model call to compare (capture skips it too)
    return Inputs(text=text, context=context, answers=answers, policy=payload.get("policy"), max_repairs=max_repairs,
                  part=brief, options=options, design_context=design, request=request, suggested=suggested,
                  team_snapshot=team if isinstance(team, dict) else None, private=private, frame=frame)


def _accepted(data: Any) -> Any:
    """``capture._suggested``'s plain lists back to ``parameter_ledger.Accepted`` (None stays None)."""
    from ..cad.parameter_ledger import Accepted

    if data is None:
        return None
    plan = {key: {name: list(quotes) for name, quotes in fields.items()} for key, fields in (data.get("plan") or {}).items()}
    return Accepted(tuple(str(s) for s in data["sentences"]), str(data["own"]), plan)


def _private(db: Any, subject: Any, given: Any) -> dict | None:
    """The private context the served call had: None when it had none, else the build the subject names, parsed as the
    served node parsed it (no build: the empty context, as there)."""
    from sqlalchemy import select

    from ..models import AiContextBuild
    from ..services.assistant_context import private_context_of

    if given is None:
        return None
    if given != "build":
        raise _NotRun("inputs_unavailable", "inputs_unreadable")
    if subject.context_build_id is None:
        return private_context_of(None)
    row = db.execute(select(AiContextBuild.private_context).where(AiContextBuild.id == subject.context_build_id)).first()
    if row is None:
        raise _NotRun("inputs_unavailable", "context_build_gone")
    return private_context_of(row[0], subject.source_op_id)


def _frame(db: Any, subject: Any, payload: dict, brief: Any, *, text: str, context: str | None, answers: list | None,
           private: dict | None, base_facts: bool) -> Any:
    """The change frame of a change (None for a new part), made by ``ai_modeling.change_frame`` as ``run_modeling`` made
    it, its input digest and owed digest equal to the captured ones."""
    from ..errors import AppError
    from ..models import ModelRevision
    from ..services import ai_modeling
    from ..services import revisions as rev_svc
    from ..storage import read_blob
    from .capture import _sha256

    base_ref, contract = payload.get("base"), payload.get("contract")
    if base_ref is None:
        if contract is not None or subject.base_revision_id is not None:
            raise _NotRun("inputs_unavailable", "inputs_mismatch")
        return None
    try:
        base_id = uuid.UUID(str(base_ref["revision_id"]))
        head_id = uuid.UUID(str(base_ref["head_revision_id"])) if base_ref.get("head_revision_id") else None
    except (KeyError, TypeError, ValueError):
        raise _NotRun("inputs_unavailable", "inputs_unreadable") from None
    if base_id != subject.base_revision_id or not isinstance(contract, dict):
        raise _NotRun("inputs_unavailable", "inputs_mismatch")
    base = db.get(ModelRevision, base_id)
    if base is None:  # the served node imported it and its transaction never committed, or it is gone
        raise _NotRun("uncommitted_base" if subject.capture_note == "uncommitted_base" else "inputs_unavailable",
                      "base_gone")
    if base.step_sha != base_ref.get("step_sha256") or base.step_sha != subject.base_step_sha:
        raise _NotRun("inputs_unavailable", "inputs_mismatch")
    step = None
    if base.step_sha:
        try:
            step = read_blob(db, base.step_sha)[0]
        except FileNotFoundError:
            raise _NotRun("inputs_unavailable", "base_step_gone") from None
        if hashlib.sha256(step).hexdigest() != base.step_sha:  # the worker gets exactly the base's STEP
            raise _NotRun("inputs_unavailable", "inputs_mismatch")
    head = db.get(ModelRevision, head_id) if head_id is not None else None
    if head_id is not None and head is None:
        raise _NotRun("inputs_unavailable", "head_gone")
    try:
        imported = rev_svc.base_bytes(db, rev_svc.spec_of(base))
    except AppError:
        raise _NotRun("inputs_unavailable", "base_step_gone") from None
    frame = ai_modeling.change_frame(base, brief, base_step=step, base_bytes=imported, text=text, answers=answers,
                                     context=context, private=private, head=head, base_facts=base_facts)
    if (frame.basis.frame.get("input_sha256") != contract.get("input_sha256")
            or _sha256(frame.basis.owed) != contract.get("owed_sha256")):
        raise _NotRun("inputs_unavailable", "inputs_mismatch")
    return frame


# --- 2. budget ---------------------------------------------------------------------------------------------------------------

def _budget(inputs: Inputs, cfg: Any) -> None:
    """A design-bound request's first prompt within the redo model's input budget (``run_modeling``'s check)."""
    if inputs.design_context is None:
        return
    from ..services import ai_modeling

    over = ai_modeling.design_budget_error(
        cfg, design_context=inputs.design_context, part=inputs.part, text=inputs.text,
        current=inputs.frame.current if inputs.frame is not None else None, context=inputs.context, private=inputs.private,
        answers=inputs.answers, policy=inputs.policy, options=inputs.options)
    if over is not None:
        raise _NotRun("over_budget", "context_over_budget")


# --- 3. run --------------------------------------------------------------------------------------------------------------------

def _design(ctx: Any, inputs: Inputs, provider: Any, cfg: Any, tally: _Tally) -> Any:
    """``design(previews=False)`` with the job's interrupt as the CAD interrupt and the call limits' cancel flag."""
    from ..ai import retry, trace
    from ..ai.team_prompt import team_scope
    from ..services import ai_modeling

    frame = inputs.frame
    stopped = ctx.interrupt.is_set
    engine = ai_modeling.EngineRun(inputs.request, interrupt=lambda: "cancelled" if stopped() else None,
                                   t0=datetime.now(UTC), suggested=inputs.suggested,
                                   parent=frame.parent if frame is not None else None)
    try:
        with team_scope(inputs.team_snapshot), retry.limits_scope(retry.CallLimits(cancelled=stopped)), \
                trace.record_scope(tally):
            return ai_modeling.design(
                provider=provider, cfg=cfg, part=inputs.part, text=inputs.text,
                current=frame.current if frame is not None else None,
                base_bytes=frame.base_bytes if frame is not None else None, answers=inputs.answers,
                context=inputs.context, private=inputs.private, policy=inputs.policy,
                design_context=inputs.design_context, max_repairs=inputs.max_repairs, engine=engine,
                contract=frame.basis if frame is not None else None, options=inputs.options, previews=False)
    except Exception:
        ctx.check()  # a failure while stopping is the stop (nothing written), never this job's failure
        raise


# --- 4-6. checks, artifacts, write-back ------------------------------------------------------------------------------------

def _classify(res: Any) -> tuple[str, str, str | None]:
    """``(result status, outcome class, error code)`` of one ``design()`` result, as the benchmark classifies one."""
    from ..ai import outcome_class as oc

    d = res.design
    if res.status == "built" and d is not None and d.engine is not None and d.engine.result is not None:
        return "succeeded", oc.OUTCOME_OK, None
    err = res.error or {}
    code = oc.error_code(err) or ("needs_clarification" if res.status == "needs_clarification" else None)
    klass, _ = oc.classify("needs_input" if res.status == "needs_clarification" else "failed", code,
                           oc.error_failure_class(err), res.steps)
    asked = res.status == "needs_clarification" or code == "turbo_clarification_refused"
    return ("asked" if asked else "failed"), klass, code


def check_of(d: Any) -> tuple[str, dict[str, Any]]:
    """The check of an unsaved result (``fixed_runs.check_of``) with the scope's reasons as codes only."""
    from . import fixed_runs
    from .live import reason_codes

    status, numbers = fixed_runs.check_of(d)
    return status, {**numbers, "scope_reasons": reason_codes(numbers.get("scope_reasons"))}


def _report(d: Any, status: str, numbers: dict[str, Any]) -> dict[str, Any]:
    """The ``check_report`` detail: the numbers and each requirement item's id, kind and status (codes, no text)."""
    report = d.engine_report or d.report or {}

    def code(value: Any) -> str | None:
        return str(value)[:40] if value is not None else None

    items = [{"requirement_id": code(i.get("requirement_id")), "kind": code(i.get("kind")), "status": code(i.get("status"))}
             for i in report.get("items") or [] if isinstance(i, dict)]
    return {"status": status, **numbers, "items": items}


def store_artifacts(subject_id: uuid.UUID, result_id: uuid.UUID, artifacts: Any,
                    documents: dict[str, Any] | None = None) -> dict[str, str]:
    """``model.step``, ``model.glb``, ``mesh.json``, then the JSON ``documents`` by :data:`DOCUMENTS` name (``spec.json``,
    ``check.json``) under ``eval/live/<subject>/<result>/`` (no ``blobs`` row), one after another (the local store writes
    ``<name>.tmp`` beside a key: ``model.step`` and ``model.glb`` share one). The keys written by name (an empty export is
    left out)."""
    import json

    from ..storage import blob_store

    store, keys = blob_store(), {}
    for name, file_name, content_type, attr in ARTIFACTS:
        data = getattr(artifacts, attr, b"") or b""
        if data:
            key = f"{LIVE_PREFIX}{subject_id}/{result_id}/{file_name}"
            store.put(key, data, content_type)
            keys[name] = key
    for name, file_name in DOCUMENTS:
        if (documents or {}).get(name) is not None:
            key = f"{LIVE_PREFIX}{subject_id}/{result_id}/{file_name}"
            store.put(key, json.dumps(documents[name], ensure_ascii=False, separators=(",", ":")).encode(),
                      "application/json")
            keys[name] = key
    return keys


def documents_of(d: Any, outcome: Any) -> dict[str, Any]:
    """The review packet's documents of an unsaved result: ``spec`` (the design's spec and the requirement list it was
    checked under, as a served revision stores them) and ``check`` (the full report ``check_of`` reads)."""
    return {"spec": {"spec": d.spec.model_dump(mode="json"),
                     "requirements": list(getattr(outcome, "requirements", None) or [])},
            "check": d.engine_report or d.report or {}}


def _result(ctx: Any, subject: _Subject, res: Any, tally: _Tally, *, wall_ms: int, produced_at: datetime) -> ExecResult:
    status, klass, code = _classify(res)
    job = ctx.job
    rid = uuid.uuid4()
    digest, keys, report = None, {}, {}
    check_status, numbers = "not_applicable", {}
    if status == "succeeded":
        d = res.design
        check_status, numbers = check_of(d)
        step = d.engine.result.artifacts.step
        digest = hashlib.sha256(step).hexdigest()
        keys = store_artifacts(subject.id, rid, d.engine.result.artifacts, documents_of(d, res.outcome))
        report = _report(d, check_status, numbers)
        ctx.check()  # artifacts of a stopped run stay under the subject's prefix until E6; no row names them
    snap = job.model_snapshot or {}
    identity = {"model_config_id": job.model_config_id, "config_version": snap.get("config_version"),
                "provider": snap.get("provider"), "model_id": snap.get("model_id")}
    reported = sorted(tally.models)
    reviews = reviewers.extra_jobs(job, subject.id, rid, kind=subject.kind, status=status, check_status=check_status,
                                   digest=digest, reported=reported)
    row = {"result_id": rid, "subject_id": subject.id, "kind": subject.kind, "execution_policy": subject.policy,
           "origin": "extra", "job_id": job.id, "identity": identity, "status": status, "outcome_class": klass,
           "check_status": check_status, "check_numbers": numbers, "digest": digest, "artifacts": keys,
           "calls": tally.calls, "tokens_in": tally.tokens_in, "tokens_out": tally.tokens_out,
           "tokens_unknown": tally.unknown, "wall_ms": wall_ms, "produced_at": produced_at,
           "model_id_reported": reported[0] if len(reported) == 1 else None, "model_ids_reported": reported,
           "prompt_versions": sorted(tally.prompts)}
    summary = {"status": status, "class": klass, "calls": tally.calls, "check": check_status}
    write = writer(row, report, reviews)
    if klass in MODEL_RESULT_CLASSES:
        return ExecResult(status="succeeded", summary=summary, write=write)
    error = {"code": (code or klass)[:200], "class": "provider" if klass == "provider_failure" else "system"}
    return ExecResult(status="failed", summary=summary, error=error, write=write)


def writer(row: dict[str, Any], report: dict[str, Any], reviews: Sequence[Any] = ()) -> Callable[[Any, Any], None]:
    """The write-back: four inserts (the result, its two events, the ``check_report`` detail) and, when ``reviews``
    (``reviewers.ReviewJob``, chosen before) name any, one insert of their jobs; no I/O. Runs inside the fenced
    ``queue.complete`` (a stale attempt never reaches it), within the 2 s a shutdown's release waits on the row."""

    def write(db: Any, job_row: Any) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from ..models import EvalDetail
        from .live import insert_result

        if insert_result(db, **row) is None:
            return  # this job's result is there already
        db.execute(pg_insert(EvalDetail).values(id=uuid.uuid4(), subject_id=row["subject_id"], result_id=row["result_id"],
                                                kind="check_report", payload=report))
        if reviews:
            reviewers.insert_jobs(db, reviews)

    return write
