# DocuAsk

Upload a document, ask questions, get answers with the source passage. This file is the plan for turning the demo into a multi-user product with measured answer quality.

**Domain:** document-heavy work, such as legal, customer support, HR, education and medical device guidance.
**Roles it supports:** AI Engineer, GenAI Engineer, SE.

## Where it stands

- Documents live in Postgres, in a guest workspace that lasts 24 hours. Row-level security keeps visitors apart (`backend/app/migrations/001_workspaces.sql`). There are no accounts.
- English documents are searched by meaning: bge-small-en-v1.5 on ONNX Runtime, exact vector search in pgvector. A background job (`backend/app/background.py`) makes the vectors. It resumes when the visitor's page asks for the progress, so it never has to look through other workspaces.
- Until then, and for other languages, it searches by keyword. Those indexes are cached in memory (`backend/app/store.py`). The cache knows nothing about visitors, so ask the database whose document it is before using it.
- It has never run on Neon or Render, only on local Postgres and in CI.
- **The score is now a real similarity.** The old one was rescaled for every question, so it was high even without an answer. The new one is the cosine between question and passage. `python eval/score.py` measures how well it tells answerable questions from the others. Below `MIN_CLOSENESS` in `backend/app/answer.py` the app refuses. A keyword search has no score, so there it only refuses when no word matches.
- The LLM has to back every sentence with a passage and a quote. The server looks for the quote itself (`backend/app/citations.py`) and leaves the sentence out when it isn't there.
- **The final half was scored on 25 December 2026.** Don't choose anything on it from now on. The search gain is +18 points on the tuning half, but only +7 (-3 to +18) on the final half, so don't quote the first number alone.
- Answers come from a free LLM, or are quoted from the document if there is no key or the call fails. Keep that fallback.
- The Groq model was changed because the old one was shut down. The new one has only been tested against a local stand-in, not the real API: that needs a key. There are no Gemini or OpenRouter presets any more. OpenRouter's model was gone, and Gemini's free tier may learn from visitors' documents.

## Commands

- Install: `pip install -r backend/requirements-dev.txt` (Python 3.12)
- Run it: `python scripts/dev.py` (brings its own Postgres), and `cd frontend && npm run dev`
- Tests: `cd backend && pytest` (starts its own Postgres unless `TEST_DATABASE_URL` is set)
- Tables: `python -m app.migrate`. Add a new file in `backend/app/migrations/`, never change one that was applied.
- Lint: `ruff check .` and `cd frontend && npm run lint`
- Search model: `cd backend && python -m app.embed` (once, 34 MB)
- Search quality: `python eval/score.py` (add `--readme` to update the table in the README)
- Real LLM answers: `python eval/answers.py --part final` (needs `LLM_API_KEY`, resumes the next day)
- Quality gate: `python eval/gate.py` (add `--save` to accept the result as the new baseline)
- Smoke test: `python scripts/smoke.py <url>` (add `--fill` to push the memory limits)
- Memory: `cd backend && python ../scripts/memory.py` (Linux only, needs `DATABASE_URL`)
- Frontend: `cd frontend && npm ci && npm run build`

## Needed now

**0. Back online.** *On hold: on 24 December 2026 Sriyansh said not to deploy on Render.* The old demo is dead. Deploy with `render.yaml`. Done when `scripts/smoke.py` passes against the live URL and the README links to it.

**1. Questions before changes.** *Built, see `eval/README.md`. Sriyansh still has to check the questions by hand.* Build the eval set and record how today's version scores.

| Domain | Documents | Questions |
|---|---|---|
| Contracts | CUAD (CC BY 4.0): 510 contracts, with 41 kinds of clause already labelled | Written from the labels. A clause that isn't in the contract gives an unanswerable question |
| Medical devices | Guidance pages on fda.gov (public domain unless a page says otherwise) | Written by hand |
| Support | doc2dial (CC BY 3.0): 488 US government service pages with real help questions tied to passages | Taken from the set |

