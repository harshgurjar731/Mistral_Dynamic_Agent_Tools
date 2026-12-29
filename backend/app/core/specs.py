"""
Specs — Typed carriers for the decisions each orchestration layer makes.

The orchestrators used to produce their whole output in one LLM call: a single
completion returned an agent's name, tier, model, temperature, tools,
connectors, libraries and instructions together, and a single completion
returned an entire workflow DAG. One call juggling nine concerns answers each
of them shallowly — the instructions in particular came back as a sentence
often short enough to trip the length fallback.

Each field group below is now decided by its own layer, in its own completion,
against a prompt that asks about nothing else. These dataclasses are how those
independent decisions accumulate into one object.

Every field a layer owns is Optional and defaults to ``None`` — meaning "no
layer has decided this yet". ``merge_from`` relies on that: it copies only what
the other spec actually set, so a ParallelGroup branch that decided one facet
cannot blank out a sibling's work when the branches are merged back together.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field, fields
from typing import Any, Optional


def _merge_optional(target: Any, other: Any) -> None:
    """Copy every field ``other`` actually set onto ``target``.

    A field is "set" when it is not ``None``. Empty list and empty dict are
    real decisions — "this agent needs no connectors" is an answer, not a
    silence — so they are copied like any other value.
    """
    for f in fields(target):
        value = getattr(other, f.name, None)
        if value is None:
            continue
        existing = getattr(target, f.name, None)
        # ``rationale`` accumulates across layers rather than being replaced;
        # every layer contributes the reasoning behind its own decision.
        if f.name == "rationale" and isinstance(existing, dict) and isinstance(value, dict):
            existing.update(value)
            continue
        setattr(target, f.name, value)


# ── Agent orchestration ─────────────────────────────────────────────────────


@dataclass
class RequirementSpec:
    """What the user actually needs — decided by RequirementAnalysisLayer.

    Every downstream agent layer reads this instead of re-reading the raw
    query, so each of them reasons about a structured problem statement rather
    than re-deriving the same understanding from scratch.
    """

    intent: str = ""
    task_type: str = ""             # lookup | analysis | generation | transformation | conversation
    domain: str = ""                # free-text domain label, e.g. "mortgage lending"
    deliverable: str = ""           # what the user should be holding at the end
    complexity: str = "moderate"    # simple | moderate | complex
    modality: str = "text"          # text | image | mixed

    # Capability signals. Each maps to a downstream layer's central question,
    # so that layer starts from a yes/no rather than an open-ended judgement.
    needs_realtime_data: bool = False
    needs_documents: bool = False
    needs_external_system: bool = False
    needs_relationship_reasoning: bool = False
    needs_computation: bool = False

    success_criteria: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    risk_factors: list[str] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)

    def as_prompt_block(self) -> str:
        """Render for injection into a downstream layer's user prompt."""
        return json.dumps(
            {
                "intent": self.intent,
                "task_type": self.task_type,
                "domain": self.domain,
                "deliverable": self.deliverable,
                "complexity": self.complexity,
                "modality": self.modality,
                "needs_realtime_data": self.needs_realtime_data,
                "needs_documents": self.needs_documents,
                "needs_external_system": self.needs_external_system,
                "needs_relationship_reasoning": self.needs_relationship_reasoning,
                "needs_computation": self.needs_computation,
                "success_criteria": self.success_criteria,
                "constraints": self.constraints,
                "risk_factors": self.risk_factors,
                "unknowns": self.unknowns,
            },
            indent=2,
        )


#: Moderation categories, per Mistral moderation model version. These mirror
#: ``routes.agents.GuardrailCategoryThresholdsRequest`` — the platform's own
#: guardrail surface — so a decision made here is expressible verbatim as the
#: agent-creation payload it becomes.
V1_CATEGORIES = (
    "sexual", "hate_and_discrimination", "violence_and_threats",
    "dangerous_and_criminal_content", "selfharm", "health", "financial", "law", "pii",
)
V2_CATEGORIES = (
    "sexual", "hate_and_discrimination", "violence_and_threats", "dangerous",
    "criminal", "selfharm", "health", "financial", "law", "pii", "jailbreaking",
)


