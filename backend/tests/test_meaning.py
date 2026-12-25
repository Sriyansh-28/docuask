"""Search by meaning: the vectors, the background job, and who can see them.

Most tests use a stand-in for the model that is quick and easy to follow. The ones
at the end need the real one (python -m app.embed).
"""

import threading
import time
from uuid import UUID

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient

import score
from app import background, db, embed, main
from app.background import Preparer, prepare_batch
from app.main import app
from app.parsing import tokenize
from app.store import cache
from tests.test_workspaces import Visitor

real_model_available = embed.available

TEXT = (
    "The pump is guaranteed for two years. "
    + "There is nothing to see on this page, so please move along. " * 40
    + "The filter must be cleaned with water every month."
)
SAME_MEANING = {"warranty": "guaranteed", "wash": "cleaned"}


class FakeModel:
    """One number per word, and two pairs of words with the same meaning."""

    def __init__(self):
        self.seen = []

    def passage(self, text):
        self.seen.append(text)
        return self.question(text)

    def question(self, text):
        vector = np.zeros(embed.DIMENSIONS)
        for word in tokenize(text):
            word = SAME_MEANING.get(word, word)
            vector[sum(map(ord, word)) % embed.DIMENSIONS] += 1
        return vector / np.linalg.norm(vector)


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(embed, "available", lambda: True)
    monkeypatch.setattr(embed, "get_embedder", lambda: fake)
    return fake


@pytest.fixture
def by_hand(monkeypatch):
    """No background job: the test decides when something is prepared."""
    added = []
    monkeypatch.setattr(main.preparer, "add", lambda *ids: added.append(ids))
    return added


def wait_until_prepared(visitor, document):
    for _ in range(400):
        state = visitor.http.get(f"/documents/{document}").json()
        if state["search"] == "meaning":
            return state
        time.sleep(0.025)
    pytest.fail(f"still {state}")


def test_keywords_until_it_is_prepared_and_then_meaning(model, by_hand):
    alice = Visitor(TEXT)
    document = UUID(alice.document)
    state = alice.http.get(f"/documents/{document}").json()
    assert (state["search"], state["prepared_chunks"]) == ("preparing", 0)
    first = alice.ask(document.hex, "How long is the warranty?").json()
    assert first["sources"][0]["score"] is None and document in cache

    while prepare_batch(alice.workspace, document):
        pass
    state = alice.http.get(f"/documents/{document}").json()
    assert (state["search"], state["prepared_chunks"]) == ("meaning", state["num_chunks"])
    assert document not in cache

    # "warranty" isn't in the text. Only the meaning leads to "guaranteed".
    answer = alice.ask(alice.document, "warranty").json()
    assert "two years" in answer["sources"][0]["text"]
    assert 0 < answer["sources"][0]["score"] <= 1


def test_the_background_job_finishes_by_itself(model):
    alice = Visitor(TEXT)
    state = wait_until_prepared(alice, alice.document)
    assert state["prepared_chunks"] == state["num_chunks"] == 3


def test_it_goes_on_after_a_restart_without_doing_anything_twice(model, by_hand, monkeypatch):
    monkeypatch.setattr(background, "BATCH", 1)
    alice = Visitor(TEXT)
    assert prepare_batch(alice.workspace, UUID(alice.document))
    assert len(model.seen) == 1
    # The server stops here. A new one knows nothing, until the page asks.
    after_restart = Preparer()
    monkeypatch.setattr(main, "preparer", after_restart)
    try:
        wait_until_prepared(alice, alice.document)
    finally:
        after_restart.stop()
    assert len(model.seen) == len(set(model.seen)) == 3


def test_a_long_document_does_not_block_a_short_one(model, monkeypatch):
    order = []

    def one_batch(workspace_id, document_id):
        order.append(document_id)
        return order.count(document_id) < (3 if document_id == "long" else 1)

    monkeypatch.setattr(background, "prepare_batch", one_batch)
    preparer = Preparer()
    with preparer._changed:  # both are waiting before it starts
        preparer.add("w", "long")
        preparer.add("w", "short")
        preparer.add("w", "long")
    for _ in range(200):
        if len(order) == 4:
            break
        time.sleep(0.01)
    preparer.stop()
    assert order == ["long", "short", "long", "long"]


