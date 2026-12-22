"""
Decision tables (design §9.6).

    {
      "hit_policy": "first",                       # first | unique | collect
      "inputs": [{"name": "status", "expr": "shipment.shipment_status"}, …],
      "outputs": {"decision": {"type": "string", "enum": ["recorded", "rejected"]}, …},
      "rules": [
        {"when": ["@null", "-", …], "then": {"decision": "rejected", "reason": "UNKNOWN_SHIPMENT"}},
        {"when": ["in(['planned','picking'])", "-", …], "then": {…}},
        {"when": ["-", "-", …], "then": {"decision": "recorded", "reason": null}}
      ]
    }

A cell tests its column's value: ``-`` (or empty) matches anything; ``@null``
/ ``@not_found`` match null and ``@not_null`` anything else; ``< 5``, ``>= 3``,
``!= 'x'`` compare; ``in(['a', 'b'])`` / ``not_in([…])`` test membership;
``between(1, 9)`` is inclusive; a cell that uses ``_`` is a predicate on the
value (``_ > 0 && _ < 10``); anything else is a value the column must equal
(``'shipped'``, ``true``, ``3``).

**Per item.** A table can decide each item of a list instead of one record::

    {"for_each": "parsed.confirmations", "as": "c", "into": "verdicts",
     "carry": {"shipment_no": "c.shipment_no"},
     "hit_policy": "first", "inputs": [{"name": "status", "expr": "c.status"}, …], "rules": […]}

The input columns and cells read the item (``c``) and the step's inputs; each
item gets one decision. The output is ``{"verdicts": [{shipment_no, …outputs}, …]}``
— the carried fields (which item it is) beside the rule's outputs, in the
list's order — and the matched rules are one list per item.

``then`` holds plain values (strings, numbers, booleans, null). Checks
(``check``): every cell type-checks against its column; every output value is
in its declared domain (C4); with ``unique``, no two rules match the same
inputs; the table covers every input (C8) — both found by evaluating the rules
on the combinations of each column's boundary values; with ``first``, a rule
that can never be reached is reported.
"""

from __future__ import annotations

import itertools
import random
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from app.expressions import types as ty
from app.expressions.functions import EvalError
from app.expressions.program import Program, bind, compile_expression, plain
from app.expressions.syntax import ExpressionError, Lit, Node, parse

HIT_POLICIES = ("first", "unique", "collect")
MAX_RULES = 200
MAX_COMBINATIONS = 20_000
_OTHER = "\u0000other"          # a value equal to no literal in a column


class DecisionError(ExpressionError):
    pass


def cell_expression(cell: Any) -> Optional[str]:
    """The predicate over ``_`` a cell means; None for "any"."""
    if cell is None:
        return None
    if isinstance(cell, bool):
        return "_ == true" if cell else "_ == false"
    if isinstance(cell, (int, float, Decimal)):
        return f"_ == {cell}"
    text = str(cell).strip()
    if text in ("", "-", "*", "any"):
        return None
    if text in ("@null", "@not_found", "@missing"):
        return "_ == null"
    if text in ("@not_null", "@found"):
        return "_ != null"
    m = re.match(r"^(<=|>=|!=|==|<|>)\s*(.+)$", text)
    if m:
        return f"_ {m.group(1)} ({m.group(2)})"
    m = re.match(r"^(not_in|in)\s*\(\s*(\[.*\])\s*\)$", text, re.S) or re.match(r"^(not_in|in)\s+(\[.*\])$", text,
                                                                                    re.S)
    if m:
        return f"_ in {m.group(2)}" if m.group(1) == "in" else f"!(_ in {m.group(2)})"
    m = re.match(r"^between\s*\((.+),(.+)\)$", text, re.S)
    if m:
        return f"_ >= ({m.group(1).strip()}) && _ <= ({m.group(2).strip()})"
    if re.search(r"(?<![A-Za-z0-9_'\"])_(?![A-Za-z0-9_])", text):
        return text
    return f"_ == ({text})"


@dataclass
class Column:
    name: str
    expr: str
    program: Program


@dataclass
class Rule:
    index: int                    # 1-based
    cells: list                   # Program | None per column
    texts: list
    then: dict
    note: str = ""


