"""The database connections' tables. No password or URL is ever stored here."""

from sqlalchemy import Column, DateTime, Index, Integer, String, Text
from sqlalchemy.sql import func

from app.database import Base


class DatabaseConnection(Base):
    __tablename__ = "database_connections"
    #: A name is unique in its workspace, not across them (scoping.ensure_names_per_workspace).
    __table_args__ = (Index("uq_database_connections_workspace_name", "workspace_id", "name", unique=True),)
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)                      # uuid4 hex
    #: What builds, tools and steps call it: UPPER_SNAKE_CASE, e.g. CLAIMS_DB.
    name = Column(String, nullable=False, index=True)
    label = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    #: postgresql | mysql | mariadb | mssql | sqlite — see engines.ENGINES
    engine = Column(String, nullable=False)
    host = Column(String, nullable=True)
    port = Column(Integer, nullable=True)
    database = Column(String, nullable=True)
    username = Column(String, nullable=True)
    #: The schema (PostgreSQL / SQL Server) the work reads; empty = the default.
    schema_name = Column(String, nullable=True)
    #: disable | require | verify-full — PostgreSQL/MySQL SSL mode.
    ssl_mode = Column(String, nullable=True)
    #: JSON object of extra URL query options (charset, driver…).
    options = Column(Text, nullable=False, default="{}")
    #: read_only | read_write — enforced on every query.
    access = Column(String, nullable=False, default="read_only")
    #: The vault entry that holds the full URL (``<NAME>_URL``).
    secret_name = Column(String, nullable=False)
    #: JSON list of tables the work may use; [] = any.
    allowed_tables = Column(Text, nullable=False, default="[]")
    #: JSON: [{"name", "columns": [{"name", "type", "nullable", "primary_key"}]}]
    schema_snapshot = Column(Text, nullable=False, default="[]")
    #: ok | failed | untested
    status = Column(String, nullable=False, default="untested")
    last_error = Column(Text, nullable=True)
    last_tested_at = Column(DateTime, nullable=True)
    server_version = Column(String, nullable=True)
    #: settings | build — where it was first connected.
    origin = Column(String, nullable=False, default="settings")
    origin_ref = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class DatabaseQuery(Base):
    """A saved, parameterised statement a workflow step runs as its activity."""

    __tablename__ = "database_queries"
    __table_args__ = (Index("uq_database_queries_workspace_name", "workspace_id", "name", unique=True),)
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)
    #: The step's tool name: ``dbq_<snake_case>`` (queries.PREFIX).
    name = Column(String, nullable=False, index=True)
    description = Column(Text, nullable=False, default="")
    connection_name = Column(String, nullable=False, index=True)
    #: The statement, with named ``:parameters``.
    sql = Column(Text, nullable=False)
    #: read | write
    mode = Column(String, nullable=False, default="read")
    #: JSON Schema (object) of the parameters — the step's input schema.
    input_schema = Column(Text, nullable=False, default="{}")
    #: JSON Schema of ``data`` in the success envelope — the step's output.
    output_schema = Column(Text, nullable=False, default="{}")
    #: one | many — a single record, or a list of them.
    returns = Column(String, nullable=False, default="many")
    #: JSON: statement parameter → where its value is in the step's arguments,
    #: a dot path into a record ("claim_request.policy_id"). Absent: same name.
    param_map = Column(Text, nullable=False, default="{}")
    #: Where the result goes in ``data``: a dot path ("policy_claims.claims"), the
    #: shape the workflow's data contract fixes. Empty: ``rows``/``row_count``
    #: (many) or the row's columns plus ``found`` (one).
    output_path = Column(String, nullable=True)
    max_rows = Column(Integer, nullable=False, default=500)
    #: The workflow and capability it was written for (informational).
    workflow_name = Column(String, nullable=True)
    capability_id = Column(String, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
