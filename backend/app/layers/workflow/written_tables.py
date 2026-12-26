"""
The database tables a request names, for the data contract to be designed around.

The contract was written before any table was looked at, and only the records a
database step touches were matched to columns afterwards. In the o2c workflow the
step that read the sanctions file therefore returned no ``list_entry_id``: the
table requires it, but the first step to hear of it was the last one, long after
the column had been dropped. Here the tables the user names are read first, so
every record can carry what the tables need from the step that reads it, and the
answer has to say where each required column comes from.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

#: ctx.metadata key: ``{table: {"connection", "columns": [...]}}``.
NAMED_TABLES_KEY = "_named_tables"
#: The most tables put in front of the contract's author.
MAX_NAMED_TABLES = 40
#: A column source that is not a field of a record.
_OTHER_SOURCE = re.compile(r"^(fixed|computed|database)\b", re.IGNORECASE)
_WRITES = re.compile(r"\b(insert|write|upsert|save|store|load|add|merge)(s|es|ing)?\b", re.IGNORECASE)
_PROBLEM_LISTS = re.compile(r"(^|_)(failures?|errors?|problems?|violations?|issues?)$")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", str(text or "").lower()))


def find_named_tables(goal: str) -> dict[str, dict]:
    """The tables of the saved connections that ``goal`` names. Blocking; never raises.

    A name with an underscore is unmistakable. A plain word ("orders") counts
    only when the request also names its connection.
    """
    from app.db_connections import store

    words = _words(goal)
    found: dict[str, dict] = {}
    try:
        connections = store.list_connections()
        connections.sort(key=lambda c: str(c.get("name") or "").lower() not in words)
        for conn in connections:
            name = str(conn.get("name") or "")
            said = name.lower() in words
            wanted = {str(t).lower() for t in conn.get("tables") or []} & words
            wanted = {t for t in wanted if said or "_" in t}
            if not wanted:
                continue
            allowed = {str(t).lower() for t in conn.get("allowed_tables") or []}
            for table in store.get(name, with_schema=True).get("schema") or []:
                key = str(table.get("name") or "").lower()
                if key in wanted and key not in found and (not allowed or key in allowed) \
                        and len(found) < MAX_NAMED_TABLES:
                    found[key] = {"connection": name, "columns": list(table.get("columns") or [])}
    except Exception as e:  # noqa: BLE001 — the contract is designed without them, as before
        logger.info("Tables named in the request not read: %s", e)
    return found


def required_columns(table: dict) -> list[str]:
    """Columns a new row must give: NOT NULL, and not numbered by the database."""
    return [str(c["name"]) for c in table.get("columns") or []
            if c.get("name") and not c.get("nullable", True) and not c.get("generated")]


def tables_block(tables: dict[str, dict]) -> str:
    """For the contract's author: the named tables, and what to say about them."""
    if not tables:
        return ""
    lines = []
    for name, table in tables.items():
        columns = ", ".join(
            f"{c.get('name')} {c.get('type')}{' PK' if c.get('primary_key') else ''}"
            f"{' GENERATED' if c.get('generated') else ''}{'' if c.get('nullable', True) else ' NOT NULL'}"
            for c in table["columns"])
        lines.append(f"TABLE {name} ({columns})")
    return ("\n\n## DATABASE TABLES THE REQUEST NAMES (real columns)\n" + "\n".join(lines)
            + "\n\nA record that becomes rows of one of these tables uses its column names and types. Every "
              "column a table needs is carried from the step that first reads the value: when a file or a "
              "document has it, the record of the step that reads that file has a field for it, and so does "
              "every record after it.\nFor each table the workflow WRITES, return in \"column_sources\" one "
              "entry for every NOT NULL column that is not GENERATED: \"<table>.<column>\": "
              "\"<record>.<field path>\" (the record where the value first appears; [] for a list's items), "
              "\"fixed: <value the request states>\", \"computed: <how>\" or \"database: <default>\". A value "
              "no input holds and the request does not state is \"computed: not given\" — never made up.")


