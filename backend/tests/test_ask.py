"""Tests for the retrieval + chat loop (Session 3)."""

import pytest
from fastapi.testclient import TestClient

from app import answer
from app.answer import Hit
from app.citations import find_quote, is_one_sentence
from app.main import app
from app.parsing import Chunk
from app.retrieval import KeywordIndex, best_sentence, is_english

client = TestClient(app)

FACTS = [
    "The mitochondria is the powerhouse of the cell.",
    "Python is a popular programming language for data science.",
    "The Eiffel Tower is located in Paris, France.",
]


def _ingest(text: str) -> str:
    response = client.post("/documents", data={"text": text})
    assert response.status_code == 201
    return response.json()["document_id"]


def test_index_ranks_relevant_chunk_first():
    assert KeywordIndex(FACTS).search("Where is the Eiffel Tower?", k=1) == [2]


def test_best_sentence_picks_overlapping_sentence():
    passage = " ".join(FACTS)
    assert "Eiffel" in best_sentence(passage, "Where is the Eiffel Tower?")


def test_ask_returns_relevant_passage_and_answer():
    doc_id = _ingest(" ".join(FACTS))
    response = client.post(
        "/ask",
        json={"document_id": doc_id, "question": "Where is the Eiffel Tower?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert "Paris" in body["sources"][0]["text"]
    assert "Eiffel" in body["answer"] or "Paris" in body["answer"]
    assert body["sources"][0]["chunk_index"] >= 0


def test_ask_empty_question_is_rejected():
    doc_id = _ingest(" ".join(FACTS))
    response = client.post("/ask", json={"document_id": doc_id, "question": "   "})
    assert response.status_code == 400


def test_ask_unknown_document_returns_404():
    response = client.post(
        "/ask", json={"document_id": "does-not-exist", "question": "Hello?"}
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("facts", "question", "expected"),
    [
        (
            ["वारंटी दो साल तक चलती है।", "फ़िल्टर हर महीने बदलें।", "रिटर्न मुफ़्त हैं।"],
            "वारंटी कितने साल चलती है?",
            "दो साल",
        ),
        (["保修期为两年。", "每月更换过滤器。", "退货免费。"], "保修期多久？", "两年"),
        (
            ["ਵਾਰੰਟੀ ਦੋ ਸਾਲ ਹੈ।", "ਫਿਲਟਰ ਹਰ ਮਹੀਨੇ ਬਦਲੋ।", "ਵਾਪਸੀ ਮੁਫ਼ਤ ਹੈ।"],
            "ਵਾਰੰਟੀ ਕਿੰਨੇ ਸਾਲ ਹੈ?",
            "ਦੋ ਸਾਲ",
        ),
        (["Die Prüfung dauert zwei Tage.", "Öl monatlich wechseln."], "Wann Öl wechseln?", "Öl"),
    ],
    ids=["hindi", "chinese", "punjabi", "german"],
)
def test_documents_in_other_languages_can_be_asked_about(facts, question, expected):
    assert expected in facts[KeywordIndex(facts).search(question, k=1)[0]]

    body = {"document_id": _ingest(" ".join(facts)), "question": question}
    response = client.post("/ask", json=body)
    assert response.status_code == 200, response.text
    assert expected in response.json()["answer"]


def test_a_document_of_single_letters_can_be_asked_about():
    body = {"document_id": _ingest("a b c d e"), "question": "what is a?"}
    response = client.post("/ask", json=body)
    assert response.status_code == 200


def test_question_has_a_maximum_length():
    doc_id = _ingest(" ".join(FACTS))
    ok = client.post("/ask", json={"document_id": doc_id, "question": "x" * 1000})
    assert ok.status_code == 200
    too_long = client.post("/ask", json={"document_id": doc_id, "question": "x" * 1001})
    assert too_long.status_code == 422


@pytest.mark.parametrize(
    ("text", "english"),
    [
        ("The warranty lasts two years. Returns are free.", True),
        # A resume has few small words, but it is what many visitors will try.
        (
            "Senior software engineer. Python, Java, Kubernetes. Built data pipelines for retail "
            "analytics. Led a team of five. Bachelor of Technology, 2025.",
            True,
        ),
        ("Die Garantie dauert zwei Jahre. Das Gerät ist in der Werkstatt.", False),
        ("De garantie is geldig voor de duur van twee jaar en de filters zijn gratis.", False),
        ("Garanti do saal ki hai or filter har mahine badalna hai to theek rahega", False),
        ("वारंटी दो साल तक चलती है।", False),
        ("保修期为两年。", False),
        ("4711 0815 !!!", False),
    ],
)
def test_only_english_goes_to_the_english_model(text, english):
    assert is_english(text) is english


# --- refusing ---


def test_a_question_that_shares_no_word_with_the_document_is_refused():
    body = {"document_id": _ingest("Filters are blue. Pumps are red."), "question": "Quantum?"}
    reply = client.post("/ask", json=body).json()
    assert reply["refused"] is True
    assert reply["sentences"] == reply["sources"] == []


def _hit(score: float | None) -> Hit:
    return Hit(0, Chunk("The warranty lasts two years. Returns are free.", 0, 47), score)


def test_weak_evidence_is_refused_without_asking_the_llm(monkeypatch):
    asked = []
    monkeypatch.setattr(answer, "write_draft", lambda *a: asked.append(a))
    assert answer.answer_question("warranty?", [_hit(answer.MIN_CLOSENESS - 0.01)]).refused
    assert asked == []
    assert not answer.answer_question("warranty?", [_hit(answer.MIN_CLOSENESS)]).refused
    assert not answer.answer_question("warranty?", [_hit(None)]).refused  # keyword search
    assert len(asked) == 2


def test_a_quoted_answer_points_to_itself():
    (sentence,) = answer.answer_question("How long is the warranty?", [_hit(0.9)]).sentences
    (start, end), text = sentence.places[0], _hit(0.9).chunk.text
    assert text[start:end] == sentence.text == "The warranty lasts two years."


# --- is the quote in the passage? ---

PASSAGE = 'The "Warranty Period" lasts two (2) years, starting at delivery. Returns are free.'


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        ("lasts two (2) years", ["lasts two (2) years"]),
        ("the warranty period LASTS  two 2 years.", ['The "Warranty Period" lasts two (2) years']),
        (
            "Warranty Period lasts ... starting at delivery",
            ['Warranty Period" lasts', "starting at delivery"],
        ),
        ("lasts three years", None),
        ("two years lasts", None),  # the right words in the wrong order
        ("starting at delivery … Warranty Period lasts", None),
        ("the ... two ... free", None),  # single words can be joined to anything
        ("two years starting", None),  # the 2 is missing
        ("are free", None),
        ("", None),
        ("...", None),
    ],
)
def test_finding_a_quote(quote, found):
    places = find_quote(quote, PASSAGE)
    assert (places and [PASSAGE[start:end] for start, end in places]) == found


def test_finding_a_quote_in_other_scripts_and_short_passages():
    assert find_quote("保修期为两年", "说明。保修期为两年。") == [(3, 9)]
    assert find_quote("वारंटी दो साल", "वारंटी दो साल तक चलती है।") is not None
    assert find_quote("Two years.", "Two years.") == [(0, 9)]


@pytest.mark.parametrize(
    ("text", "one"),
    [
        ("The warranty lasts two years.", True),
        ("The warranty lasts two years", True),
        ("Dr. Smith pays $5,000.50 to Acme Inc. by 1 May.", True),
        ("See Sec. 4 of the U.S. rules, e.g. No. 7.", True),
        ("J. Doe signs it (see page 3).", True),
        ("It lasts two years. It covers theft.", False),
        ('He said "two years." It covers theft.', False),
        ("it lasts 24 months. it covers theft", False),
        ("Really? Yes.", False),
        ("保修期为两年。退货免费。", False),
        ("保修期为两年。", True),
        ("वारंटी दो साल है। रिटर्न मुफ़्त हैं।", False),
    ],
)
def test_one_sentence_or_more(text, one):
    assert is_one_sentence(text) is one
