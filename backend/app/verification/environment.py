"""
The environment of one verification (design §11.2).

For every connection a workflow version uses:

* a **SQL database** that can be copied (SQLite; PostgreSQL with
  ``SYSTEMS_COPY_SERVER_URL``) runs in ``copy`` mode on a masked copy, one per
  scenario that writes, one shared by scenarios that only read;
* a SQL database that cannot be copied runs in ``simulate`` mode — reads on the
  real system, writes rolled back — when it is not production or
  ``VERIFY_READ_PRODUCTION`` allows it; otherwise it cannot be verified here,
  which the promotion gate reports;
* an **API or connector** connection runs in ``replay`` mode when its recording
  set has recordings, else ``simulate`` (outside effects are never made).

The plan says, per connection, the mode and why, so the report and the gate
can show it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ConnectionPlan:
    connection: str
    adapter: str
    uses: str                     # read | write
    mode: str                     # copy | replay | simulate | unverifiable
    reason: str = ""
    strategy: str = ""            # file_copy | template_clone | none

    def to_dict(self) -> dict:
        return {"connection": self.connection, "adapter": self.adapter, "uses": self.uses, "mode": self.mode,
                "reason": self.reason, "strategy": self.strategy}


@dataclass
class Plan:
    connections: list = field(default_factory=list)
    recording_set: Optional[str] = None

    @property
    def copied(self) -> list[str]:
        return [c.connection for c in self.connections if c.mode == "copy"]

    @property
    def modes(self) -> dict[str, str]:
        return {c.connection: ("simulate" if c.mode == "unverifiable" else c.mode) for c in self.connections}

    @property
    def default_sql_connection(self) -> Optional[str]:
        sql = [c.connection for c in self.connections if c.adapter == "sql"]
        return sql[0] if len(sql) == 1 else None

    def to_dict(self) -> dict:
        return {"connections": [c.to_dict() for c in self.connections], "recording_set": self.recording_set}


def recording_set_for(workflow: str) -> str:
    return f"verify:{workflow}"


def plan(definition, workflow: str, *, extra_connections: Optional[list] = None) -> Plan:
    """How each connection the version uses is verified."""
    from app.auth.context import current_workspace_id
    from app.config import settings
    from app.gateway import connections as gw_connections
    from app.gateway import credentials
    from app.systems import copies
    from app.verification import effects

    used = effects.connections_used(definition)
    for name in extra_connections or []:
        used.setdefault(gw_connections.normalise_name(name), "read")
    out = Plan(recording_set=recording_set_for(workflow))
    for name, uses in sorted(used.items()):
        conn = gw_connections.get(name)
        if conn is None:
            out.connections.append(ConnectionPlan(name, "unknown", uses, "unverifiable",
                                                  f"No connection {name}."))
            continue
        if conn.adapter == "sql":
            secret, why = credentials.resolve(conn, workspace_id=current_workspace_id(), actor="verification")
            strategy = copies.strategy_for(secret.reveal()) if secret is not None else "none"
            if strategy != "none":
                out.connections.append(ConnectionPlan(name, "sql", uses, "copy",
                                                      f"a masked copy ({strategy})", strategy))
            elif secret is None:
                out.connections.append(ConnectionPlan(name, "sql", uses, "unverifiable",
                                                      f"{name} is not connected: {why}"))
            elif conn.environment != "production" or settings.VERIFY_READ_PRODUCTION:
                out.connections.append(ConnectionPlan(
                    name, "sql", uses, "simulate",
                    "cannot be copied here (PostgreSQL needs SYSTEMS_COPY_SERVER_URL): reads the system, "
                    "writes rolled back"))
            else:
                out.connections.append(ConnectionPlan(
                    name, "sql", uses, "unverifiable",
                    "a production database that cannot be copied, and VERIFY_READ_PRODUCTION is off"))
            continue
        from app.gateway import recordings

        recorded = any(r["op_ref"].split(".", 1)[0] == name
                       for r in recordings.list_recordings(out.recording_set))
        if recorded:
            out.connections.append(ConnectionPlan(name, conn.adapter, uses, "replay",
                                                  f"recordings in {out.recording_set}"))
        else:
            out.connections.append(ConnectionPlan(name, conn.adapter, uses, "simulate",
                                                  "no recordings: reads and writes simulated"))
    return out


def provision(plan_: Plan, *, copy_set: Optional[str] = None,
              scenarios: Optional[list[dict]] = None) -> tuple[Optional[str], list[dict]]:
    """Copies of every copied connection, in one copy set. ``(copy_set, problems)``.
    ``scenarios``: their records are kept when a large database is copied as a subset."""
    from app.systems import copies
    from app.verification import scenarios as scenario_rules

    names = plan_.copied
    if not names:
        return None, []
    required = scenario_rules.required_rows(scenarios or [], names[0] if len(names) == 1 else None)
    made = copies.provision(names, copy_set=copy_set, required=required or None)
    problems = [{"connection": c["connection"], "error": c.get("error") or c.get("status")}
                for c in made["copies"] if c.get("status") != "ready"]
    return made["copy_set"], problems


def drop(copy_set: Optional[str]) -> None:
    if not copy_set:
        return
    from app.systems import copies

    try:
        copies.drop(copy_set)
    except Exception as e:  # noqa: BLE001 — purge_expired retries
        logger.warning("Could not drop copy set %s: %s", copy_set, e)


def copy_url(copy_set: str, connection: str) -> Optional[str]:
    """Where the copy is (an engine URL with the copy server's credential): verifier-only."""
    from app.gateway import connections as gw_connections
    from app.systems import copies

    conn = gw_connections.get(connection)
    if conn is None:
        return None
    secret, _ = copies.credential(copy_set, conn)
    return secret.reveal() if secret is not None else None


def schema_of(connection: str) -> Optional[str]:
    from app.gateway import connections as gw_connections

    conn = gw_connections.get(connection)
    if conn is None:
        return None
    return str((conn.config or {}).get("schema_name") or "") or None
