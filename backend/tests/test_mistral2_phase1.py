"""Mistral 2.0 upgrade, phase 1: deprecated calls removed, behaviour kept."""

import asyncio
from types import SimpleNamespace

import pytest

from app.config import settings


# ── 1.2 Connector call path ────────────────────────────────────────────────


def _outputs(tool_name="search_issues", text="3 issues"):
    return [
        {"type": "tool.execution", "name": tool_name, "arguments": '{"q": "x"}', "info": {"ok": True}},
        {"type": "message.output", "content": [{"type": "text", "text": text}]},
    ]


def test_conversation_result_has_the_direct_call_shape():
    from app.services import connector_service

    result = connector_service.conversation_tool_result(_outputs(), "search_issues")
    assert result["via"] == "conversation"
    assert connector_service.flatten_tool_result(result) == "3 issues"
    assert result["tool_execution"]["name"] == "search_issues"


def test_a_conversation_that_never_ran_the_tool_is_an_error():
    from app.exceptions import MistralAPIError
    from app.services import connector_service

    made_up = [{"type": "message.output", "content": "I think there are 3 issues"}]
    with pytest.raises(MistralAPIError):
        connector_service.conversation_tool_result(made_up, "search_issues")


def test_call_mode_picks_the_path(monkeypatch):
    from app.services import connector_service

    calls = []

    async def fake_request(method, path, action, **kwargs):
        calls.append((method, path, kwargs))
        if path == "/v1/conversations":
            return {"outputs": _outputs()}
        return {"content": [{"type": "text", "text": "direct"}]}

    monkeypatch.setattr(connector_service, "_request", fake_request)

    monkeypatch.setattr(settings, "CONNECTOR_CALL_MODE", "direct")
    asyncio.run(connector_service.call_connector_tool("conn_1", "search_issues", {"q": "x"}))
    assert calls[-1][1] == "/v1/connectors/conn_1/tools/search_issues/call"

    monkeypatch.setattr(settings, "CONNECTOR_CALL_MODE", "conversation")
    asyncio.run(connector_service.call_connector_tool("conn_1", "search_issues", {"q": "x"}))
    method, path, kwargs = calls[-1]
    assert path == "/v1/conversations"
    body = kwargs["json"]
    assert body["store"] is False
    assert body["tools"] == [{"type": "connector", "connector_id": "conn_1",
                              "tool_configuration": {"include": ["search_issues"]}}]
    assert '"q": "x"' in body["inputs"]

    # A named credentials set cannot be chosen in a conversation: stays direct.
    asyncio.run(connector_service.call_connector_tool("conn_1", "search_issues", {}, credentials_name="team"))
    assert calls[-1][1].endswith("/call")
    assert calls[-1][2]["params"] == {"credentials_name": "team"}


# ── 1.3 No per-request connector credentials ───────────────────────────────


def test_agent_connector_tools_never_carry_credentials():
    from app.services.connector_service import build_connector_tool_specs

    specs = build_connector_tool_specs([{
        "connector_id": "conn_1",
        "include": ["a"],
        "authorization": {"type": "bearer", "value": "secret"},
    }])
    assert specs == [{"type": "connector", "connector_id": "conn_1",
                      "tool_configuration": {"include": ["a"]}}]


# ── 1.5 Run statuses ───────────────────────────────────────────────────────


def test_retrying_is_a_known_live_status():
    from app.services.workflow_engine.executions import ACTIVE_STATUSES, normalise_status
    from app.services.workflow_engine.models import WorkflowStatus

    assert WorkflowStatus("RETRYING_AFTER_ERROR") is WorkflowStatus.RETRYING_AFTER_ERROR
    assert "RETRYING_AFTER_ERROR" in ACTIVE_STATUSES
    assert normalise_status("CANCELED") == "CANCELLED"


# ── 1.6 Execute routing ────────────────────────────────────────────────────


def test_execute_sends_only_the_documented_routing_field(monkeypatch):
    from app.routes import workflows as routes

    sent = {}

    class _Pool:
        async def post(self, url, headers=None, json=None, timeout=None):
            sent.update(url=url, body=json)
            return SimpleNamespace(status_code=200, text="{}", json=lambda: {"execution_id": "ex_1"})

    monkeypatch.setattr(routes.http_pool, "mistral_async", lambda: _Pool())
    monkeypatch.setattr(routes, "_trace_dispatch", lambda *a, **k: None)
    asyncio.run(routes.mistral_execute("wf", {"a": 1}, "default-ab12cd34"))
    assert sent["url"].endswith("/v1/workflows/wf/execute")
    assert sent["body"]["deployment_name"] == "default-ab12cd34"
    assert "worker_deployment" not in sent["body"]
    assert "worker_identifier" not in sent["body"]


