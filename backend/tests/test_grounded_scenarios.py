"""Scenarios built from real records: their expectations, when read from the bound
rows or computed from them, fail a run; a model's own literal guesses are advisory."""

import asyncio
from types import SimpleNamespace

import pytest

from app.layers.workflow import verify_layers as vl
from app.services.workflow_engine.models import StepResult
from app.verification import scenarios as stored
from tests.test_verify_layers import _ctx, _patch_engine, _run


def test_bound_and_computed_values_are_derived():
    assert stored.is_derived("$shipment.shipment_no") and stored.is_derived({"expr": "size(lines)"})
    assert stored.is_derived({"in": ["$a.x", {"expr": "b.y"}]})
    assert not stored.is_derived("recorded") and not stored.is_derived({"in": ["a", "$b.c"]})
    assert not stored.is_derived("$") and not stored.is_derived({})


def test_expectation_provenance():
    sc = stored.normalise({"id": "s", "source": "model", "run_input": {"from": "literal", "value": {}},
                           "expect": {"outputs": {"a.b": "$row.x", "a.c": "recorded"},
                                      "decisions": {"validate": {"decision": "$row.status"}},
                                      "text": [{"path": "n.body", "rubric": "names it", "required": True}]}})
    prov = {(e["kind"], e["what"]): e["provenance"] for e in stored.expectations(sc)}
    assert prov[("output", "a.b")] == "computed" and prov[("output", "a.c")] == "model"
    assert prov[("decision", "validate")] == "computed" and prov[("text", "n.body")] == "model"
    assert stored.trusted("computed") and not stored.trusted("model")
    sc["approved_by"] = "someone"
    assert stored.trusted(stored._provenance_of("recorded", stored.trust(sc)))


GROUNDED = {"name": "Typical application", "grounded": True, "connection": "LOANS", "source": "model",
            "preconditions": [{"entity": "applications", "bind": "app", "where": {"status": "open"}}],
            "run_input": {"from": "template", "template": {"application": {"id": "$app.id"}}},
            "input": {},
            "expect": [{"path": "step_policy_output.decision_record.decision", "equals": "approve"},
                       {"path": "step_policy_output.decision_record.id", "equals": "$app.id"}]}


def _grounded_run(monkeypatch, output, bind=None):
    calls = _patch_engine(monkeypatch, [_run("COMPLETED", [
        StepResult(step_id="policy", status="completed", output=output)], {"step_policy_output": output})])

    def fake_bind(scenario, *, copy_set, connection):
        assert connection == "LOANS" and copy_set is None
        if bind is not None:
            raise bind
        return {"app": {"id": 7, "status": "open"}}

    monkeypatch.setattr(stored, "bind", fake_bind)
    sc = {**GROUNDED, "expect": [dict(e) for e in GROUNDED["expect"]]}
    return sc, calls, asyncio.run(vl.run_scenario(_ctx(), "loan", sc))


def test_the_run_input_is_built_from_the_bound_rows(monkeypatch):
    sc, calls, outcome = _grounded_run(monkeypatch, {"decision_record": {"decision": "approve", "id": 7}})
    assert calls[0][0] == {"application": {"id": 7}}
    assert outcome["passed"] and outcome["bindings"] == {"app": {"id": 7, "status": "open"}}
    assert sc["input"] == {"application": {"id": 7}}


def test_a_model_guess_is_advisory_and_a_bound_value_fails(monkeypatch):
    _, _, outcome = _grounded_run(monkeypatch, {"decision_record": {"decision": "refer", "id": 8}})
    assert not outcome["passed"]
    # The bound id is wrong: a failure, never put to the expectation review.
    assert any("expected outcome not met" in p and "id" in p for p in outcome["problems"])
    assert all(m.get("trusted") for m in outcome["expectation_misses"])
    # The model's "approve" is only reported.
    assert len(outcome["advisory"]) == 1 and "approve" in outcome["advisory"][0]
    assert not any("approve" in p for p in outcome["problems"])


def test_a_model_guess_alone_does_not_fail_the_scenario(monkeypatch):
    _, _, outcome = _grounded_run(monkeypatch, {"decision_record": {"decision": "refer", "id": 7}})
    assert outcome["passed"] and outcome["advisory"]
    assert any("advisory" in w for w in outcome["warnings"])


