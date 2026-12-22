"""
Drift repair (design §13.3): a version a system change blocked or put at risk
gets a proposed successor.

For each data step the drift touched, the SQL writer rewrites its statement
against the schema as it is now (``database_layer.rewrite_query``), saved as a
new query so the old version keeps its own. The definition with those queries
is recorded as a new **draft** version and verified like any other. It is never
promoted here: a person promotes it, through the same gate.

A step whose data is gone cannot be rewritten; the repair says so, and the
version stays blocked.
"""

from __future__ import annotations

import logging
from typing import Optional

from app.core.context import PipelineContext
from app.core.layer import Layer, NextFn

logger = logging.getLogger(__name__)


def _changes_by_step(detail: Optional[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in (detail or {}).get("changes") or []:
        if c.get("effect") in ("blocked", "at_risk") and c.get("step"):
            where = c["entity"] + (f".{c['field']}" if c.get("field") else "")
            out.setdefault(c["step"], []).append(f"{where}: {c.get('detail') or c['change']} ({c['class']})")
    return out


async def repair(workflow: str, version: int, client, *, verify: bool = True) -> dict:
    """Propose a repaired version of ``workflow`` v``version``.

    ``{"status": "proposed"|"nothing_to_repair"|"failed", "version"?, "steps": {id: {...}},
    "verification"?}``."""
    import asyncio

    from app.layers.workflow.database_layer import rewrite_query
    from app.services.workflow_engine.models import WorkflowDefinition
    from app.verification import promotion
    from app.workflow_revisions import store as revisions

    record = await asyncio.to_thread(revisions.get_version, workflow, version)
    if not record:
        return {"status": "failed", "error": f"{workflow} has no version {version}"}
    by_step = _changes_by_step(record.get("drift_detail"))
    if not by_step:
        return {"status": "nothing_to_repair", "steps": {}}
    definition = WorkflowDefinition.model_validate(record["definition"])
    manifest = promotion.manifest_of(workflow, version) or {}
    steps: dict[str, dict] = {}
    changed = False
    for step in definition.steps:
        changes = by_step.get(step.id)
        if not changes:
            continue
        config = dict(step.config or {})
        name = str(config.get("tool_name") or "").split("@", 1)[0]
        if not name.startswith("dbq_"):
            steps[step.id] = {"status": "not_repairable",
                              "reason": "only saved-query steps are rewritten; change this step by hand"}
            continue
        result = await rewrite_query(client, name, changes,
                                     goal=str((manifest.get("steps") or {}).get(step.id, {}).get("name") or ""))
        if "query" not in result:
            steps[step.id] = {"status": "failed", "query": name, "reason": result.get("error")}
            continue
        new_name = result["query"]["name"]
        config["tool_name"] = new_name
        step.config = config
        changed = True
        steps[step.id] = {"status": "rewritten", "from": name, "to": new_name, "changes": changes}
    if not changed:
        return {"status": "failed", "steps": steps}
    number = await asyncio.to_thread(revisions.record_version, workflow, definition, source="drift_repair",
                                     label=f"Drift repair of v{version}")
    out = {"status": "proposed", "version": number, "steps": steps}
    if verify and number is not None:
        from app.verification import run as verification

        try:
            report = await verification.verify(workflow, version=number)
            out["verification"] = {k: report.get(k) for k in ("id", "status", "passed", "total")}
        except Exception as e:  # noqa: BLE001 — the proposal stands; verification can be re-run
            out["verification"] = {"status": "error", "error": str(e)[:300]}
    return out


class DriftRepairLayer(Layer):
    """Pipeline form of ``repair``: reads ``workflow``, ``version`` and the client
    from ``ctx.metadata`` and leaves the result in ``ctx.metadata["drift_repair"]``."""

    name = "drift_repair"
    label = "Drift repair"
    decision = "Rewrite the data steps a database change broke, as a new version to verify"

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        meta = ctx.metadata
        workflow, version, client = meta.get("workflow"), meta.get("version"), meta.get("client")
        if workflow and version is not None and client is not None:
            meta["drift_repair"] = await repair(str(workflow), int(version), client,
                                                verify=bool(meta.get("verify", True)))
        return await next(ctx)
