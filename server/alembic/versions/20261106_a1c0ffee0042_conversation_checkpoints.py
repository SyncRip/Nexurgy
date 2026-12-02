"""Conversation checkpoints (11-05-conversation-checkpoints): per-turn checkpoints and message branches.

Additive: every existing message is on branch "main"; nothing is deleted by rewinds (restores are new versions).

Revision ID: a1c0ffee0042
Revises: a1c0ffee0041
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0042"
down_revision = "a1c0ffee0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ai_messages", sa.Column("branch_key", sa.String(40), server_default="main", nullable=False))
    op.add_column("ai_conversations", sa.Column("active_branch_key", sa.String(40), server_default="main", nullable=False))
    op.create_table(
        "ai_checkpoints",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("ai_conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_seq", sa.Integer(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), sa.ForeignKey("ai_operations.id", ondelete="SET NULL")),
        sa.Column("branch_key", sa.String(40), server_default="main", nullable=False),
        sa.Column("entries", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_ai_checkpoints_conversation_seq", "ai_checkpoints", ["conversation_id", "message_seq"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_ai_checkpoints_conversation_seq", table_name="ai_checkpoints")
    op.drop_table("ai_checkpoints")
    op.drop_column("ai_conversations", "active_branch_key")
    op.drop_column("ai_messages", "branch_key")
