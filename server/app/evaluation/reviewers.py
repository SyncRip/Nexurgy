"""Which reviewers review a result, and their review jobs (scoring E5 step 6; the task's ``design.md`` §6; AC25, AC27).

* **Results** (prd Q3): served and extra ``part_model`` results that built (a STEP: a content digest) and whose check is
  not ``failed`` (:func:`reviewable`). A failed check already decides the verdict (S10); a result without a STEP has no
  packet; an ``asked`` or failed run built nothing. Main-agent subjects get no review (Q4).
* **Candidates** (Q2, :func:`candidates`, one query): the root's frozen block ``models_by_kind[kind]`` ∩ the configurations
  that take part in the kind now (``eval_kind_models.takes_part``): the freeze decides who may take part, the current
  settings can only remove. Each with its enabled flag, ``capabilities.vision``, whether its last detection ran on the
  simulated provider, and its qualification: the status of the newest ``passed`` / ``failed`` test of (kind,
  configuration, current ``config_version``, current prompt version, packet mode).
* **Choice** (:func:`select`): ``review_rules.choose`` (never the producer's configuration or model, a disabled or
  simulated configuration, a failed qualification, or one without vision for an image packet; qualified first, then
  untested, each group in ``sha256("<result id>:<config id>")`` order; the first ``reviewers_per_result`` of the root's
  block), after dropping every candidate whose model id is one the producer reported (decision B3: the request's ok live
  ``modeling``-slot calls, :func:`reported_ids`, may name more than one).
* **Jobs** (:func:`insert_jobs`, one multi-row ``INSERT ... ON CONFLICT (dedupe_key) DO NOTHING``, with the values
  ``queue.enqueue`` gives a job): kind ``review``, ``task_kind`` the kind, the reviewer as ``model_config_id``, the subject
  and the result, ``reviewer_prompt_version``, dedupe ``review:<result>:<config>``, priority 10 for a served result and
  20 for an extra one, the current ``max_wait_review_s``, params ``{packet_mode}``. A repeat queues nothing.
* **Where**: a served result inside ``live.record_served``'s savepoint (:func:`enqueue_for`); an extra one by the redo,
  which chooses in a short session before its write-back (:func:`extra_jobs`) and inserts in it (``redo.writer``: one
  statement more, only when a reviewer was chosen).
* **Evaluations off** (routing R4, scoring S5; the task ``11-18-routing-proposals``, ``design.md`` §11; AC38): when the
  root's frozen block says ``primary_and_fallback`` and its frozen model bundle is chained (version 2), the root's
  ``part_model/modeling`` chain replaces E5's candidates (:func:`chain_ids`): the step that served (``served_rank``, the
  producer's configuration deciding when the rank names another slot's step) asks the other usable steps in the order
  1 -> [2, 3], 2 -> [1, 3], 3 -> [1, 2] (a step skipped or an error at freeze is passed over), through
  :func:`candidates` with ``config_ids`` (no ``takes_part``: the chain is the permission) and the same filter of the
  producer's reported ids; the first that ``review_rules.eligible`` accepts gets the one job (:func:`select_chain`). A
  version-1 bundle or ``with_evaluations`` keeps E5's choice; ``reviewers_per_result`` 0 queues none.
* **Counting** (:func:`annotate`, step 7, design §8): sets ``counted`` on every review event before ``live_scores`` reads
  them (the scoreboard; routing R4 shares it), from one ``DISTINCT ON`` read of each identity's newest ``passed`` /
  ``failed`` test (``review_rules.counted``). A configuration that is gone keeps its counted reviews: its tests keep
  ``config_id`` null and their copies, matched on the event's provider and model id with the rest of the identity.

Nothing is queued while the root's ``reviewers_per_result`` is 0 or no other listed model qualifies to review.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from . import review_rules
from .review_rules import Candidate, Producer

log = logging.getLogger("partroute.evaluation")

#: The kinds whose results get peer review (E5: part models only; main-agent reviews come with L1).
REVIEWED_KINDS = ("part_model",)
#: Check statuses of a result that is reviewed (a ``failed`` check already decides; ``not_applicable``: nothing built).
REVIEWED_CHECKS = ("passed", "passed_limited", "unknown")
#: Job priority by result origin (E2 design 3.2: served reviews 10, extra 20).
PRIORITY = {"served": 10, "extra": 20}
PACKET_MODE = "image"
#: The frozen mode under which the chain's other steps review (routing R4, S5).
CHAIN_MODE = "primary_and_fallback"
#: ``ai_request_outcomes.served_rank`` -> the chain step that served (routing R2).
SERVED_STEP = {"first": 1, "fallback": 2, "final": 3}
#: The steps asked to review a result served by a step, in order (S5).
CHAIN_ORDER = {1: (2, 3), 2: (1, 3), 3: (1, 2)}


@dataclass(frozen=True)
class ReviewJob:
    """One review job to queue (plain values)."""

    config_id: uuid.UUID
    result_id: uuid.UUID
    subject_id: uuid.UUID
    kind: str
    priority: int
    max_wait_s: int
    packet_mode: str = PACKET_MODE

    @property
    def dedupe_key(self) -> str:
        return f"review:{self.result_id}:{self.config_id}"


def reviewable(*, kind: str, status: str, check_status: str | None, digest: str | None) -> bool:
    """Whether a result gets reviews (prd Q3): a reviewed kind, built (``succeeded`` with a STEP) and a check that did not
    fail."""
    return kind in REVIEWED_KINDS and status == "succeeded" and bool(digest) and check_status in REVIEWED_CHECKS


def per_result(block: Any) -> int:
    """The root's frozen ``reviewers_per_result`` (0-3); 0 when the block has none."""
    n = block.get("reviewers_per_result") if isinstance(block, dict) else None
    if isinstance(n, bool) or not isinstance(n, int):
        return 0
    return max(0, min(n, review_rules.MAX_REVIEWERS))


