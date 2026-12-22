"""
``api`` and ``action`` steps (design §9.3, §9.4): one gateway operation, with
the request and the response mapped in the expression language.

A step's config::

    {"operation": "PETSTORE.get_pet_by_id", "op_version": 3,
     "request":  {"<operation input>": "<expression over the step's inputs>", …},
     "response": {"<output field>": "<expression over inputs and response>", …},   # optional
     "item_key": "<expression>",              # action: what makes one write distinct in a run
     "arguments": {"<port>": "{{…}}"}, "input_schemas": {…},
     "output_schema": {…}, "output_record": "<record>",
     "step_kind": "api" | "action"}

Without ``response`` the step's output is the operation's data as returned.
Nothing is generated as code: the operation is the platform's, the mappings
are type-checked against the operation's input and output schemas and the
step's data contract when the step is made (:func:`check`) and when a
workflow is saved.

An ``api`` step reads (effect read); an ``action`` step changes something
(write or external), passes the idempotency ledger with its ``item_key``,
and only simulates in a dry run.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from app.expressions import ExpressionError, compile_expression, plain
from app.expressions import types as ty
from app.expressions.transforms import compile_transform

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2


class ApiStepError(RuntimeError):
    """The operation failed; ``envelope`` is the gateway's error envelope."""

    def __init__(self, envelope: dict):
        self.envelope = envelope
        super().__init__(f"{envelope.get('error_type')}: {envelope.get('message')}")


def is_api_step(config: dict) -> bool:
    return bool((config or {}).get("operation"))


def _op(ref: str):
    from app.gateway import operations

    op = operations.resolve(ref)
    if op is None:
        raise ExpressionError(f"no operation '{ref}'")
    return op


def _request_programs(config: dict, op) -> dict:
    env = config.get("input_schemas") or {}
    props = (op.input_schema or {}).get("properties") or {}
    out = {}
    for name, text in (config.get("request") or {}).items():
        if name not in props:
            raise ExpressionError(f"{op.ref} has no input '{name}' (it takes {', '.join(sorted(props)) or 'none'})")
        try:
            out[name] = compile_expression(str(text), env, expect=ty.from_schema(props[name]))
        except ExpressionError as e:
            raise ExpressionError(f"request.{name}: {e}") from None
    missing = [r for r in (op.input_schema or {}).get("required") or [] if r not in out]
    if missing:
        raise ExpressionError(f"{op.ref} needs {', '.join(missing)}; the request does not give "
                              f"{'it' if len(missing) == 1 else 'them'}")
    return out


def _response_transform(config: dict, op):
    mapping = config.get("response")
    if not mapping:
        return None
    env = {**(config.get("input_schemas") or {}), "response": op.output_schema or {}}
    return compile_transform({"outputs": mapping}, env, output_schema=config.get("output_schema") or None)


def check(config: dict) -> list[str]:
    """Problems with an api or action step's config (empty when it is sound)."""
    problems: list[str] = []
    try:
        op = _op(str(config.get("operation") or ""))
    except ExpressionError as e:
        return [str(e)]
    if op.status != "active":
        return [f"{op.ref} is {op.status}"]
    kind = config.get("step_kind") or ("action" if op.writes else "api")
    if kind == "api" and op.writes:
        problems.append(f"{op.ref} changes data ({op.effect}); it is an action step, not an api step")
    if kind == "action" and not op.writes:
        problems.append(f"{op.ref} only reads; it is an api step, not an action step")
    if config.get("op_version") is not None and int(config["op_version"]) != int(op.version):
        problems.append(f"{op.ref} is at version {op.version}; the step was made for version {config['op_version']}")
    try:
        _request_programs(config, op)
    except ExpressionError as e:
        problems.append(str(e))
    try:
        _response_transform(config, op)
    except ExpressionError as e:
        problems.append(f"response: {e}")
    if kind == "action" and config.get("item_key"):
        try:
            compile_expression(str(config["item_key"]), config.get("input_schemas") or {})
        except ExpressionError as e:
            problems.append(f"item_key: {e}")
    return problems


async def run(config: dict, inputs: dict, ctx=None) -> Any:
    """The step's output for resolved ``inputs``; :class:`ApiStepError` when the operation fails."""
    from app import gateway

    op = _op(str(config.get("operation")))
    programs = _request_programs(config, op)
    props = (op.input_schema or {}).get("properties") or {}
    args = {name: plain(prog.evaluate(inputs), ty.from_schema(props.get(name))) for name, prog in programs.items()}
    args = {k: v for k, v in args.items() if v is not None}
    item_key = None
    if config.get("item_key"):
        value = compile_expression(str(config["item_key"]), config.get("input_schemas") or {}).evaluate(inputs)
        item_key = json.dumps(plain(value), sort_keys=True, default=str)
    ctx = ctx or gateway.current(actor="workflow")
    from app.verification import promotion

    envelope = await gateway.invoke(op.ref, args, ctx, item_key=item_key,
                                    op_version=promotion.pinned_op_version(str(config.get("operation") or ""))
                                    or config.get("op_version"))
    if envelope.get("status") != "success":
        raise ApiStepError(envelope)
    data = envelope.get("data")
    transform = _response_transform(config, op)
    values = transform.run({**inputs, "response": data}) if transform else data
    record = config.get("output_record")
    return {record: values} if record else values


