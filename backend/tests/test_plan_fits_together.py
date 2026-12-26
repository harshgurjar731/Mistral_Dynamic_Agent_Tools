"""Plans whose steps fit: contract in parts, real run inputs, approvals, absent records.

Modelled on o2c_customer_onboarding, whose plan lost its data contract: the run form asked
for database values, file names were given whole documents, later steps read a decision the
review never returned, and a comparison was passed to a step as words.
"""

import asyncio
import json
import pathlib

import pytest

from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.layers.workflow import approvals, run_inputs
from app.layers.workflow import data_contract_layer as dc
from app.layers.workflow.dataflow_layer import _apply_contract, _unknown_reads
from app.services.workflow_engine.argument_shapes import check_argument_shapes
from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep
from app.services.workflow_engine.review_output import step_output
from app.workflow_inputs.listed import listed_inputs, looks_up

GOAL = """Build a workflow that takes one new customer's documents and creates the customer.

INPUTS (run form)
- setup_request: file, required, multiple, accepts image, pdf. Internal set-up request.
- registry_lookups: object, required. Look-up results with the lists company_registry,
  gst_registry and bank_account_verification.
- processed_at: datetime, required. The moment treated as "now".
- note: text, optional. Anything to add.

STEPS
1. Read the request.
2. Read existing customers and the highest numbers from the database.
"""


def _text(d="d"):
    return {"type": "string", "description": d}


def _obj(**props):
    return {"type": "object", "properties": props, "required": list(props)}


CHECKS = _obj(status=_text(), request_number=_text())
ANSWER = {
    "records": [
        {"name": "setup_request", "origin": "run_input", "description": "Request", "schema": _obj(content=_text())},
        {"name": "registry_lookups", "origin": "run_input", "description": "Look-ups",
         "schema": _obj(company_registry={"type": "array", "description": "c", "items": _obj(cin=_text())})},
        {"name": "processed_at", "origin": "run_input", "description": "Now", "schema": _obj(value=_text())},
        {"name": "note", "origin": "run_input", "description": "Note", "schema": _text()},
        {"name": "request_fields", "origin": "read_request", "description": "Fields", "schema": CHECKS},
        {"name": "check_results", "origin": "validate", "description": "Checks", "schema": CHECKS},
        {"name": "approval", "origin": "approve", "description": "Decision", "schema": {}},
        {"name": "erp_keys", "origin": "create", "description": "Keys", "schema": _obj(bp=_text())},
        {"name": "final_result", "origin": "report", "description": "Result", "schema": _obj(outcome=_text())},
    ],
    "capabilities": [
        {"id": "read_request", "consumes": ["setup_request", "note"], "produces": "request_fields"},
        {"id": "validate", "consumes": ["request_fields", "registry_lookups", "run_documents", "processed_at"],
         "produces": "check_results"},
        {"id": "approve", "consumes": ["request_fields", "check_results"], "produces": "approval"},
        {"id": "create", "consumes": ["request_fields", "approval"], "produces": "erp_keys"},
        {"id": "report", "consumes": ["check_results", "approval", "erp_keys"], "produces": "final_result"},
    ],
    "reasoning": "r",
}


def _caps():
    kinds = {"read_request": "agent", "approve": "human_review"}
    order = ["read_request", "validate", "approve", "create", "report"]
    return [CapabilitySpec(id=i, name=i, kind=kinds.get(i, "activity"), depends_on=order[max(0, n - 1):n])
            for n, i in enumerate(order)]


def _ctx(goal=GOAL):
    return PipelineContext(workflow_spec=WorkflowSpec(goal=goal, capabilities=_caps()))


def _decide(monkeypatch, answer, goal=GOAL, tables=None, ctx=None):
    """Run the layer; ``answer(prompt)`` returns the model's answer or raises."""
    prompts = []

    async def fake(client, **kw):
        prompts.append(kw["user"])
        value = answer(kw["user"])
        return value if isinstance(value, str) else json.dumps(value)

    monkeypatch.setattr("app.core.decision.decide", fake)
    monkeypatch.setattr("app.layers.workflow.written_tables.find_named_tables", lambda goal: tables or {})
    went_on = []

    async def done(c):
        went_on.append(True)
        return c

    ctx = ctx or _ctx(goal)
    asyncio.run(dc.DataContractLayer().process(ctx, done))
    return ctx, prompts, bool(went_on)


