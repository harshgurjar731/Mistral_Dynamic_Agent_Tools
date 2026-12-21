"""Phase 3 of the run-ready plan: the example runs are designed with the plan, and
every step is built against its part of them (docs/RUN_READY_WORKFLOW_PLAN.md §7)."""

from __future__ import annotations

import asyncio
import copy
import json

from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, CodeNeed, WorkflowSpec

APPLICATION = {"type": "object", "required": ["applicant", "income", "debts"],
               "properties": {"applicant": {"type": "string"}, "income": {"type": "number"},
                              "debts": {"type": "number"}, "notes": {"type": "string"}}}
AFFORDABILITY = {"type": "object", "required": ["dti", "within_limit"],
                 "properties": {"dti": {"type": "number"}, "within_limit": {"type": "boolean"}}}
DECISION = {"type": "object", "required": ["outcome", "letter"],
            "properties": {"outcome": {"type": "string", "enum": ["approve", "decline"]},
                           "confidence": {"type": "number"},
                           "letter": {"type": "string"}}}

CONTRACT = {
    "records": {
        "application": {"origin": "run_input", "schema": APPLICATION, "description": "The application"},
        "affordability": {"origin": "assess", "schema": AFFORDABILITY},
        "decision": {"origin": "decide", "schema": DECISION},
    },
    "bindings": {
        "assess": {"consumes": ["application"], "produces": "affordability"},
        "decide": {"consumes": ["application", "affordability"], "produces": "decision"},
    },
}

LEDGER = [{"id": "req:dti_limit", "type": "threshold", "text": "Decline when DTI is above 43%",
           "quote": "decline above 43% DTI"}]


def _run(name, income, debts, dti, within, outcome):
    return {"name": name, "description": "", "outcome": outcome, "covers": ["req:dti_limit"],
            "records": {"application": {"applicant": "A. Shah", "income": income, "debts": debts,
                                        "notes": None},
                        "affordability": {"dti": dti, "within_limit": within},
                        "decision": {"outcome": outcome, "confidence": 0.9, "letter": None}}}


ANSWER = {"scenarios": [_run("Typical approval", 5000, 1500, 30.0, True, "approve"),
                        _run("Just above the limit", 5000, 2200, 44.0, False, "decline")],
          "reasoning": "one on each side of 43%"}


def _ctx() -> PipelineContext:
    ctx = PipelineContext(query="assess loans")
    spec = WorkflowSpec(goal="assess loans", workflow_name="loans", capabilities=[
        CapabilitySpec(id="assess", name="Assess", purpose="compute DTI", kind="activity"),
        CapabilitySpec(id="decide", name="Decide", purpose="decide and write", kind="agent",
                       depends_on=["assess"]),
    ])
    spec.data_contract = copy.deepcopy(CONTRACT)
    spec.ledger = [dict(i) for i in LEDGER]
    ctx.workflow_spec = spec
    return ctx


def _designed(answer=ANSWER) -> PipelineContext:
    from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer

    ctx = _ctx()
    ScenarioBlueprintLayer().apply(ctx, copy.deepcopy(answer))
    return ctx


# ── The runs and their checks ───────────────────────────────────────────────


def test_runs_that_fit_the_contract_and_cover_the_threshold_pass_their_checks():
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, ScenarioBlueprintLayer)

    ctx = _designed()
    assert len(ctx.metadata[SCENARIO_BLUEPRINT_KEY]) == 2
    assert ScenarioBlueprintLayer().postconditions(ctx) == []


def test_a_record_off_its_schema_an_unknown_record_and_a_missing_input_are_problems():
    from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer

    bad = copy.deepcopy(ANSWER)
    bad["scenarios"][0]["records"]["affordability"]["dti"] = "thirty"
    bad["scenarios"][1]["records"]["risk"] = {"band": "low"}
    del bad["scenarios"][1]["records"]["application"]
    problems = ScenarioBlueprintLayer().postconditions(_designed(bad))
    text = " | ".join(problems)
    assert "affordability.dti" in text
    assert "risk are not records of the DATA CONTRACT" in text
    assert "application are missing" in text or "application) are missing" in text \
        or "run-input record(s) application" in text