def test_a_failing_model_leaves_the_keyword_search(model, monkeypatch):
    def broken(text):
        raise RuntimeError("out of memory")

    monkeypatch.setattr(model, "passage", broken)
    alice = Visitor(TEXT)
    for _ in range(3):
        assert alice.ask(alice.document, "How is the filter cleaned?").status_code == 200
    monkeypatch.undo()


def test_a_document_deleted_while_it_is_being_prepared(model, by_hand):
    alice = Visitor(TEXT)

    def delete_it(text):
        alice.http.delete(f"/documents/{alice.document}")
        return FakeModel().question(text)

    model.passage = delete_it
    prepare_batch(alice.workspace, UUID(alice.document))  # saves nothing, and doesn't fail
    assert not prepare_batch(alice.workspace, UUID(alice.document))


def test_a_language_the_model_does_not_know_is_never_prepared(model, by_hand):
    alice = Visitor("वारंटी दो साल तक चलती है। फ़िल्टर हर महीने बदलें।")
    state = alice.http.get(f"/documents/{alice.document}").json()
    assert state["search"] == "keywords"
    assert "दो साल" in alice.ask(alice.document, "वारंटी कितने साल?").json()["answer"]
    assert model.seen == [] and by_hand == []


def test_stop_ends_the_thread():
    preparer = Preparer()
    preparer.add("w", "d")
    thread = preparer._thread
    preparer.stop()
    assert not thread.is_alive()
    assert threading.active_count() < 50


# --- one visitor and another ---


def test_nobody_else_can_search_or_change_vectors(model, by_hand, app_url, admin):
    alice, bob = Visitor(TEXT), Visitor("The bob is not the pump you want. " * 5)
    for visitor in (alice, bob):
        while prepare_batch(visitor.workspace, UUID(visitor.document)):
            pass
    question = model.question("guaranteed")
    assert db.search_by_meaning(alice.workspace, UUID(alice.document), question, 5)
    assert db.search_by_meaning(bob.workspace, UUID(alice.document), question, 5) == []
    assert db.unprepared_chunks(bob.workspace, UUID(alice.document), 5) == {}
    assert bob.ask(alice.document).status_code == 404

    # The same without any filter: Postgres compares his passages only.
    with psycopg.connect(app_url) as conn:
        conn.execute("select set_config('app.workspace_id', %s, true)", (str(bob.workspace),))
        rows = conn.execute(
            "select workspace_id from chunks order by embedding <#> %s::vector",
            (db._vector(question),),
        ).fetchall()
        assert {row[0] for row in rows} == {bob.workspace}
        conn.execute("update chunks set embedding = null")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("update chunks set text = 'changed'")
    left = "select count(*) from chunks where embedding is null and workspace_id = %s"
    assert admin.execute(left, (alice.workspace,)).fetchone() == (0,)


# --- the real model ---

needs_model = pytest.mark.skipif(not real_model_available(), reason="python -m app.embed")


@pytest.fixture
def real_model(monkeypatch):
    monkeypatch.setattr(embed, "available", real_model_available)


@needs_model
def test_the_real_model_understands_other_words(real_model):
    alice = Visitor(
        "You need to be an adult. Currently, no lasers are approved for persons under 18. "
        + "The clinic is open from Monday to Friday and has a car park for the staff. " * 25
    )
    wait_until_prepared(alice, alice.document)
    reply = alice.ask(alice.document, "Can a teenager have the operation?").json()
    assert "under 18" in reply["sources"][0]["text"]


@needs_model
def test_postgres_finds_the_same_passages_as_the_scorer(real_model, by_hand):
    """eval/score.py compares vectors itself, so it can run without a database."""
    question = next(q for q in score.load_questions() if q.domain == "contracts")
    text = score.load_documents("contracts")[question.document]
    http = TestClient(app)
    reply = http.post("/documents", data={"text": text}).json()
    workspace, document = by_hand[0]
    vectors = score.Vectors()
    chunks = score.make_chunks({"a": text})
    assert reply["num_chunks"] == len(chunks)
    matrix = vectors.passages([c.text for c in chunks])
    db.save_embeddings(workspace, document, dict(enumerate(matrix)))

    asked = vectors.question(question.text)
    hits = db.search_by_meaning(workspace, document, asked, 10)
    closeness = matrix @ asked
    assert [h.position for h in hits] == np.argsort(-closeness, kind="stable")[:10].tolist()
    assert hits[0].score == pytest.approx(float(closeness.max()), abs=1e-5)
    assert hits[0].chunk.text == chunks[hits[0].position].text
    vectors.save()
