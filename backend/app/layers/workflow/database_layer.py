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
result placed where the contract's output record expects it. A read is then
run once with empty parameters — the database itself checks every table and
column — and a failure goes back to the model once with the error. A step
that still has no sound statement is handed to an agent with the database
tools (nothing is left unbound), and the plan records a warning.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

_SYSTEM = """\
You write the ONE SQL statement a workflow step runs on the user's database. The
step is deterministic: no model runs at run time, the platform executes your
statement with the step's input values bound to its parameters.

Rules:
- Dialect: {dialect}. Use only the tables and columns in SCHEMA — never guess one.
- One statement. Read steps: a SELECT (CTEs allowed). Write steps — only when the
  step must change data and ACCESS is read_write: one INSERT, UPDATE or DELETE.
  Never DDL. Never several statements.
- Every value that comes from the step's input is a named parameter (:policy_id),
  never written into the SQL. Map each parameter to where its value is in the
  step's INPUT, as a dot path from a top-level input field ("claim_request.policy_id").
- Alias the selected columns to the field names the OUTPUT expects. "output_path"
  is where the result goes: for "returns": "many" the path of the list of records
  (e.g. "policy_claims.claims", or "policy_claims" when that record is itself a
  list); for "returns": "one" the path of the single record (its fields are the
  selected columns). A write puts {{"rows_affected"}} at output_path.
- Bound result sizes: add ORDER BY and a row limit appropriate to the dialect
  when a read can return many rows.
- If the step cannot be done by one statement on this schema (the data is not
  there, it needs judgement, or several unrelated queries), say so in "cannot".

Return ONLY JSON:
{{"sql": "<the statement>", "mode": "read" | "write", "returns": "one" | "many",
  "param_map": {{"<parameter>": "<dot path into INPUT>"}},
  "output_path": "<dot path into OUTPUT>",
  "description": "<one sentence: what it returns>",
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
{feedback}"""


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

        results = await asyncio.gather(*(self._one(ctx, by_id[cid], name) for cid, name in steps.items()),
                                       return_exceptions=True)
        bindings = ctx.metadata.setdefault("activity_bindings", {})
        bound = ctx.metadata.setdefault("database_query_bindings", {})
        catalogue = spec.inventory.setdefault("activities", [])
        issues = ctx.metadata.setdefault("build_issues", [])
        report = []
        from app.db_connections import queries

        for (cid, connection), result in zip(steps.items(), results):
            cap = by_id[cid]
            if isinstance(result, Exception):
                result = {"error": f"{type(result).__name__}: {result}"}
            if result.get("query"):
                q = result["query"]
                bindings[cid] = q["name"]
                bound[cid] = q["name"]
                if q["name"] not in {a.get("name") for a in catalogue}:
                    catalogue.append(queries.catalogue_entry(q))
                cap.mode_rationale = f"A database query on {connection}: {q['description']}"
                emit_sublayer(ctx, self.name, f"query:{cid}", "completed",
                              label=f"Query for {cap.name}", summary=f"{q['name']} ({q['mode']})")
                report.append({"capability": cid, "name": q["name"], "connection": connection,
                               "sql": q["sql"], "mode": q["mode"], "returns": q["returns"],
                               "tested": result.get("tested", False)})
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
        ctx.set_layer_summary(self.name, f"{ok} database query step(s) written"
                              + (f", {len(report) - ok} handed to an agent" if len(report) > ok else "")
                              + ".")
        return await next(ctx)

    async def _one(self, ctx: PipelineContext, cap, connection: str) -> dict:
        from app.core.decision import decide, parse_json
        from app.db_connections import engines, queries, store
        from app.layers.workflow.data_contract_layer import input_schema_for, output_schema_for

        spec = ctx.workflow_spec
        info = await asyncio.to_thread(store.describe, connection)
        if not info.get("schema"):
            return {"error": f"{connection} has no schema snapshot — test the connection first"}
        input_schema = input_schema_for(spec, cap.id)
        output_schema = output_schema_for(spec, cap.id)
        url = await asyncio.to_thread(store.url_for, connection,
                                      consumer=f"planning:{spec.workflow_name or 'workflow'}")
        feedback, last_error = "", ""
        for attempt in range(2):
            raw = await decide(
                ctx.client, route="database_query", phase="database query",
                system=_SYSTEM.format(dialect=_dialect(info.get("engine_key", ""))),
                user=_USER.format(
                    name=cap.name, purpose=cap.purpose, goal=spec.goal, connection=connection,
                    engine=info.get("engine") or "", database=info.get("database") or "",
                    access=info.get("access"), schema=info["schema"],
                    input_schema=json.dumps(input_schema or {"note": "no contract — name the "
                                                              "parameters after what they hold"},
                                            indent=1)[:4000],
                    output_schema=json.dumps(output_schema or {"note": "no contract — return rows"},
                                             indent=1)[:4000],
                    feedback=feedback))
            data = parse_json(raw, None)
            if not isinstance(data, dict):
                last_error = "the answer was not JSON"
                feedback = "\nYOUR LAST ANSWER WAS NOT VALID JSON. Return only the JSON object."
                continue
            if data.get("cannot"):
                return {"error": str(data["cannot"])[:400]}
            sql = str(data.get("sql") or "").strip()
            try:
                kind = engines.classify(sql)
            except engines.EngineError as e:
                last_error = str(e)
                feedback = f"\nYOUR LAST STATEMENT WAS REJECTED: {last_error}. Fix it."
                continue
            param_map = data.get("param_map") if isinstance(data.get("param_map"), dict) else {}
            problems = (queries.check_param_map(sql, param_map, input_schema) if input_schema else [])
            tested = False
            if not problems and kind == "read" and url:
                try:
                    await asyncio.to_thread(engines.run, url, sql,
                                            {p: None for p in engines.bound_parameters(sql)},
                                            allow_write=False, max_rows=1)
                    tested = True
                except engines.EngineError as e:
                    problems.append(str(e))
            if problems:
                last_error = "; ".join(problems)
                feedback = (f"\nYOUR LAST STATEMENT FAILED:\n{sql}\nPROBLEM: {last_error}\n"
                            "Write a corrected statement.")
                continue
            try:
                q = await asyncio.to_thread(
                    queries.save, name_hint=cap.name, connection_name=connection, sql=sql,
                    description=str(data.get("description") or cap.purpose)[:600],
                    input_schema=input_schema, output_schema=output_schema,
                    returns=str(data.get("returns") or "many"),
                    workflow_name=spec.workflow_name or "", capability_id=cap.id,
                    param_map=param_map if input_schema else None,
                    output_path=str(data.get("output_path") or "") if output_schema else "",
                    contract_input=bool(input_schema))
            except queries.QueryError as e:
                last_error = str(e)
                feedback = f"\nYOUR LAST STATEMENT COULD NOT BE SAVED: {last_error}. Fix it."
                continue
            return {"query": q, "tested": tested}
        return {"error": last_error or "no statement was written"}
