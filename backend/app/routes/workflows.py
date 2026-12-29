"""
Workflow Routes — CRUD and execution for dynamic workflows.

Execution routing strategy:
  1. If workflow is_deployed → try Mistral server execution first
  2. Gracefully fall back to local DAG engine if server is unreachable
  3. Source field in response tells the UI which path was taken
"""

import asyncio
import logging
import os
import time
from collections import Counter
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, File, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agents_runtime import providers
from app.config import settings
from app.dependencies import current_mistral_api_key
from app.dependencies import get_mistral_client
from app.services.workflow_engine.models import (
    CreateWorkflowRequest, ExecuteWorkflowRequest,
    WorkflowExecutionResponse, WorkflowListResponse, WorkflowDefinition,
    UpdateWorkflowRequest, ValidateWorkflowRequest, ValidationResponse,
    ScriptResponse, BuilderCatalogResponse, CatalogAgent, CatalogTool,
    CatalogConnector, CatalogDomain,
)
from app.services.workflow_engine.engine import (
    save_workflow, get_workflow, list_workflows, execute_workflow,
)
from app.services.workflow_engine.validation import validate_workflow, format_errors
from app.services import http_pool, remote_workflows, workflow_planner
from app.services.mistral_workflows_compiler import (
    WorkflowCompileError,
    compile_workflow_to_python,
)

logger = logging.getLogger(__name__)

# ── Worker deployment name — must match what mistral_worker.py uses ───────────
# This is the task_queue your worker polls. Execution must target the same name.
#: The platform's base task queue (the Default workspace's). Runs go to the
#: caller's own workspace queue: worker_deployment().
WORKER_DEPLOYMENT = os.environ.get("DEPLOYMENT_NAME", "default")


def worker_deployment() -> str:
    from app.auth.workers import current_deployment_name

    return current_deployment_name()

router = APIRouter(tags=["Workflows"])


# ── Mistral API proxy helpers ─────────────────────────────────────────────────

def _mistral_headers() -> dict:
    return {"Authorization": f"Bearer {current_mistral_api_key()}"}


def _mistral_get(path: str, timeout: float = 8.0):
    # One pooled client (app.services.http_pool): keep-alive instead of a new
    # TLS handshake per call. The headers still carry the caller's key.
    try:
        return http_pool.mistral_sync().get(path, headers=_mistral_headers(), timeout=timeout)
    except Exception:
        return None


def _mistral_post(path: str, body: dict, timeout: float = 30.0):
    try:
        return http_pool.mistral_sync().post(
            path,
            headers={**_mistral_headers(), "Content-Type": "application/json"},
            json=body,
            timeout=timeout,
        )
    except Exception:
        return None


def _mistral_put(path: str, body: dict | None = None, timeout: float = 30.0):
    try:
        kwargs = {
            "headers": _mistral_headers(),
            "timeout": timeout,
        }
        if body is not None:
            kwargs["headers"]["Content-Type"] = "application/json"
            kwargs["json"] = body
            
        return http_pool.mistral_sync().put(path, **kwargs)
    except Exception:
        return None


def _get_mistral_workflow_id(workflow_name: str) -> str | None:
    """Fetch the Mistral server workflow ID for the given workflow name."""
    local = get_workflow(workflow_name)
    if local and local.id and local.is_deployed:
        return local.id  # fast-path from local cache

    remote = remote_workflows.find_remote_workflow(workflow_name)
    return remote.get("id") if remote else None


# ── Plan ──────────────────────────────────────────────────────────────────────

class PlanWorkflowRequest(BaseModel):
    goal: str
    #: {"enabled": bool, "document_ids": [int]} — see ProcessKnowledgeLayer.
    process_knowledge: Optional[dict] = None


@router.post("/workflows/plan")
async def plan_workflow_endpoint(request: PlanWorkflowRequest):
    """
    Stream a multi-phase workflow planning process via SSE.
    Phases: Analyse → Synthesise tools → Create agents → Build DAG
            → Save → Compile → Register → le Chat
    """
    client = get_mistral_client()
    return StreamingResponse(
        workflow_planner.plan_workflow_stream(
            client=client, goal=request.goal, process_knowledge=request.process_knowledge),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── CRUD ──────────────────────────────────────────────────────────────────────

@router.post("/workflows")
async def create_workflow(request: CreateWorkflowRequest):
    """Create a new workflow definition.

    Validates the DAG and refuses to overwrite an existing workflow — use
    ``PUT /workflows/{name}`` to update. Saving does **not** publish: the
    definition is stored as a draft until ``POST /workflows/{name}/publish``.
    """
    definition = request.definition

    if get_workflow(definition.name):
        raise HTTPException(
            status_code=409,
            detail=f"Workflow '{definition.name}' already exists. Use PUT to update it.",
        )

    result = validate_workflow(definition)
    if not result.valid:
        raise HTTPException(
            status_code=422,
            detail=f"Workflow definition is invalid: {format_errors(result)}",
        )

    # A freshly created draft has never been published.
    definition.published_hash = None
    definition.is_deployed = False

    name = save_workflow(definition)

    # save_workflow already applies the lexical heuristics. This adds the
    # LLM pass, which is what a hand-built workflow needs: its steps were named
    # by a person and may describe the work without ever using a vocabulary term.
    from app.services.agent_service import schedule_classification
    from app.catalog.vocab import SubjectType

    schedule_classification(
        get_mistral_client(),
        subject_type=SubjectType.WORKFLOW.value,
        subject_id=name,
        name=name.replace("_", " "),
        description=definition.description or "",
        instructions=" ".join(
            f"{s.id}: {s.description or ''}" for s in definition.steps
        )[:2000],
    )

    return {
        "workflow_name": name,
        "message": "Workflow created",
        "steps": len(definition.steps),
        "warnings": [i.model_dump() for i in result.issues if i.severity == "warning"],
    }


@router.put("/workflows/{workflow_name}")
async def update_workflow(workflow_name: str, request: UpdateWorkflowRequest):
    """Draft-save an existing workflow definition.

    Deployment bookkeeping (``id``, ``is_deployed``, ``published_hash``) is
    carried over from the stored record rather than trusted from the client, so
    a save can never silently claim a workflow is published. Whether the edit
    diverges from what is live is then derived by comparing hashes.
    """
    existing = get_workflow(workflow_name)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    definition = request.definition

    if definition.name != workflow_name:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Workflow name cannot be changed on update "
                f"('{workflow_name}' → '{definition.name}'). The name is baked into the "
                "compiled module and the Mistral registration."
            ),
        )

    result = validate_workflow(definition)
    if not result.valid:
        raise HTTPException(
            status_code=422,
            detail=f"Workflow definition is invalid: {format_errors(result)}",
        )

    # Preserve server-owned fields.
    definition.id = existing.id
    definition.is_deployed = existing.is_deployed
    definition.published_hash = existing.published_hash
    definition.archived = existing.archived

    # Back-fill a baseline for workflows deployed before publish-hash tracking
    # existed: what is currently stored is, by definition, what is live. Without
    # this their first edit would compare against nothing and look already-published.
    if definition.is_deployed and not definition.published_hash:
        definition.published_hash = existing.semantic_hash()

    save_workflow(definition)

    # Every builder save is a version, so a revision can be undone past it and
    # it can be undone itself.
    from app.services.workflow_revision_service import record_external_change

    record_external_change(workflow_name, existing, definition, source="builder",
                           label="Edited in the visual builder")

    return {
        "workflow_name": workflow_name,
        "message": "Workflow saved",
        "steps": len(definition.steps),
        "is_deployed": definition.is_deployed,
        "has_unpublished_changes": definition.has_unpublished_changes,
        "warnings": [i.model_dump() for i in result.issues if i.severity == "warning"],
    }


