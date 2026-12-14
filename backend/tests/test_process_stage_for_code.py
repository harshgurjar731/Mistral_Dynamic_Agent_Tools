"""Activity code and database SQL are written to the process stage they perform.

* a step's process stage is rendered for code: its decision and each outcome's
  condition, the controls and regulations behind them, the exceptions and how
  each is handled, and the data it reads and produces;
* the specification author and the tool service are given it, it is kept on the
  requirement for every rebuild, and only refs it gave are recorded as applied;
* the SQL writer is given it, and the refs the statement applies are recorded;
* with process knowledge off, or a step that performs no stage, nothing changes.
"""

import asyncio
import json

from app.build_prereqs import apply
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, CodeNeed, CodeRequirement, CodeResolution, WorkflowSpec
from app.process import context as pk_context, pipeline as pk

from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_database_contracts_and_scenarios import GOOD_SQL, INPUT, ORDER, OUTPUT, REQUEST, o2c  # noqa: F401
from tests.test_integrations_and_databases import dbs  # noqa: F401 — fixture

PROCESS = {
    "process": {"name": "Order to cash"},
    "stages": [
        {"id": "intake", "name": "Order intake", "actor_type": "system",
         "purpose": "Capture the order.", "outputs": ["sales_order"]},
        {"id": "feasibility", "name": "Delivery feasibility", "actor_type": "system",
         "purpose": "Decide whether the order can ship on the requested date.",
         "inputs": ["sales_order"], "outputs": ["feasibility_result"], "controls": ["credit_hold"],
         "decision": {"question": "Can it ship on time?", "outcomes": [
             {"label": "feasible", "condition": "every line has stock on hand >= ordered qty"},
             {"label": "partial", "condition": "at least one line is short by under 20%",
              "next_stage": "backorder"},
             {"label": "infeasible", "condition": "any line is short by 20% or more"}]}},
    ],
    "controls": [
        {"id": "credit_hold", "description": "Orders of customers on credit hold are never confirmed.",
         "mandatory": True, "regulation": "sox"},
        {"id": "audit", "description": "Every change is logged.", "mandatory": True,
         "applies_to": ["intake"]},
    ],
    "exceptions": [
        {"id": "unknown_item", "condition": "An item is not in the catalogue",
         "handling": "Mark the line infeasible with reason unknown_item.", "applies_to": ["feasibility"]},
    ],
    "regulations": [{"id": "sox", "name": "SOX", "requirement": "Revenue controls are enforced."}],
    "data_entities": [
        {"name": "sales_order", "fields": ["order_no (string)", "status (received|open|closed)"]},
        {"name": "feasibility_result", "fields": ["outcome (feasible|partial|infeasible)"]},
    ],
    "glossary": {"ATP": "Available to promise"},
}


def _pc() -> dict:
    return pk_context.build([{"id": 1, "title": "O2C", "version": 2, "content": PROCESS}], mode="uploaded")


def _ctx(**kw) -> PipelineContext:
    ctx = PipelineContext(query="q", client=object(), **kw)
    ctx.metadata[pk.CONTEXT_KEY] = _pc()
    ctx.metadata[pk.USAGE_KEY] = {}
    return ctx


# ── The stage, rendered for code ────────────────────────────────────────────


def test_a_stage_is_rendered_with_its_rules_and_only_its_own():
    text = pk_context.stage_for_code(_pc(), "feasibility")
    assert text.startswith("Process: Order to cash")
    assert "[stage:feasibility] Delivery feasibility" in text
    assert "partial when at least one line is short by under 20% (then stage backorder)" in text
    assert "[control:credit_hold] (MANDATORY) Orders of customers on credit hold" in text
    assert "[regulation:sox]" in text and "Revenue controls are enforced." in text
    assert "[exception:unknown_item]" in text and "reason unknown_item" in text
    assert "status (received|open|closed)" in text and "outcome (feasible|partial|infeasible)" in text
    assert "ATP = Available to promise" in text
    # Another stage's control is not this stage's rule.
    assert "control:audit" not in text
    assert pk_context.refs_in(text)[:2] == ["stage:feasibility", "control:credit_hold"]


