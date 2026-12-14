"""The process stage an activity performs reaches the generator, the reference
implementation and the test planner, and is part of what identifies a build."""

from app.schemas import SynthesizeRequest
from app.synthesis.prompts import activity, oracle, testplan
from app.synthesis.spec import PROCESS_STAGE_CHARS, SynthesisSpec
from tests.samples import GST_SPEC

STAGE = ("[stage:feasibility] Delivery feasibility\n"
         "Decision: Can it ship on time?\n"
         "  - infeasible when any line is short by 20% or more\n"
         "Controls the code must enforce:\n"
         "- [control:credit_hold] (MANDATORY) Orders on credit hold are never confirmed.")


def _spec(**kw) -> SynthesisSpec:
    body = SynthesizeRequest(**{**GST_SPEC, "purpose": "activity", **kw}).model_dump()
    return SynthesisSpec.from_request(**body)


def test_the_stage_survives_the_request_and_is_bounded():
    assert _spec(process_stage=STAGE).process_stage == STAGE
    assert _spec().process_stage == ""
    assert len(_spec(process_stage="x" * (PROCESS_STAGE_CHARS + 50)).process_stage) == PROCESS_STAGE_CHARS


def test_every_prompt_that_decides_the_logic_shows_it():
    spec = _spec(process_stage=STAGE)
    assert "## Business-process stage this code performs" in activity.user_prompt(spec)
    assert "credit hold are never confirmed" in oracle.user(spec)
    assert "cover each decision outcome" in testplan.user(spec)


def test_without_a_stage_prompts_and_identity_are_unchanged():
    plain, staged = _spec(), _spec(process_stage=STAGE)
    assert "Business-process stage" not in activity.user_prompt(plain)
    assert "Process stage" not in oracle.user(plain) and "Process stage" not in testplan.user(plain)
    assert SynthesisSpec.from_dict(staged.to_dict()).process_stage == STAGE     # stored and reloaded
    assert plain.content_hash() != staged.content_hash()
    assert plain.content_hash() == _spec().content_hash()
