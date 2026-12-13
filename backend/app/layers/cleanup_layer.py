"""
CleanupLayer — Deletes the dynamic agent after execution if requested.

Runs as a post-processing step: it calls ``next(ctx)`` first (so downstream
layers execute), then cleans up in a ``finally`` block.
"""


from app.services import mistral_async
import logging

from app.core.context import PipelineContext
from app.core.layer import Layer, NextFn

logger = logging.getLogger(__name__)


class CleanupLayer(Layer):
    """Delete the dynamically-created agent after the pipeline finishes.

    Only acts when ``ctx.cleanup_agent`` is ``True`` and a
    ``ctx.created_agent_id`` exists.  Always runs — even on errors — by
    wrapping ``next(ctx)`` in ``try/finally``.
    """

    name = "cleanup"
    label = "Reclaim the dynamic agent"
    detail = "Deletes the agent once the answer is delivered."
    # A try/finally wrapper around the whole pipeline, so it sorts first in the
    # chain while actually running last. Drawing it as step one would be a lie.
    timeline = False

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        try:
            ctx = await next(ctx)
        finally:
            if ctx.cleanup_agent and ctx.created_agent_id:
                try:
                    import asyncio

                    from app.agents_runtime import definitions as agent_definitions, serving

                    # Only a served agent exists on Mistral; a designed one
                    # (agents_runtime.serving) is only its local definition.
                    target = await asyncio.to_thread(serving.target, ctx.created_agent_id)
                    if target is not None:
                        await mistral_async.call(ctx.client.beta.agents.delete, agent_id=target)
                    logger.info("Cleaned up dynamic agent: %s", ctx.created_agent_id)
                    try:  # and its local definition and local chats
                        from app.services import local_conversations

                        await asyncio.to_thread(agent_definitions.forget, ctx.created_agent_id)
                        await asyncio.to_thread(local_conversations.forget_agent, ctx.created_agent_id)
                    except Exception as e:
                        logger.debug("No local definition dropped for %s: %s", ctx.created_agent_id, e)
                    # Update result to reflect that the agent was deleted
                    if ctx.result and "agent_id" in ctx.result:
                        ctx.result["agent_id"] = None
                    ctx.created_agent_id = None
                except Exception as cleanup_err:
                    logger.warning("Failed to cleanup agent: %s", cleanup_err)
        return ctx
