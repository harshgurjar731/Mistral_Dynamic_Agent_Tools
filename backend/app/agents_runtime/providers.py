"""Model providers for agents: Mistral, and the other providers a workspace can use.

Mistral 2.0 plan, tasks 4.6–4.8. A model is named in one list
(``AGENT_MODEL_CHOICES``); a provider prefix says whose it is:

    mistral-medium-latest          Mistral (no prefix)
    openai:gpt-5                   OpenAI
    anthropic:claude-sonnet-4-5    Anthropic

Another provider's models come from one of two places:

* a **connection** a platform admin made (Settings → AI models,
  ``app.model_providers``): any provider, for the workspaces chosen there. Its
  agents run here as chat completions, which the HTTP transport sends to that
  provider, so files and every provider's own limits are handled the same way;
* a key in the workspace's own vault (``OPENAI_API_KEY`` / ``ANTHROPIC_API_KEY``):
  OpenAI and Anthropic only, on the ``sdk`` runtime when it is installed.

Mistral's ``/v1/agents`` hosts Mistral models only.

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
                       "APP_WORKSPACE_ANTHROPIC_KEY_", "APP_WORKSPACE_OTHER_KEY_")
#: Providers whose models accept a temperature through the SDK.
_TEMPERATURE = {MISTRAL, "openai"}


def split_model(model: Optional[str]) -> tuple[str, str]:
    """``"openai:gpt-5"`` → ``("openai", "gpt-5")``; an unprefixed name is Mistral's."""
    text = str(model or "").strip()
    head, sep, rest = text.partition(":")
    if sep and rest and known(head):
        return head.lower(), rest.strip()
    return MISTRAL, text


def known(provider: str) -> bool:
    """``provider`` is built in, or the prefix of a connection made on the Settings page."""
    provider = (provider or "").lower()
    if provider in PROVIDERS:
        return True
    from app.model_providers import store

    return provider in store.slugs()


def by_completion(provider: Optional[str]) -> bool:
    """Its agents run as chat completions here: it is connected, or there is no Agents SDK."""
    provider = (provider or MISTRAL).lower()
    if provider == MISTRAL:
        return False
    from app.agents_runtime.sdk import sdk_installed
    from app.model_providers import store

    return store.connection(provider) is not None or not sdk_installed()


def keyless(provider: Optional[str]) -> bool:
    """Its connection signs in as the VM's service account: there is no key to hand to the
    Agents SDK, only a token that expires within the hour. Its agents run as completions."""
    from app.model_providers import adapter, store

    row = store.connection((provider or MISTRAL).lower())
    return row is not None and row["kind"] == adapter.VERTEX


def usable(model: Optional[str]) -> bool:
    """The caller's workspace can call ``model`` (a Mistral model always counts as usable)."""
    from app.model_providers import store

    return not store.why_not(str(model or ""))


def join_model(provider: str, model: str) -> str:
    """The list form: Mistral models bare, others prefixed."""
    provider = (provider or MISTRAL).lower()
    return model if provider == MISTRAL else f"{provider}:{model}"


def is_external(model: Optional[str]) -> bool:
    return split_model(model)[0] != MISTRAL


def key_status(provider: str) -> dict:
    """``{"provider", "secret", "usable", "reason"}`` — without reading the key."""
    provider = (provider or MISTRAL).lower()
    from app.model_providers import store

    if provider != MISTRAL and store.connection(provider):
        return {"provider": provider, "secret": PROVIDER_KEYS.get(provider), "usable": True, "reason": "ok"}
    return vault_status(provider)


def vault_status(provider: str) -> dict:
    """:func:`key_status` of a key kept in the workspace's own vault, connections aside."""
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
    """``choices`` without the other providers' models this workspace cannot use."""
    return [c for c in choices if usable(c)]


def describe() -> list[dict]:
    """Every provider, its vault entry and whether this workspace can use it."""
    from app.model_providers import store

    names = list(PROVIDERS) + [c["slug"] for c in store.connected() if c["slug"] not in PROVIDERS]
    return [key_status(p) for p in names]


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
    from app.model_providers import store

    row = store.connection(provider)
    if row and keyless(provider):
        raise RuntimeUnavailable(f"{row['name']} has no key: it signs in as the VM's service account, which the "
                                 "Agents SDK cannot do. Its agents run in the backend")
    if row:
        # A service that needs no key still gets a value: the SDK asks for one.
        return _export(provider, store.key_of(row) or "none")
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
    return _export(provider, value)


def _export(provider: str, value: str) -> str:
    kind = provider if provider in PROVIDER_KEYS else "other"
    var = f"APP_WORKSPACE_{kind.upper()}_KEY_{_fingerprint(value)}"
    if os.environ.get(var) != value:
        os.environ[var] = value
    return var


def completion_config(provider: str, model: str, temperature: Optional[float] = None) -> Any:
    """The Agents SDK completion config for one model of one provider."""
    provider = (provider or MISTRAL).lower()
    from mistralai.vibe.harness.runtime.completion import config as sdk_config

    from app.model_providers import store

    row = store.connection(provider)
    kwargs: dict[str, Any] = {"model": model, "api_key_env_var": key_env_var(provider)}
    if row:
        card = next((m for m in row["models"] if m["id"] == model), {})
        kwargs["base_url"] = row["base_url"]
        if row["kind"] == "anthropic":
            return sdk_config.AnthropicCompletionConfig(**kwargs)
        # Reasoning models refuse a temperature.
        if temperature is not None and not (card.get("capabilities") or {}).get("reasoning"):
            kwargs["temperature"] = temperature
        return sdk_config.OpenAICompletionConfig(**kwargs)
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
    included; it is used only when this workspace can call it.
    """
    from app.config import settings

    wanted = str(getattr(settings, "AGENT_FALLBACK_MODEL", "") or "").strip()
    if wanted.lower() in ("", "none", "off") or wanted == model:
        return None
    return wanted if usable(wanted) else None
