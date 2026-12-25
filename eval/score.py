"""Score DocuAsk on the questions in eval/questions.csv.

    python eval/score.py            # the tuning half
    python eval/score.py --misses   # also list the questions it got wrong
    python eval/score.py --readme   # also update the table in the README
    python eval/score.py --threshold   # how the limit for refusing was chosen
    python eval/score.py --part final

Keep the final half for the end. Looking at it while changing the search would
make its score mean nothing.

It scores the search in backend/app, without an LLM, so it is free. Download the
model first (python -m app.embed, in backend/). The vectors are kept in
eval/.cache, so only the first run takes a few minutes. A question about a
contract searches that contract. A question about devices or support searches all
pages of that domain at once.
"""

import argparse
import csv
import hashlib
import math
import os
import random
import re
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
README = HERE.parent / "README.md"
CACHE = HERE / ".cache"
sys.path.insert(0, str(HERE.parent / "backend"))
os.environ["LLM_API_KEY"] = ""  # no LLM calls

import numpy as np  # noqa: E402

from app import embed  # noqa: E402
from app.answer import PASSAGES, Hit, answer_question  # noqa: E402
from app.parsing import chunk_document  # noqa: E402

DOMAINS = ("contracts", "devices", "support")
K = 5
MRR_DEPTH = 10
MAX_LOST = 0.05


@dataclass
class Question:
    id: str
    checked: bool
    text: str
    answerable: bool
    evidence: list[str]  # any one of these answers the question
    document: str
    domain: str
    part: str


@dataclass
class Chunk:
    """A passage, and which document it is from. Otherwise like the app's own."""

    document: str
    start: int
    end: int
    text: str


@dataclass
class Result:
    question: Question
    rank: int | None  # of the first passage that holds the answer, from 1
    answered: bool
    score: float


def normalise(text: str) -> str:
    return " ".join(text.split())


def load_questions(path: Path = HERE / "questions.csv") -> list[Question]:
    """All questions, except the ones marked "drop" in the checked column."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [
            Question(
                id=row["id"],
                checked=row["checked"].strip().lower() == "yes",
                text=row["question"],
                answerable=row["answerable"].strip().lower() == "yes",
                evidence=[normalise(e) for e in row["evidence"].split("||") if e.strip()],
                document=row["document"],
                domain=row["domain"],
                part=row["part"],
            )
            for row in csv.DictReader(f)
            if row["checked"].strip().lower() != "drop"
        ]


def load_documents(domain: str) -> dict[str, str]:
    paths = sorted((HERE / "corpus" / domain).glob("*.txt"))
    return {path.stem: normalise(path.read_text(encoding="utf-8")) for path in paths}


def make_chunks(documents: dict[str, str]) -> list[Chunk]:
    """Cut every document with the app's own code."""
    return [
        Chunk(name, piece.start, piece.end, piece.text)
        for name, text in documents.items()
        for piece in chunk_document(text, has_pages=False)
    ]


def find_evidence(question: Question, documents: dict[str, str]) -> list[tuple[str, int, int]]:
    """Every place where one of the question's quotes appears."""
    return [
        (name, match.start(), match.end())
        for quote in question.evidence
        for name, text in documents.items()
        for match in re.finditer(re.escape(quote), text)
    ]


def holds_answer(chunk: Chunk, places: list[tuple[str, int, int]]) -> bool:
    """Does the passage contain at least half of a quote?

    A quote can be cut in two by the edge of a passage. One of the two pieces
    then has at least half of it, so every question can be answered.
    """
    for name, start, end in places:
        shared = min(chunk.end, end) - max(chunk.start, start)
        if chunk.document == name and 2 * shared >= end - start:
            return True
    return False


def first_hit(ranking: list[int], chunks: list[Chunk], places: list) -> int | None:
    for rank, index in enumerate(ranking, start=1):
        if holds_answer(chunks[index], places):
            return rank
    return None


