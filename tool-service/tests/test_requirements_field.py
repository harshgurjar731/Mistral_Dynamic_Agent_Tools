"""The user's requirements reach the generator, the reference implementation
and the test planner (docs/RUN_READY_WORKFLOW_PLAN.md §5)."""

from app.schemas import SynthesizeRequest
from app.synthesis.prompts import common, oracle, testplan
from app.synthesis.spec import SynthesisSpec

REQS = [{"id": "req:dti_limit", "type": "threshold", "text": "Decline when DTI is above 43%.",
         "quote": "Applications with a DTI over 43% must be declined", "unknown": "dropped"}]


def _spec(**kw) -> SynthesisSpec:
    return SynthesisSpec.from_request(
        name="assess_affordability", description="Assess affordability.", purpose="activity",
        input_schema={"type": "object", "properties": {"dti": {"type": "number"}}, "required": ["dti"]},
        **kw)


def test_requirements_are_kept_bounded_and_survive_storage():
    spec = _spec(requirements=REQS + [{"text": ""}, "junk"] + [{"text": f"r{i}"} for i in range(40)])
    assert spec.requirements[0] == {k: v for k, v in REQS[0].items() if k != "unknown"}
    assert len(spec.requirements) == 30
    assert SynthesisSpec.from_dict(spec.to_dict()).requirements == spec.requirements


def test_request_schema_accepts_requirements():
    body = SynthesizeRequest(name="x", description="d", requirements=REQS)
    assert SynthesisSpec.from_request(**body.model_dump()).requirements[0]["id"] == "req:dti_limit"


def test_identity_changes_only_when_requirements_are_given():
    plain, again = _spec(), _spec(requirements=[])
    assert plain.content_hash() == again.content_hash()
    assert _spec(requirements=REQS).content_hash() != plain.content_hash()


def test_every_prompt_that_decides_behaviour_sees_them():
    spec = _spec(requirements=REQS)
    block = common.spec_block(spec)
    assert "## The user's requirements this code carries out" in block
    assert '[req:dti_limit] (threshold) Decline when DTI is above 43%.' in block
    assert 'the user wrote: "Applications with a DTI over 43% must be declined"' in block
    assert "Decline when DTI is above 43%." in oracle.user(spec)
    assert "either side of each threshold" in testplan.user(spec)

    plain = _spec()
    assert "requirements" not in common.spec_block(plain)
    assert "requirements" not in oracle.user(plain) and "requirements" not in testplan.user(plain)
