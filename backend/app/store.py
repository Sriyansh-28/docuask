"""Search indexes kept in memory, so that a second question is quick.

The documents themselves are in Postgres. This only holds what was used last,
and drops the oldest once the texts together pass ``max_total_chars``. Without
that, a public demo on a small server fills up and is killed.

Nothing here knows about visitors. The caller has to ask the database whether
the document belongs to this one, every time, before it looks here.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from uuid import UUID

from .parsing import Chunk
from .retrieval import DocumentIndex

MAX_INDEXED_CHARS = int(os.getenv("MAX_INDEXED_CHARS", "1200000"))


@dataclass
class IndexedDocument:
    chunks: list[Chunk]
    index: DocumentIndex

    @property
    def num_chars(self) -> int:
        return self.chunks[-1].end


class IndexCache:
    def __init__(self, max_total_chars: int = MAX_INDEXED_CHARS) -> None:
        self.max_total_chars = max_total_chars
        self._docs: OrderedDict[UUID, IndexedDocument] = OrderedDict()  # oldest use first
        self._lock = threading.Lock()  # endpoints run in a threadpool

    def make_room(self, num_chars: int) -> None:
        """Drop the oldest ones until a document of this size fits."""
        with self._lock:
            total = sum(d.num_chars for d in self._docs.values())
            while self._docs and total + num_chars > self.max_total_chars:
                _, dropped = self._docs.popitem(last=False)
                total -= dropped.num_chars

    def put(self, document_id: UUID, document: IndexedDocument) -> None:
        self.make_room(document.num_chars)
        with self._lock:
            self._docs[document_id] = document

    def get(self, document_id: UUID) -> IndexedDocument | None:
        with self._lock:
            document = self._docs.get(document_id)
            if document is not None:
                self._docs.move_to_end(document_id)
            return document

    def drop(self, document_id: UUID) -> None:
        with self._lock:
            self._docs.pop(document_id, None)

    def clear(self) -> None:
        with self._lock:
            self._docs.clear()

    def __contains__(self, document_id: UUID) -> bool:
        return document_id in self._docs

    def __len__(self) -> int:
        return len(self._docs)


cache = IndexCache()
