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

The key is valid only in the Mistral environment it was issued for
(serverless, development), so the backend sends that environment's base URL in
``X-Mistral-Base-Url`` beside it, and :func:`current_base_url` returns it. It
is honoured only together with the caller's own key: the service never sends
its own key to a URL a caller chose.

``X-Workspace-Id`` names the calling workspace, so the work is done with the
settings that workspace has of its own (app/runtime_settings.py); it selects
settings and grants nothing.

``X-Model-Providers`` carries the other model providers that workspace can use
(OpenAI, Anthropic…), with their keys, as base64 JSON: ``{prefix: {kind,
base_url, key, label}}``. ``app.llm.provider_transport`` sends the calls of
their models (``openai:gpt-5``) to them.

The keys are held in memory only: never logged, never written to the database.
Work that outlives the request (a synthesis job) captures it at submission
with :func:`request_key` and runs under :func:`use_api_key`.
"""

from __future__ import annotations

import base64
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

from app.config import settings

HEADER = "x-mistral-api-key"
BASE_URL_HEADER = "x-mistral-base-url"
WORKSPACE_HEADER = "x-workspace-id"
PROVIDERS_HEADER = "x-model-providers"
#: Mistral's public endpoint: the fallback when nothing else is configured.
PUBLIC_URL = "https://api.mistral.ai"

_key: ContextVar[Optional[str]] = ContextVar("mistral_api_key", default=None)
_base: ContextVar[Optional[str]] = ContextVar("mistral_base_url", default=None)
_workspace: ContextVar[Optional[str]] = ContextVar("workspace_id", default=None)
_providers: ContextVar[Optional[dict]] = ContextVar("model_providers", default=None)


def current_providers() -> dict[str, dict]:
    """The other model providers the caller can use, by the prefix of their models."""
    return _providers.get() or {}


def _read_providers(raw: Optional[str]) -> dict[str, dict]:
    try:
        found = json.loads(base64.b64decode(raw or "", validate=True) or b"{}")
    except ValueError:
        return {}
    return {k: v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def current_workspace_id() -> Optional[str]:
    """The calling workspace, or None (the platform itself, or an outside caller)."""
    return _workspace.get()


def _clean_base_url(url: Optional[str]) -> Optional[str]:
    """``url`` when it is a usable base URL (https, or http to this machine), else None."""
    from urllib.parse import urlsplit

    url = (url or "").strip().rstrip("/")
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.hostname or parts.query or parts.fragment or parts.username or parts.password:
        return None
    if parts.scheme == "https" or (parts.scheme == "http"
                                   and parts.hostname in ("localhost", "127.0.0.1", "::1")):
        return url[:-3] if url.endswith("/v1") else url
    return None


def platform_base_url() -> str:
    """This service's own Mistral base URL (``MISTRAL_API_BASE_URL``)."""
    return (getattr(settings, "MISTRAL_API_BASE_URL", "") or PUBLIC_URL).strip().rstrip("/")


def request_key() -> Optional[str]:
    """The caller's key, or None when the caller sent none."""
    return _key.get()


def current_api_key() -> str:
    """The key to call Mistral with: the caller's, else this service's own."""
    return _key.get() or settings.MISTRAL_API_KEY


def request_base_url() -> Optional[str]:
    """The caller's base URL, or None when the caller sent no key or no URL."""
    return _base.get() if _key.get() else None


def current_base_url() -> str:
    """Where to call Mistral: the caller's environment with the caller's key, else ours."""
    return request_base_url() or platform_base_url()


def fingerprint(key: Optional[str]) -> str:
    """A short, non-reversible label for a key (for de-duplication, never auth)."""
    if not key:
        return "platform"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


@contextmanager
def use_api_key(key: Optional[str], base_url: Optional[str] = None,
                workspace_id: Optional[str] = None, providers: Optional[dict] = None) -> Iterator[None]:
    """Run code with ``key`` (at ``base_url``) as the caller's (None: the service's
    own), with the settings of ``workspace_id`` and its other model ``providers``."""
    token = _key.set(key or None)
    base_token = _base.set(_clean_base_url(base_url) if key else None)
    workspace_token = _workspace.set(workspace_id or None)
    providers_token = _providers.set(providers or None)
    try:
        yield
    finally:
        _providers.reset(providers_token)
        _workspace.reset(workspace_token)
        _base.reset(base_token)
        _key.reset(token)


class WorkspaceKeyMiddleware:
    """Pure ASGI, so the context variable reaches the endpoint, its thread
    pool and any streaming response body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        key = base = workspace = providers = None
        if scope.get("type") == "http":
            for name, value in scope.get("headers") or ():
                if name == HEADER.encode("latin-1"):
                    key = value.decode("latin-1").strip() or None
                elif name == BASE_URL_HEADER.encode("latin-1"):
                    base = value.decode("latin-1")
                elif name == WORKSPACE_HEADER.encode("latin-1"):
                    workspace = value.decode("latin-1").strip() or None
                elif name == PROVIDERS_HEADER.encode("latin-1"):
                    providers = _read_providers(value.decode("latin-1").strip())
        # Without a caller's key: the service's own key at its own URL, whatever
        # base URL was sent.
        with use_api_key(key, base, workspace, providers):
            await self.app(scope, receive, send)
