"""Routing proposals (model routing R4, task 11-18-routing-proposals, design §3).

Two tables and one change:

* ``routing_proposals``: one proposal to make another configuration first on a routed kind's allowed list
  (``change``) or to give the place back after an approval (``return``): the kind, the deciding ranking (``source``
  fixed or live, ``policy``), the current and the proposed configuration with their versions and their ``{label,
  provider, model_id}`` copied at creation, the list version the rule ran against, the frozen ``evidence`` and its
  sha256, the status (``open``, ``approved``, ``declined``, ``superseded``, ``withdrawn``), when and why it closed, the
  answer (actor triple ``answered_by_*``, ``answered_at``, ``answer_reason``), ``quiet_until`` of an answered one, and
  for an approved one the list version it wrote and the ``recheck`` (the evidence recomputed at approval, never
  hashed). One open proposal per kind (partial unique index ``uq_routing_proposals_open``); the configuration keys are
  ``ON DELETE SET NULL`` beside the copies.
* ``routing_proposal_checks``: one row per hourly check that ran (start, finish, duration, proposals recorded and
  closed, the outcome codes per kind): the deployment-wide "once an hour" marker and the view's "last check".
* ``routing_list_versions.proposal_id`` (a plain UUID since a1c0ffee0052) gains its foreign key
  ``fk_routing_list_versions_proposal`` (NO ACTION: proposals are never deleted, and SET NULL would break the CHECK on
  an ``approval`` row) and ``ck_routing_list_versions_proposal``: an ``approval`` or ``return`` version names its
  proposal, and only such a version does. Every existing row is ``edit`` / ``undo`` with no proposal (routing R1's only
  writers, ``write_list`` and ``undo_list``, pass none; R2 and R3 write no list), so both hold when they are added.

Value lists are copied as literals and never imported from ``app.models``
(``tests/test_routing_proposals_migration.py`` pins them). Additive: an older image never touches the new tables, and
it writes only ``edit`` / ``undo`` versions with no proposal. The downgrade is for development: it refuses while a list
version has source ``approval`` / ``return`` (without its proposal a later upgrade could not add the foreign key
back), else drops the CHECK, the foreign key and both tables, rows included.

Revision ID: a1c0ffee0057
Revises: a1c0ffee0056
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0057"
down_revision = "a1c0ffee0056"
branch_labels = None
depends_on = None

_ROUTING_KINDS = ("part_model", "drawing_to_model", "drawing_2d", "assembly", "drawing_reading", "main_agent",
                  "design_planning", "spec_extraction")
_POLICIES = ("standard", "turbo")
_TYPES = ("change", "return")
_SOURCES = ("fixed", "live")
_STATUSES = ("open", "approved", "declined", "superseded", "withdrawn")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _actor(prefix: str) -> str:
    return (f"({prefix}_kind IS NULL AND {prefix}_user_id IS NULL AND {prefix}_agent_id IS NULL) "
            f"OR ({prefix}_kind = 'human' AND {prefix}_agent_id IS NULL) OR ({prefix}_kind = 'agent' AND {prefix}_user_id IS NULL)")


# The same texts as models.py (tests/test_routing_proposals_migration.py compares them).
_VERSIONS = "current_config_version > 0 AND proposed_config_version > 0 AND list_version > 0"
_MODELS = "jsonb_typeof(current_model) = 'object' AND jsonb_typeof(proposed_model) = 'object'"
_EVIDENCE = "jsonb_typeof(evidence) = 'object' AND char_length(evidence_hash) = 64"
_CLOSED = "(status = 'open') = (closed_at IS NULL)"
_CLOSED_REASON = "(status IN ('superseded', 'withdrawn')) = (closed_reason IS NOT NULL)"
_ANSWER = ("CASE WHEN status IN ('approved', 'declined') THEN answered_at IS NOT NULL AND answered_by_kind IS NOT NULL "
           "AND char_length(COALESCE(answer_reason, '')) BETWEEN 1 AND 500 AND quiet_until IS NOT NULL "
           "ELSE answered_at IS NULL AND answered_by_kind IS NULL AND answer_reason IS NULL AND quiet_until IS NULL END")
_APPROVED = ("CASE WHEN status = 'approved' THEN COALESCE(approved_list_version > list_version, false) "
             "AND COALESCE(jsonb_typeof(recheck) = 'object', false) "
             "ELSE approved_list_version IS NULL AND recheck IS NULL END")
_CHECK_COUNTS = "duration_ms >= 0 AND recorded >= 0 AND closed >= 0 AND finished_at >= started_at"
_CHECK_OUTCOMES = "jsonb_typeof(outcomes) = 'object'"
#: An approval or a return names its proposal, and only they do (routing_list_versions).
_PROPOSAL_TIE = "(source IN ('approval', 'return')) = (proposal_id IS NOT NULL)"


def upgrade() -> None:
    op.create_table(
        "routing_proposals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("type", sa.String(10), nullable=False),
        sa.Column("policy", sa.String(10), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("current_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("current_config_version", sa.Integer(), nullable=False),
        sa.Column("current_model", postgresql.JSONB(), nullable=False),
        sa.Column("proposed_config_id", sa.Uuid(), sa.ForeignKey("model_configs.id", ondelete="SET NULL")),
        sa.Column("proposed_config_version", sa.Integer(), nullable=False),
        sa.Column("proposed_model", postgresql.JSONB(), nullable=False),
        sa.Column("list_version", sa.Integer(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="open"),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("closed_reason", sa.String(40)),
        sa.Column("answered_by_kind", sa.String(10)),
        sa.Column("answered_by_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("answered_by_agent_id", sa.Uuid(), sa.ForeignKey("agent_profiles.id", ondelete="SET NULL")),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
        sa.Column("answer_reason", sa.String(500)),
        sa.Column("quiet_until", sa.DateTime(timezone=True)),
        sa.Column("approved_list_version", sa.Integer()),
        sa.Column("recheck", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(_in("kind", _ROUTING_KINDS), name="ck_routing_proposals_kind"),
        sa.CheckConstraint(_in("type", _TYPES), name="ck_routing_proposals_type"),
        sa.CheckConstraint(_in("policy", _POLICIES), name="ck_routing_proposals_policy"),
        sa.CheckConstraint(_in("source", _SOURCES), name="ck_routing_proposals_source"),
        sa.CheckConstraint(_in("status", _STATUSES), name="ck_routing_proposals_status"),
        sa.CheckConstraint(_VERSIONS, name="ck_routing_proposals_versions"),
        sa.CheckConstraint(_MODELS, name="ck_routing_proposals_models"),
        sa.CheckConstraint(_EVIDENCE, name="ck_routing_proposals_evidence"),
        sa.CheckConstraint(_CLOSED, name="ck_routing_proposals_closed"),
        sa.CheckConstraint(_CLOSED_REASON, name="ck_routing_proposals_closed_reason"),
        sa.CheckConstraint(_ANSWER, name="ck_routing_proposals_answer"),
        sa.CheckConstraint(_APPROVED, name="ck_routing_proposals_approved"),
        sa.CheckConstraint(_actor("answered_by"), name="ck_routing_proposals_answered_by"),
    )
    op.create_index("uq_routing_proposals_open", "routing_proposals", ["kind"], unique=True,
                    postgresql_where=sa.text("status = 'open'"))
    op.create_index("ix_routing_proposals_kind_created", "routing_proposals", ["kind", "created_at"])

    op.create_table(
        "routing_proposal_checks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("recorded", sa.SmallInteger(), nullable=False),
        sa.Column("closed", sa.SmallInteger(), nullable=False),
        sa.Column("outcomes", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint(_CHECK_COUNTS, name="ck_routing_proposal_checks_counts"),
        sa.CheckConstraint(_CHECK_OUTCOMES, name="ck_routing_proposal_checks_outcomes"),
    )
    op.create_index("ix_routing_proposal_checks_started", "routing_proposal_checks", ["started_at"])

    op.create_foreign_key("fk_routing_list_versions_proposal", "routing_list_versions", "routing_proposals",
                          ["proposal_id"], ["id"])
    op.create_check_constraint("ck_routing_list_versions_proposal", "routing_list_versions", _PROPOSAL_TIE)


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text("SELECT count(*) FROM routing_list_versions WHERE source IN ('approval', 'return')")).scalar()
    if held:
        raise RuntimeError("routing_list_versions has approval or return versions: their proposals cannot be dropped "
                           "(development: delete those versions before downgrading)")
    op.drop_constraint("ck_routing_list_versions_proposal", "routing_list_versions", type_="check")
    op.drop_constraint("fk_routing_list_versions_proposal", "routing_list_versions", type_="foreignkey")
    op.drop_index("ix_routing_proposal_checks_started", table_name="routing_proposal_checks")
    op.drop_table("routing_proposal_checks")
    op.drop_index("ix_routing_proposals_kind_created", table_name="routing_proposals")
    op.drop_index("uq_routing_proposals_open", table_name="routing_proposals")
    op.drop_table("routing_proposals")
