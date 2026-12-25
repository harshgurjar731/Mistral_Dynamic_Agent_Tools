"""Mistral 2.0 — providers, design-only agents, serving and local chats.

Offline: every Mistral call is a fake; the database is a temporary SQLite file.
"""

import asyncio
import json
import os
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agents_runtime import definitions, providers, serving
from app.agents_runtime.base import BETA_API, SDK
from app.config import settings
from app.services import local_conversations as lc


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'serving.db'}")
    for model in (definitions.AgentDefinitionRecord, lc.LocalConversation, lc.LocalConversationEntry):
        model.__table__.create(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setattr(definitions, "SessionLocal", session)
    monkeypatch.setattr(lc, "SessionLocal", session)
    monkeypatch.setattr(lc, "_tables_ready", True)
    from app.services.workflow_engine import agent_call

    agent_call.forget()
    return session


def _vault(monkeypatch, keys: dict):
    from app.vault import store as vault

    def status(names, consumer=None):
        return {n: {"usable": n in keys, "reason": "ok" if n in keys else "missing"} for n in names}

    def resolve(names, *, consumer, **k):
        return SimpleNamespace(values={n: keys[n] for n in names if n in keys},
                               problems={n: "missing" for n in names if n not in keys})

    monkeypatch.setattr(vault, "status", status)
    monkeypatch.setattr(vault, "resolve", resolve)


KWARGS = {"model": "mistral-medium-latest", "name": "Invoice checker", "description": "Checks invoices",
          "instructions": "Check the invoice.",
          "tools": [{"type": "function", "function": {"name": "apply_gst", "description": "Add GST",
                     "parameters": {"type": "object", "properties": {"subtotal": {"type": "number"}}}}}],
          "completion_args": {"temperature": 0.2}}


class FakeAgents:
    def __init__(self):
        self.created, self.deleted = [], []

    def create(self, **kw):
        self.created.append(kw)
        return SimpleNamespace(id=f"ag_{len(self.created)}", name=kw["name"], version=1)

    def delete(self, agent_id):
        self.deleted.append(agent_id)


def _client(conversations=None, chat=None):
    agents = FakeAgents()
    return SimpleNamespace(beta=SimpleNamespace(agents=agents, conversations=conversations),
                           chat=chat), agents


# ── Providers ───────────────────────────────────────────────────────────────


def test_model_names_carry_their_provider():
    assert providers.split_model("openai:gpt-5") == ("openai", "gpt-5")
    assert providers.split_model("anthropic:claude-sonnet-4-5") == ("anthropic", "claude-sonnet-4-5")
    assert providers.split_model("mistral-medium-latest") == ("mistral", "mistral-medium-latest")
    assert providers.split_model("weird:thing") == ("mistral", "weird:thing")
    assert providers.join_model("openai", "gpt-5") == "openai:gpt-5"
    assert providers.join_model("mistral", "m") == "m"


def test_only_providers_with_a_vault_key_are_offered(monkeypatch):
    from app.config import resolve_agent_model, selectable_models_block

    _vault(monkeypatch, {"OPENAI_API_KEY": "sk-test"})
    monkeypatch.setattr(settings, "AGENT_MODEL_CHOICES",
                        "mistral-medium-latest,openai:gpt-5,anthropic:claude-x")
    assert providers.usable_choices(settings.agent_model_choices) == ["mistral-medium-latest", "openai:gpt-5"]
    assert resolve_agent_model("openai:gpt-5") == "openai:gpt-5"
    assert resolve_agent_model("anthropic:claude-x") == settings.DEFAULT_AGENT_MODEL
    block = selectable_models_block()
    assert "openai:gpt-5" in block and "anthropic" not in block.split("prefix")[1].split("\n", 1)[1]


def test_completion_configs_use_a_per_workspace_key_variable(monkeypatch):
    pytest.importorskip("mistralai.agents")
    _vault(monkeypatch, {"OPENAI_API_KEY": "sk-openai", "ANTHROPIC_API_KEY": "sk-ant"})
    openai = providers.completion_config("openai", "gpt-5", 0.3)
    assert type(openai).__name__ == "OpenAICompletionConfig" and openai.temperature == 0.3
    assert openai.api_key_env_var.startswith("APP_WORKSPACE_OPENAI_KEY_")
    assert os.environ[openai.api_key_env_var] == "sk-openai"
    anthropic = providers.completion_config("anthropic", "claude-x", 0.3)
    assert type(anthropic).__name__ == "AnthropicCompletionConfig"
    assert os.environ[anthropic.api_key_env_var] == "sk-ant"
    assert openai.api_key_env_var.startswith(providers.SECRET_ENV_PREFIXES)


def test_a_missing_provider_key_is_reported(monkeypatch):
    from app.agents_runtime.base import RuntimeUnavailable

    _vault(monkeypatch, {})
    with pytest.raises(RuntimeUnavailable, match="OPENAI_API_KEY"):
        providers.key_env_var("openai")


def test_sdk_runtime_falls_back_to_another_provider_before_any_tool(monkeypatch):
    from app.agents_runtime.base import RunOutcome, RuntimeAgent
    from app.agents_runtime.sdk import SdkRuntime

    _vault(monkeypatch, {"ANTHROPIC_API_KEY": "k"})
    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "anthropic:claude-x")
    seen = []

    async def run_once(self, agent, content, **kw):
        seen.append((agent.provider, agent.model))
        if agent.provider == "mistral":
            raise RuntimeError("model down")
        return RunOutcome(text="ok", runtime=SDK, trace={})

    monkeypatch.setattr(SdkRuntime, "_run_once", run_once)
    agent = RuntimeAgent(name="a", model="mistral-medium-latest")
    outcome = asyncio.run(SdkRuntime().run(agent, "hi", step_id="s", execute_tool=None))
    assert seen == [("mistral", "mistral-medium-latest"), ("anthropic", "claude-x")]
    assert outcome.trace["fallback"] is True


