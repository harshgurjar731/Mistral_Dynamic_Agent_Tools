"""Models from other providers: connected on the Settings page, called wherever a
Mistral model is. The providers here are fakes at the HTTP layer."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.agents_runtime import providers
from app.app_settings import catalog, model_match
from app.auth.context import use_workspace
from app.model_providers import adapter, kinds, store


class Fake(ThreadingHTTPServer):
    """One local server that answers as whichever provider a test needs."""

    def __init__(self):
        self.requests, self.replies = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": json.loads(raw) if raw else None})
                status, body, *more = outer.replies.pop(0) if len(outer.replies) > 1 else outer.replies[0]
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(status)
                for k, v in (more[0] if more else {}).items():
                    self.send_header(k, v)
                self.send_header("content-type", "text/event-stream" if isinstance(body, str) else "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


@pytest.fixture()
def fake():
    server = Fake()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    store.ModelProvider.__table__.create(engine)
    monkeypatch.setattr(store, "SessionLocal", sessionmaker(bind=engine))
    store.forget()
    adapter._learned.clear()
    yield
    store._snapshot.update(at=0.0, rows=[])


def connect(url, kind="openai_compatible", name="Acme", models=("m-1",), key="sk-secret-1234567", **kw):
    kw.setdefault("all_workspaces", True)
    kw.setdefault("workspace_ids", [])
    return store.create(kind=kind, name=name, base_url=url, key=key, models=[
        m if isinstance(m, dict) else {"id": m} for m in models], **kw)


def client():
    from app.dependencies import build_mistral_client

    return build_mistral_client("mistral-key", "http://127.0.0.1:9")  # nothing listens there


OPENAI_OK = (200, {"id": "x", "created": 1, "model": "m-1", "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                   "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}]})
ANTHROPIC_OK = (200, {"id": "msg_1", "type": "message", "role": "assistant", "stop_reason": "end_turn",
                      "content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 3, "output_tokens": 2}})
TOOLS = [{"type": "function", "function": {"name": "add", "description": "Add", "parameters": {
    "type": "object", "properties": {"a": {"type": "integer"}}}}}]


def sse(*events):
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)


# ── The adapter, through the real SDK client ────────────────────────────────


def test_an_openai_style_provider_answers_the_mistral_sdk(fake):
    connect(fake.url + "/v1")
    fake.replies = [OPENAI_OK]
    out = client().chat.complete(model="acme:m-1", temperature=0.2, max_tokens=50, tools=TOOLS, tool_choice="any",
                                 messages=[{"role": "user", "content": "hello"}])
    assert out.choices[0].message.content == "hi" and out.model == "acme:m-1" and out.usage.total_tokens == 5
    sent = fake.requests[0]
    assert sent["path"] == "/v1/chat/completions" and sent["headers"]["authorization"] == "Bearer sk-secret-1234567"
    assert sent["body"]["model"] == "m-1" and sent["body"]["tool_choice"] == "required"
    assert "mistral-key" not in json.dumps(sent)


def test_the_async_client_reaches_it_too(fake):
    connect(fake.url + "/v1")
    fake.replies = [OPENAI_OK]
    out = asyncio.run(client().chat.complete_async(model="acme:m-1", messages=[{"role": "user", "content": "x"}]))
    assert out.choices[0].message.content == "hi"


def test_tool_calls_and_their_results_travel_both_ways(fake):
    connect(fake.url, kind="anthropic", name="Anthropic", models=["claude-x"])
    fake.replies = [(200, {"id": "m", "stop_reason": "tool_use", "usage": {}, "content": [
        {"type": "text", "text": "Adding."},
        {"type": "tool_use", "id": "toolu_01", "name": "add", "input": {"a": 1}},
        {"type": "tool_use", "id": "toolu_02", "name": "add", "input": {"a": 2}}]}), ANTHROPIC_OK]
    c = client()
    ask = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "add"}]
    message = c.chat.complete(model="anthropic:claude-x", messages=ask, tools=TOOLS).choices[0].message
    calls = message.tool_calls
    assert [json.loads(t.function.arguments) for t in calls] == [{"a": 1}, {"a": 2}]
    # Nine characters: what a Mistral fallback accepts in the same conversation.
    assert all(len(t.id) == 9 and t.id.isalnum() for t in calls)
    c.chat.complete(model="anthropic:claude-x", tools=TOOLS, messages=[
        *ask, message, *({"role": "tool", "tool_call_id": t.id, "name": "add", "content": "3"} for t in calls)])
    sent = fake.requests[1]
    assert sent["path"] == "/v1/messages" and sent["headers"]["x-api-key"] == "sk-secret-1234567"
    assert sent["headers"]["anthropic-version"] == "2023-06-01"
    body = sent["body"]
    assert body["system"] == "Be brief." and body["max_tokens"] > 0 and "temperature" not in body
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    uses = [b["id"] for b in body["messages"][1]["content"] if b["type"] == "tool_use"]
    assert uses == [b["tool_use_id"] for b in body["messages"][2]["content"]] == [t.id for t in calls]


def test_images_and_json_answers_for_anthropic(fake):
    connect(fake.url, kind="anthropic", name="Anthropic", models=["claude-x"])
    fake.replies = [(200, {**ANTHROPIC_OK[1], "content": [{"type": "text", "text": "```json\n{\"a\": 1}\n```"}]})]
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
    out = client().chat.complete(
        model="anthropic:claude-x", temperature=0.1,
        response_format={"type": "json_schema", "json_schema": {"name": "r", "schema": schema}},
        messages=[{"role": "user", "content": [
            {"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}])
    assert json.loads(out.choices[0].message.content) == {"a": 1}
    body = fake.requests[0]["body"]
    assert body["messages"][0]["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False


@pytest.mark.parametrize("kind,events", [
    ("openai_compatible", sse(
        {"choices": [{"index": 0, "delta": {"content": "Hel"}}]}, {"choices": [{"index": 0, "delta": {"content": "lo"}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_abc", "function": {"name": "add", "arguments": "{\"a\""}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}, "[DONE]")),
    ("anthropic", sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "add"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{\"a\": 1}"}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 2}},
        {"type": "message_stop"})),
])
def test_streams_arrive_as_mistral_events(fake, kind, events):
    connect(fake.url, kind=kind, name="Acme")
    fake.replies = [(200, events)]
    chunks = [e.data for e in client().chat.stream(model="acme:m-1", messages=[{"role": "user", "content": "x"}])]
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "Hello"
    last = chunks[-1].choices[0]
    assert last.finish_reason == "tool_calls" and json.loads(last.delta.tool_calls[0].function.arguments) == {"a": 1}
    assert chunks[-1].usage.total_tokens == 5


def test_a_parameter_a_model_refuses_is_left_out_and_remembered(fake):
    connect(fake.url)
    refused = (400, {"error": {"message": "Unsupported parameter: 'temperature' is not supported with this model."}})
    fake.replies = [refused, OPENAI_OK]
    c = client()
    for _ in range(2):
        c.chat.complete(model="acme:m-1", temperature=0.2, messages=[{"role": "user", "content": "x"}])
    assert ["temperature" in r["body"] for r in fake.requests] == [True, False, False]


def test_errors_name_the_provider_and_never_its_key(fake):
    connect(fake.url)
    fake.replies = [(429, {"error": {"message": "Rate limit for sk-secret-1234567"}}, {"retry-after": "7"})]
    from mistralai.client.errors import SDKError

    with pytest.raises(SDKError) as e:
        client().chat.complete(model="acme:m-1", messages=[{"role": "user", "content": "x"}], retries=None)
    assert "429" in str(e.value) and "Acme" in str(e.value) and "sk-secret" not in str(e.value)
    assert e.value.raw_response.headers["retry-after"] == "7"


def test_what_only_mistral_does_is_refused_with_a_reason(fake):
    connect(fake.url)
    with pytest.raises(Exception, match="guardrails run only on Mistral"):
        client().chat.complete(model="acme:m-1", messages=[{"role": "user", "content": "x"}],
                               guardrails=[{"block_on_error": True, "moderation_llm_v1": {}}])
    assert fake.requests == []


def test_a_model_a_workspace_cannot_use_is_refused_here(fake):
    connect(fake.url, all_workspaces=False, workspace_ids=["ws-a"])
    fake.replies = [OPENAI_OK]
    ask = dict(model="acme:m-1", messages=[{"role": "user", "content": "x"}])
    with use_workspace("ws-b"), pytest.raises(Exception, match="Acme is not available to this workspace"):
        client().chat.complete(**ask)
    with use_workspace("ws-a"):
        assert client().chat.complete(**ask).choices[0].message.content == "hi"
        with pytest.raises(Exception, match="has not been added"):
            client().chat.complete(**{**ask, "model": "acme:other"})
    assert len(fake.requests) == 1


def test_both_services_use_the_same_adapter():
    root = Path(__file__).resolve().parents[2]
    assert (root / "backend/app/model_providers/adapter.py").read_text("utf-8") == \
        (root / "tool-service/app/llm/provider_adapter.py").read_text("utf-8")


# ── Reading a provider's models ─────────────────────────────────────────────


def test_model_details_are_read_from_each_kind_of_list(fake):
    fake.replies = [(200, {"has_more": False, "data": [{
        "id": "claude-x", "display_name": "Claude X", "max_input_tokens": 1000000, "max_tokens": 64000,
        "capabilities": {"image_input": {"supported": True}, "thinking": {"supported": True}}}]})]
    (claude,) = asyncio.run(kinds.list_models("anthropic", fake.url, "k"))
    assert claude["name"] == "Claude X" and claude["max_context_length"] == 1000000 and claude["source"] == "provider"
    assert claude["capabilities"]["vision"] and claude["capabilities"]["reasoning"]

    fake.replies = [(200, {"data": [{"id": "gpt-5"}, {"id": "text-embedding-3-large"}, {"id": "whisper-1"}]})]
    (gpt,) = asyncio.run(kinds.list_models("openai", fake.url + "/v1", "k"))
    assert gpt["id"] == "gpt-5" and gpt["source"] == "assumed" and gpt["max_context_length"] is None

    fake.replies = [(200, {"models": [
        {"name": "models/gemini-x", "displayName": "Gemini X", "inputTokenLimit": 1048576, "thinking": True,
         "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed-x", "supportedGenerationMethods": ["embedContent"]}]})]
    (gemini,) = asyncio.run(kinds.list_models("google", fake.url + "/v1beta/openai", "g-key"))
    assert gemini["id"] == "gemini-x" and gemini["max_context_length"] == 1048576
    assert fake.requests[-1]["path"].startswith("/v1beta/models") and "g-key" not in fake.requests[-1]["path"]

    fake.replies = [(200, {"data": [{
        "id": "meta/llama", "name": "Llama", "context_length": 131072, "supported_parameters": ["tools"],
        "architecture": {"input_modalities": ["text", "image"]}, "top_provider": {"max_completion_tokens": 8192}}]})]
    (llama,) = asyncio.run(kinds.list_models("openai_compatible", fake.url + "/api/v1", ""))
    assert llama["max_output"] == 8192 and llama["capabilities"]["vision"] and not llama["capabilities"]["reasoning"]


def test_a_refused_key_is_explained(fake):
    fake.replies = [(401, {"error": "no"})]
    with pytest.raises(kinds.ProviderError, match="refused this key"):
        asyncio.run(kinds.list_models("openai", fake.url, "bad"))


@pytest.mark.parametrize("url", ["http://example.com/v1", "ftp://x", "https://u:p@host/v1", "https://h/v1?k=1",
                                 "http://169.254.169.254/latest"])
def test_unsafe_addresses_are_refused(url):
    with pytest.raises(kinds.ProviderError):
        kinds.normalise_base_url("openai_compatible", url)


# ── Connections ─────────────────────────────────────────────────────────────


def test_a_stored_key_is_encrypted_and_never_goes_to_another_address(fake):
    row = connect(fake.url)
    assert "sk-secret" not in json.dumps(row) and store.key_of(row) == "sk-secret-1234567"
    with pytest.raises(kinds.ProviderError, match="Enter the API key again"):
        store.update(row["id"], base_url="https://elsewhere.example/v1")
    new = store.update(row["id"], base_url="https://elsewhere.example/v1", key="sk-other-7654321")
    assert store.key_of(new) == "sk-other-7654321" and new["slug"] == row["slug"]


def test_prefixes_are_unique_and_do_not_pose_as_another_provider(fake):
    assert connect(fake.url, name="OpenAI")["slug"] == "openai-models"
    assert connect("", kind="openai", name="OpenAI")["slug"] == "openai"
    assert connect("", kind="openai", name="OpenAI")["slug"] == "openai-2"
    assert connect(fake.url, name="Mistral")["slug"] == "mistral-models"


def test_a_deleted_workspace_and_a_new_master_key_reach_connections(fake):
    row = connect(fake.url, all_workspaces=False, workspace_ids=["a", "b"])
    store.forget_workspace("a")
    assert store.get(row["id"])["workspace_ids"] == ["b"]
    with store._session() as db:
        assert store.rotate_keys(db) == (1, [])
        db.commit()
    store.forget()
    assert store.key_of(store.get(row["id"])) == "sk-secret-1234567"


# ── Everywhere a model is chosen ────────────────────────────────────────────


def test_connected_models_count_as_available_where_they_reach(fake):
    connect(fake.url, all_workspaces=False, workspace_ids=["ws-a"], models=[
        {"id": "m-1", "capabilities": {"function_calling": True, "vision": True}}, {"id": "m-2"}])
    assert providers.split_model("acme:m-1") == ("acme", "m-1")
    assert catalog.model_status("acme:m-1", "vision", workspace_id="ws-a")["status"] == "ok"
    assert catalog.model_status("acme:m-2", "vision", workspace_id="ws-a")["status"] == "incapable"
    assert catalog.model_status("acme:m-1", workspace_id="ws-b")["status"] == "unavailable"
    from app.config import resolve_agent_model, settings
    from app.services import attachments

    with use_workspace("ws-a"):
        assert resolve_agent_model("acme:m-1") == "acme:m-1"  # not pinned, still kept
        how = attachments.support("acme:m-1")
        assert how["image"] == "native" and how["document"] == "text"
    with use_workspace("ws-b"):
        assert resolve_agent_model("acme:m-1") == settings.DEFAULT_AGENT_MODEL


def test_nothing_is_moved_to_another_provider_automatically(fake):
    connect(fake.url, models=[{"id": "mistral-medium-9", "capabilities": {"function_calling": True}}])
    idx = {**catalog.index_for(None), "mistral-small-latest": catalog._normalise(
        {"id": "mistral-small-latest", "capabilities": {"completion_chat": True}})}
    item = {"key": "DEFAULT_AGENT_MODEL", "capability": "chat"}
    assert model_match.choose(item, "mistral-medium-9", idx)[0] == "mistral-small-latest"


def test_an_agent_on_a_connected_model_runs_steps_and_chats(fake, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.agents_runtime import definitions, serving
    from app.services import local_conversations as lc
    from app.services.workflow_engine import agent_call

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (definitions.AgentDefinitionRecord, lc.LocalConversation, lc.LocalConversationEntry):
        model.__table__.create(engine)
    maker = sessionmaker(bind=engine)
    monkeypatch.setattr(definitions, "SessionLocal", maker)
    monkeypatch.setattr(lc, "SessionLocal", maker)
    connect(fake.url)
    c = client()
    made = asyncio.run(serving.create(c, {"model": "acme:m-1", "name": "A", "instructions": "Help.", "tools": TOOLS}))
    assert serving.profile(made.id)["model"] == "acme:m-1"

    fake.replies = [OPENAI_OK]
    trace = {}
    out = asyncio.run(agent_call.complete(c, made.id, [{"role": "user", "content": "go"}], "s", trace=trace))
    assert out.choices[0].message.content == "hi"
    assert fake.requests[-1]["body"]["messages"][0] == {"role": "system", "content": "Help."}

    call = {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
            "tool_calls": [{"id": "call_long_id_1", "type": "function", "function": {"name": "add", "arguments": "{}"}}]}}]}
    fake.replies = [(200, call), OPENAI_OK]
    chat = lc.wrap(c).beta.conversations
    first = chat.start(inputs="add", agent_id=made.id)
    (asked,) = first.outputs
    assert asked.type == "function.call" and asked.name == "add"
    second = chat.append(conversation_id=first.conversation_id, inputs=[
        {"type": "function.result", "tool_call_id": asked.tool_call_id, "result": "3"}])
    assert second.outputs[0].content == "hi"
    roles = [m["role"] for m in fake.requests[-1]["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]

    fake.replies = [(200, sse({"choices": [{"index": 0, "delta": {"content": "yo"}, "finish_reason": "stop"}]}, "[DONE]"))]
    events = list(chat.append_stream(conversation_id=first.conversation_id, inputs="again"))
    assert "yo" in [getattr(e.data, "content", None) for e in events]


def test_the_tool_service_is_told_the_callers_providers(fake):
    import base64

    from app.dependencies import tool_service_key_headers

    assert "X-Model-Providers" not in tool_service_key_headers()
    connect(fake.url)
    sent = json.loads(base64.b64decode(tool_service_key_headers()["X-Model-Providers"]))
    assert sent["acme"]["key"] == "sk-secret-1234567" and sent["acme"]["kind"] == "openai_compatible"


def test_an_exported_workflow_brings_the_provider_but_not_its_key(fake):
    from app.services import workflow_packager as wp
    from app.services.workflow_engine.models import DeploymentAgentSpec

    connect(fake.url, models=["m-1", "m-2"])
    agent = DeploymentAgentSpec(source_agent_id="a", name="A", model="acme:m-1", instructions="", provider="acme")
    (sent,) = wp._model_providers([agent])
    assert "sk-secret" not in json.dumps(sent) and [m["id"] for m in sent["models"]] == ["m-1"]
    assert [f.key for f in wp._provider_fields([sent])] == ["MODEL_PROVIDER_ACME_KEY"]
    with pytest.raises(wp.PackagingError):
        with use_workspace("ws"):
            store.update(store.rows()[0]["id"], all_workspaces=False, workspace_ids=["other"])
            wp._model_providers([agent])
    store.delete(store.rows()[0]["id"])
    for _ in range(2):  # every start of the worker
        store.install(sent["slug"], kind=sent["kind"], name=sent["name"], base_url=sent["base_url"],
                      models=sent["models"], key="sk-target-1234567")
    fake.replies = [OPENAI_OK]
    client().chat.complete(model="acme:m-1", messages=[{"role": "user", "content": "x"}])
    assert fake.requests[-1]["headers"]["authorization"] == "Bearer sk-target-1234567" and len(store.rows()) == 1


def test_a_model_out_of_reach_is_reported_and_left_for_a_person(fake):
    connect(fake.url, all_workspaces=False, workspace_ids=["ws-a"])
    item = {"target": "backend", "key": "CHAT_DEFAULT_MODEL", "label": "Chat", "capability": "chat",
            "value": "acme:m-1", "scope": "workspace"}
    catalog._save({**catalog._empty(), "models": [catalog._normalise(
        {"id": "mistral-small-latest", "capabilities": {"completion_chat": True}})]})
    scopes = [{"id": "ws-a", "name": "A"}, {"id": "ws-b", "name": "B"}]
    assert [i["workspace_id"] for i in model_match.issues([item], scopes)] == ["ws-b"]
    changes, unmatched = model_match.plan([item], scopes, {"unknown"})
    assert changes == [] and [u["workspace_id"] for u in unmatched] == ["ws-b"]


# ── Routes ──────────────────────────────────────────────────────────────────


@pytest.fixture()
def api(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth import store as auth_store
    from app.routes import model_providers as routes

    monkeypatch.setattr(auth_store, "list_workspaces", lambda: [{"id": "ws-a", "name": "A"}, {"id": "ws-b", "name": "B"}])
    monkeypatch.setattr(auth_store, "audit", lambda *a, **k: None)
    admin = {"is": True}

    async def is_admin(_request):
        return admin["is"]

    monkeypatch.setattr(routes, "_is_admin", is_admin)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as http:
        http.admin = admin
        yield http


def test_the_form_reads_tests_and_saves_models(fake, api):
    access = {"kind": "openai_compatible", "base_url": fake.url + "/v1", "key": "sk-secret-1234567"}
    fake.replies = [(200, {"data": [{"id": "m-1"}, {"id": "m-2"}]})]
    found = api.post("/settings/providers/models", json=access).json()["models"]
    assert [m["id"] for m in found] == ["m-1", "m-2"]
    fake.replies = [OPENAI_OK]
    assert api.post("/settings/providers/test", json={**access, "model": "m-1"}).json()["ok"] is True
    made = api.post("/settings/providers", json={**access, "name": "Acme", "models": found[:1],
                                                 "workspace_ids": ["ws-a"]})
    assert made.status_code == 200 and "sk-secret" not in made.text and made.json()["key_hint"]
    one = made.json()["id"]
    fake.replies = [(200, {"data": [{"id": "m-2"}]})]
    assert api.post(f"/settings/providers/{one}/refresh").json() == {"missing": ["m-1"], "available": 1}
    api.admin["is"] = False
    with use_workspace("ws-a"):
        assert store.connected()
    assert api.get("/settings/providers").json()["providers"] == []  # nobody's workspace
    api.admin["is"] = True
    assert api.get("/settings/providers").json()["providers"][0]["error"]
    assert api.delete(f"/settings/providers/{one}").status_code == 200 and store.rows() == []


def test_agents_use_connected_models_only_once_an_admin_approves_them(fake, api, monkeypatch):
    from app.rules import store as rules_store

    rule = {"id": "agent.approved_models", "type": "approved_models", "name": "Approved models", "enabled": True,
            "always_on": True, "params": {"models": ["mistral-small-latest"]}}
    monkeypatch.setattr(rules_store, "list_rules", lambda scope=None: [rule])
    monkeypatch.setattr(rules_store, "update_rule", lambda _id, changes: rule.update(changes))
    allowed = lambda: rule["params"]["models"]  # noqa: E731
    body = {"kind": "openai_compatible", "base_url": fake.url + "/v1", "key": "sk-secret-1234567", "name": "Acme",
            "models": [{"id": "m-1"}, {"id": "m-2"}], "all_workspaces": True}

    made = api.post("/settings/providers", json=body).json()
    assert made["unapproved"] == ["m-1", "m-2"] and allowed() == ["mistral-small-latest"]
    assert api.get("/settings/providers").json()["approval_rule"] == "Approved models"
    path, slug = f"/settings/providers/{made['id']}", made["slug"]
    assert api.put(path, json={"approve_for_agents": True}).json()["unapproved"] == []
    assert allowed() == ["mistral-small-latest", f"{slug}:m-1", f"{slug}:m-2"]
    # Removing the connection takes its approvals with it...
    api.delete(path)
    assert allowed() == ["mistral-small-latest"]
    # ...but never empties the list, which would approve every model.
    rule["params"] = {"models": [f"{slug}:m-1"]}
    again = api.post("/settings/providers", json={**body, "approve_for_agents": True}).json()
    assert again["slug"] == slug and again["unapproved"] == []
    api.delete(f"/settings/providers/{again['id']}")
    assert allowed()
    # A rule that is off restricts nothing.
    rule["enabled"] = False
    assert api.get("/settings/providers").json()["approval_rule"] is None


@pytest.mark.parametrize("change,said", [
    ({"workspace_ids": []}, "at least one workspace"), ({"workspace_ids": ["nope"]}, "No such workspace"),
    ({"models": []}, "at least one model"), ({"name": " "}, "Enter a name"), ({"kind": "openai", "key": ""}, "API key"),
])
def test_an_incomplete_form_says_what_is_missing(api, change, said):
    body = {"kind": "openai_compatible", "base_url": "https://x.example/v1", "name": "X", "key": "k-123456789",
            "models": [{"id": "m"}], "workspace_ids": ["ws-a"], **change}
    out = api.post("/settings/providers", json=body)
    assert out.status_code == 400 and said in out.json()["detail"]


def test_only_admins_can_change_providers():
    from app.auth import permissions

    assert permissions.match("POST", "/settings/providers").access == permissions.ADMIN
    assert permissions.match("GET", "/settings/providers/x/usage").access == permissions.ADMIN


# ── Google Cloud: the VM's service account instead of a key ─────────────────

SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class Google:
    """The VM's metadata address and Vertex AI, at the HTTP layer."""

    def __init__(self):
        self.sent, self.tokens, self.answers = [], 0, []
        self.metadata = {"instance/service-accounts/default/email": "vm@p-1.iam.gserviceaccount.com",
                         "instance/service-accounts/default/scopes": SCOPE, "project/project-id": "p-1"}
        self.flavor, self.expires = "Google", 3599

    def reply(self, request):
        import httpx

        if request.url.host == "169.254.169.254":
            assert request.headers["metadata-flavor"] == "Google"
            path = request.url.path.removeprefix("/computeMetadata/v1/")
            if path.endswith("/token"):
                self.tokens += 1
                text = json.dumps({"access_token": f"ya29.token-{self.tokens}", "expires_in": self.expires})
            else:
                text = self.metadata.get(path)
            return httpx.Response(200 if text else 404, text=text or "", request=request,
                                  headers={"metadata-flavor": self.flavor})
        self.sent.append(request)
        status, body = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(body, str):
            return httpx.Response(status, text=body, request=request, headers={"content-type": "text/event-stream"})
        return httpx.Response(status, json=body, request=request)