# ── Making ────────────────────────────────────────────────────────────────

_SYSTEM = """\
You connect one workflow step to one operation of a business system's API. The step reads
the input records below and must produce the output record. Choose the operation, then map:

- "request": for each operation input you send, an expression over the step's inputs;
- "response": for each output field, an expression over the step's inputs and `response`
  (the operation's data, typed as its output schema). Omit "response" only when the
  operation's data already is the output record.

LANGUAGE (a typed subset of CEL)
{signatures}
Strings in single quotes; a.b reads a field; a field of a null record is null.

ANSWER: {{"operation": "<ref>", "request": {{…}}, "response": {{…}}{item_key}}}
or {{"cannot": "<why no operation fits>"}}. Use only the operations listed, their inputs by
name, and the fields given. Return only the JSON object."""


def _user(name: str, purpose: str, inputs: dict, output_schema: dict, candidates: list, examples: list,
          problems: list) -> str:
    from app.core.decision import fit_json

    parts = [f"STEP: {name}\nPURPOSE: {purpose}",
             "INPUTS (name: JSON Schema):\n" + fit_json(inputs, 8000, indent=1),
             "OUTPUT RECORD:\n" + fit_json(output_schema, 4000, indent=1),
             "OPERATIONS:\n" + fit_json([{"ref": o.ref, "effect": o.effect,
                                          "description": (o.definition or {}).get("description", ""),
                                          "inputs": o.input_schema, "output": o.output_schema}
                                         for o in candidates], 12000, indent=1)]
    if examples:
        parts.append("EXAMPLES (inputs → output):\n" + fit_json(examples[:3], 4000, indent=1))
    if problems:
        parts.append("YOUR LAST ANSWER HAD THESE PROBLEMS — fix them:\n" + "\n".join(f"- {p}" for p in problems))
    return "\n\n".join(parts)


async def make(client: Any, *, name: str, purpose: str, inputs: dict, output_schema: dict,
               operations: list, kind: str = "api", examples: Optional[list] = None) -> dict:
    """``{"config": {…}}`` for a sound step, or ``{"reason": …}``."""
    from app.core.decision import decide, parse_json
    from app.expressions import SIGNATURES

    candidates = [o for o in operations if (o.writes if kind == "action" else not o.writes) and o.status == "active"]
    if not candidates:
        return {"reason": f"no {'writing' if kind == 'action' else 'reading'} operation to use"}
    system = _SYSTEM.format(signatures=SIGNATURES,
                            item_key=', "item_key": "<expression naming the one thing this write is for>"'
                            if kind == "action" else "")
    problems: list = []
    for _ in range(MAX_ATTEMPTS):
        raw = await decide(client, route="expression_step", system=system,
                           user=_user(name, purpose, inputs, output_schema, candidates, examples or [], problems),
                           phase=f"{kind} step")
        data = parse_json(raw, None)
        if not isinstance(data, dict):
            problems = ["the answer was not a JSON object"]
            continue
        if data.get("cannot"):
            return {"reason": str(data["cannot"])[:400]}
        ref = str(data.get("operation") or "")
        op = next((o for o in candidates if o.ref == ref), None)
        if op is None:
            problems = [f"'{ref}' is not one of the operations listed"]
            continue
        config = {"operation": op.ref, "op_version": op.version, "request": data.get("request") or {},
                  **({"response": data["response"]} if data.get("response") else {}),
                  **({"item_key": data["item_key"]} if kind == "action" and data.get("item_key") else {}),
                  "input_schemas": inputs, "output_schema": output_schema, "step_kind": kind}
        problems = check(config)
        if kind == "action" and not config.get("item_key"):
            problems.append("an action step needs item_key")
        if not problems:
            return {"config": config}
    return {"reason": "; ".join(problems[:3])}


async def verify(config: dict, examples: list, *, recording_set: str, record: bool) -> dict:
    """Run the step on its examples against recordings: ``record`` calls the
    system and stores each call (reads only, or a non-production system);
    otherwise each call is answered from the recording. Returns per-example results."""
    import dataclasses

    from app import gateway
    from app.gateway.context import Mode

    mode = Mode.RECORD if record else Mode.REPLAY
    results = []
    for i, ex in enumerate(examples, 1):
        ctx = dataclasses.replace(gateway.current(actor="verification"), mode=mode, recording_set=recording_set,
                                  step_id=f"verify:{config.get('operation')}:{i}")
        try:
            out = await run({**config, "output_record": None}, ex.get("input") or {}, ctx)
        except ApiStepError as e:
            results.append({"example": i, "ok": False, "error": e.envelope})
            continue
        except ExpressionError as e:
            results.append({"example": i, "ok": False, "error": {"error_type": "validation_error", "message": str(e)}})
            continue
        want = ex.get("output")
        wrong = [k for k, v in (want or {}).items() if isinstance(out, dict) and plain(out.get(k)) != v] \
            if isinstance(want, dict) else []
        results.append({"example": i, "ok": not wrong, "output": out,
                        **({"wrong_fields": wrong} if wrong else {})})
    return {"mode": mode.value, "recording_set": recording_set, "results": results,
            "ok": all(r["ok"] for r in results)}
