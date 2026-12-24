"""An activity step checks its arguments against the activity's input schema before calling it.

In the recording, ``underwriter_review`` was called with a ``referral_case`` of
the wrong shape and the tool service answered 422 with the first problem only.
The step now fails before the call, listing every mismatch.
"""

import asyncio

from app.services.workflow_engine import step_runners
from app.services.workflow_engine.models import StepType, WorkflowStep

PARAMS = {
    "type": "object",
    "properties": {
        "referral_case": {
            "type": "object",
            "properties": {
                "application": {"type": "object",
                                "properties": {"business_name": {"type": "string"},
                                               "requested_amount_gbp": {"type": "number"}},
                                "required": ["business_name", "requested_amount_gbp"]},
                "referral_reasons": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["application", "referral_reasons"],
        },
    },
    "required": ["referral_case"],
}


def _patch(monkeypatch, calls):
    async def params(_name):
        return PARAMS

    async def execute(name, arguments, version=None):
        calls.append(arguments)
        return {"status": "success", "data": {"ok": True}}

    monkeypatch.setattr(step_runners, "_tool_parameters", params)
    from app.services import tool_registry

    monkeypatch.setattr(tool_registry, "execute_tool", execute)


def _step(arguments):
    return WorkflowStep(id="review", type=StepType.TOOL, next_steps=[],
                        config={"tool_name": "underwriter_review", "arguments": arguments})


def test_mismatched_arguments_fail_before_the_call(monkeypatch):
    calls = []
    _patch(monkeypatch, calls)
    step = _step({"referral_case": {"application": {"business_name": "{{name}}"},
                                    "referral_reasons": "{{reasons}}"}})
    result = asyncio.run(step_runners.run_tool_step(step, {"name": "Northfield Fabrication",
                                                           "reasons": {"r": "watchlist"}}))
    assert result.status == "failed"
    assert calls == []
    assert "requested_amount_gbp" in result.error
    assert "referral_case/referral_reasons" in result.error


def test_matching_arguments_are_sent(monkeypatch):
    calls = []
    _patch(monkeypatch, calls)
    step = _step({"referral_case": {"application": {"business_name": "{{name}}",
                                                    "requested_amount_gbp": "{{amount}}"},
                                    "referral_reasons": ["policy referral"]}})
    result = asyncio.run(step_runners.run_tool_step(step, {"name": "N", "amount": 153000}))
    assert result.status == "completed", result.error
    assert calls and calls[0]["referral_case"]["application"]["requested_amount_gbp"] == 153000


# ── A required field that may be null, absent from an earlier step's output ──

# The run input of the failed "Receive and verify product by customer" run.
CONFIRMATIONS = {"confirmations": [
    {"shipment_no": "SH-700019", "delivered_at": "2026-12-21T19:43:01", "received_at": "2026-12-21T20:28:01",
     "acknowledged_by": "Rotterdam European distribution centre goods-in", "source": "receiving_site",
     "note": "Received in full; no damage found",
     "lines": [{"order_no": "RP-500018", "line_no": "1", "accepted_qty": 19, "rejected_qty": 0,
                "reject_reason": None},
               {"order_no": "RP-500018", "line_no": "2", "accepted_qty": 38, "rejected_qty": 0,
                "reject_reason": None}]},
    {"shipment_no": "SH-700093", "delivered_at": "2026-12-11T08:41:04", "received_at": "2026-12-11T09:26:04",
     "acknowledged_by": "Deccan Infra Projects Ltd - Bengaluru stores", "source": "customer_portal",
     "note": "Received in full; no damage found",
     "lines": [{"order_no": "SO-100253", "line_no": "1", "accepted_qty": 2, "rejected_qty": 0,
                "reject_reason": None}]}]}
PASSED = [{"confirmation_index": 0, "shipment_no": "SH-700019", "passed": True},
          {"confirmation_index": 1, "shipment_no": "SH-700093", "passed": True}]


def _derive_metrics(monkeypatch, reason_schema, results):
    calls = []
    _patch(monkeypatch, calls)
    line = {"type": "object", "required": ["order_no", "line_no", "accepted_qty", "rejected_qty", "reject_reason"],
            "properties": {"order_no": {"type": "string"}, "line_no": {"type": "string"},
                           "accepted_qty": {"type": "integer"}, "rejected_qty": {"type": "integer"},
                           "reject_reason": {"type": ["string", "null"]}}}
    params = {"type": "object", "required": ["delivery_confirmations_input", "validation_results"], "properties": {
        "delivery_confirmations_input": {"type": "object", "required": ["confirmations"], "properties": {
            "confirmations": {"type": "array", "items": {
                "type": "object", "required": ["shipment_no", "delivered_at", "lines"], "properties": {
                    "shipment_no": {"type": "string"}, "delivered_at": {"type": "string"},
                    "lines": {"type": "array", "items": line}}}}}},
        "validation_results": {"type": "object", "required": ["results"], "properties": {
            "results": {"type": "array", "items": {
                "type": "object", "required": ["confirmation_index", "shipment_no", "passed", "reject_reason_code"],
                "properties": {"confirmation_index": {"type": "integer"}, "shipment_no": {"type": "string"},
                               "passed": {"type": "boolean"}, "reject_reason_code": reason_schema}}}}}}}

    async def parameters(_name):
        return params

    monkeypatch.setattr(step_runners, "_tool_parameters", parameters)
    step = WorkflowStep(id="derive", type=StepType.TOOL, next_steps=[], config={
        "tool_name": "derive_inspection_and_delivery_metrics",
        "arguments": {"delivery_confirmations_input": "{{delivery_confirmations_input}}",
                      "validation_results": "{{step_validate_output}}"}})
    result = asyncio.run(step_runners.run_tool_step(step, {
        "delivery_confirmations_input": CONFIRMATIONS, "step_validate_output": {"results": results}}))
    return result, calls


def test_an_absent_reason_code_is_passed_as_null_where_null_is_allowed(monkeypatch):
    for schema in ({"type": ["string", "null"]}, {"anyOf": [{"type": "string"}, {"type": "null"}]},
                   {"type": ["string", "null"], "enum": ["TIME_ORDER", None]}):
        result, calls = _derive_metrics(monkeypatch, schema, PASSED)
        assert result.status == "completed", result.error
        assert calls[0]["validation_results"]["results"] == [{**r, "reject_reason_code": None} for r in PASSED]
        assert calls[0]["delivery_confirmations_input"] == CONFIRMATIONS, "the run input is sent as given"


def test_an_absent_field_that_may_not_be_null_still_fails(monkeypatch):
    for schema in ({"type": "string"}, {"type": ["string", "null"], "enum": ["TIME_ORDER"]}):
        result, calls = _derive_metrics(monkeypatch, schema, PASSED)
        assert result.status == "failed" and calls == []
        assert "'reject_reason_code' is a required property" in result.error


def test_a_rejected_record_without_its_reason_is_not_hidden(monkeypatch):
    rejected = [{**r, "passed": False} for r in PASSED]
    result, calls = _derive_metrics(monkeypatch, {"type": ["string", "null"]}, rejected)
    assert result.status == "failed" and calls == []


def test_a_missing_argument_is_not_filled_with_null():
    from app.services.workflow_engine.conform import fill_absent_nulls

    schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": ["string", "null"]}}}
    assert fill_absent_nulls({}, schema) == {}
