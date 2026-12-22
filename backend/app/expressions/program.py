"""
Type checking and evaluation (design §9.5.4).

    prog = compile_expression("lines.all(l, l.rejected_qty == 0)", {"lines": schema})
    prog.type            # bool
    prog.evaluate({"lines": [...]})

The checker catches, before anything runs: unknown names and fields (records
are closed), operators on the wrong types, a string compared with a field
whose domain cannot hold it (``status == 'shipped_late'``), function
arguments, and an output that cannot be the declared type.

Null: reading a field of a null object gives null (``shipment.status`` is null
when ``shipment`` is), so decision tables can test ``@null``; arithmetic,
ordering and ``&&``/``||`` on null are errors. ``has(x.f)`` is true when the
field is present and not null.

Evaluation is bounded: at most ``MAX_STEPS`` node visits per evaluation.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, DivisionByZero, InvalidOperation
from typing import Any, Optional

from app.expressions import types as ty
from app.expressions.functions import FUNCTIONS, EvalError, to_date, to_datetime, to_decimal
from app.expressions.syntax import (Binary, Call, Cond, ExpressionError, Has, Ident, Index, ListLit, Lit, Macro,
                                    MapLit, Member, Node, Unary, parse)

T = ty.T
MAX_STEPS = 200_000


class TypeCheckError(ExpressionError):
    pass


# ── Checking ──────────────────────────────────────────────────────────────


def _err(node: Node, message: str) -> TypeCheckError:
    return TypeCheckError(message, getattr(node, "pos", None))


def _lit_type(node: Lit) -> T:
    v = node.value
    if v is None:
        return ty.NULL
    if isinstance(v, bool):
        return ty.BOOL
    if node.is_decimal:
        return ty.DECIMAL
    if isinstance(v, int):
        return ty.INT
    return T("string", enum=(v,))


def _comparable(a: T, b: T) -> bool:
    if "dyn" in (a.kind, b.kind) or "null" in (a.kind, b.kind):
        return True
    if ty.is_number(a) and ty.is_number(b):
        return True
    dates = ("date", "datetime", "string")
    if a.kind in dates and b.kind in dates:
        return True
    return a.kind == b.kind


def _never_equal(a: T, b: T) -> Optional[str]:
    """Two value domains with nothing in common (a field and a literal it cannot hold)."""
    if a.enum and b.enum and not set(a.enum) & set(b.enum):
        lit, field = (a, b) if len(a.enum) <= len(b.enum) else (b, a)
        return (f"{', '.join(repr(v) for v in lit.enum)} is never a value here: it is one of "
                + ", ".join(repr(v) for v in field.enum))
    return None


class _Checker:
    def __init__(self, env: dict[str, T]):
        self.env = env

    def check(self, node: Node, scope: dict[str, T]) -> T:
        method = getattr(self, "_" + type(node).__name__.lower())
        return method(node, scope)

    def _lit(self, node: Lit, scope) -> T:
        return _lit_type(node)

    def _ident(self, node: Ident, scope) -> T:
        if node.name in scope:
            return scope[node.name]
        if node.name in self.env:
            return self.env[node.name]
        names = sorted(self.env)
        hint = ""
        if node.name in ("list", "_", "it"):
            hint = ("; macros are called on the list itself and name their variable, "
                    "e.g. lines.filter(l, l.qty > 0).map(l, l.line_no)")
        raise _err(node, f"unknown name '{node.name}'" + (f"; the inputs are {', '.join(names)}" if names
                                                          else "; there are no inputs") + hint)

    def _member(self, node: Member, scope) -> T:
        t = self.check(node.target, scope)
        if t.kind == "dyn":
            return ty.DYN
        if t.kind == "null":
            return ty.NULL
        if t.kind == "map":
            return ty.nullable(t.elem or ty.DYN)
        if t.kind == "object":
            f = t.field(node.name)
            if f is None:
                if t.closed:
                    names = [n for n, _ in t.props]
                    raise _err(node, f"no field '{node.name}'; the fields are {', '.join(names[:30])}")
                return ty.DYN
            return ty.nullable(f) if t.nullable else f
        raise _err(node, f"'.{node.name}' on {t}, which has no fields")

    def _index(self, node: Index, scope) -> T:
        t = self.check(node.target, scope)
        i = self.check(node.index, scope)
        if t.kind == "list":
            if i.kind not in ("int", "dyn"):
                raise _err(node, f"a list is indexed by an int, not {i}")
            return t.elem or ty.DYN
        if t.kind in ("map", "object"):
            if i.kind not in ("string", "dyn"):
                raise _err(node, f"a map is indexed by a string, not {i}")
            if t.kind == "object" and i.enum and len(i.enum) == 1:
                f = t.field(i.enum[0])
                if f is None and t.closed:
                    raise _err(node, f"no field {i.enum[0]!r}")
                return f or ty.DYN
            return ty.nullable(t.elem or ty.DYN)
        if t.kind == "dyn":
            return ty.DYN
        raise _err(node, f"{t} cannot be indexed")

    def _has(self, node: Has, scope) -> T:
        t = self.check(node.target.target, scope)
        if t.kind not in ("object", "map", "dyn", "null"):
            raise _err(node, f"has() needs a field of an object, not of {t}")
        if t.kind == "object" and t.closed and t.field(node.target.name) is None:
            raise _err(node, f"no field '{node.target.name}'")
        return ty.BOOL

    def _unary(self, node: Unary, scope) -> T:
        t = self.check(node.operand, scope)
        if node.op == "!":
            if t.kind not in ("bool", "dyn"):
                raise _err(node, f"! needs a bool, not {t}")
            return ty.BOOL
        if not (ty.is_number(t) or t.kind == "dyn"):
            raise _err(node, f"- needs a number, not {t}")
        return ty.not_null(T(t.kind))

    def _binary(self, node: Binary, scope) -> T:
        a = self.check(node.left, scope)
        b = self.check(node.right, scope)
        op = node.op
        if op in ("&&", "||"):
            for t in (a, b):
                if t.kind not in ("bool", "dyn"):
                    raise _err(node, f"{op} needs bools, not {t}")
            return ty.BOOL
        if op in ("==", "!="):
            if not _comparable(a, b):
                raise _err(node, f"{a} and {b} are never equal")
            never = _never_equal(a, b)
            if never:
                raise _err(node, never)
            return ty.BOOL
        if op in ("<", "<=", ">", ">="):
            if not _comparable(a, b) or a.kind in ("bool", "list", "map", "object", "null") \
                    or b.kind in ("bool", "list", "map", "object", "null"):
                raise _err(node, f"{a} and {b} cannot be ordered with {op}")
            return ty.BOOL
        if op == "in":
            if b.kind == "list":
                e = b.elem or ty.DYN
                if not _comparable(a, e):
                    raise _err(node, f"{a} is never in a {b}")
                if isinstance(node.right, ListLit) and a.enum:
                    bad = [i.value for i in node.right.items if isinstance(i, Lit) and isinstance(i.value, str)
                           and i.value not in a.enum]
                    if bad:
                        raise _err(node, f"{bad[0]!r} is never a value here: it is one of "
                                         + ", ".join(repr(v) for v in a.enum))
                return ty.BOOL
            if b.kind in ("map", "object", "dyn"):
                return ty.BOOL
            raise _err(node, f"'in' needs a list or a map on the right, not {b}")
        if op == "+":
            if ty.is_number(a) and ty.is_number(b):
                return ty.number_join(a, b)
            if a.kind == "string" and b.kind == "string":
                return ty.STRING
            if a.kind == "list" and b.kind == "list":
                return ty.list_of(ty.join(a.elem or ty.DYN, b.elem or ty.DYN))
            if "dyn" in (a.kind, b.kind):
                return ty.DYN
            raise _err(node, f"cannot add {a} and {b}" + ("; use string(x) to join text and numbers"
                                                          if "string" in (a.kind, b.kind) else ""))
        if op in ("-", "*", "/", "%"):
            if "dyn" in (a.kind, b.kind):
                return ty.DYN
            if not (ty.is_number(a) and ty.is_number(b)):
                raise _err(node, f"{op} needs numbers, not {a} and {b}")
            if op == "%":
                if a.kind != "int" or b.kind != "int":
                    raise _err(node, "% needs ints")
                return ty.INT
            if op == "/":
                return ty.DOUBLE if "double" in (a.kind, b.kind) else ty.DECIMAL
            return ty.number_join(a, b)
        raise _err(node, f"unknown operator {op}")

    def _cond(self, node: Cond, scope) -> T:
        t = self.check(node.test, scope)
        if t.kind not in ("bool", "dyn"):
            raise _err(node, f"the condition before ? must be a bool, not {t}")
        return ty.join(self.check(node.then, scope), self.check(node.other, scope))

    def _listlit(self, node: ListLit, scope) -> T:
        if not node.items:
            return ty.list_of(ty.DYN)
        out = None
        for item in node.items:
            t = self.check(item, scope)
            out = t if out is None else ty.join(out, t)
        if out.kind == "string" and out.enum:
            out = T("string", enum=out.enum)
        return ty.list_of(out)

    def _maplit(self, node: MapLit, scope) -> T:
        props = []
        literal = True
        for k, v in node.entries:
            kt = self.check(k, scope)
            vt = self.check(v, scope)
            if kt.kind not in ("string", "dyn"):
                raise _err(k, f"map keys are strings, not {kt}")
            if isinstance(k, Lit) and isinstance(k.value, str):
                props.append((k.value, vt))
            else:
                literal = False
        if literal and props:
            return T("object", props=tuple(props), closed=True)
        return ty.map_of(ty.DYN)

    def _call(self, node: Call, scope) -> T:
        fn = FUNCTIONS.get(node.name)
        if fn is None:
            raise _err(node, f"unknown function {node.name}()")
        args = [self.check(a, scope) for a in node.args]
        try:
            return fn[0](args)
        except TypeCheckError:
            raise
        except ExpressionError as e:
            raise _err(node, e.reason) from None

    def _macro(self, node: Macro, scope) -> T:
        t = self.check(node.target, scope)
        if t.kind not in ("list", "dyn"):
            raise _err(node, f"{node.name}() works on a list, not {t}")
        elem = ty.not_null(t.elem or ty.DYN) if t.kind == "list" else ty.DYN
        if node.var in self.env:
            raise _err(node, f"the variable '{node.var}' hides the input of that name; choose another")
        inner = {**scope, node.var: elem}
        types = [self.check(a, inner) for a in node.args]
        if node.name in ("all", "exists", "exists_one", "filter") or (node.name == "map" and len(types) == 2):
            if types[0].kind not in ("bool", "dyn"):
                raise _err(node, f"the condition in {node.name}() must be a bool, not {types[0]}")
        if node.name in ("all", "exists", "exists_one"):
            return ty.BOOL
        if node.name == "filter" or node.name == "sort_by":
            return t if t.kind == "list" else ty.list_of(ty.DYN)
        if node.name == "map":
            return ty.list_of(types[-1])
        if node.name == "group_by":
            return ty.map_of(t if t.kind == "list" else ty.list_of(ty.DYN))
        if node.name == "index_by":
            return ty.map_of(elem)
        if node.name == "sum_by":
            if not (ty.is_number(types[0]) or types[0].kind == "dyn"):
                raise _err(node, f"sum_by() adds numbers, not {types[0]}")
            return ty.not_null(T(types[0].kind)) if types[0].kind != "dyn" else ty.DYN
        raise _err(node, f"unknown macro {node.name}")


# ── Evaluation ────────────────────────────────────────────────────────────


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)


def _eq(a: Any, b: Any) -> bool:
    if _is_num(a) and _is_num(b):
        return to_decimal(a) == to_decimal(b)
    if isinstance(a, dt.date) or isinstance(b, dt.date):
        try:
            return _order(a, b) == 0
        except EvalError:
            return False
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_eq(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b or (a is None and b is None)


def _order(a: Any, b: Any) -> int:
    if a is None or b is None:
        raise EvalError("cannot order null")
    if _is_num(a) and _is_num(b):
        x, y = to_decimal(a), to_decimal(b)
    elif isinstance(a, dt.datetime) or isinstance(b, dt.datetime):
        x, y = to_datetime(a), to_datetime(b)
        if (x.tzinfo is None) != (y.tzinfo is None):
            raise EvalError("cannot compare a date-time with a time zone to one without")
    elif isinstance(a, dt.date) or isinstance(b, dt.date):
        x, y = to_date(a), to_date(b)
    elif isinstance(a, str) and isinstance(b, str):
        x, y = a, b
    else:
        raise EvalError(f"cannot order {type(a).__name__} and {type(b).__name__}")
    return (x > y) - (x < y)


def _arith(op: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        raise EvalError(f"{op} with null")
    if not (_is_num(a) and _is_num(b)):
        raise EvalError(f"{op} needs numbers")
    try:
        if op == "%":
            if not (isinstance(a, int) and isinstance(b, int)):
                raise EvalError("% needs ints")
            if b == 0:
                raise EvalError("% by zero")
            return a % b
        if isinstance(a, float) or isinstance(b, float):
            x, y = float(a), float(b)
            if op == "/" and y == 0:
                raise EvalError("division by zero")
            return {"+": x + y, "-": x - y, "*": x * y}.get(op) if op != "/" else x / y
        if op == "/":
            if to_decimal(b) == 0:
                raise EvalError("division by zero")
            return to_decimal(a) / to_decimal(b)
        if isinstance(a, Decimal) or isinstance(b, Decimal):
            x, y = to_decimal(a), to_decimal(b)
        else:
            x, y = a, b
        return x + y if op == "+" else x - y if op == "-" else x * y
    except (InvalidOperation, DivisionByZero) as e:
        raise EvalError(f"arithmetic error: {e}") from None


class _Evaluator:
    def __init__(self, values: dict):
        self.values = values
        self.steps = 0

    def eval(self, node: Node, scope: dict) -> Any:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise EvalError(f"the expression took more than {MAX_STEPS} steps")
        return getattr(self, "_" + type(node).__name__.lower())(node, scope)

    def _lit(self, node: Lit, scope):
        return Decimal(node.value) if node.is_decimal else node.value

    def _ident(self, node: Ident, scope):
        if node.name in scope:
            return scope[node.name]
        if node.name in self.values:
            return self.values[node.name]
        return None

    def _member(self, node: Member, scope):
        target = self.eval(node.target, scope)
        if target is None:
            return None
        if isinstance(target, dict):
            return target.get(node.name)
        raise EvalError(f"'.{node.name}' on {type(target).__name__}", node.pos)

    def _index(self, node: Index, scope):
        target = self.eval(node.target, scope)
        i = self.eval(node.index, scope)
        if target is None:
            return None
        if isinstance(target, list):
            if not isinstance(i, int) or isinstance(i, bool):
                raise EvalError("a list index must be an int", node.pos)
            if not -len(target) <= i < len(target):
                raise EvalError(f"index {i} is outside a list of {len(target)}", node.pos)
            return target[i]
        if isinstance(target, dict):
            return target.get(i if isinstance(i, str) else str(i))
        raise EvalError(f"{type(target).__name__} cannot be indexed", node.pos)

    def _has(self, node: Has, scope):
        target = self.eval(node.target.target, scope)
        return isinstance(target, dict) and target.get(node.target.name) is not None

    def _unary(self, node: Unary, scope):
        v = self.eval(node.operand, scope)
        if node.op == "!":
            if not isinstance(v, bool):
                raise EvalError(f"! of {'null' if v is None else type(v).__name__}", node.pos)
            return not v
        if not _is_num(v):
            raise EvalError("- of a non-number", node.pos)
        return -v

    def _binary(self, node: Binary, scope):
        op = node.op
        if op in ("&&", "||"):
            a = self.eval(node.left, scope)
            if not isinstance(a, bool):
                raise EvalError(f"{op} on {'null' if a is None else type(a).__name__}", node.pos)
            if (op == "&&" and not a) or (op == "||" and a):
                return a
            b = self.eval(node.right, scope)
            if not isinstance(b, bool):
                raise EvalError(f"{op} on {'null' if b is None else type(b).__name__}", node.pos)
            return b
        a = self.eval(node.left, scope)
        b = self.eval(node.right, scope)
        try:
            if op == "==":
                return _eq(a, b)
            if op == "!=":
                return not _eq(a, b)
            if op in ("<", "<=", ">", ">="):
                c = _order(a, b)
                return {"<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0}[op]
            if op == "in":
                if isinstance(b, list):
                    return any(_eq(a, x) for x in b)
                if isinstance(b, dict):
                    return a in b
                if b is None:
                    raise EvalError("'in' null")
                raise EvalError(f"'in' needs a list or a map, not {type(b).__name__}")
            if op == "+" and isinstance(a, str) and isinstance(b, str):
                return a + b
            if op == "+" and isinstance(a, list) and isinstance(b, list):
                return a + b
            return _arith(op, a, b)
        except EvalError as e:
            raise EvalError(e.reason, node.pos) from None

    def _cond(self, node: Cond, scope):
        test = self.eval(node.test, scope)
        if not isinstance(test, bool):
            raise EvalError(f"the condition before ? is {'null' if test is None else type(test).__name__}",
                            node.pos)
        return self.eval(node.then if test else node.other, scope)

    def _listlit(self, node: ListLit, scope):
        return [self.eval(i, scope) for i in node.items]

    def _maplit(self, node: MapLit, scope):
        out = {}
        for k, v in node.entries:
            key = self.eval(k, scope)
            if not isinstance(key, str):
                raise EvalError("map keys are strings", node.pos)
            out[key] = self.eval(v, scope)
        return out

    def _call(self, node: Call, scope):
        args = [self.eval(a, scope) for a in node.args]
        try:
            return FUNCTIONS[node.name][1](*args)
        except EvalError as e:
            raise EvalError(e.reason, node.pos) from None
        except (TypeError, ValueError, ArithmeticError) as e:
            raise EvalError(f"{node.name}(): {e}", node.pos) from None

    def _macro(self, node: Macro, scope):
        items = self.eval(node.target, scope)
        if items is None:
            raise EvalError(f"{node.name}() of null", node.pos)
        if not isinstance(items, list):
            raise EvalError(f"{node.name}() of {type(items).__name__}", node.pos)

        def run(arg, item):
            return self.eval(arg, {**scope, node.var: item})

        def pred(item, arg):
            v = run(arg, item)
            if not isinstance(v, bool):
                raise EvalError(f"the condition in {node.name}() is {'null' if v is None else type(v).__name__}",
                                node.pos)
            return v

        name, args = node.name, node.args
        if name == "all":
            return all(pred(i, args[0]) for i in items)
        if name == "exists":
            return any(pred(i, args[0]) for i in items)
        if name == "exists_one":
            return sum(1 for i in items if pred(i, args[0])) == 1
        if name == "filter":
            return [i for i in items if pred(i, args[0])]
        if name == "map":
            if len(args) == 2:
                return [run(args[1], i) for i in items if pred(i, args[0])]
            return [run(args[0], i) for i in items]
        if name == "sort_by":
            keyed = [(run(args[0], i), i) for i in items]
            import functools

            return [i for _, i in sorted(keyed, key=functools.cmp_to_key(lambda x, y: _order(x[0], y[0])))]
        if name in ("group_by", "index_by"):
            out: dict = {}
            for i in items:
                k = run(args[0], i)
                key = k if isinstance(k, str) else FUNCTIONS["string"][1](k)
                if key is None:
                    raise EvalError(f"{name}() key is null", node.pos)
                if name == "group_by":
                    out.setdefault(key, []).append(i)
                else:
                    if key in out:
                        raise EvalError(f"index_by(): two items have the key {key!r}", node.pos)
                    out[key] = i
            return out
        if name == "sum_by":
            total: Any = 0
            for i in items:
                v = run(args[0], i)
                if v is None:
                    raise EvalError("sum_by() met a null", node.pos)
                total = _arith("+", total, v)
            return total
        raise EvalError(f"unknown macro {name}", node.pos)


# ── Binding inputs and plain outputs ──────────────────────────────────────

_INT_TEXT = re.compile(r"^-?\d+$")


def bind(value: Any, t: T) -> Any:
    """A JSON value given for type ``t``, in run-time form: decimals exact, an
    integer written as text (``"1"`` at a run-input boundary) read as an int."""
    if value is None:
        return None
    if t.kind == "decimal" and _is_num(value) or (t.kind == "decimal" and isinstance(value, str)):
        try:
            return to_decimal(value)
        except EvalError:
            return value
    if t.kind == "int" and isinstance(value, str) and _INT_TEXT.match(value.strip()):
        return int(value)
    if t.kind == "list" and isinstance(value, list):
        return [bind(v, t.elem or ty.DYN) for v in value]
    if t.kind == "map" and isinstance(value, dict):
        return {k: bind(v, t.elem or ty.DYN) for k, v in value.items()}
    if t.kind == "object" and isinstance(value, dict):
        return {k: bind(v, t.field(k) or ty.DYN) for k, v in value.items()}
    return value


def plain(value: Any, t: Optional[T] = None) -> Any:
    """A run-time value as JSON: decimals as numbers (text when the declared
    type is a decimal string), dates as ISO text."""
    if isinstance(value, Decimal):
        if t is not None and t.kind == "int" and value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [plain(v, (t.elem if t is not None and t.kind == "list" else None)) for v in value]
    if isinstance(value, dict):
        return {k: plain(v, (t.field(k) if t is not None and t.kind == "object" else
                             t.elem if t is not None and t.kind == "map" else None)) for k, v in value.items()}
    return value


# ── Programs ──────────────────────────────────────────────────────────────


@dataclass
class Program:
    text: str
    tree: Node
    type: T
    env: dict

    def evaluate(self, values: dict) -> Any:
        bound = {k: bind(values.get(k), t) for k, t in self.env.items() if k in (values or {})}
        for k, v in (values or {}).items():
            bound.setdefault(k, v)
        return _Evaluator(bound).eval(self.tree, {})


def compile_expression(text: str, env: dict, *, expect: Optional[T] = None) -> Program:
    """Parse and type-check ``text`` over ``env`` (``{name: T}`` or ``{name: JSON Schema}``).
    ``expect``: the type the result must be assignable to."""
    types_env = {k: (v if isinstance(v, T) else ty.from_schema(v)) for k, v in (env or {}).items()}
    tree = parse(text)
    result = _Checker(types_env).check(tree, {})
    if expect is not None and not ty.assignable(result, expect):
        raise TypeCheckError(f"the result is {result}, but {expect} is expected")
    return Program(text=text, tree=tree, type=result, env=types_env)


def evaluate(text: str, values: dict, env: Optional[dict] = None) -> Any:
    """Compile and run once. Without ``env`` every input is ``dyn``."""
    env = env if env is not None else {k: ty.DYN for k in values or {}}
    return compile_expression(text, env).evaluate(values)
