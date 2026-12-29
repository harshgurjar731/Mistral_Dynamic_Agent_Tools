"""
Workspace isolation for the local database.

Tables whose rows belong to one workspace carry a ``workspace_id`` column and
are registered here. Two SQLAlchemy session events then do the rest, for every
session in the process (``app.database``'s and the workflow engine's own):

* ``do_orm_execute`` adds ``workspace_id = <current workspace>`` to every ORM
  SELECT, UPDATE and DELETE on a registered table — including ``Session.get``
  and ``query(...).delete()`` — so a store that knows nothing about workspaces
  still only ever sees its own workspace's rows.
* ``before_flush`` stamps new rows with the current workspace, or with the
  Default workspace when there is none (boot tasks, the worker process — both
  run on the platform key, which is the Default workspace's).

No current workspace (boot, a platform admin, ``context.unscoped()``) means no
filter: system code sees every row. Raw SQL (``text()``) is not filtered, so
the tables that are queried that way are shared by design (knowledge, process
templates) and are not registered.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

from sqlalchemy import event, inspect, text
from sqlalchemy.orm import Session, with_loader_criteria

from app.auth.context import current_workspace_id

logger = logging.getLogger(__name__)

_SCOPED: list[type] = []
_installed = False
_default_workspace_id: Optional[str] = None


def register(*models: type) -> None:
    for model in models:
        if model not in _SCOPED:
            if "workspace_id" not in model.__table__.columns:
                raise TypeError(f"{model.__name__} has no workspace_id column")
            _SCOPED.append(model)


def scoped_models() -> list[type]:
    return list(_SCOPED)


def set_default_workspace(workspace_id: Optional[str]) -> None:
    global _default_workspace_id
    _default_workspace_id = workspace_id


def default_workspace_id() -> Optional[str]:
    return _default_workspace_id


def _criteria(state) -> None:
    ws = current_workspace_id()
    if not ws or not _SCOPED:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    if state.is_select and (state.is_column_load or state.is_relationship_load):
        return
    if state.execution_options.get("skip_workspace_scope"):
        return
    state.statement = state.statement.options(*[
        with_loader_criteria(model, lambda cls: cls.workspace_id == ws, include_aliases=True)
        for model in _SCOPED
    ])


def _stamp(session: Session, flush_context, instances) -> None:
    if not _SCOPED:
        return
    ws = current_workspace_id() or _default_workspace_id
    if not ws:
        return
    scoped = tuple(_SCOPED)
    for obj in session.new:
        if isinstance(obj, scoped) and getattr(obj, "workspace_id", None) is None:
            obj.workspace_id = ws


def install() -> None:
    global _installed
    if _installed:
        return
    event.listen(Session, "do_orm_execute", _criteria)
    event.listen(Session, "before_flush", _stamp)
    _installed = True


# ── Names ───────────────────────────────────────────────────────────────────
#
# A name is unique in its workspace, so a lookup by name without a workspace
# may find several rows. It takes the Default workspace's (code that runs
# without one runs on the platform key), and otherwise none: guessing could
# hand one workspace's password or database to another.

def own_row(rows: Iterable[Any]) -> Optional[Any]:
    """The row a lookup by name means, out of every row it found."""
    rows = list(rows)
    if len(rows) <= 1:
        return rows[0] if rows else None
    ws = current_workspace_id() or _default_workspace_id
    mine = [r for r in rows if r.workspace_id == ws]
    if len(mine) == 1:
        return mine[0]
    logger.warning("%s '%s' exists in %d workspaces and none is current: not used",
                   type(rows[0]).__name__, getattr(rows[0], "name", "?"), len(rows))
    return None


def row_beside(rows: Iterable[Any], workspace_id: Optional[str]) -> Optional[Any]:
    """The row of ``workspace_id``: the one that belongs with another row already read."""
    rows = list(rows)
    same = [r for r in rows if r.workspace_id == workspace_id]
    if same:
        return same[0]
    return own_row(rows) if workspace_id is None else None


def find_named(db, model, name: str) -> Optional[Any]:
    return own_row(db.query(model).filter(model.name == name).all())


def by_name(rows: Iterable[Any]) -> dict[str, Any]:
    """``{name: row}``, one row per name (:func:`own_row`)."""
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row.name, []).append(row)
    picked = {name: own_row(found) for name, found in groups.items()}
    return {name: row for name, row in picked.items() if row is not None}


def owned_here(row: Any) -> bool:
    """Whether a new row would share ``row``'s workspace, and so clash with its name."""
    return row.workspace_id in (current_workspace_id() or _default_workspace_id, None)


