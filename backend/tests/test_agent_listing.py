"""Agent listing by cursor (app.services.agent_listing)."""

import asyncio

import httpx
import pytest

from app.services import agent_listing


def _transport(pages: dict, calls: list):
    """pages: page_token (None for the first) → (agents, next_page_token)."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, dict(request.url.params)))
        assert request.url.path == "/v1/agents/pages", "the deprecated page-number listing was used"
        assert "page" not in request.url.params
        token = request.url.params.get("page_token")
        agents, nxt = pages[token]
        return httpx.Response(200, json={"object": "list", "data": agents, "next_page_token": nxt})

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    agent_listing.invalidate_all()
    monkeypatch.setattr(agent_listing, "_current_fingerprint", lambda: "fp-test")
    yield
    agent_listing.invalidate_all()


def test_walks_every_cursor_page():
    calls: list = []
    pages = {
        None: ([{"id": "a1", "name": "one"}, {"id": "a2", "name": "two"}], "t2"),
        "t2": ([{"id": "a3", "name": "three"}], None),
    }
    http = httpx.Client(base_url="https://api.mistral.ai", transport=_transport(pages, calls))
    agents = agent_listing.all_raw(http)
    assert [a["id"] for a in agents] == ["a1", "a2", "a3"]
    assert [c[2].get("page_token") for c in calls] == [None, "t2"]
    assert all(c[2]["page_size"] == str(agent_listing.PAGE_SIZE) for c in calls)


def test_empty_workspace():
    calls: list = []
    http = httpx.Client(base_url="https://api.mistral.ai",
                        transport=_transport({None: ([], None)}, calls))
    assert agent_listing.all_raw(http) == []
    assert len(calls) == 1


def test_http_error_raises():
    def handler(request):
        return httpx.Response(500, json={"detail": "boom"})

    http = httpx.Client(base_url="https://api.mistral.ai", transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        agent_listing.all_raw(http)


def test_listing_is_cached_then_invalidated_by_a_write():
    calls: list = []
    pages = {None: ([{"id": "a1", "name": "one"}], None)}
    http = httpx.Client(base_url="https://api.mistral.ai", transport=_transport(pages, calls))
    agent_listing.all_raw(http)
    agent_listing.all_raw(http)
    assert len(calls) == 1, "the second read should come from the cache"

    # A create through any client wired with the hook drops the cache.
    write = httpx.Request("POST", "https://api.mistral.ai/v1/agents",
                          headers={"Authorization": "Bearer some-key"})
    agent_listing.agent_write_hook(httpx.Response(200, request=write))
    agent_listing.invalidate()  # the caller's own key, as the hook does for its key
    agent_listing.all_raw(http)
    assert len(calls) == 2


def test_write_hook_ignores_reads():
    agent_listing._cache["fp-test"] = (10**12, [{"id": "x"}])
    read = httpx.Request("GET", "https://api.mistral.ai/v1/agents/abc",
                         headers={"Authorization": "Bearer k"})
    agent_listing.agent_write_hook(httpx.Response(200, request=read))
    assert "fp-test" in agent_listing._cache


def test_write_hook_drops_only_that_keys_entry():
    fp = agent_listing.key_fingerprint("key-a")
    agent_listing._cache[fp] = (0.0, [])
    agent_listing._cache["other"] = (0.0, [])
    delete = httpx.Request("DELETE", "https://api.mistral.ai/v1/agents/ag_1",
                           headers={"Authorization": "Bearer key-a"})
    agent_listing.agent_write_hook(httpx.Response(204, request=delete))
    assert fp not in agent_listing._cache
    assert "other" in agent_listing._cache


def test_find_by_name_and_metadata_pick_the_oldest():
    agents = [
        {"id": "new", "name": "dup", "created_at": "2026-02-01", "metadata": {"system": "k"}},
        {"id": "old", "name": "dup", "created_at": "2026-01-01", "metadata": {"system": "k"}},
        {"id": "other", "name": "x", "created_at": "2025-01-01"},
    ]
    assert agent_listing.find_by_name("dup", agents) == "old"
    assert agent_listing.find_by_name("missing", agents) is None
    assert agent_listing.find_by_metadata("system", "k", agents) == "old"
    assert agent_listing.find_by_metadata("system", "nope", agents) is None


def test_page_of_slices_like_page_numbers():
    items = list(range(45))
    assert agent_listing.page_of(items, 0, 20) == list(range(20))
    assert agent_listing.page_of(items, 2, 20) == list(range(40, 45))
    assert agent_listing.page_of(items, 3, 20) == []


def test_list_agents_route_pages_over_the_cursor_listing(monkeypatch):
    from app.services import agent_service

    everything = [{"id": f"ag_{i}", "name": f"agent {i}", "tools": []} for i in range(25)]
    monkeypatch.setattr(agent_listing, "all_raw", lambda *a, **k: list(everything))
    result = asyncio.run(agent_service.list_agents(None, page=1, page_size=10))
    assert [a["id"] for a in result["items"]] == [f"ag_{i}" for i in range(10, 20)]
    assert result["total_pages"] == 3
    assert result["total"] == 25
