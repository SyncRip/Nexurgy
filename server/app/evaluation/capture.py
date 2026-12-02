"""Capture of a live part job for evaluation (scoring E4, design section 4; AC16, AC19, AC20).

A part request (``model_create`` / ``model_modify``) whose root froze an evaluation block listing **two or more**
``part_model`` configurations, served by a model that is not simulated, is captured immediately before ``design()``
(``ai_modeling.run_modeling(capture=...)``): after the ``stale_base``, ``input_invalid`` and ``context_over_budget`` returns,
so a job that ended before its inputs existed has no subject. Nothing is captured for a call that carries answers (the served
model's own; the first call's subject stands), a drawing or a manufacturing seed (L1), or when the requirement compiler
builds the part (no model call).

* :func:`capture_spec` (``workflow/handlers.model_3d``): the ids and the frozen rules of one served job, or None (the flag is
  off, the operation is not this run's part request, fewer than two models, a simulated or unnamed model, no block). It
  never raises; a read that fails gives no spec (logged).
* :func:`capture`: **one** statement on the capture pool (``db.capture_scope``: its own connection, a 0.2 s checkout,
  250 ms statements, 100 ms lock waits) inserts the subject ``ON CONFLICT (capture_key) DO NOTHING`` and, only when it was
  inserted and the frozen mode is ``with_evaluations`` or the frozen ``reviewers_per_result`` is above 0, the ``inputs``
  detail; then the commit. A wall-clock budget of
  0.5 s is checked before the statement (it starts only while the rest of the budget covers its timeout) and after it (an
  overrun rolls back). Every failure is logged (a database error by class and SQLSTATE only) and swallowed: capture never
  fails, changes or delays the served job beyond that bound. It writes no blob. One line per call on
  ``partroute.evaluation`` (INFO; WARNING when the subject was lost to the budget or a busy pool): outcome, duration,
  payload bytes, note.

The inputs are stored verbatim (the redo needs them; no route returns them): the request text, the node's context, the
answers given (none), the policy, the part brief, the per-call modeling options, ``design_context`` as its JSON **text**
(JSONB would turn ``-0.0`` into ``0.0`` and ``1e22`` into an integer, E0 check 6), the frozen CAD tool request and accepted
suggestions, the team snapshot, the base and head revision ids and the change contract's digests (the redo's integrity
check). Private context is never copied: the subject names the operation's newest ``ai_context_builds`` row. A payload
above 256 KiB records ``inputs_too_large`` and keeps no inputs; a ``design_context`` that does not serialize records
``design_bound``; a base imported by this node (not committed yet) records ``uncommitted_base``. With the frozen mode
``primary_and_fallback`` the inputs are written only when the block's ``reviewers_per_result`` is above 0 (scoring E5: the
served result's review packet reads the text and context; redo jobs still need ``with_evaluations``), else only the
subject.

Contract: ``.trellis/spec/backend/evaluation-settings.md`` section 3.3 (capture reads the block) and the E4 task's design.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exc as sa_exc
from sqlalchemy import text

from ..models import EVAL_MODES
from ..services import feature_flags as features
from . import freeze as eval_freeze

log = logging.getLogger("partroute.evaluation")

#: The whole capture's wall-clock budget on the user's path (parent design 7.1 hard limit; R13, AC16).
BUDGET_S = 0.5
#: The capture pool's statement timeout (``db.CAPTURE_STATEMENT_TIMEOUT_MS``): the statement starts only while the rest
#: of the budget covers it.
STATEMENT_S = 0.25
#: Inputs above this size are not kept (prd Q6): the subject records ``inputs_too_large``.
MAX_INPUTS_BYTES = 256 * 1024
#: Shape version of the ``inputs`` payload.
INPUTS_VERSION = 1
#: The operations whose part job is captured.
CAPTURE_KINDS = ("model_create", "model_modify")
#: The frozen block must list at least this many ``part_model`` configurations: two results to compare.
MIN_MODELS = 2
#: ``eval_subjects.details_expire_at`` = capture time + the current ``detail_days`` (this when no settings row exists).
DEFAULT_DETAIL_DAYS = 14
WITH_EVALUATIONS = "with_evaluations"
#: The clock the budget is read from (tests replace it).
_clock = time.monotonic
#: Outcome codes of one capture (the INFO line): written / not written.
WRITTEN = ("captured", "subject_only", "design_bound", "inputs_too_large")
NOT_WRITTEN = ("repeat", "budget", "pool_busy", "lock_timeout", "statement_timeout", "error")


@dataclass(frozen=True)
class CaptureSpec:
    """One served part job as capture needs it: plain ids and the root's frozen rules (no ORM object)."""

    root_op_id: uuid.UUID
    source_op_id: uuid.UUID
    source_generation: int
    node_run_id: uuid.UUID
    project_id: uuid.UUID | None
    requester_user_id: uuid.UUID | None
    request_kind: str
    execution_policy: str
    settings_version: int
    mode: str
    part_model: tuple[str, ...]
    #: the base was imported by this node and is not committed yet (``workflow/handlers.py`` file input)
    base_uncommitted: bool = False
    #: the frozen block's ``reviewers_per_result`` (scoring E5): above 0 the inputs are written in both modes
    reviewers_per_result: int = 0

    @property
    def keeps_inputs(self) -> bool:
        return self.mode == WITH_EVALUATIONS or self.reviewers_per_result > 0

    @property
    def capture_key(self) -> str:
        return f"live:{self.source_op_id}:{self.node_run_id}:{self.source_generation}"


