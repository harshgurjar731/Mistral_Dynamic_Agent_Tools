"""
The prerequisite decision: what does this build need from its user?

One completion on the ``prerequisite_analysis`` route. It sees what is being
built and the vault's catalogue (names and purposes, never values), and lists
only what the platform cannot supply or safely invent.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from app.build_prereqs.models import CATEGORIES, VAULT_CATEGORIES, PrereqItem
from app.core.decision import decide, parse_json

logger = logging.getLogger(__name__)

#: More than this is a sign the model is listing everything it can think of.
MAX_ITEMS = 16

_SYSTEM = """\
You decide, BEFORE anything is built, what an AI build needs from its user that \
the platform cannot supply or invent. A build that only discovers this after it \
is finished is wasted, so be accurate — but most builds need nothing.

List only what is genuinely required from the USER:
- credential: an API key, token, password, client secret, connection string or
  certificate for a third-party service the work must call for live data or to
  act. NOT for anything a language model does itself (writing, summarising,
  classifying, reasoning, translating) and NOT for pure computation.
- endpoint: the base URL of a service specific to this user — their CRM, their
  internal API, their tenant. Never for a public API with a well-known URL.
- configuration: a non-secret account setting such a service needs (account id,
  region, tenant id, sender address, project id).
{information_rule}{integration_rule}
Already provided by the platform — never list these: the Mistral API (models,
agents, document libraries, web search, code interpreter, image generation),
documents the user uploads, and the workflow's run-time input (it arrives when
the workflow runs). A step routed to a connector authenticates through that
connector; list no credential for it{connector_step_rule}.

Prefer a service that needs no credential when it serves the need equally well,
and say how in "alternative" — the user may choose to proceed without the
service, and "alternative" is what the build does then.

For credential, endpoint and configuration items, "name" is the environment-
variable-style name the code will read it by (UPPER_SNAKE_CASE, service first,
e.g. OPENWEATHER_API_KEY, ACME_CRM_BASE_URL). If an entry in the VAULT
CATALOGUE already holds it, use that entry's exact name and set "vault_match" to
it. Two steps that call the same service share one item.

Return ONLY a JSON object:
{{"items": [{{
   "key": "<the name; info_<snake_case> for information; integration_<snake_case> for an integration>",
   "category": "credential" | "endpoint" | "configuration"{information_category}{integration_category},
   "name": "<UPPER_SNAKE_CASE; omit for information>",
   "label": "<what it is, for a person: 'OpenWeather API key'>",
   "service": "<the service, e.g. 'OpenWeather'; empty for information>",
   "secret_kind": "api_key" | "token" | "password" | "username" | "url" | "connection_string" | "client_id" | "client_secret" | "certificate" | "config" | "other",
   "why": "<one sentence: what part of the work needs it>",
   "used_by": ["<capability id>"],
   "required": true | false,
   "format_hint": "<what a valid value looks like, if known>",
   "alternative": "<how the work could be done without it, or ''>",
   "vault_match": "<exact vault name, or null>",
   "default": "<for information: a sensible default the user can accept, or null>"{integration_fields}
}}],
 "reasoning": "<one or two sentences: why these, or why nothing is needed>"}}
