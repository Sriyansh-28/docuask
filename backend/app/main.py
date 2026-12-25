"""The DocuAsk API: upload a document, ask about it, rate the answer, see the stats."""

import logging
import os
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import BinaryIO, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import __version__, db, embed, generate, visitors
from .answer import PASSAGES, Hit, answer_question
from .background import preparer
from .db import LimitReached, WorkspaceGone
from .limits import MAX_UPLOAD_BYTES, LimitBody, UploadRoute, too_large
from .parsing import (
    DocumentError,
    chunk_document,
    extract_pdf_text,
    has_words,
    storable,
)
from .retrieval import KeywordIndex, is_english
from .store import IndexedDocument, cache

logger = logging.getLogger("docuask")

# The index grows with the amount of text, not the file size. At this limit the
# whole app stays under the 512 MB that free hosts give (measured, see README).
MAX_TEXT_CHARS = int(os.getenv("MAX_TEXT_CHARS", "600000"))

# Reading a PDF and building an index need the most memory, so only one of them
# runs at a time. Uploads that wait here are on disk, not in memory.
_heavy_work = threading.Lock()

# Comma-separated list of allowed origins. Defaults cover the Vite dev server
# and a locally served production build. The deployed app serves the frontend
# from the same origin, so it needs none. Override with CORS_ORIGINS.
_DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173"
)
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", _DEFAULT_ORIGINS).split(",")
    if origin.strip()
]

CLEANUP_SECONDS = 60 * 60


def delete_expired() -> None:
    """Delete the workspaces whose 24 hours are over."""
    if deleted := db.delete_expired():
        cache.clear()  # it may still hold their texts
        logger.info("Deleted %d expired workspaces", deleted)


def _keep_cleaning(stop: threading.Event) -> None:
    while True:
        try:
            delete_expired()
        except Exception:
            logger.exception("Could not delete expired workspaces, trying again later")
        if stop.wait(CLEANUP_SECONDS):
            return


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        await run_in_threadpool(db.get_pool)
    except psycopg.OperationalError:
        # It may only be asleep. Anything else, such as a role that isn't safe,
        # stops the server from starting.
        logger.exception("The database can't be reached yet")
    stop = threading.Event()
    cleaner = threading.Thread(target=_keep_cleaning, args=(stop,), daemon=True)
    cleaner.start()
    yield
    stop.set()
    await run_in_threadpool(preparer.stop)
    await run_in_threadpool(cleaner.join, 5)
    await run_in_threadpool(db.close)


NOT_FOUND = "Document not found. Documents are deleted after 24 hours, so please upload it again."

app = FastAPI(
    title="DocuAsk API",
    version=__version__,
    description="Backend for the DocuAsk document Q&A web app.",
    lifespan=lifespan,
)


@app.exception_handler(WorkspaceGone)
def workspace_gone(*_) -> JSONResponse:
    return JSONResponse({"detail": NOT_FOUND}, status_code=404)


@app.exception_handler(LimitReached)
def limit_reached(_: Request, exc: LimitReached) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(psycopg.OperationalError)
def database_down(_: Request, exc: psycopg.OperationalError) -> JSONResponse:
    logger.error("Database error: %s", exc)
    detail = "The database can't be reached right now. Please try again in a minute."
    return JSONResponse({"detail": detail}, status_code=503)


@app.exception_handler(RequestValidationError)
def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own version repeats the input. That fails when the input is what
    can't be written down, such as half of a surrogate pair."""
    detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def visitor(request: Request) -> UUID | None:
    return visitors.read(request)


def existing_id(value: str) -> UUID:
    """An id from a request. One that is no id at all doesn't exist either."""
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=NOT_FOUND) from None


app.add_middleware(LimitBody)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# async, so it still answers when every worker thread is busy. It leaves the
# database alone: hosts call this all the time, which would keep it awake.
@app.get("/health")
async def health() -> dict[str, object]:
    """Liveness probe. Also reports the running version and whether LLM answer
    generation is configured, which makes deploys easy to verify."""
    return {
        "status": "ok",
        "version": __version__,
        "search_by_meaning": embed.available(),
        **generate.status(),
    }


def _looks_like_pdf(file: UploadFile) -> bool:
    name = (file.filename or "").lower()
    return name.endswith(".pdf") or (file.content_type == "application/pdf")


