"""Create or update the tables, and the role that the app logs in with.

    python -m app.migrate

Needs two settings that the running app should never get:

    OWNER_DATABASE_URL  the database owner's address (on Neon: not the pooled one)
    APP_DB_PASSWORD     the password to give the app's role, docuask_app

The app itself only gets DATABASE_URL, which logs in as docuask_app. So a hole
in the app can't switch the protection off. Running this again is harmless.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

MIGRATIONS = Path(__file__).parent / "migrations"
ROLE = "docuask_app"
_LOCK = 4_071_982  # any number, but always the same one


def migrate(owner_url: str, app_password: str) -> list[str]:
    """Apply what is missing, all or nothing, and return the names."""
    with psycopg.connect(owner_url) as conn:
        # Two of these at once would both try to create the same tables.
        conn.execute("select pg_advisory_xact_lock(%s)", (_LOCK,))
        exists = conn.execute("select 1 from pg_roles where rolname = %s", (ROLE,)).fetchone()
        conn.execute(
            sql.SQL("{} role {} login password {}").format(
                sql.SQL("alter" if exists else "create"), sql.Identifier(ROLE), app_password
            )
        )
        conn.execute(
            "create table if not exists schema_migrations"
            " (name text primary key, applied_at timestamptz not null default now())"
        )
        # No rules and no rights: the app can't see this table at all.
        conn.execute("alter table schema_migrations enable row level security")
        done = {name for (name,) in conn.execute("select name from schema_migrations")}
        new = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name not in done]
        for path in new:
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations (name) values (%s)", (path.name,))
        return [path.name for path in new]


def main() -> None:
    try:
        owner_url, password = os.environ["OWNER_DATABASE_URL"], os.environ["APP_DB_PASSWORD"]
    except KeyError as missing:
        sys.exit(f"Set {missing.args[0]} first. See the top of app/migrate.py.")
    applied = migrate(owner_url, password)
    print("Applied:", ", ".join(applied) or "nothing new")


if __name__ == "__main__":
    main()
