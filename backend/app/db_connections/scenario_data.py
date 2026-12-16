"""
The database, as test scenarios need to see it.

A workflow's database steps are saved queries (``dbq_*``, ``queries``). In a
dry run the reads run for real on the connected database (writes are never
made), so a scenario whose run input names an order, a policy or an invoice
that is not there fails its read step — and the repair loop then "fixes" a
workflow that was right. Expected values computed from invented data are just
as wrong.

So scenario design (``layers.workflow.verify_layers.ScenarioDesignLayer``) is
given, per read query of the workflow:

* where each of its ``:parameters`` comes from in the run input
  (``order_request.order_no``), traced through the step's arguments;
* run-input values that exist in the database, with what the query returns
  for them (``queries.sample_inputs`` — real key values, tried and rolled back);
* the tables the queries read, as the schema snapshot has them.

And each designed scenario is checked before it is run: every single-row read
whose parameters all come from the run input is tried with the scenario's
values; one that finds no row is a problem sent back to the designer with
values that do exist.

Everything here blocks on the database: call it in a thread.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

_WHOLE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")
#: Candidates kept per query, and characters of returned data shown for each.
CANDIDATES = 4
PREVIEW_CHARS = 700


def _config(step: Any) -> dict:
    cfg = step.get("config") if isinstance(step, dict) else getattr(step, "config", None)
    return cfg if isinstance(cfg, dict) else {}


def _kind(step: Any) -> str:
    t = step.get("type") if isinstance(step, dict) else getattr(step, "type", None)
    return str(getattr(t, "value", t) or "")


def _id(step: Any) -> str:
    return str(step.get("id") if isinstance(step, dict) else getattr(step, "id", ""))


def _dig(data: Any, path: str) -> Any:
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def run_input_path(arguments: dict, path: str) -> Optional[str]:
    """Where in the run input the step-input ``path`` comes from, following the
    step's ``arguments``; None when it comes from another step (or a literal)."""
    parts = [p for p in str(path or "").split(".") if p]
    value: Any = arguments or {}
    for i, part in enumerate(parts):
        if isinstance(value, str):
            break
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
        rest = parts[i + 1:]
        if isinstance(value, str):
            m = _WHOLE.match(value)
            if not m:
                return None
            ref = m.group(1).strip()
            if ref.startswith("step_") or ref.startswith("steps."):
                return None
            return ".".join([ref, *rest])
    return None


def database_steps(definition: Any) -> list[tuple[Any, dict]]:
    """``[(step, query)]`` for the workflow's steps that run a saved query."""
    from app.db_connections import queries

    out = []
    steps = definition.get("steps") if isinstance(definition, dict) else getattr(definition, "steps", None)
    for step in steps or []:
        if _kind(step) != "tool":
            continue
        name = _config(step).get("tool_name") or ""
        if not queries.is_query_tool(name):
            continue
        q = queries.get(name)
        if q:
            out.append((step, q))
    return out


def _sources(step: Any, q: dict) -> dict[str, Optional[str]]:
    """``{parameter: run-input path or None}``."""
    from app.db_connections import engines

    arguments = _config(step).get("arguments") or {}
    mapping = q.get("param_map") or {}
    return {p: run_input_path(arguments, mapping.get(p, p)) for p in engines.bound_parameters(q["sql"])}


def context_for(definition: Any) -> dict:
    """What scenario design is shown about the workflow's database steps:
    ``{"queries": [...], "tables": {connection: schema text}, "notes": [...]}``.
    Empty ``queries`` when the workflow has no database step."""
    from app.db_connections import queries, store

    out: dict = {"queries": [], "tables": {}, "notes": []}
    steps = database_steps(definition)
    if not steps:
        return out
    urls: dict[str, Optional[str]] = {}
    tables_read: dict[str, list[str]] = {}
    for step, q in steps:
        conn = q["connection_name"]
        if conn not in urls:
            store.ensure_fresh(conn)
            urls[conn] = store.url_for(conn, consumer="planning:test-scenarios")
        sources = _sources(step, q)
        entry = {"step_id": _id(step), "name": q["name"], "connection": conn, "sql": q["sql"],
                 "mode": q["mode"], "returns": q["returns"], "sources": sources, "candidates": []}
        tables_read.setdefault(conn, [])
        tables_read[conn] += [t for t in dict.fromkeys(queries.referenced_tables(q["sql"]).values())
                              if t not in tables_read[conn]]
        url = urls[conn]
        if q["mode"] == "read" and url and all(sources.values()):
            try:
                info = store.describe(conn)
                for found in queries.sample_inputs(q, url, schema_name=info.get("schema_name") or "",
                                                   want=CANDIDATES):
                    entry["candidates"].append({
                        "input": {sources[p]: v for p, v in found["params"].items()},
                        "returns": found["data"]})
            except Exception as e:  # noqa: BLE001 — scenarios are still designed without them
                out["notes"].append(f"{q['name']}: no sample values ({str(e)[:160]})")
        elif q["mode"] == "read" and not url:
            out["notes"].append(f"{conn} is not reachable from the planner — its values are not known.")
        out["queries"].append(entry)
    for conn, tables in tables_read.items():
        text = store.describe(conn, tables=tables, limit=5000).get("schema") or ""
        wanted = {t.lower() for t in tables}
        lines = [l for l in text.splitlines()
                 if l.startswith("TABLE ") and l[6:].split(" ", 1)[0].lower() in wanted]
        out["tables"][conn] = "\n".join(lines) or text[:3000]
    return out


