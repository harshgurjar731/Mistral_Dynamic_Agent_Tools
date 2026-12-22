"""
Platform functions (design §9.5.2). All pure and typed: each has a type rule
(``check(arg types) -> result type``, raising ``ExpressionError`` with what is
wrong) and an implementation over run-time values.

Run-time values: ``int``, ``Decimal`` (decimal), ``float`` (double), ``str``,
``bool``, ``None``, ``list``, ``dict``, ``datetime.date``, ``datetime.datetime``.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable

from app.expressions import types as ty
from app.expressions.syntax import ExpressionError

T = ty.T

#: A pattern or text longer than this is refused by matches() (no runaway regexes).
MAX_PATTERN = 200
MAX_MATCH_TEXT = 10_000


class EvalError(ExpressionError):
    """A failure while evaluating: a null where a value is needed, a bad date, require()."""


# ── Conversions shared with the evaluator ─────────────────────────────────


def to_decimal(v: Any) -> Decimal:
    if isinstance(v, bool):
        raise EvalError("a boolean is not a number")
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str):
        try:
            return Decimal(v.strip())
        except InvalidOperation:
            raise EvalError(f"{v!r} is not a number") from None
    raise EvalError(f"{_kind(v)} is not a number")


def to_date(v: Any) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str):
        text = v.strip()
        try:
            if len(text) == 10:
                return dt.date.fromisoformat(text)
            return to_datetime(text).date()
        except ValueError:
            raise EvalError(f"{v!r} is not a date (YYYY-MM-DD)") from None
    raise EvalError(f"{_kind(v)} is not a date")


def to_datetime(v: Any) -> dt.datetime:
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        text = v.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return dt.datetime.fromisoformat(text)
        except ValueError:
            raise EvalError(f"{v!r} is not a date-time (ISO 8601)") from None
    raise EvalError(f"{_kind(v)} is not a date-time")


def _kind(v: Any) -> str:
    if v is None:
        return "null"
    return {bool: "a boolean", int: "an integer", float: "a number", str: "text", list: "a list",
            dict: "a map", Decimal: "a decimal"}.get(type(v), type(v).__name__)


def _need(v: Any, what: str, fn: str) -> Any:
    if v is None:
        raise EvalError(f"{fn}() got null for its {what}")
    return v


# ── Type rule helpers ─────────────────────────────────────────────────────


def _arity(name: str, args: list, lo: int, hi: int) -> None:
    if not lo <= len(args) <= hi:
        want = str(lo) if lo == hi else f"{lo} to {hi}"
        raise ExpressionError(f"{name}() takes {want} argument(s), not {len(args)}")


def _want(name: str, t: T, kinds: tuple, what: str = "argument") -> None:
    if t.kind == "dyn" or t.kind in kinds:
        return
    raise ExpressionError(f"{name}() needs {' or '.join(kinds)} for its {what}, not {t}")


def _elem(t: T) -> T:
    return (t.elem or ty.DYN) if t.kind == "list" else ty.DYN


# ── The functions ─────────────────────────────────────────────────────────


def _c_size(a):
    _arity("size", a, 1, 1)
    _want("size", a[0], ("list", "map", "string", "object"))
    return ty.INT


def _size(x):
    return len(_need(x, "value", "size"))


def _numbers_of(name: str, a: list) -> T:
    if len(a) == 1 and a[0].kind == "list":
        e = _elem(a[0])
        if e.kind != "dyn" and not ty.is_number(e) and name == "sum":
            raise ExpressionError(f"sum() needs a list of numbers, not {a[0]}")
        return ty.not_null(e) if e.kind != "dyn" else ty.DYN
    _arity(name, a, 1, 50)
    out = a[0]
    for t in a[1:]:
        out = ty.join(out, t)
    return out


def _c_sum(a):
    _arity("sum", a, 1, 1)
    _want("sum", a[0], ("list",))
    t = _numbers_of("sum", a)
    return t if t.kind != "dyn" else ty.DYN


def _sum(xs):
    total: Any = 0
    for x in _need(xs, "list", "sum"):
        if x is None:
            raise EvalError("sum() met a null in the list")
        total = _add(total, x)
    return total


def _add(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return float(a) + float(b)
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return to_decimal(a) + to_decimal(b)
    return a + b


def _minmax(name: str, pick: Callable):
    def impl(*xs):
        values = list(xs[0]) if len(xs) == 1 and isinstance(xs[0], list) else list(xs)
        if not values:
            raise EvalError(f"{name}() of an empty list")
        if any(v is None for v in values):
            raise EvalError(f"{name}() met a null")
        try:
            return pick(values)
        except TypeError:
            raise EvalError(f"{name}() cannot compare these values") from None
    return impl


def _c_minmax(name):
    def check(a):
        return _numbers_of(name, a) if not (len(a) == 1 and a[0].kind == "list") else ty.not_null(_elem(a[0]))
    return check


def _c_list_same(name):
    def check(a):
        _arity(name, a, 1, 1)
        _want(name, a[0], ("list",))
        return a[0] if a[0].kind == "list" else ty.list_of(ty.DYN)
    return check


def _distinct(xs):
    out, seen = [], []
    for x in _need(xs, "list", "distinct"):
        if x not in seen:
            seen.append(x)
            out.append(x)
    return out


def _c_first(a):
    _arity("first", a, 1, 1)
    _want("first", a[0], ("list",))
    return ty.nullable(_elem(a[0]))


def _first(xs):
    xs = _need(xs, "list", "first")
    return xs[0] if xs else None


def _c_flatten(a):
    _arity("flatten", a, 1, 1)
    _want("flatten", a[0], ("list",))
    inner = _elem(a[0])
    return ty.list_of(_elem(inner)) if inner.kind == "list" else ty.list_of(ty.DYN)


def _flatten(xs):
    out = []
    for x in _need(xs, "list", "flatten"):
        if isinstance(x, list):
            out.extend(x)
        elif x is not None:
            out.append(x)
    return out


def _c_zip(a):
    _arity("zip", a, 2, 2)
    _want("zip", a[0], ("list",))
    _want("zip", a[1], ("list",))
    return ty.list_of(ty.list_of(ty.DYN))


def _zip(a, b):
    return [[x, y] for x, y in zip(_need(a, "first list", "zip"), _need(b, "second list", "zip"))]


def _c_sort(a):
    _arity("sort", a, 1, 1)
    _want("sort", a[0], ("list",))
    return a[0]


def _sort(xs):
    try:
        return sorted(_need(xs, "list", "sort"))
    except TypeError:
        raise EvalError("sort() cannot order these values (mixed types or nulls)") from None


def _c_conv(name: str, result: T, kinds: tuple):
    def check(a):
        _arity(name, a, 1, 1)
        _want(name, a[0], kinds)
        return ty.nullable(result) if a[0].nullable else result
    return check


def _decimal(x):
    return None if x is None else to_decimal(x)


def _double(x):
    if x is None:
        return None
    try:
        return float(to_decimal(x)) if not isinstance(x, float) else x
    except EvalError:
        raise EvalError(f"double() cannot read {x!r}") from None


def _int(x):
    if x is None:
        return None
    if isinstance(x, bool):
        raise EvalError("int() of a boolean")
    if isinstance(x, int):
        return x
    d = to_decimal(x)
    if d != d.to_integral_value():
        raise EvalError(f"int() of {x!r} would lose its fraction; round() it first")
    return int(d)


def _string(x):
    if x is None:
        return None
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, (dt.date, dt.datetime)):
        return x.isoformat()
    if isinstance(x, Decimal):
        return format(x, "f")
    if isinstance(x, float) and x.is_integer():
        return str(int(x)) if abs(x) < 1e15 else str(x)
    return str(x)


def _c_round(a):
    _arity("round", a, 1, 3)
    _want("round", a[0], ty.NUMBERS)
    if len(a) > 1:
        _want("round", a[1], ("int",), "places")
    if len(a) > 2:
        _want("round", a[2], ("string",), "mode")
    return ty.DOUBLE if a[0].kind == "double" else ty.DECIMAL


def _round(x, places=0, mode="half_even"):
    x = _need(x, "number", "round")
    if mode not in ("half_even", "half_up"):
        raise EvalError("round() mode is 'half_even' or 'half_up'")
    q = Decimal(1).scaleb(-int(places))
    r = to_decimal(x).quantize(q, rounding=ROUND_HALF_EVEN if mode == "half_even" else ROUND_HALF_UP)
    return float(r) if isinstance(x, float) else r


def _c_same_number(name, n):
    def check(a):
        _arity(name, a, n, n)
        for t in a:
            _want(name, t, ty.NUMBERS)
        out = a[0]
        for t in a[1:]:
            out = ty.number_join(out, t)
        return ty.not_null(out)
    return check


def _abs(x):
    return abs(_need(x, "number", "abs"))


def _clamp(x, lo, hi):
    x, lo, hi = _need(x, "value", "clamp"), _need(lo, "low bound", "clamp"), _need(hi, "high bound", "clamp")
    return max(lo, min(hi, x))


def _c_text(name: str, n_extra: int, result: T, extra_kinds: tuple = ("string",)):
    def check(a):
        _arity(name, a, 1 + n_extra, 1 + n_extra)
        _want(name, a[0], ("string",))
        for t in a[1:]:
            _want(name, t, extra_kinds)
        return result
    return check


def _text(fn, name):
    def impl(s, *rest):
        return fn(_need(s, "text", name), *rest)
    return impl


def _matches(s, pattern):
    s, pattern = _need(s, "text", "matches"), _need(pattern, "pattern", "matches")
    if len(pattern) > MAX_PATTERN or len(s) > MAX_MATCH_TEXT:
        raise EvalError("matches() pattern or text too long")
    if re.search(r"\([^)]*[+*][^)]*\)[+*{]", pattern):
        raise EvalError("matches() refuses nested repetition such as (a+)+")
    try:
        return re.search(pattern, s) is not None
    except re.error as e:
        raise EvalError(f"matches(): bad pattern: {e}") from None


def _c_join(a):
    _arity("join", a, 1, 2)
    _want("join", a[0], ("list",))
    return ty.STRING


def _join(xs, sep=""):
    return str(sep).join(_string(x) or "" for x in _need(xs, "list", "join"))


def _c_format(a):
    _arity("format", a, 2, 2)
    _want("format", a[0], ("string",))
    _want("format", a[1], ("list",))
    return ty.STRING


def _format(template, args):
    template, args = _need(template, "template", "format"), _need(args, "values", "format")

    def repl(m):
        i = int(m.group(1))
        if i >= len(args):
            raise EvalError(f"format(): no value {{{i}}}")
        return _string(args[i]) or ""
    return re.sub(r"\{(\d+)\}", repl, template)


def _c_pad(a):
    _arity("pad_left", a, 2, 3)
    _want("pad_left", a[0], ("string",))
    _want("pad_left", a[1], ("int",), "width")
    return ty.STRING


def _pad_left(s, n, ch=" "):
    s = _need(s, "text", "pad_left")
    if not isinstance(ch, str) or len(ch) != 1:
        raise EvalError("pad_left(): the padding is one character")
    return s.rjust(int(n), ch)


def _c_date(name, result):
    def check(a):
        _arity(name, a, 1, 1)
        _want(name, a[0], ("string", "date", "datetime"))
        return ty.nullable(result) if a[0].nullable else result
    return check


def _date(x):
    return None if x is None else to_date(x)


def _datetime(x):
    return None if x is None else to_datetime(x)


def _zone(name):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        raise EvalError(f"unknown time zone {name!r}") from None


def _c_zone(name):
    def check(a):
        _arity(name, a, 2, 2)
        _want(name, a[0], ("datetime", "string"))
        _want(name, a[1], ("string",), "zone")
        return ty.DATETIME
    return check


def _to_zone(x, zone):
    d = to_datetime(_need(x, "date-time", "to_zone"))
    if d.tzinfo is None:
        raise EvalError("to_zone() needs a date-time with a time zone; use assume_zone() for a local one")
    return d.astimezone(_zone(zone))


def _assume_zone(x, zone):
    d = to_datetime(_need(x, "date-time", "assume_zone"))
    if d.tzinfo is not None:
        raise EvalError("assume_zone() is for a local date-time; this one has a time zone")
    return d.replace(tzinfo=_zone(zone))


def _c_two_dates(name, n_extra=0):
    def check(a):
        _arity(name, a, 2, 2 + n_extra)
        _want(name, a[0], ("date", "datetime", "string"))
        _want(name, a[1], ("date", "datetime", "string"))
        if len(a) > 2:
            _want(name, a[2], ("list",), "holidays")
        return ty.INT
    return check


def _days_between(a, b):
    return (to_date(_need(b, "second date", "days_between")) - to_date(_need(a, "first date", "days_between"))).days


def _business_days_between(a, b, holidays=None):
    start, end = to_date(_need(a, "first date", "business_days_between")), to_date(
        _need(b, "second date", "business_days_between"))
    off = {to_date(h) for h in holidays or []}
    sign = 1
    if end < start:
        start, end, sign = end, start, -1
    days, d = 0, start
    while d < end:
        d += dt.timedelta(days=1)
        if d.weekday() < 5 and d not in off:
            days += 1
    return sign * days


def _c_add_days(a):
    _arity("add_days", a, 2, 2)
    _want("add_days", a[0], ("date", "datetime", "string"))
    _want("add_days", a[1], ("int",), "days")
    return ty.DATETIME if a[0].kind == "datetime" else ty.DATE


def _add_days(x, n):
    x = _need(x, "date", "add_days")
    base = x if isinstance(x, (dt.date, dt.datetime)) else (to_datetime(x) if "T" in str(x) else to_date(x))
    return base + dt.timedelta(days=int(n))


def _c_date_part(a):
    _arity("date_part", a, 2, 2)
    _want("date_part", a[0], ("date", "datetime", "string"))
    _want("date_part", a[1], ("string",), "part")
    return ty.INT


def _date_part(x, part):
    d = to_datetime(_need(x, "date", "date_part")) if not isinstance(x, dt.date) or isinstance(x, dt.datetime) \
        else x
    parts = {"year": "year", "month": "month", "day": "day", "hour": "hour", "minute": "minute"}
    if part == "weekday":
        return d.isoweekday()
    if part not in parts or not hasattr(d, parts[part]):
        raise EvalError(f"date_part(): '{part}' is one of year, month, day, hour, minute, weekday")
    return getattr(d, parts[part])


def _c_coalesce(a):
    _arity("coalesce", a, 1, 20)
    out = a[0]
    for t in a[1:]:
        out = ty.join(out, t)
    return ty.not_null(out) if not a[-1].nullable else out


def _coalesce(*xs):
    return next((x for x in xs if x is not None), None)


def _c_default(a):
    _arity("default", a, 2, 2)
    out = ty.join(a[0], a[1])
    return ty.not_null(out) if not a[1].nullable else out


def _default(x, d):
    return d if x is None else x


def _c_map_values(a):
    _arity("map_values", a, 2, 3)
    if a[1].kind not in ("map", "object", "dyn"):
        raise ExpressionError(f"map_values() needs a table {{'from': 'to'}}, not {a[1]}")
    value = a[1].elem if a[1].kind == "map" else ty.DYN
    if a[1].kind == "object" and a[1].props:
        value = a[1].props[0][1]
        for _, t in a[1].props[1:]:
            value = ty.join(value, t)
    return ty.join(value or ty.DYN, a[2]) if len(a) > 2 else (value or ty.DYN)


def _map_values(x, table, *other):
    key = _string(x) if not isinstance(x, str) else x
    if key in (table or {}):
        return table[key]
    if other:
        return other[0]
    raise EvalError(f"map_values(): {x!r} is not in the table and no default was given")


def _c_require(a):
    _arity("require", a, 2, 2)
    _want("require", a[1], ("string",), "message")
    return ty.not_null(a[0])


def _require(x, message):
    if x is None:
        raise EvalError(f"required: {message}")
    return x


def _c_str_bool(name):
    def check(a):
        _arity(name, a, 2, 2)
        _want(name, a[0], ("string",))
        _want(name, a[1], ("string",))
        return ty.BOOL
    return check


#: name → (type rule, implementation)
FUNCTIONS: dict[str, tuple[Callable, Callable]] = {
    "size": (_c_size, _size),
    "sum": (_c_sum, _sum),
    "min": (_c_minmax("min"), _minmax("min", min)),
    "max": (_c_minmax("max"), _minmax("max", max)),
    "distinct": (_c_list_same("distinct"), _distinct),
    "sort": (_c_sort, _sort),
    "first": (_c_first, _first),
    "flatten": (_c_flatten, _flatten),
    "zip": (_c_zip, _zip),
    "decimal": (_c_conv("decimal", ty.DECIMAL, ty.NUMBERS + ("string",)), _decimal),
    "double": (_c_conv("double", ty.DOUBLE, ty.NUMBERS + ("string",)), _double),
    "int": (_c_conv("int", ty.INT, ty.NUMBERS + ("string",)), _int),
    "string": (_c_conv("string", ty.STRING, ty.NUMBERS + ("string", "bool", "date", "datetime")), _string),
    "round": (_c_round, _round),
    "abs": (_c_same_number("abs", 1), _abs),
    "clamp": (_c_same_number("clamp", 3), _clamp),
    "lower": (_c_text("lower", 0, ty.STRING), _text(str.lower, "lower")),
    "upper": (_c_text("upper", 0, ty.STRING), _text(str.upper, "upper")),
    "trim": (_c_text("trim", 0, ty.STRING), _text(str.strip, "trim")),
    "matches": (_c_text("matches", 1, ty.BOOL), _matches),
    "replace": (_c_text("replace", 2, ty.STRING), _text(lambda s, a, b: s.replace(a, b), "replace")),
    "split": (_c_text("split", 1, ty.list_of(ty.STRING)), _text(lambda s, sep: s.split(sep), "split")),
    "join": (_c_join, _join),
    "format": (_c_format, _format),
    "pad_left": (_c_pad, _pad_left),
    "startsWith": (_c_str_bool("startsWith"), _text(lambda s, p: s.startswith(p), "startsWith")),
    "endsWith": (_c_str_bool("endsWith"), _text(lambda s, p: s.endswith(p), "endsWith")),
    "contains": (_c_str_bool("contains"), _text(lambda s, p: p in s, "contains")),
    "date": (_c_date("date", ty.DATE), _date),
    "datetime": (_c_date("datetime", ty.DATETIME), _datetime),
    "to_zone": (_c_zone("to_zone"), _to_zone),
    "assume_zone": (_c_zone("assume_zone"), _assume_zone),
    "days_between": (_c_two_dates("days_between"), _days_between),
    "business_days_between": (_c_two_dates("business_days_between", 1), _business_days_between),
    "add_days": (_c_add_days, _add_days),
    "date_part": (_c_date_part, _date_part),
    "coalesce": (_c_coalesce, _coalesce),
    "default": (_c_default, _default),
    "map_values": (_c_map_values, _map_values),
    "require": (_c_require, _require),
}

#: Shown to the model that writes expressions.
SIGNATURES = """\
size(list|map|string) int · sum(list<number>) number · min(list)|min(a, b, …) · max(…)
distinct(list) · sort(list) · first(list) T? · flatten(list<list<T>>) · zip(a, b)
decimal(x) · double(x) · int(x) · string(x) · round(x, places, 'half_even'|'half_up') · abs(x) · clamp(x, lo, hi)
lower(s) upper(s) trim(s) matches(s, regex) replace(s, a, b) split(s, sep) join(list, sep)
format('{0} of {1}', [a, b]) pad_left(s, width, ch) s.startsWith(p) s.endsWith(p) s.contains(p)
date(s) datetime(s) to_zone(dt, 'Europe/Paris') assume_zone(local_dt, zone) days_between(a, b)
business_days_between(a, b, holidays?) add_days(d, n) date_part(d, 'year'|'month'|'day'|'weekday')
coalesce(a, b, …) default(x, d) map_values(x, {'from': 'to'}, default?) require(x, 'message')
Macros are called ON the list and name their own variable — there is no "list." prefix and no "_":
  lines.all(l, l.rejected_qty == 0) · lines.exists(l, p) · lines.exists_one(l, p)
  lines.map(l, l.order_no) · lines.map(l, l.rejected_qty > 0, l.line_no)   (filter, then map)
  lines.filter(l, l.reject_reason == 'damaged') · lines.sort_by(l, l.line_no)
  lines.group_by(l, l.order_no) · lines.index_by(l, l.line_no) · lines.sum_by(l, l.rejected_qty)
  Chained: coalesce(raw.lines, []).filter(l, l.rejected_qty > 0).map(l, l.line_no)
has(obj.field) · v in list · a ? b : c · && || ! == != < <= > >= + - * / %
"""
