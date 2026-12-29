"""Activities are written the way a careful person writes them: in order, against what the
earlier steps really return, with every rule proven and every unclear rule asked about."""

import asyncio
import copy
import json

import pytest

from app.build_prereqs import analysis
from app.build_prereqs.models import PrereqItem
from app.core.specs import CapabilitySpec, CodeNeed, CodeRequirement, CodeResolution
from app.layers.workflow import tool_gap_layer
from app.requirements import ledger

from tests.test_requirements_for_agents_and_sql import LEDGER, _agent, _ctx as ledger_ctx, _done
from tests.test_run_ready_phase4 import _ctx as chain_ctx, assess_as_fraction, assess_right, patched  # noqa: F401


def _build(monkeypatch, ctx, *, rules=()):
    """Run the activity layer with every build succeeding; returns the needs of each call."""
    import app.layers.codegen as codegen

    for key in ("activity_bindings", "activity_versions", "activity_requirements"):
        ctx.metadata.pop(key, None)
    names = {"assess": "assess_dti", "score": "score_risk"}
    calls = []

    async def fake(needs, **kw):
        calls.append([copy.deepcopy(n) for n in needs])
        return [CodeResolution(status="built", name=names[n.capability["id"]], version=1, tool_id=1,
                               requirement=CodeRequirement(name=names[n.capability["id"]], purpose="activity"),
                               rules=list(rules)) for n in needs]

    monkeypatch.setattr(codegen, "resolve_code_needs", fake)
    asyncio.run(tool_gap_layer.ActivityGapLayer().process(ctx, _done))
    return calls


# ── In order, against real output ───────────────────────────────────────────


def test_a_step_is_built_after_the_one_it_reads_and_runs_on_its_real_output(monkeypatch, patched):  # noqa: F811
    ctx, service = chain_ctx(assess=assess_right)
    patched(service)
    calls = _build(monkeypatch, ctx)
    # The plan's depends_on is empty here: the order comes from the data contract.
    assert [[n.capability["id"] for n in c] for c in calls] == [["assess"], ["score"]]
    [score] = calls[1]
    assert [i["affordability"]["dti"] for i in score.real_inputs] == [30.0, 44.0]
    assert "which is the ratio" in score.real_inputs[0]["affordability"]["explanation"], (
        "the text the step really wrote, not the plan's stand-in")
    assert "which is the ratio" in score.workflow_context and "Before it: Assess" in score.workflow_context
    assert "After it: Decide" in score.workflow_context
    # The approved runs stay its worked examples, untouched.
    assert score.examples[0]["output"] == {"risk": {"band": "low"}}
    assert calls[0][0].real_inputs == []


def test_a_wrong_result_is_not_handed_on_as_real(monkeypatch, patched):  # noqa: F811
    ctx, service = chain_ctx(assess=assess_as_fraction)
    patched(service)
    calls = _build(monkeypatch, ctx)
    assert calls[1][0].real_inputs == [] and "really given" not in calls[1][0].workflow_context


def test_the_build_goes_on_when_nothing_can_be_run(monkeypatch, patched):  # noqa: F811
    ctx, service = chain_ctx()

    async def down(*a, **k):
        raise ConnectionError("tool service down")

    service.execute_tool = down
    patched(service)
    calls = _build(monkeypatch, ctx)
    assert len(calls) == 2 and ctx.metadata["activity_bindings"] == {"assess": "assess_dti", "score": "score_risk"}


def test_all_at_once_when_the_setting_is_off(monkeypatch, patched):  # noqa: F811
    from app.config import settings

    monkeypatch.setattr(settings, "BUILD_IN_ORDER", False)
    ctx, service = chain_ctx()
    patched(service)
    assert [len(c) for c in _build(monkeypatch, ctx)] == [2] and service.calls == []


def test_the_code_request_carries_the_context_and_the_real_inputs():
    from app.layers.codegen.layers import requirement_from_answer

    need = CodeNeed(purpose="activity", workflow_context="Before it: Assess", real_inputs=[{"a": 1}])
    request = requirement_from_answer({"name": "score_risk"}, need, {}).as_request()
    assert request["workflow_context"] == "Before it: Assess" and request["regression_inputs"] == [{"a": 1}]


# ── Every rule proven ───────────────────────────────────────────────────────


def test_a_rule_without_a_passing_test_is_named_in_the_plan(monkeypatch, patched):  # noqa: F811
    ctx, service = chain_ctx(assess=assess_right)
    patched(service)
    _build(monkeypatch, ctx, rules=[
        {"id": "req:a", "text": "Decline above 43%.", "status": "proven", "tests": 3},
        {"id": "req:b", "text": "Round half up.", "status": "unproven", "reason": "two readings differ"}])
    assert ctx.metadata["activity_rules"]["score"][1]["status"] == "unproven"
    found = [i for i in ctx.metadata["build_issues"] if i["code"] == "activity.rules_unproven"]
    assert {i["step_id"] for i in found} == {"assess", "score"} and found[0]["severity"] == "warning"
    assert "1 of 2 rule(s)" in found[0]["message"] and "Round half up" in found[0]["message"]
    assert "Decline above" not in found[0]["message"]
    plan = json.loads(next(e for e in ctx.events if e.event == "activity_plan").data)
    assert (plan["built"][0]["rules_proven"], plan["built"][0]["rules_total"]) == (1, 2)