@router.post("/workflows/{workflow_name}/steps/{step_id}/rebuild-activity")
async def rebuild_step_activity_endpoint(workflow_name: str, step_id: str):
    """Retry building the activity behind one step.

    Built (and smoke-tested) code is bound to the step and the workflow saved;
    a broken build is rolled back by the pipeline and the workflow is left as
    it was. ``status`` says which: reused | built | pending_approval | failed | blocked.
    """
    from app.services.workflow_engine.activity_rebuild import RebuildError, rebuild_step_activity

    definition = get_workflow(workflow_name)
    if not definition:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")
    try:
        resolution, changed = await rebuild_step_activity(definition, step_id)
    except RebuildError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if changed:
        await asyncio.to_thread(save_workflow, definition)
    result = validate_workflow(definition)
    return {
        "workflow_name": workflow_name,
        "step_id": step_id,
        "status": resolution.status,
        "tool_name": resolution.name,
        "version": resolution.version,
        "message": resolution.message,
        "issues": list(resolution.issues),
        "rolled_back": resolution.rolled_back,
        "saved": changed,
        "valid": result.valid,
        "validation_issues": [i.model_dump() for i in result.issues],
    }


# ── Builder support ───────────────────────────────────────────────────────────

async def _validate_with_rules(definition, *, record: bool = False) -> ValidationResponse:
    """Structural validation plus the workflow rules — see ``rule_validation``."""
    from app.services.workflow_engine.rule_validation import validate_with_rules

    return await validate_with_rules(definition, record=record)


@router.post("/workflows/validate", response_model=ValidationResponse)
async def validate_workflow_endpoint(request: ValidateWorkflowRequest):
    """Validate a definition without persisting it.

    Used for live feedback in the visual builder, so it always returns 200 —
    the issue list is the payload, not an error condition.
    """
    return await _validate_with_rules(request.definition)


class WireArgumentsRequest(BaseModel):
    #: The workflow as it is in the builder (it may be unsaved).
    definition: dict
    step_id: str


@router.post("/workflows/wire-arguments")
async def wire_arguments_endpoint(request: WireArgumentsRequest):
    """Propose arguments for one activity step: kept, same-name, then model-matched.

    Nothing is saved — the builder applies the result to its own draft.
    """
    from app.services.workflow_engine.argument_wiring import WiringError, wire_arguments

    try:
        return await wire_arguments(request.definition, request.step_id,
                                    client=get_mistral_client())
    except WiringError as e:
        raise HTTPException(status_code=422, detail=str(e))


class FixFanOutsRequest(BaseModel):
    definition: dict


@router.post("/workflows/fix-fan-outs")
async def fix_fan_outs_endpoint(request: FixFanOutsRequest):
    """Make steps that list several continuations runnable (parallel group or chain).

    Nothing is saved — the builder applies the returned definition to its draft.
    """
    from app.services.workflow_engine.builder_context import fix_fan_outs

    definition, changes = fix_fan_outs(request.definition)
    return {"definition": definition, "changes": changes}


@router.post("/workflows/script/preview", response_model=ScriptResponse)
async def preview_script(request: ValidateWorkflowRequest):
    """Compile an unsaved definition to Mistral Workflows SDK Python.

    Lets the builder show the generated script for a workflow that has not been
    saved yet. Nothing is written to disk.
    """
    definition = request.definition
    result = validate_workflow(definition)
    if not result.valid:
        raise HTTPException(
            status_code=422,
            detail=f"Cannot compile an invalid workflow: {format_errors(result)}",
        )

    try:
        code = compile_workflow_to_python(definition)
    except WorkflowCompileError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return ScriptResponse(
        workflow_name=definition.name,
        code=code,
        line_count=code.count("\n") + 1,
        stale=True,  # never written to disk
    )


@router.get("/workflows/{workflow_name}/script", response_model=ScriptResponse)
async def get_workflow_script(workflow_name: str):
    """Return the compiled script for a saved workflow.

    ``stale`` reports whether the file currently on disk — the one the worker
    has loaded — differs from what the stored definition compiles to. That is
    the signal that the workflow needs publishing.
    """
    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    code = compile_workflow_to_python(workflow)

    stale = True
    file_path = os.path.join(
        os.path.abspath(os.path.join(os.getcwd(), settings.MISTRAL_WORKFLOWS_DIR)),
        f"workflow_{workflow_name}.py",
    )
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                stale = f.read() != code
        except OSError as e:
            logger.warning("Could not read compiled workflow at %s: %s", file_path, e)

    return ScriptResponse(
        workflow_name=workflow_name,
        code=code,
        line_count=code.count("\n") + 1,
        stale=stale,
    )


