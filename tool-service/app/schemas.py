"""
Pydantic schemas for Tool Service API requests and responses.
"""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


# ── Synthesis ───────────────────────────────────────────────────────────────

class SynthesizeRequest(BaseModel):
    """SynthesisSpec v2 — what to build, for whom, and how to tell it works.

    v1 callers (``parameters`` + ``required`` + prose ``expected_output_shape``)
    are still accepted; ``input_schema`` takes precedence when both are sent.
    """
    name: str
    description: str
    purpose: str = "tool"                       # "tool" | "activity"
    kind: Optional[str] = None                  # "pure" | "http"; inferred from api_details
    parameters: dict = Field(default_factory=dict)
    input_schema: Optional[dict] = None
    required: list[str] = Field(default_factory=list)
    output_schema: Optional[dict] = None
    # [{"input": {...}, "output": {...}, "note": "how the output follows"}]
    examples: list[dict] = Field(default_factory=list)
    api_details: str = "No external API. This is a pure computation using the standard library."
    expected_output_shape: str = ""
    secrets: list[str] = Field(default_factory=list)
    side_effects: str = "none"                  # none | read-only | write | delete
    http_fixtures: list[dict] = Field(default_factory=list)
    origin: str = "explicit"                    # chat | workflow | explicit | runtime | import
    # Declared so they reach SynthesisSpec: an undeclared field is dropped by
    # model_dump(), which silently lost a rebuild's failure and comment.
    # A rebuild after a run-time failure: previous_code, runtime_error, comment, …
    feedback: dict = Field(default_factory=dict)
    # Inputs earlier versions failed on; every new version must pass them.
    regression_inputs: list[dict] = Field(default_factory=list)
    # Industry rules, formulas and standards the code must follow:
    # [{"ref", "title", "category", "force", "body", "jurisdiction", "as_of"}]
    industry_knowledge: list[dict] = Field(default_factory=list)
    # The rules of the business-process stage an activity performs: its decision
    # and outcome conditions, controls, exceptions and data, as text.
    process_stage: str = ""
    # The user's own requirements this code carries out, quoted from their
    # request: [{"id": "req:…", "type", "text", "quote"}].
    requirements: list[dict] = Field(default_factory=list)
    # Where the code sits in its workflow: its purpose, and what the steps
    # before and after it send and read.
    workflow_context: str = ""


class SynthesizeResponse(BaseModel):
    """Outcome of a synthesis job (or its state while it runs)."""
    # approved | pending_approval | failed | spec_invalid | running | queued | interrupted
    status: str
    tool_name: str
    message: str = ""
    purpose: Optional[str] = None
    tool_id: Optional[int] = None
    version: Optional[int] = None
    job_id: Optional[str] = None
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    review_required: bool = False
    fault: Optional[str] = None
    input_schema: Optional[dict] = None
    output_schema: Optional[dict] = None
    report: Optional[dict] = None


class JobResponse(BaseModel):
    job_id: str
    status: str
    tool_name: str
    purpose: Optional[str] = None
    joined_existing: bool = False
    result: Optional[dict] = None
    events: int = 0


# ── Execution ──────────────────────────────────────────────────────────────

class ExecuteRequest(BaseModel):
    """Request to execute a stored tool. ``version`` pins an exact version.

    ``vault``: the caller holds a vault and can supply credentials. When the
    version declares a secret the caller has not looked up (``secret_names``)
    and the environment cannot supply, the call is answered 428 with the names
    it needs, so the caller resolves exactly those and calls again.
    ``secrets`` holds what the caller resolved; it wins over the environment.
    """
    arguments: dict = Field(default_factory=dict)
    version: Optional[int] = None
    vault: bool = False
    secrets: Optional[dict[str, str]] = None
    secret_names: Optional[list[str]] = None
    #: Contract v3: ``{"url", "token", "mode", "as_of"}`` — where the code's
    #: ports reach the gateway, with the run token the caller minted for the step.
    gateway: Optional[dict] = None


class ExecuteResponse(BaseModel):
    result: Any
    tool_name: str
    version: Optional[int] = None


# ── Tool Management ───────────────────────────────────────────────────────

class ToolResponse(BaseModel):
    """One tool version."""
    id: int
    name: str
    hash: str
    version: str
    version_no: int = 1
    is_active: bool = False
    schema: dict
    output_schema: Optional[dict] = None
    status: str
    source_code: Optional[str] = None
    sandbox_output: Optional[str] = None
    created_at: Optional[datetime] = None
    mcp_published: bool = False
    mcp_server_name: Optional[str] = None
    purpose: str = "tool"
    kind: str = "pure"
    side_effects: str = "none"
    review_required: bool = False
    spec: Optional[dict] = None
    report: Optional[dict] = None
    #: Names the code reads from ``_secrets`` — in listings too, so a caller can
    #: check credentials without fetching every full specification.
    secrets: list[str] = Field(default_factory=list)

    class Config:
        from_attributes = True


class ToolListResponse(BaseModel):
    tools: list[ToolResponse]
    count: int


class ApproveRejectResponse(BaseModel):
    status: str
    message: str
    tool_name: str


class ToolUpdateRequest(BaseModel):
    """Request to update a tool's code and description (saved as a new version)."""
    source_code: str
    description: str
    # Omitted (None) leaves the existing purpose unchanged.
    purpose: Optional[str] = None


class ToolImportRequest(BaseModel):
    """Install a tool from known-good source, bypassing synthesis (deployment packages)."""
    name: str
    schema: dict
    source_code: str
    hash: str
    version: str = "1.0.0"
    purpose: str = "tool"
    #: Keep this version number when the name has no version with it yet, so a
    #: workflow's pinned steps resolve on this instance too.
    version_no: Optional[int] = None
