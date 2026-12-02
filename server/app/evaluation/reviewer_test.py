"""Reviewer tests (scoring E5 step 10; the task's ``design.md`` §9.2-9.4; AC26): a reviewer identity judged on the
current item set (``reviewer_items``), item by item, then scored by the P17 rule (``review_rules.score_test``).

An identity is (kind, configuration, ``config_version``, prompt version, packet mode). One test is one
``eval_reviewer_tests`` row and one ``reviewer_test`` job per item, written in one transaction (:func:`start_test`):
``run_id`` the test, ``case_id`` the item's ``uuid5`` (``reviewer_items.item_uuid``), dedupe ``rtest:<test>:<item>``,
priority 50, never expiring, ``params {item, packet_mode}``. Item jobs need the dedicated worker
(``queue.FALLBACK_KINDS`` excludes them).

* **Item job** (:class:`ReviewerTestExecutor`, registered by ``executors.load``): the reviewer frozen at claim (purpose
  the kind's slot, as a review); a snapshot whose ``config_version`` is not the test's, a prompt version that is not the
  test's, a simulated model or one without vision for an image packet -> ``not_run`` / ``model_unavailable`` (never
  another model); the item's packet and images read from the set's prefix, each checked against the stored manifest
  (``inputs_unavailable`` when gone or different); one call (``ai.peer_review.review``, scope ``reviewer_test`` through
  the job's sink); summary ``{item, verdict, valid, repairs, tokens_in, tokens_out}``, no write. A provider failure
  asks for one requeue after :data:`REQUEUE_AFTER_S` (``REQUEUE_KINDS``), then ends ``failed``. The truth is never read.
* **Closing** (:func:`close_tests`): a running test whose item jobs have all ended is closed: any item not ``succeeded``
  -> ``incomplete`` (its numbers are the judged items'); otherwise the numbers from the summaries and the set's truth
  and the pass rule (``passed`` / ``failed``). Tokens are the items' sums, null when any is unknown.
  :func:`cancel_test` cancels the jobs (``queue.cancel_jobs(run_id=)``) and closes the test ``cancelled``.
* **Sweep** ``reviewer_tests`` (:func:`sweep`, every :data:`SWEEP_EVERY_S`, dedicated and fallback roles, flag on):
  under ``pg_try_advisory_xact_lock(REVIEWER_TEST_LOCK)`` it closes tests, then, while the current settings'
  ``reviewers_per_result`` > 0, starts an ``auto`` image test (:func:`enqueue_due`) for every configuration that takes
  part in a kind with a current item set, is enabled, not simulated (its last detection) and vision-capable, and has no
  running, passed or failed test of its current version and prompt version, nor an ``incomplete`` / ``cancelled`` one
  that ended within :data:`RETRY_AFTER_S`. So a new member, a ``config_version`` bump or a new prompt version is tested
  within one pass (AC26); a new item-set version keeps the tests that passed.

* **Administrator views and actions** (design §10, ``api/evaluation.py``): :func:`reviewers_out` (per kind the item
  set and each reviewer identity's status, deciding test and reviews written / counted), :func:`tests_out`,
  :func:`detail` (the items are the team's: key, class, expected, what, and the reviewer's verdict),
  :func:`item_sets_out`, :func:`start_manual` and :func:`cancel` (refusals as HTTP codes, one audit row each). Replies
  hold ids, numbers, codes, configuration labels, model ids and the team's item texts: never a live packet, review
  text, request text or a user's or project's name (AC38).

A test judges a reviewer model, never a user's work: it writes no score event, approval or ``artifact_checks`` row.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..errors import AppError, not_found
from .queue import ClaimedJob, ExecResult

log = logging.getLogger("partroute.evaluation")

SWEEP = "reviewer_tests"
SWEEP_EVERY_S = 300
#: An ``incomplete`` or ``cancelled`` newest test is retried once this long has passed since it ended.
RETRY_AFTER_S = 86400
#: The delay before the one more attempt a provider failure asks for.
REQUEUE_AFTER_S = 600
#: The packet mode of automatic tests (``text`` tests are manual experiments, never read by counting).
AUTO_PACKET_MODE = "image"
RUNNING_INDEX = "uq_eval_reviewer_tests_running"


class Refused(Exception):
    """A test that cannot start or be cancelled (``code``: ``no_item_set``, ``item_set_unavailable``,
    ``model_not_usable``, ``test_running``, ``not_found``, ``test_finished``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _NotRun(Exception):
    def __init__(self, reason: str, code: str) -> None:
        super().__init__(code)
        self.reason, self.code = reason, code


# --- the item job -----------------------------------------------------------------------------------------------------

class ReviewerTestExecutor:
    """The ``reviewer_test`` job kind (module doc)."""

    def purpose_of(self, job: ClaimedJob) -> str | None:
        from .kinds import SLOTS_OF_KIND

        return (SLOTS_OF_KIND.get(getattr(job, "task_kind", None) or "") or ("modeling",))[0]

    def run(self, ctx: Any) -> ExecResult:
        from ..ai.providers.base import ProviderError

        ctx.check()
        params = ctx.job.params or {}
        key, mode = str(params.get("item") or ""), str(params.get("packet_mode") or AUTO_PACKET_MODE)
        try:
            provider = _provider(ctx.job, mode)
            packet, images = _item(ctx.job, key, mode)
        except _NotRun as stop:
            log.info("evaluation reviewer test item %s: not run (%s: %s)", ctx.job.id, stop.reason, stop.code)
            return ExecResult(status="not_run", not_run_reason=stop.reason, summary={"item": key, "code": stop.code})
        ctx.check()
        try:
            out = _call(ctx, provider, packet, images)
        except ProviderError as exc:
            ctx.check()  # a failure while stopping is the stop
            code = str(exc.code)[:200]
            log.info("evaluation reviewer test item %s: provider failure (%s)", ctx.job.id, code)
            return ExecResult(status="failed", error={"code": code, "class": "provider"},
                              summary={"item": key, "code": code}, requeue_after_s=REQUEUE_AFTER_S)
        ctx.check()
        return ExecResult(status="succeeded", summary={
            "item": key, "verdict": out.verdict, "valid": out.valid, "repairs": out.repairs,
            "tokens_in": out.tokens_in, "tokens_out": out.tokens_out})


EXECUTOR = ReviewerTestExecutor()


def _provider(job: ClaimedJob, mode: str) -> Any:
    """The provider of the job's frozen snapshot (``review._provider``'s rules), in this module's not-run."""
    from . import review

    try:
        return review._provider(job, mode)
    except review._NotRun as stop:
        raise _NotRun(stop.reason, stop.code) from None


def _item(job: ClaimedJob, key: str, mode: str) -> tuple[dict[str, Any], tuple[bytes, ...]]:
    """The item's packet in ``mode`` and its images, read in one short session (the test and its set) and then from the
    set's prefix; never its truth."""
    from ..ai.peer_review import PROMPT_VERSION
    from ..db import session_scope
    from ..models import EvalReviewerItemSet, EvalReviewerTest
    from . import review_packet, reviewer_items

    with session_scope() as db:
        test = db.get(EvalReviewerTest, job.run_id) if job.run_id is not None else None
        if test is None or test.status != "running":
            raise _NotRun("inputs_unavailable", "test_gone" if test is None else "test_closed")
        if (job.model_snapshot or {}).get("config_version") != test.config_version:
            raise _NotRun("model_unavailable", "version_changed")
        if len({PROMPT_VERSION, job.reviewer_prompt_version, test.reviewer_prompt_version}) != 1:
            raise _NotRun("model_unavailable", "prompt_changed")
        if mode != test.packet_mode:
            raise _NotRun("inputs_unavailable", "packet_mode")
        item_set = db.get(EvalReviewerItemSet, test.item_set_id) if test.item_set_id is not None else None
        if item_set is None or item_set.manifest_sha256 != test.item_set_sha256:
            raise _NotRun("inputs_unavailable", "item_set_gone")
        prefix, sha = item_set.blob_prefix, item_set.manifest_sha256
    try:
        manifest = reviewer_items.read_manifest(prefix, sha)
        if key not in (manifest.get("items") or []):
            raise reviewer_items.Unavailable("item_unknown")
        packet, images = reviewer_items.read_item(prefix, manifest, key)
    except reviewer_items.Unavailable as exc:
        raise _NotRun("inputs_unavailable", exc.code) from None
    except ValueError:
        raise _NotRun("inputs_unavailable", "item_unreadable") from None
    return review_packet.in_mode(packet, mode), images if mode == "image" else ()


def _call(ctx: Any, provider: Any, packet: Mapping[str, Any], images: Sequence[bytes]) -> Any:
    from ..ai import peer_review, retry
    from ..ai.providers.base import ImagePart

    parts = [ImagePart(mime_type="image/png", data=data, name=name)
             for name, data in zip(peer_review.IMAGE_IDS, images, strict=False)]
    with retry.limits_scope(retry.CallLimits(cancelled=ctx.interrupt.is_set)):
        return peer_review.review(provider, packet, images=parts)


# --- starting a test --------------------------------------------------------------------------------------------------

def usable(row: Any, packet_mode: str) -> bool:
    """Whether a configuration may be tested in ``packet_mode``: enabled, not simulated (its last detection), with
    vision for an image packet."""
    return (bool(row.enabled) and not (row.last_diagnose or {}).get("simulated")
            and (packet_mode != "image" or bool((row.capabilities or {}).get("vision"))))


def start_test(db: Session, *, kind: str, config_id: uuid.UUID, packet_mode: str = AUTO_PACKET_MODE,
               trigger: str = "manual", actor: Any = None) -> uuid.UUID:
    """Start a test of the configuration's current identity on the kind's current item set, in the caller's
    transaction: the running row and one job per item. A ``manual`` test names its actor. :class:`Refused`
    (``no_item_set``, ``item_set_unavailable``, ``model_not_usable``, ``test_running``)."""
    from ..ai.peer_review import PROMPT_VERSION
    from ..models import PACKET_MODES, EvalReviewerTest, ModelConfigRow
    from . import queue, reviewer_items

    if packet_mode not in PACKET_MODES:
        raise ValueError(f"packet mode {packet_mode!r}")
    if (trigger == "manual") != (actor is not None):
        raise ValueError("a manual test names its actor, an automatic one none")
    item_set = reviewer_items.current_set(db, kind)
    if item_set is None:
        raise Refused("no_item_set")
    row = db.get(ModelConfigRow, config_id)
    if row is None or not usable(row, packet_mode):
        raise Refused("model_not_usable")
    t = EvalReviewerTest
    identity = (t.kind == kind, t.config_id == row.id, t.config_version == row.config_version,
                t.reviewer_prompt_version == PROMPT_VERSION, t.packet_mode == packet_mode)
    if db.scalar(select(t.id).where(*identity, t.status == "running").limit(1)) is not None:
        raise Refused("test_running")
    try:
        manifest = reviewer_items.read_manifest(item_set.blob_prefix, item_set.manifest_sha256)
    except (reviewer_items.Unavailable, ValueError):
        raise Refused("item_set_unavailable") from None
    keys = [str(k) for k in manifest.get("items") or []]
    if not keys:
        raise Refused("item_set_unavailable")
    test_id = uuid.uuid4()
    actor_values = {"actor_kind": "human", "actor_user_id": actor.id} if actor is not None else {}
    nested = db.begin_nested()
    try:
        db.execute(t.__table__.insert().values(
            id=test_id, kind=kind, config_id=row.id, config_version=row.config_version,
            reviewer_prompt_version=PROMPT_VERSION, packet_mode=packet_mode, provider=row.provider[:30],
            model_id=row.model_id[:120], item_set_id=item_set.id, item_set_sha256=item_set.manifest_sha256,
            trigger=trigger, status="running", items=len(keys), **actor_values))
        nested.commit()
    except IntegrityError as exc:
        nested.rollback()
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == RUNNING_INDEX:
            raise Refused("test_running") from None
        raise
    for key in keys:
        queue.enqueue(db, kind="reviewer_test", dedupe_key=f"rtest:{test_id}:{key}", task_kind=kind,
                      model_config_id=row.id, run_id=test_id,
                      case_id=reviewer_items.item_uuid(item_set.family, item_set.version, key),
                      reviewer_prompt_version=PROMPT_VERSION, params={"item": key, "packet_mode": packet_mode})
    return test_id


_DUE = text(
    "SELECT c.id FROM model_configs c"
    " JOIN eval_kind_models k ON k.model_config_id = c.id AND k.kind = :kind AND k.takes_part"
    " WHERE c.enabled AND c.capabilities->>'vision' = 'true'"
    " AND coalesce(c.last_diagnose->>'simulated', 'false') <> 'true'"
    " AND NOT EXISTS (SELECT 1 FROM eval_reviewer_tests t WHERE t.kind = :kind AND t.config_id = c.id"
    " AND t.config_version = c.config_version AND t.reviewer_prompt_version = :prompt AND t.packet_mode = :mode"
    " AND (t.status IN ('running', 'passed', 'failed')"
    " OR t.finished_at > now() - make_interval(secs => CAST(:retry_s AS double precision))))"
    " ORDER BY c.id")


def enqueue_due(db: Session) -> list[uuid.UUID]:
    """The automatic tests due now (module doc), started in the caller's transaction; their ids."""
    from ..ai.peer_review import PROMPT_VERSION
    from ..models import EVAL_KINDS
    from . import reviewer_items
    from . import settings as eval_settings

    if int(eval_settings.current(db).reviewers_per_result or 0) <= 0:
        return []
    started: list[uuid.UUID] = []
    for kind in EVAL_KINDS:
        if reviewer_items.current_set(db, kind) is None:
            continue
        due = db.scalars(_DUE, {"kind": kind, "prompt": PROMPT_VERSION, "mode": AUTO_PACKET_MODE,
                                "retry_s": RETRY_AFTER_S}).all()
        for config_id in due:
            try:
                started.append(start_test(db, kind=kind, config_id=config_id, packet_mode=AUTO_PACKET_MODE,
                                          trigger="auto"))
            except Refused as exc:
                log.info("reviewer test of %s (%s) not started: %s", config_id, kind, exc.code)
    return started


# --- closing ----------------------------------------------------------------------------------------------------------

_ENDED = text(
    "SELECT t.id FROM eval_reviewer_tests t WHERE t.status = 'running'"
    " AND NOT EXISTS (SELECT 1 FROM eval_jobs j WHERE j.run_id = t.id AND j.kind = 'reviewer_test'"
    " AND j.status IN ('queued', 'running'))"
    " ORDER BY t.created_at, t.id FOR UPDATE OF t SKIP LOCKED")

_JOBS = text("SELECT status, params->>'item' AS item, summary FROM eval_jobs"
             " WHERE run_id = :id AND kind = 'reviewer_test'")


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _close(db: Session, test: Any, status: str | None = None) -> str:
    """Close ``test`` (a locked running row) with its numbers; ``status`` overrides the rule's (``cancelled``)."""
    from ..models import EvalReviewerItemSet
    from . import review_rules, reviewer_items

    verdicts: dict[str, str | None] = {}
    tokens_in: list[int | None] = []
    tokens_out: list[int | None] = []
    for job_status, key, summary in db.execute(_JOBS, {"id": test.id}).all():
        summary = summary if isinstance(summary, dict) else {}
        verdict = summary.get("verdict") if job_status == "succeeded" else None
        verdicts[str(key)] = verdict if verdict in (*review_rules.VERDICTS, "invalid") else None
        tokens_in.append(_int(summary.get("tokens_in")) if job_status == "succeeded" else None)
        tokens_out.append(_int(summary.get("tokens_out")) if job_status == "succeeded" else None)
    item_set = db.get(EvalReviewerItemSet, test.item_set_id) if test.item_set_id is not None else None
    try:
        if item_set is None or item_set.manifest_sha256 != test.item_set_sha256:
            raise reviewer_items.Unavailable("item_set_gone")
        manifest = reviewer_items.read_manifest(item_set.blob_prefix, item_set.manifest_sha256)
        keys = [str(k) for k in manifest.get("items") or []]
        truth = reviewer_items.read_truth(item_set.blob_prefix, manifest, keys)
        score = review_rules.score_test({"class": truth[k].get("class"), "verdict": verdicts.get(k)} for k in keys)
        complete = len(keys) == test.items and score.status != review_rules.INCOMPLETE_TEST
    except (reviewer_items.Unavailable, ValueError) as exc:
        log.warning("reviewer test %s: its item set cannot be read (%s); closed incomplete", test.id,
                    getattr(exc, "code", type(exc).__name__))
        score, complete = review_rules.ReviewerScore(status=review_rules.INCOMPLETE_TEST), False
    final = status or (score.status if complete else review_rules.INCOMPLETE_TEST)
    known = complete and len(tokens_in) == test.items
    test.status = final
    test.wrong_items, test.wrong_caught = score.wrong_items, score.wrong_caught
    test.right_items, test.right_failed = score.right_items, score.right_failed
    test.unknown, test.invalid = score.unknown, score.invalid
    test.check_items, test.check_caught = score.check_items, score.check_caught
    test.lower_bound = Decimal(str(round(score.lower_bound, 4))) if score.lower_bound is not None else None
    test.by_class, test.rule_version = score.by_class, score.rule_version
    test.tokens_in = sum(tokens_in) if known and None not in tokens_in else None  # type: ignore[arg-type]
    test.tokens_out = sum(tokens_out) if known and None not in tokens_out else None  # type: ignore[arg-type]
    test.finished_at = func.now()
    db.flush()
    log.info("reviewer test %s closed %s (%s of %s wrong items caught, %s of %s right items failed)", test.id, final,
             score.wrong_caught, score.wrong_items, score.right_failed, score.right_items)
    return final


def close_tests(db: Session) -> list[uuid.UUID]:
    """Close every running test whose item jobs have all ended, in the caller's transaction (the sweep holds
    ``REVIEWER_TEST_LOCK``; a row another transaction holds is left to the next pass); the ids closed."""
    from ..models import EvalReviewerTest

    closed = []
    for test_id in db.scalars(_ENDED).all():
        test = db.get(EvalReviewerTest, test_id)
        if test is not None and test.status == "running":
            _close(db, test)
            closed.append(test_id)
    return closed


def cancel_test(db: Session, test_id: uuid.UUID, actor: Any = None) -> str:
    """Cancel a running test in the caller's transaction: its queued jobs end ``cancelled`` and running ones are asked
    to stop (``queue.cancel_jobs(run_id=)``), and the test closes ``cancelled`` with the judged items' numbers.
    :class:`Refused` ``not_found`` / ``test_finished``."""
    from ..models import EvalReviewerTest
    from . import queue

    test = db.scalar(select(EvalReviewerTest).where(EvalReviewerTest.id == test_id).with_for_update()
                     .execution_options(populate_existing=True))
    if test is None:
        raise Refused("not_found")
    if test.status != "running":
        raise Refused("test_finished")
    queue.cancel_jobs(db, actor, run_id=test.id)
    return _close(db, test, status="cancelled")


# --- the sweep --------------------------------------------------------------------------------------------------------

def _try_lock(db: Session) -> bool:
    from .locks import REVIEWER_TEST_LOCK

    return bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": REVIEWER_TEST_LOCK}))


def sweep() -> None:
    """The registered sweep: close the tests that ended, then start the automatic tests due; each in its own short
    transaction under the try-lock (another process holding it: nothing this pass)."""
    from ..db import session_scope

    with session_scope() as db:
        if not _try_lock(db):
            return
        closed = close_tests(db)
    with session_scope() as db:
        if not _try_lock(db):
            return
        started = enqueue_due(db)
    if closed or started:
        log.info("reviewer tests: %d closed, %d started", len(closed), len(started))


def register() -> None:
    """Register the sweep once per process (``executors.load`` may run again)."""
    from . import pool

    if SWEEP not in pool._SWEEPS:
        pool.register_sweep(SWEEP, sweep, every_s=SWEEP_EVERY_S)


# --- the administrator's views and actions (design §10) --------------------------------------------------------------

#: Page size of ``GET /admin/evaluation/reviewer-tests``: default and maximum.
TESTS_PAGE = 50
TESTS_PAGE_MAX = 200
#: A refusal of :func:`start_test` / :func:`cancel_test` as the routes answer it (``not_found`` is 404).
REFUSALS = {"no_item_set": (409, "the kind has no loaded reviewer item set"),
            "item_set_unavailable": (409, "the kind's reviewer item set cannot be read"),
            "test_running": (409, "a test of this reviewer identity is running"),
            "test_finished": (409, "the test has already ended"),
            "model_not_usable": (422, "the model cannot be tested: disabled, simulated or, for images, without vision")}
_QUALIFYING = ("passed", "failed")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _check_kind(kind: str) -> None:
    from .kinds import KINDS

    if kind not in KINDS:
        raise not_found("evaluation kind")


def _refused(exc: Refused, **details: Any) -> AppError:
    if exc.code == "not_found":
        return not_found("reviewer test")
    status, message = REFUSALS[exc.code]
    return AppError(status, exc.code, message, details)


def _newest(tests: Sequence[Any]) -> Any:
    """The newest of ``tests`` as counting orders them (``reviewers._NEWEST_TESTS``); None for none."""
    return max(tests, key=lambda t: (t.finished_at, t.created_at, str(t.id))) if tests else None


def view_of(db: Session, row: Any, configs: Mapping[Any, Any], sets: Mapping[Any, Any]) -> dict[str, Any]:
    """One test as the administrator's views show it (``configs`` / ``sets``: the rows it names, by id): its identity
    (``label`` null once the configuration is gone; ``provider`` / ``model_id`` the copies), the item set, the status,
    the closed test's numbers (null while running), tokens (null: unknown) and who started a manual one."""
    from .settings import author_out

    config, item_set = configs.get(row.config_id), sets.get(row.item_set_id)
    return {
        "id": str(row.id), "kind": row.kind, "config_id": _str(row.config_id),
        "label": config.label if config is not None else None, "provider": row.provider, "model_id": row.model_id,
        "config_version": row.config_version, "prompt_version": row.reviewer_prompt_version,
        "packet_mode": row.packet_mode,
        "item_set": None if item_set is None else {"id": str(item_set.id), "family": item_set.family,
                                                   "version": item_set.version},
        "trigger": row.trigger, "status": row.status, "items": row.items,
        "wrong_items": row.wrong_items, "wrong_caught": row.wrong_caught, "right_items": row.right_items,
        "right_failed": row.right_failed, "unknown": row.unknown, "invalid": row.invalid,
        "check_items": row.check_items, "check_caught": row.check_caught, "lower_bound": _float(row.lower_bound),
        "by_class": row.by_class, "rule_version": row.rule_version, "tokens_in": row.tokens_in,
        "tokens_out": row.tokens_out, "actor": author_out(db, row.actor_kind, row.actor_user_id, row.actor_agent_id),
        "created_at": _iso(row.created_at), "finished_at": _iso(row.finished_at)}


def _named(db: Session, tests: Sequence[Any]) -> tuple[dict[Any, Any], dict[Any, Any]]:
    """The configurations and item sets ``tests`` name, by id."""
    from ..models import EvalReviewerItemSet, ModelConfigRow

    config_ids = {t.config_id for t in tests if t.config_id is not None}
    set_ids = {t.item_set_id for t in tests if t.item_set_id is not None}
    configs = ({c.id: c for c in db.scalars(select(ModelConfigRow).where(ModelConfigRow.id.in_(config_ids)))}
               if config_ids else {})
    sets = ({s.id: s for s in db.scalars(select(EvalReviewerItemSet).where(EvalReviewerItemSet.id.in_(set_ids)))}
            if set_ids else {})
    return configs, sets


def _one(db: Session, row: Any) -> dict[str, Any]:
    return view_of(db, row, *_named(db, [row]))


#: The kind's review events grouped by what counting reads (``reviewers.annotate``): one row per reviewer identity and
#: producer, with how many events it holds.
_REVIEW_GROUPS = text(
    "SELECT reviewer_config_id, reviewer_config_version, reviewer_prompt_version, packet_mode, reviewer_provider,"
    " reviewer_model_id, reviewer_model_id_reported, model_config_id, model_id, model_id_reported, model_ids_reported,"
    " count(*) AS n FROM score_events WHERE event_type = 'review' AND kind = :kind"
    " GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11")


def _reviews_by_identity(db: Session, kind: str) -> dict[tuple, dict[str, int]]:
    """Per reviewer identity ``(config id, version, prompt version, packet mode)``: the reviews of ``kind`` it wrote and
    how many count now (``reviewers.annotate``, the scoreboard's rule, over every period)."""
    from . import reviewers

    groups = [{**dict(r._mapping), "event_type": "review", "kind": kind}
              for r in db.execute(_REVIEW_GROUPS, {"kind": kind})]
    reviewers.annotate(db, groups)
    out: dict[tuple, dict[str, int]] = {}
    for g in groups:
        key = (_str(g["reviewer_config_id"]), g["reviewer_config_version"], g["reviewer_prompt_version"],
               g["packet_mode"])
        figures = out.setdefault(key, {"written": 0, "counted": 0})
        figures["written"] += int(g["n"])
        figures["counted"] += int(g["n"]) if g.get("counted") else 0
    return out


def _identity_test(row: Any) -> dict[str, Any]:
    return {"id": str(row.id), "status": row.status, "trigger": row.trigger, "catch": row.wrong_caught,
            "n": row.wrong_items, "lower_bound": _float(row.lower_bound), "right_failed": row.right_failed,
            "right_items": row.right_items, "by_class": row.by_class, "tokens_in": row.tokens_in,
            "tokens_out": row.tokens_out, "created_at": _iso(row.created_at), "finished_at": _iso(row.finished_at)}


def reviewers_out(db: Session, kind: str) -> dict[str, Any]:
    """``GET /admin/evaluation/reviewers``: the kind's current item set and one row per reviewer identity of an existing
    configuration - the current identity (image packets) of every configuration taking part, and every identity with a
    test or a review of the kind (``current``: the configuration's version and the prompt version of now). ``status`` is
    the qualification (the newest ``passed`` / ``failed`` test) when there is one, else ``running``, else ``incomplete``
    (the newest test ended ``incomplete`` or ``cancelled``), else ``untested``; ``test`` is the test that status names,
    ``running_test_id`` a test running now (decision B23). 404 for an unknown kind."""
    from ..ai.peer_review import PROMPT_VERSION
    from ..models import EvalKindModel, EvalReviewerTest, ModelConfigRow
    from . import reviewer_items

    _check_kind(kind)
    item_set = reviewer_items.current_set(db, kind)
    configs = {str(c.id): c for c in db.scalars(select(ModelConfigRow))}
    taking = {str(c) for c in db.scalars(select(EvalKindModel.model_config_id).where(
        EvalKindModel.kind == kind, EvalKindModel.takes_part.is_(True)))}
    tests_of: dict[tuple, list[Any]] = {}
    for t in db.scalars(select(EvalReviewerTest).where(EvalReviewerTest.kind == kind,
                                                       EvalReviewerTest.config_id.is_not(None))):
        tests_of.setdefault((str(t.config_id), t.config_version, t.reviewer_prompt_version, t.packet_mode), []).append(t)
    reviews = _reviews_by_identity(db, kind)
    keys = {(c, configs[c].config_version, PROMPT_VERSION, AUTO_PACKET_MODE) for c in taking if c in configs}
    keys |= {k for k in (*tests_of, *reviews) if k[0] in configs}
    identities = []
    for key in keys:
        config, tests = configs[key[0]], tests_of.get(key, [])
        qualification = _newest([t for t in tests if t.status in _QUALIFYING])
        running = next((t for t in tests if t.status == "running"), None)
        ended = _newest([t for t in tests if t.status not in (*_QUALIFYING, "running")])
        status, shown = ((qualification.status, qualification) if qualification is not None
                         else ("running", running) if running is not None
                         else ("incomplete", ended) if ended is not None else ("untested", None))
        identities.append({
            "config_id": key[0], "label": config.label, "model_id": config.model_id, "config_version": key[1],
            "prompt_version": key[2], "packet_mode": key[3],
            "current": key[1] == config.config_version and key[2] == PROMPT_VERSION,
            "status": status, "test": _identity_test(shown) if shown is not None else None,
            "running_test_id": _str(running.id) if running is not None else None,
            "reviews": reviews.get(key, {"written": 0, "counted": 0})})
    identities.sort(key=lambda i: (not i["current"], i["label"], i["config_id"], -i["config_version"],
                                   i["prompt_version"], i["packet_mode"]))
    return {"kind": kind, "prompt_version": PROMPT_VERSION,
            "item_set": None if item_set is None else {"id": str(item_set.id), "family": item_set.family,
                                                       "version": item_set.version, "counts": item_set.counts},
            "identities": identities}


def tests_out(db: Session, *, kind: str | None = None, config_id: uuid.UUID | None = None, limit: int = TESTS_PAGE,
              offset: int = 0) -> dict[str, Any]:
    """``GET /admin/evaluation/reviewer-tests``: ``{items, total}``, newest first; 404 for an unknown kind."""
    from ..models import EvalReviewerTest

    t = EvalReviewerTest
    where = []
    if kind is not None:
        _check_kind(kind)
        where.append(t.kind == kind)
    if config_id is not None:
        where.append(t.config_id == config_id)
    total = db.scalar(select(func.count()).select_from(t).where(*where))
    rows = db.scalars(select(t).where(*where).order_by(t.created_at.desc(), t.id.desc()).limit(limit)
                      .offset(offset)).all()
    configs, sets = _named(db, rows)
    return {"items": [view_of(db, r, configs, sets) for r in rows], "total": int(total or 0)}


def detail(db: Session, test_id: uuid.UUID) -> dict[str, Any]:
    """``GET /admin/evaluation/reviewer-tests/{id}``: the test and per item ``{key, class, expected, what, status,
    verdict, valid}``: the team's item (its truth, read from the set; SD §10.5) and the reviewer's answer (``status``
    the item job's; ``verdict`` / ``valid`` once it succeeded). ``items_available`` is false when the set cannot be
    read (class, expected and what null). Never a packet. 404 for an unknown test."""
    from ..models import EvalReviewerItemSet, EvalReviewerTest
    from . import reviewer_items

    row = db.get(EvalReviewerTest, test_id)
    if row is None:
        raise not_found("reviewer test")
    jobs = {str(key): (status, summary if isinstance(summary, dict) else {})
            for status, key, summary in db.execute(_JOBS, {"id": row.id}).all()}
    item_set = db.get(EvalReviewerItemSet, row.item_set_id) if row.item_set_id is not None else None
    keys: list[str] = sorted(jobs)
    truth: dict[str, dict[str, Any]] = {}
    try:
        if item_set is None or item_set.manifest_sha256 != row.item_set_sha256:
            raise reviewer_items.Unavailable("item_set_gone")
        manifest = reviewer_items.read_manifest(item_set.blob_prefix, item_set.manifest_sha256)
        keys = [str(k) for k in manifest.get("items") or []]
        truth = reviewer_items.read_truth(item_set.blob_prefix, manifest, keys)
    except (reviewer_items.Unavailable, ValueError):
        truth = {}
    items = []
    for key in keys:
        status, summary = jobs.get(key, (None, {}))
        known, done = truth.get(key) or {}, status == "succeeded"
        items.append({"key": key, "class": known.get("class"), "expected": known.get("expected"),
                      "what": known.get("what"), "status": status, "verdict": summary.get("verdict") if done else None,
                      "valid": summary.get("valid") if done else None})
    return {"test": _one(db, row), "items": items, "items_available": bool(truth)}


def item_sets_out(db: Session, *, kind: str | None = None) -> dict[str, Any]:
    """``GET /admin/evaluation/reviewer-items``: the loaded item sets, newest first, with their counts (never a packet
    or a truth); ``current`` marks the newest unarchived set of its kind. 404 for an unknown kind."""
    from ..models import EvalReviewerItemSet
    from .settings import author_out

    s = EvalReviewerItemSet
    where = []
    if kind is not None:
        _check_kind(kind)
        where.append(s.kind == kind)
    rows = db.scalars(select(s).where(*where).order_by(s.loaded_at.desc(), s.id.desc())).all()
    current: dict[str, Any] = {}
    for r in rows:
        if r.archived_at is None:
            current.setdefault(r.kind, r.id)
    return {"items": [{"id": str(r.id), "kind": r.kind, "family": r.family, "version": r.version,
                       "prompt_version": r.prompt_version, "counts": r.counts, "manifest_sha256": r.manifest_sha256,
                       "current": current.get(r.kind) == r.id, "loaded_at": _iso(r.loaded_at),
                       "archived_at": _iso(r.archived_at),
                       "loader": author_out(db, r.loader_kind, r.loader_user_id, r.loader_agent_id)} for r in rows]}


def start_manual(db: Session, actor: Any, *, kind: str, config_id: uuid.UUID, packet_mode: str) -> dict[str, Any]:
    """``POST /admin/evaluation/reviewer-tests``: a ``manual`` test of the configuration's current identity
    (:func:`start_test`) and one audit row ``evaluation.reviewer_tests.start``, in the caller's transaction. 404 for an
    unknown kind or configuration; 409 ``no_item_set`` / ``item_set_unavailable`` / ``test_running``; 422
    ``model_not_usable`` (``details.reason``: ``disabled``, ``simulated`` or ``no_vision``). Refused: nothing written."""
    from ..models import EvalReviewerTest, ModelConfigRow
    from ..services.audit import audit

    _check_kind(kind)
    config = db.get(ModelConfigRow, config_id)
    if config is None:
        raise not_found("model configuration")
    try:
        test_id = start_test(db, kind=kind, config_id=config_id, packet_mode=packet_mode, trigger="manual", actor=actor)
    except Refused as exc:
        details: dict[str, Any] = {}
        if exc.code == "model_not_usable":
            details["reason"] = ("disabled" if not config.enabled
                                 else "simulated" if (config.last_diagnose or {}).get("simulated") else "no_vision")
        raise _refused(exc, **details) from None
    row = db.get(EvalReviewerTest, test_id)
    audit(db, action="evaluation.reviewer_tests.start", subject_type="eval_reviewer_test", subject_id=test_id,
          user_id=actor.id, data={"kind": kind, "config_id": str(config_id), "config_version": row.config_version,
                                  "prompt_version": row.reviewer_prompt_version, "packet_mode": packet_mode,
                                  "items": row.items})
    db.flush()
    return _one(db, row)


def cancel(db: Session, actor: Any, test_id: uuid.UUID) -> dict[str, Any]:
    """``POST /admin/evaluation/reviewer-tests/{id}/cancel``: :func:`cancel_test` (with its jobs' audit row
    ``evaluation.jobs.cancel``) and one audit row ``evaluation.reviewer_tests.cancel``, in the caller's transaction.
    404 for an unknown test, 409 ``test_finished`` (``details.status``) for one that already ended: nothing written."""
    from ..models import EvalReviewerTest
    from ..services.audit import audit

    try:
        cancel_test(db, test_id, actor)
    except Refused as exc:
        row = db.get(EvalReviewerTest, test_id) if exc.code == "test_finished" else None
        raise _refused(exc, **({"status": row.status} if row is not None else {})) from None
    row = db.get(EvalReviewerTest, test_id)
    audit(db, action="evaluation.reviewer_tests.cancel", subject_type="eval_reviewer_test", subject_id=test_id,
          user_id=actor.id, data={"kind": row.kind, "config_id": _str(row.config_id), "status": row.status,
                                  "items": row.items})
    db.flush()
    return _one(db, row)
