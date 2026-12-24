"""A huge request must be refused before it fills the memory of a small server."""

import asyncio

import pytest

from app.main import MAX_UPLOAD_BYTES
from app.server import root

MB = 1024 * 1024
FORM = "application/x-www-form-urlencoded"


def send(path: str, kind: str, size: int, declared: bool) -> tuple[int, int]:
    """Post ``size`` bytes. Returns the status and how many bytes the app took."""
    taken = 0
    status = 0

    async def receive():
        nonlocal taken
        taken += MB
        return {"type": "http.request", "body": b"x" * MB, "more_body": taken < size}

    async def reply(message):
        nonlocal status
        status = message.get("status", status)

    headers = [(b"content-type", kind.encode())]
    if declared:
        headers.append((b"content-length", str(size).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "headers": headers, "client": ("test", 1), "server": ("test", 80),
    }
    asyncio.run(root(scope, receive, reply))
    return status, taken


@pytest.mark.parametrize(
    ("path", "kind", "limit"),
    [
        ("/api/documents", FORM, MAX_UPLOAD_BYTES + 2 * MB),
        ("/api/documents", "multipart/form-data; boundary=b", MAX_UPLOAD_BYTES + 2 * MB),
        ("/api/ask", "application/json", MB),
        ("/api/feedback", "application/json", MB),
    ],
)
def test_huge_body_is_refused_early(path, kind, limit):
    assert send(path, kind, 200 * MB, declared=True) == (413, 0)

    # A client can also leave out the size, so the bytes are counted as they arrive.
    status, taken = send(path, kind, 200 * MB, declared=False)
    assert status in (400, 413)
    assert taken <= limit
