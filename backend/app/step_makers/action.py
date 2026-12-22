"""
``action`` steps (design §9.4): an ``api`` step whose operation changes
something — a write or an external effect (a message, a payment, a ticket).

The config and run time are :mod:`app.step_makers.api`'s, with
``step_kind: "action"``. What differs:

* the operation's effect is ``write`` or ``external`` (checked);
* ``item_key`` is required: the expression naming the one thing this write is
  for (an order number, a shipment and line), so a retried step, or the same
  item met twice in one run, is applied once (the gateway's idempotency ledger);
* a dry run simulates it (``simulate`` mode); record mode refuses it on a
  production system.
"""

from __future__ import annotations

from typing import Any, Optional

from app.step_makers import api


async def make(client: Any, *, name: str, purpose: str, inputs: dict, output_schema: dict,
               operations: list, examples: Optional[list] = None) -> dict:
    return await api.make(client, name=name, purpose=purpose, inputs=inputs, output_schema=output_schema,
                          operations=operations, kind="action", examples=examples)


def check(config: dict) -> list[str]:
    problems = api.check({**config, "step_kind": "action"})
    if not config.get("item_key"):
        problems.append("an action step needs item_key: what makes one write distinct within a run")
    return problems


run = api.run