def _frozen(block: Any, kind: str) -> list[str]:
    models = ((block.get("models_by_kind") or {}).get(kind) or []) if isinstance(block, dict) else []
    return list(dict.fromkeys(str(m["config_id"]) for m in models if isinstance(m, dict) and m.get("config_id")))


def candidates(db: Session, *, kind: str, block: Any, packet_mode: str = PACKET_MODE,
               config_ids: Sequence[str] | None = None) -> list[Candidate]:
    """The configurations that may review a result of ``kind`` under the root's ``block``, in the block's order (one
    query): frozen ∩ taking part now, with enabled, vision, simulated and the qualification for ``packet_mode``.
    ``config_ids`` (routing R4, S5): exactly those, in that order, whether they take part or not (the frozen chain is the
    permission); the same columns."""
    from ..ai.peer_review import PROMPT_VERSION
    from ..models import EvalKindModel, EvalReviewerTest, ModelConfigRow

    frozen = _frozen(block, kind) if config_ids is None else list(dict.fromkeys(str(c) for c in config_ids))
    if not frozen:
        return []
    t = EvalReviewerTest
    newest = (sa.select(t.status)
              .where(t.kind == kind, t.config_id == ModelConfigRow.id, t.config_version == ModelConfigRow.config_version,
                     t.reviewer_prompt_version == PROMPT_VERSION, t.packet_mode == packet_mode,
                     t.status.in_((review_rules.PASSED_TEST, review_rules.FAILED_TEST)))
              .order_by(t.finished_at.desc(), t.created_at.desc(), t.id.desc()).limit(1)
              .correlate(ModelConfigRow).scalar_subquery())
    stmt = sa.select(ModelConfigRow.id, ModelConfigRow.model_id, ModelConfigRow.enabled, ModelConfigRow.capabilities,
                     ModelConfigRow.last_diagnose, newest.label("qualification"))
    if config_ids is None:
        stmt = stmt.join(EvalKindModel, sa.and_(EvalKindModel.model_config_id == ModelConfigRow.id,
                                                EvalKindModel.kind == kind, EvalKindModel.takes_part.is_(True)))
    rows = db.execute(stmt.where(ModelConfigRow.id.in_([uuid.UUID(c) for c in frozen]))).all()
    found = {str(r.id): Candidate(
        config_id=str(r.id), model_id=r.model_id, enabled=bool(r.enabled),
        simulated=bool((r.last_diagnose or {}).get("simulated")), vision=bool((r.capabilities or {}).get("vision")),
        qualification=r.qualification) for r in rows}
    return [found[c] for c in frozen if c in found]


def _not_reported(cands: Sequence[Candidate], reported: Sequence[str]) -> list[Candidate]:
    return [c for c in cands if not reported or not review_rules.same_model(c.model_id, list(reported))]