def test_rows_that_cannot_be_found_are_the_test_datas_fault(monkeypatch):
    _, calls, outcome = _grounded_run(monkeypatch, {}, bind=stored.BindError("applications has 0 row(s)"))
    assert not calls, "the workflow is not run without its rows"
    assert outcome["inconclusive"] and outcome["data_problem"]
    assert not vl.design_problems(outcome), "nothing in the workflow is repaired for it"


def test_the_expectation_review_never_corrects_a_bound_value(monkeypatch):
    async def boom(*_a, **_k):
        raise AssertionError("not reviewed")

    monkeypatch.setattr("app.core.decision.decide", boom)
    outcome = {"passed": False, "problems": ["x"], "hard_problems": 0,
               "expectation_misses": [{"index": 1, "path": "p", "text": "x", "actual": 8, "trusted": True}]}
    assert asyncio.run(vl.review_expectations(_ctx(), "verify", 0, [GROUNDED], [outcome])) == 0


def test_rebuilds_are_told_only_the_values_read_from_the_rows():
    sc = {**GROUNDED, "_resolved_expect": [
        {"path": "step_policy_output.decision_record.decision", "equals": "approve", "trusted": False},
        {"path": "step_policy_output.decision_record.id", "equals": 7, "trusted": True}]}
    assert vl._expected_output(sc, "policy") == {"decision_record": {"id": 7}}


def test_designed_scenarios_are_checked_for_form():
    ok = vl.ScenarioDesignLayer._grounded({"name": "A", "preconditions": GROUNDED["preconditions"],
                                           "run_input": GROUNDED["run_input"], "expect": GROUNDED["expect"],
                                           "effects": [{"entity": "decisions", "action": "insert",
                                                        "values": {"application_id": "$app.id"}}]}, "LOANS", 0)
    assert "format_error" not in ok and ok["grounded"] and ok["preconditions"][0]["bind"] == "app"
    assert ok["effects"][0]["values"] == {"application_id": "$app.id"}
    none = vl.ScenarioDesignLayer._grounded({"name": "B", "run_input": GROUNDED["run_input"]}, "LOANS", 1)
    assert "real rows" in none["format_error"]
    bad = vl.ScenarioDesignLayer._grounded({"name": "C", "preconditions": [{"entity": "x"}],
                                            "run_input": GROUNDED["run_input"]}, "LOANS", 2)
    assert "needs 'entity' and 'bind'" in bad["format_error"]


def test_the_design_check_binds_each_scenario_on_the_live_system(monkeypatch):
    ctx = _ctx()
    ctx.metadata[vl.GROUNDING_KEY] = "LOANS"
    seen = []

    def fake_bind(scenario, *, copy_set, connection, masked_values=None):
        seen.append(copy_set)
        if scenario["name"] == "missing":
            raise stored.BindError("applications has 0 row(s) where {\"status\": \"open\"}")
        return {"app": {"id": 7}}

    monkeypatch.setattr(stored, "bind", fake_bind)
    good, missing = dict(GROUNDED), {**GROUNDED, "name": "missing"}
    problems = vl.ScenarioDesignLayer()._grounding_problems(ctx, [good, missing])
    assert seen == [None, None], "read-only, on the system itself"
    assert good["input"] == {"application": {"id": 7}}
    assert any("'missing'" in p and "0 row(s)" in p for p in problems)


def test_grounded_scenarios_are_stored_in_the_verification_format(monkeypatch):
    saved = []
    monkeypatch.setattr(stored, "list_for", lambda *a, **k: [])
    monkeypatch.setattr(stored, "save", lambda wf, raw, source=None: saved.append((raw, source)))
    sc = vl.ScenarioDesignLayer._grounded({"name": "Typical", **{k: GROUNDED[k] for k in
                                           ("preconditions", "run_input", "expect")}}, "LOANS", 0)
    vl._keep_scenarios(SimpleNamespace(name="loan"), [sc])
    raw, source = saved[0]
    assert source == "model" and raw["connection"] == "LOANS" and raw["preconditions"]
    assert raw["expect"]["outputs"]["step_policy_output.decision_record.id"] == "$app.id"
    # Stored, it normalises; the bound id counts as computed, the guess as model.
    prov = {e["what"]: e["provenance"] for e in stored.expectations(stored.normalise({**raw, "source": source}))}
    assert prov["step_policy_output.decision_record.id"] == "computed"
    assert prov["step_policy_output.decision_record.decision"] == "model"


