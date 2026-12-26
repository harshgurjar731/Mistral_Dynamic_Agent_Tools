"""
Choosing a node's kind, deterministically (design §9.1).

Rules in order; the first that applies wins. Every choice carries its reason,
shown at plan review.

K0  touches a business system with no linked connection → ``blocked``
K1  a person approves, corrects or decides             → ``human_review``
K2  reads or writes SQL entities on a linked connection → ``data``
K3  calls a catalogued API / MCP operation (a connector) → ``api``
K4  sends mail, publishes, moves files                  → ``action``     (phase 4)
K5  chooses an outcome by rules                         → ``decision``   (phase 5)
K6  computes fields with the expression language        → ``transform``  (phase 5)
K7  needs judgement or prose                            → ``agent``
K8  anything else deterministic                         → ``code``

K4–K6 need the adapters and the expression language of later phases; until
then their nodes keep the kind the planner chose (``code`` or ``agent``) and the
reason says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class KindChoice:
    kind: str
    rule: str
    reason: str


def select(*, capability_kind: str, step_type: Optional[str] = None, database: Optional[str] = None,
           unlinked_system: Optional[str] = None, connector: Optional[str] = None,
           agent_reads_database: Optional[str] = None) -> KindChoice:
    """``capability_kind``: the planner's agent | activity | connector;
    ``step_type``: the planned graph's step type (human_review, condition, transform …);
    ``database``: the connection a data step uses; ``unlinked_system``: a system the
    node touches that has no connection yet."""
    if unlinked_system:
        return KindChoice("blocked", "K0", f"It uses {unlinked_system}, which is not connected yet — "
                                           "connect or link it; it is never reached from code with a credential.")
    if step_type == "human_review" or capability_kind == "human_review":
        return KindChoice("human_review", "K1", "A person approves or corrects the result here.")
    if step_type in ("condition", "transform"):
        return KindChoice(step_type, "graph", f"Planned as a {step_type} step.")
    if database:
        return KindChoice("data", "K2", f"It reads or writes tables of {database}: one SQL statement "
                                        "(or a write set) run by the gateway.")
    if connector or capability_kind == "connector":
        return KindChoice("api", "K3", f"It calls the connector {connector or ''}".rstrip() + ".")
    if capability_kind == "agent":
        why = "It needs judgement or writes prose."
        if agent_reads_database:
            why += f" It reads {agent_reads_database} with the gateway's database tools."
        return KindChoice("agent", "K7", why)
    return KindChoice("code", "K8", "Deterministic work with no system access: generated code, "
                                    "tested in the runner (decision tables and expressions arrive later).")