def unserved_agents(workflow) -> list[dict]:
    """The agents a workflow's steps use that are not served anywhere
    (agents_runtime.serving): designed here, running from their definitions."""
    from app.agents_runtime import definitions
    from app.services.workflow_engine.models import StepType

    out: dict[str, dict] = {}
    try:
        rows = definitions.list_definitions()
    except Exception as e:  # noqa: BLE001 — no definitions: every agent is on Mistral
        logger.debug("Agent definitions unavailable: %s", e)
        return []
    by_ref: dict[str, dict] = {}
    for row in rows:
        for ref in (row["agent_id"], row["local_id"], row.get("mistral_id"), *row.get("aliases", [])):
            if ref:
                by_ref[ref] = row
        by_ref.setdefault(f"name:{(row.get('name') or '').strip().lower()}", row)
    for step in workflow.steps:
        if step.type != StepType.AGENT:
            continue
        ref = str((step.config or {}).get("agent_id") or "")
        row = by_ref.get(ref) or by_ref.get(f"name:{ref.strip().lower()}")
        if row is None or row["serve_mode"] or row["agent_id"] in out:
            continue
        out[row["agent_id"]] = {
            "agent_id": row["agent_id"], "name": row["name"], "provider": row["provider"],
            "model": row["model"], "runtime": row["runtime"], "steps": [],
            "can_serve_on_mistral": (row.get("provider") or "mistral") == "mistral",
        }
    for step in workflow.steps:
        ref = str((step.config or {}).get("agent_id") or "")
        row = by_ref.get(ref) or by_ref.get(f"name:{ref.strip().lower()}")
        if row is not None and row["agent_id"] in out:
            out[row["agent_id"]]["steps"].append(step.id)
    return list(out.values())


class PublishRequest(BaseModel):
    """What to do with agents that are not served (see ``unserved_agents``):
    ``serve`` serves each where its runtime decides (Mistral for a Mistral agent,
    the Agents SDK in the backend otherwise); ``local`` leaves them unserved and
    the workflow worker runs them from their stored definitions."""
    unserved_agents: Optional[str] = None


@router.get("/workflows/{workflow_name}/publish/agents")
async def publish_agents(workflow_name: str):
    """Before publishing: the workflow's agents that are not served, and the question to ask."""
    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")
    agents = await asyncio.to_thread(unserved_agents, workflow)
    return {"unserved": agents, "question": _publish_question(agents) if agents else None}


def _publish_question(agents: list[dict]) -> str:
    names = ", ".join(a["name"] for a in agents)
    return (f"{len(agents)} agent(s) in this workflow are not served: {names}. Serve them now "
            f"(Mistral-model agents on Mistral, others on the Agents SDK), or keep them local — "
            f"the workflow worker then runs them from their stored definitions?")


@router.post("/workflows/{workflow_name}/publish")
async def publish_workflow(workflow_name: str, request: Optional[PublishRequest] = None):
    """Compile, deploy and register a saved workflow on Mistral.

    This is the explicit promotion step: saving keeps edits local, publishing
    makes them live. On success the definition's ``published_hash`` is stamped
    so subsequent edits are detectable as unpublished.

    A workflow whose agents are not all served is not published until the
    caller says what to do with them (``unserved_agents``: ``serve`` or
    ``local``); without that answer the reply is 409 with the agents listed.
    """
    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    decision = (request.unserved_agents if request else None) or None
    pending_agents = await asyncio.to_thread(unserved_agents, workflow)
    if pending_agents and decision not in ("serve", "local"):
        raise HTTPException(status_code=409, detail={
            "code": "unserved_agents", "agents": pending_agents,
            "message": _publish_question(pending_agents),
            "choices": ["serve", "local"],
        })
    served_now: list[dict] = []
    if pending_agents and decision == "serve":
        from app.agents_runtime import serving

        client = get_mistral_client()
        for agent in pending_agents:
            try:
                row = await serving.serve(client, agent["agent_id"])
                served_now.append({"agent_id": agent["agent_id"], "serve_mode": row["serve_mode"]})
            except serving.ServingError as e:
                raise HTTPException(status_code=getattr(e, "status_code", 400),
                                    detail=f"Agent '{agent['name']}' could not be served: {e}")

    # Publishing is the gate that matters — a workflow rule set to "block"
    # must not reach a deployed worker, even if it was saved as a draft while
    # it was still being built.
    result = await _validate_with_rules(workflow, record=True)
    if not result.valid:
        raise HTTPException(
            status_code=422,
            detail=f"Cannot publish an invalid workflow: {format_errors(result)}",
        )

    # Reuse the register path — it writes the compiled module the worker runs
    # and waits for the worker to register it with Mistral.
    registration = await register_workflow_on_mistral(workflow_name)
    action = registration.get("server_action")

    # Only a genuine failure is fatal. `pending_worker` means the module is on
    # disk and the worker simply has not finished reloading — the publish did
    # succeed, so failing here would be wrong (and was the cause of the 502).
    if action == "error":
        raise HTTPException(
            status_code=502,
            detail=(
                "Workflow compiled locally but could not be registered on Mistral: "
                f"{registration.get('detail', 'unknown error')}"
            ),
        )

    # Re-read: register_workflow_on_mistral() persists id / is_deployed / hash.
    published = get_workflow(workflow_name) or workflow
    pending = action == "pending_worker"

    # Phase 7: a stored schedule goes live with the workflow.
    schedule = None
    if not pending:
        from app.services import workflow_triggers

        try:
            if await asyncio.to_thread(workflow_triggers.get_schedule, workflow_name):
                schedule = await asyncio.to_thread(workflow_triggers.apply_schedule,
                                                   get_mistral_client(), workflow_name)
        except Exception as e:  # noqa: BLE001 — publishing succeeded; the schedule is reported
            logger.warning("Schedule of '%s' not applied: %s", workflow_name, e)

    logger.info(
        "Workflow '%s' published (action=%s, hash=%s)",
        workflow_name, action, (published.published_hash or "")[:12],
    )

    return {
        **registration,
        "message": (
            "Workflow published — waiting for the worker to finish registering it."
            if pending
            else "Workflow published"
        ),
        "registration_pending": pending,
        "agents_served": served_now,
        "schedule": schedule,
        "agents_local": [a["agent_id"] for a in pending_agents] if decision == "local" else [],
        "published_hash": published.published_hash,
        "has_unpublished_changes": False,
        "warnings": [i.model_dump() for i in result.issues if i.severity == "warning"],
    }


