"""One visitor can never reach another visitor's documents.

The first part asks through the API. The second part takes the app's filters
away and talks to Postgres directly, as the app's own role.
"""

import threading
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from app import db, main, visitors
from app.main import app
from app.migrate import MIGRATIONS, ROLE, migrate
from app.store import cache
from tests.conftest import PASSWORD

SECRET = "The launch code is 4711. It must stay private."
TABLES = ("workspaces", "documents", "chunks", "interactions")


class Visitor:
    """A browser with its own cookies, one document and one question about it."""

    def __init__(self, text: str) -> None:
        self.http = TestClient(app)
        self.document = self.upload(text).json()["document_id"]
        self.interaction = self.ask(self.document).json()["interaction_id"]
        self.workspace = UUID(self.http.cookies[visitors.COOKIE].partition(".")[0])

    def upload(self, text: str):
        return self.http.post("/documents", data={"text": text})

    def ask(self, document: str, question: str = "What is the launch code?"):
        return self.http.post("/ask", json={"document_id": document, "question": question})


@pytest.fixture
def alice():
    return Visitor(SECRET)


@pytest.fixture
def bob():
    return Visitor("Filters must be replaced every 90 days.")


@pytest.fixture
def as_bob(app_url, bob):
    """The app's own role, in a transaction for Bob."""
    with psycopg.connect(app_url) as conn:
        conn.execute("select set_config('app.workspace_id', %s, true)", (str(bob.workspace),))
        yield conn
        conn.rollback()


@pytest.fixture(params=["as written", "filters removed"])
def queries(request, monkeypatch):
    """Runs a test twice. The second time every "workspace_id = ..." in the
    app's own queries is always true, as if somebody had forgotten it."""
    if request.param == "as written":
        yield
        return

    class Forgetful(psycopg.Cursor):
        def execute(self, query, *args, **kwargs):
            query = query.replace("workspace_id = %s", "(workspace_id = %s or true)")
            removed.append("or true" in query)
            return super().execute(query, *args, **kwargs)

    removed = []
    monkeypatch.setattr("psycopg.connection.Cursor", Forgetful)
    db.close()  # so that new connections use it
    yield
    db.close()
    assert any(removed)


# --- through the API ----------------------------------------------------------


def test_nobody_else_can_read_search_rate_or_delete(queries, alice, bob, monkeypatch):
    # Alice just asked, so her index is in memory. That must not help Bob.
    assert UUID(alice.document) in cache
    searched, search = [], main.answer_question
    monkeypatch.setattr(main, "answer_question", lambda *a: searched.append(a) or search(*a))
    for stranger in (bob.http, TestClient(app)):
        assert stranger.get(f"/documents/{alice.document}").status_code == 404
        body = {"document_id": alice.document, "question": "What is the launch code?"}
        reply = stranger.post("/ask", json=body)
        assert reply.status_code == 404 and "4711" not in reply.text
        rating = {"interaction_id": alice.interaction, "feedback": "down"}
        assert stranger.post("/feedback", json=rating).status_code == 404
        assert stranger.delete(f"/documents/{alice.document}").status_code == 404
        assert alice.document not in stranger.get("/documents").text
    assert searched == []  # nor did her text go to the search or to an LLM

    assert "4711" in alice.ask(alice.document).json()["answer"]
    assert alice.http.get("/stats").json()["thumbs_down"] == 0


def test_the_list_and_the_stats_are_your_own(queries, alice, bob):
    assert [d["document_id"] for d in bob.http.get("/documents").json()["documents"]] == [
        bob.document
    ]
    assert bob.http.get("/stats").json()["total_questions"] == 1
    nobody = TestClient(app)
    assert nobody.get("/documents").json() == {"documents": [], "expires_at": None}
    assert nobody.get("/stats").json()["total_questions"] == 0


def test_you_can_delete_your_own_document(alice, admin):
    assert alice.http.delete(f"/documents/{alice.document}").status_code == 204
    assert alice.ask(alice.document).status_code == 404
    assert UUID(alice.document) not in cache
    for table in ("documents", "chunks", "interactions"):
        assert admin.execute(f"select count(*) from {table}").fetchone() == (0,)


# --- without the app's filters ------------------------------------------------


def test_a_query_without_a_filter_only_finds_your_own_rows(alice, bob, as_bob, admin):
    for table in TABLES:
        column = "id" if table == "workspaces" else "workspace_id"
        everyone = admin.execute(f"select distinct {column} from {table}").fetchall()
        assert len(everyone) == 2, "the test needs rows of both visitors"
        assert as_bob.execute(f"select distinct {column} from {table}").fetchall() == [
            (bob.workspace,)
        ]
    assert as_bob.execute("select 1 from chunks where text like '%4711%'").fetchall() == []


def test_delete_and_update_without_a_filter_only_touch_your_own_rows(alice, bob, as_bob, admin):
    as_bob.execute("update interactions set feedback = 'down'")
    as_bob.execute("update workspaces set questions = 99")
    as_bob.execute("delete from chunks")
    as_bob.execute("delete from documents")
    as_bob.execute("delete from workspaces")
    as_bob.commit()
    left = admin.execute("select workspace_id, text from chunks").fetchall()
    assert left == [(alice.workspace, SECRET)]
    assert admin.execute("select feedback from interactions").fetchall() == [(None,)]
    rows = admin.execute("select id, questions from workspaces").fetchall()
    assert sorted(rows) == sorted([(alice.workspace, 1), (bob.workspace, 99)])