def _paths(schema: Any, prefix: str = "") -> set[str]:
    """Every field path of a record, lists written without their brackets."""
    if not isinstance(schema, dict):
        return set()
    out: set[str] = set()
    if isinstance(schema.get("items"), dict):
        out |= _paths(schema["items"], prefix)
    for name, sub in (schema.get("properties") or {}).items():
        path = f"{prefix}.{name}" if prefix else str(name)
        out |= {path.lower()} | _paths(sub, path)
    return out


def written_tables(capabilities: list, tables: dict[str, dict], sources: dict[str, str]) -> set[str]:
    """The named tables this workflow writes: named by a step that writes, or by a source."""
    out = {key.partition(".")[0].lower() for key in sources} & set(tables)
    for cap in capabilities:
        text = f"{cap.name} {cap.purpose}"
        if cap.kind not in ("agent", "human_review") and _WRITES.search(text):
            out |= _words(text) & set(tables)
    return out


def column_problems(contract: dict, capabilities: list, tables: dict[str, dict]) -> list[str]:
    """Required columns with no source, and sources that are not in the record named."""
    if not tables:
        return []
    records = contract.get("records") or {}
    sources = {str(k).lower(): str(v or "").strip() for k, v in (contract.get("column_sources") or {}).items()}
    problems = []
    for table in sorted(written_tables(capabilities, tables, sources)):
        missing = [c for c in required_columns(tables[table]) if not sources.get(f"{table}.{c.lower()}")]
        if missing:
            problems.append(f"table '{table}' is written but \"column_sources\" does not say where "
                            f"{', '.join(missing)} come(s) from")
    for column, source in sources.items():
        if column.partition(".")[0] not in tables or not source or _OTHER_SOURCE.match(source):
            continue
        record, _, path = source.partition(".")
        if record not in records:
            problems.append(f"'{column}' comes from '{source}', but there is no record '{record}'")
        elif path.replace("[]", "").strip(".").lower() not in _paths(records[record].get("schema")):
            problems.append(f"'{column}' comes from '{source}', but '{record}' has no such field — add it "
                            f"to that record and to every record that passes it on")
    return problems


def row_problems(contract: dict, capabilities: list) -> list[str]:
    """Rows with no named fields, and failed checks that would not stop a write."""
    problems: list[str] = []

    def walk(record: str, name: str, schema: Any, path: str) -> None:
        if not isinstance(schema, dict):
            return
        items = schema.get("items")
        types = schema.get("type") if isinstance(schema.get("type"), list) else [schema.get("type")]
        said = f"{name} {schema.get('description') or ''}"
        if "string" in types and (name.endswith("_json") or re.search(
                r"\bjson (array|object|text|string|list)\b|\bas json\b", said, re.IGNORECASE)):
            problems.append(f"'{record}.{path}' holds JSON as text — make it a list or an object with its "
                            f"fields named")
        if isinstance(items, dict) and items.get("type") == "string" \
                and re.search(r"(^|_)(rows|records|lines|entries)(_json)?$", name):
            problems.append(f"'{record}.{path}' is a list of text — each row is an object with its fields named")
        for key, sub in (schema.get("properties") or {}).items():
            walk(record, str(key), sub, f"{path}.{key}" if path else str(key))
        if isinstance(items, dict):
            walk(record, "", items, f"{path}[]")

    records = contract.get("records") or {}
    for name, rec in records.items():
        walk(name, name, rec.get("schema"), "")

    bindings = contract.get("bindings") or {}
    for cap in capabilities:
        text = f"{cap.name} {cap.purpose}"
        if cap.kind in ("agent", "human_review") or not _WRITES.search(text) or not re.search(r"\b(database|tables?|sql)\b", text, re.I):
            continue
        for name in (bindings.get(cap.id) or {}).get("consumes") or []:
            if (records.get(name) or {}).get("origin") == "run_input":
                continue
            for field, sub in (((records.get(name) or {}).get("schema") or {}).get("properties") or {}).items():
                if isinstance(sub, dict) and sub.get("type") == "array" and _PROBLEM_LISTS.search(str(field)) \
                        and "does not stop" not in str(sub.get("description") or "").lower():
                    problems.append(
                        f"'{name}.{field}' lists failed checks, and '{cap.id}' writes to the database whatever it "
                        f"holds — remove the field and let the checking step fail with those reasons, or, when the "
                        f"request wants the good rows written anyway, say \"does not stop the run\" in its "
                        f"description")
    return problems