@pytest.fixture()
def google(monkeypatch):
    import httpx

    g = Google()

    async def areply(self, request):
        return g.reply(request)

    monkeypatch.delenv("GCE_METADATA_HOST", raising=False)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: g.reply(request))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", areply)
    adapter._token.update(value="", until=0.0)
    yield g
    adapter._token.update(value="", until=0.0)


def vertex(where="/global", **kw):
    return connect(where, kind="vertex", name="Google Cloud", models=["google/gemini-2.5-flash"], key="", **kw)


VERTEX_BASE = "https://aiplatform.googleapis.com/v1/projects/p-1/locations/global/endpoints/openapi"
ASK = {"model": "google-cloud:google/gemini-2.5-flash", "messages": [{"role": "user", "content": "x"}]}


def test_google_cloud_is_called_as_the_vms_service_account(google):
    row = vertex()
    assert row["base_url"] == VERTEX_BASE and row["key_ciphertext"] is None
    google.answers = [OPENAI_OK]
    assert client().chat.complete(**ASK).choices[0].message.content == "hi"
    asyncio.run(client().chat.complete_async(**ASK))
    assert [str(r.url) for r in google.sent] == [VERTEX_BASE + "/chat/completions"] * 2
    assert {r.headers["authorization"] for r in google.sent} == {"Bearer ya29.token-1"} and google.tokens == 1
    assert json.loads(google.sent[0].content)["model"] == "google/gemini-2.5-flash"


