"""
DatabaseQueryLayer — a workflow step on the user's database becomes one SQL
statement, written against the real schema and test-run before it is bound.

Runs before ActivityGapLayer, for the capabilities the prerequisite question
put on a database connection (``build_prereqs.apply``, ``metadata["database_steps"]``).
Generated activity code may not open a connection, so these steps are not
generated: each is a **database query activity** (``app.db_connections.queries``)
— a saved, parameterised statement the platform runs — bound like any other
activity (``metadata["activity_bindings"]``) and listed in the plan's
inventory with the data contract's input and output, so data flow wires it.

Per step, one decision on the ``database_query`` route writes the statement:
parameters as ``:names`` mapped to fields of the step's input records, the
result placed where the contract's output record expects it. The schema shown
is re-read first when its snapshot is stale (``DB_SCHEMA_MAX_AGE_MINUTES``),
with the tables the prerequisite answer named for the step listed first.

Then the database checks the statement, every time in a transaction that is
rolled back:

* a read runs with empty parameters — every table and column is resolved, and
  the selected column names must carry the output record's required fields;
* a read runs again with real key values from the database
  (``queries.sample_inputs``) and the row it returns, shaped as the step will
  return it, must validate against the output record — nested lists included;
* a write runs (MySQL/MariaDB: is planned with EXPLAIN) with empty parameters;
  an error that faults the statement (unknown column, bad syntax) is a
  problem, a constraint the placeholder values break is not.

A problem goes back to the model with the error, up to twice. A step that
still has no sound statement is handed to an agent with the database tools
(nothing is left unbound), and the plan records a warning.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow.base import WorkflowStepLayer
from app.core.decision import fit_json
from app.requirements import ledger
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

_SYSTEM = """\
You write the ONE SQL statement a workflow step runs on the user's database. The
step is deterministic: no model runs at run time, the platform executes your
statement with the step's input values bound to its parameters.

Rules:
- Dialect: {dialect}. Use only the tables and columns in SCHEMA — never guess one.
- One statement. Read steps: a SELECT (CTEs allowed). Write steps — only when the
  step must change data and ACCESS is read_write: one INSERT, UPDATE or DELETE.
  Never DDL. Never several statements{write_set}.
- Every value that comes from the step's input is a named parameter (:policy_id),
  never written into the SQL. Map each parameter to where its value is in the
  step's INPUT, as a dot path from a top-level input field ("claim_request.policy_id").
- A parameter mapped to an object, or to a list of objects, is bound as JSON text:
  read it with the dialect's JSON functions (PostgreSQL: jsonb_array_elements(
  CAST(:confirmations AS jsonb)), or jsonb_to_recordset(...) AS c(shipment_no text, ...)),
  never with IN (:p) or = ANY(:p). A list of plain values stays a list (= ANY(:ids)).
- Alias the selected columns to the field names the OUTPUT expects — EXACTLY those
  names, never the table's own column names when they differ (SELECT o.order_no AS
  order_number when the record calls it order_number). Every field in REQUIRED
  OUTPUT FIELDS must be selected under its name; a value that is not stored (today's
  date, a constant) is computed in SQL (CURRENT_DATE AS as_of_date).
- A nested list in the record (e.g. order.lines[]) is built with the dialect's JSON
  aggregation (PostgreSQL json_agg(json_build_object('line_id', l.line_no, ...)),
  MySQL JSON_ARRAYAGG(JSON_OBJECT(...)), SQL Server FOR JSON PATH, SQLite
  json_group_array(json_object(...))) with keys that are exactly the item's field
  names, every required item field included.
- "output_path" is where the result goes: for "returns": "many" the path of the list
  of records (e.g. "policy_claims.claims", or "policy_claims" when that record is
  itself a list); for "returns": "one" the path of the single record (its fields are
  the selected columns).
- A write gives back only how many rows it changed ({{"rows_affected"}}; a write set also
  one count per statement), and the later steps are built for that. The other OUTPUT
  fields are then not expected of it: never bend a write to fill them. Only when OUTPUT
  needs values the database makes (a new number) does a single write return them, with
  RETURNING, each aliased to its OUTPUT field name.
- What a write puts in each column comes from the step's INPUT: when the input
  carries a value for a column (received_at, acknowledged_by, a quantity, a note),
  write that parameter — never NOW() or a constant in its place. NOW() is only for
  a column the input has nothing for (a created_at the record does not carry).
- A column the database numbers (marked GENERATED in SCHEMA) is left
  out of the INSERT; read the new number with RETURNING. Never MAX(id) + 1 or
  ROW_NUMBER() for an id.
- Bound result sizes: add ORDER BY and a row limit appropriate to the dialect
  when a read can return many rows.