def test_nothing_is_given_without_a_stage_or_with_process_knowledge_off():
    assert pk_context.stage_for_code(_pc(), "no_such_stage") == ""
    assert pk.code_text(_ctx(), None) == ""
    assert pk.code_text(PipelineContext(query="q"), "feasibility") == ""   # off
    assert pk.code_text(_ctx(), "stage:feasibility") == pk_context.stage_for_code(_pc(), "feasibility")


def test_only_refs_the_text_gave_are_taken_as_applied():
    text = pk_context.stage_for_code(_pc(), "feasibility")
    answer = ["[control:credit_hold]", {"ref": "exception:unknown_item"}, "control:audit", "stage:invented",
              "control:credit_hold"]
    assert pk.applied_refs(text, answer) == ["control:credit_hold", "exception:unknown_item"]
    assert pk.applied_refs(text, "not a list") == []


# ── Activity code ───────────────────────────────────────────────────────────


def test_the_specification_author_and_the_tool_service_are_given_the_stage():
    from app.layers.codegen.layers import requirement_from_answer
    from app.layers.codegen.profiles import RequirementProfile

    stage = pk_context.stage_for_code(_pc(), "feasibility")
    need = CodeNeed(purpose="activity", origin="workflow", intent="Check feasibility",
                    process_stage=stage)
    prompt = RequirementProfile().author_user(need=need, normalised={}, issues=[], previous=None)
    assert "## Business-process stage this code performs" in prompt
    assert "infeasible when any line is short by 20% or more" in prompt
    assert '"process_refs"' in prompt

    req = requirement_from_answer({"name": "check_feasibility", "description": "d",
                                   "process_refs": ["control:credit_hold", "control:audit"]}, need, {})
    assert req.process_stage == stage and req.process_refs == ["control:credit_hold"]
    request = req.as_request()
    assert request["process_stage"] == stage and "process_refs" not in request
    # Kept with the stored requirement: a rebuild still follows the stage.
    assert CodeRequirement.from_dict(request).process_stage == stage
    from app.services import code_rebuild

    assert code_rebuild.spec_from_record({"spec": {**request, "name": "x"}})["process_stage"] == stage


def test_a_feedback_rebuild_keeps_the_industry_knowledge_and_the_stage():
    from app.services import code_rebuild

    industry = [{"ref": "industry:4", "title": "Credit hold", "force": "must", "body": "Never confirm."}]
    record = {"name": "x", "spec": {"name": "x", "purpose": "activity", "industry_knowledge": industry,
                                    "process_stage": "[stage:feasibility] Delivery feasibility"}}
    requirement, _ = code_rebuild.build_request(record, error="boom", comment="", failing_input=None,
                                                expected_output=None)
    assert requirement["industry_knowledge"] == industry
    assert requirement["process_stage"] == "[stage:feasibility] Delivery feasibility"
    assert CodeRequirement.from_dict(requirement).as_request()["industry_knowledge"] == industry


def test_without_a_stage_the_author_prompt_and_request_are_unchanged():
    from app.layers.codegen.layers import requirement_from_answer
    from app.layers.codegen.profiles import RequirementProfile

    need = CodeNeed(purpose="activity", origin="workflow", intent="Check feasibility")
    prompt = RequirementProfile().author_user(need=need, normalised={}, issues=[], previous=None)
    assert "Business-process stage" not in prompt
    req = requirement_from_answer({"name": "x", "process_refs": ["control:credit_hold"]}, need, {})
    assert "process_stage" not in req.as_request() and req.process_refs == []