def name_taken(db, model, name: str) -> bool:
    return any(owned_here(r) for r in db.query(model).filter(model.name == name).all())


# ── Migration ───────────────────────────────────────────────────────────────

def ensure_columns(default_workspace: Optional[str]) -> dict[str, int]:
    """Add ``workspace_id`` to registered tables that predate it and give
    every row without one to the Default workspace. Idempotent."""
    summary: dict[str, int] = {}
    seen: set[tuple[int, str]] = set()
    for model in _SCOPED:
        engine = _engine_for(model)
        table = model.__tablename__
        if engine is None or (id(engine), table) in seen:
            continue
        seen.add((id(engine), table))
        try:
            columns = {c["name"] for c in inspect(engine).get_columns(table)}
        except Exception:
            continue  # the table does not exist yet; create_all will make it right
        with engine.begin() as conn:
            if "workspace_id" not in columns:
                conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN workspace_id VARCHAR'))
                conn.execute(text(
                    f'CREATE INDEX IF NOT EXISTS "ix_{table}_workspace_id" ON "{table}" (workspace_id)'))
            if default_workspace:
                result = conn.execute(
                    text(f'UPDATE "{table}" SET workspace_id = :ws WHERE workspace_id IS NULL'),
                    {"ws": default_workspace},
                )
                if result.rowcount:
                    summary[table] = result.rowcount
    return summary


#: Tables whose names were first unique across the whole platform.
_NAMED_TABLES = ("vault_secrets", "database_connections", "database_queries")


def ensure_names_per_workspace(bind=None) -> list[str]:
    """Replace the platform-wide unique index on ``name`` with one on
    ``(workspace_id, name)``: with the old one a workspace could not use a name
    another had taken, and could not see why. Returns the tables changed.

    Idempotent, and safe when the API and the workers start together. The new
    index is made before the old one goes, so names are never unguarded; it
    cannot fail on existing rows, whose names were unique platform-wide. Run it
    after :func:`ensure_columns`, which gives every row its workspace."""
    from app.database import engine as main_engine

    engine = bind if bind is not None else main_engine
    if engine is None:
        return []
    changed: list[str] = []
    for table in _NAMED_TABLES:
        try:
            inspector = inspect(engine)
            if not inspector.has_table(table):
                continue   # create_all makes it right
            indexes = inspector.get_indexes(table)
            platform_wide = [i["name"] for i in indexes if i.get("unique") and i["column_names"] == ["name"]]
            statements = []
            if not any(i.get("unique") and i["column_names"] == ["workspace_id", "name"] for i in indexes):
                statements.append(f'CREATE UNIQUE INDEX IF NOT EXISTS "uq_{table}_workspace_name" '
                                  f'ON "{table}" (workspace_id, name)')
            statements += [f'DROP INDEX IF EXISTS "{name}"' for name in platform_wide]
            if not any(not i.get("unique") and i["column_names"] == ["name"] for i in indexes):
                statements.append(f'CREATE INDEX IF NOT EXISTS "ix_{table}_name" ON "{table}" (name)')
            if not statements:
                continue
            with engine.begin() as conn:
                for statement in statements:
                    conn.execute(text(statement))
            changed.append(table)
        except Exception as e:  # noqa: BLE001 — the app still starts; a clash is reported when it happens
            logger.error("Names in %s are still unique across workspaces: %s", table, e)
    if changed:
        logger.info("Names are now unique per workspace in: %s", ", ".join(changed))
    return changed


def count_rows(workspace_id: str) -> dict[str, int]:
    """Rows a workspace owns, per table — a workspace with data is not deleted."""
    out: dict[str, int] = {}
    seen: set[tuple[int, str]] = set()
    for model in _SCOPED:
        engine = _engine_for(model)
        table = model.__tablename__
        if engine is None or (id(engine), table) in seen:
            continue
        seen.add((id(engine), table))
        try:
            with engine.connect() as conn:
                n = conn.execute(text(f'SELECT COUNT(*) FROM "{table}" WHERE workspace_id = :ws'),
                                 {"ws": workspace_id}).scalar() or 0
        except Exception:
            n = 0
        if n:
            out[table] = int(n)
    return out


def _engine_for(model):
    from app.database import engine as main_engine

    if model.__module__ == "app.services.workflow_engine.engine":
        from app.services.workflow_engine import engine as wf_engine

        return getattr(wf_engine, "_engine", main_engine)
    return main_engine
