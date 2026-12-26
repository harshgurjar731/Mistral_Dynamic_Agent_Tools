"""
Run tokens (design §4.7.1).

A run token is what code in the runner shows the gateway: an HS256 JWT whose
claims say which workspace, workflow, run and step it acts for, in which mode,
on which copy or recording set, and which operations it may call (the grant).
The gateway server builds the call context from the claims only — nothing in a
request body can widen them.

Keys come from the environment, never from a settings row:

    GATEWAY_TOKEN_KEY            signs new tokens and verifies
    GATEWAY_TOKEN_KEY_PREVIOUS   also verifies, during a key rotation

Without ``GATEWAY_TOKEN_KEY`` a random key is made for this process (logged
once): tokens then stop working when the process restarts, which is fine on a
developer machine and wrong in production, where the key must be set.

Standard library only (``hmac``), so the backend needs no JWT package.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Seconds a token outlives its step's deadline (design: ``exp`` = deadline + 60 s).
GRACE_SECONDS = 60
#: The longest a token may live, whatever the caller asks (synthesis tests run for minutes).
MAX_TTL_SECONDS = 3600

_lock = threading.Lock()
_ephemeral: Optional[bytes] = None


class TokenError(Exception):
    """The token is missing, malformed, expired or not signed by a known key."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except (ValueError, TypeError) as e:
        raise TokenError("The token is malformed.") from e


def _keys() -> list[bytes]:
    """Verification keys, signing key first."""
    global _ephemeral
    from app.config import settings

    # The process environment, else backend/.env (read by settings).
    keys = [os.environ.get(name) or str(getattr(settings, name, "") or "")
            for name in ("GATEWAY_TOKEN_KEY", "GATEWAY_TOKEN_KEY_PREVIOUS")]
    found = [k.encode("utf-8") for k in keys if k]
    if found:
        return found
    with _lock:
        if _ephemeral is None:
            _ephemeral = secrets.token_bytes(32)
            logger.warning("GATEWAY_TOKEN_KEY is not set: run tokens are signed with a key made for this "
                           "process and stop working when it restarts. Set it in production.")
        return [_ephemeral]


def _sign(signing_input: bytes, key: bytes) -> str:
    return _b64(hmac.new(key, signing_input, hashlib.sha256).digest())


def mint(claims: dict, *, ttl_seconds: int = 300) -> str:
    """A signed token carrying ``claims`` plus ``iat``, ``exp`` and ``jti``."""
    now = int(time.time())
    ttl = max(1, min(int(ttl_seconds), MAX_TTL_SECONDS))
    body = {**claims, "iat": now, "exp": now + ttl, "jti": uuid.uuid4().hex}
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True, default=str).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    return f"{header}.{payload}.{_sign(signing_input, _keys()[0])}"


def verify(token: str, *, now: Optional[float] = None) -> dict:
    """The claims of a valid token; raises :class:`TokenError` otherwise."""
    if not token or token.count(".") != 2:
        raise TokenError("The token is malformed.")
    header_b64, payload_b64, signature = token.split(".")
    try:
        header = json.loads(_unb64(header_b64))
    except ValueError as e:
        raise TokenError("The token is malformed.") from e
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise TokenError("The token's algorithm is not accepted.")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    if not any(hmac.compare_digest(signature, _sign(signing_input, key)) for key in _keys()):
        raise TokenError("The token's signature is not valid.")
    try:
        claims = json.loads(_unb64(payload_b64))
    except ValueError as e:
        raise TokenError("The token is malformed.") from e
    if not isinstance(claims, dict):
        raise TokenError("The token is malformed.")
    if float(claims.get("exp") or 0) < (now if now is not None else time.time()):
        raise TokenError("The token has expired.")
    return claims


def peek(token: str) -> dict:
    """The claims without checking the signature — for display only, never for a decision."""
    try:
        return json.loads(_unb64(token.split(".")[1]))
    except (IndexError, ValueError, TokenError):
        return {}


# ── Run tokens ────────────────────────────────────────────────────────────


def for_call(ctx, operations: dict[str, str], *, ttl_seconds: Optional[int] = None,
             as_of: Optional[str] = None, limits: Optional[dict] = None) -> str:
    """A run token for code acting in ``ctx``, granted ``operations`` (``{ref: effect}``).

    The token's lifetime is the context's remaining deadline plus the grace,
    unless ``ttl_seconds`` says otherwise (synthesis tests).
    """
    from app.gateway.context import Mode

    mode = ctx.mode.value if isinstance(ctx.mode, Mode) else str(ctx.mode)
    claims: dict[str, Any] = {
        "ws": ctx.workspace_id, "wf": ctx.workflow, "ver": ctx.version, "run": ctx.run_id,
        "step": ctx.step_id, "attempt": ctx.attempt, "mode": mode, "copy": ctx.copy_id,
        "rec": ctx.recording_set, "actor": ctx.actor, "grant": dict(sorted(operations.items())),
        "grant_id": ctx.grant_id or f"g_{uuid.uuid4().hex[:12]}",
    }
    if ctx.ledger_run_id:
        claims.update({"ledger": ctx.ledger_run_id, "resumed": ctx.resumed_at})
    if as_of:
        claims["as_of"] = as_of
    if limits:
        claims["limits"] = limits
    ttl = ttl_seconds if ttl_seconds is not None else ctx.remaining_ms() // 1000 + GRACE_SECONDS
    return mint(claims, ttl_seconds=ttl)


def context_from_claims(claims: dict, *, deadline_ms: Optional[int] = None):
    """The call context and grant a token stands for. ``deadline_ms`` may only
    shorten the token's own deadline."""
    from app.gateway.context import CallContext, Mode, now_ms
    from app.gateway.policy import DEFAULT_LIMITS, Grant

    try:
        mode = Mode(str(claims.get("mode") or "live"))
    except ValueError as e:
        raise TokenError(f"The token names an unknown mode '{claims.get('mode')}'.") from e
    token_deadline = int(float(claims.get("exp") or 0) * 1000) - GRACE_SECONDS * 1000
    deadline = max(token_deadline, now_ms() + 1000)
    if deadline_ms:
        deadline = min(deadline, int(deadline_ms))
    grant_ops = claims.get("grant") or {}
    if not isinstance(grant_ops, dict):
        raise TokenError("The token's grant is malformed.")
    ctx = CallContext(
        workspace_id=claims.get("ws"), workflow=claims.get("wf"), version=claims.get("ver"),
        run_id=claims.get("run"), step_id=claims.get("step"), attempt=int(claims.get("attempt") or 1),
        mode=mode, copy_id=claims.get("copy"), recording_set=claims.get("rec"),
        grant_id=claims.get("grant_id"), actor=str(claims.get("actor") or "workflow"),
        deadline_ms=deadline, trace_id=str(claims.get("jti") or ""),
        ledger_run_id=claims.get("ledger"), resumed_at=claims.get("resumed"),
    )
    grant = Grant(grant_id=str(claims.get("grant_id") or ""), operations=sorted(grant_ops),
                  limits={**DEFAULT_LIMITS, **(claims.get("limits") or {})},
                  modes=[mode.value], workflow=ctx.workflow, step_id=ctx.step_id)
    return ctx, grant
