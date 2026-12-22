"""
Drift: a connected system changed under a promoted version (design §13).

**When.** On a schedule (``SYSTEMS_DISCOVERY_CRON``, UTC), before every
promotion (``refresh_for_definition``), on demand (``check``), and after a run
failed with an error naming an unknown table or column (``after_failure``).

**What changed.** Each verified, shadow or live version's manifest holds the
structure of every table its statements name, as it was when the version was
proved. Drift is the difference between that and the catalog now
(``fingerprints.diff``) — however many discoveries happened in between.

**Impact**, per change and per step that names the table:

| Change | Version |
|---|---|
| a table, or a field a statement names, is gone | ``blocked`` — the statement cannot run |
| breaking for a write: a written field changed type or lost allowed values, a new required field without a default on a written table | ``blocked`` |
| breaking for a read: a field a statement reads changed type, was narrowed or made required | ``at_risk`` — runs continue; a failure is attributed to drift |
| compatible (an added nullable field, a widened field, added allowed values), or breaking on a field no statement names | stays ``ok``; noted |

A blocked version starts no runs while ``BLOCK_ON_BREAKING_DRIFT`` is on (runs
already started finish); the drift-repair layer proposes a new version.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_SEVERITY = {"ok": 0, "at_risk": 1, "blocked": 2}
#: A run error that names a table or column the database does not have.
_SCHEMA_ERROR = re.compile(r"(column|relation|table)\s+\"?[\w.]+\"?\s+does not exist|no such (column|table)|"
                           r"UndefinedColumn|UndefinedTable|Unknown column|Invalid column name", re.I)


def _entities_now(connection: str, names: list[str]) -> dict[str, dict]:
    from app.systems import catalog

    return {e["name"].lower(): e for e in catalog.entities(connection, names)}


def classify(manifest: dict) -> dict:
    """The drift of one version against the catalog now:
    ``{"status": ok|at_risk|blocked, "changes": [{connection, entity, field?, change, class, effect, step?, reason}]}``."""
    from app.systems import fingerprints

    stored: dict = manifest.get("entities") or {}
    steps: dict = manifest.get("steps") or {}
    by_conn: dict[str, dict[str, dict]] = {}
    for key, shape in stored.items():
        conn, _, table = key.partition("/")
        by_conn.setdefault(conn, {})[table.lower()] = shape
    status, found = "ok", []
    for conn, old in by_conn.items():
        now = _entities_now(conn, sorted(old))
        new = {name: now.get(name) for name in old}
        changes = fingerprints.diff({k: v for k, v in old.items()},
                                    {k: v for k, v in new.items() if v is not None})
        for c in changes:
            table, field = c["entity"].lower(), (c.get("field") or "").lower()
            naming = [(sid, s) for sid, s in steps.items() if s.get("connection") == conn and
                      (table in (s.get("reads") or {}) or table in (s.get("writes") or {}))]
            effect, reason, step_id = "ok", "", None
            for sid, s in naming:
                reads, writes = s.get("reads") or {}, s.get("writes") or {}
                cols = set(reads.get(table) or []) | set(writes.get(table) or [])
                names_field = bool(field) and (field in cols or "*" in cols or field in (s.get("loose") or []))
                written = table in writes
                wcols = set(writes.get(table) or [])
                writes_field = bool(field) and (field in wcols or "*" in wcols)
                inserts = "insert" in set((s.get("actions") or {}).get(table) or [])
                if not field and c["change"] == "removed":
                    e, why = "blocked", f"table {table} is gone, and step {sid} names it"
                elif field and c["change"] == "removed" and names_field:
                    e, why = "blocked", f"{table}.{field} is gone, and step {sid} names it"
                elif c["class"] == "breaking" and written and (
                        writes_field or (c["change"] == "added" and inserts)):
                    e, why = "blocked", (f"step {sid} writes {table}, and {table}.{field} "
                                         f"{c.get('detail') or c['change']}")
                elif c["class"] == "breaking" and names_field:
                    e, why = "at_risk", f"step {sid} reads {table}.{field}, which {c.get('detail') or 'changed'}"
                else:
                    e, why = "ok", f"{table}{'.' + field if field else ''} {c.get('detail') or c['change']} " \
                                   f"(no statement of step {sid} depends on it)"
                if _SEVERITY[e] > _SEVERITY[effect] or not reason:
                    effect, reason, step_id = e, why, sid
            found.append({"connection": conn, "entity": table, **({"field": field} if field else {}),
                          "change": c["change"], "class": c["class"], "detail": c.get("detail") or "",
                          "effect": effect, "step": step_id, "reason": reason or f"{table} changed"})
            if _SEVERITY[effect] > _SEVERITY[status]:
                status = effect
    return {"status": status, "changes": found}


def evaluate_versions(connection: Optional[str] = None) -> list[dict]:
    """Re-classify every staged version (that uses ``connection``) and store the result."""
    from app.verification import promotion

    out = []
    for item in promotion.staged_versions():
        manifest = item["manifest"] or {}
        if connection and connection not in (manifest.get("connections") or {}) and \
                not any(k.startswith(f"{connection}/") for k in manifest.get("entities") or {}):
            continue
        result = classify(manifest)
        promotion.set_drift(item["workflow"], item["version"], result["status"],
                            {"changes": result["changes"], "checked_at": _utc().isoformat()}
                            if result["changes"] else None)
        if result["status"] != (item.get("drift_status") or "ok"):
            level = logging.WARNING if result["status"] != "ok" else logging.INFO
            logger.log(level, "Drift: %s v%s (%s) is now %s", item["workflow"], item["version"], item["stage"],
                       result["status"])
        out.append({"workflow": item["workflow"], "version": item["version"], "stage": item["stage"], **result})
    return out


def _utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def check(connection: str) -> dict:
    """Rediscover ``connection`` now and re-classify the versions that use it."""
    from app.gateway.connections import normalise_name
    from app.systems import discovery

    name = normalise_name(connection)
    found = discovery.discover(name)
    impact = evaluate_versions(name) if found.get("status") == "ok" else []
    return {"connection": name, "discovery": {k: found.get(k) for k in ("status", "entities", "error")},
            "changes": found.get("changes") or [], "versions": impact}


def refresh_for_definition(definition) -> list[dict]:
    """Before a promotion: rediscover each SQL connection the definition uses."""
    from app.gateway import connections as gw_connections
    from app.verification import effects

    out = []
    for name in effects.connections_used(definition):
        conn = gw_connections.get(name)
        if conn is not None and conn.adapter == "sql":
            try:
                out.append(check(name))
            except Exception as e:  # noqa: BLE001 — the gate reports what it can check
                logger.warning("Rediscovery of %s before promotion failed: %s", name, e)
    return out


def after_failure(workflow: str, version: Optional[int], error: str) -> None:
    """A run of a promoted version failed naming an unknown table or column: rediscover
    the connections its manifest uses (in the background)."""
    if version is None or not _SCHEMA_ERROR.search(error or ""):
        return
    from app.core.runtime import spawn
    from app.verification import promotion

    manifest = promotion.manifest_of(workflow, version) or {}
    for name in manifest.get("connections") or {}:
        spawn(asyncio.to_thread(check, name), name=f"drift:{name}")


# ── The schedule ──────────────────────────────────────────────────────────


def next_time(cron: str, after: datetime) -> Optional[datetime]:
    """The next UTC time for ``"minute hour * * *"`` (each field a number or ``*``)."""
    parts = (cron or "").split()
    if len(parts) != 5 or parts[2:] != ["*", "*", "*"]:
        return None
    minute, hour = parts[0], parts[1]
    try:
        m = None if minute == "*" else int(minute)
        h = None if hour == "*" else int(hour)
    except ValueError:
        return None
    probe = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 + 1):
        if (m is None or probe.minute == m) and (h is None or probe.hour == h):
            return probe
        probe += timedelta(minutes=1)
    return None


def _all_sql_connections() -> list[tuple[Optional[str], str]]:
    """(workspace, connection) for every discovered SQL system, in every workspace."""
    from app.auth.context import unscoped
    from app.database import SessionLocal
    from app.systems.models import SystemRecord

    with unscoped():
        db = SessionLocal()
        try:
            return [(r.workspace_id, r.connection) for r in
                    db.query(SystemRecord).filter(SystemRecord.kind == "sql").all()]
        finally:
            db.close()


def sweep() -> list[dict]:
    """Rediscover every discovered SQL connection, each in its own workspace."""
    from app.auth.context import use_workspace

    out = []
    for workspace_id, name in _all_sql_connections():
        try:
            with use_workspace(workspace_id):
                out.append(check(name))
        except Exception as e:  # noqa: BLE001 — one connection never stops the sweep
            logger.warning("Scheduled discovery of %s failed: %s", name, e)
    return out


async def scheduler() -> None:
    """Run ``sweep`` at each ``SYSTEMS_DISCOVERY_CRON`` time. Runs until cancelled."""
    from app.config import settings

    while True:
        cron = str(getattr(settings, "SYSTEMS_DISCOVERY_CRON", "") or "").strip()
        when = next_time(cron, _utc()) if cron else None
        if when is None:
            await asyncio.sleep(3600)   # off, or not understood: look again in an hour
            continue
        await asyncio.sleep(max(1.0, (when - _utc()).total_seconds()))
        if str(getattr(settings, "SYSTEMS_DISCOVERY_CRON", "") or "").strip() != cron:
            continue                     # changed while waiting
        try:
            results = await asyncio.to_thread(sweep)
            logger.info("Scheduled discovery: %d connection(s) checked", len(results))
        except Exception as e:  # noqa: BLE001
            logger.warning("Scheduled discovery failed: %s", e)
