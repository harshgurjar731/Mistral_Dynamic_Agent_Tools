"""
Every backend setting the Settings page shows — what it does, what it affects
in the product (``impact``), and where the code reads it (``used_in``).

Keep ``used_in`` current when a setting gains or loses a reader.

The ``UI_*`` settings are read by the frontend only, through
``GET /api/settings/public``; the backend stores and serves them.
"""

from __future__ import annotations

from app.app_settings.core import Section, SettingDef

#: In page order. ``category`` is the page of Settings a section is on; the pages
#: and their order are in the frontend (components/settings/categories.ts).
SECTIONS = [
    # ── AI models ──────────────────────────────────────────────────────
    Section("agent_models", "Agents and chat",
            "The models new agents and chats run on.", "cpu", "models"),
    Section("planning_models", "Planning",
            "The model that decides how an agent or workflow is built.", "gauge", "models"),
    Section("document_models", "Documents, images and audio",
            "The models that read what you upload.", "box", "models"),
    Section("model_routes", "Preparing tools and workflows",
            "One model for each job between your request and the code that is written for it.",
            "route", "models"),
    Section("catalog", "Keeping models up to date",
            "How often each workspace's model list is read from Mistral, and what happens to a "
            "setting whose model is gone.", "refresh", "models"),
    # ── Speed & limits ─────────────────────────────────────────────────
    Section("concurrency", "How much runs at once",
            "Higher is faster until Mistral's rate limit is reached.", "gauge", "performance"),
    Section("slow_models", "Slow models and retries",
            "When a second model is asked as well, when a call is given up, and how rate limits "
            "are retried.", "refresh", "performance"),
    # ── Planning & building ────────────────────────────────────────────
    Section("plan_review", "Plan review",
            "Whether you see and approve a plan before it is built.", "scale", "building"),
    Section("build_prereqs", "What a build needs from you",
            "Credentials, service URLs and facts are settled before anything is built.",
            "plug", "building"),
    Section("planning", "How plans are made",
            "How a request is read, when an existing agent is reused, and which steps avoid "
            "generated code.", "workflow", "building"),
    Section("build_checks", "Checks before a workflow is ready",
            "Test runs and checks a new workflow or agent must pass.", "shield", "building"),
    Section("verification", "Testing on your data and going live",
            "Scenarios on copies of your databases, shadow runs, and what happens when a "
            "connected system changes.", "activity", "building"),
    # ── Tools & code ───────────────────────────────────────────────────
    Section("runner", "Step runner",
            "Where workflow code runs, isolated from your systems, and its limits.",
            "shield", "tools"),
    Section("tool_connection", "Tool Service connection",
            "How the backend reaches the service that builds and runs tools.", "plug", "tools"),
    # ── Agents & workflows ─────────────────────────────────────────────
    Section("workflow_runs", "Workflow runs",
            "How long a run waits for people, and which versions it uses.", "workflow", "running"),
    Section("agent_runtime", "Agents",
            "Where new agents run and how their chats are kept.", "cpu", "running"),
    Section("connectors", "Connectors",
            "How agents reach the Tool Service and other services.", "plug", "running"),
    # ── Knowledge ──────────────────────────────────────────────────────
    Section("process_knowledge", "Matching processes",
            "When a build uses a process document, and how large one may be.",
            "workflow", "process"),
    Section("guidance", "Build guidance",
            "The best-practice guidance builds follow, and how new guidance is approved.",
            "box", "process"),
    Section("guidance_ranking", "Ranking guidance with a process",
            "How guidance is picked when a build has a process document. The request should stay "
            "the strongest signal.", "gauge", "process"),
    Section("industry_planning", "Industry facts",
            "Whether plans and code use the reviewed facts about their industry.",
            "network", "industry"),
    Section("business_rules", "Business rules",
            "Whether plans follow your business rules, and how rules read from documents are "
            "approved.", "scale", "industry"),
    Section("industry_sources", "Industry documents",
            "How uploaded industry documents are read and approved.", "box", "industry"),
    Section("rag", "Knowledge graph",
            "The Neo4j graph and how library documents are split and read into it.",
            "network", "graph"),
    # ── Connections & security ─────────────────────────────────────────
    Section("vault", "Vault behaviour",
            "How stored credentials are shown, kept and handed to the code that uses them.",
            "shield", "vault"),
    Section("gateway", "Connection gateway",
            "The one way steps and agents reach your databases: it checks, limits and records "
            "every call.", "shield", "systems"),
    Section("systems", "System catalog",
            "What the planner reads about each connected system, and how systems named in a "
            "request are matched to connections.", "network", "systems"),
    Section("system_copies", "Test copies of databases",
            "The temporary copies workflows are tested on.", "box", "systems"),
    # ── Interface ──────────────────────────────────────────────────────
    Section("ui_design", "Theme",
            "Colours, shape and fonts.", "palette", "frontend"),
    Section("ui_layout", "Names and layout",
            "The product name, the menu and where notifications appear.", "layout", "frontend"),
    Section("ui_behavior", "Interface timing",
            "Request timeouts and how often live status is refreshed.", "monitor", "frontend"),
    # ── Server & monitoring ────────────────────────────────────────────
    Section("platform", "Server", "The platform's key, database, web addresses and uploads.",
            "shield", "server"),
    Section("observability", "Monitoring",
            "The traces sent to Mistral and shown on the Logs page.", "activity", "server"),
    Section("worker", "Workflow worker",
            "The process that runs workflows and SDK agents.", "workflow", "server"),
]

_ORCH = "MISTRAL_ORCHESTRATOR_MODEL"
_APPLIER = "frontend components/layout/AppConfigApplier.tsx"

_EFFORT_LABELS = (
    ("high", "High — reasoning on"),
    ("medium", "Medium — some reasoning"),
    ("low", "Low — brief reasoning"),
    ("none", "None — reasoning off"),
    ("omit", "Omit — do not send the parameter"),
)

