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
