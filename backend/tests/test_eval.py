"""The eval set and its scorer (eval/). A wrong scorer is worse than none."""

from types import SimpleNamespace

import pytest

import score
from app import embed
from score import Chunk, Question, Result

model_is_there = embed.available


def question(**changes) -> Question:
    values = {
        "id": "x-1", "checked": False, "text": "Why?", "answerable": True, "evidence": [],
        "document": "a", "domain": "devices", "part": "tuning",
    }
    return Question(**(values | changes))


@pytest.fixture(scope="module")
def questions():
    return score.load_questions()


# --- the questions ---


def test_enough_questions_in_both_halves(questions):
    for domain in score.DOMAINS:
        for part in ("tuning", "final"):
            here = [q for q in questions if (q.domain, q.part) == (domain, part)]
            assert sum(q.answerable for q in here) >= 25
            assert sum(not q.answerable for q in here) >= 6
    assert len({q.id for q in questions}) == len(questions)


def test_no_document_feeds_both_halves(questions):
    halves = {}
    for q in questions:
        if q.document:
            halves.setdefault((q.domain, q.document), set()).add(q.part)
    assert [name for name, parts in halves.items() if len(parts) > 1] == []


def test_every_quote_is_in_a_passage_that_can_be_found(questions):
    documents = {domain: score.load_documents(domain) for domain in score.DOMAINS}
    chunks = {domain: score.make_chunks(documents[domain]) for domain in score.DOMAINS}
    for q in questions:
        assert bool(q.evidence) == q.answerable, q.id
        for quote in q.evidence:
            places = score.find_evidence(question(evidence=[quote]), documents[q.domain])
            if q.domain == "contracts":  # only its own contract is searched
                places = [p for p in places if p[0] == q.document]
            assert places, f"{q.id}: not in the documents: {quote[:80]}"
            assert any(score.holds_answer(c, places) for c in chunks[q.domain]), q.id


# --- the scorer ---


def test_a_passage_needs_half_of_the_quote():
    place = [("a", 100, 200)]
    assert score.holds_answer(Chunk("a", 150, 900, ""), place)
    assert not score.holds_answer(Chunk("a", 151, 900, ""), place)
    assert not score.holds_answer(Chunk("b", 0, 900, ""), place)  # another document


def test_a_quote_counts_wherever_it_appears():
    documents = {"a": "one two. three", "b": "zero. one two."}
    found = score.find_evidence(question(evidence=["one two."]), documents)
    assert found == [("a", 0, 8), ("b", 6, 14)]


def test_chunks_know_where_they_came_from():
    documents = {"a": " ".join(f"word{i}" for i in range(1000))}
    for chunk in score.make_chunks(documents):
        assert documents["a"][chunk.start : chunk.end] == chunk.text


def test_first_hit_counts_from_one():
    chunks = [Chunk("a", 0, 10, ""), Chunk("a", 10, 20, "")]
    assert score.first_hit([1, 0], chunks, [("a", 0, 10)]) == 2
    assert score.first_hit([1], chunks, [("a", 0, 10)]) is None


def test_intervals():
    # 85% of 60 is uncertain by about 9 points either way.
    low, high = score.wilson(51, 60)
    assert (round(low, 2), round(high, 2)) == (0.74, 0.92)
    assert score.wilson(8, 8)[0] < 0.7  # 8 out of 8 is weak evidence for 100%
    assert score.bootstrap(score.mean, [0.5] * 20) == (0.5, 0.5)


def test_separation():
    assert score.separation([0.9, 0.8], [0.1]) == 1.0
    assert score.separation([0.5], [0.5]) == 0.5


def test_report_uses_the_right_questions():
    results = []
    for domain in score.DOMAINS:
        for rank in (1, 5, 6, None):
            results.append(Result(question(domain=domain), rank, True, 0.9))
        no = question(domain=domain, answerable=False)
        results += [Result(no, None, True, 0.1), Result(no, None, False, 0.1)]
    text = score.report(results, [question(checked=True), question()], "tuning")
    assert text.count("| 2/4 = 50%") == 3  # rank 6 is outside the first five
    assert text.count("| 0.34 (") == 3  # (1 + 1/5 + 1/6 + 0) / 4
    assert text.count("| 1/2 = 50%") == 3  # one of the two was refused
    assert "**1 of 2**" in text


def test_a_refusal_is_not_an_answer(monkeypatch):
    """The scorer has to notice what the app does."""
    asked = [question(id="x", text="xylophone", answerable=False)]
    monkeypatch.setattr(score, "load_documents", lambda domain: {"a": "Some words here."})
    monkeypatch.setattr(embed, "available", model_is_there)
    for refused in (True, False):
        answer = SimpleNamespace(refused=refused)
        monkeypatch.setattr(score, "answer_question", lambda *_, answer=answer: answer)
        assert [r.answered for r in score.run(asked)] == [not refused]


# --- the README ---


@pytest.mark.parametrize("part", ["tuning", "final"])
def test_the_readme_shows_what_was_measured(part):
    shown = score.readme_block(score.README.read_text(encoding="utf-8"), part)
    assert shown == score.readme_table(part), "Run: python eval/score.py --readme"


def test_the_measurement_is_about_todays_code(questions):
    """Only the tuning half: the final one was scored once, and stays as it was."""
    data, _ = score.recorded("tuning", questions)
    assert data["fingerprint"] == score.fingerprint(), "Run: python eval/score.py --readme"


def test_a_new_run_agrees_with_the_recorded_one(questions, monkeypatch):
    """Up to a few questions, because processors round the model's numbers differently."""
    monkeypatch.setattr(embed, "available", model_is_there)
    _, before = score.recorded("tuning", questions)
    now = score.run([q for q in questions if q.part == "tuning"])
    assert [r.question.id for r in now] == [r.question.id for r in before]
    pairs = list(zip(before, now, strict=True))
    assert sum(a.answered != b.answered for a, b in pairs) <= 4
    found = [(a.rank or 99) <= score.K for a in before], [(b.rank or 99) <= score.K for b in now]
    assert sum(a != b for a, b in zip(*found, strict=True)) <= 4
    assert all(abs(a.score - b.score) < 0.05 for a, b in pairs)