def test_an_expiring_token_is_read_again(google):
    vertex()
    google.answers, google.expires = [OPENAI_OK], 30
    client().chat.complete(**ASK)
    client().chat.complete(**ASK)
    first, second = (r.headers["authorization"] for r in google.sent)
    assert first != second and second == f"Bearer ya29.token-{google.tokens}"


@pytest.mark.parametrize("url", ["https://evil.example/v1", "http://aiplatform.googleapis.com/v1/projects/p/locations/global/endpoints/openapi",
                                 "https://aiplatform.googleapis.com.evil.example/v1/projects/p/locations/global/endpoints/openapi",
                                 "https://evil.example/x-aiplatform.googleapis.com/v1/projects/p/locations/l/endpoints/openapi",
                                 VERTEX_BASE + "\n"])
def test_the_token_goes_to_google_only(google, url):
    import httpx

    target = adapter.Target(slug="g", kind="vertex", base_url=url, key="", model="google/gemini-2.5-flash")
    answer = adapter.send(httpx.Request("POST", "https://x/v1/chat/completions", json=ASK), target, google.reply)
    assert answer.status_code == 400 and google.sent == [] and google.tokens == 0
    if not url.endswith("\n"):  # the form trims it
        with pytest.raises(kinds.ProviderError):
            kinds.normalise_base_url("vertex", url)


