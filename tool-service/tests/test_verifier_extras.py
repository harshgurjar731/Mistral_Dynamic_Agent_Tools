"""V2b types, V7 property cases, V8 second-process rerun, V9 second-model review."""

from __future__ import annotations

import shutil

import pytest

from app.synthesis import verifiers
from app.synthesis.sandbox import SandboxRun
from app.synthesis.spec import SynthesisSpec
from app.synthesis.testplan import EXPECT_ENVELOPE, EXPECT_SUCCESS, TestCase, TestPlan, property_cases, validate_input

SCHEMA_PROPS = {"order_no": {"type": "string", "minLength": 3, "maxLength": 10},
                "qty": {"type": "integer", "minimum": 1, "maximum": 50},
                "status": {"type": "string", "enum": ["open", "closed"]},
                "lines": {"type": "array", "maxItems": 2, "items": {"type": "object", "properties": {
                    "sku": {"type": "string"}}, "required": ["sku"]}}}


def test_property_cases_are_valid_distinct_and_held_to_an_envelope():
    cases = property_cases(SCHEMA_PROPS, ["order_no", "qty"], 6)
    assert 1 <= len(cases) <= 6
    schema = {"type": "object", "properties": SCHEMA_PROPS, "required": ["order_no", "qty"]}
    for case in cases:
        assert validate_input(schema, case.kwargs) is None
        assert case.expect == EXPECT_ENVELOPE and case.origin == "property"
    assert len({str(c.kwargs) for c in cases}) == len(cases)
    # Deterministic: the same seed, the same cases.
    assert [c.kwargs for c in property_cases(SCHEMA_PROPS, ["order_no", "qty"], 6)] == [c.kwargs for c in cases]


def test_a_second_process_answering_differently_is_reported():
    plan = TestPlan()
    plan.add(TestCase("a", "example", {"x": 1}, EXPECT_SUCCESS))
    plan.add(TestCase("b", "example", {"x": 2}, EXPECT_SUCCESS))
    first = SandboxRun(results=[{"id": "a", "result": {"status": "success", "data": {"ids": [1, 2]}}},
                                {"id": "b", "result": {"status": "success", "data": {"v": 2}}}])
    second = SandboxRun(results=[{"id": "a", "result": {"status": "success", "data": {"ids": [2, 1]}}},
                                 {"id": "b", "result": {"status": "success", "data": {"v": 2}}}])
    out = verifiers.rerun_problems(first, second, plan)
    assert len(out) == 1 and out[0].startswith("case 'a'")
    assert verifiers.rerun_problems(first, first, plan) == []


def test_set_order_dependence_is_caught_by_the_hash_seed_rerun():
    from app.synthesis.sandbox import SandboxOptions, run_in_sandbox

    code = ("def run(**kwargs):\n"
            "    names = {'alpha', 'beta', 'gamma', 'delta', 'epsilon', 'zeta'}\n"
            "    return {'status': 'success', 'data': {'first': list(names)[0]}}\n")
    plan = TestPlan()
    plan.add(TestCase("a", "example", {}, EXPECT_SUCCESS))
    cases = [{"id": "a", "kwargs": {}, "repeat": False}]
    answers = {str(run_in_sandbox(code, cases, SandboxOptions(hash_seed=seed)).by_id["a"]["result"])
               for seed in ("0", "4242", "7", "99")}
    assert len(answers) > 1, "string hashing varies with PYTHONHASHSEED"


def test_a_review_reports_only_the_defects_it_knows():
    spec = SynthesisSpec(name="fetch", description="Fetch an order")

    def complete(role, messages):
        assert role == "review" and "CODE:" in messages[1]["content"]
        return {"defects": [{"kind": "invented_data", "line": 4, "detail": "a table of orders"},
                            {"kind": "style", "detail": "long lines"}]}, "m"

    assert verifiers.review_problems(spec, "code", complete=complete) == ["invented_data (line 4): a table of orders"]

    def broken(role, messages):
        raise RuntimeError("server down")

    assert verifiers.review_problems(spec, "code", complete=broken) == []


@pytest.mark.skipif(not (shutil.which("pyright") or shutil.which("mypy")), reason="no type checker installed")
def test_a_type_defect_is_found():
    code = "def run(**kwargs):\n    x = 3\n    return x.upper()\n"
    assert verifiers.type_problems(code)


def test_without_a_checker_types_are_not_checked(monkeypatch):
    monkeypatch.setattr(verifiers, "_type_checker", lambda: None)
    assert verifiers.type_problems("def run(**kwargs):\n    return 1\n") == []