@dataclass
class Each:
    """A per-item table: the list it decides, the item's name, where the decisions go."""
    items: Program
    name: str
    into: str
    carry: dict                                          # output field → Program over the item


@dataclass
class Table:
    hit_policy: str
    columns: list[Column]
    rules: list[Rule]
    outputs: dict = field(default_factory=dict)          # name → T
    problems: list[dict] = field(default_factory=list)   # from check()
    each: Optional[Each] = None

    # ── Evaluation ──

    def column_values(self, values: dict) -> list:
        return [c.program.evaluate(values) for c in self.columns]

    def matches(self, rule: Rule, row: list) -> bool:
        for prog, value in zip(rule.cells, row):
            if prog is None:
                continue
            try:
                if prog.evaluate({"_": value}) is not True:
                    return False
            except EvalError:
                return False
        return True

    def decide(self, values: dict) -> dict:
        """``{"output": …, "rules": [matched indexes]}``; raises DecisionError when no
        rule matches (or, with ``unique``, more than one). A per-item table decides
        each item: ``{"output": {into: [records]}, "rules": [[indexes] per item]}``."""
        if self.each is None:
            return self._decide_one(values)
        each = self.each
        items = each.items.evaluate(values)
        if items is None:
            items = []
        if not isinstance(items, list):
            raise DecisionError(f"for_each ({each.items.text}) is not a list")
        records, rules = [], []
        for i, item in enumerate(items):
            scope = {**values, each.name: plain(item)}
            try:
                one = self._decide_one(scope)
            except DecisionError as e:
                raise DecisionError(f"item {i + 1} of {each.items.text}: {e.reason}") from None
            carried = {k: plain(p.evaluate(scope)) for k, p in each.carry.items()}
            records.append({**carried, **one["output"]})
            rules.append(one["rules"])
        return {"output": {each.into: records}, "rules": rules}

    def _decide_one(self, values: dict) -> dict:
        row = self.column_values(values)
        hits = [r for r in self.rules if self.matches(r, row)]
        shown = {c.name: plain(v) for c, v in zip(self.columns, row)}
        if not hits:
            raise DecisionError(f"no rule matches {shown}")
        if self.hit_policy == "collect":
            return {"output": [dict(r.then) for r in hits], "rules": [r.index for r in hits], "inputs": shown}
        if self.hit_policy == "unique" and len(hits) > 1:
            raise DecisionError(f"rules {', '.join(str(r.index) for r in hits)} all match {shown} "
                                "(hit policy unique)")
        return {"output": dict(hits[0].then), "rules": [hits[0].index], "inputs": shown}

    # ── Checks ──

    def _candidates(self, i: int) -> list:
        col = self.columns[i]
        t = col.program.type
        values: list = []
        if t.enum:
            values.extend(t.enum)
        if t.kind == "bool":
            values.extend([True, False])
        for rule in self.rules:
            for lit in _literals(rule.cells[i]):
                if isinstance(lit, bool):
                    values.extend([True, False])
                elif isinstance(lit, int):
                    values.extend([lit - 1, lit, lit + 1])
                elif isinstance(lit, Decimal):
                    values.extend([lit - Decimal("0.01"), lit, lit + Decimal("0.01")])
                elif isinstance(lit, str):
                    values.append(lit)
                elif isinstance(lit, list):
                    values.extend(lit)
        if not t.enum and t.kind in ("string", "dyn"):
            values.append(_OTHER)
        if t.kind in ("int", "decimal", "double") and not values:
            values.extend([-1, 0, 1])
        if t.nullable or t.kind in ("dyn", "null") or any(r.texts[i] in ("@null", "@not_found", "@missing")
                                                          for r in self.rules):
            values.append(None)
        out = []
        for v in values:
            if not any(_same(v, o) for o in out):
                out.append(v)
        return out or [None]

    def check(self) -> list[dict]:
        problems: list[dict] = []
        for rule in self.rules:
            for name, value in rule.then.items():
                t = self.outputs.get(name)
                if t is not None and t.enum and value is not None and value not in t.enum:
                    problems.append({"code": "C4", "rule": rule.index, "message":
                                     f"rule {rule.index} sets {name} to {value!r}, which is not one of "
                                     + ", ".join(repr(v) for v in t.enum)})
                elif t is not None and value is None and not t.nullable:
                    problems.append({"code": "C4", "rule": rule.index,
                                     "message": f"rule {rule.index} leaves {name} empty, which it may not be"})
            unknown = sorted(set(rule.then) - set(self.outputs)) if self.outputs else []
            if unknown:
                problems.append({"code": "C2", "rule": rule.index,
                                 "message": f"rule {rule.index} sets {', '.join(unknown)}, which are not outputs"})
        candidates = [self._candidates(i) for i in range(len(self.columns))]
        combos = 1
        for c in candidates:
            combos *= len(c)
        if combos <= MAX_COMBINATIONS:
            rows = itertools.product(*candidates)
        else:
            rng = random.Random(0)
            rows = (tuple(rng.choice(c) for c in candidates) for _ in range(MAX_COMBINATIONS))
        overlaps: dict = {}
        gaps: list = []
        first_hits: set = set()
        for row in rows:
            row = list(row)
            hits = [r.index for r in self.rules if self.matches(r, row)]
            if hits:
                first_hits.add(hits[0])
            if not hits and len(gaps) < 3:
                gaps.append(_show(self.columns, row))
            if self.hit_policy == "unique" and len(hits) > 1:
                overlaps.setdefault(tuple(hits[:2]), _show(self.columns, row))
        for (a, b), example in list(overlaps.items())[:5]:
            problems.append({"code": "C8", "rules": [a, b], "message":
                             f"rules {a} and {b} both match {example} (hit policy unique)"})
        for example in gaps:
            problems.append({"code": "C8", "message": f"no rule matches {example}; add a rule or a last "
                                                      "row of '-' for everything else"})
        if self.hit_policy == "first":
            for rule in self.rules:
                if rule.index not in first_hits:
                    problems.append({"code": "C8", "severity": "warning", "rule": rule.index, "message":
                                     f"rule {rule.index} is never reached: earlier rules match all its cases"})
        self.problems = problems
        return problems


