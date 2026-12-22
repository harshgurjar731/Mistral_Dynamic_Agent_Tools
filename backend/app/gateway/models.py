"""
The gateway's tables (design §15.2). No password, URL or token is ever stored here.

Phase 1 creates the four tables it uses. Grants, recordings, operation version
snapshots and shared rate buckets arrive with the phases that need them.
JSON is kept in text columns, as in the rest of the backend.
"""

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class GatewayConnection(Base):
    __tablename__ = "gateway_connections"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_gateway_connection_name"),)

    id = Column(String, primary_key=True)                      # uuid4 hex
    workspace_id = Column(String, nullable=True, index=True)
    #: UPPER_SNAKE_CASE, e.g. O2C_DB. Legacy database connections keep their name.
    name = Column(String, nullable=False, index=True)
    #: sql | http | mcp | files | mail | queue | ldap | soap | web
    adapter = Column(String, nullable=False, default="sql")
    label = Column(String, nullable=False, default="")
    description = Column(Text, nullable=True)
    #: Adapter-specific, never secret (engine, host, port, database, schema…).
    config = Column(Text, nullable=False, default="{}")
    #: The vault entry with the secret part (``<NAME>_URL`` for SQL).
    secret_name = Column(String, nullable=False)
    auth = Column(Text, nullable=False, default='{"kind": "connection_string"}')
    #: read_only | read_write — no grant can exceed it.
    access = Column(String, nullable=False, default="read_only")
    #: production | staging | sandbox
    environment = Column(String, nullable=False, default="production")
    copy_strategy = Column(Text, nullable=False, default='{"kind": "none"}')
    #: Connection-wide limits: max_rows, max_request_bytes, rate_limit, max_concurrency, allowed_hours…
    policy = Column(Text, nullable=False, default="{}")
    #: untested | ok | failing | disabled
    status = Column(String, nullable=False, default="untested")
    last_error = Column(Text, nullable=True)
    last_tested_at = Column(DateTime, nullable=True)
    fingerprint = Column(String, nullable=True)
    #: The ``database_connections`` row this one was made from (migration link).
    legacy_db_connection_id = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class GatewayOperation(Base):
    __tablename__ = "gateway_operations"
    __table_args__ = (UniqueConstraint("workspace_id", "ref", name="uq_gateway_operation_ref"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    #: ``<CONNECTION>.<operation>``, e.g. O2C_DB.fetch_erp_shipment_context
    ref = Column(String, nullable=False, index=True)
    connection = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    #: builtin | discovered | statement | user
    source = Column(String, nullable=False, default="statement")
    #: none | read | write | external
    effect = Column(String, nullable=False, default="read")
    input_schema = Column(Text, nullable=False, default="{}")
    output_schema = Column(Text, nullable=False, default="{}")
    #: Adapter-specific: statements, parameter map, output path, returns, max rows.
    definition = Column(Text, nullable=False, default="{}")
    #: natural | keyed | ledger | none
    idempotency = Column(String, nullable=False, default="ledger")
    #: A read statement (SQL) or operation ref telling whether a ledger write already happened.
    probe = Column(Text, nullable=True)
    compensation = Column(String, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    #: active | missing | disabled
    status = Column(String, nullable=False, default="active")
    workflow_name = Column(String, nullable=True)
    step_id = Column(String, nullable=True)
    fingerprint = Column(String, nullable=True)
    #: The ``database_queries`` row this one mirrors (migration link).
    legacy_query_name = Column(String, nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class GatewayCall(Base):
    """One audit record per call, allowed or denied (design §4.13)."""

    __tablename__ = "gateway_calls"

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    call_id = Column(String, nullable=False)
    trace_id = Column(String, nullable=True)
    actor = Column(String, nullable=True)
    workflow = Column(String, nullable=True, index=True)
    version = Column(Integer, nullable=True)
    run_id = Column(String, nullable=True, index=True)
    step_id = Column(String, nullable=True)
    attempt = Column(Integer, nullable=True)
    op_ref = Column(String, nullable=False, index=True)
    op_version = Column(Integer, nullable=True)
    mode = Column(String, nullable=False)
    effect = Column(String, nullable=True)
    #: allowed | denied
    decision = Column(String, nullable=False, default="allowed")
    deny_reason = Column(Text, nullable=True)
    status = Column(String, nullable=False)                   # success | error
    error_type = Column(String, nullable=True)
    message = Column(Text, nullable=True)
    rows = Column(Integer, nullable=True)
    bytes = Column(Integer, nullable=True)
    ms = Column(Integer, nullable=True)
    idempotency_key = Column(String, nullable=True)
    idempotent_replay = Column(Boolean, nullable=False, default=False)
    args_digest = Column(String, nullable=True)
    #: Redacted, at most 2 KB each; cleared after GATEWAY_AUDIT_PREVIEW_DAYS.
    args_preview = Column(Text, nullable=True)
    result_preview = Column(Text, nullable=True)
    provenance = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class GatewayIdempotency(Base):
    """The idempotency ledger (design §4.11). The key already includes the workspace."""

    __tablename__ = "gateway_idempotency"

    key = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    op_ref = Column(String, nullable=False)
    #: in_progress | succeeded | failed_permanent
    status = Column(String, nullable=False)
    #: sha256 of the canonical arguments: a repeat with different arguments is not a replay.
    args_digest = Column(String, nullable=True)
    #: The redacted envelope returned to the caller.
    outcome = Column(Text, nullable=True)
    effects = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True, index=True)


class GatewayRecording(Base):
    """One recorded call (design §4.8 record/replay, §10.2): a request's
    canonical form and the envelope it got, redacted. A ``replay`` call with
    the same request returns the envelope without calling the system."""

    __tablename__ = "gateway_recordings"
    __table_args__ = (UniqueConstraint("workspace_id", "recording_set", "op_ref", "request_digest",
                                       name="uq_gateway_recording"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    #: Which test data it belongs to: a workflow's examples, a step's verification…
    recording_set = Column(String, nullable=False, index=True)
    op_ref = Column(String, nullable=False, index=True)
    op_version = Column(Integer, nullable=True)
    request_digest = Column(String, nullable=False)
    #: The canonical request, redacted (what was asked, without credentials).
    request = Column(Text, nullable=False, default="{}")
    #: The redacted envelope returned.
    envelope = Column(Text, nullable=False, default="{}")
    #: recorded (from a real call) | approved (written or corrected by a person)
    source = Column(String, nullable=False, default="recorded")
    created_at = Column(DateTime, server_default=func.now())


class GatewayOperationVersion(Base):
    """An operation as it was at one version (design §4.3): a step pinned to an
    older version runs the definition it was built and tested against."""

    __tablename__ = "gateway_operation_versions"
    __table_args__ = (UniqueConstraint("workspace_id", "ref", "version", name="uq_gateway_op_version"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    ref = Column(String, nullable=False, index=True)
    version = Column(Integer, nullable=False)
    effect = Column(String, nullable=False, default="read")
    input_schema = Column(Text, nullable=False, default="{}")
    output_schema = Column(Text, nullable=False, default="{}")
    definition = Column(Text, nullable=False, default="{}")
    idempotency = Column(String, nullable=False, default="ledger")
    probe = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class GatewayRateBucket(Base):
    """A connection's token bucket shared by every gateway process
    (``GATEWAY_SHARED_LIMITS``, design §4.9.2)."""

    __tablename__ = "gateway_rate_buckets"

    key = Column(String, primary_key=True)          # "<workspace>|<connection>"
    tokens = Column(Float, nullable=False, default=0.0)
    #: Seconds since the epoch of the last refill.
    refilled_at = Column(Float, nullable=False, default=0.0)
