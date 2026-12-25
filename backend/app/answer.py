"""From the passages that were found to an answer that can be checked.

Every sentence of an answer points to a passage and to the words in it that it is
based on. When there is nothing to point to, there is no answer.

No database and no HTTP in here, so eval/score.py can run exactly this.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .citations import find_quote, is_one_sentence
from .generate import Draft, write_draft
from .parsing import Chunk
from .retrieval import best_sentence

logger = logging.getLogger("docuask")

PASSAGES = 3  # how many the LLM gets to read

# If even the best passage is further away than this, the document probably
# doesn't have the answer. Chosen on the tuning questions with
# "python eval/score.py --threshold": the highest value that loses at most 5% of
# the questions whose answer was found.
MIN_CLOSENESS = 0.66

REFUSAL = "I couldn't find an answer to that in this document."


@dataclass(frozen=True)
class Hit:
    position: int
    chunk: Chunk
    # How close the meaning is to the question, at most 1. None for a keyword
    # search, whose scores can't be compared between questions.
    score: float | None = None


@dataclass(frozen=True)
class Sentence:
    text: str
    source: int  # which hit, from 0
    places: list[tuple[int, int]]  # the quoted words in that passage


@dataclass(frozen=True)
class Answer:
    sentences: list[Sentence] = field(default_factory=list)
    generated: bool = False  # by an LLM. Otherwise it is a sentence out of the document
    dropped: int = 0  # sentences of the LLM whose source didn't hold up

    @property
    def refused(self) -> bool:
        return not self.sentences

    @property
    def text(self) -> str:
        return " ".join(sentence.text for sentence in self.sentences) or REFUSAL


def answer_question(question: str, hits: list[Hit]) -> Answer:
    """``hits`` has the best passage first. It is empty when nothing matched at all."""
    if not hits or (hits[0].score is not None and hits[0].score < MIN_CLOSENESS):
        return Answer()

    draft = write_draft(question, [hit.chunk.text for hit in hits])
    if draft is not None:
        answer = check(draft, hits)
        # It read the passages and says they don't have it. Or it answered, and
        # something is left after checking.
        if not draft.answered or answer.sentences:
            return answer
        logger.warning("Nothing in the LLM's answer had a valid source")

    # Without a key, when the LLM fails, or when it can't back up what it says.
    quote = best_sentence(hits[0].chunk.text, question)
    start = hits[0].chunk.text.index(quote)
    return Answer([Sentence(quote, 0, [(start, start + len(quote))])])


def check(draft: Draft, hits: list[Hit]) -> Answer:
    """Keep the sentences whose quote is in a passage that was really found."""
    if not draft.answered:
        return Answer(generated=True)
    kept = []
    for claim in draft.claims:
        source = claim.passage - 1
        if not 0 <= source < len(hits) or not is_one_sentence(claim.text):
            continue
        places = find_quote(claim.quote, hits[source].chunk.text)
        if places is not None:
            kept.append(Sentence(claim.text, source, places))
    return Answer(kept, generated=True, dropped=len(draft.claims) - len(kept))