DEFS: list[SettingDef] = [
    # ── agent_models ──
    SettingDef("DEFAULT_AGENT_MODEL", "agent_models", "Default agent model",
               "The model a new agent runs on when nothing else chose one: the default in the "
               "Create Agent form, stand-in agents created for workflow steps, deployment "
               "packages, and the fallback when the designer's choice is not recognised.",
               type="model", capability="function_calling",
               impact=("Create Agent form default", "Agents designed by the orchestrator (fallback)",
                       "Workflow step stand-in agents", "Deployment packages",
                       "Workflow builder"),
               used_in=(
                   "routes/agents.py — CreateAgentRequest default",
                   "layers/agent/facets.py — ModelSelectionLayer fallback",
                   "layers/workflow/design_layer.py — agent design fallback",
                   "core/specs.py — AgentSpec.to_config default",
                   "services/workflow_engine/step_runners.py — auto-created step agents",
                   "services/workflow_packager.py — deployment agent specs",
                   "routes/workflows.py — builder catalog agents",
                   "frontend CreateAgentModal / CreateModals — form default",
               )),
    SettingDef("CHAT_DEFAULT_MODEL", "agent_models", "Chat default model",
               "Model used for a chat completion that names neither a model nor an agent, and "
               "the model the Playground opens on.",
               type="model", capability="chat",
               impact=("Playground default model", "Chat API without a model"),
               used_in=("services/chat_service.py — complete / stream",
                        "routes/chat.py — ChatCompletionRequest",
                        "frontend routes/playground.tsx — initial selection")),
    SettingDef("AGENT_FALLBACK_MODEL", "agent_models", "Agent fallback model",
               "When an agent step's own model has not answered after the agent hedge delay, the "
               "same agent — its instructions, function tools, guardrails and sampling settings — "
               "is also run on this model and the first answer is used. A model that loses is "
               "skipped for a while. Agents with built-in connectors (web search, document "
               "library, code interpreter) always run on their own model. 'none' turns it off: a "
               "slow model then fails the step when it times out.",
               type="model", capability="function_calling", allow_none=True,
               default="mistral-medium-latest",
               impact=("Workflow runs — agent steps", "Dry runs while planning"),
               used_in=("services/workflow_engine/agent_call.py — complete",)),
    SettingDef("AGENT_MODEL_LARGE", "agent_models", "Large tier model",
               "When the agent designer decides a task needs the large tier (complex reasoning, "
               "structured output, coding, multi-step analysis), the agent is created on this "
               "model.",
               type="model", capability="function_calling", group="Agent model tiers",
               impact=("Agents designed by the orchestrator", "Agents designed for workflows"),
               used_in=("config.py — resolve_agent_model",
                        "layers/agent/facets.py — ModelSelectionLayer",
                        "layers/workflow/design_layer.py — AgentDesignLayer")),
    SettingDef("AGENT_MODEL_MEDIUM", "agent_models", "Medium tier model",
               "Model for agents the designer puts in the medium tier — balanced quality and "
               "speed for summarisation, general Q&A and moderate tasks.",
               type="model", capability="function_calling", group="Agent model tiers",
               impact=("Agents designed by the orchestrator", "Agents designed for workflows"),
               used_in=("config.py — resolve_agent_model",
                        "layers/agent/facets.py — ModelSelectionLayer",
                        "layers/workflow/design_layer.py — AgentDesignLayer")),
    SettingDef("AGENT_MODEL_SMALL", "agent_models", "Small tier model",
               "Model for agents the designer puts in the small tier — single-fact lookups, "
               "yes/no classification and very short answers.",
               type="model", capability="function_calling", group="Agent model tiers",
               impact=("Agents designed by the orchestrator", "Agents designed for workflows"),
               used_in=("config.py — resolve_agent_model",
                        "layers/agent/facets.py — ModelSelectionLayer",
                        "layers/workflow/design_layer.py — AgentDesignLayer")),
    SettingDef("AGENT_MODEL_REASONING", "agent_models", "Reasoning model",
               "For agents whose job needs step-by-step reasoning: planners and agents that work "
               "towards a goal.",
               type="model", capability="function_calling", group="Agent model tiers",
               impact=("Agents designed by the orchestrator", "Goal agents in workflows"),
               used_in=("layers/agent/archetype.py — model_for",)),
    SettingDef("AGENT_MODEL_CHOICES", "agent_models", "Pinned models",
               "Models listed first in every model dropdown of the app. Every other model a "
               "workspace can use is below them. Agent and workflow designers may choose only "
               "these beyond the three tiers, so add another provider's model here to let them "
               "use it.",
               type="model_list", capability="chat",
               impact=("Playground model dropdown", "Create Agent form", "Workflow builder",
                       "New-workflow agent form", "Approved-models rule"),
               used_in=(
                   "routes/settings.py — /settings/public (choices)",
                   "routes/workflows.py — builder catalog models",
                   "config.py — resolve_agent_model",
                   "frontend lib/models.ts — useModelConfig",
               )),
    SettingDef("AGENT_MODEL_HEALTH_CHECK", "agent_models", "Check a model answers before using it",
               "Before an agent is created, its model is given a short test task (a three-sentence "
               "reply from a record). A model that does not answer within 12 seconds is replaced "
               "by the fallback or the next tier that does, and the plan says so.",
               type="bool", impact=("Agents designed for workflows",),
               used_in=("layers/workflow/provisioning_layer.py — _responsive_model",
                        "core/model_speed.py — responsive"),
               advanced=True),
    SettingDef("LOCAL_CHAT_SUMMARY_MODEL", "agent_models", "Local chat summary model",
               "The model that summarises the older part of a long local chat. Empty: the default "
               "agent model.",
               type="model", capability="chat", impact=("Chats with unserved agents",),
               used_in=("services/local_conversations.py — history",),
               advanced=True),
    SettingDef("CONNECTOR_CALL_MODEL", "agent_models", "Connector call model",
               "The model that makes the tool call when the connector call path is Conversation.",
               type="model", capability="function_calling",
               impact=("Running workflows", "Connectors"),
               used_in=("services/connector_service.py — call_connector_tool",),
               advanced=True),

    # ── planning_models ──
    SettingDef(_ORCH, "planning_models", "Orchestrator / decision model",
               "The model behind every planning decision: analysing what an agent needs, "
               "choosing its tools, writing its instructions, decomposing a goal into workflow "
               "steps, selecting rules and classifying domains. A stronger model plans better; "
               "a lighter one plans faster and cheaper.",
               type="model", capability="chat",
               impact=("Agent creation (Orchestrator chat)", "Workflow planning (AI builder)",
                       "Rule selection", "Domain classification", "RAG query optimiser",
                       "Ontology architect"),
               used_in=(
                   "core/decision.py — AgentDecisionLayer.model_for (every agent pipeline facet)",
                   "layers/workflow/*.py — workflow planner layers via core/decision.py",
                   "layers/workflow/design_layer.py — agent design for workflow steps",
                   "rules/select.py — rule selection",
                   "catalog/tagging.py — domain classification",
                   "rag/optimizer.py — RAG query optimiser agent",
                   "rag/ontology_agent.py — ontology architect agent",
                   "services/conversational_workflow_service.py — conversational gateway",
               )),
    SettingDef("ORCHESTRATOR_FALLBACK_MODEL", "planning_models", "Orchestrator fallback model",
               "The second model for planning decisions: used when the orchestrator model "
               "fails, and asked alongside it when it is slow (Decision hedge). If it names the "
               "orchestrator model itself, the other default model is used; 'none' disables.",
               type="model", capability="chat", allow_none=True, default="mistral-medium-2604",
               impact=("Agent creation (Orchestrator chat)", "Workflow planning (AI builder)"),
               used_in=("core/decision.py — decide() on the orchestrator model",)),
    SettingDef("ORCHESTRATOR_REASONING_EFFORT", "planning_models", "Orchestrator reasoning effort",
               "How hard the orchestrator model thinks before each design decision (the goal, "
               "the data contract, the wiring). Decisions that only pick or classify skip "
               "reasoning. A model that does not reason ignores it.",
               type="enum", options=("high", "medium", "low", "none", "omit"),
               option_labels=_EFFORT_LABELS, default="high",
               impact=("Agent creation (Orchestrator chat)", "Workflow planning (AI builder)",
                       "Refine with AI"),
               used_in=("core/decision.py — decide() on the orchestrator model",)),

    SettingDef("REFLECTION_MODEL", "planning_models", "Reflection model",
               "Checks the work of agents that review themselves, and decides whether a goal "
               "agent has reached its goal.",
               type="model", capability="chat",
               impact=("Self-reviewing agents", "Goal agents in workflows"),
               used_in=("services/workflow_engine/step_runners.py — reflection and goal steps",)),

    # ── document_models ──
    SettingDef("KNOWLEDGE_OCR_MODEL", "document_models", "Document reading (OCR) model",
               "Reads PDFs and images: knowledge sources, and files attached to chats and runs.",
               type="model", capability="ocr",
               impact=("Knowledge sources", "Chat and run attachments"),
               used_in=("knowledge/extract.py", "services/attachments.py — _ocr")),
    SettingDef("ATTACHMENT_TRANSCRIBE_MODEL", "document_models", "Transcription model",
               "Turns speech in an attached recording into text for a model that cannot listen.",
               type="model", capability="transcription", impact=("Chat and run attachments",),
               used_in=("services/attachments.py — _transcribe",)),
    SettingDef("ATTACHMENT_LISTEN_MODEL", "document_models", "Listening model",
               "Describes an attached recording in which nobody speaks.",
               type="model", capability="audio", impact=("Chat and run attachments",),
               used_in=("services/attachments.py — _listen",)),
    SettingDef("RAG_EXTRACTION_MODEL", "document_models", "RAG extraction model",
               "Reads each chunk of an uploaded document and extracts the entities and "
               "relations that become the knowledge graph. Called once per chunk, so it is the "
               "main cost of ingestion.",
               type="model", capability="chat",
               impact=("Library document ingestion", "Knowledge graph quality"),
               used_in=("rag/ingest.py — extract",)),
    SettingDef("KNOWLEDGE_DISTILL_MODEL", "document_models", "Distillation model",
               "The model that turns a guidance source document into guidance items.",
               type="model", capability="chat", impact=("Knowledge sources",),
               used_in=("knowledge/distill.py",)),
    SettingDef("INDUSTRY_DISTILL_MODEL", "document_models", "Extraction model",
               "The model that reads an industry document and extracts its regulations, rules, "
               "metrics, standards, risks and definitions.",
               type="model", capability="chat", impact=("Industry documents",),
               used_in=("knowledge/industry_ingest.py — distil",)),
    SettingDef("KNOWLEDGE_EMBED_MODEL", "document_models", "Embedding model",
               "Turns guidance, requests and processes into vectors so guidance can be matched "
               "by meaning, not only by shared words. Changing it needs items to be re-embedded.",
               type="model", capability="embedding",
               impact=("Agent creation", "Workflow planning", "Knowledge sources"),
               used_in=("knowledge/embed.py",),
               advanced=True),

    # ── catalog ──
    SettingDef("MODEL_CATALOG_REFRESH_HOURS", "catalog", "Automatic refresh interval",
               "How often the model list is re-read from Mistral in the background, after which "
               "every configured model is checked again. 0 turns automatic refresh off — the "
               "Refresh button always works.",
               type="float", minimum=0, maximum=720, unit="hours",
               impact=("Model dropdowns", "Model availability warnings"),
               used_in=("app_settings/catalog.py — refresh_loop",)),
    SettingDef("AUTO_UPGRADE_DEPRECATED_MODELS", "catalog", "Auto-upgrade deprecated models",
               "After a refresh, switch every configured model that Mistral has deprecated to "
               "the replacement model Mistral names — on the backend and the Tool Service. Off: "
               "you are warned and choose yourself.",
               type="bool",
               impact=("Every model setting on both services",),
               used_in=("app_settings/catalog.py — review",)),
    SettingDef("AUTO_MATCH_MODELS", "catalog", "Replace models a workspace cannot use",
               "After a refresh, a model setting that names a model missing from a workspace's own "
               "list gets the closest model on that list, for that workspace only. Models that "
               "work are never changed. Off: you are warned and choose yourself.",
               type="bool",
               impact=("Every model setting on both services",),
               used_in=("app_settings/catalog.py — refresh", "app_settings/model_match.py")),
    SettingDef("MISTRAL_API_BASE_URL", "catalog", "Mistral API base URL",
               "The endpoint of the platform's own key: where the model list is read from, "
               "and what calls outside a workspace use. Each workspace has its own base URL, "
               "set when it is created.", type="string",
               impact=("Refresh from Mistral", "Default workspace (until given its own URL)"),
               used_in=("app_settings/catalog.py — fetch", "dependencies.py — platform client"),
               advanced=True),
    SettingDef("MISTRAL_SERVERLESS_BASE_URL", "catalog", "Serverless environment URL",
               "Suggested base URL for a workspace on Mistral's serverless environment. A new "
               "workspace is prefilled with it and may change it; workspaces that exist keep "
               "the URL they were saved with.", type="string",
               impact=("New workspace form",), used_in=("auth/mistral_keys.py — environments",),
               advanced=True),
    SettingDef("MISTRAL_DEVELOPMENT_BASE_URL", "catalog", "Development environment URL",
               "Suggested base URL for a workspace on Mistral's development environment. A new "
               "workspace is prefilled with it and may change it; workspaces that exist keep "
               "the URL they were saved with.", type="string",
               impact=("New workspace form",), used_in=("auth/mistral_keys.py — environments",),
               advanced=True),

    # ── concurrency ──
    SettingDef("RUN_CONCURRENCY", "concurrency", "Background runs at once (per workspace)",
               "Agent designs, workflow plans, tool syntheses and rebuilds a workspace runs at "
               "the same time. More wait in line and start in the order they were asked for; "
               "each workspace has its own line.",
               type="int", minimum=1, maximum=32, unit="runs",
               impact=("Waiting time when many people build at once", "Rate-limit errors",
                       "Memory use"),
               used_in=("runs/manager.py — RunManager._slot",)),
    SettingDef("DECISION_CONCURRENCY", "concurrency", "Decision concurrency",
               "Planning calls allowed in flight at once across the backend. Higher is faster "
               "on a generous quota; on a modest quota it causes rate-limit (429) storms.",
               type="int", minimum=1, maximum=32, unit="calls",
               impact=("Agent creation speed", "Workflow planning speed", "Rate-limit errors"),
               used_in=("core/decision.py — _concurrency_gate",)),
    SettingDef("TOOL_SYNTHESIS_CONCURRENCY", "concurrency", "Tool synthesis concurrency",
               "Missing tools built in parallel while planning. Each one generates and sandboxes "
               "real code on the Tool Service.",
               type="int", minimum=1, maximum=16, unit="tools",
               impact=("Workflow planning speed", "Tool Service load"),
               used_in=("layers/workflow/tool_gap_layer.py",)),
    SettingDef("WORKFLOW_DESIGN_CONCURRENCY", "concurrency", "Agent design concurrency",
               "Agents designed in parallel while planning a workflow.",
               type="int", minimum=1, maximum=32, unit="agents",
               impact=("Workflow planning speed",),
               used_in=("layers/workflow/design_layer.py — AgentDesignLayer",),
               advanced=True),
    SettingDef("AGENT_CREATION_CONCURRENCY", "concurrency", "Agent creation concurrency",
               "Agents created on Mistral in parallel when a workflow plan is provisioned.",
               type="int", minimum=1, maximum=32, unit="agents",
               impact=("Workflow provisioning speed",),
               used_in=("layers/workflow/provisioning_layer.py",),
               advanced=True),
    SettingDef("RULE_SELECTION_CONCURRENCY", "concurrency", "Rule selection concurrency",
               "Rule-selection calls in parallel while planning.",
               type="int", minimum=1, maximum=32, unit="calls",
               impact=("Workflow planning speed",), used_in=("layers/workflow/rule_layers.py",),
               advanced=True),

    # ── slow_models ──
    SettingDef("DECISION_HEDGE_SECONDS", "slow_models", "Decision hedge",
               "When the model has not answered a planning decision after this long, the fallback "
               "model is asked as well and the first good answer is used. A model that keeps "
               "losing is skipped for 15 minutes. Stops a slow model stalling a build; 0 turns "
               "it off (a decision then waits for the model's full timeout).",
               type="int", minimum=0, maximum=600, unit="seconds",
               impact=("Agent creation speed", "Workflow planning speed", "Refine with AI"),
               used_in=("core/decision.py — _complete", "core/model_speed.py")),
    SettingDef("AGENT_HEDGE_SECONDS", "slow_models", "Agent step hedge",
               "How long an agent step waits for the agent's own model before the fallback model "
               "is asked as well (Agent fallback model). 0: never hedge — only a failed call "
               "falls back.",
               type="int", minimum=0, maximum=600, unit="seconds",
               impact=("Workflow runs — agent steps", "Dry runs while planning"),
               used_in=("services/workflow_engine/agent_call.py — complete",)),
    SettingDef("AGENT_CALL_TIMEOUT_SECONDS", "slow_models", "Agent call time limit",
               "The longest one agent completion may take before it counts as not answered.",
               type="int", minimum=20, maximum=1800, unit="seconds",
               impact=("Workflow runs — agent steps",),
               used_in=("services/workflow_engine/agent_call.py — complete",)),
    SettingDef("DECISION_MAX_RETRIES", "slow_models", "Retries on rate limit",
               "Attempts per planning call when Mistral answers with a rate limit, before the "
               "step falls back to its default.",
               type="int", minimum=1, maximum=20, unit="attempts",
               impact=("Agent creation", "Workflow planning"),
               used_in=("core/decision.py — decide",),
               advanced=True),
    SettingDef("DECISION_RETRY_BASE_SECONDS", "slow_models", "Retry back-off base",
               "First wait before retrying a rate-limited call; it doubles on each retry.",
               type="float", minimum=0.1, maximum=60, unit="seconds",
               impact=("Agent creation", "Workflow planning"),
               used_in=("core/decision.py — decide",),
               advanced=True),
    SettingDef("MODEL_SERVER_WAIT_SECONDS", "slow_models", "Wait for an unreachable model server",
               "When a planning call cannot reach the model server, the build waits this long for it "
               "to answer again and then asks again; if it stays down the build stops — nothing is "
               "saved from defaults.",
               type="float", minimum=0, maximum=1800, unit="seconds",
               impact=("Agent creation", "Workflow planning"),
               used_in=("core/decision.py — DecisionLayer.process",),
               advanced=True),
    SettingDef("MODEL_SLOW_COOLDOWN_SECONDS", "slow_models", "Skip a model that timed out",
               "After a model times out, planning calls that have a second model use that one for this "
               "long instead of waiting a full timeout on the first again. 0 always tries the first.",
               type="float", minimum=0, maximum=86400, unit="seconds",
               impact=("Agent creation", "Workflow planning"),
               used_in=("core/decision.py — decide",),
               advanced=True),

    # ── plan_review ──
    SettingDef("PLAN_REVIEW", "plan_review", "Review the plan before building",
               "Before anything is created, show the planned workflow — its graph, the records "
               "passed between steps, which of your requirements each step carries out and what "
               "will be built — and wait for you to approve it, ask for changes, or cancel. A "
               "change re-plans from the earliest decision it affects. Off: plans are built "
               "without stopping. Builds started without a live page are approved automatically.",
               type="bool", impact=("Workflow planning",),
               used_in=("plan_review/layer.py — PlanReviewLayer",
                        "layers/workflow/topology_layer.py — PlanTopologyLayer")),
    SettingDef("PLAN_REVIEW_TIMEOUT_SECONDS", "plan_review", "Plan review: time to answer",
               "How long the plan review waits for your answer. 'Keep waiting' extends it.",
               type="int", minimum=120, maximum=86400, unit="seconds",
               impact=("Workflow planning",),
               used_in=("plan_review/layer.py — PlanReviewLayer",)),
    SettingDef("PLAN_REVIEW_ON_TIMEOUT", "plan_review", "Plan review: when nobody answers",
               "Cancel: nothing is built, and the plan stays in the run's report. Approve: the "
               "plan is built as shown.",
               type="enum", options=("cancel", "approve"),
               option_labels=(("cancel", "Cancel — build nothing"),
                              ("approve", "Approve and build the plan as shown")),
               impact=("Workflow planning",),
               used_in=("plan_review/layer.py — PlanReviewLayer",)),
    SettingDef("PLAN_REVIEW_BLOCK_UNATTENDED", "plan_review", "Plan review: stop unattended plans with blockers",
               "A build nobody can be asked in (API callers, scheduled builds) is approved automatically. "
               "On: not when the compiled plan has blockers (a write to a read-only connection, an "
               "unreachable step) — the build stops and lists them. Off: it is built anyway and fails "
               "at run time.",
               type="bool", impact=("Workflow planning",),
               used_in=("plan_review/layer.py — PlanReviewLayer",)),
    SettingDef("SCENARIO_FIRST", "plan_review", "Example runs with the plan",
               "Design the example runs with the plan, before anything is built: the value of "
               "every record in each run. Each activity's worked examples are its part of them, "
               "so the steps agree with each other, and the dry run starts from them. Off: each "
               "activity's examples are written on their own, and scenarios after the build.",
               type="bool", impact=("Workflow planning", "Tool & activity synthesis"),
               used_in=("layers/workflow/scenario_blueprint_layer.py — ScenarioBlueprintLayer",)),
    SettingDef("PLAN_REVIEW_MAX_ROUNDS", "plan_review", "Plan review: change rounds",
               "How many times a plan can be changed at review; after that only approve or "
               "cancel remain.",
               type="int", minimum=1, maximum=20, impact=("Workflow planning",),
               used_in=("plan_review/layer.py — PlanReviewLayer",),
               advanced=True),
    SettingDef("SCENARIO_FIRST_COUNT", "plan_review", "Example runs with the plan: how many",
               "How many example runs are designed with the plan: the typical case first, then "
               "one per decision outcome and each side of a threshold.",
               type="int", minimum=1, maximum=8, impact=("Workflow planning",),
               used_in=("layers/workflow/scenario_blueprint_layer.py — ScenarioBlueprintLayer",),
               advanced=True),

    # ── build_prereqs ──
    SettingDef("PREREQ_CHECK_ENABLED", "build_prereqs", "Check prerequisites before building",
               "Before building an agent or workflow, work out which credentials, service URLs "
               "and facts it needs, match them against the vault, and ask you for what is "
               "missing. Off: builds start at once, as before.", type="bool",
               impact=("Agent creation (Orchestrator)", "Workflow planning (AI builder)"),
               used_in=("build_prereqs/layer.py — BuildPrerequisitesLayer",)),
    SettingDef("PREREQ_AUTO_USE_VAULT", "build_prereqs", "Use matching vault entries automatically",
               "A requirement whose vault entry is certain (same name, or the only entry for "
               "that service and kind) is used without asking. Off: you confirm every one.",
               type="bool", impact=("Build prerequisites",),
               used_in=("build_prereqs/resolve.py — auto_resolve",)),
    SettingDef("PREREQ_ASK_FOR_INFORMATION", "build_prereqs", "Ask for facts, not only credentials",
               "Also ask for information the build cannot know — a tax rate, an approval "
               "threshold, a recipient address. Off: only credentials and service URLs are "
               "asked for; the build assumes the rest.", type="bool",
               impact=("Build prerequisites",), used_in=("build_prereqs/analysis.py",)),
    SettingDef("PREREQ_ASK_INTEGRATIONS", "build_prereqs", "Ask how to reach apps and databases",
               "When a workflow or agent works with an external application (CRM, ticketing, "
               "chat, email…) ask whether to use a connector / MCP server or build it as code, "
               "and when it reads or writes your own database ask which database connection to "
               "use (or connect one). Off: integrations are built as code and no database is "
               "asked for.", type="bool",
               impact=("Build prerequisites",), used_in=("build_prereqs/layer.py",
                                                         "build_prereqs/analysis.py")),
    SettingDef("PREREQ_UNATTENDED_POLICY", "build_prereqs", "When nobody can be asked",
               "A build started without a live page (the plain streaming endpoints, API "
               "clients) cannot ask. Proceed: build anyway — code that needs a missing "
               "credential reports a configuration error until it is added to the vault. "
               "Stop: refuse to build and return the prerequisite list.",
               type="enum", options=("proceed", "stop"),
               option_labels=(("proceed", "Proceed without what is missing"),
                              ("stop", "Stop and report what is missing")),
               impact=("Agent creation (API)", "Workflow planning (API)"),
               used_in=("build_prereqs/layer.py",)),
    SettingDef("PREREQ_BLOCK_RUN_ON_MISSING", "build_prereqs", "Block runs with missing credentials",
               "A workflow whose activity needs a credential that neither the vault nor the "
               "Tool Service has is refused at start (its prerequisites show what to add). "
               "Off: it starts, and that step fails with a configuration error.", type="bool",
               impact=("Workflow runs", "Run prerequisites"),
               used_in=("services/workflow_engine/prerequisites.py",)),
    SettingDef("PREREQ_ASK_WHEN_SATISFIED", "build_prereqs", "Ask even when everything is satisfied",
               "Show the prerequisite list for confirmation even when the vault already covers "
               "all of it. Off: the build continues and the list is shown in its timeline.",
               type="bool", impact=("Build prerequisites",),
               used_in=("build_prereqs/layer.py",),
               advanced=True),
    SettingDef("PREREQ_CODE_CHECK", "build_prereqs", "Check credentials again before building code",
               "After a tool's or activity's specification is written, check that every "
               "credential it names is available, and ask about any the first check missed — "
               "before the code is generated.", type="bool",
               impact=("Tool & activity synthesis",),
               used_in=("layers/codegen/layers.py — CredentialCheckLayer (R4b)",),
               advanced=True),
    SettingDef("DB_SCHEMA_MAX_AGE_MINUTES", "build_prereqs", "Database schema refresh",
               "Before a build writes SQL for a database step, or designs test scenarios on a "
               "database, the connection's saved table list is re-read when it is older than "
               "this. 0 re-reads it on every build; a negative value never does (the snapshot "
               "from the last connection test is used).",
               type="float", minimum=-1, maximum=10080, unit="minutes",
               impact=("Build prerequisites", "Workflow planning speed"),
               used_in=("db_connections/store.py — ensure_fresh",),
               advanced=True),

    # ── planning ──
    SettingDef("REQUIREMENT_LEDGER", "planning", "Requirements list",
               "Before planning, turn the request into a numbered list of requirements, each "
               "quoted word for word from what you wrote. Every planning step reads the part it "
               "needs, every requirement is traced to the step that carries it out, and the code "
               "of each activity is given its requirements verbatim. Off: every step reads the "
               "whole request, as before.",
               type="bool", impact=("Workflow planning", "Tool & activity synthesis"),
               used_in=("layers/workflow/ledger_layer.py — RequirementLedgerLayer",
                        "requirements/ledger.py")),
    SettingDef("REUSE_MIN_CONFIDENCE", "planning", "Minimum reuse confidence",
               "Below this confidence (0-1) the planner designs a new agent instead of reusing "
               "an existing one. A wrong reuse is worse than one redundant agent.",
               type="float", minimum=0, maximum=1,
               impact=("Workflow planning — agent reuse",),
               used_in=("layers/workflow/reuse_layer.py",)),
    SettingDef("PIPELINE_PARALLEL", "planning", "Plan in parallel",
               "Run planning steps that do not depend on each other at the same time: the "
               "activities are built while the agents are designed and created, and your "
               "requirements are read while knowledge is looked up. Off: one after another.",
               type="bool", impact=("Workflow planning",),
               used_in=("core/concurrent.py — Concurrent",
                        "layers/workflow/ledger_layer.py — RequirementPrefetchLayer")),
    SettingDef("LEDGER_CHUNK_CHARS", "planning", "Requirements list: characters per read",
               "A long request is split on paragraph boundaries into parts of about this size, "
               "and the parts are read at the same time.",
               type="int", minimum=2000, maximum=40000, unit="characters",
               impact=("Workflow planning",),
               used_in=("requirements/ledger.py — extract",),
               advanced=True),
    SettingDef("LEDGER_SUMMARY_FROM_CHARS", "planning", "Requirements list: summarise requests from",
               "A request at least this long is replaced in planning prompts by a short summary; "
               "its requirements list carries every detail. Shorter requests are kept whole.",
               type="int", minimum=500, maximum=100000, unit="characters",
               impact=("Workflow planning",),
               used_in=("requirements/ledger.py — goal_text",),
               advanced=True),
    SettingDef("IR_COMPILER", "planning", "Check plans against the catalog",
               "Before plan review, check the planned workflow as a typed graph: every business system "
               "linked to a connection, writes only on read-write connections, field types from the "
               "real tables, and constants within each field's allowed values. Problems are shown at "
               "plan review.", type="bool",
               impact=("Workflow planning",), used_in=("layers/workflow/ir_compile_layer.py",
                                                       "layers/workflow/ir_final_check_layer.py"),
               advanced=True),
    SettingDef("IR_LOWERING", "planning", "Wire database steps from the checked plan",
               "Once the workflow is built, each database step's arguments are taken from the checked "
               "plan's data links instead of the wiring step's matching by name. Needs 'Check plans "
               "against the catalog'.", type="bool",
               impact=("Workflow planning",), used_in=("layers/workflow/ir_final_check_layer.py",),
               advanced=True),
    SettingDef("EXPRESSION_STEPS", "planning", "Write rules as expressions, not code",
               "Deterministic steps — validations, decisions, calculations — are made as decision tables "
               "and transforms in a small typed expression language, checked before anything runs, "
               "instead of generated Python. A step the language cannot express is still generated "
               "as code.", type="bool",
               impact=("Workflow building",), used_in=("layers/workflow/expression_step_layer.py",),
               advanced=True),
    SettingDef("API_STEPS", "planning", "Call APIs through the gateway, not code",
               "A step that reads from or writes to a business system's API — one linked to an API or "
               "connector connection with discovered operations — calls one of its operations through the "
               "connection gateway, with checked mappings, instead of generated code. Reads on a "
               "non-production system are recorded for later verification.", type="bool",
               impact=("Workflow building",), used_in=("layers/workflow/api_step_layer.py",),
               advanced=True),

    # ── build_checks ──
    SettingDef("WORKFLOW_DRY_RUN", "build_checks", "Dry-run planned workflows",
               "Run every planned workflow end to end on designed scenarios before review, with "
               "connectors and human reviews stubbed, and repair what fails (edits and activity "
               "code). Agent steps call the model, so each scenario costs one run.",
               type="bool", impact=("Workflow planning — verification",),
               used_in=("layers/workflow/verify_layers.py — WorkflowDryRunLayer",)),
    SettingDef("BUILD_IN_ORDER", "build_checks", "Build activities in order",
               "Build each activity after the ones whose data it reads, and write it against what "
               "they really returned on the example runs. Off: build all activities at once — "
               "faster for long chains, and steps that disagree are found after the build.",
               type="bool", impact=("Tool & activity synthesis", "Workflow planning"),
               used_in=("layers/workflow/tool_gap_layer.py — ActivityGapLayer",)),
    SettingDef("CHAIN_CHECK", "build_checks", "Check the activities together",
               "After the build, run the example runs through the built activities, each fed the "
               "real output of the ones before it, and rebuild one that gives the wrong result. "
               "Catches two activities that pass alone but disagree with each other.",
               type="bool", impact=("Tool & activity synthesis", "Workflow planning"),
               used_in=("layers/workflow/chain_check_layer.py — ActivityChainCheckLayer",)),
    SettingDef("RUN_READY_GATE", "build_checks", "Ready-to-run check",
               "After the dry run, check live what it could not touch — every secret, connector, "
               "database statement, activity version and agent the workflow uses — and mark the "
               "workflow ready or not ready. Also sends each dry-run failure to its own fix: a "
               "wrong activity result rebuilds that activity, the rest goes to the AI repair.",
               type="bool", impact=("Workflow planning", "Workflow runs"),
               used_in=("layers/workflow/readiness_layer.py — ReadinessGateLayer",
                        "layers/workflow/verify_layers.py — run_verification")),
    SettingDef("RUN_READY_BLOCK_REGISTRATION", "build_checks", "Hold back a workflow that is not ready",
               "A workflow that is not ready to run is kept as a draft, and registered only when "
               "you accept it as it is.",
               type="bool", impact=("Workflow planning",),
               used_in=("layers/workflow/finalize_layers.py — verification_state",)),
    SettingDef("AGENT_EVALUATION", "build_checks", "Evaluate new agents",
               "Test a newly created agent on designed prompts, judge the answers against its "
               "requirement and guardrails, and revise its instructions (and rebuild failing "
               "tools) once when it falls short.",
               type="bool", impact=("Agent creation — verification",),
               used_in=("layers/agent/evaluation_layer.py — AgentEvaluationLayer",)),
    SettingDef("PROCESS_COVERAGE_BLOCKING", "build_checks", "Process coverage blocks",
               "A mandatory process control no workflow step performs is an error (off: a warning).",
               type="bool", impact=("Workflow planning — validation",),
               used_in=("layers/workflow/finalize_layers.py — process coverage",)),
    SettingDef("WORKFLOW_BUILD_AUTO_ATTEMPTS", "build_checks", "Automatic build attempts",
               "How many times an activity or agent that fails to build is built again before the "
               "planner stops recommending Retry. After that it recommends handing an activity's "
               "step to an agent, so an unanswered question never leaves a step with nothing to run.",
               type="int", minimum=1, maximum=8, unit="attempts",
               impact=("Workflow planning",),
               used_in=("layers/workflow/plan_control.py — ask_build_failed",)),
    SettingDef("WORKFLOW_DRY_RUN_SCENARIOS", "build_checks", "Dry-run scenarios",
               "How many scenarios a dry run covers: the designed example plus cases drawn from "
               "the process's decision rules.",
               type="int", minimum=1, maximum=8, unit="scenarios",
               impact=("Workflow planning — verification",),
               used_in=("layers/workflow/verify_layers.py — ScenarioDesignLayer",),
               advanced=True),
    SettingDef("WORKFLOW_DRY_RUN_REPAIRS", "build_checks", "Dry-run repair rounds",
               "How many times a failing dry run is repaired and run again before review.",
               type="int", minimum=0, maximum=5, unit="rounds",
               impact=("Workflow planning — verification",),
               used_in=("layers/workflow/verify_layers.py — WorkflowDryRunLayer",),
               advanced=True),
    SettingDef("WORKFLOW_DRY_RUN_TRANSIENT_RETRIES", "build_checks", "Dry-run retries when the model does not answer",
               "A scenario whose step failed because the model service did not answer (timeout, "
               "rate limit, connection) is run again this many times. Such a failure is never "
               "sent for repair — nothing in the workflow caused it.",
               type="int", minimum=0, maximum=5, unit="retries",
               impact=("Workflow planning — verification",),
               used_in=("layers/workflow/verify_layers.py — run_verification",),
               advanced=True),
    SettingDef("CHAIN_CHECK_REBUILDS", "build_checks", "Check the activities together: rebuilds",
               "How many times an activity that gives the wrong result with the others is "
               "rebuilt before you are asked what to do.",
               type="int", minimum=0, maximum=5, impact=("Tool & activity synthesis",),
               used_in=("layers/workflow/chain_check_layer.py — ActivityChainCheckLayer",),
               advanced=True),
    SettingDef("RUN_READY_REPAIR_ROUNDS", "build_checks", "Ready-to-run check: repair rounds",
               "Dry-run repair rounds while the ready-to-run check is on. Each round fixes only "
               "the failing steps, and a round that does not help is undone.",
               type="int", minimum=0, maximum=8, impact=("Workflow planning",),
               used_in=("layers/workflow/verify_layers.py — run_verification",),
               advanced=True),
    SettingDef("WORKFLOW_REVIEW_AUTO_TESTS", "build_checks", "Automatic review re-tests",
               "When the review question is not answered and the workflow has not passed its "
               "checks and test scenarios, it is tested and repaired again this many times, then "
               "kept as a draft. A workflow that has not passed is never accepted automatically.",
               type="int", minimum=0, maximum=5, unit="tests",
               impact=("Workflow planning — verification",),
               used_in=("layers/workflow/finalize_layers.py — WorkflowReviewLayer",),
               advanced=True),
    SettingDef("AGENT_EVALUATION_TESTS", "build_checks", "Agent evaluation prompts",
               "How many test prompts a new agent is evaluated on.",
               type="int", minimum=1, maximum=6, unit="prompts",
               impact=("Agent creation — verification",),
               used_in=("layers/agent/evaluation_layer.py — AgentEvaluationLayer",),
               advanced=True),

    # ── verification ──
    SettingDef("VERIFY_ON_COPIES", "verification", "Test builds on copies of your databases",
               "The build's dry run runs each scenario on a copy of every database the workflow uses "
               "(PostgreSQL needs SYSTEMS_COPY_SERVER_URL), checks the rows each scenario adds and "
               "changes, and re-runs it to prove writes are never applied twice. Off: writes are "
               "simulated and rolled back, as before.", type="bool",
               impact=("Workflow building", "Test runs"),
               used_in=("layers/workflow/verify_layers.py — run_scenario", "verification/run.py")),
    SettingDef("VERIFY_READ_PRODUCTION", "verification", "Read production when it cannot be copied",
               "A database that cannot be copied is read in simulate mode during verification (writes "
               "rolled back). Off: such a connection is verified with simulated effects only, which "
               "the promotion gate reports.", type="bool",
               impact=("Verification", "Promotion gate"), used_in=("verification/environment.py",)),
    SettingDef("AUTO_PROMOTE", "verification", "Promote read-only workflows automatically",
               "A verified version that writes nothing and acts on no outside system goes live without "
               "a person promoting it.", type="bool",
               impact=("Promotion",), used_in=("verification/promotion.py",)),
    SettingDef("SHADOW_BEFORE_LIVE", "verification", "Shadow before live",
               "A verified version that writes or acts on an outside system runs beside the live one "
               "on real runs, with every write and outside action simulated, before it may replace it. "
               "A workflow's first version, and one with no effects, go live without a shadow period.",
               type="bool",
               impact=("Promotion", "Workflow runs"), used_in=("verification/shadow.py",)),
    SettingDef("SHADOW_RUNS", "verification", "Shadow runs needed",
               "Runs a shadow version must complete before it may go live (or SHADOW_DAYS, whichever "
               "comes first).", type="int", minimum=1, maximum=1000, unit="runs",
               impact=("Promotion",), used_in=("verification/shadow.py",),
               low_effect="Lower: a version goes live sooner, compared on fewer real inputs.",
               high_effect="Higher: more real inputs compared before going live; promotion waits longer."),
    SettingDef("SHADOW_DAYS", "verification", "Shadow period",
               "Days a shadow version runs before it may go live, if it has not reached SHADOW_RUNS sooner.",
               type="float", minimum=0, maximum=60, unit="days",
               impact=("Promotion",), used_in=("verification/shadow.py",),
               low_effect="Lower: a quiet workflow can go live after few shadow runs.",
               high_effect="Higher: a shadow version waits longer for its runs before going live."),
    SettingDef("BLOCK_ON_BREAKING_DRIFT", "verification", "Block live versions on breaking changes",
               "When a connected system changes in a way a live version cannot survive — a table or "
               "field one of its statements names is gone, or something it writes changed — the "
               "version stops starting new runs until it is repaired. Runs already started finish.",
               type="bool", impact=("Workflow runs",), used_in=("systems/drift.py",)),
    SettingDef("VERIFY_PARALLEL", "verification", "Scenarios at once",
               "How many scenarios a verification runs at the same time; each that writes gets its own copy.",
               type="int", minimum=1, maximum=16, impact=("Verification",), used_in=("verification/run.py",),
               low_effect="Lower: verification takes longer; fewer copies exist at once.",
               high_effect="Higher: faster verification; more database copies and connections at once.",
               advanced=True),
    SettingDef("VERIFY_DIFF_MAX_ROWS", "verification", "Compare tables row by row up to",
               "A table a workflow writes is compared row by row before and after each scenario when it "
               "holds at most this many rows; a bigger one is compared by its row count only.",
               type="int", minimum=100, maximum=10_000_000, unit="rows",
               impact=("Verification",), used_in=("verification/assertions.py",),
               low_effect="Lower: big tables are checked by row count only, so a wrong value can pass.",
               high_effect="Higher: more tables are checked row by row; scenarios use more memory and time.",
               advanced=True),

    # ── runner ──
    SettingDef("CODE_CONTRACT", "runner", "Contract for new activities",
               "v3: new activities are written as run(inputs, ports) — they read and write systems only "
               "through ports, run in the isolated runner, and may not embed example data. v2: the "
               "earlier run(**kwargs) contract. Existing activities keep the contract they were built with.",
               type="enum", options=("v2", "v3"),
               option_labels=(("v2", "v2 — run(**kwargs)"), ("v3", "v3 — run(inputs, ports)")),
               impact=("Activity building",), used_in=("layers/workflow/tool_gap_layer.py",)),
    SettingDef("RUNNER_URL", "runner", "Runner service",
               "The runner service's address (runner/service/main.py). Empty: this backend runs code in "
               "a child process (process isolation, for development only).",
               type="string", impact=("Code steps (contract v3)",), used_in=("runner_client.py",)),
    SettingDef("RUNNER_TIMEOUT_SECONDS", "runner", "Step time limit",
               "The longest one code step may run before it is stopped.",
               type="int", minimum=1, maximum=600, unit="seconds",
               impact=("Code steps (contract v3)",), used_in=("runner_client.py",)),
    SettingDef("RUNNER_MEMORY_MB", "runner", "Step memory limit",
               "The memory one code step may use.", type="int", minimum=64, maximum=8192, unit="MB",
               impact=("Code steps (contract v3)",), used_in=("runner_client.py",)),
    SettingDef("RUNNER_OUTPUT_BYTES", "runner", "Step output limit",
               "The largest result one code step may return; a bigger one fails the step.",
               type="int", minimum=10_000, maximum=50_000_000, unit="bytes",
               impact=("Code steps (contract v3)",), used_in=("runner_client.py",),
               advanced=True),
    SettingDef("GATEWAY_RUNNER_URL", "runner", "Gateway address for the runner",
               "The gateway as code in the runner reaches it. Empty: http://127.0.0.1:8000/gateway "
               "(this backend). With the runner in Docker, for example "
               "http://host.docker.internal:8000/gateway.",
               type="string", impact=("Code steps (contract v3)",), used_in=("runner_client.py — gateway_url",),
               advanced=True),
    SettingDef("LEGACY_ACTIVITIES_IN_PROCESS", "runner", "Run old activities in this process",
               "Old-style (contract v2) activities run in the backend's process, as before, instead "
               "of in the runner with no network. Turn on while activities that call an API or use a "
               "secret themselves are rebuilt as v3, and turn on the Tool Service's setting of the "
               "same name too. Off: such an activity fails and says it must be rebuilt.",
               type="bool", impact=("Workflow activities built before contract v3",),
               used_in=("services/local_tools.py",),
               advanced=True),
    SettingDef("PACKAGE_V2_IN_PROCESS", "runner", "Old activities in packages run in process",
               "In a deployment package, old-style (contract v2) activities run in the worker's own "
               "process instead of the runner shipped with the package. Only while migrating.",
               type="bool", impact=("Deployment packages",), used_in=("services/bundled_tools.py",),
               advanced=True),
    SettingDef("GATEWAY_SERVER_MOUNT", "runner", "Gateway endpoint for the runner",
               "The backend serves the gateway at /gateway for code running in the runner. "
               "Set in backend/.env.", type="bool", apply="restart", editable=False,
               impact=("Code steps (contract v3)",), used_in=("main.py", "gateway/server.py"),
               advanced=True),
    SettingDef("RUNNER_TOKEN", "runner", "Runner token",
               "Kept in backend/.env only, never sent to the browser. Must match the runner's and the "
               "Tool Service's.", type="secret", apply="restart", editable=False,
               impact=("Code steps (contract v3)",), used_in=("runner_client.py",),
               advanced=True),
    SettingDef("GATEWAY_TOKEN_KEY", "runner", "Run token signing key",
               "Signs the short-lived tokens code steps call the gateway with. Kept in backend/.env "
               "only; must be the same in every backend process.", type="secret", apply="restart",
               editable=False, impact=("Code steps (contract v3)",), used_in=("gateway/tokens.py",),
               advanced=True),
    SettingDef("GATEWAY_TOKEN_KEY_PREVIOUS", "runner", "Previous signing key",
               "The key before the last rotation, still accepted so steps already running finish. "
               "Kept in backend/.env only.", type="secret", apply="restart", editable=False,
               impact=("Code steps (contract v3)",), used_in=("gateway/tokens.py",),
               advanced=True),
    SettingDef("RUNNER_HOME", "runner", "Runner files",
               "Where the runner's files are, for process isolation and for deployment packages "
               "(default: backend/runner, else ../runner). Set in backend/.env.",
               type="string", apply="restart", editable=False,
               impact=("Code steps (contract v3)", "Deployment packages"), used_in=("runner_client.py — home",),
               advanced=True),

    # ── tool_connection ──
    SettingDef("TOOL_SERVICE_URL", "tool_connection", "Tool Service URL",
               "Base URL of the Tool Service container. Applied immediately: the backend's "
               "HTTP client is rebuilt on save.", type="string",
               impact=("Tool synthesis", "Tool execution in chats and workflows", "Tools page",
                       "MCP servers", "Tool Service settings on this page"),
               used_in=("services/tool_resolver.py — ToolResolver (retargeted on change)",
                        "services/workflow_engine/step_runners.py — tool steps",
                        "app_settings/tool_service.py — settings proxy")),
    SettingDef("TOOL_EXECUTION_IN_BACKEND", "tool_connection", "Run approved tools in the backend",
               "Approved tool and activity code runs inside the backend: its source is fetched "
               "from the Tool Service once and cached, and each call skips the round trip to the "
               "Tool Service. Same rules as the Tool Service (argument coercion, schema checks, "
               "vault secrets, masked results). A tool still goes to the Tool Service when it "
               "imports a package the backend lacks, needs a secret the vault cannot supply, "
               "writes documents, or when the Tool Service's LLM fallback is on. Off: every call "
               "goes to the Tool Service.",
               type="bool", impact=("Tool execution in chats and workflows", "Tool call latency"),
               used_in=("services/local_tools.py — execute",
                        "services/tool_registry.py — _route_tool")),
    SettingDef("TOOL_SERVICE_WAIT_SECONDS", "tool_connection", "Wait while unreachable",
               "How long a call keeps retrying while the Tool Service refuses connections — a "
               "container restart takes 15-30 s, and a workflow step that fails on the first "
               "refusal fails the whole run.",
               type="float", minimum=0, maximum=900, unit="seconds",
               impact=("Workflow runs during a Tool Service restart", "Tool calls"),
               used_in=("services/tool_resolver.py — _send",),
               advanced=True),

    # ── workflow_runs ──
    SettingDef("RUN_DECISION_TIMEOUT_SECONDS", "workflow_runs", "Decision countdown",
               "How long a question a workflow or agent build asks you — review, a failed build, "
               "prerequisites — waits before the recommended choice is taken. The dialog counts "
               "down and offers Keep waiting. 0 waits up to 6 hours.",
               type="int", minimum=0, maximum=86400, unit="seconds",
               impact=("Workflow planning", "Agent creation", "Tool & activity synthesis"),
               used_in=("runs/manager.py — LiveRun.ask",)),
    SettingDef("HUMAN_REVIEW_TIMEOUT_SECONDS", "workflow_runs", "Human review: time to answer",
               "How long a run waits at a human review step that sets no time of its own.",
               type="int", minimum=60, maximum=2_592_000, unit="seconds",
               impact=("Approvals page", "Workflow runs"),
               used_in=("services/workflow_engine/step_runners.py — review steps",)),
    SettingDef("WORKFLOW_PIN_AGENT_VERSIONS", "workflow_runs", "Hold workflows to their agent versions",
               "Publishing a workflow records the version of every agent it uses. On: a run uses "
               "those versions even after the agents are edited (re-publish to take the edits). "
               "Off: runs use each agent as it is now.",
               type="bool", impact=("Running workflows", "Agent editing"),
               used_in=("services/workflow_engine/agent_versions.py",
                        "services/workflow_engine/agent_call.py — complete")),
    SettingDef("PACKAGE_PIN_VERSIONS", "workflow_runs", "Pin package versions in deployments",
               "A deployment package lists the exact version of every Python package this "
               "platform runs (constraints.txt) and installs those, so a deployment gets what the "
               "workflow was built and tested with rather than whatever is newest that day. If "
               "the pinned set cannot be installed on the target, the install falls back to the "
               "newest compatible versions and says so. Off: packages install the newest "
               "compatible versions.",
               type="bool", impact=("Deployment packages",),
               used_in=("services/workflow_packager.py — build_package_zip",
                        "services/deploy_templates/Dockerfile", "services/deploy_templates/run.sh")),
    SettingDef("WORKFLOW_MAX_VERSIONS", "workflow_runs", "Versions kept per workflow",
               "Revisions kept in each workflow's version history; older ones are pruned.",
               type="int", minimum=1, maximum=1000, unit="versions",
               impact=("Workflow version history (Refine)",),
               used_in=("workflow_revisions/store.py",)),
    SettingDef("GOAL_MAX_ITERATIONS", "workflow_runs", "Goal agents: rounds",
               "Rounds a goal agent may take before it must stop and report, when its design sets "
               "no number of its own.",
               type="int", minimum=1, maximum=6, unit="rounds",
               impact=("Goal agents in workflows",),
               used_in=("services/workflow_engine/step_runners.py — goal steps",),
               advanced=True),
    SettingDef("WORKFLOW_REGISTRATION_WAIT", "workflow_runs", "Registration wait",
               "How long publishing waits for the worker to register a new workflow before "
               "reporting it as pending.",
               type="float", minimum=0, maximum=600, unit="seconds",
               impact=("Workflow publishing",), used_in=("routes/workflows.py",),
               advanced=True),

    # ── agent_runtime ──
    SettingDef("AGENT_RUNTIME_DEFAULT", "agent_runtime", "Default agent runtime",
               "Which runtime runs an agent step when neither the step nor the agent names one. "
               "Mistral-hosted runs the agent on Mistral, as always. Agents SDK builds the agent "
               "in this process with the Mistral Agents SDK (needs mistralai-agents installed); an "
               "agent that uses Mistral built-in tools, connectors, handoffs, moderation guardrails "
               "or file inputs stays Mistral-hosted whatever this says.",
               type="enum", options=("beta_api", "sdk"),
               option_labels=(("beta_api", "Mistral-hosted agents (current)"),
                              ("sdk", "Agents SDK where the agent allows it")),
               impact=("Running workflows", "Agent editing"),
               used_in=("agents_runtime/registry.py — choose",
                        "services/workflow_engine/step_runners.py — run_agent_step")),
    SettingDef("AGENT_SERVE_ON_CREATE", "agent_runtime", "Serve new agents on Mistral at once",
               "Off: an agent the planner or the Create Agent form makes is only designed — kept "
               "here and run locally (its chats stored in this backend) until someone presses "
               "Serve on its page. On: an agent on a Mistral model is created on Mistral straight "
               "away, as before. OpenAI and Anthropic agents are never created on Mistral.",
               type="bool", impact=("Agent creation", "Workflow planning", "Agents page"),
               used_in=("agents_runtime/serving.py — create",)),
    SettingDef("LOCAL_CHAT_MAX_ENTRIES", "agent_runtime", "Local chat history kept verbatim",
               "A chat with an agent that is not served is replayed to the model on every turn. "
               "Past this many entries the older part is summarised and only the recent half is "
               "replayed.",
               type="int", minimum=6, maximum=400, unit="entries",
               low_effect="Lower: cheaper, faster turns; older details survive only as a summary.",
               high_effect="Higher: more of the chat reaches the model word for word; each turn "
                           "costs more tokens.",
               impact=("Chats with unserved agents",),
               used_in=("services/local_conversations.py — history",),
               advanced=True),

    # ── connectors ──
    SettingDef("TOOLS_VIA_MCP_CONNECTOR", "connectors", "Tool Service as a connector",
               "Agents served on Mistral get this platform's tools through a custom connector to "
               "the Tool Service, so Mistral runs them itself instead of handing each call back "
               "here. Needs the Tool Service reachable from the internet (its public MCP URL) "
               "and its MCP token in the environment. Tools that need vault secrets, and agents "
               "that run locally, keep the usual path.",
               type="bool", impact=("Served agents", "Tools"),
               used_in=("services/tool_service_connector.py", "agents_runtime/serving.py")),
    SettingDef("HTTP_CONNECTORS_ENABLED", "connectors", "HTTP connectors (preview)",
               "Offer an HTTP connector for an integration whose API publishes an OpenAPI 3.x "
               "document: Mistral calls the API from the document, and no code is written for "
               "it. A Mistral private-preview feature — leave off unless the workspace has it.",
               type="bool", impact=("Workflow planning (integrations)", "Connectors"),
               used_in=("services/connector_service.py — create_http_connector",
                        "build_prereqs/analysis.py", "routes/connectors.py")),
    SettingDef("CONNECTOR_CALL_MODE", "connectors", "Connector call path",
               "How a connector step run here (and the connector page's test button) calls the "
               "tool. Direct uses Mistral's tool-call endpoint, which Mistral has deprecated. "
               "Conversation asks Mistral to run the one tool inside a conversation, the "
               "supported path; the model passes the step's arguments on unchanged. Deployed "
               "workflows always call connectors through the Workflows SDK.",
               type="enum", options=("direct", "conversation"),
               option_labels=(("direct", "Direct — tool-call endpoint (deprecated by Mistral)"),
                              ("conversation", "Conversation — Mistral runs the tool")),
               impact=("Running workflows", "Connectors"),
               used_in=("services/connector_service.py — call_connector_tool",),
               advanced=True),
    SettingDef("TOOL_SERVICE_PUBLIC_MCP_URL", "connectors", "Tool Service public MCP URL",
               "Where Mistral reaches the Tool Service's MCP endpoint, for example "
               "https://tools.example.com/mcp-server.",
               type="string", impact=("Served agents",),
               used_in=("services/tool_service_connector.py",),
               advanced=True),
    SettingDef("TOOL_SERVICE_MCP_TOKEN", "connectors", "Tool Service connector token",
               "Kept in backend/.env only, never sent to the browser. The Tool Service connector "
               "needs it; it must equal the Tool Service's MCP_SERVER_TOKEN.",
               type="secret", apply="restart", editable=False,
               impact=("Tool Service as a connector",),
               used_in=("services/tool_service_connector.py",),
               advanced=True),

    # ── process_knowledge ──
    SettingDef("PROCESS_KNOWLEDGE_DEFAULT", "process_knowledge", "On by default",
               "Whether the Process knowledge toggle starts on for a new visitor to the agent and "
               "workflow orchestration pages. Each page then remembers its own choice.",
               type="bool", impact=("Orchestrator", "Workflow planner"),
               used_in=("routes/processes.py — config",)),
    SettingDef("PROCESS_MATCH_MIN_SCORE", "process_knowledge", "Minimum match score",
               "When no document is attached, how well a process must match the request before "
               "it is used. Higher: fewer, surer matches. The Ontology → Scope tab shows the "
               "scores for any goal.", type="float", minimum=0, maximum=50,
               impact=("Process matching",), used_in=("process_knowledge/resolver.py",)),
    SettingDef("PROCESS_DOC_MAX_KB", "process_knowledge", "Max process document size",
               "Largest process document accepted on the Processes page and the orchestration "
               "pages.", type="int", minimum=16, maximum=10240, unit="KB",
               impact=("Process uploads",), used_in=("process_knowledge/validation.py",)),
    SettingDef("PROCESS_VIEW_CHARS", "process_knowledge", "Process text per decision",
               "The most process-document text one planning decision is shown. A larger document "
               "first loses stage inputs and outputs, then the end of its longest section; short "
               "sections such as mandatory controls stay whole.", type="int", minimum=2000,
               maximum=40000, unit="characters",
               impact=("Workflow planner", "Agent creation"), used_in=("process/context.py — render",),
               advanced=True),

    # ── guidance ──
    SettingDef("GUIDANCE_DEFAULT_MODE", "guidance", "Use guidance",
               "Auto: every build follows the active guidance in its scope. Off: only a build "
               "that asks for guidance gets it.", type="enum", options=("auto", "off"),
               option_labels=(("auto", "Auto — whenever guidance is in scope"),
                              ("off", "Off — only when a build asks")),
               impact=("Agent creation", "Workflow planning", "Refine with AI"),
               used_in=("layers/knowledge_context_layer.py — resolve_guidance",
                        "routes/knowledge.py — config")),
    SettingDef("GUIDANCE_PACK_SIZE", "guidance", "Guidance per build",
               "How many of the best-ranked guidance items one build takes into account. Each "
               "decision then sees only the ones for its kind of decision.",
               type="int", minimum=1, maximum=200, unit="items",
               impact=("Agent creation", "Workflow planning"),
               used_in=("layers/knowledge_context_layer.py — resolve_guidance",
                        "routes/knowledge.py — retrieve")),
    SettingDef("GUIDANCE_AUTO_APPROVE", "guidance", "Auto-approve distilled guidance",
               "Off: guidance distilled from a source waits for review on the Knowledge page. "
               "On: high-confidence items go live at once.", type="bool",
               impact=("Knowledge sources",), used_in=("knowledge/ingest.py",)),
    SettingDef("GUIDANCE_VIEW_SIZE", "guidance", "Guidance per decision",
               "The most guidance items shown to any one decision (agent design, instructions, "
               "rules, topology…). More is more context per call, and more to follow.",
               type="int", minimum=1, maximum=30, unit="items",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/pipeline.py — block", "routes/knowledge.py — retrieve"),
               advanced=True),
    SettingDef("GUIDANCE_VIEW_MIN", "guidance", "Places kept for every kind of decision",
               "After the best items are taken, each kind of decision that has fewer than this "
               "many gets the next-best items for it, so common guidance cannot crowd rarer "
               "guidance out (for example naming or data handling). 0 turns this off. Never "
               "more than 'Guidance per decision'.",
               type="int", minimum=0, maximum=30, unit="items",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/retrieval.py — select (view_min)",
                        "layers/knowledge_context_layer.py — view_min"),
               advanced=True),
    SettingDef("KNOWLEDGE_SOURCE_MAX_MB", "guidance", "Max guidance source size",
               "Largest file accepted as a guidance source on the Knowledge page. Industry documents have their own limit (Industry knowledge).",
               type="int", minimum=1, maximum=500, unit="MB",
               impact=("Knowledge sources",), used_in=("routes/knowledge.py — add_source",),
               advanced=True),

    # ── guidance_ranking ──
    SettingDef("GUIDANCE_PROCESS_RANKING", "guidance_ranking", "Rank against the process",
               "When a build has a process document, also match guidance to its stages, "
               "controls, risks, regulations and data — not only to the request. Finds guidance "
               "the request never mentions (KYC screening for 'vendor onboarding'). One extra "
               "embedding call per build.", type="bool",
               impact=("Agent creation", "Workflow planning", "Refine with AI"),
               used_in=("layers/knowledge_context_layer.py — resolve_guidance",
                        "process/context.py — query_text")),
    SettingDef("GUIDANCE_STAGE_RANKING", "guidance_ranking", "Rank per stage for workflow agents",
               "Re-rank the guidance each workflow agent sees for the process stage it "
               "performs, so the payment agent gets payment guidance and the intake agent "
               "intake guidance. Applies to agent design and agent rule choice.", type="bool",
               impact=("Workflow planning",),
               used_in=("knowledge/retrieval.py — render(focus)",
                        "layers/workflow/design_layer.py", "layers/workflow/rule_layers.py")),
    SettingDef("GUIDANCE_PROCESS_REQUIREMENTS", "guidance_ranking",
               "Task facts from the process (workflows)",
               "Workflow builds have no request analysis, so guidance that applies only to "
               "complex or conversational work could not be checked. On: the process "
               "document's number of steps and interaction style stand in for it.",
               type="bool", impact=("Workflow planning", "Refine with AI"),
               used_in=("layers/knowledge_context_layer.py — derived_requirements",
                        "process/context.py — derived_requirements")),
    SettingDef("GUIDANCE_GOAL_WEIGHT", "guidance_ranking", "Weight: meaning of the request",
               "How much matching the request's meaning counts. Keep it the largest weight so "
               "the request leads.", type="float", minimum=0, maximum=50,
               impact=("Guidance ranking",), used_in=("knowledge/retrieval.py — select",),
               advanced=True),
    SettingDef("GUIDANCE_PROCESS_WEIGHT", "guidance_ranking", "Weight: meaning of the process",
               "How much matching the process document's meaning counts.", type="float",
               minimum=0, maximum=50, impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — select",),
               advanced=True),
    SettingDef("GUIDANCE_PROCESS_WORD_WEIGHT", "guidance_ranking",
               "Weight: each word shared with the process",
               "Added for every word a guidance item shares with the process but not with the "
               "request.", type="float", minimum=0, maximum=10, impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — select",),
               advanced=True),
    SettingDef("GUIDANCE_PROCESS_WORDS_MAX", "guidance_ranking", "Most process words counted",
               "Cap on the shared process words counted per item, so a long document cannot "
               "outweigh the request.", type="int", minimum=0, maximum=50, unit="words",
               impact=("Guidance ranking",), used_in=("knowledge/retrieval.py — select",),
               advanced=True),
    SettingDef("GUIDANCE_STAGE_WEIGHT", "guidance_ranking", "Weight: meaning of the agent's stage",
               "How much matching the stage's meaning counts when a workflow agent's guidance is "
               "re-ranked.", type="float", minimum=0, maximum=50, impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — rank_for_stage",),
               advanced=True),
    SettingDef("GUIDANCE_STAGE_WORD_WEIGHT", "guidance_ranking",
               "Weight: each word shared with the stage",
               "Added for every word an item shares with the agent's stage.", type="float",
               minimum=0, maximum=10, impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — rank_for_stage",),
               advanced=True),
    SettingDef("GUIDANCE_STAGE_WORDS_MAX", "guidance_ranking", "Most stage words counted",
               "Cap on the shared stage words counted per item.", type="int", minimum=0,
               maximum=50, unit="words", impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — rank_for_stage",),
               advanced=True),
    SettingDef("GUIDANCE_CONDITION_BOOST", "guidance_ranking", "Bonus: conditions confirmed",
               "Added to an item whose conditions (risk level, data kind, complexity…) were all "
               "checked against the build and hold — it is clearly about this build.",
               type="float", minimum=0, maximum=50, impact=("Guidance ranking",),
               used_in=("knowledge/retrieval.py — select",),
               advanced=True),

    # ── industry_planning ──
    SettingDef("INDUSTRY_KNOWLEDGE_MODE", "industry_planning", "Use industry knowledge",
               "Auto: every agent and workflow plan whose request matches an industry, domain or "
               "subdomain uses the approved facts filed there and above it — regulations become "
               "steps, controls and rules; metrics and standards shape the data and the code. "
               "Off: plans are made without it, unless a build asks for it.",
               type="enum", options=("auto", "off"),
               option_labels=(("auto", "Auto — whenever the request's industry has knowledge"),
                              ("off", "Off — only when a build asks")),
               impact=("Agent creation", "Workflow planning", "Refine with AI", "Tool & activity code"),
               used_in=("layers/industry_knowledge_layer.py — process",
                        "knowledge/industry.py — resolve",
                        "routes/industry_knowledge.py — config")),
    SettingDef("INDUSTRY_JURISDICTIONS", "industry_planning", "Jurisdictions in scope",
               "Comma-separated regions or countries plans may use, e.g. EU, UK. Items marked "
               "global always count, and US includes US-CA. Empty: every jurisdiction.",
               type="string", impact=("Agent creation", "Workflow planning", "Tool & activity code"),
               used_in=("knowledge/industry.py — allowed_jurisdictions",)),
    SettingDef("INDUSTRY_IN_CODEGEN", "industry_planning", "Use in tool and activity code",
               "On: every tool and activity built during a plan is specified and generated against "
               "the industry's rules, thresholds, formulas and standards, and its tests exercise "
               "them. Off: code is written from the request alone.", type="bool",
               impact=("Tool & activity code",),
               used_in=("knowledge/industry_pipeline.py — code_items",
                        "layers/workflow/tool_gap_layer.py", "layers/agent/capability_gap_layer.py")),
    SettingDef("INDUSTRY_PACK_SIZE", "industry_planning", "Industry items per build",
               "How many of the best-ranked items one build takes into account. Each decision then "
               "sees only the categories that can change it.",
               type="int", minimum=1, maximum=200, unit="items",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/industry.py — select",)),
    SettingDef("INDUSTRY_VIEW_SIZE", "industry_planning", "Industry items per decision",
               "The most items shown to any one decision (decomposition, agent design, guardrails, "
               "rules, data flow…). More is more context per call, and more to follow.",
               type="int", minimum=1, maximum=30, unit="items",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/industry.py — view_items",),
               advanced=True),
    SettingDef("INDUSTRY_BODY_CHARS", "industry_planning", "Text per item",
               "The longest item text a decision or the code author is shown; longer items are "
               "cut with an ellipsis.", type="int", minimum=200, maximum=4000, unit="characters",
               impact=("Agent creation", "Workflow planning", "Tool & activity code"),
               used_in=("knowledge/industry.py — render, code_items",),
               advanced=True),
    SettingDef("INDUSTRY_INCLUDE_NARROWER", "industry_planning", "Use narrower nodes too",
               "On: a request matched to Lending can also use items filed on Mortgage when they "
               "clearly match the request. Off: only the matched node and the nodes above it.",
               type="bool", impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/industry.py — scope, select",),
               advanced=True),
    SettingDef("INDUSTRY_CODE_ITEMS", "industry_planning", "Industry items per tool or activity",
               "The most items one tool or activity specification is given, ranked for what it does. "
               "Definitions are only included when they share words with it.",
               type="int", minimum=0, maximum=12, unit="items", impact=("Tool & activity code",),
               used_in=("knowledge/industry.py — code_items",),
               advanced=True),

    # ── business_rules ──
    SettingDef("BUSINESS_RULES_MODE", "business_rules", "Use business rules in planning",
               "Auto: every agent and workflow plan fetches the approved rules of the industry, "
               "domain, process and subprocess its request matches. Off: plans are made without them.",
               type="enum", options=("auto", "off"),
               option_labels=(("auto", "Auto — rules that match the use case"), ("off", "Off")),
               impact=("Agent creation", "Workflow planning", "Refine with AI", "Tool & activity code"),
               used_in=("knowledge/industry.py — resolve",)),
    SettingDef("BUSINESS_RULES_FROM_PROCESSES", "business_rules", "Extract from process documents",
               "On: a process document is read for business rules when it becomes the active version "
               "of its process. A newer version replaces the rules of the one before it.",
               type="bool", impact=("Processes", "Business rules"),
               used_in=("knowledge/business_rules.py — schedule_document",)),
    SettingDef("BUSINESS_RULES_AUTO_APPROVE", "business_rules", "Auto-approve checked rules",
               "On: a rule extracted with high confidence, whose quote and numbers are found in the "
               "document, is used by plans at once; the others wait for review. Off: every "
               "extracted rule waits for review.", type="bool", impact=("Business rules",),
               used_in=("knowledge/business_rules.py — distil_source",)),
    SettingDef("BUSINESS_RULES_PACK_SIZE", "business_rules", "Rules per build",
               "How many of the best-matching rules one build takes into account.",
               type="int", minimum=1, maximum=200, unit="rules",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/industry.py — select_all",)),
    SettingDef("BUSINESS_RULES_VIEW_SIZE", "business_rules", "Rules per decision",
               "The most rules shown to any one planning decision.",
               type="int", minimum=1, maximum=40, unit="rules",
               impact=("Agent creation", "Workflow planning"),
               used_in=("knowledge/industry.py — view_items",),
               advanced=True),
    SettingDef("BUSINESS_RULES_CODE_ITEMS", "business_rules", "Rules per tool or activity",
               "The most rules one tool or activity's code is written against.",
               type="int", minimum=0, maximum=20, unit="rules", impact=("Tool & activity code",),
               used_in=("knowledge/industry.py — code_items",),
               advanced=True),

    # ── industry_sources ──
    SettingDef("INDUSTRY_AUTO_APPROVE", "industry_sources", "Auto-approve extracted facts",
               "Off: facts extracted from an uploaded document wait for review on the Industry "
               "knowledge page before plans use them. On: high-confidence facts go live at once. "
               "Structured packs are always imported as approved.", type="bool",
               impact=("Industry documents",), used_in=("knowledge/industry_ingest.py — distil_source",)),
    SettingDef("INDUSTRY_SOURCE_MAX_MB", "industry_sources", "Max document size",
               "Largest file accepted in the Catalog's Industry knowledge.",
               type="int", minimum=1, maximum=500, unit="MB", impact=("Industry documents",),
               used_in=("routes/industry_knowledge.py — add_source",)),
    SettingDef("INDUSTRY_MAX_EXCERPTS", "industry_sources", "Excerpts read per document",
               "A document is read in excerpts of about 12,000 characters; this many are read. The "
               "rest is skipped and the source says so.", type="int", minimum=1, maximum=200,
               unit="excerpts", impact=("Industry documents",),
               used_in=("knowledge/industry_ingest.py — distil",),
               advanced=True),

    # ── rag ──
    SettingDef("NEO4J_URI", "rag", "Neo4j URI",
               "Bolt URI of the knowledge graph. Applied immediately: the driver reconnects on "
               "save.", type="string",
               impact=("Knowledge graph", "Document graph search", "Ontology page"),
               used_in=("rag/graph_store.py — _get_driver (reset on change)",)),
    SettingDef("NEO4J_USER", "rag", "Neo4j user",
               "User the backend signs in to Neo4j as. Applied immediately.", type="string",
               impact=("Knowledge graph",), used_in=("rag/graph_store.py",)),
    SettingDef("NEO4J_PASSWORD", "rag", "Neo4j password",
               "Kept in backend/.env only, never sent to the browser.",
               type="secret", apply="restart", editable=False,
               impact=("Knowledge graph",), used_in=("rag/graph_store.py",)),
    SettingDef("NEO4J_DATABASE", "rag", "Neo4j database",
               "Database inside Neo4j that holds the graph. Applied immediately.", type="string",
               impact=("Knowledge graph",), used_in=("rag/graph_store.py",)),
    SettingDef("RAG_MAX_CHUNKS_PER_DOC", "rag", "Max chunks per document",
               "Hard ceiling on extraction calls per document, so one huge PDF cannot spend "
               "hundreds of calls.", type="int", minimum=1, maximum=1000, unit="chunks",
               impact=("Document ingestion cost",), used_in=("rag/ingest.py",)),
    SettingDef("RAG_CHUNK_CHARS", "rag", "Chunk size",
               "Characters per extraction chunk. Larger chunks mean fewer model calls but less "
               "precise entities.", type="int", minimum=1000, maximum=100000, unit="characters",
               impact=("Document ingestion cost", "Knowledge graph quality"),
               used_in=("rag/ingest.py",),
               advanced=True),
    SettingDef("RAG_CHUNK_OVERLAP", "rag", "Chunk overlap",
               "Characters repeated between neighbouring chunks so facts on a boundary are not "
               "lost.", type="int", minimum=0, maximum=20000, unit="characters",
               impact=("Knowledge graph quality",), used_in=("rag/ingest.py",),
               advanced=True),
    SettingDef("RAG_EXTRACTION_CONCURRENCY", "rag", "Extraction concurrency",
               "Chunks extracted in parallel.", type="int", minimum=1, maximum=32, unit="chunks",
               impact=("Document ingestion speed",), used_in=("rag/ingest.py",),
               advanced=True),
    SettingDef("RAG_TEXT_POLL_SECONDS", "rag", "Text poll interval",
               "How often the text Mistral extracts from an uploaded document is checked for.",
               type="int", minimum=1, maximum=120, unit="seconds",
               impact=("Document ingestion", "Workflow document inputs"),
               used_in=("rag/ingest.py", "workflow_inputs/documents.py"),
               advanced=True),
    SettingDef("RAG_TEXT_POLL_ATTEMPTS", "rag", "Text poll attempts",
               "Checks before a document is reported as failed to extract.",
               type="int", minimum=1, maximum=1000, unit="attempts",
               impact=("Document ingestion", "Workflow document inputs"),
               used_in=("rag/ingest.py", "workflow_inputs/documents.py"),
               advanced=True),

    # ── vault ──
    SettingDef("VAULT_ENABLED", "vault", "Vault on",
               "Off: nothing is read from or offered from the vault — tools fall back to the "
               "Tool Service's environment, and builds ask for nothing to be stored. Stored "
               "entries are kept.", type="bool",
               impact=("Tool & activity execution", "Build prerequisites", "Connector credentials"),
               used_in=("vault/store.py — enabled, resolve",
                        "services/tool_resolver.py — execute_tool")),
    SettingDef("VAULT_ALLOW_REVEAL", "vault", "Allow revealing sensitive values",
               "Off (recommended): a sensitive value can be replaced but never shown again. "
               "On: the eye button shows it, and every reveal is written to the audit log. "
               "Non-sensitive values (URLs, regions) are always shown.", type="bool",
               impact=("Settings → Vault",), used_in=("vault/store.py — reveal",)),
    SettingDef("VAULT_REDACT_RESULTS", "vault", "Mask vault values in results",
               "Replace any stored value that appears in a tool's result with [vault:NAME] "
               "before the result reaches an agent, a run log or a trace.", type="bool",
               impact=("Tool results", "Run logs", "Traces"),
               used_in=("services/tool_resolver.py — execute_tool", "vault/redact.py")),
    SettingDef("VAULT_DEFAULT_EXPIRY_DAYS", "vault", "Default expiry for new entries",
               "A new entry with no expiry date of its own expires after this many days, and "
               "code stops receiving it. 0: entries do not expire unless you set a date.",
               type="int", minimum=0, maximum=3650, unit="days",
               impact=("Settings → Vault", "Build prerequisites"),
               used_in=("vault/store.py — create_secret",)),
    SettingDef("VAULT_ROTATION_REMINDER_DAYS", "vault", "Rotation reminder",
               "Flag an entry whose value has not changed in this many days. A reminder only — "
               "the value keeps working. 0 turns the reminder off.", type="int", minimum=0,
               maximum=3650, unit="days", impact=("Settings → Vault",),
               used_in=("vault/store.py — _status",)),
    SettingDef("VAULT_ENV_FALLBACK", "vault", "Fall back to the Tool Service environment",
               "When a name is not in the vault, the Tool Service may still supply it from its "
               "own environment (listed in its SECRETS_ALLOWLIST). Off: only the vault supplies "
               "credentials, so every one is visible and audited here.", type="bool",
               impact=("Tool & activity execution", "Run prerequisites"),
               used_in=("services/tool_resolver.py — execute_tool",
                        "services/workflow_engine/prerequisites.py — secret checks"),
               advanced=True),
    SettingDef("VAULT_AUDIT_USE", "vault", "Audit every use",
               "Write an audit event each time code receives a value. Off: only the use count "
               "and last-used time are kept; changes, reveals and refusals are always audited.",
               type="bool", impact=("Settings → Vault → Audit",),
               used_in=("vault/store.py — resolve",),
               advanced=True),
    SettingDef("VAULT_AUDIT_RETENTION_DAYS", "vault", "Keep audit events for",
               "Older events are removed at start-up. 0 keeps them forever.", type="int",
               minimum=0, maximum=3650, unit="days", apply="restart",
               impact=("Settings → Vault → Audit",), used_in=("vault/store.py — purge_audit",),
               advanced=True),
    SettingDef("VAULT_VERSION_HISTORY", "vault", "Previous values kept",
               "How many earlier values of each entry are kept (encrypted) so a bad change can "
               "be rolled back. 0 keeps none.", type="int", minimum=0, maximum=50,
               impact=("Settings → Vault → History",), used_in=("vault/store.py — set_value",),
               advanced=True),

    # ── gateway ──
    SettingDef("GATEWAY_ENABLED", "gateway", "Route database work through the gateway",
               "On: saved query steps and agents' query_database calls go through the connection "
               "gateway — policy checks, idempotent writes in workflow runs, writes simulated and "
               "rolled back in dry runs, and an audit record per call (Runs → step → gateway calls). "
               "Off: they run directly, as before.", type="bool",
               impact=("Workflow database steps", "Agent database tools", "Dry runs"),
               used_in=("db_connections/queries.py — execute", "db_connections/tools.py — query_database",
                        "gateway/client.py")),
    SettingDef("GATEWAY_AUDIT_DAYS", "gateway", "Keep call records",
               "Days the gateway keeps its record of each call (0 = forever).",
               type="int", minimum=0, maximum=3650, unit="days",
               impact=("Run view — gateway calls", "Storage"), used_in=("gateway/audit.py — purge",)),
    SettingDef("GATEWAY_AUDIT_PREVIEW_DAYS", "gateway", "Keep argument and result previews",
               "Days the redacted previews of each call's arguments and result are kept (0 = forever). "
               "The call record itself stays for the period above.",
               type="int", minimum=0, maximum=3650, unit="days",
               impact=("Run view — gateway calls", "Storage"), used_in=("gateway/audit.py — purge",)),
    SettingDef("DATA_WRITE_SET_MAX_STATEMENTS", "gateway", "Statements in one write set",
               "The most write statements one database step may run in a single transaction "
               "(a write set) — a receipt, its returns and status updates together.",
               type="int", minimum=1, maximum=50, unit="statements",
               impact=("Workflow database steps",), used_in=("gateway/adapters/sql.py", "gateway/operations.py")),
    SettingDef("GATEWAY_SECRET_CACHE_SECONDS", "gateway", "Credential cache",
               "How long the gateway keeps a connection's credential in memory after reading it "
               "from the vault. A rejected credential is always re-read once.",
               type="int", minimum=0, maximum=3600, unit="seconds",
               impact=("Gateway calls", "Vault audit volume"), used_in=("gateway/credentials.py",),
               advanced=True),
    SettingDef("GATEWAY_SHARED_LIMITS", "gateway", "Share rate limits between processes",
               "A connection's rate limit is counted in the backend database, so several backend or "
               "gateway processes together stay within it. Off: each process counts on its own.",
               type="bool", impact=("Gateway calls",), used_in=("gateway/limits.py — take_token",),
               advanced=True),
    SettingDef("GATEWAY_SQL_POOL_IDLE_SECONDS", "gateway", "Database pool idle time",
               "A connection's pool of open database sessions is closed after this long unused.",
               type="int", minimum=0, maximum=86400, unit="seconds",
               impact=("Gateway calls", "Open database sessions"), used_in=("gateway/adapters/sql.py — sweep",),
               advanced=True),

    # ── systems ──
    SettingDef("SYSTEMS_LINK_AUTO", "systems", "Link a system without asking at",
               "A business system named in a request or process document is linked to a connection "
               "automatically when the match scores at least this (0–1) and clearly beats the next "
               "candidate; otherwise the build asks.", type="float", minimum=0.5, maximum=1.0,
               impact=("Build prerequisites",), used_in=("systems/linking.py",)),
    SettingDef("SYSTEMS_DISCOVERY_CRON", "systems", "Rediscover systems",
               "When every database connection is read again to detect changes: \"minute hour * * *\" in "
               "UTC (\"0 2 * * *\" is 02:00 daily). Empty: only on demand and before promotion.",
               type="string", impact=("Drift detection",), used_in=("systems/drift.py — scheduler",)),
    SettingDef("SYSTEMS_MAX_ENTITIES", "systems", "Tables read per connection",
               "The most tables (or API resources) discovery records for one connection.",
               type="int", minimum=10, maximum=10_000, unit="tables",
               impact=("System catalog",), used_in=("systems/discovery.py",)),
    SettingDef("SYSTEMS_LINK_MARGIN", "systems", "Lead needed to link without asking",
               "How far (0–1) the best match must score above the next candidate to be linked "
               "automatically; closer matches are asked about.", type="float", minimum=0.0, maximum=0.5,
               impact=("Build prerequisites",), used_in=("systems/linking.py",),
               advanced=True),
    SettingDef("SYSTEMS_SAMPLE_ROWS", "systems", "Sample rows per table",
               "Rows kept per table as masked samples for planning.", type="int", minimum=0, maximum=200,
               unit="rows", impact=("System catalog",), used_in=("systems/sql_discovery.py",),
               advanced=True),

    # ── system_copies ──
    SettingDef("SYSTEMS_COPY_DOCKER", "system_copies", "Copy servers in Docker",
               "With no copy server set, start one from the official PostgreSQL, MySQL or MariaDB "
               "image in Docker (on this machine only) to hold test copies.",
               type="bool", impact=("Test copies",), used_in=("systems/copies.py — container_server",)),
    SettingDef("SYSTEMS_COPY_TTL_MINUTES", "system_copies", "Keep test copies",
               "A test copy is dropped this long after it was made, if nothing dropped it sooner.",
               type="int", minimum=5, maximum=1440, unit="minutes",
               impact=("Test copies",), used_in=("systems/copies.py — purge_expired",)),
    SettingDef("SYSTEMS_SNAPSHOT_MAX_ROWS", "system_copies", "Largest copy",
               "Rows a test copy of a database may hold in all.", type="int", minimum=1000,
               maximum=10_000_000, unit="rows", impact=("Test copies",), used_in=("systems/copies.py",)),
    SettingDef("SYSTEMS_SNAPSHOT_ROWS", "system_copies", "Rows sampled per table",
               "A database too large to copy whole is copied as a subset: the rows the scenarios "
               "need, this many more from each table, and every row they reference.",
               type="int", minimum=50, maximum=100_000, unit="rows", impact=("Test copies",),
               used_in=("systems/subset.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_DOCKER_START_SECONDS", "system_copies", "Copy server start-up wait",
               "How long to wait for a copy server started in Docker to accept connections.",
               type="int", minimum=10, maximum=600, unit="seconds",
               impact=("Test copies",), used_in=("systems/copies.py — container_server",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_SERVER_URL", "system_copies", "Copy server",
               "The PostgreSQL server test copies of PostgreSQL databases are made on. It holds a "
               "password, so it is kept in backend/.env only (on the VM, docker-compose sets it).",
               type="secret", apply="restart", editable=False,
               impact=("Test copies",), used_in=("systems/copies.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_DIR", "system_copies", "Folder for SQLite copies",
               "Where copies of SQLite databases are written (empty: beside the platform database). "
               "Set in backend/.env.", type="string", apply="restart", editable=False,
               impact=("Test copies",), used_in=("systems/copies.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_IMAGE_POSTGRES", "system_copies", "PostgreSQL copy image",
               "Image a copy server for PostgreSQL is started from in Docker. Set in backend/.env.",
               type="string", editable=False, impact=("Test copies",), used_in=("systems/copies.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_IMAGE_MYSQL", "system_copies", "MySQL copy image",
               "Image a copy server for MySQL is started from in Docker. Set in backend/.env.",
               type="string", editable=False, impact=("Test copies",), used_in=("systems/copies.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_IMAGE_MARIADB", "system_copies", "MariaDB copy image",
               "Image a copy server for MariaDB is started from in Docker. Set in backend/.env.",
               type="string", editable=False, impact=("Test copies",), used_in=("systems/copies.py",),
               advanced=True),
    SettingDef("SYSTEMS_COPY_DOCKER_BIN", "system_copies", "Docker command",
               "The docker command used to start copy servers. Set in backend/.env.",
               type="string", editable=False, impact=("Test copies",), used_in=("systems/copies.py — _docker",),
               advanced=True),

    # ── ui_design ──
    SettingDef("UI_ACCENT", "ui_design", "Accent colour",
               "Brand colour for primary buttons, focus rings, active navigation, links and "
               "highlights.", type="enum", default="ember",
               options=("ember", "indigo", "violet", "blue", "cyan", "emerald", "amber", "rose"),
               option_labels=(("ember", "Ember (default)"), ("indigo", "Indigo"),
                              ("violet", "Violet"), ("blue", "Blue"), ("cyan", "Cyan"),
                              ("emerald", "Emerald"), ("amber", "Amber"), ("rose", "Rose")),
               impact=("Whole interface",), used_in=(_APPLIER,)),
    SettingDef("UI_COLOR_MODE", "ui_design", "Day / night mode",
               "What every page shows to someone who has not picked a mode with the sun/moon "
               "toggle in the sidebar (or Shift+Alt+L). A person's own choice is kept in their "
               "browser and always wins. Match system follows the device's light or dark setting.",
               type="enum", default="dark", options=("dark", "light", "system"),
               option_labels=(("dark", "Night (default)"), ("light", "Day"),
                              ("system", "Match the device")),
               impact=("Whole interface",),
               used_in=(_APPLIER, "frontend lib/theme.ts", "frontend components/layout/ThemeToggle.tsx")),
    SettingDef("UI_SURFACE_TONE", "ui_design", "Surface tone",
               "Tint of backgrounds, panels and the sidebar.", type="enum", default="neutral",
               options=("neutral", "warm", "cool", "midnight"),
               option_labels=(("neutral", "Neutral (default)"), ("warm", "Warm"),
                              ("cool", "Cool"), ("midnight", "Midnight blue")),
               impact=("Whole interface",), used_in=(_APPLIER,)),
    SettingDef("UI_FONT_BODY", "ui_design", "Interface font",
               "Typeface for body text, labels and controls.", type="enum", default="rubik",
               options=("rubik", "inter", "ibm-plex-sans", "dm-sans", "system"),
               option_labels=(("rubik", "Rubik (default)"), ("inter", "Inter"),
                              ("ibm-plex-sans", "IBM Plex Sans"), ("dm-sans", "DM Sans"),
                              ("system", "System UI")),
               impact=("Whole interface",), used_in=(_APPLIER,)),
    SettingDef("UI_FONT_DISPLAY", "ui_design", "Heading & code font",
               "Typeface for headings, numbers and code.", type="enum", default="space-mono",
               options=("space-mono", "jetbrains-mono", "ibm-plex-mono", "body"),
               option_labels=(("space-mono", "Space Mono (default)"),
                              ("jetbrains-mono", "JetBrains Mono"),
                              ("ibm-plex-mono", "IBM Plex Mono"),
                              ("body", "Same as interface font")),
               impact=("Headings", "Code blocks", "Stat tiles"), used_in=(_APPLIER,)),
    SettingDef("UI_TEXT_SCALE", "ui_design", "Text size & density",
               "Scales text and spacing of the whole interface together.", type="enum",
               default="default", options=("compact", "default", "comfortable", "large"),
               option_labels=(("compact", "Compact — 94%"), ("default", "Default — 100%"),
                              ("comfortable", "Comfortable — 106%"), ("large", "Large — 112%")),
               impact=("Whole interface",), used_in=(_APPLIER,)),
    SettingDef("UI_RADIUS", "ui_design", "Corner radius",
               "Roundness of cards, buttons, inputs and dialogs.", type="enum", default="default",
               options=("sharp", "default", "rounded", "extra"),
               option_labels=(("sharp", "Sharp — 4 px"), ("default", "Default — 8 px"),
                              ("rounded", "Rounded — 12 px"), ("extra", "Extra round — 16 px")),
               impact=("Whole interface",), used_in=(_APPLIER,)),
    SettingDef("UI_BACKGROUND_EFFECTS", "ui_design", "Background effects",
               "The soft glow and grid behind every page. Off gives a plain background.",
               type="bool", default=True,
               impact=("Page background",), used_in=("frontend routes/__root.tsx",)),

    # ── ui_layout ──
    SettingDef("UI_BRAND_TITLE", "ui_layout", "Product name",
               "First line of the sidebar header.", type="string", default="Agentic AI",
               impact=("Sidebar",), used_in=("frontend components/layout/Sidebar.tsx",)),
    SettingDef("UI_BRAND_SUBTITLE", "ui_layout", "Product subtitle",
               "Second line of the sidebar header.", type="string", default="Design Patterns",
               impact=("Sidebar",), used_in=("frontend components/layout/Sidebar.tsx",)),
    SettingDef("UI_DOCUMENT_TITLE", "ui_layout", "Browser tab title",
               "Name shown after the page name in the browser tab.", type="string",
               default="Agentic AI Design Patterns",
               impact=("Browser tab titles",), used_in=(_APPLIER,)),
    SettingDef("UI_NAV_LAYOUT", "ui_layout", "Navigation menu",
               "The sidebar's sections, the pages in each, which pages are shown, and what each "
               "feature is called. Add, rename, reorder or delete sections and move any page to "
               "any of them; switch a page off to hide it from the sidebar — it still opens "
               "from a link; the pencil renames a feature's sidebar label, page title, page "
               "description and browser tab name. Also in the admin console, under Navigation "
               "menu. Empty: the built-in menu and texts.",
               type="json", default="",
               impact=("Sidebar", "Page titles", "Browser tab titles"),
               used_in=("frontend components/layout/nav-items.ts",
                        "frontend routes/admin.navigation.tsx",
                        "frontend components/layout/FeatureText.tsx")),
    SettingDef("UI_SIDEBAR_COLLAPSED", "ui_layout", "Start with sidebar collapsed",
               "Whether the navigation opens as an icon rail or fully expanded.", type="bool",
               default=True, impact=("Sidebar",), used_in=("frontend routes/__root.tsx",)),
    SettingDef("UI_TOAST_POSITION", "ui_layout", "Notification position",
               "Where success and error notifications appear.", type="enum",
               default="top-right",
               options=("top-right", "top-center", "top-left", "bottom-right", "bottom-center",
                        "bottom-left"),
               option_labels=(("top-right", "Top right (default)"), ("top-center", "Top centre"),
                              ("top-left", "Top left"), ("bottom-right", "Bottom right"),
                              ("bottom-center", "Bottom centre"), ("bottom-left", "Bottom left")),
               impact=("Notifications",), used_in=("frontend routes/__root.tsx",)),

    # ── ui_behavior ──
    SettingDef("UI_API_TIMEOUT_SECONDS", "ui_behavior", "API request timeout",
               "How long the browser waits for one API call. Planning and tool synthesis are "
               "slow, so keep this generous.", type="int", default=420, minimum=10,
               maximum=3600, unit="seconds",
               impact=("Every page",), used_in=("frontend api/client.ts",),
               advanced=True),
    SettingDef("UI_HEALTH_POLL_SECONDS", "ui_behavior", "Status indicator refresh",
               "How often the sidebar's system status indicator checks the backend.",
               type="int", default=30, minimum=5, maximum=3600, unit="seconds",
               impact=("Sidebar status indicator",),
               used_in=("frontend components/layout/HealthIndicator.tsx",),
               advanced=True),

    # ── platform ──
    SettingDef("MISTRAL_API_KEY", "platform", "Mistral API key",
               "Kept in backend/.env only, never sent to the browser.",
               type="secret", apply="restart", editable=False,
               impact=("Everything that calls Mistral",),
               used_in=("dependencies.py", "services/mistral_worker.py", "app_settings/catalog.py")),
    SettingDef("DATABASE_URL", "platform", "Database URL",
               "The backend's own database. Set in backend/.env.",
               type="string", apply="restart", editable=False,
               impact=("All stored data",),
               used_in=("database.py", "services/workflow_engine/engine.py")),
    SettingDef("UPLOAD_MAX_MB", "platform", "Max upload size",
               "Largest file accepted by the upload endpoint (chat attachments, documents).",
               type="int", minimum=1, maximum=500, unit="MB",
               impact=("Chat attachments", "Document uploads"), used_in=("routes/uploads.py",)),
    SettingDef("SQL_TOOLS_DATABASE_URL", "platform", "SQL tools database URL",
               "Database the SQL tools (execute_sql_query, get_database_schema) query. Empty: "
               "the backend's own database.",
               type="string", apply="restart", impact=("SQL tools in agents and workflows",),
               used_in=("services/tool_registry.py",),
               advanced=True),
    SettingDef("CORS_ORIGINS", "platform", "CORS origins",
               "Comma-separated origins allowed to call the API from a browser.",
               type="string", apply="restart", impact=("Frontend access",), used_in=("main.py",),
               advanced=True),
    SettingDef("API_PREFIX", "platform", "API prefix",
               "Path prefix of every API route. The frontend expects /api.",
               type="string", apply="restart", editable=False, impact=("Frontend access",),
               used_in=("main.py",),
               advanced=True),

    # ── observability ──
    SettingDef("OBSERVABILITY_ENABLED", "observability", "Export traces",
               "Send a trace of every API action, workflow run, tool call and model call to "
               "Mistral Observability.", type="bool", apply="restart",
               impact=("Logs page",), used_in=("observability/tracing.py — setup",)),
    SettingDef("OBSERVABILITY_REDACT", "observability", "Redact secrets & PII",
               "Mask secrets and personal data in traces before they leave the process.",
               type="bool", apply="restart", impact=("Logs page", "Data protection"),
               used_in=("observability/tracing.py",)),
    SettingDef("OBSERVABILITY_ENVIRONMENT", "observability", "Environment",
               "Environment tag on every trace (development, staging, production).",
               type="string", apply="restart", impact=("Logs page",),
               used_in=("observability/tracing.py",)),
    SettingDef("OBSERVABILITY_SERVICE_NAME", "observability", "Service name",
               "Name traces are filed under; the Logs page filters by it.",
               type="string", apply="restart", impact=("Logs page",),
               used_in=("observability/tracing.py", "routes/observability.py"),
               advanced=True),
    SettingDef("OBSERVABILITY_ENDPOINT", "observability", "OTLP endpoint",
               "Where traces are sent. Empty: Mistral's telemetry endpoint.",
               type="string", apply="restart", impact=("Logs page",),
               used_in=("observability/tracing.py",),
               advanced=True),
    SettingDef("OBSERVABILITY_CONSOLE_URL", "observability", "Console URL",
               "Where the 'Open in Mistral' links on the Logs page point.", type="string",
               impact=("Logs page links",), used_in=("routes/observability.py",),
               advanced=True),
    SettingDef("OBSERVABILITY_MAX_ATTR_CHARS", "observability", "Max attribute size",
               "Inputs and outputs longer than this are clipped in traces.",
               type="int", minimum=1000, maximum=1000000, unit="characters",
               impact=("Logs page detail",), used_in=("observability/tracing.py",),
               advanced=True),
    SettingDef("OBSERVABILITY_MAX_LOG_LINES", "observability", "Max log lines per span",
               "Log lines captured on each span.",
               type="int", minimum=10, maximum=10000, unit="lines",
               impact=("Logs page detail",), used_in=("observability/tracing.py",),
               advanced=True),

    # ── worker ──
    SettingDef("MISTRAL_WORKER_ENABLED", "worker", "Run the workflows worker",
               "Start the Mistral Workflows worker subprocess together with the backend. Off: "
               "workflows cannot run on Mistral from this machine.",
               type="bool", apply="restart",
               impact=("Running workflows", "Workflow publishing"),
               used_in=("main.py — lifespan", "remote_servers/deployers.py")),
    SettingDef("AGENT_SDK_WORKERS_ENABLED", "worker", "Restart SDK agent workers",
               "Start an `agents serve` worker on backend start for every agent served as an "
               "Agents SDK worker, so it stays reachable in Mistral Studio.",
               type="bool", apply="restart", impact=("Agents served on the SDK",),
               used_in=("agents_runtime/sdk_serving.py — restore", "main.py — lifespan")),
    SettingDef("WORKER_STOP_GRACE_SECONDS", "worker", "Worker drain time",
               "How long a stopping or reloading worker may let its running activities finish "
               "before it is killed. The Workflows SDK v4 drains for up to 25 seconds; a shorter "
               "value cuts running steps off, and they time out and retry.",
               type="float", minimum=0, maximum=300, unit="seconds", apply="restart",
               low_effect="Lower: a reload or stop cuts running steps off sooner; they time out "
                          "and are retried.",
               high_effect="Higher: running steps get longer to finish, but a reload after "
                           "publishing takes up to this long.",
               impact=("Running workflows", "Workflow publishing"),
               used_in=("services/mistral_worker.py — _kill_process",
                        "services/workflow_packager.py — compose stop_grace_period"),
               advanced=True),
    SettingDef("DEPLOYMENT_NAME", "worker", "Worker deployment name",
               "Deployment the local worker registers workflows under on Mistral.",
               type="string", apply="restart",
               impact=("Running workflows", "Remote deployments"),
               used_in=("services/mistral_worker.py", "routes/workflows.py",
                        "remote_servers/deployers.py", "layers/workflow/finalize_layers.py"),
               advanced=True),
    SettingDef("MISTRAL_WORKFLOWS_DIR", "worker", "Compiled workflows directory",
               "Folder compiled workflow modules are written to and loaded from, relative to "
               "backend/.",
               type="string", apply="restart",
               impact=("Workflow publishing", "Running workflows"),
               used_in=("routes/workflows.py", "layers/workflow/finalize_layers.py",
                        "layers/workflow/plan_control.py", "services/mistral_worker.py"),
               advanced=True),
    SettingDef("AGENT_SERVE_DIR", "worker", "SDK agent project folder",
               "Where the generated `agents serve` project of each SDK-worker agent is written "
               "(relative to the backend folder).",
               type="string", apply="restart", impact=("Agents served on the SDK",),
               used_in=("agents_runtime/sdk_serving.py — serve_dir",),
               advanced=True),
]

_ROUTE_JOBS = {
    "need_normalise": ("Understanding the request",
                       "Turns a free-text request into a structured need.",
                       "layers/codegen/layers.py — need normalisation (R1)"),
    "policy_gate": ("Tool safety screen",
                    "Screens a tool or activity request against the tool safety rules switched "
                    "on for it (Settings → Tool safety). Not called when none are on.",
                    "layers/codegen/layers.py — policy screen (R2)"),
    "reuse_resolution": ("Reusing existing tools",
                         "Decides whether an existing tool or activity already does the job.",
                         "layers/codegen/layers.py — reuse resolution (R3)"),
    "spec_author": ("Writing the specification",
                    "Writes the specification the code is generated and tested against.",
                    "layers/codegen/layers.py — specification authoring (R4)"),
    "capability_gap": ("Spotting a missing tool (chat)",
                       "Decides in the Orchestrator chat whether a missing capability needs a "
                       "new tool.",
                       "layers/agent/capability_gap_layer.py"),
    "spec_revision": ("Revising a specification",
                      "When a tool or activity is rebuilt from an error, revises its "
                      "specification so the new version does exactly what you asked.",
                      "layers/codegen/feedback.py — rebuild-from-error"),
    "input_schema": ("Workflow run inputs",
                     "Designs a workflow's run inputs — fields, types, nested shapes — and one "
                     "realistic, consistent example to fill the run form with.",
                     "layers/workflow/input_schema_layer.py"),
    "workflow_revision": ("Refine with AI",
                          "Turns an instruction into edits of a saved workflow, and repairs "
                          "edits that would leave it invalid.",
                          "layers/revision/intent_layer.py, layers/revision/repair_layer.py"),
    "expression_step": ("Rules as expressions",
                        "Writes transform programs, decision tables and API step mappings in the "
                        "expression language instead of generated code.",
                        "step_makers/expression.py, step_makers/api.py"),
    "argument_wiring": ("Connecting steps (builder)",
                        "In the visual builder, binds an activity step's parameters to the "
                        "fields earlier steps and the workflow inputs provide, where the names "
                        "differ. Same-name fields are wired without a model call.",
                        "services/workflow_engine/argument_wiring.py"),
    "database_query": ("Database queries",
                       "Writes the one SQL statement a workflow step runs on your connected "
                       "database, against its real tables, and test-runs it.",
                       "layers/workflow/database_layer.py"),
    "prerequisite_analysis": ("What a build needs from you",
                              "Works out, before an agent or workflow is built, which "
                              "credentials, service URLs and facts it needs from you.",
                              "build_prereqs/analysis.py"),
}


def _code_guard(role: str) -> dict:
    """Refuse Codestral on every route of the tool/activity code pipeline."""
    from app.llm_routes import CODE_ROLES, EXCLUDED_CODE_MODELS

    if role not in CODE_ROLES:
        return {}
    return {"exclude_models": EXCLUDED_CODE_MODELS,
            "exclude_reason": 'Tool and activity code is written by the general reasoning models chosen here, never by Codestral.'}


def _route_defs() -> list[SettingDef]:
    """Four rows per route in app/llm_routes.py; defaults are the code's routes."""
    from app.llm_routes import _ROUTES

    defs = []
    for role, route in _ROUTES.items():
        prefix = f"ROUTE_{role.upper()}"
        title, job, where = _ROUTE_JOBS.get(
            role, (role.replace("_", " ").capitalize(), f"Route '{role}'.", f"Route '{role}'"))
        used = (where, "core/decision.py — decide(route=…)", "llm_routes.py — route_for")
        impact = (("Tool & activity synthesis", "Orchestrator chat") if role == "capability_gap"
                  else ("Agent creation", "Workflow planning") if role == "prerequisite_analysis"
                  else ("Workflow planning", "Workflow run form") if role == "input_schema"
                  else ("Refine with AI",) if role == "workflow_revision"
                  else ("Tool & activity synthesis (code pipeline)",))
        defs += [
            SettingDef(f"{prefix}_MODEL", "model_routes", "Model", job, type="model",
                       default=route.model, capability="chat", group=title,
                       impact=impact, used_in=used, **_code_guard(role)),
            SettingDef(f"{prefix}_EFFORT", "model_routes", "Reasoning effort",
                       "High thinks before answering (slower, better); None answers directly; "
                       "Omit leaves it to the model.", type="enum",
                       options=("high", "medium", "low", "none", "omit"),
                       option_labels=_EFFORT_LABELS,
                       default=route.reasoning_effort or "omit", group=title, advanced=True,
                       impact=impact, used_in=used),
            SettingDef(f"{prefix}_TIMEOUT_MS", "model_routes", "Timeout",
                       "Longest one call may take.", type="int", unit="ms",
                       minimum=5000, maximum=1_800_000, default=route.timeout_ms, group=title,
                       advanced=True,
                       impact=impact, used_in=used),
            SettingDef(f"{prefix}_FALLBACK", "model_routes", "Fallback model",
                       "Tried once when the primary model fails; 'none' disables.",
                       type="model", default=route.fallback_model or "none", allow_none=True,
                       capability="chat", group=title, impact=impact, used_in=used, **_code_guard(role)),
        ]
    return defs


#: Numeric settings: (at the minimum, at the maximum) — one short sentence each,
#: shown under the control with the default, minimum and maximum. Every int and
#: float setting must have an entry (tests/test_app_settings.py).
EFFECTS: dict[str, tuple[str, str]] = {
    "HUMAN_REVIEW_TIMEOUT_SECONDS": (
        "One minute to answer — most reviews time out before anyone sees them.",
        "30 days — a run nobody answers stays open that long."),
    "GOAL_MAX_ITERATIONS": (
        "One round — the agent reports whatever its first try achieved.",
        "6 rounds — better results on hard goals, for up to six times the time and cost."),
    "RUNNER_OUTPUT_BYTES": (
        "10 KB: a step that returns more than a few dozen records fails.",
        "A step may return 50 MB, which is held in memory and passed to the next step."),
    "SYSTEMS_LINK_MARGIN": (
        "0: a system is linked to the best match even when a second one scores the same.",
        "The best match must lead by half the scale; nearly every link is asked about."),
    "SYSTEMS_MAX_ENTITIES": (
        "Only the first 10 tables are recorded; steps on any other table are planned without its fields.",
        "Up to 10,000 tables are read — slow discovery and long planning prompts on big databases."),
    "SYSTEMS_COPY_DOCKER_START_SECONDS": (
        "A copy server that starts slowly is given up on after 10 seconds and the verification fails.",
        "A copy server that never starts holds the verification for up to 10 minutes."),
    "RUNNER_TIMEOUT_SECONDS": (
        "A code step is stopped after one second — only trivial computations finish.",
        "A hung code step holds its run for up to ten minutes before it is stopped."),
    "RUNNER_MEMORY_MB": (
        "64 MB: libraries such as pandas cannot load; small pure computations still run.",
        "A code step may use 8 GB, which the runner's host must have free."),
    "SYSTEMS_LINK_AUTO": (
        "Weak name matches link a system without asking — check the links at plan review.",
        "Only an exact, earlier-confirmed match links without asking; the build asks for the rest."),
    "SYSTEMS_SAMPLE_ROWS": (
        "No sample rows: the planner sees tables and fields but no example values.",
        "200 masked rows per table are kept and shown to the planner (longer prompts)."),
    "SYSTEMS_SNAPSHOT_MAX_ROWS": (
        "Only databases of up to a thousand rows can be copied for testing.",
        "Copies of up to ten million rows are made — slow, and large on disk."),
    "SYSTEMS_SNAPSHOT_ROWS": (
        "Subsets hold little beyond the scenarios' own records (fast, but fewer neighbours to test against).",
        "Subsets sample up to 100,000 rows per table (slow to build, large on disk)."),
    "SYSTEMS_COPY_DOCKER": (
        "PostgreSQL databases are copied only with a copy server set; MySQL and MariaDB are not copied.",
        "Docker containers are started on this machine to hold copies (needs Docker running)."),
    "SYSTEMS_COPY_TTL_MINUTES": (
        "A copy left behind by a failed run is dropped after five minutes (a long test may lose it).",
        "Left-behind copies stay up to a day."),
    "GATEWAY_SECRET_CACHE_SECONDS": (
        "Read from the vault on every call — always current, one vault audit event per call.",
        "A changed password reaches running workflows up to an hour late (a rejected one is re-read at once)."),
    "GATEWAY_SQL_POOL_IDLE_SECONDS": (
        "Pools close right after use — every call opens a fresh database session (slower).",
        "Sessions stay open up to a day without use, holding connections on your database."),
    "GATEWAY_AUDIT_DAYS": (
        "0 keeps call records forever.",
        "Records are kept for ten years."),
    "GATEWAY_AUDIT_PREVIEW_DAYS": (
        "0 keeps argument and result previews forever.",
        "Previews are kept for ten years."),
    "DATA_WRITE_SET_MAX_STATEMENTS": (
        "A database step writes with a single statement.",
        "One step may run up to 50 writes in one transaction — long locks on your tables."),
    "DB_SCHEMA_MAX_AGE_MINUTES": (
        "Never re-read: SQL is written against the table list from the last connection test.",
        "Re-read at most once a week — a table added or renamed since may be missed."),
    "MODEL_CATALOG_REFRESH_HOURS": (
        "0 turns automatic refresh off; the model list only updates when you press Refresh.",
        "The list is re-read only once a month; new or deprecated models are noticed late."),
    "TOOL_SERVICE_WAIT_SECONDS": (
        "0 fails at once when the Tool Service is restarting — runs fail during a rebuild.",
        "A call can hang up to 15 minutes when the Tool Service is really down."),
    "DECISION_CONCURRENCY": (
        "One planning call at a time — slow builds, but never rate limited.",
        "Many calls at once — fastest, but a modest quota will hit rate limits."),
    "DECISION_HEDGE_SECONDS": (
        "0 — never hedge: a slow model is waited on for its full timeout, every decision.",
        "10 minutes — in effect off; a slow model stalls each decision for that long."),
    "AGENT_HEDGE_SECONDS": (
        "0 — an agent step waits for its own model until the call times out.",
        "10 minutes — in effect off; a slow model stalls the step for that long."),
    "AGENT_CALL_TIMEOUT_SECONDS": (
        "20 seconds — long answers on a busy model are cut off and fall back.",
        "30 minutes — a model that never answers holds the step that long."),
    "WORKFLOW_DRY_RUN_TRANSIENT_RETRIES": (
        "0 — a scenario the model service did not answer is reported as not completed at once.",
        "Five more runs of each such scenario before it is reported as not completed."),
    "DECISION_MAX_RETRIES": (
        "A rate-limited call is not retried; the step falls back to its default at once.",
        "Keeps retrying for a long time before giving up — builds stay slow under limits."),
    "MODEL_SLOW_COOLDOWN_SECONDS": (
        "Every call waits on a slow model again before its second model answers.",
        "A model that timed out once is skipped for hours, even after it recovers."),
    "MODEL_SERVER_WAIT_SECONDS": (
        "A build stops at once when the model server cannot be reached.",
        "A build waits up to half an hour for a server that is down before it stops."),
    "DECISION_RETRY_BASE_SECONDS": (
        "Retries almost immediately and may be rate limited again.",
        "Waits a minute or more between retries — builds stall under rate limits."),
    "WORKFLOW_DESIGN_CONCURRENCY": (
        "Agents of a workflow are designed one by one — slowest planning.",
        "All agents designed at once — fastest, but heavy on the rate limit."),
    "AGENT_CREATION_CONCURRENCY": (
        "Agents are created on Mistral one by one.",
        "All agents created at once — may hit Mistral's rate limit."),
    "RULE_SELECTION_CONCURRENCY": (
        "Rules are chosen for one agent at a time.",
        "Rules chosen for all agents at once — may hit the rate limit."),
    "TOOL_SYNTHESIS_CONCURRENCY": (
        "Missing tools are built one at a time — long planning when several are needed.",
        "Many tools built at once — heavy load on the Tool Service and the model quota."),
    "RUN_CONCURRENCY": (
        "One build at a time per workspace — everyone else waits in line.",
        "Many builds at once — they compete for the same rate quota and run slower."),
    "RUN_DECISION_TIMEOUT_SECONDS": (
        "0 — no countdown: a question waits up to 6 hours for you.",
        "A full day before the recommended choice is taken."),
    "PLAN_REVIEW_TIMEOUT_SECONDS": (
        "Two minutes to read the plan — usually too short; the run is cancelled or approved unread.",
        "A day to answer — the run, and the page, wait that long."),
    "PLAN_REVIEW_MAX_ROUNDS": (
        "One change, then only approve or cancel.",
        "Up to 20 change rounds — each re-plans from the decision it affects."),
    "SCENARIO_FIRST_COUNT": (
        "One example run: every activity is built and checked on the typical case only.",
        "Eight runs: more outcomes and boundaries checked, a longer planning call."),
    "CHAIN_CHECK_REBUILDS": (
        "No rebuilds: a wrong result goes straight to you.",
        "Five rebuilds: more automatic fixes, each a few minutes of building."),
    "RUN_READY_REPAIR_ROUNDS": (
        "No repairs: failures are listed for you as they are.",
        "Eight rounds: more automatic fixes, each a dry run and a repair long."),
    "LEDGER_CHUNK_CHARS": (
        "Short parts — more extraction calls, each with less context around a rule.",
        "One call reads up to 40,000 characters — fewer calls, slower, details easier to miss."),
    "LEDGER_SUMMARY_FROM_CHARS": (
        "Even short requests are summarised; prompts rely on the requirements list alone.",
        "Requests are almost never summarised: long texts are pasted into every planning prompt."),
    "WORKFLOW_DRY_RUN_SCENARIOS": (
        "Only the designed example is run — the cheapest check.",
        "Eight scenarios per dry run — thorough, but each one runs every agent step."),
    "WORKFLOW_DRY_RUN_REPAIRS": (
        "A failing dry run is reported, never repaired automatically.",
        "Up to five repair rounds — more fixed automatically, longer planning."),
    "WORKFLOW_BUILD_AUTO_ATTEMPTS": (
        "One attempt — a failed build goes straight to an agent (or to you).",
        "Eight attempts — a spec that cannot be built is retried for a long time first."),
    "WORKFLOW_REVIEW_AUTO_TESTS": (
        "0 — an unverified workflow is kept as a draft as soon as the review times out.",
        "Five more test-and-repair passes before it is kept as a draft."),
    "AGENT_EVALUATION_TESTS": (
        "One test prompt per new agent.",
        "Six test prompts per new agent — more confidence, more model calls."),
    "REUSE_MIN_CONFIDENCE": (
        "Any existing agent that looks related is reused, even a poor fit.",
        "Existing agents are almost never reused; a new agent is designed every time."),
    "WORKFLOW_REGISTRATION_WAIT": (
        "Publishing reports 'pending' at once without waiting for the worker.",
        "Publishing can wait up to 10 minutes for the worker to register the workflow."),
    "WORKFLOW_MAX_VERSIONS": (
        "Only the current version is kept — nothing to roll back to.",
        "A long history is kept; the database grows with every save."),
    "RAG_CHUNK_CHARS": (
        "Small chunks: precise entities, but many more extraction calls per document.",
        "Huge chunks: few calls, but entities and relations are extracted less precisely."),
    "RAG_CHUNK_OVERLAP": (
        "No overlap — facts split across a chunk boundary can be lost.",
        "Large overlap — the same text is extracted again and again, wasting calls."),
    "RAG_MAX_CHUNKS_PER_DOC": (
        "Only the first chunk of each document is read.",
        "A very large document can spend up to 1,000 extraction calls."),
    "RAG_EXTRACTION_CONCURRENCY": (
        "Chunks are extracted one at a time — slow ingestion.",
        "Many chunks at once — fast, but likely to hit the rate limit."),
    "RAG_TEXT_POLL_SECONDS": (
        "Checks every second whether the document's text is ready — many requests.",
        "Checks only every 2 minutes — ingestion starts later than it could."),
    "RAG_TEXT_POLL_ATTEMPTS": (
        "Gives up after one check — slow documents are reported as failed.",
        "Keeps checking for a very long time before reporting a failure."),
    "OBSERVABILITY_MAX_ATTR_CHARS": (
        "Inputs and outputs in traces are clipped heavily — hard to debug.",
        "Full inputs and outputs are kept — traces become very large."),
    "OBSERVABILITY_MAX_LOG_LINES": (
        "Only a few log lines are kept per span.",
        "Very many log lines per span — large traces, slower Logs page."),
    "UPLOAD_MAX_MB": (
        "Only tiny files (1 MB) can be uploaded.",
        "Files up to 500 MB are accepted — uploads and processing get slow."),
    "PROCESS_DOC_MAX_KB": (
        "Only very short process documents are accepted.",
        "Process documents up to 10 MB are accepted — more prompt text per build."),
    "PROCESS_MATCH_MIN_SCORE": (
        "Any process that matches a single word may be used — wrong processes can be picked.",
        "Only near-exact matches are used — process knowledge is rarely found automatically."),
    "PROCESS_VIEW_CHARS": (
        "Decisions see only a short slice of the process — stages and controls get cut.",
        "Decisions see the whole of even large processes — every planning call costs more tokens."),
    "GUIDANCE_PACK_SIZE": (
        "Only the single best guidance item is considered per build.",
        "Up to 200 items considered — most decisions see more, weaker guidance."),
    "GUIDANCE_VIEW_SIZE": (
        "Each decision sees one guidance item — little context, easy to follow.",
        "Each decision sees up to 30 items — long prompts, harder to follow them all."),
    "GUIDANCE_VIEW_MIN": (
        "0: no places are kept — common guidance can push rarer kinds out entirely.",
        "Every kind of decision is topped up to its full share — larger, noisier packs."),
    "KNOWLEDGE_SOURCE_MAX_MB": (
        "Only tiny source files (1 MB) can be added on the Knowledge page.",
        "Sources up to 500 MB — distilling them takes many model calls."),
    "GUIDANCE_GOAL_WEIGHT": (
        "0: the meaning of the request is ignored when ranking guidance.",
        "The request's meaning outweighs everything else, process and stage included."),
    "GUIDANCE_PROCESS_WEIGHT": (
        "0: the process document's meaning is ignored when ranking guidance.",
        "The process can outrank the request — guidance may drift from what was asked."),
    "GUIDANCE_PROCESS_WORD_WEIGHT": (
        "0: words shared with the process do not count.",
        "Shared process words dominate — wordy items rank high whatever they say."),
    "GUIDANCE_PROCESS_WORDS_MAX": (
        "0: no process words are counted at all.",
        "Up to 50 shared words count — a long process document can drown the request."),
    "GUIDANCE_STAGE_WEIGHT": (
        "0: a stage's meaning does not change an agent's guidance order.",
        "The stage decides the order almost alone — the request barely matters."),
    "GUIDANCE_STAGE_WORD_WEIGHT": (
        "0: words shared with the agent's stage do not count.",
        "Shared stage words dominate the order of an agent's guidance."),
    "GUIDANCE_STAGE_WORDS_MAX": (
        "0: no stage words are counted.",
        "Up to 50 shared stage words count — long stages dominate the order."),
    "GUIDANCE_CONDITION_BOOST": (
        "0: confirmed conditions give no extra rank.",
        "Items whose conditions hold always come first, however unrelated otherwise."),
    "INDUSTRY_PACK_SIZE": (
        "One item per build — only the single best fact is used.",
        "Up to 200 items considered per build; each decision still sees its own few."),
    "INDUSTRY_VIEW_SIZE": (
        "Each decision sees one industry item.",
        "Up to 30 items per decision — long prompts, more to follow."),
    "INDUSTRY_BODY_CHARS": (
        "200 characters per item — long rules are cut short.",
        "Items shown whole up to 4,000 characters."),
    "INDUSTRY_CODE_ITEMS": (
        "0: tool and activity code gets no industry knowledge.",
        "Up to 12 items per specification."),
    "BUSINESS_RULES_PACK_SIZE": (
        "One rule per build — only the single best match is used.",
        "Up to 200 rules considered per build; each decision still sees its own few."),
    "BUSINESS_RULES_VIEW_SIZE": (
        "Each decision sees one business rule — others may be missed.",
        "Up to 40 rules per decision — long prompts, more to follow."),
    "BUSINESS_RULES_CODE_ITEMS": (
        "0: tool and activity code gets no business rules.",
        "Up to 20 rules per specification."),
    "INDUSTRY_SOURCE_MAX_MB": (
        "Files over 1 MB are refused — most PDFs of regulations will not fit.",
        "Files up to 500 MB are accepted; very large ones take minutes to read."),
    "INDUSTRY_MAX_EXCERPTS": (
        "Only the first ~12,000 characters of a document are read.",
        "Documents up to ~2.4 million characters are read whole."),
    "VAULT_AUDIT_RETENTION_DAYS": (
        "0 keeps audit events forever — the audit table only grows.",
        "Events are kept for up to 10 years."),
    "VAULT_VERSION_HISTORY": (
        "0 keeps no earlier values — a bad change cannot be rolled back.",
        "50 earlier values are kept per entry (encrypted)."),
    "VAULT_DEFAULT_EXPIRY_DAYS": (
        "0: new entries never expire.",
        "New entries expire after 10 years — effectively never."),
    "VAULT_ROTATION_REMINDER_DAYS": (
        "0 turns rotation reminders off.",
        "Reminds only after 10 years — effectively never."),
    "UI_API_TIMEOUT_SECONDS": (
        "The browser gives up after 10 s — planning and tool builds will appear to fail.",
        "Waits up to an hour for one call — a stuck request is noticed late."),
    "UI_HEALTH_POLL_SECONDS": (
        "Status checked every 5 s — current, but constant requests.",
        "Status checked hourly — the indicator can be badly out of date."),
}

#: Every model route's timeout (one per route) shares these.
ROUTE_TIMEOUT_EFFECT = (
    "5 s — a reasoning model rarely answers in time; calls fail or fall back.",
    "Up to 30 min per call — a hung call holds the build that long.")


def _with_effects(defs: list[SettingDef]) -> list[SettingDef]:
    from dataclasses import replace

    out = []
    for d in defs:
        effect = EFFECTS.get(d.key) or (
            ROUTE_TIMEOUT_EFFECT if d.key.startswith("ROUTE_") and d.key.endswith("_TIMEOUT_MS")
            else None)
        out.append(replace(d, low_effect=effect[0], high_effect=effect[1]) if effect else d)
    return out


def all_defs() -> list[SettingDef]:
    from app.app_settings.levels import with_level

    return [with_level(d) for d in _with_effects(DEFS + _route_defs())]


#: Settings the frontend reads from /settings/public.
UI_KEYS = [d.key for d in DEFS if d.key.startswith("UI_")]
