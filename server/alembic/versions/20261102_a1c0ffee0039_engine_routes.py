"""Multi-engine modeling: the project's CAD engine route choice.

Additive only: ``projects.engine_routes`` stays NULL for every existing project, which new requests read as auto / auto
(source ``default``). Requests and revisions keep the choice they froze; nothing is backfilled.

Revision ID: a1c0ffee0039
Revises: a1c0ffee0038
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0039"
down_revision = "a1c0ffee0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("engine_routes", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "engine_routes")
