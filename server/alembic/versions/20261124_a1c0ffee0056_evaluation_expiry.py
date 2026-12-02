"""Expiry of evaluation details (scoring E6, task 11-18-scoring-expiry-and-rules, design §10, §11).

One change: ``ck_eval_exports_kind`` is rebuilt with a third kind, ``redo_not_run`` (12 characters; the column is
String(20) since a1c0ffee0055): the hourly export's file of redo jobs that ended ``not_run`` for a reason the scoreboard
counts as availability, so that availability survives a database reset (design §10). Nothing else: the expiry columns
(``eval_subjects.details_expire_at`` / ``details_deleted_at``, a1c0ffee0053) and the settings (``detail_days``,
``expiry_dry_run``, E2) exist.

The value lists are copied as literals and never imported from ``app.models`` (``tests/test_eval_expiry_migration.py``
pins them). Additive: an older image never writes the new kind. The downgrade is for development: it deletes the
``redo_not_run`` export rows (the narrower CHECK could not hold them; their files stay under ``eval-scores/not-run/`` for
a reload), then rebuilds the CHECK.

Revision ID: a1c0ffee0056
Revises: a1c0ffee0055
"""

from alembic import op

revision = "a1c0ffee0056"
down_revision = "a1c0ffee0055"
branch_labels = None
depends_on = None

#: ck_eval_exports_kind before (a1c0ffee0055) and after this revision
_OLD_EXPORT_KINDS = ("scores", "reviewer_tests")
_EXPORT_KINDS = ("scores", "reviewer_tests", "redo_not_run")


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint("ck_eval_exports_kind", "eval_exports", type_="check")
    op.create_check_constraint("ck_eval_exports_kind", "eval_exports", _in("kind", _EXPORT_KINDS))


def downgrade() -> None:
    op.execute(f"DELETE FROM eval_exports WHERE NOT ({_in('kind', _OLD_EXPORT_KINDS)})")  # development only (docstring)
    op.drop_constraint("ck_eval_exports_kind", "eval_exports", type_="check")
    op.create_check_constraint("ck_eval_exports_kind", "eval_exports", _in("kind", _OLD_EXPORT_KINDS))