def test_free_text_written_as_null_is_not_a_schema_problem():
    from app.layers.workflow.scenario_blueprint_layer import record_problems

    spec = _ctx().workflow_spec
    assert record_problems(spec, "decision", {"outcome": "approve", "letter": None}) == []
    assert record_problems(spec, "decision", {"outcome": "maybe", "letter": None})


def test_a_threshold_needs_a_run_on_each_side_of_it():
    from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer

    one_side = copy.deepcopy(ANSWER)
    one_side["scenarios"][1]["covers"] = []
    problems = ScenarioBlueprintLayer().postconditions(_designed(one_side))
    assert any("req:dti_limit" in p and "each side" in p for p in problems)


def test_a_record_still_invalid_after_repairs_is_dropped_and_the_rest_of_its_run_kept():
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, ScenarioBlueprintLayer, slices)

    bad = copy.deepcopy(ANSWER)
    bad["scenarios"][1]["records"]["affordability"]["within_limit"] = "no"
    ctx = _designed(bad)
    ScenarioBlueprintLayer()._keep_valid(ctx)
    runs = ctx.metadata[SCENARIO_BLUEPRINT_KEY]
    assert [s["name"] for s in runs] == ["Typical approval", "Just above the limit"]
    assert "affordability" not in runs[1]["records"] and runs[1]["dropped_records"] == ["affordability"]
    assert "kept without their invalid record" in ctx.layer_summary("scenario_blueprint")
    # The steps that make or read the dropped record get no example from that run.
    assert len(slices(ctx.workflow_spec, "assess", runs)) == 1
    assert len(slices(ctx.workflow_spec, "decide", runs)) == 1


def test_a_run_whose_run_input_is_invalid_is_dropped():
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, ScenarioBlueprintLayer)

    bad = copy.deepcopy(ANSWER)
    bad["scenarios"][1]["records"]["application"]["income"] = "a lot"
    ctx = _designed(bad)
    ScenarioBlueprintLayer()._keep_valid(ctx)
    assert [s["name"] for s in ctx.metadata[SCENARIO_BLUEPRINT_KEY]] == ["Typical approval"]
    assert "1 dropped" in ctx.layer_summary("scenario_blueprint")


def test_the_layer_is_off_without_the_setting_or_a_contract(monkeypatch):
    from app.config import settings
    from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer

    ctx = _ctx()
    monkeypatch.setattr(settings, "SCENARIO_FIRST", False, raising=False)
    assert not ScenarioBlueprintLayer().should_run(ctx)
    monkeypatch.setattr(settings, "SCENARIO_FIRST", True, raising=False)
    ctx.workflow_spec.data_contract = None
    assert not ScenarioBlueprintLayer().should_run(ctx)


def test_the_prompt_carries_each_steps_reads_writes_and_the_record_schemas():
    from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer

    _, user = ScenarioBlueprintLayer().build_prompt(_ctx())
    assert '"writes": "affordability"' in user and '"produced_by":"run_input"' in user
    assert "Design 3 example runs." in user


# ── Activity examples are slices of the runs ────────────────────────────────


def test_neighbouring_steps_get_the_same_record_one_writes_and_the_next_reads():
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, slices

    ctx = _designed()
    runs = ctx.metadata[SCENARIO_BLUEPRINT_KEY]
    assess = slices(ctx.workflow_spec, "assess", runs)
    decide = slices(ctx.workflow_spec, "decide", runs)
    assert len(assess) == len(decide) == 2
    for a, d in zip(assess, decide):
        assert a["output"]["affordability"] == d["input"]["affordability"]
        assert set(a["input"]) == {"application"}


