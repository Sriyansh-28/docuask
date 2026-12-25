"""Score DocuAsk on the questions in eval/questions.csv.

    python eval/score.py            # the tuning half
    python eval/score.py --misses   # also list the questions it got wrong
    python eval/score.py --readme   # also update the table in the README
    python eval/score.py --part final

Keep the final half for the end. Looking at it while changing the search would
make its score mean nothing.

It scores the code in backend/app, without an LLM, so it is free and gives the
same numbers every time. A question about a contract searches that contract. A
question about devices or support searches all pages of that domain at once.
"""

import argparse
import csv
import math
import os
import random
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
README = HERE.parent / "README.md"
sys.path.insert(0, str(HERE.parent / "backend"))
# Before the app is imported: no LLM calls, and no rows in the real database.
os.environ["LLM_API_KEY"] = ""
os.environ["DOCUASK_DB"] = ":memory:"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.parsing import chunk_text  # noqa: E402
from app.retrieval import DocumentIndex  # noqa: E402
from app.store import DocumentStore  # noqa: E402

DOMAINS = ("contracts", "devices", "support")
K = 5
MRR_DEPTH = 10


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
    """Cut every document with the app's own code, and note where each piece came from."""
    chunks = []
    for name, text in documents.items():
        start = -1
        for piece in chunk_text(text):
            start = text.index(piece, start + 1)
            chunks.append(Chunk(name, start, start + len(piece), piece))
    return chunks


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


def score_collection(
    questions: list[Question], documents: dict[str, str], client: TestClient, store: DocumentStore
) -> Iterator[Result]:
    chunks = make_chunks(documents)
    texts = [c.text for c in chunks]
    document = store.add(texts, num_chars=sum(map(len, texts)))
    document.index = DocumentIndex(texts)
    for question in questions:
        ranking = [i for i, _ in document.index.search(question.text, k=MRR_DEPTH)]
        reply = client.post("/ask", json={"document_id": document.id, "question": question.text})
        reply.raise_for_status()
        body = reply.json()
        yield Result(
            question=question,
            rank=first_hit(ranking, chunks, find_evidence(question, documents)),
            # The app has no way to refuse yet. When it gets one, it has to say so here.
            answered=bool(body["answer"]) and not body.get("refused", False),
            score=body["score"],
        )


def run(questions: list[Question]) -> list[Result]:
    # A store of its own, so that no other document gets in the way.
    from app import db, main

    db.configure(":memory:")
    results = []
    old_store, main.store = main.store, DocumentStore()
    try:
        with TestClient(app) as client:
            for domain in DOMAINS:
                asked = [q for q in questions if q.domain == domain]
                documents = load_documents(domain)
                if domain == "contracts":
                    for name in sorted({q.document for q in asked}):
                        own = [q for q in asked if q.document == name]
                        one = {name: documents[name]}
                        results += score_collection(own, one, client, main.store)
                elif asked:
                    results += score_collection(asked, documents, client, main.store)
    finally:
        main.store = old_store
    return results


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
        f"| Domain ({part} half) | Recall@{K} | MRR | Answers when it should refuse |",
        "|---|---|---|---|",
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
            f"| {percent(sum(r.answered for r in no), len(no))} |"
        )
    with_answer = [r.score for r in results if r.question.answerable]
    without = [r.score for r in results if not r.question.answerable]
    low, high = bootstrap(separation, with_answer, without, rounds=500)
    checked = sum(q.checked for q in questions)
    lines += [
        "",
        f"Questions checked by hand: **{checked} of {len(questions)}**.",
        "",
        "The match score is higher for a question with an answer than for one without in "
        f"{separation(with_answer, without):.0%} of pairs ({low:.0%} to {high:.0%}). "
        "A coin flip gives 50%.",
    ]
    return "\n".join(lines)


START, END = "<!-- eval:start -->", "<!-- eval:end -->"


def readme_block(text: str) -> str:
    return text.split(START)[1].split(END)[0].strip()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--part", choices=("tuning", "final"), default="tuning")
    parser.add_argument("--misses", action="store_true", help="list the questions it got wrong")
    parser.add_argument("--readme", action="store_true", help="update the table in the README")
    args = parser.parse_args()

    questions = load_questions()
    results = run([q for q in questions if q.part == args.part])
    table = report(results, questions, args.part)
    print(table)

    if args.misses:
        print("\nThe answer is not in the first five passages:")
        for r in results:
            if r.question.answerable and not (r.rank and r.rank <= K):
                print(f"  {r.question.id}  rank {r.rank or f'over {MRR_DEPTH}'}  {r.question.text}")
    if args.readme:
        text = README.read_text(encoding="utf-8")
        new = text.replace(readme_block(text), table)
        README.write_text(new, encoding="utf-8", newline="\n")
        print("\nREADME.md updated.")


if __name__ == "__main__":
    main()