@router.get("/workflows/builder/catalog", response_model=BuilderCatalogResponse)
async def get_builder_catalog():
    """Everything the builder palette needs, in one round trip.

    Agents, tools and connectors are fetched concurrently; any of them failing
    degrades to an empty list rather than failing the whole palette, so the
    builder still opens when the Tool Service or the Connectors API is down.

    Connector *tools* are deliberately not expanded here — that would be one
    extra API call per connector on every builder open. The inspector fetches
    them for the selected connector instead.
    """
    from app.services import agent_service, connector_service
    from app.services.tool_resolver import tool_resolver
    from app.services.tool_registry import ALL_TOOLS, BUILTIN_TOOLS

    client = get_mistral_client()

    agents_resp, tool_records, connector_resp = await asyncio.gather(
        agent_service.list_agents(client, page=0, page_size=200),
        tool_resolver.list_tools(),
        connector_service.list_connectors(),
        return_exceptions=True,
    )

    agents: list[CatalogAgent] = []
    # Domain annotations for the whole page in one query, so faceting the
    # palette costs one round trip rather than one per agent.
    agent_domains: dict[str, list[str]] = {}
    if not isinstance(agents_resp, Exception):
        try:
            from app.catalog import store as ontology_store
            from app.catalog.vocab import Predicate, SubjectType

            ids = [a["id"] for a in agents_resp.get("items", []) if a.get("id")]
            bulk = ontology_store.annotations_for_many(SubjectType.AGENT.value, ids)
            agent_domains = {
                subject: annotations.get(Predicate.SERVES_DOMAIN.value, [])
                for subject, annotations in bulk.items()
            }
        except Exception as e:
            logger.warning("Builder catalog: could not load domain annotations: %s", e)

    if isinstance(agents_resp, Exception):
        logger.warning("Builder catalog: could not list agents: %s", agents_resp)
    else:
        for item in agents_resp.get("items", []):
            if not item.get("id"):
                continue
            raw_tools = item.get("tools") or []
            tool_names: list[str] = []
            for t in raw_tools:
                if isinstance(t, dict):
                    tool_names.append(
                        t.get("function", {}).get("name") or t.get("type") or ""
                    )
                elif isinstance(t, str):
                    tool_names.append(t)
            agents.append(CatalogAgent(
                id=item["id"],
                name=item.get("name") or item["id"],
                model=item.get("model") or settings.DEFAULT_AGENT_MODEL,
                description=item.get("description"),
                tier=item.get("tier"),
                tools=[t for t in tool_names if t],
                connectors=[
                    ref["connector_id"]
                    for ref in (item.get("connectors") or [])
                    if ref.get("connector_id")
                ],
                domains=agent_domains.get(item["id"], []),
            ))

    tools: list[CatalogTool] = []

    # Mistral-native capabilities — executed platform-side, always available.
    for key in BUILTIN_TOOLS:
        tools.append(CatalogTool(
            name=key,
            description=f"Mistral built-in capability: {key.replace('_', ' ')}",
            source="builtin",
        ))

    # Locally-executed function tools registered in the backend.
    for key, spec in ALL_TOOLS.items():
        if key in BUILTIN_TOOLS or spec.get("type") != "function":
            continue
        fn = spec.get("function", {})
        tools.append(CatalogTool(
            name=key,
            description=fn.get("description"),
            parameters=fn.get("parameters", {}).get("properties", {}),
            required=fn.get("parameters", {}).get("required", []),
            source="native",
        ))

    # Synthesised tools living in the Tool Service — split by purpose so the
    # builder never mixes an agent capability with a standalone workflow step.
    # A record with no "purpose" (pre-dating the field) counts as a tool.
    activities: list[CatalogTool] = []
    if isinstance(tool_records, Exception):
        logger.warning("Builder catalog: could not list tools: %s", tool_records)
    else:
        known = {t.name for t in tools}
        for record in tool_records:
            if record.get("status") != "approved":
                continue
            schema = record.get("schema", {}) or {}
            fn = schema.get("function", {}) or {}
            name = fn.get("name") or record.get("name")
            if not name or name in known:
                continue
            known.add(name)
            params = fn.get("parameters", {}) or {}
            catalog_tool = CatalogTool(
                name=name,
                description=fn.get("description"),
                parameters=params.get("properties", {}),
                required=params.get("required", []),
                status=record.get("status", "approved"),
                source="dynamic",
            )
            if record.get("purpose") == "activity":
                activities.append(catalog_tool)
            else:
                tools.append(catalog_tool)

    # Mistral Connectors — MCP servers the platform hosts credentials for.
    connectors: list[CatalogConnector] = []
    if isinstance(connector_resp, Exception):
        logger.warning("Builder catalog: could not list connectors: %s", connector_resp)
    else:
        for record in connector_resp.get("items", []):
            if not record.get("id"):
                continue
            connectors.append(CatalogConnector(
                id=record["id"],
                name=record.get("name") or record["id"],
                description=record.get("description"),
                icon_url=record.get("icon_url"),
                is_directory=record.get("is_directory", False),
                is_authenticated=record.get("is_authenticated", False),
                active=record.get("active", True),
            ))

    # Only domains that actually have agents — an empty facet is noise.
    domains: list[CatalogDomain] = []
    try:
        from app.catalog import store as ontology_store
        from app.catalog.vocab import Scheme

        used = Counter(d for ds in agent_domains.values() for d in ds)
        for concept in ontology_store.list_concepts(Scheme.DOMAIN.value):
            if used.get(concept["id"]):
                domains.append(CatalogDomain(
                    id=concept["id"],
                    label=concept["label"],
                    parent_id=concept["parent_id"],
                    agent_count=used[concept["id"]],
                ))
    except Exception as e:
        logger.warning("Builder catalog: could not build domain facets: %s", e)

    return BuilderCatalogResponse(
        agents=sorted(agents, key=lambda a: a.name.lower()),
        tools=sorted(tools, key=lambda t: t.name.lower()),
        activities=sorted(activities, key=lambda t: t.name.lower()),
        connectors=sorted(connectors, key=lambda c: c.name.lower()),
        domains=sorted(domains, key=lambda d: d.label.lower()),
        models=providers.usable_choices(settings.agent_model_choices),
        tiers=["foundation", "domain", "use_case"],
    )


