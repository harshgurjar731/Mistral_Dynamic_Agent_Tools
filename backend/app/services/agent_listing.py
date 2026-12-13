"""
Agent listing by cursor — the one place that lists a workspace's agents.

``GET /v1/agents`` (page numbers) is deprecated. Its replacement,
``GET /v1/agents/pages``, pages by an opaque cursor (``page_token`` →
``next_page_token``) and honours per-agent sharing. Every caller that used to
walk page numbers goes through here instead.

Listing every agent is the expensive part, so the full list is cached per
Mistral key for a few seconds. The key, not the platform workspace, is what
decides which agents Mistral returns. Any write to ``/v1/agents`` made through
a client built by :mod:`app.dependencies` drops that key's cache
(:func:`agent_write_hook`), so a list read right after a create sees it.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, AsyncIterator, Iterator, Optional

import httpx

logger = logging.getLogger(__name__)

PAGES_PATH = "/v1/agents/pages"
#: Largest page the endpoint is asked for. Fewer round trips per full listing.
PAGE_SIZE = 100
#: Safety stop: 100 pages of 100 is 10,000 agents.
MAX_PAGES = 100
#: How long a full listing is reused. Short: it only has to absorb the bursts
#: (a planning run resolving ten agent names, a UI page sorting the list).
CACHE_SECONDS = 15.0

_lock = threading.Lock()
#: key fingerprint → (monotonic time read, raw agent dicts)
_cache: dict[str, tuple[float, list[dict]]] = {}


# ── Cache ────────────────────────────────────────────────────────────────


def key_fingerprint(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:16]


def _current_fingerprint() -> str:
    from app.dependencies import current_mistral_api_key

    try:
        return key_fingerprint(current_mistral_api_key())
    except Exception:  # no key in this context: never share a cache entry
        return ""


def invalidate(api_key: Optional[str] = None) -> None:
    """Forget the cached listing for ``api_key`` (default: the caller's key), or all."""
    with _lock:
        if api_key is None:
            fp = _current_fingerprint()
            if fp:
                _cache.pop(fp, None)
            else:
                _cache.clear()
        else:
            _cache.pop(key_fingerprint(api_key), None)


def invalidate_all() -> None:
    with _lock:
        _cache.clear()


def _bearer(request: httpx.Request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:] if auth.lower().startswith("bearer ") else ""


def _is_agent_write(request: httpx.Request) -> bool:
    return request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/v1/agents")


def agent_write_hook(response: httpx.Response) -> None:
    """httpx response hook: a write to /v1/agents invalidates that key's listing."""
    if _is_agent_write(response.request):
        key = _bearer(response.request)
        if key:
            invalidate(key)
        else:
            invalidate_all()


async def agent_write_hook_async(response: httpx.Response) -> None:
    agent_write_hook(response)


# ── Raw HTTP listing ─────────────────────────────────────────────────────


def _items(data: Any) -> list[dict]:
    if isinstance(data, list):
        batch = data
    elif isinstance(data, dict):
        batch = data.get("data") or data.get("items") or []
    else:
        batch = []
    return [a for a in batch if isinstance(a, dict)]


def _next_token(data: Any) -> Optional[str]:
    return data.get("next_page_token") or None if isinstance(data, dict) else None


def iter_raw(http: httpx.Client, *, page_size: int = PAGE_SIZE, max_pages: int = MAX_PAGES) -> Iterator[dict]:
    """Every agent as the raw JSON object, page by page. Raises on an HTTP error."""
    token: Optional[str] = None
    for _ in range(max_pages):
        params: dict[str, Any] = {"page_size": page_size}
        if token:
            params["page_token"] = token
        resp = http.get(PAGES_PATH, params=params)
        resp.raise_for_status()
        data = resp.json()
        yield from _items(data)
        token = _next_token(data)
        if not token:
            return
    logger.warning("Agent listing stopped after %d pages; some agents were not read", max_pages)


async def aiter_raw(http: httpx.AsyncClient, *, page_size: int = PAGE_SIZE,
                    max_pages: int = MAX_PAGES) -> AsyncIterator[dict]:
    token: Optional[str] = None
    for _ in range(max_pages):
        params: dict[str, Any] = {"page_size": page_size}
        if token:
            params["page_token"] = token
        resp = await http.get(PAGES_PATH, params=params)
        resp.raise_for_status()
        data = resp.json()
        for item in _items(data):
            yield item
        token = _next_token(data)
        if not token:
            return
    logger.warning("Agent listing stopped after %d pages; some agents were not read", max_pages)


def with_local(agents: list[dict]) -> list[dict]:
    """The Mistral listing with the agents designed here merged in.

    * an agent served on Mistral is marked ``served`` (``serve_mode="mistral"``);
      one designed here first is listed under its local id, with its Mistral
      id in ``mistral_id``;
    * an agent not served on Mistral (``agents_runtime.serving``) is added from
      its stored definition, marked ``served: false`` (or served on the SDK).
    """
    try:
        from app.agents_runtime import definitions
        from app.agents_runtime.local_agents_http import agent_json

        rows = definitions.list_definitions()
    except Exception as e:  # noqa: BLE001 — no definitions table: Mistral's list as is
        logger.debug("Agent definitions unavailable for the listing: %s", e)
        return agents
    by_mistral = {r["mistral_id"]: r for r in rows if r.get("mistral_id")}
    out, listed = [], set()
    for agent in agents:
        agent = {**agent, "served": True, "serve_mode": "mistral"}
        row = by_mistral.get(agent.get("id"))
        if row is not None:
            listed.add(row["id"])
            if row["local_first"]:
                agent["mistral_id"], agent["id"] = agent["id"], row["agent_id"]
        out.append(agent)
    for row in rows:
        if row["id"] in listed or (row["serve_mode"] == "mistral" and row.get("mistral_id")):
            continue  # listed above, or served on Mistral and gone from its list
        out.append(agent_json(row))
    return out


def all_raw(http: Optional[httpx.Client] = None, *, use_cache: bool = True) -> list[dict]:
    """Every agent of the caller's key, cached for :data:`CACHE_SECONDS`, with
    the agents designed here merged in (:func:`with_local`).

    ``http`` defaults to the agent service's client, which sends the calling
    workspace's key. Returns a copy of the list, never the cached object.
    """
    fp = _current_fingerprint()
    if use_cache and fp:
        with _lock:
            hit = _cache.get(fp)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return with_local(list(hit[1]))
    if http is None:
        from app.services.agent_service import _http_client as http
    agents = list(iter_raw(http))
    if fp:
        with _lock:
            _cache[fp] = (time.monotonic(), agents)
    return with_local(list(agents))


async def all_raw_async(*, use_cache: bool = True) -> list[dict]:
    """:func:`all_raw` without blocking the event loop."""
    import asyncio

    return await asyncio.to_thread(all_raw, None, use_cache=use_cache)


def page_of(agents: list, page: int, page_size: int) -> list:
    """Page ``page`` (from 0) of a full listing, for callers that still page by number."""
    start = max(page, 0) * max(page_size, 1)
    return agents[start:start + max(page_size, 1)]


# ── Lookups ──────────────────────────────────────────────────────────────


def find_by_name(name: str, agents: Optional[list[dict]] = None) -> Optional[str]:
    """The id of the agent called ``name``, or None. The oldest wins on duplicates."""
    if not name:
        return None
    pool = agents if agents is not None else all_raw()
    matches = [a for a in pool if a.get("name") == name and a.get("id")]
    if not matches:
        return None
    matches.sort(key=lambda a: str(a.get("created_at") or ""))
    return matches[0]["id"]


def find_by_metadata(key: str, value: str, agents: Optional[list[dict]] = None) -> Optional[str]:
    """The id of the oldest agent whose ``metadata[key] == value``, or None."""
    pool = agents if agents is not None else all_raw()
    matches = [a for a in pool
               if isinstance(a.get("metadata"), dict) and a["metadata"].get(key) == value and a.get("id")]
    if not matches:
        return None
    matches.sort(key=lambda a: str(a.get("created_at") or ""))
    return matches[0]["id"]