- If the step cannot be done by one statement on this schema (the data is not
  there, it needs judgement, or several unrelated queries), say so in "cannot".
- PROCESS STAGE, when given, is the business process step this statement performs.
  Apply the rules of it that decide WHICH rows qualify or WHAT a write sets —
  statuses, thresholds, eligibility, date windows, allowed values — in the WHERE
  clause, the joins or the SET values, using the stage's own values. A rule that
  needs a column SCHEMA does not have is left out, never guessed. A decision a
  later step makes from the data is not made here; an outcome is computed (CASE
  WHEN … AS <field>) only when OUTPUT has a field for it.
- REQUIREMENTS, when given, are the user's own words for what this step does. Apply
  them the same way, with exactly the numbers, dates, statuses and boundaries they
  state (over 43 is > 43, at least 43 is >= 43). One that needs a column SCHEMA does
  not have is never guessed: name it in "description" as not applied.

Return ONLY JSON:
{{"sql": "<the statement>", "mode": "read" | "write", "returns": "one" | "many",
  "param_map": {{"<parameter>": "<dot path into INPUT>"}},
  "output_path": "<dot path into OUTPUT>",
  "description": "<one sentence: what it returns>",
  "process_refs": ["<[stage:…]/[control:…]/[exception:…] refs from PROCESS STAGE the statement applies>"],
  "requirement_refs": ["<[req:…] ids from REQUIREMENTS the statement applies>"],
  "probe": "<writes only: one SELECT over the same parameters that returns a row only once this write
            has been applied (SELECT 1 FROM customer_receipts r JOIN shipments s ON … WHERE
            s.shipment_no = :shipment_no) — how a retry after a crash tells whether it already
            happened. null for a read, or for a write that changes nothing when repeated (an
            UPDATE that only sets fixed values)>",
  "cannot": "<why not, or null>"}}"""

_USER = """\
STEP: {name}
WHAT IT DOES: {purpose}
WORKFLOW GOAL: {goal}

CONNECTION: {connection} ({engine}, database {database}, ACCESS: {access})
SCHEMA:
{schema}

