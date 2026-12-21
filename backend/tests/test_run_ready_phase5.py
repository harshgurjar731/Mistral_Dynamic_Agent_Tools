"""Phase 5 of the run-ready plan: each dry-run failure goes to its own fix, and a
live readiness check decides whether the workflow is ready to run
(docs/RUN_READY_WORKFLOW_PLAN.md §9)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec


def _step(sid, kind, **config):
    return SimpleNamespace(id=sid, type=kind, config=config)


def _definition(*steps):
    return SimpleNamespace(name="loans", steps=list(steps))


TYPES = {"assess": "tool", "decide": "agent", "route": "condition", "notify": "connector"}


# ── Each failure to its fix ─────────────────────────────────────────────────


@pytest.mark.parametrize("problem,kind,step", [
    ("step 'assess' failed: ZeroDivisionError: division by zero", "activity", "assess"),
    ("step 'assess' failed: unresolved reference {{step_intake_output.amount}}", "wiring", "assess"),
    ("step 'assess' output does not match its record: dti is required", "activity", "assess"),
    ("step 'decide' output does not match its record: outcome is required", "agent", "decide"),
    ("step 'route' failed: cannot evaluate the expression", "wiring", "route"),
    ("step 'notify' failed: missing required argument 'to'", "wiring", "notify"),
    ("the run crashed: the run input is missing 'application'", "input", None),
    ("the run ended failed", "other", None),
])
def test_each_failure_is_routed_to_its_owner(problem, kind, step):
    from app.layers.workflow.verify_layers import classify

    assert classify(problem, TYPES, {}) == (kind, step)


def test_a_missed_expectation_is_routed_by_the_step_it_reads():
    from app.layers.workflow.verify_layers import classify

    miss = "expected outcome not met — step_assess_output.affordability.dti is 0.3, expected 30.0"
    outcome = {"expectation_misses": [{"path": "step_assess_output.affordability.dti", "text": miss}]}
    assert classify(miss, TYPES, outcome) == ("activity", "assess")


def test_the_expected_output_is_built_from_the_scenarios_expectations():
    from app.layers.workflow.verify_layers import _expected_output

    scenario = {"expect": [
        {"path": "step_assess_output.affordability.dti", "equals": 30.0},
        {"path": "step_assess_output.affordability.within_limit", "equals": True},
        {"path": "step_assess_output.affordability.band", "in": ["a", "b"]},
        {"path": "step_decide_output.decision.outcome", "equals": "approve"}]}
    assert _expected_output(scenario, "assess") == {"affordability": {"dti": 30.0, "within_limit": True}}
    assert _expected_output(scenario, "route") is None


def test_the_arguments_an_activity_was_called_with_are_recovered_from_the_run():
    from app.layers.workflow.verify_layers import _activity_inputs

    steps = {"assess": _step("assess", "tool", arguments={"application": "{{application}}"}),
             "decide": _step("decide", "agent"),
             "late": _step("late", "tool", arguments={"x": "{{step_never_output.x}}"})}
    found = _activity_inputs(steps, {"application": {"income": 5000}}, {"assess", "decide", "late"})
    assert found == {"assess": {"application": {"income": 5000}}}


def _routing_ctx(built=("assess",)):
    from app.layers.workflow.tool_gap_layer import ACTIVITY_BUILT_KEY, ACTIVITY_TOOL_IDS_KEY

    ctx = PipelineContext(query="loans")
    spec = WorkflowSpec(goal="loans", workflow_name="loans", capabilities=[
        CapabilitySpec(id="assess", name="Assess", purpose="p", kind="activity")])
    spec.inventory = {"activities": [{"name": "assess_dti", "version": 1}]}
    spec.definition = _definition(_step("assess", "tool", tool_name="assess_dti", tool_version=1),
                                  _step("decide", "agent", agent_id="ag"))
    ctx.workflow_spec = spec
    ctx.metadata["activity_bindings"] = {"assess": "assess_dti"}
    ctx.metadata["activity_versions"] = {"assess": 1}
    ctx.metadata[ACTIVITY_TOOL_IDS_KEY] = {"assess": 11}
    ctx.metadata[ACTIVITY_BUILT_KEY] = list(built)
    return ctx


FAILED = [{"name": "Typical", "execution_id": "x", "failed_steps": ["assess"],
           "problems": ["step 'assess' failed: ZeroDivisionError: division by zero",
                        "step 'decide' output does not match its record: outcome is required"],
           "step_inputs": {"assess": {"application": {"income": 0, "debts": 10}}},
           "expectation_misses": []}]
SCENARIOS = [{"name": "Typical", "input": {}, "expect": [
    {"path": "step_assess_output.affordability.within_limit", "equals": False}]}]


def test_a_failing_activity_is_rebuilt_with_its_input_and_only_the_rest_goes_to_the_ai_repair(monkeypatch):
    from app.layers.workflow.verify_layers import rebuild_failed_activities
    from app.services import code_rebuild

    seen = []

    async def rebuild(tool_id, **kw):
        seen.append({"tool_id": tool_id, **kw})
        return {"status": "approved", "tool_name": "assess_dti", "version": 2, "tool_id": 21}

    monkeypatch.setattr(code_rebuild, "rebuild_from_failure", rebuild)
    ctx = _routing_ctx()
    rebuilt, rest = asyncio.run(rebuild_failed_activities(ctx, "workflow_dry_run", 1, FAILED, SCENARIOS))
    assert rebuilt == [{"step": "assess", "activity": "assess_dti", "version": 2}]
    assert seen[0]["tool_id"] == 11 and seen[0]["update_workflows"] is True
    assert seen[0]["failing_input"] == {"application": {"income": 0, "debts": 10}}
    assert seen[0]["expected_output"] == {"affordability": {"within_limit": False}}
    assert ctx.metadata["activity_versions"]["assess"] == 2
    # The agent's problem is left for the AI repair; the activity's is answered.
    assert rest[0]["problems"] == ["step 'decide' output does not match its record: outcome is required"]


def test_a_shared_activity_or_one_without_an_input_stays_with_the_ai_repair(monkeypatch):
    from app.layers.workflow.verify_layers import rebuild_failed_activities
    from app.services import code_rebuild

    async def rebuild(*a, **k):
        raise AssertionError("not rebuilt")

    monkeypatch.setattr(code_rebuild, "rebuild_from_failure", rebuild)
    rebuilt, rest = asyncio.run(rebuild_failed_activities(
        _routing_ctx(built=()), "workflow_dry_run", 1, FAILED, SCENARIOS))
    assert rebuilt == [] and rest == FAILED
    no_input = [{**FAILED[0], "step_inputs": {}}]
    rebuilt, rest = asyncio.run(rebuild_failed_activities(
        _routing_ctx(), "workflow_dry_run", 1, no_input, SCENARIOS))
    assert rebuilt == [] and rest == no_input


def test_the_ai_repair_is_told_the_kind_of_each_failure():
    from app.layers.workflow.verify_layers import _instruction

    text = _instruction([{**FAILED[0], "_step_types": TYPES}], routed=True)
    assert "[activity, step assess] step 'assess' failed" in text
    assert "[agent, step decide]" in text
    assert "[activity" not in _instruction(FAILED)


def test_with_the_gate_on_its_repair_rounds_apply(monkeypatch):
    import inspect

    from app.layers.workflow import verify_layers

    source = inspect.getsource(verify_layers.run_verification)
    assert "settings.RUN_READY_REPAIR_ROUNDS" in source and "rebuild_failed_activities" in source


# ── The readiness gate ──────────────────────────────────────────────────────


def _gate_ctx(*steps):
    ctx = PipelineContext(query="loans")
    spec = WorkflowSpec(goal="loans", workflow_name="loans", capabilities=[])
    spec.definition = _definition(*steps)
    ctx.workflow_spec = spec
    return ctx


def test_what_the_build_left_open_is_listed(monkeypatch):
    from app.config import settings
    from app.layers.workflow.readiness_layer import build_problems
    from app.layers.workflow.verify_layers import RESULT_KEY

    monkeypatch.setattr(settings, "WORKFLOW_DRY_RUN", True)
    ctx = _gate_ctx()
    ctx.metadata[RESULT_KEY] = {"passed": False, "rounds": [{}, {}], "scenarios": [
        {"name": "Typical", "passed": False, "problems": ["step 'a' failed: boom"], "failed_steps": ["a"]},
        {"name": "Slow", "passed": False, "problems": ["x timed out"], "transient_problems": ["x timed out"]},
        {"name": "Fine", "passed": True, "problems": []}]}
    ctx.metadata["chain_check"] = {"rounds": 2, "failures": [
        {"step": "assess", "activity": "assess_dti", "scenario": "Typical", "problem": "dti: expected 30"}]}
    ctx.metadata["build_issues"] = [{"code": "activity.deferred", "step_id": "price", "message": "later"},
                                    {"code": "activity.chain_check", "step_id": "assess", "message": "dup"}]
    found = build_problems(ctx)
    assert [p["check"] for p in found] == ["dry_run", "dry_run", "chain_check", "activity"]
    assert found[0]["step"] == "a" and "repaired over 2 round(s)" in found[0]["tried"]
    assert "model service did not answer" in found[1]["cause"]


def test_activity_versions_must_be_approved(monkeypatch):
    from app.layers.workflow.readiness_layer import check_activities
    from app.services import tool_resolver as module

    versions = {"good": [{"version_no": 2, "status": "approved", "is_active": True}],
                "held": [{"version_no": 1, "status": "pending_approval", "is_active": False}],
                "moved": [{"version_no": 3, "status": "approved", "is_active": True}]}

    class Resolver:
        async def get_tool_versions(self, name, wait=15):
            return versions.get(name, [])

    monkeypatch.setattr(module, "tool_resolver", Resolver())
    ctx = _gate_ctx(_step("a", "tool", tool_name="good", tool_version=2),
                    _step("b", "tool", tool_name="held", tool_version=1),
                    _step("c", "tool", tool_name="moved", tool_version=1))
    found = asyncio.run(check_activities(ctx, ctx.workflow_spec.definition))
    assert [(p["step"], p["cause"]) for p in found] == [
        ("b", "Activity 'held' v1 is pending_approval, not approved."),
        ("c", "Activity 'moved' has no version 1.")]


def test_an_unanswered_lookup_is_unchecked_not_a_problem(monkeypatch):
    from app.layers.workflow import readiness_layer
    from app.services import tool_resolver as module

    class Resolver:
        async def get_tool_versions(self, name, wait=15):
            return []

    monkeypatch.setattr(module, "tool_resolver", Resolver())
    monkeypatch.setattr(readiness_layer, "LIVE_CHECKS", {"activities": readiness_layer.check_activities})
    monkeypatch.setattr(readiness_layer, "_store", _no_store)
    ctx = _gate_ctx(_step("a", "tool", tool_name="gone"))
    report = asyncio.run(readiness_layer.assess(ctx))
    assert report["status"] == "ready" and report["checks"] == {"activities": "unchecked"}
    assert report["unchecked"][0]["check"] == "activities"


async def _no_store(definition, report):
    definition.readiness = {"status": report["status"]}


def test_a_secret_an_activity_reads_must_be_in_the_vault(monkeypatch):
    from app.layers.workflow.readiness_layer import check_credentials
    from app.vault import store as vault

    monkeypatch.setattr(vault, "list_secrets", lambda: [
        {"name": "RATES_KEY", "usable": True, "status": "active"},
        {"name": "OLD_KEY", "usable": False, "status": "expired"}])
    monkeypatch.delenv("MISSING_KEY", raising=False)
    ctx = _gate_ctx(_step("rates", "tool", tool_name="fx_rates"))
    ctx.metadata["activity_requirements"] = {"rates": {"name": "fx_rates",
                                                       "secrets": ["RATES_KEY", "OLD_KEY", "MISSING_KEY"]}}
    found = asyncio.run(check_credentials(ctx, ctx.workflow_spec.definition))
    assert [p["cause"] for p in found] == ["The secret 'OLD_KEY' is expired.",
                                           "The secret 'MISSING_KEY' is not in the vault."]


def test_a_deleted_connector_or_agent_is_a_problem(monkeypatch):
    from app.layers.workflow.readiness_layer import check_agents, check_connectors
    from app.services import agent_service, connector_service

    async def get_connector(cid):
        if cid == "gone":
            raise RuntimeError("get connector failed: 404 Not Found")
        return {"id": cid, "name": "Gmail", "active": cid != "off"}

    async def get_agent(client, agent_id):
        if agent_id == "gone":
            raise RuntimeError("404 Client Error")
        return {"id": agent_id}

    monkeypatch.setattr(connector_service, "get_connector", get_connector)
    monkeypatch.setattr(agent_service, "get_agent", get_agent)
    ctx = _gate_ctx(_step("n1", "connector", connector_id="gmail"), _step("n2", "connector", connector_id="gone"),
                    _step("n3", "connector", connector_id="off"),
                    _step("a1", "agent", agent_id="ag"), _step("a2", "agent", agent_id="gone"))
    definition = ctx.workflow_spec.definition
    assert [p["step"] for p in asyncio.run(check_connectors(ctx, definition))] == ["n2", "n3"]
    assert [p["step"] for p in asyncio.run(check_agents(ctx, definition))] == ["a2"]


def test_a_database_statement_is_tried_on_the_real_connection(monkeypatch):
    from app.db_connections import engines, queries, store
    from app.layers.workflow import readiness_layer

    sql = {"q_orders": "select * from orders where id = :id", "q_gone": "select * from gone"}
    monkeypatch.setattr(queries, "is_query_tool", lambda name: name.startswith("q_"))
    monkeypatch.setattr(queries, "get", lambda name: {"connection_name": "o2c", "sql": sql[name]}
                        if name in sql else None)
    monkeypatch.setattr(store, "url_for", lambda name, consumer: "postgresql://fake")
    tried = []

    def trial(url, statement, params, max_rows=1):
        tried.append((statement, params))
        if "gone" in statement:
            raise engines.EngineError('relation "gone" does not exist')
        return {"columns": ["id"], "rows": []}

    monkeypatch.setattr(engines, "trial", trial)
    ctx = _gate_ctx(_step("orders", "tool", tool_name="q_orders"), _step("old", "tool", tool_name="q_gone"),
                    _step("deleted", "tool", tool_name="q_deleted"))
    found = asyncio.run(readiness_layer.check_databases(ctx, ctx.workflow_spec.definition))
    assert [p["step"] for p in found] == ["old", "deleted"]
    assert "refuses its statement" in found[0]["cause"] and "was deleted" in found[1]["cause"]
    assert tried[0] == (sql["q_orders"], {"id": None})


def test_ready_when_nothing_is_left_and_the_status_is_kept_on_the_workflow(monkeypatch):
    from app.layers.workflow import readiness_layer
    from app.services.workflow_engine import engine

    saved = []

    async def ok(ctx, definition):
        return []

    monkeypatch.setattr(readiness_layer, "LIVE_CHECKS", {"activities": ok, "agents": ok})
    monkeypatch.setattr(engine, "save_workflow", lambda d: saved.append(d.readiness))
    ctx = _gate_ctx(_step("a", "tool", tool_name="x"))
    report = asyncio.run(readiness_layer.assess(ctx))
    assert report["status"] == "ready" and report["checks"] == {"activities": "passed", "agents": "passed"}
    assert saved == [{"status": "ready", "problems": 0, "causes": [], "unchecked": []}]
    assert readiness_layer.blocks(ctx) is None


def test_not_ready_holds_registration_until_the_user_accepts(monkeypatch):
    from app.config import settings
    from app.layers.workflow import readiness_layer
    from app.layers.workflow.finalize_layers import verification_state

    async def broken(ctx, definition):
        return [readiness_layer._problem("credentials", "The secret 'K' is not in the vault.", step="s")]

    monkeypatch.setattr(readiness_layer, "LIVE_CHECKS", {"credentials": broken})
    monkeypatch.setattr(readiness_layer, "_store", _no_store)
    monkeypatch.setattr(settings, "WORKFLOW_DRY_RUN", False)
    ctx = _gate_ctx(_step("s", "tool", tool_name="x"))
    asyncio.run(readiness_layer.assess(ctx))
    verified, why = verification_state(ctx)
    assert not verified and why == "not ready to run: The secret 'K' is not in the vault."
    assert ctx.workflow_spec.definition.readiness == {"status": "not_ready"}
    # The user may turn the hold off: then it is listed, not held.
    monkeypatch.setattr(settings, "RUN_READY_BLOCK_REGISTRATION", False)
    assert verification_state(ctx) == (True, "")


def test_the_gate_runs_after_the_dry_run_and_before_the_review():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("workflow_dry_run") + 1 == names.index("readiness_gate") \
        < names.index("workflow_review") < names.index("workflow_registration")


def test_the_gate_is_off_with_its_setting(monkeypatch):
    from app.config import settings
    from app.layers.workflow.readiness_layer import ReadinessGateLayer

    ctx = _gate_ctx(_step("a", "tool"))
    assert ReadinessGateLayer().should_run(ctx)
    monkeypatch.setattr(settings, "RUN_READY_GATE", False)
    assert not ReadinessGateLayer().should_run(ctx)


def test_the_definition_keeps_readiness_outside_its_semantic_hash():
    from app.services.workflow_engine.models import WorkflowDefinition

    d = WorkflowDefinition(name="w", steps=[], entry_step="")
    before = d.semantic_hash()
    d.readiness = {"status": "ready"}
    assert d.semantic_hash() == before
    assert WorkflowDefinition.model_validate_json(d.model_dump_json()).readiness == {"status": "ready"}
