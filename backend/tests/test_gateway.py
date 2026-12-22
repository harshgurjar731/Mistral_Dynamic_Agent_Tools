"""
The connection gateway, phase 1 (docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §4, §19).

A temporary platform database (connections, saved queries, gateway tables)
and a SQLite "user" database stand in for the real ones; the vault is the
test vault from test_build_prereqs.
"""

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import gateway
from app.db_connections import queries, store, tools
from app.gateway import (adapters, audit, client, connections, credentials, idempotency, limits,
                         operations, policy)
from app.gateway.adapters import sql_guard
from app.gateway.context import CallContext, Mode
from tests.test_build_prereqs import vault  # noqa: F401 — fixture


@pytest.fixture
def gw(vault, monkeypatch, tmp_path):  # noqa: F811
    import app.db_connections.models  # noqa: F401
    import app.gateway.models  # noqa: F401
    from app.config import settings
    from app.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'platform.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    for module in (store, queries, connections, operations, idempotency, audit, limits):
        monkeypatch.setattr(module, "SessionLocal", maker)
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "GATEWAY_SECRET_CACHE_SECONDS", 60, raising=False)
    path = tmp_path / "orders.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE shipments (shipment_no TEXT PRIMARY KEY, status TEXT NOT NULL);
        CREATE TABLE receipts (receipt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                               shipment_no TEXT NOT NULL UNIQUE, received_by TEXT);
        INSERT INTO shipments VALUES ('SH-1', 'in_transit'), ('SH-2', 'in_transit'),
                                     ('SH-3', 'picking');
    """)
    con.commit()
    con.close()
    credentials.clear()
    limits.reset()
    yield {"path": str(path), "maker": maker}
    adapters.get("sql").dispose_all()
    credentials.clear()
    limits.reset()


def _connect(path, access="read_write", **extra):
    return store.create({"name": "orders db", "label": "Orders", "engine": "sqlite", "database": path,
                         "access": access, **extra})


def _rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def run_ctx(**over):
    base = dict(workspace_id=None, workflow="receive_verify", run_id="run-1", step_id="record",
                mode=Mode.LIVE, actor="workflow")
    base.update(over)
    return CallContext(**base)


_RECEIPT_SQL = "INSERT INTO receipts (shipment_no, received_by) VALUES (:shipment_no, :received_by)"


def _receipt_query():
    return queries.save(name_hint="record receipt", connection_name="ORDERS_DB", sql=_RECEIPT_SQL)


# ── Guards ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("engine,sql", [
    ("postgresql", "DROP TABLE a"),
    ("postgresql", "TRUNCATE a"),
    ("postgresql", "GRANT SELECT ON a TO b"),
    ("postgresql", "CREATE TABLE x (a int)"),
    ("postgresql", "COPY a FROM PROGRAM 'ls'"),
    ("postgresql", "SELECT pg_read_file('/etc/passwd')"),
    ("postgresql", "SELECT * INTO b FROM a"),
    ("postgresql", "EXPLAIN ANALYZE DELETE FROM a"),
    ("postgresql", "BEGIN"),
    ("postgresql", "SET ROLE admin"),
    ("postgresql", "SELECT dblink_exec('x', 'drop table a')"),
    ("mssql", "EXEC xp_cmdshell 'dir'"),
    ("mssql", "SELECT * FROM OPENROWSET('a', 'b', 'c')"),
    ("mysql", "SELECT * FROM a INTO OUTFILE '/tmp/x'"),
    ("mysql", "LOAD DATA LOCAL INFILE 'x' INTO TABLE a"),
    ("mysql", "SELECT LOAD_FILE('/etc/passwd')"),
    ("sqlite", "ATTACH DATABASE 'x' AS y"),
])
def test_guards_refuse_each_forbidden_construct(engine, sql):
    assert sql_guard.inspect_one(sql, engine).kind == "forbidden"
    with pytest.raises(sql_guard.GuardError):
        sql_guard.inspect(sql, engine, allow_write_set=True)


def test_guards_classify_reads_writes_and_natural_idempotency():
    g = sql_guard.inspect_one
    assert g("SELECT 'drop table x; pg_read_file(' AS s", "postgresql").kind == "read"
    assert g("WITH x AS (DELETE FROM a RETURNING *) SELECT * FROM x", "postgresql").kind == "write"
    assert g("SELECT * FROM a FOR UPDATE", "postgresql").kind == "write"
    assert g("INSERT INTO a (x) VALUES (:x) ON CONFLICT DO NOTHING", "postgresql").natural
    assert not g("INSERT INTO a (x) VALUES (:x)", "postgresql").natural
    assert g("UPDATE a SET status = 'done' WHERE id = :id", "postgresql").natural
    assert not g("UPDATE a SET n = n + 1 WHERE id = :id", "postgresql").natural
    assert g("DELETE FROM a WHERE id = :id", "postgresql").natural
    assert g("INSERT INTO a (x) VALUES (1) RETURNING id", "postgresql").returning
    infos = sql_guard.inspect("UPDATE a SET x = 1; DELETE FROM b WHERE id = :id", "postgresql",
                              allow_write_set=True)
    assert [i.kind for i in infos] == ["write", "write"]
    with pytest.raises(sql_guard.GuardError, match="one statement"):
        sql_guard.inspect("UPDATE a SET x = 1; DELETE FROM b", "postgresql")
    with pytest.raises(sql_guard.GuardError, match="only INSERT"):
        sql_guard.inspect("UPDATE a SET x = 1; SELECT 1", "postgresql", allow_write_set=True)
    with pytest.raises(sql_guard.GuardError, match="at most 2"):
        sql_guard.inspect("DELETE FROM a; DELETE FROM b; DELETE FROM c", "postgresql",
                          allow_write_set=True, max_statements=2)
    assert sql_guard.split("INSERT INTO a VALUES ('x;y'); UPDATE b SET c = 1;", "postgresql") == \
        ["INSERT INTO a VALUES ('x;y')", "UPDATE b SET c = 1"]
    assert sql_guard.tables_outside(sql_guard.inspect("SELECT * FROM a JOIN b ON a.id = b.id", "sqlite"),
                                    ["a"]) == ["b"]


# ── Binding ────────────────────────────────────────────────────────────────


def test_binding_rules_per_dialect():
    bind = adapters.get("sql")._bind
    clause, values = bind("postgresql", "SELECT * FROM t WHERE id = ANY(:ids)", {"ids": [1, 2]})
    assert values["ids"] == [1, 2] and "ANY(:ids)" in str(clause)
    clause, values = bind("sqlite", "SELECT * FROM t WHERE id = ANY(:ids)", {"ids": [1, 2]})
    assert "IN (" in str(clause) and values["ids"] == [1, 2]
    _, values = bind("postgresql", "SELECT CAST(:rows AS jsonb)", {"rows": [{"a": 1}], "one": {"b": 2}})
    assert values["rows"] == '[{"a": 1}]' and values["one"] == '{"b": 2}'
    _, values = bind("mysql", "SELECT JSON_LENGTH(:ids)", {"ids": [1, 2]})
    assert values["ids"] == "[1, 2]"            # not in IN (…): JSON text, the driver has no arrays


def test_in_lists_expand_on_sqlite(gw):
    _connect(gw["path"])
    op = operations.register_statement(connection="ORDERS_DB", name="in_transit",
                                       sql="SELECT shipment_no FROM shipments WHERE shipment_no IN (:nos) "
                                           "ORDER BY shipment_no")
    out = gateway.invoke_sync(op.ref, {"nos": ["SH-1", "SH-3"]}, run_ctx())
    assert out["status"] == "success", out
    assert [r["shipment_no"] for r in out["data"]["rows"]] == ["SH-1", "SH-3"]


# ── Reads, contracts, policy ───────────────────────────────────────────────


def test_a_saved_query_runs_through_the_gateway_with_an_audit_record(gw):
    _connect(gw["path"], access="read_only")
    contract_in = {"type": "object", "properties": {"request": {
        "type": "object", "properties": {"shipment_no": {"type": "string"}}}}, "required": ["request"]}
    q = queries.save(name_hint="shipment", connection_name="ORDERS_DB",
                     sql="SELECT shipment_no, status FROM shipments WHERE shipment_no = :no",
                     input_schema=contract_in, param_map={"no": "request.shipment_no"},
                     output_path="shipment", returns="one", contract_input=True)
    out = json.loads(queries.execute(q["name"], {"request": {"shipment_no": "SH-1"}}, run_ctx()))
    assert out["status"] == "success" and out["provenance"] == "live"
    assert out["data"] == {"shipment": {"shipment_no": "SH-1", "status": "in_transit"}}
    assert out["source"] == "gateway:ORDERS_DB.shipment@1"
    missing = json.loads(queries.execute(q["name"], {"request": {}}, run_ctx()))
    assert missing["error_type"] == "validation_error" and "request.shipment_no" in missing["message"]
    none = json.loads(queries.execute(q["name"], {"request": {"shipment_no": "SH-9"}}, run_ctx()))
    assert none["error_type"] == "not_found"
    calls = audit.list_calls(run_id="run-1")
    assert [c["status"] for c in calls] == ["success", "error", "error"]
    assert all(c["op_ref"] == "ORDERS_DB.shipment" and c["step_id"] == "record" for c in calls)
    assert calls[0]["rows"] is None or isinstance(calls[0]["rows"], int)
    assert "SH-1" in calls[0]["args_preview"]


def test_the_output_contract_is_checked(gw):
    _connect(gw["path"], access="read_only")
    schema = {"type": "object", "properties": {"shipments": {"type": "array", "items": {
        "type": "object", "properties": {"shipment_number": {"type": "string"}},
        "required": ["shipment_number"]}}}, "required": ["shipments"]}
    q = queries.save(name_hint="all shipments", connection_name="ORDERS_DB",
                     sql="SELECT shipment_no FROM shipments", output_schema=schema,
                     output_path="shipments")
    out = gateway.invoke_sync(q["name"], {}, run_ctx())
    assert out["error_type"] == "output_contract_error"
    assert "does not match its output record" in out["message"] and "shipment_number" in out["message"]


def test_a_write_on_a_read_only_connection_is_denied_and_audited(gw):
    from app.db_connections.models import DatabaseConnection

    _connect(gw["path"])
    q = _receipt_query()
    db = gw["maker"]()
    db.query(DatabaseConnection).update({DatabaseConnection.access: "read_only"})
    db.commit()
    db.close()
    out = json.loads(queries.execute(q["name"], {"shipment_no": "SH-1", "received_by": "x"}, run_ctx()))
    assert out["error_type"] == "not_permitted" and "read-only" in out["message"]
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(0,)]
    [call] = audit.list_calls(run_id="run-1")
    assert call["decision"] == "denied" and "read-only" in call["deny_reason"]


def test_policy_rules_allow_and_deny_with_reasons(gw):
    _connect(gw["path"])
    conn = connections.get("ORDERS_DB")
    read = operations.builtin("ORDERS_DB", "query")
    write = operations.resolve(_receipt_query()["name"])
    ctx = run_ctx()
    grant = policy.implicit_grant(ctx, [read.ref])
    assert policy.check(read, ctx, grant, conn).allow
    denied = policy.check(write, ctx, grant, conn)
    assert (denied.allow, denied.error_type) == (False, "not_permitted") and write.ref in denied.reason
    # Observe is never a call through the gateway (phase 4: connector calls are observed, not made).
    observe = run_ctx(mode=Mode.OBSERVE)
    assert policy.check(read, observe, policy.implicit_grant(observe, [read.ref]), conn).error_type == "not_permitted"
    replay = run_ctx(mode=Mode.REPLAY)
    assert policy.check(read, replay, policy.implicit_grant(replay, [read.ref]), conn).allow
    small = policy.Grant(grant_id="g", operations=[read.ref], limits={"max_calls": 2})
    limits.reset()
    assert policy.check(read, ctx, small, conn).allow and policy.check(read, ctx, small, conn).allow
    assert policy.check(read, ctx, small, conn).error_type == "limit_exceeded"
    conn.policy = {"allowed_hours": {"timezone": "UTC", "days": ["mon"], "windows": ["08:00-09:00"]},
                   "max_request_bytes": 10}
    tuesday = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    assert policy.check(read, run_ctx(step_id="h"), grant, conn, now=tuesday).error_type == "not_permitted"
    conn.policy = {"max_request_bytes": 10}
    assert policy.check(read, run_ctx(step_id="b"), grant, conn, request_bytes=11).error_type == "limit_exceeded"


def test_the_agents_query_tool_goes_through_the_gateway(gw):
    _connect(gw["path"], access="read_only", allowed_tables=["shipments"])
    out = json.loads(asyncio.run(tools.query_database({
        "connection": "ORDERS_DB", "sql": "SELECT shipment_no FROM shipments WHERE status = :s",
        "params": {"s": "in_transit"}})))
    assert out["status"] == "success" and out["data"]["row_count"] == 2
    refused = json.loads(asyncio.run(tools.query_database({"connection": "ORDERS_DB",
                                                           "sql": "DELETE FROM shipments"})))
    assert refused["error_type"] == "not_permitted" and "read-only" in refused["message"]
    outside = json.loads(asyncio.run(tools.query_database({"connection": "ORDERS_DB",
                                                           "sql": "SELECT * FROM receipts"})))
    assert outside["error_type"] == "not_permitted" and "receipts" in outside["message"]
    unknown = json.loads(asyncio.run(tools.query_database({"connection": "NOPE_DB", "sql": "SELECT 1"})))
    assert "ORDERS_DB" in unknown["message"]
    described = gateway.describe("ORDERS_DB")
    assert described["status"] == "success" and "TABLE shipments" in described["data"]["schema"]


# ── Writes, simulate, write sets ───────────────────────────────────────────


def test_a_dry_run_simulates_the_write_and_keeps_nothing(gw):
    from app.services.workflow_engine import dry_run

    _connect(gw["path"])
    q = _receipt_query()
    with dry_run.enabled():
        out = json.loads(queries.execute(q["name"], {"shipment_no": "SH-1", "received_by": "dock"}))
    assert out["status"] == "success" and out["provenance"] == "simulated"
    assert out["data"]["rows_affected"] == 1 and out["data"]["dry_run"] is True
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(0,)]
    live = json.loads(queries.execute(q["name"], {"shipment_no": "SH-1", "received_by": "dock"}, run_ctx()))
    assert live["data"] == {"rows_affected": 1} and live["effects"][0]["entity"] == "receipts"
    assert _rows(gw["path"], "SELECT shipment_no FROM receipts") == [("SH-1",)]


def test_a_write_set_runs_in_one_transaction_and_reads_returning_values(gw):
    _connect(gw["path"])
    op = operations.register_statement(
        connection="ORDERS_DB", name="receive",
        sql="INSERT INTO receipts (shipment_no, received_by) VALUES (:no, :by) RETURNING receipt_id;\n"
            "UPDATE shipments SET status = 'delivered' WHERE shipment_no = :no AND :s1.receipt_id IS NOT NULL",
        probe="SELECT 1 FROM receipts WHERE shipment_no = :no")
    assert op.effect == "write" and op.idempotency == "ledger"
    sim = gateway.invoke_sync(op.ref, {"no": "SH-2", "by": "dock"}, run_ctx(mode=Mode.SIMULATE))
    assert sim["status"] == "success" and sim["data"]["rows_affected"] == 2 and sim["data"]["simulated"]
    assert _rows(gw["path"], "SELECT status FROM shipments WHERE shipment_no = 'SH-2'") == [("in_transit",)]
    out = gateway.invoke_sync(op.ref, {"no": "SH-2", "by": "dock"}, run_ctx())
    assert out["status"] == "success"
    assert [s["rows_affected"] for s in out["data"]["statements"]] == [1, 1]
    assert _rows(gw["path"], "SELECT status FROM shipments WHERE shipment_no = 'SH-2'") == [("delivered",)]
    # A failing statement rolls the whole set back and is named.
    bad = operations.register_statement(
        connection="ORDERS_DB", name="receive_twice",
        sql="UPDATE shipments SET status = 'x' WHERE shipment_no = :no;\n"
            "INSERT INTO receipts (shipment_no) VALUES (:no)")
    failed = gateway.invoke_sync(bad.ref, {"no": "SH-2"}, run_ctx(step_id="other"))
    assert failed["error_type"] == "conflict" and failed["message"].startswith("Statement 2")
    assert _rows(gw["path"], "SELECT status FROM shipments WHERE shipment_no = 'SH-2'") == [("delivered",)]


def test_a_write_set_may_not_include_a_read(gw):
    _connect(gw["path"])
    with pytest.raises(sql_guard.GuardError):
        operations.register_statement(connection="ORDERS_DB", name="mixed",
                                      sql="UPDATE shipments SET status = 'x'; SELECT 1")


# ── Idempotency ────────────────────────────────────────────────────────────


def test_a_repeated_write_in_the_same_step_is_replayed_not_applied(gw):
    _connect(gw["path"])
    q = _receipt_query()
    args = {"shipment_no": "SH-1", "received_by": "dock"}
    first = gateway.invoke_sync(q["name"], args, run_ctx())
    again = gateway.invoke_sync(q["name"], args, run_ctx(attempt=2))
    assert first["status"] == again["status"] == "success"
    assert again["idempotent_replay"] is True and again["data"] == first["data"]
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(1,)]
    different = gateway.invoke_sync(q["name"], {"shipment_no": "SH-2", "received_by": "dock"}, run_ctx())
    assert different["error_type"] == "conflict" and "different values" in different["message"]
    other_run = gateway.invoke_sync(q["name"], {"shipment_no": "SH-2", "received_by": "dock"},
                                    run_ctx(run_id="run-2"))
    assert other_run["status"] == "success" and not other_run["idempotent_replay"]
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(2,)]
    calls = audit.list_calls(op_ref=operations.ref_for_query("ORDERS_DB", q["name"]))
    assert [c["idempotent_replay"] for c in calls] == [False, True, False, False]


def test_a_failed_write_retried_with_corrected_values_runs(gw):
    _connect(gw["path"])
    q = _receipt_query()
    con = sqlite3.connect(gw["path"])
    con.execute("INSERT INTO receipts (shipment_no) VALUES ('SH-1')")
    con.commit()
    con.close()
    failed = gateway.invoke_sync(q["name"], {"shipment_no": "SH-1", "received_by": "x"}, run_ctx())
    assert failed["error_type"] == "conflict" and not failed["retryable"]
    same = gateway.invoke_sync(q["name"], {"shipment_no": "SH-1", "received_by": "x"}, run_ctx())
    assert same == {**failed, "provenance": same["provenance"]}
    fixed = gateway.invoke_sync(q["name"], {"shipment_no": "SH-2", "received_by": "x"}, run_ctx())
    assert fixed["status"] == "success"


def _age_ledger(maker, seconds=3600):
    from app.gateway.models import GatewayIdempotency

    db = maker()
    for row in db.query(GatewayIdempotency).all():
        row.created_at = row.created_at - timedelta(seconds=seconds)
    db.commit()
    db.close()


def test_a_write_retried_after_a_crash_between_commit_and_response_is_not_applied_twice(gw, monkeypatch):
    """Fault injection: the process dies after the database committed the write
    and before the ledger recorded it. The retry probes, finds the write, and
    returns success without inserting again."""
    _connect(gw["path"])
    q = _receipt_query()
    operations.update(operations.ref_for_query("ORDERS_DB", q["name"]),
                      probe="SELECT 1 FROM receipts WHERE shipment_no = :shipment_no")
    args = {"shipment_no": "SH-1", "received_by": "dock"}

    class Crash(BaseException):
        pass

    real_complete = idempotency.complete

    def crash(*a, **k):
        raise Crash()

    monkeypatch.setattr(idempotency, "complete", crash)
    with pytest.raises(Crash):
        gateway.invoke_sync(q["name"], args, run_ctx())
    monkeypatch.setattr(idempotency, "complete", real_complete)
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(1,)]       # committed

    busy = gateway.invoke_sync(q["name"], args, run_ctx(attempt=2))          # still "running"
    assert busy["error_type"] == "conflict" and busy["retryable"] is True
    _age_ledger(gw["maker"])                                                   # the attempt is dead
    retry = gateway.invoke_sync(q["name"], args, run_ctx(attempt=3))
    assert retry["status"] == "success" and retry.get("recovered_by_probe") is True
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(1,)]       # not twice
    replay = gateway.invoke_sync(q["name"], args, run_ctx(attempt=4))
    assert replay["idempotent_replay"] is True


def test_a_crashed_write_that_never_reached_the_database_runs_on_retry(gw, monkeypatch):
    _connect(gw["path"])
    q = _receipt_query()
    operations.update(operations.ref_for_query("ORDERS_DB", q["name"]),
                      probe="SELECT 1 FROM receipts WHERE shipment_no = :shipment_no")
    args = {"shipment_no": "SH-3", "received_by": "dock"}
    key = idempotency.derive_key(run_ctx(), operations.ref_for_query("ORDERS_DB", q["name"]))
    idempotency.begin(key, workspace_id=None, op_ref="ORDERS_DB.record_receipt",
                      args_digest=idempotency.digest(args), timeout_ms=1000)
    _age_ledger(gw["maker"])
    out = gateway.invoke_sync(q["name"], args, run_ctx(attempt=2))
    assert out["status"] == "success" and not out.get("recovered_by_probe")
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(1,)]


def test_an_interrupted_write_without_a_probe_is_held_for_a_person(gw):
    _connect(gw["path"])
    q = _receipt_query()
    args = {"shipment_no": "SH-3", "received_by": "dock"}
    ref = operations.ref_for_query("ORDERS_DB", q["name"])
    key = idempotency.derive_key(run_ctx(), ref)
    idempotency.begin(key, workspace_id=None, op_ref=ref, args_digest=idempotency.digest(args), timeout_ms=1000)
    _age_ledger(gw["maker"])
    out = gateway.invoke_sync(q["name"], args, run_ctx(attempt=2))
    assert out["error_type"] == "conflict" and out["retryable"] is False and key in out["message"]
    assert _rows(gw["path"], "SELECT count(*) FROM receipts") == [(0,)]
    assert idempotency.forget(key)
    assert gateway.invoke_sync(q["name"], args, run_ctx(attempt=3))["status"] == "success"


def test_writes_outside_a_run_use_no_ledger(gw):
    _connect(gw["path"])
    q = _receipt_query()
    ctx = run_ctx(run_id=None, step_id=None, actor="user:1")
    assert gateway.invoke_sync(q["name"], {"shipment_no": "SH-1", "received_by": "a"}, ctx)["status"] == "success"
    assert idempotency.derive_key(ctx, "x") is None


# ── Secrets ────────────────────────────────────────────────────────────────


def test_secrets_never_appear_in_envelopes_audit_or_logs(gw, monkeypatch, caplog):
    from app.vault import store as vault_store

    password = "Sup3r-S3cret-Pa55word"
    url = f"postgresql+psycopg2://app:{password}@127.0.0.1:1/orders"
    vault_store.create_secret(name="LEDGER_DB_URL", value=url, kind="connection_string", actor="test")
    from app.db_connections.models import DatabaseConnection

    db = gw["maker"]()
    db.add(DatabaseConnection(id="c2", name="LEDGER_DB", label="Ledger", engine="postgresql",
                              host="127.0.0.1", port=1, database="orders", username="app",
                              access="read_only", secret_name="LEDGER_DB_URL", status="ok"))
    db.commit()
    db.close()
    adapter = adapters.get("sql")

    def echoing_read(conn, secret, sql, params, ctx, max_rows):
        # A driver that echoes its connection string in the error.
        return adapter._error(RuntimeError(f"could not connect to {secret.reveal()} (password={password})"),
                              secret.reveal(), secret)

    caplog.set_level(logging.DEBUG)
    real = gateway.invoke_sync("LEDGER_DB.query", {"sql": "SELECT 1"}, run_ctx())
    monkeypatch.setattr(adapter, "_read", echoing_read)
    echoed = gateway.invoke_sync("LEDGER_DB.query", {"sql": "SELECT 1"}, run_ctx(step_id="echo"))
    assert real["status"] == "error" and echoed["status"] == "error"
    texts = [json.dumps(real), json.dumps(echoed), caplog.text,
             json.dumps(audit.list_calls(run_id="run-1"))]
    for text in texts:
        assert password not in text and url not in text
    assert "[vault:" in json.dumps(echoed) or "••••" in json.dumps(echoed)
    assert repr(credentials.resolve(connections.get("LEDGER_DB"), workspace_id=None, actor="t")[0]) \
        == "<secret LEDGER_DB_URL>"


def test_a_missing_credential_is_a_configuration_error_naming_the_entry(gw):
    from app.db_connections.models import DatabaseConnection

    db = gw["maker"]()
    db.add(DatabaseConnection(id="c3", name="GONE_DB", label="Gone", engine="sqlite", database="x.db",
                              access="read_only", secret_name="GONE_DB_URL", status="ok"))
    db.commit()
    db.close()
    out = gateway.invoke_sync("GONE_DB.query", {"sql": "SELECT 1"}, run_ctx())
    assert out["error_type"] == "configuration_error" and "GONE_DB_URL" in out["message"]


# ── Limits, pools, mirror, usage ───────────────────────────────────────────


def test_the_breaker_opens_after_repeated_failures_and_half_opens():
    limits.reset()
    conn = connections.ConnectionInfo(name="X_DB")
    for _ in range(limits.BREAKER_THRESHOLD):
        assert not limits.breaker_open(conn, now=100.0)
        limits.record_outcome(conn, "network_error", now=100.0)
    assert limits.breaker_open(conn, now=101.0)
    later = 100.0 + limits.BREAKER_COOLDOWN_S + 1
    assert not limits.breaker_open(conn, now=later)        # the one trial call
    assert limits.breaker_open(conn, now=later)            # no second one while it is out
    limits.record_outcome(conn, None, now=later)
    assert not limits.breaker_open(conn, now=later)
    conn.policy = {"rate_limit": {"per_second": 1, "burst": 1}}
    assert limits.take_token(conn, now=10.0) == 0
    assert limits.take_token(conn, now=10.1) > 0
    assert limits.take_token(conn, now=11.2) == 0


def test_pools_are_reused_and_disposed_when_idle(gw, monkeypatch):
    from app.config import settings

    _connect(gw["path"])
    adapter = adapters.get("sql")
    adapter.dispose_all()
    gateway.invoke_sync("ORDERS_DB.query", {"sql": "SELECT 1"}, run_ctx())
    gateway.invoke_sync("ORDERS_DB.query", {"sql": "SELECT 1"}, run_ctx())
    assert adapter.pool_count() == 1
    monkeypatch.setattr(settings, "GATEWAY_SQL_POOL_IDLE_SECONDS", 1, raising=False)
    assert adapter.sweep(now=10 ** 9) == 1 and adapter.pool_count() == 0


def test_mirrors_follow_the_databases_page(gw):
    from app.db_connections.models import DatabaseConnection

    _connect(gw["path"], access="read_only", description="Demo order database")
    q = queries.save(name_hint="statuses", connection_name="ORDERS_DB", sql="SELECT status FROM shipments")
    assert connections.migrate_legacy() == {"connections": 1, "operations": 1}
    assert connections.migrate_legacy() == {"connections": 0, "operations": 0}
    conn = connections.get("ORDERS_DB")
    assert conn.environment == "staging" and conn.access == "read_only"
    db = gw["maker"]()
    db.query(DatabaseConnection).update({DatabaseConnection.access: "read_write"})
    db.commit()
    db.close()
    assert connections.get("ORDERS_DB").access == "read_write"
    queries.update(q["name"], sql="SELECT shipment_no FROM shipments")
    op = operations.resolve(q["name"])
    assert op.version == 2 and "shipment_no" in op.definition["sql"]
    queries.delete(q["name"])
    assert operations.resolve(q["name"]) is None
    out = gateway.invoke_sync(q["name"], {}, run_ctx())
    assert out["error_type"] == "not_found"
    store.delete("ORDERS_DB")
    assert connections.get("ORDERS_DB") is None


def test_invoke_sync_refuses_to_block_an_event_loop(gw):
    async def inside():
        with pytest.raises(gateway.GatewayUsageError):
            gateway.invoke_sync("ORDERS_DB.query", {"sql": "SELECT 1"}, run_ctx())
        return await gateway.invoke("ORDERS_DB.query", {"sql": "SELECT 1"}, run_ctx())

    _connect(gw["path"])
    assert asyncio.run(inside())["status"] == "success"


def test_the_gateway_off_keeps_the_direct_path(gw, monkeypatch):
    from app.config import settings

    _connect(gw["path"])
    q = _receipt_query()
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", False, raising=False)
    out = json.loads(queries.execute(q["name"], {"shipment_no": "SH-1", "received_by": "x"}))
    assert out == {"status": "success", "data": {"rows_affected": 1}, "source": "database:ORDERS_DB"}
    assert audit.list_calls() == []


# ── Saving query activities ───────────────────────────────────────────────


def test_a_write_set_is_saved_only_when_the_gateway_runs_it(gw, monkeypatch):
    from app.config import settings

    _connect(gw["path"])
    sql = ("INSERT INTO receipts (shipment_no, received_by) VALUES (:no, :by) RETURNING receipt_id;\n"
           "UPDATE shipments SET status = 'delivered' WHERE shipment_no = :no")
    q = queries.save(name_hint="receive", connection_name="ORDERS_DB", sql=sql)
    assert q["mode"] == "write"
    out = json.loads(queries.execute(q["name"], {"no": "SH-1", "by": "dock"}, run_ctx()))
    assert out["status"] == "success" and out["data"]["rows_affected"] == 2
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", False, raising=False)
    with pytest.raises(queries.QueryError, match="one SELECT"):
        queries.save(name_hint="receive again", connection_name="ORDERS_DB", sql=sql + ";\nDELETE FROM receipts")


def test_forbidden_sql_is_refused_when_saved(gw):
    _connect(gw["path"], access="read_only")
    with pytest.raises(queries.QueryError, match="load_file|reaches files"):
        queries.save(name_hint="peek", connection_name="ORDERS_DB",
                     sql="SELECT load_file('/etc/passwd') AS f FROM shipments")


def test_the_sql_writer_is_offered_write_sets_only_through_the_gateway(gw, monkeypatch):
    from app.config import settings
    from app.layers.workflow import database_layer

    assert database_layer._write_set_allowed("read_write")
    assert not database_layer._write_set_allowed("read_only")
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", False, raising=False)
    assert not database_layer._write_set_allowed("read_write")
    text = database_layer._SYSTEM.format(dialect="PostgreSQL",
                                         write_set=database_layer._WRITE_SET_RULE.format(limit=12))
    assert "WRITE SET" in text and ":s1.receipt_id" in text
    assert "WRITE SET" not in database_layer._SYSTEM.format(dialect="PostgreSQL", write_set="")


def test_json_text_from_an_earlier_step_is_read_as_the_object_it_holds(gw):
    _connect(gw["path"], access="read_only")
    contract_in = {"type": "object", "properties": {"parsed": {"type": "object"}}, "required": ["parsed"]}
    q = queries.save(name_hint="by list", connection_name="ORDERS_DB",
                     sql="SELECT shipment_no FROM shipments WHERE shipment_no IN "
                         "(SELECT value ->> 'shipment_no' FROM json_each(:shipments)) ORDER BY shipment_no",
                     input_schema=contract_in, param_map={"shipments": "parsed.confirmations"},
                     contract_input=True)
    text = json.dumps({"confirmations": [{"shipment_no": "SH-1"}, {"shipment_no": "SH-3"}]})
    out = gateway.invoke_sync(q["name"], {"parsed": text}, run_ctx())
    assert out["status"] == "success", out
    assert [r["shipment_no"] for r in out["data"]["rows"]] == ["SH-1", "SH-3"]


def test_a_returning_reference_is_not_an_input(gw):
    _connect(gw["path"])
    sql = ("INSERT INTO receipts (shipment_no) VALUES (:no) RETURNING receipt_id;\n"
           "UPDATE shipments SET status = 'delivered' WHERE shipment_no = :no AND :s1.receipt_id IS NOT NULL")
    assert queries.statement_parameters(sql) == ["no"]
    q = queries.save(name_hint="receive with ref", connection_name="ORDERS_DB", sql=sql)
    assert list(q["input_schema"]["properties"]) == ["no"]
    out = json.loads(queries.execute(q["name"], {"no": "SH-3"}, run_ctx()))
    assert out["status"] == "success", out
    assert _rows(gw["path"], "SELECT status FROM shipments WHERE shipment_no = 'SH-3'") == [("delivered",)]
