"""
Copies of a connection's database for tests (design §7.2).

A test that writes — a synthesis test of a code step, a verification run —
works on a copy, never on the user's system. A **copy set** (the run token's
``copy`` claim, ``CallContext.copy_id``) holds one copy per connection the run
needs; the gateway in ``copy`` mode swaps the connection's credential for the
copy's (``credential``).

Strategies:

``file_copy``       SQLite: the database file is copied with SQLite's online
                    backup (consistent while the source is in use) into
                    ``SYSTEMS_COPY_DIR``.
``template_clone``  PostgreSQL: needs ``SYSTEMS_COPY_SERVER_URL``, a PostgreSQL
                    server the platform owns (a user allowed to CREATE DATABASE).
                    The source is loaded once per workspace and source
                    fingerprint into a snapshot database
                    ``snap_<digest>_<connection>`` — tables,
                    keys, CHECK constraints and rows, sequences set past the
                    largest ids — and each copy is ``CREATE DATABASE copy_<id>
                    TEMPLATE snap_…``, which takes a moment however large the data.
``container_snapshot``  PostgreSQL, MySQL, MariaDB without a copy server:
                    the platform starts its own server from the engine's
                    official image (``SYSTEMS_COPY_DOCKER``), bound to
                    127.0.0.1 with a generated password, and copies there —
                    PostgreSQL as template clones, MySQL/MariaDB as a snapshot
                    database each copy is filled from (``INSERT … SELECT``).
``none``            no copy: a test falls back to ``simulate`` mode (writes
                    rolled back) on a non-production connection.

**Subsets.** A source with more rows than ``SYSTEMS_SNAPSHOT_MAX_ROWS`` is
copied as a subset (app/systems/subset.py): the rows the scenarios need, their
children one level down, a sample of each table (``SYSTEMS_SNAPSHOT_ROWS``),
and every row those reference, so foreign keys hold. The manifest says
``subset`` and ``truncated``.

Every copy is **masked**: fields the catalog classes as PII are rewritten with
the masking rules (same input, same output, so joins still work), business
keys and codes untouched. Copies expire after ``SYSTEMS_COPY_TTL_MINUTES`` and
are dropped at start-up and by :func:`purge_expired`.

The copy row stores where the copy is (a file path or a database name), never
a password: the copy server's URL lives in the environment only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from app.database import SessionLocal
from app.systems.models import CopyRecord

logger = logging.getLogger(__name__)


class CopyError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _copy_dir() -> Path:
    from app.config import settings

    if settings.SYSTEMS_COPY_DIR:
        path = Path(settings.SYSTEMS_COPY_DIR)
    else:
        url = str(settings.DATABASE_URL)
        base = Path(url.split("///", 1)[1]).parent if url.startswith("sqlite:///") else Path.cwd()
        path = base / "system_copies"
    path.mkdir(parents=True, exist_ok=True)
    return path


def strategy_for(url: str) -> str:
    from app.config import settings
    from app.db_connections import engines

    engine = engines.engine_of(url)
    if engine == "sqlite":
        return "file_copy"
    if engine == "postgresql" and settings.SYSTEMS_COPY_SERVER_URL:
        return "template_clone"
    if engine in _CONTAINER_IMAGES and settings.SYSTEMS_COPY_DOCKER:
        return "container_snapshot"
    return "none"


def _sqlite_path(url: str) -> str:
    from app.db_connections import engines

    path = engines._strip_flags(url).split("///", 1)[-1].split("?", 1)[0]
    if not path or path == ":memory:":
        raise CopyError("An in-memory SQLite database cannot be copied.")
    return path


# ── Masking a copy ────────────────────────────────────────────────────────


def _mask(engine, connection: str) -> int:
    """Rewrite PII fields in the copy. Returns the number of fields masked."""
    from sqlalchemy import text

    from app.auth.context import current_workspace_id
    from app.systems import catalog, masking

    salt = masking.workspace_salt(current_workspace_id())
    masked = 0
    with engine.begin() as conn:
        prep = conn.dialect.identifier_preparer
        for entity in catalog.entities(connection):
            if entity.get("kind") != "table":
                continue
            keys = set(entity.get("business_key") or []) | set(entity.get("primary_key") or [])
            pii = [f for f in entity.get("fields") or [] if f.get("pii") not in (None, "none")
                   and f["name"] not in keys]
            pk = entity.get("primary_key") or []
            if not pii or not pk:
                continue
            table = prep.quote(entity["name"])
            cols = ", ".join(prep.quote(c) for c in pk + [f["name"] for f in pii])
            rows = conn.execute(text(f"SELECT {cols} FROM {table}")).fetchall()
            sets = ", ".join(f"{prep.quote(f['name'])} = :v{i}" for i, f in enumerate(pii))
            where = " AND ".join(f"{prep.quote(c)} = :k{i}" for i, c in enumerate(pk))
            for row in rows:
                params = {f"k{i}": row[i] for i in range(len(pk))}
                for i, f in enumerate(pii):
                    value = row[len(pk) + i]
                    new = masking.mask_value(value, f["pii"], salt)
                    if isinstance(new, str) and f.get("max_length"):
                        new = new[: int(f["max_length"])]
                    params[f"v{i}"] = new
                conn.execute(text(f"UPDATE {table} SET {sets} WHERE {where}"), params)
            masked += len(pii)
    return masked


# ── file_copy (SQLite) ────────────────────────────────────────────────────


def _file_copy(url: str, copy_id: str) -> tuple[str, dict]:
    source = _sqlite_path(url)
    if not os.path.exists(source):
        raise CopyError("The SQLite database file does not exist.")
    target = str(_copy_dir() / f"copy_{copy_id}.db")
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        rows = 0
        tables = [r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                            "AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            rows += int(dst.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
    finally:
        dst.close()
        src.close()
    return target, {"tables": len(tables), "rows": rows}


# ── template_clone (PostgreSQL) ───────────────────────────────────────────


#: Official images for container_snapshot, by engine (overridable in settings).
_CONTAINER_IMAGES = {"postgresql": ("SYSTEMS_COPY_IMAGE_POSTGRES", 5432),
                     "mysql": ("SYSTEMS_COPY_IMAGE_MYSQL", 3306),
                     "mariadb": ("SYSTEMS_COPY_IMAGE_MARIADB", 3306)}


def _copy_server_url() -> str:
    """SYSTEMS_COPY_SERVER_URL: the PostgreSQL server template clones go to."""
    from app.config import settings

    return settings.SYSTEMS_COPY_SERVER_URL


def _server_url(database: str, server: Optional[str] = None) -> str:
    from sqlalchemy.engine import make_url

    return make_url(server or _copy_server_url()).set(database=database).render_as_string(hide_password=False)


def _admin_engine(server: Optional[str] = None):
    from sqlalchemy import create_engine

    return create_engine(server or _copy_server_url(), isolation_level="AUTOCOMMIT", pool_pre_ping=True)


# ── container_snapshot: a copy server the platform runs itself ───────────

#: ``docker`` is run through this (a test replaces it).
def _docker(*args: str, timeout: float = 120) -> str:
    import subprocess

    from app.config import settings

    done = subprocess.run([settings.SYSTEMS_COPY_DOCKER_BIN or "docker", *args], capture_output=True,
                          text=True, timeout=timeout)
    if done.returncode != 0:
        raise CopyError(f"docker {args[0]} failed: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout.strip()


_CONTAINER_LOCK = threading.Lock()


def _container_state_file(engine: str) -> Path:
    return _copy_dir() / f"container_{engine}.json"


def container_server(engine: str) -> str:
    """The URL of the platform's own copy server for ``engine``, started when
    it is not running. Bound to 127.0.0.1 on a port Docker picks; its password
    is generated once and kept beside the copies (owner-only file)."""
    import secrets
    import time

    from sqlalchemy import create_engine, text

    from app.config import settings

    if engine not in _CONTAINER_IMAGES:
        raise CopyError(f"No container image for {engine} copies.")
    setting, port = _CONTAINER_IMAGES[engine]
    image = str(getattr(settings, setting))
    name = f"platform-copies-{engine}"
    with _CONTAINER_LOCK:
        state_file = _container_state_file(engine)
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
        running = _docker("ps", "-q", "--filter", f"name=^{name}$")
        if not running:
            if _docker("ps", "-aq", "--filter", f"name=^{name}$"):
                _docker("rm", "-f", name)
            state = {"password": secrets.token_urlsafe(24), "image": image}
            env = (["-e", f"POSTGRES_PASSWORD={state['password']}"] if engine == "postgresql"
                   else ["-e", f"MYSQL_ROOT_PASSWORD={state['password']}"] if engine == "mysql"
                   else ["-e", f"MARIADB_ROOT_PASSWORD={state['password']}"])
            _docker("run", "-d", "--name", name, "--label", "platform=copies", "-p", f"127.0.0.1::{port}",
                    *env, image, timeout=600)
            state_file.write_text(json.dumps(state), encoding="utf-8")
            try:
                os.chmod(state_file, 0o600)
            except OSError:
                pass
        mapped = _docker("port", name, f"{port}/tcp").splitlines()[0].rsplit(":", 1)[-1]
        if engine == "postgresql":
            url = f"postgresql+psycopg2://postgres:{state['password']}@127.0.0.1:{mapped}/postgres"
        else:
            url = f"mysql+pymysql://root:{state['password']}@127.0.0.1:{mapped}/mysql"
        if not state.get("ready"):
            deadline = time.monotonic() + float(settings.SYSTEMS_COPY_DOCKER_START_SECONDS)
            last = ""
            while time.monotonic() < deadline:
                try:
                    probe = create_engine(url)
                    with probe.connect() as c:
                        c.execute(text("SELECT 1"))
                    probe.dispose()
                    state["ready"] = True
                    state_file.write_text(json.dumps(state), encoding="utf-8")
                    break
                except Exception as e:  # noqa: BLE001 — still starting
                    last = f"{type(e).__name__}: {e}"
                    time.sleep(1)
            else:
                raise CopyError(f"The copy server container {name} did not accept connections: {last[:200]}")
        return url


def _snapshot_name(conn, fingerprint: str) -> str:
    """One snapshot per workspace, connection and schema. Two workspaces may give
    their connections the same name, over databases with the same tables: the
    digest keeps one's rows out of the other's copies. At most 44 characters,
    what ``_load_snapshot`` keeps of it when it names a subset."""
    import hashlib

    identity = "|".join((conn.workspace_id or "", conn.name, fingerprint or "unknown"))
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    return f"snap_{digest}_{re.sub(r'[^a-z0-9_]', '_', conn.name.lower())[:26]}"


#: Snapshot builds and clones in this process, one at a time per snapshot: scenarios
#: verified in parallel all want the same snapshot, and PostgreSQL refuses to clone
#: a template another session is connected to.
_SNAPSHOT_LOCKS: dict[str, "threading.Lock"] = {}
_LOCKS_GUARD = threading.Lock()


def _snapshot_lock(snapshot: str) -> "threading.Lock":
    with _LOCKS_GUARD:
        return _SNAPSHOT_LOCKS.setdefault(snapshot, threading.Lock())


def _quote(kind: str, name: str) -> str:
    return f"`{name}`" if kind != "postgresql" else f'"{name}"'


def _database_exists(conn, kind: str, name: str) -> bool:
    from sqlalchemy import text

    if kind == "postgresql":
        return bool(conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar())
    return bool(conn.execute(text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :n"),
                             {"n": name}).scalar())


def _reflect(source_engine, schema: Optional[str], allowed: Optional[list]):
    from sqlalchemy import MetaData

    meta = MetaData()
    meta.reflect(bind=source_engine, schema=schema, only=allowed or None, views=False)
    for table in meta.tables.values():
        table.schema = None
        for column in table.columns:
            arg = getattr(column.server_default, "arg", None)
            default = str(getattr(arg, "text", arg)) if arg is not None else ""
            if "nextval(" in default:
                column.server_default = None
                column.autoincrement = True
    return meta


def _source_total(source_engine, meta) -> int:
    from sqlalchemy import func, select

    total = 0
    with source_engine.connect() as src:
        for table in meta.sorted_tables:
            total += int(src.execute(select(func.count()).select_from(table)).scalar() or 0)
    return total


def _write_rows(source_engine, meta, dst, kind: str, subset_rows: Optional[dict]) -> int:
    """Every row (or ``subset_rows``) into the open target transaction ``dst``."""
    from sqlalchemy import select, text

    written = 0
    with source_engine.connect() as src:
        for table in meta.sorted_tables:
            if subset_rows is None:
                rows = [dict(r._mapping) for r in src.execute(select(table))]
            else:
                rows = subset_rows.get(table.name) or []
            for i in range(0, len(rows), 1000):
                dst.execute(table.insert(), rows[i:i + 1000])
            written += len(rows)
            if kind != "postgresql":
                continue   # MySQL/MariaDB move AUTO_INCREMENT past explicit ids themselves
            for column in table.primary_key.columns:
                if column.autoincrement is True or str(column.type).upper().startswith(("INTEGER", "BIGINT")):
                    dst.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('\"{table.name}\"', '{column.name}'), "
                        f"COALESCE((SELECT MAX(\"{column.name}\") FROM \"{table.name}\"), 0) + 1, false) "
                        f"WHERE pg_get_serial_sequence('\"{table.name}\"', '{column.name}') IS NOT NULL"))
    return written


def _required_tag(required: Optional[dict]) -> str:
    import hashlib

    if not required:
        return ""
    return hashlib.sha256(json.dumps(required, sort_keys=True, default=str).encode()).hexdigest()[:6]


def _load_snapshot(source_engine, snapshot: str, schema: Optional[str], allowed: Optional[list],
                   max_rows: int, *, server: Optional[str] = None, kind: str = "postgresql",
                   required: Optional[dict] = None) -> dict:
    """Create database ``snapshot`` on the copy server holding the source's
    tables and rows — or, past ``max_rows``, a subset (app/systems/subset.py).
    Returns the manifest, with ``name`` the snapshot actually used (a subset
    made for particular scenarios has its own name).

    Built under a temporary name and renamed when complete, so a snapshot that
    exists is always whole — another process never clones a half-loaded one.
    MySQL cannot rename a database, so there the snapshot is built in place and
    marked whole by a ``_snapshot_complete`` table."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from app.config import settings
    from app.systems import subset as subsets

    admin = _admin_engine(server)
    q = lambda n: _quote(kind, n)  # noqa: E731
    try:
        with admin.connect() as conn:
            if _snapshot_whole(conn, kind, snapshot, server):
                return {"reused": True, "name": snapshot}
        meta = _reflect(source_engine, schema, allowed)
        total = _source_total(source_engine, meta)
        chosen = None
        name = snapshot
        if total > max_rows:
            name = f"{snapshot[:44]}_s{_required_tag(required) or 'all'}"
            with admin.connect() as conn:
                if _snapshot_whole(conn, kind, name, server):
                    return {"reused": True, "name": name, "subset": True}
            chosen = subsets.build(source_engine, meta, per_table=int(settings.SYSTEMS_SNAPSHOT_ROWS),
                                   max_rows=max_rows, required=required)
        building = f"{name[:40]}_b{uuid.uuid4().hex[:8]}" if kind == "postgresql" else name
        with admin.connect() as conn:
            if kind != "postgresql":
                conn.execute(text(f"DROP DATABASE IF EXISTS {q(building)}"))
            conn.execute(text(f"CREATE DATABASE {q(building)}"))
        target = create_engine(_server_url(building, server), poolclass=NullPool)
        try:
            meta.create_all(target)
            with target.begin() as dst:
                written = _write_rows(source_engine, meta, dst, kind, chosen["rows"] if chosen else None)
                if kind != "postgresql":
                    dst.execute(text("CREATE TABLE _snapshot_complete (done INT)"))
        except Exception:
            target.dispose()
            with admin.connect() as conn:
                conn.execute(text(f"DROP DATABASE IF EXISTS {q(building)}"))
            raise
        target.dispose()
        if kind == "postgresql":
            with admin.connect() as conn:
                try:
                    conn.execute(text(f'ALTER DATABASE "{building}" RENAME TO "{name}"'))
                except Exception:  # noqa: BLE001 — another process finished the same snapshot first
                    conn.execute(text(f'DROP DATABASE IF EXISTS "{building}"'))
                    return {"reused": True, "name": name}
        manifest = {"tables": len(meta.tables), "rows": written, "source_rows": total, "name": name}
        if chosen is not None:
            manifest.update(subset=True, truncated=chosen["truncated"], counts=chosen["counts"])
        return manifest
    finally:
        admin.dispose()


