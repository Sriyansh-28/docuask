"""From the passages that were found to an answer.

No database and no HTTP in here, so eval/score.py can run exactly this.
"""

from __future__ import annotations

from dataclasses import dataclass

from .generate import generate_answer
from .parsing import Chunk
from .retrieval import best_sentence

PASSAGES = 3  # how many the LLM gets to read


@dataclass(frozen=True)
class Hit:
    position: int
    chunk: Chunk
    # How close the meaning is to the question, at most 1. None for a keyword
    # search, whose scores can't be compared between questions.
    score: float | None = None


@dataclass(frozen=True)
class Answer:
    text: str
    generated: bool  # by an LLM. Otherwise it is a sentence out of the document


def answer_question(question: str, hits: list[Hit]) -> Answer:
    written = generate_answer(question, [hit.chunk.text for hit in hits])
    if written is not None:
        return Answer(written, generated=True)
    # Without a key, or when the LLM fails, quote the document.
    return Answer(best_sentence(hits[0].chunk.text, question), generated=False)
