# DocuAsk

[![CI](https://github.com/Sriyansh-28/docuask/actions/workflows/ci.yml/badge.svg)](https://github.com/Sriyansh-28/docuask/actions/workflows/ci.yml)

**DocuAsk** is a full-stack document Q&A web app. Upload a PDF (or paste text),
ask questions in a chat box, and get answers with the **source passage** shown
underneath — then rate each answer 👍/👎 and watch the usage metrics update on a
live dashboard. It's a small, end-to-end product loop: a React front end, a
FastAPI back end, a lightweight retrieval layer, and a Postgres database that
keeps visitors apart, all runnable with one command and deployable as a single container.

## Screenshots

| Chat — answer with source passage | Dashboard — live metrics |
| :---: | :---: |
| ![Chat view](docs/screenshots/chat.png) | ![Dashboard view](docs/screenshots/dashboard.png) |

## Features

- **Upload & parse** — drag-and-drop a PDF or paste text; the backend extracts
  (pypdf) and chunks it. Encrypted / broken / non-PDF /
  empty / oversize inputs all fail with a clear, friendly message.
- **Search by meaning** — a small model turns every passage into a vector, and
  Postgres finds the closest ones to the question. The model runs on the server
  itself, so no document is sent anywhere for this. How well it works is
  [measured](#answer-quality).
- **Any language** — other languages than English are searched by keyword, in any
  script. Quality has only been measured in English.
- **Private workspaces, no sign-up** — a signed cookie gives every visitor their
  own workspace for 24 hours. Postgres itself hides everybody else's rows, see
  [Who can see what](#who-can-see-what).
- **Answers you can check** — every sentence points to a passage, with its page,
  and marks the words it is based on. With an LLM, the server looks up those words
  itself and leaves out a sentence when they aren't in the passage.
- **It can say no** — when even the closest passage is too far from the question, or
  the LLM doesn't find the answer in it, the app says so and shows that passage.
- **Ready at once** — a free server needs minutes to prepare a long document, so
  that happens in the background, with a progress bar. Until then questions are
  answered by a keyword search. After a restart it goes on where it stopped.
- **Optional LLM answers (free)** — set `LLM_API_KEY` to a free
  [Groq](https://console.groq.com/keys) key, and answers are written from the
  retrieved passages. Without a key, or when
  the call fails or takes longer than 20 seconds, the best sentence of the
  document is quoted instead, so the app runs with no credentials and no cost.
- **Feedback & dashboard** — each question is kept with its measured latency and
  its 👍/👎. The dashboard shows a visitor's own totals, median latency and
  thumbs-up rate.

## Run it (one command)

```bash
docker compose up --build
```

Then open **http://localhost:8080**. This runs the same container that gets
deployed, with the same 512 MB of memory, and a Postgres next to it.

## Run without Docker (dev)

Use Python 3.12. The pinned packages don't install on 3.13 or newer.

**Backend**

```bash
cd backend
pip install -r requirements-dev.txt
python -m app.embed             # once: download the search model, 34 MB
python ../scripts/dev.py        # http://localhost:8000
```

This starts a small Postgres from pip too, so there is nothing else to install.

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

The suite runs against a real Postgres. It covers what one visitor can see of
another, search by meaning and its background job, uploads that work and uploads that fail, documents in other languages,
retrieval and `/ask`, the LLM call (against a local stand-in, because CI has no
key), `/feedback`, `/stats`, and the limits. CI runs all of this on every push. It then starts the container with 512 MB of memory and runs
[`scripts/smoke.py`](./scripts/smoke.py) against it, measures the memory table below,
and runs the [quality gate](#answer-quality).

## API

| Method | Path                | Purpose                                            |
| ------ | ------------------- | -------------------------------------------------- |
| GET    | `/health`           | Liveness probe.                                    |
| POST   | `/documents`        | Ingest a PDF file or raw text → `document_id`.     |
| GET    | `/documents`        | Your documents, and when they will be deleted.     |
| GET    | `/documents/{id}`   | Document metadata.                                 |
| DELETE | `/documents/{id}`   | Delete it, with its questions and answers.         |
| POST   | `/ask`              | `{document_id, question}` → answer or refusal, its sentences and their sources. |
| POST   | `/feedback`         | Attach 👍/👎 (`up`/`down`) to an interaction.       |
| GET    | `/stats`            | Totals, median latency, thumbs-up rate, over-time. |

Everything except `/health` only works on the workspace in the cookie.

## Who can see what

- The first upload creates a workspace and a signed cookie (`HttpOnly`,
  `SameSite=Lax`, and `Secure` over HTTPS). Only that browser can open it.
- Every table has **row-level security**. The app tells Postgres at the start of
  each transaction whose workspace this is, and Postgres hides all other rows. A
  query that forgets to filter still finds nothing of anybody else.
- The app logs in as a role that owns nothing and can't change these rules. It
  refuses to start with a role that could bypass them.
- A workspace can't be opened after 24 hours. Its rows are deleted when the
  server next cleans up: when it starts, and every hour while it is awake. So on
  a server that sleeps, they stay in the database until somebody visits.

[`test_workspaces.py`](./backend/tests/test_workspaces.py) checks this as the
app's own role, also with the filters taken out of the app's queries.

What it doesn't do: whoever can run any SQL as the app can also name another
workspace. Row-level security protects from forgotten filters, not from that. And
the text of a question goes to the LLM provider if you set a key.

## Deploy for free

One container serves the frontend and the API on one address. It fits the free
plan on [Render](https://render.com), which gives a service 512 MB of memory. The
documents go to a free Postgres from [Neon](https://neon.com). **This has not been
tried on Neon or Render yet**, only with the containers in `docker-compose.yml`.

1. Create a Neon project and copy its **direct** address (not the pooled one).
   Choose a long random password for the app, then create the tables. In
   PowerShell, from `backend/`:

   ```powershell
   $env:OWNER_DATABASE_URL = "the direct address"
   $env:APP_DB_PASSWORD = "the password you chose"
   python -m app.migrate
   ```

2. In Render, choose **New > Blueprint**, click **Connect** next to this
   repository, and pick the branch. It reads [`render.yaml`](./render.yaml).
3. Render asks for `DATABASE_URL`. Paste Neon's **pooled** address, but with
   `docuask_app` and your password instead of the owner's name and password.
4. It also asks for `LLM_API_KEY`. Leave it empty for answers quoted from the
   document, or paste a free [Groq](https://console.groq.com/keys) key for
   written ones. Then click **Deploy Blueprint**.
5. When the deploy finishes, check it from your machine:

```bash
python scripts/smoke.py https://your-service.onrender.com
```

The service sleeps after 15 idle minutes and takes about a minute to wake.

Any other Docker host works too: build the root [`Dockerfile`](./Dockerfile) and
set `PORT`, `DATABASE_URL` and `SESSION_SECRET` (at least 32 random characters).

## Answer quality

The questions are about 20 commercial contracts, 56 FDA pages on medical devices and 120 US
government service pages.

<!-- eval:start -->
| Domain (tuning half) | Recall@5 | MRR | Answers when it should refuse | Refuses when it should answer |
|---|---|---|---|---|
| Contracts | 27/30 = 90% (74% to 97%) | 0.64 (0.51 to 0.77) | 4/8 = 50% (22% to 78%) | 4/30 = 13% (5% to 30%) |
| Devices | 28/31 = 90% (75% to 97%) | 0.67 (0.55 to 0.79) | 4/8 = 50% (22% to 78%) | 1/31 = 3% (1% to 16%) |
| Support | 28/30 = 93% (79% to 98%) | 0.76 (0.64 to 0.88) | 6/8 = 75% (41% to 93%) | 0/30 = 0% (0% to 11%) |

Questions checked by hand: **0 of 225**.

The best passage is closer to a question with an answer than to one without in 82% of pairs (74% to 91%). A coin flip gives 50%.

Measured on 25 December 2026.
<!-- eval:end -->

- **Recall@5**: how often the answer is in the first five passages. The app shows
  the first one and gives three to the LLM.
- **MRR**: 1 if the first passage has the answer, 1/2 if the second does, and so
  on, or 0 if it is not in the first ten.
- **Answers when it should refuse**: these questions have no answer in the
  documents. **Refuses when it should answer**: these do. A stricter app is better
  at the first and worse at the second. `python eval/score.py --threshold` shows how
  the limit was chosen. An LLM can refuse as well, but it isn't part of this table.
- In brackets is the 95% interval. With this few questions it is wide, so small
  differences mean nothing.

### The final half

These questions were not looked at while the search and the limit for refusing were
chosen. They were scored once, after everything was fixed.

<!-- final:start -->
| Domain (final half) | Recall@5 | MRR | Answers when it should refuse | Refuses when it should answer |
|---|---|---|---|---|
| Contracts | 23/30 = 77% (59% to 88%) | 0.59 (0.44 to 0.74) | 6/7 = 86% (49% to 97%) | 4/30 = 13% (5% to 30%) |
| Devices | 26/29 = 90% (74% to 96%) | 0.73 (0.60 to 0.84) | 2/7 = 29% (8% to 64%) | 1/29 = 3% (1% to 17%) |
| Support | 25/30 = 83% (66% to 93%) | 0.68 (0.54 to 0.82) | 3/7 = 43% (16% to 75%) | 1/30 = 3% (1% to 17%) |

Questions checked by hand: **0 of 225**.

The best passage is closer to a question with an answer than to one without in 81% of pairs (70% to 89%). A coin flip gives 50%.

Measured on 25 December 2026.
<!-- final:end -->

**Is search by meaning better than the keyword search it replaced?** On the tuning
half it looked clear, and on the final half it is not proven:

| All domains | Recall@5 before | Recall@5 now | Difference (95% interval) | MRR before | MRR now |
|---|---|---|---|---|---|
| Tuning half, 91 questions | 74% | 91% | +18% (+9% to +27%) | 0.57 | 0.69 |
| Final half, 89 questions | 76% | 83% | +7% (-3% to +18%) | 0.58 | 0.67 |

The new search was the best of nine on the tuning half, so part of its lead there was
luck. The final half is the fairer number. `python eval/compare.py` and
`python eval/compare.py --final` print both rows, and the
[table of everything that was tried](./eval/README.md#what-was-tried) has the rest.

**Refusing is the weak spot.** Without an LLM, the app still answers 11 of the 21 final
questions that it should refuse. Contracts are the worst, probably because every
passage of a contract sounds a little like every question about it.

### Answers written by an LLM

`python eval/answers.py --part final` asks a real LLM the final questions and counts
how often its sources hold up. The replies are saved in `eval/answers/`.

<!-- answers:start -->
Not measured yet: 110 of 110 questions still have to be asked.
<!-- answers:end -->

A quote that is really in the passage doesn't prove that the sentence says the same
as the quote. Only reading them side by side does, and nobody has done that yet.

### What to keep in mind

- Claude, an AI, wrote the contract and device questions while looking at the
  documents. People ask less precisely, so real questions are probably harder.
  The support questions come from people, out of the doc2dial dataset.
- A passage that answers a question but is not listed as evidence counts as a miss.
- The first two tables measure search and the limit for refusing, without an LLM.

Run it with `python eval/score.py`. The tables show recorded runs
([`eval/results/`](./eval/results)). CI fails when the search or the questions changed
and nobody measured again. On another computer the numbers can differ a little, because
processors round this shrunken model differently: once, the MRR moved by 0.02 while
Recall@5 stayed the same.

**The gate.** `python eval/gate.py` compares the 91 tuning questions with
[`eval/baseline.json`](./eval/baseline.json), one by one. CI fails when more of them
were lost than chance explains. With nothing won, that is from five lost questions on.
A smaller drop passes, because 91 questions can't tell it from noise. The baseline only
changes when somebody saves a new one, so small drops add up until the gate closes. It
needs no LLM.

The questions, the sources and their licences are in
[`eval/`](./eval/README.md).

## Limits

The keyword index is built in memory, so the size of a document is capped. This is
the app without its database, measured with
`python ../scripts/memory.py` from `backend/`, on Linux with Python 3.12. CI measures it again on every push:

| Case | Peak memory |
|---|---|
| Nothing uploaded | 96 MB |
| One document, 100,000 characters | 243 MB |
| One document at the limit, 600,000 characters | 279 MB |
| Same size, every word different | 118 MB |
| Same size, as a 200-page PDF | 255 MB |
| Eight at the limit, one after another | 268 MB |
| Eight at the limit, all at once | 331 MB |
| Eight PDFs at the limit, all at once | 313 MB |

A single document is measured until its search by meaning is ready. The one where
every word is different isn't English, so the model is never loaded for it.

- An upload can be at most 10 MB, and a question at most 1,000 characters. Larger
  requests are refused before they are read.
- A document can have at most 600,000 characters of text (`MAX_TEXT_CHARS`).
- The server keeps the keyword indexes of 1,200,000 characters in memory
  (`MAX_INDEXED_CHARS`). After that it drops the ones used longest ago, and builds
  them again when they are needed.
- A workspace gets 30 uploads and 100 questions in its 24 hours, and holds
  1,200,000 characters. Somebody who throws away the cookie gets a new one, so
  uploads also stop when the whole database reaches 800 MB.

## Project structure

```
docuask/
  backend/              # FastAPI app + tests
    app/
      main.py           # API: /health, /documents, /ask, /feedback, /stats
      limits.py         # how much one request may send
      parsing.py        # PDF/text extraction + chunking
      embed.py          # the model that turns text into vectors
      background.py     # prepares documents for search by meaning
      retrieval.py      # keyword search, the fallback
      generate.py       # optional written answers from a free LLM
      answer.py         # from the passages to an answer or a refusal
      citations.py      # is a quote really in the passage?
      store.py          # keyword indexes kept in memory
      db.py             # everything in Postgres, one workspace at a time
      visitors.py       # the signed cookie
      migrate.py        # creates the tables and the app's role
      migrations/       # the tables and who may see what
      server.py         # combined static + API entrypoint (deploy)
    tests/              # pytest suite
  frontend/             # Vite + React + Tailwind
    src/
      App.jsx           # layout + hash routing (Chat / Dashboard)
      DocumentUploader.jsx, Chat.jsx, Dashboard.jsx
  eval/                 # questions, documents and the scorer
  scripts/              # local start, smoke test and memory measurement
  Dockerfile            # single-image build (frontend + API)
  render.yaml           # free deployment on Render
  docker-compose.yml    # the same container on your machine
  .github/workflows/    # CI: tests, quality gate, frontend build, container check
```

## Tech stack

- **Frontend:** React + Vite + Tailwind CSS
- **Backend:** FastAPI (Python)
- **Search:** bge-small-en-v1.5 on ONNX Runtime, pgvector, and BM25 as the fallback
- **Database:** Postgres with row-level security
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
