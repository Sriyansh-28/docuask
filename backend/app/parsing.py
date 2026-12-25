"""Text extraction and chunking for uploaded documents (Session 2).

Kept intentionally lightweight — the product value is in the upload UX and
error handling, not in sophisticated parsing. Raw text is used as-is; PDFs are
run through pypdf. Anything we cannot turn into usable text raises
``DocumentError`` with a message safe to show the user.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from typing import BinaryIO

from pypdf import PdfReader

# Words in any script. Two things a plain \w+ gets wrong:
# - Hindi, Punjabi, Arabic and others write vowels as marks, which \w leaves out.
# - Chinese and Japanese have no spaces, so there every character is a word.
_MARKS = "".join(c for c in map(chr, range(0x300, 0x1200)) if unicodedata.category(c)[0] == "M")
_NO_SPACES = "\u3040-\u30ff\u3400-\u9fff"
_TOKEN_RE = re.compile(f"[{_NO_SPACES}]|(?:[^\\W_{_NO_SPACES}]|[{_MARKS}])+")


CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150

# Between the pages of a PDF. It counts as white space, so it changes nothing for
# code that doesn't care about pages.
PAGE_BREAK = "\f"

# Postgres can't store NUL, and half of a surrogate pair isn't valid UTF-8.
# Damaged PDFs contain both, and JSON can carry both.
_UNSTORABLE_RE = re.compile("[\x00\ud800-\udfff]")


@dataclass(frozen=True)
class Chunk:
    """A passage, and where it is in the document."""

    text: str
    start: int  # in the document's text with its white space tidied up
    end: int
    first_page: int | None = None  # from 1, or None when there are no pages
    last_page: int | None = None


class DocumentError(Exception):
    """A user-facing parse failure.

    The message is written to be shown directly in the UI, so it must not leak
    stack traces or internal detail.
    """


def tokenize(text: str) -> list[str]:
    """The words of a text, in lower case. Both halves of the search use this."""
    return _TOKEN_RE.findall(text.lower())


def token_spans(text: str) -> list[tuple[str, int, int]]:
    """The words in lower case, each with where it starts and ends in the text."""
    return [(m.group().lower(), m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def storable(text: str) -> str:
    """Replace the few characters that a database can't hold."""
    return _UNSTORABLE_RE.sub("\ufffd", text)


def has_words(text: str) -> bool:
    return _TOKEN_RE.search(text) is not None


def extract_pdf_text(file: BinaryIO, max_chars: int | None = None) -> str:
    """Extract text from a PDF, raising ``DocumentError`` on any failure.

    The pages are separated by ``PAGE_BREAK``, also around an empty page, so that
    the page numbers stay right.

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
            pages.append((page.extract_text() or "").replace(PAGE_BREAK, "\n"))
            total += len(pages[-1])
            if max_chars is not None and total > max_chars:
                break
    except Exception as exc:
        raise DocumentError("The text of this PDF could not be extracted.") from exc

    text = PAGE_BREAK.join(pages)
    if not has_words(text):
        raise DocumentError(
            "No readable text was found in this PDF. It may be a scanned image."
        )
    return text


def chunk_text(
    text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[str]:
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


def chunk_document(text: str, has_pages: bool) -> list[Chunk]:
    """Cut a document into passages that know their place and their pages."""
    page_starts, length = [], 0
    if has_pages:
        for page in text.split(PAGE_BREAK):
            size = len(" ".join(page.split()))
            # An empty page starts where the next one does, so bisect skips it.
            page_starts.append(length)
            length += size + 1 if size else 0

    chunks = []
    for number, piece in enumerate(chunk_text(text, CHUNK_SIZE, CHUNK_OVERLAP)):
        start = number * (CHUNK_SIZE - CHUNK_OVERLAP)
        end = start + len(piece)
        first = bisect_right(page_starts, start) if has_pages else None
        last = bisect_right(page_starts, end - 1) if has_pages else None
        chunks.append(Chunk(piece, start, end, first, last))
    return chunks
