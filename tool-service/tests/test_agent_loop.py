"""5.6 — the agent build session (SYNTHESIS_AGENT_LOOP): the model tests its own
module with verify / run_cases; the verifier stays the gate; the classic loop
carries on from the session's code when it fails."""

import json
import time
from types import SimpleNamespace

import pytest

from app import llm
from app.config import settings
from app.synthesis import agent_loop
from app.synthesis.layers.base import SynthesisContext
from app.synthesis.layers.build import BuildLoopLayer
from app.synthesis.profiles import get_profile
from tests.samples import GOOD_GST, WRONG_RATE_GST, gst_spec


def _ctx():
    spec = gst_spec()
    profile = get_profile(spec.purpose)
    ctx = SynthesisContext(spec=spec, profile=profile, session_factory=None)
    ctx.plan = profile.build_test_plan(spec, [])
    ctx.deadline = time.monotonic() + 600
    return ctx


def _call(name, **arguments):
    return SimpleNamespace(id=f"call_{name}", function=SimpleNamespace(
        name=name, arguments=json.dumps(arguments)))


def _say(text="", calls=()):
    return SimpleNamespace(content=text, tool_calls=list(calls) or None)


def _script(monkeypatch, turns):
    """The model's turns, in order; records the messages each turn saw."""
    seen = []

    def ask(role, messages):
        seen.append([dict(m) for m in messages])
        return turns[min(len(seen), len(turns)) - 1], "agent-model"

    monkeypatch.setattr(agent_loop, "_ask", ask)
    return seen


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "SYNTHESIS_AGENT_LOOP", True, raising=False)
    monkeypatch.setattr(settings, "SYNTHESIS_AGENT_LOOP_TURNS", 6, raising=False)
    monkeypatch.setattr(settings, "ORACLE_ARBITRATION", False)


def _no_classic(monkeypatch):
    calls = []

    def complete(role, messages):
        calls.append(role)
        return GOOD_GST, "classic-model"

    monkeypatch.setattr(llm, "complete", complete)
    return calls


def test_session_tests_its_code_and_passes_the_gate(monkeypatch):
    seen = _script(monkeypatch, [
        _say(calls=[_call("verify", code=WRONG_RATE_GST)]),
        _say(calls=[_call("verify", code=GOOD_GST)]),
        _say("```python\n" + GOOD_GST + "\n```"),
    ])
    classic = _no_classic(monkeypatch)
    ctx = _ctx()
    out = BuildLoopLayer().process(ctx, lambda c: c)
    assert out.verdict is not None and out.verdict.ok
    assert classic == [], "the classic loop never ran"
    assert [a.mode for a in ctx.candidate.attempts] == ["agent"]
    assert ctx.candidate.model_used == "agent-model"
    # The first verify told the model what differed.
    first_result = json.loads(seen[1][-1]["content"])
    assert first_result["ok"] is False and first_result["failing"]
    assert json.loads(seen[2][-1]["content"])["ok"] is True
    assert "verify(code)" in seen[0][0]["content"], "the skill is in the system prompt"


def test_failed_session_is_repaired_by_the_classic_loop(monkeypatch):
    _script(monkeypatch, [_say("```python\n" + WRONG_RATE_GST + "\n```")])
    classic = _no_classic(monkeypatch)
    ctx = _ctx()
    out = BuildLoopLayer().process(ctx, lambda c: c)
    assert out.verdict is not None and out.verdict.ok
    assert classic == ["repair"], "repair from the session's code, not a fresh start"
    assert [a.mode for a in ctx.candidate.attempts] == ["agent", "repair"]


def test_unavailable_session_falls_back_to_the_classic_loop(monkeypatch):
    def down(role, messages):
        raise llm.LLMUnavailable("no model")

    monkeypatch.setattr(agent_loop, "_ask", down)
    classic = _no_classic(monkeypatch)
    ctx = _ctx()
    out = BuildLoopLayer().process(ctx, lambda c: c)
    assert out.verdict is not None and out.verdict.ok
    assert classic == ["codegen"]
    assert any("agent session failed" in w for w in ctx.warnings)


def test_last_turn_must_hand_in_code(monkeypatch):
    seen = _script(monkeypatch, [
        _say(calls=[_call("verify", code=WRONG_RATE_GST)]),
        # Still calling tools on its last turn: ignored, its text is the answer,
        # and with no text the last code it sent is used.
        _say("", calls=[_call("verify", code=GOOD_GST)]),
    ])
    result = agent_loop.run_session(system="s", task="t", verify=lambda c: {"ok": False},
                                    run_cases=lambda c, i: [], max_turns=2)
    assert result is not None and result.code == WRONG_RATE_GST and result.turns == 2
    assert "Out of turns" in seen[1][-1]["content"]


