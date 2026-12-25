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

FOLDER = score.HERE / "answers"
# Groq's free plan allowed 8,000 tokens a minute, and a question takes about 2,000.
SECONDS_BETWEEN = 16
START, END = "<!-- answers:start -->", "<!-- answers:end -->"


@dataclass
class Case:
    question: score.Question
    hits: list[answer.Hit]
    weak: bool  # the app refuses without asking the LLM
    sources_with_evidence: list[int]
    key: str  # changes with anything that could change the reply


def make_cases(part: str) -> list[Case]:
    cases = []
    questions = [q for q in score.load_questions() if q.part == part]
    for question, hits, _ in score.search(questions):
        hits = hits[: answer.PASSAGES]
        documents = score.load_documents(question.domain)
        if question.domain == "contracts":
            documents = {question.document: documents[question.document]}
        places = score.find_evidence(question, documents)
        asked = [generate._MODEL, generate._SYSTEM, json.dumps(generate._SHAPE), question.text]
        asked += [hit.chunk.text for hit in hits]
        cases.append(
            Case(
                question=question,
                hits=hits,
                weak=hits[0].score < answer.MIN_CLOSENESS,
                sources_with_evidence=[
                    n for n, hit in enumerate(hits) if score.holds_answer(hit.chunk, places)
                ],
                key=hashlib.sha256("\n".join(asked).encode()).hexdigest()[:16],
            )
        )
    return cases


def load(path: Path) -> dict[str, dict]:
    """The recorded replies by key. The key also leaves out what is out of date."""
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return {record["key"]: record for record in map(json.loads, lines)}


def ask_missing(cases: list[Case], path: Path, wait=time.sleep) -> str | None:
    """Ask what isn't recorded yet. Returns why it stopped, or None when complete."""
    known = load(path)
    missing = [case for case in cases if not case.weak and case.key not in known]
    path.parent.mkdir(exist_ok=True)
    for number, case in enumerate(missing, start=1):
        for attempt in range(3):
            if number > 1 or attempt:
                # After "too many requests" a full minute, in case only the
                # minute's share was used up.
                wait(65 if attempt else SECONDS_BETWEEN)
            passages = [hit.chunk.text for hit in case.hits]
            draft = generate.write_draft(case.question.text, passages)
            if draft is not None or generate.last_error != "HTTP 429":
                break
        if draft is None and (generate.last_error or "").startswith("HTTP"):
            return f"{generate.last_error} after {number - 1} of {len(missing)}"
        record = {
            "key": case.key,
            "id": case.question.id,
            "model": generate._MODEL,
            "date": time.strftime("%Y-%m-%d"),
            # A reply that isn't usable counts as one: the app would quote instead.
            "error": generate.last_error if draft is None else None,
            "draft": None if draft is None else asdict(draft),
        }
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"{number}/{len(missing)} {case.question.id}", flush=True)
    return None


def report(cases: list[Case], known: dict[str, dict], part: str) -> str:
    missing = sum(not case.weak and case.key not in known for case in cases)
    if missing:
        return f"Not measured yet: {missing} of {len(cases)} questions still have to be asked."

    claims = valid = shown = shown_with_evidence = unusable = 0
    refused = {True: 0, False: 0}
    count = {True: 0, False: 0}
    models, dates = set(), set()
    for case in cases:
        answerable = case.question.answerable
        count[answerable] += 1
        if case.weak:
            refused[answerable] += 1
            continue
        record = known[case.key]
        models.add(record["model"])
        dates.add(record["date"])
        if record["draft"] is None:
            unusable += 1
            continue
        raw = record["draft"]
        draft = generate.Draft(raw["answered"], [generate.Claim(**c) for c in raw["claims"]])
        checked = answer.check(draft, case.hits)
        if not draft.answered:
            refused[answerable] += 1
            continue
        claims += len(draft.claims)
        valid += len(checked.sentences)
        if answerable:
            shown += len(checked.sentences)
            shown_with_evidence += sum(
                s.source in case.sources_with_evidence for s in checked.sentences
            )
    first, last = min(dates, default="-"), max(dates, default="-")
    rows = [
        ("Sentences whose quote is in the passage they name, before the check", valid, claims),
        ("Shown sentences that name a passage with the known evidence", shown_with_evidence, shown),
        ("Refuses when it should refuse", refused[False], count[False]),
        ("Refuses when it should answer", refused[True], count[True]),
        ("Replies that weren't usable", unusable, sum(not case.weak for case in cases)),
    ]
    lines = [f"| {part.capitalize()} half, {', '.join(sorted(models))} | |", "|---|---|"]
    lines += [f"| {name} | {score.percent(hits, n) if n else '-'} |" for name, hits, n in rows]
    lines += ["", f"Recorded from {first} to {last}."]
    return "\n".join(lines)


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
    cases = make_cases(args.part)
    if not (args.report or args.readme):
        if not KEY.strip():
            sys.exit("Set LLM_API_KEY first. See eval/README.md.")
        os.environ["LLM_API_KEY"] = KEY
        if stopped := ask_missing(cases, path):
            print(f"Stopped: {stopped}. Run this again later, it goes on from here.")
    text = report(cases, load(path), args.part)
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
