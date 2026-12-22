"""
ReadinessGateLayer — is the workflow ready to run, or does it still need someone?

The dry run stubs what it must not touch: connectors (they act on outside
systems), people (they would have to answer), and it runs on the build's own
credentials. A workflow that passes it can still fail on its first real run: a
secret that was never added, an activity version that was rejected since, a
connector that was deleted, a database statement the database no longer
accepts. This layer checks each of those live, read-only, after the dry run,
and adds what the build itself left open: scenarios that still fail,
activities that are wrong together (``ActivityChainCheckLayer``), activities
that could not be built.

The result is ``ready`` — nothing left — or ``not_ready``, with each problem
as the step, the cause in plain words, what was already tried and what can be
done. ``not_ready`` makes ``verification_state`` false, so the review keeps the
workflow as a draft unless the user accepts it as it is
(``RUN_READY_BLOCK_REGISTRATION``). A check that could not run (a service did
not answer) is listed as unchecked, not as a problem.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from app.core.context import PipelineContext
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

READINESS_KEY = "readiness"
READY, NOT_READY = "ready", "not_ready"
#: Seconds one check may take before it is reported as unchecked.
CHECK_TIMEOUT = 60.0


def _problem(check: str, cause: str, *, step: Optional[str] = None, tried: str = "",
             options: tuple[str, ...] = ("accept",)) -> dict:
    return {"check": check, "step": step, "cause": cause[:500], "tried": tried[:300],
            "options": list(options)}


def _kind(step) -> str:
    return str(getattr(step.type, "value", step.type) or "")


def _is_query(name: str) -> bool:
    from app.db_connections import queries

    try:
        return queries.is_query_tool(name)
    except Exception:  # noqa: BLE001
        return False


# ── What the build left open ────────────────────────────────────────────────


def build_problems(ctx: PipelineContext) -> list[dict]:
    """Failing scenarios, activities wrong together, activities not built."""
    from app.config import settings
    from app.layers.workflow.verify_layers import RESULT_KEY, design_problems

    out = []
    dry = ctx.metadata.get(RESULT_KEY)
    if settings.WORKFLOW_DRY_RUN and isinstance(dry, dict) and not dry.get("passed"):
        rounds = len(dry.get("rounds") or [])
        tried = f"dry-run and repaired over {rounds} round(s)" if rounds > 1 else "dry-run once"
        for o in dry.get("scenarios") or []:
            if o.get("passed"):
                continue
            own = design_problems(o)
            if own:
                out.append(_problem("dry_run", f"Example run '{o.get('name')}' fails: "
                                    + "; ".join(own[:2]), step=(o.get("failed_steps") or [None])[0],
                                    tried=tried, options=("test", "refine", "accept")))
            else:
                out.append(_problem("dry_run", f"Example run '{o.get('name')}' could not be "
                                    "completed: the model service did not answer",
                                    tried=tried, options=("test", "accept")))
    chain = ctx.metadata.get("chain_check") or {}
    for f in chain.get("failures") or []:
        out.append(_problem("chain_check", f"Activity '{f.get('activity')}' gives the wrong result "
                            f"with the other steps on run '{f.get('scenario')}': {f.get('problem')}",
                            step=f.get("step"), tried=f"rebuilt {chain.get('rounds', 0)} time(s)",
                            options=("rebuild", "agent", "accept")))
    for issue in ctx.metadata.get("build_issues") or []:
        if issue.get("code") in ("activity.unbuilt", "activity.deferred"):
            out.append(_problem("activity", issue.get("message") or "The activity was not built.",
                                step=issue.get("step_id"), tried="built automatically",
                                options=("rebuild", "agent", "accept")))
    return out


# ── Live checks ─────────────────────────────────────────────────────────────


async def check_activities(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every bound activity version exists and is approved."""
    from app.services.tool_resolver import tool_resolver

    out = []
    for step in definition.steps:
        config = step.config or {}
        name = config.get("tool_name")
        if _kind(step) != "tool" or not name or _is_query(name):
            continue
        versions = await tool_resolver.get_tool_versions(name, wait=5)
        if not versions:
            # The lookup answers [] both for an unknown tool and for a tool service
            # that did not answer, so this is not a finding (and the dry run, which
            # runs every activity for real, has already failed on a missing one).
            raise LookupError(f"no versions of '{name}' returned — the tool service may not be answering")
        pinned = config.get("tool_version")
        match = (next((v for v in versions if v.get("version_no") == pinned), None) if pinned is not None
                 else next((v for v in versions if v.get("is_active")), None))
        if match is None:
            which = f"version {pinned}" if pinned is not None else "an active version"
            out.append(_problem("activity", f"Activity '{name}' has no {which}.", step=step.id,
                                options=("rebuild", "accept")))
        elif str(match.get("status")) != "approved":
            out.append(_problem("activity", f"Activity '{name}' v{match.get('version_no')} is "
                                f"{match.get('status')}, not approved.", step=step.id,
                                options=("approve", "rebuild", "accept")))
    return out


