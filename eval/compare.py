"""Compare ways to search, on the tuning half. This is how the search was chosen.

    python eval/compare.py            # the table in eval/README.md, about 10 minutes the first time

Needs backend/requirements-dev.txt. It downloads three more models (165 MB) to
eval/.cache and starts a small Postgres. CI doesn't run this.
"""

import sys
import tempfile
import urllib.request
from functools import partial
from pathlib import Path

import numpy as np
import pixeltable_pgserver
import psycopg
from rank_bm25 import BM25Okapi
from sklearn.feature_extraction.text import TfidfVectorizer

import score
from app.parsing import tokenize
from app.retrieval import KeywordIndex

QUERY = "Represent this sentence for searching relevant passages: "
HUB = "https://huggingface.co/{}/resolve/{}/"
# Name, address and exact version, how to pool, what goes before a question and a passage.
OTHER_MODELS = (
    ("all-MiniLM-L6-v2", "Xenova/all-MiniLM-L6-v2",
     "751bff37182d3f1213fa05d7196b954e230abad9", "mean", "", "", 256),
    ("arctic-embed-xs", "Snowflake/snowflake-arctic-embed-xs",
     "d8c86521100d3556476a063fc2342036d45c106f", "first", QUERY, "", 512),
    ("multilingual-e5-small", "Xenova/multilingual-e5-small",
     "761b726dd34fb83930e26aab4e9ac3899aa1fa78", "mean", "query: ", "passage: ", 512),
)


class OtherModel:
    def __init__(self, name, repo, version, pooling, question, passage, tokens) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        folder = score.CACHE / name
        folder.mkdir(parents=True, exist_ok=True)
        for path in ("onnx/model_int8.onnx", "tokenizer.json"):
            if not (folder / Path(path).name).is_file():
                print(f"Downloading {name}/{path}", file=sys.stderr)
                with urllib.request.urlopen(HUB.format(repo, version) + path) as reply:
                    (folder / Path(path).name).write_bytes(reply.read())
        self.session = onnxruntime.InferenceSession(str(folder / "model_int8.onnx"))
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(tokens)
        self.tokenizer.no_padding()  # MiniLM's file asks for 128 words, always
        self.pooling, self.before_question, self.before_passage = pooling, question, passage

    def _embed(self, text: str) -> np.ndarray:
        ids = np.array([self.tokenizer.encode(text).ids], dtype=np.int64)
        inputs = {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "token_type_ids": np.zeros_like(ids),
        }
        out = self.session.run(None, {k: v for k, v in inputs.items() if k in self.inputs})[0][0]
        vector = out[0] if self.pooling == "first" else out.mean(axis=0)
        return vector / np.linalg.norm(vector)

    def passage(self, text):
        return self._embed(self.before_passage + text)

    def question(self, text):
        return self._embed(self.before_question + text)


def rescale(scores):
    spread = scores.max() - scores.min()
    return (scores - scores.min()) / spread if spread > 1e-9 else np.zeros_like(scores)


def fuse(*scores):
    """Reciprocal rank fusion, as in Sriyansh's Hybrid-AI-System repo."""
    total = np.zeros(len(scores[0]))
    for one in scores:
        ranks = np.empty(len(one))
        ranks[np.argsort(-one, kind="stable")] = np.arange(1, len(one) + 1)
        total += 1 / (60 + ranks)
    return total


class FullText:
    """Postgres full-text search, for passages that share a word with the question."""

    def __init__(self, conn, texts) -> None:
        self.conn, self.count = conn, len(texts)
        conn.execute("create temp table if not exists passages (id int, words tsvector)")
        conn.execute("truncate passages")
        conn.cursor().executemany(
            "insert into passages values (%s, to_tsvector('english', %s))", list(enumerate(texts))
        )

    def scores(self, question):
        result = np.zeros(self.count)
        rows = self.conn.execute(
            "select id, ts_rank(words, query) from passages,"
            " websearch_to_tsquery('english', %s) as query where words @@ query",
            (" or ".join(tokenize(question)),),
        )
        for number, rank in rows:
            result[number] = rank
        return result


