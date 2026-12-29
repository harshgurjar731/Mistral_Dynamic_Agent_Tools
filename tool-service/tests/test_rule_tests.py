"""Rule tests (app/synthesis/rule_tests.py): every rule gets a test before the code,
held only where an independent program computes the same answer."""

import time

import pytest

from app.config import Settings, settings
from app.synthesis import rule_tests
from app.synthesis.layers.base import SynthesisContext
from app.synthesis.layers.build import BuildLoopLayer, report_of
from app.synthesis.profiles import get_profile
from app.synthesis.spec import SynthesisSpec
from app.synthesis.testplan import EXPECT_ERROR
from app.synthesis.verifiers import verify_candidate

LIMIT = {"id": "req:dti_limit", "type": "threshold", "text": "Decline when debt-to-income is above 43%.",
         "quote": "applications with a DTI over 43% must be declined"}
MISSING = {"id": "req:no_income", "type": "exception", "text": "Refuse an application with zero income.",
           "quote": "zero income is refused"}


def _spec(**kw) -> SynthesisSpec:
    base = dict(
        name="decide_loan", purpose="activity", description="Decide a loan from its debt-to-income ratio.",
        input_schema={"type": "object", "properties": {"dti": {"type": "number"}, "income": {"type": "number"}},
                      "required": ["dti", "income"]},
        output_schema={"type": "object", "properties": {"outcome": {"type": "string", "enum": ["approve", "decline"]}},
                       "required": ["outcome"]},
        # Neither example comes near the limit: they cannot tell "over" from "or more".
        examples=[{"input": {"dti": 20, "income": 100}, "output": {"outcome": "approve"}, "provenance": "approved"},
                  {"input": {"dti": 60, "income": 100}, "output": {"outcome": "decline"}, "provenance": "approved"}],
        requirements=[LIMIT])
    return SynthesisSpec.from_request(**{**base, **kw})


def _code(test: str) -> str:
    return f'''
def run(**kwargs) -> dict:
    """Decide; data holds the outcome."""
    dti, income = kwargs.get("dti"), kwargs.get("income")
    for value in (dti, income):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {{"status": "error", "error_type": "validation_error", "message": "a number is required"}}
    if income == 0:
        return {{"status": "error", "error_type": "validation_error", "message": "income is zero"}}
    return {{"status": "success", "data": {{"outcome": "decline" if {test} else "approve"}}, "source": "computed"}}
'''


RIGHT, OFF_BY_ONE = _code("dti > 43"), _code("dti >= 43")


def _test(dti, outcome=None, rule="req:dti_limit", income=100):
    return {"requirement": rule, "input": {"dti": dti, "income": income},
            "expect": {"outcome": outcome} if outcome else None, "rejects": outcome is None, "why": f"dti is {dti}"}


BOTH_SIDES = {"tests": [_test(42.9, "approve"), _test(43, "approve"), _test(43.1, "decline")], "untestable": []}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "RULE_TESTS", True)
    monkeypatch.setattr(settings, "VERIFY_REVIEW", False)


def _plan(spec):
    profile = get_profile(spec.purpose)
    ctx = SynthesisContext(spec=spec, profile=profile, session_factory=None)
    ctx.plan = profile.build_test_plan(spec, [])
    ctx.deadline = time.monotonic() + 600
    return rule_tests.RuleTestLayer().process(ctx, lambda c: c)


def _row(ctx, ident="req:dti_limit"):
    return next(r for r in rule_tests.coverage(ctx) if r["id"] == ident)


def test_the_examples_alone_miss_an_off_by_one_the_rule_test_catches(fake_llm):
    fake_llm(codes=[RIGHT], json_answers={"testplan": BOTH_SIDES})
    spec, profile = _spec(), get_profile("activity")
    assert verify_candidate(spec, profile, profile.build_test_plan(spec, []), OFF_BY_ONE).ok

    ctx = _plan(spec)
    verdict = verify_candidate(spec, profile, ctx.plan, OFF_BY_ONE)
    assert not verdict.ok and verdict.stage == "rule"
    assert "req:dti_limit" in verdict.diagnostic and "above 43%" in verdict.diagnostic
    assert verify_candidate(spec, profile, ctx.plan, RIGHT).ok


