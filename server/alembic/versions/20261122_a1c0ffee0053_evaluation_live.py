"""Live evaluation (scoring E4, task 11-18-scoring-live-redo-and-marks, design §3).

Six tables:

* ``eval_subjects``: one live request taken for evaluation (a part job, or a root turn of the main agent); unique
  ``capture_key``. The request links (``root_op_id``, ``source_op_id``, ``node_run_id``, ``base_revision_id``,
  ``context_build_id``) are **plain UUIDs**: a foreign-key insert takes ``KEY SHARE`` on the parent and would wait behind
  the ``FOR UPDATE`` locks a running request holds on its operation and node run rows, on the user's path. ``project_id``
  and ``requester_user_id`` are keys ``ON DELETE SET NULL`` (projects are locked ``FOR SHARE``, users rarely).
* ``eval_results``: the served result and the extra results of a subject, never updated; unique ``job_id``, partial
  unique ``(subject_id) WHERE origin = 'served'``.
* ``eval_details``: inputs, check reports, review texts, mark comments, packets (the only rows E6 deletes).
* ``score_events``: append-only; ``occurred_at`` defaults to ``clock_timestamp()``; unique ``idempotency_key``; a
  ``reset`` names no result (``ck_score_events_reset``); ``result_key`` / ``subject_key`` are plain copies, so grouping
  survives a deleted result and a reload. ``wall_ms`` rides on ``outcome`` events (design §3 did not list it: the live
  figures' median time must come back with a reload from ``eval-scores/``, which restores events only).
* ``eval_exports``: one row per pass of the hourly score export.
* ``eval_runs``: the index of benchmark runs loaded from their files (Part C).

Plus the keys E2 left out on ``eval_jobs.subject_id`` / ``result_id`` (``ON DELETE SET NULL``; ``run_id`` and ``case_id``
stay plain: fixed runs are files) and ``ck_eval_jobs_not_run_reason`` rebuilt with ``inputs_unavailable`` and
``over_budget``.

Value lists are copied as literals and never imported from ``app.models`` (``tests/test_eval_live_migration.py`` pins
them); constraints and indexes are built here, not ``CONCURRENTLY`` (owner decision 2026-11-18). Additive: an older image
never touches the tables, and its job writes stay inside the longer CHECK. The downgrade is for development: it deletes
the jobs that hold one of the two new reasons (the shorter CHECK could not be rebuilt over them), clears the jobs'
subject and result links (they would name dropped rows), drops the two keys and every table this revision added, rows
included.

Revision ID: a1c0ffee0053
Revises: a1c0ffee0052
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0053"
down_revision = "a1c0ffee0052"
branch_labels = None
depends_on = None

_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
          "design_planning", "spec_extraction", "other")
_REQUEST_KINDS = ("task_draft", "model_create", "model_modify", "drawing_intake", "ask", "drawing_generate",
                  "drawing_reconstruct", "workflow_edit", "assembly_create", "assembly_modify", "workflow_create",
                  "spec_extract", "drafting_create", "drafting_modify",
                  "main_agent_turn", "workflow_run", "spec_version", "recognition_run", "drafting_document",
                  "collaboration_execution", "collaboration_planning", "prompt_enhancement")
_POLICIES = ("standard", "turbo")
_MODES = ("with_evaluations", "primary_and_fallback")
_CAPTURE_NOTES = ("design_bound", "inputs_too_large", "uncommitted_base")
_ORIGINS = ("served", "extra")
_RESULT_STATUSES = ("succeeded", "failed", "asked")
_CLASSES = ("ok", "model_failure", "provider_failure", "system_failure", "stopped_by_user", "budget_stop",
            "needs_clarification", "not_run")
_CHECK_STATUSES = ("passed", "passed_limited", "failed", "unknown", "not_applicable", "skipped_turbo")
_DETAIL_KINDS = ("inputs", "check_report", "review_text", "mark_comment", "packet")
_EVENT_TYPES = ("outcome", "check", "mark", "review", "reset")
_MARK_VALUES = ("acceptable", "not_acceptable", "cannot_tell", "skipped")
_VERDICTS = ("pass", "fail", "unknown", "invalid")
_EXPORT_KINDS = ("scores",)
_ARMS = ("plain", "A", "A_plus", "B", "C")
_PURPOSES = ("baseline", "manual", "imported")
_RUN_STATUSES = ("completed", "stopped_cap")
#: ck_eval_jobs_not_run_reason before (a1c0ffee0051) and after this revision
_OLD_NOT_RUN_REASONS = ("max_wait", "yielded", "settings_off", "model_removed", "model_unavailable", "uncommitted_base",
                        "test_jobs_disabled")
_NOT_RUN_REASONS = ("max_wait", "yielded", "settings_off", "model_removed", "model_unavailable", "uncommitted_base",
                    "test_jobs_disabled", "inputs_unavailable", "over_budget")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _maybe(column: str, values) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _actor(prefix: str) -> str:
    return (f"({prefix}_kind IS NULL AND {prefix}_user_id IS NULL AND {prefix}_agent_id IS NULL) "
            f"OR ({prefix}_kind = 'human' AND {prefix}_agent_id IS NULL) OR ({prefix}_kind = 'agent' AND {prefix}_user_id IS NULL)")


def _actor_columns(prefix: str) -> list[sa.Column]:
    return [
        sa.Column(f"{prefix}_kind", sa.String(10)),
        sa.Column(f"{prefix}_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(f"{prefix}_agent_id", sa.Uuid(), sa.ForeignKey("agent_profiles.id", ondelete="SET NULL")),
    ]


def _now():
    return sa.text("now()")


_COUNTS = ("(tokens_in IS NULL OR tokens_in >= 0) AND (tokens_out IS NULL OR tokens_out >= 0) "
           "AND (wall_ms IS NULL OR wall_ms >= 0)")
_RESET_TIE = (
    "CASE WHEN event_type = 'reset' THEN result_key IS NULL AND subject_key IS NULL AND result_id IS NULL "
    "AND origin IS NULL AND result_produced_at IS NULL AND reason IS NOT NULL "
    "ELSE result_key IS NOT NULL AND subject_key IS NOT NULL AND origin IS NOT NULL AND execution_policy IS NOT NULL "
    "AND result_produced_at IS NOT NULL AND reason IS NULL AND reassessment_id IS NULL END")


def upgrade() -> None:
    op.create_table(
        "eval_subjects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("task_kind", sa.String(20), nullable=False),
        sa.Column("request_kind", sa.String(40), nullable=False),
        sa.Column("execution_policy", sa.String(10), nullable=False),
        sa.Column("capture_key", sa.String(160), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL")),
        sa.Column("requester_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        # plain UUIDs: no foreign key on a request's rows (see the module docstring)
        sa.Column("root_op_id", sa.Uuid(), nullable=False),
        sa.Column("source_op_id", sa.Uuid(), nullable=False),
        sa.Column("node_run_id", sa.Uuid()),
        sa.Column("base_revision_id", sa.Uuid()),
        sa.Column("context_build_id", sa.Uuid()),
        sa.Column("source_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(24), nullable=False),
        sa.Column("capture_note", sa.String(20)),
        sa.Column("base_step_sha", sa.String(64)),
        sa.Column("compare_order_seed", sa.Integer(), nullable=False),
        sa.Column("details_expire_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details_deleted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("capture_key", name="uq_eval_subjects_capture_key"),
        sa.CheckConstraint(_in("task_kind", _KINDS), name="ck_eval_subjects_task_kind"),
        sa.CheckConstraint(_in("request_kind", _REQUEST_KINDS), name="ck_eval_subjects_request_kind"),
        sa.CheckConstraint(_in("execution_policy", _POLICIES), name="ck_eval_subjects_policy"),
        sa.CheckConstraint(_in("mode", _MODES), name="ck_eval_subjects_mode"),
        sa.CheckConstraint(_maybe("capture_note", _CAPTURE_NOTES), name="ck_eval_subjects_capture_note"),
        sa.CheckConstraint("source_generation > 0", name="ck_eval_subjects_generation"),
        sa.CheckConstraint("settings_version > 0", name="ck_eval_subjects_settings_version"),
    )
    op.create_index("ix_eval_subjects_requester_created", "eval_subjects", ["requester_user_id", "created_at"])
    op.create_index("ix_eval_subjects_root_op", "eval_subjects", ["root_op_id"])
    op.create_index("ix_eval_subjects_source", "eval_subjects", ["source_op_id", "source_generation"])
    op.create_index("ix_eval_subjects_details_expire", "eval_subjects", ["details_expire_at"],
                    postgresql_where=sa.text("details_deleted_at IS NULL"))

    op.create_table(
        "eval_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("subject_id", sa.Uuid(), sa.ForeignKey("eval_subjects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("origin", sa.String(10), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("eval_jobs.id", ondelete="SET NULL")),
        sa.Column("model_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("config_version", sa.Integer()),
        sa.Column("provider", sa.String(30)),
        sa.Column("model_id", sa.String(120)),
        sa.Column("model_id_reported", sa.String(120)),
        sa.Column("prompt_versions", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("outcome_class", sa.String(20), nullable=False),
        sa.Column("check_status", sa.String(20), nullable=False, server_default="not_applicable"),
        sa.Column("check_numbers", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("content_digest", sa.String(64)),
        sa.Column("artifact_keys", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("tokens_unknown", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("wall_ms", sa.Integer()),
        sa.Column("produced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("job_id", name="uq_eval_results_job_id"),
        sa.CheckConstraint(_in("origin", _ORIGINS), name="ck_eval_results_origin"),
        sa.CheckConstraint("origin <> 'served' OR job_id IS NULL", name="ck_eval_results_served_job"),
        sa.CheckConstraint(_in("status", _RESULT_STATUSES), name="ck_eval_results_status"),
        sa.CheckConstraint(_in("outcome_class", _CLASSES), name="ck_eval_results_outcome_class"),
        sa.CheckConstraint(_in("check_status", _CHECK_STATUSES), name="ck_eval_results_check_status"),
        sa.CheckConstraint(f"calls >= 0 AND {_COUNTS}", name="ck_eval_results_counts"),
    )
    op.create_index("ix_eval_results_subject", "eval_results", ["subject_id"])
    op.create_index("uq_eval_results_served", "eval_results", ["subject_id"], unique=True,
                    postgresql_where=sa.text("origin = 'served'"))

    op.create_table(
        "eval_details",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("subject_id", sa.Uuid(), sa.ForeignKey("eval_subjects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("result_id", sa.Uuid(), sa.ForeignKey("eval_results.id", ondelete="CASCADE")),
        sa.Column("kind", sa.String(14), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.CheckConstraint(_in("kind", _DETAIL_KINDS), name="ck_eval_details_kind"),
    )
    op.create_index("ix_eval_details_subject_kind", "eval_details", ["subject_id", "kind"])

    op.create_table(
        "score_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_type", sa.String(10), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.Column("result_id", sa.Uuid(), sa.ForeignKey("eval_results.id", ondelete="SET NULL")),
        sa.Column("result_key", sa.Uuid()),
        sa.Column("subject_key", sa.Uuid()),
        sa.Column("origin", sa.String(10)),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("execution_policy", sa.String(10)),
        sa.Column("result_produced_at", sa.DateTime(timezone=True)),
        sa.Column("model_config_id", sa.Uuid()),  # a plain copy: survives the configuration's removal
        sa.Column("config_version", sa.Integer()),
        sa.Column("provider", sa.String(30)),
        sa.Column("model_id_reported", sa.String(120)),
        sa.Column("status", sa.String(10)),
        sa.Column("outcome_class", sa.String(20)),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("wall_ms", sa.Integer()),
        sa.Column("check_status", sa.String(20)),
        sa.Column("check_scope", postgresql.JSONB()),
        sa.Column("mark_value", sa.String(16)),
        sa.Column("supersedes_id", sa.Uuid(), sa.ForeignKey("score_events.id", ondelete="SET NULL")),
        *_actor_columns("author"),
        sa.Column("verdict", sa.String(10)),
        sa.Column("reviewer_config_id", sa.Uuid()),
        sa.Column("reviewer_config_version", sa.Integer()),
        sa.Column("reviewer_prompt_version", sa.String(40)),
        sa.Column("reassessment_id", sa.Uuid()),
        sa.Column("reason", sa.String(500)),
        sa.UniqueConstraint("idempotency_key", name="uq_score_events_idempotency_key"),
        sa.CheckConstraint(_in("event_type", _EVENT_TYPES), name="ck_score_events_event_type"),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_score_events_kind"),
        sa.CheckConstraint(_maybe("origin", _ORIGINS), name="ck_score_events_origin"),
        sa.CheckConstraint(_maybe("execution_policy", _POLICIES), name="ck_score_events_policy"),
        sa.CheckConstraint(_maybe("status", _RESULT_STATUSES), name="ck_score_events_status"),
        sa.CheckConstraint(_maybe("outcome_class", _CLASSES), name="ck_score_events_outcome_class"),
        sa.CheckConstraint(_maybe("check_status", _CHECK_STATUSES), name="ck_score_events_check_status"),
        sa.CheckConstraint(_maybe("mark_value", _MARK_VALUES), name="ck_score_events_mark_value"),
        sa.CheckConstraint(_maybe("verdict", _VERDICTS), name="ck_score_events_verdict"),
        sa.CheckConstraint(_RESET_TIE, name="ck_score_events_reset"),
        sa.CheckConstraint("event_type <> 'outcome' OR (status IS NOT NULL AND outcome_class IS NOT NULL)",
                           name="ck_score_events_outcome"),
        sa.CheckConstraint("event_type <> 'check' OR check_status IS NOT NULL", name="ck_score_events_check"),
        sa.CheckConstraint("(event_type = 'mark') = (mark_value IS NOT NULL) AND (supersedes_id IS NULL OR event_type = 'mark')",
                           name="ck_score_events_mark"),
        sa.CheckConstraint("verdict IS NULL OR event_type = 'review'", name="ck_score_events_review"),
        sa.CheckConstraint("reason IS NULL OR char_length(reason) BETWEEN 1 AND 500", name="ck_score_events_reason"),
        sa.CheckConstraint(_COUNTS, name="ck_score_events_counts"),
        sa.CheckConstraint(_actor("author"), name="ck_score_events_author"),
    )
    op.create_index("ix_score_events_kind_produced", "score_events", ["kind", "result_produced_at"])
    op.create_index("ix_score_events_result_key", "score_events", ["result_key", "event_type", "occurred_at"])
    op.create_index("ix_score_events_occurred", "score_events", ["occurred_at"])
    op.create_index("ix_score_events_result", "score_events", ["result_id"])

    op.create_table(
        "eval_exports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("last_occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("events", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("key", name="uq_eval_exports_key"),
        sa.CheckConstraint(_in("kind", _EXPORT_KINDS), name="ck_eval_exports_kind"),
        sa.CheckConstraint("events >= 0", name="ck_eval_exports_events"),
    )

    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),  # the run id of run.json
        sa.Column("batch_id", sa.Uuid()),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("execution_policy", sa.String(10), nullable=False),
        sa.Column("arm", sa.String(10), nullable=False),
        sa.Column("purpose", sa.String(12), nullable=False),
        sa.Column("variant", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("recorded_config_id", sa.Uuid()),
        sa.Column("model_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("config_version", sa.Integer()),
        sa.Column("provider", sa.String(30)),
        sa.Column("model_id", sa.String(120)),
        sa.Column("label", sa.String(120)),
        sa.Column("k", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("simulated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("code_version", sa.String(80)),
        sa.Column("code_tree_sha256", sa.String(64)),
        sa.Column("case_sets", postgresql.JSONB(), nullable=False),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        *_actor_columns("loader"),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_runs_kind"),
        sa.CheckConstraint(_in("execution_policy", _POLICIES), name="ck_eval_runs_policy"),
        sa.CheckConstraint(_in("arm", _ARMS), name="ck_eval_runs_arm"),
        sa.CheckConstraint(_in("purpose", _PURPOSES), name="ck_eval_runs_purpose"),
        sa.CheckConstraint(_in("status", _RUN_STATUSES), name="ck_eval_runs_status"),
        sa.CheckConstraint("k >= 0", name="ck_eval_runs_k"),
        sa.CheckConstraint(_actor("loader"), name="ck_eval_runs_loader"),
    )

    # E2 left the job links plain until their tables existed; no product code wrote them before this revision.
    op.create_foreign_key("fk_eval_jobs_subject", "eval_jobs", "eval_subjects", ["subject_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_eval_jobs_result", "eval_jobs", "eval_results", ["result_id"], ["id"], ondelete="SET NULL")
    op.drop_constraint("ck_eval_jobs_not_run_reason", "eval_jobs", type_="check")
    op.create_check_constraint("ck_eval_jobs_not_run_reason", "eval_jobs", _maybe("not_run_reason", _NOT_RUN_REASONS))


def downgrade() -> None:
    reasons = tuple(r for r in _NOT_RUN_REASONS if r not in _OLD_NOT_RUN_REASONS)
    op.execute(f"DELETE FROM eval_jobs WHERE {_in('not_run_reason', reasons)}")  # development only (module docstring)
    # the links would name dropped rows, and a later upgrade could not rebuild the keys over them
    op.execute("UPDATE eval_jobs SET subject_id = NULL, result_id = NULL WHERE subject_id IS NOT NULL OR result_id IS NOT NULL")
    op.drop_constraint("ck_eval_jobs_not_run_reason", "eval_jobs", type_="check")
    op.create_check_constraint("ck_eval_jobs_not_run_reason", "eval_jobs", _maybe("not_run_reason", _OLD_NOT_RUN_REASONS))
    op.drop_constraint("fk_eval_jobs_result", "eval_jobs", type_="foreignkey")
    op.drop_constraint("fk_eval_jobs_subject", "eval_jobs", type_="foreignkey")
    op.drop_table("eval_runs")
    op.drop_table("eval_exports")
    op.drop_table("score_events")
    op.drop_table("eval_details")
    op.drop_table("eval_results")
    op.drop_table("eval_subjects")