# ── 1.8 Agent versions ─────────────────────────────────────────────────────

AGENT = "0f5e7c1a-1234-4abc-9def-0123456789ab"


def _definition():
    from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

    return WorkflowDefinition(name="wf", entry_step="draft", steps=[
        WorkflowStep(id="draft", type=StepType.AGENT, config={"agent_id": AGENT}),
        WorkflowStep(id="named", type=StepType.AGENT, config={"agent_id": "Some Name"}),
        WorkflowStep(id="calc", type=StepType.TOOL, config={"tool_name": "x"}),
    ])


def test_publishing_records_each_agents_version(monkeypatch):
    from app.services.workflow_engine import agent_versions

    monkeypatch.setattr(agent_versions, "live_version", lambda agent_id: 7)
    definition = _definition()
    assert agent_versions.pin(definition) == {"draft": 7}
    assert definition.steps[0].config["agent_version"] == 7
    assert "agent_version" not in definition.steps[1].config


def test_runs_are_held_to_the_version_only_when_enabled(monkeypatch):
    from app.services.workflow_engine import agent_versions

    monkeypatch.setattr(settings, "WORKFLOW_PIN_AGENT_VERSIONS", False)
    assert agent_versions.wanted_version({"agent_version": 3}) is None
    monkeypatch.setattr(settings, "WORKFLOW_PIN_AGENT_VERSIONS", True)
    assert agent_versions.wanted_version({"agent_version": 3}) == 3
    assert agent_versions.wanted_version({}) is None


def _profile(version, model="mistral-medium-latest", instructions="v", portable=True):
    return {"version": version, "model": model, "instructions": instructions, "tools": [],
            "guardrails": [], "completion_args": {}, "portable": portable}


def _client(calls):
    def agents_complete(**kw):
        calls.append(("agents.complete", kw))
        return "live answer"

    def chat_complete(**kw):
        calls.append(("chat.complete", kw))
        return "pinned answer"

    return SimpleNamespace(agents=SimpleNamespace(complete=agents_complete),
                           chat=SimpleNamespace(complete=chat_complete))


def test_a_pinned_older_version_runs_its_own_definition(monkeypatch):
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "none")
    monkeypatch.setattr(settings, "AGENT_HEDGE_SECONDS", 0)
    monkeypatch.setattr(agent_call, "profile", lambda agent_id, version=None:
                        _profile(version or 9, instructions=f"instructions v{version or 9}"))
    calls: list = []
    trace: dict = {}
    answer = asyncio.run(agent_call.complete(_client(calls), AGENT, [{"role": "user", "content": "hi"}],
                                             "draft", trace=trace, agent_version=4))
    assert answer == "pinned answer"
    name, kwargs = calls[-1]
    assert name == "chat.complete"
    assert kwargs["messages"][0] == {"role": "system", "content": "instructions v4"}
    assert trace["agent_version"] == 4


def test_a_pin_on_the_live_version_runs_the_agent_as_usual(monkeypatch):
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "none")
    monkeypatch.setattr(settings, "AGENT_HEDGE_SECONDS", 0)
    monkeypatch.setattr(agent_call, "profile", lambda agent_id, version=None: _profile(version or 4))
    calls: list = []
    answer = asyncio.run(agent_call.complete(_client(calls), AGENT, [], "draft", agent_version=4))
    assert answer == "live answer"
    assert calls[-1][0] == "agents.complete"
    assert "agent_version" not in calls[-1][1]


def test_a_pinned_version_with_mistral_only_tools_runs_live(monkeypatch):
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "none")
    monkeypatch.setattr(settings, "AGENT_HEDGE_SECONDS", 0)
    monkeypatch.setattr(agent_call, "profile", lambda agent_id, version=None:
                        _profile(version or 9, portable=version is None))
    calls: list = []
    asyncio.run(agent_call.complete(_client(calls), AGENT, [], "draft", agent_version=4))
    assert calls[-1][0] == "agents.complete"