@router.get("/workflows", response_model=WorkflowListResponse)
async def list_all_workflows():
    """List all workflow definitions, merged with Mistral server status."""
    from app.services.workflow_engine.engine import deleted_workflow_names

    local_workflows = list_workflows()
    local_dict = {wf.name: wf for wf in local_workflows}
    deleted = deleted_workflow_names()

    try:
        # Every page: the first one holds only the 50 oldest workflows.
        for rw in await asyncio.to_thread(remote_workflows.list_remote_workflows):
            name = rw.get("name")
            if not name:
                continue
            if name in local_dict:
                local_dict[name].is_deployed = True
                local_dict[name].id = rw.get("id")
                # Archived here or there counts as archived: the remote
                # archive runs in the background and can lag or fail, and
                # it used to overwrite a local archive back to active.
                local_dict[name].archived = bool(
                    local_dict[name].archived or rw.get("archived", False)
                )
            elif name in deleted:
                continue
            else:
                local_dict[name] = WorkflowDefinition(
                    id=rw.get("id"),
                    name=name,
                    description=rw.get("description", ""),
                    steps=[],
                    entry_step="",
                    is_deployed=True,
                    archived=rw.get("archived", False),
                    created_at=rw.get("created_at"),
                    updated_at=rw.get("updated_at"),
                )
    except Exception as e:
        logger.warning("Failed to fetch remote workflows: %s", e)

    merged = list(local_dict.values())
    return WorkflowListResponse(workflows=merged, count=len(merged))


@router.get("/workflows/{workflow_name}")
async def get_workflow_detail(workflow_name: str):
    """Get a workflow definition, merged with Mistral server data."""
    workflow = get_workflow(workflow_name)

    # Also fetch remote info
    rw = await asyncio.to_thread(remote_workflows.find_remote_workflow, workflow_name)
    if rw:
        if workflow:
            workflow.is_deployed = True
            workflow.id = rw.get("id")
            workflow.archived = rw.get("archived", False)
        else:
            workflow = WorkflowDefinition(
                id=rw.get("id"),
                name=workflow_name,
                description=rw.get("description", ""),
                steps=[],
                entry_step="",
                is_deployed=True,
                archived=rw.get("archived", False),
                created_at=rw.get("created_at"),
                updated_at=rw.get("updated_at"),
            )

    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    return {"workflow": workflow.model_dump()}


def _delayed_mistral_archive(remote_id: str):
    import time
    time.sleep(5)
    _mistral_put(f"/v1/workflows/{remote_id}/archive")

@router.put("/workflows/{workflow_name}/archive")
async def archive_workflow_endpoint(workflow_name: str, background_tasks: BackgroundTasks):
    """Archive a workflow (locally + on Mistral server)."""
    workflow = get_workflow(workflow_name)
    remote_id = _get_mistral_workflow_id(workflow_name)

    if workflow:
        workflow.archived = True
        save_workflow(workflow)
        # Delete file so worker unregisters it
        py_file = os.path.join(settings.MISTRAL_WORKFLOWS_DIR, f"workflow_{workflow_name}.py")
        if os.path.exists(py_file):
            try:
                os.remove(py_file)
            except Exception:
                pass

    if remote_id:
        background_tasks.add_task(_delayed_mistral_archive, remote_id)

    if not workflow and not remote_id:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    return {"archived": True, "workflow_name": workflow_name}


@router.delete("/workflows/{workflow_name}")
async def delete_workflow_endpoint(workflow_name: str):
    """Delete a workflow: its definition, its compiled module, and (archived) its
    Mistral-hosted copy.

    The Mistral copy is archived rather than destroyed — the platform keeps its
    run history — and the name is remembered so the list does not bring the
    remote copy back.
    """
    from app.services.workflow_engine.engine import delete_workflow

    workflow = get_workflow(workflow_name)
    remote_id = _get_mistral_workflow_id(workflow_name)
    if not workflow and not remote_id:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    delete_workflow(workflow_name)
    # Its schedule (on Mistral too) and webhooks go with it.
    try:
        from app.services import workflow_triggers

        await asyncio.to_thread(workflow_triggers.remove_schedule, get_mistral_client(), workflow_name)
        await asyncio.to_thread(workflow_triggers.forget_workflow, workflow_name)
    except Exception as e:  # noqa: BLE001 — never blocks the delete
        logger.warning("Triggers of '%s' not removed: %s", workflow_name, e)
    # Its revision history goes with it, so a workflow planned again under
    # the same name starts clean.
    from app.workflow_revisions import store as revision_store

    revision_store.forget_workflow(workflow_name)
    py_file = os.path.join(settings.MISTRAL_WORKFLOWS_DIR, f"workflow_{workflow_name}.py")
    if os.path.exists(py_file):
        try:
            os.remove(py_file)
        except OSError as e:
            logging.warning("Could not remove %s: %s", py_file, e)

    remote_archived = None
    if remote_id:
        resp = _mistral_put(f"/v1/workflows/{remote_id}/archive")
        remote_archived = bool(resp is not None and resp.status_code < 300)

    # Documents uploaded for its document inputs go with it: their libraries
    # exist only for this workflow.
    from app.workflow_inputs import documents as input_documents

    try:
        inputs_cleanup = await input_documents.forget_workflow(workflow_name)
    except Exception as e:
        logging.warning("Could not remove the input libraries of %s: %s", workflow_name, e)
        inputs_cleanup = {"error": str(e)}

    from app.services import delete_rules

    return {"deleted": True, "workflow_name": workflow_name, "remote_archived": remote_archived,
            "input_documents": inputs_cleanup,
            # Only the workflow: its agents, tools and activities stay.
            "graph": delete_rules.forget_in_graph("workflow", workflow_name)}


@router.put("/workflows/{workflow_name}/unarchive")
async def unarchive_workflow_endpoint(workflow_name: str):
    """Unarchive a workflow (locally + on Mistral server)."""
    workflow = get_workflow(workflow_name)
    remote_id = _get_mistral_workflow_id(workflow_name)

    if remote_id:
        _mistral_put(f"/v1/workflows/{remote_id}/unarchive")

    if workflow:
        workflow.archived = False
        save_workflow(workflow)
        # Recreate file so worker registers it
        try:
            from app.services.mistral_workflows_compiler import compile_workflow_to_python
            code = compile_workflow_to_python(workflow)
            py_file = os.path.join(settings.MISTRAL_WORKFLOWS_DIR, f"workflow_{workflow_name}.py")
            with open(py_file, "w", encoding="utf-8") as f:
                f.write(code)
        except Exception as e:
            logging.error(f"Failed to recompile workflow on unarchive: {e}")

    if not workflow and not remote_id:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    return {"unarchived": True, "workflow_name": workflow_name}


