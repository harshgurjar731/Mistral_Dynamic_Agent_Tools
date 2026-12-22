"""
Limits, rate limits and circuit breakers (design §4.14).

All state is per process and thread-safe: calls run in worker threads.

* **Concurrency** per connection: ``policy.max_concurrency`` (default 4). A
  call waits for a slot until its deadline, then fails with ``timeout``.
* **Rate** per connection: a token bucket from ``policy.rate_limit``
  (``{"per_second": 5, "burst": 10}``); none when unset. An empty bucket
  fails fast with ``rate_limited`` and ``retry_after_ms``. With
  ``GATEWAY_SHARED_LIMITS`` on, the bucket is a row of ``gateway_rate_buckets``
  in the backend database, so every gateway process draws on the same one
  (the row is locked while it is updated on PostgreSQL).
* **Circuit breaker** per connection: opens after 5 consecutive
  ``network_error``, ``timeout`` or ``upstream_error`` results within 60 s;
  while open, calls fail fast with ``upstream_error`` (retryable); after 30 s
  one trial call is let through (half-open).
* **Calls per step**: ``grant.limits.max_calls`` per (run, step, attempt).
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from typing import Iterator, Optional

from app.database import SessionLocal

DEFAULT_CONCURRENCY = 4
BREAKER_THRESHOLD = 5
BREAKER_WINDOW_S = 60.0
BREAKER_COOLDOWN_S = 30.0
_BREAKER_ERRORS = frozenset({"network_error", "timeout", "upstream_error"})

_lock = threading.Lock()
_semaphores: dict[tuple, tuple[int, threading.BoundedSemaphore]] = {}
_buckets: dict[tuple, list] = {}            # key → [tokens, last_refill]
_breakers: dict[tuple, dict] = {}           # key → {"failures", "first", "opened", "trial"}
_calls: "OrderedDict[tuple, int]" = OrderedDict()
_MAX_TRACKED_STEPS = 10_000


class SlotTimeout(Exception):
    pass


def _key(conn) -> tuple:
    return (conn.workspace_id, conn.name)


@contextmanager
def slot(conn, timeout_s: float) -> Iterator[None]:
    """Hold one of the connection's concurrency slots for the call."""
    size = int((conn.policy or {}).get("max_concurrency") or DEFAULT_CONCURRENCY)
    size = max(1, min(size, 64))
    with _lock:
        held = _semaphores.get(_key(conn))
        if held is None or held[0] != size:
            held = (size, threading.BoundedSemaphore(size))
            _semaphores[_key(conn)] = held
        sem = held[1]
    if not sem.acquire(timeout=max(0.0, timeout_s)):
        raise SlotTimeout()
    try:
        yield
    finally:
        sem.release()


def take_token(conn, *, now: Optional[float] = None) -> int:
    """0 when the call may go now, else milliseconds until a token is free."""
    rate = (conn.policy or {}).get("rate_limit") or {}
    try:
        per_second = float(rate.get("per_second") or 0)
        burst = float(rate.get("burst") or max(1.0, per_second))
    except (TypeError, ValueError):
        return 0
    if per_second <= 0:
        return 0
    if _shared():
        wait = _take_shared(f"{conn.workspace_id or ''}|{conn.name}", per_second, burst,
                            time.time() if now is None else now)
        if wait is not None:
            return wait
    now = time.monotonic() if now is None else now
    with _lock:
        bucket = _buckets.setdefault(_key(conn), [burst, now])
        tokens = min(burst, bucket[0] + (now - bucket[1]) * per_second)
        bucket[1] = now
        if tokens >= 1:
            bucket[0] = tokens - 1
            return 0
        bucket[0] = tokens
        return int((1 - tokens) / per_second * 1000) + 1


def _shared() -> bool:
    try:
        from app.config import settings

        return bool(getattr(settings, "GATEWAY_SHARED_LIMITS", False))
    except Exception:  # noqa: BLE001
        return False


def _take_shared(key: str, per_second: float, burst: float, now: float) -> Optional[int]:
    """The shared bucket's answer; None when the database cannot be used (the
    process's own bucket answers then)."""
    from sqlalchemy.exc import IntegrityError

    from app.gateway.models import GatewayRateBucket

    if SessionLocal is None:
        return None
    for _ in range(2):
        db = SessionLocal()
        try:
            q = db.query(GatewayRateBucket).filter(GatewayRateBucket.key == key)
            if db.bind is not None and db.bind.dialect.name == "postgresql":
                q = q.with_for_update()
            row = q.first()
            if row is None:
                row = GatewayRateBucket(key=key, tokens=burst, refilled_at=now)
                db.add(row)
            tokens = min(burst, float(row.tokens) + max(0.0, now - float(row.refilled_at)) * per_second)
            row.refilled_at = now
            if tokens >= 1:
                row.tokens, wait = tokens - 1, 0
            else:
                row.tokens, wait = tokens, int((1 - tokens) / per_second * 1000) + 1
            db.commit()
            return wait
        except IntegrityError:
            db.rollback()       # another process made the row first: read it again
        except Exception:  # noqa: BLE001 — never stop a call because the bucket table is unavailable
            db.rollback()
            return None
        finally:
            db.close()
    return None


def breaker_open(conn, *, now: Optional[float] = None) -> bool:
    """Whether calls to ``conn`` must fail fast now. Lets one trial call through
    once the cool-down has passed."""
    now = time.monotonic() if now is None else now
    with _lock:
        state = _breakers.get(_key(conn))
        if not state or state.get("opened") is None:
            return False
        if now - state["opened"] < BREAKER_COOLDOWN_S:
            return True
        if state.get("trial"):
            return True          # a trial call is already out
        state["trial"] = True
        return False


def record_outcome(conn, error_type: Optional[str], *, now: Optional[float] = None) -> None:
    now = time.monotonic() if now is None else now
    with _lock:
        state = _breakers.setdefault(_key(conn), {"failures": 0, "first": now, "opened": None, "trial": False})
        if error_type not in _BREAKER_ERRORS:
            state.update(failures=0, first=now, opened=None, trial=False)
            return
        if state.get("trial"):
            state.update(opened=now, trial=False)        # the trial failed: open again
            return
        if now - state["first"] > BREAKER_WINDOW_S:
            state.update(failures=0, first=now)
        state["failures"] += 1
        if state["failures"] >= BREAKER_THRESHOLD:
            state["opened"] = now


def count_call(ctx, op_ref: str) -> int:
    """The number of calls this (run, step, attempt) has made, including this one."""
    if not ctx.run_id:
        return 1
    key = (ctx.workspace_id, ctx.run_id, ctx.step_id, ctx.attempt)
    with _lock:
        n = _calls.pop(key, 0) + 1
        _calls[key] = n
        while len(_calls) > _MAX_TRACKED_STEPS:
            _calls.popitem(last=False)
    return n


def reset() -> None:
    """Forget all state (tests)."""
    with _lock:
        _semaphores.clear()
        _buckets.clear()
        _breakers.clear()
        _calls.clear()
