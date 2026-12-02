"""Evaluation queue (scoring slice E2, task 11-18-scoring-settings-queue-worker, design §3.2).

Two tables: ``eval_jobs`` (the hand-written PostgreSQL queue of evaluation jobs: redo, review, fixed case, reviewer test;
claimed with ``FOR UPDATE SKIP LOCKED`` under one advisory try-lock, fenced on ``lease_token``) and ``eval_workers`` (the
presence rows of the dedicated worker and the API's fallback threads). Plus the foreign key E1 left out on
``ai_calls.eval_job_id`` (``ON DELETE SET NULL``: every existing value is null, so validation is instant) and a partial
index on ``ai_operations (updated_at)`` for the fallback gate's "user work" check.

``enqueued_at`` defaults to ``clock_timestamp()`` (the statement's time, not the transaction's: jobs enqueued in one
transaction do not tie) and ``seq`` is an identity column, the claim's tiebreak after ``enqueued_at``. The job links
``subject_id``, ``result_id``, ``run_id``, ``case_id`` are plain UUIDs: their tables do not exist yet (a later slice adds
the foreign keys with them).

Value lists are copied as literals and never imported from ``app.models``; indexes and constraints are built here, not
``CONCURRENTLY`` (the online database may be reset; owner decision 2026-11-18). Additive: an older image never touches the
tables, the key or the index. The downgrade is for development and drops everything this revision added.

Revision ID: a1c0ffee0051
Revises: a1c0ffee0050
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0051"
down_revision = "a1c0ffee0050"
branch_labels = None
depends_on = None

_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
          "design_planning", "spec_extraction", "other")
_JOB_KINDS = ("redo", "review", "fixed_case", "reviewer_test")
_JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled", "not_run")
_NOT_RUN_REASONS = ("max_wait", "yielded", "settings_off", "model_removed", "model_unavailable", "uncommitted_base",
                    "test_jobs_disabled")
_WORKER_ROLES = ("dedicated", "fallback")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _now():
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "eval_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(14), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("priority", sa.SmallInteger(), nullable=False),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column("task_kind", sa.String(20)),
        sa.Column("model_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("model_snapshot", postgresql.JSONB()),
        sa.Column("reviewer_prompt_version", sa.String(40)),
        # links to tables a later slice creates (it adds their foreign keys)
        sa.Column("subject_id", sa.Uuid()),
        sa.Column("result_id", sa.Uuid()),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("case_id", sa.Uuid()),
        sa.Column("params", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("summary", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("enqueued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False, server_default="2"),
        sa.Column("yields", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("worker_id", sa.String(80)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("not_run_reason", sa.String(24)),
        sa.Column("error", postgresql.JSONB()),  # {code, class} only, never a message
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("dedupe_key", name="uq_eval_jobs_dedupe_key"),
        sa.CheckConstraint(_in("kind", _JOB_KINDS), name="ck_eval_jobs_kind"),
        sa.CheckConstraint(_in("status", _JOB_STATUSES), name="ck_eval_jobs_status"),
        sa.CheckConstraint("priority BETWEEN 0 AND 99", name="ck_eval_jobs_priority"),
        sa.CheckConstraint(f"task_kind IS NULL OR {_in('task_kind', _KINDS)}", name="ck_eval_jobs_task_kind"),
        sa.CheckConstraint("attempt >= 0", name="ck_eval_jobs_attempt"),
        sa.CheckConstraint("max_attempts BETWEEN 1 AND 5", name="ck_eval_jobs_max_attempts"),
        sa.CheckConstraint("yields >= 0", name="ck_eval_jobs_yields"),
        sa.CheckConstraint(f"not_run_reason IS NULL OR {_in('not_run_reason', _NOT_RUN_REASONS)}",
                           name="ck_eval_jobs_not_run_reason"),
        sa.CheckConstraint("(status = 'running') = (lease_token IS NOT NULL)", name="ck_eval_jobs_lease"),
        sa.CheckConstraint("(status = 'not_run') = (not_run_reason IS NOT NULL)", name="ck_eval_jobs_not_run"),
    )
    op.create_index("ix_eval_jobs_claim", "eval_jobs", ["priority", "enqueued_at", "seq"],
                    postgresql_where=sa.text("status = 'queued'"))
    op.create_index("ix_eval_jobs_running", "eval_jobs", ["lease_until"], postgresql_where=sa.text("status = 'running'"))
    op.create_index("ix_eval_jobs_deadline", "eval_jobs", ["deadline_at"], postgresql_where=sa.text("status = 'queued'"))
    op.create_index("ix_eval_jobs_model_kind", "eval_jobs", ["model_config_id", "task_kind"],
                    postgresql_where=sa.text("status = 'queued'"))
    op.create_index("ix_eval_jobs_subject", "eval_jobs", ["subject_id"], postgresql_where=sa.text("subject_id IS NOT NULL"))
    op.create_index("ix_eval_jobs_run", "eval_jobs", ["run_id"], postgresql_where=sa.text("run_id IS NOT NULL"))
    op.create_index("ix_eval_jobs_status_updated", "eval_jobs", ["status", "updated_at"])

    op.create_table(
        "eval_workers",
        sa.Column("worker_id", sa.String(80), primary_key=True),  # <host>-<token>:<pid>:<role> (executors.worker_id_for)
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code_version", sa.String(80)),
        sa.Column("threads", sa.SmallInteger(), nullable=False),
        sa.Column("cad_slots", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(_in("role", _WORKER_ROLES), name="ck_eval_workers_role"),
    )
    op.create_index("ix_eval_workers_role_seen", "eval_workers", ["role", "seen_at"])

    op.create_foreign_key("fk_ai_calls_eval_job", "ai_calls", "eval_jobs", ["eval_job_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_ai_operations_active_updated", "ai_operations", ["updated_at"],
                    postgresql_where=sa.text("status IN ('pending', 'running')"))


def downgrade() -> None:
    op.drop_index("ix_ai_operations_active_updated", table_name="ai_operations")
    op.drop_constraint("fk_ai_calls_eval_job", "ai_calls", type_="foreignkey")
    op.drop_table("eval_workers")
    op.drop_table("eval_jobs")
