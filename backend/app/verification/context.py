"""
The verification context (design §11.2–11.3): what one scenario run is allowed to touch.

A scenario runs through the ordinary local engine. What makes it a
verification is this context variable, set around the run:

* the **gateway** gives each connection its own mode — ``copy`` (the run's
  copy of a database), ``replay`` (a recording set) or ``simulate`` — and never
  the live system (``gateway.context.current``);
* **connector and MCP steps** are not called (the dry-run stubs, which this
  context switches on with it);
* **human review steps** take the scenario's decision instead of waiting
  (``reviews``; default ``approved``);
* the **clock** is frozen at ``as_of``: the engine gives the run ``_as_of``
  and the SQL adapter binds ``:as_of`` to it;
* an **idempotency re-run** reuses the first run's id for ledger keys
  (``ledger_run_id``), so its writes find the entries the first run left.

The variable is a ``ContextVar``: it reaches the step runners through
``asyncio.gather`` and worker threads started with ``asyncio.to_thread`` (which
copy the context), and never leaks into another request.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class VerificationContext:
    run_id: str                                   # the verification run
    scenario_id: str = ""
    workflow: str = ""
    version: Optional[int] = None
    copy_set: Optional[str] = None
    recording_set: Optional[str] = None
    #: connection name → "copy" | "replay" | "simulate"
    modes: dict = field(default_factory=dict)
    #: the mode of a connection not in ``modes`` (an API with no recording, a connector)
    default_mode: str = "simulate"
    as_of: Optional[str] = None
    #: step id → the review decision the scenario takes there
    reviews: dict = field(default_factory=dict)
    ledger_run_id: Optional[str] = None
    #: a shadow run (design §11.7): live reads, every write and outside effect simulated
    shadow: bool = False
    #: Every write call the run made, in order ({ref, args, ctx, item_key, op_version,
    #: step_id, connection, mode, status, data}): re-sent by the idempotency check.
    journal: list = field(default_factory=list, compare=False)
    #: The idempotency check is re-sending the journal: not journalled again.
    resending: bool = False


_CURRENT: ContextVar[Optional[VerificationContext]] = ContextVar("verification_context", default=None)


def current() -> Optional[VerificationContext]:
    return _CURRENT.get()


def active() -> bool:
    return _CURRENT.get() is not None


@contextlib.contextmanager
def enabled(check: VerificationContext):
    """Run the body as one verification (or shadow) run. Also a dry run: connectors
    and MCP tools are stubbed, reviews never wait for a person."""
    from app.services.workflow_engine import dry_run

    token = _CURRENT.set(check)
    try:
        with dry_run.enabled():
            yield check
    finally:
        _CURRENT.reset(token)


def review_decision(step_id: str) -> str:
    check = _CURRENT.get()
    if check is None:
        return "approved"
    return str((check.reviews or {}).get(step_id) or "approved")
