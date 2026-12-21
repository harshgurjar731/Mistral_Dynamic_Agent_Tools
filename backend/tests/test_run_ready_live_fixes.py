"""Fixes from the first live benchmark run of the run-ready pipeline (docs/RUN_READY_WORKFLOW_PLAN.md).

Each test names the failure it was seen as, on a credit decision goal planned end
to end on mistral-large-latest with the tool service in Docker.
"""

from __future__ import annotations

import copy

from app.core.specs import CodeNeed
from tests.test_run_ready_phase4 import _check, _ctx, assess_as_fraction, patched  # noqa: F401


# ── Mustache tags in a prompt are not run inputs ────────────────────────────


def test_a_section_tag_reads_its_variable_and_a_closing_tag_reads_nothing():
    from app.workflow_inputs.schema import ref_name

    assert [ref_name(t) for t in ("#raw_request", "/raw_request", "^flag", "! note", "> part",
                                  "a.b", "&html", "else")] == \
        ["raw_request", None, "flag", None, None, "a.b", "html", None]


def test_the_entry_step_does_not_ask_for_section_tags_as_inputs():
    """Seen as: 'Missing required inputs: #raw_request, /raw_request' on every example run."""
    from types import SimpleNamespace

    from app.workflow_inputs.schema import implicit_inputs

    entry = SimpleNamespace(id="screen", type="agent", config={
        "prompt": "{{#raw_request}}Check this request: {{raw_request}}{{/raw_request}}"})
    definition = SimpleNamespace(steps=[entry], entry_step="screen", input_schema=[], variables={})
    assert implicit_inputs(definition) == ["raw_request"]


def test_a_prompt_with_sections_renders_their_body_only_when_the_variable_has_a_value():
    from app.services.workflow_engine.step_runners import substitute_double_brackets

    template = ("{{#raw_request}}Request: {{raw_request}}{{/raw_request}}"
                "{{^raw_request}}No request given.{{/raw_request}}{{! for the reviewer }}")
    missing: list = []
    assert substitute_double_brackets(template, {"raw_request": "Lathe, £45,000"},
                                      missing=missing, mark_missing=True) == "Request: Lathe, £45,000"
    assert missing == []
    assert substitute_double_brackets(template, {"other": 1}, missing=missing,
                                      mark_missing=True) == "No request given."
    assert missing == []


# ── An agent that screens for attacks is shown them ─────────────────────────


def test_an_input_safety_agent_is_not_blocked_by_its_own_jailbreak_category():
    """Seen as: the input-safety step 403'd on 'jailbreaking' in every example run."""
    from app.layers.agent.guardrail_layer import parse_guardrails, screens_for_attacks

    purpose = ("Input Safety Validation Validate the incoming request for malicious or jailbreak "
               "content before any processing begins.")
    assert screens_for_attacks(purpose)
    g = parse_guardrails({"enabled": True, "thresholds": {"jailbreaking": 0.2}}, purpose,
                         screens_attacks=True)
    assert g.thresholds["jailbreaking"] == 1.0


def test_other_agents_keep_their_jailbreak_protection():
    from app.layers.agent.guardrail_layer import parse_guardrails, screens_for_attacks

    assert not screens_for_attacks("Credit Risk Assessment Assess credit risk from the credit file.")
    g = parse_guardrails({"enabled": True, "thresholds": {"jailbreaking": 0.2}}, "credit risk")
    assert g.thresholds["jailbreaking"] == 0.2


# ── A fixed-choice field is never given the free-text placeholder ───────────


def test_a_null_fixed_choice_field_is_reported_as_empty_with_its_choices():
    """Seen as: "routing_reason: '(text written by an earlier step)' is not one of [...]"."""
    from app.layers.workflow.scenario_blueprint_layer import TEXT_PLACEHOLDER, fill_text, record_problems

    schema = {"type": "object", "required": ["reason", "note"], "properties": {
        "reason": {"type": "string", "enum": ["referral", "amount_above_limit"]},
        "note": {"type": "string"}}}
    assert fill_text({"reason": None, "note": None}, schema) == {"reason": None, "note": TEXT_PLACEHOLDER}

    spec = _ctx()[0].workflow_spec
    spec.data_contract["records"]["routing"] = {"origin": "route", "schema": schema}
    assert record_problems(spec, "routing", {"reason": None, "note": None}) == \
        ["routing.reason: is empty: give one of referral, amount_above_limit"]


