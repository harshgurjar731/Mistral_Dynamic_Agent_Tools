"""
Shared HTTP connection pools for direct calls to the Mistral API.

Several hot paths call Mistral with raw httpx: polling a run's status, starting
a run, reading a workflow's metadata. Each used to open a fresh client — a new
TCP and TLS handshake per request, several per second while a run is watched.
These clients keep connections alive and are shared by every workspace: the
key is attached per request (:class:`app.dependencies.MistralKeyAuth`), so one
pool serves them all without mixing credentials.

An ``httpx.AsyncClient``'s connections belong to the event loop that opened
them, and this backend runs coroutines on more than one loop (the server's,
``asyncio.run`` in worker threads, tests). :func:`mistral_async` therefore keeps
one client per loop and lets it go with the loop.
"""

from __future__ import annotations

import asyncio
import threading
import weakref
from typing import Optional

import httpx

MISTRAL_API = "https://api.mistral.ai"
#: Per-request timeouts are still passed by callers; this is only the default.
DEFAULT_TIMEOUT = 30.0
_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=30.0)

_lock = threading.Lock()
_sync_client: Optional[httpx.Client] = None
_async_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def _auth() -> httpx.Auth:
    from app.dependencies import MistralKeyAuth

    return MistralKeyAuth()


def mistral_sync() -> httpx.Client:
    """The process-wide sync client for ``https://api.mistral.ai`` (caller's key per request)."""
    global _sync_client
    with _lock:
        if _sync_client is None or _sync_client.is_closed:
            _sync_client = httpx.Client(base_url=MISTRAL_API, auth=_auth(),
                                        timeout=DEFAULT_TIMEOUT, limits=_LIMITS)
        return _sync_client


def mistral_async() -> httpx.AsyncClient:
    """The async client for the running event loop (caller's key per request)."""
    loop = asyncio.get_running_loop()
    with _lock:
        client = _async_clients.get(loop)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(base_url=MISTRAL_API, auth=_auth(),
                                       timeout=DEFAULT_TIMEOUT, limits=_LIMITS)
            _async_clients[loop] = client
        return client


async def aclose_current() -> None:
    """Close the running loop's async client (application shutdown)."""
    loop = asyncio.get_running_loop()
    with _lock:
        client = _async_clients.pop(loop, None)
    if client is not None:
        await client.aclose()


class LoopLocalAsyncClient:
    """An async HTTP client for the Mistral SDK that is safe across event loops.

    The SDK keeps the ``async_client`` it is given for its whole life, and the
    backend caches SDK clients per workspace, so one SDK client serves coroutines
    on several loops. A plain ``httpx.AsyncClient`` would then hand a connection
    opened on one loop to another (``Event loop is closed``). This keeps one
    ``httpx.AsyncClient`` per running loop, built with the same arguments, and
    implements the SDK's ``AsyncHttpClient`` protocol by delegating to it.
    """

    def __init__(self, **client_kwargs) -> None:
        self._kwargs = client_kwargs
        self._clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
            weakref.WeakKeyDictionary()
        )
        self._lock = threading.Lock()
        # build_request needs no loop; one template client serves every loop.
        self._template = httpx.AsyncClient(**client_kwargs)

    def _current(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        with self._lock:
            client = self._clients.get(loop)
            if client is None or client.is_closed:
                client = httpx.AsyncClient(**self._kwargs)
                self._clients[loop] = client
            return client

    def build_request(self, method, url, **kwargs) -> httpx.Request:
        return self._template.build_request(method, url, **kwargs)

    async def send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        return await self._current().send(request, **kwargs)

    async def request(self, method: str, url, **kwargs) -> httpx.Response:
        """``httpx.AsyncClient.request`` on the running loop's client."""
        return await self._current().request(method, url, **kwargs)

    async def aclose(self) -> None:
        loop = asyncio.get_running_loop()
        with self._lock:
            client = self._clients.pop(loop, None)
        if client is not None:
            await client.aclose()


def close_sync() -> None:
    global _sync_client
    with _lock:
        client, _sync_client = _sync_client, None
    if client is not None:
        client.close()
