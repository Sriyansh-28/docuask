"""Text extraction and chunking for uploaded documents (Session 2).

Kept intentionally lightweight — the product value is in the upload UX and
error handling, not in sophisticated parsing. Raw text is used as-is; PDFs are
run through pypdf. Anything we cannot turn into usable text raises
``DocumentError`` with a message safe to show the user.
"""

from __future__ import annotations

import re
import unicodedata
from typing import BinaryIO

from pypdf import PdfReader

# Words in any script. Two things a plain \w+ gets wrong:
# - Hindi, Punjabi, Arabic and others write vowels as marks, which \w leaves out.
# - Chinese and Japanese have no spaces, so there every character is a word.
_MARKS = "".join(c for c in map(chr, range(0x300, 0x1200)) if unicodedata.category(c)[0] == "M")
_NO_SPACES = "\u3040-\u30ff\u3400-\u9fff"
_TOKEN_RE = re.compile(f"[{_NO_SPACES}]|(?:[^\\W_{_NO_SPACES}]|[{_MARKS}])+")


class DocumentError(Exception):
    """A user-facing parse failure.

    The message is written to be shown directly in the UI, so it must not leak
    stack traces or internal detail.
    """


def tokenize(text: str) -> list[str]:
    """The words of a text, in lower case. Both halves of the search use this."""
    return _TOKEN_RE.findall(text.lower())


def has_words(text: str) -> bool:
    return _TOKEN_RE.search(text) is not None


def extract_pdf_text(file: BinaryIO, max_chars: int | None = None) -> str:
    """Extract text from a PDF, raising ``DocumentError`` on any failure.

    Handles the failure modes called out in the spec: unreadable/broken files,
    password-protected files, and PDFs with no selectable text (e.g. scans).
    Stops at the first page that takes the text past ``max_chars``, so a small
    file with a huge amount of text cannot use up the server's memory.

    A damaged PDF can make pypdf raise almost any exception, so all are caught.
    """
    try:
        reader = PdfReader(file)
    except Exception as exc:
        raise DocumentError("This file could not be read as a PDF.") from exc

    if reader.is_encrypted:
        # Try an empty password first (common for owner-only protection).
        # pypdf returns 0 when the password does not unlock the file.
        try:
            unlocked = reader.decrypt("") != 0
        except Exception:
            unlocked = False
        if not unlocked:
            raise DocumentError(
                "This PDF is password-protected. Remove the password and try again."
            )

    pages: list[str] = []
    total = 0
    try:
        for page in reader.pages:
            pages.append(page.extract_text() or "")
            total += len(pages[-1])
            if max_chars is not None and total > max_chars:
                break
    except Exception as exc:
        raise DocumentError("The text of this PDF could not be extracted.") from exc

    text = "\n".join(pages).strip()
    if not has_words(text):
        raise DocumentError(
            "No readable text was found in this PDF. It may be a scanned image."
        )
    return text


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[str]:
    """Split text into overlapping character windows.

    Whitespace is normalised first so chunks are compact. Overlap keeps context
    from being cut mid-thought at chunk boundaries. Returns ``[]`` for empty
    input.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if not 0 <= overlap < chunk_size:
        raise ValueError("overlap must be in [0, chunk_size)")

    normalised = " ".join(text.split())
    if not normalised:
        return []

    chunks: list[str] = []
    start = 0
    n = len(normalised)
    while start < n:
        end = min(start + chunk_size, n)
        chunks.append(normalised[start:end])
        if end == n:
            break
        start = end - overlap
    return chunks
