"""Locally stored agent definitions (plan phase 4, task 4.3).

Until now an agent existed only on Mistral, identified by its UUID. This table
keeps what the runtimes need to know about each agent locally: which runtime
runs it, with which model provider, and the definition it was last seen with.
Rows are added when an agent is created by the planner and by the backfill
script (``scripts/backfill_agent_definitions.py``); an agent without a row
simply runs on the default runtime.

Nothing here changes how an existing agent runs: a row's ``runtime`` is
``beta_api`` unless someone sets it otherwise.

Design-only agents (Mistral 2.0, "serve when the user asks"): a planner now
designs an agent here without creating it on Mistral. Such a row has no
``mistral_id`` and is addressed everywhere by its local id, ``local_<row id>``.
``serve_mode`` says where it is served:

    ""            not served — it runs locally (app.agents_runtime.serving)
    "mistral"     hosted on Mistral's /v1/agents (``mistral_id`` set)
    "sdk_worker"  an Agents SDK worker registered in the workspace
    "backend"     the Agents SDK inside this backend

Unserving a Mistral-hosted agent deletes it there; its old Mistral ids are kept
in ``aliases`` so workflows and chats that name them still find the row.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from sqlalchemy import Column, DateTime, Integer, String, Text, or_
from sqlalchemy.sql import func

from app.agents_runtime.base import BETA_API, MISTRAL, PROVIDERS, RUNTIMES
from app.database import Base, SessionLocal

logger = logging.getLogger(__name__)


class AgentDefinitionRecord(Base):
    __tablename__ = "agent_definitions"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)                     # uuid4 hex
    #: The agent on Mistral (beta_api); empty for an agent that exists only here.
    mistral_id = Column(String, nullable=True, index=True)
    name = Column(String, nullable=False)
    #: beta_api | sdk — which runtime runs it (app.agents_runtime.registry).
    runtime = Column(String, nullable=False, default=BETA_API)
    #: mistral | openai | anthropic — whose model it calls.
    provider = Column(String, nullable=False, default=MISTRAL)
    model = Column(String, nullable=False, default="")
    #: The Mistral agent version the definition was read from.
    version = Column(Integer, nullable=True)
    #: JSON: instructions, tools, completion_args, guardrails as last seen.
    spec_json = Column(Text, nullable=False, default="{}")
    #: planner | backfill | package | manual — how the row was created.
    origin = Column(String, nullable=False, default="planner")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    #: "" (not served) | mistral | sdk_worker | backend — see the module docstring.
    serve_mode = Column(String, nullable=True, default="")
    served_at = Column(DateTime, nullable=True)
    description = Column(String, nullable=True, default="")
    #: JSON list of Mistral ids this agent had before (unserved, then served again).
    aliases = Column(Text, nullable=True, default="[]")
    #: 1 when the agent was designed here first: the app addresses it by its
    #: local id even while it is served. 0 for an agent born on Mistral.
    local_first = Column(Integer, nullable=True, default=0)


#: Prefix of a local (design-only) agent id.
LOCAL_PREFIX = "local_"
#: Where an agent can be served.
SERVE_MODES = ("mistral", "sdk_worker", "backend")

#: Columns added after the table first shipped (additive migration).
_EXPECTED = {"serve_mode": "VARCHAR", "served_at": "DATETIME", "description": "VARCHAR",
             "aliases": "TEXT", "local_first": "INTEGER"}


def ensure_schema() -> None:
    """Add the columns an older ``agent_definitions`` table lacks.

    Rows that predate serving all came from agents on Mistral, so a row with a
    ``mistral_id`` and no ``serve_mode`` is marked ``mistral``.
    """
    if SessionLocal is None:
        return
    from sqlalchemy import inspect, text

    db = SessionLocal()
    try:
        bind = db.get_bind()
        if "agent_definitions" not in inspect(bind).get_table_names():
            return
        existing = {c["name"] for c in inspect(bind).get_columns("agent_definitions")}
        for column, ddl in _EXPECTED.items():
            if column not in existing:
                db.execute(text(f"ALTER TABLE agent_definitions ADD COLUMN {column} {ddl}"))
                logger.info("agent_definitions schema: added %s", column)
        db.execute(text("UPDATE agent_definitions SET serve_mode = 'mistral' "
                        "WHERE mistral_id IS NOT NULL AND mistral_id != '' "
                        "AND (serve_mode IS NULL OR serve_mode = '')"))
        db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not migrate agent_definitions schema: %s", e)
    finally:
        db.close()


def is_local(ref: Optional[str]) -> bool:
    return str(ref or "").startswith(LOCAL_PREFIX)


def local_id(row_id: str) -> str:
    return f"{LOCAL_PREFIX}{row_id}"


def _session():
    if SessionLocal is None:
        raise RuntimeError("The database is not configured")
    return SessionLocal()


def _loads_list(raw: Optional[str]) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _as_dict(row: AgentDefinitionRecord) -> dict:
    try:
        spec = json.loads(row.spec_json or "{}")
    except ValueError:
        spec = {}
    mode = row.serve_mode or ""
    own = local_id(row.id)
    #: The id the app uses for this agent everywhere.
    aliases = _loads_list(row.aliases)
    agent_id = own if row.local_first else (row.mistral_id or (aliases[0] if aliases else own))
    return {"id": row.id, "local_id": own, "agent_id": agent_id, "local_first": bool(row.local_first),
            "workspace_id": row.workspace_id,
            "mistral_id": row.mistral_id, "name": row.name,
            "runtime": row.runtime, "provider": row.provider, "model": row.model, "version": row.version,
            "spec": spec, "origin": row.origin, "description": row.description or "",
            "serve_mode": mode, "served": bool(mode),
            "served_at": row.served_at.isoformat() if row.served_at else None,
            "aliases": aliases,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None}


def _find_row(db, ref: str) -> Optional[AgentDefinitionRecord]:
    """The row for an agent reference: its local id, its Mistral id, or an old Mistral id."""
    ref = str(ref or "").strip()
    if not ref:
        return None
    q = db.query(AgentDefinitionRecord)
    if is_local(ref):
        return q.filter(AgentDefinitionRecord.id == ref[len(LOCAL_PREFIX):]).first()
    row = q.filter(AgentDefinitionRecord.mistral_id == ref).first()
    if row is not None:
        return row
    for candidate in q.filter(or_(AgentDefinitionRecord.aliases.like(f'%"{ref}"%'))).all():
        if ref in _loads_list(candidate.aliases):
            return candidate
    return None


def _check(runtime: Optional[str], provider: Optional[str]) -> None:
    if runtime is not None and runtime not in RUNTIMES:
        raise ValueError(f"Unknown runtime '{runtime}' (use one of {', '.join(RUNTIMES)})")
    from app.agents_runtime.providers import known

    if provider is not None and not known(provider):
        raise ValueError(f"Unknown provider '{provider}' (use one of {', '.join(PROVIDERS)})")


def record(mistral_id: Optional[str], name: str, *, model: str = "", spec: Optional[dict] = None,
           version: Optional[int] = None, origin: str = "planner", runtime: Optional[str] = None,
           provider: Optional[str] = None, description: Optional[str] = None) -> dict:
    """Create or refresh the definition of one agent on Mistral; returns it.

    Refreshing keeps the row's runtime and provider unless they are passed:
    those are choices a person made, not facts read from Mistral. A row
    recorded with a Mistral id is served there.
    """
    _check(runtime, provider)
    with _session() as db:
        row = _find_row(db, mistral_id) if mistral_id else None
        if row is None:
            row = AgentDefinitionRecord(id=uuid.uuid4().hex, mistral_id=mistral_id, origin=origin,
                                        runtime=runtime or BETA_API, provider=provider or MISTRAL,
                                        serve_mode="mistral" if mistral_id else "", aliases="[]")
            if mistral_id:
                row.served_at = func.now()
            db.add(row)
        else:
            if runtime is not None:
                row.runtime = runtime
            if provider is not None:
                row.provider = provider
        row.name = name or row.name or (mistral_id or "agent")
        row.model = model or row.model or ""
        if description is not None:
            row.description = description
        if version is not None:
            row.version = version
        if spec is not None:
            row.spec_json = json.dumps(spec, default=str)
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def create_design(name: str, *, model: str, spec: dict, provider: str = MISTRAL,
                  runtime: str = BETA_API, description: str = "", origin: str = "planner") -> dict:
    """A design-only agent: kept here, not served anywhere. Its id is ``local_id``."""
    _check(runtime, provider)
    with _session() as db:
        row = AgentDefinitionRecord(id=uuid.uuid4().hex, mistral_id=None, name=name or "agent",
                                    runtime=runtime, provider=provider, model=model or "",
                                    spec_json=json.dumps(spec or {}, default=str), origin=origin,
                                    description=description or "", serve_mode="", aliases="[]",
                                    local_first=1)
        db.add(row)
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def get(ref: str) -> Optional[dict]:
    """The definition of an agent — by local id, Mistral id or former Mistral id —
    in the current workspace."""
    if not ref:
        return None
    try:
        with _session() as db:
            row = _find_row(db, ref)
            return _as_dict(row) if row else None
    except Exception as e:  # a missing table must not stop an agent from running
        logger.debug("Agent definition lookup for %s failed: %s", ref, e)
        return None


def update(ref: str, *, name: Optional[str] = None, model: Optional[str] = None,
           provider: Optional[str] = None, runtime: Optional[str] = None,
           description: Optional[str] = None, spec: Optional[dict] = None,
           version: Optional[int] = None) -> dict:
    """Change a stored definition. Raises KeyError when there is no row."""
    _check(runtime, provider)
    with _session() as db:
        row = _find_row(db, ref)
        if row is None:
            raise KeyError(ref)
        if name is not None:
            row.name = name
        if model is not None:
            row.model = model
        if provider is not None:
            row.provider = provider
        if runtime is not None:
            row.runtime = runtime
        if description is not None:
            row.description = description
        if spec is not None:
            row.spec_json = json.dumps(spec, default=str)
        if version is not None:
            row.version = version
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def mark_served(ref: str, mode: str, *, mistral_id: Optional[str] = None,
                version: Optional[int] = None) -> dict:
    """Record where an agent is now served. Raises KeyError when there is no row."""
    if mode not in SERVE_MODES:
        raise ValueError(f"Unknown serve mode '{mode}' (use one of {', '.join(SERVE_MODES)})")
    with _session() as db:
        row = _find_row(db, ref)
        if row is None:
            raise KeyError(ref)
        row.serve_mode = mode
        row.served_at = func.now()
        if mistral_id:
            row.mistral_id = mistral_id
        if version is not None:
            row.version = version
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def mark_unserved(ref: str) -> dict:
    """Back to design-only. A Mistral id moves to ``aliases`` (it no longer exists there)."""
    with _session() as db:
        row = _find_row(db, ref)
        if row is None:
            raise KeyError(ref)
        if row.mistral_id:
            aliases = _loads_list(row.aliases)
            if row.mistral_id not in aliases:
                aliases.append(row.mistral_id)
            row.aliases = json.dumps(aliases)
            row.mistral_id = None
        row.serve_mode = ""
        row.served_at = None
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def set_runtime(ref: str, runtime: str, provider: Optional[str] = None) -> dict:
    """Move one agent to a runtime (and provider). Raises KeyError when there is no row."""
    _check(runtime, provider)
    with _session() as db:
        row = _find_row(db, ref)
        if row is None:
            raise KeyError(ref)
        row.runtime = runtime
        if provider is not None:
            row.provider = provider
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def list_definitions(*, served: Optional[bool] = None) -> list[dict]:
    """Every definition in the workspace; ``served=False`` for design-only ones."""
    with _session() as db:
        rows = db.query(AgentDefinitionRecord).order_by(AgentDefinitionRecord.created_at).all()
        out = [_as_dict(r) for r in rows]
    if served is None:
        return out
    return [d for d in out if d["served"] == served]


def forget(ref: str) -> bool:
    """Drop the row of a deleted agent (local id, Mistral id or former Mistral id)."""
    with _session() as db:
        row = _find_row(db, ref)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True


def spec_from_profile(prof: dict) -> dict[str, Any]:
    """What is kept of ``agent_call.profile`` in ``spec_json``."""
    return {k: prof.get(k) for k in ("instructions", "tools", "guardrails", "completion_args", "portable")}