def collections(questions):
    """The same as in score.run: a contract alone, the other pages together."""
    for domain in score.DOMAINS:
        documents = score.load_documents(domain)
        asked = [q for q in questions if q.domain == domain]
        if domain == "contracts":
            for name in sorted({q.document for q in asked}):
                yield [q for q in asked if q.document == name], {name: documents[name]}
        else:
            yield asked, documents


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    questions = [q for q in score.load_questions() if q.part == "tuning" and q.answerable]
    models = {"bge-small-en-v1.5": score.Vectors()}
    for config in OTHER_MODELS:
        models[config[0]] = score.Vectors(config[0], load=partial(OtherModel, *config))
    ranks: dict[str, dict[str, int | None]] = {}

    folder = Path(tempfile.gettempdir()) / "docuask-compare-postgres"
    with (
        pixeltable_pgserver.get_server(folder, cleanup_mode="stop") as server,
        psycopg.connect(server.get_uri()) as conn,
    ):
        for asked, documents in collections(questions):
            chunks = score.make_chunks(documents)
            texts = [c.text for c in chunks]
            words = [tokenize(text) for text in texts]
            index, original = KeywordIndex(texts), BM25Okapi(words)
            tfidf = TfidfVectorizer(analyzer=list, max_features=20_000).fit(words)
            weights = tfidf.transform(words)
            full_text = FullText(conn, texts)
            matrices = {name: model.passages(texts) for name, model in models.items()}
            for q in asked:
                keyword = index.scores(q.text)
                cosine = (weights @ tfidf.transform([tokenize(q.text)]).T).toarray()[:, 0]
                full = full_text.scores(q.text)
                meaning = {n: m @ models[n].question(q.text) for n, m in matrices.items()}
                best = meaning["bge-small-en-v1.5"]
                methods = {
                    "BM25 + TF-IDF (before)": (
                        rescale(original.get_scores(tokenize(q.text))) + rescale(cosine)
                    ),
                    "BM25 alone (now the fallback)": keyword,
                    "Postgres full-text search": full,
                    **{f"Meaning, {n}": scores for n, scores in meaning.items()},
                    "bge fused with full-text search": fuse(best, full),
                    "bge fused with BM25": fuse(best, keyword),
                }
                places = score.find_evidence(q, documents)
                for name, scores in methods.items():
                    order = np.argsort(-scores, kind="stable")[: score.MRR_DEPTH].tolist()
                    ranks.setdefault(name, {})[q.id] = score.first_hit(order, chunks, places)
            for vectors in models.values():
                vectors.save()
            print(".", end="", file=sys.stderr, flush=True)

    def found(name, domain=None):
        return [
            float((ranks[name][q.id] or 99) <= score.K)
            for q in questions
            if domain in (None, q.domain)
        ]

    before = found("BM25 + TF-IDF (before)")
    print("\n| Search | Contracts | Devices | Support | All | MRR | Recall@5 against before |")
    print("|---|---|---|---|---|---|---|")
    for name in ranks:
        cells = [f"{score.mean(found(name, domain)):.0%}" for domain in score.DOMAINS]
        # The same questions for both, so only those where they differ count.
        change = [a - b for a, b in zip(found(name), before, strict=True)]
        low, high = score.bootstrap(score.mean, change)
        mrr = score.mean([1 / rank if rank else 0.0 for rank in ranks[name].values()])
        against = f"{score.mean(change):+.0%} ({low:+.0%} to {high:+.0%})" if any(change) else "-"
        print(f"| {name} | {' | '.join(cells)} | {score.mean(found(name)):.0%} | {mrr:.2f} "
              f"| {against} |")


if __name__ == "__main__":
    main()