def test_project_and_location_make_the_address(google):
    url = kinds.normalise_base_url("vertex", "other-project/europe-west4")
    assert url == ("https://europe-west4-aiplatform.googleapis.com/v1/projects/other-project/locations/"
                   "europe-west4/endpoints/openapi")
    assert kinds.normalise_base_url("vertex", url) == url and kinds.normalise_base_url("vertex", "") == VERTEX_BASE


@pytest.mark.parametrize("break_it", [lambda g: g.metadata.clear(), lambda g: setattr(g, "flavor", "Other")])
def test_off_google_cloud_the_form_says_why(google, api, break_it):
    break_it(google)
    out = api.get("/settings/providers/google-identity").json()
    assert out["available"] is False and "no Google service account" in out["message"]
    said = api.post("/settings/providers/models", json={"kind": "vertex"})
    assert said.status_code == 400 and "no Google service account" in said.json()["detail"]


def test_the_form_connects_google_cloud_without_a_key(google, api):
    assert api.get("/settings/providers/google-identity").json() == {
        "available": True, "email": "vm@p-1.iam.gserviceaccount.com", "project": "p-1", "message": ""}
    names = ["gemini-2.5-pro", "gemini-2.0-flash-001", "gemini-live-2.5-flash", "gemini-embedding-001",
             "gemini-2.5-flash-image", "imagen-4.0-generate-001", "text-embedding-005"]
    models = [{"name": f"publishers/google/models/{n}"} for n in names]
    google.answers = [(200, {"publisherModels": models[:3], "nextPageToken": "n"}), (200, {"publisherModels": models[3:]})]
    found = api.post("/settings/providers/models", json={"kind": "vertex", "base_url": "/global"}).json()["models"]
    assert [(m["id"], m["capabilities"]["reasoning"]) for m in found] == [
        ("google/gemini-2.0-flash-001", False), ("google/gemini-2.5-pro", True)]
    assert dict(google.sent[1].url.params)["pageToken"] == "n"
    google.answers = [OPENAI_OK]
    ask = {"kind": "vertex", "base_url": "/global", "model": "google/gemini-2.5-pro"}
    assert api.post("/settings/providers/test", json=ask).json()["ok"] is True
    made = api.post("/settings/providers", json={"kind": "vertex", "base_url": "/global", "name": "Google Cloud",
                                                 "key": "ignored-key-123", "models": found, "all_workspaces": True}).json()
    assert made["slug"] == "google-cloud" and made["has_key"] is False
    assert api.put(f"/settings/providers/{made['id']}", json={"key": "ignored-key-123"}).json()["has_key"] is False


