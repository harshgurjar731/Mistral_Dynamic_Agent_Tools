"""An o2c_load_reference_data run failed because Mistral's moderation check could not run.

The step had no agent, so it ran as a temporary one, whose single call was never
tried again. Now a step with nothing to run stops the run before its first step,
and a temporary agent's call is sent once more after a passing error.
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

MODERATION_DOWN = (
    'API error occurred: Status 500. Body: {"object":"Error","message":"Request blocked due to error in '
    'guardrail evaluation and block_on_error is set to True.","type":"invalid_request_error","code":3201}')


def _agent_step(step_id="read", **config):
    return WorkflowStep(id=step_id, type=StepType.AGENT, next_steps=[],
                        config={"query_template": "Read it", **config})


# ── 1. A step with no agent ──────────────────────────────────────────────────


@pytest.mark.parametrize("config, lacking", [
    ({}, True), ({"agent_id": ""}, True), ({"agent_id": "  "}, True),
    ({"agent_id": "ag_1"}, False), ({"model": "mistral-medium-latest"}, False),
    ({"instructions": "Read the file"}, False)])
def test_which_agent_steps_have_nothing_to_run(config, lacking):
    from app.services.workflow_engine.validation import lacks_agent

    assert lacks_agent(_agent_step(**config)) is lacking


def _run(monkeypatch, steps):
    from app.services.workflow_engine import engine, run_history

    definition = WorkflowDefinition(name="load_reference", description="", entry_step=steps[0].id, steps=steps)
    ran = []

    async def _noop(run):
        return None

    async def run_step(step, variables):
        from app.services.workflow_engine.models import StepResult

        ran.append(step.id)
        return StepResult(step_id=step.id, status="completed", output={"ok": True})

    monkeypatch.setattr(engine, "get_workflow", lambda name: definition)
    monkeypatch.setattr(engine, "run_step", run_step)
    monkeypatch.setattr(run_history, "record", _noop)
    run = asyncio.run(engine.execute_workflow("load_reference", {}, wait_for_result=True))
    return run, ran


def test_the_run_stops_before_its_first_step_and_names_the_step(monkeypatch):
    first = WorkflowStep(id="parse", type=StepType.TRANSFORM, next_steps=["read"], config={})
    run, ran = _run(monkeypatch, [first, _agent_step()])
    assert run.status.value == "FAILED" and ran == []
    assert run.result["failed_step"] == "read" and run.result["unbound_steps"] == ["read"]
    assert "No agent is assigned to step 'read'" in run.result["error"]
    assert [(r.step_id, r.status) for r in run.step_results] == [("read", "failed")]


@pytest.mark.parametrize("config", [{"agent_id": "ag_1"}, {"model": "mistral-medium-latest"}])
def test_a_step_with_an_agent_or_an_inline_model_still_runs(monkeypatch, config):
    run, ran = _run(monkeypatch, [_agent_step(**config)])
    assert run.status.value == "COMPLETED" and ran == ["read"]


def test_a_published_step_without_an_agent_fails_without_making_one(monkeypatch):
    from app.services import orchestrator_service
    from app.services.workflow_engine import failures, step_runners

    async def orchestrate(**kw):
        raise AssertionError("no temporary agent may be made")

    monkeypatch.setattr(orchestrator_service, "orchestrate", orchestrate)
    result = asyncio.run(step_runners.run_agent_step(_agent_step(), {}))
    assert result.status == "failed" and "No agent is assigned" in result.error
    # The workflow's fault, not the service's: never retried as a passing error.
    assert failures.kind(result.error, "agent") == failures.DESIGN


# ── 2. A temporary agent's call ──────────────────────────────────────────────


def _answer():
    return SimpleNamespace(conversation_id="lconv_c1", outputs=[
        SimpleNamespace(type="message.output", role="assistant", content="done")])


def _handle(monkeypatch, errors, *, temporary=True):
    """Run the JSON path with a client whose first ``start`` calls raise ``errors``."""
    from app.layers import execution_layer
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(agent_call, "TRANSIENT_WAIT", 0)
    pending, calls = list(errors), []

    def start(**kw):
        calls.append(kw)
        if pending:
            raise Exception(pending.pop(0))
        return _answer()

    client = SimpleNamespace(beta=SimpleNamespace(conversations=SimpleNamespace(start=start)))
    ctx = execution_layer.PipelineContext(query="Read it", client=client, cleanup_agent=temporary)
    ctx.created_agent_id = "local_a1"
    error = None
    try:
        asyncio.run(execution_layer.ExecutionLayer()._handle_json(ctx, client, "local_a1"))
    except Exception as e:  # noqa: BLE001
        error = str(e)
    return ctx, calls, error


def test_a_moderation_outage_is_tried_once_more(monkeypatch):
    ctx, calls, error = _handle(monkeypatch, [MODERATION_DOWN])
    assert error is None and len(calls) == 2 and ctx.response_text == "done"
    assert calls[0] == calls[1]


def test_a_second_outage_is_reported(monkeypatch):
    _, calls, error = _handle(monkeypatch, [MODERATION_DOWN, MODERATION_DOWN])
    assert len(calls) == 2 and "code\":3201" in error


@pytest.mark.parametrize("refusal", [
    'Status 403. Body: {"message":"Request blocked by guardrail policy","pii":0.87}',
    'Status 400. Body: {"message":"bad request"}'])
def test_a_refusal_is_not_tried_again(monkeypatch, refusal):
    _, calls, error = _handle(monkeypatch, [refusal])
    assert len(calls) == 1 and error == refusal


def test_a_kept_agent_is_called_as_before(monkeypatch):
    _, calls, error = _handle(monkeypatch, [MODERATION_DOWN], temporary=False)
    assert len(calls) == 1 and error


@pytest.mark.parametrize("conversation_id, sent", [("lconv_c1", 2), ("conv_on_mistral", 1)])
def test_tool_results_are_sent_again_but_tools_run_once(monkeypatch, conversation_id, sent):
    """Only for a conversation kept here: one on Mistral may already hold the results."""
    from app.layers import execution_layer
    from app.services.workflow_engine import agent_call

    monkeypatch.setattr(agent_call, "TRANSIENT_WAIT", 0)
    tools, appended = [], []

    async def execute(call):
        tools.append(call)
        return {"type": "function.result", "tool_call_id": "t1", "result": "42"}

    def append(**kw):
        appended.append(kw)
        if len(appended) == 1:
            raise Exception(MODERATION_DOWN)
        return _answer()

    monkeypatch.setattr(execution_layer, "_execute_tool_call", execute)
    client = SimpleNamespace(beta=SimpleNamespace(conversations=SimpleNamespace(append=append)))
    asked = SimpleNamespace(outputs=[SimpleNamespace(type="function.call", name="look_up")])
    try:
        asyncio.run(execution_layer._process_tool_calls_parallel(client, asked, conversation_id, 3, retry=True))
    except Exception as e:  # noqa: BLE001
        assert "3201" in str(e) and sent == 1
    assert len(appended) == sent and len(tools) == 1


# ── 3. The builder's test runs ───────────────────────────────────────────────


def test_a_missing_agent_is_reported_not_handed_to_the_ai_repair(monkeypatch):
    from app.layers.workflow import verify_layers as vl
    from app.services.workflow_engine.models import StepResult
    from app.services.workflow_engine.validation import missing_agent_message
    from tests.test_resilient_runs import _verify

    message = missing_agent_message(["draft"])
    stopped = SimpleNamespace(status="FAILED", variables={},
                              result={"error": message, "failed_step": "draft", "unbound_steps": ["draft"]},
                              step_results=[StepResult(step_id="draft", status="failed", error=message)])
    ctx, log = _verify(monkeypatch, [stopped])
    result = asyncio.run(vl.run_verification(ctx, "workflow_dry_run"))
    assert result["passed"] is False and log["runs"] == 1 and log["repairs"] == []
    assert "no agent is assigned to draft" in result["rounds"][-1]["note"]
    assert any("No agent is assigned" in p for p in result["scenarios"][0]["problems"])
