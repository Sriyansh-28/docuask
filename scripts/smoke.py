"""Check a running DocuAsk from the outside. Standard library only.

python scripts/smoke.py https://your-app.onrender.com
python scripts/smoke.py http://127.0.0.1:7860 --fill

Free servers sleep, so the first request may take a minute or two.
--fill also uploads several documents of the largest size allowed, which is what
would crash a small server.

If the server has an LLM key, this also checks that the answers really come from
the LLM. The app hides a failing LLM by quoting the document, so only this tells.
"""

import http.cookiejar
import json
import random
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from itertools import accumulate

LARGEST = 600_000  # MAX_TEXT_CHARS in backend/app/main.py
FORM = "application/x-www-form-urlencoded"


def long_text(size: int, seed: int = 0, vocabulary: int = 60_000) -> str:
    """Made-up text whose word frequencies fall off the way real text does.

    The most frequent words are English, so that the app takes it for English.
    """
    letters = random.Random(1)
    words = [
        "".join(letters.choices("abcdefghijklmnopqrstuvwxyz", k=letters.randint(3, 9)))
        for _ in range(vocabulary)
    ]
    words[:4] = ["the", "and", "for", "with"]
    weights = list(accumulate(1 / (rank + 1) for rank in range(vocabulary)))
    picker = random.Random(seed)
    sentences, length = [], 0
    while length < size:
        sentence = " ".join(picker.choices(words, cum_weights=weights, k=16)) + ". "
        sentences.append(sentence)
        length += len(sentence)
    return "".join(sentences)[:size]


def make_pdf(pages: list[str]) -> bytes:
    """A small, valid PDF of plain English text."""

    def quoted(line: str) -> str:
        for character in "\\()":
            line = line.replace(character, "\\" + character)
        return f"({line}) '"

    count = len(pages)
    kids = " ".join(f"{4 + 2 * number} 0 R" for number in range(count))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for number, text in enumerate(pages):
        shown = " ".join(quoted(line) for line in textwrap.wrap(text, 95))
        stream = f"BT /F1 10 Tf 12 TL 40 780 Td {shown} ET"
        objects += [
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {5 + 2 * number} 0 R /Resources << /Font << /F1 3 0 R >> >> >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        ]
    body, offsets = "%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n"
    table = "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    return (
        f"{body}xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    ).encode("latin-1")


