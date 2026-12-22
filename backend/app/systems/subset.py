"""
Partial copies of a large database (design §7.2.1, step 2 of a snapshot).

A database too large to copy whole (more rows than ``SYSTEMS_SNAPSHOT_MAX_ROWS``)
is copied as a **subset** that still satisfies every foreign key:

1. **Required rows** — the rows the scenarios need, given as
   ``{table: [{column: value, …}, …]}`` (each dict an equality match).
2. **Children of required rows** — one level down through foreign keys that
   point at a required row (a shipment's lines), so a scenario about a record
   sees its parts.
3. **A sample** of every table: up to ``SYSTEMS_SNAPSHOT_ROWS`` rows, the
   newest by primary key first (recent data is what workflows touch).
4. **Closure over foreign keys** — every row a selected row references is
   added, recursively, so the copy's constraints hold.

``SYSTEMS_SNAPSHOT_MAX_ROWS`` caps the total; when the closure would pass it,
sampling stops early and the result says ``truncated`` (required rows and
their parents are always kept: they come first).

Pure over SQLAlchemy: it reads a source engine and returns rows; the caller
writes them (``copies._load_snapshot``).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_BATCH = 500


def _key(table, row: dict) -> tuple:
    pk = [c.name for c in table.primary_key.columns]
    cols = pk or [c.name for c in table.columns]
    return tuple(repr(row.get(c)) for c in cols)


class Subset:
    """Rows chosen per table, without duplicates, in insertion order."""

    def __init__(self, cap: int):
        self.cap = cap
        self.rows: dict[str, dict[tuple, dict]] = {}
        self.truncated = False

    @property
    def total(self) -> int:
        return sum(len(v) for v in self.rows.values())

    def add(self, table, row: dict, *, force: bool = False) -> bool:
        """Add ``row``; False when it was there already or the cap stops it."""
        bucket = self.rows.setdefault(table.name, {})
        key = _key(table, row)
        if key in bucket:
            return False
        if not force and self.total >= self.cap:
            self.truncated = True
            return False
        bucket[key] = row
        return True


def _fetch(src, table, where_cols: list[str], values: list[tuple]) -> list[dict]:
    """Rows of ``table`` whose ``where_cols`` equal one of ``values``."""
    from sqlalchemy import and_, or_, select, tuple_

    out: list[dict] = []
    cols = [table.c[c] for c in where_cols]
    for i in range(0, len(values), _BATCH):
        chunk = values[i:i + _BATCH]
        if len(cols) == 1:
            cond = cols[0].in_([v[0] for v in chunk])
        else:
            try:
                cond = tuple_(*cols).in_(chunk)
            except Exception:  # noqa: BLE001 — engines without row values
                cond = or_(*[and_(*[c == v for c, v in zip(cols, vals)]) for vals in chunk])
        out += [dict(r._mapping) for r in src.execute(select(table).where(cond))]
    return out


def _sample(src, table, limit: int) -> list[dict]:
    from sqlalchemy import select

    query = select(table)
    pk = list(table.primary_key.columns)
    if pk:
        query = query.order_by(*[c.desc() for c in pk])
    return [dict(r._mapping) for r in src.execute(query.limit(limit))]


def _close(src, meta, chosen: Subset, start: list[tuple[Any, dict]]) -> None:
    """Add every row the rows in ``start`` reference, recursively (forced: a
    copy whose foreign keys do not hold cannot be loaded)."""
    pending = list(start)
    while pending:
        by_fk: dict[tuple, set] = {}
        for table, row in pending:
            for fk in table.foreign_key_constraints:
                parent = fk.referred_table
                if parent.name not in {t.name for t in meta.sorted_tables}:
                    continue
                local = [c.name for c in fk.columns]
                remote = [e.column.name for e in fk.elements]
                values = tuple(row.get(c) for c in local)
                if any(v is None for v in values):
                    continue
                by_fk.setdefault((parent.name, tuple(remote)), set()).add(values)
        pending = []
        tables = {t.name: t for t in meta.sorted_tables}
        for (parent_name, remote), values in by_fk.items():
            parent = tables[parent_name]
            known = {tuple(r.get(c) for c in remote) for r in chosen.rows.get(parent_name, {}).values()}
            wanted = [v for v in values if v not in known]
            for row in _fetch(src, parent, list(remote), wanted):
                if chosen.add(parent, row, force=True):
                    pending.append((parent, row))


def build(source_engine, meta, *, per_table: int, max_rows: int,
          required: Optional[dict[str, list[dict]]] = None) -> dict:
    """``{"rows": {table: [row, …]}, "truncated": bool, "counts": {table: n}}``."""
    tables = {t.name: t for t in meta.sorted_tables}
    chosen = Subset(max_rows)
    with source_engine.connect() as src:
        seeds: list[tuple[Any, dict]] = []
        for name, matches in (required or {}).items():
            table = tables.get(name)
            if table is None:
                continue
            for match in matches or []:
                cols = [c for c in match if c in table.c]
                if not cols:
                    continue
                for row in _fetch(src, table, cols, [tuple(match[c] for c in cols)]):
                    if chosen.add(table, row, force=True):
                        seeds.append((table, row))
        # Children of the required rows, one level down.
        for child in meta.sorted_tables:
            for fk in child.foreign_key_constraints:
                parent_name = fk.referred_table.name
                parents = [r for t, r in seeds if t.name == parent_name]
                if not parents:
                    continue
                local = [c.name for c in fk.columns]
                remote = [e.column.name for e in fk.elements]
                values = list({tuple(p.get(c) for c in remote) for p in parents})
                for row in _fetch(src, child, local, values)[:per_table]:
                    if chosen.add(child, row, force=True):
                        seeds.append((child, row))
        _close(src, meta, chosen, seeds)
        # A sample of every table, closed over its references as it goes.
        for table in meta.sorted_tables:
            if chosen.total >= max_rows:
                chosen.truncated = True
                break
            added = [(table, row) for row in _sample(src, table, per_table) if chosen.add(table, row)]
            _close(src, meta, chosen, added)
    rows = {name: list(bucket.values()) for name, bucket in chosen.rows.items()}
    return {"rows": rows, "truncated": chosen.truncated,
            "counts": {name: len(v) for name, v in rows.items()}}


__all__ = ["build", "Subset"]
