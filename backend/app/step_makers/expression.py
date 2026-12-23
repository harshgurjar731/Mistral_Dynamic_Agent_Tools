"""
``transform`` and ``decision`` steps (design §9.5, §9.6): made from the
expression language instead of generated code, and run by the engine.

A step's config::

    {"expression_program": {"let": {…}, "outputs": {…}}      # transform
     | "decision_table": {"hit_policy", "inputs", "outputs", "rules"},   # decision
     "arguments": {"<port>": "{{…}}"},        # the records it reads (from the data contract)
     "input_schemas": {"<port>": {…}},        # their types
     "output_schema": {…},                    # the record it produces (its fields)
     "output_record": "<record name>"}        # the output is {"<record>": {…}}

Making (``make``): a model writes the program or table from the step's
purpose, its input and output types and the process rules; it is compiled
(type-checked), a table is checked (domains, overlaps, gaps), and the result is
run on the step's fixed examples. Problems go back to the model once; if it
still cannot, the step stays ``code``.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from app.expressions import SIGNATURES, ExpressionError, plain
from app.expressions.decisions import compile_table
from app.expressions.transforms import compile_transform

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2

#: Words in a step's purpose that mean it decides between outcomes.
_DECISION_WORDS = re.compile(r"\b(decid\w*|validat\w*|classif\w*|eligib\w*|approv\w*|reject\w*|reason codes?|"
                             r"route|routing|triage|categori[sz]\w*|check\w* (?:whether|if)|outcome)\b", re.I)


# ── Run time ──────────────────────────────────────────────────────────────


@functools.lru_cache(maxsize=256)
def _compiled(kind: str, definition_json: str, env_json: str, output_json: str):
    definition = json.loads(definition_json)
    env = json.loads(env_json)
    output_schema = json.loads(output_json) or None
    if kind == "transform":
        return compile_transform(definition, env, output_schema=output_schema)
    return compile_table(definition, env)


def compiled_for(config: dict):
    kind = "transform" if config.get("expression_program") else "decision"
    definition = config.get("expression_program") or config.get("decision_table")
    if not isinstance(definition, dict):
        raise ExpressionError("the step has no expression_program or decision_table")
    return kind, _compiled(kind, json.dumps(definition, sort_keys=True),
                           json.dumps(config.get("input_schemas") or {}, sort_keys=True),
                           json.dumps(config.get("output_schema") or {}, sort_keys=True))


def run(config: dict, inputs: dict) -> dict:
    """The step's output for resolved ``inputs`` (``{port: value}``)."""
    kind, prog = compiled_for(config)
    if kind == "transform":
        values = prog.run(inputs)
        record = config.get("output_record")
        return {record: values} if record else values
    result = prog.decide(inputs)
    out = result["output"]
    values = {"results": [plain(o) for o in out]} if prog.hit_policy == "collect" else plain(out)
    record = config.get("output_record")
    # Which rules decided it — for the run log, beside the record, not inside it.
    return {record: values, "matched_rules": result["rules"]} if record else \
        {**values, "matched_rules": result["rules"]}


def is_expression_step(config: dict) -> bool:
    return bool((config or {}).get("expression_program") or (config or {}).get("decision_table"))


# ── Making ────────────────────────────────────────────────────────────────


@dataclass
class Made:
    kind: str                                  # transform | decision
    definition: Optional[dict] = None
    problems: list = field(default_factory=list)
    reason: str = ""                           # why it could not be made
    checked_examples: int = 0

    @property
    def ok(self) -> bool:
        return self.definition is not None


def prefers_decision(purpose: str, process_text: str = "") -> bool:
    return bool(_DECISION_WORDS.search(f"{purpose}\n{process_text[:2000]}"))


_SYSTEM = """\
You write one step of a business workflow in a small typed expression language (a subset of
CEL), not in Python. The step reads the input records below and produces the output record.

LANGUAGE
{signatures}
Strings in single quotes. Field access a.b; a field of a null record is null. No assignments,
loops or side effects. Decimal arithmetic is exact; `/` never truncates. Dates are ISO text:
use date(x) / datetime(x) to compare them.

{shape}

Rules:
- Use only the inputs and fields listed; names and field names exactly as given. The only
  other names are your own `let` names (in a transform) and a macro's variable, which exists
  only inside that macro's parentheses. A decision table has no `let`: compute values in
  its input columns.
- Compare with ==; there is no assignment and no => arrow.
- Compare a field only with values its type allows (an enum lists them).
- Follow the process rules and the requirements exactly; do not invent thresholds or codes.
- If the step cannot be expressed in this language (it needs to parse a file format, call a
  system, or write prose), answer {{"cannot": "<why>"}} instead.
Return only the JSON object."""

