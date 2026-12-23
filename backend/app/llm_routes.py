"""
Model routing for the backend's model jobs — which model does which job.

The same choice as the tool service (``tool-service/app/llm/routes.py``), and it
is a measured one. The same activity specification, with worked examples whose
arithmetic was checked:

    mistral-large-4      low effort   140 s    3/3 examples correct
    mistral-large-4      medium       191 s    3/3
    mistral-medium-2604  high effort   16 s    3/3
    mistral-medium-2604  no reasoning   6.5 s  3/3
    mistral-small-2603   no reasoning   6.9 s  2/3

On real planner prompts the large model did not answer inside its 3–5 minute
budget at all: a plan took 140 minutes, nearly all of it waiting for timeouts,
and the answers came from the medium model anyway. So ``mistral-medium-2604``
is the primary of every route — with high reasoning where a wrong answer spreads (the
specification code is tested against, a revision, the run inputs), without it
where the job is to pick or classify — and ``mistral-large-4`` is the fallback.
A model that answers slowly is hedged and then skipped (``core.model_speed``),
whatever is configured here.

The routes that used to run on the large model everywhere are kept as the
built-in settings version "Large models" (``app/app_settings/versions.py``).

Measured reasoning efforts: ``mistral-large-4`` accepts low/medium/high and
rejects "none"; ``mistral-medium-2604`` accepts high/none; ``mistral-large-2512``
rejects the parameter ("not enabled"). ``core.decision`` drops a rejected
effort and retries, so any route can point at any of them. IDs are pinned
rather than ``-latest`` so a model change is deliberate.

Planning decisions that name no route (every workflow and agent layer) use the
Orchestrator model from Settings with ``ORCHESTRATOR_REASONING_EFFORT`` and
``ORCHESTRATOR_FALLBACK_MODEL`` (``app/config.py``).

Override per role on the Settings page, or from the environment:
``ROUTE_SPEC_AUTHOR_MODEL=...``, ``ROUTE_SPEC_AUTHOR_EFFORT=high|medium|low|none|omit``,
``ROUTE_SPEC_AUTHOR_TIMEOUT_MS=...``. A Settings-page value wins.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from typing import Optional

logger = logging.getLogger(__name__)

MEDIUM = "mistral-medium-2604"
LARGE = "mistral-large-4"
LIGHT = "mistral-small-2603"

#: Long enough for the large model to finish when it is chosen or falls in.
LONG_TIMEOUT_MS = 1_800_000


def other_model(model: Optional[str], fallback: Optional[str]) -> Optional[str]:
    """``fallback``, unless it is ``model`` itself — then the other of the two defaults.

    A deployment that sets its primary to what used to be the fallback (or the
    reverse) must still have a second model to turn to.
    """
    if not fallback or fallback != model:
        return fallback
    return LARGE if model != LARGE else MEDIUM


@dataclass(frozen=True)
class ModelRoute:
    role: str
    model: str
    reasoning_effort: Optional[str] = None
    timeout_ms: int = 120_000
    temperature: Optional[float] = None
    fallback_model: Optional[str] = None


_ROUTES: dict[str, ModelRoute] = {
    # R1 — turn a free-text request into a structured need.
    "need_normalise": ModelRoute("need_normalise", MEDIUM, None, 90_000, None, LARGE),
    # R2 — safety screen against the blocklist.
    "policy_gate": ModelRoute("policy_gate", MEDIUM, None, 90_000, None, LARGE),
    # R3 — does an existing tool/activity already do this?
    "reuse_resolution": ModelRoute("reuse_resolution", MEDIUM, None, 120_000, None, LARGE),
    # R4 — the specification code is generated and tested against.
    "spec_author": ModelRoute("spec_author", MEDIUM, "high", 240_000, None, LARGE),
    # Rebuild from an error: the stored spec revised to do what the user asked.
    "spec_revision": ModelRoute("spec_revision", MEDIUM, "high", 240_000, None, LARGE),
    # Gap decisions made by the chat pipeline (CapabilityGapLayer).
    "capability_gap": ModelRoute("capability_gap", MEDIUM, "high", 180_000, None, LARGE),
    # What a build needs from the user before it starts (build_prereqs).
    "prerequisite_analysis": ModelRoute("prerequisite_analysis", MEDIUM, None, 120_000, None,
                                        LARGE),
    # The workflow's run inputs: fields, types and one coherent worked example.
    "input_schema": ModelRoute("input_schema", MEDIUM, "high", 240_000, None, LARGE),
    # Refine with AI: an instruction → edit operations, and their repair.
    "workflow_revision": ModelRoute("workflow_revision", MEDIUM, "high", LONG_TIMEOUT_MS, None,
                                    LARGE),
    # A workflow step on the user's database: its one SQL statement (db_connections).
    "database_query": ModelRoute("database_query", MEDIUM, "high", LONG_TIMEOUT_MS, None, LARGE),
    # Builder: bind an activity step's parameters to what earlier steps return.
    "argument_wiring": ModelRoute("argument_wiring", MEDIUM, "high", LONG_TIMEOUT_MS, None, LARGE),
    # Transform and decision steps in the expression language, and API step mappings.
    "expression_step": ModelRoute("expression_step", MEDIUM, "high", LONG_TIMEOUT_MS, None, LARGE),
}

#: Routes of the tool/activity code pipeline, and Refine with AI (which can rebuild code).
CODE_ROLES = frozenset({"need_normalise", "policy_gate", "reuse_resolution", "spec_author",
                        "spec_revision", "capability_gap", "workflow_revision"})

#: Model families never used for writing or checking tool and activity code.
EXCLUDED_CODE_MODELS: tuple[str, ...] = ("codestral",)


def _excluded(model: Optional[str]) -> bool:
    low = (model or "").strip().lower()
    return bool(low) and any(low.startswith(p) for p in EXCLUDED_CODE_MODELS)


def _guard_code_route(role: str, route: "ModelRoute", base: "ModelRoute") -> "ModelRoute":
    """Keep Codestral off the code routes, whatever the environment or an old override says."""
    if role not in CODE_ROLES:
        return route
    changes: dict = {}
    if _excluded(route.model):
        logger.warning("Route '%s' is set to %s; code is not written by Codestral — using %s",
                       role, route.model, base.model)
        changes["model"] = base.model
    if _excluded(route.fallback_model):
        logger.warning("Route '%s' fallback %s ignored (Codestral); using %s",
                       role, route.fallback_model, base.fallback_model)
        changes["fallback_model"] = base.fallback_model
    return replace(route, **changes) if changes else route


_dotenv_cache: dict = {"stamp": None, "values": {}}


def _dotenv(key: str) -> Optional[str]:
    """``key`` from the ``.env`` file the settings read, or None.

    Route overrides are not fields of ``Settings``, so pydantic never loads them
    from ``.env``, and nothing else puts ``.env`` into the process environment
    outside Docker (compose passes it as environment variables). Without this, a
    ``ROUTE_*`` line in ``backend/.env`` was silently ignored on a local run.
    Re-read when the file changes.
    """
    from app.config import env_file

    path = env_file()
    if not path:
        return None
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    if _dotenv_cache["stamp"] != stamp:
        from dotenv import dotenv_values

        _dotenv_cache["values"] = dict(dotenv_values(path))
        _dotenv_cache["stamp"] = stamp
    return _dotenv_cache["values"].get(key)


def _env(role: str, field: str) -> Optional[str]:
    key = f"ROUTE_{role.upper()}_{field}"
    # The Settings page wins over the environment, which wins over .env.
    from app.app_settings.store import override

    saved = override(key)
    if saved is not None:
        return saved
    value = os.environ.get(key)
    if value is None:
        value = _dotenv(key)
    return value.strip() if value and value.strip() else None


def route_for(role: str) -> ModelRoute:
    base = _ROUTES.get(role)
    if base is None:
        raise KeyError(f"No model route for role '{role}'")
    overrides: dict = {}
    if (model := _env(role, "MODEL")):
        overrides["model"] = model
    if (effort := _env(role, "EFFORT")):
        overrides["reasoning_effort"] = None if effort.lower() == "omit" else effort
    if (timeout := _env(role, "TIMEOUT_MS")):
        overrides["timeout_ms"] = int(timeout)
    if (fallback := _env(role, "FALLBACK")):
        overrides["fallback_model"] = None if fallback.lower() == "none" else fallback
    route = replace(base, **overrides) if overrides else base
    route = _guard_code_route(role, route, base)
    if route.fallback_model and route.fallback_model == route.model:
        route = replace(route, fallback_model=other_model(route.model, route.fallback_model))
    return route


def all_routes() -> dict[str, ModelRoute]:
    return {role: route_for(role) for role in _ROUTES}


def extract_text(content) -> str:
    """The answer text of a message, skipping reasoning ("thinking") chunks.

    With ``reasoning_effort`` set the SDK returns a list of chunks rather than
    a string; treating that list as the answer breaks JSON parsing.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for chunk in content:
            kind = getattr(chunk, "type", None) or (chunk.get("type") if isinstance(chunk, dict) else None)
            if kind == "thinking":
                continue
            text = getattr(chunk, "text", None)
            if text is None and isinstance(chunk, dict):
                text = chunk.get("text")
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return str(content)
