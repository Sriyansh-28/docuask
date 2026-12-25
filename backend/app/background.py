"""Prepare documents for search by meaning, a few passages at a time.

A free server needs minutes for a long document, so this can't be part of the
upload. Every batch is saved, and what is left to do can be seen in the database.
So after a restart it goes on where it stopped, as soon as the visitor's page asks
how far it is. Nobody has to look through other people's documents for that, and
no time is spent on a document that nobody is waiting for.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from uuid import UUID

from . import db, embed
from .store import cache

logger = logging.getLogger("docuask")

BATCH = 8


class Preparer:
    def __init__(self) -> None:
        self._waiting: OrderedDict[tuple[UUID, UUID], None] = OrderedDict()
        self._changed = threading.Condition()
        self._thread: threading.Thread | None = None

    def add(self, workspace_id: UUID, document_id: UUID) -> None:
        """Safe to call again and again for the same document."""
        with self._changed:
            self._waiting.setdefault((workspace_id, document_id))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
            self._changed.notify()

    def stop(self) -> None:
        """Finish the current batch and forget the rest. Nothing is lost."""
        with self._changed:
            self._waiting.clear()
            thread, self._thread = self._thread, None
            self._changed.notify()
        if thread is not None:
            thread.join(10)

    def _run(self) -> None:
        me = threading.current_thread()
        while True:
            with self._changed:
                while not self._waiting and self._thread is me:
                    self._changed.wait()
                if self._thread is not me:
                    return
                (workspace_id, document_id), _ = self._waiting.popitem(last=False)
            try:
                more = prepare_batch(workspace_id, document_id)
            except db.WorkspaceGone:
                continue
            except Exception:
                # Keyword search still works, and the next visit tries again.
                logger.exception("Could not prepare document %s", document_id)
                continue
            with self._changed:
                if more and self._thread is me:
                    # To the back of the line, so a long document doesn't make
                    # everybody else wait.
                    self._waiting.setdefault((workspace_id, document_id))


def prepare_batch(workspace_id: UUID, document_id: UUID) -> bool:
    """Prepare the next few passages. False when there are none left."""
    passages = db.unprepared_chunks(workspace_id, document_id, BATCH)
    if not passages:
        cache.drop(document_id)  # the keyword index isn't needed any more
        return False
    model = embed.get_embedder()
    db.save_embeddings(
        workspace_id,
        document_id,
        {position: model.passage(text) for position, text in passages.items()},
    )
    return True


preparer = Preparer()
