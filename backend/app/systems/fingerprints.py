"""
Fingerprints and diffs (design §6.8, §13.2).

``entity(e)`` hashes what a step depends on — fields (name, type, nullability,
domain) and keys — not samples or row counts, so data changing does not look
like the schema changing. A diff between two discoveries classes each change
``compatible`` (an added nullable field, an added enum value, a widened length)
or ``breaking`` (a removed field, a type change, a removed enum value, a
narrowed length, a field made required).
"""

from __future__ import annotations

import hashlib
import json


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def entity(e: dict) -> str:
    fields = sorted(({"name": f.get("name"), "type": f.get("type"), "nullable": bool(f.get("nullable")),
                      "max_length": f.get("max_length"), "precision": f.get("precision"),
                      "scale": f.get("scale"), "domain": f.get("domain")}
                     for f in e.get("fields") or []), key=lambda f: str(f["name"]))
    body = {"name": e.get("name"), "kind": e.get("kind"), "fields": fields,
            "primary_key": e.get("primary_key") or [], "unique_keys": sorted(e.get("unique_keys") or []),
            "relations": sorted((_canonical(r) for r in e.get("relations") or []))}
    return hashlib.sha256(_canonical(body).encode()).hexdigest()


def system(entity_prints: dict[str, str]) -> str:
    return hashlib.sha256(_canonical(sorted(entity_prints.items())).encode()).hexdigest()


def _field_change(old: dict, new: dict) -> tuple[str, str] | None:
    if old.get("type") != new.get("type"):
        return "breaking", f"type {old.get('type')} → {new.get('type')}"
    if bool(old.get("nullable")) and not bool(new.get("nullable")):
        return "breaking", "now required (NOT NULL)"
    if not bool(old.get("nullable")) and bool(new.get("nullable")):
        return "compatible", "now nullable"
    ol, nl = old.get("max_length"), new.get("max_length")
    if ol and nl and nl < ol:
        return "breaking", f"length narrowed {ol} → {nl}"
    if ol and nl and nl > ol:
        return "compatible", f"length widened {ol} → {nl}"
    od, nd = old.get("domain") or {}, new.get("domain") or {}
    if od.get("kind") == "enum" and nd.get("kind") == "enum":
        removed = [v for v in od.get("values") or [] if v not in (nd.get("values") or [])]
        added = [v for v in nd.get("values") or [] if v not in (od.get("values") or [])]
        if removed:
            return "breaking", f"allowed values removed: {', '.join(map(str, removed))}"
        if added:
            return "compatible", f"allowed values added: {', '.join(map(str, added))}"
    elif od != nd:
        return ("breaking" if nd else "compatible"), "value constraint changed"
    return None


def diff(old_entities: dict[str, dict], new_entities: dict[str, dict]) -> list[dict]:
    """``[{"entity", "field"?, "change", "class", "detail"}]`` between two discoveries."""
    changes: list[dict] = []
    for name in sorted(set(old_entities) | set(new_entities)):
        old, new = old_entities.get(name), new_entities.get(name)
        if old is None:
            changes.append({"entity": name, "change": "added", "class": "compatible", "detail": ""})
            continue
        if new is None:
            changes.append({"entity": name, "change": "removed", "class": "breaking", "detail": ""})
            continue
        of = {f["name"]: f for f in old.get("fields") or []}
        nf = {f["name"]: f for f in new.get("fields") or []}
        for field in sorted(set(of) | set(nf)):
            if field not in nf:
                changes.append({"entity": name, "field": field, "change": "removed", "class": "breaking",
                                "detail": ""})
            elif field not in of:
                required = not nf[field].get("nullable") and nf[field].get("default") is None
                changes.append({"entity": name, "field": field, "change": "added",
                                "class": "breaking" if required else "compatible",
                                "detail": "required, no default" if required else ""})
            else:
                found = _field_change(of[field], nf[field])
                if found:
                    changes.append({"entity": name, "field": field, "change": "changed", "class": found[0],
                                    "detail": found[1]})
    return changes
