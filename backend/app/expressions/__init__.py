"""
The expression language (design §9.5): a typed, side-effect-free subset of CEL
for transforms, decision tables and API mappings.

    from app.expressions import compile_expression, evaluate
    prog = compile_expression("a + b", {"a": {"type": "integer"}, "b": {"type": "integer"}})
    prog.evaluate({"a": 1, "b": 2})   # 3
"""

from app.expressions.functions import SIGNATURES, EvalError  # noqa: F401
from app.expressions.program import (Program, TypeCheckError, bind, compile_expression, evaluate,  # noqa: F401
                                     plain)
from app.expressions.syntax import ExpressionError, parse  # noqa: F401