class Vectors:
    """A model, with every vector it ever made kept on disk. By default the app's."""

    def __init__(self, name: str | None = None, load: Callable | None = None) -> None:
        if load is None and not embed.available():
            sys.exit("Download the model first: cd backend && python -m app.embed")
        if name is None:
            # Also how the model is used changes the vectors, not only the model.
            code = Path(embed.__file__).read_text(encoding="utf-8")
            name = hashlib.sha256(code.encode()).hexdigest()[:12]
        CACHE.mkdir(exist_ok=True)
        self.path = CACHE / f"{name}.npz"
        self.load = load or (lambda: embed.Embedder(threads=os.cpu_count() or 1))
        self.known = dict(np.load(self.path)) if self.path.is_file() else {}
        self.model = None

    def _get(self, kind: str, text: str) -> np.ndarray:
        key = hashlib.sha256(f"{kind}:{text}".encode()).hexdigest()
        if key not in self.known:
            if self.model is None:
                self.model = self.load()
            self.known[key] = getattr(self.model, kind)(text)
        return self.known[key]

    def passages(self, texts: list[str]) -> np.ndarray:
        return np.stack([self._get("passage", text) for text in texts])

    def question(self, text: str) -> np.ndarray:
        return self._get("question", text)

    def save(self) -> None:
        if self.model is not None:
            np.savez(self.path, **self.known)


def collections(questions: list[Question]) -> Iterator[tuple[list[Question], dict[str, str]]]:
    """Questions, and the documents to search for them: a contract on its own, the
    pages of the other domains all together."""
    for domain in DOMAINS:
        asked = [q for q in questions if q.domain == domain]
        documents = load_documents(domain)
        if domain == "contracts":
            for name in sorted({q.document for q in asked}):
                yield [q for q in asked if q.document == name], {name: documents[name]}
        elif asked:
            yield asked, documents


def search(questions: list[Question]) -> Iterator[tuple[Question, list[Hit], int | None]]:
    """Every question, the passages that are found, and the rank of the answer."""
    vectors = Vectors()
    for asked, documents in collections(questions):
        chunks = make_chunks(documents)
        matrix = vectors.passages([c.text for c in chunks])
        for question in asked:
            # What db.search_by_meaning does in Postgres. A test checks that the two agree.
            closeness = matrix @ vectors.question(question.text)
            ranking = np.argsort(-closeness, kind="stable")[:MRR_DEPTH].tolist()
            hits = [Hit(i, chunks[i], float(closeness[i])) for i in ranking]
            yield question, hits, first_hit(ranking, chunks, find_evidence(question, documents))
    vectors.save()


def run(questions: list[Question]) -> list[Result]:
    return [
        Result(
            question=question,
            rank=rank,
            answered=not answer_question(question.text, hits[:PASSAGES]).refused,
            score=hits[0].score,
        )
        for question, hits, rank in search(questions)
    ]


# --- statistics -------------------------------------------------------------


def wilson(hits: int, n: int) -> tuple[float, float]:
    """95% interval for a share. Unlike the usual formula it works near 0% and 100%."""
    if n == 0:
        return 0.0, 1.0
    z, p = 1.96, hits / n
    middle = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, middle - half), min(1.0, middle + half)


def bootstrap(statistic, *samples: list[float], rounds: int = 2000) -> tuple[float, float]:
    """95% interval: draw the questions again with replacement, many times."""
    rng = random.Random(0)
    values = sorted(
        statistic(*([rng.choice(s) for _ in s] for s in samples)) for _ in range(rounds)
    )
    return values[int(0.025 * rounds)], values[int(0.975 * rounds) - 1]


def mean(values: list[float]) -> float:
    return sum(values) / len(values)


def separation(with_answer: list[float], without: list[float]) -> float:
    """How often a question with an answer scores higher than one without. 0.5 is a coin flip."""
    wins = sum((a > b) + 0.5 * (a == b) for a in with_answer for b in without)
    return wins / (len(with_answer) * len(without))


# --- report -----------------------------------------------------------------


def percent(hits: int, n: int) -> str:
    low, high = wilson(hits, n)
    return f"{hits}/{n} = {hits / n:.0%} ({low:.0%} to {high:.0%})"