async def check_credentials(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every secret an activity reads is in the vault (or the environment), and usable."""
    import os

    from app.vault import store as vault

    requirements = ctx.metadata.get("activity_requirements") or {}
    tool_steps = {(s.config or {}).get("tool_name"): s.id for s in definition.steps if _kind(s) == "tool"}
    wanted: dict[str, str] = {}
    for cap_id, req in requirements.items():
        if not isinstance(req, dict) or req.get("name") not in tool_steps:
            continue
        for name in req.get("secrets") or []:
            wanted.setdefault(str(name), tool_steps[req["name"]])
    if not wanted:
        return []
    secrets = {s["name"]: s for s in await asyncio.to_thread(vault.list_secrets)}
    out = []
    for name, step in wanted.items():
        found = secrets.get(name)
        if found is None and not os.environ.get(name):
            out.append(_problem("credentials", f"The secret '{name}' is not in the vault.", step=step,
                                options=("add_secret", "accept")))
        elif found is not None and not found.get("usable"):
            out.append(_problem("credentials", f"The secret '{name}' is {found.get('status')}.",
                                step=step, options=("update_secret", "accept")))
    return out


async def check_connectors(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every connector a step calls still exists."""
    from app.services import connector_service

    out = []
    for step in definition.steps:
        connector_id = (step.config or {}).get("connector_id")
        if _kind(step) != "connector" or not connector_id:
            continue
        try:
            found = await connector_service.get_connector(connector_id)
        except Exception as e:  # noqa: BLE001
            if "404" in str(e) or "not found" in str(e).lower():
                found = None
            else:
                raise
        if not found or not found.get("id"):
            out.append(_problem("connector", f"Connector '{connector_id}' does not exist any more.",
                                step=step.id, options=("choose_connector", "accept")))
        elif found.get("active") is False:
            out.append(_problem("connector", f"Connector '{found.get('name') or connector_id}' is "
                                "not active.", step=step.id, options=("choose_connector", "accept")))
    return out


def _statement_problem(name: str) -> Optional[str]:
    """Why a database step's statement would fail now (tried, always rolled back)."""
    from app.db_connections import engines, queries, store

    q = queries.get(name)
    if not q:
        return f"its query '{name}' was deleted"
    url = store.url_for(q.get("connection_name") or "", consumer="readiness")
    if not url:
        return f"the connection '{q.get('connection_name')}' has no URL in the vault"
    empty = {p: None for p in engines.bound_parameters(q["sql"])}
    try:
        engines.trial(url, q["sql"], empty, max_rows=1)
    except engines.EngineError as e:
        if engines.schema_error(str(e)):
            return f"the database refuses its statement: {str(e)[:300]}"
        # Placeholder values breaking a constraint: the statement itself resolved.
    return None


async def check_databases(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every database statement still resolves on the real connection (read-only, rolled back)."""
    out = []
    for step in definition.steps:
        name = (step.config or {}).get("tool_name")
        if _kind(step) != "tool" or not name or not _is_query(name):
            continue
        why = await asyncio.to_thread(_statement_problem, name)
        if why:
            out.append(_problem("database", f"Step '{step.id}' would fail: {why}.", step=step.id,
                                options=("refine", "accept")))
    return out


async def check_agents(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every agent a step calls exists."""
    from app.services import agent_service

    out = []
    for step in definition.steps:
        agent_id = (step.config or {}).get("agent_id")
        if _kind(step) != "agent" or not agent_id:
            continue
        try:
            found = await agent_service.get_agent(ctx.client, agent_id)
        except Exception as e:  # noqa: BLE001
            if "404" in str(e) or "not found" in str(e).lower():
                found = None
            else:
                raise
        if not found or not found.get("id"):
            out.append(_problem("agent", f"Agent '{agent_id}' does not exist.", step=step.id,
                                options=("rebuild", "accept")))
    return out


async def check_gateway(ctx: PipelineContext, definition: Any) -> list[dict]:
    """Every system a step reaches through the gateway (design §11.4): its
    connection exists, is not disabled, and is writable when the step writes."""
    from app import gateway
    from app.gateway import connections as gw_connections
    from app.verification import effects

    if not gateway.enabled():
        return []
    found = await asyncio.to_thread(effects.of_definition, definition)
    problems: list[dict] = []
    for step_id, e in found.items():
        if not e.connection or e.kind not in ("data", "api"):
            continue
        conn = await asyncio.to_thread(gw_connections.get, e.connection)
        if conn is None:
            problems.append(_problem("gateway", f"step '{step_id}' uses connection {e.connection}, which does "
                                     "not exist", step=step_id, options=("add_connection",)))
        elif conn.status == "disabled":
            problems.append(_problem("gateway", f"connection {conn.name} is disabled, and step '{step_id}' "
                                     "uses it", step=step_id, options=("enable", "accept")))
        elif e.writes_data and conn.access != "read_write":
            problems.append(_problem("gateway", f"step '{step_id}' writes through {conn.name}, which is "
                                     "read-only", step=step_id, options=("make_read_write", "accept")))
    return problems


LIVE_CHECKS = {
    "activities": check_activities,
    "credentials": check_credentials,
    "connectors": check_connectors,
    "databases": check_databases,
    "agents": check_agents,
    "gateway": check_gateway,
}


async def assess(ctx: PipelineContext) -> dict:
    """Check the workflow now; store and return the readiness report."""
    definition = getattr(ctx.workflow_spec, "definition", None)
    problems = build_problems(ctx)
    checks: dict[str, str] = {}
    unchecked: list[dict] = []

    async def run(name: str, fn) -> list[dict]:
        try:
            found = await asyncio.wait_for(fn(ctx, definition), CHECK_TIMEOUT)
            checks[name] = "failed" if found else "passed"
            return found
        except Exception as e:  # noqa: BLE001 — a service that did not answer is not a fault
            checks[name] = "unchecked"
            unchecked.append({"check": name, "reason": f"{type(e).__name__}: {str(e)[:200]}"})
            logger.warning("Readiness check '%s' could not run: %s", name, e)
            return []

    if definition is not None:
        for found in await asyncio.gather(*(run(n, fn) for n, fn in LIVE_CHECKS.items())):
            problems += found
    report = {"status": NOT_READY if problems or definition is None else READY,
              "problems": problems, "unchecked": unchecked, "checks": checks}
    ctx.metadata[READINESS_KEY] = report
    if definition is not None:
        await _store(definition, report)
    ctx.emit("readiness", json.dumps(report, default=str))
    return report


async def _store(definition: Any, report: dict) -> None:
    """Keep the status on the workflow, for its list entry and page."""
    from app.services.workflow_engine.engine import save_workflow

    try:
        definition.readiness = {"status": report["status"], "problems": len(report["problems"]),
                                "causes": [p["cause"] for p in report["problems"][:5]],
                                "unchecked": [u["check"] for u in report["unchecked"]]}
        await asyncio.to_thread(save_workflow, definition)
    except Exception as e:  # noqa: BLE001 — the report still stands
        logger.warning("Readiness not stored on '%s': %s", getattr(definition, "name", "?"), e)


def blocks(ctx: PipelineContext) -> Optional[str]:
    """Why registration waits for the user, or None."""
    from app.config import settings

    report = ctx.metadata.get(READINESS_KEY)
    if (not getattr(settings, "RUN_READY_GATE", True)
            or not getattr(settings, "RUN_READY_BLOCK_REGISTRATION", True)
            or not isinstance(report, dict) or report.get("status") != NOT_READY):
        return None
    first = (report.get("problems") or [{}])[0].get("cause") or "a readiness check failed"
    more = len(report.get("problems") or []) - 1
    return f"not ready to run: {first}" + (f" (and {more} more)" if more > 0 else "")


class ReadinessGateLayer(WorkflowStepLayer):
    """Checks live what the dry run stubbed, and decides: ready, or not yet."""

    name = "readiness_gate"
    label = "Ready to run?"
    detail = ("Checks live that every secret, connector, database statement, activity and agent "
              "the workflow uses is there and works, and that every example run passes.")
    status_message = "Checking the workflow is ready to run…"

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return (super().should_run(ctx) and bool(getattr(settings, "RUN_READY_GATE", True))
                and getattr(ctx.workflow_spec, "definition", None) is not None)

    async def process(self, ctx: PipelineContext, next):
        ctx.emit("status", self.status_message)
        report = await assess(ctx)
        ctx.set_layer_summary(self.name, "Ready to run." if report["status"] == READY else (
            f"Not ready: {len(report['problems'])} problem(s) — "
            + "; ".join(p["cause"] for p in report["problems"][:2])[:400])
            + (f" ({len(report['unchecked'])} check(s) could not run)" if report["unchecked"] else ""))
        return await next(ctx)
