"""Check a running DocuAsk from the outside. Standard library only.

python scripts/smoke.py https://your-app.onrender.com
python scripts/smoke.py http://127.0.0.1:7860 --fill

Free servers sleep, so the first request may take a minute or two.
--fill also uploads several documents of the largest size allowed, which is what
would crash a small server.
"""

import json
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from itertools import accumulate

LARGEST = 600_000  # MAX_TEXT_CHARS in backend/app/main.py


def long_text(size: int, seed: int = 0, vocabulary: int = 60_000) -> str:
    """Made-up text whose word frequencies fall off the way real text does."""
    letters = random.Random(1)
    words = [
        "".join(letters.choices("abcdefghijklmnopqrstuvwxyz", k=letters.randint(3, 9)))
        for _ in range(vocabulary)
    ]
    weights = list(accumulate(1 / (rank + 1) for rank in range(vocabulary)))
    picker = random.Random(seed)
    sentences, length = [], 0
    while length < size:
        sentence = " ".join(picker.choices(words, cum_weights=weights, k=16)) + ". "
        sentences.append(sentence)
        length += len(sentence)
    return "".join(sentences)[:size]


def call(url: str, data: bytes | None = None, kind: str = "application/json", timeout: int = 90):
    request = urllib.request.Request(url, data, {"Content-Type": kind})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def upload(base: str, text: str):
    form = urllib.parse.urlencode({"text": text}).encode()
    status, body = call(f"{base}/api/documents", form, "application/x-www-form-urlencoded")
    return status, json.loads(body)


def ask(base: str, document_id: str, question: str):
    body = json.dumps({"document_id": document_id, "question": question}).encode()
    status, reply = call(f"{base}/api/ask", body)
    return status, json.loads(reply)


def wait_until_awake(base: str, seconds: int = 180) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        try:
            status, body = call(f"{base}/api/health")
            if status == 200:
                return json.loads(body)
        except (OSError, ValueError):
            pass  # still starting
        if time.monotonic() > deadline:
            sys.exit(f"FAIL  no healthy reply from {base} in {seconds} seconds")
        time.sleep(2)


def expect(label: str, passed: bool, detail: object = "") -> None:
    if not passed:
        sys.exit(f"FAIL  {label}: {detail}")
    print(f"ok    {label}", flush=True)


def main() -> None:
    base = sys.argv[1].rstrip("/")
    health = wait_until_awake(base)
    print(f"ok    awake, version {health['version']}, LLM answers {health['llm_enabled']}")

    status, page = call(f"{base}/")
    expect("the web page loads", status == 200 and b'id="root"' in page, status)

    facts = (
        "The warranty on the pump lasts 24 months from delivery. "
        "Filters must be replaced every 90 days. "
        "Support is open from Monday to Friday."
    )
    status, document = upload(base, facts)
    expect("a document can be uploaded", status == 201, document)
    status, answer = ask(base, document["document_id"], "How long does the pump warranty last?")
    expect("the answer comes back", status == 200 and "24" in answer["answer"], answer)
    expect("the source passage is shown", "24 months" in answer["source_passage"], answer)

    status, reply = upload(base, "word " * (LARGEST // 5 + 1))
    expect("a document that is too long is refused", status == 413, reply)
    status, reply = ask(base, "missing", "Anything?")
    expect("an unknown document gives a clear error", status == 404, reply)

    if "--fill" in sys.argv:
        for number in range(6):
            text = long_text(LARGEST, seed=number)
            status, document = upload(base, text)
            expect(f"large document {number + 1} uploads", status == 201, document)
            status, answer = ask(base, document["document_id"], text[5000:5060])
            expect(f"large document {number + 1} answers", status == 200, answer)
        status, _ = call(f"{base}/api/health")
        expect("still healthy afterwards", status == 200, status)

    status, stats = call(f"{base}/api/stats")
    expect("questions are counted", status == 200, stats)


if __name__ == "__main__":
    main()
