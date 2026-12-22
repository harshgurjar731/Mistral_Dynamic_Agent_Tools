"""
Mode routing (design §4.8): ``live``, ``simulate`` and ``copy``.

| Mode     | Reads                          | Writes                                         |
|----------|--------------------------------|------------------------------------------------|
| live     | the real system                | the real system, through the idempotency ledger|
| simulate | the real system, read-only txn | run and rolled back; RETURNING and counts kept |
| copy     | the run's copy of the system   | applied to the copy (the client swapped the credential) |

| record   | the real system, then stored   | non-production systems only; stored           |
| replay   | the recording, never the system| the recording                                  |
"""

from __future__ import annotations

from app.gateway.context import Mode
from app.gateway.envelope import AdapterResult


def route(adapter, conn, secret, op, args: dict, ctx, key) -> tuple[AdapterResult, str]:
    """Run ``op`` in ``ctx.mode``. Returns the result and its provenance."""
    mode = ctx.mode if isinstance(ctx.mode, Mode) else Mode(str(ctx.mode))
    if mode == Mode.LIVE:
        return adapter.execute(conn, secret, op, args, ctx, key), "live"
    if mode == Mode.SIMULATE:
        if op.writes:
            return adapter.simulate(conn, secret, op, args, ctx), "simulated"
        return adapter.execute(conn, secret, op, args, ctx, None), "live"
    if mode == Mode.COPY:
        if not getattr(conn, "copy_id", None):
            return AdapterResult.error("copy_unavailable", f"{op.ref}: the run has no copy of "
                                                           f"{conn.name}."), "copy"
        return adapter.execute(conn, secret, op, args, ctx, key), "copy"
    if mode == Mode.RECORD:
        # A write is recorded only off production (the client refuses it there).
        return adapter.execute(conn, secret, op, args, ctx, None), "live"
    # Replay is answered from recordings before the system is reached (client step 4b).
    return AdapterResult.error("simulated_only", f"{op.ref} cannot run in {mode.value} mode here."), "simulated"
