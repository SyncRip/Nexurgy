"""Evaluation settings (scoring slice E2, task 11-18-scoring-settings-queue-worker, design §3.1).

Four tables: ``eval_settings`` (append-only, the row with the highest ``version`` rules), ``eval_kinds`` (the ten task
kinds with their window and minimum, versioned), ``eval_kind_models`` (which configurations take part per kind; the
order column is written by routing only) and ``eval_prices`` (append-only, fen per million tokens, null = unknown).
Version 1 of the settings and the ten kinds are seeded here with literals (``app.evaluation.settings.SEED`` is pinned
to them by ``tests/test_eval_migration.py``); the test database truncates them after every test, so readers fall back
to the seed and writers re-create it.

The author columns use the relaxed actor CHECK of the outcome tables (both ids may be null: a removed person does not
remove a setting). Value lists are copied as literals and never imported from ``app.models``. Indexes and constraints are
built here (the online database may be reset; owner decision 2026-11-18).

Additive: an older image never touches the tables. The downgrade is for development and drops all four.

Revision ID: a1c0ffee0050
Revises: a1c0ffee0049
"""

import uuid

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0050"
down_revision = "a1c0ffee0049"
branch_labels = None
depends_on = None

_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
          "design_planning", "spec_extraction", "other")
_MODES = ("with_evaluations", "primary_and_fallback")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _author(prefix: str) -> str:
    return (f"({prefix}_kind IS NULL AND {prefix}_user_id IS NULL AND {prefix}_agent_id IS NULL) "
            f"OR ({prefix}_kind = 'human' AND {prefix}_agent_id IS NULL) OR ({prefix}_kind = 'agent' AND {prefix}_user_id IS NULL)")


def _author_columns() -> list[sa.Column]:
    return [
        sa.Column("author_kind", sa.String(10)),
        sa.Column("author_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("author_agent_id", sa.Uuid(), sa.ForeignKey("agent_profiles.id", ondelete="SET NULL")),
    ]


def _now():
    return sa.text("now()")


def upgrade() -> None:
    settings = op.create_table(
        "eval_settings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(24), nullable=False),
        sa.Column("parallel_limit", sa.SmallInteger(), nullable=False),
        sa.Column("reviewers_per_result", sa.SmallInteger(), nullable=False),
        sa.Column("max_wait_redo_s", sa.Integer(), nullable=False),
        sa.Column("max_wait_review_s", sa.Integer(), nullable=False),
        sa.Column("detail_days", sa.SmallInteger(), nullable=False),
        sa.Column("expiry_dry_run", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *_author_columns(),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("version", name="uq_eval_settings_version"),
        sa.CheckConstraint("version > 0", name="ck_eval_settings_version"),
        sa.CheckConstraint(_in("mode", _MODES), name="ck_eval_settings_mode"),
        sa.CheckConstraint("parallel_limit BETWEEN 0 AND 16", name="ck_eval_settings_parallel_limit"),
        sa.CheckConstraint("reviewers_per_result BETWEEN 0 AND 3", name="ck_eval_settings_reviewers"),
        sa.CheckConstraint("max_wait_redo_s BETWEEN 300 AND 604800", name="ck_eval_settings_wait_redo"),
        sa.CheckConstraint("max_wait_review_s BETWEEN 300 AND 604800", name="ck_eval_settings_wait_review"),
        sa.CheckConstraint("detail_days BETWEEN 7 AND 30", name="ck_eval_settings_detail_days"),
        sa.CheckConstraint(_author("author"), name="ck_eval_settings_author"),
    )
    op.bulk_insert(settings, [{
        "id": uuid.uuid4(), "version": 1, "mode": "primary_and_fallback", "parallel_limit": 2, "reviewers_per_result": 2,
        "max_wait_redo_s": 21600, "max_wait_review_s": 86400, "detail_days": 14, "expiry_dry_run": True,
    }])

    kinds = op.create_table(
        "eval_kinds",
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("window_s", sa.Integer(), nullable=False, server_default="2592000"),
        sa.Column("min_results", sa.SmallInteger(), nullable=False, server_default="20"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        *_author_columns(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_kinds_kind"),
        sa.CheckConstraint("window_s BETWEEN 3600 AND 2592000", name="ck_eval_kinds_window"),
        sa.CheckConstraint("min_results BETWEEN 1 AND 1000", name="ck_eval_kinds_min_results"),
        sa.CheckConstraint("version > 0", name="ck_eval_kinds_version"),
        sa.CheckConstraint(_author("author"), name="ck_eval_kinds_author"),
    )
    op.bulk_insert(kinds, [{"kind": k} for k in _KINDS])

    op.create_table(
        "eval_kind_models",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), sa.ForeignKey("eval_kinds.kind", ondelete="CASCADE"), nullable=False),
        sa.Column("model_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("takes_part", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("priority_position", sa.SmallInteger()),
        *_author_columns(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.UniqueConstraint("kind", "model_config_id", name="uq_eval_kind_models_kind_config"),
        sa.CheckConstraint("priority_position IS NULL OR priority_position BETWEEN 1 AND 32", name="ck_eval_kind_models_position"),
        sa.CheckConstraint(_author("author"), name="ck_eval_kind_models_author"),
    )
    op.create_index("ix_eval_kind_models_config", "eval_kind_models", ["model_config_id"])

    op.create_table(
        "eval_prices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("model_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="CASCADE"), nullable=False),
        # fen per million tokens; null = unknown, never 0 (a cheap model's price per thousand would round to 0)
        sa.Column("in_fen_per_mtok", sa.Integer()),
        sa.Column("out_fen_per_mtok", sa.Integer()),
        *_author_columns(),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.CheckConstraint("in_fen_per_mtok IS NULL OR in_fen_per_mtok >= 0", name="ck_eval_prices_in"),
        sa.CheckConstraint("out_fen_per_mtok IS NULL OR out_fen_per_mtok >= 0", name="ck_eval_prices_out"),
        sa.CheckConstraint(_author("author"), name="ck_eval_prices_author"),
    )
    op.create_index("ix_eval_prices_config_created", "eval_prices", ["model_config_id", "created_at"])


def downgrade() -> None:
    op.drop_table("eval_prices")
    op.drop_table("eval_kind_models")
    op.drop_table("eval_kinds")
    op.drop_table("eval_settings")
