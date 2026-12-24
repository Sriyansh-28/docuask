"""Written answers from a free LLM.

With ``LLM_API_KEY`` set, the passages that were found go to an OpenAI-compatible
API (Groq by default) and come back as a short answer. Without a key, or when the
call fails, ``generate_answer`` returns None and the caller quotes the document
instead. So the app always works, with no key and no network.

The call is one plain POST. The OpenAI package did the same job, but importing it
costs seconds of CPU, and a free server has very little.

Environment variables:
  LLM_API_KEY   turns written answers on
  LLM_BASE_URL  another OpenAI-compatible API (default: Groq)
  LLM_MODEL     another model
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

from . import __version__

logger = logging.getLogger("docuask")

_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
# Groq lists shutdowns at console.groq.com/docs/deprecations.
_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")

# Someone is waiting, and the quoted answer is ready. So wait once, and not long.
TIMEOUT_SECONDS = 20

_SYSTEM = (
    "You answer questions about a document using the provided excerpts. "
    "Reply with a single short paragraph, in your own words, based only on the "
    "excerpts. If the excerpts do not contain the answer, reply exactly: "
    "\"The document doesn't seem to cover that.\" "
    "Never copy the excerpts verbatim, never include labels, headings, page "
    "numbers, or URLs, and never write new questions."
)

# What went wrong last time, for /health. That page is public, so this never
# holds the provider's own message: Groq's names the account.
last_error: str | None = None


def _key() -> str:
    # A pasted key often ends in a newline, which is not allowed in a header.
    return os.getenv("LLM_API_KEY", "").strip()


def llm_available() -> bool:
    """True when an LLM API key is configured."""
    return bool(_key())


def status() -> dict[str, object]:
    """What /health says about the LLM."""
    return {"llm_enabled": llm_available(), "llm_model": _MODEL, "llm_error": last_error}


def _complete(prompt: str) -> str:
    body: dict[str, object] = {
        "model": _MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        # Reasoning models spend part of this budget before they answer.
        "max_completion_tokens": 1024,
    }
    if "gpt-oss" in _MODEL:  # other models reject these
        body |= {"reasoning_effort": "low", "include_reasoning": False}
    request = urllib.request.Request(
        f"{_BASE_URL.rstrip('/')}/chat/completions",
        json.dumps(body).encode(),
        {
            "Authorization": f"Bearer {_key()}",
            "Content-Type": "application/json",
            # Groq's firewall turns away Python's default agent.
            "User-Agent": f"docuask/{__version__}",
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as reply:
        return json.load(reply)["choices"][0]["message"]["content"] or ""


def generate_answer(question: str, passages: list[str]) -> str | None:
    """Return a written answer based on the passages, or None to quote instead.

    Never raises: whatever goes wrong with the provider, /ask still answers.
    """
    global last_error
    if not llm_available():
        return None

    excerpts = "\n\n".join(passages)
    prompt = f'Excerpts:\n"""\n{excerpts}\n"""\n\nQuestion: {question}\n\nAnswer:'
    try:
        text = _complete(prompt).strip()
    except urllib.error.HTTPError as error:
        last_error = f"HTTP {error.code}"
        logger.warning("The LLM provider replied %s: %s", last_error, error.read(500))
        return None
    except Exception as error:  # no connection, too slow, or not the expected JSON
        # Only the type: some messages repeat the request's headers, key included.
        last_error = type(error).__name__
        logger.warning("The LLM call failed: %s", last_error)
        return None

    last_error = None if text else "empty reply"
    return text or None
