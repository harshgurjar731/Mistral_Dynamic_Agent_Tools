"""5.7 — the advisory live run of a verified HTTP tool (SYNTHESIS_LIVE_SANDBOX).

Docker is faked: these tests check what would be run and how the outcome is
recorded, never start a container."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from app.config import settings
from app.synthesis import live_sandbox
from app.synthesis.layers.base import SynthesisContext
from app.synthesis.profiles import get_profile
from app.synthesis.sandbox import MARKER, SandboxRun
from app.synthesis.spec import Verdict
from tests.samples import GOOD_GST, gst_spec

HTTP_CODE = '''
import json
import requests
from bs4 import BeautifulSoup
from dateutil import parser as dp

def run(**kwargs):
    return {"status": "success", "data": {}}
'''


def _ctx(kind="http"):
    spec = gst_spec()
    spec.kind = kind
    profile = get_profile(spec.purpose)
    ctx = SynthesisContext(spec=spec, profile=profile, session_factory=None)
    ctx.plan = profile.build_test_plan(spec, [])
    ctx.verdict = Verdict(True, "verified", "")
    ctx.candidate.code = GOOD_GST
    return ctx


def test_third_party_imports_and_pip_names():
    assert live_sandbox.third_party_imports(HTTP_CODE) == ["bs4", "dateutil", "requests"]
    assert live_sandbox.packages_for(HTTP_CODE) == ["beautifulsoup4", "python-dateutil", "requests"]
    assert live_sandbox.third_party_imports("from . import x\nimport os") == []


def test_cases_are_examples_then_planned_successes():
    ctx = _ctx()
    cases = live_sandbox.live_cases(ctx)
    assert cases[0] == {"id": "example_1", "kwargs": {"subtotal": 100}, "repeat": False}
    assert len(cases) <= live_sandbox.MAX_CASES
    assert len({json.dumps(c["kwargs"], sort_keys=True) for c in cases}) == len(cases)


def test_docker_command_installs_imports_and_uses_the_runner(monkeypatch):
    seen = {}

    def fake_run(command, input, capture_output, timeout):
        seen["command"] = command
        seen["payload"] = json.loads(input)
        out = MARKER + json.dumps({"phase": "done", "results": [
            {"id": "example_1", "raised": False, "result": {"status": "success", "data": {}}}]})
        return subprocess.CompletedProcess(command, 0, out.encode(), b"")

    monkeypatch.setattr(live_sandbox, "docker_available", lambda: "docker")
    monkeypatch.setattr(live_sandbox.subprocess, "run", fake_run)
    run = live_sandbox.run_in_docker(HTTP_CODE, [{"id": "example_1", "kwargs": {}, "repeat": False}],
                                     image="python:3.12-slim", timeout=60)
    assert run.results and run.results[0]["id"] == "example_1"
    command = seen["command"]
    assert command[:4] == ["docker", "run", "--rm", "-i"] and "python:3.12-slim" in command
    assert "pip install" in command[-1] and "beautifulsoup4" in command[-1]
    assert seen["payload"]["block_network"] is False and seen["payload"]["secrets"] is None


def test_layer_is_off_by_default_and_skips_pure_tools(monkeypatch):
    called = []
    monkeypatch.setattr(live_sandbox, "run_in_docker", lambda *a, **k: called.append(1))
    layer = live_sandbox.LiveSandboxLayer()
    monkeypatch.setattr(settings, "SYNTHESIS_LIVE_SANDBOX", "", raising=False)
    layer.process(_ctx(), lambda c: c)
    monkeypatch.setattr(settings, "SYNTHESIS_LIVE_SANDBOX", "docker", raising=False)
    layer.process(_ctx(kind="pure"), lambda c: c)
    assert called == []


@pytest.mark.parametrize("results,ok", [
    ([{"id": "example_1", "raised": False, "result": {"status": "success", "data": {}}}], True),
    ([{"id": "example_1", "raised": False, "result": {"status": "error", "message": "401"}}], False),
])
def test_layer_records_the_outcome_and_never_fails(monkeypatch, results, ok):
    monkeypatch.setattr(settings, "SYNTHESIS_LIVE_SANDBOX", "docker", raising=False)
    monkeypatch.setattr(live_sandbox, "run_in_docker", lambda *a, **k: SandboxRun(results=results))
    ctx = _ctx()
    out = live_sandbox.LiveSandboxLayer().process(ctx, lambda c: c)
    assert out.verdict.ok, "advisory: the verdict is untouched"
    assert out.live_check["ran"] is True and out.live_check["ok"] is ok
    assert any("Live run" in w for w in out.warnings) is (not ok)
    from app.synthesis.layers.build import report_of
    assert report_of(out)["live_check"]["ok"] is ok


def test_no_docker_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(settings, "SYNTHESIS_LIVE_SANDBOX", "docker", raising=False)
    monkeypatch.setattr(live_sandbox, "docker_available", lambda: None)
    out = live_sandbox.LiveSandboxLayer().process(_ctx(), lambda c: c)
    assert out.live_check["ran"] is False and "docker" in out.live_check["error"]
    assert out.verdict.ok
