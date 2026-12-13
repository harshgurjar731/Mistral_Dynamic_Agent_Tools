"""5.8 — Tool Service tools attached to served agents through a custom connector,
with the function-call path as the fallback."""

import asyncio

import pytest

from app.config import settings
from app.services import connector_service, tool_service_connector as tsc


def _fn(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "TOOLS_VIA_MCP_CONNECTOR", True, raising=False)
    monkeypatch.setattr(settings, "TOOL_SERVICE_PUBLIC_MCP_URL", "https://tools.example/mcp-server",
                        raising=False)
    monkeypatch.setattr(settings, "TOOL_SERVICE_MCP_TOKEN", "tok", raising=False)
    tsc.forget()
    yield
    tsc.forget()


def _mistral(monkeypatch, existing=None, tools=("word_count", "get_rate")):
    calls = {"created": [], "listed": 0}

    async def list_connectors(**kw):
        calls["listed"] += 1
        return {"items": list(existing or [])}

    async def create_connector(data):
        calls["created"].append(data)
        return {"id": "conn_ts", "name": data["name"]}

    async def list_connector_tools(connector_id):
        return [{"name": n} for n in tools]

    monkeypatch.setattr(connector_service, "list_connectors", list_connectors)
    monkeypatch.setattr(connector_service, "create_connector", create_connector)
    monkeypatch.setattr(connector_service, "list_connector_tools", list_connector_tools)
    return calls


def test_listed_function_tools_move_to_the_connector(monkeypatch):
    calls = _mistral(monkeypatch)
    kwargs = {"name": "a", "model": "m",
              "tools": [_fn("word_count"), _fn("needs_secret"), {"type": "web_search"}]}
    out = asyncio.run(tsc.rewrite_kwargs(kwargs))
    assert out["tools"] == [
        _fn("needs_secret"), {"type": "web_search"},
        {"type": "connector", "connector_id": "conn_ts",
         "tool_configuration": {"include": ["word_count"]}},
    ]
    assert kwargs["tools"][0] == _fn("word_count"), "the caller's request is not changed"
    created = calls["created"][0]
    assert created["server"] == "https://tools.example/mcp-server"
    assert created["headers"] == {"Authorization": "Bearer tok"}


def test_existing_connector_is_reused_and_cached(monkeypatch):
    calls = _mistral(monkeypatch, existing=[{"id": "conn_old", "name": tsc.CONNECTOR_NAME}])
    for _ in range(2):
        out = asyncio.run(tsc.rewrite_kwargs({"tools": [_fn("get_rate")]}))
        assert out["tools"][0]["connector_id"] == "conn_old"
    assert calls["created"] == [] and calls["listed"] == 1


@pytest.mark.parametrize("setting,url", [(False, "https://x"), (True, "")])
def test_off_or_unconfigured_keeps_function_tools(monkeypatch, setting, url):
    calls = _mistral(monkeypatch)
    monkeypatch.setattr(settings, "TOOLS_VIA_MCP_CONNECTOR", setting, raising=False)
    monkeypatch.setattr(settings, "TOOL_SERVICE_PUBLIC_MCP_URL", url, raising=False)
    kwargs = {"tools": [_fn("word_count")]}
    assert asyncio.run(tsc.rewrite_kwargs(kwargs)) is kwargs
    assert calls["listed"] == 0


def test_connector_errors_fall_back(monkeypatch):
    async def boom(**kw):
        raise connector_service.MistralAPIError("403 forbidden")

    monkeypatch.setattr(connector_service, "list_connectors", boom)
    kwargs = {"tools": [_fn("word_count")]}
    assert asyncio.run(tsc.rewrite_kwargs(kwargs)) is kwargs


def test_sync_variant_from_inside_a_running_loop(monkeypatch):
    _mistral(monkeypatch)

    async def caller():
        return tsc.rewrite_kwargs_sync({"tools": [_fn("word_count")]})

    out = asyncio.run(caller())
    assert out["tools"][-1]["type"] == "connector"


def test_serving_on_mistral_sends_the_connector_but_records_function_tools(monkeypatch):
    from types import SimpleNamespace

    from app.agents_runtime import serving

    _mistral(monkeypatch)
    sent, recorded = {}, {}

    def create(**kw):
        sent.update(kw)
        return SimpleNamespace(id="ag_1", name=kw["name"], version=1)

    monkeypatch.setattr(serving, "_record_mistral",
                        lambda agent, kwargs, *a: recorded.update(kwargs))
    client = SimpleNamespace(beta=SimpleNamespace(agents=SimpleNamespace(create=create)))
    asyncio.run(serving.create(client, {"name": "a", "model": "mistral-small-latest",
                                        "tools": [_fn("word_count")]}, serve=True))
    assert sent["tools"][0]["type"] == "connector"
    assert recorded["tools"] == [_fn("word_count")]
