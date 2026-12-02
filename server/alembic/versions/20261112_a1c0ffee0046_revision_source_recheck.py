"""Model revisions saved from a rechecked definition candidate (BHD1 fresh-build remediation WP07, C30 / AC27-P3).

An assembly definition that failed only because the checker could not evaluate it keeps its candidate STEP; once a
recheck of those stored bytes passes, the candidate is saved as a part revision with source ``recheck``. Additive: the
source check constraint gains the value; no row changes.

Revision ID: a1c0ffee0046
Revises: a1c0ffee0045
"""

from alembic import op

revision = "a1c0ffee0046"
down_revision = "a1c0ffee0045"
branch_labels = None
depends_on = None


def _sources(values):
    return "source IN (" + ", ".join(repr(v) for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_model_revisions_source", "model_revisions", type_="check")
    op.create_check_constraint("ck_model_revisions_source", "model_revisions",
                               _sources(("manual", "ai", "import", "copy", "recheck")))


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM model_revisions WHERE source = 'recheck') THEN
            RAISE EXCEPTION 'Cannot downgrade: revisions saved from a rechecked candidate must be preserved';
        END IF;
    END $$""")
    op.drop_constraint("ck_model_revisions_source", "model_revisions", type_="check")
    op.create_check_constraint("ck_model_revisions_source", "model_revisions", _sources(("manual", "ai", "import", "copy")))
