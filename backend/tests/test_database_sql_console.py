"""The Databases page's SQL console: splitting scripts, running them safely, uploads.

Runs on temporary SQLite databases (the connection fixture from the integrations
tests); the splitter is also checked on PostgreSQL, MySQL and SQL Server syntax.
"""

from __future__ import annotations

import sqlite3

import pytest

from app.auth import permissions
from app.db_connections import console, scripts, store

from tests.test_integrations_and_databases import _connect, dbs  # noqa: F401 — fixture
from tests.test_build_prereqs import vault  # noqa: F401 — fixture


def _split(sql: str, engine: str = "postgresql"):
    statements, skipped = scripts.split(sql, engine, "t.sql")
    return statements, skipped


# ── Splitting ────────────────────────────────────────────────────────────────


def test_semicolons_inside_quotes_comments_and_dollar_bodies_do_not_split():
    sql = """-- header; not a statement
    INSERT INTO t VALUES ('a;b', 'it''s; ok', E'back\\'slash; too');
    CREATE FUNCTION f() RETURNS int AS $body$ BEGIN RETURN 1; END; $body$ LANGUAGE plpgsql;
    DO $$ BEGIN PERFORM 1; END $$;
    /* block; comment /* nested; */ still comment; */ SELECT 1;
    SELECT 2 -- trailing; comment
    """
    statements, _ = _split(sql)
    assert [s.sql.split()[0].upper() for s in statements] == ["INSERT", "CREATE", "DO", "SELECT", "SELECT"]
    assert statements[0].line == 2 and statements[1].line == 3


def test_copy_from_stdin_carries_its_data_and_psql_commands_are_skipped():
    sql = "--\n-- dump\n--\n\\restrict k1\nCOPY public.t (a, b) FROM stdin;\n1\tx;y\n2\tz\n\\.\nSELECT 1;\n"
    statements, skipped = _split(sql)
    assert statements[0].copy_data == "1\tx;y\n2\tz\n"
    assert statements[1].sql == "SELECT 1"
    assert skipped and skipped[0]["text"] == "\\restrict k1" and skipped[0]["line"] == 4


def test_mysql_delimiter_and_hash_comments_and_sql_server_go_batches():
    my, _ = _split("DELIMITER //\nCREATE PROCEDURE p() BEGIN SELECT 1; END //\nDELIMITER ;\n"
                   "# a; comment\nINSERT INTO t VALUES ('x\\';y');\n", "mysql")
    assert [s.sql[:16] for s in my] == ["CREATE PROCEDURE", "INSERT INTO t VA"]
    ms, _ = _split("CREATE TABLE a (x int);\nINSERT a VALUES (1);\nGO\nSELECT * FROM a\ngo 2\n", "mssql")
    assert len(ms) == 3 and ms[0].sql.endswith("VALUES (1);") and ms[1].line == 4


def test_classification_flags_what_destroys_data():
    plan = scripts.prepare([("t.sql", """
        BEGIN;
        DROP TABLE IF EXISTS old;
        DELETE FROM t;
        DELETE FROM t WHERE id = 1;
        UPDATE t SET a = 1;
        SELECT * FROM t;
        COMMIT;""")], "postgresql")
    kinds = [(s.kind, s.destroys) for s in plan.statements]
    assert kinds == [("ddl", True), ("write", True), ("write", False), ("write", True), ("read", False)]
    assert [s["text"] for s in plan.skipped] == ["BEGIN", "COMMIT"]   # the run is the transaction


def test_an_unclosed_dollar_quote_or_copy_is_reported_with_its_line():
    with pytest.raises(Exception, match="line 2"):
        _split("SELECT 1;\nDO $x$ BEGIN")
    with pytest.raises(Exception, match="no closing"):
        _split("COPY t FROM stdin;\n1\n")


# ── Running ──────────────────────────────────────────────────────────────────


SCHEMA_AND_DATA = """
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer TEXT NOT NULL, amount NUMERIC);
INSERT INTO orders VALUES (1, 'a;b', 10), (2, 'c', 20);
SELECT customer, amount FROM orders ORDER BY id;
"""


def _rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_a_read_only_connection_runs_selects_and_refuses_changes(dbs):  # noqa: F811
    _connect(dbs)
    out = console.run("CLAIMS_DB", [("console", "SELECT id, status FROM claims ORDER BY id")])
    assert out["ok"] and out["read_only"] and not out["committed"]
    assert out["statements"][0]["rows"][0] == {"id": 1, "status": "open"}
    with pytest.raises(store.DatabaseConnectionError, match="read-only"):
        console.run("CLAIMS_DB", [("console", "SELECT 1; UPDATE claims SET status = 'x'")])
    assert _rows(dbs, "SELECT count(*) FROM claims WHERE status = 'x'") == [(0,)]


def test_a_script_runs_as_one_transaction_and_refreshes_the_schema(dbs):  # noqa: F811
    _connect(dbs, access="read_write")
    out = console.run("CLAIMS_DB", [("schema.sql", SCHEMA_AND_DATA)])
    assert out["ok"] and out["committed"] and out["statements_run"] == 3
    assert out["rows_affected"] == 2
    assert out["statements"][-1]["rows"] == [{"customer": "a;b", "amount": 10},
                                             {"customer": "c", "amount": 20}]
    assert out["schema_refreshed"] and "orders" in store.get("CLAIMS_DB")["tables"]


