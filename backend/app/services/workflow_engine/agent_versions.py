"""
Agent versions on workflow steps.

A Mistral agent has numbered versions: every update makes a new one. A workflow
step names its agent by id, so by default every run uses whatever the agent is
*now*. Editing an agent therefore silently changes every workflow that uses it.

At publish time :func:`pin` writes each agent step's current version into the
step (``config.agent_version``). That number is always recorded, so a run's
history says which definition it was built against. Whether a run is *held*
to it is ``settings.WORKFLOW_PIN_AGENT_VERSIONS`` (off by default, so the
platform keeps today's behaviour until it is turned on):

* off — the live agent runs, as before;
* on  — when the live agent has moved past the pinned version, the pinned
  definition runs instead (``agent_call.complete(agent_version=...)``).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def pinning_enabled() -> bool:
    from app.config import settings

    return bool(getattr(settings, "WORKFLOW_PIN_AGENT_VERSIONS", False))


def live_version(agent_id: str) -> Optional[int]:
    """The agent's current version on Mistral, or None when it cannot be read."""
    from app.services import agent_service

    try:
        resp = agent_service._http_client.get(f"/v1/agents/{agent_id}")
        resp.raise_for_status()
        version = resp.json().get("version")
        return int(version) if version is not None else None
    except Exception as e:  # noqa: BLE001 — a missing version is recorded as missing
        logger.warning("Could not read the version of agent %s: %s", agent_id, e)
        return None


def _agent_steps(definition: Any) -> list:
    return [s for s in getattr(definition, "steps", None) or []
            if str(getattr(getattr(s, "type", None), "value", getattr(s, "type", ""))) == "agent"]


def pin(definition: Any) -> dict[str, Optional[int]]:
    """Record each agent step's current agent version in ``config.agent_version``.

    Returns ``{step_id: version}``. Steps whose agent is named rather than given
    by id, or whose version cannot be read, are left as they are.
    """
    from app.services.workflow_engine.step_runners import _is_agent_uuid

    versions: dict[str, int] = {}
    pinned: dict[str, Optional[int]] = {}
    for step in _agent_steps(definition):
        config = step.config if isinstance(step.config, dict) else {}
        agent_id = str(config.get("agent_id") or "")
        if not _is_agent_uuid(agent_id):
            continue
        if agent_id not in versions:
            v = live_version(agent_id)
            if v is None:
                continue
            versions[agent_id] = v
        config["agent_version"] = versions[agent_id]
        step.config = config
        pinned[step.id] = versions[agent_id]
    if pinned:
        logger.info("Pinned agent versions: %s", pinned)
    return pinned


def wanted_version(config: dict) -> Optional[int]:
    """The version a run of this step must use, or None to use the live agent."""
    if not pinning_enabled():
        return None
    raw = (config or {}).get("agent_version")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
