"""Generated code keeps what it is given (the o2c workflow, 2026-12-24).

Building and running one real workflow showed four ways code that passed its
tests was still wrong, or good code was refused:

* the second reader saw the first 16,000 characters of the code and refused it
  for not doing what the rest of it did;
* the example runs' stand-in text was handled as a special value in the code;
* a step passed on only the first part of a file's text;
* the prompt never said that rows, columns and text must be kept.
"""

import json

from app.synthesis import verifiers
from app.synthesis.profiles.activity import ActivityProfile
from app.synthesis.prompts import activity as activity_prompts
from app.synthesis.spec import SynthesisSpec
from app.synthesis.testplan import TestPlan

TEXT = "party_name,country\nACME TRADING LLC,AE\nJohn Doe,IN"
INGEST = dict(
    name="ingest_file",
    description="Read a file record and return its name and its text for the next step.",
    purpose="activity",
    input_schema={"type": "object", "required": ["file_name", "content"], "properties": {
        "file_name": {"type": "string", "description": "Name of the file"},
        "content": {"type": "string", "description": "The file's text"}}},
    output_schema={"type": "object", "required": ["file_name", "text"], "properties": {
        "file_name": {"type": "string"}, "text": {"type": "string"}}},
    examples=[{"input": {"file_name": "list.csv", "content": TEXT},
               "output": {"file_name": "list.csv", "text": TEXT}},
              {"input": {"file_name": "b.csv", "content": "a,b"}, "output": {"file_name": "b.csv", "text": "a,b"}}],
)
CODE = '''
def run(**kwargs) -> dict:
    """Return the file's name and text."""
    name = kwargs.get("file_name")
    content = kwargs.get("content")
    if not isinstance(name, str) or not isinstance(content, str):
        return {{"status": "error", "error_type": "validation_error",
                "message": "file_name and content must be text", "detail": ""}}
    return {{"status": "success", "data": {{"file_name": name, "text": {text}}}, "source": "computed"}}
'''


def ingest(**overrides) -> SynthesisSpec:
    return SynthesisSpec.from_request(**{**INGEST, **overrides})


def verify(spec, code, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "VERIFY_REVIEW", False)
    profile = ActivityProfile()
    return verifiers.verify_candidate(spec, profile, profile.build_test_plan(spec, []), code)


# ── The second reader ──────────────────────────────────────────────────────


def _asked(spec, code):
    seen = {}

    def complete(role, messages):
        seen["user"] = messages[1]["content"]
        return {"defects": []}, "m"

    assert verifiers.review_problems(spec, code, complete=complete) == []
    return seen["user"]


def test_the_reviewer_reads_the_whole_code():
    code = "\n".join(f"LINE_{i} = {i}" for i in range(4000)) + "\nTHE_LAST_LINE = 1\n"
    assert len(code) > 60000
    assert "THE_LAST_LINE = 1" in _asked(ingest(), code)


def test_the_reviewer_reads_the_whole_specification():
    many = {f"field_{i}": {"type": "string", "description": "x" * 40} for i in range(200)}
    spec = ingest(input_schema={"type": "object", "properties": {**INGEST["input_schema"]["properties"], **many},
                                "required": ["file_name", "content"]},
                  requirements=[{"id": "req:1", "type": "rule", "text": "Shipping point is CH01"}],
                  process_stage="Stage rule: orders above 10 lakh need approval")
    asked = _asked(spec, "code")
    assert "field_199" in asked
    # A constant the user stated is not invented data: the reviewer has to see it.
    assert "Shipping point is CH01" in asked and "orders above 10 lakh" in asked


# ── The examples' stand-in text ────────────────────────────────────────────


def test_code_may_not_handle_the_stand_in_text():
    code = 'MARKER = "(text written by an earlier step)"\n' + CODE.format(
        text='"" if content.strip() == MARKER else content')
    verdict = verifiers.verify_static(code, spec=ingest(), plan=TestPlan())
    assert not verdict.ok and verdict.stage == "static"
    assert "stand-in" in verdict.diagnostic


# ── Long text ──────────────────────────────────────────────────────────────


def test_text_that_is_cut_short_fails(monkeypatch):
    verdict = verify(ingest(), CODE.format(text="content[:1500]"), monkeypatch)
    assert not verdict.ok and verdict.stage == "truncated"
    assert "content" in verdict.diagnostic and "shorten" in verdict.diagnostic
    # The failure names the field without printing thousands of characters.
    assert len(verdict.diagnostic) < 6000


def test_text_kept_whole_passes(monkeypatch):
    assert verify(ingest(), CODE.format(text="content"), monkeypatch).ok


def test_text_the_specification_shortens_is_not_tested():
    profile = ActivityProfile()
    spec = ingest(description="Read a file record and return the first 200 characters of its text as a preview.")
    assert not [c for c in profile.build_test_plan(spec, []).cases if c.must_keep]
    limited = json.loads(json.dumps(INGEST["output_schema"]))
    limited["properties"]["text"]["maxLength"] = 200
    assert not [c for c in profile.build_test_plan(ingest(output_schema=limited), []).cases if c.must_keep]


def test_a_step_that_does_not_pass_text_on_gets_no_long_text_case():
    spec = ingest(output_schema={"type": "object", "required": ["rows"], "properties": {"rows": {"type": "integer"}}},
                  examples=[{"input": {"file_name": "a.csv", "content": TEXT}, "output": {"rows": 2}},
                            {"input": {"file_name": "b.csv", "content": "a,b"}, "output": {"rows": 0}}])
    assert not [c for c in ActivityProfile().build_test_plan(spec, []).cases if c.must_keep]


def test_a_plan_survives_being_stored():
    plan = ActivityProfile().build_test_plan(ingest(), [])
    again = TestPlan.from_dict(json.loads(json.dumps(plan.to_dict())))
    assert [c.must_keep for c in again.cases] == [c.must_keep for c in plan.cases]


# ── What the generator is told ─────────────────────────────────────────────


def test_the_generator_is_told_to_keep_every_row_column_and_character():
    for contract in ("v2", "v3"):
        spec = ingest(contract=contract)
        prompt = activity_prompts.system_prompt(spec, ActivityProfile().build_test_plan(spec, []))
        assert "KEEP WHAT YOU ARE GIVEN" in prompt
        for rule in ("Never shorten", "every row", "column", "stand-in", "heading"):
            assert rule in prompt, rule
