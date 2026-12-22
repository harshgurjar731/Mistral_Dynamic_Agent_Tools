"""
Transforms (design §9.5.3): named values computed from a step's inputs.

    {
      "let":     {"rejected": "lines.filter(l, l.rejected_qty > 0)"},
      "outputs": {"inspection_result": "…", "any_rejected": "size(rejected) > 0"}
    }

``let`` values are computed in order; each may use the inputs and the ``let``
values before it, and the outputs may use all of them. Every expression is
type-checked when the transform is compiled; an output declared in
``output_schema`` must be assignable to its declared type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.expressions import types as ty
from app.expressions.program import Program, compile_expression, plain
from app.expressions.syntax import ExpressionError

MAX_VALUES = 100
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class TransformError(ExpressionError):
    pass


@dataclass
class Transform:
    lets: list[tuple[str, Program]]
    outputs: list[tuple[str, Program]]

    def run(self, values: dict) -> dict:
        scope = dict(values or {})
        for name, prog in self.lets:
            scope[name] = prog.evaluate(scope)
        return {name: plain(prog.evaluate(scope), prog.type) for name, prog in self.outputs}

    def types(self) -> dict:
        return {name: prog.type for name, prog in self.outputs}

    def output_schema(self) -> dict:
        return {"type": "object", "properties": {n: ty.to_schema(t) for n, t in self.types().items()}}


def compile_transform(definition: dict, env: dict, *, output_schema: Optional[dict] = None) -> Transform:
    if not isinstance(definition, dict) or not isinstance(definition.get("outputs"), dict) \
            or not definition["outputs"]:
        raise TransformError("a transform is {\"outputs\": {name: expression}} with at least one output")
    lets_raw = definition.get("let") or {}
    if not isinstance(lets_raw, dict):
        raise TransformError("'let' is {name: expression}")
    if len(lets_raw) + len(definition["outputs"]) > MAX_VALUES:
        raise TransformError(f"at most {MAX_VALUES} values")
    scope = {k: (v if isinstance(v, ty.T) else ty.from_schema(v)) for k, v in (env or {}).items()}
    expected = ty.from_schema(output_schema) if output_schema else None
    lets: list = []
    for name, text in lets_raw.items():
        if not _NAME.match(str(name)) or name in scope:
            raise TransformError(f"let name {name!r} must be a new identifier")
        try:
            prog = compile_expression(str(text), scope)
        except ExpressionError as e:
            raise TransformError(f"let {name}: {e}") from None
        lets.append((name, prog))
        scope[name] = prog.type
    outputs: list = []
    for name, text in definition["outputs"].items():
        if not _NAME.match(str(name)):
            raise TransformError(f"output name {name!r} must be an identifier")
        want = expected.field(name) if expected is not None and expected.kind == "object" else None
        if expected is not None and expected.kind == "object" and expected.closed and want is None:
            raise TransformError(f"output {name} is not in the output record "
                                 f"({', '.join(n for n, _ in expected.props)})")
        try:
            prog = compile_expression(str(text), scope, expect=want)
        except ExpressionError as e:
            raise TransformError(f"output {name}: {e}") from None
        outputs.append((name, prog))
    if expected is not None and expected.kind == "object":
        missing = [n for n, t in expected.props if not t.nullable and n not in dict(outputs)]
        if missing:
            raise TransformError(f"the output record needs {', '.join(missing)}, which the transform does not set")
    return Transform(lets, outputs)
