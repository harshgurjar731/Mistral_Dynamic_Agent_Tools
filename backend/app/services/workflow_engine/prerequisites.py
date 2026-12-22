"""
Run prerequisites — what must be true before a workflow can run successfully.

Checked after a workflow is created and before every run. A run is refused
while any *blocking* item is unmet (``POST /workflows/{name}/execute`` answers
409 with this report), so a workflow never starts only to fail on a step whose
activity was never built, whose agent was deleted, or whose connector was
never connected.

Each item says what is wrong, how to fix it (``instructions``), and where to
do it (``action``):

    {"type": "link",    "to": "/connectors/abc", "label": "Connect"}
    {"type": "rebuild", "step_id": "gst",       "label": "Build it now"}
    {"type": "approve", "tool_id": 12,          "label": "Approve version 3"}

Statuses: ``met`` · ``unmet`` (blocks the run) · ``warning`` (the run can start,
but may not do what is expected) · ``info``.
"""

from __future__ import annotations

import asyncio

from app.services import mistral_async
import logging
from typing import Any, Optional

from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

logger = logging.getLogger(__name__)


def _item(key: str, category: str, title: str, status: str, *, detail: str = "",
          step_id: Optional[str] = None, instructions: Optional[list[str]] = None,
          action: Optional[dict] = None) -> dict:
    return {"id": key, "category": category, "title": title, "status": status,
            "blocking": status == "unmet", "detail": detail, "step_id": step_id,
            "instructions": instructions or [], "action": action}


def _link(to: str, label: str) -> dict:
    return {"type": "link", "to": to, "label": label}


async def check_prerequisites(definition: WorkflowDefinition, client: Any) -> dict:
    """The prerequisite report for ``definition``. Never raises."""
    name = definition.name
    builder = _link(f"/workflows/{name}/edit", "Open in the builder")
    items: list[dict] = []

    items.extend(_validation_items(definition, builder))

    # An api or action step calls a gateway operation, not the Tool Service.
    tool_steps = [s for s in definition.steps if s.type == StepType.TOOL and not (s.config or {}).get("operation")]
    agent_steps = [s for s in definition.steps if s.type == StepType.AGENT]
    connector_steps = [s for s in definition.steps if s.type == StepType.CONNECTOR]

    # Saved database queries run in the backend (through the gateway): only the
    # other activity steps need the Tool Service to be answering.
    from app.db_connections import queries as database_queries

    service_steps = [s for s in tool_steps
                     if not database_queries.is_query_tool(str((s.config or {}).get("tool_name") or ""))]
    tool_service_up = True
    if service_steps:
        from app.services.tool_resolver import tool_resolver

        tool_service_up = await tool_resolver.health_check()
        items.append(_item(
            "service.tools", "service", "Tool service is running",
            "met" if tool_service_up else "unmet",
            detail="" if tool_service_up else
            f"The tool service at {tool_resolver.base_url} is not answering; every activity step "
            f"runs there.",
            instructions=[] if tool_service_up else [
                "Start the tool service (for example `docker compose up -d tool-service`).",
                "Check that the backend's TOOL_SERVICE_URL points at it.",
                "Then check the prerequisites again.",
            ],
            action=None if tool_service_up else _link("/health", "Open system health"),
        ))

    checks = [*(_activity_items(s) for s in tool_steps if tool_service_up or s not in service_steps),
              *(_agent_items(s, client, builder) for s in agent_steps),
              *(_connector_items(s, builder) for s in connector_steps)]
    for result in await asyncio.gather(*checks, return_exceptions=True):
        if isinstance(result, Exception):
            logger.warning("Prerequisite check raised: %s", result)
            items.append(_item("check.error", "service", "A prerequisite could not be checked",
                               "warning", detail=f"{type(result).__name__}: {result}"))
        else:
            items.extend(result)

    items.extend(_input_items(definition))
    if not definition.is_deployed:
        items.append(_item(
            "deploy.registered", "deployment", "Registered on the Mistral server", "warning",
            detail="Not registered: runs use the local engine instead of the Mistral worker.",
            instructions=["Register (publish) the workflow from its page once every "
                          "prerequisite above is met."],
            action=_link(f"/workflows/{name}", "Open the workflow"),
        ))

    blocking = [i for i in items if i["blocking"]]
    return {
        "workflow_name": name,
        "ready": not blocking,
        "blocking_count": len(blocking),
        "warning_count": sum(1 for i in items if i["status"] == "warning"),
        "items": items,
    }


