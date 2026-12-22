"""
The system catalog's tables (design §6.3, §15.2).

Departure from the design, recorded in its "Phase 3 — as built" notes: an
entity's fields, keys, value domains and relations are kept as JSON on the
entity row (``sys_entities.definition``) rather than in separate
``sys_fields`` / ``sys_domains`` / ``sys_relations`` / ``sys_field_stats``
tables. Everything reads whole entities, and a rediscovery replaces them, so
one row per entity is simpler and loses nothing. Corrections a person makes
(PII class, business key, time zone) are kept in ``sys_entities.overrides`` and
survive rediscovery.

No password, URL or token is ever stored here; samples are masked (§6.7).
"""

from sqlalchemy import Column, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.database import Base


class SystemRecord(Base):
    __tablename__ = "sys_systems"
    __table_args__ = (UniqueConstraint("workspace_id", "connection", name="uq_sys_system_connection"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    #: One system per gateway connection, by the connection's name (O2C_DB).
    connection = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False, default="sql")
    label = Column(String, nullable=False, default="")
    description = Column(Text, nullable=True)
    #: The engine's own name (postgresql, sqlite …) and the database's time zone.
    engine = Column(String, nullable=True)
    timezone = Column(String, nullable=True)
    fingerprint = Column(String, nullable=True)
    #: never | running | ok | failed
    discovery_status = Column(String, nullable=False, default="never")
    discovery_error = Column(Text, nullable=True)
    discovered_at = Column(DateTime, nullable=True)
    #: {"entities": n, "fields": n, "domains": n, "relations": n}
    stats = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class EntityRecord(Base):
    __tablename__ = "sys_entities"
    __table_args__ = (UniqueConstraint("workspace_id", "connection", "name", name="uq_sys_entity_name"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    connection = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False, index=True)
    #: table | view | resource | file_pattern | message | tool_result
    kind = Column(String, nullable=False, default="table")
    description = Column(Text, nullable=True)
    #: {"fields": [...], "primary_key": [...], "unique_keys": [[...]], "business_key": [...],
    #:  "relations": [...], "checks": [...]} — see sql_discovery.py
    definition = Column(Text, nullable=False, default="{}")
    #: Corrections by a person, keyed by field: {"<field>": {"pii": "none", ...}, "_entity": {...}}
    overrides = Column(Text, nullable=False, default="{}")
    row_estimate = Column(Integer, nullable=True)
    fingerprint = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class SampleRecord(Base):
    __tablename__ = "sys_samples"

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    connection = Column(String, nullable=False, index=True)
    entity = Column(String, nullable=False, index=True)
    #: Masked rows (JSON list), at most SYSTEMS_SAMPLE_ROWS.
    rows = Column(Text, nullable=False, default="[]")
    #: Per field: {"null_fraction", "distinct", "top_values" (masked), "min", "max"}
    stats = Column(Text, nullable=False, default="{}")
    taken_at = Column(DateTime, server_default=func.now())


class SystemLink(Base):
    """A business system named in a request or process document, served by a connection (§6.5)."""

    __tablename__ = "sys_links"
    __table_args__ = (UniqueConstraint("workspace_id", "business_key", "connection",
                                       name="uq_sys_link"),)

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    #: As named ("ERP order management") and normalised for lookup ("erp order management").
    business_system = Column(String, nullable=False)
    business_key = Column(String, nullable=False, index=True)
    connection = Column(String, nullable=False, index=True)
    #: Optional subset of the connection's entities that serve this system.
    entities = Column(Text, nullable=False, default="[]")
    confidence = Column(Float, nullable=False, default=0.0)
    #: How it was decided: "auto" (score), "user:<id>", "planner".
    confirmed_by = Column(String, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    #: The scores of the other candidates at link time, for review.
    evidence = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, server_default=func.now())


class CopyRecord(Base):
    """One copy of one connection's database for a test run (§7.2)."""

    __tablename__ = "sys_copies"

    id = Column(String, primary_key=True)
    workspace_id = Column(String, nullable=True, index=True)
    #: The copy set a run token names (``CallContext.copy_id``): one per verification
    #: or synthesis run, holding a copy of each connection it needs.
    copy_set = Column(String, nullable=False, index=True)
    connection = Column(String, nullable=False, index=True)
    #: file_copy | template_clone | none
    strategy = Column(String, nullable=False)
    #: The copy's location without any password: a file path, or a database name on the copy server.
    target = Column(String, nullable=False)
    #: preparing | ready | failed | dropped
    status = Column(String, nullable=False, default="preparing")
    error = Column(Text, nullable=True)
    #: {"tables": n, "rows": n, "source_fingerprint": "…", "masked": bool}
    manifest = Column(Text, nullable=False, default="{}")
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
