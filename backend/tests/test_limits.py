"""Memory limits that keep the app alive on a small server."""

import io
import threading
import time
from uuid import uuid4

import numpy as np
from fastapi.testclient import TestClient

from app import main, parsing
from app.main import app
from app.parsing import Chunk
from app.retrieval import MAX_TERMS, DocumentIndex
from app.store import IndexCache, IndexedDocument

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
    text = parsing.extract_pdf_text(io.BytesIO(), max_chars=250)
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


def _indexed(num_chars: int) -> IndexedDocument:
    return IndexedDocument([Chunk("text", 0, num_chars)], index=None)


def test_cache_drops_the_least_recently_used_document():
    cache = IndexCache(max_total_chars=250)
    first, second, third = uuid4(), uuid4(), uuid4()
    cache.put(first, _indexed(100))
    cache.put(second, _indexed(100))
    cache.get(first)
    cache.put(third, _indexed(100))
    assert first in cache and third in cache
    assert second not in cache


def test_cache_always_keeps_the_newest_document():
    cache = IndexCache(max_total_chars=10)
    cache.put(uuid4(), _indexed(5))
    big, document = uuid4(), _indexed(100)
    cache.put(big, document)
    assert cache.get(big) is document
    assert len(cache) == 1


def test_old_indexes_are_dropped_before_a_new_one_is_built(monkeypatch):
    """Building is the moment that needs the most memory."""
    monkeypatch.setattr(main.cache, "max_total_chars", 100)
    held = []

    class Index(DocumentIndex):
        def __init__(self, chunks):
            held.append(len(main.cache))
            super().__init__(chunks)

    monkeypatch.setattr(main, "DocumentIndex", Index)
    for _ in range(4):
        text = "The warranty lasts two years, not one."  # two of these fit
        doc_id = client.post("/documents", data={"text": text}).json()["document_id"]
        body = {"document_id": doc_id, "question": "How long is the warranty?"}
        assert client.post("/ask", json=body).status_code == 200
    assert held == [0, 1, 1, 1]


def test_index_is_built_in_float32():
    index = DocumentIndex(["the warranty lasts two years", "returns are free"])
    assert index._vectorizer.transform(["warranty"]).dtype == np.float32
    assert index.search("how long is the warranty", k=1)[0][0] == 0


def test_only_one_pdf_is_read_at_a_time(monkeypatch):
    """Reading a PDF can need far more memory than its text."""
    running, most = [], []

    def slow_read(file, max_chars):
        running.append(1)
        most.append(len(running))
        time.sleep(0.1)
        running.pop()
        return "The warranty lasts two years."

    monkeypatch.setattr(main, "extract_pdf_text", slow_read)
    codes = []

    def upload():
        files = {"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}
        codes.append(client.post("/documents", files=files).status_code)

    threads = [threading.Thread(target=upload) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes == [201] * 4
    assert max(most) == 1
