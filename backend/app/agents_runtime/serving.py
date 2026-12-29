"""Serving agents: designed and run locally until a person serves them.

Mistral 2.0, the user's decision: a planner (the chat orchestrator, the
workflow planner, the Create Agent form) designs an agent here and does not
create it on Mistral. The design lives in ``agent_definitions``
(:mod:`app.agents_runtime.definitions`) and is addressed by its local id,
``local_<id>``. It runs locally until someone presses **Serve**:

* not served: each turn is a Mistral model call made with the agent's own
  definition — ``chat.complete`` for an agent whose tools are all function
  tools, the Conversations API with ``model=`` and ``store=False`` for one
  with Mistral's built-in tools (``app.services.local_conversations``); an
  agent on another provider's model runs as :mod:`.providers` says. Nothing is created on
  Mistral and the history is kept in this backend's database.
* served on Mistral (``serve_mode="mistral"``): the agent is created on
  ``/v1/agents`` from the stored definition; turns call it by its Mistral id
  and Mistral keeps the conversations.
* served on the Agents SDK (``"sdk_worker"`` or ``"backend"``): see
  :mod:`app.agents_runtime.sdk_serving`.

**Unserve** deletes the Mistral agent; the definition stays, so it runs
locally again. Chats carry their history across in both directions
(``local_conversations``).

``AGENT_SERVE_ON_CREATE`` (off) brings back the old behaviour: planners
create Mistral-model agents on Mistral straight away.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Optional

from app.agents_runtime import definitions, providers
from app.agents_runtime.base import BETA_API, MISTRAL, SDK

logger = logging.getLogger(__name__)


class ServingError(RuntimeError):
    """A serve or unserve request that cannot be carried out."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class CreatedAgent:
    """What a planner gets back, whether the agent was served or only designed."""

    id: str
    name: str
    model: str
    version: Optional[int] = None
    served: bool = False


def serve_on_create() -> bool:
    from app.config import settings

    return bool(getattr(settings, "AGENT_SERVE_ON_CREATE", False))


