"""
Verification, versions and promotion (design §11–13, §16).

    POST   /workflows/{name}/verify                         verify a version (default: the working definition)
    POST   /workflows/{name}/verify/stream                  the same, as server-sent events while it runs
    GET    /workflows/{name}/verifications                  verification and shadow runs (``?kind=``)
    GET    /workflows/{name}/verifications/{run_id}         one report
    GET    /workflows/{name}/scenarios                      scenarios (``?include_retired=``)
    POST   /workflows/{name}/scenarios                      add or replace one (a person's edit approves it)
    POST   /workflows/{name}/scenarios/{id}/approve         approve a model-made scenario
    DELETE /workflows/{name}/scenarios/{id}                 retire one
    GET    /workflows/{name}/coverage                       what the scenarios must reach
    GET    /workflows/{name}/coverage/gaps                  targets no scenario reaches yet
    POST   /workflows/{name}/coverage/gaps                  design, check and store scenarios for them
    GET    /workflows/{name}/stages                         versions with stage and drift
    GET    /workflows/{name}/versions/{v}/gate              the promotion gate, item by item
    GET    /workflows/{name}/versions/{v}/manifest          what the version was verified with
    POST   /workflows/{name}/versions/{v}/promote           to verified | shadow | live
    POST   /workflows/{name}/versions/{v}/retire            retire it
    GET    /workflows/{name}/versions/{v}/shadow            the shadow period's report
    GET    /workflows/{name}/versions/{v}/drift             re-classify its drift now
    POST   /workflows/{name}/versions/{v}/repair            propose a version for the drift
    POST   /systems/{connection}/drift                      rediscover a connection and mark versions

Promotion to live records the signed-in person; the gate is the same for
everyone. Verification runs against copies or simulate mode, never live data.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

router = APIRouter(tags=["Verification"])


def _actor() -> Optional[str]:
    from app.auth.context import current_principal

    p = current_principal()
    return p.actor if p is not None else None


def _workflow_or_404(name: str):
    from app.services.workflow_engine.engine import get_workflow

    definition = get_workflow(name)
    if definition is None:
        raise HTTPException(status_code=404, detail=f"No workflow {name}.")
    return definition


class VerifyRequest(BaseModel):
    version: Optional[int] = None
    scenario_ids: Optional[list[str]] = None


@router.post("/workflows/{name}/verify")
async def verify(name: str, body: VerifyRequest):
    from app.verification import run as verification

    await asyncio.to_thread(_workflow_or_404, name)
    try:
        return await verification.verify(name, version=body.version, scenario_ids=body.scenario_ids)
    except verification.VerificationError as e:
        # Nothing to verify yet (no scenarios), or the environment cannot be made.
        raise HTTPException(status_code=409, detail=str(e))
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _sse(event: str, payload: dict) -> str:
    import json

    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


@router.post("/workflows/{name}/verify/stream")
async def verify_stream(name: str, body: VerifyRequest):
    """Verification with its progress as server-sent events: ``start``,
    ``scenario_start``, ``scenario`` (one per scenario, with its result),
    ``ping`` every 15 s, then ``report`` (the whole report) or ``error``, and
    ``done`` last. The run goes on if the client goes away; its report is kept."""
    from fastapi.responses import StreamingResponse

    from app.verification import run as verification

    await asyncio.to_thread(_workflow_or_404, name)
    import threading

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()

    def progress(event: dict) -> None:
        # Raised on the loop itself (verify's own coroutine): queued at once, so it
        # stays ahead of the report; from a worker thread, handed to the loop.
        if threading.get_ident() == loop_thread:
            queue.put_nowait(("progress", event))
        else:
            loop.call_soon_threadsafe(queue.put_nowait, ("progress", event))

    async def work() -> None:
        try:
            report = await verification.verify(name, version=body.version, scenario_ids=body.scenario_ids,
                                               progress=progress)
            await queue.put(("report", report))
        except Exception as e:  # noqa: BLE001 — reported in the stream
            kind = ("conflict" if isinstance(e, verification.VerificationError) else
                    "not_found" if isinstance(e, LookupError) else
                    "invalid" if isinstance(e, ValueError) else "internal")
            await queue.put(("error", {"kind": kind, "detail": str(e)}))
        finally:
            await queue.put(("end", None))

    task = asyncio.create_task(work())

    async def events():
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield _sse("ping", {})
                continue
            if kind == "end":
                yield _sse("done", {})
                return
            if kind == "progress":
                yield _sse(str(payload.get("type") or "progress"), payload)
            else:
                yield _sse(kind, payload)

    response = StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)
    return response


#: Verification tasks started by the stream route (kept referenced while they run).
_RUNNING: set = set()


@router.get("/workflows/{name}/verifications")
async def list_verifications(name: str, kind: Optional[str] = Query(None), limit: int = Query(50, le=500)):
    from app.verification import run as verification

    return {"runs": await asyncio.to_thread(verification.list_runs, name, kind=kind, limit=limit)}


@router.get("/workflows/{name}/verifications/{run_id}")
async def get_verification(name: str, run_id: str):
    from app.verification import run as verification

    report = await asyncio.to_thread(verification.get_report, run_id)
    if not report or report.get("workflow") != name:
        raise HTTPException(status_code=404, detail="No such verification run.")
    return report


# ── Scenarios ────────────────────────────────────────────────────────────


@router.get("/workflows/{name}/scenarios")
async def list_scenarios(name: str, include_retired: bool = Query(False)):
    from app.verification import scenarios

    return {"scenarios": await asyncio.to_thread(scenarios.list_for, name, include_retired=include_retired)}


@router.post("/workflows/{name}/scenarios")
async def save_scenario(name: str, body: dict):
    from app.verification import scenarios

    await asyncio.to_thread(_workflow_or_404, name)
    try:
        return await asyncio.to_thread(scenarios.save, name, body, source="user", actor=_actor())
    except scenarios.ScenarioError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.post("/workflows/{name}/scenarios/{scenario_id}/approve")
async def approve_scenario(name: str, scenario_id: str):
    from app.verification import scenarios

    found = await asyncio.to_thread(scenarios.approve, name, scenario_id, _actor() or "unknown")
    if not found:
        raise HTTPException(status_code=404, detail="No such scenario.")
    return found


@router.delete("/workflows/{name}/scenarios/{scenario_id}")
async def retire_scenario(name: str, scenario_id: str):
    from app.verification import scenarios

    if not await asyncio.to_thread(scenarios.retire, name, scenario_id):
        raise HTTPException(status_code=404, detail="No such scenario.")
    return {"retired": scenario_id}


@router.get("/workflows/{name}/coverage")
async def coverage(name: str):
    from app.verification import scenarios

    definition = await asyncio.to_thread(_workflow_or_404, name)
    return {"targets": await asyncio.to_thread(scenarios.coverage_targets, definition)}


@router.get("/workflows/{name}/coverage/gaps")
async def coverage_gaps(name: str):
    from app.verification import gaps

    definition = await asyncio.to_thread(_workflow_or_404, name)
    return {"gaps": await asyncio.to_thread(gaps.missing, name, definition)}


class GapRequest(BaseModel):
    count: int = Field(3, ge=1, le=10)


@router.post("/workflows/{name}/coverage/gaps")
async def fill_coverage_gaps(name: str, body: GapRequest):
    """Scenarios designed for the gaps, each bound on real rows (read-only) before
    it is stored; stored as the model's, so their guesses stay advisory."""
    from app.dependencies import get_mistral_client
    from app.verification import gaps

    await asyncio.to_thread(_workflow_or_404, name)
    try:
        return await gaps.fill(name, get_mistral_client(), count=body.count)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