def _snapshot_whole(conn, kind: str, name: str, server: Optional[str]) -> bool:
    if not _database_exists(conn, kind, name):
        return False
    if kind == "postgresql":
        return True
    from sqlalchemy import text

    return bool(conn.execute(text("SELECT 1 FROM information_schema.tables WHERE table_schema = :s "
                                  "AND table_name = '_snapshot_complete'"), {"s": name}).scalar())


def _template_clone(conn, url: str, copy_id: str, fingerprint: str, *, server: Optional[str] = None,
                    kind: str = "postgresql", required: Optional[dict] = None) -> tuple[str, dict]:
    from sqlalchemy import text

    from app.config import settings
    from app.gateway import adapters

    source_engine = adapters.get("sql")._engine(conn, url)
    snapshot = _snapshot_name(conn, fingerprint)
    target = f"copy_{copy_id}"
    with _snapshot_lock(snapshot):
        manifest = _load_snapshot(source_engine, snapshot, str(conn.config.get("schema_name") or "") or None,
                                  conn.config.get("allowed_tables") or None,
                                  int(settings.SYSTEMS_SNAPSHOT_MAX_ROWS), server=server, kind=kind,
                                  required=required)
        used = manifest.get("name") or snapshot
        admin = _admin_engine(server)
        try:
            with admin.connect() as c:
                if kind == "postgresql":
                    c.execute(text(f'CREATE DATABASE "{target}" TEMPLATE "{used}"'))
                else:
                    _mysql_clone(c, used, target)
        finally:
            admin.dispose()
    return target, {**manifest, "snapshot": used}