def test_a_slice_fills_free_text_inputs_and_leaves_free_text_outputs_out():
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, TEXT_PLACEHOLDER, slices)

    ctx = _designed()
    [first, _] = slices(ctx.workflow_spec, "decide", ctx.metadata[SCENARIO_BLUEPRINT_KEY])
    assert first["input"]["application"]["notes"] == TEXT_PLACEHOLDER
    assert first["output"] == {"decision": {"outcome": "approve", "confidence": 0.9}}


def test_a_run_that_does_not_reach_a_step_gives_it_no_example():
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, slices

    ctx = _designed()
    runs = copy.deepcopy(ctx.metadata[SCENARIO_BLUEPRINT_KEY])
    del runs[1]["records"]["decision"]
    assert len(slices(ctx.workflow_spec, "decide", runs)) == 1


def test_the_author_is_shown_the_fixed_examples_and_they_head_the_specification():
    from app.layers.codegen.layers import requirement_from_answer
    from app.layers.codegen.profiles import profile_for
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, slices

    ctx = _designed()
    fixed = slices(ctx.workflow_spec, "assess", ctx.metadata[SCENARIO_BLUEPRINT_KEY])
    need = CodeNeed(purpose="activity", intent="compute DTI", examples=fixed)
    user = profile_for("activity").author_user(need=need, normalised={}, issues=[], previous=None)
    assert "Worked examples from the approved example runs (fixed)" in user
    assert '"dti": 44.0' in user

    own = {"input": {"application": {"applicant": "B", "income": 100, "debts": 50}},
           "output": {"affordability": {"dti": 50.0, "within_limit": False}}}
    changed = copy.deepcopy(fixed[0])
    changed["output"]["affordability"]["dti"] = 31.0          # the author "corrected" it
    req = requirement_from_answer(
        {"name": "assess_dti", "examples": [changed, own],
         "example_disputes": [{"example": 1, "reason": "rounding"}, {"example": 9, "reason": "x"}]},
        need, {})
    assert req.examples[:2] == fixed                          # the approved values stay
    assert req.examples[2] == own and len(req.examples) == 3
    assert req.example_disputes == [{"example": 1, "reason": "rounding"}]


def test_without_runs_the_author_writes_its_own_examples_as_before():
    from app.layers.codegen.layers import requirement_from_answer

    own = [{"input": {"x": 1}, "output": {"y": 2}}]
    req = requirement_from_answer({"name": "t", "examples": own}, CodeNeed(purpose="activity"), {})
    assert req.examples == own


def test_the_activity_layer_hands_each_activity_its_slice(monkeypatch):
    from app.layers.workflow import tool_gap_layer
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    ctx = _designed()
    assert "examples=scenario_slices(spec, cap.id, ctx.metadata.get(SCENARIO_BLUEPRINT_KEY)" in \
        open(tool_gap_layer.__file__, encoding="utf-8").read()
    assert tool_gap_layer.SCENARIO_BLUEPRINT_KEY == SCENARIO_BLUEPRINT_KEY
    assert tool_gap_layer.scenario_slices(ctx.workflow_spec, "assess",
                                          ctx.metadata[SCENARIO_BLUEPRINT_KEY])


def test_an_agent_is_designed_with_its_part_of_the_runs():
    from app.layers.workflow.design_layer import _example_runs

    ctx = _designed()
    block = _example_runs(ctx, "decide")
    assert "THE APPROVED EXAMPLE RUNS" in block and '"outcome": "decline"' in block
    assert _example_runs(_ctx(), "decide") == ""


# ── The dry run starts from them ────────────────────────────────────────────


def test_approved_runs_become_scenarios_expecting_what_the_rules_fix():
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, TEXT_PLACEHOLDER, dry_run_scenarios)

    ctx = _designed()
    [typical, above] = dry_run_scenarios(ctx.workflow_spec, ctx.metadata[SCENARIO_BLUEPRINT_KEY],
                                         {"assess", "decide"})
    assert typical["input"] == {"application": {"applicant": "A. Shah", "income": 5000,
                                                "debts": 1500, "notes": TEXT_PLACEHOLDER}}
    paths = {e["path"]: e["equals"] for e in above["expect"]}
    # The agent's decision is expected; its own judged figure is not.
    assert paths["step_decide_output.decision.outcome"] == "decline"
    assert "step_decide_output.decision.confidence" not in paths
    # The code step's figures are expected exactly.
    assert paths["step_assess_output.affordability.dti"] == 44.0
    assert paths["step_assess_output.affordability.within_limit"] is False
    assert list(paths)[0].startswith("step_decide_output")     # the last step first


