"""
Shadow runs (design §11.7).

A version in stage ``shadow`` runs beside every real run of its workflow (or
alone, for a workflow with no live version): same input, reads from the real
systems, **every write and outside effect simulated** — SQL writes run and are
rolled back, API calls and connectors not made, reviews approved without
waiting. Each shadow run is a ``verification_runs`` row of kind ``shadow``
holding the steps that failed, the decisions made and the simulated writes.

``report`` compares the shadow runs with the live runs they ran beside:

* a shadow run that failed where the live run completed is a regression;
* a decision table that decided differently from the live version's is listed;
* the number of writes per run is compared with the range the scenarios showed.

The period passes after ``SHADOW_RUNS`` shadow runs, or ``SHADOW_DAYS`` days
with at least one run, with no regression.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.database import SessionLocal
from app.verification.models import VerificationRunRecord

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def start(workflow: str, version: int, inputs: dict, live_execution_id: str) -> None:
    """Start a shadow run of ``version`` beside ``live_execution_id``; never awaited."""
    from app.core.runtime import spawn

    spawn(run(workflow, version, inputs, live_execution_id), name=f"shadow:{workflow}:{live_execution_id}")


def _decisions(run) -> dict:
    out = {}
    for r in run.step_results:
        if isinstance(r.output, dict) and "matched_rules" in r.output:
            out[r.step_id] = {k: v for k, v in r.output.items() if k != "matched_rules"}
    return out


async def run(workflow: str, version: int, inputs: dict, live_execution_id: Optional[str]) -> dict:
    """One shadow run, recorded. Never raises."""
    from app.services.workflow_engine import engine
    from app.verification import context as verification
    from app.verification.run import definition_for

    record_id = uuid.uuid4().hex
    db = SessionLocal()
    try:
        db.add(VerificationRunRecord(id=record_id, workflow=workflow, version=version, kind="shadow",
                                     status="running", live_execution_id=live_execution_id, report="{}",
                                     started_at=_now()))
        db.commit()
    finally:
        db.close()
    report: dict = {"live_execution_id": live_execution_id}
    status = "error"
    try:
        definition, _ = await asyncio.to_thread(definition_for, workflow, version)
        check = verification.VerificationContext(run_id=record_id, workflow=workflow, version=version,
                                                 default_mode="simulate", shadow=True)
        with verification.enabled(check):
            shadow = await engine.execute_workflow(workflow, dict(inputs), execution_id=f"shadow-{record_id[:12]}",
                                                   wait_for_result=True, definition=definition, version=version)
        failed = [{"step": r.step_id, "error": (r.error or "")[:300]} for r in shadow.step_results
                  if r.status == "failed"]
        report.update({"execution_id": shadow.execution_id,
                       "status": str(getattr(shadow.status, "value", shadow.status)),
                       "failed_steps": failed, "decisions": _decisions(shadow),
                       "simulated_writes": [{"step": j.get("step_id"), "ref": j.get("ref"),
                                             "status": j.get("status")} for j in check.journal]})
        status = "passed" if not failed and report["status"] == "COMPLETED" else "failed"
    except Exception as e:  # noqa: BLE001 — a shadow run never affects the live one
        logger.warning("Shadow run of %s v%s failed to run: %s", workflow, version, e)
        report["error"] = f"{type(e).__name__}: {e}"[:500]
    db = SessionLocal()
    try:
        row = db.get(VerificationRunRecord, record_id)
        if row is not None:
            row.status, row.finished_at = status, _now()
            row.report = json.dumps(report, default=str)
            db.commit()
    finally:
        db.close()
    return {"id": record_id, "status": status, **report}


def report(workflow: str, version: int) -> dict:
    """Whether the shadow period of ``version`` passed, and why not."""
    from app.config import settings
    from app.services.workflow_engine import engine

    db = SessionLocal()
    try:
        rows = (db.query(VerificationRunRecord)
                .filter(VerificationRunRecord.workflow == workflow, VerificationRunRecord.version == version,
                        VerificationRunRecord.kind == "shadow", VerificationRunRecord.status != "running")
                .order_by(VerificationRunRecord.started_at).all())
        runs = []
        for r in rows:
            try:
                body = json.loads(r.report or "{}")
            except ValueError:
                body = {}
            runs.append({"id": r.id, "status": r.status, "started_at": r.started_at, **body})
    finally:
        db.close()
    regressions, differing = [], []
    for item in runs:
        live = engine.get_execution(item["live_execution_id"]) if item.get("live_execution_id") else None
        live_status = str(getattr(getattr(live, "status", None), "value", getattr(live, "status", "")) or "")
        if item["status"] != "passed" and live_status == "COMPLETED":
            regressions.append({"shadow": item["id"], "live": item.get("live_execution_id"),
                                "failed_steps": item.get("failed_steps"), "error": item.get("error")})
        if live is not None:
            live_decisions = _decisions(live)
            for step, decided in (item.get("decisions") or {}).items():
                if step in live_decisions and live_decisions[step] != decided:
                    differing.append({"step": step, "shadow": decided, "live": live_decisions[step],
                                      "live_execution": item.get("live_execution_id")})
    needed_runs = int(getattr(settings, "SHADOW_RUNS", 20))
    days = float(getattr(settings, "SHADOW_DAYS", 3.0))
    first = runs[0]["started_at"] if runs else None
    elapsed = (_now() - first) if first else timedelta(0)
    enough = len(runs) >= needed_runs or (runs and elapsed >= timedelta(days=days))
    if regressions:
        reason = f"{len(regressions)} shadow run(s) failed where the live run completed"
    elif not enough:
        reason = (f"{len(runs)} of {needed_runs} shadow runs so far"
                  + (f", {elapsed.days} of {days:g} days" if runs else ""))
    else:
        reason = ""
    writes = [len(i.get("simulated_writes") or []) for i in runs]
    return {"workflow": workflow, "version": version, "runs": len(runs), "needed_runs": needed_runs,
            "days": round(elapsed.total_seconds() / 86400, 2), "needed_days": days,
            "passed": bool(enough) and not regressions, "reason": reason, "regressions": regressions,
            "differing_decisions": differing[:50],
            "writes_per_run": {"min": min(writes), "max": max(writes)} if writes else None}