_TRANSFORM_SHAPE = """\
ANSWER: {"let": {"<name>": "<expression>", …}, "outputs": {"<output field>": "<expression>", …}}
`let` values are computed in order and may be used by later ones and by the outputs. Give
every output field."""

_DECISION_SHAPE = """\
ANSWER: a decision table
{"hit_policy": "first" | "unique",
 "inputs": [{"name": "<column>", "expr": "<expression over the inputs>"}, …],
 "rules": [{"when": ["<cell>", …one per input…], "then": {"<output field>": <plain value>, …},
            "note": "<the process rule it implements>"}, …]}
Cells: "-" any value; "@null"; "'value'" equals; "< 5", ">= 3", "!= 'x'"; "in(['a','b'])";
"not_in([...])"; "between(1, 9)"; or a predicate on "_" ("_ > 0 && _ < 10").
`then` holds plain values (text, numbers, true/false, null) for the output fields. With
"first", order the rules as the process orders its checks and end with an all-"-" rule for
the remaining case. Compute values the rules need as input-column expressions.

PER ITEM: when the OUTPUT RECORD holds a LIST of decisions (one per item of an input list —
each confirmation, each line), decide every item with one table: add
 "for_each": "<expression giving the input list>", "as": "<item name>",
 "into": "<the output record's list field>",
 "carry": {"<item field that says which item it is>": "<expression over the item>"}
The input columns then read the item ("c.status", "size(c.lines)") and the other inputs;
`then` sets the rest of the item's fields. Each item gets exactly one decision, in order."""


def _user(purpose: str, name: str, inputs: dict, output_schema: dict, process_text: str,
          requirements: list, examples: list, problems: list) -> str:
    from app.core.decision import fit_json

    parts = [f"STEP: {name}\nPURPOSE: {purpose}",
             "INPUTS (name: JSON Schema):\n" + fit_json(inputs, 9000, indent=1),
             "OUTPUT RECORD (its fields are what you produce):\n" + fit_json(output_schema, 5000, indent=1)]
    if process_text:
        parts.append("PROCESS RULES:\n" + process_text[:6000])
    if requirements:
        parts.append("REQUIREMENTS (word for word):\n" + "\n".join(
            f"- {r.get('quote') or r.get('text')}" for r in requirements[:40] if isinstance(r, dict)))
    if examples:
        parts.append("EXAMPLES (inputs → the output they must give):\n" + fit_json(examples[:4], 6000, indent=1))
    if problems:
        parts.append("YOUR LAST ANSWER HAD THESE PROBLEMS — fix them:\n" + "\n".join(f"- {p}" for p in problems))
    return "\n\n".join(parts)


def _output_fields(output_schema: dict, definition: Optional[dict] = None) -> dict:
    """What a table's ``then`` may set: the record's fields, or for a per-item table
    the output list's item fields less the carried ones."""
    if isinstance(definition, dict) and definition.get("for_each"):
        from app.expressions.decisions import item_outputs

        return item_outputs(output_schema, definition) or {}
    return {k: v for k, v in ((output_schema or {}).get("properties") or {}).items()}


def per_item_field(output_schema: dict) -> Optional[str]:
    """The list a decision step decides per item: the output record's one
    list-of-objects field, when the record is that list — it is the only field, or
    the only required one. (A record with its own required decision fields and an
    optional list beside them is one decision.)"""
    props = (output_schema or {}).get("properties") or {}
    lists = [k for k, v in props.items()
             if isinstance(v, dict) and isinstance(v.get("items"), dict)
             and (v["items"].get("properties") or v["items"].get("type") == "object")]
    if len(lists) != 1:
        return None
    required = set((output_schema or {}).get("required") or [])
    if len(props) == 1 or required == {lists[0]}:
        return lists[0]
    return None


