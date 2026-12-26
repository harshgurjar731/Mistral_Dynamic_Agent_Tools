"""
Approval steps: what a person's decision looks like to the steps after it.

A review step used to return only ``{"review": {...}}`` and to stop the run on a
rejection. The steps after it read ``review_decision``, ``approver_user`` and
``approved_at``, which nothing returned, and a request that says "if it is rejected,
return the reasons" could not be built at all.

An approval is now a capability of its own (kind ``human_review``) whose record has one
fixed shape, given by the platform and never designed by a model. A rejection still
stops the run unless the step right after the review is a condition that is shown to
send a rejected case down another branch than an approved one: only then does the run
go on (``on_reject: "continue"``).
"""

from __future__ import annotations

import copy
import re
from typing import Any

KIND = "human_review"

#: The record an approval returns, whatever the plan calls it.
RECORD_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["approved", "rejected"],
                     "description": "What was decided; approver_user is null when nobody had to decide"},
        "approved": {"type": "boolean", "description": "True unless the reviewer rejected"},
        "edited": {"type": "boolean", "description": "True when it was approved with corrected values"},
        "approver_user": {"type": ["string", "null"], "description": "Who decided"},
        "approved_at": {"type": "string", "format": "date-time",
                        "description": "When it was decided (ISO 8601 with offset), also for a rejection"},
        "reasons": {"type": ["string", "null"], "description": "The reviewer's comment, or null"},
    },
    "required": ["decision", "approved", "edited", "approver_user", "approved_at", "reasons"],
}


def record_schema() -> dict:
    return copy.deepcopy(RECORD_SCHEMA)


_REF = re.compile(r"\{{2,}\s*([^{}]+?)\s*\}{2,}")
#: Values the other references of a condition are given while it is tried.
_FILLS = (True, False, None, 0, 1, "PASS", "")


def _tried(expression: str, review: dict, variables: dict, fill: Any):
    from app.services.workflow_engine.expression_sandbox import eval_condition
    from app.services.workflow_engine.step_runners import _MISSING, lookup_filtered, substitute_for_eval

    known = {**variables, **review}

    def other(match):
        return match.group(0) if lookup_filtered(match.group(1).strip(), known) is not _MISSING else repr(fill)

    try:
        return bool(eval_condition(substitute_for_eval(_REF.sub(other, expression), known)))
    except Exception:  # noqa: BLE001 — not decidable with this value
        return None


def separates_rejection(expression: str, review_step: dict) -> bool:
    """Whether a condition never sends a rejected case where an approved one goes.

    Tried with the review's real output for both decisions, whatever the condition's
    other values are. Anything that cannot be shown keeps the safe default: the run stops.
    """
    from app.services.workflow_engine.review_output import step_output

    if not expression or not _REF.search(expression):
        return False
    config = review_step.get("config") or {}

    def out(decision):
        value = step_output(decision, record=config.get("output_record"), decided_by="reviewer", comment="reason")
        return {f"step_{review_step['id']}_output": value, **value}

    # The literals the condition compares with are worth trying too.
    fills = [*_FILLS, *re.findall(r"['\"]([^'\"]{1,60})['\"]", expression)]
    approved = {_tried(expression, out("approved"), {}, f) for f in fills} - {None}
    rejected = {_tried(expression, out("rejected"), {}, f) for f in fills} - {None}
    if not approved or len(rejected) != 1:
        return False
    # The branch a rejection takes; an approval must be able to take the other one.
    return bool(approved - rejected)


def settle_rejections(steps: list[dict]) -> list[str]:
    """Set each review's ``on_reject`` from the wired condition after it. Returns notes."""
    by_id = {s["id"]: s for s in steps}
    notes = []
    for step in steps:
        if step.get("type") != KIND:
            continue
        after = by_id.get((step.get("next_steps") or [None])[0])
        config = step.setdefault("config", {})
        routed = bool(after and after.get("type") == "condition" and separates_rejection(
            str((after.get("config") or {}).get("expression") or ""), step))
        config["on_reject"] = "continue" if routed else "stop"
        if routed:
            notes.append(f"a rejection at '{step['id']}' goes on to '{after['id']}'")
    return notes