# ── A rebuild keeps how the code reaches its systems ────────────────────────


def test_a_rebuild_keeps_the_ports_and_contract():
    from app.services import code_rebuild

    ports = [{"ref": "ERP.query", "effect": "read", "port": "db"}]
    record = {"id": 1, "name": "read_orders", "source_code": "x", "spec": {
        "name": "read_orders", "purpose": "activity", "contract": "v3", "ports": ports, "examples": [],
        "constants": [{"name": "CODES"}], "workflow_context": "Before it: nothing"}}
    requirement, _ = code_rebuild.build_request(record, error="boom", comment="", failing_input={"n": 1},
                                                expected_output={"rows": []})
    request = CodeRequirement.from_dict(requirement).as_request()
    assert request["contract"] == "v3" and request["ports"] == ports and request["constants"]
    assert request["workflow_context"] == "Before it: nothing"
    # Without it, v3 would only check that this input does not crash the code.
    assert request["examples"][-1]["provenance"] == "approved"


# ── Unclear rules are asked about ───────────────────────────────────────────


def _unclear(**kw):
    return {"category": "information", "key": "dti_edge", "label": "Is exactly 43% approved?",
            "requirement": "req:dti_limit", "default": "Yes", **kw}


def test_the_question_names_a_real_requirement():
    known = {"req:dti_limit"}
    [item] = analysis.parse_items([_unclear()], ask_information=True, requirements=known)
    assert item.requirement == "req:dti_limit"
    [item] = analysis.parse_items([_unclear(requirement="req:made_up")], ask_information=True, requirements=known)
    assert item.requirement == ""


def test_the_prompt_asks_only_when_there_is_a_list():
    assert "TWO" in analysis.system_prompt(ask_information=True, ask_unclear=True).upper()
    assert analysis.system_prompt(ask_information=True) == analysis.system_prompt(
        ask_information=True, ask_unclear=False)
    assert "clarifies" not in analysis.system_prompt(ask_information=False, ask_unclear=True)


def test_the_answer_stays_with_the_rule_everywhere_it_goes(monkeypatch):
    from app.build_prereqs import layer as prereqs

    ctx = ledger_ctx(_agent(requirement_refs=["req:dti_limit"]))
    seen = {}

    async def analyse(client, **kw):
        seen.update(kw)
        return [PrereqItem(key="info_dti_edge", category="information", label="Is exactly 43% approved?",
                           requirement="req:dti_limit", default="Yes")], "one unclear limit"

    async def none(*a, **k):
        return []

    monkeypatch.setattr(prereqs.analysis, "analyse", analyse)
    monkeypatch.setattr(prereqs.resolve, "list_connectors", none)
    asyncio.run(prereqs.BuildPrerequisitesLayer("workflow").process(ctx, _done))

    assert "a DTI over 43% must be declined" in seen["user"], "the question is asked from the user's words"
    assert "requirement_refs" not in seen["user"] and "req:dti_limit" in seen["requirements"]
    [item] = [i for i in ledger.items_for(ctx.workflow_spec, "assess") if i["id"] == "req:dti_limit"]
    assert item["clarification"] == "Is exactly 43% approved?: Yes"
    assert "made exact before the build: Is exactly 43% approved?" in ledger.block(ctx, "all", capability_id="assess")


# ── The layers that were promised the list and never got it ─────────────────


def test_agent_reuse_reads_the_requirements():
    from app.layers.workflow.reuse_layer import CapabilityReuseLayer

    ctx = ledger_ctx(_agent())
    ctx.workflow_spec.inventory = {"all_agents": [], "foundation_agents": []}
    _system, user = CapabilityReuseLayer().build_prompt(ctx)
    assert "a DTI over 43% must be declined" in user and "would break one of these" in user


def test_agent_rules_read_the_steps_own_requirements(monkeypatch):
    from types import SimpleNamespace

    from app.layers.workflow.rule_layers import WorkflowAgentRulesLayer
    from app.rules import select, store

    cap = _agent(requirement_refs=["req:dti_limit"])
    cap.spec = SimpleNamespace(agent_name="A", description="d", agent_instructions="i", tier="", model="", tools=[],
                               connectors=[], document_library_ids=[], rules=None)
    ctx = ledger_ctx(cap)
    seen = {}

    async def select_rules(client, scope, subject, *, phase="", extra=""):
        seen.update(subject=subject, extra=extra)
        return {"selected": [], "reasoning": "", "decided": True, "requirement_refs": ["req:dti_limit"]}

    monkeypatch.setattr(store, "selectable_rules", lambda scope: [{"id": 1}])
    monkeypatch.setattr(select, "select_rules", select_rules)
    asyncio.run(WorkflowAgentRulesLayer().process(ctx, _done))
    assert "a DTI over 43% must be declined" in seen["extra"] and "open orders" not in seen["extra"]
    assert "listed in full" not in seen["subject"]
    assert ledger.usage(ctx) == {"agent_rule_selection": ["req:dti_limit"]}


def test_nothing_changes_without_a_requirements_list():
    ctx = ledger_ctx(_agent(), items=[])
    assert ledger.block(ctx, "all", ask_refs=False) == "" and ledger.clarify(ctx.workflow_spec, []) == []
    assert len(LEDGER) == 5
