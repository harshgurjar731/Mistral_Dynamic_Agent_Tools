"""Calls to the Tool Service carry the caller's workspace key; admin and boot calls carry none."""

import asyncio

import httpx
import pytest

from app import dependencies
from app.auth import context
from app.services.tool_resolver import ToolResolver


@pytest.fixture
def ws_keys(monkeypatch):
    keys = {"ws-a": "key-a", "ws-b": "key-b"}
    urls = {"ws-a": "https://api.mistral.ai", "ws-b": "https://dev.mistral.example"}
    monkeypatch.setattr(dependencies, "_workspace_key", lambda ws: keys.get(ws))
    monkeypatch.setattr(dependencies, "_workspace_base_url",
                        lambda ws: urls.get(ws, "https://api.mistral.ai"))
    return keys


def test_headers_follow_the_callers_workspace(ws_keys):
    assert dependencies.tool_service_key_headers() == {}
    with context.use_workspace("ws-a"):
        assert dependencies.tool_service_key_headers() == {
            "X-Mistral-Api-Key": "key-a", "X-Mistral-Base-Url": "https://api.mistral.ai",
            "X-Workspace-Id": "ws-a"}
    with context.use_workspace("ws-b"):
        assert dependencies.tool_service_key_headers() == {
            "X-Mistral-Api-Key": "key-b", "X-Mistral-Base-Url": "https://dev.mistral.example",
            "X-Workspace-Id": "ws-b"}


def test_a_workspace_without_a_key_never_falls_back_to_the_platform_key(ws_keys):
    with context.use_workspace("ws-gone"):
        with pytest.raises(dependencies.WorkspaceKeyMissing):
            dependencies.tool_service_key_headers()


def test_admin_maintenance_sends_no_key(ws_keys):
    with context.use_workspace("ws-a"), context.unscoped():
        assert dependencies.tool_service_key_headers() == {}


def test_resolver_requests_carry_the_key(ws_keys):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-Mistral-Api-Key"))
        return httpx.Response(202, json={"job_id": "j1"})

    resolver = ToolResolver("http://tool-service")
    resolver._client = httpx.AsyncClient(base_url="http://tool-service",
                                         transport=httpx.MockTransport(handler),
                                         auth=dependencies.ToolServiceKeyAuth())

    async def go():
        with context.use_workspace("ws-a"):
            await resolver.submit_job({"name": "x"})
        await resolver.submit_job({"name": "x"})

    asyncio.run(go())
    assert seen == ["key-a", None]


def test_resolver_client_is_built_with_the_key_auth():
    resolver = ToolResolver("http://tool-service")
    assert isinstance(resolver._client.auth, dependencies.ToolServiceKeyAuth)
    resolver.retarget("http://elsewhere")
    assert isinstance(resolver._client.auth, dependencies.ToolServiceKeyAuth)