# ── Execute ───────────────────────────────────────────────────────────────────

def _check_required_inputs(workflow, payload: dict) -> None:
    """Raise 422 unless the payload is exactly what the workflow's inputs declare.

    Required inputs present, every value of its declared type, no inputs the
    workflow does not have, and every document reference one uploaded for that
    input — see ``app.workflow_inputs.run_input``.
    """
    from app.workflow_inputs import run_input

    problems = run_input.check(workflow, payload)
    if problems:
        raise HTTPException(status_code=422, detail="; ".join(problems) + ".")


# ── Document inputs ───────────────────────────────────────────────────────


@router.post("/workflows/{workflow_name}/inputs/{field}/documents")
async def upload_input_document(workflow_name: str, field: str, file: UploadFile = File(...)):
    """Upload a document for one of the workflow's document inputs.

    The file goes into that input's library, attached to the agents that read
    the input, and is read before this returns. The response's ``ref`` is the
    value to send for the input when starting the run.
    """
    from app.workflow_inputs import documents

    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")
    content = await file.read()
    try:
        return await documents.upload(workflow, field, file.filename or "document",
                                      content, file.content_type)
    except documents.DocumentInputError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


@router.delete("/workflows/{workflow_name}/inputs/{field}/documents/{document_id}")
async def delete_input_document(workflow_name: str, field: str, document_id: str):
    """Take back a document uploaded on the run form."""
    from app.workflow_inputs import documents

    try:
        return await documents.remove_upload(workflow_name, field, document_id)
    except documents.DocumentInputError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


class ReadInputsRequest(BaseModel):
    """One chat message to read a workflow's inputs from."""
    message: str = Field(default="", max_length=200_000)
    #: The inputs given so far, as the run would receive them.
    values: dict = Field(default_factory=dict)
    #: The input the person was just asked for.
    asked: Optional[str] = None
    #: Earlier turns, ``{"role", "content"}``, oldest first.
    history: list[dict] = Field(default_factory=list)
    #: Files attached to the message (POST /api/uploads/file results).
    attachments: list[dict] = Field(default_factory=list)
    model: Optional[str] = None


@router.post("/workflows/{workflow_name}/inputs/read")
async def read_inputs_from_message(workflow_name: str, request: ReadInputsRequest,
                                   client=Depends(get_mistral_client)):
    """Which of the workflow's inputs a chat message gives, read by the chat model.

    Only values the run would accept come back in ``values``. Starts nothing.
    """
    from app.workflow_inputs import chat_intake

    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")
    if not request.message.strip() and not request.attachments:
        raise HTTPException(status_code=422, detail="There is no message to read.")
    return await chat_intake.read_message(
        client, workflow, message=request.message, current=request.values, asked=request.asked,
        history=request.history, attachments=request.attachments, model=request.model)


@router.get("/workflows/{workflow_name}/prerequisites")
async def workflow_prerequisites(workflow_name: str):
    """What must be in place before this workflow can run, with how to fix each item.

    ``ready`` is false while any blocking item is unmet; execution refuses to
    start until it is true.
    """
    from app.services.workflow_engine.prerequisites import check_prerequisites

    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")
    return await check_prerequisites(workflow, get_mistral_client())


async def _require_prerequisites(workflow) -> None:
    """Raise 409 with the prerequisite report while any blocking item is unmet."""
    from app.services.workflow_engine.prerequisites import check_prerequisites

    report = await check_prerequisites(workflow, get_mistral_client())
    if report["ready"]:
        return
    unmet = [i["title"] + (f" — {i['detail']}" if i["detail"] else "")
             for i in report["items"] if i["blocking"]]
    raise HTTPException(status_code=409, detail={
        "message": (f"'{workflow.name}' cannot run yet: {len(unmet)} prerequisite(s) are not met. "
                    + "; ".join(unmet[:5])),
        "prerequisites": report,
    })


async def mistral_execute(workflow_name: str, inputs: dict, deployment: str,
                          execution_id: str | None = None, resume: dict | None = None) -> dict:
    """Start a run on Mistral, routed to the worker polling ``deployment``.

    Raises RuntimeError on a non-2xx answer. Also used to run a workflow on a
    remote server's worker (routes/remote_servers.py), with that server's
    DEPLOYMENT_NAME. ``resume`` starts the run at a later step
    (workflow_engine/resume.py); ``variables`` is then null, which Mistral refuses
    for a module published before that existed, rather than run it from the first step.
    """
    body: dict = {
        "input": {"variables": None, "resume": resume} if resume else {"variables": inputs},
        # The documented routing field (it replaced task_queue). Without it
        # Mistral picks the only active deployment and refuses when several
        # are active, which is the case with one deployment per workspace.
        "deployment_name": deployment,
    }
    if execution_id:
        body["execution_id"] = execution_id

    logger.info("Executing '%s' on Mistral server — worker_deployment='%s'", workflow_name, deployment)
    dispatched_at = time.time_ns()
    resp = await http_pool.mistral_async().post(
        f"/v1/workflows/{workflow_name}/execute",
        headers={**_mistral_headers(), "Content-Type": "application/json"},
        json=body,
        timeout=30.0,
    )
    logger.info("Mistral execute response: status=%d body=%.300s", resp.status_code, resp.text)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Mistral API returned {resp.status_code}: {resp.text}")
    data = resp.json()
    _trace_dispatch(workflow_name, inputs, deployment, data, dispatched_at)
    return data


def _trace_dispatch(workflow_name: str, inputs: dict, deployment: str, data: dict,
                    started_ns: int) -> None:
    """Open the root of a Mistral-hosted run's trace.

    The run itself happens on the worker, whose step spans attach to this root
    by the ids both sides derive from the execution id — so the dispatch and
    every step it leads to read as one trace on Mistral.
    """
    from app.observability import GEN_AI_WORKFLOW_NAME, tracing

    exec_id = data.get("execution_id") or data.get("id")
    if not exec_id:
        return
    tracing.annotate({"app.execution.id": exec_id, GEN_AI_WORKFLOW_NAME: workflow_name})
    with tracing.span(
        f"workflow {workflow_name}", kind="workflow", root=True, link_current=True,
        forced_ids=tracing.workflow_root_ids(exec_id), start_time=started_ns,
        attrs={
            GEN_AI_WORKFLOW_NAME: workflow_name,
            "app.workflow.name": workflow_name,
            "app.execution.id": exec_id,
            "app.execution.source": "mistral",
            "app.execution.status": str(data.get("status") or "RUNNING"),
            "app.worker.deployment": deployment,
            "app.workflow.input": inputs,
        },
    ):
        pass


