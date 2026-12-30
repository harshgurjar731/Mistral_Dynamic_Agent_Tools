"""The ``sdk`` runtime: an agent built in process with the Mistral Agents SDK.

``mistralai-agents`` is optional (``requirements-agents.txt``). Without it this
runtime reports itself unavailable and the registry keeps every agent on
``beta_api``.

How an agent definition maps to ``agents.Agent``:

* ``instructions`` → ``instructions``; ``temperature`` → the completion config.
* ``model`` + ``provider`` → the provider's completion config
  (``providers.completion_config``): for Mistral the calling workspace's key
  (see :func:`_key_env_var`); for OpenAI and Anthropic the key in the
  workspace's vault, each under its own environment variable.
* function tools → ``agents.tool(..., model_access="direct")`` wrappers whose
  handler calls the same tool router every agent step uses
  (``tool_registry.execute_tool``), so agent rules and tool routing apply.
  Programmatic tool calling, skills and sub-agents are switched off: the model
  calls the tools directly, as it does today.
* the step's round budget → ``max_iterations``; ``output_type`` → ``run(output_type=)``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from app.agents_runtime.base import MISTRAL, SDK, RunOutcome, RuntimeAgent, RuntimeUnavailable, ToolExecutor

logger = logging.getLogger(__name__)

#: Environment variables holding a workspace's Mistral key for the SDK. The SDK
#: reads keys only from the environment, by a name each agent can choose; one
#: name per key keeps concurrent runs of different workspaces apart. The worker
#: supervisor strips them from the environment it hands to child processes.
KEY_ENV_PREFIX = "APP_WORKSPACE_MISTRAL_KEY_"

_JSON_TYPES: dict[str, Any] = {"string": str, "integer": int, "number": float, "boolean": bool,
                               "array": list, "object": dict}


def sdk_installed() -> bool:
    try:
        import mistralai.agents  # noqa: F401
    except Exception:
        return False
    return True


def _key_env_var() -> str:
    """The environment variable holding the calling workspace's Mistral key."""
    from app.dependencies import current_mistral_api_key
    from app.services.agent_listing import key_fingerprint

    key = current_mistral_api_key()
    if key and key == os.environ.get("MISTRAL_API_KEY"):
        return "MISTRAL_API_KEY"
    name = f"{KEY_ENV_PREFIX}{key_fingerprint(key).upper()}"
    if os.environ.get(name) != key:
        os.environ[name] = key
    return name


def input_model(tool_name: str, schema: dict):
    """A pydantic model for a tool's JSON-schema parameters.

    Every field carries its JSON name as an alias, so a parameter called
    ``schema`` or ``copy`` cannot clash with pydantic's own attributes; extra
    fields are allowed because tool schemas are not always complete.
    """
    from pydantic import ConfigDict, Field, create_model

    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    fields: dict[str, Any] = {}
    for i, (name, spec) in enumerate(props.items()):
        kind = _JSON_TYPES.get(str((spec or {}).get("type")), Any)
        description = (spec or {}).get("description")
        if name in required:
            fields[f"f{i}"] = (kind, Field(..., alias=name, description=description))
        else:
            fields[f"f{i}"] = (Optional[kind], Field(None, alias=name, description=description))
    safe = "".join(ch if ch.isalnum() else "_" for ch in tool_name) or "tool"
    return create_model(f"{safe}_args", __config__=ConfigDict(extra="allow", populate_by_name=True), **fields)


def _tool(agents_mod, spec: dict, execute_tool: ToolExecutor):
    name = spec["name"]
    model = input_model(name, spec.get("parameters") or {})

    async def handler(args) -> Any:
        return await execute_tool(name, args.model_dump(by_alias=True, exclude_none=True))

    # The SDK refuses tools whose function is not at module scope, because a
    # remote Mistral worker re-imports an agent's tools by module path. These
    # agents run only in process (the SDK's local runtime), with tools built
    # per run from the agent's definition, so each handler gets a module-level
    # name. Packaging SDK agents for remote workers (plan phase 6) generates
    # real module-level tools instead.
    safe = "".join(ch if ch.isalnum() else "_" for ch in name) or "tool"
    handler.__name__ = handler.__qualname__ = f"tool_{safe}"

    return agents_mod.tool(handler, name=name, description=spec.get("description") or name,
                           input_schema=model, model_access="direct")


