"""
5.6 — the build loop as one agent session (``SYNTHESIS_AGENT_LOOP``, off by default).

The classic loop (layers/build.py) asks the model for code, verifies it here,
and re-prompts with what failed. In this session the model holds the tests
itself: it gets two tools and calls them as often as it likes, within a turn
budget, before it answers with its final module.

    verify(code)              the whole verifier ladder (static checks, imports,
                              the plan's cases, worked examples) — the same
                              gate the classic loop uses — summarised
    run_cases(code, inputs)   the code run in the sandbox (network blocked) on
                              inputs the model chooses, to explore behaviour

The verifier ladder stays the gate: the build layer verifies the code this
session returns exactly as it verifies any other candidate, and when it fails
the classic loop carries on from it in repair mode. So the setting can only
add a way to pass, never weaken what passing means.

Kept behind a setting until it beats the classic loop on build success rate and
time (metrics ``synthesis.agent_loop.*``).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from app import metrics
from app.config import settings
from app.llm.client import LLMUnavailable, _client, _is_retryable, extract_text, strip_fences
from app.llm.routes import route_for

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

Rules:
- Call verify on every version you would hand in. Do not guess at results.
- Fix the code, never the expectations: worked examples are the specification.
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
    """One function-calling turn on ``role``'s route, falling back to its
    fallback model. Raises :class:`LLMUnavailable`."""
    route = route_for(role)
    errors = []
    for model in [route.model] + ([route.fallback_model] if route.fallback_model
                                  and route.fallback_model != route.model else []):
        try:
            kwargs: dict = {"model": model, "messages": messages, "tools": TOOLS,
                            "tool_choice": "auto"}
            if route.temperature is not None:
                kwargs["temperature"] = route.temperature
            if route.max_tokens:
                kwargs["max_tokens"] = route.max_tokens
            response = _client(route.timeout_ms).chat.complete(**kwargs)
            return response.choices[0].message, model
        except Exception as e:  # noqa: BLE001 — classified
            errors.append(f"{model}: {type(e).__name__}: {e}")
            if not _is_retryable(e):
                break
    raise LLMUnavailable("Agent session: " + " | ".join(errors))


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
                ) -> Optional[SessionResult]:
    """Let the model write and test the module. Returns its final code, or None
    when the session produced no code at all. Raises :class:`LLMUnavailable`."""
    turns_left = max(1, int(max_turns or settings.SYNTHESIS_AGENT_LOOP_TURNS))
    messages: list[dict] = [{"role": "system", "content": system + "\n\n" + SKILL},
                            {"role": "user", "content": task}]
    started = time.monotonic()
    last_code = ""
    model = ""
    verify_calls = 0
    self_verified = False
    turns = 0

    while turns < turns_left:
        turns += 1
        # The last turn may not call tools: it must hand in a module.
        if turns == turns_left:
            messages.append({"role": "user", "content": "Out of turns: answer now with your best "
                                                        "module in one ```python block."})
        message, model = _ask(role, messages)
        calls = _tool_calls(message) if turns < turns_left else []
        messages.append(_assistant_entry(message, calls))
        if not calls:
            text = strip_fences(extract_text(_attr(message, "content")) or "")
            code = text if text.strip() else last_code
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
    """``verify`` for the session: the verifier ladder, summarised for a model."""
    from app.synthesis.verifiers import verify_candidate

    def verify(code: str) -> dict:
        verdict = verify_candidate(spec, profile, plan, strip_fences(code))
        failing = [{"case": c.case_id, "detail": (c.detail or "")[:600]}
                   for c in verdict.cases if not c.ok][:4]
        return {"ok": verdict.ok, "stage": verdict.stage, "fault": verdict.fault,
                "passed": verdict.cases_passed, "total": len(verdict.cases),
                "failing": failing, "diagnostic": (verdict.diagnostic or "")[-1500:]}

    return verify


def run_cases_tool() -> Callable[[str, list[dict]], list[dict]]:
    """``run_cases`` for the session: the sandbox, network blocked."""
    from app.synthesis.sandbox import SandboxOptions, run_in_sandbox

    def run_cases(code: str, inputs: list[dict]) -> list[dict]:
        cases = [{"id": f"probe_{i}", "kwargs": kw, "repeat": False} for i, kw in enumerate(inputs, 1)]
        run = run_in_sandbox(strip_fences(code), cases, SandboxOptions(block_network=True))
        if run.harness_error or run.import_error:
            return [{"error": (run.import_error or run.harness_error or "")[:1500]}]
        out = []
        for entry in run.results:
            out.append({"input": next((c["kwargs"] for c in cases if c["id"] == entry.get("id")), None),
                        "result": entry.get("result"), "raised": entry.get("raised"),
                        "exception": entry.get("exception"),
                        "traceback": (entry.get("traceback") or "")[-800:] or None})
        return out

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