def test_without_a_catalog_scenarios_are_designed_as_before(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "IR_COMPILER", False, raising=False)
    assert vl.grounding_connection(SimpleNamespace(steps=[])) is None
    assert vl.expectation_trusted({"name": "old"}, {"path": "p", "equals": "x"})


@pytest.mark.parametrize("value,derived", [("$app.id", True), ("approve", False)])
def test_trusted_needs_a_derived_value_or_a_person(value, derived):
    e = {"path": "p", "equals": value}
    assert vl.expectation_trusted({"grounded": True, "source": "model"}, e) is derived
    assert vl.expectation_trusted({"grounded": True, "source": "user"}, e)


# ── Masked personal data never becomes the run form's example ─────────────


def test_masked_paths_and_putting_the_example_back():
    value = {"shipment_no": "SH-1", "acknowledged_by": "J*** D***", "lines": [{"by": "h:3f2a"}, {"by": "ok"}]}
    paths = vl.masked_paths(value, {"J*** D***", "h:3f2a"})
    assert paths == [("acknowledged_by",), ("lines", 0, "by")]
    example = {"shipment_no": "SH-X", "acknowledged_by": "Goods-in", "lines": [{"by": "Ana"}]}
    ok, merged = vl.unmasked_example(value, example, paths)
    assert ok and merged == {"shipment_no": "SH-1", "acknowledged_by": "Goods-in",
                             "lines": [{"by": "Ana"}, {"by": "ok"}]}
    assert value["acknowledged_by"] == "J*** D***", "the scenario's own input is not changed"
    # The example has nothing at a masked place: the field keeps its example.
    assert vl.unmasked_example(value, {"shipment_no": "SH-X"}, paths) == (False, None)
    assert vl.unmasked_example("J*** D***", "Ana", [()]) == (True, "Ana")


def test_the_design_check_records_which_inputs_were_masked(monkeypatch):
    ctx = _ctx()
    ctx.metadata[vl.GROUNDING_KEY] = "LOANS"

    def fake_bind(scenario, *, copy_set, connection, masked_values=None):
        masked_values.add("a***@example.com")
        return {"app": {"id": 7, "email": "a***@example.com"}}

    monkeypatch.setattr(stored, "bind", fake_bind)
    sc = {**GROUNDED, "run_input": {"from": "template", "template": {
        "application": {"id": "$app.id", "email": "$app.email"}}}}
    vl.ScenarioDesignLayer()._grounding_problems(ctx, [sc])
    assert sc["input"] == {"application": {"id": 7, "email": "a***@example.com"}}
    assert sc["masked_inputs"] == {"application": [["email"]]}


def test_the_run_form_example_keeps_its_own_value_where_rows_were_masked(monkeypatch):
    from app.services.workflow_engine import engine
    from app.workflow_inputs import designer

    saved = []
    monkeypatch.setattr(engine, "save_workflow", lambda d: saved.append(d))
    monkeypatch.setattr(designer, "example_problem", lambda field, value: None)
    ctx = _ctx()
    ctx.workflow_spec.definition.input_schema = [
        {"name": "application", "type": "object", "required": True,
         "example": {"id": 1, "email": "applicant@example.com"}},
        {"name": "contact", "type": "string", "required": True, "example": None}]
    ctx.metadata[vl.SCENARIO_DB_KEY] = {"queries": [{"step": "fetch"}]}
    ctx.metadata[vl.SCENARIOS_KEY] = [{
        "name": "Typical", "grounded": True,
        "input": {"application": {"id": 7, "email": "a***@example.com"}, "contact": "J*** D***"},
        "masked_inputs": {"application": [["email"]], "contact": [[]]}}]
    asyncio.run(vl._align_example(ctx, "scenario_design"))
    fields = {f["name"]: f for f in ctx.workflow_spec.definition.input_schema}
    # The real id from the database; the masked email back to the example's own.
    assert fields["application"]["example"] == {"id": 7, "email": "applicant@example.com"}
    # A masked value with no example of its own: the field keeps its example.
    assert fields["contact"]["example"] is None
    assert saved
