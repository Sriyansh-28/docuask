"""Everything the app reads from and writes to Postgres.

All of it happens inside ``workspace(...)``, a transaction that first tells
Postgres whose data this is. Row-level security (migrations/001) hides the rest.

The setting lasts for one transaction only. A longer one would stay on the
connection, and the next visitor who gets that connection from the pool would
see the wrong data.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID, uuid4

import numpy as np
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .answer import Hit
from .parsing import Chunk

logger = logging.getLogger("docuask")

# For one workspace in its 24 hours. They keep one visitor from using up the
# free server. Somebody who throws the cookie away gets a new workspace, so
# there is also a cap on the whole database (Neon's free one holds 1 GB).
MAX_UPLOADS = int(os.getenv("MAX_UPLOADS", "30"))
MAX_QUESTIONS = int(os.getenv("MAX_QUESTIONS", "100"))
MAX_WORKSPACE_CHARS = int(os.getenv("MAX_WORKSPACE_CHARS", "1200000"))
MAX_DATABASE_MB = int(os.getenv("MAX_DATABASE_MB", "800"))

_pool: ConnectionPool | None = None
_lock = threading.Lock()


class WorkspaceGone(Exception):
    """There is no such workspace, or its 24 hours are over."""


class LimitReached(Exception):
    """The message is shown to the visitor."""


class UnsafeRole(RuntimeError):
    """The app logged in with a role that row-level security doesn't stop."""


# --- connection ---------------------------------------------------------------


def _refuse_unsafe_role(conn: psycopg.Connection) -> None:
    """Neon's default role can bypass row-level security, and using it by
    mistake would look exactly like it works."""
    problem = conn.execute(
        """
        select case
            when r.rolsuper then 'is a superuser'
            when r.rolbypassrls then 'may bypass row-level security'
            when exists (
                select from pg_roles other
                where other.oid <> r.oid and (other.rolsuper or other.rolbypassrls)
                  and pg_has_role(r.oid, other.oid, 'member')
            ) then 'can become a role that bypasses row-level security'
            when exists (
                select from pg_class c
                where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p')
                  and pg_has_role(r.oid, c.relowner, 'member')
            ) then 'owns the tables'
        end
        from pg_roles r where r.rolname = current_user
        """
    ).fetchone()[0]
    if problem:
        raise UnsafeRole(
            f"The database role in DATABASE_URL {problem}, so one visitor could see another's "
            "documents. Log in as docuask_app instead (see app/migrate.py)."
        )


def get_pool() -> ConnectionPool:
    global _pool
    with _lock:
        if _pool is None:
            url = os.getenv("DATABASE_URL", "").strip()
            if not url:
                raise RuntimeError("DATABASE_URL is not set. See the README.")
            with psycopg.connect(url, connect_timeout=10) as conn:
                _refuse_unsafe_role(conn)
            _pool = ConnectionPool(
                url,
                min_size=0,  # a free database goes to sleep, so don't hold it open
                max_size=5,
                timeout=15,
                max_idle=60,
                check=ConnectionPool.check_connection,  # it may have slept since
                # A pooler hands out another server each time, where a statement
                # prepared earlier doesn't exist.
                kwargs={"prepare_threshold": None, "connect_timeout": 10},
                open=True,
            )
        return _pool


def close() -> None:
    global _pool
    with _lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def _transaction(workspace_id: UUID) -> Iterator[psycopg.Cursor]:
    with get_pool().connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("select set_config('app.workspace_id', %s, true)", (str(workspace_id),))
        yield cur


@contextmanager
def workspace(workspace_id: UUID | None) -> Iterator[psycopg.Cursor]:
    """A transaction that can only see one workspace."""
    if workspace_id is None:
        raise WorkspaceGone
    with _transaction(workspace_id) as cur:
        cur.execute(
            "select 1 from workspaces where id = %s and expires_at > now()", (workspace_id,)
        )
        if cur.fetchone() is None:
            raise WorkspaceGone
        yield cur


# --- workspaces ---------------------------------------------------------------


def _refuse_when_full(cur: psycopg.Cursor) -> None:
    cur.execute("select pg_database_size(current_database()) / 1048576 as mb")
    if cur.fetchone()["mb"] >= MAX_DATABASE_MB:
        raise LimitReached("The demo's storage is full. Please try again tomorrow.")


def create_workspace() -> UUID:
    workspace_id = uuid4()
    with _transaction(workspace_id) as cur:
        _refuse_when_full(cur)
        cur.execute("insert into workspaces (id) values (%s)", (workspace_id,))
    return workspace_id