def _read_pdf(file: BinaryIO) -> str:
    with _heavy_work:
        return extract_pdf_text(file, MAX_TEXT_CHARS)


uploads = APIRouter(route_class=UploadRoute)


@uploads.post("/documents", status_code=201)
async def create_document(
    request: Request,
    response: Response,
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    workspace_id: UUID | None = Depends(visitor),
) -> dict[str, object]:
    """Ingest a PDF upload or raw text into the visitor's workspace.

    Exactly one of ``file`` or ``text`` should be supplied. A visitor without a
    workspace gets one here, and the cookie that belongs to it. All foreseeable
    failures return a 4xx with a ``detail`` the UI can show directly.
    """
    is_file = file is not None and bool(file.filename)
    if is_file:
        if not _looks_like_pdf(file):
            raise HTTPException(status_code=415, detail="Only PDF files are supported.")
        if (file.size or 0) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=too_large(MAX_UPLOAD_BYTES))
        if not file.size:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    elif text is None or not text.strip():
        raise HTTPException(status_code=400, detail="Provide a PDF file or some text to ingest.")

    # Counted before the work starts, because reading a PDF is the expensive part.
    try:
        await run_in_threadpool(db.count_upload, workspace_id)
    except WorkspaceGone:
        workspace_id = await run_in_threadpool(db.create_workspace)
        await run_in_threadpool(db.count_upload, workspace_id)
    visitors.remember(request, response, workspace_id)
    try:
        return await _ingest(workspace_id, file if is_file else None, text)
    except HTTPException as exc:
        # FastAPI drops the cookie on an error, and then every failed upload
        # would start another workspace.
        exc.headers = {"set-cookie": response.headers["set-cookie"]}
        raise


async def _ingest(
    workspace_id: UUID, file: UploadFile | None, text: str | None
) -> dict[str, object]:
    if file is not None:
        try:
            # Off the event loop: a long PDF must not block health checks.
            text = await run_in_threadpool(_read_pdf, file.file)
        except DocumentError as exc:
            logger.warning("PDF parse failed for %r: %s", file.filename, exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    text = storable(text)
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"This document has too much text (max {MAX_TEXT_CHARS:,} characters).",
        )
    if not has_words(text):
        raise HTTPException(status_code=400, detail="No usable text was found.")

    filename = storable(file.filename)[:200] if file is not None else None
    chunks = chunk_document(text, has_pages=file is not None)
    english = await run_in_threadpool(is_english, text)
    document_id = await run_in_threadpool(
        db.add_document, workspace_id, chunks, len(text), filename, english
    )
    logger.info("Ingested document %s (%d chunks, %d chars)", document_id, len(chunks), len(text))
    document = {
        "id": document_id,
        "filename": filename,
        "num_chunks": len(chunks),
        "num_chars": len(text),
        "english": english,
        "prepared": 0,
    }
    return describe(workspace_id, document)


app.include_router(uploads)


def search_mode(document: dict) -> str:
    if not document["english"] or not embed.available():
        return "keywords"
    return "meaning" if document["prepared"] == document["num_chunks"] else "preparing"


def describe(workspace_id: UUID, document: dict) -> dict[str, object]:
    """What the page shows. Asking also makes sure that the preparing goes on."""
    mode = search_mode(document)
    if mode == "preparing":
        preparer.add(workspace_id, document["id"])
    return {
        "document_id": str(document["id"]),
        "filename": document["filename"],
        "num_chunks": document["num_chunks"],
        "num_chars": document["num_chars"],
        "status": "ready",  # questions work from the start, by keyword at first
        "search": mode,
        "prepared_chunks": document["prepared"],
    }


@app.get("/documents")
def list_documents(workspace_id: UUID | None = Depends(visitor)) -> dict[str, object]:
    """The visitor's documents, and when they will be deleted."""
    try:
        documents, expires_at = db.list_documents(workspace_id)
    except WorkspaceGone:
        return {"documents": [], "expires_at": None}
    return {
        "documents": [describe(workspace_id, d) for d in documents],
        "expires_at": expires_at.isoformat(),
    }


@app.get("/documents/{document_id}")
def get_document(
    document_id: str, workspace_id: UUID | None = Depends(visitor)
) -> dict[str, object]:
    """Return one document of the visitor, or 404."""
    document = db.get_document(workspace_id, existing_id(document_id))
    if document is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return describe(workspace_id, document)


