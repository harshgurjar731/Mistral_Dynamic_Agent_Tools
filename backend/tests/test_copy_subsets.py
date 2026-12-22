"""Subset copies keep every foreign key whole; container copy servers start from Docker."""

import json

import pytest
from sqlalchemy import (Column, ForeignKey, Integer, MetaData, String, Table, create_engine, insert,
                        text)

from app.systems import copies, subset


def _shop(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'shop.db'}")
    meta = MetaData()
    customers = Table("customers", meta, Column("id", Integer, primary_key=True), Column("name", String))
    orders = Table("orders", meta, Column("id", Integer, primary_key=True),
                   Column("customer_id", Integer, ForeignKey("customers.id")), Column("status", String))
    lines = Table("order_lines", meta, Column("id", Integer, primary_key=True),
                  Column("order_id", Integer, ForeignKey("orders.id")), Column("qty", Integer))
    meta.create_all(eng)
    with eng.begin() as c:
        c.execute(insert(customers), [{"id": i, "name": f"c{i}"} for i in range(1, 201)])
        c.execute(insert(orders), [{"id": i, "customer_id": (i % 200) + 1,
                                    "status": "open" if i % 50 else "held"} for i in range(1, 1001)])
        c.execute(insert(lines), [{"id": i, "order_id": (i % 1000) + 1, "qty": i % 7} for i in range(1, 3001)])
    reflected = MetaData()
    reflected.reflect(bind=eng)
    return eng, reflected


def _fk_ok(result) -> bool:
    rows = result["rows"]
    customers = {r["id"] for r in rows.get("customers", [])}
    orders = {r["id"] for r in rows.get("orders", [])}
    return (all(o["customer_id"] in customers for o in rows.get("orders", []))
            and all(line["order_id"] in orders for line in rows.get("order_lines", [])))


def test_a_subset_keeps_required_rows_their_children_and_every_parent(tmp_path):
    eng, meta = _shop(tmp_path)
    out = subset.build(eng, meta, per_table=10, max_rows=200, required={"orders": [{"id": 500}]})
    ids = {r["id"] for r in out["rows"]["orders"]}
    assert 500 in ids
    # The required order's lines (children, one level down) are there.
    assert {r["id"] for r in out["rows"]["order_lines"] if r["order_id"] == 500}
    assert _fk_ok(out)
    assert sum(out["counts"].values()) <= 200 + 20   # the cap, plus forced parents of the last sample


def test_the_cap_stops_sampling_and_says_so(tmp_path):
    eng, meta = _shop(tmp_path)
    out = subset.build(eng, meta, per_table=100, max_rows=60, required={"orders": [{"status": "held"}]})
    assert out["truncated"] is True
    assert {r["id"] for r in out["rows"]["orders"] if r["status"] == "held"} == {50 * k for k in range(1, 21)}
    assert _fk_ok(out)


def test_scenario_rows_become_subset_requirements():
    from app.verification import scenarios

    chosen = [{"preconditions": [
        {"entity": "shipments", "bind": "s", "where": {"shipment_no": "SH-700019"}},
        {"entity": "shipment_lines", "bind": "l", "where": {"shipment_id": "$s.shipment_id"}}]}]
    assert scenarios.required_rows(chosen, "O2C_DB") == {"O2C_DB": {"shipments": [{"shipment_no": "SH-700019"}]}}


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.running = False

    def __call__(self, *args, timeout=120):
        self.calls.append(args)
        if args[0] == "ps":
            return "abc123" if self.running and "-q" in args and "-a" not in args[1] else ""
        if args[0] == "run":
            self.running = True
            return "abc123"
        if args[0] == "port":
            return "127.0.0.1:55432"
        return ""