def delete_expired() -> int:
    """Delete every workspace older than 24 hours, with all that is in it.

    There is no condition here on purpose. The app can't see other workspaces,
    and Postgres itself only lets it delete the expired ones.
    """
    with get_pool().connection() as conn:
        return conn.execute("delete from workspaces").rowcount


def count_upload(workspace_id: UUID | None) -> None:
    with workspace(workspace_id) as cur:
        _refuse_when_full(cur)
        cur.execute(
            "update workspaces set uploads = uploads + 1 where id = %s and uploads < %s",
            (workspace_id, MAX_UPLOADS),
        )
        if cur.rowcount == 0:
            raise LimitReached(f"You can upload {MAX_UPLOADS} documents a day.")


# --- documents ----------------------------------------------------------------


def add_document(
    workspace_id: UUID | None,
    chunks: list[Chunk],
    num_chars: int,
    filename: str | None,
    english: bool,
) -> UUID:
    with workspace(workspace_id) as cur:
        # One statement checks and adds, so two uploads at once can't both fit.
        cur.execute(
            "update workspaces set stored_chars = stored_chars + %(new)s"
            " where id = %(id)s and stored_chars + %(new)s <= %(max)s",
            {"new": num_chars, "id": workspace_id, "max": MAX_WORKSPACE_CHARS},
        )
        if cur.rowcount == 0:
            raise LimitReached("Your workspace is full. Delete a document first.")
        cur.execute(
            "insert into documents (workspace_id, filename, num_chars, num_chunks, english)"
            " values (%s, %s, %s, %s, %s) returning id",
            (workspace_id, filename, num_chars, len(chunks), english),
        )
        document_id = cur.fetchone()["id"]
        # Not COPY: Postgres doesn't allow it with row-level security.
        cur.execute(
            """
            insert into chunks (document_id, workspace_id, position,
                                first_page, last_page, start_char, end_char, text)
            select %s, %s, row.n - 1, row.first_page, row.last_page, row.s, row.e, row.text
            from unnest(%s::int[], %s::int[], %s::int[], %s::int[], %s::text[])
                with ordinality as row (first_page, last_page, s, e, text, n)
            """,
            (
                document_id,
                workspace_id,
                [c.first_page for c in chunks],
                [c.last_page for c in chunks],
                [c.start for c in chunks],
                [c.end for c in chunks],
                [c.text for c in chunks],
            ),
        )
        return document_id


# "prepared" is how many passages can already be searched by meaning.
_DOCUMENT = """id, filename, num_chars, num_chunks, english, created_at,
    (select count(embedding) from chunks
     where chunks.workspace_id = documents.workspace_id and document_id = documents.id
    ) as prepared"""


def list_documents(workspace_id: UUID | None) -> tuple[list[dict], datetime]:
    """The documents, newest first, and when they will be deleted."""
    with workspace(workspace_id) as cur:
        cur.execute("select expires_at from workspaces where id = %s", (workspace_id,))
        expires_at = cur.fetchone()["expires_at"]
        cur.execute(
            f"select {_DOCUMENT} from documents where workspace_id = %s"
            " order by created_at desc, id",
            (workspace_id,),
        )
        return cur.fetchall(), expires_at


def get_document(workspace_id: UUID | None, document_id: UUID) -> dict | None:
    with workspace(workspace_id) as cur:
        cur.execute(
            f"select {_DOCUMENT} from documents where workspace_id = %s and id = %s",
            (workspace_id, document_id),
        )
        return cur.fetchone()


def get_chunks(workspace_id: UUID | None, document_id: UUID) -> list[Chunk]:
    with workspace(workspace_id) as cur:
        cur.execute(
            "select text, start_char, end_char, first_page, last_page from chunks"
            " where workspace_id = %s and document_id = %s order by position",
            (workspace_id, document_id),
        )
        return [_chunk(row) for row in cur]


def _chunk(row: dict) -> Chunk:
    return Chunk(
        row["text"], row["start_char"], row["end_char"], row["first_page"], row["last_page"]
    )


def delete_document(workspace_id: UUID | None, document_id: UUID) -> bool:
    """Delete a document with its passages, questions and answers."""
    with workspace(workspace_id) as cur:
        cur.execute(
            "delete from documents where workspace_id = %s and id = %s returning num_chars",
            (workspace_id, document_id),
        )
        row = cur.fetchone()
        if row is None:
            return False
        cur.execute(
            "update workspaces set stored_chars = stored_chars - %s where id = %s",
            (row["num_chars"], workspace_id),
        )
        return True


# --- search by meaning --------------------------------------------------------


def _vector(values: np.ndarray) -> str:
    return "[" + ",".join(f"{value:.8g}" for value in values.tolist()) + "]"


