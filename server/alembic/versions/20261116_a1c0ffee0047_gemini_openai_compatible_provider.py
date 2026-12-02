"""Gemini OpenAI-compatible model configurations with key-based routing (task 11-16-gemini-openai-compatible-routing).

A ``gemini_openai_compatible`` configuration speaks Chat Completions at Google's OpenAI-compatible endpoint for official
Google keys and at the deployment's gateway (PARTROUTE_AI_GATEWAY_URL) for any other key
(app/ai/providers/gemini_routing.py). Additive: the provider check constraint gains the value; no row changes. The
downgrade refuses while such configurations exist (older code cannot read them), so nothing is lost silently.

Revision ID: a1c0ffee0047
Revises: a1c0ffee0046
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c0ffee0047"
down_revision = "a1c0ffee0046"
branch_labels = None
depends_on = None

_BEFORE = ("gemini", "openai", "openai_compatible")
_AFTER = (*_BEFORE, "gemini_openai_compatible")


def _providers(values):
    return "provider IN (" + ", ".join(repr(v) for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_model_configs_provider", "model_configs", type_="check")
    op.create_check_constraint("ck_model_configs_provider", "model_configs", _providers(_AFTER))


def downgrade() -> None:
    routed = op.get_bind().execute(
        sa.text("SELECT count(*) FROM model_configs WHERE provider = 'gemini_openai_compatible'")).scalar()
    if routed:
        raise RuntimeError("delete or convert the gemini_openai_compatible model configurations before downgrading")
    op.drop_constraint("ck_model_configs_provider", "model_configs", type_="check")
    op.create_check_constraint("ck_model_configs_provider", "model_configs", _providers(_BEFORE))