def test_sdk_runtime_does_not_fall_back_after_a_tool_ran(monkeypatch):
    from app.agents_runtime.base import RuntimeAgent
    from app.agents_runtime.sdk import SdkRuntime

    _vault(monkeypatch, {"ANTHROPIC_API_KEY": "k"})
    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "anthropic:claude-x")

    async def run_once(self, agent, content, *, execute_tool, **kw):
        await execute_tool("apply_gst", {})
        raise RuntimeError("failed after the tool")

    async def tool(name, args):
        return "done"

    monkeypatch.setattr(SdkRuntime, "_run_once", run_once)
    with pytest.raises(RuntimeError, match="after the tool"):
        asyncio.run(SdkRuntime().run(RuntimeAgent(name="a", model="m"), "hi", step_id="s",
                                     execute_tool=tool))


# ── Design-only agents and serving ──────────────────────────────────────────


def test_planners_design_agents_without_creating_them_on_mistral(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SERVE_ON_CREATE", False)
    client, agents = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    assert made.id.startswith("local_") and not made.served and agents.created == []
    row = definitions.get(made.id)
    assert row["serve_mode"] == "" and row["runtime"] == BETA_API and row["local_first"]
    assert row["spec"]["tools"][0]["function"]["name"] == "apply_gst"
    assert serving.target(made.id) is None and serving.runs_locally(made.id)
    prof = serving.profile(made.id)
    assert prof["model"] == "mistral-medium-latest" and prof["portable"] and prof["local"]


def test_serve_on_create_and_explicit_serve_still_create_on_mistral(db, monkeypatch):
    monkeypatch.setattr(settings, "AGENT_SERVE_ON_CREATE", True)
    client, agents = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    assert made.served and made.id == "ag_1" and serving.target("ag_1") == "ag_1"
    assert definitions.get("ag_1")["serve_mode"] == "mistral"
    monkeypatch.setattr(settings, "AGENT_SERVE_ON_CREATE", False)
    assert asyncio.run(serving.create(client, dict(KWARGS), serve=True)).served


def test_another_providers_agent_is_designed_on_the_sdk_runtime(db):
    client, agents = _client()
    made = asyncio.run(serving.create(client, {**KWARGS, "model": "openai:gpt-5"}, serve=True))
    row = definitions.get(made.id)
    assert not made.served and agents.created == []
    assert (row["provider"], row["model"], row["runtime"]) == ("openai", "gpt-5", SDK)
    with pytest.raises(serving.ServingError, match="Mistral hosts Mistral models only"):
        asyncio.run(serving.serve(client, made.id, "mistral"))


def test_serve_then_unserve_keeps_one_id_and_remembers_the_old_mistral_id(db):
    client, agents = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    served = asyncio.run(serving.serve(client, made.id))
    assert served["serve_mode"] == "mistral" and served["mistral_id"] == "ag_1"
    assert agents.created[0]["metadata"]["local_id"] == made.id
    assert serving.target(made.id) == "ag_1" and served["agent_id"] == made.id
    again = asyncio.run(serving.serve(client, made.id))
    assert len(agents.created) == 1 and again["serve_mode"] == "mistral"  # no-op

    back = asyncio.run(serving.unserve(client, made.id))
    assert agents.deleted == ["ag_1"] and back["serve_mode"] == "" and back["aliases"] == ["ag_1"]
    assert definitions.get("ag_1")["agent_id"] == made.id   # the old id still finds it
    assert serving.target("ag_1") is None and serving.target(made.id) is None


def test_backend_serving_checks_the_sdk_can_run_it(db, monkeypatch):
    from app.agents_runtime import sdk_serving

    client, _ = _client()
    made = asyncio.run(serving.create(client, {**KWARGS, "model": "openai:gpt-5"}))
    monkeypatch.setattr("app.agents_runtime.sdk.sdk_installed", lambda: True)
    _vault(monkeypatch, {})
    with pytest.raises(serving.ServingError, match="OPENAI_API_KEY"):
        asyncio.run(serving.serve(client, made.id))
    _vault(monkeypatch, {"OPENAI_API_KEY": "k"})
    assert asyncio.run(serving.serve(client, made.id))["serve_mode"] == "backend"
    row = definitions.get(made.id)
    with_builtin = {**row, "spec": {**row["spec"], "tools": [{"type": "web_search"}]}}
    with pytest.raises(serving.ServingError, match="built-in tools"):
        sdk_serving._check_runnable(with_builtin)


def test_an_agent_made_on_mistral_before_definitions_is_served_there():
    assert serving.target("ag_legacy") == "ag_legacy"
    status = serving.status("ag_legacy")
    assert status["served"] and status["serve_mode"] == "mistral"


# ── /v1/agents/{id} for unserved agents ─────────────────────────────────────


def _transport_with_mistral(seen: list):
    from app.agents_runtime.local_agents_http import LocalAgentsTransport

    def mistral(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1], "name": "x"})

    return LocalAgentsTransport(httpx.MockTransport(mistral))