def unprepared_chunks(workspace_id: UUID | None, document_id: UUID, limit: int) -> dict[int, str]:
    """The next passages that have no vector yet, by position."""
    with workspace(workspace_id) as cur:
        cur.execute(
            "select position, text from chunks"
            " where workspace_id = %s and document_id = %s and embedding is null"
            " order by position limit %s",
            (workspace_id, document_id, limit),
        )
        return {row["position"]: row["text"] for row in cur}


def save_embeddings(
    workspace_id: UUID | None, document_id: UUID, vectors: dict[int, np.ndarray]
) -> None:
    with workspace(workspace_id) as cur:
        cur.execute(
            """
            update chunks set embedding = new.embedding::vector
            from unnest(%s::int[], %s::text[]) as new (position, embedding)
            where workspace_id = %s and document_id = %s and chunks.position = new.position
            """,
            (list(vectors), [_vector(v) for v in vectors.values()], workspace_id, document_id),
        )


def search_by_meaning(
    workspace_id: UUID | None, document_id: UUID, question: np.ndarray, k: int
) -> list[Hit]:
    """The ``k`` passages that are closest to the question, best first.

    All vectors have length 1, so the inner product is the cosine similarity.
    pgvector's <#> gives it with a minus sign, because Postgres sorts upwards.
    """
    with workspace(workspace_id) as cur:
        cur.execute(
            """
            select position, text, start_char, end_char, first_page, last_page,
                   -(embedding <#> %(question)s::vector) as score
            from chunks
            where workspace_id = %(workspace)s and document_id = %(document)s
              and embedding is not null
            order by embedding <#> %(question)s::vector, position
            limit %(k)s
            """,
            {
                "question": _vector(question),
                "workspace": workspace_id,
                "document": document_id,
                "k": k,
            },
        )
        return [Hit(row["position"], _chunk(row), row["score"]) for row in cur]


# --- questions ----------------------------------------------------------------


def start_question(workspace_id: UUID | None, document_id: UUID) -> dict | None:
    """Count a question about a document and return the document, if there is one."""
    with workspace(workspace_id) as cur:
        cur.execute(
            f"select {_DOCUMENT} from documents where workspace_id = %s and id = %s",
            (workspace_id, document_id),
        )
        document = cur.fetchone()
        if document is None:
            return None
        cur.execute(
            "update workspaces set questions = questions + 1 where id = %s and questions < %s",
            (workspace_id, MAX_QUESTIONS),
        )
        if cur.rowcount == 0:
            raise LimitReached(f"You can ask {MAX_QUESTIONS} questions a day.")
        return document


def log_interaction(
    workspace_id: UUID | None, document_id: UUID, question: str, answer: str, latency_ms: int
) -> UUID | None:
    """Keep one question and its answer. None if the document was just deleted."""
    try:
        with workspace(workspace_id) as cur:
            cur.execute(
                "insert into interactions (workspace_id, document_id, question, answer, latency_ms)"
                " values (%s, %s, %s, %s, %s) returning id",
                (workspace_id, document_id, question, answer, latency_ms),
            )
            return cur.fetchone()["id"]
    except psycopg.errors.ForeignKeyViolation:
        return None


def set_feedback(workspace_id: UUID | None, interaction_id: UUID, feedback: str) -> bool:
    """Rate an answer. False if there is no such answer in this workspace."""
    with workspace(workspace_id) as cur:
        cur.execute(
            "update interactions set feedback = %s where workspace_id = %s and id = %s",
            (feedback, workspace_id, interaction_id),
        )
        return cur.rowcount > 0


def get_stats(workspace_id: UUID | None) -> dict[str, object]:
    """The numbers on the dashboard, for one workspace."""
    with workspace(workspace_id) as cur:
        cur.execute(
            """
            select count(*) as total,
                   round(percentile_cont(0.5) within group (order by latency_ms))::int as median,
                   count(*) filter (where feedback = 'up') as up,
                   count(*) filter (where feedback = 'down') as down
            from interactions where workspace_id = %s
            """,
            (workspace_id,),
        )
        totals = cur.fetchone()
        cur.execute(
            "select to_char(created_at at time zone 'UTC', 'YYYY-MM-DD') as date, count(*) as count"
            " from interactions where workspace_id = %s group by 1 order by 1",
            (workspace_id,),
        )
        return stats(**totals, days=cur.fetchall())


def stats(
    total: int = 0, median: int | None = None, up: int = 0, down: int = 0, days: list | None = None
) -> dict[str, object]:
    return {
        "total_questions": total,
        "median_latency_ms": median,
        "thumbs_up_rate": up / (up + down) if up + down else None,
        "thumbs_up": up,
        "thumbs_down": down,
        "questions_over_time": days or [],
    }
