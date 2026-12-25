"""Written answers from an LLM, checked against a local server that speaks the same HTTP.

CI has no key, so the real provider is checked by hand (see scripts/smoke.py).
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import generate
from app.main import app

client = TestClient(app)


def says(*sentences: tuple[str, int, str], answered: bool = True) -> dict:
    """A provider's reply. Each sentence is its text, its passage and its quote."""
    items = [{"text": t, "passage": p, "quote": q} for t, p, q in sentences]
    content = json.dumps({"answered": answered, "sentences": items})
    return {"choices": [{"message": {"content": content}}]}


GOOD = says(("Two years.", 1, "The warranty lasts two years"))


@pytest.fixture
def llm(monkeypatch):
    """A stand-in provider. Set ``reply`` to choose what it does next."""

    class Provider:
        reply = staticmethod(lambda: (200, GOOD))
        requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            provider.requests.append((self.path, dict(self.headers), body))
            status, answer = provider.reply()
            data = json.dumps(answer).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass  # the app stopped waiting

        def log_message(self, *_):
            pass

    provider = Provider()
    provider.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(generate, "_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    yield provider
    server.shutdown()
    server.server_close()


def ask() -> dict:
    text = "The warranty lasts two years. Returns are free."
    document = client.post("/documents", data={"text": text}).json()["document_id"]
    body = {"document_id": document, "question": "How long is the warranty?"}
    response = client.post("/ask", json=body)
    assert response.status_code == 200
    return response.json()


def test_no_key_means_the_answer_is_quoted(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert generate.llm_available() is False
    assert generate.write_draft("anything", ["a passage"]) is None
    reply = ask()
    assert reply["generated"] is False
    assert "two years" in reply["answer"]


def test_what_is_sent_to_the_llm(llm):
    reply = ask()
    assert (reply["generated"], reply["answer"]) == (True, "Two years.")

    path, headers, body = llm.requests[0]
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    # Cloudflare, in front of Groq, turns away Python's default agent.
    assert "python" not in headers["User-Agent"].lower()
    assert body["model"] == generate._MODEL
    assert body["max_completion_tokens"] == 1024
    assert body["reasoning_effort"] == "low"
    assert "How long is the warranty?" in body["messages"][1]["content"]
    assert "[1] The warranty lasts two years." in body["messages"][1]["content"]
    # Groq only accepts a strict shape when every field is required.
    shape = body["response_format"]["json_schema"]
    assert shape["strict"] is True
    sentence = shape["schema"]["properties"]["sentences"]["items"]
    for part in (shape["schema"], sentence):
        assert part["required"] == list(part["properties"])
        assert part["additionalProperties"] is False


def test_reasoning_settings_are_only_sent_to_models_that_have_them(llm, monkeypatch):
    monkeypatch.setattr(generate, "_MODEL", "some-other-model")
    ask()
    assert "reasoning_effort" not in llm.requests[0][2]


@pytest.mark.parametrize(
    "answer",
    [
        {"choices": [{"message": {"content": None}}]},  # spent its budget on reasoning
        {"choices": [{"message": {"content": "  "}}]},
        {"choices": [{"message": {"content": "Two years."}}]},  # not the shape we asked for
        {"choices": [{"message": {"content": '{"answered": true, "sentences": [{}]}'}}]},
        {"choices": [{"message": {"content": '{"answered": true, "sentences": []}'}}]},
        {"choices": []},
        {"unexpected": "shape"},
        ["not even an object"],
    ],
)
def test_unusable_reply_falls_back_to_a_quote(llm, answer):
    llm.reply = lambda: (200, answer)
    reply = ask()
    assert reply["generated"] is False
    assert "two years" in reply["answer"]


def test_slow_provider_does_not_hold_up_the_answer(llm, monkeypatch):
    assert 5 <= generate.TIMEOUT_SECONDS <= 30
    monkeypatch.setattr(generate, "TIMEOUT_SECONDS", 0.3)

    def slow():
        time.sleep(3)
        return 200, {}

    llm.reply = slow
    start = time.monotonic()
    assert ask()["generated"] is False
    assert time.monotonic() - start < 2
    assert len(llm.requests) == 1  # no retries: the quote is ready


def test_health_reports_a_failure_without_the_providers_message(llm):
    """Groq's rate-limit message names the account's organisation. /health is public."""
    message = "Rate limit reached in organization org_private"
    llm.reply = lambda: (429, {"error": {"message": message}})
    assert ask()["generated"] is False
    health = client.get("/health")
    assert "org_private" not in health.text
    assert "429" in health.json()["llm_error"]

    llm.reply = lambda: (200, GOOD)
    ask()
    assert client.get("/health").json()["llm_error"] is None


# --- sources that don't hold up ---


def test_every_sentence_points_to_its_source(llm):
    llm.reply = lambda: (
        200,
        says(
            ("It is covered for two years.", 1, "warranty lasts two years"),
            ("Sending it back costs nothing.", 1, "Returns are free."),
        ),
    )
    reply = ask()
    assert reply["answer"] == "It is covered for two years. Sending it back costs nothing."
    assert [s["source"] for s in reply["sentences"]] == [0, 0]
    (source,) = reply["sources"]
    marked = [source["text"][start:end] for start, end in source["highlights"]]
    assert marked == ["warranty lasts two years", "Returns are free"]


@pytest.mark.parametrize(
    "bad",
    [
        ("Three years.", 1, "The warranty lasts three years"),  # not in the passage
        ("Two years.", 2, "The warranty lasts two years"),  # there is no passage 2
        ("Two years.", 0, "The warranty lasts two years"),
        ("Two years.", -1, "The warranty lasts two years"),
        ("Two years.", 1, ""),
        ("Two years.", 1, "The"),  # proves nothing
        # One real quote can't stand for two sentences.
        ("Two years. It also covers theft.", 1, "The warranty lasts two years"),
        ("Two years! Really? Yes.", 1, "The warranty lasts two years"),
    ],
)
def test_a_sentence_without_a_real_source_is_not_shown(llm, bad):
    good = ("Returns cost nothing.", 1, "Returns are free")
    llm.reply = lambda: (200, says(bad, good))
    assert ask()["answer"] == "Returns cost nothing."

    # With nothing left, the document is quoted instead.
    llm.reply = lambda: (200, says(bad))
    reply = ask()
    assert (reply["generated"], reply["refused"]) == (False, False)
    assert reply["answer"] == "The warranty lasts two years."


def test_the_llm_may_say_that_the_answer_is_not_there(llm):
    llm.reply = lambda: (200, says(answered=False))
    reply = ask()
    assert reply["refused"] is True and reply["sentences"] == []
    assert "couldn't find" in reply["answer"]
    assert "warranty" in reply["sources"][0]["text"]  # the closest passage, to check

    # Even if it adds something: it said itself that this is no answer.
    llm.reply = lambda: (200, says(("Two years.", 1, "lasts two years"), answered=False))
    assert ask()["refused"] is True


def test_only_cited_passages_are_shown(llm):
    filler = "The staff looks after the pump and the garden every day of the week. " * 14
    text = f"The pump is blue. {filler} The pump has a warranty of two years. {filler}"
    document = client.post("/documents", data={"text": text}).json()["document_id"]

    def cite_the_second():
        sent = llm.requests[-1][2]["messages"][1]["content"]
        passages = sent.split("\n\nQuestion:")[0].split("\n\n[")[1:]
        number = next(n for n, p in enumerate(passages, 1) if "warranty of two years" in p)
        return 200, says(("Two years.", number, "a warranty of two years"))

    llm.reply = cite_the_second
    body = {"document_id": document, "question": "Is the pump blue?"}
    reply = client.post("/ask", json=body).json()
    assert len(llm.requests[-1][2]["messages"][1]["content"].split("\n\n[")) > 2
    assert len(reply["sources"]) == 1 and reply["sentences"][0]["source"] == 0
    assert "warranty of two years" in reply["sources"][0]["text"]
