"""
Matching prerequisites against what already exists — the vault, and the Tool
Service's environment — and settling the certain ones without asking.
"""

from __future__ import annotations

import asyncio
import logging
import re

from app.build_prereqs.models import PrereqItem

logger = logging.getLogger(__name__)

#: A candidate this good, and the only one, is certain enough to use unasked.
CERTAIN_SCORE = 0.8


async def attach_candidates(items: list[PrereqItem]) -> None:
    """Fill each vault item's ``candidates``."""
    from app.vault import store as vault

    def work() -> None:
        for item in items:
            if item.in_vault:
                item.candidates = vault.candidates(name=item.name, service=item.service,
                                                   label=item.label, kind=item.secret_kind)
    try:
        await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001 — no candidates is a usable answer
        logger.warning("Vault candidates unavailable: %s", e)


def _certain(item: PrereqItem) -> dict | None:
    usable = [c for c in item.candidates if c.get("usable")]
    exact = next((c for c in usable if c["score"] >= 1.0), None)
    if exact:
        return exact
    strong = [c for c in usable if c["score"] >= CERTAIN_SCORE]
    return strong[0] if len(strong) == 1 else None


async def auto_resolve(items: list[PrereqItem], *, use_vault: bool, env_fallback: bool) -> None:
    """Settle what needs no question: a certain vault match, or a name the Tool
    Service's environment already supplies."""
    for item in items:
        if item.settled or not item.in_vault:
            continue
        match = _certain(item) if use_vault else None
        if match:
            settle_vault(item, match["id"], match["name"], auto=True)
    pending = [i for i in items if i.in_vault and not i.settled]
    if not (pending and env_fallback):
        return
    from app.services.tool_resolver import tool_resolver

    status = await tool_resolver.secrets_status([i.name for i in pending]) or {}
    for item in pending:
        info = status.get(item.name) or {}
        if info.get("allowed") and info.get("set"):
            item.status, item.auto, item.secret_name = "environment", True, item.name


def settle_vault(item: PrereqItem, secret_id: str, secret_name: str, *, auto: bool = False) -> None:
    item.status, item.auto = "vault", auto
    item.secret_id, item.secret_name = secret_id, secret_name
    # The code reads the entry by its vault name, whatever the analysis called it.
    item.name = secret_name


def settle_unattended(items: list[PrereqItem]) -> None:
    """Nobody can be asked and the policy is to proceed: build without what is
    missing. A missing credential is deferred — the code is written to read it
    and reports a configuration error until it is added under that name. An
    integration goes through a connector that certainly serves it, else it is
    built as code; a database is deferred (connected later under its name)."""
    for item in items:
        if item.settled or item.category not in ("integration", "database"):
            continue
        if item.category == "integration":
            best = _certain_connector(item)
            if best:
                settle_connector(item, best["id"], best.get("name") or best["id"], auto=True)
            else:
                item.status = "code"
        else:
            item.status = "deferred"
    cascade(items)
    for item in items:
        if item.settled:
            continue
        if item.in_vault:
            item.status, item.secret_name = "deferred", item.name
        elif item.default:
            item.status, item.value = "answered", item.default
        else:
            item.status = "skipped"
            item.instruction = "Not provided; make a clearly stated, conservative assumption."


# ── Integrations and databases ───────────────────────────────────────────


def _words(text: str) -> set[str]:
    stop = {"api", "the", "a", "an", "of", "for", "and", "mcp", "server", "connector", "db",
            "database", "integration", "app", "system"}
    return {t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(t) > 1} - stop


def _score(want: set[str], have: str) -> float:
    have_words = _words(have)
    if not want or not have_words:
        return 0.0
    return round(len(want & have_words) / len(want), 2)


async def list_connectors() -> list[dict]:
    """Connectors usable for a build (active, not a document library). Never raises."""
    try:
        from app.services import connector_service

        payload = await connector_service.list_connectors()
        out = []
        for c in payload.get("items", []):
            if not c.get("id") or not c.get("active", True):
                continue
            if (c.get("name") or "").strip().lower() in connector_service._TOOL_EQUIVALENT_CONNECTORS:
                continue
            out.append(c)
        return out
    except Exception as e:  # noqa: BLE001 — no connectors is a usable answer
        logger.info("Connectors unavailable for the prerequisite check: %s", e)
        return []


