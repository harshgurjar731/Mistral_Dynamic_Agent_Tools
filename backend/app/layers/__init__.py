"""
Layers — Pipeline assembly and registration.

Defines three standard pipelines:

- ``chat_pipeline``     — used by ``/api/orchestrate`` and ``/api/orchestrate/stream``
- ``workflow_pipeline`` — used by ``/api/workflows/plan``
- ``revision_pipeline`` — used by ``/api/workflows/{name}/revisions``

Both were previously one monolithic layer doing all the design work in a single
LLM call. They are now chains of single-decision layers: each layer answers one
question against a prompt that asks about nothing else, and writes its answer
onto a typed spec (``app.core.specs``) that the layers after it read.

To add a decision, write a ``DecisionLayer`` subclass with its own prompt and
register it here:

    chat_pipeline.add(MyDecisionLayer(), before="guardrail_config")
"""

from app.build_prereqs.layer import BuildPrerequisitesLayer
from app.layers.workflow.database_layer import DatabaseQueryLayer
from app.layers.workflow.expression_step_layer import ExpressionStepLayer
from app.layers.workflow.api_step_layer import ApiStepLayer
from app.layers.workflow.database_contract_layer import DatabaseContractLayer
from app.core.layer import ParallelGroup
from app.core.pipeline import Pipeline
from app.core.stages import Stage

from app.layers.agent import (
    AgentAssemblyLayer,
    AgentInventoryLayer,
    AgentRuleSelectionLayer,
    CapabilityGapLayer,
    ConnectorSelectionLayer,
    GuardrailConfigLayer,
    IdentityLayer,
    InstructionAuthoringLayer,
    LibraryProvisioningLayer,
    LibrarySelectionLayer,
    ModelSelectionLayer,
    RequirementAnalysisLayer,
    ToolSelectionLayer,
)
from app.layers.cleanup_layer import CleanupLayer
from app.layers.workflow.data_contract_layer import DataContractLayer
from app.layers.workflow.verify_layers import ScenarioDesignLayer, WorkflowDryRunLayer
from app.layers.agent.verification_layers import AgentEvaluationLayer, FacetConsistencyLayer
from app.layers.agent.archetype_layer import AgentArchetypeLayer
from app.layers.knowledge_context_layer import KnowledgeContextLayer
from app.layers.industry_knowledge_layer import IndustryKnowledgeLayer
from app.layers.workflow.ledger_layer import RequirementLedgerLayer, RequirementPrefetchLayer
from app.layers.workflow.handover_layer import AgentHandoverLayer
from app.core.concurrent import Concurrent, Lane
from app.layers.workflow.topology_layer import PlanTopologyLayer
from app.layers.workflow.scenario_blueprint_layer import ScenarioBlueprintLayer
from app.layers.workflow.ir_compile_layer import IRCompileLayer
from app.layers.workflow.ir_final_check_layer import IRFinalCheckLayer
from app.layers.workflow.chain_check_layer import ActivityChainCheckLayer
from app.layers.workflow.readiness_layer import ReadinessGateLayer
from app.plan_review.layer import PlanReviewLayer
from app.layers.workflow.oversight_layer import OversightPlacementLayer
from app.layers.workflow.pattern_expansion_layer import PatternExpansionLayer
from app.layers.execution_layer import ExecutionLayer
from app.layers.revision import (
    RevisionApplyLayer,
    RevisionCodeFixLayer,
    RevisionContextLayer,
    RevisionDiagnosisLayer,
    RevisionPlanLayer,
    RevisionDiffLayer,
    RevisionIntentLayer,
    RevisionNormaliseLayer,
    RevisionProofLayer,
    RevisionProposalLayer,
    RevisionRepairLayer,
    RevisionValidationLayer,
)
from app.layers.workflow import (
    ActivityGapLayer,
    AgentDesignLayer,
    AgentProvisioningLayer,
    CapabilityReuseLayer,
    DataFlowLayer,
    InputSchemaLayer,
    ExecutionModeLayer,
    GoalDecompositionLayer,
    ResourceInventoryLayer,
    StepTopologyLayer,
    WorkflowAgentRulesLayer,
    WorkflowCompilationLayer,
    WorkflowGuardrailLayer,
    WorkflowPersistenceLayer,
    WorkflowRegistrationLayer,
    WorkflowReviewLayer,
    WorkflowRuleSelectionLayer,
    WorkflowValidationLayer,
)

# ── Chat Pipeline ───────────────────────────────────────────────────────────
#
# Ordering constraints, in the order they bind:
#
#   CleanupLayer is outermost so its try/finally wraps every other layer.
#   BuildPrerequisitesLayer runs after the requirement is understood and before
#     CapabilityGapLayer, the first layer that can build anything — what the
#     build needs from the user is settled before any of it is spent.
#   CapabilityGapLayer runs before tool selection, because a tool synthesised
#     there has to be visible to the layer that selects tools.
#   AgentInventoryLayer runs before the facet group, because all five branches
#     read the same inventory and fetching it inside the group would issue the
#     same round trips five times.
#   The five facets are independent of each other by construction — none reads
#     another's output — which is what makes them safe to run concurrently.
#   LibraryProvisioningLayer runs next so a library the agent was designed
#     around exists before anything validates against it.
#   GuardrailConfigLayer runs after them because the moderation an agent
#     warrants depends on what it can actually do.
#   AgentRuleSelectionLayer runs after it for the same reason, and before the
#     instructions so they can be written for the rules the agent will follow.
#   InstructionAuthoringLayer runs last of the design layers because the
#     instructions are where every prior decision is expressed to the model.