def _producer(producer_config_id: Any, producer_model_id: str | None, reported: Sequence[str]) -> Producer:
    return Producer(config_id=str(producer_config_id) if producer_config_id is not None else None,
                    model_id=producer_model_id, model_id_reported=reported[0] if len(reported) == 1 else None)


def select(cands: Sequence[Candidate], *, result_id: Any, producer_config_id: Any, producer_model_id: str | None,
           reported: Sequence[str], n: int, packet_mode: str = PACKET_MODE) -> list[Candidate]:
    """The reviewers of one result: ``review_rules.choose`` over ``cands`` without any whose model id the producer
    reported (``reported``, all of them). Same inputs, same choice."""
    producer = _producer(producer_config_id, producer_model_id, reported)
    return review_rules.choose(_not_reported(cands, reported), producer=producer, result_id=result_id, n=n,
                               packet_mode=packet_mode)


def select_chain(cands: Sequence[Candidate], *, producer_config_id: Any, producer_model_id: str | None,
                 reported: Sequence[str], packet_mode: str = PACKET_MODE) -> list[Candidate]:
    """S5's reviewer (routing R4): the first of ``cands``, in the chain's order, that ``review_rules.eligible`` accepts
    after :func:`select`'s filter of every model id the producer reported; at most one."""
    producer = _producer(producer_config_id, producer_model_id, reported)
    return next(([c] for c in _not_reported(cands, reported) if review_rules.eligible(c, producer, packet_mode)), [])


def chained(block: Any, bundle: Any) -> bool:
    """Whether S5 replaces E5's choice: the root's frozen mode ``primary_and_fallback`` and a version-2 bundle."""
    from ..services import routing_chains

    return isinstance(block, dict) and block.get("mode") == CHAIN_MODE and routing_chains.is_chained(bundle)


def chain_ids(bundle: Any, kind: str, *, producer_config_id: Any, served_rank: str | None) -> list[str]:
    """The configurations S5 asks, in order (design §11): the usable steps of the root's (``kind``, its first slot) chain
    other than the one that served. The served step is ``served_rank``'s when that step's configuration is the
    producer's (plan review N8), else the first step whose configuration is the producer's (the rank counts every
    slot's calls, the producer is this slot's); none when the producer serves no step of the chain (an explicit or
    simulated one). A step skipped or an error at freeze has no snapshot and is passed over as a reviewer; an error step
    still names the step that served when a run resolved it again (``routing_chains.refreeze_steps``)."""
    from ..services import ai as ai_svc
    from ..services import routing_chains
    from . import kinds as kind_table

    slots = kind_table.SLOTS_OF_KIND.get(kind) or ()
    if not slots or not routing_chains.is_chained(bundle):
        return []
    snapshots = bundle.get("snapshots") or []
    usable: dict[int, str] = {}  # step -> its snapshot's configuration: the reviewers
    named: dict[int, str] = {}  # and the error steps' configurations: who may have served
    for step in bundle["chains"].get(routing_chains.chain_key(kind, slots[0])) or []:
        if not isinstance(step, dict) or not isinstance(step.get("step"), int):
            continue
        s, cid = step.get("s"), None
        if isinstance(s, int) and 0 <= s < len(snapshots) and ai_svc.is_snapshot(snapshots[s]):
            cid = snapshots[s].get("config_id")
            if cid:
                usable.setdefault(step["step"], str(cid))
        elif step.get("error"):
            cid = step.get("config_id")
        if cid:
            named.setdefault(step["step"], str(cid))
    producer = str(producer_config_id) if producer_config_id is not None else None
    served = SERVED_STEP.get(served_rank or "")
    if producer is None or named.get(served) != producer:
        served = next((n for n, cid in sorted(named.items()) if cid == producer), None)
    if served is None:
        return []
    return [usable[n] for n in CHAIN_ORDER.get(served, ()) if n in usable]


