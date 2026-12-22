"""When a version must pass a shadow period before it goes live (SHADOW_BEFORE_LIVE)."""

import pytest

from app.config import settings
from app.verification import promotion


@pytest.fixture
def shadow_on(monkeypatch):
    monkeypatch.setattr(settings, "SHADOW_BEFORE_LIVE", True, raising=False)
    return monkeypatch


def _setup(monkeypatch, *, writes: bool, live_version):
    monkeypatch.setattr(promotion, "_writes", lambda definition: writes)
    monkeypatch.setattr(promotion, "pinned",
                        lambda workflow: {"version": live_version} if live_version is not None else None)


def test_a_writing_version_that_replaces_a_live_one_needs_a_shadow_period(shadow_on):
    _setup(shadow_on, writes=True, live_version=1)
    assert promotion.shadow_required("wf", 2, object()) is True


def test_a_first_version_goes_live_without_a_shadow_period(shadow_on):
    # Nothing is live, so there are no live runs to shadow: requiring a shadow
    # period would keep the workflow from ever going live.
    _setup(shadow_on, writes=True, live_version=None)
    assert promotion.shadow_required("wf", 1, object()) is False


def test_a_version_without_effects_needs_no_shadow_period(shadow_on):
    _setup(shadow_on, writes=False, live_version=1)
    assert promotion.shadow_required("wf", 2, object()) is False


def test_the_live_version_itself_needs_no_shadow_period(shadow_on):
    _setup(shadow_on, writes=True, live_version=3)
    assert promotion.shadow_required("wf", 3, object()) is False


def test_off_never_requires_one(monkeypatch):
    monkeypatch.setattr(settings, "SHADOW_BEFORE_LIVE", False, raising=False)
    _setup(monkeypatch, writes=True, live_version=1)
    assert promotion.shadow_required("wf", 2, object()) is False


def test_the_recommended_switches_are_on_by_default():
    from app.config import Settings

    fields = Settings.model_fields
    for key in ("GATEWAY_ENABLED", "IR_COMPILER", "IR_LOWERING", "EXPRESSION_STEPS", "API_STEPS",
                "VERIFY_ON_COPIES", "SHADOW_BEFORE_LIVE", "PLAN_REVIEW_BLOCK_UNATTENDED",
                "BLOCK_ON_BREAKING_DRIFT"):
        assert fields[key].default is True, key
    assert fields["AUTO_PROMOTE"].default is False
    assert fields["MODEL_SERVER_WAIT_SECONDS"].default == 180.0