def test_a_null_optional_field_counts_as_absent():
    from app.layers.workflow.scenario_blueprint_layer import record_problems

    schema = {"type": "object", "required": ["band"], "properties": {
        "band": {"type": "string", "enum": ["low", "high"]},
        "reason": {"type": "string", "enum": ["dti", "watchlist"]}}}
    spec = _ctx()[0].workflow_spec
    spec.data_contract["records"]["risk"]["schema"] = schema
    assert record_problems(spec, "risk", {"band": "low", "reason": None}) == []


# ── A correction from the reference check sticks ────────────────────────────


def _need(examples):
    return CodeNeed(purpose="activity", intent="compute DTI", examples=copy.deepcopy(examples))


def test_a_fixed_example_the_reference_check_corrected_keeps_the_correction():
    """Seen as: every rebuild put the planned instalment back and failed on it again."""
    from app.layers.codegen.layers import keep_corrections, with_fixed_examples

    planned = {"input": {"application": {"income": 5000, "debts": 1500}},
               "output": {"affordability": {"dti": 31.0, "within_limit": True}}}
    need = _need([planned])
    sent = with_fixed_examples(need, [{"input": {"x": 1}, "output": {"affordability": {"dti": 1}}}])
    build = {"status": "spec_invalid", "report": {"corrected_examples": [
        {"case_id": "example_1", "was": planned["output"],
         "now": {"affordability": {"dti": 30.0, "within_limit": True}}},
        {"case_id": "example_2", "was": {}, "now": {"affordability": {"dti": 2}}}]}}

    assert keep_corrections(need, sent, build) == 1     # example_2 was the author's own
    assert need.examples[0]["output"]["affordability"]["dti"] == 30.0
    # The next attempt is given the corrected value, not the planned one.
    assert with_fixed_examples(need, [])[0]["output"]["affordability"]["dti"] == 30.0


def test_corrected_examples_become_corrections_to_the_runs_and_the_chain_check_applies_them(patched):
    from app.layers.workflow.chain_check_layer import EXAMPLE_CORRECTIONS_KEY
    from app.layers.workflow.scenario_blueprint_layer import (
        SCENARIO_BLUEPRINT_KEY, corrections_from, slices)

    ctx, service = _ctx(assess=assess_as_fraction)
    spec, runs = ctx.workflow_spec, ctx.metadata[SCENARIO_BLUEPRINT_KEY]
    examples = slices(spec, "assess", runs)
    examples[0]["output"]["affordability"]["dti"] = 0.3        # the reference check's value
    found = corrections_from(spec, "assess", runs, examples)
    assert found == [{"scenario": "Typical", "record": "affordability",
                      "value": {"dti": 0.3, "within_limit": True}}]

    ctx.metadata[EXAMPLE_CORRECTIONS_KEY] = [{**c, "step": "assess"} for c in found]
    patched(service)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert {"scenario": "Typical", "record": "affordability", "step": "assess", "by": "build"} \
        in report["corrected"]
    typical = ctx.metadata[SCENARIO_BLUEPRINT_KEY][0]
    assert typical["records"]["affordability"]["dti"] == 0.3
    assert EXAMPLE_CORRECTIONS_KEY not in ctx.metadata
    # The run the correction fixed now agrees with the activity.
    assert not [f for f in report["failures"] if f["scenario"] == "Typical" and f["step"] == "assess"]


