"""An unreachable model server stops the build instead of filling it with defaults."""
import asyncio
import json

import pytest

from app.core import decision
from app.core.context import PipelineContext
from app.core.decision import DecisionLayer, server_unreachable


class ConnectError(Exception):
    pass


class _Layer(DecisionLayer):
    name = "probe_layer"
    phase = "probe"
    model = "m"

    def __init__(self):
        self.applied, self.fallbacks = [], 0

    def build_prompt(self, ctx):
        return "s", "u"

    def apply(self, ctx, data):
        self.applied.append(data)

    def fallback(self, ctx):
        self.fallbacks += 1

    def model_for(self, ctx):
        return "m"


def _run(monkeypatch, answers, server_back: bool):
    calls = []

    async def fake_decide(*_a, **_k):
        calls.append(1)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    async def fake_wait(client, **_k):
        return server_back

    monkeypatch.setattr(decision, "decide", fake_decide)
    monkeypatch.setattr(decision, "wait_for_server", fake_wait)
    layer, ctx, reached = _Layer(), PipelineContext(), []

    async def nxt(c):
        reached.append(True)
        return c

    asyncio.run(layer.process(ctx, nxt))
    return layer, ctx, reached, calls


def test_connection_errors_are_told_apart_from_slow_or_wrong_answers():
    try:
        try:
            raise ConnectError("[Errno 111] Connection refused")
        except ConnectError as inner:
            raise decision.DecisionTimeout("timed out") from inner
    except decision.DecisionTimeout as e:
        assert server_unreachable(e)
    assert server_unreachable(RuntimeError("503 Service Unavailable"))
    assert server_unreachable(RuntimeError("The read operation timed out")) is None
    assert server_unreachable(ValueError("returned non-object JSON")) is None


def test_the_build_stops_when_the_server_stays_down(monkeypatch):
    layer, ctx, reached, _ = _run(monkeypatch, [ConnectError("Connection refused")], server_back=False)
    assert not reached, "nothing after this layer runs — no degraded workflow is saved"
    assert layer.fallbacks == 0 and not layer.applied
    assert "could not be reached" in ctx.metadata[decision.SERVER_UNREACHABLE_KEY]
    assert ctx.error


def test_the_decision_is_asked_again_when_the_server_comes_back(monkeypatch):
    layer, ctx, reached, calls = _run(monkeypatch, [ConnectError("Connection refused"), {"x": 1}],
                                      server_back=True)
    assert reached and layer.applied == [{"x": 1}] and layer.fallbacks == 0 and len(calls) == 2


def test_other_failures_still_use_the_default(monkeypatch):
    layer, ctx, reached, _ = _run(monkeypatch, [RuntimeError("boom")], server_back=True)
    assert reached and layer.fallbacks == 1


@pytest.mark.parametrize("budget", [0])
def test_waiting_gives_up_after_its_budget(budget):
    class Client:
        class models:
            @staticmethod
            def list():
                raise ConnectError("Connection refused")

    assert asyncio.run(decision.wait_for_server(Client, seconds=budget)) is False

    class Up:
        class models:
            @staticmethod
            def list():
                return []

    assert asyncio.run(decision.wait_for_server(Up, seconds=budget)) is True


def test_a_model_that_timed_out_is_skipped_for_its_fallback(monkeypatch):
    import asyncio

    from app.config import settings
    from app.core import decision

    monkeypatch.setattr(settings, "MODEL_SLOW_COOLDOWN_SECONDS", 600, raising=False)
    decision._slow_models.clear()
    asked = []

    async def complete(client, model, system, user, temperature, timeout_ms, effort, fallback):
        asked.append((model, fallback))
        if model == "slow-model":
            raise TimeoutError("Request timed out")

        class _M:
            content = '{"ok": true}'

        class _C:
            message = _M()

        class _R:
            choices = [_C()]

        return _R()

    monkeypatch.setattr(decision, "_complete", complete)
    monkeypatch.setattr(decision, "_served", lambda m, other: m)

    class _Route:
        model, fallback_model, reasoning_effort, timeout_ms, temperature = "slow-model", "fast-model", None, 1, None

    import app.llm_routes as routes

    monkeypatch.setattr(routes, "route_for", lambda name: _Route)
    try:
        asyncio.run(decision.decide(None, route="x", system="s", user="u", phase="p"))
    except decision.DecisionTimeout:
        pass
    assert decision.model_is_slow("slow-model")
    assert asyncio.run(decision.decide(None, route="x", system="s", user="u", phase="p")) == '{"ok": true}'
    assert asked[-1] == ("fast-model", None)
    monkeypatch.setattr(settings, "MODEL_SLOW_COOLDOWN_SECONDS", 0, raising=False)
    assert not decision.model_is_slow("slow-model")
    decision._slow_models.clear()
