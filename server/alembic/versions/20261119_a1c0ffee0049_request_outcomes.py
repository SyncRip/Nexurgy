"""AI request outcomes (scoring slice E1, task 11-18-scoring-call-identity-and-outcomes, design §3.2).

``ai_request_outcomes`` holds one row per request end, keyed by the request's own record (table, id, generation) and
never updated afterwards; ``ai_outcome_events`` is append-only and records what happened to the result later (undo,
retry, approval, ...). Both are written by ``services/outcomes.py`` inside a savepoint, never by a request's own code.

The requester and event-actor CHECKs allow both ids null (a deleted person is removed from a score by ``ON DELETE SET
NULL`` while the kind stays); this differs from the one-of rule of ``_actor_check`` on purpose (design §12 R5).
``served_rank``, ``served_mixed``, ``takeovers`` and ``eval_settings_version`` are room for model routing and the
evaluation settings and keep their routing-neutral defaults in E1. Indexes and constraints are built here (the online
database may be reset; owner decision 2026-11-18). Value lists are copied as literals and never imported from
``app.models``.

Additive: an older image never touches the tables. The downgrade is for development and drops both tables.

Revision ID: a1c0ffee0049
Revises: a1c0ffee0048
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0049"
down_revision = "a1c0ffee0048"
branch_labels = None
depends_on = None

_SLOTS = ("assistant", "modeling", "intake", "planning")
_POLICIES = ("standard", "turbo")
_ACTORS = ("human", "agent")
_ROLES = ("main_agent", "ask", "part_modeling", "drawing_modeling", "race_decision", "drawing_capability_review",
          "drawing_source_plan", "drawing_source_patch", "drawing_source_review", "assembly_placement",
          "assembly_placement_review", "assembly_edit", "drafting", "drafting_edit", "drawing_config", "drawing_intake",
          "drawing_recognition", "design_planner", "engineering_design", "spec_extract", "spec_skeleton",
          "spec_resolve", "spec_answer", "spec_structure_review", "spec_alias", "workflow_edit", "material_reader",
          "collab_planner", "collab_executor", "collab_reviewer", "prompt_enhancer", "task_draft", "peer_reviewer")
_KINDS = ("task_draft", "model_create", "model_modify", "drawing_intake", "ask", "drawing_generate",
          "drawing_reconstruct", "workflow_edit", "assembly_create", "assembly_modify", "workflow_create",
          "spec_extract", "drafting_create", "drafting_modify",
          "main_agent_turn", "workflow_run", "spec_version", "recognition_run", "drafting_document",
          "collaboration_execution", "collaboration_planning", "prompt_enhancement")
_SOURCES = ("ai_operations", "workflow_runs", "engineering_spec_versions", "drawing_recognition_runs",
            "drawing_document_versions", "agent_executions", "ai_enhancements", "ai_calls")
_STATUSES = ("succeeded", "failed", "cancelled", "partial", "needs_input", "interrupted")
_CLASSES = ("ok", "model_failure", "provider_failure", "system_failure", "stopped_by_user", "budget_stop",
            "needs_clarification", "not_run")
_CHECK_STATUSES = ("passed", "passed_limited", "failed", "unknown", "not_applicable", "skipped_turbo")
_RANKS = ("first", "fallback", "final")
_EVENT_KINDS = ("undo", "retry", "applied", "rejected", "accepted", "confirmed", "corrected", "restored")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _actor(prefix: str) -> str:
    return (f"({prefix}_kind IS NULL AND {prefix}_user_id IS NULL AND {prefix}_agent_id IS NULL) "
            f"OR ({prefix}_kind = 'human' AND {prefix}_agent_id IS NULL) OR ({prefix}_kind = 'agent' AND {prefix}_user_id IS NULL)")


def _now():
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "ai_request_outcomes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_kind", sa.String(40), nullable=False),
        sa.Column("source_table", sa.String(40), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("source_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("root_request_id", sa.Uuid(), nullable=False),
        sa.Column("root_op_id", sa.Uuid(), sa.ForeignKey("ai_operations.id", ondelete="SET NULL")),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL")),
        sa.Column("requester_kind", sa.String(10)),
        sa.Column("requester_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("requester_agent_id", sa.Uuid(), sa.ForeignKey("agent_profiles.id", ondelete="SET NULL")),
        sa.Column("execution_policy", sa.String(10)),
        sa.Column("primary_role", sa.String(40)),
        sa.Column("primary_slot", sa.String(12)),
        sa.Column("primary_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("primary_config_version", sa.Integer()),
        sa.Column("served_rank", sa.String(10), nullable=False, server_default="first"),
        sa.Column("served_mixed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("takeovers", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("eval_settings_version", sa.Integer()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome_class", sa.String(20), nullable=False),
        sa.Column("check_status", sa.String(20), nullable=False, server_default="not_applicable"),
        sa.Column("check_scope", postgresql.JSONB()),
        sa.Column("calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("repairs", sa.Integer()),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("tokens_unknown", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("queue_ms", sa.Integer()),
        sa.Column("simulated", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("summary", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("source_table", "source_id", "source_generation", name="uq_ai_request_outcomes_source"),
        sa.CheckConstraint(_in("request_kind", _KINDS), name="ck_ai_request_outcomes_request_kind"),
        sa.CheckConstraint(_in("source_table", _SOURCES), name="ck_ai_request_outcomes_source_table"),
        sa.CheckConstraint("source_generation > 0", name="ck_ai_request_outcomes_generation"),
        sa.CheckConstraint(f"requester_kind IS NULL OR {_in('requester_kind', _ACTORS)}", name="ck_ai_request_outcomes_requester_kind"),
        sa.CheckConstraint(_actor("requester"), name="ck_ai_request_outcomes_requester"),
        sa.CheckConstraint(f"execution_policy IS NULL OR {_in('execution_policy', _POLICIES)}", name="ck_ai_request_outcomes_policy"),
        sa.CheckConstraint(f"primary_role IS NULL OR {_in('primary_role', _ROLES)}", name="ck_ai_request_outcomes_primary_role"),
        sa.CheckConstraint(f"primary_slot IS NULL OR {_in('primary_slot', _SLOTS)}", name="ck_ai_request_outcomes_primary_slot"),
        sa.CheckConstraint(_in("served_rank", _RANKS), name="ck_ai_request_outcomes_served_rank"),
        sa.CheckConstraint("takeovers >= 0", name="ck_ai_request_outcomes_takeovers"),
        sa.CheckConstraint(_in("status", _STATUSES), name="ck_ai_request_outcomes_status"),
        sa.CheckConstraint(_in("outcome_class", _CLASSES), name="ck_ai_request_outcomes_outcome_class"),
        sa.CheckConstraint(_in("check_status", _CHECK_STATUSES), name="ck_ai_request_outcomes_check_status"),
    )
    op.create_index("ix_ai_request_outcomes_kind_created", "ai_request_outcomes", ["request_kind", "created_at"])
    op.create_index("ix_ai_request_outcomes_config_created", "ai_request_outcomes", ["primary_config_id", "created_at"])
    op.create_index("ix_ai_request_outcomes_root", "ai_request_outcomes", ["root_request_id"])

    op.create_table(
        "ai_outcome_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("outcome_id", sa.Uuid(), sa.ForeignKey("ai_request_outcomes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("actor_kind", sa.String(10)),
        sa.Column("actor_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("actor_agent_id", sa.Uuid(), sa.ForeignKey("agent_profiles.id", ondelete="SET NULL")),
        sa.Column("ref", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("dedupe_key", sa.String(160)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.CheckConstraint(_in("kind", _EVENT_KINDS), name="ck_ai_outcome_events_kind"),
        sa.CheckConstraint(f"actor_kind IS NULL OR {_in('actor_kind', _ACTORS)}", name="ck_ai_outcome_events_actor_kind"),
        sa.CheckConstraint(_actor("actor"), name="ck_ai_outcome_events_actor"),
    )
    op.create_index("ix_ai_outcome_events_outcome", "ai_outcome_events", ["outcome_id", "created_at"])
    op.create_index("uq_ai_outcome_events_dedupe", "ai_outcome_events", ["dedupe_key"], unique=True,
                    postgresql_where=sa.text("dedupe_key IS NOT NULL"))


def downgrade() -> None:
    op.drop_table("ai_outcome_events")
    op.drop_table("ai_request_outcomes")