def test_the_hand_over_applies_corrections_no_chain_check_used():
    import asyncio

    from app.layers.workflow.chain_check_layer import EXAMPLE_CORRECTIONS_KEY
    from app.layers.workflow.handover_layer import AgentHandoverLayer
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    ctx, _ = _ctx()
    ctx.metadata[EXAMPLE_CORRECTIONS_KEY] = [{"scenario": "Typical", "record": "affordability",
                                              "value": {"dti": 0.3}, "step": "assess"}]

    async def done(c):
        return c

    asyncio.run(AgentHandoverLayer().process(ctx, done))
    typical = ctx.metadata[SCENARIO_BLUEPRINT_KEY][0]
    assert typical["records"]["affordability"] == {"dti": 0.3, "within_limit": True, "explanation": None}
    assert "risk" in typical["stale"]


# ── A deferred activity is not run, and not called reused ───────────────────


def test_an_activity_deferred_to_its_first_run_is_skipped_not_executed(patched):
    """Seen as: 404 'does not exist' and 'reused from the catalogue' for a build that failed."""
    ctx, service = _ctx()
    del ctx.metadata["activity_versions"]["assess"]       # bound to its spec, never built
    patched(service, rebuilds=2)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert all(name != "assess_dti" for name, _, _ in service.calls)
    assert {s["reason"] for s in report["skipped"] if s["step"] == "assess"} == \
        {"not built yet — its build was deferred to the first run"}
    assert not [f for f in report["failures"] if f["step"] == "assess"]


def test_a_guardrail_block_says_what_the_category_scored():
    """Seen as: a policy agent blocked on 'jailbreaking' with no way to tell a false positive."""
    from app.services.workflow_engine.step_runners import guardrail_message

    body = ('API error occurred: Status 403. Body: {"object":"error","message":"Request blocked by guardrail '
            'policy","guardrails":[{"moderation_llm_v2":{"action":"block","categories":{'
            '"financial":{"score":0.2,"violated":false},"jailbreaking":{"score":0.4213,"violated":true}}}}]}')
    message = guardrail_message("agent_1", ["jailbreaking"], Exception(body))
    assert "on 'jailbreaking' (scored 0.421)" in message


# ── One record per step ─────────────────────────────────────────────────────


def _contract_answer():
    def rec(name, origin, schema, description="d"):
        return {"name": name, "origin": origin, "description": description, "schema": schema}

    num = {"type": "number", "description": "a figure"}
    return {
        "records": [
            rec("application", "run_input", {"type": "object", "required": ["amount"], "properties": {
                "amount": {"type": "number", "description": "GBP"}}}),
            # The metrics step's output split into one record per figure, and it produces none.
            rec("monthly_instalment", "metrics", num, "Monthly instalment, GBP"),
            rec("dscr", "metrics", num, "Debt service cover ratio"),
            rec("decision", "decide", {"type": "object", "required": ["outcome"], "properties": {
                "outcome": {"type": "string", "description": "approve or decline"}}}),
            # A side record next to the one the decision step produces.
            rec("decision_reasons", "decide", {"type": "array", "items": {"type": "string"}},
                "Why the decision was made"),
        ],
        "capabilities": [
            {"id": "metrics", "consumes": ["application"], "produces": None},
            {"id": "decide", "consumes": ["monthly_instalment", "dscr"], "produces": "decision"},
            {"id": "letter", "consumes": ["decision", "decision_reasons"], "produces": "letter_text"},
        ],
    }


def test_a_step_split_into_one_record_per_figure_returns_one_record_with_those_fields():
    """Seen as: "'credit_metrics_calculation' (activity) produces no record" after two repairs."""
    from app.core.context import PipelineContext
    from app.core.specs import CapabilitySpec, WorkflowSpec
    from app.layers.workflow.data_contract_layer import DataContractLayer, check_contract

    ctx = PipelineContext(query="credit")
    ctx.workflow_spec = WorkflowSpec(goal="credit", workflow_name="credit", capabilities=[
        CapabilitySpec(id="metrics", name="Metrics", purpose="compute", kind="activity"),
        CapabilitySpec(id="decide", name="Decide", purpose="decide", kind="agent", depends_on=["metrics"]),
        CapabilitySpec(id="letter", name="Letter", purpose="write", kind="agent", depends_on=["decide"]),
    ])
    answer = _contract_answer()
    answer["records"].append({"name": "letter_text", "origin": "letter", "description": "d",
                              "schema": {"type": "object", "properties": {
                                  "body": {"type": "string", "description": "the letter"}}}})
    DataContractLayer().apply(ctx, answer)
    contract = ctx.workflow_spec.data_contract

    metrics = contract["records"]["metrics_result"]
    assert contract["bindings"]["metrics"]["produces"] == "metrics_result"
    assert set(metrics["schema"]["properties"]) == {"monthly_instalment", "dscr"}
    assert metrics["schema"]["properties"]["dscr"]["description"] == "a figure"
    assert contract["bindings"]["decide"]["consumes"] == ["metrics_result"]
    # The decision's reasons are a field of the decision now, read through it.
    assert "decision_reasons" in contract["records"]["decision"]["schema"]["properties"]
    assert contract["bindings"]["letter"]["consumes"] == ["decision"]
    assert "monthly_instalment" not in contract["records"] and "decision_reasons" not in contract["records"]
    assert check_contract(contract, ctx.workflow_spec.capabilities) == []


