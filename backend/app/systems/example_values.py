"""
Example data holds only values the database allows.

The build invents example records — the example runs every activity is built
against (``ScenarioBlueprintLayer``), the run form's example — before anything
runs. A status the database does not have (``shipped`` where ``shipments``
allows ``departed`` / ``delivered``) then becomes an example every step is
built and tested on, and correct code fails it.

Which database field a record field is:

1. the source the database contract agreed for it (``SOURCES_KEY``:
   ``"shipments.shipment_status"``), else
2. a field of the same name in the step's own tables, else
3. the one field of that name in the connection, when every such field allows
   the same values.

Only fields whose catalog entry has an enum domain (a CHECK constraint, or
values the owner confirmed) are checked. Without a catalog nothing is.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Iterator, Optional

logger = logging.getLogger(__name__)

#: ``{record: {field path: (catalog ref, allowed values)}}``.
DomainMap = dict[str, dict[str, tuple[str, list]]]


# ── Walking a record by a field path ───────────────────────────────────────


def _tokens(path: str) -> list[str]:
    """``"[].lines[].status"`` → ``["[]", "lines", "[]", "status"]``."""
    out: list[str] = []
    for part in path.split("."):
        if not part:
            continue
        name = part
        lists = 0
        while name.endswith("[]"):
            name, lists = name[:-2], lists + 1
        if name:
            out.append(name)
        out += ["[]"] * lists
    return out


def values_at(value: Any, path: str) -> Iterator[tuple[str, Any]]:
    """``(concrete path, value)`` for every value ``path`` reaches in ``value``:
    ``lines[].status`` → ``lines[0].status``, ``lines[1].status`` …"""

    def walk(node: Any, tokens: list[str], where: str) -> Iterator[tuple[str, Any]]:
        if not tokens:
            yield where, node
            return
        head, rest = tokens[0], tokens[1:]
        if head == "[]":
            if isinstance(node, list):
                for i, item in enumerate(node):
                    yield from walk(item, rest, f"{where}[{i}]")
            return
        if isinstance(node, dict) and head in node:
            yield from walk(node[head], rest, f"{where}.{head}" if where else head)

    yield from walk(value, _tokens(path), "")


# ── Which database field a record field is ────────────────────────────────


def _enum(field: Optional[dict]) -> Optional[list]:
    domain = (field or {}).get("domain") or {}
    if domain.get("kind") != "enum":
        return None
    values = [v for v in domain.get("values") or [] if v is not None]
    return values or None


class _Fields:
    """Catalog fields of the connections the records touch, loaded once."""

    def __init__(self, load: Callable[[str], Optional[list[dict]]]):
        self._load = load
        self._cache: dict[str, dict[str, dict]] = {}

    def entities(self, connection: str) -> dict[str, dict]:
        if connection not in self._cache:
            try:
                rows = self._load(connection) or []
            except Exception as e:  # noqa: BLE001 — no catalog: nothing is checked
                logger.info("No catalog for %s: %s", connection, e)
                rows = []
            self._cache[connection] = {str(e.get("name") or "").lower(): e for e in rows}
        return self._cache[connection]

    def field(self, connection: str, table: str, name: str) -> Optional[dict]:
        ent = self.entities(connection).get(table.lower().split(".")[-1])
        return next((f for f in (ent or {}).get("fields") or [] if f.get("name") == name), None)

    def by_name(self, connection: str, tables: list[str], name: str) -> Optional[tuple[str, dict]]:
        for table in tables:
            f = self.field(connection, table, name)
            if f is not None:
                return self.entities(connection)[table.lower().split(".")[-1]]["name"], f
        found = [(e["name"], f) for e in self.entities(connection).values()
                 for f in e.get("fields") or [] if f.get("name") == name]
        if found and len({str(f.get("domain")) for _, f in found}) == 1:
            return found[0]
        return None


def domain_map(records: dict[str, dict], targets: dict[str, dict], *,
               sources: Optional[dict] = None, tables: Optional[dict] = None,
               load: Optional[Callable[[str], Optional[list[dict]]]] = None) -> DomainMap:
    """The allowed values of every record field that is an enum database field.

    ``records``: ``{name: {"schema": …}}`` (the data contract's records);
    ``targets``: ``{name: {"produced_by", "read_by", "connections"}}``
    (``database_contract_layer.targets``); ``sources``: ``SOURCES_KEY``;
    ``tables``: ``{capability id: [table, …]}`` (``DATABASE_TABLES_KEY``);
    ``load``: the catalog's entities of a connection (tests pass their own).
    """
    from app.layers.workflow.database_contract_layer import leaves

    if load is None:
        load = _catalog_entities
    fields = _Fields(load)
    sources = sources or {}
    tables = tables or {}
    out: DomainMap = {}
    for rec, t in targets.items():
        schema = (records.get(rec) or {}).get("schema")
        if not isinstance(schema, dict):
            continue
        step_tables = [tb for cid in [t.get("produced_by"), *(t.get("read_by") or [])] if cid
                       for tb in tables.get(cid) or []]
        agreed = sources.get(rec) or {}
        for path, _, _ in leaves(schema):
            source = str(agreed.get(path) or "").strip()
            if source.lower().startswith(("computed", "agent")):
                continue        # not a stored value: the step makes it
            name = path.split(".")[-1].replace("[]", "")
            for conn in t.get("connections") or []:
                found: Optional[tuple[str, dict]] = None
                parts = [p.strip().strip('"`[]') for p in source.split(".") if p.strip()]
                if len(parts) >= 2 and not source.lower().startswith("input"):
                    f = fields.field(conn, parts[-2], parts[-1])
                    found = (parts[-2], f) if f is not None else None
                if found is None:
                    found = fields.by_name(conn, step_tables, name)
                allowed = _enum(found[1]) if found else None
                if allowed:
                    out.setdefault(rec, {})[path] = (f"{conn}/{found[0]}.{found[1]['name']}", allowed)
                    break
    return out


def _catalog_entities(connection: str) -> Optional[list[dict]]:
    from app.systems import catalog

    system = catalog.system(connection)
    if not system or system.get("discovery_status") != "ok":
        return None
    return catalog.entities(connection)


# ── The check ──────────────────────────────────────────────────────────────


def problems(name: str, value: Any, domains: DomainMap) -> list[str]:
    """Values in record ``name`` that its database field does not allow."""
    out: list[str] = []
    for path, (ref, allowed) in (domains.get(name) or {}).items():
        for where, v in values_at(value, path):
            if v is None or v in allowed:
                continue
            hint = ""
            if isinstance(v, str):
                same = next((a for a in allowed if isinstance(a, str) and a.lower() == v.lower()), None)
                if same is not None:
                    hint = f" (the database spells it {same!r})"
            shown = ", ".join(repr(a) for a in allowed[:20])
            out.append(f"{name}.{where} is {v!r}, which {ref} does not allow{hint} — use one of: {shown}")
    return out


def for_context(ctx) -> DomainMap:
    """The domain map of the workflow being planned in ``ctx`` ({} without database
    steps or a catalog). Discovers a connection whose catalog is missing or old."""
    from app.build_prereqs.apply import DATABASE_TABLES_KEY
    from app.layers.workflow.data_contract_layer import contract_of
    from app.layers.workflow.database_contract_layer import SOURCES_KEY, targets

    contract = contract_of(ctx.workflow_spec) or {}
    found = targets(ctx)
    if not found:
        return {}
    for conn in {c for t in found.values() for c in t.get("connections") or []}:
        try:
            from app.systems import discovery

            discovery.ensure(conn)
        except Exception as e:  # noqa: BLE001 — checked against what the catalog has
            logger.info("Catalog of %s not refreshed: %s", conn, e)
    return domain_map(contract.get("records") or {}, found,
                      sources=ctx.metadata.get(SOURCES_KEY), tables=ctx.metadata.get(DATABASE_TABLES_KEY))


# ── Keys that name real records (the blueprint's run inputs) ───────────────

#: ``{record: {path: (connection, table, column)}}`` — run-input fields that name
#: a database record by one of its keys.
KeyMap = dict[str, dict[str, tuple[str, str, str]]]


def _is_key(entity: dict, column: str) -> bool:
    keys = [list(entity.get("primary_key") or []), list(entity.get("business_key") or []),
            *[list(u) for u in entity.get("unique_keys") or []]]
    # A one-column key: a column of a composite key alone does not name a row.
    return any(k == [column] for k in keys)


def key_map(records: dict[str, dict], targets: dict[str, dict], input_records: set, *,
            sources: Optional[dict] = None, tables: Optional[dict] = None,
            load: Optional[Callable[[str], Optional[list[dict]]]] = None) -> KeyMap:
    """The run-input fields that are a one-column key of a database table."""
    from app.layers.workflow.database_contract_layer import leaves

    fields = _Fields(load or _catalog_entities)
    sources = sources or {}
    tables = tables or {}
    out: KeyMap = {}
    for rec, t in targets.items():
        if rec not in input_records:
            continue
        schema = (records.get(rec) or {}).get("schema")
        if not isinstance(schema, dict):
            continue
        step_tables = [tb for cid in [t.get("produced_by"), *(t.get("read_by") or [])] if cid
                       for tb in tables.get(cid) or []]
        agreed = sources.get(rec) or {}
        for path, _, _ in leaves(schema):
            source = str(agreed.get(path) or "").strip()
            if source.lower().startswith(("computed", "agent", "input")):
                continue
            name = path.split(".")[-1].replace("[]", "")
            for conn in t.get("connections") or []:
                parts = [p.strip().strip('"`[]') for p in source.split(".") if p.strip()]
                found = None
                if len(parts) >= 2:
                    f = fields.field(conn, parts[-2], parts[-1])
                    found = (parts[-2], f) if f is not None else None
                if found is None:
                    found = fields.by_name(conn, step_tables, name)
                if not found:
                    continue
                table, field = found
                entity = fields.entities(conn).get(table.lower().split(".")[-1]) or {}
                if _is_key(entity, field["name"]):
                    out.setdefault(rec, {})[path] = (conn, entity.get("name") or table, field["name"])
                    break
    return out


def key_samples(keys: KeyMap, limit: int = 5,
                find: Optional[Callable[..., list]] = None) -> dict[str, dict[str, list]]:
    """Real values of each key (read live, masked values left out)."""
    if find is None:
        from app.systems.rows import find_rows as find
    out: dict[str, dict[str, list]] = {}
    for rec, paths in keys.items():
        for path, (conn, table, column) in paths.items():
            masked: set = set()
            try:
                rows = find(conn, table, limit=max(limit * 2, 8), masked_values=masked)
            except Exception as e:  # noqa: BLE001 — no samples: the check still runs
                logger.info("No sample of %s.%s: %s", table, column, e)
                continue
            seen: list = []
            for row in rows:
                v = row.get(column)
                if v is not None and v not in masked and v not in seen:
                    seen.append(v)
            if seen:
                out.setdefault(rec, {})[path] = seen[:limit]
    return out


def missing_keys(name: str, value: Any, keys: KeyMap, absent: set,
                 exists: Callable[[str, str, str, Any], bool],
                 samples: Optional[dict] = None) -> list[str]:
    """Key values in run-input record ``name`` that name no row. A path in ``absent``
    (``"record.path"``) is a run that tests a record that is not there."""
    out: list[str] = []
    for path, (conn, table, column) in (keys.get(name) or {}).items():
        if f"{name}.{path}" in absent:
            continue
        for where, v in values_at(value, path):
            if v is None or exists(conn, table, column, v):
                continue
            shown = ", ".join(repr(x) for x in ((samples or {}).get(name) or {}).get(path, [])[:5])
            out.append(f"{name}.{where} is {v!r}, which is not a {table}.{column} in the database"
                       + (f" — use one that exists ({shown})" if shown else "")
                       + f', or list "{name}.{path}" in "absent" when the run tests a record that is not there')
    return out


def live_exists(cache: Optional[dict] = None) -> Callable[[str, str, str, Any], bool]:
    """Whether a row has ``column = value`` (read live, once per value)."""
    from app.systems.rows import find_rows

    cache = {} if cache is None else cache

    def exists(conn: str, table: str, column: str, value: Any) -> bool:
        key = (conn, table, column, json.dumps(value, default=str))
        if key not in cache:
            try:
                cache[key] = bool(find_rows(conn, table, where={column: value}, limit=1))
            except Exception as e:  # noqa: BLE001 — not checkable: not reported
                logger.info("Key %s.%s not checked: %s", table, column, e)
                cache[key] = True
        return cache[key]

    return exists
