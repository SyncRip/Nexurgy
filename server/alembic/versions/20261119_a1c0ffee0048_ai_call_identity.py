"""AI call identity (scoring slice E1, task 11-18-scoring-call-identity-and-outcomes, design §3.1).

Ten nullable / defaulted columns on ``ai_calls`` say which role made the call, through which frozen model slot and
configuration version, under which execution policy and request kind, and for which request root. They are written once
(``services.ai.record_calls``), never rewritten; ``call_scope`` (default ``live``) only moves from ``live`` to a non-live
scope. Existing rows keep null identity and the default scope and show as "unmapped".

``ck_ai_calls_scope_links`` keeps evaluation, review, fixed-case and reviewer-test calls off a user's node run,
operation and collaboration execution, so single-request reads keyed by those never meet them. The indexes and
constraints are built inside this migration (the online database may be reset; owner decision 2026-11-18). Value lists
are copied as literals and never imported from ``app.models``.

Additive: an older image ignores the columns; its inserts leave ``call_scope`` at ``live`` and the identity null, which
every constraint accepts. The downgrade is for development and drops everything this revision added.

Revision ID: a1c0ffee0048
Revises: a1c0ffee0047
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0048"
down_revision = "a1c0ffee0047"
branch_labels = None
depends_on = None

_SLOTS = ("assistant", "modeling", "intake", "planning")
_SCOPES = ("live", "evaluation", "review", "fixed_case", "reviewer_test")
_POLICIES = ("standard", "turbo")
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

_COLUMNS = ("role", "is_repair", "slot", "config_version", "execution_policy", "request_kind", "root_request_id",
            "call_scope", "eval_job_id", "chain_step")
_INDEXES = ("ix_ai_calls_created_at", "ix_ai_calls_config_created", "ix_ai_calls_eval_job", "ix_ai_calls_root_request")
_CHECKS = ("ck_ai_calls_role", "ck_ai_calls_slot", "ck_ai_calls_execution_policy", "ck_ai_calls_request_kind",
           "ck_ai_calls_call_scope", "ck_ai_calls_chain_step", "ck_ai_calls_scope_links")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column("ai_calls", sa.Column("role", sa.String(40), nullable=True))
    op.add_column("ai_calls", sa.Column("is_repair", sa.Boolean(), nullable=True))
    op.add_column("ai_calls", sa.Column("slot", sa.String(12), nullable=True))
    op.add_column("ai_calls", sa.Column("config_version", sa.Integer(), nullable=True))
    op.add_column("ai_calls", sa.Column("execution_policy", sa.String(10), nullable=True))
    op.add_column("ai_calls", sa.Column("request_kind", sa.String(40), nullable=True))
    op.add_column("ai_calls", sa.Column("root_request_id", sa.Uuid(), nullable=True))
    op.add_column("ai_calls", sa.Column("call_scope", sa.String(14), nullable=False, server_default="live"))
    op.add_column("ai_calls", sa.Column("eval_job_id", sa.Uuid(), nullable=True))
    op.add_column("ai_calls", sa.Column("chain_step", sa.SmallInteger(), nullable=True))

    op.create_check_constraint("ck_ai_calls_role", "ai_calls", f"role IS NULL OR {_in('role', _ROLES)}")
    op.create_check_constraint("ck_ai_calls_slot", "ai_calls", f"slot IS NULL OR {_in('slot', _SLOTS)}")
    op.create_check_constraint("ck_ai_calls_execution_policy", "ai_calls",
                               f"execution_policy IS NULL OR {_in('execution_policy', _POLICIES)}")
    op.create_check_constraint("ck_ai_calls_request_kind", "ai_calls",
                               f"request_kind IS NULL OR {_in('request_kind', _KINDS)}")
    op.create_check_constraint("ck_ai_calls_call_scope", "ai_calls", _in("call_scope", _SCOPES))
    op.create_check_constraint("ck_ai_calls_chain_step", "ai_calls", "chain_step IS NULL OR chain_step BETWEEN 1 AND 3")
    op.create_check_constraint(
        "ck_ai_calls_scope_links", "ai_calls",
        "(call_scope = 'live' AND eval_job_id IS NULL) OR (call_scope <> 'live' AND node_run_id IS NULL "
        "AND ai_operation_id IS NULL AND agent_execution_id IS NULL)")

    op.create_index("ix_ai_calls_created_at", "ai_calls", ["created_at"])
    op.create_index("ix_ai_calls_config_created", "ai_calls", ["model_config_id", "created_at"])
    op.create_index("ix_ai_calls_eval_job", "ai_calls", ["eval_job_id"], postgresql_where=sa.text("eval_job_id IS NOT NULL"))
    # a request's own calls (outcome totals of the roots keyed by their request; the join of calls to their outcome)
    op.create_index("ix_ai_calls_root_request", "ai_calls", ["root_request_id"],
                    postgresql_where=sa.text("root_request_id IS NOT NULL"))


def downgrade() -> None:
    for name in reversed(_INDEXES):
        op.drop_index(name, table_name="ai_calls")
    for name in reversed(_CHECKS):
        op.drop_constraint(name, "ai_calls", type_="check")
    for column in reversed(_COLUMNS):
        op.drop_column("ai_calls", column)
