"""
5.6 — the build loop as one agent session (``SYNTHESIS_AGENT_LOOP``, on by default).

The writer works the way a person does: draft, run, read what happened, fix the
cause, run again — and hands in only what it has seen pass. The classic loop (layers/build.py) asks the model for code, verifies it here,
and re-prompts with what failed. In this session the model holds the tests
itself: it gets two tools and calls them as often as it likes, within a turn
budget, before it answers with its final module.

    verify(code)              the verifier ladder (static checks, imports, the
                              plan's cases, worked examples, rule tests) — the
                              gate the classic loop uses, without the second
                              model's reading — summarised
    run_cases(code, inputs)   the code run in the sandbox (network blocked) on
                              inputs the model chooses, to explore behaviour

The verifier ladder stays the gate: the build layer verifies the code this
session returns exactly as it verifies any other candidate, and when it fails
the classic loop carries on from it in repair mode. So the setting can only
add a way to pass, never weaken what passing means.

Compare it with the classic loop through the metrics ``synthesis.agent_loop.*``.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from app import metrics
from app.config import settings
from app.llm.client import complete_with_tools, extract_text, strip_fences

logger = logging.getLogger(__name__)

#: The "tool-writing" skill: rules for the session on top of the profile's own
#: system prompt (which already states the module contract).
SKILL = """\
You are writing one Python module and you can test it yourself.

Tools:
- verify(code): runs the full verifier on the module and tells you which stage
  failed and which cases differed. Passing verify is the only way to pass.
- run_cases(code, inputs): runs the module's entry point on inputs you choose
  and shows what it returned or raised. Use it to explore, not to pass.

How to work:
1. Read the rules and the test list. Decide how each rule is computed, and
   whether each limit includes the limit itself, before you write.
2. Write the module and call verify.
3. When it fails, find the cause before you change anything: read the failing
   input and the difference, and use run_cases to look at what the code really
   returns. Then make the smallest change that removes the cause.
4. Before you hand in, use run_cases on inputs the tests may miss: empty
   lists, absent optional fields, values exactly on each limit.

Rules:
- Call verify on every version you would hand in. Do not guess at results.
- Fix the code, never special-case a test's input: the tests are samples of the rules.
- When you are sure one expected value contradicts the stated rules, follow the
  rules and hand the module in; a referee checks that example independently.
- Keep the module self-contained and within the contract stated above.
- When verify reports ok, answer with the final module only, in one ```python
  block, and nothing else. If you run out of ideas, answer with your best module.
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "verify",
            "description": "Run the full verifier on a complete module. Returns ok, the stage "
                           "reached, cases passed and the first failures.",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string", "description": "The complete module."}},
                "required": ["code"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_cases",
            "description": "Run the module's entry point on chosen inputs in the sandbox "
                           "(network blocked). Returns each result or exception.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "The complete module."},
                    "inputs": {
                        "type": "array",
                        "description": "Keyword-argument objects, one per run (at most 5).",
                        "items": {"type": "object"},
                    },
                },
                "required": ["code", "inputs"],
            },
        },
    },
]


@dataclass
class SessionResult:
    code: str
    model: str
    turns: int
    verify_calls: int
    self_verified: bool
    seconds: float


def _attr(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _tool_calls(message: Any) -> list[dict]:
    calls = []
    for call in _attr(message, "tool_calls") or []:
        fn = _attr(call, "function")
        args = _attr(fn, "arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                args = {"_unparsed": args}
        calls.append({"id": _attr(call, "id") or "", "name": _attr(fn, "name") or "",
                      "arguments": args if isinstance(args, dict) else {}})
    return calls


def _ask(role: str, messages: list[dict]) -> tuple[Any, str]:
    """One function-calling turn on ``role``'s route. Raises :class:`LLMUnavailable`."""
    return complete_with_tools(role, messages, TOOLS)


def _assistant_entry(message: Any, calls: list[dict]) -> dict:
    entry: dict = {"role": "assistant", "content": extract_text(_attr(message, "content")) or ""}
    if calls:
        entry["tool_calls"] = [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
            for c in calls]
    return entry


def run_session(*, system: str, task: str, verify: Callable[[str], dict],
                run_cases: Callable[[str, list[dict]], list[dict]],
                role: str = "codegen", max_turns: Optional[int] = None,
                emit: Callable[[str, str, Optional[dict]], None] = lambda *a: None,
                deadline: Optional[float] = None,
                ) -> Optional[SessionResult]:
    """Let the model write and test the module. Returns its final code, or None
    when the session produced no code at all. Raises :class:`LLMUnavailable`.

    ``deadline`` (``time.monotonic()``): past it, the next turn hands in."""
    turns_left = max(1, int(max_turns or settings.SYNTHESIS_AGENT_LOOP_TURNS))
    messages: list[dict] = [{"role": "system", "content": system + "\n\n" + SKILL},
                            {"role": "user", "content": task}]
    started = time.monotonic()
    last_code = ""
    model = ""
    verify_calls = 0
    self_verified = False
    verified_code = ""
    turns = 0

    while turns < turns_left:
        turns += 1
        if deadline is not None and turns > 1 and time.monotonic() >= deadline:
            turns_left = turns
        # The last turn may not call tools: it must hand in a module.
        if turns == turns_left:
            if verified_code:
                # Seen passing: nothing a last rewrite could add but a mistake.
                return SessionResult(verified_code, model, turns - 1, verify_calls, True,
                                     round(time.monotonic() - started, 1))
            messages.append({"role": "user", "content": "Out of turns: answer now with your best "
                                                        "module in one ```python block."})
        try:
            message, model = _ask(role, messages)
        except Exception:  # noqa: BLE001 — a turn that cannot be answered does not lose the work so far
            if not last_code.strip():
                raise
            return SessionResult(verified_code or last_code, model, turns, verify_calls, bool(verified_code),
                                 round(time.monotonic() - started, 1))
        calls = _tool_calls(message) if turns < turns_left else []
        messages.append(_assistant_entry(message, calls))
        if not calls:
            text = strip_fences(extract_text(_attr(message, "content")) or "")
            # Words instead of a module: the module it saw pass, else its last one.
            code = text if "def run" in text else (verified_code or last_code or text)
            if not code.strip():
                return None
            return SessionResult(code, model, turns, verify_calls, self_verified,
                                 round(time.monotonic() - started, 1))
        for call in calls:
            code = str(call["arguments"].get("code") or "")
            if code.strip():
                last_code = code
            if call["name"] == "verify":
                verify_calls += 1
                result = verify(code) if code.strip() else {"ok": False, "error": "no code given"}
                self_verified = bool(result.get("ok"))
                if self_verified:
                    verified_code = code
                emit("agent_verify", f"session turn {turns}: verify → "
                                     f"{'ok' if self_verified else result.get('stage', 'failed')}",
                     {"turn": turns, "ok": self_verified, "passed": result.get("passed"),
                      "total": result.get("total")})
            elif call["name"] == "run_cases":
                inputs = call["arguments"].get("inputs") or []
                inputs = [i for i in inputs if isinstance(i, dict)][:5]
                result = {"runs": run_cases(code, inputs)} if code.strip() else {"error": "no code given"}
            else:
                result = {"error": f"unknown tool '{call['name']}'"}
            messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                             "content": json.dumps(result, default=str)[:6000]})

    # Unreachable: the last turn always answers.
    return SessionResult(last_code, model, turns, verify_calls, self_verified,
                         round(time.monotonic() - started, 1)) if last_code else None