def _literals(prog: Optional[Program]) -> list:
    if prog is None:
        return []
    out: list = []

    def walk(node: Node):
        if isinstance(node, Lit) and node.value is not None:
            out.append(Decimal(node.value) if node.is_decimal else node.value)
        for value in vars(node).values():
            if isinstance(value, Node):
                walk(value)
            elif isinstance(value, list):
                for v in value:
                    if isinstance(v, Node):
                        walk(v)
                    elif isinstance(v, tuple):
                        for x in v:
                            if isinstance(x, Node):
                                walk(x)
    walk(prog.tree)
    return out


def _same(a, b) -> bool:
    if type(a) is not type(b):
        return False
    return a == b


def _show(columns: list[Column], row: list) -> dict:
    return {c.name: ("(something else)" if v == _OTHER else plain(v)) for c, v in zip(columns, row)}


def compile_table(definition: dict, env: dict, *, outputs: Optional[dict] = None) -> Table:
    """A table from its JSON definition, type-checked against ``env`` (``{name: T or JSON Schema}``).
    ``outputs``: ``{name: JSON Schema}`` of what ``then`` may set (overrides the definition's own)."""
    if not isinstance(definition, dict):
        raise DecisionError("a decision table is an object with hit_policy, inputs and rules")
    policy = str(definition.get("hit_policy") or "first")
    if policy not in HIT_POLICIES:
        raise DecisionError(f"hit_policy is one of {', '.join(HIT_POLICIES)}")
    raw_inputs = definition.get("inputs") or []
    if not raw_inputs:
        raise DecisionError("a decision table needs at least one input column")
    each = None
    if definition.get("for_each"):
        each, env = _each(definition, env)
        if policy == "collect":
            raise DecisionError("a per-item table decides one record per item: hit_policy first or unique")
    columns: list[Column] = []
    for i, item in enumerate(raw_inputs):
        if isinstance(item, str):
            name, expr = re.sub(r"[^A-Za-z0-9_]+", "_", item).strip("_") or f"input_{i + 1}", item
        elif isinstance(item, dict) and item.get("expr"):
            name, expr = str(item.get("name") or f"input_{i + 1}"), str(item["expr"])
        else:
            raise DecisionError(f"input {i + 1} needs an expression")
        try:
            columns.append(Column(name, expr, compile_expression(expr, env)))
        except ExpressionError as e:
            raise DecisionError(f"input {name} ({expr}): {e}") from None
    raw_rules = definition.get("rules") or []
    if not raw_rules:
        raise DecisionError("a decision table needs rules")
    if len(raw_rules) > MAX_RULES:
        raise DecisionError(f"at most {MAX_RULES} rules")
    out_schemas = outputs if outputs is not None else (definition.get("outputs") or {})
    out_types = {k: ty.from_schema(v) for k, v in out_schemas.items()} if isinstance(out_schemas, dict) else {}
    rules: list[Rule] = []
    for n, raw in enumerate(raw_rules, 1):
        when = raw.get("when") if isinstance(raw, dict) else None
        then = raw.get("then") if isinstance(raw, dict) else None
        if not isinstance(when, list) or len(when) != len(columns):
            raise DecisionError(f"rule {n} needs one cell per input ({len(columns)})")
        if not isinstance(then, dict) or not then:
            raise DecisionError(f"rule {n} needs 'then' with the outputs it sets")
        for k, v in then.items():
            if isinstance(v, (dict, list)):
                raise DecisionError(f"rule {n}: {k} must be a plain value (text, number, true/false or null)")
        cells, texts = [], []
        for col, cell in zip(columns, when):
            text = cell_expression(cell)
            texts.append(str(cell).strip() if cell is not None else "-")
            if text is None:
                cells.append(None)
                continue
            try:
                cells.append(compile_expression(text, {**{k: v for k, v in env.items()}, "_": col.program.type},
                                                expect=ty.BOOL))
            except ExpressionError as e:
                raise DecisionError(f"rule {n}, {col.name} cell {cell!r}: {e.reason}") from None
        rules.append(Rule(n, cells, texts, dict(then), str(raw.get("note") or "")))
    return Table(policy, columns, rules, out_types, each=each)


