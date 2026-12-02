"""Routing lists and settings (model routing R1, task 11-18-routing-lists-and-settings, design §4).

Two append-only tables, the row with the highest version rules:

* ``routing_list_versions``: one row per write of a routed kind's allowed list; ``entries`` holds the whole ordered list
  as full entries (configuration id and version, provider kind, model id, label, route id), frozen at write. ``(kind,
  version)`` is unique and serves the newest-per-kind lookup. ``kind`` has no foreign key: history never cascades.
* ``routing_settings``: the final fallback (its configuration and its entry) and three switches later phases use
  (``takeover_enabled``, ``proposals_enabled``, ``quiet_period_s``), stored with safe defaults and not written by R1.

No seed: an empty table is version 0 (no list, no final fallback, switches off). An entry never holds a ``base_url``, a
host, a ``secret_ref``, a variable name, a key or a key prefix. The author columns use the relaxed actor CHECK of the
evaluation tables (both ids may be null: a removed person does not remove a version). Value lists are copied as literals
and never imported from ``app.models`` (``tests/test_routing_migration.py`` pins them). Constraints are built here.

Additive: an older image never touches the tables. The downgrade is for development and drops both.

Revision ID: a1c0ffee0052
Revises: a1c0ffee0051
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0052"
down_revision = "a1c0ffee0051"
branch_labels = None
depends_on = None

_ROUTING_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                  "design_planning", "spec_extraction")
_LIST_SOURCES = ("edit", "undo", "approval", "return")
_SETTINGS_SOURCES = ("edit", "undo")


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


#: An undo names the version it undid, and only an undo does.
_UNDO_TIE = "(source = 'undo') = (undo_of_version IS NOT NULL) AND (undo_of_version IS NULL OR undo_of_version > 0)"
_REASON = "char_length(reason) BETWEEN 1 AND 500"


def upgrade() -> None:
    op.create_table(
        "routing_settings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("final_fallback_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("final_fallback_entry", postgresql.JSONB()),
        sa.Column("takeover_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("proposals_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("quiet_period_s", sa.Integer()),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("undo_of_version", sa.Integer()),
        sa.Column("reason", sa.String(500), nullable=False),
        *_author_columns(),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("version", name="uq_routing_settings_version"),
        sa.CheckConstraint("version > 0", name="ck_routing_settings_version"),
        sa.CheckConstraint("final_fallback_entry IS NULL OR jsonb_typeof(final_fallback_entry) = 'object'",
                           name="ck_routing_settings_fallback_entry"),
        sa.CheckConstraint("quiet_period_s IS NULL OR quiet_period_s BETWEEN 3600 AND 2592000",
                           name="ck_routing_settings_quiet_period"),
        sa.CheckConstraint(_in("source", _SETTINGS_SOURCES), name="ck_routing_settings_source"),
        sa.CheckConstraint(_UNDO_TIE, name="ck_routing_settings_undo"),
        sa.CheckConstraint(_REASON, name="ck_routing_settings_reason"),
        sa.CheckConstraint(_author("author"), name="ck_routing_settings_author"),
    )

    op.create_table(
        "routing_list_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("entries", postgresql.JSONB(), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("proposal_id", sa.Uuid()),  # routing R4 writes it and adds its foreign key
        sa.Column("undo_of_version", sa.Integer()),
        sa.Column("reason", sa.String(500), nullable=False),
        *_author_columns(),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("kind", "version", name="uq_routing_list_versions_kind_version"),
        sa.CheckConstraint(_in("kind", _ROUTING_KINDS), name="ck_routing_list_versions_kind"),
        sa.CheckConstraint("version > 0", name="ck_routing_list_versions_version"),
        # CASE: jsonb_array_length raises on a non-array, and AND does not fix the order of evaluation
        sa.CheckConstraint("CASE WHEN jsonb_typeof(entries) = 'array' THEN jsonb_array_length(entries) <= 32 ELSE false END",
                           name="ck_routing_list_versions_entries"),
        sa.CheckConstraint(_in("source", _LIST_SOURCES), name="ck_routing_list_versions_source"),
        sa.CheckConstraint(_UNDO_TIE, name="ck_routing_list_versions_undo"),
        sa.CheckConstraint(_REASON, name="ck_routing_list_versions_reason"),
        sa.CheckConstraint(_author("author"), name="ck_routing_list_versions_author"),
    )


def downgrade() -> None:
    op.drop_table("routing_list_versions")
    op.drop_table("routing_settings")
