"""
Reading the catalog (design §6.9).

Entities come back as plain dicts — ``{"name", "kind", "fields": [...],
"primary_key", "unique_keys", "business_key", "relations", "checks",
"row_estimate", "description"}`` — with every person's correction applied.
"""

from __future__ import annotations

import json
from typing import Optional

from app.database import SessionLocal
from app.systems.models import EntityRecord, SampleRecord, SystemRecord


def _loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _norm(name: str) -> str:
    from app.gateway.connections import normalise_name

    return normalise_name(name)


def system(connection: str) -> Optional[dict]:
    db = SessionLocal()
    try:
        row = db.query(SystemRecord).filter(SystemRecord.connection == _norm(connection)).first()
        if row is None:
            return None
        return {"connection": row.connection, "kind": row.kind, "label": row.label,
                "description": row.description, "engine": row.engine, "timezone": row.timezone,
                "fingerprint": row.fingerprint, "discovery_status": row.discovery_status,
                "discovery_error": row.discovery_error,
                "discovered_at": row.discovered_at.isoformat() if row.discovered_at else None,
                "stats": _loads(row.stats, {})}
    finally:
        db.close()


def systems() -> list[dict]:
    db = SessionLocal()
    try:
        names = [r.connection for r in db.query(SystemRecord).order_by(SystemRecord.connection).all()]
    finally:
        db.close()
    return [s for s in (system(n) for n in names) if s]


def _apply(definition: dict, overrides: dict) -> dict:
    entity_over = overrides.get("_entity") or {}
    if entity_over.get("business_key"):
        definition["business_key"] = list(entity_over["business_key"])
    for field in definition.get("fields") or []:
        for key, value in (overrides.get(field.get("name")) or {}).items():
            field[key] = value
    return definition


def _entity(row: EntityRecord) -> dict:
    definition = _apply(_loads(row.definition, {}), _loads(row.overrides, {}))
    definition.update({"name": row.name, "kind": row.kind, "description": row.description,
                       "row_estimate": row.row_estimate, "fingerprint": row.fingerprint,
                       "connection": row.connection})
    return definition


def entities(connection: str, names: Optional[list] = None) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(EntityRecord).filter(EntityRecord.connection == _norm(connection))
        rows = q.order_by(EntityRecord.name).all()
    finally:
        db.close()
    if names:
        wanted = {str(n).lower() for n in names}
        rows = [r for r in rows if r.name.lower() in wanted]
    return [_entity(r) for r in rows]


def entity(connection: str, name: str) -> Optional[dict]:
    found = entities(connection, [name])
    return found[0] if found else None


def field(connection: str, entity_name: str, field_name: str) -> Optional[dict]:
    e = entity(connection, entity_name)
    if not e:
        return None
    return next((f for f in e.get("fields") or [] if f.get("name") == field_name), None)


def domain(connection: str, entity_name: str, field_name: str) -> Optional[dict]:
    f = field(connection, entity_name, field_name)
    return (f or {}).get("domain")


def samples(connection: str, entity_name: str) -> dict:
    db = SessionLocal()
    try:
        row = db.query(SampleRecord).filter(SampleRecord.connection == _norm(connection),
                                            SampleRecord.entity == entity_name).first()
        return {"rows": _loads(row.rows, []), "stats": _loads(row.stats, {})} if row else {"rows": [], "stats": {}}
    finally:
        db.close()


def correct_field(connection: str, entity_name: str, field_name: str, changes: dict) -> dict:
    """A person's correction of one field (``pii``, ``unit``, ``timezone``) or, with
    ``field_name == "_entity"``, of the entity (``business_key``). Kept across rediscovery."""
    from app.systems.masking import PII_CLASSES

    allowed = {"_entity": {"business_key"}}.get(field_name, {"pii", "unit", "timezone", "description"})
    clean = {k: v for k, v in (changes or {}).items() if k in allowed}
    if "pii" in clean and clean["pii"] not in PII_CLASSES:
        raise ValueError(f"pii must be one of {', '.join(PII_CLASSES)}.")
    if not clean:
        raise ValueError(f"Nothing to change; allowed: {', '.join(sorted(allowed))}.")
    db = SessionLocal()
    try:
        row = db.query(EntityRecord).filter(EntityRecord.connection == _norm(connection),
                                            EntityRecord.name == entity_name).first()
        if row is None:
            raise LookupError(f"No entity {entity_name} on {connection}.")
        names = {f.get("name") for f in _loads(row.definition, {}).get("fields") or []}
        if field_name != "_entity" and field_name not in names:
            raise LookupError(f"No field {entity_name}.{field_name}.")
        overrides = _loads(row.overrides, {})
        overrides.setdefault(field_name, {}).update(clean)
        row.overrides = json.dumps(overrides)
        db.commit()
        return _entity(row)
    finally:
        db.close()


def _field_line(f: dict) -> str:
    parts = [f"{f['name']} {f.get('type')}"]
    if f.get("max_length"):
        parts[0] += f"({f['max_length']})"
    if f.get("type") == "decimal" and f.get("precision") is not None:
        parts[0] += f"({f['precision']},{f.get('scale') or 0})"
    if not f.get("nullable"):
        parts.append("not null")
    d = f.get("domain") or {}
    if d.get("kind") == "enum":
        parts.append("one of " + "|".join(str(v) for v in d.get("values") or []))
    elif d.get("kind") == "range":
        lo = d.get("min")
        hi = d.get("max")
        parts.append(f"range {'(' if d.get('min_exclusive') else '['}{'' if lo is None else lo}, "
                     f"{'' if hi is None else hi}{')' if d.get('max_exclusive') else ']'}")
    if f.get("pii") not in (None, "none"):
        parts.append(f"pii:{f['pii']}")
    return " ".join(parts)


def describe_for_prompt(connection: str, names: Optional[list] = None, *, budget_chars: int = 8000) -> str:
    """The entities, deterministic and compact, the named ones first, within the budget."""
    found = entities(connection)
    wanted = [str(n).lower() for n in names or []]
    found.sort(key=lambda e: (e["name"].lower() not in wanted, e["name"]))
    lines: list[str] = []
    used = 0
    for e in found:
        rel = "; ".join(f"{','.join(r['from_fields'])} → {r['to_entity']}({','.join(r['to_fields'])})"
                        for r in e.get("relations") or [])
        block = [f"TABLE {e['name']} — key {', '.join(e.get('business_key') or e.get('primary_key') or [])}"
                 + (f"; refs {rel}" if rel else "")]
        block += [f"  {_field_line(f)}" for f in e.get("fields") or []]
        block += [f"  CHECK {c}" for c in e.get("checks") or []]
        text = "\n".join(block)
        if used + len(text) > budget_chars:
            lines.append(f"… {len(found) - len([ln for ln in lines if ln.startswith('TABLE')])} more tables")
            break
        lines.append(text)
        used += len(text) + 1
    return "\n".join(lines)


def fingerprints(connection: str, names: Optional[list] = None) -> dict[str, str]:
    return {f"{_norm(connection)}/{e['name']}": e.get("fingerprint") or "" for e in entities(connection, names)}