def test_a_container_copy_server_starts_once_on_localhost(tmp_path, monkeypatch):
    docker = FakeDocker()
    monkeypatch.setattr(copies, "_docker", docker)
    from app.config import settings

    monkeypatch.setattr(settings, "SYSTEMS_COPY_DIR", str(tmp_path))

    class Ok:
        def connect(self):
            class C:
                def __enter__(s):
                    return s

                def __exit__(s, *a):
                    return False

                def execute(s, *a):
                    return None
            return C()

        def dispose(self):
            pass

    import sqlalchemy

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url, **k: Ok())
    url = copies.container_server("postgresql")
    assert url.startswith("postgresql+psycopg2://postgres:") and url.endswith("@127.0.0.1:55432/postgres")
    run = next(c for c in docker.calls if c[0] == "run")
    assert "127.0.0.1::5432" in run and "postgres:16-alpine" in run
    state = json.loads((tmp_path / "container_postgresql.json").read_text())
    assert state["ready"] is True and len(state["password"]) >= 24
    # Running already: no second container.
    copies.container_server("postgresql")
    assert sum(1 for c in docker.calls if c[0] == "run") == 1


def test_mysql_has_no_template_so_copies_are_filled_from_the_snapshot():
    seen = []

    class C:
        def execute(self, stmt, params=None):
            seen.append(str(stmt))

            class R(list):
                pass
            return R([("orders",), ("order_lines",)]) if "information_schema" in str(stmt) else None

    copies._mysql_clone(C(), "snap_x", "copy_1")
    assert "CREATE DATABASE `copy_1`" in seen
    assert "CREATE TABLE `copy_1`.`orders` LIKE `snap_x`.`orders`" in seen
    assert "INSERT INTO `copy_1`.`order_lines` SELECT * FROM `snap_x`.`order_lines`" in seen
    assert seen[-1] == "SET FOREIGN_KEY_CHECKS = 1"


pgserver = pytest.importorskip("pgserver")


def test_a_large_postgresql_database_is_copied_as_a_subset(tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    server = pgserver.get_server(str(tmp_path / "pg"), cleanup_mode="stop")
    base = server.get_uri().rsplit("/", 1)[0]
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS o2c_src"))
        c.execute(text("CREATE DATABASE o2c_src"))
    import psycopg2

    raw = psycopg2.connect(f"{base}/o2c_src")
    raw.autocommit = True
    with raw.cursor() as cur:
        for name in ("01_schema.sql", "02_seed.sql"):
            cur.execute((root / "test_assets/o2c_postgres" / name).read_text(encoding="utf-8"))
    raw.close()
    source = create_engine(f"{base}/o2c_src")
    try:
        manifest = copies._load_snapshot(source, "snap_o2c_test", "public", None, 400,
                                         server=f"{base}/postgres", kind="postgresql",
                                         required={"shipments": [{"shipment_no": "SH-700019"}]})
        assert manifest["subset"] is True and manifest["source_rows"] > 400
        snap = create_engine(f"{base}/{manifest['name']}")
        with snap.connect() as c:
            sid = c.execute(text("SELECT shipment_id FROM shipments WHERE shipment_no = 'SH-700019'")).scalar()
            assert sid is not None
            assert c.execute(text("SELECT count(*) FROM shipment_lines WHERE shipment_id = :s"), {"s": sid}).scalar() == 2
            # Foreign keys were created with the tables, so every row loaded satisfies them;
            # and a sequence was moved past the largest id.
            nxt = c.execute(text("SELECT nextval(pg_get_serial_sequence('customer_receipts', 'receipt_id'))")).scalar()
            top = c.execute(text("SELECT COALESCE(MAX(receipt_id), 0) FROM customer_receipts")).scalar()
            assert nxt > top
        snap.dispose()
        again = copies._load_snapshot(source, "snap_o2c_test", "public", None, 400, server=f"{base}/postgres",
                                      kind="postgresql", required={"shipments": [{"shipment_no": "SH-700019"}]})
        assert again["reused"] is True and again["name"] == manifest["name"]
    finally:
        source.dispose()
        admin.dispose()