# ── Definition ──────────────────────────────────────────────────────────────


def _validation_items(definition: WorkflowDefinition, builder: dict) -> list[dict]:
    from app.services.workflow_engine.validation import validate_workflow

    result = validate_workflow(definition)
    errors = [i for i in result.issues if i.severity == "error"]
    if not errors:
        return [_item("definition.valid", "definition", "Workflow definition is valid", "met")]
    return [
        _item(f"definition.{i.code}.{i.step_id or n}", "definition", i.message, "unmet",
              step_id=i.step_id,
              instructions=[f"Open the workflow in the builder"
                            f"{f' and select step {i.step_id!r}' if i.step_id else ''}, "
                            f"fix it, and save."],
              action=builder)
        for n, i in enumerate(errors)
    ]


def _input_items(definition: WorkflowDefinition) -> list[dict]:
    fields = [f for f in (definition.input_schema or []) if isinstance(f, dict) and f.get("name")]
    required = [f["name"] for f in fields if f.get("required", True) is not False]
    items = []
    if required:
        items.append(_item("inputs.required", "inputs", "Inputs to provide when running", "info",
                           detail=", ".join(required),
                           instructions=["You will be asked for these when you start the run; "
                                         "a run without them is refused."]))

    from app.workflow_inputs import documents as input_documents, schema as input_schema

    for f in input_schema.file_fields(definition):
        name = f["name"]
        library = input_documents.library_for(definition.name, name)
        readers = input_schema.consumer_agent_ids(definition, name)
        detail = (f"Accepts {input_schema.describe_accept(f)}, up to "
                  f"{input_schema.max_size_mb(f)} MB. ")
        if library:
            detail += (f"Uploads go to library {library['library_id']}, attached to "
                       f"{len(library['agent_ids'])} agent(s).")
        else:
            detail += "Its library is created with the first upload."
        items.append(_item(
            f"inputs.document.{name}", "inputs", f"Document input '{name}'", "info",
            detail=detail,
            instructions=[f"Read by {len(readers)} agent step(s), which can search every "
                          "document uploaded for it.",
                          "Uploaded documents are kept until the workflow, the agent or "
                          "the library is deleted."]))
    return items


# ── Activity steps ─────────────────────────────────────────────────────────


async def _activity_items(step: WorkflowStep) -> list[dict]:
    from app.services.tool_resolver import tool_resolver

    config = step.config or {}
    name = str(config.get("tool_name") or "").strip()
    title = f"Activity for step '{step.id}' is built"
    key = f"activity.{step.id}"
    requirement = config.get("code_requirement") if isinstance(config.get("code_requirement"), dict) else None
    rebuild = {"type": "rebuild", "step_id": step.id, "label": "Build it now"}

    if not name:
        return [_item(key, "activity", title, "unmet", step_id=step.id,
                      detail="No activity is bound to this step.",
                      instructions=["Build one from the step description with 'Build it now', or",
                                    "bind an existing activity to the step in the builder."],
                      action=rebuild)]

    from app.db_connections import queries as database_queries

    if database_queries.is_query_tool(name):
        return await _query_items(step, name)

    versions = await tool_resolver.get_tool_versions(name)
    pinned = config.get("tool_version")
    approved = [v for v in versions if v.get("status") == "approved"]
    usable = [v for v in approved
              if (v.get("version_no") == pinned if pinned is not None else v.get("is_active"))]
    items: list[dict] = []

    if usable:
        version = usable[0]
        items.append(_item(key, "activity", title, "met", step_id=step.id,
                           detail=f"'{name}' version {version.get('version_no')} is approved.",
                           action=_link(f"/workflows/activities/{version.get('id')}",
                                        "View activity")))
    else:
        pending = [v for v in versions if v.get("status") == "pending_approval"]
        if pending:
            v = pending[0]
            items.append(_item(
                key, "activity", title, "unmet", step_id=step.id,
                detail=f"'{name}' version {v.get('version_no')} was built but is waiting for "
                       f"approval{' (it declares side effects, so a person must review it)' if v.get('review_required') else ''}.",
                instructions=["Review its code and test results on the activity page.",
                              "Approve it there, or use 'Approve' here if you have reviewed it."],
                action={"type": "approve", "tool_id": v.get("id"),
                        "label": f"Approve version {v.get('version_no')}",
                        "to": f"/workflows/activities/{v.get('id')}"}))
        elif pinned is not None and approved:
            items.append(_item(
                key, "activity", title, "unmet", step_id=step.id,
                detail=f"The step is pinned to version {pinned} of '{name}', which is not approved.",
                instructions=["Rebuild it from the step's stored specification with "
                              "'Build it now', or re-pin the step in the builder."],
                action=rebuild))
        else:
            items.append(_item(
                key, "activity", title, "unmet", step_id=step.id,
                detail=f"Activity '{name}' does not exist on the tool service"
                       + (" — it was deferred or could not be built during planning."
                          if requirement else "."),
                instructions=(["Build it from the specification planning checked, with "
                               "'Build it now'."] if requirement else
                              ["Build it from the step description with 'Build it now', or",
                               "write the code by hand on the Activities page under the "
                               f"name '{name}', then check again."]),
                action=rebuild))

    secrets = [s for s in (requirement or {}).get("secrets") or [] if s]
    if secrets:
        items.extend(await _secret_items(step, name, secrets))
    return items


