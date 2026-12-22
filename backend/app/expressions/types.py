"""
Types of the expression language (design §8.2, §9.5).

    dyn  null  bool  int  decimal  double  string  date  datetime
    list<T>  map<V>  object{field: T, …}

``int``, ``decimal`` and ``double`` are numbers: they compare with each other
and mix in arithmetic (``int`` with ``decimal`` gives ``decimal``; anything
with ``double`` gives ``double``). ``/`` never truncates: ``int / int`` is a
``decimal`` (business arithmetic; CEL would give an int).

A value may be null when its type is ``nullable``. Types come from JSON Schema
(the data contract, catalog fields): ``string`` with ``format: decimal`` is
``decimal``, ``format: date`` is ``date`` — dates still travel as ISO strings;
``date(x)`` reads one.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional

NUMBERS = ("int", "decimal", "double")


@dataclass(frozen=True)
class T:
    kind: str                                   # dyn null bool int decimal double string date datetime list map object
    elem: Optional["T"] = None                  # list element / map value
    props: tuple = ()                           # object: ((name, T), …)
    closed: bool = False                        # object: unknown fields are an error
    enum: tuple = ()                            # allowed values (strings, numbers)
    nullable: bool = False
    fmt: str = ""                               # string formats kept for output (date, date-time, …)

    def field(self, name: str) -> Optional["T"]:
        for n, t in self.props:
            if n == name:
                return t
        return None

    def __str__(self) -> str:
        if self.kind == "list":
            text = f"list<{self.elem or DYN}>"
        elif self.kind == "map":
            text = f"map<{self.elem or DYN}>"
        elif self.kind == "object":
            text = "{" + ", ".join(f"{n}: {t}" for n, t in self.props[:6]) + (", …" if len(self.props) > 6 else "") + "}"
        else:
            text = self.kind
        if self.enum:
            text += " in [" + ", ".join(repr(v) for v in self.enum[:8]) + (", …" if len(self.enum) > 8 else "") + "]"
        return text + ("?" if self.nullable and self.kind not in ("null", "dyn") else "")


DYN = T("dyn")
NULL = T("null", nullable=True)
BOOL = T("bool")
INT = T("int")
DECIMAL = T("decimal")
DOUBLE = T("double")
STRING = T("string")
DATE = T("date")
DATETIME = T("datetime")


def list_of(elem: T) -> T:
    return T("list", elem=elem)


def map_of(value: T) -> T:
    return T("map", elem=value)


def nullable(t: T) -> T:
    return t if t.nullable else replace(t, nullable=True)


def not_null(t: T) -> T:
    return replace(t, nullable=False) if t.nullable and t.kind != "null" else t


def is_number(t: T) -> bool:
    return t.kind in NUMBERS


def number_join(a: T, b: T) -> T:
    if a.kind == "dyn" or b.kind == "dyn":
        return DYN
    if "double" in (a.kind, b.kind):
        return DOUBLE
    if "decimal" in (a.kind, b.kind):
        return DECIMAL
    return INT


def assignable(source: T, target: T) -> bool:
    """Whether a value of ``source`` may be given where ``target`` is expected."""
    if target.kind == "dyn" or source.kind == "dyn":
        return True
    if source.kind == "null":
        return target.nullable
    if source.nullable and not target.nullable:
        return False
    if target.kind in NUMBERS and source.kind in NUMBERS:
        order = {"int": 0, "decimal": 1, "double": 2}
        return order[source.kind] <= order[target.kind] or target.kind == "decimal"
    if target.kind in ("date", "datetime") and source.kind == "string":
        return True       # ISO text where a date is expected: read at run time
    if target.kind == "string" and source.kind in ("date", "datetime"):
        return True       # written as ISO text
    if source.kind != target.kind:
        return False
    if target.enum and source.enum and not set(source.enum) <= set(target.enum):
        return False
    if target.kind in ("list", "map"):
        return assignable(source.elem or DYN, target.elem or DYN)
    if target.kind == "object":
        for name, t in target.props:
            s = source.field(name)
            if s is None:
                if not t.nullable and source.closed:
                    return False
                continue
            if not assignable(s, t):
                return False
    return True


def join(a: T, b: T) -> T:
    """The type of ``c ? a : b``."""
    if a.kind == "null":
        return nullable(b)
    if b.kind == "null":
        return nullable(a)
    if is_number(a) and is_number(b):
        t = number_join(a, b)
    elif a.kind == b.kind and a.kind not in ("list", "map", "object"):
        t = T(a.kind, enum=tuple(dict.fromkeys(a.enum + b.enum)) if a.enum and b.enum else ())
    elif a.kind == b.kind:
        t = a
    else:
        return DYN
    return nullable(t) if a.nullable or b.nullable else t


def from_schema(schema: Optional[dict]) -> T:
    """The type of a JSON Schema (the subset the data contract and catalog use)."""
    if not isinstance(schema, dict) or not schema:
        return DYN
    raw = schema.get("type")
    kinds = raw if isinstance(raw, list) else ([raw] if raw else [])
    is_null = "null" in kinds
    kinds = [k for k in kinds if k != "null"]
    kind = kinds[0] if len(kinds) == 1 else ("object" if "properties" in schema else None)
    enum = tuple(v for v in schema.get("enum") or [] if v is not None)
    if None in (schema.get("enum") or []):
        is_null = True
    fmt = str(schema.get("format") or "")
    if kind == "integer":
        t = T("int", enum=enum)
    elif kind == "number":
        t = T("double", enum=enum)
    elif kind == "boolean":
        t = BOOL
    elif kind == "string":
        if fmt == "decimal":
            t = DECIMAL
        elif fmt == "date":
            t = T("date", fmt=fmt)
        elif fmt in ("date-time", "x-local-date-time"):
            t = T("datetime", fmt=fmt)
        else:
            t = T("string", enum=enum, fmt=fmt)
    elif kind == "array":
        t = list_of(from_schema(schema.get("items")))
    elif kind == "object":
        props = schema.get("properties")
        if isinstance(props, dict) and props:
            required = set(schema.get("required") or [])
            fields = []
            for name, sub in props.items():
                ft = from_schema(sub)
                if name not in required:
                    ft = nullable(ft)
                fields.append((name, ft))
            t = T("object", props=tuple(fields), closed=schema.get("additionalProperties") is False
                  or bool(props))
        else:
            extra = schema.get("additionalProperties")
            t = map_of(from_schema(extra) if isinstance(extra, dict) else DYN)
    else:
        t = DYN
    return nullable(t) if is_null else t


def to_schema(t: T) -> dict:
    """The JSON Schema of an output of type ``t``."""
    if t.kind == "int":
        out: dict = {"type": "integer"}
    elif t.kind == "decimal":
        out = {"type": "number"}
    elif t.kind == "double":
        out = {"type": "number"}
    elif t.kind == "bool":
        out = {"type": "boolean"}
    elif t.kind == "string":
        out = {"type": "string"}
    elif t.kind == "date":
        out = {"type": "string", "format": "date"}
    elif t.kind == "datetime":
        out = {"type": "string", "format": "date-time"}
    elif t.kind == "list":
        out = {"type": "array", "items": to_schema(t.elem or DYN)}
    elif t.kind == "map":
        out = {"type": "object"}
    elif t.kind == "object":
        out = {"type": "object", "properties": {n: to_schema(ft) for n, ft in t.props}}
    else:
        return {}
    if t.enum:
        out["enum"] = list(t.enum)
    if t.nullable and "type" in out:
        out["type"] = [out["type"], "null"]
    return out


def env_from_schemas(inputs: dict) -> dict[str, T]:
    """``{name: T}`` from ``{name: JSON Schema}``."""
    return {name: from_schema(schema) for name, schema in (inputs or {}).items()}
