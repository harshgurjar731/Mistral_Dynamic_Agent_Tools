"""The ``beta_api`` runtime: an agent hosted on Mistral, called with ``agents.complete``.

This is the reference implementation of :class:`~app.agents_runtime.base.AgentRuntime`
for today's path. Workflow agent steps keep their own, richer loop in
``step_runners.run_agent_step`` (attachments, server-run tool transcripts,
conversation-only connectors, handoffs), which this runtime does not replace;
it serves callers that need one plain turn through the interface, and the
contract tests that hold both runtimes to the same result shape.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from app.agents_runtime.base import BETA_API, RunOutcome, RuntimeAgent, RuntimeUnavailable, ToolExecutor

logger = logging.getLogger(__name__)


def _message(response: Any) -> Any:
    choices = getattr(response, "choices", None) or []
    return getattr(choices[0], "message", None) if choices else None


def _text(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(getattr(c, "text", "") or (c.get("text") if isinstance(c, dict) else "") or "")
                       for c in content)
    return ""


def _arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


class BetaApiRuntime:
    name = BETA_API

    def __init__(self, client_factory=None) -> None:
        # Resolved per run: the calling workspace's client (app.dependencies).
        self._client_factory = client_factory

    def available(self) -> bool:
        return True

    def _client(self):
        if self._client_factory is not None:
            return self._client_factory()
        from app.dependencies import get_mistral_client

        return get_mistral_client()

    async def run(self, agent: RuntimeAgent, content: str, *, step_id: str,
                  execute_tool: ToolExecutor, max_tool_rounds: int = 10,
                  output_type: Optional[type] = None) -> RunOutcome:
        from app.services.workflow_engine import agent_call

        if not agent.agent_id:
            raise RuntimeUnavailable(f"Agent '{agent.name}' is not on Mistral, so the beta_api runtime cannot run it")
        client = self._client()
        messages: list[dict] = [{"role": "user", "content": content}]
        trace: dict = {}
        text, rounds, hit = "", 0, False
        for round_num in range(max_tool_rounds):
            response = await agent_call.complete(client, agent.agent_id, messages, step_id, trace=trace,
                                                 agent_version=agent.version)
            message = _message(response)
            if message is None:
                break
            text = _text(message)
            calls = list(getattr(message, "tool_calls", None) or [])
            if not calls:
                break
            rounds += 1
            messages.append({"role": "assistant", "content": text, "tool_calls": [
                {"id": c.id, "type": "function",
                 "function": {"name": c.function.name, "arguments": c.function.arguments}} for c in calls]})
            for c in calls:
                result = await execute_tool(c.function.name, _arguments(c.function.arguments))
                messages.append({"role": "tool", "name": c.function.name, "tool_call_id": c.id,
                                 "content": result if isinstance(result, str) else json.dumps(result, default=str)})
            if round_num == max_tool_rounds - 1:
                hit = True
        output = None
        if output_type is not None and text:
            try:
                output = output_type.model_validate_json(text)
            except Exception as e:  # the caller decides what an unparsable answer means
                logger.info("Step '%s': answer did not match %s: %s", step_id, output_type.__name__, e)
        return RunOutcome(text=text, runtime=BETA_API, output=output, tool_rounds=rounds, hit_tool_limit=hit,
                          trace={"provider": "mistral", **trace})
