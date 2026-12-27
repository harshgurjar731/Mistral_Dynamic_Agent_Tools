"""One plan of a customer-onboarding workflow ended with 39 errors from three causes:
blank timeouts nobody recognised, older activities put on the steps whose build failed,
and pricing and credit controls asked of a workflow that opens an account."""

import asyncio
import copy
from types import SimpleNamespace

import httpx
import pytest

from app.core import decision, model_speed
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.services.workflow_engine import failures


@pytest.fixture(autouse=True)
def _fresh():
    model_speed.reset()
    decision._slow_models.clear()
    yield
    model_speed.reset()
    decision._slow_models.clear()


# ── Timeouts without words ─────────────────────────────────────────────────


class Mistral:
    """``answers``: what each request gets, in order — an exception or a text."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []
        self.chat = SimpleNamespace(complete=self.complete)

    def complete(self, **kw):
        self.asked.append((kw["model"], kw.get("reasoning_effort"), kw["timeout_ms"]))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])


@pytest.fixture
def ask(monkeypatch):
    import app.llm_routes as routes

    monkeypatch.setattr(decision, "_served", lambda m, other: m)
    monkeypatch.setattr(routes, "route_for", lambda name: routes.ModelRoute(
        "x", "medium", "high", 1_800_000, None, "large"))
    return lambda client: asyncio.run(decision.decide(client, route="x", system="s", user="u", phase="spec authoring"))


def test_a_blank_timeout_is_a_timeout():
    assert str(httpx.ReadTimeout("")) == ""
    for e in (httpx.ReadTimeout(""), asyncio.TimeoutError(), TimeoutError(), Exception("The read operation timed out")):
        assert decision._is_timeout(e) and failures.is_transient(e) and failures.text_of(e).strip()
    assert "ReadTimeout" in failures.text_of(httpx.ReadTimeout("")) and failures.text_of("as it was") == "as it was"
    assert not decision._is_timeout(ValueError("")) and not failures.is_transient(ValueError(""))
    assert failures.text_of(None) == ""


def test_after_both_models_timed_out_the_first_is_asked_once_more(ask):
    client = Mistral(httpx.ReadTimeout(""), httpx.ReadTimeout(""), '{"ok": true}')
    assert ask(client) == '{"ok": true}'
    assert [m for m, _, _ in client.asked] == ["medium", "large", "medium"]
    _, effort, limit = client.asked[-1]
    assert effort is None and limit == decision.SECOND_TRY_TIMEOUT_MS


def test_a_request_never_answered_says_why_and_stops(ask):
    client = Mistral(*[httpx.ReadTimeout("") for _ in range(9)])
    with pytest.raises(decision.DecisionTimeout) as e:
        ask(client)
    assert len(client.asked) == 3
    assert "spec authoring" in str(e.value) and "did not answer" in str(e.value) and "again" in str(e.value)
    # Neither model was the faster one: the next request must not skip to the slower.
    assert not decision.model_is_slow("medium")
    client = Mistral('{"ok": 1}')
    ask(client)
    assert client.asked[0][0] == "medium"


def test_two_silent_models_do_not_push_each_other_out(ask):
    for _ in range(2):
        with pytest.raises(decision.DecisionTimeout):
            ask(Mistral(*[httpx.ReadTimeout("") for _ in range(3)]))
    client = Mistral('{"ok": 1}')
    ask(client)
    assert client.asked[0][0] == "medium"


def test_a_refusal_is_not_asked_again(ask):
    client = Mistral(ValueError("bad request"), ValueError("bad request"), '{"ok": 1}')
    with pytest.raises(ValueError):
        ask(client)
    assert len(client.asked) == 2


def test_a_server_that_cannot_be_reached_is_not_called_slow(ask):
    client = Mistral(*[httpx.ConnectTimeout("") for _ in range(4)])
    with pytest.raises(decision.DecisionTimeout) as e:
        ask(client)
    assert len(client.asked) == 2 and decision.server_unreachable(e.value)
    assert "again" not in str(e.value)


# ── A failed build ─────────────────────────────────────────────────────────

OLD = "validate_extracted_data_and_run_all_checks_in_code"


def _planned(unbuilt, **metadata):
    from app.layers.workflow import topology_layer as tl

    ctx = PipelineContext(query="x")
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="onboarding", capabilities=[
        CapabilitySpec(id="check", name="Check", kind="activity")])
    ctx.workflow_spec.inventory = {"activities": [{"name": OLD, "version": 4}]}
    planned = {"entry_step": "check", "steps": [{"id": "check", "type": "tool", "description": "", "next_steps": [],
                                                 "parallel_group": None, "config": {}, "hint": {"tool_name": OLD}}]}
    ctx.metadata.update({"activity_unbuilt": unbuilt, tl.PLANNED_TOPOLOGY_KEY: planned, **metadata})
    tl.StepTopologyLayer()._bind_planned(ctx, copy.deepcopy(planned))
    return ctx, ctx.workflow_spec.topology["steps"][0]["config"]


def test_an_older_activity_is_not_put_on_a_step_whose_build_failed():
    assert "tool_name" not in _planned(["check"])[1]


def test_the_plans_choice_is_kept_for_other_steps_and_a_build_that_worked_wins():
    assert _planned([])[1] == {"tool_name": OLD, "tool_version": 4}
    assert _planned(["check"], activity_bindings={"check": "new_check"})[1]["tool_name"] == "new_check"


def _validate(ctx):
    from app.layers.workflow.finalize_layers import WorkflowValidationLayer

    ctx.workflow_spec.dag = {"name": "onboarding", "entry_step": "check", "steps": ctx.workflow_spec.topology["steps"]}

    async def done(c):
        return c

    asyncio.run(WorkflowValidationLayer().process(ctx, done))
    import json

    event = [e for e in ctx.events if e.event == "validation"][-1]
    return json.loads(event.data) if isinstance(event.data, str) else event.data


def test_a_failed_build_is_one_error_that_says_why():
    why = {"severity": "error", "code": "activity.unbuilt", "step_id": "check", "field": "tool_name",
           "message": "No activity could be built for 'Check': Mistral did not answer in 700s"}
    ctx, _ = _planned(["check"], build_issues=[why])
    found = _validate(ctx)
    errors = [i for i in found["issues"] if i["severity"] == "error"]
    assert [i["code"] for i in errors] == ["activity.unbuilt"] and found["valid"] is False
    assert found["error_count"] == 1
    # Without a failed build, a step that names no activity is still an error.
    ctx, _ = _planned([])
    ctx.workflow_spec.topology["steps"][0]["config"] = {}
    assert "tool.missing_name" in [i["code"] for i in _validate(ctx)["issues"]]


# ── Process controls ───────────────────────────────────────────────────────


def _coverage(performed, monkeypatch, blocking=True, second_document=False):
    from app.config import settings
    from app.layers.workflow.finalize_layers import _process_coverage
    from app.process import pipeline

    monkeypatch.setattr(settings, "PROCESS_COVERAGE_BLOCKING", blocking)
    names = ["customer", "pricing", "enter", "validate", "confirm"]
    refs = {f"stage:{n}": {"document_id": 1} for n in names}
    stages = [{"id": n, "_ref": f"stage:{n}", "controls": [f"ctl_{n}"]} for n in names]
    if second_document:
        stages.insert(2, {"id": "billing", "_ref": "stage:billing", "controls": ["ctl_billing"]})
        refs["stage:billing"] = {"document_id": 2}
    pc = {"enabled": True, "mode": "uploaded", "documents": [{"id": 1}], "refs": refs, "stages": stages, "controls": [
        {"id": s["controls"][0], "_ref": f"control:{s['id']}", "mandatory": True, "applies_to": [s["id"]]}
        for s in stages]}
    ctx = PipelineContext(query="x")
    ctx.metadata.update({pipeline.CONTEXT_KEY: pc, pipeline.USAGE_KEY: {}})
    ctx.workflow_spec = WorkflowSpec(goal="g", capabilities=[
        CapabilitySpec(id=f"do_{n}", process_stage=n) for n in performed])
    issues = _process_coverage(ctx, "workflow_validation", {f"do_{n}" for n in performed})
    return {i["message"].split("'ctl_")[1].split("'")[0]: i["severity"] for i in issues}


def test_only_a_stage_the_workflow_skips_blocks_it(monkeypatch):
    assert _coverage(["customer"], monkeypatch) == dict.fromkeys(["pricing", "enter", "validate", "confirm"], "warning")
    assert _coverage(["enter", "confirm"], monkeypatch) == {
        "customer": "warning", "pricing": "warning", "validate": "error"}
    assert set(_coverage([], monkeypatch).values()) == {"warning"}
    assert _coverage(["enter", "confirm"], monkeypatch, blocking=False)["validate"] == "warning"


def test_stages_of_another_document_are_not_between(monkeypatch):
    assert _coverage(["pricing", "enter"], monkeypatch, second_document=True)["billing"] == "warning"