@router.post("/workflows/{workflow_name}/execute", response_model=WorkflowExecutionResponse)
async def execute_workflow_endpoint(workflow_name: str, request: ExecuteWorkflowRequest):
    """
    Execute a workflow.

    Strategy:
      1. If is_deployed → call Mistral server (POST /v1/workflows/{name}/execute)
         with deployment_name, so the run goes to this workspace's worker.
      2. On server failure or if not deployed → fall back to local DAG engine.
    """
    workflow = get_workflow(workflow_name)
    # Note: workflow may be None for Mistral-only (remotely registered) workflows.
    # We still attempt Mistral server execution before raising 404.

    # A required input missing from the payload fails the run on whichever step
    # first reads it — inside the worker, after three retries, with an error
    # about "earlier steps". Say what is wrong before starting anything.
    if workflow:
        _check_required_inputs(workflow, request.input or {})
        await _require_prerequisites(workflow)

    # A live version blocked by a breaking change in a system it uses starts no
    # runs, here or on Mistral (design §13.2). A person's draft run is allowed.
    use_draft = str(request.version or "").lower() == "draft"
    if not use_draft:
        from app.verification import promotion

        pinned = await asyncio.to_thread(promotion.pinned, workflow_name)
        if pinned is not None and pinned["blocked"]:
            raise HTTPException(status_code=409, detail=pinned["blocked"])

    # ── Always try Mistral server first via direct HTTP ──────────────────
    # httpx directly, so the request carries deployment_name exactly as the
    # API documents it (see mistral_execute).
    try:
        data = await mistral_execute(workflow_name, request.input or {}, worker_deployment(),
                                     request.execution_id)
        exec_id = data.get("execution_id", data.get("id", ""))
        from app.services.workflow_engine.executions import normalise_status
        from app.services.workflow_engine.models import WorkflowStatus

        status_raw = normalise_status(data.get("status") or "RUNNING")
        try:
            status = WorkflowStatus(status_raw)
        except ValueError:
            status = WorkflowStatus.RUNNING

        logger.info(
            "Workflow '%s' executing on Mistral server (exec_id=%s, worker=%s)",
            workflow_name, exec_id[:20], worker_deployment(),
        )
        return WorkflowExecutionResponse(
            execution_id=exec_id,
            workflow_name=workflow_name,
            status=status,
            start_time=data.get("start_time"),
            end_time=data.get("end_time"),
            result=data.get("output"),
            root_execution_id=data.get("root_execution_id", exec_id),
            source="mistral",
        )
    except Exception as e:
        logger.info(
            "Mistral server execution failed or unreachable for '%s' (%s) — using local DAG engine.",
            workflow_name, e,
        )

    # ── Local DAG engine fallback ─────────────────────────────────────────
    if not workflow:
        raise HTTPException(
            status_code=404,
            detail=f"Workflow '{workflow_name}' not found locally and Mistral server execution failed.",
        )

    try:
        import uuid as _uuid
        exec_id = request.execution_id or str(_uuid.uuid4())

        from app.services.workflow_engine.models import WorkflowRun, WorkflowStatus as WfSt
        from datetime import datetime, timezone

        stub_run = WorkflowRun(
            execution_id=exec_id,
            workflow_name=workflow_name,
            status=WfSt.RUNNING,
            start_time=datetime.now(timezone.utc),
            variables={**(workflow.variables or {}), **(request.input or {})},
        )
        from app.services.workflow_engine.engine import _execution_store
        _execution_store[exec_id] = stub_run

        async def _run_in_background():
            try:
                await execute_workflow(
                    workflow_name=workflow_name,
                    input_vars=request.input or {},
                    execution_id=exec_id,
                    use_draft=use_draft,
                )
            except Exception as bg_err:
                logger.error("Background workflow execution failed: %s", bg_err)
                run = _execution_store.get(exec_id)
                if run:
                    run.status = WfSt.FAILED
                    run.result = {"error": str(bg_err)}
                    run.end_time = datetime.now(timezone.utc)

        from app.core.runtime import spawn

        # Held until done (a bare create_task can be garbage-collected mid-run).
        spawn(_run_in_background(), name=f"workflow:{workflow_name}:{exec_id}")

        return WorkflowExecutionResponse(
            execution_id=exec_id,
            workflow_name=workflow_name,
            status=WfSt.RUNNING,
            start_time=stub_run.start_time,
            root_execution_id=exec_id,
            source="local",
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Executions for one workflow ───────────────────────────────────────────────
#
# Everything else about executions — detail, history, traces, streaming and the
# control operations — lives in ``routes/executions.py``, which mirrors the
# Mistral Workflow Executions API. Only the per-workflow listing stays here
# because it hangs off the workflow resource.

@router.get("/workflows/{workflow_name}/executions")
async def get_workflow_executions(
    workflow_name: str,
    status: str | None = None,
    search: str | None = None,
    page_size: int = 50,
    next_page_token: str | None = None,
):
    """List this workflow's executions (Mistral runs merged with local runs)."""
    from app.services.workflow_engine import executions as exec_service

    return await exec_service.list_runs(
        workflow_identifier=workflow_name,
        status=status,
        search=search,
        page_size=page_size,
        next_page_token=next_page_token,
    )


# ── Register (manual trigger) ─────────────────────────────────────────────────
#
# How a code workflow actually reaches Mistral
# --------------------------------------------
# It is registered by the *worker*, not over REST. When a ``workflow_<name>.py``
# file lands in MISTRAL_WORKFLOWS_DIR, the supervisor restarts the inner worker,
# which imports the module and registers the workflow class with the Mistral
# scheduler on connect.
#
# ``POST /v1/workflows`` does exist, but it is the worker SDK's own
# self-registration contract: it requires ``definitions``, ``deployment_name``
# and ``worker_name`` — the worker process's identity, which this service cannot
# invent. Calling it by hand returns 422, which is what previously made publish
# fail for a brand-new workflow even though the worker went on to register it
# seconds later.
#
# The rest of the surface is narrow: there is no DELETE, PATCH returns 405, and
# ``PUT /v1/workflows/{id}`` accepts metadata only (display_name, description,
# available_in_chat_assistant).
#
# So: write the file, then wait for the worker to do the registration.

# How long to wait for the worker to restart and register a new workflow.
# A cold restart is ~10-15s (watchfiles debounce + SDK import + Temporal connect).
REGISTRATION_POLL_SECONDS = 1.5


def _find_remote_workflow(workflow_name: str) -> dict | None:
    """Look a workflow up on Mistral by name. Returns the record or None.

    Asks for it by name and falls back to the full, all-pages listing. Reading
    only the first page of ``/v1/workflows`` (50 workflows, oldest first) missed
    newly registered workflows, so publishing kept waiting for the worker even
    though the workflow was registered and ran.
    """
    return remote_workflows.find_remote_workflow(workflow_name)


def _sync_remote_metadata(remote_id: str, workflow: WorkflowDefinition) -> None:
    """Set the registered workflow's display name and description. Best effort — never fatal.

    The compiled module carries only the name (SDK v4 dropped display name and
    description from ``@workflow.define``), so this PUT is what labels it.
    """
    remote_workflows.sync_metadata(remote_id, workflow.name, workflow.description,
                                   available_in_chat=workflow.available_in_chat)


async def _await_worker_registration(workflow_name: str, timeout_s: float) -> dict | None:
    """Poll until the worker has registered the workflow, or the wait runs out."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        await asyncio.sleep(REGISTRATION_POLL_SECONDS)
        remote = await asyncio.to_thread(_find_remote_workflow, workflow_name)
        if remote:
            return remote
    return None


@router.post("/workflows/{workflow_name}/register")
async def register_workflow_on_mistral(workflow_name: str, wait_seconds: float | None = None):
    """Compile the workflow and get it onto Mistral.

    Writes ``workflow_<name>.py`` for the worker to pick up, then waits for the
    worker to register it. ``server_action`` reports what happened:

    - ``updated`` — already registered; metadata refreshed
    - ``registered`` — the worker registered it within the wait window
    - ``pending_worker`` — file written, registration still in flight (not an error)
    - ``error`` — compilation or an unexpected failure
    """
    workflow = get_workflow(workflow_name)
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Workflow '{workflow_name}' not found")

    # Record the version of every agent the workflow uses (agent_versions):
    # it travels in the compiled module, so a run can be held to it.
    from app.services.workflow_engine import agent_versions

    await asyncio.to_thread(agent_versions.pin, workflow)

    # ── Step 1: write compiled file for local worker hot-reload ──────────
    # A module that fails to compile is never written: the worker would fail
    # to import it and the previously published version would stop loading.
    try:
        code = compile_workflow_to_python(workflow)
    except WorkflowCompileError as e:
        raise HTTPException(status_code=422, detail=str(e))
    workflows_dir = os.path.abspath(
        os.path.join(os.getcwd(), settings.MISTRAL_WORKFLOWS_DIR)
    )
    os.makedirs(workflows_dir, exist_ok=True)
    file_path = os.path.join(workflows_dir, f"workflow_{workflow_name}.py")

    previous_code: str | None = None
    if os.path.exists(file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                previous_code = f.read()
        except OSError:
            pass

    with open(file_path, "w", encoding="utf-8") as f:
        f.write(code)
    logger.info("Wrote compiled workflow to %s", file_path)
    from app.services.workflow_engine import resume

    await asyncio.to_thread(resume.record_published, workflow)

    # An unchanged module does not retrigger the file watcher, so the worker
    # will not restart and there is no registration to wait for.
    code_changed = previous_code != code

    # ── Step 2: let the worker register it ───────────────────────────────
    server_result: dict = {}
    try:
        remote = await asyncio.to_thread(_find_remote_workflow, workflow_name)

        if remote:
            await asyncio.to_thread(_sync_remote_metadata, remote["id"], workflow)
            server_result = {"server_action": "updated", "remote_id": remote["id"]}
        elif not settings.MISTRAL_WORKER_ENABLED:
            server_result = {
                "server_action": "pending_worker",
                "detail": (
                    "Compiled and written to disk. MISTRAL_WORKER_ENABLED is false, so no "
                    "worker is running to register it — executions will fall back to the "
                    "local DAG engine."
                ),
            }
        else:
            wait = settings.WORKFLOW_REGISTRATION_WAIT if wait_seconds is None else wait_seconds
            logger.info(
                "Waiting up to %.0fs for the worker to register '%s'%s",
                wait, workflow_name, "" if code_changed else " (module unchanged)",
            )
            remote = await _await_worker_registration(workflow_name, wait)

            if remote:
                await asyncio.to_thread(_sync_remote_metadata, remote["id"], workflow)
                server_result = {"server_action": "registered", "remote_id": remote["id"]}
            else:
                server_result = {
                    "server_action": "pending_worker",
                    "detail": (
                        f"Compiled and written to disk, but the worker had not registered it "
                        f"within {wait:.0f}s. It normally appears a few seconds after the "
                        f"worker reloads."
                    ),
                }

        if remote:
            workflow.is_deployed = True
            workflow.id = remote["id"]
            logger.info(
                "Workflow '%s' %s on Mistral (id=%s, deployment='%s')",
                workflow_name, server_result["server_action"], remote["id"], worker_deployment(),
            )

        # The compiled module on disk is what the worker runs, so the definition
        # counts as published once it is written — whether or not the remote
        # registration has caught up yet.
        workflow.published_hash = workflow.semantic_hash()
        save_workflow(workflow)

    except Exception as e:
        logger.error("Registration failed for '%s': %s", workflow_name, e, exc_info=True)
        server_result = {"server_action": "error", "detail": str(e)}

    return {
        "message": "Workflow compiled and registered.",
        "workflow_name": workflow_name,
        "file_path": file_path,
        "worker_deployment": worker_deployment(),
        **server_result,
    }


# ── Export (legacy — kept for backward compat) ───────────────────────────────

@router.post("/workflows/{workflow_name}/export")
async def export_to_mistral(workflow_name: str):
    """Compile to Mistral Workflows SDK Python code and write to disk (worker auto-reloads)."""
    result = await register_workflow_on_mistral(workflow_name)
    workflow = get_workflow(workflow_name)
    code = compile_workflow_to_python(workflow) if workflow else ""
    return {**result, "code": code}