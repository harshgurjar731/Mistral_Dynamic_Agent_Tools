"""
MCP Publisher — Deploys tool code to remote MCP servers and registers Mistral Connectors.
"""

import logging
import httpx

logger = logging.getLogger(__name__)


async def deploy_to_mcp_server(
    server_url: str, tool_name: str, source_code: str, schema: dict
) -> dict:
    """
    POST the tool's code and schema to the remote MCP server's deploy endpoint.
    Convention: the deploy API lives at {server_url}/deploy.
    """
    deploy_url = f"{server_url.rstrip('/')}/deploy"
    logger.info("Deploying tool '%s' to %s", tool_name, deploy_url)

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            deploy_url,
            json={
                "name": tool_name,
                "source_code": source_code,
                "schema": schema,
            },
        )
        resp.raise_for_status()
        result = resp.json()
        logger.info("Tool '%s' deployed successfully to %s", tool_name, deploy_url)
        return result


async def ensure_connector_registered(server_url: str, server_name: str) -> str:
    """
    Register a remote MCP server as a Mistral Connector (idempotent).
    Uses the official Mistral Beta Connectors API:
      POST /v1/connectors
      POST /v1/connectors/{id}/organization/activate
    Returns the connector_id.
    """
    from app.workspace_key import current_api_key, current_base_url

    # The caller's workspace key: a connector exists only in the Mistral
    # workspace that registered it, so it must be the one whose agents use it.
    api_key = current_api_key()
    if not api_key:
        logger.warning("No MISTRAL_API_KEY — skipping connector registration")
        return ""

    from mistralai.client import Mistral

    client = Mistral(api_key=api_key, server_url=current_base_url())

    # Check if connector already exists by listing (SDK 2.x: paginated ``items``)
    try:
        existing = client.beta.connectors.list(page_size=100)
        for conn in getattr(existing, "items", None) or getattr(existing, "data", None) or []:
            if getattr(conn, "name", "") == server_name:
                logger.info(
                    "Connector '%s' already registered (id=%s)", server_name, conn.id
                )
                return conn.id
    except Exception as e:
        logger.warning("Could not list connectors: %s", e)

    # Create new connector. SDK 2.x takes one request object, discriminated by
    # protocol; the 1.x ``name=, type=, config=`` call no longer exists.
    try:
        connector = client.beta.connectors.create(request={
            "protocol": "mcp",
            "name": server_name,
            "description": f"Tools published by the Tool Service to {server_name}",
            "server": server_url,
        })
        connector_id = connector.id
        logger.info(
            "Created Mistral Connector '%s' (id=%s)", server_name, connector_id
        )

        # Activate it for the organization so its agents can use it.
        try:
            client.beta.connectors.activate_for_consumer(
                connector_id=connector_id, consumer_scope="organization")
            logger.info("Activated connector '%s' for organization", server_name)
        except Exception as e:  # noqa: BLE001 — created; activation can be done on the page
            logger.warning("Connector '%s' created but not activated: %s", server_name, e)

        return connector_id

    except Exception as e:
        logger.error("Failed to register Mistral Connector: %s", e)
        raise
