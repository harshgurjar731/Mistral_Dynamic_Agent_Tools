"""
The typed workflow graph (design §8.5).

``WorkflowIR`` is what the compiler checks before anything is built; the
``WorkflowDefinition`` the engine runs is lowered from it (``lower.py``).
Types are JSON Schema (the checkable subset of §8.2); a property may carry
``x-catalog: "CONNECTION/entity.field"`` saying which system field it is.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

NodeKind = Literal["data", "api", "action", "transform", "decision", "code", "agent", "human_review",
                   "condition", "loop", "subflow", "connector", "blocked"]


class Port(BaseModel):
    name: str
    type: dict = Field(default_factory=dict)
    required: bool = True


class EffectDecl(BaseModel):
    connection: str
    entity: str
    action: Literal["insert", "update", "delete", "upsert", "send", "publish", "put"] = "update"
    business_key: list[str] = Field(default_factory=list)
    operation: Optional[str] = None
    #: True when the table is a guess (the step's tables named before its SQL is
    #: written), False when the step's SQL or operation says it writes it.
    inferred: bool = False


class Node(BaseModel):
    id: str
    kind: NodeKind
    label: str = ""
    purpose: str = ""
    inputs: list[Port] = Field(default_factory=list)
    outputs: list[Port] = Field(default_factory=list)
    uses: list[str] = Field(default_factory=list)
    effects: list[EffectDecl] = Field(default_factory=list)
    config: dict = Field(default_factory=dict)
    process_refs: list[str] = Field(default_factory=list)
    requirement_refs: list[str] = Field(default_factory=list)
    kind_reason: str = ""
    parallel_group: Optional[str] = None
    timeout_ms: Optional[int] = None
    #: Steps whose results this one needs (the plan's ``depends_on``): the build
    #: runs a step nothing leads to right after the latest of them.
    depends_on: list[str] = Field(default_factory=list)


class Edge(BaseModel):
    source: str          # "node_id.port" or "input.name"
    target: str          # "node_id.port" or "output.name"
    when: Optional[str] = None
    order_only: bool = False     # a sequencing edge (next_steps) carrying no data


class SystemUse(BaseModel):
    business_system: str = ""
    connection: Optional[str] = None
    entities: list[str] = Field(default_factory=list)
    access_needed: Literal["read", "read_write"] = "read"


class Diagnostic(BaseModel):
    code: str
    severity: Literal["blocker", "error", "warning", "info"] = "error"
    node: Optional[str] = None
    port: Optional[str] = None
    message: str
    fix: str = ""
    owner: Optional[str] = None          # the planner layer at fault (issue routing)

    def to_issue(self) -> dict:
        return {"severity": "error" if self.severity in ("blocker", "error") else self.severity,
                "code": f"ir.{self.code}", "step_id": self.node, "message": self.message,
                "fix": self.fix, "blocker": self.severity == "blocker", "owner": self.owner}


class WorkflowIR(BaseModel):
    ir_version: Literal[1] = 1
    name: str
    description: str = ""
    inputs: list[Port] = Field(default_factory=list)
    outputs: list[Port] = Field(default_factory=list)
    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    systems: list[SystemUse] = Field(default_factory=list)
    entry: Optional[str] = None
    fingerprints: dict[str, str] = Field(default_factory=dict)
    #: Run input name → its example value (C10).
    examples: dict = Field(default_factory=dict)
    #: What the user approved at plan review: ``automatic_actions`` (node ids
    #: whose external effects need no review, E3), ``partial_completion``
    #: (writes to several systems without compensation, E5), ``unreviewed_writes``
    #: (writes that cannot be repeated safely, E2).
    approvals: dict = Field(default_factory=dict)

    def node(self, node_id: str) -> Optional[Node]:
        return next((n for n in self.nodes if n.id == node_id), None)

    def system_for(self, connection: str) -> Optional[SystemUse]:
        return next((s for s in self.systems if s.connection == connection), None)
