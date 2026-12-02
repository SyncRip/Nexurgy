"""Scope contract of a part (task 11-11 WP06, AC21): the versioned, item-level authorization of what a reconstruction
keeps, estimates or omits, and its head for the save's compare-and-set.

Additive: a nullable JSONB column; NULL (every existing part) means no contract — strict scope, as before.

Revision ID: a1c0ffee0044
Revises: a1c0ffee0043
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a1c0ffee0044"
down_revision = "a1c0ffee0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("parts", sa.Column("scope_contract", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("parts", "scope_contract")