async def _query_items(step: WorkflowStep, name: str) -> list[dict]:
    """A ``dbq_`` step always runs as a saved database query on the backend
    (tool_registry), never as Tool Service code. So check the query and the
    credential of its connection, not an activity build or the credentials an
    activity spec names: code built under this name is never run."""
    import os

    from app.db_connections import queries as database_queries, store
    from app.vault import store as vault

    databases = _link("/databases", "Open Databases")
    key = f"activity.{step.id}"
    query = await asyncio.to_thread(database_queries.get, name)
    if not query:
        return [_item(
            key, "activity", f"Database query for step '{step.id}' is saved", "unmet",
            step_id=step.id,
            detail=f"No saved database query '{name}'. A step whose activity name starts with "
                   f"'dbq_' runs as a saved query; code built under that name is never run.",
            instructions=["Build the workflow again with its database connected, so planning "
                          "saves the query, or",
                          "bind the step to a query that exists (Databases page) in the builder."],
            action=databases)]
    connection = query.get("connection_name") or ""
    items = [_item(key, "activity", f"Database query for step '{step.id}' is saved", "met",
                   step_id=step.id, detail=f"'{name}' runs on database connection '{connection}'.",
                   action=databases)]

    conn = await asyncio.to_thread(store.find, connection)
    secret = (conn or {}).get("secret_name") or store.secret_name_for(store.normalise_name(connection))
    title = f"Database connection '{connection}' can be reached"
    if conn is None:
        items.append(_item(f"database.{step.id}", "activity", title, "unmet", step_id=step.id,
                           detail=f"The query runs on '{connection}', which is not a saved "
                                  f"database connection.",
                           instructions=[f"Add a connection named '{connection}' on the "
                                         f"Databases page, then check again."],
                           action=databases))
        return items
    info = (await asyncio.to_thread(vault.status, [secret], f"database_query:{name}")).get(secret) or {}
    if info.get("usable") or os.environ.get(secret):
        items.append(_item(f"database.{step.id}", "secret", title, "met", step_id=step.id,
                           detail=f"Its connection string {secret} is set."))
    else:
        items.append(_item(
            f"database.{step.id}", "secret", title, "unmet", step_id=step.id,
            detail=f"{secret}, the connection string for '{connection}', is not in the vault "
                   f"or the backend's environment.",
            instructions=[f"Add an entry named exactly {secret} in Settings → Vault, with the "
                          f"database's connection string, or set {secret} in the backend's "
                          f".env and restart it.",
                          "Then check the prerequisites again."],
            action={"type": "vault", "name": secret, "id": info.get("id"),
                    "label": "Open in the vault" if info.get("exists") else "Add to the vault",
                    "to": "/settings?category=vault"
                          + (f"&secret={info['id']}" if info.get("id") else f"&create={secret}")}))
    return items


