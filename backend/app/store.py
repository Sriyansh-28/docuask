"""In-memory document store (Session 2).

A single process-local index keyed by document id. This is deliberately not a
database — persistence of interactions/telemetry comes later (Session 4). The
store holds the extracted chunks so the retrieval loop (Session 3) can build an
index over them.

Memory is bounded: once the documents held pass ``max_total_chars``, the ones
used longest ago are dropped. Without this, a public demo on a small server
fills up and is killed.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from uuid import uuid4

MAX_STORED_CHARS = int(os.getenv("MAX_STORED_CHARS", "1200000"))


@dataclass
class Document:
    """A parsed, chunked document ready for retrieval."""

    id: str
    chunks: list[str]
    num_chars: int
    filename: str | None = None
    # Retrieval index, built lazily on the first /ask and cached here. Kept out
    # of repr/eq so the dataclass stays cheap to print and compare.
    index: object | None = field(default=None, repr=False, compare=False)

    @property
    def num_chunks(self) -> int:
        return len(self.chunks)


class DocumentStore:
    """Process-local map of document id → :class:`Document`, oldest use first."""

    def __init__(self, max_total_chars: int = MAX_STORED_CHARS) -> None:
        self.max_total_chars = max_total_chars
        self._docs: OrderedDict[str, Document] = OrderedDict()
        self._lock = threading.Lock()  # endpoints run in a threadpool

    def add(self, chunks: list[str], num_chars: int, filename: str | None = None) -> Document:
        doc_id = uuid4().hex[:12]
        doc = Document(id=doc_id, chunks=chunks, num_chars=num_chars, filename=filename)
        with self._lock:
            self._docs[doc_id] = doc
            total = sum(d.num_chars for d in self._docs.values())
            while total > self.max_total_chars and len(self._docs) > 1:
                _, dropped = self._docs.popitem(last=False)
                total -= dropped.num_chars
        return doc

    def get(self, doc_id: str) -> Document | None:
        with self._lock:
            doc = self._docs.get(doc_id)
            if doc is not None:
                self._docs.move_to_end(doc_id)
            return doc

    def __contains__(self, doc_id: str) -> bool:
        return doc_id in self._docs

    def __len__(self) -> int:
        return len(self._docs)


# A module-level singleton is fine for the in-memory skeleton.
store = DocumentStore()
