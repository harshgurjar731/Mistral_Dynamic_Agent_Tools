"""
ExpressionStepLayer — deterministic steps as decision tables and transforms
(design §9.1 K5/K6, §9.5, §9.6). Runs when ``EXPRESSION_STEPS`` is on, in the
activities lane before ``ActivityGapLayer``.

For each activity capability that touches no system (not a database step, not
a connector, no ports): a decision table when its purpose or process stage is a
decision (validate, classify, approve, reason codes …), else a transform. The
maker's result is type-checked against the data contract and run on the
step's fixed examples. A step made this way is recorded in
``ctx.metadata["expression_steps"]`` and is not generated as code;
``StepTopologyLayer`` binds it as a ``transform`` step. A step the language
cannot express stays code.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

EXPRESSION_STEPS_KEY = "expression_steps"
#: Steps made at the same time (each is one or two model calls).
CONCURRENCY = 4


def step_config(spec, cap_id: str, made: dict) -> dict:
    """The transform step's config for a made expression step."""
    from app.layers.workflow.data_contract_layer import contract_of, record_ref, record_schema

    binding = ((contract_of(spec) or {}).get("bindings") or {}).get(cap_id) or {}
    consumed = [r for r in binding.get("consumes") or [] if r]
    produced = binding.get("produces")
    key = "expression_program" if made["kind"] == "transform" else "decision_table"
    return {key: made["definition"],
            "arguments": {r: record_ref(spec, r) for r in consumed if record_ref(spec, r)},
            "input_schemas": {r: record_schema(spec, r) or {} for r in consumed},
            "output_schema": record_schema(spec, produced) or {} if produced else {},
            **({"output_record": produced} if produced else {}),
            "step_kind": made["kind"]}


class ExpressionStepLayer(WorkflowStepLayer):
    name = "expression_steps"
    reads = ("capabilities.plan", "capabilities.activity", "data_contract", "ledger",
             "meta.scenario_blueprint", "knowledge", "meta.database_query_bindings", "meta.database_steps", "meta.api_steps")
    writes = ("meta.expression_steps",)
    label = "Write rules as expressions"
    detail = ("Validations, decisions and calculations become decision tables and transforms in a typed "
              "expression language — checked before anything runs — instead of generated code.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and bool(getattr(settings, "EXPRESSION_STEPS", False))

    def _candidates(self, ctx: PipelineContext) -> list:
        from app.build_prereqs.apply import DATABASE_STEPS_KEY
        from app.layers.workflow.data_contract_layer import optional_records

        spec = ctx.workflow_spec
        on_database = set(ctx.metadata.get("database_query_bindings") or {}) | \
            set(ctx.metadata.get(DATABASE_STEPS_KEY) or {}) | set(ctx.metadata.get("api_steps") or {})
        return [c for c in spec.capabilities if c.kind == "activity" and c.id not in on_database
                and not c.connector_id
                # A program needs every input; code can handle one that is absent.
                and not optional_records(spec, c.id)]

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.layers.workflow.data_contract_layer import contract_of, record_schema
        from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY
        from app.layers.workflow.scenario_blueprint_layer import slices as scenario_slices
        from app.process import pipeline as process_knowledge
        from app.requirements import ledger
        from app.step_makers import expression

        spec = ctx.workflow_spec
        candidates = self._candidates(ctx)
        bindings = (contract_of(spec) or {}).get("bindings") or {}
        made: dict = dict(ctx.metadata.get(EXPRESSION_STEPS_KEY) or {})
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(cap):
            binding = bindings.get(cap.id) or {}
            produced = binding.get("produces")
            inputs = {r: record_schema(spec, r) or {} for r in binding.get("consumes") or [] if r}
            output_schema = record_schema(spec, produced) if produced else None
            if not produced or not output_schema or not inputs:
                return cap.id, None, "no data contract for its inputs and output"
            stage = process_knowledge.code_text(ctx, cap.process_stage)
            examples = [{"input": ex["input"], "output": (ex.get("output") or {}).get(produced),
                         "provenance": "approved"}
                        for ex in scenario_slices(spec, cap.id, ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or [])]
            kinds = ["decision", "transform"] if expression.prefers_decision(cap.purpose, stage) else ["transform"]
            reasons = []
            async with gate:
                for kind in kinds:
                    result = await expression.make(
                        ctx.client, kind=kind, name=cap.name, purpose=cap.purpose, inputs=inputs,
                        output_schema=output_schema, process_text=stage,
                        requirements=ledger.items_for(spec, cap.id) if ledger.active(ctx) else [],
                        examples=examples)
                    if result.ok:
                        return cap.id, {"kind": kind, "definition": result.definition,
                                        "examples_reproduced": result.checked_examples}, ""
                    reasons.append(f"{kind}: {result.reason}")
            return cap.id, None, "; ".join(reasons)

        results = await asyncio.gather(*(one(c) for c in candidates if c.id not in made))
        kept, left = [], []
        for cap_id, entry, reason in results:
            if entry:
                made[cap_id] = entry
                kept.append(f"{cap_id} ({entry['kind']})")
            else:
                left.append(f"{cap_id}: {reason}")
                logger.info("Step %s stays code: %s", cap_id, reason)
        ctx.metadata[EXPRESSION_STEPS_KEY] = made
        for cap_id, entry in made.items():
            ctx.emit("expression_step", json.dumps({"step_id": cap_id, "kind": entry["kind"],
                                                    "definition": entry["definition"]}, default=str))
        ctx.set_layer_summary(self.name, (f"Made {', '.join(kept)}" if kept else "No step made as an expression")
                              + (f"; left as code: {'; '.join(left)}" if left else "") + ".")
        return await next(ctx)
