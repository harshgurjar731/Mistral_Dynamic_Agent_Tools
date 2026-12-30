"""Models from other providers: the backend sends the caller's, and this service's
model calls for them go there (app/llm/provider_transport.py)."""

import asyncio
import base64
import json

import httpx
import pytest

from app import workspace_key
from app.llm import client as llm_client, provider_transport

ACME = {"acme": {"kind": "openai_compatible", "base_url": "https://acme.example/v1", "key": "sk-acme", "label": "Acme"}}
ANSWER = {"id": "x", "object": "chat.completion", "model": "m", "created": 1,
          "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, "choices": [{"index": 0, "finish_reason": "stop",
                                               "message": {"role": "assistant", "content": "print(1)"}}]}


@pytest.fixture()
def sent(monkeypatch):
    requests = []

    def handle(self, request):
        requests.append(request)
        return httpx.Response(200, json=ANSWER, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(llm_client, "_CLIENTS", {})
    return requests


def _ask(model):
    return llm_client._client(5000).chat.complete(model=model, messages=[{"role": "user", "content": "x"}])


def test_a_call_goes_to_the_callers_provider(sent):
    with workspace_key.use_api_key("ws-key", None, "ws", ACME):
        assert _ask("acme:m-1").choices[0].message.content == "print(1)"
        _ask("mistral-medium-2604")
    assert [r.url.host for r in sent] == ["acme.example", "api.mistral.ai"]
    assert sent[0].headers["authorization"] == "Bearer sk-acme" and json.loads(sent[0].content)["model"] == "m-1"
    assert sent[1].headers["authorization"] == "Bearer ws-key"


def test_a_provider_the_caller_does_not_have_is_refused(sent):
    with workspace_key.use_api_key("ws-key", None, "ws", ACME), pytest.raises(Exception, match="openai"):
        _ask("openai:gpt-5")
    assert sent == []


def test_the_header_is_read_and_a_broken_one_ignored():
    seen = []

    async def app(scope, receive, send):
        seen.append(workspace_key.current_providers())

    middleware = workspace_key.WorkspaceKeyMiddleware(app)
    good = base64.b64encode(json.dumps(ACME).encode())
    for value in (good, b"not base64!", base64.b64encode(b"[1]")):
        asyncio.run(middleware({"type": "http", "headers": [(b"x-model-providers", value)]}, None, None))
    assert seen == [ACME, {}, {}] and workspace_key.current_providers() == {}


def test_a_job_keeps_the_callers_providers_and_hides_their_keys():
    from app.synthesis.jobs import _Job

    job = _Job(id="1", spec_hash="h", name="n", purpose="p", providers=ACME)
    assert "sk-acme" not in repr(job)
    assert provider_transport.adapter.requested_model(b'{"model":"acme:m-1"}') == "acme:m-1"


def test_google_cloud_is_called_with_the_vms_own_token(sent, monkeypatch):
    adapter = provider_transport.adapter
    base = "https://aiplatform.googleapis.com/v1/projects/p-1/locations/global/endpoints/openapi"
    found = {"google-cloud": {"kind": "vertex", "base_url": base, "key": "", "label": "Google Cloud"}}
    monkeypatch.setattr(adapter, "google_metadata", lambda path: '{"access_token": "ya29.t", "expires_in": 3599}')
    monkeypatch.setitem(adapter._token, "until", 0.0)
    with workspace_key.use_api_key("ws-key", None, "ws", found):
        _ask("google-cloud:google/gemini-2.5-flash")
    assert sent[0].headers["authorization"] == "Bearer ya29.t" and str(sent[0].url) == base + "/chat/completions"
    # A caller cannot have the token sent anywhere else.
    found["google-cloud"]["base_url"] = "https://evil.example/v1"
    with workspace_key.use_api_key("ws-key", None, "ws", found), pytest.raises(Exception, match="Vertex AI address"):
        _ask("google-cloud:google/gemini-2.5-flash")
    assert len(sent) == 1
    adapter._token.update(value="", until=0.0)
