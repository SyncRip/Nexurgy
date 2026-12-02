"""Prompt enhancer (11-05-prompt-enhancer): enhancement/1 records, for provenance and evaluation.

Revision ID: a1c0ffee0041
Revises: a1c0ffee0040
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0041"
down_revision = "a1c0ffee0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_enhancements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("original", sa.Text(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("accepted", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_ai_enhancements_conversation_id", "ai_enhancements", ["conversation_id"])


def downgrade() -> None:
    op.drop_index("ix_ai_enhancements_conversation_id", table_name="ai_enhancements")
    op.drop_table("ai_enhancements")