async def _secret_items(step: WorkflowStep, name: str, secrets: list[str]) -> list[dict]:
    """Can every credential the activity names reach it — from the vault, or (when
    allowed) the Tool Service's environment?"""
    from app.config import settings
    from app.services.tool_resolver import tool_resolver
    from app.vault import store as vault

    vault_status = await asyncio.to_thread(vault.status, secrets, name)
    env_fallback = bool(settings.VAULT_ENV_FALLBACK)
    pending = [s for s in secrets if not (vault_status.get(s) or {}).get("usable")]
    env_status = await tool_resolver.secrets_status(pending) if pending and env_fallback else {}
    missing_status = "unmet" if settings.PREREQ_BLOCK_RUN_ON_MISSING else "warning"

    items = []
    for secret in secrets:
        key = f"secret.{step.id}.{secret}"
        title = f"Credential {secret} is available to '{name}'"
        info = vault_status.get(secret) or {}
        if info.get("usable"):
            items.append(_item(key, "secret", title, "met", step_id=step.id,
                               detail=f"From the vault: {info.get('label') or secret}."))
            continue
        env = (env_status or {}).get(secret) or {}
        if env_fallback and env.get("allowed") and env.get("set"):
            items.append(_item(key, "secret", title, "met", step_id=step.id,
                               detail="From the Tool Service's environment."))
            continue
        reason = info.get("reason") or "missing"
        detail = {
            "expired": f"The vault entry {secret} has expired.",
            "disabled": f"The vault entry {secret} is switched off.",
            "denied": f"The vault entry {secret} does not allow '{name}' to use it.",
            "vault_off": "The vault is switched off, and the Tool Service's environment does "
                         "not supply it either.",
        }.get(reason, f"{secret} is not in the vault"
                      + (" or the Tool Service's environment." if env_fallback else "."))
        if env_status is None and env_fallback:
            detail += " (The Tool Service's environment could not be checked.)"
        fix = {
            "expired": [f"Open {secret} on Settings → Vault and enter a new value or a later "
                        f"expiry date."],
            "disabled": [f"Switch {secret} back on in Settings → Vault."],
            "denied": [f"Add '{name}' to the allowed tools of {secret} in Settings → Vault, or "
                       f"clear its allowed tools so any tool may use it."],
        }.get(reason, [f"Add an entry named exactly {secret} in Settings → Vault, with the "
                       f"value the activity needs.",
                       "Then check the prerequisites again — nothing else needs restarting."]
              + ([f"Or set it on the Tool Service instead: add {secret} to SECRETS_ALLOWLIST in "
                  f"its .env, set {secret}=<value> there, and restart it."]
                 if env_fallback else []))
        items.append(_item(
            key, "secret", title, missing_status, step_id=step.id, detail=detail,
            instructions=fix,
            action={"type": "vault", "name": secret, "id": info.get("id"),
                    "label": "Open in the vault" if info.get("exists") else "Add to the vault",
                    "to": "/settings?category=vault"
                          + (f"&secret={info['id']}" if info.get("id") else f"&create={secret}")}))
    return items


# ── Agent steps ─────────────────────────────────────────────────────────────


async def _agent_items(step: WorkflowStep, client: Any, builder: dict) -> list[dict]:
    config = step.config or {}
    agent_id = str(config.get("agent_id") or "").strip()
    key, title = f"agent.{step.id}", f"Agent for step '{step.id}' exists"
    if not agent_id:
        if config.get("model"):
            return [_item(key, "agent", f"Step '{step.id}' uses an inline model", "met",
                          step_id=step.id, detail=str(config.get("model")))]
        return [_item(key, "agent", title, "unmet", step_id=step.id,
                      detail="No agent is bound to this step.",
                      instructions=["Create an agent for this step on the Agents page, or pick "
                                    "an existing one,", "then bind it to the step in the builder."],
                      action=builder)]
    try:
        agent = await mistral_async.call(client.beta.agents.get, agent_id=agent_id)
    except Exception as e:  # noqa: BLE001
        missing = "404" in str(e) or "not found" in str(e).lower()
        return [_item(key, "agent", title, "unmet", step_id=step.id,
                      detail=(f"Agent {agent_id} no longer exists." if missing
                              else f"Could not reach the agent: {e}"),
                      instructions=["Create a replacement on the Agents page (or pick another),",
                                    "then bind it to this step in the builder."],
                      action=builder if missing else _link(f"/agents/{agent_id}", "Open agent"))]

    agent_name = getattr(agent, "name", agent_id)
    items = [_item(key, "agent", title, "met", step_id=step.id, detail=str(agent_name),
                   action=_link(f"/agents/{agent_id}", "View agent"))]
    items.extend(await _agent_attachment_items(step, agent_id, str(agent_name)))
    return items


