"""Recording LLM answers (eval/answers.py), with a stand-in for the LLM."""

import json

import pytest

import answers
from app import generate
from app.generate import Claim, Draft

PASSAGE = "The warranty lasts two years. Returns are free."


def case(name: str, answerable=True, weak=False, evidence=(0,), setup="today") -> answers.Case:
    return answers.Case(name, "Why?", answerable, weak, [PASSAGE], list(evidence), setup)


GOOD = Draft(True, [Claim("Two years.", 1, "warranty lasts two years")])
NO = Draft(False, [])


def count(cases, path):
    return answers.report({c.id for c in cases}, answers.load(path), "final")


@pytest.fixture
def llm(monkeypatch):
    """Gives these replies in order. A text is an error, such as "HTTP 429"."""

    def replies(*queue):
        queue = list(queue)

        def write_draft(*_):
            reply = queue.pop(0)
            generate.last_error = reply if isinstance(reply, str) else None
            return None if isinstance(reply, str) else reply

        monkeypatch.setattr(generate, "write_draft", write_draft)
        return queue

    monkeypatch.setattr(generate, "last_error", None)
    return replies


def test_it_goes_on_the_next_day_where_it_stopped(llm, tmp_path):
    path, cases, waits = tmp_path / "x" / "final.jsonl", [case("1"), case("2"), case("3")], []
    left = llm(GOOD, "HTTP 429", "HTTP 429", "HTTP 429")
    assert answers.ask_missing(cases, path, waits.append) == "HTTP 429 after 1 of 3"
    assert left == [] and waits == [16, 65, 65]
    assert count(cases, path).startswith("Not measured yet: 2 of 3")

    llm(NO, GOOD)
    assert answers.ask_missing(cases, path, waits.append) is None
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == ["1", "2", "3"]
    llm()  # nothing left to ask
    assert answers.ask_missing(cases, path, waits.append) is None


def test_a_wrong_key_saves_nothing(llm, tmp_path):
    llm("HTTP 401")
    path = tmp_path / "final.jsonl"
    assert answers.ask_missing([case("1")], path, print) == "HTTP 401 after 0 of 1"
    assert not path.exists()


def test_weak_evidence_costs_no_question(llm, tmp_path):
    llm()
    weak = case("1", answerable=False, weak=True)
    assert answers.ask_missing([weak], tmp_path / "final.jsonl", print) is None


def test_the_count(llm, tmp_path):
    two = Draft(
        True,
        [Claim("Two years.", 1, "warranty lasts two years"), Claim("Red.", 1, "it is all red")],
    )
    cases = [
        case("good"),
        case("one of two is made up", evidence=()),  # and the other isn't the known evidence
        case("wrongly refused"),
        case("rightly refused", answerable=False),
        case("rightly refused, too far away", answerable=False, weak=True),
        case("wrongly answered", answerable=False),
        case("no use"),
    ]
    llm(GOOD, two, NO, NO, GOOD, "JSONDecodeError")
    path = tmp_path / "final.jsonl"
    assert answers.ask_missing(cases, path, lambda _: None) is None
    text = count(cases, path)
    assert "before the check | 3/4 = 75%" in text
    assert "known evidence | 1/2 = 50%" in text
    assert "when it should refuse | 2/3 = 67%" in text
    assert "when it should answer | 1/4 = 25%" in text
    assert "weren't usable | 1/6 = 17%" in text


def test_replies_to_an_older_prompt_are_asked_again(llm, tmp_path):
    path = tmp_path / "final.jsonl"
    llm(NO)
    answers.ask_missing([case("1", setup="yesterday")], path, print)
    assert "when it should answer | 1/1" in count([case("1")], path)
    llm(GOOD)
    assert answers.ask_missing([case("1")], path, print) is None
    assert "when it should answer | 0/1" in count([case("1")], path)


def test_the_readme_shows_what_is_recorded():
    known = answers.load(answers.FOLDER / "final.jsonl")
    text = answers.report(answers.ids_of("final"), known, "final")
    readme = answers.score.README.read_text(encoding="utf-8")
    shown = readme.split(answers.START)[1].split(answers.END)[0].strip()
    assert shown == text, "Run: python eval/answers.py --part final --readme"
