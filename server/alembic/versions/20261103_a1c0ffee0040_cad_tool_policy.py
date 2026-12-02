"""Unified CAD modeling: the project's CAD tool policy replaces its generation / refinement route choice.

``projects.cad_tools`` = ``{"v": 2, "preferred_tool", "allowed_tools", "source": "migrated", "migration": {"from",
"status"}}`` for every project that had chosen routes (app/cad/tool_policy.migrate_routes states the same mapping):
auto / auto is ``equivalent``; a generation pin, or an ``ocp`` refinement pin, becomes that tool as the preference with
every tool allowed (``pin_to_preference``: the stage-scoped lock has no equivalent); a ``native_cpp`` refinement
pin is ``native_retired``. Requests refuse both statuses until the project's CAD tools are saved again. Projects that never chose stay NULL (the default policy). The
route column is dropped; requests and revisions keep the choice they froze (their history is not rewritten).

Downgrade restores the original route choice from ``migration.from``; a policy set after the upgrade keeps only its
preferred tool, as the generation route (an ``allowed_tools`` limit has no form in the retired choice).

Revision ID: a1c0ffee0040
Revises: a1c0ffee0039
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1c0ffee0040"
down_revision = "a1c0ffee0039"
branch_labels = None
depends_on = None

TOOLS = ("cadquery", "build123d", "ocp")


def _migrate(v1: dict) -> dict:
    gen, ref = v1.get("generation") or "auto", v1.get("refinement") or "auto"
    preferred = gen if gen in TOOLS else ref if ref in TOOLS else "auto"
    status = "equivalent" if gen == ref == "auto" else "native_retired" if ref == "native_cpp" else "pin_to_preference"
    return {"v": 2, "preferred_tool": preferred, "allowed_tools": list(TOOLS), "source": "migrated",
            "migration": {"from": {"generation": gen, "refinement": ref}, "status": status}}


def upgrade() -> None:
    op.add_column("projects", sa.Column("cad_tools", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(sa.text("select id, engine_routes from projects where engine_routes is not null")).fetchall()
    for pid, routes in rows:
        conn.execute(sa.text("update projects set cad_tools = cast(:v as jsonb) where id = :id"),
                     {"v": json.dumps(_migrate(routes)), "id": pid})
    op.drop_column("projects", "engine_routes")


def downgrade() -> None:
    op.add_column("projects", sa.Column("engine_routes", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    conn = op.get_bind()
    rows = conn.execute(sa.text("select id, cad_tools from projects where cad_tools is not null")).fetchall()
    for pid, tools in rows:
        old = (tools.get("migration") or {}).get("from") or {
            "generation": tools.get("preferred_tool") or "auto", "refinement": "auto"}
        conn.execute(sa.text("update projects set engine_routes = cast(:v as jsonb) where id = :id"),
                     {"v": json.dumps(old), "id": pid})
    op.drop_column("projects", "cad_tools")
