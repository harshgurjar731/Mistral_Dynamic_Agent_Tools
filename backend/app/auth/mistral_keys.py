"""
Mistral API keys for workspaces: checking, fingerprinting and encrypting them.

Mistral has no endpoint that says which workspace a key belongs to or who owns
it. All it can tell us is whether a key works, so that is what "verified"
means here: ``GET /v1/models`` answered 200. To confirm that a replacement key
belongs to the *same* Mistral workspace, ``same_workspace`` looks up an agent
the old key can see with the new key — agent ids are visible only inside their
own Mistral workspace.

Mistral runs more than one environment (serverless, development), each at its
own base URL, and a key is only valid at the one it was issued for. So every
workspace stores the base URL its key is used at, chosen when it is created:
:data:`ENVIRONMENTS` lists the choices, prefilled from the platform settings.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

import httpx

from app.config import settings
from app.vault import crypto

logger = logging.getLogger(__name__)

_TIMEOUT = 12.0


@dataclass
class KeyCheck:
    ok: bool
    #: valid | invalid | unreachable | rate_limited | error
    status: str
    message: str
    models: int = 0


#: Mistral's public endpoint: the fallback when nothing else is configured.
DEFAULT_BASE_URL = "https://api.mistral.ai"

#: The Mistral environments a workspace can be on, and the setting holding the
#: URL each is prefilled with. ``custom`` is any other URL (a proxy, a region).
ENVIRONMENTS: tuple[tuple[str, str, str], ...] = (
    ("serverless", "Serverless", "MISTRAL_SERVERLESS_BASE_URL"),
    ("development", "Development", "MISTRAL_DEVELOPMENT_BASE_URL"),
)
ENVIRONMENT_IDS = tuple(e[0] for e in ENVIRONMENTS) + ("custom",)


class BadBaseUrl(ValueError):
    """A base URL that cannot be used to reach Mistral."""


def platform_base_url() -> str:
    """The platform key's endpoint (``MISTRAL_API_BASE_URL``)."""
    return (getattr(settings, "MISTRAL_API_BASE_URL", "") or DEFAULT_BASE_URL).strip().rstrip("/")


def suggested_url(environment: str) -> str:
    """The URL a new workspace on ``environment`` is prefilled with ("" when unset)."""
    for env_id, _label, setting in ENVIRONMENTS:
        if env_id == environment:
            return (getattr(settings, setting, "") or "").strip().rstrip("/")
    return ""


def environments() -> list[dict]:
    """The environment choices of the new-workspace form, with their suggested URLs."""
    return [{"id": env_id, "label": label, "suggested_url": suggested_url(env_id),
             "setting": setting} for env_id, label, setting in ENVIRONMENTS]


def normalise_base_url(url: str) -> str:
    """``url`` as stored: scheme and host, no trailing slash and no ``/v1``.

    Raises :class:`BadBaseUrl` when it is not an http(s) URL with a host. Plain
    http is accepted only for a local address (a proxy on this machine), since
    the workspace's key travels in every request.
    """
    url = (url or "").strip().strip('"').strip("'").rstrip("/")
    if not url:
        raise BadBaseUrl("Enter the base URL of the workspace's Mistral environment.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BadBaseUrl("The base URL must start with https:// and name a host, "
                         "for example https://api.mistral.ai.")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise BadBaseUrl("The base URL must not contain a query, a fragment or credentials.")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise BadBaseUrl("Use https:// — the workspace's API key is sent with every request.")
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return f"{parts.scheme}://{parts.netloc}{path}"


def environment_of(base_url: str) -> str:
    """Which environment's suggested URL ``base_url`` is, else ``custom``."""
    for env_id, _label, _setting in ENVIRONMENTS:
        if suggested_url(env_id) and suggested_url(env_id) == (base_url or "").rstrip("/"):
            return env_id
    return "custom"


def _base(base_url: Optional[str] = None) -> str:
    return (base_url or platform_base_url()).rstrip("/")


def normalise(key: str) -> str:
    return (key or "").strip().strip('"').strip("'")


def fingerprint(key: str) -> str:
    return hashlib.sha256(normalise(key).encode()).hexdigest()


def hint(key: str) -> str:
    key = normalise(key)
    return f"••••{key[-4:]}" if len(key) >= 8 else "••••"


def verify(key: str, base_url: Optional[str] = None) -> KeyCheck:
    """Does Mistral, at ``base_url`` (default: the platform's), accept this key? Never raises."""
    key = normalise(key)
    if len(key) < 16 or any(c.isspace() for c in key):
        return KeyCheck(False, "invalid", "That does not look like a Mistral API key.")
    base = _base(base_url)
    try:
        r = httpx.get(f"{base}/v1/models", headers={"Authorization": f"Bearer {key}"},
                      timeout=_TIMEOUT)
    except httpx.HTTPError as e:
        logger.warning("Mistral key check could not reach %s: %s", base, e)
        return KeyCheck(False, "unreachable", f"Mistral could not be reached at {base}. Check "
                                              "the base URL, or try again shortly.")
    if r.status_code == 404:
        return KeyCheck(False, "error", f"{base} has no Mistral API (/v1/models answered 404). "
                                        "Check the base URL.")
    if r.status_code == 200:
        try:
            count = len((r.json() or {}).get("data") or [])
        except ValueError:
            count = 0
        return KeyCheck(True, "valid", f"Key accepted by Mistral ({count} models available).", count)
    if r.status_code in (401, 403):
        return KeyCheck(False, "invalid", f"Mistral at {base} rejected this key (it is wrong, "
                                          "revoked or expired, or belongs to another environment).")
    if r.status_code == 429:
        return KeyCheck(False, "rate_limited", "Mistral is rate limiting this key. Try again in a minute.")
    return KeyCheck(False, "error", f"Mistral answered {r.status_code}. Try again shortly.")


def same_workspace(old_key: str, new_key: str, base_url: Optional[str] = None) -> Optional[bool]:
    """True/False when it can be told, None when the old key sees no agent."""
    try:
        # Cursor listing: the page-numbered GET /v1/agents is deprecated.
        r = httpx.get(f"{_base(base_url)}/v1/agents/pages", params={"page_size": 1},
                      headers={"Authorization": f"Bearer {normalise(old_key)}"}, timeout=_TIMEOUT)
        if r.status_code != 200:
            return None
        data = r.json()
        items = data if isinstance(data, list) else (data.get("data") or data.get("items") or [])
        if not items:
            return None
        agent_id = items[0].get("id")
        if not agent_id:
            return None
        r2 = httpx.get(f"{_base(base_url)}/v1/agents/{agent_id}",
                       headers={"Authorization": f"Bearer {normalise(new_key)}"}, timeout=_TIMEOUT)
        if r2.status_code == 200:
            return True
        if r2.status_code in (404, 403):
            return False
        return None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


def _entry(workspace_id: str) -> str:
    return f"workspace-key:{workspace_id}"


def encrypt(key: str, *, workspace_id: str, version: int) -> str:
    return crypto.encrypt(normalise(key), entry_id=_entry(workspace_id), version=version)


def decrypt(ciphertext: str, *, workspace_id: str) -> str:
    return crypto.decrypt(ciphertext, entry_id=_entry(workspace_id))
