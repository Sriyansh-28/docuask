"""Tests for the upload & parse flow (Session 2).

Covers the happy path (raw text) and, per the acceptance criteria, the
parse-failure paths: non-PDF files, broken PDFs, password-protected PDFs,
empty input, and oversize input.
"""

import io

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.main import MAX_UPLOAD_BYTES, app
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
    assert "90 days" in client.post("/ask", json=question).json()["source_passage"]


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
