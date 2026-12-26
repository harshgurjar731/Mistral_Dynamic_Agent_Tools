"""
DatabaseContractLayer — the data contract, aligned with the user's real tables.

The data contract (``DataContractLayer``) is decided from the goal and the
planned steps, before the build prerequisites say which steps run on the
user's database. So a record a database step fills could carry fields no table
has (``order_id`` where the table has ``order_no``), a list item keyed
``line_id`` over a table with ``line_no``, or an integer where the column is a
decimal. The SQL writer then cannot satisfy the record, the step is handed to
an agent, or an activity downstream is written for fields that never arrive.

This layer runs right after the prerequisites, before anything is reused or
built, and only when there are database steps — query steps (one SQL
statement) or agent steps that read a connected database with the database
tools. Per record a database step
produces or reads, the model is shown the step, the tables (the step's own
first), the record and the steps that read it, and returns the record revised:

* fields that mean a column take its name and a JSON type that fits its type;
* fields SQL can compute stay, marked ``computed``; fields neither stored nor
  computable are dropped, or kept optional when a later step needs them;
* every field says where it comes from (``sources``), and every field that
  disappeared is accounted for (``renamed`` / ``dropped``).

Checked before it is accepted: every required field of a record a query step
produces has a source (an agent may also produce fields of its own judgement,
so its records need sources only for the fields that are table data); every source names a real table and column of the step's connection;
types fit; the contract stays sound (``check_contract``). When the checks still
fail after the repairs, the original contract is kept and a warning is added —
never a half-aligned contract. The sources are kept for the SQL writer
(``SOURCES_KEY``).

Record names never change, so bindings, capability inputs and outputs stay valid.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, fit_json
from app.layers.workflow.base import WorkflowDecisionLayer
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

#: ``{record: {field path: source}}`` — read by the SQL writer.
SOURCES_KEY = "database_contract_sources"
_ORIGINAL_KEY = "_database_contract_original"
_CONTEXT_KEY = "_database_contract_context"
_ANSWER_KEY = "_database_contract_answer"
#: The last applied answer's per-record parts, so a repair that answers only for
#: the records with problems keeps the others as they were.
_LAST_KEY = "_database_contract_last"
#: Fields the settle step put back (they had disappeared without a word).
RESTORED_KEY = "database_contract_restored"

_ARROW = re.compile(r"^\s*([A-Za-z_][\w]*)\s*(?:->|→|=>|from|in)\s*([A-Za-z_][\w]*)\s*$", re.I)


def normalise_source(src: str) -> str:
    """A source as ``table.column``, ``computed: …``, ``input: …`` or ``agent: …``.
    Models also write ``column -> table``, ``table(column)`` and
    ``table.column (joined on …)``; those are put in the one form the check reads."""
    text = str(src or "").strip()
    if text.lower().startswith(("computed", "input", "agent")):
        return text
    m = _ARROW.match(text)
    if m:
        return f"{m.group(2)}.{m.group(1)}"
    m = re.match(r"^\s*([A-Za-z_]\w*)\s*\(\s*([A-Za-z_]\w*)\s*\)\s*$", text)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    # A leading (schema.)table.column followed by words, not by an expression.
    m = re.match(r"^\s*((?:[A-Za-z_]\w*\.)?[A-Za-z_]\w*\.[A-Za-z_]\w*)\b(.*)$", text, re.S)
    if m and not re.search(r"[+\-*/|]|\b(case|sum|count|coalesce|concat|max|min|avg)\b", m.group(2).lower()):
        return m.group(1)
    return text


def _set_leaf(schema: dict, path: str, leaf: dict) -> bool:
    """Put ``leaf`` at ``path`` (``a.b[].c``) in ``schema``, optional; False when
    a container on the way is gone or is not an object."""
    parts = path.replace("[]", ".[]").split(".")
    node = schema
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "[]":
            node = node.get("items") if isinstance(node, dict) else None
            if not isinstance(node, dict):
                return False
            continue
        if not isinstance(node, dict) or not (node.get("type") in ("object", ["object", "null"]) or
                                              "properties" in node):
            return False
        props = node.setdefault("properties", {})
        if last:
            props[part] = copy.deepcopy(leaf)
            return True
        nxt = props.get(part)
        if not isinstance(nxt, dict):
            return False
        node = nxt
    return False


def restore_lost(original: dict, revised: dict, accounted: list[str]) -> list[str]:
    """Put back, as optional, every field of ``original`` that ``revised`` lost
    without listing it as renamed or dropped. Returns the paths put back."""
    have = {p for p, _, _ in leaves(revised)}
    put_back = []
    for path, leaf, _ in leaves(original):
        if path in have or any(path == k or path.startswith(k + ".") or path.startswith(k + "[]")
                               for k in accounted):
            continue
        if _set_leaf(revised, path, leaf):
            put_back.append(path)
    return put_back

SYSTEM_PROMPT = """\
You align a workflow's data contract with the user's real database, before any
code or SQL is written.

