"""Search by keyword, for when search by meaning isn't there.

That is while a document is still being prepared, for text that isn't English,
and on a server without the model. The normal search is ``db.search_by_meaning``.

Every word counts, in any script. eval/README.md has the table of what was tried
before this was chosen.
"""

from __future__ import annotations

import math
import re

import numpy as np
from rank_bm25 import BM25Okapi

from .parsing import tokenize

_SENTENCE_RE = re.compile(r"(?<=[.!?।])\s+|(?<=[。！？])")

# Common in every English text and rare in other languages. "of", "is" and "to" are
# left out, because Dutch and Hindi in Latin letters use them too.
_ENGLISH = frozenset(
    "the and that with by this are not you your from will have any which for it if may can".split()
)


def is_english(text: str) -> bool:
    """Can the embedding model read this? When in doubt no: keywords always work."""
    words = tokenize(text)
    return sum(word in _ENGLISH for word in words) > 0.02 * len(words)


def best_sentence(passage: str, question: str) -> str:
    """Return the sentence in ``passage`` with the most question-term overlap."""
    q_terms = set(tokenize(question))
    best = passage.strip()
    best_score = -1
    for sentence in _SENTENCE_RE.split(passage):
        overlap = len(q_terms & set(tokenize(sentence)))
        if overlap > best_score:
            best_score = overlap
            best = sentence.strip()
    return best


class _BM25(BM25Okapi):
    """BM25 whose weight for a word is never zero.

    In the original, a word in half of all passages counts for nothing. A short
    document with two passages has almost only such words. Lucene adds 1 for that
    reason, and so does this.
    """

    def _calc_idf(self, nd: dict[str, int]) -> None:
        for word, count in nd.items():
            self.idf[word] = math.log(1 + (self.corpus_size - count + 0.5) / (count + 0.5))


class KeywordIndex:
    """BM25 over the passages of one document."""

    def __init__(self, passages: list[str]) -> None:
        if not passages:
            raise ValueError("cannot index an empty document")
        self._bm25 = _BM25([tokenize(passage) for passage in passages])

    def scores(self, query: str) -> np.ndarray:
        return self._bm25.get_scores(tokenize(query))

    def search(self, query: str, k: int = 3) -> list[int]:
        """The numbers of the best ``k`` passages, best first. Passages that share no
        word with the question are left out, so there may be fewer, or none."""
        scores = self.scores(query)
        best = np.argsort(-scores, kind="stable")[:k]
        return [number for number in best.tolist() if scores[number] > 0]