def test_unserved_agents_are_read_edited_and_deleted_locally(db):
    client, _ = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    seen = []
    http = httpx.Client(base_url="https://api.mistral.ai", transport=_transport_with_mistral(seen))
    body = http.get(f"/v1/agents/{made.id}").json()
    assert body["id"] == made.id and body["instructions"] == "Check the invoice." and not body["served"]
    import mistralai.client.models as models

    assert models.Agent.model_validate(body).id == made.id   # the SDK accepts the shape

    edited = http.patch(f"/v1/agents/{made.id}", json={"instructions": "New.", "name": "Renamed",
                                                       "model": "mistral-small-latest"}).json()
    assert edited["instructions"] == "New." and edited["name"] == "Renamed" and edited["version"] == 1
    assert definitions.get(made.id)["model"] == "mistral-small-latest"
    assert http.delete(f"/v1/agents/{made.id}").status_code == 204
    assert definitions.get(made.id) is None and seen == []
    assert http.get("/v1/agents/ag_other").json()["id"] == "ag_other" and seen == [("GET", "/v1/agents/ag_other")]


def test_a_served_local_agent_is_reached_by_its_local_id(db):
    client, _ = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    asyncio.run(serving.serve(client, made.id))
    seen = []
    http = httpx.Client(base_url="https://api.mistral.ai", transport=_transport_with_mistral(seen))
    body = http.get(f"/v1/agents/{made.id}").json()
    assert seen == [("GET", "/v1/agents/ag_1")] and body["id"] == made.id


