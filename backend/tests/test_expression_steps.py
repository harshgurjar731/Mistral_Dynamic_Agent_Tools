"""Phase 5 wiring: transform and decision steps made, bound, validated and run (design §9.5–9.6)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.workflow_engine.models import StepType, WorkflowStep
from app.services.workflow_engine.step_runners import run_transform_step
from app.services.workflow_engine.validation import _validate_transform_step
from app.step_makers import expression
from tests.test_expressions import ENV, ERP, FACT_TYPES, FACTS, INPUTS, VALIDATION

FACTS_RECORD = {"type": "object", "required": list(FACT_TYPES), "properties": FACT_TYPES}
VERDICT = {"type": "object", "required": ["decision"], "properties": VALIDATION["outputs"]}
#: The validation table over one ``facts`` record, as a made step reads it.
TABLE = {**VALIDATION, "inputs": [{"name": c["name"], "expr": f"facts.{c['expr']}"} for c in VALIDATION["inputs"]]}


def _facts_step() -> WorkflowStep:
    return WorkflowStep(id="derive_facts", type=StepType.TRANSFORM, config={
        "expression_program": FACTS,
        "arguments": {"confirmation": "{{confirmation}}", "erp": "{{step_fetch_output.erp_context}}",
                      "as_of": "{{as_of}}"},
        "input_schemas": ENV, "output_record": "facts"})


def _decision_step() -> WorkflowStep:
    return WorkflowStep(id="validate", type=StepType.TRANSFORM, config={
        "decision_table": TABLE, "arguments": {"facts": "{{step_derive_facts_output.facts}}"},
        "input_schemas": {"facts": FACTS_RECORD}, "output_schema": VERDICT, "output_record": "verdict"})


@pytest.mark.parametrize("confirmation", INPUTS["confirmations"], ids=lambda c: c["shipment_no"])
def test_engine_runs_the_made_steps(confirmation):
    variables = {"confirmation": confirmation, "as_of": "2026-12-11T08:00:00",
                 "step_fetch_output": {"erp_context": ERP[confirmation["shipment_no"]]}}
    facts = asyncio.run(run_transform_step(_facts_step(), variables))
    assert facts.status == "completed", facts.error
    variables["step_derive_facts_output"] = facts.output
    verdict = asyncio.run(run_transform_step(_decision_step(), variables))
    assert verdict.status == "completed", verdict.error
    expected = INPUTS["expected"][confirmation["shipment_no"]]
    assert verdict.output["verdict"]["decision"] == expected["decision"]
    if expected["decision"] == "rejected":
        assert verdict.output["verdict"]["reason"] == expected["reason_codes"][0]
    assert verdict.output["matched_rules"]
    json.dumps(verdict.output)  # plain values only


def test_unresolved_input_fails_the_step():
    result = asyncio.run(run_transform_step(_decision_step(), {}))
    assert result.status == "failed" and "Missing input" in result.error


def test_validation_compiles_and_checks_the_table():
    assert list(_validate_transform_step(_decision_step())) == []
    broken = _decision_step()
    broken.config["decision_table"] = {**TABLE, "inputs": [{"name": "found", "expr": "facts.fund"}, *TABLE["inputs"][1:]]}
    issues = list(_validate_transform_step(broken))
    assert [i.code for i in issues] == ["transform.does_not_compile"] and "fund" in issues[0].message
    overlapping = _decision_step()
    overlapping.config["decision_table"] = {**TABLE, "hit_policy": "unique"}
    assert any(i.code == "decision.c8" and i.severity == "error" for i in _validate_transform_step(overlapping))


def _answers(*answers):
    calls = []

    async def decide(client, *, route, system, user, phase):
        calls.append({"route": route, "user": user})
        return answers[len(calls) - 1]
    return decide, calls


def test_maker_retries_once_with_the_problems(monkeypatch):
    bad = dict(TABLE, inputs=[{"name": "found", "expr": "facts.fund"}, *TABLE["inputs"][1:]])
    decide, calls = _answers(json.dumps(bad), json.dumps(TABLE))
    monkeypatch.setattr("app.core.decision.decide", decide)
    made = asyncio.run(expression.make(None, kind="decision", name="Validate", purpose="Validate the confirmation",
                                       inputs={"facts": FACTS_RECORD}, output_schema=VERDICT))
    assert made.ok and made.definition["hit_policy"] == "first"
    assert len(calls) == 2 and calls[0]["route"] == "expression_step"
    assert "fund" in calls[1]["user"] and "fix them" in calls[1]["user"]


def test_maker_checks_examples_and_gives_up_after_two(monkeypatch):
    wrong = json.loads(json.dumps(TABLE))
    wrong["rules"][-1]["then"] = {"decision": "rejected", "reason": None}  # never records anything
    decide, calls = _answers(json.dumps(wrong), json.dumps(wrong))
    monkeypatch.setattr("app.core.decision.decide", decide)
    facts = {k: v for k, v in {"found": True, "status": "in_transit", "has_receipt": False, "time_order_ok": True,
                               "lines_match": True, "any_rejected": False, "any_damaged": False,
                               "on_time": True, "asn_ok": True}.items()}
    made = asyncio.run(expression.make(None, kind="decision", name="Validate", purpose="Validate",
                                       inputs={"facts": FACTS_RECORD}, output_schema=VERDICT,
                                       examples=[{"input": {"facts": facts}, "output": {"decision": "recorded"},
                                                  "provenance": "approved"}]))
    assert not made.ok and len(calls) == 2
    assert "expected \"recorded\", got \"rejected\"" in made.reason


def test_maker_refuses_collect_and_accepts_cannot(monkeypatch):
    decide, calls = _answers(json.dumps({**TABLE, "hit_policy": "collect"}), json.dumps({"cannot": "needs a PDF parser"}))
    monkeypatch.setattr("app.core.decision.decide", decide)
    made = asyncio.run(expression.make(None, kind="decision", name="V", purpose="V",
                                       inputs={"facts": FACTS_RECORD}, output_schema=VERDICT))
    assert not made.ok and made.reason == "needs a PDF parser"
    assert "hit_policy must be" in calls[1]["user"]


def test_decision_words():
    assert expression.prefers_decision("Validate each confirmation and assign reason codes")
    assert not expression.prefers_decision("Compute line totals from quantities and prices")


def test_topology_binds_made_steps_as_transforms(monkeypatch):
    from app.layers.workflow import topology_layer

    monkeypatch.setattr("app.layers.workflow.expression_step_layer.step_config",
                        lambda spec, cap_id, made: {"decision_table": made["definition"], "output_record": "verdict"})
    ctx = SimpleNamespace(metadata={"expression_steps": {"validate": {"kind": "decision", "definition": TABLE}}},
                          workflow_spec=None)
    topology = {"steps": [{"id": "validate", "type": "tool", "config": {"tool_name": "x"}},
                          {"id": "notify", "type": "agent", "config": {}}], "keep_config": ["review"]}
    assert topology_layer._expression_steps(ctx, topology) == ["validate"]
    assert topology["steps"][0]["type"] == "transform"
    assert topology["steps"][0]["config"]["decision_table"] is TABLE
    assert topology["keep_config"] == ["review", "validate"]
    assert topology["steps"][1]["type"] == "agent"


def test_check_and_evaluate_routes():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routes.expressions import router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    body = {"kind": "decision", "definition": {**TABLE, "hit_policy": "unique"},
            "input_schemas": {"facts": FACTS_RECORD}, "output_schema": VERDICT}
    checked = client.post("/api/expressions/check", json=body).json()
    assert not checked["ok"] and any("both match" in p for p in checked["problems"])
    body["definition"] = TABLE
    assert client.post("/api/expressions/check", json=body).json()["ok"]
    facts = {"found": False, "status": None, "has_receipt": False, "time_order_ok": True, "lines_match": True,
             "any_rejected": False, "any_damaged": False, "on_time": True, "asn_ok": True}
    out = client.post("/api/expressions/evaluate", json={**body, "inputs": {"facts": facts}}).json()
    assert out["output"]["reason"] == "UNKNOWN_SHIPMENT"
    assert "size" in client.get("/api/expressions/functions").json()["functions"]


# ── Receive-and-verify build: what made every expression step fall back to code ──

def test_a_regex_escape_reads_as_written():
    from app.expressions.program import compile_expression

    prog = compile_expression("matches(s, '^\\d{4}-\\d{2}-\\d{2}T')", {"s": {"type": "string"}})
    assert prog.evaluate({"s": "2026-12-11T08:41:04Z"}) is True
    assert prog.evaluate({"s": "11/12/2026"}) is False


def test_a_stray_equals_says_how_to_compare():
    from app.expressions.program import compile_expression
    from app.expressions.syntax import ExpressionError

    with pytest.raises(ExpressionError, match="compare with =="):
        compile_expression("x = 1", {"x": {"type": "integer"}})


def test_decision_tables_are_not_tried_for_list_or_record_outputs():
    import asyncio

    from app.step_makers import expression

    item = {"type": "object", "properties": {
        "shipment_no": {"type": "string"}, "needs_review": {"type": "boolean"},
        "rejected_lines": {"type": "array", "items": {"type": "object", "properties": {"line_no": {"type": "string"}}}},
        "carrier_claim": {"anyOf": [{"type": "null"}, {"type": "object", "properties": {"amount": {"type": "number"}}}]}}}
    out = {"type": "object", "properties": {"reviews": {"type": "array", "items": item}}, "required": ["reviews"]}
    assert expression.table_unfit(out) == ["rejected_lines", "carrier_claim"]
    flat = {"type": "object", "properties": {"decision": {"type": "string", "enum": ["a", "b"]},
                                            "note": {"type": ["string", "null"]}}}
    assert expression.table_unfit(flat) == []

    class NoModel:
        def __getattr__(self, name):
            raise AssertionError("the model must not be asked")

    made = asyncio.run(expression.make(NoModel(), kind="decision", name="route", purpose="decide review",
                                       inputs={"x": {"type": "object"}}, output_schema=out))
    assert not made.ok and "rejected_lines" in made.reason
