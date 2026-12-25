"""One question about one set of passages: search them, then answer.

No database and no HTTP in here, so eval/score.py can run exactly this.
"""

from __future__ import annotations

from dataclasses import dataclass

from .generate import generate_answer
from .retrieval import DocumentIndex, best_sentence


@dataclass
class Answer:
    text: str
    generated: bool  # by an LLM. Otherwise it is a sentence out of the document
    passage: int  # the number of the best passage
    score: float


def answer_question(question: str, passages: list[str], index: DocumentIndex) -> Answer:
    hits = index.search(question, k=3)
    best, score = hits[0]
    # Without a key, or when the LLM fails, quote the document.
    written = generate_answer(question, [passages[number] for number, _ in hits])
    return Answer(
        text=written if written is not None else best_sentence(passages[best], question),
        generated=written is not None,
        passage=best,
        score=score,
    )