class SdkRuntime:
    name = SDK

    def __init__(self, model_override: Any = None) -> None:
        # Tests pass agents.testing.ScriptedModel here; production never does.
        self._model_override = model_override

    def available(self) -> bool:
        return sdk_installed()

    def build(self, agent: RuntimeAgent, execute_tool: ToolExecutor, max_tool_rounds: int = 10):
        """The ``agents.Agent`` for ``agent``."""
        if not sdk_installed():
            raise RuntimeUnavailable("The Mistral Agents SDK (mistralai-agents) is not installed")
        import mistralai.agents as agents

        kwargs: dict[str, Any] = {
            "name": "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in agent.name)[:64] or "agent",
            "model": agent.model,
            "instructions": agent.instructions or None,
            "tools": [_tool(agents, t, execute_tool) for t in agent.tools],
            "builtins": agents.Builtins(skills=False, subagents=False, programmatic_tool_calling=False),
            "max_iterations": max(1, int(max_tool_rounds)),
        }
        from app.agents_runtime import providers

        kwargs["completion"] = providers.completion_config(agent.provider or MISTRAL, agent.model,
                                                           agent.temperature)
        return agents.Agent(**kwargs)

    async def run(self, agent: RuntimeAgent, content: str, *, step_id: str,
                  execute_tool: ToolExecutor, max_tool_rounds: int = 10,
                  output_type: Optional[type] = None) -> RunOutcome:
        """One turn. When the agent's own model fails before any tool ran, the
        fallback model (``AGENT_FALLBACK_MODEL``, any provider whose key is in
        the vault — task 4.8) answers instead."""
        tools_run = 0

        async def counted(name: str, arguments: dict):
            nonlocal tools_run
            tools_run += 1
            return await execute_tool(name, arguments)

        try:
            return await self._run_once(agent, content, step_id=step_id, execute_tool=counted,
                                        max_tool_rounds=max_tool_rounds, output_type=output_type)
        except Exception as e:
            from app.agents_runtime import providers

            alt = None if tools_run else providers.fallback_model(
                providers.join_model(agent.provider or MISTRAL, agent.model))
            if not alt or providers.keyless(providers.split_model(alt)[0]):
                raise
            provider, model = providers.split_model(alt)
            logger.warning("Step '%s' — %s:%s failed (%s); the fallback %s answers",
                           step_id, agent.provider or MISTRAL, agent.model, e, alt)
            from dataclasses import replace

            outcome = await self._run_once(replace(agent, provider=provider, model=model), content,
                                           step_id=step_id, execute_tool=counted,
                                           max_tool_rounds=max_tool_rounds, output_type=output_type)
            outcome.trace.update(fallback=True, why=str(e)[:200])
            return outcome

    async def _run_once(self, agent: RuntimeAgent, content: str, *, step_id: str,
                        execute_tool: ToolExecutor, max_tool_rounds: int = 10,
                        output_type: Optional[type] = None) -> RunOutcome:
        built = self.build(agent, execute_tool, max_tool_rounds)
        if self._model_override is not None:
            built = built.override(model=self._model_override)
        state = await built.run(content, output_type=output_type)
        kind = type(state).__name__
        trace = {"runtime": SDK, "provider": (agent.provider or MISTRAL).lower(), "model": agent.model,
                 "session_id": getattr(state, "session_id", None)}
        if kind != "Completed":
            reason = getattr(state, "error", None) or getattr(state, "cause", None) or getattr(state, "callbacks", None)
            raise RuntimeError(f"Agent '{agent.name}' did not complete on the sdk runtime ({kind}): {reason}")

        output = getattr(state, "output", None) if output_type is not None else None
        if output is not None and type(output).__name__ == "InvalidOutput":
            trace["invalid_output"] = str(getattr(output, "error", ""))[:500]
            output = None
        calls = list(getattr(state, "tool_calls", None) or [])
        stop = getattr(state, "stop_reason", None)
        if calls:
            trace["tool_calls"] = [getattr(c, "name", "") for c in calls]
        logger.info("Step '%s' ran on the sdk runtime (%s:%s, %d tool call(s), stop=%s)",
                    step_id, trace["provider"], agent.model, len(calls), stop)
        return RunOutcome(text=getattr(state, "text", None) or "", runtime=SDK, output=output,
                          tool_rounds=len(calls), hit_tool_limit=stop == "iteration_limit", trace=trace)
