"""Mistral 2.0 phase 4: one agent runtime interface, two runtimes.

The SDK runtime runs offline against ``mistralai.agents.testing.ScriptedModel``;
tests that need the SDK are skipped where ``mistralai-agents`` is not installed.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.agents_runtime import capabilities, definitions, registry
from app.agents_runtime.base import BETA_API, SDK, RunOutcome, RuntimeAgent
from app.agents_runtime.sdk import KEY_ENV_PREFIX, SdkRuntime, input_model, sdk_installed

needs_sdk = pytest.mark.skipif(not sdk_installed(), reason="mistralai-agents is not installed")

AGENT_ID = "ag_0123"
_REAL_GET = definitions.get

PROFILE = {
    "version": 3,
    "model": "mistral-medium-latest",
    "instructions": "Convert money.",
    "tools": [{"type": "function", "function": {
        "name": "convert", "description": "Convert an amount",
        "parameters": {"type": "object", "required": ["amount"],
                       "properties": {"amount": {"type": "number"}, "schema": {"type": "string"}}}}}],
    "guardrails": [],
    "completion_args": {"temperature": 0.2},
    "portable": True,
}


def _agent(**changes) -> RuntimeAgent:
    agent = RuntimeAgent.from_profile(AGENT_ID, PROFILE, name="converter")
    for k, v in changes.items():
        setattr(agent, k, v)
    return agent


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch):
    monkeypatch.setattr(definitions, "get", lambda agent_id: None)
    yield
    registry.set_runtime_instance(SDK, None)
    registry.set_runtime_instance(BETA_API, None)


# ── RuntimeAgent ─────────────────────────────────────────────────────────────

def test_agent_from_profile_keeps_function_tools_and_flags_the_rest():
    agent = _agent()
    assert agent.model == "mistral-medium-latest" and agent.temperature == 0.2 and agent.version == 3
    assert [t["name"] for t in agent.tools] == ["convert"]
    assert agent.builtin_tools == [] and agent.handoffs is False

    hosted = RuntimeAgent.from_profile("x", {**PROFILE, "portable": False,
                                             "tools": [*PROFILE["tools"], {"type": "web_search"}]})
    assert hosted.builtin_tools == ["web_search"] and hosted.handoffs is False
    handoff = RuntimeAgent.from_profile("y", {**PROFILE, "portable": False})
    assert handoff.handoffs is True


# ── Capability matrix ────────────────────────────────────────────────────────

def test_capabilities_say_what_only_hosted_agents_can_do():
    assert capabilities.can_run(SDK, _agent())
    assert capabilities.can_run(BETA_API, _agent())
    assert not capabilities.can_run(SDK, _agent(builtin_tools=["web_search"]))
    assert not capabilities.can_run(SDK, _agent(handoffs=True))
    assert not capabilities.can_run(SDK, _agent(guardrails=[{"block_on_error": True}]))
    assert not capabilities.can_run(SDK, _agent(), attachments=True)
    problems = capabilities.problems(BETA_API, "openai", {})
    assert problems and "only mistral" in problems[0]
    assert capabilities.problems(SDK, "anthropic", capabilities.needs(_agent())) == []
    assert "web_search" in capabilities.problems(SDK, "mistral", {"builtin_tools": "web_search"})[0]
    m = capabilities.matrix()
    assert set(m["runtimes"]) == {BETA_API, SDK} and "function_tools" in m["features"]


# ── Runtime choice ───────────────────────────────────────────────────────────

def test_default_is_today_s_runtime():
    choice = registry.choose(_agent())
    assert (choice.runtime, choice.source, choice.reasons) == (BETA_API, "default", [])


def test_a_definition_row_and_a_step_override_choose_the_runtime(monkeypatch):
    monkeypatch.setattr(definitions, "get", lambda agent_id: {"runtime": SDK, "provider": "anthropic"})
    monkeypatch.setattr(registry.get(SDK), "available", lambda: True)
    choice = registry.choose(_agent())
    assert (choice.runtime, choice.provider, choice.source) == (SDK, "anthropic", "definition")
    step = registry.choose(_agent(), {"runtime": BETA_API})
    assert (step.runtime, step.source) == (BETA_API, "step")


def test_an_sdk_choice_falls_back_with_reasons(monkeypatch):
    monkeypatch.setattr(registry.get(SDK), "available", lambda: True)
    choice = registry.choose(_agent(builtin_tools=["code_interpreter"]), {"runtime": SDK})
    assert choice.runtime == BETA_API and choice.requested == SDK
    assert any("code_interpreter" in r for r in choice.reasons)

    monkeypatch.setattr(registry.get(SDK), "available", lambda: False)
    choice = registry.choose(_agent(), {"runtime": SDK})
    assert choice.runtime == BETA_API and "not installed" in choice.reasons[0]


def test_the_default_setting_is_read_live(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "AGENT_RUNTIME_DEFAULT", SDK)
    monkeypatch.setattr(registry.get(SDK), "available", lambda: True)
    assert registry.choose(_agent()).runtime == SDK
    monkeypatch.setattr(settings, "AGENT_RUNTIME_DEFAULT", "nonsense")
    assert registry.choose(_agent()).runtime == BETA_API


# ── Definitions table ────────────────────────────────────────────────────────

def test_definitions_record_refresh_move_and_forget(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'defs.db'}")
    Base.metadata.create_all(engine, tables=[definitions.AgentDefinitionRecord.__table__])
    monkeypatch.setattr(definitions, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(definitions, "get", _REAL_GET)  # the autouse stub would hide the table

    row = definitions.record(AGENT_ID, "converter", model="mistral-medium-latest",
                             spec=definitions.spec_from_profile(PROFILE), version=3)
    assert (row["runtime"], row["provider"], row["origin"]) == (BETA_API, "mistral", "planner")
    assert row["spec"]["instructions"] == "Convert money."

    moved = definitions.set_runtime(AGENT_ID, SDK, "openai")
    assert (moved["runtime"], moved["provider"]) == (SDK, "openai")
    refreshed = definitions.record(AGENT_ID, "converter", model="mistral-large-latest", origin="backfill")
    assert (refreshed["runtime"], refreshed["provider"], refreshed["model"]) == (SDK, "openai", "mistral-large-latest")
    assert definitions.get(AGENT_ID)["runtime"] == SDK
    assert len(definitions.list_definitions()) == 1

    with pytest.raises(ValueError):
        definitions.set_runtime(AGENT_ID, "warp-drive")
    with pytest.raises(KeyError):
        definitions.set_runtime("missing", SDK)
    assert definitions.forget(AGENT_ID) is True and definitions.get(AGENT_ID) is None


# ── SDK runtime ──────────────────────────────────────────────────────────────

def test_tool_parameters_become_an_aliased_model():
    model = input_model("convert", PROFILE["tools"][0]["function"]["parameters"])
    value = model.model_validate({"amount": 3, "schema": "x", "extra": 1})
    assert value.model_dump(by_alias=True, exclude_none=True) == {"amount": 3.0, "schema": "x", "extra": 1}


def _scripted(*steps):
    import mistralai.agents as agents

    return agents.testing.ScriptedModel(list(steps))


def _run(runtime, agent, content="convert 3", **kwargs):
    calls = []

    async def execute_tool(name, arguments):
        calls.append((name, arguments))
        return {"converted": 3.3}

    outcome = asyncio.run(runtime.run(agent, content, step_id="s1", execute_tool=execute_tool, **kwargs))
    return outcome, calls


@needs_sdk
def test_sdk_runtime_answers_and_calls_tools_through_the_router():
    from mistralai.agents import testing

    runtime = SdkRuntime(model_override=_scripted(testing.call("convert", amount=3, schema="eur"),
                                                  testing.reply("3.3 USD")))
    outcome, calls = _run(runtime, _agent())
    assert isinstance(outcome, RunOutcome)
    assert (outcome.text, outcome.runtime, outcome.tool_rounds, outcome.hit_tool_limit) == ("3.3 USD", SDK, 1, False)
    assert calls == [("convert", {"amount": 3.0, "schema": "eur"})]
    assert outcome.trace["provider"] == "mistral" and outcome.trace["tool_calls"] == ["client.convert"]


@needs_sdk
def test_sdk_runtime_reports_the_round_budget_and_structured_output():
    from mistralai.agents import testing

    runtime = SdkRuntime(model_override=_scripted(*[testing.call("convert", amount=1)] * 3, testing.reply("x")))
    outcome, _ = _run(runtime, _agent(), max_tool_rounds=2)
    assert outcome.hit_tool_limit is True

    class Answer(BaseModel):
        amount: float

    runtime = SdkRuntime(model_override=_scripted(testing.reply('{"amount": 3.3}')))
    outcome, _ = _run(runtime, _agent(tools=[]), output_type=Answer)
    assert outcome.output == Answer(amount=3.3)


@needs_sdk
def test_sdk_runtime_raises_when_the_turn_fails():
    from mistralai.agents import testing

    runtime = SdkRuntime(model_override=_scripted(testing.call("not_a_tool", a=1)))
    with pytest.raises(RuntimeError, match="did not complete"):
        _run(runtime, _agent())


@needs_sdk
def test_each_workspace_key_gets_its_own_variable(monkeypatch):
    from app.agents_runtime import sdk

    monkeypatch.setenv("MISTRAL_API_KEY", "process-key")
    monkeypatch.setattr("app.dependencies.current_mistral_api_key", lambda: "process-key")
    assert sdk._key_env_var() == "MISTRAL_API_KEY"
    monkeypatch.setattr("app.dependencies.current_mistral_api_key", lambda: "workspace-key-123")
    name = sdk._key_env_var()
    assert name.startswith(KEY_ENV_PREFIX) and os.environ[name] == "workspace-key-123"
    built = SdkRuntime().build(_agent(), execute_tool=None)
    assert built.completion.api_key_env_var == name
    monkeypatch.delenv(name)


def test_worker_children_never_inherit_workspace_keys(monkeypatch):
    from app.services import mistral_worker

    seen = {}

    async def fake_exec(*args, env=None, **kwargs):
        seen.update(env)
        return SimpleNamespace(pid=1)

    monkeypatch.setenv(f"{KEY_ENV_PREFIX}ABC", "secret")
    monkeypatch.setattr(mistral_worker.asyncio, "create_subprocess_exec", fake_exec)
    spec = SimpleNamespace(deployment="d", workspace_id="w", files=[], workspace_name="W")
    asyncio.run(mistral_worker._spawn_worker("/tmp/wf", spec, "k"))
    assert f"{KEY_ENV_PREFIX}ABC" not in seen and seen["MISTRAL_API_KEY"] == "k"


# ── Contract: both runtimes, same inputs, same result shape ──────────────────

@needs_sdk
def test_both_runtimes_give_the_same_outcome_for_the_same_turn(monkeypatch):
    from mistralai.agents import testing

    from app.agents_runtime.beta_api import BetaApiRuntime
    from app.services.workflow_engine import agent_call

    def message(content, tool_calls=None):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])

    call = SimpleNamespace(id="c1", function=SimpleNamespace(name="convert", arguments='{"amount": 3}'))
    answers = iter([message("", [call]), message("3.3 USD")])

    async def fake_complete(client, agent_id, messages, step_id, **kwargs):
        kwargs["trace"]["model"] = "mistral-medium-latest"
        return next(answers)

    monkeypatch.setattr(agent_call, "complete", fake_complete)
    beta, beta_calls = _run(BetaApiRuntime(client_factory=lambda: object()), _agent())
    sdk, sdk_calls = _run(SdkRuntime(model_override=_scripted(testing.call("convert", amount=3),
                                                              testing.reply("3.3 USD"))), _agent())
    assert (beta.text, beta.tool_rounds, beta.hit_tool_limit) == (sdk.text, sdk.tool_rounds, sdk.hit_tool_limit)
    # JSON gives the hosted agent an int, the SDK's typed model a float: same value.
    assert [(n, {k: float(v) for k, v in a.items()}) for n, a in beta_calls] == \
        [(n, {k: float(v) for k, v in a.items()}) for n, a in sdk_calls] == [("convert", {"amount": 3.0})]
    assert {beta.runtime, sdk.runtime} == {BETA_API, SDK}


# ── Agent step wiring ────────────────────────────────────────────────────────

def _step():
    from app.services.workflow_engine.models import StepType, WorkflowStep

    return WorkflowStep(id="s1", type=StepType.AGENT, config={"agent_id": AGENT_ID})


def test_agent_steps_skip_all_runtime_work_on_the_default(monkeypatch):
    from app.services.workflow_engine import agent_call, step_runners

    monkeypatch.setattr(agent_call, "profile", lambda *a: pytest.fail("no profile read on the default runtime"))
    outcome = asyncio.run(step_runners._run_on_sdk_runtime(
        _step(), {}, AGENT_ID, "q", [{"role": "user", "content": "q"}], None, 5))
    assert outcome is None


@needs_sdk
def test_an_agent_step_set_to_sdk_runs_there(monkeypatch):
    from mistralai.agents import testing

    from app.services import tool_registry
    from app.services.workflow_engine import agent_call, step_runners

    monkeypatch.setattr(agent_call, "profile", lambda *a: PROFILE)
    monkeypatch.setattr(registry.get(SDK), "available", lambda: True)

    async def fake_execute(name, arguments):
        return {"converted": 3.3}

    monkeypatch.setattr(tool_registry, "execute_tool", fake_execute)
    registry.set_runtime_instance(SDK, SdkRuntime(model_override=_scripted(
        testing.call("convert", amount=3), testing.reply("3.3 USD"))))
    outcome = asyncio.run(step_runners._run_on_sdk_runtime(
        _step(), {"runtime": SDK}, AGENT_ID, "q", [{"role": "user", "content": "q"}], None, 5))
    assert outcome.text == "3.3 USD" and outcome.runtime == SDK

    # Files in the input: the agent runs Mistral-hosted instead.
    registry.set_runtime_instance(SDK, None)
    multimodal = [{"role": "user", "content": [{"type": "text", "text": "q"}]}]
    assert asyncio.run(step_runners._run_on_sdk_runtime(
        _step(), {"runtime": SDK}, AGENT_ID, "q", multimodal, None, 5)) is None


@needs_sdk
def test_an_sdk_failure_falls_back_only_before_any_tool_ran(monkeypatch):
    from app.services import tool_registry
    from app.services.workflow_engine import agent_call, step_runners

    monkeypatch.setattr(agent_call, "profile", lambda *a: PROFILE)

    async def fake_execute(name, arguments):
        return "ok"

    monkeypatch.setattr(tool_registry, "execute_tool", fake_execute)

    class Broken:
        name = SDK

        def __init__(self, call_tool):
            self.call_tool = call_tool

        def available(self):
            return True

        async def run(self, agent, content, *, execute_tool, **kwargs):
            if self.call_tool:
                await execute_tool("convert", {"amount": 1})
            raise RuntimeError("model unavailable")

    registry.set_runtime_instance(SDK, Broken(call_tool=False))
    assert asyncio.run(step_runners._run_on_sdk_runtime(
        _step(), {"runtime": SDK}, AGENT_ID, "q", [{"role": "user", "content": "q"}], None, 5)) is None

    registry.set_runtime_instance(SDK, Broken(call_tool=True))
    with pytest.raises(RuntimeError, match="model unavailable"):
        asyncio.run(step_runners._run_on_sdk_runtime(
            _step(), {"runtime": SDK}, AGENT_ID, "q", [{"role": "user", "content": "q"}], None, 5))
