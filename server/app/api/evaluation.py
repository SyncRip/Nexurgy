"""Administrator views of evaluation (scoring E2, design section 10): settings, the per-kind lists of models that take part,
prices, and the queue (counts, running jobs, presence rows, the job list and an administrator's cancel); since scoring E4
(step 10) the scoreboard (the Fixed and Live rankings apart), the pairs behind the live ranking, a kind's window and
minimum, a reset of one kind and an overall reassessment (``evaluation.scoreboard``); (step 11) the reload of exported
score events (``evaluation.score_export``); (step 12) the loaded benchmark runs and their remove
(``evaluation.benchmark_index``; runs are loaded by its command); since scoring E5 (step 11) the reviewers, reviewer
tests and reviewer item sets (``evaluation.reviewer_test``). Every route needs an administrator (403 first, then the
``evaluation`` flag: 409 ``feature_disabled``), but for scoring E6's expiry report and dry-run switch (``GET`` / ``PUT
/expiry``), which answer with the flag off too: expiry runs then (Q3), so its stop must be reachable (P4).

No response holds request or reply text, a user's or a project's name, or a conversation id: configuration labels, ids,
numbers and codes only (a job never shows its ``params``). ``expiry_dry_run`` is written by ``PUT /settings`` (absent:
copied) or alone by ``PUT /expiry``.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy.orm import Session

from ..db import get_db
from ..errors import AppError, not_found
from ..evaluation import benchmark_index, expiry, fallback, queue, reviewer_test, score_export, scoreboard
from ..evaluation import settings as eval_settings
from ..evaluation.kinds import KINDS
from ..models import User
from ..security import require_admin
from ..services import feature_flags as features

router = APIRouter(prefix="/admin/evaluation", tags=["evaluation"])

#: Equal to ``models.EVAL_MODES`` (``tests/test_eval_settings.py`` pins it).
Mode = Literal["with_evaluations", "primary_and_fallback"]
#: Equal to ``models.EVAL_JOB_STATUSES`` and ``models.EVAL_JOB_KINDS`` (``tests/test_eval_queue_api.py`` pins them).
JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "not_run"]
JobKind = Literal["redo", "review", "fixed_case", "reviewer_test"]
#: Equal to ``models.EXECUTION_POLICIES`` (``tests/test_eval_scoreboard_api.py`` pins it).
Policy = Literal["standard", "turbo"]
#: Equal to ``models.PACKET_MODES`` (``tests/test_eval_review_api.py`` pins it).
PacketMode = Literal["image", "text"]
#: A price is stored as an Integer column (fen per million tokens).
MAX_PRICE = 2_000_000_000


def evaluation_admin(user: User = Depends(require_admin)) -> User:
    """An administrator (401 / 403 from ``require_admin``), then the flag: 409 ``feature_disabled`` while it is off."""
    features.require_enabled("evaluation")
    return user


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    mode: Mode
    parallel_limit: int = Field(ge=0, le=16)
    reviewers_per_result: int = Field(ge=0, le=3)
    max_wait_redo_s: int = Field(ge=300, le=604800)
    max_wait_review_s: int = Field(ge=300, le=604800)
    detail_days: int = Field(ge=7, le=30)
    # absent: copied from the version it replaces; JSON true / false only (a string or a number is 422: the switch that
    # turns deletion on is never coerced)
    expiry_dry_run: StrictBool | None = None


class ExpiryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    expiry_dry_run: StrictBool


class KindModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config_id: uuid.UUID
    takes_part: bool


class KindModelsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    models: list[KindModelIn] = Field(max_length=200)


class PriceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # the id of the newest price row the caller saw, null when it saw none: always stated, so a blind write cannot happen
    expected_price_id: uuid.UUID | None
    in_fen_per_mtok: int | None = Field(ge=0, le=MAX_PRICE)
    out_fen_per_mtok: int | None = Field(ge=0, le=MAX_PRICE)


class KindWindowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    window_s: int | None = Field(default=None, ge=eval_settings.WINDOW_RANGE[0], le=eval_settings.WINDOW_RANGE[1])
    min_results: int | None = Field(default=None, ge=eval_settings.MIN_RESULTS_RANGE[0],
                                    le=eval_settings.MIN_RESULTS_RANGE[1])

    @model_validator(mode="after")
    def _names_one(self) -> KindWindowIn:
        if self.window_s is None and self.min_results is None:
            raise ValueError("name window_s or min_results")
        return self


def _reason(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 500:
        raise ValueError("a reason is 1 to 500 characters")
    return value


class ResetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(max_length=2000)
    # the id of the newest reset the caller saw, null when it saw none: always stated, so a blind reset cannot happen
    expected_reset_id: uuid.UUID | None

    @field_validator("reason")
    @classmethod
    def _trim(cls, value: str) -> str:
        return _reason(value)


class ReviewerTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=40)
    config_id: uuid.UUID
    packet_mode: PacketMode

    @field_validator("kind")
    @classmethod
    def _known(cls, value: str) -> str:
        if value not in KINDS:
            raise ValueError("an evaluation kind")
        return value


class ReassessmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(max_length=2000)
    client_request_id: uuid.UUID

    @field_validator("reason")
    @classmethod
    def _trim(cls, value: str) -> str:
        return _reason(value)


def _settings_body(db: Session) -> dict:
    view = eval_settings.current(db)
    # worker: the newest dedicated worker seen within 60 s (the one the fallback gate sees), null when none is
    seen = fallback.seen_worker(db)
    worker = None if seen is None else {"threads": seen["threads"], "cad_slots": seen["cad_slots"], "seen_s": seen["seen_s"]}
    return {**eval_settings.settings_out(db, view), "worker": worker}


@router.get("/settings")
def get_settings_view(user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    return _settings_body(db)


@router.put("/settings")
def put_settings(body: SettingsIn, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    eval_settings.write(db, user, expected_version=body.expected_version, mode=body.mode, parallel_limit=body.parallel_limit,
                        reviewers_per_result=body.reviewers_per_result, max_wait_redo_s=body.max_wait_redo_s,
                        max_wait_review_s=body.max_wait_review_s, detail_days=body.detail_days,
                        expiry_dry_run=body.expiry_dry_run)
    out = _settings_body(db)
    db.commit()
    return out


# Expiry (scoring E6, P4): an administrator, flag on or off (no ``evaluation_admin``): the one evaluation surface that works
# with the flag off, since the expiry sweeps run then.
@router.get("/expiry")
def get_expiry(user: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    return expiry.report(db)


@router.put("/expiry")
def put_expiry(body: ExpiryIn, user: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    eval_settings.write_dry_run(db, user, expected_version=body.expected_version, expiry_dry_run=body.expiry_dry_run)
    out = expiry.report(db)
    db.commit()
    return out


@router.get("/kinds")
def get_kinds(user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> list[dict]:
    return eval_settings.kinds_out(db)


@router.put("/kinds/{kind}/models")
def put_kind_models(kind: str, body: KindModelsIn, user: User = Depends(evaluation_admin),
                    db: Session = Depends(get_db)) -> dict:
    out = eval_settings.write_kind_models(db, user, kind, expected_version=body.expected_version,
                                          models=[m.model_dump() for m in body.models])
    db.commit()
    return out


@router.patch("/kinds/{kind}")
def patch_kind(kind: str, body: KindWindowIn, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """The kind's scoreboard window (1 hour to 30 days) and / or minimum (1-1000); 409 ``version_conflict`` for a stale
    ``expected_version``. Answers the kind as ``GET /kinds`` lists it."""
    out = eval_settings.write_kind_window(db, user, kind, expected_version=body.expected_version, window_s=body.window_s,
                                          min_results=body.min_results)
    db.commit()
    return out


@router.get("/scoreboard")
def get_scoreboard(kind: str = "part_model", policy: Policy = "turbo", user: User = Depends(evaluation_admin),
                   db: Session = Depends(get_db)) -> dict:
    """One kind under one policy: ``fixed`` and ``live`` apart (no combined field), the period, the reset, per-model live
    figures and the history by epoch. 404 for an unknown kind."""
    return scoreboard.board(db, kind, policy)


@router.get("/scoreboard/{kind}/pairs")
def get_scoreboard_pairs(kind: str, a: str = Query(max_length=80), b: str = Query(max_length=80),
                         policy: Policy = "turbo",
                         limit: int = Query(scoreboard.PAIRS_PAGE, ge=1, le=scoreboard.PAIRS_PAGE_MAX),
                         user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """The period's subjects where the live identities ``a`` and ``b`` (``<config id>@<version>``) both have a result."""
    return scoreboard.pairs(db, kind, policy, a, b, limit=limit)


