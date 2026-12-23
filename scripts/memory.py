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
import time
from pathlib import Path

from smoke import LARGEST, ask, long_text, upload, wait_until_awake

BACKEND = Path(__file__).resolve().parents[1] / "backend"
BASE = "http://127.0.0.1:7899"


def every_word_different(size: int) -> str:
    return " ".join(f"{number:05x}" for number in range(size // 6 + 1))[:size]


def peak_mb(pid: int) -> int:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmHWM"):
            return int(line.split()[1]) // 1024
    raise RuntimeError("no VmHWM in /proc")


def run(texts: list[str], together: bool) -> int:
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
                status, document = upload(BASE, text)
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
    cases = [
        ("Nothing uploaded", [], False),
        ("One document, 100,000 characters", [long_text(100_000)], False),
        ("One document at the limit, 600,000 characters", [long_text(LARGEST)], False),
        ("Same size, every word different", [every_word_different(LARGEST)], False),
        ("Eight at the limit, one after another",
         [long_text(LARGEST, seed) for seed in range(8)], False),
        ("Eight at the limit, all at once",
         [long_text(LARGEST, seed) for seed in range(8)], True),
    ]
    print("| Case | Peak memory |\n|---|---|")
    for label, texts, together in cases:
        print(f"| {label} | {run(texts, together)} MB |", flush=True)


if __name__ == "__main__":
    main()