def _each(definition: dict, env: dict) -> tuple[Each, dict]:
    """The per-item part of ``definition``, and the environment its columns see."""
    name = str(definition.get("as") or "item")
    into = str(definition.get("into") or "")
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
        raise DecisionError(f"'as' ({name!r}) must be a name")
    if not into:
        raise DecisionError("a per-item table needs 'into': the output list its decisions go to")
    if name in env:
        raise DecisionError(f"'as' ({name!r}) hides the input of that name; pick another")
    try:
        items = compile_expression(str(definition["for_each"]), env)
    except ExpressionError as e:
        raise DecisionError(f"for_each ({definition['for_each']}): {e}") from None
    if items.type.kind not in ("list", "dyn"):
        raise DecisionError(f"for_each ({definition['for_each']}) is {items.type}, not a list")
    elem = items.type.elem if items.type.kind == "list" and items.type.elem is not None else ty.DYN
    item_env = {**{k: (v if isinstance(v, ty.T) else ty.from_schema(v)) for k, v in env.items()},
                name: ty.not_null(elem) if elem.kind != "dyn" else elem}
    carry = {}
    raw_carry = definition.get("carry") or {}
    if not isinstance(raw_carry, dict):
        raise DecisionError("'carry' is {output field: expression over the item}")
    for field_name, expr in raw_carry.items():
        try:
            carry[str(field_name)] = compile_expression(str(expr), item_env)
        except ExpressionError as e:
            raise DecisionError(f"carry {field_name} ({expr}): {e}") from None
    return Each(items, name, into, carry), item_env


def item_outputs(output_schema: Optional[dict], definition: dict) -> Optional[dict]:
    """What each item's ``then`` may set: the output list's item fields, less the carried ones."""
    into = str(definition.get("into") or "")
    props = ((output_schema or {}).get("properties") or {}).get(into) or {}
    item = props.get("items") if isinstance(props, dict) else None
    fields = (item or {}).get("properties") if isinstance(item, dict) else None
    if not isinstance(fields, dict):
        return None
    carried = set((definition.get("carry") or {}))
    return {k: v for k, v in fields.items() if k not in carried}


def decide(definition: dict, env: dict, values: dict) -> dict:
    return compile_table(definition, env).decide(values)


__all__ = ["DecisionError", "Table", "compile_table", "decide", "cell_expression", "bind", "item_outputs"]