def verify_tool(spec, profile, plan) -> Callable[[str], dict]:
    """``verify`` for the session: the verifier ladder, summarised for a model. Without
    the second model's reading — a call of its own, made once, at the gate."""
    from app.synthesis.verifiers import verify_candidate

    def verify(code: str) -> dict:
        verdict = verify_candidate(spec, profile, plan, strip_fences(code), review=False)
        failing = [{"case": c.case_id, "detail": (c.detail or "")[:600]}
                   for c in verdict.cases if not c.ok][:4]
        return {"ok": verdict.ok, "stage": verdict.stage, "fault": verdict.fault,
                "passed": verdict.cases_passed, "total": len(verdict.cases),
                "failing": failing, "diagnostic": (verdict.diagnostic or "")[-1500:]}

    return verify


def run_cases_tool(spec=None) -> Callable[[str, list[dict]], list[dict]]:
    """``run_cases`` for the session: the sandbox (network blocked), or for contract
    v3 code the isolated runner, with the test gateway the verifier uses."""
    from app.synthesis.sandbox import SandboxOptions, run_in_sandbox
    from app.synthesis.verifiers import verify_static

    def run_cases(code: str, inputs: list[dict]) -> list[dict]:
        code = strip_fences(code)
        if spec is not None and spec.v3:
            from app.synthesis import runner_client

            # The same static rules as the gate, before any of it runs.
            static = verify_static(code, spec=spec)
            if not static.ok:
                return [{"error": static.diagnostic[:1500]}]
            code = static.repaired_code or code
            run = runner_client.test_candidate(
                spec, code, [{"id": f"probe_{i}", "inputs": kw, "repeat": False} for i, kw in enumerate(inputs, 1)])
        else:
            run = run_in_sandbox(code, [{"id": f"probe_{i}", "kwargs": kw, "repeat": False}
                                        for i, kw in enumerate(inputs, 1)], SandboxOptions(block_network=True))
        if run.harness_error or run.import_error:
            return [{"error": (run.import_error or run.harness_error or "")[:1500]}]
        if run.timed_out:
            return [{"error": f"did not return in time{f' on {run.hung_case}' if run.hung_case else ''}"}]
        given = {f"probe_{i}": kw for i, kw in enumerate(inputs, 1)}
        return [{"input": given.get(entry.get("id")),
                 "result": entry.get("result"), "raised": entry.get("raised"),
                 "exception": entry.get("exception"),
                 "traceback": (entry.get("traceback") or "")[-800:] or None}
                for entry in run.results]

    return run_cases


def record(result: Optional[SessionResult], passed_gate: bool) -> None:
    """Metrics for the comparison with the classic loop."""
    metrics.incr("synthesis.agent_loop.sessions")
    if result is None:
        metrics.incr("synthesis.agent_loop.no_code")
        return
    metrics.observe("synthesis.agent_loop.seconds", result.seconds)
    metrics.observe("synthesis.agent_loop.turns", result.turns)
    metrics.incr("synthesis.agent_loop.passed" if passed_gate else "synthesis.agent_loop.failed_gate")
    if result.self_verified and not passed_gate:
        # Should not happen: verify is the gate. Logged loudly if it does.
        logger.warning("agent session reported verify ok, but the gate failed the same code")