@dataclass
class GuardrailSpec:
    """Mistral guardrail configuration for one agent.

    Decided by GuardrailConfigLayer from the *assembled* configuration rather
    than from the raw query: an agent holding a database tool and a write-
    capable connector warrants different moderation from one that summarises
    text, and that is only knowable once the capability layers have reported.

    This is the platform's own guardrail mechanism — a moderation model that
    scores every turn against named categories and blocks above a threshold —
    not prose appended to the agent's instructions. Instructions are advice the
    model may disregard; this is enforced outside it. ``as_request`` produces
    exactly the dict ``agent_service.build_guardrails`` consumes, so the
    decision reaches agent creation without a translation step that could drift.
    """

    #: False leaves the agent with no guardrail config at all, which is correct
    #: for an agent whose subject matter carries no moderation risk.
    enabled: bool = False
    version: str = "v2"                 # v1 | v2 — v2 adds jailbreaking, splits dangerous/criminal
    action: str = "block"               # block | none  (none scores but does not stop the turn)
    #: Category -> score at which that category trips. Lower is stricter.
    #: Categories left out use the moderation model's own default.
    thresholds: dict[str, float] = field(default_factory=dict)
    #: True scores only the categories named above, ignoring the rest.
    ignore_other_categories: bool = False
    #: Fail closed when moderation itself errors.
    block_on_error: bool = True

    #: Not part of the Mistral config — a bound on the agent's tool-call loop,
    #: enforced by the execution layer. Kept here because it is decided by the
    #: same layer for the same reason.
    max_tool_rounds: int = 5

    rationale: str = ""

    def categories(self) -> tuple[str, ...]:
        return V1_CATEGORIES if self.version == "v1" else V2_CATEGORIES

    def as_request(self) -> Optional[dict]:
        """The guardrail dict for agent creation, or None when not configured."""
        if not self.enabled:
            return None
        moderation: dict[str, Any] = {"action": self.action}
        if self.ignore_other_categories:
            moderation["ignore_other_categories"] = True
        valid = self.categories()
        thresholds = {
            k: v for k, v in self.thresholds.items()
            if k in valid and isinstance(v, (int, float))
        }
        if thresholds:
            moderation["custom_category_thresholds"] = thresholds
        key = "moderation_llm_v1" if self.version == "v1" else "moderation_llm_v2"
        return {"block_on_error": self.block_on_error, key: moderation}

    def describe(self) -> dict:
        """Flat view for the timeline, ordered strictest category first."""
        return {
            "enabled": self.enabled,
            "version": self.version,
            "action": self.action,
            "block_on_error": self.block_on_error,
            "ignore_other_categories": self.ignore_other_categories,
            "max_tool_rounds": self.max_tool_rounds,
            # Strictest first, but a disabled category (1.0) sorts last: it is
            # an exemption, not the most permissive setting on a scale.
            "thresholds": [
                {"category": k, "threshold": v, "disabled": v >= 1.0}
                for k, v in sorted(
                    self.thresholds.items(), key=lambda kv: (kv[1] >= 1.0, kv[1])
                )
            ],
            "rationale": self.rationale,
        }



@dataclass
class OversightSpec:
    """Where a person takes part in what an agent does."""

    model: str = "not_applicable"       # human_in_the_loop | human_on_the_loop | human_out_of_the_loop | not_applicable
    applies_to: str = "every_transaction"   # | exceptions_only | sample | threshold_based
    threshold: str = ""
    sample_rate: float = 0.0
    reviewer_role: str = ""
    approval_sla: str = ""

    def to_dict(self) -> dict:
        return {"model": self.model, "applies_to": self.applies_to, "threshold": self.threshold,
                "sample_rate": self.sample_rate, "reviewer_role": self.reviewer_role,
                "approval_sla": self.approval_sla}


