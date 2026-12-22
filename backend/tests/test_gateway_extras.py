"""Gateway: operation version snapshots, shared rate buckets, masks (design §4.3, §4.9)."""

from __future__ import annotations

from types import SimpleNamespace

from app.db_connections import queries
from app.gateway import client, connections, limits, operations
from app.gateway.context import CallContext
from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_gateway import _connect, gw  # noqa: F401 — fixtures and helpers
from tests.test_gateway import run_ctx as _ctx


def test_a_step_pinned_to_an_older_version_runs_that_version(gw):  # noqa: F811
    _connect(gw["path"])
    q = queries.save(name_hint="status of shipment", connection_name="orders db",
                     sql="SELECT status FROM shipments WHERE shipment_no = :shipment_no")
    first = operations.resolve(q["name"])
    queries.update(q["name"], sql="SELECT status AS state FROM shipments WHERE shipment_no = :shipment_no")
    second = operations.resolve(q["name"])
    assert second.version == first.version + 1
    old = client.invoke_sync(q["name"], {"shipment_no": "SH-1"}, _ctx(), op_version=first.version)
    new = client.invoke_sync(q["name"], {"shipment_no": "SH-1"}, _ctx())
    assert old["status"] == "success" and new["status"] == "success", (old, new)
    assert "status" in str(old["data"]) and "state" in str(new["data"])
    gone = client.invoke_sync(q["name"], {"shipment_no": "SH-1"}, _ctx(), op_version=99)
    assert gone["error_type"] == "conflict" and "not kept" in gone["message"]


def test_shared_buckets_are_one_bucket_for_every_process(gw, monkeypatch):  # noqa: F811
    from app.config import settings

    from sqlalchemy.orm import sessionmaker

    monkeypatch.setattr(settings, "GATEWAY_SHARED_LIMITS", True, raising=False)
    monkeypatch.setattr(limits, "SessionLocal", gw["maker"])
    assert isinstance(gw["maker"], sessionmaker)
    conn = SimpleNamespace(workspace_id="w1", name="api", policy={"rate_limit": {"per_second": 1, "burst": 2}})
    assert limits.take_token(conn, now=1000.0) == 0
    limits.reset()            # another process: no local state at all
    assert limits.take_token(conn, now=1000.0) == 0
    limits.reset()
    assert limits.take_token(conn, now=1000.0) > 0, "the shared bucket is empty after two calls"
    assert limits.take_token(conn, now=1002.0) == 0, "and refills with time"


def test_masks_apply_to_code_and_agent_callers_only(gw):  # noqa: F811
    _connect(gw["path"])
    connections.update("orders db", policy={"masks": [{"entity": "receipts", "fields": ["received_by"],
                                                       "mask": "partial"}]})
    import sqlite3

    con = sqlite3.connect(gw["path"])
    con.execute("INSERT INTO receipts (shipment_no, received_by) VALUES ('SH-1', 'Jane Doe')")
    con.commit()
    con.close()
    args = {"sql": "SELECT shipment_no, received_by FROM receipts"}

    def received_by(actor):
        env = client.invoke_sync("orders db.query", args, _ctx(actor=actor))
        assert env["status"] == "success", env
        rows = env["data"]["rows"]
        return rows[0]["received_by"] if isinstance(rows[0], dict) else rows[0][1]

    assert received_by("workflow") == "Jane Doe"
    assert received_by("agent:a1") == "J*** D***"
    assert received_by("code:fetch") == "J*** D***"


def test_masks_naming_another_table_do_not_apply():
    op = SimpleNamespace(definition={"sql": "SELECT name FROM customers"}, ref="db.dbq_x")
    conn = SimpleNamespace(policy={"masks": [{"entity": "suppliers", "fields": ["name"]}]})
    assert client._masks_for(conn, None, op, {}) == []
    ctx = CallContext(workspace_id=None, actor="agent:x")
    masked = client.apply_masks({"rows": [{"name": "Acme"}]}, [{"fields": ["name"], "mask": "redact"}], ctx)
    assert masked == {"rows": [{"name": "[redacted]"}]}