At most {max_items} items. Use "items": [] when nothing is needed.
"""

_INFORMATION_RULE = """\
- information: a fact or business rule the work depends on that only the user
  knows and that cannot be safely assumed (a tax rate, an approval threshold, a
  policy limit, a fixed recipient). Not anything the request already states."""

#: Added when the request has a requirements list.
_UNCLEAR_RULE = """
- ALSO an "information" item for a REQUIREMENT that can honestly be read in two
  ways that give DIFFERENT RESULTS for a real case: whether a limit includes the
  limit itself when the wording does not say, which of two dates or amounts a
  rule uses, what happens when two rules both apply. "label" is the question in
  plain words; "why" gives a short example case and its two possible results;
  "default" is the most literal reading, in words; "requirement" is the id of the
  requirement; "used_by" the steps that carry it out. Clear wording ("over 43%",
  "at least 5") is NOT a question, and neither is style or anything that does not
  change a result. At most 5 such items."""


_INTEGRATION_RULE = """
- integration: an external APPLICATION the work reads from or acts on through
  the user's own account — a SaaS or business system (CRM, ticketing, chat,
  email, calendar, file storage, ERP, HR, code hosting, an internal system that
  has an MCP server). Such a system is integrated either through a connector
  (an MCP server registered with the platform — see CONNECTOR CATALOGUE) or by
  code that calls its API; the USER chooses which, so list every one. One item
  per system, shared by every step that uses it ("used_by"); say in
  "operations" what the steps do with it ("read open tickets, post a comment").
  Set "connector_match" to the id of a catalogue connector that serves it, or
  null. ALSO list, as separate credential/endpoint/configuration items, what
  CODE would need to call that system's API, each with "integration" set to the
  integration's key — they are asked only if the user picks code. Not public
  data feeds (weather, exchange rates, public registries) a plain HTTP call
  serves: those are at most a credential. Not databases.
- database: one of the user's OWN databases the work must read or write
  directly (an orders database, a claims system's SQL database, a data
  warehouse) — not documents, not files, not a SaaS application. "key" and
  "name" are the connection name, UPPER_SNAKE_CASE ending in _DB (CLAIMS_DB).
  Set "engine" if the request names it (postgresql, mysql, mariadb, mssql,
  sqlite; else ""), "tables" to the tables or entities the work touches as far
  as the request says, "access" to "read_only" unless the work must change
  data ("read_write"), and "connection_match" to the name of a DATABASE
  CATALOGUE connection that holds that data, or null. List no credential for a
  database — its connection carries them."""

_INTEGRATION_FIELDS = """,
   "integration": "<credential/endpoint/configuration only: the key of the integration item it serves, else null>",
   "operations": "<integration only>",
   "connector_match": "<integration only: a connector id from the catalogue, or null>",
   "engine": "<database only>",
   "tables": ["<database only>"],
   "access": "read_only" | "read_write",
   "connection_match": "<database only: a catalogue connection name, or null>\""""


_UNCLEAR_FIELD = """,
   "requirement": "<information only: the id of the requirement it clarifies, else null>\""""

#: 5.10, with HTTP_CONNECTORS_ENABLED: integrations may name an OpenAPI document.
_OPENAPI_RULE = """
- openapi_url (integration items): when the integration's system publishes an
  OpenAPI 3.x document at a URL you are sure of (its official developer site),
  set "openapi_url" to it: the user may then register an HTTP connector from it
  instead of having code written. Never guess a URL; use null when unsure."""

_OPENAPI_FIELD = """,
   "openapi_url": "<integration only: the official OpenAPI 3.x document URL, or null>\""""


def _http_connectors_on() -> bool:
    from app.config import settings

    return bool(getattr(settings, "HTTP_CONNECTORS_ENABLED", False))


def system_prompt(*, ask_information: bool, ask_integrations: bool = False,
                  ask_unclear: bool = False) -> str:
    openapi = ask_integrations and _http_connectors_on()
    unclear = ask_information and ask_unclear
    return _SYSTEM.format(
        information_rule=(_INFORMATION_RULE + (_UNCLEAR_RULE if unclear else "")) if ask_information else "",
        information_category=' | "information"' if ask_information else "",
        integration_rule=(_INTEGRATION_RULE + (_OPENAPI_RULE if openapi else "")
                          if ask_integrations else ""),
        integration_category=' | "integration" | "database"' if ask_integrations else "",
        integration_fields=(_UNCLEAR_FIELD if unclear else "") + (_INTEGRATION_FIELDS + (_OPENAPI_FIELD if openapi else "")
                            if ask_integrations else ""),
        connector_step_rule=(" (its integration is still listed, with connector_match set to that "
                             "connector)" if ask_integrations else ""),
        max_items=MAX_ITEMS,
    )