@dataclass
class ArchetypeSpec:
    """What shape of agent a capability needs — decided by AgentArchetypeLayer.

    ``source`` names the tier that decided ``primary_type``: document (the
    process document declared it), guidance (a best-practice item's effect),
    rules (the built-in mapping from the execution profile), llm, or default.
    """

    primary_type: str = "task"          # task | goal | conversational | none
    patterns: list[str] = field(default_factory=list)
    sub_agents: list[dict] = field(default_factory=list)
    action_authority: str = "draft"
    reversibility: str = "reversible"
    oversight: OversightSpec = field(default_factory=OversightSpec)
    reflection_criteria: list[str] = field(default_factory=list)
    model_preference: str = "platform_default"
    #: A request, not a guarantee: the rules engine's limit still caps it.
    max_tool_rounds: Optional[int] = None
    source: str = "default"
    confidence: str = "medium"
    rationale: str = ""
    #: Guidance items that decided or shaped this archetype.
    guidance_ids: list[int] = field(default_factory=list)
    #: Where the tiers disagreed, in words — shown to the user.
    conflicts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "primary_type": self.primary_type, "patterns": list(self.patterns),
            "sub_agents": list(self.sub_agents), "action_authority": self.action_authority,
            "reversibility": self.reversibility, "oversight": self.oversight.to_dict(),
            "reflection_criteria": list(self.reflection_criteria),
            "model_preference": self.model_preference, "max_tool_rounds": self.max_tool_rounds,
            "source": self.source, "confidence": self.confidence, "rationale": self.rationale,
            "guidance_ids": list(self.guidance_ids), "conflicts": list(self.conflicts),
        }

@dataclass
class AgentSpec:
    """One agent's full configuration, assembled facet by facet.

    Each field group is commented with the layer that owns it. No layer writes
    outside its own group, which is what makes the ParallelGroup merge safe.
    """

    # IdentityLayer — tier drives the naming convention, so the two are one
    # decision rather than two.
    agent_name: Optional[str] = None
    description: Optional[str] = None
    tier: Optional[str] = None

    # ToolSelectionLayer
    tools: Optional[list[str]] = None

    # ConnectorSelectionLayer
    connectors: Optional[list[str]] = None

    # LibrarySelectionLayer
    document_library_ids: Optional[list[str]] = None
    knowledge_graph: Optional[bool] = None
    #: Set when the agent needs its own documents but no existing library fits.
    #: LibraryProvisioningLayer creates it empty so the user can fill it later —
    #: an agent wired to a library that does not exist yet is more useful than
    #: one silently left without documents it was designed around.
    requested_library: Optional[dict] = None

    # ModelSelectionLayer
    model: Optional[str] = None
    temperature: Optional[float] = None

    # GuardrailConfigLayer
    guardrails: Optional[GuardrailSpec] = None

    # AgentRuleSelectionLayer — optional agent rules chosen for this agent,
    # as ``[{rule_id, name, reason, source}]``. Always-on rules are not listed;
    # they apply to every agent regardless.
    rules: Optional[list[dict]] = None

    # InstructionAuthoringLayer
    agent_instructions: Optional[str] = None

    # AgentAssemblyLayer
    agent_id: Optional[str] = None

    # AgentArchetypeLayer — the agent's type, patterns and oversight.
    archetype: Optional[ArchetypeSpec] = None

    # Per-facet reasoning, keyed by layer name. Surfaced to the UI so a user
    # can see why each decision went the way it did.
    rationale: dict[str, str] = field(default_factory=dict)

    def merge_from(self, other: "AgentSpec") -> None:
        _merge_optional(self, other)

    def copy(self) -> "AgentSpec":
        return copy.deepcopy(self)

    def to_config(self) -> dict:
        """Flatten to the dict shape the rest of the codebase already expects.

        Agent creation, the ontology autotagger and the SSE payloads were all
        written against the flat config the single-call orchestrator returned.
        Keeping that shape here means the decomposition stops at the pipeline
        boundary instead of rippling through every consumer.
        """
        from app.config import settings

        return {
            "agent_name": self.agent_name or "Dynamic Agent",
            "description": self.description or "Dynamically created agent",
            "tier": self.tier or "foundation",
            "model": self.model or settings.DEFAULT_AGENT_MODEL,
            "temperature": self.temperature if self.temperature is not None else 0.5,
            "tools": list(self.tools or []),
            "connectors": list(self.connectors or []),
            "document_library_ids": list(self.document_library_ids or []),
            "knowledge_graph": bool(self.knowledge_graph),
            "agent_instructions": self.agent_instructions or "",
            # The Mistral guardrail payload, or None. Never rendered into the
            # instructions — the platform enforces this outside the model.
            "guardrails": self.guardrails.as_request() if self.guardrails else None,
            "guardrail_spec": self.guardrails,
            "rules": list(self.rules or []),
            "rationale": dict(self.rationale),
        }