STEPS = [
    {"id": "read_request", "type": "agent", "next_steps": ["validate"]},
    {"id": "validate", "type": "tool", "next_steps": ["is_new"]},
    {"id": "is_new", "type": "condition", "next_steps": [], "config": {
        "true_step": "approve", "false_step": "report",
        "expression": "{{step_validate_output.check_results.status}} == 'PASS'"}},
    {"id": "approve", "type": "human_review", "next_steps": ["is_approved"], "config": {"reviewer_role": "MDG"}},
    {"id": "is_approved", "type": "condition", "next_steps": [], "config": {
        "true_step": "create", "false_step": "report", "expression": "{{step_approve_output.approval.approved}} == True"}},
    {"id": "create", "type": "tool", "next_steps": ["report"]},
    {"id": "report", "type": "tool", "next_steps": []},
]


def _steps():
    out = json.loads(json.dumps(STEPS))
    for s in out:
        s.setdefault("config", {})
        s["parallel_group"] = None
    return out


# ── The request's own list of inputs ───────────────────────────────────────


def test_the_listed_inputs_are_read_with_their_types():
    found = listed_inputs(GOAL)
    assert list(found) == ["setup_request", "registry_lookups", "processed_at", "note"]
    assert found["setup_request"]["type"] == "file" and found["setup_request"]["multiple"] is True
    assert found["setup_request"]["accept"] == ["image", "pdf"]
    assert found["registry_lookups"]["type"] == "object" and "bank_account" in found["registry_lookups"]["description"]
    assert found["processed_at"]["format"] == "datetime"
    assert found["note"]["required"] is False


def test_every_prompt_in_the_o2c_file_lists_its_inputs():
    path = pathlib.Path(__file__).resolve().parents[2] / "CustomerOrderMgmt_Workflow_Prompts.md"
    if not path.exists():
        pytest.skip("the prompts file is not in this checkout")
    import re

    prompts = [p for p in re.findall(r"```text\n(.*?)```", path.read_text(encoding="utf-8"), re.S) if "INPUTS" in p]
    assert prompts
    for prompt in prompts:
        found = listed_inputs(prompt)
        assert found and all(f["type"] for f in found.values()), prompt[:80]
    onboarding = next(listed_inputs(p) for p in prompts if "o2c_customer_onboarding" in p.splitlines()[0])
    assert list(onboarding) == ["setup_request", "onboarding_email", "information_form", "incorporation_certificate",
                                "gst_certificates", "bank_letter", "registry_lookups", "processed_at"]


@pytest.mark.parametrize("text", ["Read the inputs and write a letter.", "Step inputs:\n- amount: number",
                                  "Inputs are checked first.\n- one", ""])
def test_a_request_without_a_list_has_none(text):
    assert listed_inputs(text) == {}


def test_names_of_stored_data():
    assert looks_up("existing_cins") and looks_up("highest_existing_keys") and looks_up("staged_crm_keys")
    assert not looks_up("customer_name") and not looks_up("processed_at")


# ── Run inputs keep their real types ───────────────────────────────────────


def test_run_inputs_take_the_listed_types(monkeypatch):
    ctx, prompts, went_on = _decide(monkeypatch, lambda p: ANSWER)
    assert went_on and len(prompts) == 1, ctx.metadata.get("unresolved_postconditions")
    fields = {f["name"]: f for f in dc.run_input_fields(ctx.workflow_spec)}
    assert list(fields) == ["setup_request", "registry_lookups", "processed_at", "note"]
    assert fields["setup_request"]["type"] == "file" and fields["setup_request"]["multiple"] is True
    assert fields["processed_at"]["type"] == "string" and fields["processed_at"]["format"] == "datetime"
    assert fields["note"]["required"] is False
    params = dc.input_schema_for(ctx.workflow_spec, "validate")["properties"]
    assert params["run_documents"]["properties"]["setup_request"]["properties"]["file_name"]["type"] == "string"
    assert params["processed_at"]["type"] == "string"