def plan(db: Session, *, result_id: uuid.UUID, subject_id: uuid.UUID, kind: str, origin: str, block: Any,
         producer_config_id: Any, producer_model_id: str | None, reported: Sequence[str], bundle: Any = None,
         served_rank: str | None = None) -> list[ReviewJob]:
    """The review jobs of one reviewable result (reads: the candidates and, when one is chosen, the current settings).
    ``bundle``: the root's frozen model bundle and ``served_rank`` the outcome's, read by S5 (:func:`chained`)."""
    n = per_result(block)
    if n == 0 or kind not in REVIEWED_KINDS:
        return []
    if chained(block, bundle):
        ids = chain_ids(bundle, kind, producer_config_id=producer_config_id, served_rank=served_rank)
        chosen = select_chain(candidates(db, kind=kind, block=block, config_ids=ids),
                              producer_config_id=producer_config_id, producer_model_id=producer_model_id,
                              reported=reported) if ids else []
    else:
        chosen = select(candidates(db, kind=kind, block=block), result_id=result_id,
                        producer_config_id=producer_config_id, producer_model_id=producer_model_id, reported=reported,
                        n=n)
    if not chosen:
        return []
    from . import settings as eval_settings

    wait = int(eval_settings.current(db).max_wait_review_s)
    return [ReviewJob(config_id=uuid.UUID(c.config_id), result_id=result_id, subject_id=subject_id, kind=kind,
                      priority=PRIORITY[origin], max_wait_s=wait) for c in chosen]


def insert_jobs(db: Session, jobs: Sequence[ReviewJob]) -> list[uuid.UUID]:
    """Queue ``jobs`` in one statement (``queue.enqueue``'s values: times from ``clock_timestamp()``, ``deadline_at`` its
    time plus the wait); a dedupe key already queued, or once queued, writes nothing. The ids queued."""
    if not jobs:
        return []
    from ..ai.peer_review import PROMPT_VERSION
    from ..models import EvalJob
    from .queue import check_params

    now = sa.func.clock_timestamp(type_=sa.DateTime(timezone=True))
    rows = []
    for j in jobs:
        params = {"packet_mode": j.packet_mode}
        check_params(params)
        rows.append({"id": uuid.uuid4(), "kind": "review", "status": "queued", "priority": j.priority,
                     "dedupe_key": j.dedupe_key, "task_kind": j.kind, "model_config_id": j.config_id,
                     "reviewer_prompt_version": PROMPT_VERSION, "subject_id": j.subject_id, "result_id": j.result_id,
                     "params": params, "summary": {}, "enqueued_at": now, "not_before": now,
                     "deadline_at": now + timedelta(seconds=j.max_wait_s), "max_attempts": 2})
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    stmt = (pg_insert(EvalJob).values(rows).on_conflict_do_nothing(constraint="uq_eval_jobs_dedupe_key")
            .returning(EvalJob.id))
    return list(db.execute(stmt).scalars())


# --- the two write points --------------------------------------------------------------------------------------------------

def reported_ids(db: Session, op: Any) -> list[str]:
    """The model ids the provider reported on the request's ok live ``modeling``-slot calls (decision B3; the outcome
    writer's call set: the operation's calls and those of its run's nodes), sorted."""
    from ..models import AiCall, NodeRun

    conds = [AiCall.ai_operation_id == op.id]
    if getattr(op, "run_id", None):
        conds.append(AiCall.node_run_id.in_(sa.select(NodeRun.id).where(NodeRun.run_id == op.run_id)))
    rows = db.scalars(sa.select(AiCall.model_id).distinct().where(
        sa.or_(*conds), AiCall.call_scope == "live", AiCall.status == "ok", AiCall.slot == "modeling"))
    return sorted({str(m)[:120] for m in rows if m})


def enqueue_for(db: Session, subject: Any, result_id: uuid.UUID, *, identity: dict[str, Any], reported: Sequence[str],
                status: str, check_status: str | None, digest: str | None, block: Any, bundle: Any = None,
                served_rank: str | None = None) -> list[uuid.UUID]:
    """The review jobs of a served result (``live.record_served``, inside its savepoint; a failure is that hook's). The
    ids queued. ``bundle``: the root operation's ``model_snapshots``; ``served_rank``: the outcome's (S5)."""
    if not reviewable(kind=subject.task_kind, status=status, check_status=check_status, digest=digest):
        return []
    jobs = plan(db, result_id=result_id, subject_id=subject.id, kind=subject.task_kind, origin="served", block=block,
                producer_config_id=identity.get("model_config_id"), producer_model_id=identity.get("model_id"),
                reported=reported, bundle=bundle, served_rank=served_rank)
    return insert_jobs(db, jobs)