# ── Workflow orchestration ──────────────────────────────────────────────────


@dataclass
class CapabilitySpec:
    """One capability a goal requires — produced by GoalDecompositionLayer.

    Deliberately not an agent: decomposition decides *what work must happen*,
    and the reuse layer decides separately whether an agent for it already
    exists. Collapsing those two questions is what previously let the planner
    invent agents that were already in the inventory.
    """

    id: str = ""
    name: str = ""
    purpose: str = ""
    tier: str = "domain"                # foundation | domain | use_case
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    parallelisable: bool = False

    # Filled by ExecutionModeLayer. Decomposition states the work; this says
    # how it runs, judged against the platform's inventory and against cost.
    kind: str = "agent"                 # agent | activity | connector | human_review
    mode_rationale: str = ""
    agent_needs_tools: bool = False
    #: The user said this step is not an agent ("only step 1 is an agent"): a
    #: build that fails is reported, never handed to an agent instead.
    code_only: bool = False
    #: For kind "connector": the attachable connector chosen for it.
    connector_id: Optional[str] = None

    # Filled by CapabilityReuseLayer.
    reuse_agent_id: Optional[str] = None
    reuse_reason: Optional[str] = None
    #: Whether a reused agent's safety posture actually fits this workflow.
    #: "insufficient" forces a create — see the reuse layer.
    guardrail_fit: Optional[str] = None
    guardrail_gap: Optional[str] = None

    # Filled by AgentArchetypeLayer, for kind "agent": what shape of agent.
    archetype: Optional[ArchetypeSpec] = None
    #: Set by PatternExpansionLayer on a capability it added (a planner or a
    #: sub-agent), naming the capability it was expanded from.
    expanded_from: Optional[str] = None

    # Filled by AgentDesignLayer.
    spec: Optional[AgentSpec] = None

    # Filled by GoalDecompositionLayer when the run has process knowledge: the
    # process stage this capability performs, or why it is not one.
    process_stage: Optional[str] = None
    process_deviation: Optional[str] = None

    # Filled by GoalDecompositionLayer when the run has a requirements list
    # (``RequirementLedgerLayer``): the ``req:…`` ids of the requirements this
    # capability carries out. Each one reaches the capability's code or agent.
    requirement_refs: list[str] = field(default_factory=list)


@dataclass
class WorkflowSpec:
    """A workflow under construction, accumulated across the planning layers."""

    goal: str = ""
    workflow_name: Optional[str] = None
    description: Optional[str] = None

    # ResourceInventoryLayer
    inventory: dict = field(default_factory=dict)

    # RequirementLedgerLayer — the user's text as numbered, quoted requirements:
    # [{"id": "req:…", "type", "text", "quote", "source", "status"?, "reason"?}],
    # and a short summary of the goal that prompts use in place of a long text.
    ledger: list[dict] = field(default_factory=list)
    goal_summary: str = ""

    # GoalDecompositionLayer / CapabilityReuseLayer / AgentDesignLayer
    capabilities: list[CapabilitySpec] = field(default_factory=list)

    # DataContractLayer — the records passed between steps:
    # {"records": {name: {"description", "origin", "schema"}},
    #  "bindings": {capability_id: {"consumes": [...], "produces": name | None}}}
    data_contract: Optional[dict] = None

    # AgentProvisioningLayer — the flat dicts the DAG prompts consume.
    provisioned_agents: list[dict] = field(default_factory=list)

    # StepTopologyLayer — steps without data flow wired in yet.
    topology: Optional[dict] = None

    # DataFlowLayer — the same steps with templates, arguments and variables.
    dag: Optional[dict] = None

    # WorkflowGuardrailLayer
    guardrails: Optional[dict] = None

    # PersistenceLayer / RegistrationLayer
    definition: Any = None
    mistral_workflow_id: Optional[str] = None

    rationale: dict[str, str] = field(default_factory=dict)


