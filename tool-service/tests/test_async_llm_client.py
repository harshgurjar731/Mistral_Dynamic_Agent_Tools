"""The async model client (5.2): same routes, retries, fallback and hedge as complete()."""

import asyncio
from types import SimpleNamespace

import pytest

import app.llm.client as client
from app.config import settings
from app.llm.routes import route_for


@pytest.fixture(autouse=True)
def _no_hedge_no_sleep(monkeypatch):
    monkeypatch.setattr(settings, "TOOL_MODEL_HEDGE_SECONDS", 0, raising=False)

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)


def test_falls_back_to_second_model(monkeypatch):
    seen = []

    async def fake_call(route, model, messages, *, json_mode, use_effort):
        seen.append(model)
        if model == route.model:
            raise RuntimeError("Status 503 service unavailable")
        return "ok", None

    monkeypatch.setattr(client, "_call_async", fake_call)
    text, model = asyncio.run(client.acomplete("codegen", []))
    route = route_for("codegen")
    assert (text, model) == ("ok", route.fallback_model)
    assert seen.count(route.model) == max(1, int(settings.TOOL_MODEL_MAX_ATTEMPTS))


def test_rejected_effort_is_dropped_and_retried(monkeypatch):
    calls = []

    async def fake_call(route, model, messages, *, json_mode, use_effort):
        calls.append(use_effort)
        if use_effort:
            raise RuntimeError("reasoning_effort medium is not supported for this model")
        return "ok", None

    monkeypatch.setattr(client, "_call_async", fake_call)
    text, model = asyncio.run(client.acomplete("codegen", []))
    assert text == "ok" and model == route_for("codegen").model
    assert calls == [True, False]


def test_non_retryable_error_is_unavailable_not_raw(monkeypatch):
    async def fake_call(*a, **k):
        raise ValueError("Status 400 bad")

    monkeypatch.setattr(client, "_call_async", fake_call)
    with pytest.raises(client.LLMUnavailable):
        asyncio.run(client.acomplete("codegen", []))


def test_json_answer_is_parsed_and_schema_sent(monkeypatch):
    sent = {}

    async def fake_call(route, model, messages, *, json_mode, use_effort):
        sent["json_mode"] = json_mode
        return '```json\n{"a": 1}\n```', None

    monkeypatch.setattr(client, "_call_async", fake_call)
    monkeypatch.setattr(settings, "STRUCTURED_OUTPUTS", True, raising=False)
    data, _model = asyncio.run(client.acomplete_json("testplan", [], schema={"type": "object"},
                                                     schema_name="plan"))
    assert data == {"a": 1}
    assert sent["json_mode"] == {"name": "plan", "schema": {"type": "object"}}


def test_hedge_uses_the_faster_answer(monkeypatch):
    route = route_for("codegen")
    monkeypatch.setattr(settings, "TOOL_MODEL_HEDGE_SECONDS", 0.05, raising=False)
    # The fallback is known to be faster, so the primary gets a head start only.
    monkeypatch.setattr(client.speed, "expected",
                        lambda m: 1.0 if m == route.fallback_model else 100.0)
    monkeypatch.setattr(client.speed, "skipped", lambda m: False)
    struck = []
    monkeypatch.setattr(client.speed, "strike", lambda m, s, why: struck.append(m))

    async def fake_call(route_, model, messages, *, json_mode, use_effort):
        if model == route.model:
            await asyncio.Event().wait()  # never answers; cancelled once the other wins
        return "fast", None

    monkeypatch.setattr(client, "_call_async", fake_call)
    text, model = asyncio.run(client.acomplete("codegen", []))
    assert (text, model) == ("fast", route.fallback_model)
    assert struck == [route.model]


def test_call_async_uses_the_sdk_async_method(monkeypatch):
    seen = {}

    async def complete_async(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
                               usage=None)

    fake = SimpleNamespace(chat=SimpleNamespace(complete_async=complete_async))
    monkeypatch.setattr(client, "_client", lambda timeout_ms: fake)
    route = route_for("codegen")
    text, usage = asyncio.run(client._call_async(route, "m", [{"role": "user", "content": "x"}],
                                                 json_mode=True, use_effort=False))
    assert text == "hi" and usage is None
    assert seen["model"] == "m" and seen["response_format"] == {"type": "json_object"}

