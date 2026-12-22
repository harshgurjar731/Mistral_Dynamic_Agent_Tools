"""
Linking business systems to connections (design §6.5) and the access check (§6.6).

A request or process document names systems ("ERP order management"). The
linker scores every connection for each name:

* **existing link** — a link confirmed in this workspace: 1.0;
* **name** — how much of the name's meaningful words (and their expansions:
  O2C → order to cash) appear in the connection's name, label, description and
  entity names;
* **entities** — the share of the data entities the document says belong to
  that system (``customer_order_lines``, ``shipments`` …) that the connection
  has, compared in singular snake case.

The two signals combine as independent evidence: ``1 − (1 − 0.9·name)(1 − 0.9·entities)``,
so either one alone reaches at most 0.9 and both together more. A name is
linked without asking when the best score is at least ``SYSTEMS_LINK_AUTO``
(0.85) and beats the next candidate by ``SYSTEMS_LINK_MARGIN`` (0.15);
otherwise the build asks, listing the candidates first. Every link is stored
(``sys_links``) with who or what decided it, and later builds reuse it.

Embedding similarity (the design's third signal) is not used yet.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.database import SessionLocal
from app.systems.models import SystemLink

#: Words that do not identify a system.
_STOP = frozenset({"the", "a", "an", "of", "and", "for", "to", "in", "on", "system", "systems", "management",
                   "platform", "application", "app", "tool", "service", "services", "module", "db", "database",
                   "data", "store", "server", "prod", "production", "main", "core", "our", "internal"})
#: Expansions: a word on the left also counts as the words on the right.
_ALIASES = {
    "o2c": ("order", "cash"), "otc": ("order", "cash"), "p2p": ("procure", "pay", "purchase"),
    "erp": ("erp", "order", "enterprise"), "crm": ("customer", "crm", "relationship"),
    "wms": ("warehouse", "inventory"), "tms": ("transport", "shipment", "carrier"),
    "oms": ("order",), "hr": ("employee", "hr"), "hris": ("employee",), "gl": ("ledger", "finance"),
    "ar": ("receivable", "invoice"), "ap": ("payable",), "mes": ("manufacturing", "production"),
    "scm": ("supply", "chain"),
}


def business_key(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split())


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "shes", "ches", "xes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _words(text: str) -> list[str]:
    return [_singular(w) for w in re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "").lower())]


def _entity_key(name: str) -> str:
    return "_".join(_words(name))


def _meaningful(name: str) -> list[str]:
    return [w for w in _words(name) if w not in _STOP]


@dataclass
class Candidate:
    connection: str
    score: float
    name_score: float = 0.0
    entity_score: float = 0.0
    matched_entities: list = field(default_factory=list)
    linked_before: bool = False
    access: str = "read_only"
    named: int = 0

    def to_dict(self) -> dict:
        return {"connection": self.connection, "score": round(self.score, 3),
                "name_score": round(self.name_score, 3), "entity_score": round(self.entity_score, 3),
                "matched_entities": self.matched_entities, "linked_before": self.linked_before,
                "access": self.access}


@dataclass
class LinkDecision:
    business_system: str
    connection: Optional[str]
    auto: bool
    score: float
    candidates: list[Candidate]
    reason: str

    def to_dict(self) -> dict:
        return {"business_system": self.business_system, "connection": self.connection, "auto": self.auto,
                "score": round(self.score, 3), "reason": self.reason,
                "candidates": [c.to_dict() for c in self.candidates]}


def _connection_texts() -> list[tuple]:
    """(name, label, description, access, entity names) of every connection in the workspace."""
    from app.gateway import connections
    from app.systems import catalog

    out = []
    for conn in connections.list_connections():
        if conn.adapter != "sql":
            # An API or connector is known by its operations (get_shipment, create_claim).
            from app.gateway import operations

            ops = [o.name for o in operations.list_operations(conn.name)]
            out.append((conn.name, conn.label or "", conn.description or "", conn.access, ops))
            continue
        entity_names = [e["name"] for e in catalog.entities(conn.name)]
        if not entity_names:
            try:
                from app.db_connections import store

                info = store.find(conn.name) or {}
                entity_names = [str(t) for t in info.get("tables") or [] if t]
            except Exception:  # noqa: BLE001
                entity_names = []
        out.append((conn.name, conn.label or "", conn.description or "", conn.access, entity_names))
    return out


def _name_score(name: str, conn_name: str, label: str, description: str, entity_names: list[str]) -> float:
    wanted = _meaningful(name)
    if not wanted:
        return 0.0
    have = set(_words(f"{conn_name} {label} {description}")) | {w for e in entity_names for w in _words(e)}
    for word in list(have):
        have.update(_ALIASES.get(word, ()))
    hits = 0.0
    for word in wanted:
        if word in have or any(alias in have for alias in _ALIASES.get(word, ())):
            hits += 1
    return hits / len(wanted)


def _existing(key: str) -> dict[str, SystemLink]:
    db = SessionLocal()
    try:
        return {r.connection: r for r in db.query(SystemLink).filter(SystemLink.business_key == key).all()
                if r.confirmed_by}
    finally:
        db.close()


def candidates(business_system: str, entity_names: Optional[list] = None) -> list[Candidate]:
    key = business_key(business_system)
    previous = _existing(key)
    named = {_entity_key(e) for e in entity_names or [] if str(e).strip()}
    out: list[Candidate] = []
    for conn_name, label, description, access, conn_entities in _connection_texts():
        have = {_entity_key(e): e for e in conn_entities}
        matched = sorted(have[n] for n in named if n in have)
        entity_score = len(matched) / len(named) if named else 0.0
        name_score = _name_score(business_system, conn_name, label, description, conn_entities)
        score = 1 - (1 - 0.9 * name_score) * (1 - 0.9 * entity_score)
        linked = conn_name in previous
        if linked:
            score = 1.0
        out.append(Candidate(conn_name, score, name_score, entity_score, matched, linked, access, len(named)))
    out.sort(key=lambda c: (-c.score, c.connection))
    return out


def decide(business_system: str, entity_names: Optional[list] = None, *, auto_threshold: Optional[float] = None,
           margin: Optional[float] = None) -> LinkDecision:
    """Which connection serves ``business_system``; ``auto`` when no one needs to be asked."""
    from app.config import settings

    auto_threshold = float(settings.SYSTEMS_LINK_AUTO if auto_threshold is None else auto_threshold)
    margin = float(settings.SYSTEMS_LINK_MARGIN if margin is None else margin)
    found = candidates(business_system, entity_names)
    if not found:
        return LinkDecision(business_system, None, False, 0.0, [], "There are no connections to link it to.")
    best = found[0]
    runner_up = found[1].score if len(found) > 1 else 0.0
    if best.linked_before:
        return LinkDecision(business_system, best.connection, True, 1.0, found,
                            f"Linked to {best.connection} earlier.")
    if best.score >= auto_threshold and best.score - runner_up >= margin:
        why = []
        if best.entity_score:
            why.append(f"it has {len(best.matched_entities)} of the {best.named} tables the process names")
        if best.name_score:
            why.append(f"its name and description match {round(best.name_score * 100)}% of the system's name")
        return LinkDecision(business_system, best.connection, True, best.score, found,
                            f"{best.connection}: " + "; ".join(why) + ".")
    if best.score >= auto_threshold:
        return LinkDecision(business_system, None, False, best.score, found,
                            f"{best.connection} and {found[1].connection} match about equally well.")
    return LinkDecision(business_system, None, False, best.score, found,
                        f"No connection matches well enough (best: {best.connection}, "
                        f"{round(best.score * 100)}%).")


def save(business_system: str, connection: str, *, confirmed_by: str, confidence: float = 1.0,
         entities: Optional[list] = None, evidence: Optional[dict] = None) -> dict:
    from app.gateway.connections import normalise_name

    key = business_key(business_system)
    connection = normalise_name(connection)
    db = SessionLocal()
    try:
        row = db.query(SystemLink).filter(SystemLink.business_key == key,
                                          SystemLink.connection == connection).first()
        if row is None:
            row = SystemLink(id=uuid.uuid4().hex, business_system=business_system, business_key=key,
                             connection=connection)
            db.add(row)
        row.confidence = float(confidence)
        row.confirmed_by = confirmed_by
        row.confirmed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        row.entities = json.dumps(list(entities or []))
        row.evidence = json.dumps(evidence or {}, default=str)
        db.commit()
        return _row(row)
    finally:
        db.close()


def _row(row: SystemLink) -> dict:
    return {"id": row.id, "business_system": row.business_system, "connection": row.connection,
            "confidence": row.confidence, "confirmed_by": row.confirmed_by,
            "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            "entities": json.loads(row.entities or "[]")}


def links() -> list[dict]:
    db = SessionLocal()
    try:
        return [_row(r) for r in db.query(SystemLink).order_by(SystemLink.business_key).all()]
    finally:
        db.close()


def delete(link_id: str) -> bool:
    db = SessionLocal()
    try:
        n = db.query(SystemLink).filter(SystemLink.id == link_id).delete()
        db.commit()
        return bool(n)
    finally:
        db.close()


def linked(names: list[str]) -> dict[str, str]:
    """``{business system: connection}`` for names with a confirmed link."""
    out = {}
    for name in names:
        previous = _existing(business_key(name))
        if previous:
            out[name] = sorted(previous)[0]
    return out


# ── Access (§6.6) ─────────────────────────────────────────────────────────


def access_problem(connection: str, writes: list[str]) -> Optional[str]:
    """Why ``connection`` cannot take the plan's ``writes`` (entity names), or None."""
    from app.gateway import connections

    if not writes:
        return None
    conn = connections.get(connection)
    if conn is None:
        return f"There is no connection {connection}."
    if conn.access == "read_write":
        return None
    listed = ", ".join(sorted(set(writes)))
    return (f"The plan writes {listed} on {conn.name}, which is read-only. Make it read-write on the "
            f"Databases page, choose another connection, or remove the writes.")