@dataclass
class WorkflowRevisionSpec:
    """A change to a saved workflow, accumulated across the revision layers.

    Nothing here is written to the stored workflow — the pipeline produces a
    proposal, and applying it is a separate, explicit step.
    """

    workflow_name: str = ""
    instruction: str = ""
    focus_step_ids: list[str] = field(default_factory=list)
    origin: str = "editor"                       # editor | planner

    #: A failed run the change should fix (None: the latest run, if it failed).
    execution_id: Optional[str] = None

    # RevisionContextLayer
    base: dict = field(default_factory=dict)     # the stored definition, as JSON
    base_hash: Optional[str] = None
    saved_at: Any = None                         # when the stored definition was last saved
    catalog: dict = field(default_factory=dict)  # agents, activities, connectors
    base_issues: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)   # earlier turns

    # RevisionDiagnosisLayer — the failed run read for the analysis:
    # {"execution_id", "status", "error", "failed_steps": [...]}.
    diagnosis: dict = field(default_factory=dict)

    # RevisionIntentLayer — or given directly, for a deterministic edit.
    operations: list[dict] = field(default_factory=list)
    #: Activity code to repair: [{"step_id", "tool_name", "problem", "change"}],
    #: then the outcome of each rebuild ("status", "version", "message").
    code_fixes: list[dict] = field(default_factory=list)
    #: The fix plan shown to the user and updated live: [{"id", "kind",
    #: "title", "detail", "status", "note"}].
    plan: list[dict] = field(default_factory=list)
    operations_given: bool = False
    summary: str = ""
    clarification: str = ""
    reasoning: str = ""

    # RevisionApplyLayer / RevisionNormaliseLayer
    proposed: Optional[dict] = None
    outcomes: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    # RevisionValidationLayer / RevisionDiffLayer
    validation: Optional[dict] = None
    diff: Optional[dict] = None

    #: Edits and code fixes in the model's answer that could not be used, and why.
    dropped: list[str] = field(default_factory=list)
    #: What the failed run's step was really given (``resume.ResumePlan``), when it can be read.
    recorded: Any = None
    #: The fix tried on that input: {"status": passed|failed|not_tried, "steps", "error", "reason"}.
    proof: Optional[dict] = None
    #: Why the turn made no change (``app.workflow_revisions.problems``).
    problem: Optional[dict] = None

    # RevisionProposalLayer
    revision_id: Optional[str] = None
    status: str = "proposed"


# ── Code requirements (tools and activities) ────────────────────────────────