_SCENARIO_INTRO = ("DATABASE — these steps run saved SQL on a real database. In the dry run every READ "
                   "runs on that database with the scenario's values (writes are not made), so a key value "
                   "that does not exist there makes the read find nothing and the step fail.")
_SCENARIO_RULES = (
    "DATABASE RULES: use, for every key value a query looks up, a value listed above (or one "
    "that otherwise exists in these tables) — never an invented identifier. Choose values whose "
    "rows exercise each scenario's outcome, and compute every expected figure from the rows the "
    "database returns for those values, not from imagined data.")
_EXAMPLE_INTRO = ("DATABASE — these steps run saved SQL on the user's real database with the run's "
                  "input. The example is what a person runs first: a key value that does not exist "
                  "there makes the step find nothing and the run fail.")
_EXAMPLE_RULES = (
    "EXAMPLE RULES: every key value a query looks up must be one listed above (or one that "
    "otherwise exists in these tables) — never an invented identifier. Fill the example's other "
    "fields consistently with the row the database returns for that key (the same customer, "
    "items, quantities, dates and statuses), in the input's own field names and formats.")


def block(data: Optional[dict], *, intro: str = _SCENARIO_INTRO, rules: str = _SCENARIO_RULES) -> str:
    """The prompt section for scenario design; "" without database steps."""
    if not data or not data.get("queries"):
        return ""
    parts = ["\n\n" + intro]
    for q in data["queries"]:
        src = ", ".join(f":{p} ← {path or 'another step'}" for p, path in q["sources"].items()) or "none"
        parts.append(f"\n- Step {q['step_id']} runs {q['name']} on {q['connection']} "
                     f"({q['mode']}, returns {q['returns']}); parameters: {src}\n  SQL: "
                     + " ".join(q["sql"].split())[:600])
        if q["candidates"]:
            parts.append("  Run-input values that exist, and what the query returns for them:")
            for c in q["candidates"]:
                parts.append("  • " + json.dumps(c["input"], default=str) + " → "
                             + json.dumps(c["returns"], default=str)[:PREVIEW_CHARS])
    for conn, text in (data.get("tables") or {}).items():
        if text:
            parts.append(f"\nTABLES READ ON {conn}:\n{text}")
    for note in data.get("notes") or []:
        parts.append(f"\nNote: {note}")
    parts.append("\n" + rules)
    return "\n".join(parts)


def example_block(data: Optional[dict]) -> str:
    """The prompt section for the run form's example; "" without database steps."""
    return block(data, intro=_EXAMPLE_INTRO, rules=_EXAMPLE_RULES)


def example_problems(payload: Optional[dict], data: Optional[dict]) -> list[str]:
    """Lookups the run form's example would not find in the database."""
    return scenario_problems([{"name": "example", "label": "the example run input",
                               "input": payload or {}}], data)


def scenario_problems(scenarios: list[dict], data: Optional[dict]) -> list[str]:
    """Scenarios whose run input a single-row read cannot find in the database."""
    from app.db_connections import engines, store

    if not data or not data.get("queries"):
        return []
    problems: list[str] = []
    urls: dict[str, Optional[str]] = {}
    for q in data["queries"]:
        if q["mode"] != "read" or q["returns"] != "one" or not q["sources"] \
                or not all(q["sources"].values()):
            continue
        conn = q["connection"]
        if conn not in urls:
            urls[conn] = store.url_for(conn, consumer="planning:test-scenarios")
        url = urls[conn]
        if not url:
            continue
        for sc in scenarios or []:
            values = {p: _dig(sc.get("input"), path) for p, path in q["sources"].items()}
            if any(v is None for v in values.values()):
                continue  # a missing input is reported by the run-input check
            try:
                result = engines.trial(url, q["sql"], values, max_rows=1)
            except engines.EngineError as e:
                logger.info("Scenario probe of %s skipped: %s", q["name"], e)
                continue
            if result.get("rows"):
                continue
            shown = {q["sources"][p]: v for p, v in values.items()}
            hint = "; ".join(json.dumps(c["input"], default=str) for c in q["candidates"][:4])
            who = sc.get("label") or f"scenario '{sc.get('name')}'"
            problems.append(
                f"{who}: step {q['step_id']} ({q['name']}) finds no row in "
                f"{conn} for {json.dumps(shown, default=str)} — the step would fail. Use values that "
                f"exist" + (f", e.g. {hint}" if hint else " in the database") + ".")
    return problems