Some steps work on the user's database (DATABASE STEPS). A QUERY step runs ONE
SQL statement: the record it PRODUCES is filled from table columns and the
records it READS are bound to the statement's parameters. An AGENT step reads
the database with tools (describe and query) and may add its own judgement. The records were designed from the
goal before the database was known, so a field may not exist in the tables, may
be named differently, or may have the wrong type.

For every record under RECORDS TO ALIGN, return its revised JSON Schema:
- A field that means the same as a column takes the column's name (order_no, not
  order_number) and a JSON type that fits the column: INTEGER/BIGINT → integer;
  NUMERIC/DECIMAL/REAL/FLOAT → number; CHAR/VARCHAR/TEXT/UUID → string;
  DATE → string with "format": "date"; TIMESTAMP/DATETIME → string with
  "format": "date-time"; BOOLEAN → boolean.
- Keep every field the later steps need (WHO READS IT). A field with no column
  that SQL can compute from the tables (a total, a count, today's date, a flag
  from a condition) stays, with the source "computed: <how>". A field echoing a
  value the step reads has the source "input: <record.field>".
- A field no table holds and SQL cannot compute: drop it from a record a
  database step PRODUCES — or, when a later step cannot do without it, keep it
  NOT required, with a description saying the database does not hold it. Never
  invent a table or column.
- A QUERY step that only WRITES gives back how many rows it changed and nothing else:
  the record it PRODUCES is {"rows_affected": integer} — plus, when it writes several
  tables, "statements": a list of {"id": "s1", "table", "rows_affected"} in the order
  they are written — with the source "computed: rows changed". Drop its other fields (a
  transaction id, a committed flag, a log, an echoed id): the later steps are given what
  was written as well. Only values the database makes (a new number) may stay, from
  their columns.
