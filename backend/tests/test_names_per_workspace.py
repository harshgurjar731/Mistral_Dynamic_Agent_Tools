"""Names of vault entries, database connections and saved queries are unique in
their workspace: two workspaces may both have ORDERCASH, neither reaches the
other's, and a database made with the platform-wide index is migrated."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.auth import scoping
from app.auth.context import acting_for, current_workspace_id, unscoped, use_workspace
from app.db_connections import queries, store
from app.db_connections.models import DatabaseConnection
from app.gateway import connections as gateway_connections
from app.gateway import credentials, operations
from app.vault import store as vault_store

from tests._platform_db import create_tables, use_platform_db
from tests.test_vault import vault  # noqa: F401 — fixture

A, B, DEFAULT = "ws-a", "ws-b", "ws-default"
TABLES = ("vault_secrets", "database_connections", "database_queries")


@pytest.fixture
def platform(vault, monkeypatch):  # noqa: F811
    """One platform database for the vault, connections and gateway, scoping on."""
    from app.auth.setup import register_scoped_models

    create_tables(vault.kw["bind"])
    use_platform_db(monkeypatch, vault)
    register_scoped_models()
    scoping.set_default_workspace(DEFAULT)
    yield vault
    scoping.set_default_workspace(None)


@pytest.fixture
def order_db(tmp_path):
    """Makes a database file whose one order says which workspace it belongs to."""
    def make(owner: str) -> str:
        path = tmp_path / f"orders_{owner}.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, owner TEXT)")
        con.execute("INSERT INTO orders VALUES (1, ?)", (owner,))
        con.commit()
        con.close()
        return str(path)
    return make


def _connect(path):
    return store.create({"name": "ORDERCASH", "label": "Order_Cash", "engine": "sqlite", "database": path})


def _save_query():
    return queries.save(name_hint="get order", connection_name="ORDERCASH",
                        sql="SELECT owner FROM orders WHERE id = :id")


def _owner_read(name="dbq_get_order"):
    out = json.loads(queries.execute(name, {"id": 1}))
    assert out["status"] == "success", out
    return out["data"]["rows"][0]["owner"]


def _connect_in(order_db, *workspaces):
    for ws in workspaces:
        with use_workspace(ws):
            _connect(order_db(ws))
            assert _save_query()["name"] == "dbq_get_order"


# ── Two workspaces, one name ────────────────────────────────────────────────


def test_two_workspaces_connect_the_same_name_and_each_reads_its_own(platform, order_db):
    _connect_in(order_db, A, B)
    for ws in (A, B, A):   # again after B: nothing cached under the name alone
        with use_workspace(ws):
            assert [c["name"] for c in store.list_connections()] == ["ORDERCASH"]
            assert f"orders_{ws}" in store.url_for("ORDERCASH", consumer="test")
            assert f"orders_{ws}" in gateway_connections.get("ORDERCASH").config["database"]
            assert _owner_read() == ws


def test_both_run_modes_read_the_workspaces_own_database(platform, order_db, monkeypatch):
    from app.config import settings

    _connect_in(order_db, A, B)
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", False)
    for ws in (A, B):
        with use_workspace(ws):
            assert _owner_read() == ws


def test_removing_one_leaves_the_others(platform, order_db):
    _connect_in(order_db, A, B)
    with use_workspace(A):
        store.delete("ORDERCASH")
        assert queries.delete("dbq_get_order") and not queries.delete("dbq_get_order")
        assert vault_store.list_secrets() == []
    with use_workspace(B):
        assert _owner_read() == B


# ── A name already used in the workspace: said, not a 500 ───────────────────


def test_a_name_used_in_the_same_workspace_is_refused(platform, order_db):
    with use_workspace(A):
        _connect(order_db(A))
        with pytest.raises(store.DatabaseConnectionError, match="already exists"):
            _connect(order_db("again"))
        with pytest.raises(vault_store.VaultError, match="already exists"):
            vault_store.create_secret(name="ORDERCASH_URL", value="x" * 20)


def test_a_clash_only_the_database_sees_is_a_422(platform, order_db, monkeypatch):
    """Two requests at once both pass the check; the second save hits the index."""
    from app.routes import gateway_databases as routes

    monkeypatch.setattr(scoping, "name_taken", lambda *a: False)
    form = {"name": "ORDERCASH", "engine": "sqlite", "database": order_db(A)}
    with use_workspace(A):
        store.create(form)
        with pytest.raises(HTTPException) as vault_clash:
            asyncio.run(routes._call(store.create, form))
        assert vault_clash.value.status_code == 422
        # The connection's own row clashes: refused too, and its URL is not left in the vault.
        vault_store.delete_secret("ORDERCASH_URL")
        with pytest.raises(HTTPException) as row_clash:
            asyncio.run(routes._call(store.create, form))
        assert row_clash.value.status_code == 422 and "ORDERCASH" in row_clash.value.detail
        assert vault_store.list_secrets() == []


# ── Without a workspace: never a guess ──────────────────────────────────────


def test_without_a_workspace_the_default_workspaces_row_is_used(platform, order_db):
    _connect_in(order_db, A, DEFAULT)
    assert current_workspace_id() is None
    assert _owner_read() == DEFAULT
    assert "orders_ws-default" in store.url_for("ORDERCASH", consumer="test")
    queries.delete("dbq_get_order")
    store.delete("ORDERCASH")
    with use_workspace(A):
        assert _owner_read() == A


def test_without_a_workspace_an_ambiguous_name_gives_nothing(platform, order_db):
    _connect_in(order_db, A, B)
    assert store.find("ORDERCASH") is None and queries.get("dbq_get_order") is None
    assert store.url_for("ORDERCASH", consumer="test") is None
    assert vault_store.resolve(["ORDERCASH_URL"], consumer="test").problems == {"ORDERCASH_URL": "missing"}
    assert vault_store.status(["ORDERCASH_URL"])["ORDERCASH_URL"]["exists"] is False
    assert gateway_connections.get("ORDERCASH") is None and operations.resolve("dbq_get_order") is None
    with use_workspace(A):   # the failed lookup did not mark A's operation missing
        assert _owner_read() == A


def test_what_a_row_names_is_looked_up_beside_it(platform, order_db):
    """A's connection, read without a workspace, takes A's URL — not the entry
    of the same name in the Default workspace."""
    _connect_in(order_db, A)
    with use_workspace(DEFAULT):
        vault_store.create_secret(name="ORDERCASH_URL", kind="connection_string",
                                  value=f"sqlite:///{order_db(DEFAULT)}")
    assert "orders_ws-a" in store.url_for("ORDERCASH", consumer="test")
    assert _owner_read() == A
    conn = gateway_connections.get("ORDERCASH")
    secret, _ = credentials.resolve(conn, workspace_id=None, actor="test")
    assert "orders_ws-a" in secret.reveal()
    other = SimpleNamespace(name="ORDERCASH", secret_name="ORDERCASH_URL", workspace_id=DEFAULT)
    secret, _ = credentials.resolve(other, workspace_id=None, actor="test")
    assert "orders_ws-default" in secret.reveal()   # not A's cached value


def test_acting_for_fills_in_a_workspace_and_never_replaces_one():
    with unscoped(), acting_for(A):
        assert current_workspace_id() == A
    with use_workspace(B), acting_for(A):
        assert current_workspace_id() == B
    with acting_for(None):
        assert current_workspace_id() is None
    assert current_workspace_id() is None


def test_the_start_up_mirror_keeps_workspaces_apart(platform, order_db):
    _connect_in(order_db, A, B)
    with platform() as db:   # B's database is another engine; its operation is read as one
        db.query(DatabaseConnection).filter(DatabaseConnection.workspace_id == B).update({"engine": "mysql"})
        db.commit()
        assert operations._engine_of(db, "ORDERCASH", A) == "sqlite"
        assert operations._engine_of(db, "ORDERCASH", B) == "mysql"
    gateway_connections.migrate_legacy()
    for ws, engine in ((A, "sqlite"), (B, "mysql")):
        with use_workspace(ws):
            conn = gateway_connections.get("ORDERCASH")
            assert conn.config["engine"] == engine and f"orders_{ws}" in conn.config["database"]
            assert len(gateway_connections.list_connections()) == 1


def test_test_copies_of_two_workspaces_never_share_a_snapshot():
    from app.systems.copies import _snapshot_name

    def name(ws, conn="ORDERCASH", fingerprint="f" * 64):
        return _snapshot_name(SimpleNamespace(workspace_id=ws, name=conn), fingerprint)

    assert name(A) == name(A)
    long = "A" * 40
    names = [name(A), name(B), name(None), name(A, fingerprint="e" * 64), name(A, long), name(B, long)]
    # Still apart after _load_snapshot cuts a subset's name to 44 characters.
    assert len({n[:44] for n in names}) == len(names) and max(map(len, names)) <= 44


# ── The migration ───────────────────────────────────────────────────────────


@pytest.fixture
def old_db(tmp_path):
    """A database as the platform made it before: names unique across workspaces."""
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    create_tables(engine)
    import app.vault.models  # noqa: F401
    from app.database import Base

    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for table in TABLES:
            conn.execute(text(f'DROP INDEX "uq_{table}_workspace_name"'))
            conn.execute(text(f'DROP INDEX "ix_{table}_name"'))
            conn.execute(text(f'CREATE UNIQUE INDEX "ix_{table}_name" ON "{table}" (name)'))
    yield engine
    engine.dispose()


def _insert(engine, table, row_id, ws):
    extra = {"vault_secrets": {"label": "l", "kind": "api_key", "sensitive": 1, "tags": "[]",
                               "allowed_consumers": "[]", "ciphertext": "c", "version": 1, "disabled": 0,
                               "use_count": 0, "origin": "settings"},
             "database_connections": {"label": "l", "engine": "sqlite", "options": "{}", "access": "read_only",
                                      "secret_name": "S", "allowed_tables": "[]", "schema_snapshot": "[]",
                                      "status": "ok", "origin": "settings"},
             "database_queries": {"description": "", "connection_name": "C", "sql": "SELECT 1", "mode": "read",
                                  "input_schema": "{}", "output_schema": "{}", "returns": "many",
                                  "param_map": "{}", "max_rows": 5, "version": 1}}[table]
    row = {"id": row_id, "workspace_id": ws, "name": "ORDERCASH", **extra}
    with engine.begin() as conn:
        conn.execute(text(f'INSERT INTO "{table}" ({", ".join(row)}) VALUES ({", ".join(":" + k for k in row)})'),
                     row)


@pytest.mark.parametrize("table", TABLES)
def test_an_existing_database_is_migrated(old_db, table):
    _insert(old_db, table, "1", A)
    with pytest.raises(IntegrityError):   # the reported failure
        _insert(old_db, table, "2", B)

    assert table in scoping.ensure_names_per_workspace(old_db)
    _insert(old_db, table, "2", B)
    with pytest.raises(IntegrityError):
        _insert(old_db, table, "3", A)
    with old_db.connect() as conn:
        assert conn.execute(text(f'SELECT id, workspace_id FROM "{table}" ORDER BY id')).all() == \
            [("1", A), ("2", B)]
    assert scoping.ensure_names_per_workspace(old_db) == []   # nothing left to do


def test_a_half_done_migration_is_finished(old_db):
    """Stopped after the old index went: the next start makes the plain one."""
    with old_db.begin() as conn:
        conn.execute(text('CREATE UNIQUE INDEX "uq_vault_secrets_workspace_name" '
                          'ON "vault_secrets" (workspace_id, name)'))
        conn.execute(text('DROP INDEX "ix_vault_secrets_name"'))
    assert "vault_secrets" in scoping.ensure_names_per_workspace(old_db)
    assert {i["name"]: bool(i["unique"]) for i in inspect(old_db).get_indexes("vault_secrets")} == {
        "ix_vault_secrets_name": False, "ix_vault_secrets_workspace_id": False,
        "uq_vault_secrets_workspace_name": True}


def test_a_new_database_needs_no_migration(platform):
    assert scoping.ensure_names_per_workspace(platform.kw["bind"]) == []


def test_start_up_runs_the_migration(monkeypatch):
    from app.auth import setup
    from app.auth import store as auth_store

    ran = []
    monkeypatch.setattr("app.database.create_tables", lambda: None)
    monkeypatch.setattr(setup, "ensure_auth_columns", lambda: 0)
    for name in ("ensure_system_roles", "ensure_default_workspace", "ensure_bootstrap_admin", "purge_expired"):
        monkeypatch.setattr(auth_store, name, lambda: None)
    monkeypatch.setattr(scoping, "ensure_columns", lambda ws: ran.append("workspace column") or {})
    monkeypatch.setattr(scoping, "ensure_names_per_workspace", lambda: ran.append("names"))
    setup.prepare_auth()
    assert ran == ["workspace column", "names"]   # the rows have their workspace first
