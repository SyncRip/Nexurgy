"""Surface results (11-05-surface-body-lifecycle): model revisions say whether they are a solid or a surface.

Additive: every existing revision is a solid.

Revision ID: a1c0ffee0043
Revises: a1c0ffee0042
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0043"
down_revision = "a1c0ffee0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_revisions", sa.Column("body_kind", sa.String(10), server_default="solid", nullable=False))
    op.create_check_constraint("ck_model_revisions_body_kind", "model_revisions", "body_kind IN ('solid', 'surface')")


def downgrade() -> None:
    op.drop_constraint("ck_model_revisions_body_kind", "model_revisions", type_="check")
    op.drop_column("model_revisions", "body_kind")
