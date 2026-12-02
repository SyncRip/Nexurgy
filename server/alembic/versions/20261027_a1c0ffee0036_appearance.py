"""Automatic coloring: project setting, appearance revisions, derived exports and the build face map.

Additive only: no saved project, policy or run snapshot is rewritten. ``projects.auto_color`` stays NULL for every
existing project, which new roots read as the profile default (on) and record as such.

Revision ID: a1c0ffee0036
Revises: a1c0ffee0035
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0036"
down_revision = "a1c0ffee0035"
branch_labels = None
depends_on = None

_SUBJECTS = "subject_kind IN ('part_revision', 'assembly_revision')"


def upgrade() -> None:
    op.add_column("projects", sa.Column("auto_color", sa.Boolean(), nullable=True))
    op.add_column("model_revisions", sa.Column("face_regions", postgresql.JSONB(), nullable=True))
    # Builds made while the face map still lived inside ``checks`` keep it, moved to its own column.
    op.execute("UPDATE model_revisions SET face_regions = checks -> 'face_regions', checks = checks - 'face_regions' "
               "WHERE checks ? 'face_regions'")
    op.create_table(
        "appearance_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("subject_kind", sa.String(length=20), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("base_id", sa.Uuid(), sa.ForeignKey("appearance_revisions.id", ondelete="SET NULL")),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("profile_version", sa.String(length=40), nullable=False),
        sa.Column("appearance_sha", sa.String(length=64), nullable=False),
        sa.Column("geometry_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("assignments", postgresql.JSONB(), nullable=False),
        sa.Column("intent", postgresql.JSONB(), nullable=False),
        sa.Column("settings_snapshot", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("provenance", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("subject_kind", "subject_id", "seq", name="uq_appearance_revisions_seq"),
        sa.CheckConstraint(_SUBJECTS, name="ck_appearance_revisions_subject"),
        sa.CheckConstraint("seq > 0", name="ck_appearance_revisions_seq"),
    )
    op.create_index("ix_appearance_revisions_project_id", "appearance_revisions", ["project_id"])
    op.create_table(
        "derived_exports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("subject_kind", sa.String(length=20), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("appearance_revision_id", sa.Uuid(), sa.ForeignKey("appearance_revisions.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("protocol", sa.String(length=20), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False, unique=True),
        sa.Column("blob_sha", sa.String(length=64), sa.ForeignKey("blobs.sha256"), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_SUBJECTS, name="ck_derived_exports_subject"),
        sa.CheckConstraint("kind IN ('step', 'parts_zip')", name="ck_derived_exports_kind"),
    )
    op.create_index("ix_derived_exports_project_id", "derived_exports", ["project_id"])
    op.create_index("ix_derived_exports_subject_id", "derived_exports", ["subject_id"])
    op.create_index("ix_derived_exports_blob_sha", "derived_exports", ["blob_sha"])


def downgrade() -> None:
    op.drop_table("derived_exports")
    op.drop_table("appearance_revisions")
    op.drop_column("model_revisions", "face_regions")
    op.drop_column("projects", "auto_color")
