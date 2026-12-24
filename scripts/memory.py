"""How much memory does DocuAsk need? Linux only (reads /proc).

cd backend && python ../scripts/memory.py

Starts a fresh server for each case, uploads documents, asks one question about
each, and prints the most memory the server ever held.
"""

import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from smoke import LARGEST, ask, long_text, upload, upload_pdf, wait_until_awake

BACKEND = Path(__file__).resolve().parents[1] / "backend"
BASE = "http://127.0.0.1:7899"


def every_word_different(size: int) -> str:
    return " ".join(f"{number:05x}" for number in range(size // 6 + 1))[:size]


def peak_mb(pid: int) -> int:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM"):
            return int(line.split()[1]) // 1024
    raise RuntimeError("no VmHWM in /proc")


def as_pages(text: str) -> list[str]:
    return [text[start : start + 3000] for start in range(0, len(text), 3000)]


def run(texts: list[str], together: bool, pdf: bool = False) -> int:
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, DOCUASK_DB=f"{folder}/test.db")
        env.pop("LLM_API_KEY", None)
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.server:root", "--port", "7899",
             "--log-level", "error"],
            cwd=BACKEND, env=env,
        )
        try:
            wait_until_awake(BASE, 60)
            failures = []

            def use(text: str) -> None:
                status, document = (
                    upload_pdf(BASE, as_pages(text)) if pdf else upload(BASE, text)
                )
                if status == 201:
                    status, document = ask(BASE, document["document_id"], text[5000:5060])
                # With several at once, an early document may already be dropped.
                if status not in (200, 404):
                    failures.append(document)

            threads = [threading.Thread(target=use, args=(text,)) for text in texts]
            for thread in threads:
                thread.start()
                if not together:
                    thread.join()
            for thread in threads:
                thread.join()
            if failures:
                raise RuntimeError(failures[0])
            return peak_mb(server.pid)
        finally:
            server.terminate()
            server.wait()


def main() -> None:
    eight = [long_text(LARGEST, seed) for seed in range(8)]
    # Line breaks in a PDF count as characters too, so leave a little room.
    eight_pdfs = [text[: LARGEST - 10_000] for text in eight]
    cases = [
        ("Nothing uploaded", [], False, False),
        ("One document, 100,000 characters", [long_text(100_000)], False, False),
        ("One document at the limit, 600,000 characters", eight[:1], False, False),
        ("Same size, every word different", [every_word_different(LARGEST)], False, False),
        ("Same size, as a 200-page PDF", eight_pdfs[:1], False, True),
        ("Eight at the limit, one after another", eight, False, False),
        ("Eight at the limit, all at once", eight, True, False),
        ("Eight PDFs at the limit, all at once", eight_pdfs, True, True),
    ]
    print("| Case | Peak memory |\n|---|---|")
    for label, texts, together, pdf in cases:
        print(f"| {label} | {run(texts, together, pdf)} MB |", flush=True)


if __name__ == "__main__":
    main()
