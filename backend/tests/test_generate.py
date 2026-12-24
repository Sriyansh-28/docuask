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


@pytest.fixture
def llm(monkeypatch):
    """A stand-in provider. Set ``reply`` to choose what it does next."""

    class Provider:
        reply = staticmethod(lambda: (200, {"choices": [{"message": {"content": "Two years."}}]}))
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
    assert generate.generate_answer("anything", ["a passage"]) is None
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
    assert "The warranty lasts two years." in body["messages"][1]["content"]


def test_reasoning_settings_are_only_sent_to_models_that_have_them(llm, monkeypatch):
    monkeypatch.setattr(generate, "_MODEL", "some-other-model")
    ask()
    assert "reasoning_effort" not in llm.requests[0][2]


@pytest.mark.parametrize(
    "answer",
    [
        {"choices": [{"message": {"content": None}}]},  # spent its budget on reasoning
        {"choices": [{"message": {"content": "  "}}]},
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

    llm.reply = lambda: (200, {"choices": [{"message": {"content": "Two years."}}]})
    ask()
    assert client.get("/health").json()["llm_error"] is None
