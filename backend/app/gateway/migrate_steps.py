"""
Moving a saved workflow's steps onto gateway operations (design §19, phase 4
follow-up).

* **Connector steps** (``type: connector`` — a Mistral connector's tool, called
  through the SDK and only observed by the gateway) become api or action steps
  calling the same tool as an operation of the connector's ``mcp`` connection:
  checked against the operation's schema, limited, audited, idempotent, and
  simulated in a dry run. The connection is made (and its tools discovered)
  when the connector has none yet.
* **Legacy HTTP activities** (generated v2 code that calls an API itself) are
  not rewritten — code cannot be turned into a mapping safely — but each is
  reported with the operations of the API connections whose host it calls, so
  a person can replace it with an api step or rebuild it as v3.

:func:`plan` says what would change; :func:`apply` saves the changed
definition as a new version (the old one stays in the version history).
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Callable, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_TEMPLATE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")
_PORT = re.compile(r"[^A-Za-z0-9_]")


def _connector_connection(connector_id: str, connector_name: str, credentials_name: Optional[str],
                          *, create: bool) -> Optional[str]:
    """The gateway ``mcp`` connection of a connector (made and discovered when
    ``create`` and there is none)."""
    from app import gateway
    from app.gateway import connections

    for conn in connections.list_connections():
        cfg = conn.config or {}
        if conn.adapter == "mcp" and (cfg.get("connector_id") == connector_id
                                      or (connector_name and cfg.get("connector_name") == connector_name)):
            return conn.name
    if not create:
        return None
    name = connections.normalise_name(f"connector {connector_name or connector_id}")
    config = {"connector_id": connector_id, "connector_name": connector_name or connector_id,
              **({"credentials_name": credentials_name} if credentials_name else {})}
    connections.save(name=name, adapter="mcp", config=config, access="read_write",
                     description=f"Mistral connector {connector_name or connector_id}")
    gateway.discover(name, actor="migration")
    return name


def _port(name: str) -> str:
    port = _PORT.sub("_", str(name)) or "arg"
    return port if not port[0].isdigit() else f"a_{port}"


def connector_step_config(step: dict, op) -> tuple[Optional[dict], str]:
    """The api/action config replacing a connector step, or (None, why not)."""
    from app.step_makers import api as api_steps

    arguments = dict((step.get("config") or {}).get("arguments") or {})
    props = (op.input_schema or {}).get("properties") or {}
    ports, request, schemas = {}, {}, {}
    for name, value in arguments.items():
        port = _port(name)
        if isinstance(value, str) and "{{" in value and not _TEMPLATE.match(value):
            return None, f"argument {name} mixes text and references ({value[:60]}); map it by hand"
        ports[port] = value
        request[name] = port
        schemas[port] = props.get(name) or {}
    kind = "action" if op.writes else "api"
    config = {"operation": op.ref, "op_version": op.version, "request": request, "arguments": ports,
              "input_schemas": schemas, "output_schema": op.output_schema or {}, "step_kind": kind,
              "migrated_from": {"type": "connector", **{k: v for k, v in (step.get("config") or {}).items()
                                                         if k in ("connector_id", "connector_name", "tool_name",
                                                                  "credentials_name")}}}
    if kind == "action":
        keyed = next((p for p in ports if (op.input_schema or {}).get("required") and
                      any(_port(r) == p for r in (op.input_schema or {}).get("required") or [])), None) \
            or next(iter(ports), None)
        if keyed is None:
            return None, f"{op.ref} changes something and the step passes no argument to tell one call from another"
        config["item_key"] = keyed
    problems = api_steps.check(config)
    if problems:
        return None, "; ".join(problems)[:300]
    return config, ""


def _legacy_http(tool_names: set[str]) -> dict[str, str]:
    """``{activity name: what it reaches}`` for legacy activities that call out
    (the Tool Service's view); {} when it cannot be asked."""
    try:
        import httpx

        from app.config import settings

        url = str(getattr(settings, "TOOL_SERVICE_URL", "") or "").rstrip("/")
        if not url:
            return {}
        resp = httpx.get(f"{url}/tools/legacy-activities", timeout=10)
        resp.raise_for_status()
        return {a["name"]: str(a.get("reaches") or "") for a in resp.json().get("activities") or []
                if a.get("name") in tool_names and a.get("reaches")}
    except Exception as e:  # noqa: BLE001 — the report says the activities were not checked
        logger.info("Legacy activities not listed: %s", e)
        return {}


def _candidates(reaches: str) -> list[str]:
    """Operations of API connections whose host ``reaches`` names."""
    from app.gateway import connections, operations

    out = []
    for conn in connections.list_connections():
        if conn.adapter not in ("http", "graphql", "soap", "mcp_remote"):
            continue
        host = (urlsplit(str((conn.config or {}).get("base_url") or "")).hostname or "").lower()
        if host and host in reaches.lower():
            out += [op.ref for op in operations.list_operations(conn.name)][:20]
    return out


def plan(definition: dict, *, create_connections: bool = False,
         legacy: Optional[Callable[[set], dict]] = None) -> dict:
    """What migrating ``definition`` would change: ``{"definition", "migrated",
    "skipped", "legacy_http"}`` (the definition with the connector steps replaced)."""
    from app.gateway import operations

    out = copy.deepcopy(definition)
    migrated, skipped = [], []
    for step in out.get("steps") or []:
        if step.get("type") != "connector":
            continue
        cfg = step.get("config") or {}
        connector_id = str(cfg.get("connector_id") or cfg.get("connector_name") or "")
        tool = str(cfg.get("tool_name") or "")
        try:
            conn = _connector_connection(connector_id, str(cfg.get("connector_name") or ""),
                                         cfg.get("credentials_name"), create=create_connections)
        except Exception as e:  # noqa: BLE001 — Mistral unreachable, discovery failed
            skipped.append({"step": step["id"], "reason": f"the connector's tools could not be read: {e}"[:300]})
            continue
        if conn is None:
            skipped.append({"step": step["id"], "reason": f"connector {connector_id} has no gateway connection yet "
                                                          "(migrate with create_connections)"})
            continue
        op = operations.resolve(f"{conn}.{tool}")
        if op is None:
            skipped.append({"step": step["id"], "reason": f"{conn} has no operation {tool}"})
            continue
        config, why = connector_step_config(step, op)
        if config is None:
            skipped.append({"step": step["id"], "reason": why})
            continue
        step["type"] = "tool"
        step["config"] = config
        migrated.append({"step": step["id"], "operation": op.ref, "kind": config["step_kind"]})
    tools = {str((s.get("config") or {}).get("tool_name") or "") for s in out.get("steps") or []
             if s.get("type") == "tool" and (s.get("config") or {}).get("tool_name")}
    reaching = (legacy or _legacy_http)(tools)
    legacy_http = [{"tool": t, "reaches": r[:300], "candidate_operations": _candidates(r)}
                   for t, r in sorted(reaching.items())]
    return {"definition": out, "migrated": migrated, "skipped": skipped, "legacy_http": legacy_http}


def apply(workflow: str, *, create_connections: bool = True) -> dict:
    """Migrate the saved workflow ``workflow`` and save it as a new version."""
    from app.services.workflow_engine import engine
    from app.services.workflow_engine.models import WorkflowDefinition
    from app.workflow_revisions import store

    current = engine.get_workflow(workflow)
    if current is None:
        raise LookupError(f"No workflow {workflow}.")
    before = current.model_dump(mode="json")
    result = plan(before, create_connections=create_connections)
    if result["migrated"]:
        store.record_version(workflow, current, source="migration", label="Before moving steps to the gateway")
        engine.save_workflow(WorkflowDefinition(**result["definition"]))
    result["saved"] = bool(result["migrated"])
    result.pop("definition")
    return result


__all__ = ["plan", "apply", "connector_step_config"]
