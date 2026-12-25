"""Who is asking? A signed cookie holds the id of the visitor's workspace.

There is no sign-up. The signature stops anybody from trying out made-up ids.
The cookie can't be read by scripts on the page (HttpOnly), and other websites
can't make the browser send it with a form or a script (SameSite).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from uuid import UUID

from fastapi import Request, Response

logger = logging.getLogger("docuask")

COOKIE = "docuask_workspace"
SECONDS = 24 * 60 * 60


def _load_secret() -> bytes:
    secret = os.getenv("SESSION_SECRET", "").strip()
    if not secret:
        logger.warning("SESSION_SECRET is not set. Visitors lose their documents on a restart.")
        return secrets.token_bytes(32)
    if len(secret) < 32:
        raise RuntimeError("SESSION_SECRET is too short. Use at least 32 random characters.")
    return secret.encode()


_secret = _load_secret()


def _sign(value: str) -> str:
    return hmac.new(_secret, f"workspace:{value}".encode(), hashlib.sha256).hexdigest()


def read(request: Request) -> UUID | None:
    """The workspace in the cookie, or None without a cookie that we signed."""
    value, _, signature = request.cookies.get(COOKIE, "").partition(".")
    if not hmac.compare_digest(_sign(value).encode(), signature.encode()):
        return None
    return UUID(value)


def remember(request: Request, response: Response, workspace_id: UUID) -> None:
    # Hosts end HTTPS in front of the app, so the app itself sees plain HTTP.
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    response.set_cookie(
        COOKIE,
        f"{workspace_id}.{_sign(str(workspace_id))}",
        max_age=SECONDS,
        httponly=True,
        samesite="lax",
        secure=scheme.split(",")[0].strip() == "https",
    )
