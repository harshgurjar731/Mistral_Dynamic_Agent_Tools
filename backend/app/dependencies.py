"""
Shared dependencies for FastAPI dependency injection.

The Mistral client and key follow the request's workspace
(``app.auth.context``): a user's calls go to their active workspace's Mistral
key, so what they create lands in that Mistral workspace. Code running outside
a request — boot tasks, the worker — gets the platform client, whose key is
the Default workspace's.

The base URL follows the workspace too: each workspace is on one Mistral
environment (serverless, development), chosen when it was created, and its
key works only there. The SDK client is built with that URL, and the shared
httpx clients, which are created with Mistral's public URL, are pointed at it
per request by :class:`MistralKeyAuth`.
"""

import base64
import json
import logging
import threading
from typing import Optional

import httpx
from mistralai.client import Mistral

from app.config import settings

logger = logging.getLogger(__name__)

# Module-level Mistral client — initialized once
_mistral_client: Mistral | None = None

#: workspace id → ((key, base URL), client). A key or URL change replaces the client.
_workspace_clients: dict[str, tuple[tuple[str, str], Mistral]] = {}

#: The URL the module-level httpx clients are created with. A request to it is
#: sent to the caller's own base URL instead (:func:`rebase_request`).
PUBLIC_MISTRAL_URL = "https://api.mistral.ai"
_lock = threading.Lock()


def build_mistral_client(api_key: str, base_url: Optional[str] = None) -> Mistral:
    """A Mistral SDK client for ``api_key`` at ``base_url``, wired the way every client here is.

    ``base_url`` defaults to the platform's (``MISTRAL_API_BASE_URL``).

    The HTTP clients are supplied rather than left to the SDK so they carry
    the agent-listing cache hook (``app.services.agent_listing``): any write to
    ``/v1/agents`` made through this client drops that key's cached listing.
    """
    from app.agents_runtime.local_agents_http import AsyncLocalAgentsTransport, LocalAgentsTransport
    from app.services.agent_listing import agent_write_hook, agent_write_hook_async
    from app.services.http_pool import LoopLocalAsyncClient

    return Mistral(
        api_key=api_key,
        server_url=base_url or platform_base_url(),
        timeout_ms=120000,
        # The transports answer /v1/agents/{id} for agents designed here and
        # not served on Mistral (app.agents_runtime.local_agents_http).
        client=httpx.Client(follow_redirects=True, transport=LocalAgentsTransport(),
                            event_hooks={"response": [agent_write_hook]}),
        # Loop-local: this client is cached and its async methods are called
        # from more than one event loop (app.services.mistral_async).
        async_client=LoopLocalAsyncClient(follow_redirects=True, transport=AsyncLocalAgentsTransport(),
                                          event_hooks={"response": [agent_write_hook_async]}),
    )


def init_mistral_client() -> Mistral:
    """Initialize the Mistral client. Called at app startup."""
    global _mistral_client
    if not settings.MISTRAL_API_KEY or settings.MISTRAL_API_KEY == "your_mistral_api_key_here":
        raise ValueError(
            "MISTRAL_API_KEY is not set. Please set it in your .env file."
        )
    _mistral_client = build_mistral_client(settings.MISTRAL_API_KEY, platform_base_url())
    # Every model call made through the shared client becomes a span on
    # Mistral (no-op when observability is off or not yet set up).
    from app.observability import instrument_client

    instrument_client(_mistral_client)
    return _mistral_client


def platform_base_url() -> str:
    """The platform key's endpoint: ``MISTRAL_API_BASE_URL``."""
    from app.auth.mistral_keys import platform_base_url as _platform

    return _platform()


class WorkspaceKeyMissing(RuntimeError):
    """The current workspace has no usable Mistral key (disabled or not set)."""


def _workspace_key(workspace_id: str) -> Optional[str]:
    from app.auth import store

    return store.workspace_key(workspace_id)


def _workspace_base_url(workspace_id: str) -> str:
    from app.auth import store

    return store.workspace_base_url(workspace_id)


def current_mistral_api_key() -> str:
    """The Mistral key for whoever is calling: their workspace's, else the platform's."""
    from app.auth.context import current_workspace_id

    ws = current_workspace_id()
    if ws:
        key = _workspace_key(ws)
        if not key:
            raise WorkspaceKeyMissing(
                "This workspace has no working Mistral API key. Ask a platform admin to check it.")
        return key
    return settings.MISTRAL_API_KEY


def current_mistral_base_url() -> str:
    """The Mistral base URL for whoever is calling: their workspace's, else the platform's."""
    from app.auth.context import current_workspace_id

    ws = current_workspace_id()
    if ws:
        return _workspace_base_url(ws)
    return platform_base_url()