@dataclass(frozen=True)
class CaptureInputs:
    """References to what ``design()`` is about to receive; nothing is copied or serialized until :func:`capture` runs."""

    text: str
    context: str | None
    answers: Any
    policy: str | None
    max_repairs: int | None
    part: Any  # ai_modeling.PartBrief
    options: Any  # ModelingOptions
    design_context: Any  # DesignDefinitionContext | None
    engine: Any  # ai_modeling.EngineRun
    base: Any  # ModelRevision | None
    head: Any  # ModelRevision | None (the head change_frame was given)
    basis: Any  # ai_modeling.ContractBasis | None
    private_given: bool
    team_snapshot: Any  # dict | None, or a function returning it (read inside the guarded capture)


class _OverBudget(Exception):
    """The wall-clock budget ran out between statements: the transaction is rolled back."""


def _log_failure(message: str, *args: Any) -> None:
    from .executors import _log_failure as log_failure  # a database error by its class and SQLSTATE only

    log_failure(logging.WARNING, message, *args)


# --- the spec ------------------------------------------------------------------------------------------------------------

def _frozen_block(db: Any, op: Any, own_root: bool) -> dict | None:
    """The root's frozen block: the operation's own copy when it is its own root (no read), else the root's row read inside a
    savepoint of the caller's session (a failed read rolls back to it and leaves the request's transaction usable)."""
    if own_root:
        block = (op.request or {}).get(eval_freeze.KEY)
        return block if isinstance(block, dict) else None
    with db.begin_nested():
        return eval_freeze.evaluation_block(db, op)


