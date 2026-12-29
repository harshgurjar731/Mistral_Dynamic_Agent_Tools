"""
Credentials for a call (design §4.10).

The connection's ``secret_name`` is resolved from the vault per call, as the
consumer ``gateway:<CONNECTION>``, and kept in memory for
``GATEWAY_SECRET_CACHE_SECONDS``. When the vault does not supply it and
``VAULT_ENV_FALLBACK`` is on, the process environment does (a deployment
package's ``.env``). After an ``auth_error`` the caller drops the cached value
(:func:`drop`) and tries once more, which covers a rotated password.

The value never leaves this module except inside a :class:`Secret`.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional

from app.auth.context import acting_for
from app.gateway.adapters.base import Secret

logger = logging.getLogger(__name__)

_cache: dict[tuple, tuple[str, float]] = {}
_lock = threading.Lock()


def _ttl() -> float:
    from app.config import settings

    return float(getattr(settings, "GATEWAY_SECRET_CACHE_SECONDS", 60) or 0)


def _env_fallback() -> bool:
    from app.config import settings

    return bool(getattr(settings, "VAULT_ENV_FALLBACK", True))


def _owner(conn) -> Optional[str]:
    return getattr(conn, "workspace_id", None)


def _key(conn, workspace_id: Optional[str]) -> tuple:
    """Two workspaces may name their entries alike: without a caller's workspace, the connection's."""
    return (workspace_id or _owner(conn), conn.secret_name)


def resolve(conn, *, workspace_id: Optional[str], actor: str) -> tuple[Optional[Secret], str]:
    """``(secret, "")``, or ``(None, why)`` naming the vault entry and what to do."""
    name = conn.secret_name
    if not name:
        return None, f"Connection {conn.name} names no vault entry."
    key = _key(conn, workspace_id)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[1] > now:
            return Secret(name, hit[0]), ""
    problem = "missing"
    value: Optional[str] = None
    try:
        from app.vault import store as vault

        with acting_for(_owner(conn)):
            resolved = vault.resolve([name], consumer=f"gateway:{conn.name}", actor=actor)
        value = resolved.values.get(name)
        problem = resolved.problems.get(name, problem)
    except Exception as e:  # noqa: BLE001 — fall through to the environment
        logger.debug("Vault resolution of %s failed: %s", name, type(e).__name__)
    if not value and _env_fallback():
        value = os.environ.get(name) or None
    if not value:
        why = {"missing": "is not in the vault" + (" or the environment" if _env_fallback() else ""),
               "disabled": "is disabled in the vault", "expired": "has expired in the vault",
               "denied": f"does not allow the consumer gateway:{conn.name} (its allowed consumers)",
               "error": "could not be decrypted"}.get(problem, "is not available")
        return None, (f"{name} {why}. Add it in Settings → Vault (or connect the database again "
                      f"on the Databases page) and run again.")
    ttl = _ttl()
    if ttl > 0:
        with _lock:
            _cache[key] = (value, now + ttl)
    return Secret(name, value), ""


def drop(conn, *, workspace_id: Optional[str]) -> None:
    with _lock:
        _cache.pop(_key(conn, workspace_id), None)


def clear() -> None:
    with _lock:
        _cache.clear()
