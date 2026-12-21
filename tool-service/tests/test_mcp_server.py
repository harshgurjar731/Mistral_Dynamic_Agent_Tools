"""5.8 — the Tool Service as an MCP server for a Mistral custom connector."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.synthesis import registry
from app.synthesis.spec import SynthesisSpec
from tests.samples import GOOD_GST, GOOD_WORD_COUNT, TOOL_SPEC, gst_spec

TOKEN = "test-mcp-token"


def _install(db, spec, code):
    return registry.create_version(db, spec=spec, code=code, status="approved",
                                   report={"history": "test"}, test_plan=None)


@pytest.fixture
def client(clean_db, monkeypatch):
    monkeypatch.setattr(settings, "MCP_SERVER_TOKEN", TOKEN, raising=False)
    _install(clean_db, SynthesisSpec.from_request(**TOOL_SPEC), GOOD_WORD_COUNT)
    _install(clean_db, gst_spec(), GOOD_GST)  # an activity: never listed
    secret = dict(TOOL_SPEC, name="needs_key", description="Count words with an API key.",
                  secrets=["SOME_API_KEY"])
    _install(clean_db, SynthesisSpec.from_request(**secret), GOOD_WORD_COUNT)
    return TestClient(app)


def _rpc(client, method, params=None, rpc_id=1, token=TOKEN):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if rpc_id is not None:
        body["id"] = rpc_id
    return client.post("/mcp-server", json=body, headers={"Authorization": f"Bearer {token}"})


def test_off_without_a_token(clean_db, monkeypatch):
    monkeypatch.setattr(settings, "MCP_SERVER_TOKEN", "", raising=False)
    assert TestClient(app).post("/mcp-server", json={}).status_code == 404


def test_wrong_token_is_refused(client):
    assert _rpc(client, "ping", token="nope").status_code == 401


def test_initialize_and_notification(client):
    answer = _rpc(client, "initialize", {"protocolVersion": "2025-06-18"}).json()
    assert answer["result"]["serverInfo"]["name"] == "tool-service"
    assert answer["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert _rpc(client, "notifications/initialized", rpc_id=None).status_code == 202


def test_lists_agent_tools_without_secrets_only(client):
    tools = _rpc(client, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["word_count"]
    assert tools[0]["inputSchema"]["required"] == ["text"]


def test_call_runs_the_tool(client):
    result = _rpc(client, "tools/call", {"name": "word_count",
                                         "arguments": {"text": "one two three"}}).json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["data"] == {"words": 3}


def test_unlisted_or_failing_calls_are_tool_errors(client):
    hidden = _rpc(client, "tools/call", {"name": "apply_gst", "arguments": {"subtotal": 1}}).json()
    assert hidden["result"]["isError"] is True
    bad = _rpc(client, "tools/call", {"name": "word_count", "arguments": {}}).json()
    assert bad["result"]["isError"] is True and "requires text" in bad["result"]["content"][0]["text"]


def test_unknown_method_and_batch(client):
    assert _rpc(client, "resources/list").json()["error"]["code"] == -32601
    batch = client.post("/mcp-server", headers={"Authorization": f"Bearer {TOKEN}"}, json=[
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]).json()
    assert batch == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


def test_publisher_uses_the_2x_connector_api(monkeypatch):
    """mcp_publisher registers a remote MCP server with SDK 2.x's request shape."""
    import asyncio
    from types import SimpleNamespace

    import mistralai.client

    from app.services import mcp_publisher

    seen = {}

    class FakeConnectors:
        def list(self, page_size=100):
            return SimpleNamespace(items=[])

        def create(self, *, request):
            seen["request"] = request
            return SimpleNamespace(id="conn_1")

        def activate_for_consumer(self, *, connector_id, consumer_scope):
            seen["activated"] = (connector_id, consumer_scope)

    class FakeMistral:
        def __init__(self, api_key, server_url=None):
            self.beta = SimpleNamespace(connectors=FakeConnectors())

    monkeypatch.setattr(mistralai.client, "Mistral", FakeMistral)
    connector_id = asyncio.run(mcp_publisher.ensure_connector_registered("https://mcp.example", "srv"))
    assert connector_id == "conn_1"
    assert seen["request"]["protocol"] == "mcp" and seen["request"]["server"] == "https://mcp.example"
    assert seen["activated"] == ("conn_1", "organization")