def capture_spec(ctx: Any, op: Any, cfg: Any, provider: Any) -> CaptureSpec | None:
    """The capture spec of a ``model_3d`` node (``ctx``) serving ``op``, the workspace operation of this run (None: a workflow
    run, a copied graph), with model ``cfg`` / ``provider``. None, without any write, when the flag ``evaluation`` is off,
    the operation is not a part request, the model is simulated or unnamed, the root froze no block, or the block lists fewer
    than two ``part_model`` configurations. Never raises a failure of its own. Before a child reads its root's row, the
    request's pending writes are flushed **outside** the guard (``begin_nested`` would flush them inside it): a write of the
    request that fails then fails as at the request's next read, never as a swallowed capture error that leaves the session
    unusable."""
    try:
        if op is None or not features.enabled("evaluation"):
            return None
        if op.kind not in CAPTURE_KINDS or cfg is None or getattr(provider, "simulated", True) is not False:
            return None
        from ..services import orchestrator

        own_root = orchestrator.root_of(op) == op.id
    except Exception:  # noqa: BLE001 - capture is bookkeeping: never a reason to fail the request
        _log_failure("evaluation capture: no capture spec for operation %s", getattr(op, "id", None))
        return None
    if not own_root:
        ctx.db.flush()  # the request's own pending writes, outside the guard (as the E1 outcome writer's flush)
    try:
        block = _frozen_block(ctx.db, op, own_root)
        if not isinstance(block, dict):
            return None
        listed = (block.get("models_by_kind") or {}).get("part_model") or []
        models = tuple(dict.fromkeys(str(m["config_id"]) for m in listed if isinstance(m, dict) and m.get("config_id")))
        version, mode = block.get("settings_version"), block.get("mode")
        if (len(models) < MIN_MODELS or isinstance(version, bool) or not isinstance(version, int) or version < 1
                or mode not in EVAL_MODES):
            return None
        reviewers = block.get("reviewers_per_result")
        reviewers = reviewers if isinstance(reviewers, int) and not isinstance(reviewers, bool) and reviewers > 0 else 0
        from .. import policy as exec_policy

        return CaptureSpec(
            root_op_id=orchestrator.root_of(op), source_op_id=op.id, source_generation=int(op.generation or 1),
            node_run_id=ctx.node_run_id or ctx.node_run.id, project_id=op.project_id, requester_user_id=op.user_id,
            request_kind=orchestrator.request_kind_of(op), execution_policy=exec_policy.parse_policy(ctx.policy),
            settings_version=version, mode=mode, part_model=models, base_uncommitted=bool(ctx.inputs.get("file")),
            reviewers_per_result=reviewers)
    except Exception:  # noqa: BLE001 - capture is bookkeeping: never a reason to fail the request
        _log_failure("evaluation capture: no capture spec for operation %s", getattr(op, "id", None))
        return None


# --- the capture ---------------------------------------------------------------------------------------------------------

