"""
Whose Mistral key this service's model calls are made with.

The backend sends the calling workspace's key in ``X-Mistral-Api-Key`` on
every request it makes for a user (backend/app/dependencies.py,
``tool_service_key_headers``). :class:`WorkspaceKeyMiddleware` holds it in a
context variable for the length of the request, and everything that talks to
Mistral reads it through :func:`current_api_key`: synthesis, the runtime
fallback, connector registration. So a tool built for a workspace is billed to
that workspace's Mistral account, and a connector it publishes lands there.

Without the header (the admin console, health checks, a caller outside the
platform) the service's own ``MISTRAL_API_KEY`` is used.

The key is held in memory only: never logged, never written to the database.
Work that outlives the request (a synthesis job) captures it at submission
with :func:`request_key` and runs under :func:`use_api_key`.
"""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

from app.config import settings

HEADER = "x-mistral-api-key"

_key: ContextVar[Optional[str]] = ContextVar("mistral_api_key", default=None)


def request_key() -> Optional[str]:
    """The caller's key, or None when the caller sent none."""
    return _key.get()


def current_api_key() -> str:
    """The key to call Mistral with: the caller's, else this service's own."""
    return _key.get() or settings.MISTRAL_API_KEY


def fingerprint(key: Optional[str]) -> str:
    """A short, non-reversible label for a key (for de-duplication, never auth)."""
    if not key:
        return "platform"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


@contextmanager
def use_api_key(key: Optional[str]) -> Iterator[None]:
    """Run code with ``key`` as the caller's key (None: the service's own)."""
    token = _key.set(key or None)
    try:
        yield
    finally:
        _key.reset(token)


class WorkspaceKeyMiddleware:
    """Pure ASGI, so the context variable reaches the endpoint, its thread
    pool and any streaming response body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        key = None
        if scope.get("type") == "http":
            for name, value in scope.get("headers") or ():
                if name == HEADER.encode("latin-1"):
                    key = value.decode("latin-1").strip() or None
                    break
        if not key:
            await self.app(scope, receive, send)
            return
        token = _key.set(key)
        try:
            await self.app(scope, receive, send)
        finally:
            _key.reset(token)