def test_a_database_value_on_the_form_is_sent_back(monkeypatch):
    bad = json.loads(json.dumps(ANSWER))
    bad["records"].append({"name": "existing_cins", "origin": "run_input", "description": "CINs", "schema": _text()})
    bad["capabilities"][1]["consumes"].append("existing_cins")
    answers = iter([bad, ANSWER])
    ctx, prompts, went_on = _decide(monkeypatch, lambda p: next(answers))
    assert went_on and "existing_cins" in prompts[1] and "from the database" in " ".join(prompts[1].split())
    assert "existing_cins" not in ctx.workflow_spec.data_contract["records"]


def test_a_plan_that_keeps_asking_for_it_is_stopped(monkeypatch):
    bad = json.loads(json.dumps(ANSWER))
    bad["records"].append({"name": "existing_cins", "origin": "run_input", "description": "CINs", "schema": _text()})
    ctx, _, went_on = _decide(monkeypatch, lambda p: bad)
    assert not went_on and "existing_cins" in ctx.error


def test_without_a_list_a_stored_value_is_still_questioned():
    contract = {"records": {"request": {"origin": "run_input", "schema": _obj(name=_text(), existing_pans=_text())}}}
    table = {"crm_account": {"connection": "DB", "columns": []}}
    assert any("request.existing_pans" in p for p in run_inputs.problems(contract, {}, table, "Add a customer"))
    assert run_inputs.problems(contract, {}, {}, "Add a customer") == []
    assert run_inputs.problems(contract, {}, table, "I type existing_pans myself") == []


# ── A contract is never lost ───────────────────────────────────────────────


def _in_parts(prompt):
    if "PART 2" in prompt:
        name = prompt.rsplit("JSON Schema of the record '", 1)[1].split("'")[0]
        return {"schema": next(r for r in ANSWER["records"] if r["name"] == name)["schema"]}
    if "PART 1" in prompt:
        return {**ANSWER, "records": [{k: v for k, v in r.items() if k != "schema"} for r in ANSWER["records"]]}
    return "{ this answer was cut off"


def test_a_contract_too_long_for_one_answer_is_made_in_parts(monkeypatch):
    ctx, prompts, went_on = _decide(monkeypatch, _in_parts)
    contract = ctx.workflow_spec.data_contract
    assert went_on and not ctx.error
    assert set(contract["records"]) == {r["name"] for r in ANSWER["records"]} | {"run_documents"}
    assert dc.check_contract(contract, ctx.workflow_spec.capabilities) == []
    asked = [p for p in prompts if "PART 2" in p]
    assert not any("record 'approval'" in p or "record 'setup_request'" in p for p in asked), "fixed by the platform"


def test_a_part_that_fails_once_is_asked_again(monkeypatch):
    failed = set()

    def answer(prompt):
        if "record 'erp_keys'" in prompt and "erp" not in failed:
            failed.add("erp")
            return "not json"
        return _in_parts(prompt)

    ctx, _, went_on = _decide(monkeypatch, answer)
    assert went_on and ctx.workflow_spec.data_contract["records"]["erp_keys"]["schema"]["properties"]


def test_no_contract_stops_the_plan_instead_of_guessing(monkeypatch):
    ctx, _, went_on = _decide(monkeypatch, lambda p: "nothing readable")
    assert not went_on and ctx.workflow_spec.data_contract is None
    assert "could not be defined" in ctx.error


def test_a_failed_repair_from_a_later_check_keeps_the_contract(monkeypatch):
    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    before = json.dumps(ctx.workflow_spec.data_contract, sort_keys=True)
    inputs = [list(c.inputs) for c in ctx.workflow_spec.capabilities]
    ctx, _, went_on = _decide(monkeypatch, lambda p: "nothing readable", ctx=ctx)
    assert went_on and json.dumps(ctx.workflow_spec.data_contract, sort_keys=True) == before
    assert [list(c.inputs) for c in ctx.workflow_spec.capabilities] == inputs


# ── Approvals ──────────────────────────────────────────────────────────────


def test_the_approval_record_is_the_platforms(monkeypatch):
    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    schema = dc.record_schema(ctx.workflow_spec, "approval")
    assert set(schema["properties"]) == {"decision", "approved", "edited", "approver_user", "approved_at", "reasons"}
    from jsonschema import validate

    for decision in ("approve", "edit", "reject", "not_sampled"):
        out = step_output(decision, record="approval", decided_by="a.user", comment="c", decided_at="2026-11-04T11:00:00Z",
                          edits={"approver_user": "someone else"})
        validate(out["approval"], schema)
        assert out["approval"]["decision"] == out["review_decision"] == (
            "rejected" if decision == "reject" else "approved"), "corrected values are still an approval"
        assert out["approval"]["edited"] is (decision == "edit")
        assert out["approver_user"] == "a.user", "a corrected value never replaces who decided"


