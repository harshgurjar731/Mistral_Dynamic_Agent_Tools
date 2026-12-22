"""
Management Routes — Tool listing, approval, rejection, and MCP publishing.
"""

import json
import logging
import os
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import ToolRecord
from app.schemas import ToolResponse, ToolListResponse, ApproveRejectResponse, ToolUpdateRequest, ToolImportRequest
from app.services.synthesis_service import (
    activate_version,
    approve_tool,
    delete_tool,
    import_tool,
    reject_tool,
    update_tool,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Management"])


class PublishMcpRequest(BaseModel):
    server_name: str


def _loads(text):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _record_to_response(record: ToolRecord, *, full: bool = True) -> ToolResponse:
    """Convert a ToolRecord (one version) to a ToolResponse."""
    spec = _loads(record.spec_json) or {}
    return ToolResponse(
        id=record.id,
        name=record.name,
        hash=record.hash,
        version=record.version,
        version_no=record.version_no or 1,
        is_active=bool(record.is_active),
        schema=json.loads(record.schema_json),
        output_schema=_loads(record.output_schema_json),
        status=record.status,
        source_code=record.source_code,
        sandbox_output=record.sandbox_output,
        created_at=record.created_at,
        mcp_published=record.mcp_published if record.mcp_published else False,
        mcp_server_name=record.mcp_server_name,
        purpose=record.purpose or "tool",
        kind=record.kind or "pure",
        side_effects=record.side_effects or "none",
        review_required=bool(record.review_required),
        spec=spec if full and spec else None,
        report=_loads(record.report_json) if full else None,
        secrets=[str(s) for s in (spec.get("secrets") or []) if str(s).strip()]
        if isinstance(spec, dict) else [],
    )


@router.get("/tools", response_model=ToolListResponse)
def list_tools(include_versions: bool = False, db: Session = Depends(get_db)):
    """List tools: each tool's active version plus any version awaiting a decision.

    Superseded versions are omitted unless ``include_versions`` is set — with
    versioning, listing every row would show one tool many times over.
    """
    records = db.query(ToolRecord).order_by(ToolRecord.name, ToolRecord.version_no).all()
    if not include_versions:
        active_names = {r.name for r in records if r.is_active}
        records = [
            r for r in records
            if r.is_active
            or r.status == "pending_approval"
            or (r.name not in active_names and r.status != "approved")
        ]
    tools = [_record_to_response(r) for r in records]
    return ToolListResponse(tools=tools, count=len(tools))


@router.get("/tools/{name}/versions", response_model=ToolListResponse)
def list_versions(name: str, db: Session = Depends(get_db)):
    """Every version of one tool, newest first."""
    from app.synthesis import registry

    records = registry.versions_of(db, name)
    if not records:
        raise HTTPException(status_code=404, detail="Tool not found")
    tools = [_record_to_response(r) for r in records]
    return ToolListResponse(tools=tools, count=len(tools))


@router.post("/tools/{tool_id}/activate", response_model=ApproveRejectResponse)
def activate(tool_id: int, db: Session = Depends(get_db)):
    """Make an approved version the active one (rollback / roll-forward)."""
    result = activate_version(db, tool_id)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return ApproveRejectResponse(**result)


@router.get("/tools/by-hash/{hash}")
def get_tool_by_hash(hash: str, db: Session = Depends(get_db)):
    """Lookup tool by content hash."""
    record = db.query(ToolRecord).filter_by(hash=hash).first()
    if not record:
        raise HTTPException(status_code=404, detail="Tool not found")
    return _record_to_response(record)


@router.get("/tools/legacy-activities")
def legacy_activities(db: Session = Depends(get_db)):
    """Approved activities still on the legacy contract (phase 7). ``reaches``
    says why one cannot run without a network — it must be rebuilt as v3;
    the others run in the runner's no-network compatibility mode."""
    from app.config import settings
    from app.services.execution_service import legacy_reach
    from app.synthesis import registry

    out = []
    for r in db.query(ToolRecord).filter_by(status="approved", purpose="activity").all():
        if not r.is_active:
            continue
        spec = registry.spec_of(r)
        if spec.v3:
            continue
        out.append({"name": r.name, "version": r.version_no, "reaches": legacy_reach(r.source_code or "", spec)})
    return {"in_process": settings.LEGACY_ACTIVITIES_IN_PROCESS, "count": len(out),
            "must_rebuild": sum(1 for a in out if a["reaches"]), "activities": out}


@router.get("/tools/pending", response_model=ToolListResponse)
def list_pending_tools(db: Session = Depends(get_db)):
    """List tools awaiting approval."""
    records = db.query(ToolRecord).filter_by(status="pending_approval").all()
    tools = [_record_to_response(r) for r in records]
    return ToolListResponse(tools=tools, count=len(tools))


@router.post("/tools/{tool_id}/approve", response_model=ApproveRejectResponse)
def approve(tool_id: int, db: Session = Depends(get_db)):
    """Approve a pending tool — writes to disk and registers for execution."""
    result = approve_tool(db, tool_id)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return ApproveRejectResponse(**result)


@router.post("/tools/{tool_id}/reject", response_model=ApproveRejectResponse)
def reject(tool_id: int, db: Session = Depends(get_db)):
    """Reject a pending tool."""
    result = reject_tool(db, tool_id)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return ApproveRejectResponse(**result)


@router.delete("/tools/{tool_id}")
def delete(tool_id: int, db: Session = Depends(get_db)):
    """Delete a tool from DB, disk, and cache."""
    result = delete_tool(db, tool_id)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@router.put("/tools/{tool_id}")
def update(tool_id: int, request: ToolUpdateRequest, db: Session = Depends(get_db)):
    """Update a tool's code, description and (optionally) its purpose."""
    result = update_tool(db, tool_id, request.source_code, request.description, request.purpose)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@router.post("/tools/import", response_model=ApproveRejectResponse)
def import_tool_endpoint(request: ToolImportRequest, db: Session = Depends(get_db)):
    """Install a tool from known-good source, bypassing the synthesis pipeline.

    Used by workflow deployment packages to reproduce a tool that was already
    vetted and approved on the source instance — no LLM codegen, lint or
    sandbox run. Idempotent by content hash: importing the same tool twice is
    a no-op the second time.
    """
    result = import_tool(db, request.name, request.schema, request.source_code, request.hash,
                         request.version, request.purpose, version_no=request.version_no)
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return ApproveRejectResponse(**{k: result[k] for k in ("status", "message", "tool_name")})


@router.post("/tools/{tool_id}/publish-mcp")
async def publish_to_mcp(tool_id: int, request: PublishMcpRequest,
                          db: Session = Depends(get_db)):
    """
    Publish an approved tool to a specific MCP server.
    Steps:
      1. Validate tool exists and is approved
      2. POST code to remote MCP server's deploy API
      3. Register Mistral Connector (idempotent)
      4. Mark mcp_published in DB
      5. Re-discover tools on that server
    """
    from app.services.mcp_manager import mcp_manager
    from app.services.mcp_publisher import deploy_to_mcp_server, ensure_connector_registered

    record = db.query(ToolRecord).filter_by(id=tool_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="Tool not found")
    if record.status != "approved":
        raise HTTPException(status_code=400, detail="Only approved tools can be published to MCP")

    # Check if already published to this server
    if record.mcp_published and record.mcp_server_name == request.server_name:
        return {"status": "already_published", "tool_name": record.name,
                "server_name": request.server_name}

    # Get the server URL from mcp_manager
    server = mcp_manager.servers.get(request.server_name)
    if not server:
        raise HTTPException(status_code=400,
                            detail=f"MCP server '{request.server_name}' not found. Register it first.")

    schema = json.loads(record.schema_json)

    # Step 1: Deploy code to remote MCP server
    try:
        await deploy_to_mcp_server(server.url, record.name, record.source_code, schema)
    except Exception as e:
        logger.error("Failed to deploy tool '%s' to MCP server '%s': %s",
                     record.name, request.server_name, e)
        raise HTTPException(status_code=502,
                            detail=f"Failed to deploy to MCP server: {str(e)}")

    # Step 2: Register as Mistral Connector (best-effort)
    connector_id = None
    try:
        connector_id = await ensure_connector_registered(server.url, request.server_name)
    except Exception as e:
        logger.warning("Connector registration skipped: %s", e)

    # Step 3: Update DB
    record.mcp_published = True
    record.mcp_server_name = request.server_name
    db.commit()

    # Step 4: Re-discover tools on that server
    tools = await mcp_manager.get_server_tools(request.server_name)

    return {
        "status": "published",
        "tool_name": record.name,
        "server_name": request.server_name,
        "connector_id": connector_id,
        "mcp_tools_count": len(tools),
    }



@router.get("/tools/{tool_id:int}", response_model=ToolResponse)
def get_tool(tool_id: int, db: Session = Depends(get_db)):
    """One version by id — including superseded ones, for version history links."""
    record = db.get(ToolRecord, tool_id)
    if not record:
        raise HTTPException(status_code=404, detail="Tool not found")
    return _record_to_response(record)


@router.get("/secrets/status")
def secrets_status(names: str = ""):
    """Whether each named secret can reach a tool: allowlisted and set.

    Never returns a value — only the two booleans the workflow prerequisite
    check needs to tell a user what to configure.
    """
    import os

    from app.config import settings

    allowed = settings.secrets_allowlist
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    return {"secrets": {n: {"allowed": n in allowed, "set": bool(os.environ.get(n))}
                        for n in wanted}}


# ── Cleanup (Settings → Cleanup on the backend) ───────────────────────────
#
# Back to a fresh install: every synthesised tool and activity, every
# synthesis job and every generated document goes. The predefined native tools
# stay — a fresh install seeds them on boot — and are re-seeded afterwards in
# case one was edited.

_DOCUMENTS_DIR = "/app/documents"


def _generated_documents() -> list[str]:
    if not os.path.isdir(_DOCUMENTS_DIR):
        return []
    return [os.path.join(_DOCUMENTS_DIR, f) for f in os.listdir(_DOCUMENTS_DIR)
            if os.path.isfile(os.path.join(_DOCUMENTS_DIR, f))]


@router.get("/admin/cleanup")
def cleanup_preview(db: Session = Depends(get_db)):
    """What a cleanup would remove."""
    from app.models import SynthesisJob
    from app.services.synthesis_service import PREDEFINED_TOOL_NAMES

    names = {r.name for r in db.query(ToolRecord.name).all()} - PREDEFINED_TOOL_NAMES
    return {
        "tools": len(names),
        "tool_versions": db.query(ToolRecord).filter(~ToolRecord.name.in_(PREDEFINED_TOOL_NAMES)).count(),
        "synthesis_jobs": db.query(SynthesisJob).count(),
        "documents": len(_generated_documents()),
    }


@router.post("/admin/cleanup")
def cleanup(db: Session = Depends(get_db)):
    """Remove every synthesised tool, activity, synthesis job and generated document."""
    from app.models import SynthesisJob
    from app.seed_native_tools import seed_native_tools
    from app.services.synthesis_service import PREDEFINED_TOOL_NAMES
    from app.synthesis import registry

    names = {r.name for r in db.query(ToolRecord.name).all()} - PREDEFINED_TOOL_NAMES
    versions = sum(registry.delete_name(db, name) for name in sorted(names))

    # A job still running would write its tool back moments later; leave it.
    jobs = (db.query(SynthesisJob)
            .filter(~SynthesisJob.status.in_(("queued", "running")))
            .delete(synchronize_session=False))
    running = db.query(SynthesisJob).count()
    db.commit()

    documents = 0
    for path in _generated_documents():
        try:
            os.remove(path)
            documents += 1
        except OSError as e:
            logger.warning("Could not delete %s: %s", path, e)

    seed_native_tools(db)
    logger.info("Cleanup: %d tool(s) (%d version(s)), %d job(s), %d document(s) removed",
                len(names), versions, jobs, documents)
    return {
        "tools": len(names),
        "tool_versions": versions,
        "synthesis_jobs": jobs,
        "synthesis_jobs_kept_running": running,
        "documents": documents,
    }
