"""Integrations and databases in planning and export: the prerequisite question
asks how each external application is reached (connector / MCP server, or code)
and which database connection each database is; the plan follows the answer; a
database step is one tested SQL statement; and the export carries all of it."""

import asyncio
import json
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.build_prereqs import analysis, apply, ask, guidance, resolve
from app.build_prereqs.layer import BuildPrerequisitesLayer
from app.build_prereqs.models import METADATA_KEY, PrereqItem
from app.core.context import PipelineContext
from app.core.specs import AgentSpec, CapabilitySpec, WorkflowSpec
from app.db_connections import engines, queries, store, tools

from tests.test_build_prereqs import FakeRun, vault  # noqa: F401 — fixture


@pytest.fixture
def dbs(vault, monkeypatch, tmp_path):  # noqa: F811
    """Connections on a temporary platform database, and a claims database to connect."""
    import app.db_connections.models  # noqa: F401
    from app.config import settings
    from app.database import Base

    from tests._platform_db import create_tables, use_platform_db

    engine = create_engine(f"sqlite:///{tmp_path / 'platform.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    create_tables(engine)
    maker = sessionmaker(bind=engine)
    # The gateway (on by default) reads the same connections and saved queries.
    use_platform_db(monkeypatch, maker)
    monkeypatch.setattr(settings, "PREREQ_ASK_INTEGRATIONS", True, raising=False)
    path = tmp_path / "claims.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE claims (id INTEGER PRIMARY KEY, policy_id TEXT NOT NULL, amount NUMERIC,
                             status TEXT);
        INSERT INTO claims VALUES (1, 'P1', 120.5, 'open'), (2, 'P1', 80, 'closed'),
                                  (3, 'P2', 10, 'open');
    """)
    con.commit()
    con.close()
    return str(path)


def _connect(path, **extra):
    return store.create({"name": "claims db", "label": "Claims", "engine": "sqlite",
                         "database": path, **extra})


# ── Engines ────────────────────────────────────────────────────────────────


def test_statements_are_classified_conservatively():
    assert engines.classify("SELECT replace(name, 'a', 'b') FROM t") == "read"
    assert engines.classify("WITH x AS (DELETE FROM a RETURNING *) SELECT * FROM x") == "write"
    assert engines.classify("select 1; drop table t") == "multiple"
    assert engines.classify("DROP TABLE claims") == "destructive"
    assert engines.classify("UPDATE claims SET status = 'x'") == "write"
    assert engines.bound_parameters("SELECT * FROM t WHERE a = :a AND b = ':not' AND c::int = :c") \
        == ["a", "c"]


def test_url_composition_escapes_and_round_trips():
    url = engines.compose_url(engines.ConnectionParts(
        engine="postgresql", host="db.local", database="sales", username="u@x",
        password="p:w/d", ssl_mode="require"))
    assert url == "postgresql+psycopg2://u%40x:p%3Aw%2Fd@db.local:5432/sales?sslmode=require"
    parts = engines.parse_url(url)
    assert (parts.username, parts.password, parts.ssl_mode) == ("u@x", "p:w/d", "require")
    assert "p:w/d" not in engines.redact("postgresql://u:p:w@h/db")
    with pytest.raises(engines.EngineError):
        engines.compose_url(engines.ConnectionParts(engine="postgresql", host="h/x", database="d"))


# ── Connections, tools and query activities ───────────────────────────────


def test_a_connection_keeps_its_url_only_in_the_vault(dbs):
    from app.vault import store as vault_store

    conn = _connect(dbs)
    assert conn["name"] == "CLAIMS_DB" and conn["status"] == "ok" and conn["tables"] == ["claims"]
    assert "password" not in json.dumps(conn) and dbs not in json.dumps(store.catalogue())
    assert vault_store.get_secret("CLAIMS_DB_URL")["kind"] == "connection_string"
    assert "TABLE claims (id INTEGER PK" in store.schema_text("CLAIMS_DB")
    with pytest.raises(store.DatabaseConnectionError):
        _connect(dbs)                                             # one per name
    with pytest.raises(store.DatabaseConnectionError):
        store.create({"name": "BROKEN_DB", "engine": "sqlite", "database": "/no/such/dir/x.db"})
    store.delete("CLAIMS_DB")
    with pytest.raises(LookupError):
        vault_store.get_secret("CLAIMS_DB_URL")


def test_agent_tools_are_read_only_unless_the_connection_allows_writes(dbs):
    _connect(dbs)
    out = json.loads(asyncio.run(tools.query_database({"connection": "CLAIMS_DB",
                                           "sql": "SELECT id FROM claims WHERE policy_id = :p",
                                           "params": {"p": "P1"}})))
    assert out["status"] == "success" and out["data"]["row_count"] == 2
    refused = json.loads(asyncio.run(tools.query_database({"connection": "CLAIMS_DB", "sql": "DELETE FROM claims"})))
    assert refused["status"] == "error" and "read-only" in refused["message"]
    unknown = json.loads(asyncio.run(tools.query_database({"connection": "NOPE_DB", "sql": "SELECT 1"})))
    assert "CLAIMS_DB" in unknown["message"]
    described = json.loads(tools.describe_database({"connection": "claims_db"}))
    assert "TABLE claims" in described["data"]["schema"]


def test_a_query_activity_fits_the_data_contract(dbs):
    _connect(dbs)
    contract_in = {"type": "object", "properties": {"claim_request": {
        "type": "object", "properties": {"policy_id": {"type": "string"}}}},
        "required": ["claim_request"]}
    q = queries.save(name_hint="Open claims", connection_name="CLAIMS_DB",
                     sql="SELECT id, amount FROM claims WHERE policy_id = :policy_id "
                         "AND status = 'open' ORDER BY id",
                     input_schema=contract_in, param_map={"policy_id": "claim_request.policy_id"},
                     output_path="policy_claims.claims", contract_input=True)
    assert q["name"] == "dbq_open_claims" and q["input_schema"] == contract_in
    out = json.loads(queries.execute(q["name"], {"claim_request": {"policy_id": "P1"}}))
    # Through the gateway (on by default) the result also carries its cost and effects.
    assert out["status"] == "success" and out["source"] in ("database:CLAIMS_DB",
                                                             "gateway:CLAIMS_DB.open_claims@1")
    assert out["data"] == {"policy_claims": {"claims": [{"id": 1, "amount": 120.5}]}}
    missing = json.loads(queries.execute(q["name"], {"claim_request": {}}))
    assert missing["status"] == "error" and "claim_request.policy_id" in missing["message"]
    # The same statement with the same input and output is the same activity. One that puts its
    # result elsewhere is another: reused, it would answer in a shape its step does not read.
    again = dict(name_hint="Open claims", connection_name="CLAIMS_DB", sql=q["sql"],
                 input_schema=contract_in, param_map=q["param_map"], contract_input=True)
    assert queries.save(**again, output_path="policy_claims.claims")["name"] == q["name"]
    assert queries.save(**again)["name"] == "dbq_open_claims_2"
    # A parameter the input lacks is refused.
    with pytest.raises(queries.QueryError):
        queries.save(name_hint="bad", connection_name="CLAIMS_DB",
                     sql="SELECT * FROM claims WHERE id = :claim_id", input_schema=contract_in,
                     param_map={"claim_id": "claim.id"}, contract_input=True)
    with pytest.raises(queries.QueryError):                       # read-only connection
        queries.save(name_hint="close", connection_name="CLAIMS_DB",
                     sql="UPDATE claims SET status = 'closed' WHERE id = :id")


def test_a_write_never_runs_in_a_dry_run(dbs):
    from app.services.workflow_engine import dry_run

    _connect(dbs, access="read_write")
    q = queries.save(name_hint="close claim", connection_name="CLAIMS_DB",
                     sql="UPDATE claims SET status = 'closed' WHERE id = :id")
    with dry_run.enabled():
        out = json.loads(queries.execute(q["name"], {"id": 1}))
    # Without the gateway the write is skipped; through it, it runs and is rolled back
    # (simulate mode), so the result shows the rows it would change.
    assert out["data"]["dry_run"] is True
    assert out["data"] in ({"rows_affected": 0, "dry_run": True},
                           {"rows_affected": 1, "dry_run": True, "simulated": True})
    con = sqlite3.connect(dbs)
    assert con.execute("SELECT status FROM claims WHERE id = 1").fetchone() == ("open",)
    con.close()
    assert json.loads(queries.execute(q["name"], {"id": 1}))["data"]["rows_affected"] == 1
    con = sqlite3.connect(dbs)
    assert con.execute("SELECT status FROM claims WHERE id = 1").fetchone() == ("closed",)
    con.close()


# ── The question ──────────────────────────────────────────────────────────


_RAW = [
    {"category": "integration", "label": "Jira", "service": "Jira", "operations": "read tickets",
     "used_by": ["fetch_tickets"]},
    {"category": "credential", "name": "JIRA_API_TOKEN", "label": "Jira API token",
     "service": "Jira", "integration": "integration_jira", "used_by": ["fetch_tickets"]},
    {"category": "database", "name": "claims", "label": "Claims database", "tables": ["claims"],
     "used_by": ["load_claims"], "access": "read_only"},
]


def test_integrations_and_databases_are_parsed_only_when_asked_for(dbs):
    items = analysis.parse_items(_RAW, ask_information=True, ask_integrations=True,
                                 known_steps={"fetch_tickets", "load_claims"})
    assert [(i.key, i.category) for i in items] == [
        ("integration_jira", "integration"), ("JIRA_API_TOKEN", "credential"),
        ("CLAIMS_DB", "database")]
    assert items[1].integration == "integration_jira" and items[2].tables == ["claims"]
    plain = analysis.parse_items(_RAW, ask_information=True)
    assert [i.key for i in plain] == ["JIRA_API_TOKEN"]
    assert "CONNECTOR CATALOGUE" not in analysis.system_prompt(ask_information=True)
    assert '"integration" | "database"' in analysis.system_prompt(ask_information=True,
                                                                  ask_integrations=True)


def test_a_connector_answer_makes_the_codes_credentials_unneeded(dbs, monkeypatch):
    from app.services import connector_service

    async def get_connector(cid):
        return {"id": cid, "name": "jira_mcp"}
    monkeypatch.setattr(connector_service, "get_connector", get_connector)
    conn = _connect(dbs)
    items = analysis.parse_items(_RAW, ask_information=True, ask_integrations=True)
    problems = asyncio.run(ask.apply_answers(items, [
        {"key": "integration_jira", "action": "connector", "connector_id": "c-1"},
        {"key": "CLAIMS_DB", "action": "database", "connection_id": conn["id"]},
        {"key": "CLAIMS_DB", "action": "text", "text": "nope"}]))
    by = {i.key: i for i in items}
    assert by["integration_jira"].status == "connector" and by["JIRA_API_TOKEN"].status == "not_needed"
    assert by["CLAIMS_DB"].status == "database" and len(problems) == 1
    # Changing to code asks for the token again.
    asyncio.run(ask.apply_answers(items, [{"key": "integration_jira", "action": "code"}]))
    assert by["JIRA_API_TOKEN"].status == "pending"


def test_unattended_integrations_become_code_and_databases_wait(dbs):
    items = analysis.parse_items(_RAW, ask_information=True, ask_integrations=True)
    resolve.settle_unattended(items)
    assert [i.status for i in items] == ["code", "deferred", "deferred"]


def _jira_ctx(run):
    ctx = PipelineContext(query="Triage Jira tickets against claims", client=object())
    ctx.workflow_spec = WorkflowSpec(
        goal="Triage", workflow_name="triage",
        capabilities=[CapabilitySpec(id="fetch_tickets", name="Fetch tickets", kind="activity"),
                      CapabilitySpec(id="load_claims", name="Load claims", kind="activity"),
                      CapabilitySpec(id="triage", name="Triage", kind="agent")],
        inventory={"connector_ids": [], "connector_descriptions": "(none available)"})
    ctx.event_queue = run
    return ctx


def test_the_plan_follows_the_answers(dbs, monkeypatch):
    from app.services import connector_service

    conn = _connect(dbs)

    async def decide(client, **kw):
        assert "CONNECTOR CATALOGUE" in kw["user"] and "CLAIMS_DB" in kw["user"]
        return json.dumps({"items": _RAW + [{"category": "database", "name": "claims",
                                             "label": "Claims database", "used_by": ["triage"]}],
                           "reasoning": "Jira and the claims database"})

    async def connectors():
        return [{"id": "c-1", "name": "jira_mcp", "description": "Jira issues", "active": True,
                 "is_authenticated": True}]

    async def get_connector(cid):
        return {"id": cid, "name": "jira_mcp"}

    async def connector_tools(cid):
        return [{"name": "search_issues", "parameters": {"jql": {}}}]

    monkeypatch.setattr(analysis, "decide", decide)
    monkeypatch.setattr(resolve, "list_connectors", connectors)
    monkeypatch.setattr(connector_service, "get_connector", get_connector)
    monkeypatch.setattr(connector_service, "list_connector_tools", connector_tools)

    def answer(question):
        items = {i["key"]: i for i in question["items"]}
        assert items["integration_jira"]["connectors"][0]["id"] == "c-1"
        assert items["CLAIMS_DB"]["connections"][0]["name"] == "CLAIMS_DB"
        return {"choice": "continue", "answers": [
            {"key": "integration_jira", "action": "connector", "connector_id": "c-1"}]}

    async def nxt(c):
        return c

    run = FakeRun(answer)
    ctx = asyncio.run(BuildPrerequisitesLayer("workflow").process(_jira_ctx(run), nxt))
    caps = {c.id: c for c in ctx.workflow_spec.capabilities}
    # The connection of the same name was used without asking.
    assert {i["key"]: i["status"] for i in ctx.metadata[METADATA_KEY]["items"]}["CLAIMS_DB"] == "database"
    assert caps["fetch_tickets"].kind == "connector" and caps["fetch_tickets"].connector_id == "c-1"
    assert "search_issues(jql)" in ctx.workflow_spec.inventory["connector_descriptions"]
    assert ctx.metadata[apply.DATABASE_STEPS_KEY] == {"load_claims": "CLAIMS_DB"}
    assert caps["triage"].agent_needs_tools
    # The agent reading the connected database is recorded, so its records are aligned too.
    assert ctx.metadata[apply.AGENT_DATABASE_STEPS_KEY] == {"triage": "CLAIMS_DB"}

    agent = AgentSpec(tools=[], connectors=[])
    apply.equip_agent_spec(ctx, agent, "triage")
    assert agent.tools == ["query_database", "describe_database"] and agent.connectors == []
    assert "CLAIMS_DB" in apply.database_instructions(ctx, "triage")
    lines = guidance.code_guidance(ctx, "fetch_tickets")
    assert any("Do NOT call Jira's API" in l for l in lines)
    assert conn["name"] in guidance.block(ctx, "load_claims")


def test_a_database_step_becomes_a_tested_query(dbs, monkeypatch):
    from app.layers.workflow import database_layer
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    _connect(dbs)
    answers = iter([
        {"sql": "SELECT id, amount FROM claim WHERE policy_id = :policy_id", "returns": "many",
         "param_map": {"policy_id": "claim_request.policy_id"}, "output_path": "open_claims"},
        {"sql": "SELECT id, amount FROM claims WHERE policy_id = :policy_id", "returns": "many",
         "param_map": {"policy_id": "claim_request.policy_id"}, "output_path": "open_claims",
         "description": "Claims of a policy"},
    ])
    seen = []

    async def decide(client, **kw):
        seen.append(kw["user"])
        return json.dumps(next(answers))
    monkeypatch.setattr("app.core.decision.decide", decide)

    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="claims_flow", capabilities=[
        CapabilitySpec(id="load_claims", name="Load claims", purpose="Claims of a policy",
                       kind="activity")], inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"claim_request": {"schema": {"type": "object", "properties": {
                        "policy_id": {"type": "string"}}}},
                    "open_claims": {"schema": {"type": "array", "items": {"type": "object"}}}},
        "bindings": {"load_claims": {"consumes": ["claim_request"], "produces": "open_claims"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_claims": "CLAIMS_DB"}

    async def nxt(c):
        return c
    layer = DatabaseQueryLayer()
    assert layer.should_run(ctx)
    ctx = asyncio.run(layer.process(ctx, nxt))
    # The first statement named a table that is not there; the database said so, and it was fixed.
    assert "no such table" in seen[1]
    name = ctx.metadata["activity_bindings"]["load_claims"]
    assert name.startswith("dbq_") and ctx.workflow_spec.capabilities[0].kind == "activity"
    assert ctx.workflow_spec.inventory["activities"][0]["parameters"]["claim_request"]
    out = json.loads(queries.execute(name, {"claim_request": {"policy_id": "P2"}}))
    assert out["data"] == {"open_claims": [{"id": 3, "amount": 10}]}
    assert database_layer  # imported for its prompts


# ── Export ────────────────────────────────────────────────────────────────


def test_the_export_carries_connections_queries_and_their_urls(dbs, monkeypatch):
    from app.db_connections import portable
    from app.services import agent_service, workflow_packager
    from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

    _connect(dbs)
    q = queries.save(name_hint="claims of policy", connection_name="CLAIMS_DB",
                     sql="SELECT * FROM claims WHERE policy_id = :policy_id")

    async def list_agents(client, **kw):
        return {"items": [{"id": "a1", "name": "triager", "model": "m", "instructions":
                           "Query CLAIMS_DB with query_database.",
                           "tools": [{"type": "function", "function": {"name": "query_database"}}]}]}
    monkeypatch.setattr(agent_service, "list_agents", list_agents)

    wf = WorkflowDefinition(name="claims_flow", entry_step="load", steps=[
        WorkflowStep(id="load", type=StepType.TOOL, config={"tool_name": q["name"]}, next_steps=["t"]),
        WorkflowStep(id="t", type=StepType.AGENT, config={"agent_id": "a1"})])
    manifest = asyncio.run(workflow_packager.build_deployment_manifest(wf, client=None))
    assert [d.name for d in manifest.databases] == ["CLAIMS_DB"]
    db = manifest.databases[0]
    assert db.queries == [q["name"]] and set(db.used_by) == {"step 'load'", "agent 'triager'"}
    field = next(f for f in manifest.setup if f.key == "CLAIMS_DB_URL")
    assert field.group == "database" and field.secret and field.in_vault
    assert manifest.dynamic_tools == [] and "query_database" in manifest.native_tools

    seed = portable.export(["CLAIMS_DB"], [q["name"]])
    assert seed["queries"][0]["sql"] == q["sql"] and "CLAIMS_DB_URL" in json.dumps(seed)
    assert dbs not in json.dumps(seed)                         # the URL never travels
    env = workflow_packager._render_env(manifest, None, None, {"NEO4J_PASSWORD": "x",
                                                               "SQL_DB_PASSWORD": "y"},
                                        blank_secrets=True)
    assert "CLAIMS_DB_URL=\n" in env