def test_the_build_repairs_a_broken_rule_and_reports_it_proven(fake_llm):
    fake = fake_llm(codes=[RIGHT, OFF_BY_ONE, RIGHT], json_answers={"testplan": BOTH_SIDES})
    ctx = BuildLoopLayer().process(_plan(_spec()), lambda c: c)
    assert ctx.verdict.ok and fake.roles().count("arbiter") == 1
    assert [a.stage for a in ctx.candidate.attempts] == ["rule", "verified"]
    assert _row(ctx)["status"] == "proven" and report_of(ctx)["rules"][0]["tests"] == 3


def test_a_value_the_reference_does_not_compute_never_judges_the_code(fake_llm):
    """The author misreads the limit every time: the case is dropped, the rule is reported."""
    wrong = {"tests": [_test(42, "approve"), _test(43, "decline")]}
    fake = fake_llm(codes=[RIGHT], json_answers={"testplan": wrong})
    ctx = _plan(_spec())
    assert [c.kwargs["dti"] for c in ctx.plan.cases if c.origin == "rule"] == [42]
    row = _row(ctx)
    assert row["status"] == "unproven" and "two independent readings" in row["reason"]
    asked = [m for r, m in fake.calls if r == "testplan"]
    assert len(asked) == 2 and "program computed" in asked[1][1]["content"], "asked once more, shown the difference"


def test_an_input_the_rule_refuses_must_be_refused(fake_llm):
    answer = {"tests": BOTH_SIDES["tests"] + [_test(10, rule="req:no_income", income=0)]}
    fake_llm(codes=[RIGHT], json_answers={"testplan": answer})
    ctx = _plan(_spec(requirements=[LIMIT, MISSING]))
    [case] = [c for c in ctx.plan.cases if c.requirement == "req:no_income"]
    assert case.expect == EXPECT_ERROR
    lenient = RIGHT.replace("if income == 0:", "if income is None:")
    verdict = verify_candidate(ctx.spec, ctx.profile, ctx.plan, lenient)
    assert not verdict.ok and verdict.stage == "negative"


def test_an_untestable_rule_is_named_with_its_reason(fake_llm):
    fake_llm(codes=[RIGHT], json_answers={"testplan": {
        "tests": BOTH_SIDES["tests"],
        "untestable": [{"requirement": "req:no_income", "reason": "Not this step's job."}]}})
    ctx = _plan(_spec(requirements=[LIMIT, MISSING]))
    assert _row(ctx, "req:no_income") == {"id": "req:no_income", "type": "exception", "text": MISSING["text"],
                                          "tests": 0, "status": "unproven", "reason": "Not this step's job."}


def test_no_model_leaves_the_build_going_and_says_so(fake_llm):
    fake_llm(codes=[RIGHT], json_answers={"testplan": RuntimeError("down")})
    ctx = _plan(_spec())
    assert not [c for c in ctx.plan.cases if c.origin == "rule"]
    assert _row(ctx)["status"] == "unproven" and "could not be written" in _row(ctx)["reason"]


def test_a_step_on_a_live_system_is_not_judged_by_a_reference(fake_llm):
    fake = fake_llm()
    ctx = _plan(_spec(contract="v3", ports=[{"ref": "ERP.query", "effect": "read", "port": "db"}]))
    assert fake.calls == [] and "live system" in _row(ctx)["reason"]


def test_writing_tests_does_not_use_up_the_time_for_the_code(fake_llm, monkeypatch):
    fake_llm(codes=[RIGHT], json_answers={"testplan": BOTH_SIDES})
    slow = rule_tests._ask
    monkeypatch.setattr(rule_tests, "_ask", lambda *a, **k: time.sleep(0.3) or slow(*a, **k))
    before = time.monotonic()
    ctx = _plan(_spec())
    assert ctx.seconds_left() > 600 - (time.monotonic() - before) + 0.25


def test_business_rules_are_tested_too_but_background_facts_are_not():
    spec = _spec(industry_knowledge=[
        {"ref": "industry:7", "title": "High ratio", "body": "Refer above 50%", "category": "business_rule"},
        {"ref": "industry:8", "title": "Ratio", "body": "Debt over income", "category": "formula"}])
    assert [r["id"] for r in rule_tests.rules_of(spec)] == ["req:dti_limit", "industry:7"]


