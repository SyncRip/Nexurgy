"""Peer review (scoring E5, task 11-18-scoring-peer-review, design §3).

Two tables and four changes:

* ``eval_reviewer_item_sets``: one loaded reviewer item set (team-owned items, P1): ``kind``, ``family`` and ``version``
  (unique together), the manifest's sha256, the prompt version its packets were made for, class counts, the blob prefix
  (``eval-cases/reviewer/<family>/<version>/``), the loader triple and ``archived_at``. The newest unarchived set of a
  kind is current.
* ``eval_reviewer_tests``: one reviewer test of an identity (kind, configuration, ``config_version``, prompt version,
  packet mode); its ``id`` is the ``run_id`` of its item jobs (plain, as every ``run_id``). ``config_id`` and
  ``item_set_id`` are keys ``ON DELETE SET NULL`` beside their copies (``provider``, ``model_id``, ``item_set_sha256``), so
  a closed test outlives both. ``ck_eval_reviewer_tests_closed``: ``running`` has no finish time and no numbers; any
  other status has both (``lower_bound`` may stay null: no counted wrong item was judged). One running test per identity
  (partial unique index); the newest ``passed`` / ``failed`` test of an identity is its qualification. A ``manual`` test
  names its actor (the kind stays when the person is removed), an ``auto`` one none.
* ``eval_results`` gains ``model_ids_reported`` (JSONB, default ``[]``): every id the producer's ok calls reported,
  sorted (``model_id_reported`` stays the one id when there is one; decision B24).
* ``score_events`` gains ``model_id`` (the producer's configured id), ``model_ids_reported`` (JSONB, copied from the
  result by a review event), ``reviewer_provider``, ``reviewer_model_id``, ``reviewer_model_id_reported`` and
  ``packet_mode``; ``ck_score_events_reviewer``: a ``review`` has its verdict, reviewer configuration, version, prompt
  version and packet mode, any other event none of the reviewer columns. Index ``(reviewer_config_id,
  reviewer_config_version)`` (parent design §13.4; E4 did not create it). E4 writes no review event, so the new CHECK
  meets no existing row.
* ``eval_exports.kind`` is widened to String(20) (``reviewer_tests`` has 14 characters) and its CHECK rebuilt with it.

Value lists are copied as literals and never imported from ``app.models`` (``tests/test_eval_review_migration.py`` pins
them); built here, not ``CONCURRENTLY`` (owner decision 2026-11-18). Additive: an older image never touches the new
tables or columns. The downgrade is for development: it deletes the ``reviewer_tests`` export rows (the shorter CHECK and
column could not hold them) and the ``review`` events (their packet mode goes with its column, and a later upgrade could
not rebuild the tie over them; the hourly export keeps them for a reload), and drops every column, index and table this
revision added, rows included.

Revision ID: a1c0ffee0055
Revises: a1c0ffee0054
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0055"
down_revision = "a1c0ffee0054"
branch_labels = None
depends_on = None

_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "collab_review", "main_agent",
          "design_planning", "spec_extraction", "other")
_TEST_STATUSES = ("running", "passed", "failed", "incomplete", "cancelled")
_TEST_TRIGGERS = ("auto", "manual")
_PACKET_MODES = ("image", "text")
#: ck_eval_exports_kind before (a1c0ffee0053) and after this revision
_OLD_EXPORT_KINDS = ("scores",)
_EXPORT_KINDS = ("scores", "reviewer_tests")
#: The numbers a closed test has (``lower_bound`` and the token counts may stay null); the first eight are integers.
_CLOSED_COLUMNS = ("wrong_items", "wrong_caught", "right_items", "right_failed", "unknown", "invalid", "check_items",
                   "check_caught", "by_class", "rule_version")
#: The columns only a review event has (``verdict`` keeps E4's ``ck_score_events_review``).
_REVIEWER_COLUMNS = ("reviewer_config_id", "reviewer_config_version", "reviewer_prompt_version", "reviewer_provider",
                     "reviewer_model_id", "reviewer_model_id_reported", "packet_mode")
_REVIEW_REQUIRED = ("verdict", "reviewer_config_id", "reviewer_config_version", "reviewer_prompt_version", "packet_mode")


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


# ``unknown`` is a (non-reserved) keyword: the column names are quoted in every CHECK, the same text as models.py.
_CLOSED = ("CASE WHEN status = 'running' THEN finished_at IS NULL AND lower_bound IS NULL AND "
           + " AND ".join(f'"{c}" IS NULL' for c in _CLOSED_COLUMNS)
           + " ELSE finished_at IS NOT NULL AND " + " AND ".join(f'"{c}" IS NOT NULL' for c in _CLOSED_COLUMNS) + " END")
_TEST_COUNTS = ('items > 0 AND config_version > 0 AND "wrong_items" >= 0 AND "wrong_caught" BETWEEN 0 AND "wrong_items" '
                'AND "right_items" >= 0 AND "right_failed" BETWEEN 0 AND "right_items" AND "unknown" >= 0 '
                'AND "invalid" >= 0 AND "check_items" >= 0 AND "check_caught" BETWEEN 0 AND "check_items" '
                'AND lower_bound BETWEEN 0 AND 1 AND tokens_in >= 0 AND tokens_out >= 0')
_REVIEWER_TIE = ("CASE WHEN event_type = 'review' THEN " + " AND ".join(f"{c} IS NOT NULL" for c in _REVIEW_REQUIRED)
                 + " ELSE " + " AND ".join(f"{c} IS NULL" for c in _REVIEWER_COLUMNS) + " END")
_TRIGGER_ACTOR = "(\"trigger\" = 'manual') = (actor_kind IS NOT NULL)"


def upgrade() -> None:
    op.create_table(
        "eval_reviewer_item_sets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("family", sa.String(60), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(40), nullable=False),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column("blob_prefix", sa.String(200), nullable=False),
        *_actor_columns("loader"),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("family", "version", name="uq_eval_reviewer_item_sets_family_version"),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_reviewer_item_sets_kind"),
        sa.CheckConstraint(_actor("loader"), name="ck_eval_reviewer_item_sets_loader"),
    )
    op.create_index("ix_eval_reviewer_item_sets_kind_loaded", "eval_reviewer_item_sets", ["kind", "loaded_at"])

    op.create_table(
        "eval_reviewer_tests",
        sa.Column("id", sa.Uuid(), primary_key=True),  # the run_id of the test's item jobs
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("config_version", sa.Integer(), nullable=False),
        sa.Column("reviewer_prompt_version", sa.String(40), nullable=False),
        sa.Column("packet_mode", sa.String(10), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("model_id", sa.String(120), nullable=False),
        sa.Column("item_set_id", sa.Uuid(), sa.ForeignKey("eval_reviewer_item_sets.id", ondelete="SET NULL")),
        sa.Column("item_set_sha256", sa.String(64), nullable=False),
        sa.Column("trigger", sa.String(10), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="running"),
        sa.Column("items", sa.Integer(), nullable=False),
        *(sa.Column(c, sa.Integer()) for c in _CLOSED_COLUMNS[:8]),
        sa.Column("lower_bound", sa.Numeric(5, 4)),
        sa.Column("by_class", postgresql.JSONB()),
        sa.Column("rule_version", sa.String(20)),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        *_actor_columns("actor"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_reviewer_tests_kind"),
        sa.CheckConstraint(_in("packet_mode", _PACKET_MODES), name="ck_eval_reviewer_tests_packet_mode"),
        sa.CheckConstraint(_in('"trigger"', _TEST_TRIGGERS), name="ck_eval_reviewer_tests_trigger"),
        sa.CheckConstraint(_in("status", _TEST_STATUSES), name="ck_eval_reviewer_tests_status"),
        sa.CheckConstraint(_CLOSED, name="ck_eval_reviewer_tests_closed"),
        sa.CheckConstraint(_TEST_COUNTS, name="ck_eval_reviewer_tests_counts"),
        sa.CheckConstraint(_TRIGGER_ACTOR, name="ck_eval_reviewer_tests_trigger_actor"),
        sa.CheckConstraint(_actor("actor"), name="ck_eval_reviewer_tests_actor"),
    )
    identity = ["kind", "config_id", "config_version", "reviewer_prompt_version", "packet_mode"]
    op.create_index("uq_eval_reviewer_tests_running", "eval_reviewer_tests", identity, unique=True,
                    postgresql_where=sa.text("status = 'running'"))
    op.create_index("ix_eval_reviewer_tests_identity", "eval_reviewer_tests", [*identity, "finished_at"])

    op.add_column("eval_results",
                  sa.Column("model_ids_reported", postgresql.JSONB(), nullable=False, server_default="[]"))
    op.add_column("score_events", sa.Column("model_id", sa.String(120)))
    op.add_column("score_events", sa.Column("model_ids_reported", postgresql.JSONB()))
    op.add_column("score_events", sa.Column("reviewer_provider", sa.String(30)))
    op.add_column("score_events", sa.Column("reviewer_model_id", sa.String(120)))
    op.add_column("score_events", sa.Column("reviewer_model_id_reported", sa.String(120)))
    op.add_column("score_events", sa.Column("packet_mode", sa.String(10)))
    op.create_check_constraint("ck_score_events_packet_mode", "score_events", _maybe("packet_mode", _PACKET_MODES))
    op.create_check_constraint("ck_score_events_reviewer", "score_events", _REVIEWER_TIE)
    op.create_index("ix_score_events_reviewer", "score_events", ["reviewer_config_id", "reviewer_config_version"])

    op.drop_constraint("ck_eval_exports_kind", "eval_exports", type_="check")
    op.alter_column("eval_exports", "kind", type_=sa.String(20), existing_type=sa.String(10), existing_nullable=False)
    op.create_check_constraint("ck_eval_exports_kind", "eval_exports", _in("kind", _EXPORT_KINDS))


def downgrade() -> None:
    op.execute(f"DELETE FROM eval_exports WHERE NOT ({_in('kind', _OLD_EXPORT_KINDS)})")  # development only (docstring)
    op.drop_constraint("ck_eval_exports_kind", "eval_exports", type_="check")
    op.alter_column("eval_exports", "kind", type_=sa.String(10), existing_type=sa.String(20), existing_nullable=False)
    op.create_check_constraint("ck_eval_exports_kind", "eval_exports", _in("kind", _OLD_EXPORT_KINDS))

    op.execute("DELETE FROM score_events WHERE event_type = 'review'")  # development only (docstring)
    op.drop_index("ix_score_events_reviewer", table_name="score_events")
    op.drop_constraint("ck_score_events_reviewer", "score_events", type_="check")
    op.drop_constraint("ck_score_events_packet_mode", "score_events", type_="check")
    for column in ("packet_mode", "reviewer_model_id_reported", "reviewer_model_id", "reviewer_provider",
                   "model_ids_reported", "model_id"):
        op.drop_column("score_events", column)
    op.drop_column("eval_results", "model_ids_reported")

    op.drop_table("eval_reviewer_tests")
    op.drop_table("eval_reviewer_item_sets")