- Nested lists (an order's lines) stay nested; their item fields take the item
  table's columns.
- Every field keeps a description (meaning and unit). The record keeps its
  top-level shape (object, or list of objects).
- A record a step only READS: align the fields it looks up with the key columns
  (name and type); leave its other fields alone.
- A record an AGENT step PRODUCES: its fields that are table data take the
  columns' names and types, with "<table>.<column>" sources; its fields that are
  the agent's own judgement, assessment or summary stay as they are, with the
  source "agent: <what it decides>". Never drop a field an agent can produce.

Field paths use dots, and [] for a list's items: "order_data.lines[].line_no".
Every REQUIRED field of a record a QUERY step PRODUCES needs a source, and
every "<table>.<column>" source must be a real table and column of that step's
connection.

Return ONLY JSON:
{"records": {"<record>": <its JSON Schema>},
 "sources": {"<record>.<field path>": "<table>.<column>" | "computed: <how>" | "input: <record.field>" | "agent: <what it decides>"},
 "renamed": {"<record>.<old field path>": "<new field path>"},
 "dropped": [{"field": "<record>.<old field path>", "why": "<reason>"}],
 "reasoning": "<what changed and why>"}
When repairing, you may return only the records with problems (with their
sources, renamed and dropped): the records you leave out stay as you last gave
them. A field you lose without listing it under renamed or dropped is put back
as optional."""

USER_PROMPT = """\
GOAL: {goal}

DATABASE STEPS:
{steps}

RECORDS TO ALIGN:
{records}

{schemas}

Align the records with these tables."""


# ── Field paths ────────────────────────────────────────────────────────────


def _type(schema: dict) -> Optional[str]:
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t is None and isinstance(schema.get("properties"), dict):
        return "object"
    if t is None and isinstance(schema.get("items"), dict):
        return "array"
    return t


def _is_container(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    t = _type(schema)
    if t == "object" and isinstance(schema.get("properties"), dict):
        return True
    items = schema.get("items")
    return t == "array" and isinstance(items, dict) and _is_container(items)


def leaves(schema: Any, prefix: str = "", required: bool = True, depth: int = 0) -> list[tuple[str, dict, bool]]:
    """``[(path, schema, required)]`` for every scalar field of a record.

    ``required`` is True only when the field is required at every level from
    the record down. A list of scalars is one field; a list of objects is
    walked into with ``[]``.
    """
    if not isinstance(schema, dict) or depth > 8:
        return []
    t = _type(schema)
    if t == "array" and isinstance(schema.get("items"), dict) and _is_container(schema["items"]):
        return leaves(schema["items"], f"{prefix}[]", required, depth + 1)
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    needed = set(schema.get("required") or [])
    out: list[tuple[str, dict, bool]] = []
    for name, sub in props.items():
        if not isinstance(sub, dict):
            continue
        path = f"{prefix}.{name}" if prefix else name
        req = required and name in needed
        if _is_container(sub):
            out += leaves(sub, path, req, depth + 1)
        else:
            out.append((path, sub, req))
    return out


_KEY = re.compile(r"^\s*\[?([A-Za-z0-9_]+)\]?\s*(.*?)\s*$")


def split_key(key: str) -> tuple[str, str]:
    """``"order_data.lines[].qty"`` → ``("order_data", "lines[].qty")``."""
    m = _KEY.match(str(key or ""))
    if not m:
        return "", ""
    return m.group(1), m.group(2).lstrip(".")


# ── Column types ───────────────────────────────────────────────────────────

_INT = re.compile(r"\b(tiny|small|medium|big)?int(eger)?\d*\b|serial")
_DEC = re.compile(r"numeric|decimal|real|double|float|money")
_TEXT = re.compile(r"char|text|clob|uuid|enum|string|name")
_TIME = re.compile(r"date|time")
_BOOL = re.compile(r"bool|\bbit\b")


def type_problem(json_type: Optional[str], column_type: str) -> Optional[str]:
    """Why a field of ``json_type`` cannot hold the column's values; None when it can."""
    ct = str(column_type or "").lower()
    if not json_type or not ct:
        return None
    textual = bool(_TEXT.search(ct)) or (bool(_TIME.search(ct)) and "interval" not in ct)
    if json_type == "integer":
        if _DEC.search(ct):
            return f"the column is {column_type}, which holds fractions — make the field number"
        if textual and not _INT.search(ct):
            return f"the column is {column_type} — make the field string"
    elif json_type == "number":
        if textual and not (_INT.search(ct) or _DEC.search(ct)):
            return f"the column is {column_type} — make the field string"
    elif json_type == "boolean":
        if textual and not _BOOL.search(ct):
            return f"the column is {column_type} — make the field string"
    elif json_type == "object" and "json" not in ct:
        return f"the column is {column_type}, a single value — not an object"
    # A list of scalars may aggregate a column (json_agg), so it is not checked.
    return None


# ── What later steps are told ──────────────────────────────────────────────

SQL_INTRO = ("FIELD SOURCES (agreed when the records were matched to these tables \u2014 select each "
             "field from its column, compute the computed ones, alias each to its field name):")
AGENT_INTRO = ("FIELD SOURCES (agreed when the records were matched to the database tables \u2014 the "
               "agent reads each field from its column with the database tools, computes the computed "
               "ones, and decides the fields marked agent; write this into agent_instructions):")


def sources_block(ctx: PipelineContext, cap_id: str, *, intro: str = SQL_INTRO) -> str:
    """Where each field of the step's records comes from, as agreed by this
    layer (``SOURCES_KEY``); "" when nothing was agreed for them."""
    from app.layers.workflow.data_contract_layer import contract_of

    agreed = ctx.metadata.get(SOURCES_KEY) or {}
    b = ((contract_of(ctx.workflow_spec) or {}).get("bindings") or {}).get(cap_id) or {}
    lines = []
    for rec in [b.get("produces"), *(b.get("consumes") or [])]:
        for path, src in (agreed.get(rec) or {}).items() if rec else []:
            joint = "" if path.startswith("[]") else "."
            lines.append(f"- {rec}{joint}{path} \u2190 {src}")
    if not lines:
        return ""
    return "\n" + intro + "\n" + "\n".join(lines[:120]) + "\n"


# ── The layer ──────────────────────────────────────────────────────────────


def database_steps(ctx: PipelineContext) -> dict[str, tuple[str, str]]:
    """``{capability id: (connection, "query" | "agent")}`` — the steps on the user's
    database: query steps, then agent steps that read a connected database."""
    from app.build_prereqs.apply import AGENT_DATABASE_STEPS_KEY, DATABASE_STEPS_KEY

    by_id = {c.id: c for c in ctx.workflow_spec.capabilities}
    out = {cid: (conn, "query") for cid, conn in (ctx.metadata.get(DATABASE_STEPS_KEY) or {}).items()
           if cid in by_id}
    for cid, conn in (ctx.metadata.get(AGENT_DATABASE_STEPS_KEY) or {}).items():
        if cid in by_id and cid not in out and by_id[cid].kind == "agent":
            out[cid] = (conn, "agent")
    return out


def targets(ctx: PipelineContext) -> dict[str, dict]:
    """``{record: {"produced_by": cap id or None, "producer_kind": "query" | "agent" | None,
    "read_by": [cap ids], "connections": [..]}}`` for every record a database step
    produces or reads."""
    from app.layers.workflow.data_contract_layer import contract_of

    contract = contract_of(ctx.workflow_spec)
    steps = database_steps(ctx)
    if not contract or not steps:
        return {}
    records, bindings = contract["records"], contract.get("bindings") or {}
    approvals = {c.id for c in ctx.workflow_spec.capabilities if c.kind == "human_review"}

    def fixed(name: str) -> bool:
        """The platform decides its shape: a decision, a document, a single run value."""
        rec = records[name]
        return (rec.get("origin") in approvals or name == "run_documents"
                or (rec.get("input") or {}).get("type") not in (None, "object", "array"))

    out: dict[str, dict] = {}
    for cid, (conn, kind) in steps.items():
        b = bindings.get(cid) or {}
        for rec in [b.get("produces"), *(b.get("consumes") or [])]:
            if not rec or rec not in records or fixed(rec):
                continue
            entry = out.setdefault(rec, {"produced_by": None, "producer_kind": None, "read_by": [],
                                         "connections": []})
            if rec == b.get("produces"):
                entry["produced_by"], entry["producer_kind"] = cid, kind
            else:
                entry["read_by"].append(cid)
            if conn not in entry["connections"]:
                entry["connections"].append(conn)
    return out


class DatabaseContractLayer(WorkflowDecisionLayer):
    """Align the records database steps produce and read with the real tables."""

    name = "database_contract"
    requirements_view = "data"
    label = "Match the data to your database"
    detail = ("Renames, retypes and trims the records your database steps fill or read so every "
              "field is a real column or computed from one — before any code or SQL is written.")
    phase = "database contract"
    status_message = "Matching the data contract to your database tables…"
    timeout_ms = LONG_TIMEOUT_MS
    temperature = 0.1
    max_repairs = 2

    def should_run(self, ctx: PipelineContext) -> bool:
        return super().should_run(ctx) and bool(targets(ctx))

    async def process(self, ctx: PipelineContext, next):  # noqa: A002 — the pipeline's name
        from app.db_connections import store
        from app.layers.workflow.database_layer import tables_first

        spec = ctx.workflow_spec
        aligned = targets(ctx)
        ctx.metadata[_ORIGINAL_KEY] = copy.deepcopy(spec.data_contract)
        by_id = {c.id: c for c in spec.capabilities}
        context: dict[str, dict] = {}
        for conn in sorted({c for t in aligned.values() for c in t["connections"]}):
            columns = await asyncio.to_thread(store.table_columns, conn)
            first: list[str] = []
            for t in aligned.values():
                for cid in [t["produced_by"], *t["read_by"]]:
                    if cid in by_id and conn in t["connections"]:
                        first += tables_first(ctx, by_id[cid], columns)
            info = await asyncio.to_thread(store.describe, conn, tables=list(dict.fromkeys(first)),
                                           limit=12000)
            context[conn] = {"describe": info, "columns": {t: [c.lower() for c in cols]
                                                           for t, cols in columns.items()},
                             "types": await asyncio.to_thread(store.column_types, conn)}
        ctx.metadata[_CONTEXT_KEY] = context

        async def then(c: PipelineContext):
            issues = (c.metadata.get("unresolved_postconditions") or {}).get(self.name)
            if issues:
                # Never a half-aligned contract: keep the one every check passed.
                c.workflow_spec.data_contract = copy.deepcopy(c.metadata.get(_ORIGINAL_KEY))
                c.metadata.pop(SOURCES_KEY, None)
                c.metadata.setdefault("build_issues", []).append({
                    "severity": "warning", "code": "database.contract", "step_id": None, "field": None,
                    "message": "The data contract could not be matched to the database tables ("
                               + "; ".join(issues[:3])[:400] + "). The SQL writer maps fields itself."})
                c.set_layer_summary(self.name, "Kept the original contract: " + "; ".join(issues[:2])[:300])
            return await next(c)

        return await super().process(ctx, then)

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        spec = ctx.workflow_spec
        aligned = targets(ctx)
        records = ctx.metadata[_ORIGINAL_KEY]["records"]
        bindings = ctx.metadata[_ORIGINAL_KEY].get("bindings") or {}
        by_id = {c.id: c for c in spec.capabilities}
        context = ctx.metadata.get(_CONTEXT_KEY) or {}

        steps = []
        for cid, (conn, kind) in database_steps(ctx).items():
            cap = by_id[cid]
            b = bindings.get(cid) or {}
            access = ((context.get(conn) or {}).get("describe") or {}).get("access") or ""
            how = "QUERY step (one SQL statement)" if kind == "query" else "AGENT step (database tools)"
            steps.append(f"- {cid} ({cap.name}), {how}: {cap.purpose}\n  connection {conn} ({access}); "
                         f"reads {', '.join(b.get('consumes') or []) or 'nothing'}; "
                         f"produces {b.get('produces') or 'nothing'}")
        blocks = []
        for rec, t in aligned.items():
            readers = [f"{c.id} ({c.name}: {c.purpose})" for c in spec.capabilities
                       if rec in ((bindings.get(c.id) or {}).get("consumes") or [])
                       and c.id not in t["read_by"]]
            role = (f"PRODUCED by {t['producer_kind'].upper()} step {t['produced_by']}" if t["produced_by"]
                    else "READ by database step(s) " + ", ".join(t["read_by"]))
            blocks.append(f"### {rec} — {role}; connection(s) {', '.join(t['connections'])}\n"
                          f"Description: {records[rec].get('description') or ''}\n"
                          f"WHO READS IT: {'; '.join(readers) or 'no later step'}\n"
                          "Current schema:\n" + fit_json(records[rec].get("schema"), 5000, indent=1))
        schemas = "\n\n".join(
            f"TABLES ON {conn} ({(c.get('describe') or {}).get('engine') or ''}; the steps' own tables first):\n"
            + ((c.get("describe") or {}).get("schema") or "(no schema snapshot — test the connection)")
            for conn, c in context.items())
        return SYSTEM_PROMPT, USER_PROMPT.format(goal=goal_text(spec), steps="\n".join(steps),
                                                 records="\n\n".join(blocks), schemas=schemas)

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        from app.layers.workflow.data_contract_layer import _clean_schema

        spec = ctx.workflow_spec
        aligned = targets(ctx)
        # From the original every time; a record the answer does not revise
        # keeps the last answer's version (a repair may answer for the records
        # with problems only).
        contract = copy.deepcopy(ctx.metadata[_ORIGINAL_KEY])
        last = ctx.metadata.get(_LAST_KEY) or {"records": {}, "sources": {}, "renamed": {}, "dropped": {}}
        revised = {r: sc for r, sc in (data.get("records") if isinstance(data.get("records"), dict)
                                       else {}).items() if r in aligned and isinstance(sc, dict)}
        sources: dict[str, dict[str, str]] = {}
        for key, src in (data.get("sources") or {}).items() if isinstance(data.get("sources"), dict) else []:
            rec, path = split_key(key)
            if rec in aligned and path and str(src or "").strip():
                sources.setdefault(rec, {})[path] = normalise_source(str(src))
        renamed: dict = {}
        for key, new in (data.get("renamed") or {}).items() if isinstance(data.get("renamed"), dict) else []:
            rec, path = split_key(key)
            if rec in aligned and path:
                renamed.setdefault(rec, {})[path] = str(new or "")
        dropped: dict = {}
        for item in data.get("dropped") or [] if isinstance(data.get("dropped"), list) else []:
            rec, path = split_key((item or {}).get("field") if isinstance(item, dict) else item)
            if rec in aligned and path:
                dropped.setdefault(rec, {})[path] = str((item or {}).get("why") or "") \
                    if isinstance(item, dict) else ""
        for rec in aligned:
            if rec in revised:
                continue
            if rec in last["records"]:
                revised[rec] = copy.deepcopy(last["records"][rec])
                for part, into in (("sources", sources), ("renamed", renamed), ("dropped", dropped)):
                    if last[part].get(rec) and rec not in into:
                        into[rec] = dict(last[part][rec])
        restored: dict[str, list[str]] = {}
        for rec, schema in revised.items():
            clean = _clean_schema(schema) or schema
            accounted = [*renamed.get(rec, {}), *dropped.get(rec, {})]
            back = restore_lost(contract["records"][rec].get("schema") or {}, clean, accounted)
            if back:
                restored[rec] = back
            contract["records"][rec]["schema"] = clean
            # A source for something that is not a field (a list, a removed field)
            # names nothing to fill: dropped, not argued over.
            fields = {p for p, _, _ in leaves(clean)}
            if rec in sources:
                sources[rec] = {p: v for p, v in sources[rec].items() if p in fields}
        spec.data_contract = contract
        ctx.metadata[SOURCES_KEY] = sources
        ctx.metadata[RESTORED_KEY] = restored
        ctx.metadata[_ANSWER_KEY] = {"renamed": renamed, "dropped": dropped}
        ctx.metadata[_LAST_KEY] = {"records": copy.deepcopy(revised), "sources": copy.deepcopy(sources),
                                   "renamed": copy.deepcopy(renamed), "dropped": copy.deepcopy(dropped)}

        ctx.emit("database_contract", json.dumps({
            "records": [{"name": rec,
                         "produced_by": aligned[rec]["produced_by"],
                         "producer_kind": aligned[rec]["producer_kind"],
                         "fields": [p for p, _, _ in leaves((contract["records"][rec].get("schema")))],
                         "sources": sources.get(rec, {}),
                         "renamed": renamed.get(rec, {}),
                         "dropped": dropped.get(rec, {}),
                         "restored": restored.get(rec, [])} for rec in aligned],
            "reasoning": str(data.get("reasoning") or ""),
        }, default=str))

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        from app.layers.workflow.data_contract_layer import _schema_problems, check_contract

        spec = ctx.workflow_spec
        aligned = targets(ctx)
        original = ctx.metadata[_ORIGINAL_KEY]["records"]
        context = ctx.metadata.get(_CONTEXT_KEY) or {}
        sources = ctx.metadata.get(SOURCES_KEY) or {}
        answer = ctx.metadata.get(_ANSWER_KEY) or {}
        problems: list[str] = []
        for rec, t in aligned.items():
            schema = spec.data_contract["records"][rec].get("schema")
            problems += _schema_problems(rec, schema)
            fields = {p: (s, req) for p, s, req in leaves(schema)}
            columns = {conn: (context.get(conn) or {}).get("columns") or {} for conn in t["connections"]}
            types = {conn: (context.get(conn) or {}).get("types") or {} for conn in t["connections"]}
            given = sources.get(rec, {})
            for path, src in given.items():
                if path not in fields:
                    problems.append(f"source for '{rec}.{path}', which is not a field of the record")
                    continue
                problems += self._source_problems(rec, path, fields[path][0], src, columns, types)
            if t["producer_kind"] == "query":
                for path, (_, req) in fields.items():
                    if req and path not in given:
                        problems.append(
                            f"'{rec}.{path}' is required but has no source — name the column it comes "
                            f"from, how SQL computes it, or make it optional / drop it")
            # Nothing silently lost: every field the record had is still there,
            # renamed, or dropped with a reason.
            renamed = (answer.get("renamed") or {}).get(rec, {})
            dropped = (answer.get("dropped") or {}).get(rec, {})
            for path, _, _ in leaves(original[rec].get("schema")):
                if path in fields or any(path == k or path.startswith(k + ".") or path.startswith(k + "[]")
                                         for k in [*renamed, *dropped]):
                    continue
                problems.append(f"'{rec}.{path}' disappeared — list it under renamed or dropped")
        problems += check_contract(spec.data_contract, spec.capabilities)
        return problems

    @staticmethod
    def _source_problems(rec: str, path: str, field: dict, src: str,
                         columns: dict[str, dict], types: dict[str, dict]) -> list[str]:
        low = src.lower()
        if low.startswith(("computed", "input", "agent")):
            return []
        parts = [p.strip().strip('"`[]') for p in src.split(".") if p.strip()]
        if len(parts) < 2:
            return [f"'{rec}.{path}': source '{src}' is not <table>.<column>, computed: or input:"]
        table, column = parts[-2].lower(), parts[-1].lower()
        for conn, tables in columns.items():
            if table in tables and column in tables[table]:
                issue = type_problem(_type(field), (types.get(conn) or {}).get(table, {}).get(column, ""))
                return [f"'{rec}.{path}' ({_type(field)}) from {table}.{column}: {issue}"] if issue else []
        where = " / ".join(columns) or "the connection"
        known = next((tables[table] for tables in columns.values() if table in tables), None)
        if known is not None:
            return [f"'{rec}.{path}': {table} has no column {column} on {where} "
                    f"(its columns: {', '.join(known[:40])})"]
        return [f"'{rec}.{path}': there is no table {table} on {where}"]

    def fallback(self, ctx: PipelineContext) -> None:
        original = ctx.metadata.get(_ORIGINAL_KEY)
        if original:
            ctx.workflow_spec.data_contract = copy.deepcopy(original)
        ctx.metadata.pop(SOURCES_KEY, None)
