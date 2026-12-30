"""Which runtime runs an agent (plan phase 4, tasks 4.1 and 4.12).

The choice, first match wins:

1. the step's own ``config.runtime`` (and ``config.provider``);
2. the agent's row in ``agent_definitions`` (:mod:`app.agents_runtime.definitions`);
3. the setting ``AGENT_RUNTIME_DEFAULT`` (``beta_api`` unless changed).

A choice of ``sdk`` is then checked: the SDK must be installed and the agent
must need nothing the SDK runtime cannot do (:mod:`capabilities`). When either
check fails the agent runs on ``beta_api`` and the reasons are returned, to be
logged and shown, never to fail the run. ``beta_api`` needs an agent hosted on
Mistral and a Mistral model; an agent that has neither is an error the caller
reports.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from app.agents_runtime import capabilities
from app.agents_runtime.base import BETA_API, MISTRAL, RUNTIMES, SDK, AgentRuntime, RuntimeAgent

logger = logging.getLogger(__name__)

_runtimes: dict[str, AgentRuntime] = {}


def get(name: str) -> AgentRuntime:
    """The runtime called ``name`` (one instance per process)."""
    if name not in RUNTIMES:
        raise KeyError(name)
    if name not in _runtimes:
        if name == SDK:
            from app.agents_runtime.sdk import SdkRuntime

            _runtimes[name] = SdkRuntime()
        else:
            from app.agents_runtime.beta_api import BetaApiRuntime

            _runtimes[name] = BetaApiRuntime()
    return _runtimes[name]


def set_runtime_instance(name: str, runtime: Optional[AgentRuntime]) -> None:
    """Replace (or with None, reset) a runtime instance — tests use this."""
    if runtime is None:
        _runtimes.pop(name, None)
    else:
        _runtimes[name] = runtime


@dataclass
class Choice:
    runtime: str
    provider: str
    #: Where the choice came from: step | definition | default.
    source: str
    #: Why a requested runtime was not used (empty when it was).
    reasons: list[str] = field(default_factory=list)
    requested: str = ""


def _default_runtime() -> str:
    from app.config import settings

    value = str(getattr(settings, "AGENT_RUNTIME_DEFAULT", BETA_API) or BETA_API).strip().lower()
    return value if value in RUNTIMES else BETA_API


def requested(agent_id: Optional[str], step_config: Optional[dict] = None) -> tuple[str, str, Optional[dict]]:
    """``(runtime, source, definition row)`` asked for, before any capability check.

    Cheap (no call to Mistral), so a caller can skip all runtime work when the
    answer is ``beta_api``.
    """
    config = step_config or {}
    if config.get("runtime"):
        return str(config["runtime"]).strip().lower(), "step", None
    from app.agents_runtime import definitions

    definition = definitions.get(agent_id) if agent_id else None
    if definition and definition.get("runtime"):
        return definition["runtime"], "definition", definition
    return _default_runtime(), "default", definition


def choose(agent: RuntimeAgent, step_config: Optional[dict] = None, *, attachments: bool = False,
           structured: bool = False) -> Choice:
    """The runtime (and provider) for one run of ``agent``."""
    config = step_config or {}
    requested_runtime, source, definition = requested(agent.agent_id, config)
    provider = str(config.get("provider") or (definition or {}).get("provider") or agent.provider or MISTRAL).lower()

    if requested_runtime == SDK:
        from app.agents_runtime import providers

        reasons: list[str] = []
        if providers.keyless(provider) or source != "step" and providers.by_completion(provider):
            reasons.append(f"its {provider} model is called as a chat completion")
        if not get(SDK).available():
            reasons.append("the Mistral Agents SDK (mistralai-agents) is not installed here")
        candidate = RuntimeAgent(**{**agent.__dict__, "provider": provider})
        reasons += capabilities.problems(SDK, provider, capabilities.needs(
            candidate, attachments=attachments, structured=structured))
        if not reasons:
            return Choice(SDK, provider, source, requested=requested_runtime)
        logger.info("Agent '%s' stays on beta_api: %s", agent.name, "; ".join(reasons))
        return Choice(BETA_API, MISTRAL, source, reasons, requested=requested_runtime)

    if requested_runtime not in RUNTIMES:
        return Choice(BETA_API, MISTRAL, source, [f"'{requested_runtime}' is not an agent runtime"], requested=requested_runtime)
    if provider != MISTRAL:
        return Choice(BETA_API, MISTRAL, source,
                      [f"the beta_api runtime calls only Mistral models, not {provider}; "
                       "set the agent's runtime to sdk to use that provider"], requested=requested_runtime)
    return Choice(BETA_API, MISTRAL, source, requested=requested_runtime)


def describe() -> dict:
    """Runtimes, their availability and the capability matrix (settings page, agent editor)."""
    return {
        "default": _default_runtime(),
        "available": {name: get(name).available() for name in RUNTIMES},
        **capabilities.matrix(),
    }