def test_scenario_design_uses_the_approved_runs_without_a_model_call(monkeypatch):
    from types import SimpleNamespace

    from app.config import settings
    from app.core import decision
    from app.db_connections import scenario_data
    from app.layers.workflow import verify_layers
    from app.workflow_inputs import run_input

    ctx = _designed()
    ctx.workflow_spec.definition = SimpleNamespace(
        steps=[SimpleNamespace(id="assess"), SimpleNamespace(id="decide")], input_schema=[])
    monkeypatch.setattr(settings, "WORKFLOW_DRY_RUN_SCENARIOS", 2, raising=False)
    monkeypatch.setattr(scenario_data, "context_for", lambda d: {})
    monkeypatch.setattr(run_input, "check", lambda d, payload: [])

    async def no_model(*a, **k):
        raise AssertionError("the approved runs need no model call")

    monkeypatch.setattr(decision, "decide", no_model)
    reached = []

    async def next_(c):
        reached.append(c)
        return c

    asyncio.run(verify_layers.ScenarioDesignLayer().process(ctx, next_))
    scenarios = ctx.metadata[verify_layers.SCENARIOS_KEY]
    assert reached and [s["name"] for s in scenarios] == ["Typical approval", "Just above the limit"]
    assert all(s["approved"] for s in scenarios)


def test_on_a_database_the_approved_runs_guide_the_scenario_designer():
    from app.layers.workflow.verify_layers import _approved_block

    approved = [{"name": "Typical", "input": {"application": {}}, "expect": []}]
    assert "replace identifiers" in _approved_block(approved, database=True)
    assert "first scenarios" in _approved_block(approved, database=False)
    assert _approved_block([], database=False) == ""


def test_the_run_form_example_starts_from_the_typical_run():
    from app.layers.workflow.input_schema_layer import _approved_example_block

    block = _approved_example_block(_designed())
    assert "THE TYPICAL APPROVED EXAMPLE RUN" in block and '"income": 5000' in block
    assert '"dti"' not in block                       # only the run input
    assert _approved_example_block(_ctx()) == ""


# ── Placement ───────────────────────────────────────────────────────────────


def test_the_runs_are_designed_after_the_plan_graph_and_before_the_review():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("plan_topology") < names.index("scenario_blueprint") \
        < names.index("plan_review") < names.index("activity_gap")


def test_a_change_to_the_runs_alone_restarts_at_them():
    from app.plan_review.layer import RESTART_AT
    from app.plan_review.prompts import PLAN_CHANGE_SYSTEM_PROMPT

    assert "scenario_blueprint" in RESTART_AT
    assert '"scenario_blueprint"' in PLAN_CHANGE_SYSTEM_PROMPT


def test_the_plan_shows_the_runs():
    from app.layers.workflow.topology_layer import PlanTopologyLayer
    from app.plan_review import blueprint

    ctx = _designed()
    ctx.workflow_spec.inventory = {}
    PlanTopologyLayer().apply(ctx, {"entry_step": "assess", "steps": [
        {"id": "assess", "type": "tool", "next_steps": ["decide"]},
        {"id": "decide", "type": "agent", "next_steps": []}]})
    shown = blueprint.build(ctx)
    assert [s["name"] for s in shown["scenarios"]] == ["Typical approval", "Just above the limit"]
    assert all("unknown_records" not in s for s in shown["scenarios"])
    assert shown["scenarios"][1]["records"]["affordability"] == {"dti": 44.0, "within_limit": False}
    json.dumps(shown, default=str)
