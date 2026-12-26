"""A failed run carries on from the step it stopped at, without running again what passed."""

import asyncio
import json
import sys
import types

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.gateway import idempotency
from app.gateway.context import RESUMED_RUN_KEY, CallContext
from app.services.workflow_engine import engine, executions, resume, run_history
from app.services.workflow_engine.models import (StepResult, StepType, WorkflowDefinition, WorkflowRun, WorkflowStatus,
                                                 WorkflowStep)
from tests._platform_db import create_tables


def _step(sid, nxt=None, *, type=StepType.TRANSFORM, group=None, **config):
    return WorkflowStep(id=sid, type=type, next_steps=[nxt] if nxt else [], parallel_group=group,
                        config={"transform_code": sid, **config})


def _definition(**changes):
    steps = [_step("first", "left"), _step("left", "last", group="g"), _step("right", "last", group="g"),
             _step("last")]
    for s in steps:
        s.config.update(changes.get(s.id, {}))
    return WorkflowDefinition(name="wf", entry_step="first", steps=steps)


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The engine on a real database, with steps that record their calls and fail on request."""
    db = create_engine(f"sqlite:///{tmp_path / 'p.db'}", connect_args={"check_same_thread": False})
    create_tables(db)
    maker = sessionmaker(bind=db)
    monkeypatch.setattr(run_history, "SessionLocal", maker)
    monkeypatch.setattr(resume, "SessionLocal", maker)
    monkeypatch.setattr(engine, "_execution_store", {})
    w = types.SimpleNamespace(definition=_definition(), calls=[], seen={}, fail=set(), maker=maker, during=None)

    async def run_step(step, variables):
        w.calls.append(step.id)
        w.seen[step.id] = dict(variables)
        if w.during:
            w.during(step.id)
        if step.id in w.fail:
            return StepResult(step_id=step.id, status="failed", error=f"{step.id} broke")
        return StepResult(step_id=step.id, status="completed", output={f"{step.id}_value": step.id})

    async def not_on_mistral(execution_id):
        raise RuntimeError("404")

    async def ready(workflow):
        return None

    from app.routes import workflows as routes

    monkeypatch.setattr(engine, "run_step", run_step)
    monkeypatch.setattr(engine, "get_workflow", lambda name: w.definition.model_copy(deep=True))
    monkeypatch.setattr(engine, "_visible_names", lambda: None)
    monkeypatch.setattr(executions, "_mistral_execution", not_on_mistral)
    monkeypatch.setattr(routes, "_require_prerequisites", ready)
    return w


async def _finish(execution_id):
    for _ in range(400):
        run = engine.get_execution(execution_id)
        if run and run.status != WorkflowStatus.RUNNING and run.end_time:
            return run
        await asyncio.sleep(0.01)
    raise AssertionError("the resumed run did not end")


def _fail_then_resume(w, *fail, between=lambda: None):
    async def go():
        w.fail = set(fail)
        first = await engine.execute_workflow("wf", {"customer": "C01"}, use_draft=True)
        assert first.status == WorkflowStatus.FAILED
        engine._execution_store.clear()          # as after a restart: only the record is left
        w.calls.clear()
        w.fail = set()
        between()
        out = await resume.start(first.execution_id)
        return first, out, await _finish(out["execution_id"])
    return asyncio.run(go())


# ── Local runs ────────────────────────────────────────────────────────────────


def test_a_resumed_run_starts_at_the_failed_step_with_everything_before_it(world):
    first, out, run = _fail_then_resume(world, "last")
    assert world.calls == ["last"]
    assert run.status == WorkflowStatus.COMPLETED and run.result == {"last_value": "last"}
    given = world.seen["last"]
    assert given["customer"] == "C01" and given["step_right_output"] == {"right_value": "right"}
    assert given["_as_of"] == first.variables["_as_of"], "the run keeps its own 'now'"
    assert given[RESUMED_RUN_KEY]["run"] == first.execution_id
    assert out["reused_steps"] == ["first", "left", "right"]
    assert [(r.step_id, r.reused) for r in run.step_results] == [
        ("first", True), ("left", True), ("right", True), ("last", False)]


@pytest.mark.parametrize("broken, kept", [("left", "right"), ("right", "left")])
def test_only_the_failed_branch_of_a_parallel_group_runs_again(world, broken, kept):
    _, out, run = _fail_then_resume(world, broken)
    assert world.calls == [broken, "last"]
    assert f"{kept}_value" not in world.seen[broken], "branches never see each other's output"
    assert world.seen["last"][f"step_{kept}_output"] == {f"{kept}_value": kept}
    assert run.status == WorkflowStatus.COMPLETED


def test_the_links_show_on_both_runs_and_a_run_is_resumed_once(world):
    first, out, _ = _fail_then_resume(world, "last")

    async def go():
        return (await executions.fetch_execution(first.execution_id),
                await executions.fetch_execution(out["execution_id"]), await resume.preview(first.execution_id))

    old, new, again = asyncio.run(go())
    assert old.resumed_as == out["execution_id"] and new.resumed_from == first.execution_id
    assert [s.attributes.get("reused", False) for s in new.steps] == [True, True, True, False]
    assert again["available"] is False and "already" in again["reason"]


def test_a_second_failure_is_resumed_from_the_second_run_and_keeps_the_first_runs_ledger(world):
    async def go():
        world.fail = {"left"}
        one = await engine.execute_workflow("wf", {}, use_draft=True)
        world.fail = {"last"}
        two = await _finish((await resume.start(one.execution_id))["execution_id"])
        assert two.status == WorkflowStatus.FAILED
        world.fail = set()
        world.calls.clear()
        three = await _finish((await resume.start(two.execution_id))["execution_id"])
        return one, two, three

    one, two, three = asyncio.run(go())
    assert world.calls == ["last"] and three.status == WorkflowStatus.COMPLETED
    assert three.resumed_from == two.execution_id and three.root_execution_id == one.execution_id
    assert world.seen["last"][RESUMED_RUN_KEY]["run"] == one.execution_id


def test_the_failed_step_may_be_fixed_but_a_passed_one_may_not_change(world):
    _fail_then_resume(world, "last", between=lambda: setattr(world, "definition", _definition(last={"fixed": 1})))
    assert world.calls == ["last"]
    with pytest.raises(resume.ResumeUnavailable, match="'first' changed"):
        _fail_then_resume(world, "last", between=lambda: setattr(world, "definition", _definition(first={"x": 1})))
    assert world.calls == [], "nothing ran"


def test_progress_is_saved_after_every_step(world):
    saved = {}

    def during(step_id):
        with world.maker() as db:
            row = db.query(run_history.LocalExecution).first()
            saved[step_id] = [r["step_id"] for r in json.loads(row.payload)["step_results"]
                              if r["status"] == "completed"]

    world.during = during
    asyncio.run(engine.execute_workflow("wf", {}, use_draft=True))
    assert saved["left"] == ["first"] and saved["last"] == ["first", "left", "right"]


def test_a_large_run_can_still_be_resumed(world, monkeypatch):
    monkeypatch.setattr(run_history, "_MAX_PAYLOAD", 10)
    _fail_then_resume(world, "left")
    assert world.calls == ["left", "last"], "the branch that passed keeps its output when the record is trimmed"


def test_a_run_that_stopped_before_its_first_step_has_nothing_to_resume():
    run = WorkflowRun(execution_id="e", workflow_name="wf", status=WorkflowStatus.FAILED,
                      result={"error": "Blocked by rule"})
    with pytest.raises(resume.ResumeUnavailable, match="nothing to carry on from"):
        resume.plan_local(run, resume.step_index(_definition()))


def test_a_run_stopped_between_steps_goes_on_with_the_branch_its_condition_chose():
    definition = WorkflowDefinition(name="wf", entry_step="route", steps=[
        _step("route", type=StepType.CONDITION), _step("yes"), _step("no")])
    run = WorkflowRun(execution_id="e", workflow_name="wf", status=WorkflowStatus.TERMINATED, step_results=[
        StepResult(step_id="route", status="completed", output={"next_step": "no"})])
    assert resume.plan_local(run, resume.step_index(definition)).step_id == "no"


def test_a_completed_run_is_not_resumable(world):
    async def go():
        run = await engine.execute_workflow("wf", {}, use_draft=True)
        return await resume.preview(run.execution_id)

    assert asyncio.run(go())["available"] is False


# ── Runs on Mistral ───────────────────────────────────────────────────────────


def _history(*events, input=None):
    """Decoded history events as Mistral returned them on 2026-12-26, less the fields not read."""
    out = [{"eventId": "1", "eventType": "EVENT_TYPE_WORKFLOW_EXECUTION_STARTED",
            "workflowExecutionStartedEventAttributes": {"input": {"payloads": [input or {"variables": {}}]}}}]
    ids = {}
    for kind, step, value in events:
        eid = str(len(out) + 1)
        if kind == "SCHEDULED":
            ids[step] = eid
            attrs = {"activityType": {"name": f"run_wf_{step}"}, "input": {"payloads": [value]}}
        else:
            attrs = {"scheduledEventId": ids[step], "result": {"payloads": [value]}}
        out.append({"eventId": eid, "eventType": f"EVENT_TYPE_ACTIVITY_TASK_{kind}",
                    f"activityTask{kind.title()}EventAttributes": attrs})
    return out


FIRST = [("SCHEDULED", "first", {"c": 1}), ("COMPLETED", "first", {"first_value": '{"kept": "as text"}'})]
AFTER_FIRST = {"c": 1, "step_first_output": {"first_value": '{"kept": "as text"}'}, "first_value": '{"kept": "as text"}'}


def _plan(events, definition=None):
    index = resume.step_index(definition or _definition())
    return resume.plan_from_history(events, execution_id="m1", workflow_name="wf", index=index, then=index)


def test_the_history_gives_the_failed_branch_and_the_one_that_passed():
    plan = _plan(_history(*FIRST, ("SCHEDULED", "left", AFTER_FIRST), ("SCHEDULED", "right", AFTER_FIRST),
                          ("COMPLETED", "left", {"left_value": 1}), ("FAILED", "right", None)))
    assert plan.step_id == "right" and plan.group_done == {"left": {"left_value": 1}}
    assert plan.completed == ["first", "left"]
    assert plan.variables == AFTER_FIRST, "exactly what the step was given: text stays text"
    assert plan.root_execution_id == "m1"


def test_a_run_waiting_for_a_review_resumes_at_the_review():
    definition = WorkflowDefinition(name="wf", entry_step="first", steps=[
        _step("first", "check"), _step("check", type=StepType.HUMAN_REVIEW)])
    plan = _plan(_history(*FIRST, ("SCHEDULED", "check", AFTER_FIRST), ("COMPLETED", "check", {"review_id": 1})),
                 definition)
    assert plan.step_id == "check" and plan.completed == ["first"]


def test_a_run_stopped_between_steps_goes_on_with_the_next():
    plan = _plan(_history(*FIRST))
    assert plan.step_id == "left" and plan.completed == ["first"] and plan.group_done == {}
    assert plan.variables == AFTER_FIRST


def test_a_resumed_run_that_fails_again_remembers_the_whole_chain():
    mark = {"run": "m0", "at": "2026-12-26T10:00:00+00:00"}
    given = {"step_id": "right", "completed": ["first", "left"], "group_done": {"left": {"left_value": 1}},
             "variables": {**AFTER_FIRST, RESUMED_RUN_KEY: mark}}
    # It failed in the same group …
    plan = _plan(_history(("SCHEDULED", "right", given["variables"]), ("FAILED", "right", None),
                          input={"variables": None, "resume": given}))
    assert (plan.step_id, plan.completed, plan.group_done) == ("right", ["first", "left"], {"left": {"left_value": 1}})
    assert plan.root_execution_id == "m0" and RESUMED_RUN_KEY not in plan.variables
    # … or never got to run anything.
    plan = _plan(_history(input={"variables": None, "resume": given}))
    assert (plan.step_id, plan.group_done, plan.root_execution_id) == ("right", {"left": {"left_value": 1}}, "m0")


def test_a_mistral_run_of_an_unrecorded_version_resumes_with_a_warning():
    index = resume.step_index(_definition())
    plan = resume.plan_from_history(_history(*FIRST), execution_id="m1", workflow_name="wf", index=index)
    assert len(resume.check_unchanged(plan, index)) == 1
    del index["first"]
    with pytest.raises(resume.ResumeUnavailable, match="no longer has The step 'first'|no longer has"):
        resume.check_unchanged(plan, index)


def test_a_failed_start_on_mistral_leaves_the_run_resumable(world, monkeypatch):
    plan = _plan(_history(*FIRST))

    async def prepare(execution_id):
        return plan, []

    async def down(*a, **k):
        raise RuntimeError("Mistral API returned 503")

    from app.routes import workflows as routes

    monkeypatch.setattr(resume, "_prepare", prepare)
    monkeypatch.setattr(routes, "mistral_execute", down)
    with pytest.raises(RuntimeError, match="503"):
        asyncio.run(resume.start("m1"))
    assert resume.links("m1")["resumed_as"] is None
    resume._claim(plan)                          # the claim was dropped: this does not raise
    with pytest.raises(resume.ResumeUnavailable, match="already"):
        resume._claim(plan)


# ── The compiled module ───────────────────────────────────────────────────────


def _compiled(monkeypatch, definition):
    """The generated workflow class, with the SDK replaced by pass-through decorators."""
    from app.services.mistral_workflows_compiler import compile_workflow_to_python

    calls = []

    async def run_step(step, variables):
        calls.append((step.id, dict(variables)))
        return StepResult(step_id=step.id, status="completed", output={f"{step.id}_value": 1})

    def through(*a, **k):
        return a[0] if a and callable(a[0]) else (lambda f: f)

    wf = types.SimpleNamespace(define=through, signal=through, query=through, entrypoint=through,
                               now=lambda: None)
    sdk = types.ModuleType("mistralai.workflows")
    sdk.workflow, sdk.activity = wf, through
    parent = types.ModuleType("mistralai")
    parent.workflows = sdk
    code = compile_workflow_to_python(definition)
    assert resume.MODULE_MARKER in code
    module = types.ModuleType("compiled")
    module.__file__ = __file__
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "mistralai", parent)
        m.setitem(sys.modules, "mistralai.workflows", sdk)
        exec(compile(code, "compiled", "exec"), module.__dict__)
    module.run_step = run_step
    cls = next(v for v in vars(module).values() if isinstance(v, type) and hasattr(v, "get_progress"))
    return module, cls, calls


def test_the_compiled_workflow_starts_at_the_step_and_reuses_the_branch(monkeypatch):
    module, cls, calls = _compiled(monkeypatch, _definition())
    value = {"variables": None, "resume": {
        "step_id": "right", "completed": ["first", "left"], "group_done": {"left": {"left_value": 7}},
        "variables": AFTER_FIRST}}
    flow = cls()
    out = asyncio.run(flow.run(module.DynamicInput.model_validate(value)))
    assert [c[0] for c in calls] == ["right", "last"]
    assert calls[0][1] == AFTER_FIRST and calls[1][1]["step_left_output"] == {"left_value": 7}
    assert set(out) == {"first", "left", "right", "last"}
    assert flow.get_progress().count("left") == 1

    calls.clear()                                # an ordinary run is as before
    asyncio.run(cls().run(module.DynamicInput(variables={"c": 1})))
    assert [c[0] for c in calls] == ["first", "left", "right", "last"]


def test_a_module_published_before_resuming_says_to_publish_again(world, monkeypatch):
    plan = _plan(_history(*FIRST))

    async def refused(*a, **k):                  # Mistral's answer on 2026-12-26
        raise RuntimeError('Mistral API returned 422: {"code":"WF_1002","detail":[{"loc":[],"msg":"Input validation '
                           'failed: variables: None is not of type \'object\'","type":"WF_1002"}]}')

    from app.routes import workflows as routes

    monkeypatch.setattr(routes, "mistral_execute", refused)
    with pytest.raises(resume.ResumeUnavailable, match="Publish it again"):
        asyncio.run(resume._start_on_mistral(plan))


# ── Writes ────────────────────────────────────────────────────────────────────


@pytest.fixture
def ledger(monkeypatch, world):
    monkeypatch.setattr(idempotency, "SessionLocal", world.maker)


def _begin(ctx, args="a"):
    key = idempotency.derive_key(ctx, "DB.insert")
    return key, idempotency.begin(key, workspace_id=None, op_ref="DB.insert", args_digest=args, timeout_ms=1000,
                                  resumed_at=ctx.resumed_at)


def _ctx(run, **k):
    return CallContext(workspace_id=None, workflow="wf", run_id=run, step_id="s", **k)


def test_a_write_the_failed_step_had_applied_is_not_applied_again(ledger):
    key, claim = _begin(_ctx("r1"))
    assert claim.action == "execute"
    idempotency.complete(key, {"status": "success", "data": 1})
    assert _begin(_ctx("r2", ledger_run_id="r1", resumed_at="2099-01-01T00:00:00+00:00"))[1].action == "replay"
    assert _begin(_ctx("r3"))[1].action == "execute", "an unrelated run writes for itself"


def test_a_permanent_failure_is_tried_again_after_the_resume_but_not_within_it(ledger):
    key, _ = _begin(_ctx("r1"))
    idempotency.complete(key, {"status": "error", "error_type": "x", "retryable": False})
    assert _begin(_ctx("r1"))[1].action == "failed"
    after = _ctx("r2", ledger_run_id="r1", resumed_at="2099-01-01T00:00:00+00:00")
    assert _begin(after)[1].action == "execute"
    idempotency.complete(key, {"status": "error", "error_type": "x", "retryable": False})
    now_in = _ctx("r2", ledger_run_id="r1", resumed_at="2000-01-01T00:00:00+00:00")
    assert _begin(now_in)[1].action == "failed"


def test_steps_on_the_worker_and_in_resumed_runs_know_whose_ledger_to_use(monkeypatch):
    from app import gateway
    from app.gateway import tokens
    from app.observability import tracing
    from app.services.workflow_engine import step_runners

    got = {}

    async def inner(step, variables):
        got["ctx"], got["variables"] = gateway.current(), variables
        return StepResult(step_id=step.id, status="completed")

    monkeypatch.setattr(step_runners, "_run_step", inner)
    monkeypatch.setattr(tracing, "temporal_activity_info", lambda: {"execution_id": "m2", "workflow_type": "wf"})
    asyncio.run(step_runners.run_step(_step("s"), {"a": 1}))
    ctx = got["ctx"]
    assert (ctx.run_id, ctx.step_id, ctx.workflow, ctx.actor) == ("m2", "s", "wf", "workflow")
    assert idempotency.derive_key(ctx, "DB.insert"), "a write on the worker has a ledger key"

    mark = {"run": "m1", "at": "2026-12-26T10:00:00+00:00"}
    asyncio.run(step_runners.run_step(_step("s"), {"a": 1, RESUMED_RUN_KEY: mark}))
    assert got["variables"] == {"a": 1}, "the step never sees the marker"
    assert (got["ctx"].run_id, got["ctx"].ledger_run_id) == ("m2", "m1")
    assert idempotency.derive_key(got["ctx"], "DB.insert") == idempotency.derive_key(ctx.__class__(
        workspace_id=ctx.workspace_id, workflow="wf", run_id="m1", step_id="s"), "DB.insert")
    # Code in the runner reaches the gateway with a token: it carries the same.
    back, _ = tokens.context_from_claims(tokens.verify(tokens.for_call(got["ctx"], {})))
    assert (back.ledger_run_id, back.resumed_at) == ("m1", mark["at"])
    assert gateway.current().run_id is None


# ── The API ───────────────────────────────────────────────────────────────────


def test_the_resume_endpoints(world):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth.setup import register_scoped_models
    from app.database import Base
    from app.routes.executions import router

    register_scoped_models()
    assert {"run_resumes", "published_steps"} <= set(Base.metadata.tables)
    world.fail = {"last"}
    failed = asyncio.run(engine.execute_workflow("wf", {}, use_draft=True)).execution_id
    world.fail = set()
    app = FastAPI()
    app.include_router(router, prefix="/api")
    with TestClient(app) as api:
        url = f"/api/workflows/executions/{failed}/resume"
        assert api.get(url).json() == {"available": True, "reason": None, "step_id": "last",
                                       "reused_steps": ["first", "left", "right"], "warnings": []}
        started = api.post(url)
        assert started.status_code == 200 and started.json()["resumed_from"] == failed
        again = api.post(url)
        assert again.status_code == 409 and "already been resumed" in again.json()["detail"]
        assert api.post("/api/workflows/executions/nope/resume").status_code == 404