@pytest.mark.parametrize("message,said", [
    ("Request had insufficient authentication scopes.", "access scope"),
    ("Vertex AI API has not been used in project 1 before or it is disabled.", "Turn on the Vertex AI API"),
    ("Permission 'aiplatform.endpoints.predict' denied on resource", "Vertex AI User")])
def test_a_refusal_says_what_to_change_in_google_cloud(google, api, message, said):
    google.answers = [(403, [{"error": {"code": 403, "message": message + " ya29.token-1", "status": "PERMISSION_DENIED"}}])]
    out = api.post("/settings/providers/test", json={"kind": "vertex", "model": "google/gemini-2.5-pro"}).json()
    assert out["ok"] is False and said in out["message"] and "ya29" not in out["message"]
    out = api.post("/settings/providers/models", json={"kind": "vertex"})
    assert out.status_code == 400 and said in out.json()["detail"]


def test_a_missing_scope_is_seen_before_any_call(google, api):
    google.metadata["instance/service-accounts/default/scopes"] = "https://www.googleapis.com/auth/logging.write"
    out = api.get("/settings/providers/google-identity").json()
    assert out["available"] is True and "access scope" in out["message"]


def test_parallel_calls_without_an_index_stay_apart(google):
    vertex()

    def call(call_id, arguments, **more):
        return {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"id": call_id, "function": {"name": "add", "arguments": arguments}, **more}]}}]}

    google.answers = [(200, sse(call("c-1", '{"a": 1}'), call("c-2", '{"a": 2}', index=0), call("c-3", '{"a": 3}'),
                                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}, "[DONE]"))]
    calls = [c for e in client().chat.stream(**ASK, tools=TOOLS) for c in e.data.choices[0].delta.tool_calls or []]
    assert [c.function.arguments for c in calls] == ['{"a": 1}', '{"a": 2}', '{"a": 3}']


def test_the_other_modules_need_no_key_either(google):
    from app.agents_runtime.base import RuntimeUnavailable
    from app.services import workflow_packager as wp
    from app.services.workflow_engine.models import DeploymentAgentSpec

    vertex()
    assert store.targets()["google-cloud"] == {"kind": "vertex", "base_url": VERTEX_BASE, "key": "",
                                               "label": "Google Cloud"}
    assert google.tokens == 0  # the Tool Service reads its own token
    agent = DeploymentAgentSpec(source_agent_id="a", name="A", model=ASK["model"], instructions="",
                                provider="google-cloud")
    (sent,) = wp._model_providers([agent])
    assert sent["needs_key"] is False and wp._provider_fields([sent]) == []
    store.install(sent["slug"], kind=sent["kind"], name=sent["name"], base_url=sent["base_url"], models=sent["models"])
    assert providers.keyless("google-cloud") and providers.by_completion("google-cloud")
    with pytest.raises(RuntimeUnavailable, match="service account"):
        providers.key_env_var("google-cloud")


def test_only_admins_see_the_service_account():
    from app.auth import permissions

    assert permissions.match("GET", "/settings/providers/google-identity").access == permissions.ADMIN