def report(results: list[Result], questions: list[Question], part: str) -> str:
    lines = [
        f"| Domain ({part} half) | Recall@{K} | MRR | Answers when it should refuse "
        "| Refuses when it should answer |",
        "|---|---|---|---|---|",
    ]
    for domain in DOMAINS:
        yes = [r for r in results if r.question.domain == domain and r.question.answerable]
        no = [r for r in results if r.question.domain == domain and not r.question.answerable]
        found = sum(r.rank is not None and r.rank <= K for r in yes)
        reciprocal = [1 / r.rank if r.rank else 0.0 for r in yes]
        low, high = bootstrap(mean, reciprocal)
        lines.append(
            f"| {domain.capitalize()} | {percent(found, len(yes))} "
            f"| {mean(reciprocal):.2f} ({low:.2f} to {high:.2f}) "
            f"| {percent(sum(r.answered for r in no), len(no))} "
            f"| {percent(sum(not r.answered for r in yes), len(yes))} |"
        )
    with_answer = [r.score for r in results if r.question.answerable]
    without = [r.score for r in results if not r.question.answerable]
    low, high = bootstrap(separation, with_answer, without, rounds=500)
    checked = sum(q.checked for q in questions)
    lines += [
        "",
        f"Questions checked by hand: **{checked} of {len(questions)}**.",
        "",
        "The best passage is closer to a question with an answer than to one without in "
        f"{separation(with_answer, without):.0%} of pairs ({low:.0%} to {high:.0%}). "
        "A coin flip gives 50%.",
    ]
    return "\n".join(lines)


def thresholds(results: list[Result]) -> str:
    """What each value of MIN_CLOSENESS in backend/app/answer.py would do."""
    no = [r.score for r in results if not r.question.answerable]
    yes = [r.score for r in results if r.question.answerable]
    # Refusing a question whose answer wasn't found anyway does no harm.
    found = [r.score for r in results if r.question.answerable and r.rank and r.rank <= PASSAGES]
    lines = [
        f"| Closeness | Refuses, no answer | Refuses, answer in the first {PASSAGES} "
        "| Refuses, any with an answer |",
        "|---|---|---|---|",
    ]
    best = 0.0
    for value in (n / 100 for n in range(58, 75)):
        lost = sum(score < value for score in found)
        if lost <= MAX_LOST * len(found):
            best = value
        lines.append(
            f"| {value:.2f} | {sum(s < value for s in no)}/{len(no)} | {lost}/{len(found)} "
            f"| {sum(s < value for s in yes)}/{len(yes)} |"
        )
    lines += ["", f"The highest that loses at most {MAX_LOST:.0%} of the second column: {best:.2f}"]
    return "\n".join(lines)


# The tuning table and the final one each have their own place in the README.
MARKS = {
    "tuning": ("<!-- eval:start -->", "<!-- eval:end -->"),
    "final": ("<!-- final:start -->", "<!-- final:end -->"),
}


def readme_block(text: str, part: str = "tuning") -> str:
    start, end = MARKS[part]
    return text.split(start)[1].split(end)[0].strip()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--part", choices=("tuning", "final"), default="tuning")
    parser.add_argument("--misses", action="store_true", help="list the questions it got wrong")
    parser.add_argument("--readme", action="store_true", help="update the table in the README")
    parser.add_argument("--threshold", action="store_true", help="compare values for refusing")
    args = parser.parse_args()
    if args.threshold and args.part == "final":
        parser.error("choose the threshold on the tuning half only")

    questions = load_questions()
    results = run([q for q in questions if q.part == args.part])
    table = report(results, questions, args.part)
    if args.part == "final":
        table += f"\n\nScored on {time.strftime('%d %B %Y')}."
    print(table)

    if args.threshold:
        print(f"\n{thresholds(results)}")
    if args.misses:
        print("\nThe answer is not in the first five passages:")
        for r in results:
            if r.question.answerable and not (r.rank and r.rank <= K):
                print(f"  {r.question.id}  rank {r.rank or f'over {MRR_DEPTH}'}  {r.question.text}")
    if args.readme:
        text = README.read_text(encoding="utf-8")
        new = text.replace(readme_block(text, args.part), table)
        README.write_text(new, encoding="utf-8", newline="\n")
        print("\nREADME.md updated.")


if __name__ == "__main__":
    main()
