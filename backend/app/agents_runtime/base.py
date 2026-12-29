"""The agent runtime interface (plan phase 4).

An agent can run two ways:

* ``beta_api`` — today's path: the agent lives on Mistral (``/v1/agents``) and
  a step calls ``agents.complete`` with its own tool loop, retries and hedge
  (``workflow_engine.agent_call``, ``step_runners.run_agent_step``). It is the
  only runtime for Mistral's built-in tools, connectors and handoffs.
* ``sdk`` — the Mistral Agents SDK (``mistralai-agents``): the agent is built
  in process from its definition, can use an OpenAI or Anthropic model, and
  the SDK runs the tool loop and structured output.

Both take a :class:`RuntimeAgent` (what the agent is) and return a
:class:`RunOutcome` (what it answered), so a caller does not care which one
ran. :mod:`app.agents_runtime.capabilities` says which runtime can run which
agent; :mod:`app.agents_runtime.registry` picks one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Protocol, runtime_checkable

BETA_API = "beta_api"
SDK = "sdk"
RUNTIMES = (BETA_API, SDK)

MISTRAL = "mistral"
PROVIDERS = ("mistral", "openai", "anthropic")

#: Calls one tool by name with its arguments and returns its result: the same
#: router every agent step uses (``tool_registry.execute_tool``), so the agent's
#: rules apply whichever runtime made the call.
ToolExecutor = Callable[[str, dict], Awaitable[Any]]


class RuntimeUnavailable(RuntimeError):
    """The runtime cannot run here (its package is not installed, or it is off)."""


@dataclass
class RuntimeAgent:
    """An agent as the runtimes see it: enough to build or call it."""

    name: str
    model: str
    provider: str = MISTRAL
    instructions: str = ""
    #: Function tools: ``{"name", "description", "parameters"}`` (JSON schema).
    tools: list[dict] = field(default_factory=list)
    #: Mistral built-in tool types (web_search, code_interpreter…), connectors included.
    builtin_tools: list[str] = field(default_factory=list)
    handoffs: bool = False
    guardrails: list = field(default_factory=list)
    temperature: Optional[float] = None
    #: The agent on Mistral (beta_api), when there is one.
    agent_id: Optional[str] = None
    version: Optional[int] = None

    @classmethod
    def from_profile(cls, agent_id: str, prof: dict, *, name: str = "", provider: str = MISTRAL) -> "RuntimeAgent":
        """From ``agent_call.profile``. Its ``model`` may name another provider's."""
        from app.agents_runtime.providers import split_model

        named, model = split_model(prof.get("model"))
        provider = named if named != MISTRAL else provider
        tools, builtin = [], []
        for t in prof.get("tools") or []:
            if not isinstance(t, dict):
                continue
            if t.get("type") == "function" and isinstance(t.get("function"), dict):
                fn = t["function"]
                tools.append({"name": fn.get("name") or "", "description": fn.get("description") or "",
                              "parameters": fn.get("parameters") or {"type": "object", "properties": {}}})
            else:
                builtin.append(str(t.get("type") or "unknown"))
        args = prof.get("completion_args") or {}
        return cls(
            name=name or agent_id,
            model=model,
            provider=provider or MISTRAL,
            instructions=prof.get("instructions") or "",
            tools=[t for t in tools if t["name"]],
            builtin_tools=builtin,
            handoffs=not prof.get("portable", True) and not builtin,
            guardrails=list(prof.get("guardrails") or []),
            temperature=args.get("temperature"),
            agent_id=agent_id,
            version=prof.get("version"),
        )


@dataclass
class RunOutcome:
    """One finished agent turn, whichever runtime ran it."""

    text: str
    runtime: str
    #: The validated structured answer when an ``output_type`` was asked for.
    output: Any = None
    #: Model rounds that asked for tools, and whether the round budget ended the turn.
    tool_rounds: int = 0
    hit_tool_limit: bool = False
    #: ``model`` and ``provider`` that answered, plus runtime-specific details.
    trace: dict = field(default_factory=dict)


@runtime_checkable
class AgentRuntime(Protocol):
    name: str

    def available(self) -> bool:
        """Whether this runtime can run in this process."""

    async def run(self, agent: RuntimeAgent, content: str, *, step_id: str,
                  execute_tool: ToolExecutor, max_tool_rounds: int = 10,
                  output_type: Optional[type] = None) -> RunOutcome:
        """Run one turn of ``agent`` on ``content``."""