def _mysql_clone(c, snapshot: str, target: str) -> None:
    """MySQL/MariaDB have no template databases: the copy's tables are made
    LIKE the snapshot's and filled with INSERT … SELECT on the same server."""
    from sqlalchemy import text

    tables = [r[0] for r in c.execute(text("SELECT table_name FROM information_schema.tables "
                                           "WHERE table_schema = :s AND table_type = 'BASE TABLE' "
                                           "AND table_name <> '_snapshot_complete'"), {"s": snapshot})]
    c.execute(text(f"CREATE DATABASE `{target}`"))
    c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for t in tables:
            c.execute(text(f"CREATE TABLE `{target}`.`{t}` LIKE `{snapshot}`.`{t}`"))
            c.execute(text(f"INSERT INTO `{target}`.`{t}` SELECT * FROM `{snapshot}`.`{t}`"))
    finally:
        c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


# ── Provisioning ──────────────────────────────────────────────────────────


def provision(connections: list[str], *, copy_set: Optional[str] = None, mask: bool = True,
              required: Optional[dict[str, dict]] = None) -> dict:
    """A copy of each connection, in one copy set. ``{"copy_set", "copies": [{connection,
    status, strategy, error}]}``. A connection that cannot be copied is reported, not raised.

    ``required``: ``{connection: {table: [{column: value}]}}`` — rows a subset
    copy must hold (the scenarios' records); ignored for a whole copy."""
    from app.auth.context import current_workspace_id
    from app.config import settings
    from app.gateway import connections as gw_connections
    from app.gateway import credentials
    from app.systems import discovery

    copy_set = copy_set or f"cs_{uuid.uuid4().hex[:16]}"
    results = []
    for name in dict.fromkeys(gw_connections.normalise_name(c) for c in connections):
        conn = gw_connections.get(name)
        row = CopyRecord(id=uuid.uuid4().hex, copy_set=copy_set, connection=name, strategy="none",
                         target="", status="preparing",
                         expires_at=_now() + timedelta(minutes=int(settings.SYSTEMS_COPY_TTL_MINUTES)))
        try:
            if conn is None:
                raise CopyError(f"No connection {name}.")
            secret, why = credentials.resolve(conn, workspace_id=current_workspace_id(), actor="verification")
            if secret is None:
                raise CopyError(f"{name} is not connected: {why}")
            url = secret.reveal()
            row.strategy = strategy_for(url)
            if row.strategy == "none":
                raise CopyError(f"{name} cannot be copied here: PostgreSQL needs SYSTEMS_COPY_SERVER_URL, "
                                "or SYSTEMS_COPY_DOCKER for PostgreSQL, MySQL and MariaDB; other engines "
                                "are not supported.")
            discovery.ensure(name)
            from app.systems import catalog

            fingerprint = (catalog.system(name) or {}).get("fingerprint") or ""
            wanted = (required or {}).get(name) or None
            if row.strategy == "file_copy":
                row.target, manifest = _file_copy(url, row.id)
            elif row.strategy == "container_snapshot":
                from app.db_connections import engines

                kind = engines.engine_of(url)
                server = container_server(kind)
                row.target, manifest = _template_clone(conn, url, row.id, fingerprint, server=server,
                                                       kind=kind, required=wanted)
                manifest["server"] = f"container:{kind}"
            else:
                row.target, manifest = _template_clone(conn, url, row.id, fingerprint, required=wanted)
            manifest["source_fingerprint"] = fingerprint
            if mask:
                from sqlalchemy import create_engine
                from sqlalchemy.pool import NullPool

                engine = create_engine(_copy_url(row), poolclass=NullPool)
                try:
                    manifest["masked_fields"] = _mask(engine, name)
                finally:
                    engine.dispose()
            row.manifest = json.dumps(manifest, default=str)
            row.status = "ready"
        except Exception as e:  # noqa: BLE001 — reported per connection
            row.status, row.error = "failed", f"{type(e).__name__}: {e}"[:1000]
            logger.warning("Copy of %s failed: %s", name, row.error)
        results.append({"connection": name, "status": row.status, "strategy": row.strategy,
                        "error": row.error, "id": row.id})
        db = SessionLocal()
        try:
            db.add(row)
            db.commit()
        finally:
            db.close()
    return {"copy_set": copy_set, "copies": results}