def test_a_code_the_rule_states_may_be_in_the_code():
    """V1b refuses test data written into the module; a grade the rule names is not test data."""
    code = '''
def run(inputs, ports) -> dict:
    """Grade."""
    score = inputs.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return {"status": "error", "error_type": "validation_error", "message": "score is required"}
    return {"status": "success", "data": {"grade": "GRADE-1" if score > 700 else "OTHER"}}
'''
    kw = dict(name="grade_score", description="Grade a credit score by the rule.", purpose="activity", contract="v3",
              input_schema={"type": "object", "properties": {"score": {"type": "number"}}, "required": ["score"]},
              output_schema={"type": "object", "properties": {"grade": {"type": "string"}}, "required": ["grade"]},
              examples=[{"input": {"score": 800}, "output": {"grade": "GRADE-1"}, "provenance": "approved"}])
    from app.synthesis.verifiers import verify_static

    unstated = SynthesisSpec.from_request(**kw)
    assert verify_static(code, spec=unstated).stage == "data_literal"
    stated = SynthesisSpec.from_request(**kw, requirements=[
        {"id": "req:grade", "type": "rule", "text": "A score above 700 is GRADE-1."}])
    assert verify_static(code, spec=stated).ok


def test_the_workflow_context_reaches_the_writer_and_not_the_identity():
    from app.schemas import SynthesizeRequest

    text = "Before: 'Read the application' sends the ratio."
    spec = _spec(workflow_context=text)
    assert text in get_profile("activity").user_prompt(spec)
    assert spec.content_hash() == _spec().content_hash()
    body = SynthesizeRequest(name="x_y_z", description="d", workflow_context=text)
    assert body.model_dump()["workflow_context"] == text


def test_a_clarified_rule_reaches_every_author():
    from app.synthesis.prompts import oracle, rule_tests as prompt

    spec = _spec(requirements=[{**LIMIT, "clarification": "exactly 43% is approved"}])
    assert "exactly 43% is approved" in get_profile("activity").user_prompt(spec)
    assert "exactly 43% is approved" in oracle.user(spec)
    assert "exactly 43% is approved" in prompt.user(spec, rule_tests.rules_of(spec))


def test_on_by_default():
    assert Settings.model_fields["RULE_TESTS"].default is True


def test_the_whole_build_with_a_writer_that_runs_its_own_code(fake_llm, clean_db, monkeypatch):
    """The default path end to end: rule tests, a session that finds its own off-by-one in
    the isolated runner, registration — and the proof kept with the version."""
    import json
    from types import SimpleNamespace

    from app.database import SessionLocal
    from app.synthesis import agent_loop
    from app.synthesis.pipeline import run_synthesis

    monkeypatch.setattr(settings, "SYNTHESIS_AGENT_LOOP", True)
    fake = fake_llm(codes=[RIGHT], json_answers={"testplan": BOTH_SIDES})

    def v3(code):
        return code.replace("def run(**kwargs) -> dict:", "def run(inputs, ports) -> dict:").replace("kwargs.", "inputs.")

    def verify(code):
        return SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="c", function=SimpleNamespace(
            name="verify", arguments=json.dumps({"code": code})))])

    turns = [verify(v3(OFF_BY_ONE)), verify(v3(RIGHT)),
             SimpleNamespace(content=f"```python\n{v3(RIGHT)}\n```", tool_calls=None)]
    told = []

    def ask(role, messages):
        told.append(messages[-1]["content"])
        return turns[len(told) - 1], "writer"

    monkeypatch.setattr(agent_loop, "_ask", ask)
    spec = _spec(contract="v3")
    result = run_synthesis(spec, SessionLocal)
    assert result["status"] == "approved", result["message"]
    assert "breaks rule [req:dti_limit]" in told[1], "it was shown which rule its draft broke"
    assert json.loads(told[2])["ok"] is True
    assert fake.roles().count("arbiter") == 1 and "repair" not in fake.roles()
    assert result["report"]["rules"][0]["status"] == "proven"

    again = run_synthesis(_spec(contract="v3"), SessionLocal)
    assert again["reused"] and again["report"]["rules"][0]["status"] == "proven"