@pytest.mark.parametrize("expression,goes_on", [
    ("{{step_approve_output.approval.approved}} == True", True),
    ("{{step_approve_output.approval.decision}} == 'approved'", True),
    ("{{review_decision}} != 'rejected' and {{step_validate_output.check_results.status}} == 'PASS'", True),
    ("{{step_validate_output.check_results.status}} == 'PASS'", False),
    ("{{step_approve_output.approval.approved}} or {{step_validate_output.check_results.status}} == 'PASS'", False),
    ("{{step_approve_output.approval.approver_user}} != None", False),
    ("", False),
])
def test_a_rejection_goes_on_only_when_the_condition_separates_it(expression, goes_on):
    steps = _steps()
    steps[3]["config"]["output_record"] = "approval"
    steps[4]["config"]["expression"] = expression
    approvals.settle_rejections(steps)
    assert steps[3]["config"]["on_reject"] == ("continue" if goes_on else "stop")


def _definition(on_reject):
    return WorkflowDefinition(name="onboard", entry_step="approve", steps=[
        WorkflowStep(id="approve", type=StepType.HUMAN_REVIEW, next_steps=["is_approved"],
                     config={"output_record": "approval", "on_reject": on_reject}),
        WorkflowStep(id="is_approved", type=StepType.CONDITION, config={
            "expression": "{{step_approve_output.approval.approved}} == True", "true_step": "a", "false_step": "b"}),
        WorkflowStep(id="a", type=StepType.TRANSFORM, config={"transform_code": "{'r': 1}"}),
        WorkflowStep(id="b", type=StepType.TRANSFORM, config={"transform_code": "{'r': 2}"})])


def test_the_compiled_workflow_routes_a_rejection_the_same_way():
    from app.services.mistral_workflows_compiler import compile_workflow_to_python

    routed, stops = (compile_workflow_to_python(_definition(v)) for v in ("continue", "stop"))
    assert '_decision in ("timed_out",)' in routed and '_decision in ("reject", "timed_out")' in stops
    assert "record='approval'" in routed or 'record="approval"' in routed


@pytest.mark.parametrize("decision,on_reject,status,branch", [
    ("rejected", "continue", "completed", "b"), ("approved", "continue", "completed", "a"),
    ("rejected", "stop", "failed", None)])
def test_a_dry_run_takes_the_branch_of_the_decision(monkeypatch, decision, on_reject, status, branch):
    from app.services.workflow_engine import dry_run
    from app.services.workflow_engine.step_runners import run_condition_step

    monkeypatch.setattr("app.verification.context.review_decision", lambda step_id: decision)
    definition = _definition(on_reject)
    result = dry_run.stub_result(definition.steps[0], {})
    assert result.status == status
    if branch:
        after = asyncio.run(run_condition_step(definition.steps[1], {"step_approve_output": result.output}))
        assert after.output["next_step"] == branch


# ── Records of a branch not taken ──────────────────────────────────────────


def test_records_a_step_may_have_to_do_without(monkeypatch):
    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    spec = ctx.workflow_spec
    found = dc.mark_optional(spec, _steps(), "read_request")
    assert found == {"read_request": ["note"], "report": ["approval", "erp_keys"]}
    schema = dc.input_schema_for(spec, "report")
    assert schema["required"] == ["check_results"] and "Absent when" in schema["properties"]["approval"]["description"]
    assert dc.input_schema_for(spec, "create")["required"] == ["request_fields", "approval"]


def test_all_members_of_a_parallel_group_have_run():
    ctx = _ctx()
    ctx.workflow_spec.data_contract = {
        "records": {"x": {"origin": "a", "schema": {}}, "y": {"origin": "b", "schema": {}}},
        "bindings": {"c": {"consumes": ["x", "y"], "produces": None}}}
    steps = [{"id": "s", "next_steps": ["a"]}, {"id": "a", "next_steps": ["c"], "parallel_group": "g"},
             {"id": "b", "next_steps": ["c"], "parallel_group": "g"}, {"id": "c", "next_steps": []}]
    assert dc.mark_optional(ctx.workflow_spec, steps, "s") == {}