async def _agent_attachment_items(step: WorkflowStep, agent_id: str, agent_name: str) -> list[dict]:
    """Connectors the agent cannot use yet, and libraries it searches that are empty."""
    from app.services import connector_service, library_service
    from app.services.agent_service import current_attachments

    attached = await asyncio.to_thread(current_attachments, agent_id)
    items: list[dict] = []
    for ref in attached.get("connectors") or []:
        cid = ref.get("connector_id")
        try:
            connector = await connector_service.get_connector(cid)
        except Exception:  # noqa: BLE001
            connector = None
        if connector and connector.get("is_authenticated"):
            continue
        label = (connector or {}).get("title") or cid
        items.append(_item(
            f"agent.{step.id}.connector.{cid}", "connector",
            f"Connector '{label}' used by {agent_name} is connected", "warning", step_id=step.id,
            detail=("It is not authenticated, so the agent's calls to it will fail."
                    if connector else "It no longer exists."),
            instructions=["Open the connector and connect it (sign in or add credentials).",
                          "The run can start without it, but this agent cannot use it."],
            action=_link(f"/connectors/{cid}", "Connect")))

    library_ids = attached.get("document_library_ids") or []
    if library_ids:
        try:
            libraries = {lib["id"]: lib for lib in await library_service.list_libraries()}
        except Exception:  # noqa: BLE001
            libraries = {}
        for lid in library_ids:
            lib = libraries.get(lid)
            if lib and lib.get("document_count"):
                continue
            items.append(_item(
                f"agent.{step.id}.library.{lid}", "library",
                f"Library '{(lib or {}).get('name') or lid}' searched by {agent_name} has documents",
                "warning", step_id=step.id,
                detail=("It is empty, so the agent will find nothing in it." if lib
                        else "It no longer exists."),
                instructions=["Open the library and upload the documents this agent should use.",
                              "The run can start without them, but answers will not be grounded."],
                action=_link(f"/libraries/{lid}", "Upload documents")))
    return items


# ── Connector steps ─────────────────────────────────────────────────────────


async def _connector_items(step: WorkflowStep, builder: dict) -> list[dict]:
    from app.services import connector_service

    config = step.config or {}
    cid = str(config.get("connector_id") or config.get("connector_name") or "").strip()
    key, title = f"connector.{step.id}", f"Connector for step '{step.id}' is connected"
    if not cid or not config.get("tool_name"):
        return [_item(key, "connector", title, "unmet", step_id=step.id,
                      detail="The step has no connector or connector tool chosen.",
                      instructions=["Choose the connector and its tool for this step in the builder."],
                      action=builder)]
    try:
        connector = await connector_service.get_connector(cid)
    except Exception as e:  # noqa: BLE001
        return [_item(key, "connector", title, "unmet", step_id=step.id,
                      detail=f"Connector {cid} could not be found: {e}",
                      instructions=["Pick an existing connector for this step in the builder, or "
                                    "add the connector on the Connectors page."],
                      action=builder)]
    label = connector.get("title") or cid
    items = []
    if not connector.get("active"):
        # A warning, not a block: the connector record reports a missing
        # "active" flag as false, so this cannot be trusted to stop a run.
        items.append(_item(f"{key}.active", "connector", f"Connector '{label}' is active",
                           "warning", step_id=step.id,
                           detail="It is reported as turned off; calls to it may be refused.",
                           instructions=["Open the connector and activate it if it is off."],
                           action=_link(f"/connectors/{cid}", "Open connector")))
    if not connector.get("is_authenticated") and connector.get("auth_type") not in (None, "", "none"):
        return [*items, _item(
            key, "connector", title, "unmet", step_id=step.id,
            detail=f"Connector '{label}' is not connected"
                   + (f" (credentials '{config['credentials_name']}')"
                      if config.get("credentials_name") else "") + ".",
            instructions=["Open the connector and click Connect to sign in, or add "
                          "credentials at the scope this workflow runs under.",
                          "Come back and check again."],
            action=_link(f"/connectors/{cid}", "Connect"))]
    return [*items, _item(key, "connector", title, "met", step_id=step.id, detail=str(label),
                          action=_link(f"/connectors/{cid}", "View connector"))]
