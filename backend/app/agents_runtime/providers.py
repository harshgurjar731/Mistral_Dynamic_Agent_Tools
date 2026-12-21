"""Model providers for agents: Mistral, and OpenAI / Anthropic through the Agents SDK.

Mistral 2.0 plan, tasks 4.6–4.8. A model is named in one list
(``AGENT_MODEL_CHOICES``); a provider prefix says whose it is:

    mistral-medium-latest          Mistral (no prefix)
    openai:gpt-5                   OpenAI
    anthropic:claude-sonnet-4-5    Anthropic

An OpenAI or Anthropic model is offered only when the workspace's vault holds
that provider's key (``OPENAI_API_KEY`` / ``ANTHROPIC_API_KEY``, Settings →
Vault), and an agent on one always runs on the ``sdk`` runtime: Mistral's
``/v1/agents`` hosts Mistral models only.

Keys never go into the process environment under their usual names. The SDK
reads a key from an environment variable an agent names, so each workspace's
key gets its own variable (``APP_WORKSPACE_<PROVIDER>_KEY_<fingerprint>``);
concurrent runs for different workspaces cannot see each other's key, and the
worker supervisor strips them (``SECRET_ENV_PREFIXES``) from the
environments it hands to child processes.
"""

from __future__ import annotations

import hashlib
import logging
import os
from typing import Any, Optional

from app.agents_runtime.base import MISTRAL, PROVIDERS, RuntimeUnavailable

logger = logging.getLogger(__name__)

#: The vault entry holding each non-Mistral provider's key.
PROVIDER_KEYS: dict[str, str] = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
#: The vault consumer name provider keys are released to (a vault entry may
#: restrict its consumers; ``agents`` or ``agents*`` admits these).
CONSUMER = "agents"
#: Prefixes of the per-workspace key variables (stripped from child processes).
SECRET_ENV_PREFIXES = ("APP_WORKSPACE_MISTRAL_KEY_", "APP_WORKSPACE_OPENAI_KEY_",
                       "APP_WORKSPACE_ANTHROPIC_KEY_")
#: Providers whose models accept a temperature through the SDK.
_TEMPERATURE = {MISTRAL, "openai"}


def split_model(model: Optional[str]) -> tuple[str, str]:
    """``"openai:gpt-5"`` → ``("openai", "gpt-5")``; an unprefixed name is Mistral's."""
    text = str(model or "").strip()
    head, sep, rest = text.partition(":")
    if sep and head.lower() in PROVIDERS and rest:
        return head.lower(), rest.strip()
    return MISTRAL, text


def join_model(provider: str, model: str) -> str:
    """The list form: Mistral models bare, others prefixed."""
    provider = (provider or MISTRAL).lower()
    return model if provider == MISTRAL else f"{provider}:{model}"


def is_external(model: Optional[str]) -> bool:
    return split_model(model)[0] != MISTRAL


def key_status(provider: str) -> dict:
    """``{"provider", "secret", "usable", "reason"}`` — without reading the key."""
    provider = (provider or MISTRAL).lower()
    if provider == MISTRAL:
        return {"provider": MISTRAL, "secret": None, "usable": True, "reason": "ok"}
    name = PROVIDER_KEYS.get(provider)
    if not name:
        return {"provider": provider, "secret": None, "usable": False, "reason": "unknown_provider"}
    try:
        from app.vault import store as vault

        status = vault.status([name], consumer=CONSUMER).get(name) or {}
    except Exception as e:  # noqa: BLE001 — no vault: no external providers
        logger.debug("Vault status for %s unavailable: %s", name, e)
        status = {"usable": False, "reason": "unavailable"}
    return {"provider": provider, "secret": name, "usable": bool(status.get("usable")),
            "reason": status.get("reason") or ("ok" if status.get("usable") else "missing")}


def available(provider: str) -> bool:
    return key_status(provider)["usable"]


def available_providers() -> list[str]:
    return [p for p in PROVIDERS if available(p)]


def usable_choices(choices: list[str]) -> list[str]:
    """``choices`` without the models of providers this workspace has no key for."""
    ok: dict[str, bool] = {}
    out = []
    for choice in choices:
        provider, _ = split_model(choice)
        if provider not in ok:
            ok[provider] = available(provider)
        if ok[provider]:
            out.append(choice)
    return out


def describe() -> list[dict]:
    """Every provider, its vault entry and whether this workspace can use it."""
    return [key_status(p) for p in PROVIDERS]


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12].upper()


def key_env_var(provider: str) -> str:
    """The environment variable holding this workspace's key for ``provider``.

    Mistral's is the calling workspace's Mistral key (``sdk._key_env_var``);
    another provider's comes from the vault. Raises :class:`RuntimeUnavailable`
    when the vault cannot supply it.
    """
    provider = (provider or MISTRAL).lower()
    if provider == MISTRAL:
        from app.agents_runtime.sdk import _key_env_var

        return _key_env_var()
    name = PROVIDER_KEYS.get(provider)
    if not name:
        raise RuntimeUnavailable(f"Unknown model provider '{provider}'")
    from app.vault import store as vault

    resolution = vault.resolve([name], consumer=CONSUMER)
    value = resolution.values.get(name)
    if not value:
        reason = resolution.problems.get(name, "missing")
        raise RuntimeUnavailable(f"No {provider} key: add {name} to this workspace's vault "
                                 f"(Settings → Vault) — it is {reason}")
    var = f"APP_WORKSPACE_{provider.upper()}_KEY_{_fingerprint(value)}"
    if os.environ.get(var) != value:
        os.environ[var] = value
    return var


def completion_config(provider: str, model: str, temperature: Optional[float] = None) -> Any:
    """The Agents SDK completion config for one model of one provider."""
    provider = (provider or MISTRAL).lower()
    from mistralai.vibe.harness.runtime.completion import config as sdk_config

    kwargs: dict[str, Any] = {"model": model, "api_key_env_var": key_env_var(provider)}
    if temperature is not None and provider in _TEMPERATURE:
        kwargs["temperature"] = temperature
    if provider == MISTRAL:
        # The calling workspace's Mistral environment. Left unset for the
        # public URL, so a gateway the SDK is configured with still applies.
        from app.dependencies import PUBLIC_MISTRAL_URL, current_mistral_base_url

        base = current_mistral_base_url()
        if base and base != PUBLIC_MISTRAL_URL:
            kwargs["base_url"] = base
        return sdk_config.MistralCompletionConfig(**kwargs)
    if provider == "openai":
        return sdk_config.OpenAICompletionConfig(**kwargs)
    if provider == "anthropic":
        # Anthropic takes no temperature through the SDK.
        return sdk_config.AnthropicCompletionConfig(**kwargs)
    raise RuntimeUnavailable(f"Unknown model provider '{provider}'")


def fallback_model(model: str) -> Optional[str]:
    """The model an SDK agent on ``model`` falls back to (task 4.8), in list form.

    ``AGENT_FALLBACK_MODEL`` may name any model of the list, another provider's
    included; it is used only when that provider's key is in the vault.
    """
    from app.config import settings

    wanted = str(getattr(settings, "AGENT_FALLBACK_MODEL", "") or "").strip()
    if wanted.lower() in ("", "none", "off") or wanted == model:
        return None
    provider, _ = split_model(wanted)
    return wanted if available(provider) else None
