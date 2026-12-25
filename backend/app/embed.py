"""Turn text into a vector that stands for its meaning.

The model is BAAI's bge-small-en-v1.5 (MIT licence), made smaller by Xenova: 34 MB
instead of 133. It runs right here, on the CPU. No document is sent anywhere.

    python -m app.embed      # download the model, once

Without the model the app still works, and searches by keyword.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import urllib.request
from pathlib import Path

import numpy as np

MODEL_DIR = Path(os.getenv("MODEL_DIR", Path(__file__).resolve().parents[1] / "model"))
_SOURCE = (
    "https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/"
    "ea104dacec62c0de699686887e3f920caeb4f3e3/"
)
# Name on disk, path at the source, SHA-256. A changed file is refused.
FILES = (
    (
        "model.onnx",
        "onnx/model_int8.onnx",
        "bf64d05457cb391fa88d045faf5927a15ea36d96228ddf23ea970087afdc1197",
    ),
    (
        "tokenizer.json",
        "tokenizer.json",
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
)
DIMENSIONS = 384
MAX_TOKENS = 512  # what the model was trained for

# The makers' advice: questions get this in front of them, passages get nothing.
_QUESTION = "Represent this sentence for searching relevant passages: "


class Embedder:
    def __init__(self, threads: int = 1) -> None:
        # Imported here: a server without the model doesn't need the memory.
        import onnxruntime
        from tokenizers import Tokenizer

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        # It would keep the memory of the longest passage for good.
        options.enable_cpu_mem_arena = False
        self._session = onnxruntime.InferenceSession(
            str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.no_padding()  # some models' files ask for it
        self._lock = threading.Lock()

    def _embed(self, text: str) -> np.ndarray:
        # One at a time. Several at once need more memory and aren't faster on
        # one CPU. A question waits for one passage at most.
        with self._lock:
            ids = np.array([self._tokenizer.encode(text).ids], dtype=np.int64)
            inputs = {
                "input_ids": ids,
                "attention_mask": np.ones_like(ids),
                "token_type_ids": np.zeros_like(ids),
            }
            first_token = self._session.run(None, inputs)[0][0, 0]
        return first_token / np.linalg.norm(first_token)

    def passage(self, text: str) -> np.ndarray:
        return self._embed(text)

    def question(self, text: str) -> np.ndarray:
        return self._embed(_QUESTION + text)


_embedder: Embedder | None = None
_loading = threading.Lock()


def available() -> bool:
    return all((MODEL_DIR / name).is_file() for name, _, _ in FILES)


def get_embedder() -> Embedder:
    """The model, loaded when it is first needed."""
    global _embedder
    with _loading:
        if _embedder is None:
            _embedder = Embedder()
        return _embedder


def download() -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, path, expected in FILES:
        target = MODEL_DIR / name
        if target.is_file() and _sha256(target.read_bytes()) == expected:
            continue
        with urllib.request.urlopen(_SOURCE + path, timeout=120) as reply:
            content = reply.read()
        if _sha256(content) != expected:
            sys.exit(f"{name} is not the file we expect. Nothing was saved.")
        target.write_bytes(content)
        print(f"Saved {target}")


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


if __name__ == "__main__":
    download()
