"""Connector steps become api/action steps on the connector's gateway connection."""

from app.gateway import connections, migrate_steps, operations
from tests.test_gateway_http import platform  # noqa: F401 — fixture

TOOLS = [{"name": "lookup_customer", "parameters": {"customer_id": {"type": "string"}}, "required": ["customer_id"],
          "annotations": {"readOnlyHint": True}},
         {"name": "send_notice", "parameters": {"customer_id": {"type": "string"}, "text": {"type": "string"}},
          "required": ["customer_id"], "annotations": {}}]


def _definition():
    return {"name": "crm", "description": "", "entry_step": "find", "input_schema": [], "variables": {},
            "steps": [
                {"id": "find", "type": "connector", "next_steps": ["tell"],
                 "config": {"connector_id": "conn-1", "connector_name": "crm", "tool_name": "lookup_customer",
                            "arguments": {"customer_id": "{{customer_id}}"}}},
                {"id": "tell", "type": "connector", "next_steps": [],
                 "config": {"connector_id": "conn-1", "tool_name": "send_notice",
                            "arguments": {"customer_id": "{{customer_id}}",
                                          "text": "Dear {{step_find_output.name}}"}}},
                {"id": "calc", "type": "tool", "next_steps": [], "config": {"tool_name": "act_legacy_rates"}}]}


def test_connector_steps_move_to_gateway_operations(platform, monkeypatch):  # noqa: F811
    from app.gateway.adapters import mcp

    connections.save(name="connector crm", adapter="mcp", config={"connector_id": "conn-1",
                                                                   "connector_name": "crm"}, access="read_write")
    operations.register_discovered("CONNECTOR_CRM", mcp.operations_from_tools(TOOLS))
    out = migrate_steps.plan(_definition(), legacy=lambda tools: {"act_legacy_rates": "api.rates.example.com"})
    steps = {s["id"]: s for s in out["definition"]["steps"]}
    assert steps["find"]["type"] == "tool"
    assert steps["find"]["config"]["operation"] == "CONNECTOR_CRM.lookup_customer"
    assert steps["find"]["config"]["step_kind"] == "api"
    assert steps["find"]["config"]["arguments"] == {"customer_id": "{{customer_id}}"}
    assert steps["find"]["config"]["migrated_from"]["tool_name"] == "lookup_customer"
    # Text mixed with references cannot become a mapping safely: left as it is, with the reason.
    assert steps["tell"]["type"] == "connector"
    assert out["skipped"][0]["step"] == "tell" and "mixes text" in out["skipped"][0]["reason"]
    assert out["legacy_http"] == [{"tool": "act_legacy_rates", "reaches": "api.rates.example.com",
                                   "candidate_operations": []}]


def test_an_action_gets_an_item_key_from_its_arguments(platform):  # noqa: F811
    from app.gateway.adapters import mcp

    connections.save(name="connector crm", adapter="mcp", config={"connector_id": "conn-1"}, access="read_write")
    operations.register_discovered("CONNECTOR_CRM", mcp.operations_from_tools(TOOLS))
    step = {"id": "tell", "type": "connector",
            "config": {"connector_id": "conn-1", "tool_name": "send_notice",
                       "arguments": {"customer_id": "{{customer_id}}", "text": "{{step_x_output.text}}"}}}
    config, why = migrate_steps.connector_step_config(step, operations.resolve("CONNECTOR_CRM.send_notice"))
    assert why == "" and config["step_kind"] == "action" and config["item_key"] == "customer_id"


def test_a_connector_without_a_connection_is_reported(platform):  # noqa: F811
    out = migrate_steps.plan(_definition(), legacy=lambda tools: {})
    assert not out["migrated"] and all("no gateway connection" in s["reason"] for s in out["skipped"])