def test_a_failing_statement_undoes_the_whole_run(dbs):  # noqa: F811
    _connect(dbs, access="read_write")
    out = console.run("CLAIMS_DB", [
        ("1.sql", "CREATE TABLE things (id INTEGER PRIMARY KEY);\nINSERT INTO things VALUES (1);"),
        ("2.sql", "INSERT INTO things VALUES (1);"),   # duplicate key
    ])
    assert not out["ok"] and not out["committed"] and out["statements_kept"] == 0
    assert out["error"]["source"] == "2.sql" and out["error"]["line"] == 1
    assert "UNIQUE" in out["error"]["error"].upper()
    assert _rows(dbs, "SELECT name FROM sqlite_master WHERE name = 'things'") == []


def test_without_one_transaction_earlier_statements_are_kept(dbs):  # noqa: F811
    _connect(dbs, access="read_write")
    out = console.run("CLAIMS_DB", [("x.sql", "INSERT INTO claims VALUES (9, 'P9', 1, 'open');\n"
                                             "INSERT INTO claims VALUES (9, 'P9', 1, 'open');")],
                      atomic=False)
    assert not out["ok"] and out["statements_kept"] == 1
    assert _rows(dbs, "SELECT count(*) FROM claims WHERE id = 9") == [(1,)]


def test_a_test_run_keeps_nothing(dbs):  # noqa: F811
    _connect(dbs, access="read_write")
    out = console.run("CLAIMS_DB", [("s.sql", SCHEMA_AND_DATA)], dry_run=True)
    assert out["ok"] and out["dry_run"] and not out["committed"] and out["statements_run"] == 3
    assert _rows(dbs, "SELECT name FROM sqlite_master WHERE name = 'orders'") == []


def test_dropping_or_emptying_tables_needs_confirmation(dbs):  # noqa: F811
    _connect(dbs, access="read_write")
    out = console.run("CLAIMS_DB", [("d.sql", "DELETE FROM claims;")])
    assert out["needs_confirmation"] and out["destructive"][0]["sql"] == "DELETE FROM claims"
    assert _rows(dbs, "SELECT count(*) FROM claims") == [(3,)]
    out = console.run("CLAIMS_DB", [("d.sql", "DELETE FROM claims;")], confirm_destructive=True)
    assert out["ok"] and out["rows_affected"] == 3


def test_uploads_must_be_utf8_sql_text():
    assert console.decode_upload("a.sql", "﻿SELECT 'é';".encode("utf-8")) == "SELECT 'é';"
    with pytest.raises(store.DatabaseConnectionError, match="only SQL text files"):
        console.decode_upload("a.csv", b"x")
    with pytest.raises(store.DatabaseConnectionError, match="pg_dump -Fp"):
        console.decode_upload("dump.sql", b"PGDMP\x00\x01")
    with pytest.raises(store.DatabaseConnectionError, match="not UTF-8"):
        console.decode_upload("a.sql", "SELECT 'é';".encode("latin-1"))


# ── Over HTTP ────────────────────────────────────────────────────────────────


@pytest.fixture
def http(dbs):  # noqa: F811
    import app.main
    from fastapi.testclient import TestClient

    _connect(dbs, access="read_write")
    client = TestClient(app.main.app, base_url="http://testserver")
    client.headers["Origin"] = "http://testserver"
    return client


def test_typed_sql_over_http(http):
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql", json={"sql": SCHEMA_AND_DATA})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["committed"] and body["statements_total"] == 3
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql", json={"sql": "DROP TABLE orders"})
    assert r.json()["needs_confirmation"]
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql",
                  json={"sql": "DROP TABLE orders", "confirm_destructive": True})
    assert r.json()["ok"] and "orders" not in r.json().get("tables", [])


def test_uploaded_files_run_in_the_order_sent(http):
    files = [("files", ("01_schema.sql", b"CREATE TABLE lines (n INTEGER, txt TEXT);", "application/sql")),
             ("files", ("02_data.sql", b"INSERT INTO lines VALUES (1, 'one;'), (2, 'two');\n"
                                       b"SELECT count(*) AS n FROM lines;", "application/sql"))]
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql/files", files=files, data={"dry_run": "false"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sources"] == ["01_schema.sql", "02_data.sql"]
    assert body["committed"] and body["statements"][-1]["rows"] == [{"n": 2}]
    # data before schema fails, and nothing is kept
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql/files", files=list(reversed(files)))
    assert r.status_code == 200 and not r.json()["ok"]
    r = http.post("/api/gateway/databases/CLAIMS_DB/sql/files",
                  files=[("files", ("x.bin", b"\x00\x01", "application/octet-stream"))])
    assert r.status_code == 422


# ── Who may ──────────────────────────────────────────────────────────────────


def test_running_sql_has_its_own_permission():
    for path in ("/gateway/databases/O2C/sql", "/gateway/databases/O2C/sql/files"):
        rule = permissions.match("POST", path)
        assert rule and rule.perms == ("databases.execute",) and rule.admin_ok
    roles = {r.key: r.permissions for r in permissions.SYSTEM_ROLES}
    assert "databases.execute" in roles["maintainer"] and "databases.execute" in roles["builder"]
    assert "databases.execute" not in roles["operator"] | roles["reviewer"] | roles["viewer"]
    # the read-only preview keeps its old rule
    assert permissions.match("POST", "/gateway/databases/O2C/preview").perms == ("vault.manage",)