def mistral_url(path: str) -> str:
    """``path`` (``/v1/...``) on the caller's Mistral base URL."""
    return f"{current_mistral_base_url().rstrip('/')}/{path.lstrip('/')}"


def mistral_auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {current_mistral_api_key()}"}


def rebase_request(request: httpx.Request, base_url: Optional[str] = None) -> None:
    """Send a request built for Mistral's public URL to ``base_url`` (default: the caller's).

    The module-level clients are created once with :data:`PUBLIC_MISTRAL_URL`;
    a request to any other host (a local transport, a test) is left alone.
    """
    url = str(request.url)
    if not url.startswith(PUBLIC_MISTRAL_URL + "/"):
        return
    base = (base_url or current_mistral_base_url()).rstrip("/")
    if base == PUBLIC_MISTRAL_URL:
        return
    request.url = httpx.URL(base + url[len(PUBLIC_MISTRAL_URL):])
    request.headers["Host"] = request.url.netloc.decode("ascii")


class MistralKeyAuth(httpx.Auth):
    """httpx auth that sends the calling workspace's key, to its base URL, on every request.

    For module-level ``httpx.Client``s, which are created once at import but
    serve requests from every workspace.
    """

    def auth_flow(self, request):
        rebase_request(request)
        request.headers["Authorization"] = f"Bearer {current_mistral_api_key()}"
        yield request


#: The headers the Tool Service reads the caller's workspace key and Mistral
#: base URL from (tool-service/app/workspace_key.py).
TOOL_SERVICE_KEY_HEADER = "X-Mistral-Api-Key"
TOOL_SERVICE_BASE_URL_HEADER = "X-Mistral-Base-Url"
#: Which workspace is calling, so the Tool Service uses that workspace's settings.
TOOL_SERVICE_WORKSPACE_HEADER = "X-Workspace-Id"
#: The other model providers the caller can use, with their keys (base64 JSON).
TOOL_SERVICE_PROVIDERS_HEADER = "X-Model-Providers"


def _provider_headers() -> dict[str, str]:
    """The other model providers the caller can use, for the Tool Service (keys included)."""
    from app.model_providers import store

    try:
        found = store.targets()
    except Exception as e:  # noqa: BLE001 — Mistral models must go on working
        logger.warning("Model providers not sent to the Tool Service: %s", e)
        return {}
    if not found:
        return {}
    raw = json.dumps(found, separators=(",", ":")).encode("utf-8")
    return {TOOL_SERVICE_PROVIDERS_HEADER: base64.b64encode(raw).decode("ascii")}


def tool_service_key_headers() -> dict[str, str]:
    """Headers for a Tool Service call that may reach Mistral on the caller's behalf.

    Inside a workspace (a user's request, a run it started, a per-workspace
    worker) the Tool Service is handed that workspace's key, so the tools it
    builds and the model answers it gives are billed to the caller's Mistral
    workspace, and are made with that workspace's settings. Outside one (admin
    console, boot tasks) no key is sent, and the Tool Service uses its own
    platform key and the platform's settings. The other model providers the
    caller can use are sent whenever there are any.
    """
    from app.auth.context import current_workspace_id

    workspace_id = current_workspace_id()
    headers = _provider_headers()
    if not workspace_id:
        return headers
    return {**headers, TOOL_SERVICE_KEY_HEADER: current_mistral_api_key(),
            TOOL_SERVICE_BASE_URL_HEADER: current_mistral_base_url(),
            TOOL_SERVICE_WORKSPACE_HEADER: workspace_id}


class ToolServiceKeyAuth(httpx.Auth):
    """httpx auth that adds :func:`tool_service_key_headers` to every request.

    Evaluated per request, so one module-level client serves every workspace.
    """

    def auth_flow(self, request):
        request.headers.update(tool_service_key_headers())
        yield request


def forget_workspace_client(workspace_id: str) -> None:
    with _lock:
        _workspace_clients.pop(workspace_id, None)


def get_mistral_client() -> Mistral:
    """FastAPI dependency that returns the Mistral client of the caller's workspace."""
    if _mistral_client is None:
        raise RuntimeError(
            "Mistral client not initialized. Ensure the app startup completed."
        )
    from app.auth.context import current_workspace_id

    ws = current_workspace_id()
    if not ws:
        return _mistral_client
    key = current_mistral_api_key()
    base = current_mistral_base_url()
    if key == settings.MISTRAL_API_KEY and base == platform_base_url():
        return _mistral_client
    with _lock:
        hit = _workspace_clients.get(ws)
        if hit and hit[0] == (key, base):
            return hit[1]
    client = build_mistral_client(key, base)
    from app.observability import instrument_client

    instrument_client(client)
    with _lock:
        _workspace_clients[ws] = ((key, base), client)
    return client
