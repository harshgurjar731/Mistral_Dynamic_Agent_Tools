"""
Which settings a workspace may have its own value for.

* **Workspace level** — read while doing one workspace's work (a build, a run, a
  chat, its interface), so each workspace can have its own value.
* **Platform level** — one value for everyone: it configures a shared process or
  service, protects the machine, or decides what enters data every workspace
  sees. Each says why; the Settings page shows it.

A section not listed here is platform level, and so is any setting that needs a
restart or comes only from ``.env``: making a setting workspace level is a
decision, taken after checking that every reader runs inside the workspace it
works for (``app.auth.context``), never at import or in a shared loop.
"""

from __future__ import annotations

from dataclasses import replace

from app.app_settings.core import SettingDef

#: Sections whose settings are workspace level, unless named in PLATFORM_KEYS.
WORKSPACE_SECTIONS = frozenset({
    "agent_models", "planning_models", "document_models", "model_routes",
    "concurrency", "slow_models",
    "plan_review", "build_prereqs", "planning", "build_checks", "verification",
    "workflow_runs", "agent_runtime", "connectors",
    "process_knowledge", "guidance", "guidance_ranking", "industry_planning", "industry_sources",
    "business_rules", "rag",
    "vault", "systems", "system_copies", "ui_design", "ui_layout", "ui_behavior",
})

#: Workspace-level settings in a section that is otherwise platform level.
WORKSPACE_KEYS = frozenset({
    "DATA_WRITE_SET_MAX_STATEMENTS", "CODE_CONTRACT", "UPLOAD_MAX_MB", "OBSERVABILITY_CONSOLE_URL",
})

_RESTART = "Read once when the service starts, and every workspace uses the same service."
_ENV = "Set in the deployment's environment (.env), not on this page."
_LIBRARY = "It decides what enters the knowledge library, which every workspace shares."
_DOCKER = "Database copies run in containers on the platform's own machine."
_BREAKER = "The platform keeps one record of which models are slow or unreachable."

SECTION_REASONS = {
    "catalog": "One background job refreshes every workspace's model list.",
    "tool_connection": "Every workspace uses the same Tool Service.",
    "observability": "All traces go through one exporter.",
    "platform": "It configures the one server every workspace uses.",
    "gateway": "Every workspace's calls go through the same connection gateway.",
    "runner": "Every workspace's code runs in the same step runner.",
}

PLATFORM_KEYS = {
    "MODEL_SERVER_WAIT_SECONDS": _BREAKER,
    "MODEL_SLOW_COOLDOWN_SECONDS": _BREAKER,
    "TOOL_SERVICE_PUBLIC_MCP_URL": "Every workspace uses the same Tool Service.",
    "NEO4J_URI": "Every workspace uses the same knowledge graph database.",
    "NEO4J_USER": "Every workspace uses the same knowledge graph database.",
    "NEO4J_DATABASE": "Every workspace uses the same knowledge graph database.",
    "PROCESS_DOC_MAX_KB": "Process documents are shared by every workspace.",
    "GUIDANCE_AUTO_APPROVE": _LIBRARY,
    "KNOWLEDGE_SOURCE_MAX_MB": _LIBRARY,
    "KNOWLEDGE_EMBED_MODEL": "The shared knowledge library is searched with one embedding model; "
                             "vectors from two models cannot be compared.",
    "INDUSTRY_AUTO_APPROVE": _LIBRARY,
    "INDUSTRY_SOURCE_MAX_MB": _LIBRARY,
    "INDUSTRY_MAX_EXCERPTS": _LIBRARY,
    "BUSINESS_RULES_AUTO_APPROVE": _LIBRARY,
    "BUSINESS_RULES_FROM_PROCESSES": _LIBRARY,
    "SYSTEMS_COPY_DOCKER": _DOCKER,
    "SYSTEMS_COPY_DOCKER_START_SECONDS": _DOCKER,
    "SYSTEMS_DISCOVERY_CRON": "One background schedule checks every workspace's systems.",
}


def with_level(defn: SettingDef) -> SettingDef:
    """``defn`` with its scope, and the reason when it is platform level."""
    if not defn.editable or defn.type == "secret":
        return replace(defn, scope="platform", scope_reason=_ENV)
    if defn.apply == "restart":
        return replace(defn, scope="platform", scope_reason=_RESTART)
    if defn.key in PLATFORM_KEYS:
        return replace(defn, scope="platform", scope_reason=PLATFORM_KEYS[defn.key])
    if defn.section in WORKSPACE_SECTIONS or defn.key in WORKSPACE_KEYS:
        return replace(defn, scope="workspace", scope_reason="")
    return replace(defn, scope="platform",
                   scope_reason=SECTION_REASONS.get(defn.section, "It applies to the whole platform."))