@pytest.mark.parametrize("made_on_mistral", [False, True])
@pytest.mark.parametrize("use_async", [False, True])
def test_edits_of_a_served_agent_survive_unserving_it(db, made_on_mistral, use_async):
    """The edit goes to Mistral; the stored definition, which runs once unserved, follows it."""
    from app.agents_runtime.local_agents_http import AsyncLocalAgentsTransport, LocalAgentsTransport

    client, _ = _client()
    if made_on_mistral:
        ref = definitions.record("ag_1", "Invoice checker", model="mistral-large-latest", spec={
            "instructions": "Old", "guardrails": [{"block_on_error": True}]})["agent_id"]
        assert ref == "ag_1"
    else:
        ref = asyncio.run(serving.create(client, dict(KWARGS), origin="planner")).id
        asyncio.run(serving.serve(client, ref))

    def mistral(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/agents/ag_1"
        # Mistral answers with the whole agent; a cleared field comes back null.
        return httpx.Response(200, json={"id": "ag_1", "name": "Invoice checker", "version": 2,
                                         "guardrails": None, **body})

    edit = {"model": "mistral-small-latest", "instructions": "New"}
    if use_async:
        async def run():
            transport = AsyncLocalAgentsTransport()
            transport._transport = lambda: httpx.MockTransport(mistral)
            async with httpx.AsyncClient(transport=transport, base_url="https://api.mistral.ai") as http:
                return await http.patch(f"/v1/agents/{ref}", json=edit)
        answer = asyncio.run(run())
    else:
        with httpx.Client(transport=LocalAgentsTransport(httpx.MockTransport(mistral)),
                          base_url="https://api.mistral.ai") as http:
            answer = http.patch(f"/v1/agents/{ref}", json=edit)
    assert answer.json()["model"] == "mistral-small-latest" and answer.json()["id"] == ref

    row = asyncio.run(serving.unserve(client, ref))
    assert not row["served"]
    assert (row["model"], row["spec"]["instructions"], row["version"]) == ("mistral-small-latest", "New", 2)
    assert not row["spec"].get("guardrails")


def test_the_listing_merges_designed_agents(db):
    from app.services import agent_listing

    client, _ = _client()
    local = asyncio.run(serving.create(client, dict(KWARGS)))
    served = asyncio.run(serving.create(client, {**KWARGS, "name": "Other"}))
    asyncio.run(serving.serve(client, served.id))
    merged = agent_listing.with_local([{"id": "ag_1", "name": "Other"}, {"id": "ag_legacy", "name": "Old"}])
    by_id = {a["id"]: a for a in merged}
    assert by_id[served.id]["mistral_id"] == "ag_1" and by_id[served.id]["served"]
    assert by_id["ag_legacy"]["served"] and not by_id[local.id]["served"]


# ── Running unserved agents in workflow steps ──────────────────────────────


def test_an_unserved_agent_step_runs_its_stored_definition(db, monkeypatch):
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(settings, "AGENT_FALLBACK_MODEL", "off")
    sent = []

    class Chat:
        def complete(self, **kw):
            sent.append(kw)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="done"))])

    client, agents = _client(chat=Chat())
    client.agents = SimpleNamespace(complete=lambda **kw: pytest.fail("agents.complete called"))
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    trace = {}
    asyncio.run(agent_call.complete(client, made.id, [{"role": "user", "content": "hi"}], "s1", trace=trace))
    assert sent[0]["model"] == "mistral-medium-latest" and sent[0]["temperature"] == 0.2
    assert sent[0]["messages"][0] == {"role": "system", "content": "Check the invoice."}
    assert trace["served"] is False


def test_an_unserved_agent_with_builtin_tools_takes_the_conversation_path(db):
    from app.services.workflow_engine import agent_call
    from app.services.workflow_engine.step_runners import needs_conversations

    client, _ = _client()
    made = asyncio.run(serving.create(client, {**KWARGS, "tools": [{"type": "web_search"}]}))
    with pytest.raises(agent_call.LocalAgentNeedsConversations) as caught:
        asyncio.run(agent_call.complete(client, made.id, [{"role": "user", "content": "hi"}], "s1"))
    assert needs_conversations(caught.value)


# ── Local conversations ─────────────────────────────────────────────────────


