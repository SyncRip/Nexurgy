"""Migration-job entry point with an execution-only, default-false rebuild flag.

The caller must stop and drain the API and verify a fresh backup before enabling
the flag. A rebuild affects only the public application schema and is atomic
with migrations and initialization; external blobs/resources are untouched.
"""

from __future__ import annotations

import os
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from .config import SERVER_DIR, get_settings
from .db import engine
from .seed import account_credentials, seed


def reset_requested(value: str | None) -> bool:
    if value in (None, "", "false"):
        return False
    if value == "true":
        return True
    raise ValueError("PARTROUTE_RESET_DATABASE must be exactly true or false.")


def migration_config(connection: Connection) -> Config:
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(SERVER_DIR / "alembic"))
    config.attributes["connection"] = connection
    return config


def _validate_reset_target(connection: Connection, expected_database: str | None) -> None:
    if connection.dialect.name != "postgresql":
        raise RuntimeError("Database rebuild requires PostgreSQL.")
    actual_database = connection.execute(text("SELECT current_database()")).scalar_one()
    if not expected_database or expected_database in {"postgres", "template0", "template1"} or actual_database != expected_database:
        raise RuntimeError("Database rebuild target does not match PARTROUTE_RESET_DATABASE_NAME.")
    allowed = connection.execute(text("""
        SELECT has_database_privilege(current_user, current_database(), 'CREATE')
           AND EXISTS (
               SELECT 1 FROM pg_namespace
               WHERE nspname = 'public'
                 AND pg_has_role(current_user, nspowner, 'USAGE')
           )
    """)).scalar_one()
    if not allowed:
        raise RuntimeError("Database rebuild requires ownership of the public schema and database CREATE privilege.")


def deploy_database(reset: bool = False) -> None:
    # Validate passwords before any transaction/schema change. Do not print the
    # configuration or let supplied values enter database error statements.
    settings = get_settings()
    account_credentials(settings)
    if reset and settings.seed_accounts_json is None:
        raise ValueError("Database rebuild requires the configured initial-account secret bundle.")
    expected_database = os.environ.get("PARTROUTE_RESET_DATABASE_NAME")
    if reset and (
        not expected_database
        or expected_database in {"postgres", "template0", "template1"}
        or make_url(settings.database_url).database != expected_database
    ):
        raise ValueError("Database rebuild target does not match PARTROUTE_RESET_DATABASE_NAME.")
    with engine().begin() as connection:
        if reset:
            _validate_reset_target(connection, expected_database)
            connection.execute(text("SET LOCAL search_path TO public"))
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        command.upgrade(migration_config(connection), "head")
        with Session(bind=connection, expire_on_commit=False) as session:
            seed(session=session)
            session.flush()
    print("Database rebuild, migration and initialization completed." if reset else "Database migration and initialization completed.")


def main() -> int:
    try:
        deploy_database(reset_requested(os.environ.get("PARTROUTE_RESET_DATABASE")))
    except Exception:
        # SQLAlchemy exceptions may include bound password hashes or a URL. Job
        # logs receive only a generic failure; the outer transaction rolls back.
        print("Database deployment failed; the database transaction was rolled back.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
