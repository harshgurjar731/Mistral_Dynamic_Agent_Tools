"""
Which step a failed scenario belongs to (design §11.5).

| Failure                                   | Sent to |
|-------------------------------------------|---------|
| wrong decision                            | the decision table |
| wrong derived value                       | the transform or the code step that produced it |
| missing or extra effect                   | the data, api or action step that writes that table |
| type or contract error                    | the compiler (a lowering bug or an edge between steps) |
| replay miss, empty precondition, no copy  | the verification data — never a step |
| agent output wrong                        | the agent's instructions |
| a step that failed                        | that step, by its kind |

An attribution is ``{"target", "step", "kind", "reason"}`` where ``target`` is
one of ``decision_table``, ``transform``, ``data_step``, ``api_step``,
``code``, ``agent_instructions``, ``compiler``, ``verification_data``,
``workflow``.
"""

from __future__ import annotations

import re
from typing import Optional

_TARGET_BY_KIND = {"decision": "decision_table", "transform": "transform", "data": "data_step",
                   "api": "api_step", "code": "code", "agent": "agent_instructions",
                   "connector": "api_step", "condition": "workflow", "human_review": "workflow",
                   "other": "workflow"}

#: Gateway error types that are the verification data's fault, not a step's.
_DATA_ERRORS = ("replay_miss", "copy_unavailable")
#: Error types that say two steps disagree about a record: the compiler's edge.
_CONTRACT_ERRORS = ("output_contract_error",)

_STEP_PATH = re.compile(r"^step_(.+?)_output(?:\.|\[|$)")


def step_of_path(path: str) -> Optional[str]:
    m = _STEP_PATH.match(path or "")
    return m.group(1) if m else None


def _error_type(error: str) -> str:
    m = re.search(r'"error_type"\s*:\s*"([a-z_]+)"', error or "")
    if m:
        return m.group(1)
    m = re.match(r"^([a-z_]+):", (error or "").strip())
    return m.group(1) if m else ""


def for_failed_step(step_id: str, kinds: dict, error: str) -> dict:
    kind = kinds.get(step_id, "other")
    etype = _error_type(error)
    if etype in _DATA_ERRORS or "replay_miss" in (error or "") or "copy_unavailable" in (error or ""):
        return {"target": "verification_data", "step": step_id, "kind": kind,
                "reason": f"the verification had no data for this call ({etype or 'missing'})"}
    if etype in _CONTRACT_ERRORS or "does not match its output" in (error or "") \
            or "do not match its input" in (error or ""):
        return {"target": "compiler", "step": step_id, "kind": kind,
                "reason": "the step's input or output does not match the record another step uses"}
    return {"target": _TARGET_BY_KIND.get(kind, "workflow"), "step": step_id, "kind": kind,
            "reason": f"the step failed: {(error or '')[:300]}"}


def for_output(path: str, kinds: dict, problem: str) -> dict:
    step = step_of_path(path)
    kind = kinds.get(step or "", "other")
    target = _TARGET_BY_KIND.get(kind, "workflow")
    return {"target": target, "step": step, "kind": kind, "reason": f"{path} {problem}"}


def for_decision(step_id: str, problem: str) -> dict:
    return {"target": "decision_table", "step": step_id, "kind": "decision", "reason": problem}


def for_effect(table: str, connection: Optional[str], effects_by_step: dict, problem: str) -> dict:
    writers = [sid for sid, e in effects_by_step.items()
               if table.lower() in e.writes and (connection is None or e.connection == connection)]
    if len(writers) == 1:
        kind = effects_by_step[writers[0]].kind
        return {"target": _TARGET_BY_KIND.get(kind, "data_step"), "step": writers[0], "kind": kind,
                "reason": problem}
    if writers:
        return {"target": "data_step", "step": writers[-1], "kind": "data", "candidates": writers,
                "reason": problem}
    # No step writes the table: the workflow lacks the step (or the expectation is wrong).
    return {"target": "workflow", "step": None, "kind": "", "reason": f"{problem} — no step writes {table}"}


def for_data(problem: str) -> dict:
    return {"target": "verification_data", "step": None, "kind": "", "reason": problem}
