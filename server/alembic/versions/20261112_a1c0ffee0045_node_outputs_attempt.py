"""The attempt that produced a node's outputs (BHD1 fresh-build remediation WP01, C01 / AC01).

A failed, reset or reclaimed attempt keeps the node's earlier outputs (resume and history downloads read them); this
column says which attempt recorded them, so a reader can tell the current value from a superseded one
(``engine.current_outputs``). Additive, nullable; nothing is cleared.

Backfill: a succeeded / waiting node's outputs are its current attempt's (only ``engine._record_success`` sets those
statuses); any other node's from the newest ``run_outputs.attempt`` recorded under one of its output ports (``outputs ?
output_key``, the same port); none recorded: NULL (unknown — never current, never "passed").

Revision ID: a1c0ffee0045
Revises: a1c0ffee0044
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0045"
down_revision = "a1c0ffee0044"
branch_labels = None
depends_on = None

BACKFILL = """
UPDATE node_runs n SET outputs_attempt = CASE
    WHEN n.status IN ('succeeded', 'waiting_human') THEN n.attempt
    ELSE (SELECT max(r.attempt) FROM run_outputs r WHERE r.node_run_id = n.id AND n.outputs ? r.output_key)
END
WHERE n.outputs_attempt IS NULL AND n.outputs <> '{}'::jsonb
"""


def upgrade() -> None:
    op.add_column("node_runs", sa.Column("outputs_attempt", sa.Integer(), nullable=True))
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_column("node_runs", "outputs_attempt")