def _copy_url(row: CopyRecord) -> str:
    if row.strategy == "file_copy":
        return f"sqlite:///{row.target}"
    if row.strategy == "template_clone":
        return _server_url(row.target)
    if row.strategy == "container_snapshot":
        return _server_url(row.target, container_server(_container_kind(row)))
    raise CopyError(f"Copy {row.id} has no location.")


def _container_kind(row: CopyRecord) -> str:
    try:
        server = str(json.loads(row.manifest or "{}").get("server") or "")
    except ValueError:
        server = ""
    if server.startswith("container:"):
        return server.split(":", 1)[1]
    # Not provisioned far enough to record it: the target name gives no engine.
    raise CopyError(f"Copy {row.id} does not say which copy server holds it.")


def get(copy_set: str, connection: str) -> Optional[CopyRecord]:
    from app.gateway.connections import normalise_name

    db = SessionLocal()
    try:
        return db.query(CopyRecord).filter(CopyRecord.copy_set == copy_set,
                                           CopyRecord.connection == normalise_name(connection)).first()
    finally:
        db.close()


def credential(copy_set: Optional[str], conn):
    """The credential of ``conn``'s copy in ``copy_set``: ``(Secret, "")`` or ``(None, why)``."""
    from app.gateway.adapters.base import Secret

    if not copy_set:
        return None, "The run has no copy set."
    row = get(copy_set, conn.name)
    if row is None:
        return None, f"The run has no copy of {conn.name}."
    if row.status != "ready":
        return None, f"The copy of {conn.name} is {row.status}" + (f": {row.error}" if row.error else ".")
    if row.expires_at and row.expires_at < _now():
        return None, f"The copy of {conn.name} expired."
    return Secret(f"copy:{copy_set}:{conn.name}", _copy_url(row)), ""