def test_the_activity_layer_sends_each_step_its_stage_and_records_what_was_applied(monkeypatch):
    from app.layers.workflow.tool_gap_layer import ActivityGapLayer

    sent = []

    async def resolve(needs, **kw):
        sent.extend(needs)
        out = []
        for need in needs:
            req = CodeRequirement(name=need.name_hint, purpose="activity", process_stage=need.process_stage,
                                  process_refs=["control:credit_hold"] if need.process_stage else [])
            out.append(CodeResolution(status="built", name=need.name_hint, version=1, purpose="activity",
                                      requirement=req, output_schema={"type": "object"}))
        return out
    monkeypatch.setattr("app.layers.codegen.resolve_code_needs", resolve)

    ctx = _ctx()
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="check", name="check_feasibility", purpose="Check feasibility", kind="activity",
                       process_stage="feasibility"),
        CapabilitySpec(id="notify", name="notify_customer", purpose="Tell the customer", kind="activity",
                       depends_on=["check"])], inventory={"activities": []})

    async def nxt(c):
        return c
    asyncio.run(ActivityGapLayer().process(ctx, nxt))
    by_name = {n.name_hint: n for n in sent}
    assert "infeasible when any line is short by 20% or more" in by_name["check_feasibility"].process_stage
    assert by_name["notify_customer"].process_stage == ""
    used = pk.usage_for(ctx, ActivityGapLayer.name)
    assert [(u["ref"], u["target"]) for u in used] == [("control:credit_hold", "check")]
    assert "applied in the code of check_feasibility" in used[0]["how"]


# ── Database SQL ────────────────────────────────────────────────────────────


def test_the_sql_writer_is_given_the_stage_and_the_refs_it_applies_are_recorded(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    seen = []

    async def decide(client, **kw):
        seen.append(kw)
        return json.dumps({"sql": GOOD_SQL, "returns": "one", "output_path": "order_data",
                           "param_map": {"order_no": "order_request.order_no"}, "description": "The order",
                           "process_refs": ["control:credit_hold", "control:audit"]})
    monkeypatch.setattr("app.core.decision.decide", decide)

    ctx = _ctx()
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="load_order", name="Load order", purpose="Read the order to check",
                       kind="activity", process_stage="feasibility")], inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "schema": REQUEST},
                    "order_data": {"origin": "load_order", "schema": ORDER}},
        "bindings": {"load_order": {"consumes": ["order_request"], "produces": "order_data"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_order": "O2C_DB"}

    async def nxt(c):
        return c
    ctx = asyncio.run(DatabaseQueryLayer().process(ctx, nxt))
    assert "PROCESS STAGE, when given" in seen[0]["system"]
    user = seen[0]["user"]
    assert "PROCESS STAGE THIS STEP PERFORMS" in user
    assert "Orders of customers on credit hold are never confirmed." in user
    assert ctx.metadata["activity_bindings"]["load_order"]
    used = pk.usage_for(ctx, DatabaseQueryLayer.name)
    assert [(u["ref"], u["target"]) for u in used] == [("control:credit_hold", "load_order")]


def test_the_sql_prompt_is_unchanged_without_process_knowledge(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    seen = []

    async def decide(client, **kw):
        seen.append(kw["user"])
        return json.dumps({"sql": GOOD_SQL, "returns": "one", "output_path": "order_data",
                           "param_map": {"order_no": "order_request.order_no"}, "description": "d"})
    monkeypatch.setattr("app.core.decision.decide", decide)
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="load_order", name="Load order", purpose="Read the order", kind="activity")],
        inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "schema": REQUEST},
                    "order_data": {"origin": "load_order", "schema": ORDER}},
        "bindings": {"load_order": {"consumes": ["order_request"], "produces": "order_data"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_order": "O2C_DB"}

    async def nxt(c):
        return c
    asyncio.run(DatabaseQueryLayer().process(ctx, nxt))
    assert "PROCESS STAGE THIS STEP" not in seen[0]
    assert seen[0].rstrip().endswith("- order_data.lines[].qty")
    assert INPUT and OUTPUT  # the contract fixtures stay in use