About 60 answerable and 15 unanswerable questions per domain. Mark each one as unchecked until Sriyansh has gone through it by hand, and say in the README how many he has checked. Split into a part for tuning and a part that is only scored at the end. Report recall@5, MRR, and how often it answers when it should refuse, for each domain separately. With 60 questions, a score of 85% is uncertain by about 9 points either way, so print the interval and ignore small differences. Done when one command prints the baseline.

**2. Postgres and private workspaces.** *Built. Not tried on Neon yet.*
- Every visitor gets a guest workspace from a signed, HttpOnly cookie, so a recruiter can try it without signing up. Guest data is deleted after 24 hours.
- Row-level security on every table, so a missing filter in the code still can't leak someone else's document. The app connects as its own database role. Neon's default role can bypass these rules, so test that the app's role can't.
- Set the workspace inside each transaction (`set_config(..., true)`). A session setting leaks or disappears behind a connection pooler.
- Store each chunk with its page number and position.
- Limit uploads and questions per workspace.

Done when tests prove workspace A can't read, search or delete B's data, including with the filter removed from the query.

**3. Better search, one step at a time.** *Built. Full-text search and rank fusion were measured and dropped, see `eval/README.md`.* Embeddings in pgvector, then Postgres full-text search, then rank fusion of the two. Measure each step on the eval set and drop any that doesn't help. Keep the table of what was tried.
- Sriyansh's older repo, https://github.com/Sriyansh-28/Hybrid-AI-System-for-Document-Q-A, already has rank fusion (`_reciprocal_rank_fusion` in `hybrid_ai_system/retriever.py`) and the scoring functions (`compute_mrr` and `compute_recall_at_k` in `hybrid_ai_system/utils.py`), with tests. Start from those. Don't bring over its embedding class: it needs PyTorch, which is too heavy for the free server.
- Use a small ONNX model on the server. Gemini's free tier may use what you send to improve Google's products, so visitors' documents must never go there.
- The free server is slow and has 512 MB. Measure the model's memory first. Embed in a background job with a progress bar, and let it resume after a restart.
- Start with exact vector search. A workspace has a few thousand chunks at most, and approximate indexes can miss results once the workspace filter is applied.

**4. Answers that can be checked.** *Built. Citation correctness is not measured yet: that needs a Groq key, see `eval/README.md`.* Every sentence cites a passage. The server checks that the passage was really retrieved, and refuses when the evidence is weak. Pick the refusal threshold on the tuning part only. Report citation correctness and refusal rate on the final part.

**5. Quality gate.** *Built: `eval/gate.py`, a job of its own in CI.* CI runs the search eval on every push and fails if recall@5 drops by more than the noise. It makes no LLM calls: free quotas are far too small. Groq's free plan allowed 100 requests a day per model when checked on 23 December 2026, so answer-quality runs are recorded to a file, resume the next day, and are done by hand.

## Later

- Reranker, kept only if it beats step 3
- Hostile files: instructions hidden inside documents, zip bombs, broken PDFs
- Sign-in with GitHub or Google to keep documents longer than a day
- Scanned PDFs
- Load test

## Free hosting

| Part | Where | Watch out for |
|---|---|---|
| App | Render, one container | 512 MB, sleeps after 15 idle minutes, about a minute to wake |
| Database | Neon, with pgvector | 1 GB per project |

A Hugging Face Space is not free for this any more: Docker Spaces need a paid plan, and static Spaces with a build step need credits.

## Rules

- Reproduce a problem with a failing test before fixing it.
- Every number in the README comes from a script in this repo that anyone can rerun. No estimates, no rounding up. Publish results that look bad too.
- Do not call something production-ready in the README. Show the tests, limits and measurements instead.
- No secrets in git, and never ask for one in the chat. Sriyansh types them into the dashboard himself.
- Zero cost. Check a free tier's current limits before relying on it. Never add a card or a paid plan without asking.
- One step at a time. Finish and check each one before starting the next.

## Working with Sriyansh

He has to defend this code in interviews. After each step, write in `NOTES.md` what changed, why, one alternative you rejected, and three questions an interviewer would ask, with good answers. Keep `NOTES.md` out of git.
