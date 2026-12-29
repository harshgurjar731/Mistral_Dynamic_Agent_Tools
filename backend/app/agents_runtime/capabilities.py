"""What each agent runtime and model provider can do (plan phase 4, task 4.6).

The planner and the runtime choice ask the same question: can this runtime,
with this provider, run an agent that needs these features? A "no" comes with
a sentence a person can act on, and the agent stays on (or is moved back to)
the ``beta_api`` runtime rather than failing at run time.

Features:

* ``function_tools`` — our own tools (Tool Service, bundled, native).
* ``builtin_tools`` — Mistral's server-run tools and connectors: web search,
  code interpreter, image generation, document library, MCP/connector tools.
* ``handoffs`` — Mistral multi-agent handoffs.
* ``mistral_guardrails`` — Mistral moderation guardrails on the agent.
* ``attachments`` — files and images in the input (native multimodal parts).
* ``structured_output`` — an answer validated against a schema.
"""

from __future__ import annotations

from app.agents_runtime.base import BETA_API, MISTRAL, PROVIDERS, SDK, RuntimeAgent

FEATURES = ("function_tools", "builtin_tools", "handoffs", "mistral_guardrails",
            "attachments", "structured_output")

#: runtime → features it supports. The SDK runtime here builds agents in
#: process from their definition; Mistral's server-run tools, handoffs and
#: moderation guardrails exist only on agents Mistral hosts.
SUPPORTED: dict[str, frozenset[str]] = {
    BETA_API: frozenset(FEATURES),
    SDK: frozenset({"function_tools", "structured_output"}),
}

#: runtime → model providers it can call. The SDK also calls every connected one
#: (``app.model_providers``).
RUNTIME_PROVIDERS: dict[str, tuple[str, ...]] = {
    BETA_API: (MISTRAL,),
    SDK: PROVIDERS,
}

_WHY = {
    "builtin_tools": "it uses Mistral built-in tools or connectors ({detail}), which only agents hosted on Mistral run",
    "handoffs": "it hands off to other agents, which only agents hosted on Mistral do",
    "mistral_guardrails": "it has Mistral moderation guardrails, which only agents hosted on Mistral apply",
    "attachments": "the input carries files or images, which this runtime does not pass on yet",
    "function_tools": "it calls tools, which this runtime cannot",
    "structured_output": "it needs a validated structured answer, which this runtime cannot give",
}


def needs(agent: RuntimeAgent, *, attachments: bool = False, structured: bool = False) -> dict[str, str]:
    """The features ``agent`` needs, each with a detail for messages."""
    out: dict[str, str] = {}
    if agent.tools:
        out["function_tools"] = ", ".join(t["name"] for t in agent.tools)
    if agent.builtin_tools:
        out["builtin_tools"] = ", ".join(sorted(set(agent.builtin_tools)))
    if agent.handoffs:
        out["handoffs"] = ""
    if agent.guardrails:
        out["mistral_guardrails"] = ""
    if attachments:
        out["attachments"] = ""
    if structured:
        out["structured_output"] = ""
    return out


def problems(runtime: str, provider: str, required: dict[str, str]) -> list[str]:
    """Why ``runtime`` with ``provider`` cannot run an agent needing ``required``; empty when it can."""
    if runtime not in SUPPORTED:
        return [f"'{runtime}' is not an agent runtime (use one of {', '.join(SUPPORTED)})"]
    from app.agents_runtime.providers import known

    out: list[str] = []
    provider = (provider or MISTRAL).lower()
    if not known(provider):
        out.append(f"'{provider}' is not a supported model provider (use one of {', '.join(PROVIDERS)})")
    elif runtime != SDK and provider not in RUNTIME_PROVIDERS[runtime]:
        out.append(f"the {runtime} runtime calls only {', '.join(RUNTIME_PROVIDERS[runtime])} models, "
                   f"not {provider}")
    for feature, detail in required.items():
        if feature not in SUPPORTED[runtime]:
            out.append(_WHY[feature].format(detail=detail or "-"))
    return out


def can_run(runtime: str, agent: RuntimeAgent, **kwargs) -> bool:
    return not problems(runtime, agent.provider, needs(agent, **kwargs))


def matrix() -> dict:
    """The whole matrix, for the settings page and the agent editor."""
    return {
        "features": list(FEATURES),
        "runtimes": {rt: {"features": sorted(SUPPORTED[rt]), "providers": list(RUNTIME_PROVIDERS[rt])}
                     for rt in SUPPORTED},
    }