INPUT (the step's arguments — JSON Schema):
{input_schema}

OUTPUT (what the step must return as data — JSON Schema):
{output_schema}

REQUIRED OUTPUT FIELDS (dot paths into OUTPUT; [] = each item of a list):
{required}
{sources}{process}{requirements}{feedback}"""

#: Writes tried per step before it is handed to an agent.
ATTEMPTS = 3

#: Added to the rules when the connection gateway runs the step and the
#: connection is read-write: a write step may be a write set (design §9.2.4).
_WRITE_SET_RULE = """ — except a WRITE SET: when one
  write step must change several tables together (a receipt, its returns, a status
  update), give up to {limit} INSERT / UPDATE / DELETE statements separated by
  semicolons. They run in order in ONE transaction: all are kept or none is. A later
  statement reads an earlier one's RETURNING column as :s1.receipt_id (statement 1's
  receipt_id). No SELECT statements in a write set (a read belongs to an earlier
  step); prefer one set-based statement over a list (INSERT … SELECT … FROM
  jsonb_to_recordset(CAST(:returns AS jsonb)) AS r(…)). "mode" is "write"."""


def _write_set_allowed(access: str) -> bool:
    from app import gateway

    return gateway.enabled() and access == "read_write"


def _write_set_limit() -> int:
    from app.config import settings

    return int(getattr(settings, "DATA_WRITE_SET_MAX_STATEMENTS", 12) or 12)


def _check_statement(draft: dict, kind: str, url: str, schema_name: str,
                     tables: dict) -> tuple[list[str], bool]:
    """Let the database check a drafted statement (always rolled back).
    Returns ``(problems, tested)``; blocking — run it in a thread."""
    from app.db_connections import engines, queries

    sql = draft["sql"]
    if kind != "read":
        from app.gateway.adapters import sql_guard
        from app.gateway.adapters.sql import SqlAdapter

        statements = sql_guard.split(sql, engines.engine_of(url)) or [sql]
        tested = True
        for i, statement in enumerate(statements, 1):
            # Each statement alone, rolled back; a RETURNING reference
            # (:s1.receipt_id) is a placeholder like the step's own values.
            statement = SqlAdapter._rewrite_refs(statement)
            empty = {p: None for p in engines.bound_parameters(statement)}
            try:
                engines.trial(url, statement, empty)
            except engines.EngineError as e:
                where = f"statement {i}: " if len(statements) > 1 else ""
                if engines.schema_error(str(e)):
                    return [f"{where}{e}"], False
                # A NOT NULL / foreign-key / check constraint the empty placeholder
                # values break: the statement itself resolved, which is what is checked.
                logger.info("Write trial inconclusive (placeholder values): %s", e)
                tested = False
        return [], tested
    empty = {p: None for p in engines.bound_parameters(sql)}
    try:
        result = engines.trial(url, sql, empty, max_rows=1)
    except engines.EngineError as e:
        return [str(e)], False
    problems = queries.column_problems(draft, result.get("columns") or [])
    if problems:
        return problems, True
    # Then with key values that exist: the real row, shaped as the step returns
    # it, must be the output record — nested lists and computed fields included.
    try:
        samples = queries.sample_inputs(draft, url, schema_name=schema_name, tables=tables, want=1)
    except Exception as e:  # noqa: BLE001 — the column check above still holds
        logger.info("Sample row for %s unavailable: %s", draft.get("connection_name"), e)
        samples = []
    if samples:
        problems = queries.output_problems(draft, samples[0]["data"])
        if problems:
            return [f"with {json.dumps(samples[0]['params'], default=str)[:200]} the row it returns "
                    f"does not match the output record — " + "; ".join(problems)], True
    return [], True


def _domain_problems(connection: str, sql: str) -> list[str]:
    """C4 (design §8.4): constants the statement writes or compares must be values
    the column allows (its CHECK constraint). Only with IR_COMPILER and a catalog."""
    from app.config import settings

    if not getattr(settings, "IR_COMPILER", False):
        return []
    try:
        from app.systems import discovery
        from app.workflow_ir import sql_domains

        discovery.ensure(connection)
        return sql_domains.for_connection(connection, sql)
    except Exception as e:  # noqa: BLE001 — the database's own trial still runs
        logger.info("Domain check of %s skipped: %s", connection, e)
        return []


def _needs_probe(connection: str, sql: str) -> bool:
    """A write the gateway cannot simply repeat (``ledger`` idempotency, rule E2)."""
    from app.gateway import operations

    try:
        from app.db_connections import store

        engine = (store.find(connection) or {}).get("engine") or "postgresql"
    except Exception:  # noqa: BLE001
        engine = "postgresql"
    effect, idempotency = operations._statement_facts(sql, engine)
    return effect == "write" and idempotency == "ledger"


def _probe_for(connection: str, sql: str, probe: Any, param_map: dict, url: Optional[str],
               info: dict, all_tables: dict) -> tuple[str, list[str]]:
    """The checked probe of a write (E2), or "" with why it is not usable. A write that
    is naturally repeatable needs none. The probe must be one SELECT over the write's
    own parameters, and must run (tried, rolled back)."""
    if not _needs_probe(connection, sql):
        return "", []
    text = str(probe or "").strip().rstrip(";")
    if not text:
        return "", ["a write that is not repeatable needs a probe (one SELECT telling whether it "
                    "already happened)"]
    from app.gateway.adapters import sql_guard

    engine = str(info.get("engine_key") or "postgresql")
    try:
        infos = sql_guard.inspect(text, engine)
    except sql_guard.GuardError as e:
        return "", [f"the probe is not valid: {e}"]
    if sql_guard.kind_of(infos) != "read" or len(infos) != 1:
        return "", ["the probe must be one SELECT"]
    used = set(re.findall(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)\b", text))
    allowed = set(param_map or {}) | set(re.findall(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)\b", sql))
    unknown = sorted(used - allowed)
    if unknown:
        return "", [f"the probe uses :{', :'.join(unknown)}, which the write does not have"]
    if url:
        draft = {"sql": text, "connection_name": connection, "returns": "many", "output_path": "",
                 "output_schema": None, "param_map": param_map}
        try:
            problems, _ = _check_statement(draft, "read", url, info.get("schema_name") or "", all_tables)
        except Exception as e:  # noqa: BLE001 — judged by the database's own error
            problems = [str(e)]
        if problems:
            return "", [f"the probe does not run: {'; '.join(problems)[:300]}"]
    return text, []


def _save_probe(connection: str, query_name: str, probe: str) -> None:
    """Store the probe on the gateway operation that runs the saved query."""
    try:
        from app.gateway import operations

        # By the tool name: that lookup creates the operation mirroring a new saved query.
        operations.update(query_name, probe=probe)
    except Exception as e:  # noqa: BLE001 — the write still runs; without a probe a crash needs a person
        logger.warning("Probe for %s not stored: %s", query_name, e)


def _semantic_problems(connection: str, sql: str, cap, input_schema: Optional[dict]) -> list[str]:
    """S1–S3 (``workflow_ir.sql_semantics``): a write takes its times and values from
    the step's input, and leaves numbering to the database. Only with IR_COMPILER
    and a catalog."""
    from app.config import settings

    if not getattr(settings, "IR_COMPILER", False):
        return []
    try:
        from app.systems import discovery
        from app.workflow_ir import sql_semantics

        discovery.ensure(connection)
        fields = sql_semantics.input_field_names(input_schema or {}) | {
            str(n) for n in (getattr(cap, "inputs", None) or []) if isinstance(n, str)}
        return sql_semantics.for_connection(connection, sql, fields)
    except Exception as e:  # noqa: BLE001 — the database's own trial still runs
        logger.info("Semantic check of %s skipped: %s", connection, e)
        return []


def _loose_inputs(cap) -> dict:
    """Without a data contract: what the step's plan says it needs."""
    return {"note": "no data contract — name the parameters after what they hold",
            "the step needs": list(cap.inputs or [])[:20]}


