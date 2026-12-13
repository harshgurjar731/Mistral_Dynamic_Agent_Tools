"""
Conversation Service — Mistral Conversations API wrapper.
Uses direct HTTP for list operations (SDK sentinel bug workaround)
and SDK client for other operations.
"""


from app.services import mistral_async
import logging

import httpx
from mistralai.client import Mistral
from app.config import settings
from app.dependencies import MistralKeyAuth
from app.exceptions import MistralAPIError

logger = logging.getLogger(__name__)

# Direct HTTP client for endpoints where SDK has sentinel issues
_http_client = httpx.Client(
    base_url="https://api.mistral.ai",
    # The calling workspace's key, per request (app.dependencies).
    auth=MistralKeyAuth(),
    timeout=30.0,
)


def _local_list() -> list[dict]:
    """Chats with agents that are not served on Mistral (services/local_conversations.py)."""
    try:
        from app.services import local_conversations

        return [{"id": c["id"], "agent_id": c["agent_id"], "model": None,
                 "created_at": str(c.get("created_at") or ""), "local": True}
                for c in local_conversations.list_conversations()]
    except Exception as e:  # noqa: BLE001
        logger.debug("Local conversations unavailable: %s", e)
        return []


async def list_conversations(client: Mistral) -> dict:
    """List conversation threads via direct HTTP (bypasses SDK sentinel serialization)."""
    try:
        resp = _http_client.get("/v1/conversations", params={"page": 0, "page_size": 100})
        resp.raise_for_status()
        data = resp.json()

        # API returns an array directly per OpenAPI spec
        conv_list = data if isinstance(data, list) else data.get("data", data)
        conversations = []
        for conv in conv_list:
            if isinstance(conv, dict):
                conversations.append({
                    "id": conv.get("id"),
                    "agent_id": conv.get("agent_id"),
                    "model": conv.get("model"),
                    "created_at": str(conv.get("created_at", "")),
                })
            else:
                conversations.append({
                    "id": getattr(conv, "id", None),
                    "agent_id": getattr(conv, "agent_id", None),
                    "model": getattr(conv, "model", None),
                    "created_at": str(getattr(conv, "created_at", "")),
                })
        conversations = _local_list() + conversations
        return {"conversations": conversations, "count": len(conversations)}
    except httpx.HTTPStatusError as e:
        logger.error(f"Failed to list conversations: {e.response.text}")
        raise MistralAPIError(f"Failed to list conversations: {e.response.text}")
    except Exception as e:
        logger.error(f"Failed to list conversations: {e}")
        raise MistralAPIError(f"Failed to list conversations: {str(e)}")


async def get_conversation(client: Mistral, conversation_id: str) -> dict:
    """Get a single conversation by ID."""
    from app.services import local_conversations

    if local_conversations.is_local(conversation_id):
        conv = local_conversations.get(conversation_id)
        if conv is None:
            raise MistralAPIError(f"Conversation '{conversation_id}' does not exist", status_code=404)
        return {"id": conv["id"], "agent_id": conv["agent_id"], "model": None,
                "created_at": str(conv.get("created_at") or ""), "local": True}
    try:
        conv = await mistral_async.call(
            client.beta.conversations.get, conversation_id=conversation_id
        )
        return {
            "id": conv.id,
            "agent_id": getattr(conv, "agent_id", None),
            "model": getattr(conv, "model", None),
            "created_at": str(getattr(conv, "created_at", "")),
        }
    except Exception as e:
        raise MistralAPIError(f"Failed to get conversation: {str(e)}")


async def get_conversation_history(client: Mistral, conversation_id: str) -> dict:
    """Get conversation history (all entries)."""
    from app.services import local_conversations

    if local_conversations.is_local(conversation_id):
        conv = local_conversations.get(conversation_id)
        if conv is None:
            raise MistralAPIError(f"Conversation '{conversation_id}' does not exist", status_code=404)
        return {"object": "conversation.history", "conversation_id": conversation_id, "local": True,
                "summary": conv.get("summary"),
                "entries": local_conversations.entries(conversation_id)}
    try:
        history = await mistral_async.call(
            client.beta.conversations.get_history, conversation_id=conversation_id
        )
        return history
    except Exception as e:
        raise MistralAPIError(f"Failed to get conversation history: {str(e)}")


async def delete_conversation(client: Mistral, conversation_id: str) -> dict:
    """Delete a conversation."""
    from app.services import local_conversations

    if local_conversations.is_local(conversation_id):
        return {"deleted": local_conversations.delete(conversation_id), "conversation_id": conversation_id}
    try:
        await mistral_async.call(
            client.beta.conversations.delete, conversation_id=conversation_id
        )
        return {"deleted": True, "conversation_id": conversation_id}
    except Exception as e:
        raise MistralAPIError(f"Failed to delete conversation: {str(e)}")


async def create_conversation(client: Mistral) -> dict:
    """Create a new conversation thread."""
    try:
        # Conversations are created via start(), not a separate create endpoint
        return {"message": "Use POST /api/orchestrate to start a new conversation with an agent."}
    except Exception as e:
        raise MistralAPIError(f"Failed to create conversation: {str(e)}")