def _plain(value: Any) -> Any:
    """SDK objects (tools, guardrails) as JSON-ready dicts, for the stored spec."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def spec_of(create_kwargs: dict) -> dict:
    """The stored part of an ``agents.create`` request."""
    spec = {k: _plain(create_kwargs.get(k)) for k in
            ("instructions", "tools", "completion_args", "guardrails", "metadata", "handoffs")}
    return {k: v for k, v in spec.items() if v not in (None, [], {})} | {
        "instructions": spec.get("instructions") or ""}


def _record_mistral(agent: Any, create_kwargs: dict, origin: str, provider: str, model: str) -> None:
    try:
        definitions.record(agent.id, create_kwargs.get("name") or agent.id, model=model,
                           spec=spec_of(create_kwargs), version=getattr(agent, "version", None),
                           origin=origin, provider=provider,
                           description=create_kwargs.get("description") or "")
    except Exception as e:  # noqa: BLE001 — never fails the creation
        logger.warning("Could not record the definition of agent %s: %s", agent.id, e)


def _design(create_kwargs: dict, origin: str, provider: str, model: str) -> CreatedAgent:
    row = definitions.create_design(
        create_kwargs.get("name") or "agent", model=model, provider=provider,
        runtime=SDK if provider != MISTRAL else BETA_API, spec=spec_of(create_kwargs),
        description=create_kwargs.get("description") or "", origin=origin)
    logger.info("Agent '%s' designed (%s, %s:%s) — not served; it runs locally until served",
                row["name"], row["local_id"], provider, model)
    return CreatedAgent(id=row["local_id"], name=row["name"], model=providers.join_model(provider, model))


def _wants_serving(provider: str, serve: Optional[bool]) -> bool:
    if provider != MISTRAL:
        return False  # /v1/agents hosts Mistral models only
    return serve_on_create() if serve is None else bool(serve)


async def create(client: Any, create_kwargs: dict, *, origin: str = "planner",
                 serve: Optional[bool] = None) -> CreatedAgent:
    """Design an agent, or (``serve``/``AGENT_SERVE_ON_CREATE``) create it on Mistral too.

    ``create_kwargs`` is an ``agents.create`` request; its ``model`` may carry
    a provider prefix (``openai:gpt-5``), which always means design-only on
    the sdk runtime.
    """
    provider, model = providers.split_model(create_kwargs.get("model"))
    if not _wants_serving(provider, serve):
        return await asyncio.to_thread(_design, create_kwargs, origin, provider, model)
    from app.services import mistral_async

    from app.services import tool_service_connector

    # 5.8: Tool Service tools on the connector when that is on; the record keeps
    # the function tools for a later local run.
    request = await tool_service_connector.rewrite_kwargs({**create_kwargs, "model": model})
    agent = await mistral_async.call(client.beta.agents.create, **request)
    await asyncio.to_thread(_record_mistral, agent, create_kwargs, origin, provider, model)
    return CreatedAgent(id=agent.id, name=getattr(agent, "name", "") or create_kwargs.get("name") or "",
                        model=model, version=getattr(agent, "version", None), served=True)


def create_sync(client: Any, create_kwargs: dict, *, origin: str = "planner",
                serve: Optional[bool] = None) -> CreatedAgent:
    """:func:`create` for synchronous callers (worker threads)."""
    provider, model = providers.split_model(create_kwargs.get("model"))
    if not _wants_serving(provider, serve):
        return _design(create_kwargs, origin, provider, model)
    from app.services import tool_service_connector

    request = tool_service_connector.rewrite_kwargs_sync({**create_kwargs, "model": model})
    agent = client.beta.agents.create(**request)
    _record_mistral(agent, create_kwargs, origin, provider, model)
    return CreatedAgent(id=agent.id, name=getattr(agent, "name", "") or create_kwargs.get("name") or "",
                        model=model, version=getattr(agent, "version", None), served=True)


# ── Where an agent runs ─────────────────────────────────────────────────────


def definition(ref: Optional[str]) -> Optional[dict]:
    return definitions.get(ref) if ref else None


def target(ref: Optional[str]) -> Optional[str]:
    """The Mistral agent id to call for ``ref``; None when the agent runs locally.

    An id with no definition row is an agent made on Mistral before
    definitions existed: it is served there, under that id.
    """
    if not ref:
        return None
    row = definitions.get(ref)
    if row is None:
        return None if definitions.is_local(ref) else ref
    if row["serve_mode"] == "mistral" and row["mistral_id"]:
        return row["mistral_id"]
    return None


def runs_locally(ref: Optional[str]) -> bool:
    return bool(ref) and target(ref) is None


def profile(ref: str) -> Optional[dict]:
    """A stored definition in the shape of ``agent_call._fetch_profile``, or None."""
    row = definitions.get(ref)
    if row is None:
        return None
    spec = row.get("spec") or {}
    tools = [t for t in spec.get("tools") or [] if isinstance(t, dict)]
    return {
        "version": row.get("version"),
        # As every caller names a model: with its provider's prefix, unless it is Mistral's.
        "model": providers.join_model(row.get("provider") or MISTRAL, row.get("model") or ""),
        "provider": row.get("provider") or MISTRAL,
        "runtime": row.get("runtime") or BETA_API,
        "name": row.get("name") or "",
        "instructions": spec.get("instructions") or "",
        "tools": tools,
        "guardrails": spec.get("guardrails") or [],
        "completion_args": spec.get("completion_args") or {},
        "handoffs": bool(spec.get("handoffs")),
        "portable": all(t.get("type") == "function" for t in tools) and not spec.get("handoffs"),
        "local": True,
    }


# ── Serve / unserve ─────────────────────────────────────────────────────────


def _default_mode(row: dict) -> str:
    """Runtime decides: a Mistral beta_api agent is hosted on Mistral; an SDK agent
    is served by the SDK in this backend unless a worker is asked for."""
    if row.get("runtime") == SDK or (row.get("provider") or MISTRAL) != MISTRAL:
        return "backend"
    return "mistral"


def _create_kwargs(row: dict) -> dict:
    from app.services.agent_service import build_guardrails

    spec = row.get("spec") or {}
    kwargs: dict[str, Any] = {
        "model": row.get("model") or "",
        "name": row.get("name") or "agent",
        "instructions": spec.get("instructions") or "",
        "description": row.get("description") or "",
        "metadata": {**(spec.get("metadata") or {}), "local_id": row["local_id"]},
    }
    if spec.get("tools"):
        kwargs["tools"] = spec["tools"]
    if spec.get("completion_args"):
        kwargs["completion_args"] = spec["completion_args"]
    if spec.get("guardrails"):
        built = build_guardrails(spec["guardrails"])
        if built:
            kwargs["guardrails"] = built
    return kwargs


def _forget_profiles(*ids: Optional[str]) -> None:
    from app.services.workflow_engine import agent_call

    for agent_id in ids:
        if agent_id:
            agent_call.forget(agent_id)


async def serve(client: Any, ref: str, mode: Optional[str] = None) -> dict:
    """Serve one agent; returns its definition. Serving an agent already served
    the same way is a no-op."""
    row = await asyncio.to_thread(definitions.get, ref)
    if row is None:
        raise ServingError(f"Agent '{ref}' has no stored definition to serve", 404)
    mode = mode or _default_mode(row)
    if mode not in definitions.SERVE_MODES:
        raise ServingError(f"Unknown serve mode '{mode}' (use one of {', '.join(definitions.SERVE_MODES)})")
    if row["serve_mode"] == mode:
        return row
    if row["serve_mode"]:
        row = await unserve(client, ref)

    if mode == "mistral":
        if (row.get("provider") or MISTRAL) != MISTRAL:
            raise ServingError(f"'{row['name']}' runs on a {row['provider']} model; Mistral hosts "
                               f"Mistral models only — serve it on the Agents SDK instead")
        from app.services import mistral_async

        from app.services import tool_service_connector

        request = await tool_service_connector.rewrite_kwargs(_create_kwargs(row))
        agent = await mistral_async.call(client.beta.agents.create, **request)
        served = await asyncio.to_thread(definitions.mark_served, ref, "mistral", mistral_id=agent.id,
                                         version=getattr(agent, "version", None))
        logger.info("Agent '%s' (%s) served on Mistral as %s", row["name"], row["agent_id"], agent.id)
    else:
        from app.agents_runtime import sdk_serving

        await sdk_serving.start(row, mode)
        served = await asyncio.to_thread(definitions.mark_served, ref, mode)
        logger.info("Agent '%s' (%s) served on the Agents SDK (%s)", row["name"], row["agent_id"], mode)
    _forget_profiles(ref, row["agent_id"], served.get("mistral_id"))
    return served


async def unserve(client: Any, ref: str) -> dict:
    """Stop serving one agent; its definition stays and it runs locally again."""
    row = await asyncio.to_thread(definitions.get, ref)
    if row is None:
        raise ServingError(f"Agent '{ref}' has no stored definition", 404)
    if not row["serve_mode"]:
        return row
    from app.rag import optimizer

    if row.get("mistral_id") and optimizer.is_protected(row["mistral_id"]):
        raise ServingError("This agent is part of the platform and stays served.", 403)
    if row["serve_mode"] == "mistral" and row.get("mistral_id"):
        from app.services import mistral_async

        try:
            await mistral_async.call(client.beta.agents.delete, agent_id=row["mistral_id"])
        except Exception as e:  # noqa: BLE001 — already gone is fine
            if "404" not in str(e) and "not found" not in str(e).lower():
                raise ServingError(f"Mistral did not delete agent {row['mistral_id']}: {e}", 502) from e
    elif row["serve_mode"] in ("sdk_worker", "backend"):
        from app.agents_runtime import sdk_serving

        await sdk_serving.stop(row)
    old = row.get("mistral_id")
    result = await asyncio.to_thread(definitions.mark_unserved, ref)
    _forget_profiles(ref, row["agent_id"], old)
    logger.info("Agent '%s' (%s) unserved — it runs locally", row["name"], row["agent_id"])
    return result


async def adopt(client: Any, agent_id: str) -> dict:
    """The definition of an agent that exists only on Mistral (made before
    definitions existed), read from Mistral and stored, so it can be unserved."""
    row = await asyncio.to_thread(definitions.get, agent_id)
    if row is not None:
        return row
    from app.services.workflow_engine import agent_call

    prof = await asyncio.to_thread(agent_call.profile, agent_id)
    if prof is None:
        raise ServingError(f"Agent '{agent_id}' could not be read from Mistral", 404)
    from app.services import agent_service

    try:
        info = await agent_service.get_agent(client, agent_id)
    except Exception:  # noqa: BLE001
        info = {}
    spec = {k: prof.get(k) for k in ("instructions", "tools", "completion_args", "guardrails")}
    return await asyncio.to_thread(definitions.record, agent_id, info.get("name") or agent_id,
                                   model=prof.get("model") or "", spec=spec, version=prof.get("version"),
                                   origin="backfill", description=info.get("description") or "")


def status(ref: str) -> dict:
    """Where an agent runs, for the UI."""
    row = definitions.get(ref)
    if row is None:
        local = definitions.is_local(ref)
        return {"agent_id": ref, "known": not local, "served": not local,
                "serve_mode": "" if local else "mistral", "runs": "unknown" if local else "mistral"}
    mode = row["serve_mode"]
    return {"agent_id": row["agent_id"], "known": True, "served": bool(mode), "serve_mode": mode,
            "mistral_id": row.get("mistral_id"), "runtime": row.get("runtime"),
            "provider": row.get("provider"), "model": row.get("model"),
            "runs": mode or ("local-sdk" if row.get("runtime") == SDK else "local"),
            "default_serve_mode": _default_mode(row)}
