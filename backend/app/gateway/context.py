"""
Who is calling, for which run and step, in which mode (design §4.3 "Call context", §4.8).

A :class:`CallContext` travels with every invocation. The mode always comes
from the run — a dry run is ``simulate``, a verification run sets a mode per
connection (``copy``, ``replay`` or ``simulate``), anything else is ``live`` —
never from the step, the code or the arguments.
"""

from __future__ import annotations

import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional


class Mode(str, Enum):
    LIVE = "live"
    RECORD = "record"
    REPLAY = "replay"
    SIMULATE = "simulate"
    COPY = "copy"
    OBSERVE = "observe"


#: Modes the gateway can run. ``copy`` arrived with copies (phase 3),
#: ``record`` and ``replay`` with recordings (phase 4). ``observe`` is never a
#: call through the gateway: a call made elsewhere (a connector through the
#: Mistral SDK) is checked and audited by ``client.observe_*``.
SUPPORTED_MODES = frozenset({Mode.LIVE, Mode.SIMULATE, Mode.COPY, Mode.RECORD, Mode.REPLAY})

#: The engine attempt number of the running step, for engines that retry a
#: step (the Temporal worker). The local engine runs each step once: 1.
CURRENT_ATTEMPT: ContextVar[int] = ContextVar("gateway_attempt", default=1)

#: A default deadline for one call when the caller gives none (ms).
DEFAULT_TIMEOUT_MS = 30_000


@dataclass(frozen=True)
class CallContext:
    workspace_id: Optional[str]
    workflow: Optional[str] = None        # None for planning-time and console calls
    version: Optional[int] = None
    run_id: Optional[str] = None          # execution id; None at build time
    step_id: Optional[str] = None
    attempt: int = 1
    mode: Mode = Mode.LIVE
    copy_id: Optional[str] = None
    recording_set: Optional[str] = None
    grant_id: Optional[str] = None
    actor: str = "workflow"               # workflow | planner | verification | user:<id> | agent:<id>
    deadline_ms: int = 0                  # absolute epoch ms; 0 = now + DEFAULT_TIMEOUT_MS at call time
    trace_id: str = ""
    #: A verification run's mode per connection (design §11.2): ``(("O2C_DB", "copy"), …)``.
    #: A connection not listed takes ``mode``. Empty outside verification.
    connection_modes: tuple = ()

    def mode_for(self, connection: str) -> Mode:
        chosen = dict(self.connection_modes or ()).get(connection)
        return Mode(chosen) if chosen else (self.mode if isinstance(self.mode, Mode) else Mode(str(self.mode)))

    def with_deadline(self, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> "CallContext":
        if self.deadline_ms:
            return self
        return replace(self, deadline_ms=now_ms() + int(timeout_ms))

    def remaining_ms(self) -> int:
        return max(0, int(self.deadline_ms - now_ms())) if self.deadline_ms else DEFAULT_TIMEOUT_MS


def now_ms() -> int:
    return int(time.time() * 1000)


def current(*, actor: Optional[str] = None, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> CallContext:
    """The context of the code running now: the workflow run and step the
    engine set (``execution_logs``), the workspace (``auth.context``) and the
    mode (a dry run simulates). Outside a run, ``actor`` names the caller."""
    from app.auth.context import current_workspace_id
    from app.services.workflow_engine import dry_run, execution_logs
    from app.services.tool_registry import CURRENT_AGENT

    run_id = execution_logs.CURRENT_EXECUTION.get()
    step_id = execution_logs.CURRENT_STEP.get()
    workflow = execution_logs.CURRENT_WORKFLOW.get()
    agent = CURRENT_AGENT.get()
    if actor is None:
        actor = f"agent:{agent}" if agent else ("workflow" if run_id else "system")
    from app.verification import context as verification

    check = verification.current()
    if check is not None:
        # A verification run (design §11.2): each connection in its own mode —
        # the run's copy, a recording, or simulated — never the live system.
        return CallContext(
            workspace_id=current_workspace_id(), workflow=workflow, version=check.version,
            # An idempotency re-run reuses the first run's id, so its writes find
            # the ledger entries the first run left (§11.4 "Idempotency").
            run_id=check.ledger_run_id or run_id, step_id=step_id,
            attempt=max(1, int(CURRENT_ATTEMPT.get() or 1)), mode=Mode(check.default_mode),
            copy_id=check.copy_set, recording_set=check.recording_set,
            connection_modes=tuple(sorted(check.modes.items())), actor="verification",
            deadline_ms=now_ms() + int(timeout_ms), trace_id=uuid.uuid4().hex)
    return CallContext(
        workspace_id=current_workspace_id(),
        workflow=workflow,
        run_id=run_id,
        step_id=step_id,
        attempt=max(1, int(CURRENT_ATTEMPT.get() or 1)),
        mode=Mode.SIMULATE if dry_run.active() else Mode.LIVE,
        actor=actor,
        deadline_ms=now_ms() + int(timeout_ms),
        trace_id=uuid.uuid4().hex,
    )
