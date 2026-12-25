"""The gate in CI (eval/gate.py). One that never closes would be worse than none."""

import json
from dataclasses import replace

import numpy as np
import pytest

import gate
import score
from app import embed

HUNDRED = {f"q{n}": n < 90 for n in range(100)}  # 90 of 100 found


def changed(lost: int = 0, won: int = 0) -> dict[str, bool]:
    now = dict(HUNDRED)
    for n in range(lost):
        now[f"q{n}"] = False
    for n in range(won):
        now[f"q{99 - n}"] = True
    return now


@pytest.mark.parametrize(
    ("lost", "won", "passes"),
    [
        (0, 0, True),
        (4, 0, True),  # 1 in 16: a coin does that
        (5, 0, False),  # 1 in 32
        (6, 2, True),
        (8, 1, False),
        (0, 9, True),
        (30, 0, False),
    ],
)
def test_only_a_drop_beyond_the_noise_closes_it(lost, won, passes):
    passed, text = gate.check(HUNDRED, changed(lost, won))
    assert passed is passes
    assert ("FAILED" in text) is not passes


def test_small_drops_add_up():
    """Each step alone is noise. The baseline stays where it is, so together they aren't."""
    steps = [changed(lost=n) for n in (2, 4, 6)]
    assert [gate.check(HUNDRED, now)[0] for now in steps] == [True, True, False]


def test_it_says_which_questions_were_lost():
    _, text = gate.check(HUNDRED, changed(lost=2, won=1))
    assert "Lost: q0, q1\n" in text and "Won: q99\n" in text
    assert "90/100 = 90%" in text and "89/100 = 89%" in text


def test_other_questions_need_a_new_baseline():
    now = changed()
    del now["q5"]
    passed, text = gate.check(HUNDRED, now)
    assert not passed and "--save" in text


def test_the_saved_baseline_is_about_todays_questions():
    before = json.loads(gate.BASELINE.read_text(encoding="utf-8"))
    assert before.keys() == {gate.name_of(q) for q in gate.questions()}


def test_a_question_that_was_reworded_is_another_question():
    """Its number stays the same, but the baseline is about the old wording."""
    question = gate.questions()[0]
    names = {gate.name_of(question)}
    for change in ({"text": "Why?"}, {"evidence": ["Because."]}, {"document": "other"}):
        names.add(gate.name_of(replace(question, **change)))
    assert len(names) == 4
    # Ticking it off in the spreadsheet changes nothing.
    assert gate.name_of(replace(question, checked=True)) in names


def test_saved_vectors_are_not_used_after_the_model_code_changed(tmp_path, monkeypatch):
    """Otherwise the scorer and the gate would go on measuring the old search."""

    class Model:
        def __init__(self, value):
            self.value = value

        def question(self, text):
            return np.array([self.value])

    source = tmp_path / "embed.py"
    source.write_text("prefix = 'a'", encoding="utf-8")
    monkeypatch.setattr(embed, "__file__", str(source))
    monkeypatch.setattr(embed, "available", lambda: True)
    monkeypatch.setattr(score, "CACHE", tmp_path)

    def ask(value):
        monkeypatch.setattr(embed, "Embedder", lambda threads: Model(value))
        vectors = score.Vectors()
        answer = vectors.question("Why?")[0]
        vectors.save()
        return answer

    assert ask(1.0) == 1.0
    assert ask(2.0) == 1.0  # the same code: no need to do it again
    source.write_text("prefix = 'b'", encoding="utf-8")
    assert ask(2.0) == 2.0