def drop(copy_set: str) -> int:
    """Drop every copy in ``copy_set``. Returns how many."""
    db = SessionLocal()
    try:
        rows = db.query(CopyRecord).filter(CopyRecord.copy_set == copy_set,
                                           CopyRecord.status != "dropped").all()
        for row in rows:
            _drop_one(row)
        db.commit()
        return len(rows)
    finally:
        db.close()


def _drop_one(row: CopyRecord) -> None:
    from app.gateway import adapters

    sql = adapters.get("sql")
    if sql is not None:
        with sql._lock:
            gone = [sql._pools.pop(k) for k in list(sql._pools) if len(k) > 2 and k[2] == row.copy_set]
        for pool in gone:
            pool.engine.dispose()
    try:
        if row.strategy == "file_copy" and row.target:
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    os.remove(row.target + suffix)
                except FileNotFoundError:
                    pass
        elif row.strategy == "template_clone" and row.target:
            from sqlalchemy import text

            admin = _admin_engine()
            try:
                with admin.connect() as c:
                    c.execute(text(f'DROP DATABASE IF EXISTS "{row.target}" WITH (FORCE)'))
            finally:
                admin.dispose()
        elif row.strategy == "container_snapshot" and row.target:
            from sqlalchemy import text

            kind = _container_kind(row)
            admin = _admin_engine(container_server(kind))
            try:
                with admin.connect() as c:
                    c.execute(text(f'DROP DATABASE IF EXISTS "{row.target}" WITH (FORCE)' if kind == "postgresql"
                                   else f"DROP DATABASE IF EXISTS `{row.target}`"))
            finally:
                admin.dispose()
        row.status = "dropped"
    except Exception as e:  # noqa: BLE001 — retried by purge_expired
        row.error = f"drop failed: {type(e).__name__}: {e}"[:1000]
        logger.warning("Copy %s not dropped: %s", row.id, row.error)


def purge_expired() -> int:
    from app.auth.context import unscoped

    with unscoped():
        db = SessionLocal()
        try:
            rows = db.query(CopyRecord).filter(CopyRecord.status != "dropped",
                                               CopyRecord.expires_at < _now()).all()
            for row in rows:
                _drop_one(row)
            db.commit()
            return len(rows)
        finally:
            db.close()
