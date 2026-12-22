"""
Phase 5: the expression language, transforms and decision tables
(docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §9.5, §9.6).

The exit test runs the receive-and-verify validation as decision tables over
the four test confirmations (test_assets/run_inputs/o2c_receive_verify_inputs.json)
and the ERP records they refer to, frozen from the O2C demo database
(tests/fixtures/receive_verify_erp_context.json).
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.expressions import (ExpressionError, TypeCheckError, compile_expression, evaluate, parse, plain)
from app.expressions import types as ty
from app.expressions.decisions import DecisionError, cell_expression, compile_table
from app.expressions.functions import EvalError
from app.expressions.transforms import TransformError, compile_transform

ROOT = Path(__file__).resolve().parents[2]
INPUTS = json.loads((ROOT / "test_assets/run_inputs/o2c_receive_verify_inputs.json").read_text(encoding="utf-8"))
ERP = json.loads((Path(__file__).parent / "fixtures/receive_verify_erp_context.json").read_text(encoding="utf-8"))

_LINE = {"type": "object", "required": ["order_no", "line_no", "accepted_qty", "rejected_qty"], "properties": {
    "order_no": {"type": "string"}, "line_no": {"type": "integer"},
    "accepted_qty": {"type": "integer"}, "rejected_qty": {"type": "integer"},
    "reject_reason": {"type": ["string", "null"],
                      "enum": ["failed_inspection", "damaged", "wrong_item", "excess_quantity", None]}}}
CONFIRMATION = {"type": "object", "required": ["shipment_no", "delivered_at", "received_at", "lines"], "properties": {
    "shipment_no": {"type": "string"}, "delivered_at": {"type": "string", "format": "x-local-date-time"},
    "received_at": {"type": "string", "format": "x-local-date-time"}, "acknowledged_by": {"type": "string"},
    "source": {"type": "string"}, "note": {"type": ["string", "null"]},
    "lines": {"type": "array", "items": _LINE}}}
SHIPMENT = {"type": ["object", "null"], "required": ["shipment_no", "shipment_status"], "properties": {
    "shipment_no": {"type": "string"},
    "transport_arrangement": {"type": "string",
                              "enum": ["ship_to_customer", "customer_pickup", "inter_unit_facility"]},
    "carrier_code": {"type": "string"}, "promise_date": {"type": "string", "format": "date"},
    "shipment_status": {"type": "string", "enum": ["planned", "picking", "packed", "loaded", "departed",
                                                   "in_transit", "delivered", "closed"]},
    "asn_sent_at": {"type": ["string", "null"], "format": "x-local-date-time"},
    "departed_at": {"type": ["string", "null"], "format": "x-local-date-time"},
    "delivered_at": {"type": ["string", "null"], "format": "x-local-date-time"}}}
ERP_CONTEXT = {"type": "object", "required": ["receipt_count", "shipment_lines"], "properties": {
    "shipment": SHIPMENT, "receipt_count": {"type": "integer"},
    "shipment_lines": {"type": "array", "items": {"type": "object", "properties": {
        "order_no": {"type": "string"}, "line_no": {"type": "integer"}, "shipped_qty": {"type": "integer"},
        "unit_price": {"type": "string", "format": "decimal"}, "item_no": {"type": "string"},
        "line_status": {"type": "string"}}}}}}
ENV = {"confirmation": CONFIRMATION, "erp": ERP_CONTEXT, "as_of": {"type": "string", "format": "x-local-date-time"}}

# The columns the validation decides on, computed from the inputs.
FACTS = {
    "let": {
        "shipment": "erp.shipment",
        "delivered": "datetime(confirmation.delivered_at)",
        "rejected": "confirmation.lines.filter(l, l.rejected_qty > 0)",
    },
    "outputs": {
        "found": "shipment != null",
        "status": "shipment.shipment_status",
        "has_receipt": "erp.receipt_count > 0",
        "time_order_ok": "shipment.departed_at != null && datetime(shipment.departed_at) <= delivered"
                         " && delivered <= datetime(confirmation.received_at)"
                         " && datetime(confirmation.received_at) <= datetime(as_of)",
        "lines_match": "size(confirmation.lines) == size(erp.shipment_lines) && confirmation.lines.all(l, "
                       "erp.shipment_lines.exists(s, s.order_no == l.order_no && s.line_no == l.line_no "
                       "&& l.accepted_qty + l.rejected_qty == s.shipped_qty))",
        "any_rejected": "size(rejected) > 0",
        "any_damaged": "rejected.exists(l, l.reject_reason == 'damaged')",
        "on_time": "shipment != null && date(delivered) <= date(shipment.promise_date)",
        "asn_ok": "shipment.transport_arrangement == 'customer_pickup' || (shipment.asn_sent_at != null"
                  " && datetime(shipment.asn_sent_at) < delivered)",
        "inspection_result": "size(rejected) == 0 ? 'accepted' : "
                             "confirmation.lines.all(l, l.accepted_qty == 0) ? 'rejected' : 'partial'",
        "claim_amount": "rejected.filter(l, l.reject_reason == 'damaged').sum_by(l, decimal(l.rejected_qty) * "
                        "erp.shipment_lines.filter(s, s.order_no == l.order_no && s.line_no == l.line_no)"
                        ".map(s, s.unit_price)[0])",
    },
}
FACT_TYPES = {"found": {"type": "boolean"}, "status": SHIPMENT["properties"]["shipment_status"] | {"type": ["string", "null"]},
              "has_receipt": {"type": "boolean"}, "time_order_ok": {"type": "boolean"},
              "lines_match": {"type": "boolean"}, "any_rejected": {"type": "boolean"},
              "any_damaged": {"type": "boolean"}, "on_time": {"type": "boolean"}, "asn_ok": {"type": "boolean"}}

VALIDATION = {
    "hit_policy": "first",
    "inputs": [{"name": "found", "expr": "found"}, {"name": "status", "expr": "status"},
               {"name": "has_receipt", "expr": "has_receipt"}, {"name": "time_order_ok", "expr": "time_order_ok"},
               {"name": "lines_match", "expr": "lines_match"}],
    "outputs": {"decision": {"type": "string", "enum": ["recorded", "rejected"]},
                "reason": {"type": ["string", "null"], "enum": ["UNKNOWN_SHIPMENT", "NOT_SHIPPED",
                                                                "DUPLICATE_RECEIPT", "TIME_ORDER", "QTY_MISMATCH",
                                                                None]}},
    "rules": [
        {"when": ["false", "-", "-", "-", "-"], "then": {"decision": "rejected", "reason": "UNKNOWN_SHIPMENT"}},
        {"when": ["-", "in(['planned', 'picking', 'packed', 'loaded'])", "-", "-", "-"],
         "then": {"decision": "rejected", "reason": "NOT_SHIPPED"}},
        {"when": ["-", "in(['delivered', 'closed'])", "-", "-", "-"],
         "then": {"decision": "rejected", "reason": "DUPLICATE_RECEIPT"}},
        {"when": ["-", "-", "true", "-", "-"], "then": {"decision": "rejected", "reason": "DUPLICATE_RECEIPT"}},
        {"when": ["-", "-", "-", "false", "-"], "then": {"decision": "rejected", "reason": "TIME_ORDER"}},
        {"when": ["-", "-", "-", "-", "false"], "then": {"decision": "rejected", "reason": "QTY_MISMATCH"}},
        {"when": ["-", "-", "-", "-", "-"], "then": {"decision": "recorded", "reason": None}},
    ],
}
RECORDED_CODES = {
    "hit_policy": "collect",
    "inputs": ["any_rejected", "any_damaged", "on_time", "asn_ok"],
    "outputs": {"reason": {"type": "string", "enum": ["ITEMS_REJECTED", "CARRIER_CLAIM", "LATE_DELIVERY",
                                                      "ASN_MISSING", "NONE"]}},
    "rules": [
        {"when": ["true", "-", "-", "-"], "then": {"reason": "ITEMS_REJECTED"}},
        {"when": ["-", "true", "-", "-"], "then": {"reason": "CARRIER_CLAIM"}},
        {"when": ["-", "-", "false", "-"], "then": {"reason": "LATE_DELIVERY"}},
        {"when": ["-", "-", "-", "false"], "then": {"reason": "ASN_MISSING"}},
        {"when": ["-", "-", "-", "-"], "then": {"reason": "NONE"}},
    ],
}


def _validate(confirmation: dict) -> dict:
    facts_t = compile_transform(FACTS, ENV)
    facts = facts_t.run({"confirmation": confirmation, "erp": ERP[confirmation["shipment_no"]],
                         "as_of": "2026-12-11T08:00:00"})
    validation = compile_table(VALIDATION, FACT_TYPES)
    verdict = validation.decide(facts)["output"]
    if verdict["decision"] == "rejected":
        codes = [verdict["reason"]]
    else:
        collected = compile_table(RECORDED_CODES, FACT_TYPES).decide(facts)["output"]
        codes = [c["reason"] for c in collected if c["reason"] != "NONE"]
    return {"decision": verdict["decision"], "reason_codes": codes, "facts": facts}


# ── The exit test ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("confirmation", INPUTS["confirmations"], ids=lambda c: c["shipment_no"])
def test_receive_verify_validation_as_decision_tables(confirmation):
    expected = INPUTS["expected"][confirmation["shipment_no"]]
    got = _validate(confirmation)
    assert got["decision"] == expected["decision"]
    assert got["reason_codes"] == expected["reason_codes"]
    if expected["decision"] == "recorded":
        facts = got["facts"]
        assert facts["inspection_result"] == expected["inspection_result"]
        assert facts["on_time"] == expected["on_time"]
        claim = expected.get("carrier_claim")
        assert facts["claim_amount"] == (claim["claim_amount"] if claim else 0)


def test_validation_tables_check_clean():
    assert compile_table(VALIDATION, FACT_TYPES).check() == [] or all(
        p.get("severity") == "warning" for p in compile_table(VALIDATION, FACT_TYPES).check())
    assert [p for p in compile_table(RECORDED_CODES, FACT_TYPES).check() if p.get("severity") != "warning"] == []


def test_overlapping_unique_rules_are_reported():
    table = compile_table({
        "hit_policy": "unique",
        "inputs": ["qty"],
        "rules": [{"when": ["> 10"], "then": {"band": "large"}},
                  {"when": [">= 5"], "then": {"band": "medium"}},
                  {"when": ["< 5"], "then": {"band": "small"}}]}, {"qty": {"type": "integer"}})
    problems = table.check()
    overlap = [p for p in problems if p.get("rules") == [1, 2]]
    assert overlap and "both match" in overlap[0]["message"] and "'qty': 11" in overlap[0]["message"]
    with pytest.raises(DecisionError, match="rules 1, 2 all match"):
        table.decide({"qty": 20})
    assert table.decide({"qty": 7})["output"] == {"band": "medium"}


def test_gaps_unreachable_rules_and_out_of_domain_outputs_are_reported():
    env = {"status": {"type": "string", "enum": ["open", "shipped", "delivered"]}}
    table = compile_table({
        "hit_policy": "first", "inputs": ["status"],
        "outputs": {"next": {"type": "string", "enum": ["ship", "close"]}},
        "rules": [{"when": ["'open'"], "then": {"next": "ship"}},
                  {"when": ["in(['open'])"], "then": {"next": "ship"}},
                  {"when": ["'shipped'"], "then": {"next": "invoice"}}]}, env)
    problems = table.check()
    messages = " | ".join(p["message"] for p in problems)
    assert "no rule matches {'status': 'delivered'}" in messages
    assert "rule 2 is never reached" in messages
    assert "'invoice', which is not one of 'ship', 'close'" in messages
    with pytest.raises(DecisionError, match="never a value"):
        compile_table({"inputs": ["status"], "rules": [{"when": ["'shipped_late'"], "then": {"x": 1}}]}, env)


# ── The language ──────────────────────────────────────────────────────────


def test_type_errors_are_caught_before_running():
    env = {"status": {"type": "string", "enum": ["open", "shipped"]},
           "lines": {"type": "array", "items": _LINE}}
    for text, fragment in [
        ("status == 'shipped_late'", "never a value"),
        ("lines.all(l, l.colour == 'x')", "no field 'colour'"),
        ("lines + 1", "cannot add"),
        ("missing > 1", "unknown name 'missing'"),
        ("lines.map(l, l.accepted_qty) + 'x'", "cannot add"),
        ("size(1)", "size() needs"),
        ("'a' < 1", "cannot be ordered"),
        ("lines.all(lines, true)", "hides the input"),
        ("unknown_fn(1)", "unknown function"),
        ("__import__('os')", "unknown function"),
    ]:
        with pytest.raises(ExpressionError, match=fragment.replace("(", r"\(").replace(")", r"\)")):
            compile_expression(text, env)
    with pytest.raises(TypeCheckError, match="but string is expected"):
        compile_expression("1 + 2", {}, expect=ty.STRING)


def test_arithmetic_is_exact_and_dates_compare():
    assert plain(evaluate("decimal('0.1') + decimal('0.2') == decimal('0.3')", {})) is True
    assert evaluate("7 / 2", {}) == Decimal("3.5")
    assert evaluate("round(decimal('2.345'), 2, 'half_up')", {}) == Decimal("2.35")
    assert evaluate("round(decimal('2.345'), 2)", {}) == Decimal("2.34")
    assert evaluate("days_between('2026-12-01', '2026-12-11T10:00:00')", {}) == 10
    assert evaluate("business_days_between('2026-12-18', '2026-12-22')", {}) == 2
    assert evaluate("date('2026-12-10T14:20:00') <= date('2026-12-16')", {}) is True
    assert plain(evaluate("add_days(date('2026-12-30'), 3)", {})) == "2027-01-02"
    assert evaluate("map_values('damaged', {'damaged': 'DMG'})", {}) == "DMG"
    assert evaluate("coalesce(null, null, 3)", {}) == 3
    with pytest.raises(EvalError, match="required: no shipment"):
        evaluate("require(x, 'no shipment')", {"x": None})
    with pytest.raises(EvalError, match="division by zero"):
        evaluate("1 / 0", {})
    with pytest.raises(EvalError, match="time zone"):
        evaluate("datetime('2026-12-10T10:00:00Z') < datetime('2026-12-10T11:00:00')", {})


def test_run_input_text_integers_are_read_as_integers():
    prog = compile_expression("lines.map(l, l.line_no + 1)", {"lines": {"type": "array", "items": _LINE}})
    assert prog.evaluate({"lines": [{"order_no": "A", "line_no": "1", "accepted_qty": 1, "rejected_qty": 0}]}) == [2]


def test_limits():
    with pytest.raises(ExpressionError, match="nested too deeply"):
        parse("(" * 80 + "1" + ")" * 80)
    with pytest.raises(ExpressionError, match="longer than"):
        parse("1 + " * 2000 + "1")
    big = {"xs": list(range(600))}
    with pytest.raises(EvalError, match="steps"):
        evaluate("xs.all(a, xs.all(b, a + b >= 0))", big)
    with pytest.raises(EvalError, match="nested repetition"):
        evaluate("matches('aaaa', '(a+)+$')", {})


def test_cells():
    assert cell_expression("-") is None
    assert cell_expression("@null") == "_ == null"
    assert cell_expression(">= 3") == "_ >= (3)"
    assert cell_expression("in(['a', 'b'])") == "_ in ['a', 'b']"
    assert cell_expression("not_in(['a'])") == "!(_ in ['a'])"
    assert cell_expression("between(1, 9)") == "_ >= (1) && _ <= (9)"
    assert cell_expression("'x'") == "_ == ('x')"
    assert cell_expression("_ > 2 && _ < 5") == "_ > 2 && _ < 5"
    assert cell_expression(True) == "_ == true"


def test_transform_checks_its_output_record():
    out = {"type": "object", "required": ["total"], "properties": {"total": {"type": "integer"}}}
    with pytest.raises(TransformError, match="needs total"):
        compile_transform({"outputs": {"other": "1"}}, {}, output_schema={**out, "additionalProperties": True,
                                                                          "properties": {"total": {"type": "integer"},
                                                                                         "other": {"type": "integer"}},
                                                                          "required": ["total"]})
    with pytest.raises(TransformError, match="not in the output record"):
        compile_transform({"outputs": {"totl": "1"}}, {}, output_schema=out)
    with pytest.raises(TransformError, match="but int is expected"):
        compile_transform({"outputs": {"total": "'x'"}}, {}, output_schema=out)
    assert compile_transform({"let": {"a": "2"}, "outputs": {"total": "a * 3"}}, {},
                             output_schema=out).run({}) == {"total": 6}
