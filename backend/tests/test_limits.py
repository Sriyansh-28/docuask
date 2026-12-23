"""Memory limits that keep the app alive on a small server."""

import threading
import time

import numpy as np
from fastapi.testclient import TestClient

from app import generate, main, parsing
from app.main import app
from app.retrieval import MAX_TERMS, DocumentIndex
from app.store import DocumentStore

client = TestClient(app)


def test_document_with_too_much_text_is_refused(monkeypatch):
    monkeypatch.setattr(main, "MAX_TEXT_CHARS", 1000)
    assert client.post("/documents", data={"text": "word " * 200}).status_code == 201
    response = client.post("/documents", data={"text": "word " * 201})
    assert response.status_code == 413
    assert "1,000" in response.json()["detail"]


def test_pdf_reading_stops_once_the_limit_is_passed(monkeypatch):
    read = []

    class Page:
        def extract_text(self):
            read.append(1)
            return "x" * 100

    class Reader:
        is_encrypted = False
        pages = [Page() for _ in range(50)]

        def __init__(self, _):
            pass

    monkeypatch.setattr(parsing, "PdfReader", Reader)
    text = parsing.extract_pdf_text(b"", max_chars=250)
    assert len(read) == 3  # 300 characters is already past 250
    assert len(text) > 250  # so the caller can tell it was cut


def test_terms_are_capped_when_every_word_is_different():
    words = [f"w{i}" for i in range(MAX_TERMS + 5_000)]
    index = DocumentIndex([" ".join(words[i : i + 100]) for i in range(0, len(words), 100)])
    assert index._faiss.d == MAX_TERMS
    # A word outside the cap is still found, because BM25 keeps every term.
    missing = next(w for w in reversed(words) if w not in index._vectorizer.vocabulary_)
    assert missing in index.chunks[index.search(missing, k=1)[0][0]].split()


def test_two_questions_at_once_build_the_index_once(monkeypatch):
    built = []

    class SlowIndex(DocumentIndex):
        def __init__(self, chunks):
            built.append(1)
            time.sleep(0.2)
            super().__init__(chunks)

    monkeypatch.setattr(main, "DocumentIndex", SlowIndex)
    text = "The warranty lasts two years. Returns are free."
    doc_id = client.post("/documents", data={"text": text}).json()["document_id"]
    codes = []

    def ask():
        body = {"document_id": doc_id, "question": "How long is the warranty?"}
        codes.append(client.post("/ask", json=body).status_code)

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes == [200] * 4
    assert len(built) == 1


def test_store_drops_the_least_recently_used_document():
    store = DocumentStore(max_total_chars=250)
    first, second = store.add(["a"], 100), store.add(["b"], 100)
    store.get(first.id)
    third = store.add(["c"], 100)
    assert first.id in store and third.id in store
    assert second.id not in store


def test_store_always_keeps_the_newest_document():
    store = DocumentStore(max_total_chars=10)
    store.add(["a"], 5)
    big = store.add(["b"], 100)
    assert store.get(big.id) is big
    assert len(store) == 1


def test_index_is_built_in_float32():
    index = DocumentIndex(["the warranty lasts two years", "returns are free"])
    assert index._vectorizer.transform(["warranty"]).dtype == np.float32
    assert index.search("how long is the warranty", k=1)[0][0] == 0


def test_reasoning_effort_is_only_sent_to_models_that_have_it():
    assert generate._extra_body("openai/gpt-oss-120b") == {"reasoning_effort": "low"}
    assert generate._extra_body("some-other-model") == {}


def test_llm_request_and_empty_reply(monkeypatch):
    """A model that spends its budget on reasoning returns no text."""
    import types

    import openai

    sent = {}

    class FakeClient:
        def __init__(self, **_):
            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=self.create)
            )

        def create(self, **kwargs):
            sent.update(kwargs)
            message = types.SimpleNamespace(content=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    assert generate.generate_answer("question", ["passage"]) is None  # falls back
    assert sent["max_tokens"] == 1024
    assert sent["extra_body"] == generate._extra_body(generate._MODEL)
