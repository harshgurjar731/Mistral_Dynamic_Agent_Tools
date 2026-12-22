"""Decision tables that decide each item of a list (for_each / as / into / carry)."""
import pytest

from app.expressions.decisions import DecisionError, compile_table
from app.step_makers import expression as maker

INPUTS = {"batch": {"type": "object", "properties": {"confirmations": {"type": "array", "items": {
    "type": "object", "properties": {"shipment_no": {"type": "string"},
                                     "status": {"type": ["string", "null"], "enum": ["departed", "delivered", None]},
                                     "rejected": {"type": "integer"}}}}}},
          "limits": {"type": "object", "properties": {"max_rejected": {"type": "integer"}}}}
OUTPUT = {"type": "object", "required": ["verdicts"], "properties": {"verdicts": {"type": "array", "items": {
    "type": "object", "properties": {"shipment_no": {"type": "string"},
                                     "decision": {"type": "string", "enum": ["recorded", "rejected"]},
                                     "reason": {"type": ["string", "null"]}}}}}}
TABLE = {"for_each": "batch.confirmations", "as": "c", "into": "verdicts",
         "carry": {"shipment_no": "c.shipment_no"}, "hit_policy": "first",
         "inputs": [{"name": "status", "expr": "c.status"},
                    {"name": "too_many", "expr": "c.rejected > limits.max_rejected"}],
         "rules": [{"when": ["@null", "-"], "then": {"decision": "rejected", "reason": "UNKNOWN_SHIPMENT"}},
                   {"when": ["'delivered'", "-"], "then": {"decision": "rejected", "reason": "DUPLICATE"}},
                   {"when": ["-", "true"], "then": {"decision": "rejected", "reason": "TOO_MANY"}},
                   {"when": ["-", "-"], "then": {"decision": "recorded", "reason": None}}]}
VALUES = {"batch": {"confirmations": [
    {"shipment_no": "SH-1", "status": "departed", "rejected": 0},
    {"shipment_no": "SH-2", "status": None, "rejected": 0},
    {"shipment_no": "SH-3", "status": "delivered", "rejected": 0},
    {"shipment_no": "SH-4", "status": "departed", "rejected": 9}]}, "limits": {"max_rejected": 3}}


def test_each_item_gets_one_decision_in_order():
    config = {"decision_table": TABLE, "input_schemas": INPUTS, "output_schema": OUTPUT, "output_record": "out"}
    got = maker.run(config, VALUES)
    assert got["out"]["verdicts"] == [
        {"shipment_no": "SH-1", "decision": "recorded", "reason": None},
        {"shipment_no": "SH-2", "decision": "rejected", "reason": "UNKNOWN_SHIPMENT"},
        {"shipment_no": "SH-3", "decision": "rejected", "reason": "DUPLICATE"},
        {"shipment_no": "SH-4", "decision": "rejected", "reason": "TOO_MANY"}]
    assert got["matched_rules"] == [[4], [1], [2], [3]]


def test_an_empty_list_gives_no_decisions():
    config = {"decision_table": TABLE, "input_schemas": INPUTS, "output_schema": OUTPUT}
    assert maker.run(config, {"batch": {"confirmations": []}, "limits": {"max_rejected": 3}})["verdicts"] == []


def test_the_checks_work_per_item():
    problems, reproduced = maker.check("decision", TABLE, INPUTS, OUTPUT, [
        {"input": VALUES, "provenance": "approved", "output": {"verdicts": maker.run(
            {"decision_table": TABLE, "input_schemas": INPUTS, "output_schema": OUTPUT}, VALUES)["verdicts"]}}])
    assert problems == [] and reproduced == 1
    bad = {**TABLE, "rules": [*TABLE["rules"][:-1], {"when": ["-", "-"], "then": {"decision": "maybe"}}]}
    problems, _ = maker.check("decision", bad, INPUTS, OUTPUT, [])
    assert any("'maybe'" in p for p in problems)
    gap = {**TABLE, "rules": TABLE["rules"][:-1]}
    problems, _ = maker.check("decision", gap, INPUTS, OUTPUT, [])
    assert any("no rule matches" in p for p in problems)


def test_form_errors():
    with pytest.raises(DecisionError, match="needs 'into'"):
        compile_table({**TABLE, "into": ""}, INPUTS)
    with pytest.raises(DecisionError, match="not a list"):
        compile_table({**TABLE, "for_each": "limits.max_rejected"}, INPUTS)
    with pytest.raises(DecisionError, match="hides the input"):
        compile_table({**TABLE, "as": "limits"}, INPUTS)
    with pytest.raises(DecisionError, match="one record per item"):
        compile_table({**TABLE, "hit_policy": "collect"}, INPUTS)
    with pytest.raises(DecisionError, match="carry shipment_no"):
        compile_table({**TABLE, "carry": {"shipment_no": "c.nope"}}, INPUTS)


def test_a_record_that_is_a_list_is_decided_per_item():
    assert maker.per_item_field(OUTPUT) == "verdicts"
    single = {"type": "object", "required": ["decision"], "properties": {
        "decision": {"type": "string"}, "issues": OUTPUT["properties"]["verdicts"]}}
    assert maker.per_item_field(single) is None
    assert maker._output_fields(OUTPUT, TABLE) == {k: v for k, v in OUTPUT["properties"]["verdicts"]["items"][
        "properties"].items() if k != "shipment_no"}
