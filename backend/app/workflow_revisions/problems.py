"""
What stopped a Refine-with-AI turn, said so the person can act on it.

A turn used to end in one line of text — or, when a model refused the request or
a layer crashed, in nothing at all: the pipeline stopped before the layer that
records the turn, and the chat simply lost the message. Now every turn that does
not produce a change carries a *problem*:

    {"kind", "title", "message", "next_step", "retry", "step_id"}

``title`` says what happened, ``message`` is the actual cause (the real error
text, never "something went wrong"), ``next_step`` what to do about it, and
``retry`` whether sending the same request again can help.
"""

from __future__ import annotations

from typing import Any, Optional

#: kind → (title, what to do next, whether trying again can help)
_KINDS: dict[str, tuple[str, str, bool]] = {
    "model_access": ("The AI model refused the request",
                     "Check this workspace's Mistral key and spending limit, then try again.", False),
    "model_unreachable": ("The AI model could not be reached",
                          "Nothing was changed. Try again in a few minutes.", True),
    "model_timeout": ("The AI model did not answer in time",
                      "Nothing was changed. Try again, or ask for a smaller change.", True),
    "model_rate_limited": ("The AI model is busy",
                           "Nothing was changed. Wait a minute, then try again.", True),
    "model_unreadable": ("The AI model's answer could not be read",
                         "Nothing was changed. Try again; the next answer is usually fine.", True),
    "model_error": ("The AI model returned an error",
                    "Nothing was changed. Read the error, then try again.", True),
    "service_failure": ("The workflow is not the cause",
                        "Run the workflow again, or resume the failed run from its page. "
                        "No change to the workflow is needed.", False),
    "guardrail": ("An agent's safety filter stopped the step",
                  "Open the agent and review its guardrail settings, then run the workflow again.", False),
    "edits_failed": ("The edits could not be made",
                     "Name the step to change, or pick it on the graph, and ask again.", True),
    "code_fix_failed": ("The code could not be fixed",
                        "Say what the right result should be for this input, then try again.", True),
    "no_change": ("Nothing would change",
                  "If something is still wrong, say what result you expected instead.", False),
    "workflow_unavailable": ("The workflow could not be opened", "Check that it is saved here, then try again.",
                             False),
    "stopped": ("You stopped this request", "Nothing was changed.", True),
    "internal": ("Refine with AI hit an error of its own",
                 "Nothing was changed. Try again; if it happens again, share the log below.", True),
}


def make(kind: str, message: Any, *, step_id: Optional[str] = None, next_step: str = "") -> dict:
    title, default_next, retry = _KINDS.get(kind) or _KINDS["internal"]
    return {"kind": kind if kind in _KINDS else "internal", "title": title,
            "message": str(message or "").strip()[:4000] or title,
            "next_step": next_step or default_next, "retry": retry, "step_id": step_id}


#: What ``DecisionLayer`` recorded about a decision that failed → problem kind.
_DECISION_KINDS = {"timeout": "model_timeout", "rate_limited": "model_rate_limited",
                   "unreadable": "model_unreadable"}


def from_decision(ctx, layer_name: str) -> dict:
    """The problem behind a decision that fell back to its default."""
    failed = (ctx.metadata.get("decision_errors") or {}).get(layer_name) or {}
    return make(_DECISION_KINDS.get(failed.get("kind"), "model_error"),
                failed.get("message") or "The request could not be interpreted — the model did not answer.")


def from_context(ctx) -> dict:
    """The problem of a turn that ended early, read from what the pipeline left behind."""
    from app.core.decision import ACCESS_DENIED_KEY, SERVER_UNREACHABLE_KEY

    if ctx.metadata.get(ACCESS_DENIED_KEY):
        return make("model_access", ctx.metadata[ACCESS_DENIED_KEY])
    if ctx.metadata.get(SERVER_UNREACHABLE_KEY):
        return make("model_unreachable", ctx.metadata.get("_unreachable_reason")
                    or ctx.metadata[SERVER_UNREACHABLE_KEY])
    if ctx.revision_spec is not None and not ctx.revision_spec.base:
        return make("workflow_unavailable", ctx.error)
    return make("internal", ctx.error)


def text(problem: dict) -> str:
    """One line for places that show plain text (the runs list, a toast, the planner)."""
    title, message = str(problem.get("title") or ""), str(problem.get("message") or "")
    return message if not title or title in message else f"{title}: {message}"
