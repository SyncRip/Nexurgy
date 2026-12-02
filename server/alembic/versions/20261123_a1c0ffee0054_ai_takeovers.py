"""Takeovers (model routing R2, task 11-18-routing-frozen-chains-and-takeover, design §5.2).

* ``ai_takeovers``: one row per takeover of a unit of work by a later step of its frozen chain, or per unit that starts
  on a later step because the earlier ones were frozen unusable (``at_start``). Unique ``(unit_key, from_step)``: the
  writer inserts ``ON CONFLICT DO NOTHING``, so a repeated unit writes once. The request links (``root_op_id``,
  ``operation_id``, ``run_id``, ``node_run_id``) are **plain UUIDs**: the row is written in its own short transaction
  while the request's transaction may hold its operation row ``FOR UPDATE``, and a foreign-key insert takes ``KEY SHARE``
  on the parent and would wait behind it. The configuration ids are plain copies too (the row outlives a deleted
  configuration). ``outcome_id`` is the one key (``ai_request_outcomes``, ``ON DELETE SET NULL``), filled by the outcome
  writer. ``reason_code``, ``failure_class`` and ``stop_reason`` are copies of codes owned by the provider layer
  (``ProviderErrorCode``, ``FAILURE_CLASSES``, ``routing_rules.STOP_REASONS``), stored like ``ai_calls.error``: a CHECK here
  would turn a new class or stop into an unwritable row, and a row that cannot be written means no takeover.
* ``routing_settings.hang_cover_enabled``: the switch of part B (hang cover), not null, default false; inactive until
  part B makes it writable.

Ids, versions, model ids, route ids, codes and times only: never request or reply text, a key, a key prefix, a URL or a
host. Value lists are copied as literals and never imported from ``app.models`` (``tests/test_takeover_migration.py``
pins them). Additive: an older image never touches the table or the column. The downgrade is for development: it drops
the table, rows included, and the column.

Revision ID: a1c0ffee0054
Revises: a1c0ffee0053
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0054"
down_revision = "a1c0ffee0053"
branch_labels = None
depends_on = None

_ROUTING_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                  "design_planning", "spec_extraction")
_MODEL_SLOTS = ("assistant", "modeling", "intake", "planning")
#: The chain positions a step may hold (steps 1 and 2 of a list, step 3 the final fallback).
_STEPS = "BETWEEN 1 AND 3"


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "ai_takeovers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("root_op_id", sa.Uuid()),
        sa.Column("operation_id", sa.Uuid()),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("node_run_id", sa.Uuid()),
        sa.Column("outcome_id", sa.Uuid(), sa.ForeignKey("ai_request_outcomes.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("slot", sa.String(12), nullable=False),
        sa.Column("unit_key", sa.String(120), nullable=False),
        sa.Column("from_step", sa.SmallInteger(), nullable=False),
        sa.Column("to_step", sa.SmallInteger(), nullable=False),
        sa.Column("from_config_id", sa.Uuid()),
        sa.Column("to_config_id", sa.Uuid(), nullable=False),
        sa.Column("from_config_version", sa.Integer()),
        sa.Column("to_config_version", sa.Integer()),
        sa.Column("from_model_id", sa.String(120)),
        sa.Column("to_model_id", sa.String(120), nullable=False),
        sa.Column("from_route_id", sa.String(16)),
        sa.Column("to_route_id", sa.String(16)),
        sa.Column("reason_code", sa.String(40), nullable=False),
        sa.Column("failure_class", sa.String(20)),
        sa.Column("stop_reason", sa.String(30)),
        sa.Column("at_start", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("lost_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("settings_version", sa.Integer()),
        sa.Column("list_version", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("unit_key", "from_step", name="uq_ai_takeovers_unit_step"),
        sa.CheckConstraint(_in("kind", _ROUTING_KINDS), name="ck_ai_takeovers_kind"),
        sa.CheckConstraint(_in("slot", _MODEL_SLOTS), name="ck_ai_takeovers_slot"),
        sa.CheckConstraint(f"from_step {_STEPS} AND to_step {_STEPS} AND to_step > from_step", name="ck_ai_takeovers_steps"),
        sa.CheckConstraint("char_length(unit_key) > 0 AND char_length(reason_code) > 0", name="ck_ai_takeovers_keys"),
        sa.CheckConstraint("lost_ms >= 0", name="ck_ai_takeovers_lost"),
        sa.CheckConstraint("(settings_version IS NULL OR settings_version >= 0) AND (list_version IS NULL OR list_version >= 0)",
                           name="ck_ai_takeovers_versions"),
    )
    op.create_index("ix_ai_takeovers_created", "ai_takeovers", ["created_at"])
    op.create_index("ix_ai_takeovers_kind_created", "ai_takeovers", ["kind", "created_at"])
    op.create_index("ix_ai_takeovers_operation", "ai_takeovers", ["operation_id"])
    op.create_index("ix_ai_takeovers_run", "ai_takeovers", ["run_id"])

    op.add_column("routing_settings", sa.Column("hang_cover_enabled", sa.Boolean(), nullable=False,
                                                server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("routing_settings", "hang_cover_enabled")
    op.drop_table("ai_takeovers")
