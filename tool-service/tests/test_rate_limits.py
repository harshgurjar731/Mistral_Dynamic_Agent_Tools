"""A rate-limited model call is waited out, longer than a network error, and
every caller of the model pauses together (app/llm/client.py — _Retries)."""

import asyncio

import pytest

from app.config import settings
from app.llm import client
from app.llm.routes import route_for


class _RateLimited(Exception):
    def __init__(self, retry_after=None):
        super().__init__('API error occurred: Status 429. Body: {"message":"Rate limit exceeded",'
                         '"type":"rate_limited"}')
        self.raw_response = type("R", (), {"headers": {"retry-after": retry_after} if retry_after else {}})()


@pytest.fixture
def waits(monkeypatch):
    monkeypatch.setattr(settings, "TOOL_MODEL_MAX_ATTEMPTS", 3, raising=False)
    monkeypatch.setattr(settings, "TOOL_MODEL_RATE_LIMIT_ATTEMPTS", 5, raising=False)
    monkeypatch.setattr(settings, "TOOL_MODEL_RATE_LIMIT_MAX_DELAY", 60.0, raising=False)
    monkeypatch.setattr(settings, "TOOL_MODEL_HEDGE_SECONDS", 0, raising=False)
    monkeypatch.setattr(client.random, "uniform", lambda a, b: 0.0)
    slept = []
    monkeypatch.setattr(client.time, "sleep", lambda s: slept.append(round(s, 1)))
    client._COOLDOWN.clear()
    yield slept
    client._COOLDOWN.clear()


def test_a_rate_limit_is_waited_out_with_doubling_pauses(waits, monkeypatch):
    route = route_for("codegen")
    calls = []

    def fake_call(r, model, messages, *, json_mode, use_effort):
        calls.append(model)
        if len(calls) <= 3:
            raise _RateLimited()
        return "def run(): pass", None

    monkeypatch.setattr(client, "_call", fake_call)
    monkeypatch.setattr(client, "_cooldown_left", lambda model: 0.0)
    _, model = client.complete("codegen", [])
    assert model == route.model and calls == [route.model] * 4, "the same model, not the fallback"
    assert waits == [4.0, 8.0, 16.0]


def test_the_servers_retry_after_is_used_and_capped(waits, monkeypatch):
    monkeypatch.setattr(settings, "TOOL_MODEL_RATE_LIMIT_MAX_DELAY", 30.0, raising=False)
    answers = iter([_RateLimited(retry_after="12"), _RateLimited(retry_after="600"), None])

    def fake_call(r, model, messages, *, json_mode, use_effort):
        error = next(answers)
        if error:
            raise error
        return "ok", None

    monkeypatch.setattr(client, "_call", fake_call)
    monkeypatch.setattr(client, "_cooldown_left", lambda model: 0.0)
    client.complete("codegen", [])
    assert waits == [12.0, 30.0]


def test_a_rate_limit_pauses_every_caller_of_the_model(waits):
    retries = client._Retries("mistral-large-latest")
    assert retries.delay(_RateLimited()) == 4.0
    left = client._cooldown_left("mistral-large-latest")
    assert 3.0 < left <= 4.0, "another job asking now waits too"
    assert client._cooldown_left("mistral-medium-latest") == 0.0, "other models are not paused"


def test_a_network_error_keeps_the_short_budget(waits):
    retries = client._Retries("m")
    assert [retries.delay(RuntimeError("Status 503")) for _ in range(3)] == [1.0, 2.0, None]


def test_after_the_budget_the_fallback_is_asked(waits, monkeypatch):
    route = route_for("codegen")
    monkeypatch.setattr(settings, "TOOL_MODEL_RATE_LIMIT_ATTEMPTS", 2, raising=False)
    calls = []

    def fake_call(r, model, messages, *, json_mode, use_effort):
        calls.append(model)
        if model == route.model:
            raise _RateLimited()
        return "ok", None

    monkeypatch.setattr(client, "_call", fake_call)
    monkeypatch.setattr(client, "_cooldown_left", lambda model: 0.0)
    assert client.complete("codegen", [])[1] == route.fallback_model
    assert calls == [route.model, route.model, route.fallback_model]


def test_the_async_path_waits_the_same_way(waits, monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(round(s, 1))

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    calls = []

    async def fake_call(r, model, messages, *, json_mode, use_effort):
        calls.append(model)
        if len(calls) <= 2:
            raise _RateLimited()
        return "ok", None

    monkeypatch.setattr(client, "_call_async", fake_call)
    monkeypatch.setattr(client, "_cooldown_left", lambda model: 0.0)
    asyncio.run(client.acomplete("codegen", []))
    assert slept == [4.0, 8.0]


class _InvalidModel(Exception):
    def __init__(self, model):
        super().__init__(f'API error occurred: Status 400. Body: {{"message":"Invalid model: {model}",'
                         '"type":"invalid_model"}')


def test_a_model_the_server_does_not_have_is_tried_last_afterwards(waits, monkeypatch):
    """The dev server has no mistral-medium-2604: every Tool Service call opened
    with a refused request before the fallback answered."""
    route = route_for("codegen")
    fallback = client.other_model(route.model, route.fallback_model)
    assert fallback, "the codegen route has a fallback"
    calls = []

    def fake_call(r, model, messages, *, json_mode, use_effort):
        calls.append(model)
        if model == route.model:
            raise _InvalidModel(model)
        return "ok", None

    async def fake_call_async(r, model, messages, *, json_mode, use_effort):
        return fake_call(r, model, messages, json_mode=json_mode, use_effort=use_effort)

    monkeypatch.setattr(client, "_call", fake_call)
    monkeypatch.setattr(client, "_call_async", fake_call_async)
    assert client.complete("codegen", [])[1] == fallback
    assert calls == [route.model, fallback]
    calls.clear()
    assert client.complete("codegen", [])[1] == fallback
    assert calls == [fallback], "the refused model is not asked first again"
    calls.clear()
    assert asyncio.run(client.acomplete("codegen", []))[1] == fallback
    assert calls == [fallback]


def test_a_refusal_is_remembered_per_server(waits, monkeypatch):
    from app.workspace_key import use_api_key

    route = route_for("codegen")
    client._UNKNOWN[("https://dev.example.test", route.model)] = client.time.monotonic() + 60
    with use_api_key("ws-key", "https://dev.example.test"):
        assert client._known_first([route.model, "other"]) == ["other", route.model]
    assert client._known_first([route.model, "other"]) == [route.model, "other"]