@dataclass
class CodeNeed:
    """Something the platform must be able to execute, before anyone has
    decided whether it already exists or what exactly it is.

    Every entry point that can cause code to be built — the chat pipeline's
    capability gap, the workflow planner's activity gap, an explicit request,
    and a workflow step whose activity has gone missing at run time — produces
    one of these and hands it to the code-requirement pipeline
    (``app.layers.codegen``). They used to each build their own specification,
    differently.
    """

    purpose: str = "tool"               # tool | activity
    origin: str = "explicit"            # chat | workflow | explicit | runtime | feedback
    intent: str = ""                    # what is needed, in words
    name_hint: str = ""
    goal: str = ""                      # the wider goal, for context
    #: Workflow capability this need serves: {"id", "name", "purpose", "inputs", "outputs"}.
    capability: dict = field(default_factory=dict)
    #: The workflow's data contract for this activity: {"input_schema", "output_schema"} it
    #: must have exactly (``DataContractLayer``). Empty: no contract.
    contract: dict = field(default_factory=dict)
    #: Neighbouring capabilities — what feeds this step and what reads its output.
    upstream: list[dict] = field(default_factory=list)
    downstream: list[dict] = field(default_factory=list)
    #: What the user said when asking for a retry, oldest first — instructions
    #: the specification must follow.
    guidance: list[str] = field(default_factory=list)
    #: A partial specification a caller already has (e.g. the chat gap
    #: decision's parameters). Refined, not trusted.
    draft: dict = field(default_factory=dict)
    #: A complete stored requirement (runtime recovery) — skips authoring.
    requirement: Optional[dict] = None
    #: Industry knowledge the code must follow — rules, thresholds, formulas,
    #: standards — from the run's industry pack, ranked for this need
    #: (``app.knowledge.industry.code_items``). Empty: none in scope.
    industry_knowledge: list[dict] = field(default_factory=list)
    #: The rules of the business-process stage this code performs — its
    #: decision and outcome conditions, controls, regulations, exceptions,
    #: risks and data (``app.process.pipeline.code_text``). Empty: process
    #: knowledge is off, or the step performs no stage.
    process_stage: str = ""
    #: The user's own requirements this code carries out, word for word from
    #: the request (``app.requirements``): ``[{"id", "type", "text", "quote"}]``.
    #: Empty: the run has no requirements list.
    requirements: list[dict] = field(default_factory=list)
    #: Worked examples fixed before authoring: this step's part of the approved
    #: example runs (``ScenarioBlueprintLayer``), ``[{"input", "output", "note"}]``.
    #: They head the specification's examples whatever the author writes, so the
    #: record one step is built to produce is the record the next is built to read.
    examples: list[dict] = field(default_factory=list)
    #: Contract v3 (``CODE_CONTRACT``): the gateway operations the code may call
    #: through ``ports`` — ``[{"ref", "effect", "port", "description"}]``. Empty: none.
    ports: list[dict] = field(default_factory=list)
    #: Where the step sits in its workflow, for the code writer: what it is for,
    #: what the steps before it send, what the steps after it read.
    workflow_context: str = ""
    #: Inputs made of what the activities before it, already built, really
    #: returned on the example runs. The code must run on each without error.
    real_inputs: list[dict] = field(default_factory=list)