def test_a_required_text_field_left_out_of_an_example_record_is_text_an_agent_writes():
    """Seen as: "draft_decision_letter.letter_metadata: 'recipient_name' is a required property"."""
    from app.layers.workflow.scenario_blueprint_layer import record_problems

    schema = {"type": "object", "required": ["outcome", "meta"], "properties": {
        "outcome": {"type": "string", "enum": ["approve", "decline"]},
        "meta": {"type": "object", "required": ["recipient_name", "pages"], "properties": {
            "recipient_name": {"type": "string"}, "pages": {"type": "integer"}}}}}
    spec = _ctx()[0].workflow_spec
    spec.data_contract["records"]["letter"] = {"origin": "decide", "schema": schema}
    assert record_problems(spec, "letter", {"outcome": "approve", "meta": {"pages": 1}}) == []
    # A figure or a choice left out is still a problem.
    assert record_problems(spec, "letter", {"outcome": "approve", "meta": {"recipient_name": "A"}}) == \
        ["letter.meta: 'pages' is a required property"]
    assert record_problems(spec, "letter", {"meta": {"pages": 1}}) == \
        ["letter: 'outcome' is a required property"]


def test_the_smoke_test_judges_composed_text_as_the_tool_service_does():
    """Seen as: 'input_safety_screening' approved by the tool service, then rolled back by the
    smoke test over the wording of an issue line."""
    from app.layers.codegen.smoke import values_match

    expected = {"issues": ["Negative value for monetary field: deposit_amount_gbp"], "code": "neg_value"}
    assert values_match(expected, {"issues": ["Negative value in deposit_amount_gbp"], "code": "neg_value"}) is None
    assert values_match(expected, {"issues": [""], "code": "neg_value"}) is not None
    assert values_match(expected, {"issues": ["Negative value"], "code": "negative"}) is not None


# ── A fixed example is a strong hint, not a veto ────────────────────────────


def _failed_build(cases, arbitration=()):
    return {"status": "failed", "report": {
        "cases": [{"case_id": c, "ok": False, "detail": "output differs from the worked example"} for c in cases],
        "arbitration": [{"case_id": c, "outcome": o} for c, o in arbitration]}}


def test_a_fixed_example_no_check_reproduces_is_released_for_the_author():
    """Seen as: 'input_safety_validation' unbuilt over an exact escaped name and an issue count,
    and every step after it ran on nothing."""
    from app.layers.codegen.layers import release_disputed, with_fixed_examples

    one = {"input": {"name": "Malicious Inc<script>"}, "output": {"issues": ["a", "b", "c"]}}
    two = {"input": {"name": "Acme Ltd"}, "output": {"issues": []}}
    three = {"input": {"name": "Beta plc"}, "output": {"issues": []}}
    need = _need([one, two, three])
    sent = with_fixed_examples(need, [])
    build = _failed_build(["example_1", "example_3"], [("example_1", "ambiguous"), ("example_3", "code_wrong")])

    assert release_disputed(need, sent, build) == 1
    # Released: the one no check reproduces. Kept: the one the reference check confirmed.
    assert [e["input"]["name"] for e in need.examples] == ["Acme Ltd", "Beta plc"]


