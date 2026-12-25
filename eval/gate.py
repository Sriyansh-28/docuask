"""Stop a change that makes the search worse. CI runs this on every push.

    python eval/gate.py           # compare with eval/baseline.json
    python eval/gate.py --save    # accept today's result as the new baseline

It compares the same tuning questions one by one. Only the questions where the two
differ say anything: lost ones, whose answer was in the first five passages and no
longer is, and won ones. If a change did nothing real, both would be equally likely,
like heads and tails. The gate closes when so many more were lost than won that a
coin would do that less than once in 20 times.

It makes no LLM calls. The baseline is a file, so changing it shows up in the review.
It does not move by itself: many small losses, each within the noise, still add up
against the same baseline until the gate closes.
"""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import score

BASELINE = score.HERE / "baseline.json"
CHANCE = 0.05


def coin(lost: int, won: int) -> float:
    """How likely at least this many losses are if losing and winning were equal."""
    n = lost + won
    return sum(math.comb(n, k) for k in range(lost, n + 1)) / 2**n


def compare(before: dict[str, bool], now: dict[str, bool]) -> tuple[list[str], list[str]]:
    lost = [name for name in now if before[name] and not now[name]]
    won = [name for name in now if now[name] and not before[name]]
    return lost, won


def questions() -> list[score.Question]:
    return [q for q in score.load_questions() if q.part == "tuning" and q.answerable]


def name_of(question: score.Question) -> str:
    """Its id, and a mark that changes when the question or its answer is edited."""
    content = repr((question.text, question.evidence, question.document))
    return f"{question.id} {hashlib.sha256(content.encode()).hexdigest()[:8]}"


def measure() -> dict[str, bool]:
    """For every tuning question with an answer: is it in the first five passages?"""
    return {
        name_of(q): rank is not None and rank <= score.K for q, _, rank in score.search(questions())
    }


def check(before: dict[str, bool], now: dict[str, bool]) -> tuple[bool, str]:
    """Is it good enough, and why."""
    if before.keys() != now.keys():
        return False, (
            "The questions are not the same as in the baseline. "
            "Look at the result, then run: python eval/gate.py --save"
        )
    lost, won = compare(before, now)
    chance = coin(lost=len(lost), won=len(won))
    passed = chance >= CHANCE
    shown = f"{chance:.0%}" if chance >= 0.01 else "less than 1%"
    n = len(now)
    lines = [
        f"| | Recall@{score.K} |",
        "|---|---|",
        f"| Baseline | {sum(before.values())}/{n} = {sum(before.values()) / n:.0%} |",
        f"| Now | {sum(now.values())}/{n} = {sum(now.values()) / n:.0%} |",
        "",
        f"Lost: {', '.join(lost) or 'none'}",
        "",
        f"Won: {', '.join(won) or 'none'}",
        "",
        f"**{'Passed' if passed else 'FAILED'}.** With no real change, losing this many "
        f"more than winning happens {shown} of the time. The limit is {CHANCE:.0%}.",
    ]
    return passed, "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--save", action="store_true", help="make this the new baseline")
    args = parser.parse_args()

    now = measure()
    before = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.is_file() else {}
    passed, text = check(before, now)
    print(text)
    if args.save:
        BASELINE.write_text(json.dumps(now, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"\nSaved to {Path(BASELINE).name}.")
    elif not passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