# ── Versions and promotion ───────────────────────────────────────────────


@router.get("/workflows/{name}/stages")
async def stages(name: str):
    from app.verification import promotion
    from app.workflow_revisions import store

    versions = await asyncio.to_thread(store.list_versions, name)
    pinned = await asyncio.to_thread(promotion.pinned, name)
    return {"versions": versions, "live": (pinned or {}).get("version"),
            "blocked": (pinned or {}).get("blocked"),
            "shadow": await asyncio.to_thread(promotion.shadow_version, name)}


def _promotion_error(e) -> HTTPException:
    return HTTPException(status_code=409, detail={"message": str(e), "gate": getattr(e, "gate", None)})


@router.get("/workflows/{name}/versions/{version}/gate")
async def gate(name: str, version: int):
    from app.dependencies import get_mistral_client
    from app.verification import promotion

    try:
        return await promotion.gate(name, version, client=get_mistral_client())
    except promotion.PromotionError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/workflows/{name}/versions/{version}/manifest")
async def manifest(name: str, version: int):
    from app.verification import promotion

    found = await asyncio.to_thread(promotion.manifest_of, name, version)
    if found is None:
        raise HTTPException(status_code=404, detail="That version has no manifest: it was never verified.")
    return found


class PromoteRequest(BaseModel):
    target: str = Field("verified", description="verified | shadow | live")
    #: Connections the person accepts as checked in simulate mode only (no copy).
    accept_simulate: Optional[list[str]] = None


@router.post("/workflows/{name}/versions/{version}/promote")
async def promote(name: str, version: int, body: PromoteRequest):
    from app.dependencies import get_mistral_client
    from app.verification import promotion

    if body.target not in ("verified", "shadow", "live"):
        raise HTTPException(status_code=422, detail="target is verified, shadow or live.")
    try:
        return await promotion.promote(name, version, body.target, actor=_actor(),
                                       accept_simulate=body.accept_simulate, client=get_mistral_client())
    except promotion.PromotionError as e:
        raise _promotion_error(e)


@router.post("/workflows/{name}/versions/{version}/retire")
async def retire(name: str, version: int):
    from app.verification import promotion

    try:
        return await promotion.promote(name, version, "retired", actor=_actor())
    except promotion.PromotionError as e:
        raise _promotion_error(e)


@router.get("/workflows/{name}/versions/{version}/shadow")
async def shadow_report(name: str, version: int):
    from app.verification import shadow

    return await asyncio.to_thread(shadow.report, name, version)


@router.get("/workflows/{name}/versions/{version}/drift")
async def drift_of(name: str, version: int):
    from app.systems import drift
    from app.verification import promotion

    found = await asyncio.to_thread(promotion.manifest_of, name, version)
    if found is None:
        raise HTTPException(status_code=404, detail="That version has no manifest: it was never verified.")
    result = await asyncio.to_thread(drift.classify, found)
    await asyncio.to_thread(promotion.set_drift, name, version, result["status"],
                            {"changes": result["changes"]} if result["changes"] else None)
    return result


@router.post("/workflows/{name}/versions/{version}/repair")
async def repair(name: str, version: int, verify: bool = Query(True)):
    from app.dependencies import get_mistral_client
    from app.systems import repair as drift_repair

    return await drift_repair.repair(name, version, get_mistral_client(), verify=verify)


@router.post("/systems/{connection}/drift")
async def check_drift(connection: str):
    from app.systems import drift

    try:
        return await asyncio.to_thread(drift.check, connection)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
