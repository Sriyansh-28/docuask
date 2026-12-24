"""Limits on what one request may send, so it cannot fill a small server's memory."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.datastructures import Headers

MAX_UPLOAD_BYTES = 10 * 1024 * 1024

# A form needs a little room around the file or text inside it.
UPLOAD_BODY_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024
OTHER_BODY_BYTES = 64 * 1024


def too_large(limit: int) -> str:
    size = f"{limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"{limit // 1024} KB"
    return f"That is too large (max {size})."


class LimitBody:
    """Refuse a body that is too large, before it is read when its size is declared.

    Nothing in Starlette or uvicorn caps the total, and JSON and plain forms are
    held in memory, so one request could take the whole server down.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        upload = scope["path"].endswith("/documents")
        limit = UPLOAD_BODY_BYTES if upload else OTHER_BODY_BYTES
        message = too_large(MAX_UPLOAD_BYTES if upload else limit)

        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": message}, status_code=413)(scope, receive, send)
            return

        taken = 0

        async def counted():
            nonlocal taken
            part = await receive()
            taken += len(part.get("body", b""))
            if taken > limit:
                raise HTTPException(status_code=413, detail=message)
            return part

        await self.app(scope, counted, send)


class UploadRoute(APIRoute):
    """Let one form field be as long as a document. Starlette stops at 1 MB, which
    is less than the character limit for text that is not English."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            await request.form(max_part_size=UPLOAD_BODY_BYTES)  # kept on the request
            return await handler(request)

        return handle
