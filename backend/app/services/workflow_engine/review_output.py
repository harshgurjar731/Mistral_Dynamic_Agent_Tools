"""What a review step returns. Pure: the compiled workflow calls it inside its sandbox."""

from __future__ import annotations

from typing import Any, Optional

_STATUS = {"approve": "approved", "edit": "edited", "reject": "rejected"}


def step_output(decision: str, *, record: Optional[str] = None, decided_by: Any = None, comment: Any = None,
                decided_at: str = "", edits: Optional[dict] = None, details: Optional[dict] = None) -> dict:
    """The output of a review step: its record, and the same facts under fixed names.

    ``record``: the name the plan gave the approval's record. The fixed names
    (``review_decision``, ``approver_user``, ``approved_at``, ``review_reasons``) are
    there for every review; a corrected value never replaces one of them.
    """
    status = _STATUS.get(decision, decision)
    # What later steps compare with is only ever one of two words: an approval with
    # corrected values, or one the sampling let pass, must not fail "== 'approved'".
    passed = status not in ("rejected", "timed_out")
    outcome = "approved" if passed else "rejected"
    who, why = (decided_by or None), (comment or None)
    fields = {"decision": outcome, "approved": passed, "edited": status == "edited",
              "approver_user": who, "approved_at": decided_at, "reasons": why}
    out = {**(edits or {}),
           "review": {**(details or {}), "decision": status, "comment": comment, "decided_by": decided_by},
           "review_decision": outcome, "approver_user": who, "approved_at": decided_at, "review_reasons": why}
    if record:
        out[record] = fields
    return out


def goes_on_when_rejected(config: Optional[dict]) -> bool:
    """Whether the workflow routes a rejection itself (``approvals.settle_rejections``)."""
    return (config or {}).get("on_reject") == "continue"
