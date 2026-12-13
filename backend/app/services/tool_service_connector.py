"""
5.8 — attach the Tool Service to served agents as a Mistral custom connector.

The Tool Service can answer MCP itself (``tool-service/app/routes/mcp_server.py``).
Registered in a workspace as a custom connector, it lets an agent served on
Mistral run Tool Service tools server-side: the agent's function tools that the
connector lists are sent to Mistral as one
``{"type": "connector", "connector_id": ..., "tool_configuration": {"include": [...]}}``
entry instead, and Mistral calls the Tool Service directly.

Everything else is the call-tool path, unchanged, and stays the fallback:

* the setting is off (``TOOLS_VIA_MCP_CONNECTOR``, default off), or the public
  URL / token is not configured;
* the agent is not served on Mistral (local and SDK agents keep function tools
  — they are run by this backend's own loop);
* a tool the connector does not list (one that needs vault secrets, a bundled
  tool, a connector's tool, a built-in);
* any error reaching Mistral's connectors API.

Only the request sent to Mistral is rewritten. The stored definition keeps the
function tools, so unserving the agent runs it locally exactly as designed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "tool_service"
_CACHE_SECONDS = 600
#: workspace key fingerprint → (expires, connector id, tool names)
_cache: dict[str, tuple[float, str, frozenset]] = {}
_lock = threading.Lock()


def enabled() -> bool:
    return bool(getattr(settings, "TOOLS_VIA_MCP_CONNECTOR", False)
                and (getattr(settings, "TOOL_SERVICE_PUBLIC_MCP_URL", "") or "").strip()
                and (getattr(settings, "TOOL_SERVICE_MCP_TOKEN", "") or "").strip())


def _workspace() -> str:
    """The calling workspace, by its Mistral key: a connector exists only in the
    workspace that registered it."""
    try:
        from app.dependencies import current_mistral_api_key
        from app.services.agent_listing import key_fingerprint

        return key_fingerprint(current_mistral_api_key() or "") or "default"
    except Exception:  # noqa: BLE001 — single-workspace installs
        return "default"


def forget() -> None:
    with _lock:
        _cache.clear()


async def ensure() -> Optional[tuple[str, frozenset]]:
    """The workspace's Tool Service connector and the tools it lists, registering
    it on first use. None when it cannot be had (the caller falls back)."""
    from app.services import connector_service

    workspace = _workspace()
    with _lock:
        hit = _cache.get(workspace)
    if hit and hit[0] > time.monotonic():
        return hit[1], hit[2]

    url = settings.TOOL_SERVICE_PUBLIC_MCP_URL.strip()
    listing = await connector_service.list_connectors()
    found = next((c for c in listing.get("items") or [] if c.get("name") == CONNECTOR_NAME), None)
    if found is None:
        found = await connector_service.create_connector({
            "name": CONNECTOR_NAME,
            "description": "Tools built and verified by this platform's Tool Service.",
            "server": url,
            "headers": {"Authorization": f"Bearer {settings.TOOL_SERVICE_MCP_TOKEN.strip()}"},
            "visibility": "shared_workspace",
        })
        logger.info("Registered the Tool Service as connector %s (%s)", found.get("id"), url)
    connector_id = str(found.get("id") or "")
    if not connector_id:
        return None
    tools = await connector_service.list_connector_tools(connector_id)
    names = frozenset(str(t.get("name") or "") for t in tools if t.get("name"))
    with _lock:
        _cache[workspace] = (time.monotonic() + _CACHE_SECONDS, connector_id, names)
    return connector_id, names


def _function_name(tool: Any) -> str:
    if isinstance(tool, dict) and tool.get("type") == "function":
        return str((tool.get("function") or {}).get("name") or "")
    return ""


def rewrite(tools: list, connector_id: str, listed: frozenset) -> list:
    """``tools`` with the function tools the connector lists folded into one connector entry."""
    moved = [n for n in (_function_name(t) for t in tools) if n and n in listed]
    if not moved:
        return tools
    kept = [t for t in tools if _function_name(t) not in moved]
    return kept + [{"type": "connector", "connector_id": connector_id,
                    "tool_configuration": {"include": sorted(set(moved))}}]


async def rewrite_kwargs(create_kwargs: dict) -> dict:
    """An ``agents.create`` request for Mistral, Tool Service tools on the
    connector when that is on and possible; otherwise ``create_kwargs`` as is."""
    tools = create_kwargs.get("tools") or []
    if not enabled() or not any(_function_name(t) for t in tools):
        return create_kwargs
    try:
        found = await ensure()
    except Exception as e:  # noqa: BLE001 — the call-tool path still works
        logger.warning("Tool Service connector unavailable, keeping function tools: %s", e)
        return create_kwargs
    if not found:
        return create_kwargs
    connector_id, listed = found
    new_tools = rewrite(list(tools), connector_id, listed)
    if new_tools is tools or new_tools == tools:
        return create_kwargs
    logger.info("Agent '%s': %d Tool Service tool(s) attached through connector %s",
                create_kwargs.get("name"), len(tools) - len(new_tools) + 1, connector_id)
    return {**create_kwargs, "tools": new_tools}


def rewrite_kwargs_sync(create_kwargs: dict) -> dict:
    """:func:`rewrite_kwargs` for synchronous callers (worker threads)."""
    if not enabled():
        return create_kwargs
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(rewrite_kwargs(create_kwargs))
    out: dict = {}

    def run() -> None:
        out["value"] = asyncio.run(rewrite_kwargs(create_kwargs))

    import contextvars

    thread = threading.Thread(target=contextvars.copy_context().run, args=(run,), daemon=True)
    thread.start()
    thread.join()
    return out.get("value", create_kwargs)