chat_pipeline = Pipeline("agent_chat")
chat_pipeline.add(CleanupLayer())
chat_pipeline.add(Stage("understand", "Understand the request",
                        "What is asked, and what the build needs from you first.", [
    RequirementAnalysisLayer(),
    BuildPrerequisitesLayer("agent"),
]))
chat_pipeline.add(Stage("equip", "Build missing tools",
                        "Writes and tests any tool the agent needs that does not exist yet.", [
    CapabilityGapLayer(),
]))
chat_pipeline.add(Stage("ground", "Gather what it can use",
                        "The tools, connectors and libraries available, the process knowledge, "
                        "industry knowledge and guidance in scope, and the kind of agent this is.", [
    AgentInventoryLayer(),
    # After inventory (it resolves the scope this reads), before the facets so
    # every branch shares one process context and one guidance pack.
    KnowledgeContextLayer("agent"),
    # After process knowledge (its document's domain widens the scope), before
    # the archetype and facets so every decision reads one industry pack.
    IndustryKnowledgeLayer("agent"),
    # After knowledge (it reads the process facts and guidance), before the
    # facets so model, tools and instructions are chosen for the agent type.
    AgentArchetypeLayer("agent"),
]))
chat_pipeline.add(Stage("design", "Design the agent",
                        "Five independent decisions made at once, then checked against each other.", [
    ParallelGroup(
        "agent_facets",
        [
            ToolSelectionLayer(),
            ConnectorSelectionLayer(),
            LibrarySelectionLayer(),
            ModelSelectionLayer(),
            IdentityLayer(),
        ],
        label="Decide tools, connectors, libraries, model and identity",
        detail="Five independent decisions, made at the same time.",
    ),
    FacetConsistencyLayer(),
]))
chat_pipeline.add(Stage("govern", "Provision and govern",
                        "Creates the library it was designed around, then its guardrails and rules.", [
    LibraryProvisioningLayer(),
    GuardrailConfigLayer(),
    AgentRuleSelectionLayer(),
]))
chat_pipeline.add(Stage("author", "Write and create",
                        "Instructions that express every decision, then the agent on Mistral.", [
    InstructionAuthoringLayer(),
    AgentAssemblyLayer(),
]))
chat_pipeline.add(Stage("verify", "Test the agent",
                        "Runs it on designed prompts and repairs its tools and instructions if it falls short.", [
    AgentEvaluationLayer(),
]))
chat_pipeline.add(Stage("answer", "Answer", "The agent answers your request.", [
    ExecutionLayer(),
]))

# ── Workflow Pipeline ───────────────────────────────────────────────────────
#
# Strictly sequential: every layer consumes the previous one's output. The
# concurrency that exists is internal — AgentDesignLayer designs agents
# concurrently, ActivityGapLayer synthesises concurrently, and
# AgentProvisioningLayer creates concurrently, each under its own bound.
#
# BuildPrerequisitesLayer sits where the steps and how each runs are known and
# nothing has been created yet: a build that cannot get what it needs stops
# before it has spent anything.