def test_without_a_workspace_there_is_nothing(alice, app_url):
    with psycopg.connect(app_url, autocommit=True) as conn:
        for table in TABLES:
            assert conn.execute(f"select * from {table}").fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into workspaces (id) values (%s)", (uuid4(),))


def test_the_workspace_is_forgotten_after_the_transaction(alice):
    """The next visitor gets the same connection from the pool."""
    with db.workspace(alice.workspace) as cur:
        used = cur.connection.info.backend_pid
        assert len(cur.execute("select * from chunks").fetchall()) == 1
    with db.get_pool().connection() as conn:
        assert conn.info.backend_pid == used
        assert conn.execute("select * from chunks").fetchall() == []


def test_nothing_can_be_put_into_another_workspace(alice, bob, as_bob):
    chunk = (
        "insert into chunks (document_id, workspace_id, position, start_char, end_char, text)"
        " values (%s, %s, 9, 0, 1, 'x')"
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_bob.transaction():
        as_bob.execute(chunk, (alice.document, alice.workspace))
    # With his own workspace the rules allow it. The foreign key doesn't.
    with pytest.raises(psycopg.errors.ForeignKeyViolation), as_bob.transaction():
        as_bob.execute(chunk, (alice.document, bob.workspace))


@pytest.mark.parametrize(
    "command",
    [
        "truncate chunks",  # would ignore row-level security
        "alter table chunks disable row level security",
        "drop policy own_rows on chunks",
        "create policy all_rows on chunks using (true)",
        "set role docuask_test_owner",
        "update workspaces set expires_at = now() + interval '1 year'",
        "update documents set workspace_id = workspace_id",
        "select * from schema_migrations",
    ],
)
def test_the_app_cannot_change_its_own_walls(as_bob, command):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_bob.execute(command)


def test_row_security_cannot_be_switched_off(alice, as_bob):
    as_bob.execute("set local row_security = off")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_bob.execute("select * from chunks")


def test_every_table_is_protected(admin):
    """Fails when somebody adds a table and forgets the rules."""
    rows = admin.execute(
        """
        select c.relname, c.relrowsecurity, c.relforcerowsecurity,
               exists (select from pg_policy p where p.polrelid = c.oid),
               has_table_privilege(%s, c.oid, 'select')
        from pg_class c
        where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p')
        """,
        (ROLE,),
    ).fetchall()
    assert {name for name, *_ in rows} == {*TABLES, "schema_migrations"}
    for name, enabled, forced, has_rules, app_can_read in rows:
        assert enabled, name
        assert (forced and has_rules) or not app_can_read, name


# --- the role -----------------------------------------------------------------


def test_the_app_refuses_a_role_that_can_see_everything(server_url, owner_url, admin, monkeypatch):
    name = psycopg.conninfo.conninfo_to_dict(owner_url)["dbname"]
    admin.execute("drop role if exists docuask_test_bypass, docuask_test_member")
    admin.execute(f"create role docuask_test_bypass login bypassrls password '{PASSWORD}'")
    admin.execute(f"create role docuask_test_member login password '{PASSWORD}'")
    admin.execute("grant docuask_test_bypass to docuask_test_member")
    try:
        db.close()
        for url, reason in (
            (make_conninfo(server_url, dbname=name), "superuser"),
            (owner_url, "owns"),
            (make_conninfo(owner_url, user="docuask_test_bypass"), "may bypass"),
            (make_conninfo(owner_url, user="docuask_test_member"), "can become"),
        ):
            monkeypatch.setenv("DATABASE_URL", url)
            with pytest.raises(db.UnsafeRole, match=reason):
                db.get_pool()
            with pytest.raises(db.UnsafeRole), TestClient(app):
                pass  # the server doesn't start
    finally:
        admin.execute("drop role docuask_test_bypass, docuask_test_member")


def test_migrating_again_changes_nothing(owner_url, alice):
    assert migrate(owner_url, PASSWORD) == []
    assert "4711" in alice.ask(alice.document).json()["answer"]
    assert [path.name for path in MIGRATIONS.glob("*.sql")]


# --- after 24 hours -----------------------------------------------------------


def _expire(admin, visitor):
    admin.execute(
        "update workspaces set expires_at = now() - interval '1 second' where id = %s",
        (visitor.workspace,),
    )


def test_a_workspace_lasts_24_hours(alice, admin):
    query = "select extract(epoch from expires_at - created_at) from workspaces"
    assert admin.execute(query).fetchone() == (24 * 60 * 60,)


def test_an_expired_workspace_is_closed_before_it_is_cleaned_up(alice, admin):
    _expire(admin, alice)
    assert alice.http.get(f"/documents/{alice.document}").status_code == 404
    assert alice.ask(alice.document).status_code == 404
    assert alice.http.get("/documents").json()["documents"] == []

    # A new upload starts a new workspace, without the old document.
    assert alice.upload("Something new.").status_code == 201
    assert len(alice.http.get("/documents").json()["documents"]) == 1


def test_the_cleanup_deletes_everything_expired_and_nothing_else(alice, bob, admin):
    _expire(admin, alice)
    main.delete_expired()
    for table in TABLES:
        column = "id" if table == "workspaces" else "workspace_id"
        assert admin.execute(f"select distinct {column} from {table}").fetchall() == [
            (bob.workspace,)
        ]
    assert UUID(alice.document) not in cache


def test_the_cleanup_runs_when_the_server_starts(alice, admin):
    _expire(admin, alice)
    with TestClient(app):
        for _ in range(100):
            if admin.execute("select count(*) from workspaces").fetchone() == (0,):
                return
            threading.Event().wait(0.05)
    pytest.fail("still there")


# --- the cookie ---------------------------------------------------------------


def test_the_cookie_is_out_of_reach_for_scripts_and_other_sites():
    reply = TestClient(app).post("/documents", data={"text": "Hello there."})
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=86400" in cookie
    assert "secure" not in cookie  # plain http, on your own machine

    https = {"x-forwarded-proto": "https"}
    reply = TestClient(app).post("/documents", data={"text": "Hello there."}, headers=https)
    assert "secure" in reply.headers["set-cookie"].lower()


def test_a_cookie_we_did_not_sign_is_worth_nothing(alice, bob):
    signature = bob.http.cookies[visitors.COOKIE].partition(".")[2]
    for forged in (
        str(alice.workspace),
        f"{alice.workspace}.",
        f"{alice.workspace}.{signature}",
        f"{alice.workspace}.{'0' * 64}",
        "nonsense",
        ".",
    ):
        http = TestClient(app, cookies={visitors.COOKIE: forged})
        assert http.get(f"/documents/{alice.document}").status_code == 404, forged


def test_a_failed_upload_does_not_start_a_new_workspace_each_time(admin):
    http = TestClient(app)
    for _ in range(3):
        assert http.post("/documents", data={"text": "!!!"}).status_code == 400
    assert admin.execute("select uploads from workspaces").fetchall() == [(3,)]


# --- limits -------------------------------------------------------------------


def test_uploads_are_limited(alice, bob, monkeypatch):
    monkeypatch.setattr(db, "MAX_UPLOADS", 2)
    assert alice.upload("Second.").status_code == 201
    reply = alice.upload("Third.")
    assert reply.status_code == 429 and "2 documents a day" in reply.json()["detail"]
    assert bob.upload("Second.").status_code == 201  # everybody has their own limit


def test_questions_are_limited_and_deleting_gives_none_back(alice, monkeypatch):
    monkeypatch.setattr(db, "MAX_QUESTIONS", 2)
    second = alice.upload("Another one.").json()["document_id"]
    assert alice.ask(alice.document).status_code == 200
    alice.http.delete(f"/documents/{alice.document}")
    reply = alice.ask(second)
    assert reply.status_code == 429 and "2 questions a day" in reply.json()["detail"]


def test_storage_is_limited_and_deleting_makes_room(alice, monkeypatch):
    monkeypatch.setattr(db, "MAX_WORKSPACE_CHARS", len(SECRET) + 10)
    reply = alice.upload("Eleven char")
    assert reply.status_code == 429 and "full" in reply.json()["detail"]
    alice.http.delete(f"/documents/{alice.document}")
    assert alice.upload("Eleven char").status_code == 201


def test_uploads_at_the_same_time_cannot_both_take_the_last_room(alice, admin, monkeypatch):
    monkeypatch.setattr(db, "MAX_WORKSPACE_CHARS", len(SECRET) + 10)
    codes = []
    threads = [
        threading.Thread(target=lambda: codes.append(alice.upload("Ten chars.").status_code))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [201, 429, 429, 429]


def test_a_full_database_takes_no_more(admin, monkeypatch):
    monkeypatch.setattr(db, "MAX_DATABASE_MB", 0)
    reply = TestClient(app).post("/documents", data={"text": "Hello there."})
    assert reply.status_code == 429 and "full" in reply.json()["detail"]
    # Not even an empty workspace, or it would go on growing without a cookie.
    assert admin.execute("select count(*) from workspaces").fetchone() == (0,)


# --- when things go wrong -----------------------------------------------------


def test_a_document_deleted_while_it_is_being_asked_about(alice, monkeypatch):
    def slow(*args):
        alice.http.delete(f"/documents/{alice.document}")
        return main_answer(*args)

    main_answer = main.answer_question
    monkeypatch.setattr(main, "answer_question", slow)
    assert alice.ask(alice.document).status_code == 404


def test_no_database_gives_a_clear_message(alice, app_url, monkeypatch):
    db.close()
    monkeypatch.setenv("DATABASE_URL", make_conninfo(app_url, port=1))
    reply = alice.ask(alice.document)
    assert reply.status_code == 503 and "try again" in reply.json()["detail"]
    with TestClient(app) as http:  # it still starts, the database may only be asleep
        assert http.get("/health").status_code == 200
