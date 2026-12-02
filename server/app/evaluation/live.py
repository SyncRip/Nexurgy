"""Served results, the main-agent subject and the redo enqueue (scoring E4, design section 5; AC19, AC27 E4 part, AC41).

:func:`record_served` is the hook of ``assistant._on_terminal``, right after the E1 outcome writer
(``outcomes.write_operation``), with that writer's contract: ``db.flush()`` outside, everything else inside one savepoint,
a failure logged (a database error by class and SQLSTATE only) and never raised, nothing committed. It reads the outcome
row E1 just wrote (none: nothing is recorded) and does nothing while the flag ``evaluation`` is off.

* **Part subjects** of the operation (``source_op_id``, ``source_generation``) that have no served result get one
  (``origin = served``): status from the outcome (``succeeded`` -> succeeded, ``needs_input`` -> asked, else failed), its
  class, calls, tokens (unknown stays null) and duration; the revision the node saved (``model_revisions.node_run_id``) as
  ``{revision_id}`` with its STEP sha as the content digest; its check read from the stored revision the way
  ``fixed_runs.check_of`` reads an unsaved one (conformance status and scope, the feature check), the save gate's own
  findings (delivery grade, scope contract) kept apart in ``check_numbers.save_gate`` and never deciding; ``outcome`` and
  ``check`` score events. The insert is ``ON CONFLICT`` on the one-served-result index, so a repeated ``_on_terminal``
  writes nothing.
* **Redo jobs** (prd Q5, E2 follow-up 2): only for a subject with inputs, when the frozen mode **and** the current mode are
  ``with_evaluations`` and the served class is not ``stopped_by_user``; one job per configuration of the frozen
  ``part_model`` list that still takes part and is enabled, minus the configuration that served (``primary_config_id``).
  Dedupe ``redo:<subject>:<config>``, priority 30, the current ``max_wait_redo_s``, ``params`` exactly ``{request_kind,
  execution_policy}`` (never ``test``). Enqueued here, never at capture (parent design section 22).
* **Main-agent subject** (S14, prd Q7): a root turn whose frozen block lists two or more configurations for some kind gets
  one ``main_agent`` subject (``turn:<op>:<generation>``) with its served result (``{message_id}`` of the reply, the reply
  text's sha256 as the digest); it is never redone.

* **Review jobs** (scoring E5, ``evaluation/reviewers.py``): a served part result that built and whose check did not fail
  gets its reviewers' jobs, in both modes; its ``model_id_reported`` is the one model id the request's ok live
  ``modeling``-slot calls reported (none when they reported several or none; decision B3) and its
  ``model_ids_reported`` all of them, which counting reads (B24). Routing R4 (S5): ``enqueue_for`` gets the root
  operation's frozen model bundle and the outcome's ``served_rank``; with the frozen mode ``primary_and_fallback`` and a
  version-2 bundle the chain's other step reviews (``reviewers.chain_ids``).

The outcome row is read, never changed (``served_rank`` stays ``first``, AC41).
:func:`insert_result` (a result and its two events) is shared with the redo's write-back (``evaluation/redo.py``).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models import (
    AiMessage,
    AiOperation,
    AiRequestOutcome,
    EvalDetail,
    EvalKindModel,
    EvalResult,
    EvalSubject,
    ModelConfigRow,
    ModelRevision,
    ScoreEvent,
)
from ..services import feature_flags as features
from . import freeze as eval_freeze
from . import reviewers
from . import settings as eval_settings
from .capture import CAPTURE_KINDS, MIN_MODELS, WITH_EVALUATIONS

log = logging.getLogger("partroute.evaluation")

#: The served result's status from the outcome's (anything else: ``failed``).
SERVED_STATUS = {"succeeded": "succeeded", "needs_input": "asked"}


def _log_failure(message: str, *args: Any) -> None:
    from .executors import _log_failure as log_failure

    log_failure(logging.ERROR, message, *args)


def record_served(db: Session, op: AiOperation) -> int:
    """Hook of ``assistant._on_terminal`` (after ``outcomes.write_operation``): the served results of ``op``'s part subjects
    and their redo jobs, or the main-agent subject of a root turn. The number of served results written. Never raises."""
    if not features.enabled("evaluation"):
        return 0
    from ..services import orchestrator

    turn = orchestrator.is_turn(op)
    if turn and orchestrator.root_of(op) != op.id:
        return 0  # a woken turn or a turn of another root: only the person's root turn is a main-agent subject
    if not turn and op.kind not in CAPTURE_KINDS:
        return 0
    db.flush()  # the caller's pending writes fail as they would anyway: outside the guarded block
    try:
        with db.begin_nested():
            return _main_agent(db, op) if turn else _part_subjects(db, op)
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to change or fail the request it records
        _log_failure("the served result of operation %s was not recorded", op.id)
        return 0


# --- shared ---------------------------------------------------------------------------------------------------------------

def _outcome(db: Session, op: AiOperation) -> AiRequestOutcome | None:
    return db.scalar(select(AiRequestOutcome).where(
        AiRequestOutcome.source_table == "ai_operations", AiRequestOutcome.source_id == op.id,
        AiRequestOutcome.source_generation == int(op.generation or 1)))


def _has_served(db: Session, subject_id: uuid.UUID) -> bool:
    return bool(db.scalar(select(exists().where(EvalResult.subject_id == subject_id, EvalResult.origin == "served"))))


def _identity(db: Session, outcome: AiRequestOutcome) -> dict[str, Any]:
    """The model that served (the outcome's primary configuration) with its provider and model id copied."""
    cfg = db.get(ModelConfigRow, outcome.primary_config_id) if outcome.primary_config_id is not None else None
    return {"model_config_id": outcome.primary_config_id, "config_version": outcome.primary_config_version,
            "provider": cfg.provider if cfg is not None else None, "model_id": cfg.model_id if cfg is not None else None}


def reason_codes(reasons: Any) -> list[str]:
    """The codes of a conformance scope's reasons (a reason's detail may quote a requirement's note, i.e. request text)."""
    return [r.get("code") if isinstance(r, dict) else str(r) for r in reasons or []]


def check_of_revision(rev: ModelRevision) -> tuple[str, dict[str, Any]]:
    """The check of a stored revision, read as ``fixed_runs.check_of`` reads an unsaved result: the conformance status
    (``passed`` / ``passed_limited`` when the scope is not full / ``failed`` / ``unknown``) and its numbers; the feature
    check's status; the save gate's own findings under ``save_gate`` (shown, never deciding)."""
    from ..cad import scope_contract
    from ..cad.conformance import report_scope

    checks = rev.checks if isinstance(rev.checks, dict) else {}
    report = checks.get("conformance") if isinstance(checks.get("conformance"), dict) else {}
    scope = report_scope(report)
    raw = report.get("status")
    status = ("passed" if scope.get("scope") == "full" else "passed_limited") if raw == "passed" else (
        "failed" if raw == "failed" else "unknown")
    items = [i for i in report.get("items") or [] if isinstance(i, dict)]
    features_check = checks.get("features") if isinstance(checks.get("features"), dict) else {}
    contract = ((checks.get("scope_contract") or {}).get("evaluation") or {}) if isinstance(checks.get("scope_contract"), dict) else {}
    return status, {
        "items_total": len(items), "items_failed": sum(1 for i in items if i.get("status") == "failed"),
        "items_not_evaluated": sum(1 for i in items if i.get("status") == "not_evaluated"),
        "unrequested": len(report.get("unrequested") or []), "scope": scope.get("scope"),
        # codes only: a reason's detail may quote a requirement's note (request text)
        "scope_reasons": reason_codes(scope.get("scope_reasons")),
        "features": features_check.get("status"),
        "save_gate": {"delivery": scope_contract.grade_of(checks),
                      "scope_contract": contract.get("status") if isinstance(contract, dict) else None}}


def _insert_served(db: Session, subject: EvalSubject, outcome: AiRequestOutcome, *, check_status: str,
                   check_numbers: dict[str, Any], digest: str | None, artifacts: dict[str, Any],
                   reported: Sequence[str] = ()) -> uuid.UUID | None:
    """The served result and its ``outcome`` and ``check`` events; None (nothing written) when the subject has one.
    ``reported``: every id the request's ok calls reported (``model_id_reported`` when it is one; B3, B24)."""
    return insert_result(
        db, subject_id=subject.id, kind=subject.task_kind, execution_policy=subject.execution_policy, origin="served",
        job_id=None, identity=_identity(db, outcome), status=SERVED_STATUS.get(outcome.status, "failed"),
        outcome_class=outcome.outcome_class, check_status=check_status, check_numbers=check_numbers, digest=digest,
        artifacts=artifacts, calls=outcome.calls, tokens_in=outcome.tokens_in, tokens_out=outcome.tokens_out,
        tokens_unknown=outcome.tokens_unknown, wall_ms=outcome.duration_ms,
        produced_at=outcome.finished_at or datetime.now(UTC),
        model_id_reported=reported[0] if len(reported) == 1 else None, model_ids_reported=reported)


def insert_result(db: Session, *, subject_id: uuid.UUID, kind: str, execution_policy: str, origin: str,
                  job_id: uuid.UUID | None, identity: dict[str, Any], status: str, outcome_class: str, check_status: str,
                  check_numbers: dict[str, Any], digest: str | None, artifacts: dict[str, Any], calls: int,
                  tokens_in: int | None, tokens_out: int | None, tokens_unknown: bool, wall_ms: int | None,
                  produced_at: datetime, result_id: uuid.UUID | None = None, model_id_reported: str | None = None,
                  prompt_versions: list[str] | None = None,
                  model_ids_reported: Sequence[str] | None = None) -> uuid.UUID | None:
    """One result of a subject and its ``outcome`` and ``check`` events (``outcome:<result>``, ``check:<result>``), three
    statements: the served one (``origin = served``, :func:`record_served`) or an extra one (``origin = extra``, the redo's
    write-back, ``job_id`` its job). ``identity``: ``model_config_id``, ``config_version``, ``provider``, ``model_id``;
    ``model_ids_reported``: every reported id (None: ``model_id_reported`` alone, if any; B24). None (nothing written)
    when the subject has its served result already, or the job its result."""
    rid = result_id or uuid.uuid4()
    insert = pg_insert(EvalResult).values(
        id=rid, subject_id=subject_id, origin=origin, job_id=job_id, model_config_id=identity["model_config_id"],
        config_version=identity["config_version"], provider=identity["provider"], model_id=identity["model_id"],
        model_id_reported=model_id_reported,
        model_ids_reported=list(model_ids_reported if model_ids_reported is not None
                                else [model_id_reported] if model_id_reported else []),
        prompt_versions=list(prompt_versions or []), status=status,
        outcome_class=outcome_class, check_status=check_status, check_numbers=check_numbers, content_digest=digest,
        artifact_keys=artifacts, calls=calls, tokens_in=tokens_in, tokens_out=tokens_out, tokens_unknown=tokens_unknown,
        wall_ms=wall_ms, produced_at=produced_at)
    insert = (insert.on_conflict_do_nothing(index_elements=[EvalResult.subject_id], index_where=text("origin = 'served'"))
              if origin == "served" else insert.on_conflict_do_nothing(constraint="uq_eval_results_job_id"))
    if db.execute(insert.returning(EvalResult.id)).scalar_one_or_none() is None:
        return None
    common = {"result_id": rid, "result_key": rid, "subject_key": subject_id, "origin": origin, "kind": kind,
              "execution_policy": execution_policy, "result_produced_at": produced_at,
              "model_config_id": identity["model_config_id"], "config_version": identity["config_version"],
              "provider": identity["provider"], "model_id_reported": model_id_reported}
    scope = {"scope": check_numbers.get("scope"), "reasons": list(check_numbers.get("scope_reasons") or [])} \
        if check_numbers.get("scope") is not None else None
    for event in (
        {"event_type": "outcome", "idempotency_key": f"outcome:{rid}", "status": status, "outcome_class": outcome_class,
         "tokens_in": tokens_in, "tokens_out": tokens_out, "wall_ms": wall_ms},
        {"event_type": "check", "idempotency_key": f"check:{rid}", "check_status": check_status, "check_scope": scope},
    ):
        db.execute(pg_insert(ScoreEvent).values(id=uuid.uuid4(), **common, **event)
                   .on_conflict_do_nothing(index_elements=[ScoreEvent.idempotency_key]))
    return rid


# --- part subjects ---------------------------------------------------------------------------------------------------------

def _saved_revision(db: Session, node_run_id: uuid.UUID | None) -> ModelRevision | None:
    """The revision the subject's node saved (its newest; none when the node saved nothing or its save was rolled back)."""
    if node_run_id is None:
        return None
    return db.scalar(select(ModelRevision).where(ModelRevision.node_run_id == node_run_id, ModelRevision.source == "ai")
                     .order_by(ModelRevision.rev_no.desc()).limit(1))


def _root_bundle(db: Session, op: AiOperation) -> Any:
    """The model bundle the request's root operation froze (``request["model_snapshots"]``), never a child's copy: the
    chain S5's reviewers come from (routing R4, ``reviewers.chain_ids``). None when the root is gone."""
    from ..services import orchestrator

    root_id = orchestrator.root_of(op)
    root = op if root_id == op.id else db.get(AiOperation, root_id)
    return (root.request or {}).get("model_snapshots") if root is not None else None


def _part_subjects(db: Session, op: AiOperation) -> int:
    subjects = db.scalars(select(EvalSubject).where(
        EvalSubject.source_op_id == op.id, EvalSubject.source_generation == int(op.generation or 1),
        EvalSubject.task_kind == "part_model",
        ~exists().where(EvalResult.subject_id == EvalSubject.id, EvalResult.origin == "served"))
        .order_by(EvalSubject.created_at, EvalSubject.id)).all()
    if not subjects:
        return 0
    outcome = _outcome(db, op)
    if outcome is None:
        log.info("operation %s: no outcome row, so no served result", op.id)
        return 0
    block = eval_freeze.evaluation_block(db, op)
    bundle = _root_bundle(db, op)
    reported = reviewers.reported_ids(db, op)
    written = 0
    for subject in subjects:
        rev = _saved_revision(db, subject.node_run_id)
        if rev is not None:
            check_status, numbers = check_of_revision(rev)
            digest, artifacts = rev.step_sha, {"revision_id": str(rev.id)}
        else:
            check_status, numbers, digest, artifacts = outcome.check_status, {"source": "outcome"}, None, {}
        rid = _insert_served(db, subject, outcome, check_status=check_status, check_numbers=numbers, digest=digest,
                             artifacts=artifacts, reported=reported)
        if rid is None:
            continue
        written += 1
        enqueue_redos(db, subject, served_config_id=outcome.primary_config_id, served_class=outcome.outcome_class,
                      block=block)
        reviewers.enqueue_for(db, subject, rid, identity=_identity(db, outcome), reported=reported,
                              status=SERVED_STATUS.get(outcome.status, "failed"), check_status=check_status,
                              digest=digest, block=block, bundle=bundle, served_rank=outcome.served_rank)
    return written


def enqueue_redos(db: Session, subject: EvalSubject, *, served_config_id: uuid.UUID | None, served_class: str,
                  block: dict | None) -> list[uuid.UUID]:
    """The redo jobs of one part subject (prd Q5): the frozen ``part_model`` list ∩ the configurations taking part and
    enabled now, minus the one that served; only with inputs, both modes ``with_evaluations``, and a served class other than
    ``stopped_by_user``. The ids of the jobs queued (a repeat queues none)."""
    if subject.mode != WITH_EVALUATIONS or served_class == "stopped_by_user" or not isinstance(block, dict):
        return []
    if not db.scalar(select(exists().where(EvalDetail.subject_id == subject.id, EvalDetail.kind == "inputs"))):
        return []
    if eval_settings.current(db).mode != WITH_EVALUATIONS:
        return []
    frozen = [str(m["config_id"]) for m in (block.get("models_by_kind") or {}).get("part_model") or []
              if isinstance(m, dict) and m.get("config_id")]
    now = {str(c) for c in db.scalars(
        select(EvalKindModel.model_config_id).join(ModelConfigRow, ModelConfigRow.id == EvalKindModel.model_config_id)
        .where(EvalKindModel.kind == "part_model", EvalKindModel.takes_part.is_(True), ModelConfigRow.enabled.is_(True)))}
    served = str(served_config_id) if served_config_id is not None else None
    from . import queue

    queued = []
    for config_id in dict.fromkeys(frozen):
        if config_id not in now or config_id == served:
            continue
        job = queue.enqueue(db, kind="redo", dedupe_key=f"redo:{subject.id}:{config_id}", task_kind="part_model",
                            model_config_id=uuid.UUID(config_id), subject_id=subject.id,
                            params={"request_kind": subject.request_kind, "execution_policy": subject.execution_policy})
        if job is not None:
            queued.append(job)
    return queued


# --- the main-agent subject ------------------------------------------------------------------------------------------------

def _lists_two(block: dict) -> bool:
    """Some kind of the frozen block lists two or more configurations (prd Q7)."""
    by_kind = block.get("models_by_kind") or {}
    return any(len({str(m.get("config_id")) for m in models if isinstance(m, dict) and m.get("config_id")}) >= MIN_MODELS
               for models in by_kind.values() if isinstance(models, list))


def _main_agent(db: Session, op: AiOperation) -> int:
    from .. import policy as exec_policy
    from ..models import EVAL_MODES

    block = (op.request or {}).get(eval_freeze.KEY)
    if not isinstance(block, dict) or not _lists_two(block):
        return 0
    version, mode = block.get("settings_version"), block.get("mode")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1 or mode not in EVAL_MODES:
        return 0
    outcome = _outcome(db, op)
    if outcome is None:
        return 0
    generation = int(op.generation or 1)
    key = f"turn:{op.id}:{generation}"
    db.execute(pg_insert(EvalSubject).values(
        id=uuid.uuid4(), task_kind="main_agent", request_kind="main_agent_turn",
        execution_policy=exec_policy.parse_policy(op.execution_policy), capture_key=key, project_id=op.project_id,
        requester_user_id=op.user_id, root_op_id=op.id, source_op_id=op.id, node_run_id=None, source_generation=generation,
        settings_version=version, mode=mode, compare_order_seed=secrets.randbelow(2**31),
        # the database's clock, as capture's (``capture.py``) and the expiry pass's: an API clock behind it would make the
        # subject expire early (scoring E6 Gate G1, F3)
        details_expire_at=func.now() + timedelta(days=eval_settings.current(db).detail_days),
    ).on_conflict_do_nothing(index_elements=[EvalSubject.capture_key]))
    subject = db.scalar(select(EvalSubject).where(EvalSubject.capture_key == key))
    if subject is None or _has_served(db, subject.id):
        return 0
    reply = db.scalar(select(AiMessage).where(AiMessage.operation_id == op.id, AiMessage.role == "assistant",
                                              AiMessage.kind == "answer").order_by(AiMessage.seq.desc()).limit(1))
    digest = hashlib.sha256(reply.text.encode()).hexdigest() if reply is not None and reply.text else None
    rid = _insert_served(db, subject, outcome, check_status="not_applicable", check_numbers={}, digest=digest,
                         artifacts={"message_id": str(reply.id)} if reply is not None else {})
    return 1 if rid is not None else 0