workflow_pipeline = Pipeline("workflow_design")
workflow_pipeline.add(Stage("understand", "Understand the goal",
                            "What exists, what the business and its industry know, the work to do and how "
                            "each part runs.", [
    ResourceInventoryLayer(),
    # Starts reading the requirements now, in the background, while knowledge
    # is looked up; RequirementLedgerLayer takes the result (PIPELINE_PARALLEL).
    RequirementPrefetchLayer(),
    KnowledgeContextLayer("workflow"),
    # Next to process knowledge, before decomposition: every planning decision
    # and every activity's code reads the same industry pack.
    IndustryKnowledgeLayer("workflow"),
    # The request as numbered, quoted requirements: decomposition assigns each
    # to the step that carries it out, and that step's code is given it verbatim.
    RequirementLedgerLayer(),
    GoalDecompositionLayer(),
    ExecutionModeLayer(),
]))
workflow_pipeline.add(Stage("contract", "Define the data",
                            "Every record passed between steps — fields, types, units — decided once.", [
    DataContractLayer(),
]))
workflow_pipeline.add(Stage("plan", "Plan the agents",
                            "Agent types, what the build needs from you, what is reused, what is expanded.", [
    # Only capabilities routed to "agent" need a type; decided before
    # prerequisites so a type that needs something is caught early.
    AgentArchetypeLayer("workflow"),
    BuildPrerequisitesLayer("workflow"),
    # Once the steps on the user's database are known, and before anything is
    # reused or built: their records take the real tables' columns and types.
    DatabaseContractLayer(),
    CapabilityReuseLayer(),
    # After reuse (only capabilities being created are expanded), before design
    # so the sub-agents are designed and created like any other agent.
    PatternExpansionLayer(),
    # The graph, planned before anything is built so the user can review it
    # (PLAN_REVIEW); StepTopologyLayer binds it once the build is done.
    PlanTopologyLayer(),
    # The example runs: every activity is built against its part of them, and
    # the dry run starts from them (SCENARIO_FIRST).
    ScenarioBlueprintLayer(),
    # The plan as a typed graph (IR_COMPILER): records typed from the connected
    # systems, and what would fail at run time reported before review.
    IRCompileLayer(),
]))
workflow_pipeline.add(Stage("review", "Review the plan",
                            "The planned workflow — graph, data, requirements, what will be built — "
                            "shown to you before anything is created. Approve, change or cancel.", [
    PlanReviewLayer(),
]))
workflow_pipeline.add(Stage("build", "Build activities and agents",
                            "Activities written and tested to the data contract; agents designed, governed "
                            "and created.", [
    # Before code is generated: a step on the user's database is one SQL
    # statement, not code (generated code may not open a connection).
    DatabaseQueryLayer(),
    # Activities and agents are built at the same time: they handle different
    # steps and write different data (declared on each layer; checked when this
    # group is built). PIPELINE_PARALLEL off: activities first, then agents.
    Concurrent("build_lanes", [
        Lane("activities", "Activities", [
            # Steps calling a business system's API: one gateway operation (API_STEPS).
            ApiStepLayer(),
            # Validations, decisions and calculations as decision tables and
            # transforms, checked before anything runs (EXPRESSION_STEPS).
            ExpressionStepLayer(),
            ActivityGapLayer(),
            # The built activities, run together on the approved example runs;
            # one that gives the wrong result with the others is rebuilt (CHAIN_CHECK).
            ActivityChainCheckLayer(),
        ]),
        Lane("agents", "Agents", [
            AgentDesignLayer(),
            WorkflowAgentRulesLayer(),
            AgentProvisioningLayer(),
        ]),
    ], label="Build activities and agents",
       detail="The activities are written and tested while the agents are designed and created."),
    # A step whose activity could not be built, handed to an agent while the
    # agents were being made: its agent now.
    AgentHandoverLayer(),
]))
workflow_pipeline.add(Stage("assemble", "Assemble the workflow",
                            "The graph, human oversight, the wiring between steps and the run inputs.", [
    StepTopologyLayer(),
    # After the graph exists, before data flow wires the review steps it adds.
    OversightPlacementLayer(),
    DataFlowLayer(),
    # Its own decision: the run form's inputs and a valid, coherent example.
    InputSchemaLayer(),
    # The plan's checks on the built steps (IR_COMPILER); data wiring from the
    # compiled plan (IR_LOWERING).
    IRFinalCheckLayer(),
]))
workflow_pipeline.add(Stage("govern", "Govern",
                            "Exposure and gates traced; the workflow rules chosen.", [
    WorkflowGuardrailLayer(),
    WorkflowRuleSelectionLayer(),
]))
workflow_pipeline.add(Stage("check", "Check and save",
                            "Validated (going back to the layer at fault when it is not), saved and compiled.", [
    WorkflowValidationLayer(),
    WorkflowPersistenceLayer(),
    WorkflowCompilationLayer(),
]))
workflow_pipeline.add(Stage("verify", "Verify by running",
                            "Test scenarios run end to end; what fails is repaired — edits and code — and run again.", [
    ScenarioDesignLayer(),
    WorkflowDryRunLayer(),
    # Live checks of what the dry run stubbed: ready to run, or not yet (RUN_READY_GATE).
    ReadinessGateLayer(),
]))
workflow_pipeline.add(Stage("deliver", "Review and register",
                            "You test, refine and accept it; then it is registered on Mistral.", [
    WorkflowReviewLayer(),
    WorkflowRegistrationLayer(),
]))

# ── Revision Pipeline ───────────────────────────────────────────────────────
#
# Changes a saved workflow from an instruction, producing a proposal — never a
# saved change. Sequential, and only RevisionIntentLayer calls a model; it is
# skipped when the edit operations were chosen directly in the UI. The
# proposal layer runs last and always, so a failed or ambiguous request is
# still recorded and answered.

revision_pipeline = Pipeline("workflow_revision")
revision_pipeline.add(RevisionContextLayer())
revision_pipeline.add(RevisionDiagnosisLayer())
revision_pipeline.add(RevisionIntentLayer())
revision_pipeline.add(RevisionPlanLayer())
revision_pipeline.add(RevisionApplyLayer())
revision_pipeline.add(RevisionNormaliseLayer())
revision_pipeline.add(RevisionValidationLayer())
# Model-made edits that failed or introduced errors go back to the editor once or twice.
revision_pipeline.add(RevisionRepairLayer())
revision_pipeline.add(RevisionCodeFixLayer())
# The step that failed, run again on the changed workflow with what it was given.
revision_pipeline.add(RevisionProofLayer())
revision_pipeline.add(RevisionDiffLayer())
revision_pipeline.add(RevisionProposalLayer())