def _vault_block() -> str:
    try:
        from app.vault import store as vault

        if not vault.enabled():
            return "The vault is switched off: nothing is stored."
        catalogue = vault.catalogue()
    except Exception as e:  # noqa: BLE001 — the analysis works without it
        logger.debug("vault catalogue unavailable: %s", e)
        catalogue = []
    if not catalogue:
        return "(empty — the user has stored nothing yet)"
    return json.dumps(catalogue, indent=1)


def _connector_block(connectors: list[dict]) -> str:
    if not connectors:
        return "(none — no connector or MCP server is registered yet)"
    return json.dumps([{"id": c.get("id"), "name": c.get("name"),
                        "description": (c.get("description") or "")[:240],
                        "authenticated": bool(c.get("is_authenticated"))}
                       for c in connectors], indent=1)


def _database_block() -> str:
    from app.db_connections import store as databases

    catalogue = databases.catalogue()
    return json.dumps(catalogue, indent=1) if catalogue else "(none — no database is connected yet)"


def integration_blocks(connectors: list[dict]) -> str:
    """The catalogues an integration-aware analysis needs (never a URL or password)."""
    return (f"\n\nCONNECTOR CATALOGUE (connectors and registered MCP servers):\n"
            f"{_connector_block(connectors)}\n\nDATABASE CATALOGUE:\n{_database_block()}")


def workflow_user_prompt(goal: str, capabilities: list[Any]) -> str:
    steps = [{"id": c.id, "name": c.name, "purpose": c.purpose, "runs_as": c.kind,
              "inputs": c.inputs, "outputs": c.outputs,
              **({"connector": c.connector_id} if c.kind == "connector" and c.connector_id else {})}
             for c in capabilities]
    return (f"BUILDING: a workflow.\n\nGOAL:\n{goal}\n\n"
            "STEPS (runs_as: agent = an LLM agent with tools; activity = deterministic code "
            "that will be generated; connector = an integration through a connector):\n"
            f"{json.dumps(steps, indent=1)}\n\nVAULT CATALOGUE:\n{_vault_block()}")


def tool_user_prompt(task: str, purpose: str) -> str:
    what = ("a workflow activity — deterministic code that runs as one workflow step"
            if purpose == "activity" else "an agent tool — a function an AI agent calls")
    return (f"BUILDING: {what}. Its code will be generated from the request below.\n\n"
            f"REQUEST:\n{task}\n\nVAULT CATALOGUE:\n{_vault_block()}")


def agent_user_prompt(query: str, requirement_block: str) -> str:
    return (f"BUILDING: an agent that answers the request below, given tools generated for "
            f"it if needed.\n\nREQUEST:\n{query}\n\nANALYSED REQUIREMENT:\n{requirement_block}"
            f"\n\nVAULT CATALOGUE:\n{_vault_block()}")


async def analyse(client: Any, *, user: str, ask_information: bool,
                  known_steps: Optional[set[str]] = None,
                  ask_integrations: bool = False,
                  requirements: Optional[set[str]] = None) -> tuple[list[PrereqItem], str]:
    """``(items, reasoning)``. Raises on a failed call — the layer decides what then.

    ``requirements``: the ids of the requirements ``user`` lists; unclear ones are asked about."""
    raw = await decide(client, route="prerequisite_analysis",
                       system=system_prompt(ask_information=ask_information,
                                            ask_integrations=ask_integrations,
                                            ask_unclear=bool(requirements)),
                       user=user, phase="build prerequisites")
    data = parse_json(raw, None)
    if not isinstance(data, dict):
        raise ValueError("the prerequisite analysis returned no usable JSON")
    items = parse_items(data.get("items"), ask_information=ask_information,
                        known_steps=known_steps, ask_integrations=ask_integrations,
                        requirements=requirements)
    return items, str(data.get("reasoning") or "")[:600]


def _snake(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:48]


