"""Mistral 2.0 phase 2: native async SDK calls and pooled HTTP clients."""

from __future__ import annotations

import asyncio
import functools
import threading

import httpx
from app.services import http_pool, mistral_async


class _Resource:
    """Stands in for an SDK resource: a sync method with an ``_async`` twin."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def complete(self, *args, **kwargs):
        self.calls.append(("sync", args, kwargs))
        return ("sync", threading.get_ident())

    async def complete_async(self, *args, **kwargs):
        self.calls.append(("async", args, kwargs))
        return ("async", threading.get_ident())


class _SyncOnly:
    def get(self, **kwargs):
        return ("thread", threading.get_ident(), kwargs)


# ── mistral_async.call ────────────────────────────────────────────────────────

def test_async_twin_found_for_bound_sdk_method():
    res = _Resource()
    assert mistral_async.async_twin(res.complete) == res.complete_async


def test_async_twin_absent_for_plain_functions_and_twins():
    res = _Resource()
    assert mistral_async.async_twin(len) is None
    assert mistral_async.async_twin(lambda: None) is None
    # Already the async method: never looks for "complete_async_async".
    assert mistral_async.async_twin(res.complete_async) is None
    assert mistral_async.async_twin(_SyncOnly().get) is None


def test_call_awaits_the_twin_on_the_loop_thread():
    async def body():
        res = _Resource()
        kind, ident = await mistral_async.call(res.complete, model="m", messages=[])
        assert kind == "async"
        assert ident == threading.get_ident()
        assert res.calls == [("async", (), {"model": "m", "messages": []})]

    asyncio.run(body())


def test_call_unwraps_partials_and_merges_arguments():
    async def body():
        res = _Resource()
        fn = functools.partial(res.complete, "pos", model="base")
        await mistral_async.call(fn, model="override", extra=1)
        assert res.calls == [("async", ("pos",), {"model": "override", "extra": 1})]

    asyncio.run(body())


def test_call_without_twin_runs_in_a_thread():
    async def body():
        kind, ident, kwargs = await mistral_async.call(_SyncOnly().get, agent_id="a1")
        assert kind == "thread"
        assert ident != threading.get_ident()
        assert kwargs == {"agent_id": "a1"}

    asyncio.run(body())


def test_call_with_mocks_falls_back_to_thread():
    async def body():
        from unittest.mock import MagicMock

        client = MagicMock()
        client.chat.complete.return_value = "mocked"
        assert await mistral_async.call(client.chat.complete, model="m") == "mocked"
        client.chat.complete.assert_called_once_with(model="m")

    asyncio.run(body())


# ── LoopLocalAsyncClient ─────────────────────────────────────────────────────

def _echo_transport(seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"ok": True})
    return httpx.MockTransport(handler)


def test_loop_local_client_gives_each_loop_its_own_client():
    seen: list = []
    client = http_pool.LoopLocalAsyncClient(base_url="https://api.test",
                                            transport=_echo_transport(seen))

    async def one():
        req = client.build_request("GET", "/v1/ping")
        resp = await client.send(req)
        return resp.json(), client._current()

    first, c1 = asyncio.run(one())
    second, c2 = asyncio.run(one())   # a new loop: the old one is closed
    assert first == second == {"ok": True}
    assert c1 is not c2
    assert seen == ["https://api.test/v1/ping"] * 2


def test_loop_local_client_satisfies_the_sdk_protocol():
    from mistralai.client.httpclient import AsyncHttpClient

    assert issubclass(http_pool.LoopLocalAsyncClient, AsyncHttpClient)


def test_loop_local_client_request_and_close():
    async def body():
        seen: list = []
        client = http_pool.LoopLocalAsyncClient(base_url="https://api.test",
                                                transport=_echo_transport(seen))
        resp = await client.request("POST", "/v1/x", json={})
        assert resp.status_code == 200
        first = client._current()
        await client.aclose()
        assert first.is_closed
        assert client._current() is not first

    asyncio.run(body())


def test_platform_client_uses_loop_local_async_client():
    from app.dependencies import build_mistral_client

    sdk = build_mistral_client("test-key")
    assert isinstance(sdk.sdk_configuration.async_client, http_pool.LoopLocalAsyncClient)


# ── Shared pools ─────────────────────────────────────────────────────────────

def test_async_pool_is_reused_within_a_loop():
    async def body():
        assert http_pool.mistral_async() is http_pool.mistral_async()
        await http_pool.aclose_current()

    asyncio.run(body())


def test_sync_pool_is_shared_and_reopened_after_close():
    a = http_pool.mistral_sync()
    assert http_pool.mistral_sync() is a
    http_pool.close_sync()
    b = http_pool.mistral_sync()
    assert b is not a and not b.is_closed


def test_raw_get_uses_the_pooled_client(monkeypatch):
    async def body():
        from app.services.workflow_engine import executions

        seen: list = []
        pooled = httpx.AsyncClient(base_url="https://api.mistral.ai", transport=_echo_transport(seen))
        monkeypatch.setattr(http_pool, "mistral_async", lambda: pooled)
        monkeypatch.setattr(executions, "current_mistral_api_key", lambda: "k")
        assert await executions._raw_get("/v1/workflows/runs/r1/trace/info") == {"ok": True}
        assert seen == ["https://api.mistral.ai/v1/workflows/runs/r1/trace/info"]
        await pooled.aclose()

    asyncio.run(body())