def extra_jobs(job: Any, subject_id: uuid.UUID, result_id: uuid.UUID, *, kind: str, status: str,
               check_status: str | None, digest: str | None, reported: Sequence[str]) -> list[ReviewJob]:
    """The review jobs of a redo's result, chosen in one short session before its write-back (the root's frozen block
    from the subject's root operation). A failure is logged and queues nothing: it never costs the redo its result."""
    if not reviewable(kind=kind, status=status, check_status=check_status, digest=digest):
        return []
    from ..db import session_scope
    from ..models import AiOperation, EvalSubject
    from .freeze import KEY

    try:
        with session_scope() as db:
            subject = db.get(EvalSubject, subject_id)
            root = db.get(AiOperation, subject.root_op_id) if subject is not None else None
            block = (root.request or {}).get(KEY) if root is not None else None
            if not isinstance(block, dict):
                return []
            snap = job.model_snapshot or {}
            return plan(db, result_id=result_id, subject_id=subject_id, kind=kind, origin="extra", block=block,
                        producer_config_id=job.model_config_id, producer_model_id=snap.get("model_id"),
                        reported=reported)
    except Exception:  # noqa: BLE001 - bookkeeping: never a reason to lose the redo's result
        from .executors import _log_failure

        _log_failure(logging.ERROR, "evaluation redo %s: its result's reviewers were not chosen", job.id)
        return []


# --- counting (design §8) --------------------------------------------------------------------------------------------------

#: Per distinct identity of the review events (a row number ``n``), its newest closed test that qualifies or disqualifies:
#: the configuration's own, or - for a configuration that is gone - a test whose ``config_id`` was set null and whose
#: copies (provider, model id) are the event's.
_NEWEST_TESTS = sa.text(
    "SELECT DISTINCT ON (e.n) e.n, t.status"
    " FROM unnest(CAST(:kinds AS text[]), CAST(:configs AS uuid[]), CAST(:versions AS integer[]),"
    " CAST(:prompts AS text[]), CAST(:modes AS text[]), CAST(:providers AS text[]), CAST(:models AS text[]))"
    " WITH ORDINALITY AS e(kind, config_id, config_version, prompt, mode, provider, model_id, n)"
    " JOIN eval_reviewer_tests t ON t.kind = e.kind AND t.config_version = e.config_version"
    " AND t.reviewer_prompt_version = e.prompt AND t.packet_mode = e.mode AND t.status IN ('passed', 'failed')"
    " AND (t.config_id = e.config_id OR (t.config_id IS NULL AND t.provider = e.provider AND t.model_id = e.model_id"
    " AND NOT EXISTS (SELECT 1 FROM model_configs c WHERE c.id = e.config_id)))"
    " ORDER BY e.n, t.finished_at DESC, t.created_at DESC, t.id DESC")

_IDENTITY = ("kind", "reviewer_config_id", "reviewer_config_version", "reviewer_prompt_version", "packet_mode",
             "reviewer_provider", "reviewer_model_id")


def _identity(event: dict[str, Any]) -> tuple | None:
    values = tuple(event.get(k) for k in _IDENTITY)
    if any(v is None for v in values[:5]) or event.get("packet_mode") not in review_rules.COUNTED_PACKET_MODES:
        return None  # never counted: no newest test to read
    rest = (str(v) if v is not None else None for v in values[3:])
    return (values[0], uuid.UUID(str(values[1])), int(values[2]), *rest)


def annotate(db: Session, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Set ``counted`` (``review_rules.counted``) on every ``review`` event of ``events`` in place and return them; other
    events are left as they are. One read: the newest ``passed`` / ``failed`` test of each distinct reviewer identity
    (kind, configuration, version, prompt version, packet mode ``image``)."""
    reviews = [e for e in events if e.get("event_type") == "review"]
    keys = list(dict.fromkeys(k for k in map(_identity, reviews) if k is not None))
    newest: dict[tuple, dict[str, Any]] = {}
    if keys:
        cols = list(zip(*keys, strict=True))
        rows = db.execute(_NEWEST_TESTS, dict(zip(
            ("kinds", "configs", "versions", "prompts", "modes", "providers", "models"), map(list, cols), strict=True)))
        for n, status in rows:
            kind, config, version, prompt, mode = keys[int(n) - 1][:5]
            newest[keys[int(n) - 1]] = {"kind": kind, "config_id": config, "config_version": version,
                                        "reviewer_prompt_version": prompt, "packet_mode": mode, "status": status}
    for e in reviews:
        key = _identity(e)
        e["counted"] = review_rules.counted(e, newest.get(key) if key is not None else None)
    return events
