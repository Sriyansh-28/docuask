# DocuAsk

[![CI](https://github.com/Sriyansh-28/docuask/actions/workflows/ci.yml/badge.svg)](https://github.com/Sriyansh-28/docuask/actions/workflows/ci.yml)

**DocuAsk** is a full-stack document Q&A web app. Upload a PDF (or paste text),
ask questions in a chat box, and get answers with the **source passage** shown
underneath — then rate each answer 👍/👎 and watch the usage metrics update on a
live dashboard. It's a small, end-to-end product loop: a React front end, a
FastAPI back end, a lightweight retrieval layer, and a SQLite telemetry layer,
all runnable with one command and deployable as a single container.

## Screenshots

| Chat — answer with source passage | Dashboard — live metrics |
| :---: | :---: |
| ![Chat view](docs/screenshots/chat.png) | ![Dashboard view](docs/screenshots/dashboard.png) |

## Features

- **Upload & parse** — drag-and-drop a PDF or paste text; the backend extracts
  (pypdf), chunks, and indexes it in memory. Encrypted / broken / non-PDF /
  empty / oversize inputs all fail with a clear, friendly message.
- **Any language** — search splits words in any script. Only English has been
  looked at closely so far, and no quality has been measured yet.
- **Chat with sources** — every answer shows the passage it was drawn from, so
  the retrieval is transparent.
- **Hybrid retrieval** — BM25 (`rank_bm25`) combined with a FAISS cosine search
  over TF-IDF vectors; deliberately lightweight, no heavyweight model.
- **Optional LLM answers (free)** — set `LLM_API_KEY` to a free
  [Groq](https://console.groq.com/keys) key, and answers are written from the
  retrieved passages (the source passage is still shown). Without a key, or when
  the call fails or takes longer than 20 seconds, the best sentence of the
  document is quoted instead, so the app runs with no credentials and no cost.
- **Feedback & telemetry** — each question is logged to SQLite with its measured
  latency; 👍/👎 feedback and a `/dashboard` page show total questions, median
  latency, and thumbs-up rate live from the DB.

## Run it (one command)

```bash
docker compose up --build
```

Then open **http://localhost:8080**. This runs the same container that gets
deployed, with the same 512 MB of memory.

## Run without Docker (dev)

Use Python 3.12. The pinned packages don't install on 3.13 or newer.

**Backend**

```bash
cd backend
pip install -r requirements-dev.txt
uvicorn app.main:app --reload   # http://localhost:8000
```

**Frontend**

```bash
cd frontend
npm install
npm run dev                     # http://localhost:5173
```

In dev the Vite server proxies `/api/*` to the backend, so no CORS setup is
needed.

## Tests

```bash
ruff check .                                  # lint the Python code
cd backend && pytest                          # test it
cd frontend && npm run lint && npm run build  # lint and build the web page
```

The suite covers uploads that work and uploads that fail, documents in other
languages, retrieval and `/ask`, the LLM call (against a local stand-in, because
CI has no key), `/feedback`, `/stats`, and the size and memory limits. CI runs all
of this on every push. It then starts the container with 512 MB of memory and runs
[`scripts/smoke.py`](./scripts/smoke.py) against it, and measures the memory table
below.

## API

| Method | Path                | Purpose                                            |
| ------ | ------------------- | -------------------------------------------------- |
| GET    | `/health`           | Liveness probe.                                    |
| POST   | `/documents`        | Ingest a PDF file or raw text → `document_id`.     |
| GET    | `/documents/{id}`   | Document metadata.                                 |
| POST   | `/ask`              | `{document_id, question}` → answer + source passage. |
| POST   | `/feedback`         | Attach 👍/👎 (`up`/`down`) to an interaction.       |
| GET    | `/stats`            | Totals, median latency, thumbs-up rate, over-time. |

## Deploy for free

One container serves the frontend and the API on one address. It fits the free
plan on [Render](https://render.com), which gives a service 512 MB of memory.

1. In Render, choose **New > Blueprint**, click **Connect** next to this
   repository, and pick the branch. It reads [`render.yaml`](./render.yaml).
2. Render asks for `LLM_API_KEY`. Leave it empty for answers quoted from the
   document, or paste a free [Groq](https://console.groq.com/keys) key for
   written ones. Then click **Deploy Blueprint**.
3. When the deploy finishes, check it from your machine:

```bash
python scripts/smoke.py https://your-service.onrender.com
```

The service sleeps after 15 idle minutes and takes about a minute to wake.
Uploaded documents and the usage numbers are lost when it restarts.

Any other Docker host works too: build the root [`Dockerfile`](./Dockerfile) and
set `PORT`.

## Answer quality

This is how today's search scores, before any work to improve it. The questions
are about 20 commercial contracts, 56 FDA pages on medical devices and 120 US
government service pages.

<!-- eval:start -->
| Domain (tuning half) | Recall@5 | MRR | Answers when it should refuse |
|---|---|---|---|
| Contracts | 20/30 = 67% (49% to 81%) | 0.55 (0.41 to 0.70) | 8/8 = 100% (68% to 100%) |
| Devices | 20/31 = 65% (47% to 79%) | 0.44 (0.30 to 0.58) | 8/8 = 100% (68% to 100%) |
| Support | 27/30 = 90% (74% to 97%) | 0.71 (0.59 to 0.83) | 8/8 = 100% (68% to 100%) |

Questions checked by hand: **0 of 225**.

The match score is higher for a question with an answer than for one without in 56% of pairs (45% to 68%). A coin flip gives 50%.
<!-- eval:end -->

- **Recall@5**: how often the answer is in the first five passages. The app shows
  the first one and gives three to the LLM.
- **MRR**: 1 if the first passage has the answer, 1/2 if the second does, and so
  on, or 0 if it is not in the first ten.
- **Answers when it should refuse**: these questions have no answer in the
  documents. The app has no way to refuse yet, so it always answers.
- In brackets is the 95% interval. With this few questions it is wide, so small
  differences mean nothing.

What to keep in mind:

- Claude, an AI, wrote the contract and device questions while looking at the
  documents. People ask less precisely, so real questions are probably harder.
  The support questions come from people, out of the doc2dial dataset.
- A passage that answers a question but is not listed as evidence counts as a miss.
- This measures search only, not the wording of answers written by an LLM.
- The other half of the questions is kept for the end and has not been scored.

Run it with `python eval/score.py`. CI runs it on every push and fails if this
table is out of date. The questions, the sources and their licences are in
[`eval/`](./eval/README.md).

## Limits

The index is held in memory, so the size of a document is capped. Measured with
`python ../scripts/memory.py` from `backend/`, on Linux with Python 3.12. CI measures it again on every push:

| Case | Peak memory |
|---|---|
| Nothing uploaded | 163 MB |
| One document, 100,000 characters | 175 MB |
| One document at the limit, 600,000 characters | 288 MB |
| Same size, every word different | 311 MB |
| Same size, as a 200-page PDF | 288 MB |
| Eight at the limit, one after another | 353 MB |
| Eight at the limit, all at once | 348 MB |
| Eight PDFs at the limit, all at once | 375 MB |

- An upload can be at most 10 MB, and a question at most 1,000 characters. Larger
  requests are refused before they are read.
- A document can have at most 600,000 characters of text (`MAX_TEXT_CHARS`).
- The server keeps 1,200,000 characters in total (`MAX_STORED_CHARS`). After
  that it drops the documents that were used longest ago.
- There are no user accounts. Anyone who has a document's ID can ask about it,
  so don't upload anything private.

## Project structure

```
docuask/
  backend/              # FastAPI app + tests
    app/
      main.py           # API: /health, /documents, /ask, /feedback, /stats
      limits.py         # how much one request may send
      parsing.py        # PDF/text extraction + chunking
      retrieval.py      # BM25 + FAISS (TF-IDF) hybrid index
      generate.py       # optional written answers from a free LLM
      store.py          # in-memory document store
      db.py             # SQLite interaction telemetry
      server.py         # combined static + API entrypoint (deploy)
    tests/              # pytest suite
  frontend/             # Vite + React + Tailwind
    src/
      App.jsx           # layout + hash routing (Chat / Dashboard)
      DocumentUploader.jsx, Chat.jsx, Dashboard.jsx
  eval/                 # questions, documents and the scorer
  scripts/              # smoke test and memory measurement
  Dockerfile            # single-image build (frontend + API)
  render.yaml           # free deployment on Render
  docker-compose.yml    # the same container on your machine
  .github/workflows/    # CI: tests, frontend build, container check
```

## Tech stack

- **Frontend:** React + Vite + Tailwind CSS
- **Backend:** FastAPI (Python)
- **Retrieval:** BM25 + FAISS over TF-IDF
- **Persistence:** SQLite (interaction telemetry)
- **Tests:** pytest
- **CI:** GitHub Actions (tests, build, and the container run in 512 MB)
- **Deploy:** one Docker image on any container host; Docker Compose locally

## Roadmap

See [`PROJECT_SPEC.md`](./PROJECT_SPEC.md) for the full plan:

1. ✅ Skeleton end to end (health check wired browser → API)
2. ✅ Upload & parse flow (PDF/text → chunked, indexed)
3. ✅ Retrieval + chat loop (BM25 + FAISS, source passages)
4. ✅ Data-collection & feedback layer (SQLite, 👍/👎, `/stats`, dashboard)
5. ✅ Polish, tests, deploy (single Docker image)

## License

[MIT](./LICENSE)