@app.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, workspace_id: UUID | None = Depends(visitor)) -> None:
    """Delete a document of the visitor, with its questions and answers."""
    wanted = existing_id(document_id)
    if not db.delete_document(workspace_id, wanted):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    cache.drop(wanted)


class AskRequest(BaseModel):
    document_id: str
    question: str = Field(max_length=1000)


def _keyword_index(workspace_id: UUID | None, document_id: UUID) -> IndexedDocument:
    """The keyword index of a document. Check first whose document it is."""
    document = cache.get(document_id)
    if document is None:
        with _heavy_work:
            document = cache.get(document_id)  # another request may have just built it
            if document is None:
                chunks = db.get_chunks(workspace_id, document_id)
                if not chunks:  # deleted a moment ago
                    raise WorkspaceGone
                # Before building, because that is when the most memory is needed.
                cache.make_room(chunks[-1].end)
                document = IndexedDocument(chunks, KeywordIndex([c.text for c in chunks]))
                cache.put(document_id, document)
    return document


def _search(workspace_id: UUID | None, document: dict, question: str) -> list[Hit]:
    if search_mode(document) == "meaning":
        vector = embed.get_embedder().question(question)
        hits = db.search_by_meaning(workspace_id, document["id"], vector, PASSAGES)
        if not hits:  # deleted a moment ago
            raise WorkspaceGone
        return hits
    indexed = _keyword_index(workspace_id, document["id"])
    return [
        Hit(position, indexed.chunks[position])
        for position in indexed.index.search(question, PASSAGES)
    ]


@app.post("/ask")
def ask(req: AskRequest, workspace_id: UUID | None = Depends(visitor)) -> dict[str, object]:
    """Answer a question about one of the visitor's documents, or refuse.

    Every sentence of the answer names one of the ``sources``.
    """
    question = storable(req.question.strip())
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    document_id = existing_id(req.document_id)
    document = db.start_question(workspace_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)

    start = time.perf_counter()
    hits = _search(workspace_id, document, question)
    # No database connection is held here, because the LLM can take a while.
    answer = answer_question(question, hits)
    latency_ms = int((time.perf_counter() - start) * 1000)

    text = storable(answer.text)
    interaction_id = db.log_interaction(workspace_id, document_id, question, text, latency_ms)
    if interaction_id is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)

    # Only the passages that are cited. For a refusal the closest one, so that
    # the visitor can judge for themselves.
    cited = sorted({sentence.source for sentence in answer.sentences}) or ([0] if hits else [])
    return {
        "interaction_id": str(interaction_id),
        "document_id": str(document_id),
        "question": question,
        "answer": text,
        "refused": answer.refused,
        "generated": answer.generated,
        "sentences": [
            {"text": storable(sentence.text), "source": cited.index(sentence.source)}
            for sentence in answer.sentences
        ],
        "sources": [
            {
                "text": hits[number].chunk.text,
                "first_page": hits[number].chunk.first_page,
                "last_page": hits[number].chunk.last_page,
                "chunk_index": hits[number].position,
                "score": None if hits[number].score is None else round(hits[number].score, 4),
                # Start and end of the words that the sentences are based on.
                "highlights": sorted(
                    place
                    for sentence in answer.sentences
                    if sentence.source == number
                    for place in sentence.places
                ),
            }
            for number in cited
        ],
        "latency_ms": latency_ms,
    }


class FeedbackRequest(BaseModel):
    interaction_id: str
    feedback: Literal["up", "down"]


@app.post("/feedback")
def feedback(
    req: FeedbackRequest, workspace_id: UUID | None = Depends(visitor)
) -> dict[str, object]:
    """Attach a 👍/👎 rating to one of the visitor's answers."""
    if not db.set_feedback(workspace_id, existing_id(req.interaction_id), req.feedback):
        raise HTTPException(status_code=404, detail="Interaction not found.")
    return {
        "status": "ok",
        "interaction_id": req.interaction_id,
        "feedback": req.feedback,
    }


@app.get("/stats")
def stats(workspace_id: UUID | None = Depends(visitor)) -> dict[str, object]:
    """Totals, latency and thumbs-up rate of the visitor's own questions."""
    try:
        return db.get_stats(workspace_id)
    except WorkspaceGone:
        return db.stats()
