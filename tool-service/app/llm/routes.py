"""
Model routing — which Mistral model does which job.

Choice of model
---------------
Measured, on the same specification-writing job with checked arithmetic:
``mistral-large-4`` took 140 s (low effort) to 191 s (medium) and on real build
prompts did not answer inside a 5-minute timeout; ``mistral-medium-2604``
(Medium 3.5, reasoning) took 16 s at ``reasoning_effort="high"`` with the same
correct result. Six small activities took 70 minutes to build on the large
model, nearly all of it waiting. Every generated module is also *tested* against
its specification and repaired, so what a code job needs is a model that
reasons and answers — every code job runs on ``mistral-medium-2604`` at high
effort.

``mistral-large-4`` is the fallback: a different model, so an outage of one is
not an outage of both. A model that answers slowly is raced against the other
and then skipped for a while (``app/llm/speed.py``), whatever is configured.

Dated or versioned IDs are pinned rather than ``-latest`` aliases. The aliases
are repointed without notice, and a silent model change is exactly what the
evaluation set in ``evals/`` exists to catch before it reaches production.

Reasoning effort
----------------
Measured, not assumed: ``mistral-large-4`` accepts ``"low"``, ``"medium"`` and
``"high"`` and rejects ``"none"``; ``mistral-medium-2604`` accepts ``"high"`` and
``"none"``; ``mistral-large-2512`` accepts none at all ("not enabled"). The
client drops the parameter and retries whenever a model rejects it, so a route
can be pointed at any of them from the Settings page.

Every field is overridable per role on the backend's Settings page or from the
environment, e.g. ``ROUTE_CODEGEN_MODEL=mistral-large-2512`` or
``ROUTE_ARBITER_EFFORT=omit``. A Settings-page value wins.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from typing import Optional

logger = logging.getLogger(__name__)

PRIMARY = "mistral-medium-2604"
FALLBACK = "mistral-large-4"
LIGHT = "mistral-small-2603"


def other_model(model: Optional[str], fallback: Optional[str]) -> Optional[str]:
    """``fallback``, unless it is ``model`` itself — then the other of the two defaults."""
    if not fallback or fallback != model:
        return fallback
    return FALLBACK if model != FALLBACK else PRIMARY


@dataclass(frozen=True)
class ModelRoute:
    """How one job is sent to a model."""

    role: str
    model: str
    reasoning_effort: Optional[str] = None  # "high" | "medium" | "low" | "none" | None (omit)
    temperature: Optional[float] = None
    timeout_ms: int = 180_000
    max_tokens: Optional[int] = None
    fallback_model: Optional[str] = None


#: The routing table. Keys are roles; see the module docstring for the choices.
_ROUTES: dict[str, ModelRoute] = {
    # G4 — first generation of a candidate.
    "codegen": ModelRoute("codegen", PRIMARY, "high", timeout_ms=240_000,
                          fallback_model=FALLBACK),
    # G6 — repair from a targeted diagnostic.
    "repair": ModelRoute("repair", PRIMARY, "high", timeout_ms=240_000,
                         fallback_model=FALLBACK),
    # G6 — fresh restart after the same failure repeats. Same model with a
    # clean context: the conversation, not the model, is what has stalled.
    "codegen_fresh": ModelRoute("codegen_fresh", PRIMARY, "high", timeout_ms=240_000,
                                fallback_model=FALLBACK),
    # G3 — realistic extra test inputs.
    # Realistic inputs decide what the code is held to, so they are reasoned
    # out rather than sampled quickly.
    "testplan": ModelRoute("testplan", PRIMARY, "high", timeout_ms=120_000,
                           fallback_model=FALLBACK),
    # G7 — blind recomputation of an activity example's expected output.
    "arbiter": ModelRoute("arbiter", PRIMARY, "high", timeout_ms=180_000,
                          fallback_model=FALLBACK),
    # V9 — a second reading of passing code. The other model than the one that
    # wrote it, so the two do not share a blind spot.
    "review": ModelRoute("review", FALLBACK, "high", timeout_ms=180_000, fallback_model=PRIMARY),
    # Runtime — optional, clearly-labelled degraded answer for a failed tool.
    "runtime_fallback": ModelRoute("runtime_fallback", LIGHT, "none",
                                   temperature=0.2, timeout_ms=60_000),
}

#: Routes that write, repair, test or arbitrate code.
CODE_ROLES = frozenset({"codegen", "repair", "codegen_fresh", "testplan", "arbiter", "review"})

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
    from ``.env``. In Docker, compose passes ``.env`` as environment variables;
    run directly (uvicorn), a ``ROUTE_*`` line in ``.env`` was silently ignored.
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
    # The backend's Settings page wins over the environment, which wins over .env.
    from app.runtime_settings import override

    saved = override(key)
    if saved is not None:
        return saved
    value = os.environ.get(key)
    if value is None:
        value = _dotenv(key)
    return value.strip() if value and value.strip() else None


def route_for(role: str) -> ModelRoute:
    """The route for ``role``, with any environment overrides applied."""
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
    return _guard_code_route(role, route, base)


def all_routes() -> dict[str, ModelRoute]:
    """Every route with overrides applied — for the health/config endpoint."""
    return {role: route_for(role) for role in _ROUTES}