def _sha256(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _suggested(accepted: Any) -> dict | None:
    """``parameter_ledger.Accepted`` as plain lists (the redo rebuilds it)."""
    if accepted is None:
        return None
    return {"sentences": list(accepted.sentences), "own": accepted.own,
            "plan": {key: {name: list(quotes) for name, quotes in fields.items()} for key, fields in (accepted.plan or {}).items()}}


def payload_of(i: CaptureInputs) -> tuple[str | None, str | None]:
    """``(payload JSON text, note)``: the ``inputs`` payload, or ``(None, "design_bound")`` when ``design_context`` does not
    serialize. Raises for anything else that does not serialize (the capture then writes nothing)."""
    design = None
    if i.design_context is not None:
        try:
            design = i.design_context.model_dump_json()
        except Exception:  # noqa: BLE001 - recorded as the subject's note
            return None, "design_bound"
    part, base, head, basis, engine = i.part, i.base, i.head, i.basis, i.engine
    data = {
        "v": INPUTS_VERSION, "text": i.text, "context": i.context, "answers": i.answers, "policy": i.policy,
        "max_repairs": i.max_repairs,
        "part": {"number": part.number, "name": part.name, "material": part.material, "op_counter": part.op_counter},
        "options": i.options.variant() if i.options is not None else {},
        "design_context": design,
        "tools": engine.request.frozen() if engine is not None else None,
        "suggested": _suggested(getattr(engine, "suggested", None)),
        "team_snapshot": i.team_snapshot() if callable(i.team_snapshot) else i.team_snapshot,
        # private context by reference only: the subject's context_build_id (None there with "build": no row, empty)
        "private": "build" if i.private_given else None,
        "base": None if base is None else {"revision_id": str(base.id), "step_sha256": base.step_sha,
                                            "head_revision_id": str(head.id) if head is not None else None},
        "contract": None if basis is None else {"input_sha256": (basis.frame or {}).get("input_sha256"),
                                                 "owed_sha256": _sha256(basis.owed)},
    }
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")), None


#: Subject and inputs in one statement (one round trip, bounded by one statement timeout). The private context is named by
#: the operation's newest context build (``private_context_for_run`` reads the same row); details expire after the current
#: ``detail_days``.
_INSERT = text(
    "WITH s AS ("
    " INSERT INTO eval_subjects (id, task_kind, request_kind, execution_policy, capture_key, project_id, requester_user_id,"
    "  root_op_id, source_op_id, node_run_id, base_revision_id, context_build_id, source_generation, settings_version, mode,"
    "  capture_note, base_step_sha, compare_order_seed, details_expire_at)"
    " VALUES (:id, 'part_model', :request_kind, :policy, :key, :project_id, :requester, :root, :source, :node_run, :base_id,"
    "  (SELECT b.id FROM ai_context_builds b WHERE b.operation_id = :source ORDER BY b.created_at DESC, b.id DESC LIMIT 1),"
    "  :generation, :settings_version, :mode, :note, :base_sha, :seed,"
    "  now() + make_interval(days => COALESCE((SELECT e.detail_days FROM eval_settings e ORDER BY e.version DESC LIMIT 1),"
    "   :default_days)))"
    " ON CONFLICT (capture_key) DO NOTHING RETURNING id"
    "), d AS ("
    " INSERT INTO eval_details (id, subject_id, kind, payload)"
    " SELECT :detail_id, s.id, 'inputs', CAST(:payload AS jsonb) FROM s WHERE CAST(:has_inputs AS boolean)"
    " RETURNING id"
    ") SELECT (SELECT id FROM s) AS subject_id, (SELECT count(*) FROM d) AS inputs")


def _write(spec: CaptureSpec, i: CaptureInputs, payload: str | None, note: str | None, t0: float) -> str:
    from ..db import capture_scope

    base = i.base
    params = {
        "id": uuid.uuid4(), "request_kind": spec.request_kind, "policy": spec.execution_policy, "key": spec.capture_key,
        "project_id": spec.project_id, "requester": spec.requester_user_id, "root": spec.root_op_id,
        "source": spec.source_op_id, "node_run": spec.node_run_id, "base_id": base.id if base is not None else None,
        "generation": spec.source_generation, "settings_version": spec.settings_version, "mode": spec.mode, "note": note,
        "base_sha": base.step_sha if base is not None else None, "seed": secrets.randbelow(2**31),
        "default_days": DEFAULT_DETAIL_DAYS, "detail_id": uuid.uuid4(), "payload": payload, "has_inputs": payload is not None,
    }
    with capture_scope() as conn:  # the checkout waits 0.2 s at most
        if _clock() - t0 > BUDGET_S - STATEMENT_S:
            raise _OverBudget()
        row = conn.execute(_INSERT, params).one()
        if _clock() - t0 > BUDGET_S:
            raise _OverBudget()  # rolled back: nothing is kept of an overrun
    if row.subject_id is None:
        return "repeat"
    if row.inputs:
        return "captured"
    return note if note in ("design_bound", "inputs_too_large") else "subject_only"


def _failure_code() -> str:
    """The outcome code of the exception being handled: a lock or statement timeout by its SQLSTATE, else ``error``."""
    import sys

    exc = sys.exc_info()[1]
    state = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return {"55P03": "lock_timeout", "57014": "statement_timeout"}.get(state or "", "error")


def capture(spec: CaptureSpec, inputs: CaptureInputs) -> str:
    """Write the subject (and, mode ``with_evaluations`` or reviews on, its inputs) of one served part job; the outcome
    code (one of :data:`WRITTEN` or :data:`NOT_WRITTEN`). Never raises, writes no blob, takes at most about 0.5 s (design
    section 4)."""
    t0 = _clock()
    outcome, size, note = "error", 0, None
    try:
        payload = None
        if spec.keeps_inputs:
            payload, note = payload_of(inputs)
            if payload is not None:
                size = len(payload.encode())
                if size > MAX_INPUTS_BYTES:
                    payload, note = None, "inputs_too_large"
        if note is None and spec.base_uncommitted:
            note = "uncommitted_base"
        outcome = _write(spec, inputs, payload, note, t0)
    except _OverBudget:
        outcome = "budget"
    except sa_exc.TimeoutError:  # no capture connection within the checkout timeout
        outcome = "pool_busy"
    except Exception:  # noqa: BLE001 - capture is bookkeeping: logged, never raised into the request
        outcome = _failure_code()
        _log_failure("evaluation capture of operation %s was not written", spec.source_op_id)
    finally:  # a subject lost to the budget or a busy pool is a warning (a failure was logged above)
        log.log(logging.WARNING if outcome in ("budget", "pool_busy") else logging.INFO,
                "evaluation capture: outcome=%s ms=%.1f bytes=%d note=%s", outcome, (_clock() - t0) * 1000, size, note or "-")
    return outcome