def test_nothing_is_released_from_a_build_that_passed():
    from app.layers.codegen.layers import release_disputed

    need = _need([{"input": {"a": 1}, "output": {"b": 2}}])
    assert release_disputed(need, list(need.examples), {"status": "approved"}) == 0
    assert len(need.examples) == 1


# ── The run designer sees every field ───────────────────────────────────────


def test_the_run_designer_is_shown_every_field_of_a_large_contract():
    """Seen as: all three runs left out a required 'equipment_details' that the shortened
    schema no longer showed, through two repairs."""
    import json

    from app.core.decision import fit_json
    from app.layers.workflow.scenario_blueprint_layer import compact_schema, records_block

    long = "A long explanation of what this field means, its unit and where it comes from. " * 3
    def obj(names):
        return {"type": "object", "required": list(names), "description": long,
                "properties": {n: {"type": "string", "description": long} for n in names}}
    application = obj([f"field_{i}" for i in range(30)] + ["equipment_details"])
    application["properties"]["equipment_details"] = obj(["make", "model", "cost_gbp"])
    records = {f"record_{i}": {"produced_by": "step", "description": long,
                               "schema": obj([f"f{j}" for j in range(12)])} for i in range(10)}
    records["application"] = {"produced_by": "run_input", "description": long, "schema": application}

    # What the old view did: the schema's last properties gone, its 'required' still naming them.
    cut = json.loads(fit_json(records, 16000))
    assert "equipment_details" not in json.dumps(cut.get("application", {}).get("schema", {}).get("properties", {}))

    shown = {n: {**r, "schema": compact_schema(r["schema"])} for n, r in records.items()}
    block = json.loads(records_block(shown))
    app_schema = block["application"]["schema"]
    assert set(app_schema["properties"]) == set(application["properties"])
    assert app_schema["properties"]["equipment_details"]["required"] == ["make", "model", "cost_gbp"]
    assert "description" not in app_schema["properties"]["field_0"]


# ── A refused account stops planning, once, with Mistral's reason ───────────


BILLING = ('API error occurred: Status 402. Body: {"object":"error","message":"Workspace spending limit of '
           '80 USD reached. It only applies to the API.","type":"billing_spend_limit_workspace","code":"2310",'
           '"raw_status_code":402}')


def test_a_billing_or_key_refusal_is_told_apart_from_other_errors():
    from app.core.decision import access_refused

    assert access_refused(Exception(BILLING)) == \
        "Mistral refused the request (billing): Workspace spending limit of 80 USD reached. It only applies to the API."
    assert "API key" in access_refused(Exception('API error occurred: Status 401. Body: {"message":"Unauthorized"}'))
    # A guardrail's 403 is about one request; a 429 is a queue to join.
    assert access_refused(Exception('API error occurred: Status 403. Body: {"type":"guardrail_violation"}')) is None
    assert access_refused(Exception("API error occurred: Status 429. Rate limit exceeded")) is None


def test_a_decision_refused_for_billing_stops_the_plan_instead_of_using_a_default(monkeypatch):
    """Seen as: a spending limit reached mid-benchmark, then every layer used its default
    and seven goals each 'failed goal decomposition' in two seconds."""
    import asyncio

    from app.core import decision
    from app.core.context import PipelineContext

    class Probe(decision.DecisionLayer):
        name = "probe"
        phase = "probe"
        fell_back = False

        def build_prompt(self, ctx):
            return "system", "user"

        def apply(self, ctx, data):
            raise AssertionError("never answered")

        def fallback(self, ctx):
            Probe.fell_back = True

    async def refused(*args, **kwargs):
        raise decision.DecisionAccessDenied(decision.access_refused(Exception(BILLING)))

    monkeypatch.setattr(decision, "decide", refused)
    later = []

    async def next_(c):
        later.append(c)
        return c

    ctx = asyncio.run(Probe().process(PipelineContext(query="q"), next_))
    assert later == [] and not Probe.fell_back
    assert "spending limit" in ctx.error and "spending limit" in ctx.metadata[decision.ACCESS_DENIED_KEY]
