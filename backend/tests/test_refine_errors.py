"""Refine with AI: every turn answers, the answer names the real cause, and a fix is
tried on the step that failed before it is proposed."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.core import decision
from app.services import workflow_revision_service as svc
from app.services.workflow_engine.models import WorkflowDefinition
from app.workflow_revisions import fix_plan, problems, proof, store, turn_log
from tests.test_workflow_revisions import _activity_flow, _fake_model, _run, env  # noqa: F401 — fixture

EDIT = {"understood": True, "summary": "Describes the report.", "reasoning": "r", "operations": [
    {"op": "update_step", "step_id": "report", "changes": {"description": "Write it"}, "reason": "asked"}]}


class Queue:
    id = "run-12345678"

    def __init__(self):
        self.events = []

    def put_nowait(self, sse):
        self.events.append(sse)

    def names(self):
        return [e.event for e in self.events]


def _failing(monkeypatch, error):
    async def decide(*a, **kw):
        raise error

    _fake_model(monkeypatch, {})
    monkeypatch.setattr(decision, "decide", decide)


# ── Every turn is answered ──────────────────────────────────────────────────


def test_a_refused_model_is_answered_in_the_conversation(env, monkeypatch):  # noqa: F811
    _failing(monkeypatch, decision.DecisionAccessDenied("Mistral refused the request (billing): limit reached"))
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report"))
    assert rev["status"] == "failed" and rev["problem"]["kind"] == "model_access"
    assert "limit reached" in rev["problem"]["message"] and rev["problem"]["retry"] is False
    listed = _run(svc.list_revisions("claim_flow"))
    assert [r["id"] for r in listed] == [rev["id"]], "the turn is in the conversation"


def test_an_unreachable_model_is_answered(env, monkeypatch):  # noqa: F811
    async def still_down(client, **kw):
        return False

    _failing(monkeypatch, ConnectionRefusedError("connection refused"))
    monkeypatch.setattr(decision, "wait_for_server", still_down)
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report"))
    assert rev["problem"]["kind"] == "model_unreachable" and "refused" in rev["problem"]["message"]


@pytest.mark.parametrize("error, kind", [
    (decision.DecisionTimeout("no answer in 120s"), "model_timeout"),
    (decision.DecisionRateLimited("rate limited after 5 attempts"), "model_rate_limited"),
    (RuntimeError("Status 422: bad schema"), "model_error"),
])
def test_the_reason_a_model_gave_no_answer_is_named(env, monkeypatch, error, kind):  # noqa: F811
    _failing(monkeypatch, error)
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report"))
    assert rev["problem"]["kind"] == kind and str(error) in rev["problem"]["message"]


def test_a_crash_is_answered_with_its_error_and_log(env, monkeypatch):  # noqa: F811
    from app.workflow_revisions import diff

    def broken(*a):
        raise KeyError("next_steps")

    _fake_model(monkeypatch, EDIT)
    monkeypatch.setattr(diff, "diff_definitions", broken)
    queue = Queue()
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report", event_queue=queue))
    assert rev["status"] == "failed" and rev["problem"]["kind"] == "internal"
    assert "Compare" in rev["problem"]["message"] and "KeyError" in rev["problem"]["message"]
    assert any(r["level"] == "error" and "KeyError" in r["message"] for r in rev["log"])
    assert [t["error"] for t in rev["trace"] if t["state"] == "failed"] == ["'next_steps'"]
    assert "layer" in queue.names(), "the run still streams live"


def test_a_stopped_turn_is_recorded(env, monkeypatch):  # noqa: F811
    async def slow(*a, **kw):
        await asyncio.sleep(30)

    _fake_model(monkeypatch, {})
    monkeypatch.setattr(decision, "decide", slow)

    async def go():
        task = asyncio.create_task(svc.propose(None, "claim_flow", instruction="Describe the report"))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(go())
    [rev] = store.list_revisions("claim_flow")
    assert rev["status"] == "failed" and rev["problem"]["kind"] == "stopped"


def test_the_log_says_what_happened_and_warnings_are_in_it(env, monkeypatch):  # noqa: F811
    _fake_model(monkeypatch, {**EDIT, "operations": [*EDIT["operations"], {"op": "explode"}]})
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report"))
    lines = [r["message"] for r in rev["log"]]
    assert lines[0].startswith("started:") and lines[-1].startswith("ended proposed")
    assert any(m.startswith("Understand the request (") for m in lines), "layers with their time"
    assert any(r["level"] == "warning" and "malformed operation" in r["message"] for r in rev["log"])
    assert any("explode" in n for n in rev["notes"]), "an edit left out is said, not hidden"


def test_a_long_log_keeps_its_start_and_its_end():
    log = turn_log.TurnLog("wf", "abc")
    for i in range(500):
        log.add("info", f"line {i}")
    assert len(log.rows) == turn_log.MAX_ROWS
    assert log.rows[0]["message"] == "line 0" and log.rows[-1]["message"] == "line 499"


# ── The failed run ──────────────────────────────────────────────────────────


def _failed_run(monkeypatch, error, step="assess", input_preview="", start_time=None, status="FAILED"):
    from app.services.workflow_engine import executions

    async def fetch(execution_id, with_steps=True):
        return executions.ExecutionDetail(
            execution_id=execution_id, status=status, error=error, start_time=start_time,
            steps=[executions.ExecutionStep(id="1", name=step, status="FAILED", error=error,
                                            input_preview=input_preview)])

    async def record(name, version):
        return {"id": 41, "source_code": "def run(): ...", "status": "approved", "side_effects": "none"}

    monkeypatch.setattr(executions, "fetch_execution", fetch)
    monkeypatch.setattr(fix_plan, "_activity_record", record)


def test_a_service_failure_is_answered_without_asking_a_model(env, monkeypatch):  # noqa: F811
    _failing(monkeypatch, AssertionError("no model call is needed"))
    _failed_run(monkeypatch, "The read operation timed out", step="report")
    rev = _run(svc.propose(None, "claim_flow", execution_id="e1",
                           instruction="Fix the failed run: find the cause and correct it."))
    assert rev["problem"]["kind"] == "service_failure" and rev["problem"]["step_id"] == "report"
    assert "did not answer in time" in rev["problem"]["message"]
    assert rev["diagnosis"]["failed_steps"][0]["error"] == "The read operation timed out"


def test_a_request_for_more_than_a_fix_still_reaches_the_model(env, monkeypatch):  # noqa: F811
    _fake_model(monkeypatch, EDIT)
    _failed_run(monkeypatch, "The read operation timed out", step="report")
    rev = _run(svc.propose(None, "claim_flow", execution_id="e1",
                           instruction="Fix the failed run and describe the report step"))
    assert rev["status"] == "proposed"


def test_a_run_that_cannot_be_read_is_said(env, monkeypatch):  # noqa: F811
    from app.services.workflow_engine import executions

    async def fetch(*a, **kw):
        raise RuntimeError("404 no such execution")

    monkeypatch.setattr(executions, "fetch_execution", fetch)
    seen = []
    _fake_model(monkeypatch, EDIT, seen)
    rev = _run(svc.propose(None, "claim_flow", execution_id="gone", instruction="Fix the failed run"))
    assert "404" in rev["diagnosis"]["unreadable"] and "could not be read" in seen[0]


def test_the_end_of_a_long_error_is_kept():
    text = "Traceback\n" + "x" * 9000 + "\nZeroDivisionError: division by zero"
    short = fix_plan.shorten(text)
    assert short.startswith("Traceback") and short.endswith("division by zero") and len(short) < 4200


STEP = {"id": "assess", "type": "tool",
        "config": {"tool_name": "t", "arguments": {"cost": "{{step_intake_output}}"}}}


def test_the_activity_gets_its_own_arguments_not_every_variable():
    # A run on Mistral records all the workflow's variables for a step.
    assert fix_plan.activity_input(STEP, {"claim": "x", "step_intake_output": 5}) == {"cost": 5}
    assert fix_plan.activity_input(STEP, {"cost": 5}) == {"cost": 5}, "a local run records the arguments"
    assert fix_plan.activity_input(STEP, {"claim": "x"}) is None, "nothing is better than a wrong input"


def test_a_long_input_reaches_the_rebuild(env, monkeypatch):  # noqa: F811
    from app.services import code_rebuild

    env["loan_flow"] = WorkflowDefinition(**_activity_flow())
    note = "n" * 1500
    _failed_run(monkeypatch, "boom", input_preview=json.dumps({"claim": "c", "step_intake_output": note}))
    _fake_model(monkeypatch, {"understood": True, "summary": "s", "operations": [], "code_fixes": [
        {"tool_name": "affordability_calculation", "change": "Accept text."}]})
    given = {}

    async def rebuild(tool_id, **kw):
        given.update(kw)
        return {"status": "approved", "version": 3, "tool_id": 42}

    monkeypatch.setattr(code_rebuild, "rebuild_from_failure", rebuild)
    _run(svc.propose(None, "loan_flow", instruction="Fix the failed run", execution_id="e1"))
    assert given["failing_input"] == {"cost": note}


# ── Fixing ──────────────────────────────────────────────────────────────────


def test_a_failed_rebuild_says_which_checks_it_did_not_pass(env, monkeypatch):  # noqa: F811
    from app.services import code_rebuild

    env["loan_flow"] = WorkflowDefinition(**_activity_flow())
    _failed_run(monkeypatch, "boom")
    _fake_model(monkeypatch, {"understood": True, "summary": "s", "operations": [], "code_fixes": [
        {"tool_name": "affordability_calculation", "change": "Handle zero."}]})

    async def rebuild(tool_id, **kw):
        return {"status": "failed", "message": "No version passed.", "issues": ["example 2: expected 0, got None"]}

    monkeypatch.setattr(code_rebuild, "rebuild_from_failure", rebuild)
    rev = _run(svc.propose(None, "loan_flow", instruction="Fix the failed run", execution_id="e1"))
    assert rev["problem"]["kind"] == "code_fix_failed"
    assert "expected 0, got None" in rev["problem"]["message"]


def test_code_fixes_are_built_side_by_side(monkeypatch):
    from app.layers.revision import fix_layers

    running = {"now": 0, "most": 0}

    async def one(ctx, spec, fix):
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        await asyncio.sleep(0.02)
        running["now"] -= 1
        return {"status": "built"}

    monkeypatch.setattr(fix_layers, "rebuild", one)
    fixes = [{"tool_name": f"a{i}"} for i in range(5)]
    asyncio.run(fix_layers.rebuild_all(SimpleNamespace(revision_spec=None), fixes))
    assert running["most"] == 3 and all(f["status"] == "built" for f in fixes)


def test_a_failing_query_is_corrected_as_sql(env, monkeypatch):  # noqa: F811
    from app.db_connections import queries
    from app.layers.workflow import database_layer

    flow = _activity_flow()
    flow["steps"][1]["config"] = {"tool_name": "dbq_costs", "arguments": {"cost": "{{step_intake_output}}"}}
    env["loan_flow"] = WorkflowDefinition(**flow)
    _failed_run(monkeypatch, "column loan.amout does not exist")
    monkeypatch.setattr(queries, "get", lambda name: {"sql": "SELECT amout FROM loan", "mode": "read"})
    seen, asked = [], {}
    _fake_model(monkeypatch, {"understood": True, "summary": "s", "operations": [], "code_fixes": [
        {"tool_name": "dbq_costs", "problem": "misspelt column", "change": "Read loan.amount."}]}, seen)

    async def rewrite(client, name, changes, *, goal="", failed=False):
        asked.update(name=name, changes=changes, failed=failed)
        return {"query": {"name": "dbq_costs_repaired"}}

    monkeypatch.setattr(database_layer, "rewrite_query", rewrite)
    rev = _run(svc.propose(None, "loan_flow", instruction="Fix the failed run", execution_id="e1"))
    assert rev["status"] == "proposed", rev["error"]
    assert "SELECT amout" in seen[0] and asked["failed"] and "does not exist" in asked["changes"][0]
    assert rev["proposed_definition"]["steps"][1]["config"]["tool_name"] == "dbq_costs_repaired"


def test_a_rule_already_broken_is_not_an_error_the_edit_made(env, monkeypatch):  # noqa: F811
    from app.services.workflow_engine import rule_validation
    from app.services.workflow_engine.validation import validate_workflow

    plain = validate_workflow(env["claim_flow"])
    issue_type = type((plain.issues or [None])[0]) if plain.issues else None
    from app.services.workflow_engine import validation as v

    issue_type = issue_type or v.ValidationIssue
    broken = issue_type(severity="error", code="rule.needs_review", message="A review is required", step_id=None)

    async def with_rule(definition, **kw):
        result = validate_workflow(definition)
        return result.model_copy(update={"issues": [*result.issues, broken], "valid": False,
                                         "error_count": result.error_count + 1})

    monkeypatch.setattr(rule_validation, "validate_with_rules", with_rule)
    seen = []
    _fake_model(monkeypatch, EDIT, seen)
    rev = _run(svc.propose(None, "claim_flow", instruction="Describe the report"))
    assert rev["validation"]["introduced"] == [] and len(seen) == 1, "no repair round for an old problem"


# ── The fix is tried ────────────────────────────────────────────────────────


def _transform_flow():
    return {"name": "sum_flow", "description": "d", "entry_step": "a", "variables": {}, "input_schema": [],
            "steps": [
                {"id": "a", "type": "transform", "config": {"transform_code": "{'n': 1}"}, "next_steps": ["b"]},
                {"id": "b", "type": "transform", "config": {"transform_code": "{'total': variables['missing'] + 1}"},
                 "next_steps": []}]}


def _sequence(monkeypatch, replies, seen):
    _fake_model(monkeypatch, {})

    async def decide(client, *, system, user, **kw):
        seen.append(system + user)
        return json.dumps(replies[min(len(seen), len(replies)) - 1])

    monkeypatch.setattr(decision, "decide", decide)


def _code(value):
    return {"understood": True, "summary": f"Uses {value}.", "reasoning": "r", "operations": [
        {"op": "update_step", "step_id": "b", "changes": {"config": {"transform_code": value}}}]}


def _refine_transform(env, monkeypatch, replies, seen):
    env["sum_flow"] = WorkflowDefinition(**_transform_flow())
    _failed_run(monkeypatch, "KeyError: 'missing'", step="b")
    _sequence(monkeypatch, replies, seen)

    async def recorded(execution_id, name, base):
        return SimpleNamespace(variables={"n": 1, "step_a_output": {"n": 1}}, step_id="b")

    # The step itself runs for real, in the sandbox a workflow run uses.
    monkeypatch.setattr(proof, "recorded", recorded)
    return _run(svc.propose(None, "sum_flow", instruction="Fix the failed run", execution_id="e1"))


def test_a_fix_is_proposed_with_proof_that_it_works(env, monkeypatch):  # noqa: F811
    seen = []
    rev = _refine_transform(env, monkeypatch, [_code("{'total': variables['n'] + 1}")], seen)
    assert rev["status"] == "proposed" and rev["proof"]["status"] == "passed", rev["proof"]
    assert rev["proof"]["steps"] == ["b"] and len(seen) == 1
    assert next(i for i in rev["plan"] if i["id"] == "proof")["status"] == "completed"


def test_a_fix_that_still_fails_is_corrected_with_the_new_error(env, monkeypatch):  # noqa: F811
    seen = []
    rev = _refine_transform(env, monkeypatch, [_code("{'total': variables['other'] + 1}"), _code("{'total': variables['n'] + 1}")], seen)
    assert len(seen) == 2 and "'other'" in seen[1] and "still fails" in seen[1]
    assert rev["proof"]["status"] == "passed" and rev["summary"] == "Uses {'total': variables['n'] + 1}."
    assert rev["proposed_definition"]["steps"][1]["config"]["transform_code"] == "{'total': variables['n'] + 1}"


def test_a_fix_that_never_works_says_so(env, monkeypatch):  # noqa: F811
    seen = []
    rev = _refine_transform(env, monkeypatch, [_code("{'total': variables['other'] + 1}"), _code("{'total': variables['third'] + 1}")], seen)
    assert len(seen) == 2 and rev["status"] == "proposed"
    assert rev["proof"]["status"] == "failed" and "other" in rev["proof"]["error"]
    item = next(i for i in rev["plan"] if i["id"] == "proof")
    assert item["status"] == "failed" and "still fails" in item["note"]


def _steps(*rows):
    return [SimpleNamespace(id=i, type=t, next_steps=n, parallel_group=g, config=c) for i, t, n, g, c in rows]


def test_only_the_steps_between_the_change_and_the_failure_run():
    steps = _steps(("a", "agent", ["b"], None, {}), ("b", "condition", [], None, {"true_step": "c", "false_step": "z"}),
                   ("c", "tool", ["d"], None, {}), ("d", "tool", ["e"], None, {}), ("e", "agent", [], None, {}),
                   ("z", "agent", [], None, {}))
    assert proof.steps_to_run(steps, {"d"}, {"d"}) == ["d"]
    assert proof.steps_to_run(steps, {"d"}, {"b", "e", "z"}) == ["b", "c", "d"]
    group = _steps(("a", "tool", ["p"], None, {}), ("p", "tool", ["j"], "g", {}), ("q", "tool", ["j"], "g", {}),
                   ("j", "tool", [], None, {}))
    assert proof.steps_to_run(group, {"q"}, {"a"}) == ["a", "q"]


@pytest.mark.parametrize("record, reason", [
    ({"side_effects": "write"}, "changes real data"),
    ({"spec": {"ports": [{"ref": "crm.save", "effect": "write"}]}}, "changes real data"),
    ({"status": "pending_approval"}, "waiting for approval"),
    ({"side_effects": "read-only"}, None),
])
def test_a_step_that_writes_is_never_run_to_check_a_fix(monkeypatch, record, reason):
    async def found(name, version):
        return record

    monkeypatch.setattr(fix_plan, "_activity_record", found)
    step = SimpleNamespace(id="s", type="tool", config={"tool_name": "save_it"})
    said = asyncio.run(proof.unsafe(step, None))
    assert (said is None) if reason is None else (reason in said)


@pytest.mark.parametrize("kind, config, reason", [
    ("connector", {"tool_name": "send"}, "outside system"), ("tool", {"tool_name": "gmail:send"}, "outside system"),
    ("human_review", {}, "waits for a person"),
])
def test_a_step_a_dry_run_only_stands_in_for_is_never_called_working(kind, config, reason):
    step = SimpleNamespace(id="s", type=kind, config=config)
    assert reason in asyncio.run(proof.unsafe(step, None))


def test_a_failing_connector_is_not_reported_as_fixed():
    flow = {"name": "f", "description": "d", "entry_step": "s", "variables": {}, "input_schema": [],
            "steps": [{"id": "s", "type": "connector", "config": {"tool_name": "send"}, "next_steps": []}]}
    result = asyncio.run(proof.try_fix(None, flow, {"steps_modified": [{"step_id": "s"}]},
                                       SimpleNamespace(variables={}), ["s"]))
    assert result["status"] == "not_tried" and "outside system" in result["reason"]


@pytest.mark.parametrize("writes, reason", [(True, "changes real data"), (False, None)])
def test_an_api_step_is_tried_only_when_it_reads(monkeypatch, writes, reason):
    from app.gateway import operations

    monkeypatch.setattr(operations, "resolve", lambda ref, *a, **kw: SimpleNamespace(writes=writes))
    step = SimpleNamespace(id="s", type="tool", config={"operation": "CRM.get"})
    said = asyncio.run(proof.unsafe(step, None))
    assert (said is None) if reason is None else (reason in said)


def test_an_agent_that_can_act_is_never_run_to_check_a_fix(monkeypatch):
    from app.services import agent_service

    async def get_agent(client, agent_id):
        return {"id": agent_id, "connectors": [{"name": "gmail"}]}

    monkeypatch.setattr(agent_service, "get_agent", get_agent)
    step = SimpleNamespace(id="s", type="agent", config={"agent_id": "ag"})
    assert "act on other systems" in asyncio.run(proof.unsafe(step, None))


@pytest.mark.parametrize("text, only", [
    ("Fix the failed run: find the cause and correct it.", True), ("fix it", True), ("Fix the error", True),
    ("Fix the failed run and add a review step", False), ("Remove the review step", False),
])
def test_what_counts_as_only_a_fix(text, only):
    assert fix_plan.only_a_fix(SimpleNamespace(instruction=text)) is only


def test_an_older_database_gets_the_new_columns(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, inspect, text

    import app.database as database
    from app.workflow_revisions import models

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE workflow_revisions (id VARCHAR PRIMARY KEY)"))
    monkeypatch.setattr(database, "engine", engine)
    models.ensure_schema()
    assert {"plan", "problem", "diagnosis", "proof", "log"} <= {
        c["name"] for c in inspect(engine).get_columns("workflow_revisions")}


def test_an_unknown_problem_is_never_silent():
    assert problems.make("whatever", "")["message"]
