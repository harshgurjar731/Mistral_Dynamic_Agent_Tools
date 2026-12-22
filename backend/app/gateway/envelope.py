"""
Result and error envelopes, and the types adapters return (design §4.5, §4.7.2, A.3).

Every gateway call ends in one envelope, a plain dict that is also the
activity envelope the workflow engine already reads (``status``, ``data``,
``error_type``, ``message``):

    success  {"status": "success", "data", "source", "provenance", "truncated",
              "effects", "idempotent_replay", "cost"}
    error    {"status": "error", "error_type", "message", "detail", "retryable",
              "provenance"}

``error_type`` is one of :data:`ERROR_TYPES`; nothing else is ever returned.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

#: The closed set of error types (design Appendix A.3), with whether a retry
#: can help by default. An adapter may still mark one call retryable or not.
ERROR_TYPES: dict[str, bool] = {
    "validation_error": False,
    "not_permitted": False,
    "not_found": False,
    "conflict": False,
    "auth_error": False,
    "configuration_error": False,
    "rate_limited": True,
    "timeout": True,
    "network_error": True,
    "upstream_error": True,
    "output_contract_error": False,
    "limit_exceeded": False,
    "replay_miss": False,
    "copy_unavailable": False,
    "simulated_only": False,
    "dependency_error": False,
    "internal_error": True,
}

#: Where a result's data came from, strongest first (design §4.7.3).
PROVENANCE = ("live", "copy", "replay", "simulated")


@dataclass
class Effect:
    """What one write changed: ``{"entity", "action", "keys", "count"}``."""

    entity: str
    action: str                      # insert | update | delete | send | publish | put
    keys: dict = field(default_factory=dict)
    count: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Cost:
    calls: int = 1
    rows: int = 0
    bytes: int = 0
    ms: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AdapterResult:
    """What an adapter returns for one operation (design §4.5)."""

    ok: bool
    data: Any = None
    error_type: Optional[str] = None
    message: str = ""
    detail: Any = None
    retryable: Optional[bool] = None
    retry_after_ms: Optional[int] = None
    rows_affected: Optional[int] = None
    truncated: bool = False
    effects: list = field(default_factory=list)       # list[Effect]
    cost: Cost = field(default_factory=Cost)

    @classmethod
    def error(cls, error_type: str, message: str, *, detail: Any = None,
              retryable: Optional[bool] = None, retry_after_ms: Optional[int] = None) -> "AdapterResult":
        return cls(ok=False, error_type=error_type, message=message, detail=detail,
                   retryable=retryable, retry_after_ms=retry_after_ms)


def is_retryable(error_type: str, explicit: Optional[bool] = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return ERROR_TYPES.get(error_type, False)


def error(error_type: str, message: str, *, detail: Any = None, retryable: Optional[bool] = None,
          retry_after_ms: Optional[int] = None, provenance: str = "live") -> dict:
    """An error envelope. An unknown ``error_type`` becomes ``internal_error``,
    so callers can rely on the closed set."""
    if error_type not in ERROR_TYPES:
        error_type = "internal_error"
    out = {"status": "error", "error_type": error_type, "message": str(message or error_type),
           "detail": detail, "retryable": is_retryable(error_type, retryable),
           "provenance": provenance}
    if retry_after_ms is not None:
        out["retry_after_ms"] = int(retry_after_ms)
    return out


def success(data: Any, *, source: str, provenance: str = "live", truncated: bool = False,
            effects: Optional[list] = None, idempotent_replay: bool = False,
            cost: Optional[Cost] = None) -> dict:
    return {"status": "success", "data": data, "source": source, "provenance": provenance,
            "truncated": bool(truncated),
            "effects": [e.to_dict() if isinstance(e, Effect) else e for e in effects or []],
            "idempotent_replay": bool(idempotent_replay),
            "cost": (cost or Cost()).to_dict()}


def from_result(result: AdapterResult, *, source: str, provenance: str) -> dict:
    if result.ok:
        return success(result.data, source=source, provenance=provenance,
                       truncated=result.truncated, effects=result.effects, cost=result.cost)
    return error(result.error_type or "internal_error", result.message, detail=result.detail,
                 retryable=result.retryable, retry_after_ms=result.retry_after_ms,
                 provenance=provenance)


class GatewayInternalError(RuntimeError):
    """A defect in the gateway itself — the only exception :func:`invoke` raises."""


class GatewayUsageError(RuntimeError):
    """The gateway was called the wrong way (``invoke_sync`` inside an event loop)."""
