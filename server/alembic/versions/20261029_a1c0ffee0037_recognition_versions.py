"""Drawing recognition: field records and the page ledger on drawing document versions.

Additive only: ``recognition`` (entity id -> field record) and ``recognition_pages`` (source page ledger) default to
empty for every existing version. Adding a column with a constant default rewrites no row, so the immutability
trigger of ``drawing_document_versions`` (a1c0ffee0017) stays in place and is never fired.

Revision ID: a1c0ffee0037
Revises: a1c0ffee0036
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0037"
down_revision = "a1c0ffee0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("drawing_document_versions",
                  sa.Column("recognition", postgresql.JSONB(), server_default="{}", nullable=False))
    op.add_column("drawing_document_versions",
                  sa.Column("recognition_pages", postgresql.JSONB(), server_default="[]", nullable=False))


def downgrade() -> None:
    op.drop_column("drawing_document_versions", "recognition_pages")
    op.drop_column("drawing_document_versions", "recognition")