class Visitor:
    """A browser: it keeps the cookie that opens its own workspace."""

    def __init__(self, base: str) -> None:
        self.base = base
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self.opener = urllib.request.build_opener(jar)

    def call(
        self,
        path: str,
        data: bytes | None = None,
        kind: str = "application/json",
        method: str | None = None,
    ) -> tuple[int, bytes]:
        request = urllib.request.Request(
            self.base + path, data, {"Content-Type": kind}, method=method
        )
        try:
            with self.opener.open(request, timeout=90) as reply:
                return reply.status, reply.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def upload(self, text: str):
        form = urllib.parse.urlencode({"text": text}).encode()
        status, body = self.call("/api/documents", form, FORM)
        return status, json.loads(body)

    def upload_pdf(self, pages: list[str]):
        edge = "docuask-smoke-test"
        head = (
            f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="smoke.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        )
        form = head.encode() + make_pdf(pages) + f"\r\n--{edge}--\r\n".encode()
        kind = f"multipart/form-data; boundary={edge}"
        status, body = self.call("/api/documents", form, kind)
        return status, json.loads(body)

    def ask(self, document_id: str, question: str):
        body = json.dumps({"document_id": document_id, "question": question}).encode()
        status, reply = self.call("/api/ask", body)
        return status, json.loads(reply)

    def wait_until_prepared(self, document_id: str, seconds: int = 180) -> dict:
        """Wait for the background job. Asking is also what keeps it going."""
        deadline = time.monotonic() + seconds
        while True:
            state = json.loads(self.call(f"/api/documents/{document_id}")[1])
            if state["search"] != "preparing" or time.monotonic() > deadline:
                return state
            time.sleep(0.5)


def wait_until_awake(base: str, seconds: int = 180) -> dict:
    deadline = time.monotonic() + seconds
    while True:
        try:
            status, body = Visitor(base).call("/api/health")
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

    visitor = Visitor(base)
    status, page = visitor.call("/")
    expect("the web page loads", status == 200 and b'id="root"' in page, status)

    facts = [
        "The warranty on the pump lasts 24 months from delivery.",
        "Filters must be replaced every 90 days. Support is open from Monday to Friday.",
    ]
    question = "How long does the pump warranty last?"
    for kind, (status, document) in {
        "pasted text": visitor.upload(" ".join(facts)),
        "a PDF": visitor.upload_pdf(facts),
    }.items():
        expect(f"{kind} can be uploaded", status == 201, document)
        status, answer = visitor.ask(document["document_id"], question)
        expect(f"{kind}: the answer comes back", status == 200 and "24" in answer["answer"], answer)
        expect(f"{kind}: the source is shown", "24 months" in answer["sources"][0]["text"], answer)
    expect("a PDF: the page is shown", answer["sources"][0]["first_page"] == 1, answer)

    if health["search_by_meaning"]:
        state = visitor.wait_until_prepared(document["document_id"])
        expect("a PDF: search by meaning is ready", state["search"] == "meaning", state)
        status, answer = visitor.ask(document["document_id"], question)
        source = answer["sources"][0]
        expect("search by meaning finds it too", "24 months" in source["text"], answer)
        expect("and says how close it is", source["score"] > 0.5, answer)
        _, answer = visitor.ask(document["document_id"], "What is the capital of Mongolia?")
        expect("it refuses what isn't in there", answer["refused"], answer)

    if health["llm_enabled"]:
        _, answer = visitor.ask(document["document_id"], question)
        error = json.loads(visitor.call("/api/health")[1])["llm_error"]
        expect("the LLM wrote the answer, with a real source", answer["generated"], error)
        # Close enough to the text to reach the LLM, which has to say no itself.
        _, answer = visitor.ask(document["document_id"], "What colour is the pump?")
        expect("the LLM sticks to the document", answer["refused"], answer)

    stranger = Visitor(base)
    stranger.upload("Something else.")
    status, reply = stranger.ask(document["document_id"], question)
    expect("another visitor can't ask about it", status == 404, reply)
    status, reply = stranger.call(f"/api/documents/{document['document_id']}", method="DELETE")
    expect("another visitor can't delete it", status == 404, reply)

    status, reply = visitor.upload("word " * (LARGEST // 5 + 1))
    expect("a document that is too long is refused", status == 413, reply)
    try:
        status, reply = visitor.call("/api/documents", b"x" * (12 * 1024 * 1024), FORM)
    except OSError as error:  # the server may hang up before taking it all
        status, reply = 413, error
    expect("a huge request is refused", status == 413, reply)
    status, reply = visitor.ask("missing", "Anything?")
    expect("an unknown document gives a clear error", status == 404, reply)

    if "--fill" in sys.argv:
        for number in range(6):
            text = long_text(LARGEST, seed=number)
            other = Visitor(base)  # one workspace only has room for two of these
            status, document = other.upload(text)
            expect(f"large document {number + 1} uploads", status == 201, document)
            status, answer = other.ask(document["document_id"], text[5000:5060])
            expect(f"large document {number + 1} answers", status == 200, answer)
            other.call(f"/api/documents/{document['document_id']}", method="DELETE")
        status, _ = visitor.call("/api/health")
        expect("still healthy afterwards", status == 200, status)

    status, stats = visitor.call("/api/stats")
    asked = json.loads(stats)["total_questions"]
    own = 2 + 2 * health["search_by_meaning"] + 2 * health["llm_enabled"]
    expect("only your own questions are counted", asked == own, asked)

    status, documents = visitor.call("/api/documents")
    for document in json.loads(documents)["documents"]:
        status, _ = visitor.call(f"/api/documents/{document['document_id']}", method="DELETE")
        expect("a document can be deleted", status == 204, status)


if __name__ == "__main__":
    main()
