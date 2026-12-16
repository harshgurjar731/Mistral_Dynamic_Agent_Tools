"""
Putting the user's integration and database choices into the build.

The prerequisite question settles *how* each external system is reached; this
module changes the plan to match, so no later layer has to rediscover it:

Workflow (``apply_to_workflow``, right after the question):

* integration → **connector**: a step planned as code that uses it becomes a
  connector step on that connector; an agent step keeps its agent and gets the
  connector attached (``equip_agent_spec``). The connector, with its tools, is
  added to the plan's inventory, so the topology layer can bind a real tool.
* integration → **code**: a step routed to a connector for it goes back to
  being an activity, which is then generated to call the service's API with the
  credentials asked alongside.
* database → a step planned as code that reads or writes it becomes a
  **database query activity** (``layers.workflow.database_layer``) when the
  connection exists; when it is to be connected later there is no schema to
  write SQL against, so the step is an agent with the database tools instead.

Agent (``equip_agent_spec``, from the facet layers): chosen connectors are
attached and the database tools added, whatever the facet decisions picked.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from app.build_prereqs import guidance

logger = logging.getLogger(__name__)

#: ``ctx.metadata`` key: capability id → database connection name, for the
#: steps that become database query activities.
DATABASE_STEPS_KEY = "database_steps"
#: ``ctx.metadata`` key: capability id → the tables the prerequisite answer
#: says the step works with — listed first when its SQL is written.
DATABASE_TABLES_KEY = "database_step_tables"
#: ``{capability id: connection name}`` — agent steps that read a connected
#: database with the database tools (``DatabaseContractLayer`` aligns their records).
AGENT_DATABASE_STEPS_KEY = "database_agent_steps"


def _applies(used_by: list[str], cap_id: Optional[str]) -> bool:
    return cap_id is None or not used_by or cap_id in used_by


async def _connector_line(connector_id: str, name: str, service: str) -> str:
    """One inventory line for a chosen connector, with its tools."""
    tools_text = ""
    try:
        from app.services import connector_service

        tools = await connector_service.list_connector_tools(connector_id)
        if tools:
            tools_text = "; tools: " + ", ".join(
                f"{t['name']}({', '.join(list((t.get('parameters') or {}).keys())[:8])})"
                for t in tools[:25] if t.get("name"))
    except Exception as e:  # noqa: BLE001 — the line is still useful without tools
        logger.info("Tools of connector %s unavailable: %s", connector_id, e)
    return (f"- **{name}** (id: {connector_id}): the user's chosen integration for {service}"
            f"{tools_text}")


async def apply_to_workflow(ctx: Any) -> list[str]:
    """Change the workflow plan to the settled choices. Returns what changed."""
    spec = ctx.workflow_spec
    by_id = {c.id: c for c in spec.capabilities}
    changes: list[str] = []
    inventory = spec.inventory

    chosen = guidance.chosen_connectors(ctx)
    for connector_id, info in chosen.items():
        ids = inventory.setdefault("connector_ids", [])
        if connector_id not in ids:
            ids.append(connector_id)
        line = await _connector_line(connector_id, info["name"] or connector_id, info["service"])
        existing = inventory.get("connector_descriptions") or ""
        if existing.strip() in ("", "(none available)"):
            existing = ""
        inventory["connector_descriptions"] = (existing + "\n" + line).strip()
        for cap in spec.capabilities:
            if not _applies(info["used_by"], cap.id) or not info["used_by"]:
                continue
            if cap.kind == "activity":
                cap.kind, cap.connector_id = "connector", connector_id
                cap.mode_rationale = (f"The user chose to integrate {info['service']} through the "
                                      f"connector {info['name']}.")
                changes.append(f"{cap.name}: a connector step on {info['name']}")
            elif cap.kind == "connector" and cap.connector_id != connector_id:
                cap.connector_id = connector_id
                changes.append(f"{cap.name}: uses connector {info['name']}")

    for item in guidance.code_integrations(ctx):
        for cap_id in item.used_by:
            cap = by_id.get(cap_id)
            if cap is not None and cap.kind == "connector":
                cap.kind, cap.connector_id = "activity", None
                cap.mode_rationale = (f"The user chose to integrate {item.service or item.label} "
                                      f"by code calling its API, not a connector.")
                changes.append(f"{cap.name}: an activity calling {item.service or item.label}")

    steps = ctx.metadata.setdefault(DATABASE_STEPS_KEY, {})
    step_tables = ctx.metadata.setdefault(DATABASE_TABLES_KEY, {})
    agent_steps = ctx.metadata.setdefault(AGENT_DATABASE_STEPS_KEY, {})
    refreshed: set[str] = set()
    for item in guidance.databases(ctx):
        name = item.connection_name or item.name
        if item.status == "database" and name not in refreshed:
            # Planning starts from the tables as they are now, not as they were
            # at the last connection test (DB_SCHEMA_MAX_AGE_MINUTES).
            refreshed.add(name)
            from app.db_connections import store as db_store

            fresh = await asyncio.to_thread(db_store.ensure_fresh, name)
            if fresh.get("refreshed"):
                changes.append(f"{name}: schema re-read")
        for cap_id in item.used_by:
            if item.tables:
                step_tables[cap_id] = list(dict.fromkeys([*step_tables.get(cap_id, []), *item.tables]))
            cap = by_id.get(cap_id)
            if cap is None:
                continue
            if cap.kind in ("activity", "connector") and item.status == "database":
                cap.kind, cap.connector_id = "activity", None
                steps[cap.id] = name
                changes.append(f"{cap.name}: a database query on {name}")
            elif cap.kind in ("activity", "connector"):
                cap.kind, cap.connector_id, cap.agent_needs_tools = "agent", None, True
                cap.mode_rationale = (f"Reads the database {name}, which is not connected yet: an "
                                      f"agent with the database tools does it until it is.")
                changes.append(f"{cap.name}: an agent with the database tools ({name} not connected)")
            elif cap.kind == "agent":
                cap.agent_needs_tools = True
                if item.status == "database":
                    agent_steps[cap.id] = name
    if changes:
        logger.info("Prerequisite choices applied to the plan: %s", "; ".join(changes))
    return changes


def equip_agent_spec(ctx: Any, agent_spec: Any, cap_id: Optional[str] = None, *,
                     connectors: bool = True, tools: bool = True) -> list[str]:
    """Attach the chosen connectors and the database tools to one agent.
    Returns what was added. (The agent pipeline's facet layers decide tools and
    connectors concurrently, so each equips only its own.)"""
    added: list[str] = []
    if connectors:
        attached = list(agent_spec.connectors or [])
        for connector_id, info in guidance.chosen_connectors(ctx).items():
            if _applies(info["used_by"], cap_id) and connector_id not in attached:
                attached.append(connector_id)
                added.append(f"connector {info['name'] or connector_id}")
        agent_spec.connectors = attached

    dbs = guidance.databases(ctx, cap_id) if tools else []
    if dbs:
        from app.db_connections.tools import TOOL_KEYS

        keys = list(agent_spec.tools or [])
        for key in TOOL_KEYS:
            if key not in keys:
                keys.append(key)
                added.append(key)
        agent_spec.tools = keys
    return added


def database_instructions(ctx: Any, cap_id: Optional[str] = None) -> str:
    """A paragraph for an agent's instructions: which connections, how to query them."""
    dbs = guidance.databases(ctx, cap_id)
    if not dbs:
        return ""
    from app.db_connections import store

    parts = []
    for item in dbs:
        name = item.connection_name or item.name
        info = store.describe(name, tables=item.tables) if item.status == "database" else {}
        access = "read-write" if (info.get("access") or item.access) == "read_write" else "read-only"
        schema = info.get("schema") or ""
        parts.append(
            f"- {name} — {item.label} ({access}{', ' + info['engine'] if info.get('engine') else ''})."
            + (f"\n  Tables:\n  " + schema.replace("\n", "\n  ")[:2500] if schema else
               " Call describe_database to see its tables."))
    return ("\n\n## Your databases\n"
            "Query them with query_database(connection, sql, params): one statement per call, "
            "values passed as :named parameters, never pasted into the SQL. Use describe_database "
            "when unsure of a table. Never invent rows: report what the query returned.\n"
            + "\n".join(parts))