def _loose_outputs(cap) -> dict:
    """Without a data contract: what the step's plan says it gives. Later steps read
    these, so a statement that only writes (and returns a row count) is not enough
    when the step gives anything — it must return them (SELECT, or RETURNING)."""
    gives = list(cap.outputs or [])[:20]
    note = "no data contract — return rows"
    if gives:
        note = ("no data contract — later steps read what this step gives, so the result must "
                "carry each of these (as columns, or JSON columns for nested data); a write "
                "that returns only a row count is not enough")
    return {"note": note, "the step gives": gives}


def tables_first(ctx: PipelineContext, cap, all_tables: dict) -> list[str]:
    """The tables to list first for ``cap``: those the prerequisite answer named
    for the step, then those the step's own words name — so a large schema cut
    to fit a prompt never cuts the one the step needs."""
    from app.build_prereqs.apply import DATABASE_TABLES_KEY

    hinted = list((ctx.metadata.get(DATABASE_TABLES_KEY) or {}).get(cap.id) or [])
    words = set(re.findall(r"[a-z0-9]+", f"{cap.name} {cap.purpose}".lower()))
    named = [t for t in all_tables
             if t in words or t.rstrip("s") in words or set(t.split("_")) <= words]
    return list(dict.fromkeys([*hinted, *named]))


def settle_write_record(ctx: PipelineContext, cap_id: str, schema: dict) -> None:
    """Make the record step ``cap_id`` produces the one its write gives back.

    The contract described it before the SQL existed (a transaction id, a count per
    table …) and a write returns row counts, so every step built for the promised
    record failed on its input at run time. Runs before those steps are built. They are
    also given what was written — the values the promised record would have echoed.
    Example runs that hold the promised record no longer say what to expect from it on."""
    from app.layers.workflow.chain_check_layer import downstream_records
    from app.layers.workflow.data_contract_layer import contract_of, mark_optional
    from app.layers.workflow.database_contract_layer import SOURCES_KEY
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, record_problems
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY

    spec = ctx.workflow_spec
    contract = contract_of(spec) or {}
    bindings = contract.get("bindings") or {}
    writer = bindings.get(cap_id) or {}
    record = writer.get("produces")
    if not record or record not in contract.get("records", {}):
        return
    contract["records"][record]["schema"] = schema
    (ctx.metadata.get(SOURCES_KEY) or {}).pop(record, None)
    for reader in bindings.values():
        if record in (reader.get("consumes") or []):
            reader["consumes"] = list(dict.fromkeys(
                [*reader["consumes"], *(r for r in writer.get("consumes") or [] if r != reader.get("produces"))]))
    # A reader that may run without the write may also lack what the write was given.
    planned = ctx.metadata.get(PLANNED_TOPOLOGY_KEY) or {}
    if planned.get("steps"):
        mark_optional(spec, planned["steps"], planned.get("entry_step"))
    for run in ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []:
        records = run.get("records") or {}
        value = records.get(record)
        if record not in records or (isinstance(value, dict) and set(value) <= set(schema["properties"])
                                     and not record_problems(spec, record, value)):
            continue
        for name in {record} | downstream_records(spec, record):
            records.pop(name, None)


def _producers(ctx: PipelineContext, steps: dict) -> dict[str, list[str]]:
    """For each database step, the database steps whose records it reads."""
    from app.layers.workflow.data_contract_layer import contract_of

    bindings = (contract_of(ctx.workflow_spec) or {}).get("bindings") or {}
    made_by = {(bindings.get(cid) or {}).get("produces"): cid for cid in steps}
    return {cid: [made_by[r] for r in (bindings.get(cid) or {}).get("consumes") or []
                  if r in made_by and made_by[r] != cid] for cid in steps}


def field_sources(ctx: PipelineContext, cap_id: str) -> str:
    """Where each field of the step's records comes from, as agreed when the
    contract was matched to the tables (``DatabaseContractLayer``); "" without."""
    from app.layers.workflow.database_contract_layer import SQL_INTRO, sources_block

    return sources_block(ctx, cap_id, intro=SQL_INTRO)


