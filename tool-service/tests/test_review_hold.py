"""Code that passes every test is not thrown away because the second-model
reading (V9) objects: it is kept and held for a person, with the findings.

Three Receive-and-verify activities failed "after 4 attempt(s) (last stage:
review)" although each attempt passed all its tests."""

import time

from app import llm
from app.synthesis.layers import build as build_layer
from app.synthesis.layers.base import SynthesisContext
from app.synthesis.layers.build import BuildLoopLayer
from app.synthesis.layers.finalize import ReviewGateLayer
from app.synthesis.profiles import get_profile
from app.synthesis.spec import Verdict

from tests.samples import GOOD_GST, gst_spec


def _ctx():
    spec = gst_spec()
    profile = get_profile(spec.purpose)
    ctx = SynthesisContext(spec=spec, profile=profile, session_factory=None)
    ctx.plan = profile.build_test_plan(spec, [])
    ctx.deadline = time.monotonic() + 600
    return ctx


def test_review_only_failures_end_held_for_a_person(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ORACLE_ARBITRATION", False)
    monkeypatch.setattr(settings, "TOOL_SYNTHESIS_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(settings, "AUTO_APPROVE_DYNAMIC_TOOLS", True)
    monkeypatch.setattr(llm, "complete", lambda role, messages: (GOOD_GST, "test-model"))
    monkeypatch.setattr(build_layer, "verify_candidate",
                        lambda spec, profile, plan, code: Verdict(
                            False, "review", "A second reading found defects the tests miss:\n- silent_default: x",
                            fault="code", repaired_code=code))
    ctx = _ctx()
    out = BuildLoopLayer().process(ctx, lambda c: c)
    assert out.result is None, out.result
    assert out.verdict.ok and out.candidate.code.strip() == GOOD_GST.strip()
    assert "silent_default" in out.warnings[-1]
    out = ReviewGateLayer().process(out, lambda c: c)
    assert out.review.auto_approve is False and "silent_default" in out.review.reason


def test_a_real_test_failure_still_fails_the_build(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ORACLE_ARBITRATION", False)
    monkeypatch.setattr(settings, "TOOL_SYNTHESIS_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(llm, "complete", lambda role, messages: (GOOD_GST, "test-model"))
    monkeypatch.setattr(build_layer, "verify_candidate",
                        lambda spec, profile, plan, code: Verdict(False, "example_mismatch", "wrong total",
                                                                  fault="code", repaired_code=code))
    out = BuildLoopLayer().process(_ctx(), lambda c: c)
    assert out.result and out.result["status"] == "failed"