def test_run_cases_runs_in_the_sandbox():
    runs = agent_loop.run_cases_tool()(GOOD_GST, [{"subtotal": 100}, {"subtotal": "x"}])
    assert runs[0]["raised"] is False
    assert runs[0]["result"]["data"] == {"gst_amount": 18.0, "grand_total": 118.0}
    assert runs[1]["result"]["status"] == "error"


def test_on_by_default():
    from app.config import Settings

    assert Settings.model_fields["SYNTHESIS_AGENT_LOOP"].default is True


V3_GST = GOOD_GST.replace("def run(**kwargs) -> dict:", "def run(inputs, ports) -> dict:").replace("kwargs.", "inputs.")


def test_run_cases_runs_v3_code_in_the_runner():
    """The default contract is run(inputs, ports): probing it as run(**kwargs) only ever raised."""
    runs = agent_loop.run_cases_tool(gst_spec(contract="v3"))(V3_GST, [{"subtotal": 100}, {"subtotal": "x"}])
    assert runs[0]["raised"] is False and runs[0]["input"] == {"subtotal": 100}
    assert runs[0]["result"]["data"] == {"gst_amount": 18.0, "grand_total": 118.0}
    assert runs[1]["result"]["status"] == "error"


def test_run_cases_holds_v3_code_to_the_static_rules_first():
    [run] = agent_loop.run_cases_tool(gst_spec(contract="v3"))("import subprocess\n" + V3_GST.replace(
        "gst = round", "subprocess.run(['ls']); gst = round"), [{"subtotal": 1}])
    assert "subprocess" in run["error"]


def test_out_of_time_hands_in_the_code_it_saw_pass(monkeypatch):
    seen = _script(monkeypatch, [_say(calls=[_call("verify", code=GOOD_GST)]), _say("never asked")])
    result = agent_loop.run_session(system="s", task="t", verify=lambda c: {"ok": True},
                                    run_cases=lambda c, i: [], deadline=time.monotonic() - 1)
    assert result.code == GOOD_GST and result.self_verified and len(seen) == 1


def test_a_failed_turn_keeps_the_work_so_far(monkeypatch):
    turns = iter([(_say(calls=[_call("verify", code=GOOD_GST)]), "m")])

    def ask(role, messages):
        try:
            return next(turns)
        except StopIteration:
            raise llm.LLMUnavailable("gone")

    monkeypatch.setattr(agent_loop, "_ask", ask)
    result = agent_loop.run_session(system="s", task="t", verify=lambda c: {"ok": True},
                                    run_cases=lambda c, i: [])
    assert result.code == GOOD_GST and result.self_verified


def test_a_wrong_example_goes_to_the_arbiter_after_a_session(monkeypatch):
    """The session's code is judged like any other attempt: the wrong example is
    corrected, instead of the right code being bent to fit it."""
    from tests.samples import GST_SPEC

    monkeypatch.setattr(settings, "ORACLE_ARBITRATION", True)
    _script(monkeypatch, [_say("```python\n" + GOOD_GST + "\n```")])
    asked = []

    def complete(role, messages):
        asked.append(role)
        return GOOD_GST, "other-model"

    monkeypatch.setattr(llm, "complete", complete)
    ctx = _ctx()
    ctx.spec = gst_spec(examples=[GST_SPEC["examples"][0],
                                  {"input": {"subtotal": 250.5}, "output": {"gst_amount": 45.0}}])
    ctx.plan = ctx.profile.build_test_plan(ctx.spec, [])
    out = BuildLoopLayer().process(ctx, lambda c: c)
    assert out.verdict.ok and asked == ["arbiter"]
    assert ctx.corrections and ctx.corrections[0]["now"]["gst_amount"] == 45.09


def test_the_drafts_own_check_never_asks_the_second_model(monkeypatch):
    from app.synthesis import verifiers

    monkeypatch.setattr(settings, "VERIFY_REVIEW", True)
    reads = []
    monkeypatch.setattr(verifiers, "review_problems", lambda spec, code: reads.append(1) or [])
    ctx = _ctx()
    assert agent_loop.verify_tool(ctx.spec, ctx.profile, ctx.plan)(GOOD_GST)["ok"] and not reads
    assert verifiers.verify_candidate(ctx.spec, ctx.profile, ctx.plan, GOOD_GST).ok and reads == [1]


def test_a_tool_turn_retries_without_an_effort_the_model_refuses(monkeypatch):
    from app.llm import client

    calls = []

    class Chat:
        def complete(self, **kw):
            calls.append(kw)
            if "reasoning_effort" in kw:
                raise RuntimeError("Status 400: reasoning_effort is not enabled for this model")
            return SimpleNamespace(choices=[SimpleNamespace(message=_say("hi"))])

    monkeypatch.setattr(client, "_client", lambda ms: SimpleNamespace(chat=Chat()))
    message, _model = client.complete_with_tools("codegen", [{"role": "user", "content": "x"}], agent_loop.TOOLS)
    assert message.content == "hi" and len(calls) == 2 and calls[1]["tools"] == agent_loop.TOOLS