def test_an_absent_record_is_left_out_of_the_call():
    from app.services.workflow_engine.step_runners import _without_absent

    config = {"arguments": {"approval": "{{step_approve_output.approval}}", "checks": "{{step_validate_output.checks}}"},
              "optional_arguments": ["approval"]}
    assert list(_without_absent(config, {"step_validate_output": {"checks": 1}})) == ["checks"]
    assert list(_without_absent(config, {})) == ["checks"], "a required one still fails as missing"
    assert len(_without_absent(config, {"step_approve_output": {"approval": {"approved": True}}})) == 2


# ── Wiring ─────────────────────────────────────────────────────────────────


def _wired(monkeypatch):
    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    spec = ctx.workflow_spec
    steps = _steps()
    dc.mark_optional(spec, steps, "read_request")
    params = {c: dc.input_schema_for(spec, c) for c in ("validate", "create", "report")}
    spec.inventory = {"activities": [
        {"name": f"act_{c}", "parameters": p["properties"], "required": p["required"],
         "output_schema": dc.output_schema_for(spec, c)} for c, p in params.items()]}
    by_id = {s["id"]: s for s in steps}
    for c in params:
        by_id[c]["config"] = {"tool_name": f"act_{c}", "arguments": {"file_name": "{{setup_request}}"}}
    by_id["read_request"]["config"] = {"query_template": "Read the request."}
    inputs = _apply_contract(ctx, steps, [{"name": "existing_cins", "type": "array"}])
    spec.dag = {"steps": steps, "input_schema": inputs, "variables": {}, "entry_step": "read_request"}
    return ctx, by_id, inputs


def test_every_step_is_wired_from_the_contract(monkeypatch):
    ctx, by_id, inputs = _wired(monkeypatch)
    assert [f["name"] for f in inputs] == ["setup_request", "registry_lookups", "processed_at", "note"]
    template = by_id["read_request"]["config"]["query_template"]
    assert "{{setup_request}}" in template and "setup_request" not in by_id["read_request"]["config"]["input_records"]
    assert by_id["validate"]["config"]["arguments"] == {
        "request_fields": "{{step_read_request_output.request_fields}}", "registry_lookups": "{{registry_lookups}}",
        "run_documents": "{{run_documents}}", "processed_at": "{{processed_at}}"}
    assert by_id["approve"]["config"]["output_record"] == "approval"
    assert by_id["report"]["config"]["optional_arguments"] == ["approval", "erp_keys"]
    assert _unknown_reads(ctx) == []
    from app.services.workflow_engine.argument_shapes import catalog_from_inventory

    assert check_argument_shapes(ctx.workflow_spec.dag, catalog_from_inventory(ctx.workflow_spec.inventory["activities"])) == []


def test_a_name_nothing_gives_is_a_problem_not_a_form_field(monkeypatch):
    ctx, by_id, _ = _wired(monkeypatch)
    by_id["read_request"]["config"]["query_template"] += " CINs: {{existing_cins}}"
    assert any("existing_cins" in i["message"] for i in _unknown_reads(ctx))
    from app.layers.workflow.input_schema_layer import finalise_dag_inputs

    final = finalise_dag_inputs(ctx, ctx.workflow_spec.dag["input_schema"])
    assert [f["name"] for f in final] == ["setup_request", "registry_lookups", "processed_at", "note"]
    assert final[0]["type"] == "file" and final[0]["accept"] == ["image", "pdf"]


@pytest.mark.parametrize("value,param,refused", [
    ("{{step_v_output.status}} == 'PASS'", "boolean", True), ("{{a}} == 'PASS'", "string", True),
    ("{{a}} > 3", "number", True), ("{{a}}", "boolean", False), ("{{a}} > {{b}}", "string", False),
    ("Order {{a}} is in stock", "string", False)])
def test_a_comparison_is_not_an_argument(value, param, refused):
    definition = {"steps": [{"id": "s", "type": "tool", "config": {"tool_name": "t", "arguments": {"passed": value}}}]}
    activities = {"t": {"input": {"type": "object", "properties": {"passed": {"type": param}}}}}
    assert bool(check_argument_shapes(definition, activities)) is refused