def parse_items(raw: Any, *, ask_information: bool,
                known_steps: Optional[set[str]] = None,
                ask_integrations: bool = False,
                requirements: Optional[set[str]] = None) -> list[PrereqItem]:
    """The model's items, cleaned: known categories, valid names, no duplicates."""
    from app.db_connections import store as databases
    from app.vault import store as vault

    items: list[PrereqItem] = []
    seen: set[str] = set()
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        category = str(entry.get("category") or "").strip().lower()
        if category not in CATEGORIES or (category == "information" and not ask_information):
            continue
        if category in ("integration", "database") and not ask_integrations:
            continue
        label = str(entry.get("label") or "").strip()[:160]
        kind = str(entry.get("secret_kind") or "").strip().lower()
        extra: dict[str, Any] = {}
        if category == "integration":
            name, kind, sensitive = "", "", False
            slug = _snake(entry.get("service") or entry.get("key") or label).replace("integration_", "")
            key = "integration_" + (slug or f"item_{len(items)}")
            extra = {"operations": str(entry.get("operations") or "").strip()[:400],
                     "connector_id": str(entry.get("connector_match") or "").strip() or None}
            openapi = str(entry.get("openapi_url") or "").strip()
            if openapi.lower().startswith("https://") and _http_connectors_on():
                # 5.10: a suggestion only — checked when the user registers it.
                extra["openapi_url"] = openapi[:500]
        elif category == "database":
            match = databases.normalise_name(entry.get("connection_match") or "")
            name = match or databases.normalise_name(entry.get("name") or entry.get("key") or label)
            if name and not match and not name.endswith("_DB"):
                name = (name + "_DB")[:40]
            if not databases.valid_name(name):
                continue
            key, kind, sensitive = name, "", False
            engine = str(entry.get("engine") or "").strip().lower()
            access = str(entry.get("access") or "read_only").strip().lower()
            extra = {"engine": engine if engine in ("postgresql", "mysql", "mariadb", "mssql",
                                                    "sqlite") else "",
                     "tables": [str(t).strip()[:128] for t in (entry.get("tables") or [])
                                if str(t).strip()][:30],
                     "access": access if access in ("read_only", "read_write") else "read_only",
                     "connection_name": match or None}
        elif category in VAULT_CATEGORIES:
            name = vault.normalise_name(entry.get("vault_match") or entry.get("name")
                                        or f"{entry.get('service', '')} {label}")
            if not vault.valid_name(name):
                continue
            key = name
            if kind not in vault.KINDS:
                kind = {"endpoint": "url", "configuration": "config"}.get(category, "api_key")
            sensitive = vault.KINDS[kind]["sensitive"]
        else:
            name, kind, sensitive = "", "", False
            key = "info_" + (_snake(entry.get("key") or label) or f"item_{len(items)}")
            key = key.replace("info_info_", "info_")
            ref = str(entry.get("requirement") or "").strip().strip("[]")
            if ref in (requirements or ()):
                extra = {"requirement": ref}
        used_by = [str(u) for u in (entry.get("used_by") or []) if str(u).strip()]
        if known_steps is not None:
            used_by = [u for u in used_by if u in known_steps]
        if not label:
            continue
        if key in seen:
            # The same need listed again for other steps: one item, used by all of them.
            first = next(i for i in items if i.key == key)
            if first.used_by and used_by:
                first.used_by = list(dict.fromkeys(first.used_by + used_by))
            continue
        seen.add(key)
        default = entry.get("default")
        items.append(PrereqItem(
            key=key, category=category, label=label,
            service=str(entry.get("service") or "").strip()[:120],
            why=str(entry.get("why") or "").strip()[:400], name=name, secret_kind=kind,
            sensitive=sensitive, required=entry.get("required") is not False,
            format_hint=str(entry.get("format_hint") or "").strip()[:200],
            alternative=str(entry.get("alternative") or "").strip()[:400],
            default=str(default).strip()[:400] if default not in (None, "") else "",
            used_by=used_by,
            integration=(str(entry.get("integration") or "").strip()
                         if category in VAULT_CATEGORIES else ""),
            **extra,
        ))
        if len(items) >= MAX_ITEMS:
            break
    integrations = {i.key: i for i in items if i.category == "integration"}
    for item in items:
        if item.integration and item.integration not in integrations:
            # The model may name the integration by its service rather than its key.
            item.integration = next(
                (k for k, i in integrations.items()
                 if _snake(i.service) and _snake(i.service) in _snake(item.integration)), "")
    return items
