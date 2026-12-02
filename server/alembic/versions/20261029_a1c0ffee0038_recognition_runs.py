"""Drawing recognition runs and pages (task 10-29-drawing-recognition, design §5) and the ``recognition`` version origin.

Additive: two new tables and one more allowed value of ``drawing_document_versions.origin``. A page is claimed by a
worker under a lease (index on status + lease_until); its PageResult JSON and its render PNG are content-addressed blobs.
The downgrade is development-only (a version saved with origin ``recognition`` blocks the old origin constraint).

Revision ID: a1c0ffee0038
Revises: a1c0ffee0037
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0038"
down_revision = "a1c0ffee0037"
branch_labels = None
depends_on = None

_RUN_STATUSES = "status IN ('queued', 'running', 'partial', 'needs_review', 'failed', 'canceled', 'succeeded')"
_PAGE_STATUSES = "status IN ('queued', 'running', 'succeeded', 'needs_review', 'failed', 'canceled')"
_ORIGINS = "origin IN ('empty', 'text', 'file', 'image', 'edit', 'restore', 'calibrate'{})"


def _jsonb(name: str, default: str | None) -> sa.Column:
    if default is None:
        return sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    return sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), server_default=default, nullable=False)


def upgrade() -> None:
    op.create_table(
        "drawing_recognition_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_version_id", sa.Uuid(), sa.ForeignKey("file_versions.id"), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), sa.ForeignKey("blobs.sha256"), nullable=False),
        sa.Column("source_kind", sa.String(length=10), nullable=False),
        sa.Column("source_name", sa.String(length=300), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("execution_policy", sa.String(length=20), server_default="standard", nullable=False),
        _jsonb("options", "{}"),
        sa.Column("profile", sa.String(length=40), nullable=False),
        _jsonb("versions", "{}"),
        _jsonb("model_snapshot", None),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), server_default="false", nullable=False),
        _jsonb("data_flow", "{}"),
        sa.Column("document_id", sa.Uuid(), sa.ForeignKey("drawing_documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("applied_version_id", sa.Uuid(), sa.ForeignKey("drawing_document_versions.id", ondelete="SET NULL"), nullable=True),
        _jsonb("error", None),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_RUN_STATUSES, name="ck_drawing_recognition_runs_status"),
        sa.CheckConstraint("source_kind IN ('pdf', 'image')", name="ck_drawing_recognition_runs_source_kind"),
        sa.CheckConstraint("execution_policy IN ('standard', 'turbo')", name="ck_drawing_recognition_runs_policy"),
        sa.CheckConstraint("page_count > 0", name="ck_drawing_recognition_runs_page_count"),
    )
    op.create_index("ix_drawing_recognition_runs_project_created", "drawing_recognition_runs", ["project_id", "created_at"])
    op.create_table(
        "drawing_recognition_pages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("drawing_recognition_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("page_index", sa.Integer(), nullable=False),
        sa.Column("page_id", sa.String(length=12), nullable=False),
        sa.Column("page_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="queued", nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cache_key", sa.String(length=64), nullable=True),
        sa.Column("cache_from", sa.Uuid(), sa.ForeignKey("drawing_recognition_pages.id", ondelete="SET NULL"), nullable=True),
        sa.Column("result_sha", sa.String(length=64), sa.ForeignKey("blobs.sha256"), nullable=True),
        sa.Column("render_sha", sa.String(length=64), sa.ForeignKey("blobs.sha256"), nullable=True),
        _jsonb("summary", "{}"),
        _jsonb("error", None),
        _jsonb("timings", "{}"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_id", "page_index", name="uq_drawing_recognition_pages_run_index"),
        sa.CheckConstraint(_PAGE_STATUSES, name="ck_drawing_recognition_pages_status"),
        sa.CheckConstraint("page_index >= 0 AND attempt > 0", name="ck_drawing_recognition_pages_counts"),
    )
    op.create_index("ix_drawing_recognition_pages_claim", "drawing_recognition_pages", ["status", "lease_until"])
    op.create_index("ix_drawing_recognition_pages_cache_key", "drawing_recognition_pages", ["cache_key"])
    op.drop_constraint("ck_drawing_document_versions_origin", "drawing_document_versions", type_="check")
    op.create_check_constraint("ck_drawing_document_versions_origin", "drawing_document_versions", _ORIGINS.format(", 'recognition'"))


def downgrade() -> None:
    op.drop_constraint("ck_drawing_document_versions_origin", "drawing_document_versions", type_="check")
    op.create_check_constraint("ck_drawing_document_versions_origin", "drawing_document_versions", _ORIGINS.format(""))
    op.drop_table("drawing_recognition_pages")
    op.drop_table("drawing_recognition_runs")