# ── Example runs, database matching and later edits ───────────────────────


def test_example_runs_that_skip_a_branch_and_read_documents(monkeypatch):
    from app.layers.workflow import scenario_blueprint_layer as sb

    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    spec = ctx.workflow_spec
    dc.mark_optional(spec, _steps(), "read_request")
    checks = {"status": "DUPLICATE", "request_number": "CS-1"}
    sb.ScenarioBlueprintLayer().apply(ctx, {"scenarios": [{"name": "duplicate", "outcome": "stopped", "records": {
        "setup_request": "Request CS-1", "registry_lookups": {"company_registry": []},
        "processed_at": "2026-11-04T11:00:00+05:30", "request_fields": checks, "check_results": checks,
        "final_result": {"outcome": "duplicate"}}}]})
    runs = ctx.metadata[sb.SCENARIO_BLUEPRINT_KEY]
    sb.ScenarioBlueprintLayer()._keep_valid(ctx)
    assert len(ctx.metadata[sb.SCENARIO_BLUEPRINT_KEY]) == 1, "an optional input may be left out"
    [example] = sb.slices(spec, "report", runs)
    assert list(example["input"]) == ["check_results"]
    [example] = sb.slices(spec, "validate", runs)
    assert example["input"]["run_documents"]["setup_request"]["files"][0]["text"] == "Request CS-1"
    assert sb.slices(spec, "create", runs) == []
    [dry] = sb.dry_run_scenarios(spec, runs, {"report"})
    assert "run_documents" not in json.dumps(dry.get("input") or {})


def test_database_matching_leaves_fixed_records_alone(monkeypatch):
    from app.build_prereqs.apply import DATABASE_STEPS_KEY
    from app.layers.workflow.database_contract_layer import targets

    ctx, _, _ = _decide(monkeypatch, lambda p: ANSWER)
    ctx.metadata[DATABASE_STEPS_KEY] = {"create": "DB", "validate": "DB"}
    assert set(targets(ctx)) == {"request_fields", "erp_keys", "check_results", "registry_lookups"}


def test_an_edit_that_lets_a_rejection_through_cannot_be_saved():
    from app.services.workflow_engine.validation import validate_workflow

    def codes(definition):
        return {i.code for i in validate_workflow(definition).issues}

    good, edited = _definition("continue"), _definition("continue")
    edited.steps[1].config["expression"] = "True"
    assert "human_review.rejection_not_routed" not in codes(good)
    assert "human_review.rejection_not_routed" in codes(edited)


# ── Step kinds ─────────────────────────────────────────────────────────────


def test_an_approval_is_never_made_into_an_agent_or_code(monkeypatch):
    from app.layers.workflow.execution_mode_layer import ExecutionModeLayer
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY, PlanTopologyLayer, StepTopologyLayer

    ctx = _ctx("Only the first step is an agent. A person approves.")
    ctx.workflow_spec.inventory = {}
    kinds = {c.id: c.kind for c in ctx.workflow_spec.capabilities}
    ExecutionModeLayer().apply(ctx, {
        "decisions": [{"capability_id": c, "mode": k, "agent_reason": "reads_documents"} for c, k in kinds.items()],
        "user_step_types": {"quote": "Only the first step is an agent.", "limits_agents": True,
                            "agent_steps": ["read_request"]}})
    approve = next(c for c in ctx.workflow_spec.capabilities if c.id == "approve")
    assert approve.kind == "human_review" and not approve.code_only
    ctx.workflow_spec.data_contract = None
    PlanTopologyLayer().apply(ctx, {"entry_step": "read_request", "steps": [
        {**s, "type": "agent" if s["id"] == "approve" else s["type"], "binding": s["config"]} for s in _steps()]})
    planned = {s["id"]: s for s in ctx.metadata[PLANNED_TOPOLOGY_KEY]["steps"]}
    assert planned["approve"]["type"] == "human_review"
    StepTopologyLayer()._bind_planned(ctx, ctx.metadata[PLANNED_TOPOLOGY_KEY])
    bound = {s["id"]: s for s in ctx.workflow_spec.topology["steps"]}
    assert bound["approve"]["type"] == "human_review" and bound["approve"]["config"]["on_timeout"] == "fail"