def _dialect(engine_key: str) -> str:
    return {"postgresql": "PostgreSQL", "mysql": "MySQL 8", "mariadb": "MariaDB",
            "mssql": "Microsoft SQL Server (T-SQL; TOP n, not LIMIT)",
            "sqlite": "SQLite"}.get(engine_key, "ANSI SQL")


class DatabaseQueryLayer(WorkflowStepLayer):
    name = "database_queries"
    label = "Write the database steps"
    detail = ("Each step that reads or writes your database becomes one SQL statement, written "
              "against its real tables and test-run — no code, no model at run time.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.build_prereqs.apply import DATABASE_STEPS_KEY

        return super().should_run(ctx) and bool(ctx.metadata.get(DATABASE_STEPS_KEY))

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.build_prereqs.apply import DATABASE_STEPS_KEY
        from app.core.stages import emit_sublayer

        spec = ctx.workflow_spec
        by_id = {c.id: c for c in spec.capabilities}
        steps = {cid: name for cid, name in ctx.metadata[DATABASE_STEPS_KEY].items()
                 if cid in by_id and by_id[cid].kind == "activity"}
        ctx.emit("status", f"Writing {len(steps)} database step(s) against the real schema…")
        for cid in steps:
            emit_sublayer(ctx, self.name, f"query:{cid}", "pending", label=f"Query for {by_id[cid].name}")
        # Write against the tables as they are now: a stale snapshot is re-read
        # once per connection (a no-op when planning just re-read it).
        from app.db_connections import store as db_store

        for connection in sorted(set(steps.values())):
            await asyncio.to_thread(db_store.ensure_fresh, connection)

        results = await self._write_all(ctx, steps, by_id)
        bindings = ctx.metadata.setdefault("activity_bindings", {})
        bound = ctx.metadata.setdefault("database_query_bindings", {})
        catalogue = spec.inventory.setdefault("activities", [])
        issues = ctx.metadata.setdefault("build_issues", [])
        report = []
        from app.db_connections import queries

        for (cid, connection), result in zip(steps.items(), results):
            cap = by_id[cid]
            if isinstance(result, Exception):
                from app.core.decision import DecisionTimeout
                from app.services.workflow_engine.failures import text_of

                plain = isinstance(result, DecisionTimeout) or not str(result).strip()
                result = {"error": text_of(result) if plain else f"{type(result).__name__}: {result}"}
            if result.get("query"):
                q = result["query"]
                bindings[cid] = q["name"]
                bound[cid] = q["name"]
                if q["name"] not in {a.get("name") for a in catalogue}:
                    catalogue.append(queries.catalogue_entry(q))
                cap.mode_rationale = f"A database query on {connection}: {q['description']}"
                if result.get("process_refs"):
                    from app.process import pipeline as process_knowledge

                    process_knowledge.record(ctx, self.name, [
                        {"ref": r, "how": f"applied in the SQL of {q['name']}", "target": cid}
                        for r in result["process_refs"]])
                ledger.record_refs(ctx, self.name, result)
                emit_sublayer(ctx, self.name, f"query:{cid}", "completed",
                              label=f"Query for {cap.name}", summary=f"{q['name']} ({q['mode']})")
                report.append({"capability": cid, "name": q["name"], "connection": connection,
                               "sql": q["sql"], "mode": q["mode"], "returns": q["returns"],
                               "tested": result.get("tested", False)})
                continue
            from app.layers.codegen import v3

            if cap.code_only and v3.enabled():
                # The user said this step is not an agent: code that reaches the
                # database through the gateway is built for it (ActivityGapLayer).
                cap.mode_rationale = (f"Works on {connection}; no single SQL statement could be written for it "
                                      f"({result.get('error', '')[:200]}), so it is built as code.")
                issues.append({"severity": "warning", "code": "database.code", "step_id": cid, "field": "type",
                               "message": f"'{cap.name}' is built as code on {connection}, not as one SQL "
                                          f"statement: {result.get('error', 'no statement')[:300]}"})
                emit_sublayer(ctx, self.name, f"query:{cid}", "failed", label=f"Query for {cap.name}",
                              summary="Built as code instead", error=str(result.get("error", ""))[:300])
                report.append({"capability": cid, "connection": connection, "built_as_code": True,
                               "error": result.get("error", "")})
                continue
            # No sound statement: an agent with the database tools does the step.
            cap.kind, cap.agent_needs_tools = "agent", True
            cap.mode_rationale = (f"Reads {connection}; no single SQL statement could be written "
                                  f"for it ({result.get('error', '')[:200]}) — an agent with the "
                                  f"database tools does it.")
            issues.append({"severity": "warning", "code": "database.agent", "step_id": cid,
                           "field": "type",
                           "message": f"'{cap.name}' runs as an agent on {connection}: "
                                      f"{result.get('error', 'no statement')[:300]}"})
            emit_sublayer(ctx, self.name, f"query:{cid}", "failed", label=f"Query for {cap.name}",
                          summary="Handed to an agent with the database tools",
                          error=str(result.get("error", ""))[:300])
            report.append({"capability": cid, "connection": connection, "handed_to_agent": True,
                           "error": result.get("error", "")})

        ctx.emit("database_queries", json.dumps({"queries": report}, default=str))
        ok = sum(1 for r in report if r.get("name"))
        to_agent = sum(1 for r in report if r.get("handed_to_agent"))
        as_code = sum(1 for r in report if r.get("built_as_code"))
        ctx.set_layer_summary(self.name, f"{ok} database query step(s) written"
                              + (f", {to_agent} handed to an agent" if to_agent else "")
                              + (f", {as_code} left to be built as code" if as_code else "")
                              + ".")
        return await next(ctx)

    async def _write_all(self, ctx: PipelineContext, steps: dict, by_id: dict) -> list:
        """Every step's statement, at the same time — except that a step reading another
        database step's record waits for it, to be written for what that one returns."""
        from app.layers.workflow.chain_check_layer import data_order

        before = _producers(ctx, steps)
        tasks: dict[str, asyncio.Task] = {}

        async def one(cid: str) -> dict:
            earlier = [tasks[p] for p in before[cid] if p in tasks]
            if earlier:
                await asyncio.wait(earlier)
            result = await self._one(ctx, by_id[cid], steps[cid])
            if result.get("write_record"):
                settle_write_record(ctx, cid, result["write_record"])
            return result

        # In data order, so that a step only ever waits for one already started.
        for cid in [c for c in data_order(ctx.workflow_spec) if c in steps]:
            tasks[cid] = asyncio.create_task(one(cid))
        done = dict(zip(tasks, await asyncio.gather(*tasks.values(), return_exceptions=True)))
        return [done[cid] for cid in steps]

    async def _one(self, ctx: PipelineContext, cap, connection: str) -> dict:
        from app.core.decision import decide, parse_json
        from app.db_connections import engines, queries, store
        from app.gateway.adapters import sql_guard
        from app.layers.workflow.data_contract_layer import input_schema_for, output_schema_for

        spec = ctx.workflow_spec
        all_tables = await asyncio.to_thread(store.table_columns, connection)
        info = await asyncio.to_thread(store.describe, connection, tables=tables_first(ctx, cap, all_tables),
                                       limit=12000)
        if not info.get("schema"):
            return {"error": f"{connection} has no schema snapshot — test the connection first"}
        input_schema = input_schema_for(spec, cap.id)
        output_schema = output_schema_for(spec, cap.id)
        required = queries.required_fields(output_schema) if output_schema else []
        url = await asyncio.to_thread(store.url_for, connection,
                                      consumer=f"planning:{spec.workflow_name or 'workflow'}")
        # The rules of the process stage this step performs; "" without one.
        from app.process import pipeline as process_knowledge

        stage_text = process_knowledge.code_text(ctx, cap.process_stage)
        process = (f"\nPROCESS STAGE THIS STEP PERFORMS (from the business's process document):\n"
                   f"{stage_text}\n" if stage_text else "")
        # The user's own requirements this step carries out: a long request
        # reaches this prompt only as a summary.
        requirements = ledger.block(ctx, "all", capability_id=cap.id, quotes=True)
        requirements = requirements + "\n" if requirements else ""
        sources = field_sources(ctx, cap.id)
        feedback, last_error = "", ""
        for attempt in range(ATTEMPTS):
            raw = await decide(
                ctx.client, route="database_query", phase="database query",
                system=_SYSTEM.format(
                    dialect=_dialect(info.get("engine_key", "")),
                    write_set=(_WRITE_SET_RULE.format(limit=_write_set_limit())
                               if _write_set_allowed(str(info.get("access") or "")) else "")),
                user=_USER.format(
                    name=cap.name, purpose=cap.purpose,
                    goal=goal_text(spec, capability_id=cap.id), connection=connection,
                    engine=info.get("engine") or "", database=info.get("database") or "",
                    access=info.get("access"), schema=info["schema"],
                    input_schema=fit_json(input_schema or _loose_inputs(cap), 4000, indent=1),
                    output_schema=fit_json(output_schema or _loose_outputs(cap), 4000, indent=1),
                    required="\n".join(f"- {r}" for r in required[:80]) or "(none)",
                    sources=sources, process=process, requirements=requirements, feedback=feedback))
            data = parse_json(raw, None)
            if not isinstance(data, dict):
                last_error = "the answer was not JSON"
                feedback = "\nYOUR LAST ANSWER WAS NOT VALID JSON. Return only the JSON object."
                continue
            if data.get("cannot"):
                return {"error": str(data["cannot"])[:400]}
            sql = str(data.get("sql") or "").strip()
            try:
                kind = queries.statement_kind(sql, connection,
                                              allow_write_set=_write_set_allowed(str(info.get("access") or "")))
            except (engines.EngineError, queries.QueryError) as e:
                last_error = str(e)
                feedback = f"\nYOUR LAST STATEMENT WAS REJECTED: {last_error}. Fix it."
                continue
            param_map = data.get("param_map") if isinstance(data.get("param_map"), dict) else {}
            returns, output_path = str(data.get("returns") or "many"), ""
            gives, write_record, returned = output_schema, None, []
            if output_schema:
                output_path = str(data.get("output_path") or "")
                if kind != "read":
                    statements = sql_guard.inspect(sql, info.get("engine_key") or "postgresql",
                                                   allow_write_set=True, max_statements=_write_set_limit())
                    write_record, returned = queries.write_result_schema(statements), statements[0].returned
                if write_record:
                    # What the write gives back, under the record's name — not what was promised.
                    returns, output_path = "one", output_schema["required"][0]
                    gives = {**output_schema, "properties": {output_path: write_record}}
            problems = (queries.check_param_map(sql, param_map, input_schema) if input_schema else [])
            if not problems:
                problems = await asyncio.to_thread(_domain_problems, connection, sql)
            if not problems and kind != "read":
                problems = await asyncio.to_thread(_semantic_problems, connection, sql, cap, input_schema)
            tested = False
            if not problems and url:
                draft = {"sql": sql, "connection_name": connection, "returns": returns,
                         "output_path": output_path, "output_schema": gives, "param_map": param_map}
                problems, tested = await asyncio.to_thread(
                    _check_statement, draft, kind, url, info.get("schema_name") or "", all_tables)
                if not problems and returned and not write_record:
                    problems = [f"{p}; or leave RETURNING out, and the step gives its row count"
                                for p in queries.column_problems(draft, returned)]
            if problems:
                last_error = "; ".join(problems)
                feedback = (f"\nYOUR LAST STATEMENT FAILED:\n{sql}\nPROBLEM: {last_error}\n"
                            "Write a corrected statement.")
                continue
            probe = ""
            if kind != "read":
                probe, probe_problems = await asyncio.to_thread(
                    _probe_for, connection, sql, data.get("probe"), param_map, url, info, all_tables)
                if probe_problems and attempt < ATTEMPTS - 1:
                    last_error = "; ".join(probe_problems)
                    feedback = (f"\nYOUR STATEMENT WAS GOOD:\n{sql}\nBUT ITS PROBE IS NOT: {last_error}\n"
                                "Return the same statement with a corrected probe.")
                    continue
            try:
                q = await asyncio.to_thread(
                    queries.save, name_hint=cap.name, connection_name=connection, sql=sql,
                    description=str(data.get("description") or cap.purpose)[:600],
                    input_schema=input_schema, output_schema=gives, returns=returns,
                    workflow_name=spec.workflow_name or "", capability_id=cap.id,
                    param_map=param_map if input_schema else None,
                    output_path=output_path, contract_input=bool(input_schema))
            except queries.QueryError as e:
                last_error = str(e)
                feedback = f"\nYOUR LAST STATEMENT COULD NOT BE SAVED: {last_error}. Fix it."
                continue
            if probe:
                await asyncio.to_thread(_save_probe, connection, q["name"], probe)
            return {"query": q, "tested": tested, "write_record": write_record,
                    **({"probe": probe} if probe else {}),
                    "process_refs": process_knowledge.applied_refs(stage_text, data.get("process_refs")),
                    "requirement_refs": data.get("requirement_refs") if requirements else []}
        return {"error": last_error or "no statement was written"}


# ── Rewriting a statement after its schema changed (design §13.3) ──────────


_DRIFT_FEEDBACK = """
THE DATABASE CHANGED SINCE THIS STATEMENT WAS WRITTEN:
{changes}
THE STATEMENT AS IT WAS:
{sql}
Rewrite it against SCHEMA as it is now: same parameters and same output record, using
only tables and columns that exist. When the data it needs is gone, say so in "cannot"."""

_FAILED_FEEDBACK = """
THIS STATEMENT FAILED WHEN THE WORKFLOW RAN:
{changes}
THE STATEMENT AS IT WAS:
{sql}
Correct it so it no longer fails: same parameters and same output record, using only tables
and columns in SCHEMA. When the data it needs does not exist, say so in "cannot"."""


async def rewrite_query(client, query_name: str, changes: list[str], *, goal: str = "",
                        failed: bool = False) -> dict:
    """A new saved query replacing ``query_name`` after drift: same input, output and
    parameter map, the statement rewritten and checked against the current schema.
    ``failed``: it failed in a run rather than drifted; ``changes`` say how and what to change.
    Saved under a new name (the old version keeps its statement). ``{"query"}`` or ``{"error"}``."""
    from app.core.decision import decide, parse_json
    from app.db_connections import engines, queries, store

    old = await asyncio.to_thread(queries.get, query_name)
    if not old:
        return {"error": f"No saved query {query_name}."}
    connection = old["connection_name"]
    # The schema as it is now, not the snapshot the old statement was written against.
    await asyncio.to_thread(store.ensure_fresh, connection, max_age_minutes=0)
    info = await asyncio.to_thread(store.describe, connection, limit=12000)
    if not info.get("schema"):
        return {"error": f"{connection} has no schema snapshot — test the connection first"}
    url = await asyncio.to_thread(store.url_for, connection, consumer=f"drift-repair:{query_name}")
    all_tables = await asyncio.to_thread(store.table_columns, connection)
    input_schema = old.get("input_schema") or {}
    output_schema = old.get("output_schema") or {}
    contract = bool(old.get("param_map"))
    required = queries.required_fields(output_schema) if output_schema else []
    feedback = (_FAILED_FEEDBACK if failed else _DRIFT_FEEDBACK).format(changes="\n".join(f"- {c}" for c in changes) or "- (unknown)",
                                      sql=old["sql"])
    last_error = ""
    for _attempt in range(ATTEMPTS):
        raw = await decide(
            client, route="database_query", phase="database query (drift repair)",
            system=_SYSTEM.format(dialect=_dialect(info.get("engine_key", "")),
                                  write_set=(_WRITE_SET_RULE.format(limit=_write_set_limit())
                                             if _write_set_allowed(str(info.get("access") or "")) else "")),
            user=_USER.format(
                name=query_name, purpose=old.get("description") or query_name, goal=goal or old.get("description")
                or "", connection=connection, engine=info.get("engine") or "", database=info.get("database") or "",
                access=info.get("access"), schema=info["schema"],
                input_schema=fit_json(input_schema or {"note": "no contract"}, 4000, indent=1),
                output_schema=fit_json(output_schema or {"note": "no contract"}, 4000, indent=1),
                required="\n".join(f"- {r}" for r in required[:80]) or "(none)", sources="", process="",
                requirements="",
                feedback=feedback))
        data = parse_json(raw, None)
        if not isinstance(data, dict):
            last_error = "the answer was not JSON"
            continue
        if data.get("cannot"):
            return {"error": str(data["cannot"])[:400]}
        sql = str(data.get("sql") or "").strip()
        try:
            kind = queries.statement_kind(sql, connection,
                                          allow_write_set=_write_set_allowed(str(info.get("access") or "")))
        except (engines.EngineError, queries.QueryError) as e:
            last_error = str(e)
            feedback += f"\nYOUR LAST STATEMENT WAS REJECTED: {last_error}. Fix it."
            continue
        param_map = data.get("param_map") if isinstance(data.get("param_map"), dict) else {}
        problems = queries.check_param_map(sql, param_map, input_schema) if contract and input_schema else []
        if not problems and url:
            draft = {"sql": sql, "connection_name": connection, "returns": str(data.get("returns") or old["returns"]),
                     "output_path": str(data.get("output_path") or old.get("output_path") or ""),
                     "output_schema": output_schema, "param_map": param_map}
            problems, _tested = await asyncio.to_thread(_check_statement, draft, kind, url,
                                                        info.get("schema_name") or "", all_tables)
        if problems:
            last_error = "; ".join(problems)
            feedback += f"\nYOUR LAST STATEMENT FAILED:\n{sql}\nPROBLEM: {last_error}\nWrite a corrected statement."
            continue
        try:
            q = await asyncio.to_thread(
                queries.save, name_hint=f"{query_name[len(queries.PREFIX):]}_repaired", connection_name=connection,
                sql=sql, description=str(data.get("description") or old.get("description") or "")[:600],
                input_schema=input_schema or None, output_schema=output_schema or None,
                returns=str(data.get("returns") or old.get("returns") or "many"),
                workflow_name=old.get("workflow_name") or "", capability_id=old.get("capability_id") or "",
                param_map=param_map if contract else None,
                output_path=str(data.get("output_path") or old.get("output_path") or ""),
                contract_input=contract)
        except queries.QueryError as e:
            last_error = str(e)
            feedback += f"\nYOUR LAST STATEMENT COULD NOT BE SAVED: {last_error}. Fix it."
            continue
        return {"query": q}
    return {"error": last_error or "no statement was written"}