class FakeConversations:
    """Mistral's beta.conversations: records calls, answers from a script."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = list(replies or [])
        self.history = {}

    def _answer(self):
        if self.replies:
            return self.replies.pop(0)
        return [SimpleNamespace(type="message.output", role="assistant", content="answer", id="m1")]

    def start(self, **kw):
        self.calls.append(("start", kw))
        return SimpleNamespace(conversation_id=f"conv_{len(self.calls)}", outputs=self._answer())

    def append(self, **kw):
        self.calls.append(("append", kw))
        return SimpleNamespace(conversation_id=kw["conversation_id"], outputs=self._answer())

    def get(self, conversation_id):
        return SimpleNamespace(agent_id=self.history.get(conversation_id, {}).get("agent"))

    def get_history(self, conversation_id):
        return SimpleNamespace(entries=self.history[conversation_id]["entries"])

    def start_stream(self, **kw):
        self.calls.append(("start_stream", kw))
        return iter([
            SimpleNamespace(event="conversation.response.started",
                            data=SimpleNamespace(type="conversation.response.started", conversation_id="conv_tmp")),
            SimpleNamespace(event="message.output.delta",
                            data=SimpleNamespace(type="message.output.delta", content="Hel", id="o1")),
            SimpleNamespace(event="message.output.delta",
                            data=SimpleNamespace(type="message.output.delta", content="lo", id="o1")),
        ])


def _agent(db, monkeypatch, **extra):
    monkeypatch.setattr(settings, "AGENT_SERVE_ON_CREATE", False)
    client, _ = _client()
    return asyncio.run(serving.create(client, {**KWARGS, **extra}))


def test_a_local_chat_is_stored_here_and_replayed_each_turn(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    real = FakeConversations()
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=None))
    first = client.beta.conversations.start(agent_id=agent.id, inputs=[{"role": "user", "content": "Hi"}])
    assert lc.is_local(first.conversation_id)
    kind, kw = real.calls[0]
    assert kind == "start" and kw["store"] is False and kw["model"] == "mistral-medium-latest"
    assert kw["instructions"] == "Check the invoice." and kw["tools"][0]["type"] == "function"
    assert "agent_id" not in kw

    client.beta.conversations.append(conversation_id=first.conversation_id, inputs="And then?")
    replayed = real.calls[1][1]["inputs"]
    assert [e["type"] for e in replayed] == ["message.input", "message.output", "message.input"]
    assert all("id" not in e for e in replayed)
    assert [e["content"] for e in lc.entries(first.conversation_id)] == ["Hi", "answer", "And then?", "answer"]


def test_a_local_chat_runs_function_tool_rounds(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    call = SimpleNamespace(type="function.call", tool_call_id="t1", name="apply_gst",
                           arguments='{"subtotal": 1}', id="fc1")
    real = FakeConversations(replies=[[call]])
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=None))
    first = client.beta.conversations.start(agent_id=agent.id, inputs="Add GST")
    assert first.outputs[0].type == "function.call"
    client.beta.conversations.append(conversation_id=first.conversation_id, inputs=[
        {"type": "function.result", "tool_call_id": "t1", "name": "apply_gst", "result": "1.18"}])
    replayed = real.calls[1][1]["inputs"]
    assert [e["type"] for e in replayed] == ["message.input", "function.call", "function.result"]
    assert replayed[2] == {"type": "function.result", "tool_call_id": "t1", "result": "1.18"}


def test_a_long_local_chat_is_summarised(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    monkeypatch.setattr(settings, "LOCAL_CHAT_MAX_ENTRIES", 6)
    summaries = []

    class Chat:
        def complete(self, **kw):
            summaries.append(kw)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="SUMMARY"))])

    real = FakeConversations()
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=Chat()))
    conv = client.beta.conversations.start(agent_id=agent.id, inputs="turn 0").conversation_id
    for i in range(1, 5):
        client.beta.conversations.append(conversation_id=conv, inputs=f"turn {i}")
    assert summaries, "older turns were not summarised"
    last = real.calls[-1][1]
    assert "SUMMARY" in last["instructions"] and len(last["inputs"]) <= 6
    assert last["inputs"][0]["type"] == "message.input"
    assert lc.get(conv)["summarised_upto"] > 0


def test_serving_mid_chat_carries_the_history_to_mistral_and_back(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    real = FakeConversations()
    fake_client, agents = _client(conversations=real)
    client = lc.wrap(fake_client)
    conv = client.beta.conversations.start(agent_id=agent.id, inputs="Hi").conversation_id

    asyncio.run(serving.serve(fake_client, agent.id))                       # now on Mistral as ag_1
    client.beta.conversations.append(conversation_id=conv, inputs="Still there?")
    kind, kw = real.calls[-1]
    assert kind == "start" and kw["agent_id"] == "ag_1"
    assert [e["content"] for e in kw["inputs"]] == ["Hi", "answer", "Still there?"]
    remote = lc.get(conv)["remote_conversation_id"]
    client.beta.conversations.append(conversation_id=conv, inputs="Third")
    assert real.calls[-1][0] == "append" and real.calls[-1][1]["conversation_id"] == remote

    real.history[remote] = {"agent": "ag_1", "entries": [
        SimpleNamespace(type="message.input", role="user", content="Hi", id="e1"),
        SimpleNamespace(type="message.output", role="assistant", content="answer", id="e2"),
        SimpleNamespace(type="message.input", role="user", content="Third", id="e3"),
        SimpleNamespace(type="message.output", role="assistant", content="on mistral", id="e4")]}
    asyncio.run(serving.unserve(fake_client, agent.id))                     # back to local
    client.beta.conversations.append(conversation_id=conv, inputs="Back home")
    kind, kw = real.calls[-1]
    assert kind == "start" and kw["store"] is False and "agent_id" not in kw
    assert [e["content"] for e in kw["inputs"]] == ["Hi", "answer", "Third", "on mistral", "Back home"]


def test_a_mistral_chat_whose_agent_was_unserved_continues_locally(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    real = FakeConversations()
    fake_client, _ = _client(conversations=real)
    asyncio.run(serving.serve(fake_client, agent.id))
    real.history["conv_old"] = {"agent": "ag_1", "entries": [
        SimpleNamespace(type="message.input", role="user", content="Hello", id="x"),
        SimpleNamespace(type="message.output", role="assistant", content="Hi!", id="y")]}
    client = lc.wrap(fake_client)
    client.beta.conversations.append(conversation_id="conv_old", inputs="More")
    assert real.calls[-1][0] == "append"                                    # served: Mistral's
    asyncio.run(serving.unserve(fake_client, agent.id))
    client.beta.conversations.append(conversation_id="conv_old", inputs="More")
    kind, kw = real.calls[-1]
    assert kind == "start" and [e["content"] for e in kw["inputs"]] == ["Hello", "Hi!", "More"]
    assert lc.find_by_remote("conv_old")["agent_id"] == agent.id


def test_a_local_chat_streams_under_its_own_id(db, monkeypatch):
    agent = _agent(db, monkeypatch)
    real = FakeConversations()
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=None))
    events = list(client.beta.conversations.start_stream(agent_id=agent.id, inputs="Hi"))
    started = events[0].data
    assert started.type == "conversation.response.started" and lc.is_local(started.conversation_id)
    assert [e.data.content for e in events[1:]] == ["Hel", "lo"]
    assert lc.entries(started.conversation_id)[-1]["content"] == "Hello"


def test_served_agents_and_their_chats_go_to_mistral_unchanged(db, monkeypatch):
    real = FakeConversations()
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=None))
    client.beta.conversations.start(agent_id="ag_legacy", inputs="Hi")
    client.beta.conversations.append(conversation_id="conv_x", inputs="Hi")
    assert [c[0] for c in real.calls] == ["start", "append"]
    assert real.calls[0][1]["agent_id"] == "ag_legacy"


def test_async_twins_are_routed_through_the_wrapper(db, monkeypatch):
    from app.services import mistral_async

    agent = _agent(db, monkeypatch)
    real = FakeConversations()
    client = lc.wrap(SimpleNamespace(beta=SimpleNamespace(conversations=real), chat=None))
    reply = asyncio.run(mistral_async.call(client.beta.conversations.start, agent_id=agent.id, inputs="Hi"))
    assert lc.is_local(reply.conversation_id) and real.calls[0][1]["store"] is False


# ── SDK serving ─────────────────────────────────────────────────────────────


def test_the_generated_serve_project_compiles_with_module_level_tools(db):
    from app.agents_runtime import sdk_serving

    client, _ = _client()
    made = asyncio.run(serving.create(client, dict(KWARGS)))
    row = definitions.get(made.id)
    source = sdk_serving.project_source(row)
    compile(source, "main.py", "exec")
    assert "async def run_apply_gst(args" in source and "tools=[tool_apply_gst]" in source
    assert f"AGENT_ID = {made.id!r}" in source
    assert sdk_serving.served_name(row).startswith("Invoice-checker-")


# ── Typed steps on the SDK (task 4.9) ──────────────────────────────────────


def test_a_typed_sdk_step_asks_for_the_structure_instead_of_prompting_for_it(monkeypatch):
    from app.agents_runtime import registry
    from app.agents_runtime.base import RunOutcome
    from app.services.workflow_engine import agent_call, step_runners

    seen = {}

    class FakeSdk:
        name = SDK

        def available(self):
            return True

        async def run(self, agent, content, *, output_type=None, **kw):
            seen["content"], seen["type"] = content, output_type
            return RunOutcome(text="raw", runtime=SDK, output=output_type(total=5))

    monkeypatch.setattr(registry, "requested", lambda agent_id, config: (SDK, "step", None))
    monkeypatch.setattr(registry, "choose", lambda agent, config, **kw: registry.Choice(SDK, "mistral", "step"))
    monkeypatch.setattr(agent_call, "profile", lambda agent_id, version=None: {
        "model": "m", "instructions": "", "tools": [], "portable": True})
    registry.set_runtime_instance(SDK, FakeSdk())
    try:
        step = SimpleNamespace(id="s1")
        config = {"output_schema": {"type": "object", "properties": {"total": {"type": "number"}}}}
        outcome = asyncio.run(step_runners._run_on_sdk_runtime(
            step, config, "ag", "Do it.SCHEMA", [{"role": "user", "content": "x"}], None, 3, "SCHEMA"))
    finally:
        registry.set_runtime_instance(SDK, None)
    assert seen["content"] == "Do it." and seen["type"] is not None
    assert json.loads(outcome.text) == {"total": 5.0}


# ── Publishing a workflow with unserved agents ─────────────────────────────


def _workflow(*refs):
    from app.services.workflow_engine.models import StepType

    return SimpleNamespace(name="wf", published_hash="h", steps=[SimpleNamespace(id=f"s{i}", type=StepType.AGENT,
                                                             config={"agent_id": ref})
                                             for i, ref in enumerate(refs)])


def test_publish_lists_the_unserved_agents_of_a_workflow(db, monkeypatch):
    from app.routes import workflows as routes

    local = _agent(db, monkeypatch)
    client, _ = _client()
    served = asyncio.run(serving.create(client, {**KWARGS, "name": "Served one"}))
    asyncio.run(serving.serve(client, served.id))
    found = routes.unserved_agents(_workflow(local.id, served.id, "ag_legacy", "Invoice checker"))
    assert [a["agent_id"] for a in found] == [local.id]
    assert found[0]["steps"] == ["s0", "s3"] and found[0]["can_serve_on_mistral"]


def test_publish_asks_then_serves_or_keeps_agents_local(db, monkeypatch):
    from fastapi import HTTPException

    from app.routes import workflows as routes

    local = _agent(db, monkeypatch)
    workflow = _workflow(local.id)
    monkeypatch.setattr(routes, "get_workflow", lambda name: workflow)

    async def valid(wf, record=False):
        return SimpleNamespace(valid=True, issues=[])

    async def register(name):
        return {"server_action": "registered"}

    monkeypatch.setattr(routes, "_validate_with_rules", valid)
    monkeypatch.setattr(routes, "register_workflow_on_mistral", register)
    with pytest.raises(HTTPException) as asked:
        asyncio.run(routes.publish_workflow("wf"))
    assert asked.value.status_code == 409 and asked.value.detail["code"] == "unserved_agents"
    assert asked.value.detail["agents"][0]["agent_id"] == local.id

    kept = asyncio.run(routes.publish_workflow("wf", routes.PublishRequest(unserved_agents="local")))
    assert kept["agents_local"] == [local.id] and not definitions.get(local.id)["served"]

    client, agents = _client()
    monkeypatch.setattr(routes, "get_mistral_client", lambda: client)
    done = asyncio.run(routes.publish_workflow("wf", routes.PublishRequest(unserved_agents="serve")))
    assert done["agents_served"] == [{"agent_id": local.id, "serve_mode": "mistral"}]
    assert agents.created and definitions.get(local.id)["serve_mode"] == "mistral"
