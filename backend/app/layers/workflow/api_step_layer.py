"""
ApiStepLayer — steps that call a business system's API become ``api`` or
``action`` steps (design §9.1 K3/K4, §9.3, §9.4) instead of generated code.
Runs when ``API_STEPS`` is on, first in the activities lane.

For each integration the build settled as ``code`` (the user chose "call its
API" rather than a Mistral connector), the business system is linked to a
gateway connection (an ``http`` API or an ``mcp`` connector) through the
System Catalog's links — an existing link, or one the linker is sure of. The
connection's operations are offered to the maker; each activity capability
that uses the integration becomes:

* an ``api`` step when its work reads, an ``action`` step when it changes
  something (its purpose says create, send, update …);
* checked against the operation and the data contract;
* for an ``api`` step on a connection that is not production, run on the
  step's examples in ``record`` mode, so its test data is real and later
  verification replays it (recording set ``build:<workflow>:<step>``).

A step that cannot be made this way stays code, with the reason in the layer
summary. Made steps are recorded in ``ctx.metadata["api_steps"]``; topology
binds them as ``tool`` steps carrying the operation.
"""

from __future__ import annotations

import asyncio
import logging
import re

from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

API_STEPS_KEY = "api_steps"
CONCURRENCY = 4
_WRITES = re.compile(r"\b(creat\w*|post\w*|send\w*|updat\w*|submit\w*|plac\w*|book\w*|fil(?:e|es|ing)|rais\w*|"
                     r"notif\w*|writ\w*|record\w*|register\w*|cancel\w*|delet\w*|clos\w*|assign\w*|"
                     r"open(?:s|ing)? (?:a|an|the) \w+)\b", re.I)


def wants_action(purpose: str) -> bool:
    return bool(_WRITES.search(purpose or ""))


def step_config(spec, cap_id: str, made: dict) -> dict:
    from app.layers.workflow.data_contract_layer import contract_of, record_ref

    binding = ((contract_of(spec) or {}).get("bindings") or {}).get(cap_id) or {}
    consumed = [r for r in binding.get("consumes") or [] if r]
    produced = binding.get("produces")
    return {**made["config"], "arguments": {r: record_ref(spec, r) for r in consumed if record_ref(spec, r)},
            **({"output_record": produced} if produced else {})}


def connection_for(system: str):
    """The API or connector connection a business system is linked to, or None."""
    from app.gateway import connections
    from app.systems import linking

    name = linking.linked([system]).get(system)
    if not name:
        decision = linking.decide(system)
        name = decision.connection if decision.auto else None
    conn = connections.get(name) if name else None
    return conn if conn is not None and conn.adapter in ("http", "mcp") else None


class ApiStepLayer(WorkflowStepLayer):
    name = "api_steps"
    reads = ("capabilities.plan", "capabilities.activity", "data_contract", "meta.scenario_blueprint",
             "meta.build_prerequisites")
    writes = ("meta.api_steps",)
    label = "Call systems through their APIs"
    detail = ("Steps that read from or write to a business system's API call one of its operations through "
              "the connection gateway, with typed mappings, instead of generated code.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and bool(getattr(settings, "API_STEPS", False))

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.build_prereqs import guidance
        from app.gateway import operations
        from app.layers.workflow.data_contract_layer import contract_of, record_schema
        from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY
        from app.layers.workflow.scenario_blueprint_layer import slices as scenario_slices
        from app.step_makers import api

        spec = ctx.workflow_spec
        caps = {c.id: c for c in spec.capabilities if c.kind == "activity"}
        bindings = (contract_of(spec) or {}).get("bindings") or {}
        made: dict = dict(ctx.metadata.get(API_STEPS_KEY) or {})
        jobs = []
        notes: list[str] = []
        for item in guidance.items(ctx):
            if item.category != "integration" or item.status != "code":
                continue
            system = item.label or item.service or item.name
            conn = await asyncio.to_thread(connection_for, system)
            if conn is None:
                notes.append(f"{system}: no API connection linked")
                continue
            ops = await asyncio.to_thread(operations.list_operations, conn.name)
            if not ops:
                notes.append(f"{system}: {conn.name} has no operations (discover them first)")
                continue
            for cap_id in item.used_by or list(caps):
                if cap_id in caps and cap_id not in made:
                    jobs.append((caps[cap_id], conn, ops))
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(cap, conn, ops):
            binding = bindings.get(cap.id) or {}
            produced = binding.get("produces")
            inputs = {r: record_schema(spec, r) or {} for r in binding.get("consumes") or [] if r}
            output_schema = record_schema(spec, produced) if produced else None
            if not inputs or not output_schema:
                return cap.id, None, "no data contract for its inputs and output"
            kind = "action" if wants_action(cap.purpose) else "api"
            examples = [{"input": ex["input"], "output": (ex.get("output") or {}).get(produced)}
                        for ex in scenario_slices(spec, cap.id, ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or [])]
            async with gate:
                result = await api.make(ctx.client, name=cap.name, purpose=cap.purpose, inputs=inputs,
                                        output_schema=output_schema, operations=ops, kind=kind, examples=examples)
                if "config" not in result:
                    return cap.id, None, result.get("reason", "")
                entry = {"config": result["config"], "connection": conn.name, "kind": kind}
                if kind == "api" and examples and conn.environment != "production":
                    set_name = f"build:{spec.workflow_name or 'workflow'}:{cap.id}"
                    verdict = await api.verify(result["config"], examples, recording_set=set_name, record=True)
                    entry["verification"] = {"recording_set": set_name, "ok": verdict["ok"],
                                             "results": verdict["results"]}
                    if not verdict["ok"]:
                        bad = next(r for r in verdict["results"] if not r["ok"])
                        return cap.id, None, (f"its examples did not match the API's answers (example "
                                              f"{bad['example']}: {bad.get('wrong_fields') or bad.get('error')})")
                return cap.id, entry, ""

        results = await asyncio.gather(*(one(*job) for job in jobs))
        kept, left = [], list(notes)
        for cap_id, entry, reason in results:
            if entry:
                made[cap_id] = entry
                kept.append(f"{cap_id} ({entry['kind']} → {entry['config']['operation']})")
            else:
                left.append(f"{cap_id}: {reason}")
        ctx.metadata[API_STEPS_KEY] = made
        ctx.set_layer_summary(self.name, (f"Made {', '.join(kept)}" if kept else "No step calls an API operation")
                              + (f"; left as code: {'; '.join(left)}" if left else "") + ".")
        return await next(ctx)
