"""A real Postgres for the tests, because row-level security can't be faked.

CI passes TEST_DATABASE_URL, the address of a superuser in an empty database
server. Without it, a small Postgres from pip is started.

The tables belong to a role without special rights, and the app logs in as its
own role. So the tests see the same walls as a visitor.
"""

import os
import tempfile
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app import db, embed
from app.background import preparer
from app.migrate import ROLE, migrate
from app.store import cache

OWNER = "docuask_test_owner"
PASSWORD = "only-for-tests-0123456789"


@pytest.fixture(scope="session")
def server_url():
    if url := os.getenv("TEST_DATABASE_URL"):
        yield url
        return
    import pixeltable_pgserver

    # Kept between runs: creating it takes 20 seconds, starting it takes two.
    # Two test runs at once each need their own.
    name = os.getenv("TEST_POSTGRES_NAME", "docuask-test-postgres")
    folder = Path(tempfile.gettempdir()) / name
    with pixeltable_pgserver.get_server(folder, cleanup_mode="stop") as server:
        with psycopg.connect(server.get_uri(), autocommit=True) as conn:
            # Don't wait for the disk. Losing test data in a crash is fine.
            conn.execute("alter system set fsync = off")
            conn.execute("alter system set synchronous_commit = off")
            conn.execute("select pg_reload_conf()")
        yield server.get_uri()


@pytest.fixture(scope="session")
def owner_url(server_url):
    """A fresh database with the tables in it. This is its owner's address."""
    name = f"docuask_test_{uuid4().hex[:8]}"
    with psycopg.connect(server_url, autocommit=True) as admin:
        # Left behind by a run that was stopped.
        for (old,) in admin.execute(
            "select datname from pg_database where datname like 'docuask_test_%'"
        ).fetchall():
            admin.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(old)))
        for role in (ROLE, OWNER):
            if admin.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
                admin.execute(sql.SQL("drop role {}").format(sql.Identifier(role)))
        admin.execute(
            sql.SQL("create role {} login createrole nosuperuser nobypassrls password {}").format(
                sql.Identifier(OWNER), PASSWORD
            )
        )
        admin.execute(
            sql.SQL("create database {} owner {}").format(
                sql.Identifier(name), sql.Identifier(OWNER)
            )
        )
    with psycopg.connect(make_conninfo(server_url, dbname=name), autocommit=True) as admin:
        # Plain Postgres only lets a superuser do this. Hosts such as Neon also
        # let the owner of the database.
        admin.execute("create extension vector")
    url = make_conninfo(server_url, dbname=name, user=OWNER, password=PASSWORD)
    assert migrate(url, PASSWORD), "nothing was created"
    yield url
    db.close()
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))
        for role in (ROLE, OWNER):
            admin.execute(sql.SQL("drop role {}").format(sql.Identifier(role)))


@pytest.fixture(scope="session")
def app_url(owner_url):
    return make_conninfo(owner_url, user=ROLE, password=PASSWORD)


@pytest.fixture(scope="session")
def admin(server_url, owner_url):
    """A superuser, who sees every row. For looking behind the app's back."""
    name = conninfo_to_dict(owner_url)["dbname"]
    with psycopg.connect(make_conninfo(server_url, dbname=name), autocommit=True) as conn:
        yield conn


@pytest.fixture(autouse=True)
def empty_database(admin, app_url, monkeypatch):
    """Every test starts without any workspace."""
    monkeypatch.setenv("DATABASE_URL", app_url)
    # Most tests search by keyword, so that they don't have to wait for the
    # model. test_meaning.py switches it on again.
    monkeypatch.setattr(embed, "available", lambda: False)
    preparer.stop()
    admin.execute("delete from workspaces")
    cache.clear()
