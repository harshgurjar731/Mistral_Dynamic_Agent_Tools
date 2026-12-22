"""Point every module that keeps platform records (the audit log, connections,
saved queries, the gateway, the system catalog, verification) at one test database.

These modules import ``SessionLocal`` from ``app.database`` when they load, so
patching ``app.database`` does not reach them: each module is patched itself.
"""

import importlib

#: Modules with a module-level ``SessionLocal`` that the gateway path reaches.
PLATFORM_DB_MODULES = (
    "app.auth.store",            # the audit log the SQL console and gateway write to
    "app.db_connections.store",
    "app.db_connections.queries",
    "app.gateway.audit",
    "app.gateway.connections",
    "app.gateway.idempotency",
    "app.gateway.limits",
    "app.gateway.operations",
    "app.gateway.recordings",
    "app.systems.catalog",
    "app.systems.copies",
    "app.systems.discovery",
    "app.systems.drift",
    "app.systems.linking",
    "app.verification.promotion",
    "app.verification.run",
    "app.verification.scenarios",
    "app.verification.shadow",
    "app.workflow_revisions.store",
)


def use_platform_db(monkeypatch, maker) -> None:
    """Make every platform-record module open its sessions with ``maker``."""
    for name in PLATFORM_DB_MODULES:
        module = importlib.import_module(name)
        if hasattr(module, "SessionLocal"):
            monkeypatch.setattr(module, "SessionLocal", maker)


def create_tables(engine) -> None:
    """Every table of the platform database, the gateway's and catalog's included."""
    import app.auth.models  # noqa: F401
    import app.db_connections.models  # noqa: F401
    import app.gateway.models  # noqa: F401
    import app.systems.models  # noqa: F401
    import app.verification.models  # noqa: F401
    import app.workflow_revisions.models  # noqa: F401
    from app.database import Base

    Base.metadata.create_all(engine)


def reset_gateway_caches() -> None:
    """Forget the gateway's cached credentials, rate-limit buckets and open
    database pools: a connection name means another database in the next test."""
    from app.gateway import adapters, credentials, limits

    credentials.clear()
    limits.reset()
    try:
        adapters.get("sql").dispose_all()
    except Exception:  # noqa: BLE001 — nothing was opened
        pass