@dataclass
class CodeRequirement:
    """SynthesisSpec v2 as the backend authors it — the tool service's contract."""

    name: str = ""
    description: str = ""
    purpose: str = "tool"
    kind: str = "pure"
    input_schema: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})
    output_schema: Optional[dict] = None
    examples: list[dict] = field(default_factory=list)
    api_details: str = "No external API. This is a pure computation using the standard library."
    secrets: list[str] = field(default_factory=list)
    side_effects: str = "none"
    http_fixtures: list[dict] = field(default_factory=list)
    origin: str = "explicit"
    #: A rebuild after a run-time failure: the failed code, the error, the
    #: user's comment and the failing input (see the tool service's spec).
    feedback: dict = field(default_factory=dict)
    #: For an activity that checks what an earlier step produced (moderation,
    #: compliance, completeness): each rule it enforces, as
    #: ``{"code": "missing_decision_reasons", "requirement": "<what must be present>"}``.
    #: Copied onto the agents whose output it checks, so they meet the rules
    #: instead of failing them (``output_contracts.attach_output_contracts``).
    checks: list[dict] = field(default_factory=list)
    #: Inputs earlier versions failed on; every new version must pass them.
    regression_inputs: list[dict] = field(default_factory=list)
    #: The industry knowledge the code was specified against, sent to the tool
    #: service so the generator and its reference implementation follow it, and
    #: kept with the requirement so every rebuild follows it too.
    industry_knowledge: list[dict] = field(default_factory=list)
    #: The ``industry:N`` refs the specification author said it applied. Not sent.
    industry_refs: list[str] = field(default_factory=list)
    #: The process stage's rules the code was specified against, sent to the
    #: tool service like the industry knowledge and kept for every rebuild.
    process_stage: str = ""
    #: The process refs (``control:x``, ``exception:y`` …) the author applied. Not sent.
    process_refs: list[str] = field(default_factory=list)
    #: The user's requirements the code was specified against (word for word),
    #: sent to the tool service so the generator sees the rule itself and not
    #: only the author's paraphrase, and kept for every rebuild.
    requirements: list[dict] = field(default_factory=list)
    #: The ``req:…`` ids the author said its specification applies. Not sent.
    requirement_refs: list[str] = field(default_factory=list)
    #: Requirements the author could not apply, with why: ``[{"ref", "reason"}]``. Not sent.
    requirements_not_applied: list[dict] = field(default_factory=list)
    #: Fixed examples the author believes are wrong, with why:
    #: ``[{"example": <1-based index>, "reason"}]``. Not sent; the example stays.
    example_disputes: list[dict] = field(default_factory=list)
    #: The step's place in its workflow (``CodeNeed.workflow_context``), sent to the
    #: code writer as background and kept for every rebuild.
    workflow_context: str = ""
    #: v2: ``run(**kwargs)``, the code reaches systems itself (credentials).
    #: v3: ``run(inputs, ports)``, every system call goes through the gateway
    #: (design §5) — no secrets, no fixtures, no API details.
    contract: str = "v2"
    #: v3: the operations granted to the code (see ``CodeNeed.ports``).
    ports: list[dict] = field(default_factory=list)
    #: v3: named constants the process fixes (thresholds, codes), given to the code.
    constants: dict = field(default_factory=dict)
    #: v3: ``{"url", "token", "mode", "as_of"}`` for the build's tests — a run
    #: token for a copy (or a dry run). Sent only when submitting; never stored.
    test_gateway: dict = field(default_factory=dict)

    def as_request(self, *, with_gateway: bool = False) -> dict:
        v3 = self.contract == "v3"
        request = {
            "name": self.name, "description": self.description, "purpose": self.purpose,
            "kind": self.kind, "input_schema": self.input_schema,
            "output_schema": self.output_schema, "examples": self.examples,
            "api_details": self.api_details, "secrets": [] if v3 else self.secrets,
            "side_effects": self.side_effects, "http_fixtures": [] if v3 else self.http_fixtures,
            "origin": self.origin,
        }
        if v3:
            request["contract"] = "v3"
            request["ports"] = self.ports
            if self.constants:
                request["constants"] = self.constants
            if with_gateway and self.test_gateway:
                request["test_gateway"] = self.test_gateway
        if self.feedback:
            request["feedback"] = self.feedback
        if self.checks:
            request["checks"] = self.checks
        if self.regression_inputs:
            request["regression_inputs"] = self.regression_inputs
        if self.industry_knowledge:
            request["industry_knowledge"] = self.industry_knowledge
        if self.process_stage:
            request["process_stage"] = self.process_stage
        if self.requirements:
            request["requirements"] = self.requirements
        if self.workflow_context:
            request["workflow_context"] = self.workflow_context
        return request

    @classmethod
    def from_dict(cls, data: dict) -> "CodeRequirement":
        known = {f.name for f in fields(cls)} - {"test_gateway"}
        return cls(**{k: copy.deepcopy(v) for k, v in (data or {}).items() if k in known})


@dataclass
class CodeResolution:
    """What the code-requirement pipeline concluded for one need."""

    status: str = "failed"              # reused | built | pending_approval | blocked | failed
    name: str = ""
    version: Optional[int] = None
    tool_id: Optional[int] = None
    purpose: str = "tool"
    reason: str = ""
    message: str = ""
    issues: list[str] = field(default_factory=list)
    requirement: Optional[CodeRequirement] = None
    output_schema: Optional[dict] = None
    review_required: bool = False
    #: On a failure: a requirement that passed every spec check, so building
    #: it can be retried at run time. None when the spec itself was the problem.
    retry_requirement: Optional[dict] = None
    #: A version was built, failed when executed, and was rejected.
    rolled_back: bool = False
    #: This resolution created a new version (not reused, not an identical
    #: earlier build the tool service handed back) — what a rollback removes.
    created: bool = False
    #: Per rule the code carries out: ``{"id", "text", "status": proven|failed|unproven,
    #: "tests", "reason"}`` — from the tool service's rule tests. Empty: none were run.
    rules: list[dict] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        """True when the code exists and runs now."""
        return self.status in ("reused", "built")

    def as_dict(self) -> dict:
        return {
            "status": self.status, "tool_name": self.name, "version": self.version,
            "tool_id": self.tool_id, "purpose": self.purpose, "reason": self.reason,
            "message": self.message, "issues": list(self.issues),
            "requirement": self.requirement.as_request() if self.requirement else None,
            "output_schema": self.output_schema, "review_required": self.review_required,
            "retry_requirement": self.retry_requirement, "rolled_back": self.rolled_back,
            "created": self.created,
        }