def _plain(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return True
    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list):
            return all(_plain(s) for s in schema[key])
    types = schema.get("type")
    types = types if isinstance(types, list) else [types]
    return not ({"array", "object"} & set(types)) and "properties" not in schema and "items" not in schema


def table_unfit(output_schema: dict) -> list:
    """The output fields a decision table cannot set: its ``then`` holds plain values,
    so a field that is a list or a record (returns, damaged lines, a claim) needs a
    transform. For a per-item table, the fields of each item."""
    record = output_schema or {}
    field = per_item_field(record)
    if field:
        record = ((record.get("properties") or {}).get(field) or {}).get("items") or {}
    return [k for k, v in (record.get("properties") or {}).items() if not _plain(v)]


def check(kind: str, definition: dict, inputs: dict, output_schema: dict, examples: list) -> tuple[list, int]:
    """Problems with a made definition (blocking ones first) and how many examples it reproduced."""
    problems: list = []
    try:
        if kind == "transform":
            prog = compile_transform(definition, inputs, output_schema=output_schema or None)
        else:
            prog = compile_table(definition, inputs, outputs=_output_fields(output_schema, definition) or None)
            for p in prog.check():
                if p.get("severity") != "warning":
                    problems.append(p["message"])
    except ExpressionError as e:
        return [str(e)], 0
    if problems:
        return problems, 0
    reproduced = 0
    for i, ex in enumerate(examples or [], 1):
        if not isinstance(ex, dict) or not isinstance(ex.get("input"), dict):
            continue
        try:
            got = run({"expression_program" if kind == "transform" else "decision_table": definition,
                       "input_schemas": inputs, "output_schema": output_schema}, ex["input"])
        except ExpressionError as e:
            problems.append(f"example {i}: {e}")
            continue
        want = ex.get("output")
        if not isinstance(want, dict) or ex.get("provenance") not in (None, "approved", "computed"):
            continue
        wrong = [f"{k}: expected {json.dumps(v, default=str)}, got {json.dumps(got.get(k), default=str)}"
                 for k, v in want.items() if plain(got.get(k)) != v]
        if wrong:
            problems.append(f"example {i}: " + "; ".join(wrong[:5]))
        else:
            reproduced += 1
    return problems, reproduced


async def make(client: Any, *, kind: str, name: str, purpose: str, inputs: dict, output_schema: dict,
               process_text: str = "", requirements: Optional[list] = None,
               examples: Optional[list] = None) -> Made:
    """Ask the model for a transform or a decision table, check it, retry once."""
    from app.core.decision import decide, parse_json

    shape = _TRANSFORM_SHAPE if kind == "transform" else _DECISION_SHAPE
    system = _SYSTEM.format(signatures=SIGNATURES, shape=shape)
    problems: list = []
    made = Made(kind=kind)
    if kind == "decision":
        unfit = table_unfit(output_schema)
        if unfit:
            made.reason = (f"its output has list or record fields ({', '.join(unfit[:5])}), which a "
                           "decision table cannot set")
            return made
    for _attempt in range(MAX_ATTEMPTS):
        try:
            raw = await decide(client, route="expression_step", system=system,
                               user=_user(purpose, name, inputs, output_schema, process_text, requirements or [],
                                          examples or [], problems), phase=f"{kind} step")
        except Exception as e:  # noqa: BLE001 — the step stays code
            made.reason = f"the model could not be asked: {e}"
            return made
        data = parse_json(raw, None)
        if not isinstance(data, dict):
            problems = ["the answer was not a JSON object"]
            continue
        if data.get("cannot"):
            made.reason = str(data["cannot"])[:400]
            return made
        if kind == "decision":
            data.setdefault("outputs", _output_fields(output_schema, data))
            list_field = per_item_field(output_schema)
            if list_field and not data.get("for_each"):
                problems = [f"the output record's '{list_field}' is a list with one decision per item: "
                            "use for_each / as / into / carry"]
                continue
            if data.get("hit_policy") not in ("first", "unique"):
                problems = ['hit_policy must be "first" or "unique": the step produces one record']
                continue
        problems, reproduced = check(kind, data, inputs, output_schema, examples or [])
        if not problems:
            made.definition, made.checked_examples = data, reproduced
            return made
    made.problems = problems
    made.reason = "; ".join(problems[:3])
    return made