@router.post("/kinds/{kind}/reset", status_code=201)
def post_reset(kind: str, body: ResetIn, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """One ``reset`` event for the kind (both policies); 409 ``version_conflict`` when another reset is newer than
    ``expected_reset_id``. Earlier results stay visible by epoch; nothing is deleted."""
    out = scoreboard.reset_kind(db, user, kind, reason=body.reason, expected_reset_id=body.expected_reset_id)
    db.commit()
    return out


@router.post("/reassessments", status_code=201)
def post_reassessment(body: ReassessmentIn, response: Response, user: User = Depends(evaluation_admin),
                      db: Session = Depends(get_db)) -> dict:
    """One reset per kind under one ``reassessment_id`` and the benchmark commands to run; nothing is queued. 201 new,
    200 for a repeat of the same ``client_request_id`` (nothing written)."""
    out, created = scoreboard.reassess(db, user, reason=body.reason, client_request_id=body.client_request_id)
    db.commit()
    response.status_code = 201 if created else 200
    return out


@router.post("/scores/reload")
def post_scores_reload(user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """Load the exported score events back from ``eval-scores/`` (after a database reset); counts only. Repeats are
    dropped by idempotency key, so a second reload adds nothing; 409 ``export_running`` while an export holds the lock."""
    out = score_export.reload_scores(db, user)
    db.commit()
    return out


@router.get("/runs")
def get_runs(kind: str | None = Query(None, max_length=40), policy: Policy | None = None, removed: bool = False,
             limit: int = Query(benchmark_index.RUNS_PAGE, ge=1, le=benchmark_index.RUNS_PAGE_MAX),
             offset: int = Query(0, ge=0), user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """Loaded benchmark runs, newest finished first (``removed`` adds the removed ones): identity, case sets, figures,
    whether the run may rank and why not. 404 for an unknown kind."""
    if kind is not None:
        scoreboard._check_kind(kind)
    return benchmark_index.runs_out(db, kind=kind, policy=policy, removed=removed, limit=limit, offset=offset)


@router.post("/runs/{run_id}/remove")
def remove_run(run_id: uuid.UUID, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """The run leaves the Fixed ranking and the list (its files stay; loading them again adds nothing). 404 unknown, 409
    ``run_removed`` when it already was; one audit row."""
    out = benchmark_index.remove(db, user, run_id)
    db.commit()
    return {"run": out}


@router.get("/reviewers")
def get_reviewers(kind: str = Query("part_model", max_length=40), user: User = Depends(evaluation_admin),
                  db: Session = Depends(get_db)) -> dict:
    """The kind's current item set and its reviewer identities: status (``untested``, ``running``, ``passed``,
    ``failed``, ``incomplete``), the test that decides it and the reviews written / counted. 404 for an unknown kind."""
    return reviewer_test.reviewers_out(db, kind)


@router.get("/reviewer-tests")
def get_reviewer_tests(kind: str | None = Query(None, max_length=40), config_id: uuid.UUID | None = None,
                       limit: int = Query(reviewer_test.TESTS_PAGE, ge=1, le=reviewer_test.TESTS_PAGE_MAX),
                       offset: int = Query(0, ge=0), user: User = Depends(evaluation_admin),
                       db: Session = Depends(get_db)) -> dict:
    """Reviewer tests, newest first: ``{items, total}``. 404 for an unknown kind."""
    return reviewer_test.tests_out(db, kind=kind, config_id=config_id, limit=limit, offset=offset)


@router.get("/reviewer-tests/{test_id}")
def get_reviewer_test(test_id: uuid.UUID, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """The test and per item the team's item (key, class, expected, what) and the reviewer's answer; never a packet."""
    return reviewer_test.detail(db, test_id)


@router.post("/reviewer-tests", status_code=201)
def post_reviewer_test(body: ReviewerTestIn, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """A manual test of the configuration's current identity (it spends: one call per item). 404 unknown configuration;
    409 ``no_item_set`` / ``item_set_unavailable`` / ``test_running``; 422 ``model_not_usable``; one audit row."""
    out = reviewer_test.start_manual(db, user, kind=body.kind, config_id=body.config_id, packet_mode=body.packet_mode)
    db.commit()
    return {"test": out}


@router.post("/reviewer-tests/{test_id}/cancel")
def cancel_reviewer_test(test_id: uuid.UUID, user: User = Depends(evaluation_admin),
                         db: Session = Depends(get_db)) -> dict:
    """The test closes ``cancelled`` with its judged items' numbers; its queued item jobs end and running ones are asked
    to stop. 404 unknown, 409 ``test_finished`` (nothing written); audit rows."""
    out = reviewer_test.cancel(db, user, test_id)
    db.commit()
    return {"test": out}


@router.get("/reviewer-items")
def get_reviewer_items(kind: str | None = Query(None, max_length=40), user: User = Depends(evaluation_admin),
                       db: Session = Depends(get_db)) -> dict:
    """The loaded reviewer item sets with their counts (no packet or truth content). 404 for an unknown kind."""
    return reviewer_test.item_sets_out(db, kind=kind)


@router.get("/prices")
def get_prices(user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> list[dict]:
    return eval_settings.prices_out(db)


@router.put("/prices/{config_id}")
def put_price(config_id: uuid.UUID, body: PriceIn, user: User = Depends(evaluation_admin),
              db: Session = Depends(get_db)) -> dict:
    out = eval_settings.write_price(db, user, config_id, expected_price_id=body.expected_price_id,
                                    in_fen_per_mtok=body.in_fen_per_mtok, out_fen_per_mtok=body.out_fen_per_mtok)
    db.commit()
    return out


@router.get("/queue")
def get_queue(user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """The queue view plus ``worker_fresh_s``: the presence rows seen within it are running processes (the fallback gate's
    window, :data:`fallback.WORKER_FRESH_S`); the page shows the older ones as stopped instead of repeating the number."""
    return {**queue.queue_out(db), "worker_fresh_s": fallback.WORKER_FRESH_S}


@router.get("/jobs")
def get_jobs(status: JobStatus | None = None, kind: JobKind | None = None,
             limit: int = Query(queue.JOBS_PAGE, ge=1, le=queue.JOBS_PAGE_MAX), offset: int = Query(0, ge=0),
             user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    return queue.jobs_out(db, status=status, kind=kind, limit=limit, offset=offset)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: uuid.UUID, user: User = Depends(evaluation_admin), db: Session = Depends(get_db)) -> dict:
    """A queued job ends ``cancelled`` now; a running one is asked to stop (``cancel_requested``; its monitor ends it within
    one tick and its later write-back writes nothing), or ends ``cancelled`` now when its lease has passed (scoring E6). One
    audit row per accepted cancel. 404 for an unknown job, 409 ``job_finished`` for a job that already ended (nothing is
    written)."""
    cancelled, requested = queue.cancel_jobs(db, user, job_ids=[job_id])
    if not (cancelled or requested):
        db.rollback()  # nothing was cancelled: the audit row goes too
        job = queue.job_view(db, job_id)
        if job is None:
            raise not_found("evaluation job")
        raise AppError(409, "job_finished", "the job has already ended", {"status": job["status"]})
    out = queue.job_view(db, job_id)
    db.commit()
    return {"job": out}