def attach_integration_candidates(items: list[PrereqItem], connectors: list[dict]) -> None:
    """Fill each integration's ``connectors`` and each database's ``connections``."""
    by_id = {c["id"]: c for c in connectors}
    for item in items:
        if item.category != "integration":
            continue
        want = _words(f"{item.service} {item.label}")
        scored = []
        for c in connectors:
            text = f"{c.get('name')} {c.get('title')} {c.get('description')}"
            score = 1.0 if c["id"] == item.connector_id else _score(want, text)
            if score >= 0.5:
                scored.append({"id": c["id"], "name": c.get("name"), "title": c.get("title"),
                               "description": (c.get("description") or "")[:240],
                               "is_authenticated": bool(c.get("is_authenticated")),
                               "is_directory": bool(c.get("is_directory")), "match": score})
        scored.sort(key=lambda c: (-c["match"], not c["is_authenticated"], c["name"] or ""))
        item.connectors = scored[:5]
        if item.connector_id and item.connector_id not in by_id:
            item.connector_id = None        # the analysis named a connector that does not exist
    if not any(i.category == "database" for i in items):
        return
    try:
        from app.db_connections import store as databases

        connections = databases.list_connections()
    except Exception as e:  # noqa: BLE001
        logger.info("Database connections unavailable: %s", e)
        connections = []
    for item in items:
        if item.category != "database":
            continue
        want = _words(f"{item.name} {item.label} {' '.join(item.tables)}")
        scored = []
        for c in connections:
            if c["name"] == (item.connection_name or item.name):
                score = 1.0
            else:
                tables = {t.lower() for t in c.get("tables") or []}
                hit = (len({t.lower() for t in item.tables} & tables) / len(item.tables)
                       if item.tables else 0.0)
                score = round(max(_score(want, f"{c['name']} {c['label']} {c['database']} "
                                                f"{c['description']}"), hit), 2)
            if score >= 0.4:
                scored.append({"id": c["id"], "name": c["name"], "label": c["label"],
                               "engine": c["engine_label"], "database": c["database"],
                               "access": c["access"], "status": c["status"], "match": score})
        scored.sort(key=lambda c: (-c["match"], c["status"] != "ok", c["name"]))
        item.connections = scored[:5]


def _certain_connector(item: PrereqItem) -> dict | None:
    usable = [c for c in item.connectors if c.get("is_authenticated")]
    exact = next((c for c in usable if c["match"] >= 1.0), None)
    if exact:
        return exact
    strong = [c for c in usable if c["match"] >= CERTAIN_SCORE]
    return strong[0] if len(strong) == 1 else None


def auto_resolve_integrations(items: list[PrereqItem], *, step_connectors: dict[str, str]) -> None:
    """Settle what needs no question: an integration whose steps are already routed
    to an authenticated connector, or a database a connection of the same name
    serves. ``step_connectors``: capability id → connector id (workflow)."""
    for item in items:
        if item.settled:
            continue
        if item.category == "integration":
            routed = {step_connectors[u] for u in item.used_by if u in step_connectors}
            if len(routed) == 1:
                cid = routed.pop()
                match = next((c for c in item.connectors if c["id"] == cid), None)
                if match and match.get("is_authenticated"):
                    settle_connector(item, cid, match.get("name") or cid, auto=True)
        elif item.category == "database":
            exact = next((c for c in item.connections if c["match"] >= 1.0 and c["status"] == "ok"),
                         None)
            if exact:
                settle_database(item, exact["id"], exact["name"], auto=True)
            else:
                _link(item)
    cascade(items)


def _link(item: PrereqItem) -> None:
    """The System Catalog's linker (design §6.5): a database item names a business
    system ("ERP order management"); a connection that clearly serves it — by
    name, description and the tables the work names — is settled without
    asking, and the link kept for later builds. Access is not decided here: a
    read-only connection for work that writes is a plan-review blocker (E1),
    so the user sees what is missing next to the plan rather than a question."""
    from app.config import settings

    if not getattr(settings, "IR_COMPILER", False):
        return
    try:
        from app.db_connections import store as databases
        from app.systems import discovery, linking

        for conn in databases.list_connections():
            if conn.get("status") == "ok":
                try:
                    discovery.ensure(conn["name"])
                except Exception as e:  # noqa: BLE001 — linking still uses the table list
                    logger.info("Discovery of %s skipped: %s", conn["name"], e)
        decision = linking.decide(item.label or item.name, item.tables)
        if not decision.auto or not decision.connection:
            return
        entry = databases.find(decision.connection)
        if not entry or entry.get("status") != "ok":
            return
        linking.save(item.label or item.name, entry["name"], confirmed_by="linker",
                     confidence=decision.score, entities=item.tables,
                     evidence={"reason": decision.reason})
        settle_database(item, entry["id"], entry["name"], auto=True)
        item.instruction = (item.instruction + " " if item.instruction else "") + \
            f"Linked automatically: {decision.reason}"
    except Exception as e:  # noqa: BLE001 — the question is still asked
        logger.info("Linking %s skipped: %s", item.label or item.name, e)


def settle_connector(item: PrereqItem, connector_id: str, connector_name: str, *,
                     auto: bool = False) -> None:
    item.status, item.auto = "connector", auto
    item.connector_id, item.connector_name = connector_id, connector_name


def settle_database(item: PrereqItem, connection_id: str, connection_name: str, *,
                    auto: bool = False) -> None:
    item.status, item.auto = "database", auto
    item.connection_id, item.connection_name = connection_id, connection_name
    # Steps and tools address it by the connection's name.
    item.name = connection_name


def cascade(items: list[PrereqItem]) -> None:
    """A credential that only code calling an integration would need is not needed
    once that integration goes through a connector, or is done without. It is
    needed again if the user changes their mind (a later round)."""
    by_key = {i.key: i for i in items}
    for item in items:
        parent = by_key.get(item.integration) if item.integration else None
        if parent is None:
            continue
        if parent.status in ("connector", "skipped"):
            if item.status in ("pending", "deferred"):
                item.status = "not_needed"
        elif item.status == "not_needed":
            item.status = "pending"
