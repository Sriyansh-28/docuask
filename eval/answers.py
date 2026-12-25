"""Record what a real LLM answers, and count how often its sources hold up.

    python eval/answers.py --part tuning     # ask, and save every reply
    python eval/answers.py --part final
    python eval/answers.py --part final --report    # only count, asks nothing
    python eval/answers.py --part final --readme    # also update the README

Set LLM_API_KEY first. Every reply goes to eval/answers/<part>.jsonl at once. A
free plan allows few questions a day, so when it says stop, run this again the next
day: it goes on with the questions that are missing. The replies are committed, so
anybody can repeat the count without a key.

The file has what the LLM said before the app checked it. The count then runs the
app's own check, so it shows both how good the LLM is and what a visitor would see.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

KEY = os.environ.get("LLM_API_KEY", "")
import score  # noqa: E402  (it removes the key, because its own runs must be free)
from app import answer, generate  # noqa: E402
from app.parsing import Chunk  # noqa: E402

FOLDER = score.HERE / "answers"
# Groq's free plan allowed 8,000 tokens a minute, and a question takes about 2,000.
SECONDS_BETWEEN = 16
START, END = "<!-- answers:start -->", "<!-- answers:end -->"


@dataclass
class Case:
    """One question and the passages for it. All of it is saved with the reply, so that
    counting needs no search, which could find a little more or less elsewhere."""

    id: str
    question: str
    answerable: bool
    weak: bool  # the app refuses without asking the LLM
    passages: list[str]
    with_evidence: list[int]  # which of the passages have the known answer
    setup: str  # changes with anything that could change the reply


def make_cases(part: str) -> list[Case]:
    setup = [generate._MODEL, generate._SYSTEM, json.dumps(generate._SHAPE), score.fingerprint()]
    setup = hashlib.sha256("\n".join(setup).encode()).hexdigest()[:16]
    cases = []
    questions = [q for q in score.load_questions() if q.part == part]
    for question, hits, _ in score.search(questions):
        hits = hits[: answer.PASSAGES]
        documents = score.load_documents(question.domain)
        if question.domain == "contracts":
            documents = {question.document: documents[question.document]}
        places = score.find_evidence(question, documents)
        cases.append(
            Case(
                id=question.id,
                question=question.text,
                answerable=question.answerable,
                weak=hits[0].score < answer.MIN_CLOSENESS,
                passages=[hit.chunk.text for hit in hits],
                with_evidence=[
                    n for n, hit in enumerate(hits) if score.holds_answer(hit.chunk, places)
                ],
                setup=setup,
            )
        )
    return cases


def load(path: Path) -> dict[str, dict]:
    """The recorded replies by question. The last one counts."""
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return {record["id"]: record for record in map(json.loads, lines)}


def ask_missing(cases: list[Case], path: Path, wait=time.sleep) -> str | None:
    """Ask what isn't recorded yet. Returns why it stopped, or None when complete."""
    known = load(path)
    missing = [c for c in cases if known.get(c.id, {}).get("setup") != c.setup]
    path.parent.mkdir(exist_ok=True)
    asked = 0
    for number, case in enumerate(missing, start=1):
        draft, error = None, None
        if not case.weak:
            for attempt in range(3):
                if asked:
                    # After "too many requests" a full minute, in case only the
                    # minute's share was used up.
                    wait(65 if attempt else SECONDS_BETWEEN)
                asked += 1
                draft = generate.write_draft(case.question, case.passages)
                error = generate.last_error if draft is None else None
                if error != "HTTP 429":
                    break
            if (error or "").startswith("HTTP"):
                return f"{error} after {number - 1} of {len(missing)}"
        # An error that isn't HTTP is a reply nobody can use. That counts as one,
        # because the app would quote the document instead.
        record = asdict(case) | {
            "model": generate._MODEL,
            "date": time.strftime("%Y-%m-%d"),
            "error": error,
            "draft": None if draft is None else asdict(draft),
        }
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"{number}/{len(missing)} {case.id}", flush=True)
    return None


def report(ids: set[str], known: dict[str, dict], part: str) -> str:
    """Count what is recorded for these questions."""
    missing = len(ids - known.keys())
    if missing:
        return f"Not measured yet: {missing} of {len(ids)} questions still have to be asked."

    claims = valid = shown = shown_with_evidence = unusable = asked = 0
    refused = {True: 0, False: 0}
    count = {True: 0, False: 0}
    records = [known[name] for name in sorted(ids)]
    for record in records:
        answerable = record["answerable"]
        count[answerable] += 1
        if record["weak"]:
            refused[answerable] += 1
            continue
        asked += 1
        if record["draft"] is None:
            unusable += 1
            continue
        raw = record["draft"]
        draft = generate.Draft(raw["answered"], [generate.Claim(**c) for c in raw["claims"]])
        if not draft.answered:
            refused[answerable] += 1
            continue
        hits = [answer.Hit(n, Chunk(p, 0, len(p))) for n, p in enumerate(record["passages"])]
        checked = answer.check(draft, hits)
        claims += len(draft.claims)
        valid += len(checked.sentences)
        if answerable:
            shown += len(checked.sentences)
            shown_with_evidence += sum(
                s.source in record["with_evidence"] for s in checked.sentences
            )
    rows = [
        ("Sentences whose quote is in the passage they name, before the check", valid, claims),
        ("Shown sentences that name a passage with the known evidence", shown_with_evidence, shown),
        ("Refuses when it should refuse", refused[False], count[False]),
        ("Refuses when it should answer", refused[True], count[True]),
        ("Replies that weren't usable", unusable, asked),
    ]
    models = ", ".join(sorted({record["model"] for record in records}))
    dates = [record["date"] for record in records]
    lines = [f"| {part.capitalize()} half, {models} | |", "|---|---|"]
    lines += [f"| {name} | {score.percent(hits, n) if n else '-'} |" for name, hits, n in rows]
    lines += ["", f"Recorded from {min(dates)} to {max(dates)}."]
    return "\n".join(lines)


def ids_of(part: str) -> set[str]:
    return {q.id for q in score.load_questions() if q.part == part}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--part", choices=("tuning", "final"), required=True)
    parser.add_argument("--report", action="store_true", help="only count what is recorded")
    parser.add_argument("--readme", action="store_true", help="count and update the README")
    args = parser.parse_args()
    if args.readme and args.part != "final":
        parser.error("the README shows the final half")

    path = FOLDER / f"{args.part}.jsonl"
    if not (args.report or args.readme):
        if not KEY.strip():
            sys.exit("Set LLM_API_KEY first. See eval/README.md.")
        os.environ["LLM_API_KEY"] = KEY
        if stopped := ask_missing(make_cases(args.part), path):
            print(f"Stopped: {stopped}. Run this again later, it goes on from here.")
    text = report(ids_of(args.part), load(path), args.part)
    print(f"\n{text}")
    if args.readme:
        readme = score.README.read_text(encoding="utf-8")
        before, rest = readme.split(START)
        after = rest.split(END)[1]
        new = f"{before}{START}\n{text}\n{END}{after}"
        score.README.write_text(new, encoding="utf-8", newline="\n")
        print("\nREADME.md updated.")


if __name__ == "__main__":
    main()
