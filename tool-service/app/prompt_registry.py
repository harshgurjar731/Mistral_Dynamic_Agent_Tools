"""
Static synthesis prompts from Mistral's prompts registry (plan task 5.4).

The prompts a synthesis job sends are written in this code base. With
``PROMPT_REGISTRY_ALIAS`` set (for example ``production``), the static ones —
the test-plan and reference-implementation system prompts and the shared
code-writing sections — are read from the registry instead, at that alias, so
they can be edited, tried under ``staging`` and rolled back without a deploy.

Each prompt is a registry prompt named ``tool-service.<key>`` (for example
``tool-service.testplan.system``); ``scripts/publish_prompts.py`` uploads the
built-in texts. The built-in text is always the fallback: with the alias empty
(the default) the registry is never called, and a prompt that is missing, has
no version at the alias, or cannot be fetched gives the built-in text, so the
registry can never stop a build.

Lookups are per workspace key (prompts live in a Mistral workspace) and are
cached for ``TTL_SECONDS``, misses and failures included, so a job's dozens of
prompt reads cost at most one listing and one fetch per prompt every few
minutes.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)

PREFIX = "tool-service."
TTL_SECONDS = 300.0
_TIMEOUT_MS = 10_000

_lock = threading.Lock()
#: (key fingerprint, alias, key) → (expires at, text or None for "use the built-in").
_texts: dict[tuple[str, str, str], tuple[float, Optional[str]]] = {}
#: key fingerprint → (expires at, registry name → prompt id).
_ids: dict[str, tuple[float, dict[str, str]]] = {}


def alias() -> str:
    """The alias in use, or "" when the registry is off."""
    return str(getattr(settings, "PROMPT_REGISTRY_ALIAS", "") or "").strip()


def registry_name(key: str) -> str:
    return f"{PREFIX}{key}"


def clear() -> None:
    """Forget every cached lookup (tests, and after publishing)."""
    with _lock:
        _texts.clear()
        _ids.clear()


def _client():
    from app.llm.client import _client as shared_client

    return shared_client(_TIMEOUT_MS)


def _fingerprint() -> str:
    from app.workspace_key import current_api_key, fingerprint

    return fingerprint(current_api_key())


def prompt_ids(client=None) -> dict[str, str]:
    """Every registry prompt of this service in the caller's workspace: name → id."""
    fp = _fingerprint()
    now = time.monotonic()
    with _lock:
        hit = _ids.get(fp)
        if hit and hit[0] > now:
            return hit[1]
    client = client or _client()
    found: dict[str, str] = {}
    token: Optional[str] = None
    for _ in range(50):  # 50 pages of 100: far more prompts than a workspace holds
        page = client.beta.prompts.list(page_size=100, page_token=token)
        result = getattr(page, "result", page)
        for prompt in getattr(result, "data", None) or []:
            name = getattr(prompt, "name", "") or ""
            if name.startswith(PREFIX):
                found[name] = prompt.id
        token = getattr(result, "next_page_token", None)
        if not token:
            break
    with _lock:
        _ids[fp] = (now + TTL_SECONDS, found)
    return found


def _fetch(key: str, at_alias: str) -> Optional[str]:
    client = _client()
    prompt_id = prompt_ids(client).get(registry_name(key))
    if not prompt_id:
        return None
    prompt = client.beta.prompts.get(prompt_id=prompt_id, alias=at_alias)
    content = getattr(getattr(prompt, "definition", None), "content", None)
    return content if isinstance(content, str) and content.strip() else None


def text(key: str, builtin: str) -> str:
    """The prompt ``key`` at the configured alias, else ``builtin``."""
    at_alias = alias()
    if not at_alias:
        return builtin
    cache_key = (_fingerprint(), at_alias, key)
    now = time.monotonic()
    with _lock:
        hit = _texts.get(cache_key)
    if hit and hit[0] > now:
        return hit[1] if hit[1] is not None else builtin
    try:
        value = _fetch(key, at_alias)
        if value is None:
            logger.info("Prompt %s has no version at alias '%s' — using the built-in text",
                        registry_name(key), at_alias)
    except Exception as e:  # noqa: BLE001 — the built-in text always works
        logger.warning("Prompts registry unavailable for %s@%s (%s: %s) — using the built-in text",
                       registry_name(key), at_alias, type(e).__name__, str(e)[:200])
        value = None
    with _lock:
        _texts[cache_key] = (now + TTL_SECONDS, value)
    return value if value is not None else builtin


def builtin_prompts() -> dict[str, str]:
    """Every registry-backed prompt with its built-in text, by key."""
    from app.synthesis.prompts import common, oracle, testplan

    prompts = {"testplan.system": testplan.SYSTEM, "oracle.system": oracle.SYSTEM}
    for name in common.SHARED_SECTIONS:
        prompts[f"common.{name.lower()}"] = getattr(common, name)
    return prompts


def publish(key: str, content: str, at_alias: str, *, client=None) -> dict:
    """Upload ``content`` as a new version of ``tool-service.<key>`` under ``at_alias``.

    Creates the prompt when the workspace has none of that name. Returns
    ``{"name", "prompt_id", "action": "created" | "versioned"}``.
    """
    client = client or _client()
    name = registry_name(key)
    prompt_id = prompt_ids(client).get(name)
    definition = {"content": content}
    if prompt_id is None:
        created = client.beta.prompts.create(name=name, definition=definition, aliases=[at_alias],
                                             description="Tool Service synthesis prompt "
                                                         "(tool-service/app/prompt_registry.py)")
        clear()
        return {"name": name, "prompt_id": created.id, "action": "created"}
    client.beta.prompts.create_version(prompt_id=prompt_id, definition=definition, aliases=[at_alias])
    clear()
    return {"name": name, "prompt_id": prompt_id, "action": "versioned"}
