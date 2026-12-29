"""
Preparing auth at start-up: tables, built-in roles, the Default workspace,
workspace columns on the scoped tables, and the first admin. Idempotent.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def register_scoped_models() -> None:
    """Every table whose rows belong to one workspace."""
    from app.auth import scoping
    from app.remote_server_model import RemoteDeployment, RemoteServer
    from app.runs.models import PipelineRunRecord
    from app.services.workflow_engine.engine import _DeletedWorkflowRecord, _WorkflowRecord
    from app.services.workflow_engine.reviews import HumanReview
    from app.services.workflow_engine.resume import PublishedSteps, RunResume
    from app.services.workflow_engine.run_history import LocalExecution
    from app.db_connections.models import DatabaseConnection, DatabaseQuery
    from app.gateway.models import (GatewayCall, GatewayConnection, GatewayIdempotency, GatewayOperation,
                                    GatewayRecording)
    from app.verification.models import ScenarioRecord, VerificationRunRecord
    from app.systems.models import CopyRecord, EntityRecord, SampleRecord, SystemLink, SystemRecord
    from app.agents_runtime.definitions import AgentDefinitionRecord
    from app.services.local_conversations import LocalConversation, LocalConversationEntry
    from app.services.workflow_triggers import WorkflowTrigger
    from app.vault.models import VaultAuditEvent, VaultSecret
    from app.workflow_revisions.models import WorkflowRevisionRecord, WorkflowVersionRecord

    scoping.register(
        _WorkflowRecord, _DeletedWorkflowRecord, WorkflowRevisionRecord, WorkflowVersionRecord,
        PipelineRunRecord, HumanReview, VaultSecret, VaultAuditEvent, RemoteServer,
        RemoteDeployment, LocalExecution, PublishedSteps, RunResume, DatabaseConnection, DatabaseQuery,
        AgentDefinitionRecord,
        LocalConversation, LocalConversationEntry, WorkflowTrigger,
        GatewayConnection, GatewayOperation, GatewayCall, GatewayIdempotency, GatewayRecording,
        SystemRecord, EntityRecord, SampleRecord, SystemLink, CopyRecord,
        VerificationRunRecord, ScenarioRecord,
    )
    scoping.install()


#: Columns added to an auth table after it first shipped: table → column → DDL.
_ADDED_COLUMNS = {
    "auth_workspaces": {"mistral_environment": "VARCHAR", "mistral_base_url": "VARCHAR"},
}


def ensure_auth_columns() -> int:
    """Add the columns an older auth table lacks (create_all never alters a table)."""
    from sqlalchemy import inspect, text

    from app.database import engine

    if engine is None:
        return 0
    added = 0
    try:
        names = set(inspect(engine).get_table_names())
        with engine.begin() as conn:
            for table, columns in _ADDED_COLUMNS.items():
                if table not in names:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for column, ddl in columns.items():
                    if column not in have:
                        conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {column} {ddl}'))
                        added += 1
                        logger.info("auth schema: added %s.%s", table, column)
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not migrate the auth tables: %s", e)
    return added


def prepare_auth() -> dict:
    import app.auth.models  # noqa: F401 — registers the auth tables with Base
    from app.auth import scoping, store
    from app.database import create_tables

    create_tables()
    ensure_auth_columns()
    register_scoped_models()
    roles = store.ensure_system_roles()
    default_ws = store.ensure_default_workspace()
    migrated = scoping.ensure_columns(default_ws)
    scoping.ensure_names_per_workspace()
    admin = store.ensure_bootstrap_admin()
    purged = store.purge_expired()
    summary = {"roles_updated": roles, "default_workspace": default_ws,
               "rows_assigned": migrated, "bootstrap_admin": bool(admin), "purged": purged}
    logger.info("✅ Auth ready: %s", summary)
    return summary
