"""Is a quote really in the passage it is said to come from?

The LLM has to back every sentence with a passage and a few words copied out of
it. It can get both wrong, so nothing it says about its sources is shown before it
went through here.
"""

from __future__ import annotations

import re

from .parsing import token_spans

# "The" is in every passage and proves nothing.
MIN_WORDS = 3
_GAP_RE = re.compile(r"\[?(?:\.\.\.|…)\]?")  # "the warranty [...] two years"


def find_quote(quote: str, passage: str) -> list[tuple[int, int]] | None:
    """Where the quote is in the passage, or None if it isn't there.

    Only the words count, and their order. Case, punctuation and spaces may
    differ, because models tidy those up. A quote with gaps has several parts. Each
    has to be long enough, and they have to come one after the other.
    """
    words = token_spans(passage)
    texts = [word for word, _, _ in words]
    places, position = [], 0
    for part in _GAP_RE.split(quote):
        wanted = [word for word, _, _ in token_spans(part)]
        if not wanted:
            continue
        if len(wanted) < min(MIN_WORDS, len(texts)):
            return None
        first = _find(wanted, texts, position)
        if first is None:
            return None
        position = first + len(wanted)
        places.append((words[first][1], words[position - 1][2]))
    return places or None


def _find(wanted: list[str], words: list[str], start: int) -> int | None:
    for first in range(start, len(words) - len(wanted) + 1):
        if words[first : first + len(wanted)] == wanted:
            return first
    return None


# A full stop after these is not the end of a sentence.
_SHORT_FORMS = frozenset(
    "mr mrs ms dr prof st no nos inc ltd co corp art sec para fig approx vs etc e.g i.e u.s".split()
)
_END_RE = re.compile(r"(\S*?)([.!?।]+)[\"'”’)\]]*\s+(?=\S)|[。！？](?=\s*\S)")


def is_one_sentence(text: str) -> bool:
    """One quote is the evidence for one sentence, not for two in a row."""
    for match in _END_RE.finditer(text):
        word, mark = match.group(1), match.group(2)
        if mark != ".":  # also Chinese and Japanese, where nothing comes before
            return False
        if word.lower().lstrip("([\"'“‘") not in _SHORT_FORMS and not re.fullmatch(r"[A-Z]", word):
            return False
    return True
