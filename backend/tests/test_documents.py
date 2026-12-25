"""Tests for the upload & parse flow (Session 2).

Covers the happy path (raw text) and, per the acceptance criteria, the
parse-failure paths: non-PDF files, broken PDFs, password-protected PDFs,
empty input, and oversize input.
"""

import io
import json
import re

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app import main
from app.main import MAX_UPLOAD_BYTES, app
from app.parsing import PAGE_BREAK, chunk_document, chunk_text
from smoke import make_pdf

client = TestClient(app)


def _encrypted_pdf_bytes(password: str = "secret") -> bytes:
    """Build a small, password-protected PDF in memory."""
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    # RC4 avoids a hard dependency on the `cryptography` package in CI.
    writer.encrypt(user_password=password, algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_create_document_from_text():
    body = "DocuAsk turns a document into a searchable index. " * 40
    response = client.post("/documents", data={"text": body})
    assert response.status_code == 201
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["num_chunks"] >= 1
    assert payload["num_chars"] == len(body)
    assert payload["filename"] is None

    # The returned id resolves to a stored document.
    fetched = client.get(f"/documents/{payload['document_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["document_id"] == payload["document_id"]


def test_empty_text_is_rejected():
    response = client.post("/documents", data={"text": "   "})
    assert response.status_code == 400
    assert "detail" in response.json()


def test_missing_input_is_rejected():
    response = client.post("/documents")
    assert response.status_code == 400


def test_non_pdf_file_is_rejected():
    response = client.post(
        "/documents",
        files={"file": ("notes.png", b"\x89PNG\r\n", "image/png")},
    )
    assert response.status_code == 415
    assert "PDF" in response.json()["detail"]


def test_broken_pdf_is_rejected():
    # A .pdf name but garbage bytes — pypdf cannot read it.
    response = client.post(
        "/documents",
        files={"file": ("broken.pdf", b"this is definitely not a pdf", "application/pdf")},
    )
    assert response.status_code == 400
    assert "PDF" in response.json()["detail"]


def test_encrypted_pdf_is_rejected():
    response = client.post(
        "/documents",
        files={"file": ("secret.pdf", _encrypted_pdf_bytes(), "application/pdf")},
    )
    assert response.status_code == 400
    assert "password" in response.json()["detail"].lower()


def test_oversize_text_is_rejected():
    huge = "a" * (MAX_UPLOAD_BYTES + 1)
    response = client.post("/documents", data={"text": huge})
    assert response.status_code == 413


def test_unknown_document_returns_404():
    response = client.get("/documents/does-not-exist")
    assert response.status_code == 404


def _upload_pdf(data: bytes):
    return client.post("/documents", files={"file": ("a.pdf", data, "application/pdf")})


def test_text_is_read_from_every_page_of_a_pdf():
    pages = ["The warranty lasts 24 months.", "Filters must be replaced every 90 days."]
    response = _upload_pdf(make_pdf(pages))
    assert response.status_code == 201
    assert response.json()["num_chars"] == len("\n".join(pages))

    document_id = response.json()["document_id"]
    question = {"document_id": document_id, "question": "How often are filters replaced?"}
    assert "90 days" in client.post("/ask", json=question).json()["sources"][0]["text"]


@pytest.mark.parametrize(
    "damage",
    [
        (b"/F1 3 0 R", b"/F1 99 0 R"),  # the font is missing
        (b"/Length", b"/Filter /Nonsense /Length"),  # an unknown kind of compression
        (b"/Pages 2 0 R", b"/Pages 7     "),  # the page list is a number
    ],
)
def test_damaged_pdf_never_causes_a_server_error(damage):
    response = _upload_pdf(make_pdf(["The warranty lasts 24 months."]).replace(*damage))
    # Reading what is left is fine too. Crashing is not.
    assert response.status_code in (201, 400), response.text
    if response.status_code == 400:
        assert "PDF" in response.json()["detail"]


def test_text_without_a_single_word_is_refused():
    response = client.post("/documents", data={"text": "!!! ??? ... ---"})
    assert response.status_code == 400
    assert "text" in response.json()["detail"]


def test_length_limit_counts_characters_not_bytes():
    """The web page sends multipart forms, which cap one field at 1 MB by default."""
    text = "वारंटी " * 60_000  # 420,000 characters, 1.1 MB
    response = client.post("/documents", files={"text": (None, text)})
    assert response.status_code == 201, response.text
    assert response.json()["num_chars"] == len(text)


# --- pages and positions ---


def _source(data: bytes, question: str) -> dict:
    document_id = _upload_pdf(data).json()["document_id"]
    return client.post("/ask", json={"document_id": document_id, "question": question}).json()


def test_a_source_knows_its_page():
    filler = "Nothing to see here, please move along. " * 40  # longer than one passage
    data = make_pdf(["", filler, filler, "The warranty lasts 24 months.", filler])
    source = _source(data, "How long is the warranty?")
    assert "24 months" in source["sources"][0]["text"]
    assert source["sources"][0]["first_page"] <= 4 <= source["sources"][0]["last_page"]
    assert source["sources"][0]["first_page"] >= 3  # the empty first page was counted


def test_pasted_text_has_no_pages():
    text = "First page.\fSecond page."
    document_id = client.post("/documents", data={"text": text}).json()["document_id"]
    body = {"document_id": document_id, "question": "Second?"}
    assert client.post("/ask", json=body).json()["sources"][0]["first_page"] is None


@pytest.mark.parametrize("empty", [[], [0], [1], [0, 1, 4], [4]])
def test_chunks_point_to_the_right_place(empty):
    pages = ["" if n in empty else f"page{n}  \n word " * 90 for n in range(5)]
    whole = " ".join("\n".join(pages).split())
    chunks = chunk_document(PAGE_BREAK.join(pages), has_pages=True)
    assert [c.text for c in chunks] == chunk_text("\n".join(pages))
    for chunk in chunks:
        assert whole[chunk.start : chunk.end] == chunk.text
        # Every page named in the passage is in its range, and the ends are exact.
        named = [int(n) for n in re.findall(r"page(\d)", chunk.text)]
        assert chunk.first_page <= named[0] + 1
        assert (chunk.first_page, chunk.last_page) == (named[0] + 1, named[-1] + 1)


def test_characters_a_database_cannot_hold(monkeypatch):
    bad = "The warranty\x00 lasts 24\ud800 months."
    monkeypatch.setattr(main, "extract_pdf_text", lambda *_: bad)
    document_id = _upload_pdf(b"%PDF-1.4").json()["document_id"]
    # As escapes, the way a browser would send them.
    body = json.dumps({"document_id": document_id, "question": "The\x00 warranty\ud800?"})
    reply = client.post("/ask", content=body, headers={"content-type": "application/json"})
    assert reply.status_code == 422, reply.text
    body = json.dumps({"document_id": document_id, "question": "The\x00 warranty?"})
    reply = client.post("/ask", content=body, headers={"content-type": "application/json"})
    assert "warranty" in reply.json()["sources"][0]["text"]

    reply = client.post("/documents", data={"text": "The filter\x00 is blue."})
    assert reply.status_code == 201


def test_odd_ids_are_simply_not_found():
    for odd in ("does-not-exist", "0", "\x00", "a" * 500):
        body = {"document_id": odd, "question": "Hello?"}
        assert client.post("/ask", json=body).status_code == 404
        body = {"interaction_id": odd, "feedback": "up"}
        assert client.post("/feedback", json=body).status_code == 404
