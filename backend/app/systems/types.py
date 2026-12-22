"""
Catalog types and their JSON Schema form (design §8.2, Appendix A.1).

A field's ``type`` in the catalog is one of::

    string  text  integer  decimal  number  boolean  date
    datetime_aware  datetime_naive  object  file  uuid

plus, for constrained fields, a value domain (``enum``/``range``/``pattern``)
kept beside it. :func:`json_schema` turns a field into the JSON Schema the
compiler and the step contracts use; ``decimal`` travels as a JSON string
(money and quantities with scale are never floats on the wire).
"""

from __future__ import annotations

import re
from typing import Optional

CATALOG_TYPES = ("string", "text", "integer", "decimal", "number", "boolean", "date", "datetime_aware",
                 "datetime_naive", "object", "file", "uuid")

_PRECISION = re.compile(r"\((\d+)\s*(?:,\s*(\d+))?\)")


def from_sql(type_text: str, *, column: str = "", engine: str = "") -> dict:
    """``{"type", "precision"?, "scale"?, "max_length"?, "timezone"?}`` for a SQL type."""
    raw = (type_text or "").strip()
    t = raw.lower()
    name = (column or "").lower()
    out: dict = {}
    m = _PRECISION.search(t)
    if t.startswith(("timestamp with time zone", "timestamptz", "datetimeoffset")) or \
            (engine in ("mysql", "mariadb") and t.startswith("timestamp")):
        return {"type": "datetime_aware", "timezone": "aware"}
    if t.startswith(("timestamp", "datetime", "smalldatetime")):
        return {"type": "datetime_naive", "timezone": "naive"}
    if t.startswith("date"):
        return {"type": "date"}
    if t.startswith(("time",)):
        return {"type": "string", "format": "time"}
    if t in ("tinyint(1)", "boolean", "bool", "bit"):
        return {"type": "boolean"}
    if t.startswith(("smallint", "integer", "int", "bigint", "serial", "bigserial", "smallserial", "tinyint",
                     "mediumint")):
        if engine == "sqlite" and name.startswith(("is_", "has_")):
            return {"type": "boolean"}
        return {"type": "integer"}
    if t.startswith(("numeric", "decimal", "money", "smallmoney")):
        out = {"type": "decimal"}
        if m:
            out["precision"] = int(m.group(1))
            out["scale"] = int(m.group(2) or 0)
            if out["scale"] == 0:
                # numeric(10) holds whole numbers: an integer on the wire.
                return {"type": "integer", "precision": out["precision"]}
        return out
    if t.startswith(("real", "double", "float")):
        return {"type": "number"}
    if t.startswith(("json", "jsonb")):
        return {"type": "object"}
    if t.startswith(("uuid", "uniqueidentifier")):
        return {"type": "uuid"}
    if t.startswith(("bytea", "blob", "varbinary", "binary", "image")):
        return {"type": "file"}
    if t.startswith(("char", "varchar", "character", "nchar", "nvarchar", "text", "string", "clob",
                     "citext", "ntext", "enum", "set")):
        length = int(m.group(1)) if m and not t.startswith(("text", "ntext")) else None
        if t.startswith(("text", "ntext", "clob")) and name.endswith(("note", "notes", "description",
                                                                      "comment", "comments", "remarks")):
            return {"type": "text"}
        out = {"type": "string"}
        if length:
            out["max_length"] = length
        if engine == "sqlite" and (name.endswith("_at") or name.endswith("_time")):
            return {"type": "datetime_naive", "timezone": "naive"}
        if engine == "sqlite" and (name.endswith("_date") or name == "date"):
            return {"type": "date"}
        return out
    if engine == "sqlite" and not t:
        return {"type": "string"}
    return {"type": "string", "unmapped": raw}


def json_schema(field: dict, *, zone: Optional[str] = None) -> dict:
    """The JSON Schema of a catalog field, with its domain."""
    ftype = field.get("type") or "string"
    if ftype == "integer":
        schema: dict = {"type": "integer"}
    elif ftype == "decimal":
        schema = {"type": "string", "format": "decimal"}
        if field.get("precision") is not None:
            schema["x-precision"] = field["precision"]
            schema["x-scale"] = field.get("scale") or 0
    elif ftype == "number":
        schema = {"type": "number"}
    elif ftype == "boolean":
        schema = {"type": "boolean"}
    elif ftype == "date":
        schema = {"type": "string", "format": "date"}
    elif ftype == "datetime_aware":
        schema = {"type": "string", "format": "date-time"}
    elif ftype == "datetime_naive":
        schema = {"type": "string", "format": "x-local-date-time"}
        if zone:
            schema["x-timezone"] = zone
    elif ftype == "object":
        schema = {"type": "object"}
    elif ftype == "file":
        schema = {"type": "object", "x-file": True}
    elif ftype == "uuid":
        schema = {"type": "string", "format": "uuid"}
    elif ftype == "text":
        schema = {"type": "string", "x-text": True}
    else:
        schema = {"type": "string"}
        if field.get("max_length"):
            schema["maxLength"] = field["max_length"]
    domain = field.get("domain") or {}
    if domain.get("kind") == "enum" and domain.get("values"):
        schema["enum"] = list(domain["values"])
    if domain.get("kind") == "range":
        if domain.get("min") is not None:
            schema["exclusiveMinimum" if domain.get("min_exclusive") else "minimum"] = domain["min"]
        if domain.get("max") is not None:
            schema["exclusiveMaximum" if domain.get("max_exclusive") else "maximum"] = domain["max"]
    if field.get("nullable"):
        t = schema.get("type")
        if isinstance(t, str):
            schema["type"] = [t, "null"]
        if "enum" in schema:
            schema["enum"] = [*schema["enum"], None]
    return schema


def json_type(catalog_type: str) -> str:
    """The JSON type a catalog type travels as."""
    return {"integer": "integer", "number": "number", "boolean": "boolean", "object": "object",
            "file": "object"}.get(catalog_type, "string")
