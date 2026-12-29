"""
Application settings loaded from environment variables.
"""

from pydantic_settings import BaseSettings
from typing import List
import os


#: Set below, once the settings store exists: a workspace's own value of a setting.
_workspace_attr = None
_MISSING = None


class Settings(BaseSettings):
    """Application configuration loaded from .env file."""

    def __getattribute__(self, name: str):
        # A workspace's own value (Settings page) wins for work done in that
        # workspace, so every ``settings.X`` read follows it.
        if _workspace_attr is not None and name[:1].isupper():
            own = _workspace_attr(name)
            if own is not _MISSING:
                return own
        return super().__getattribute__(name)

    # Mistral AI
    MISTRAL_API_KEY: str = ""
    #: Every planning decision (workflow and agent layers, rule selection,
    #: refine-with-AI) runs on this. The large model is the chosen default;
    #: measured (app/llm_routes.py), the medium model with high reasoning answers
    #: a design decision in ~16 s where the large one takes 140–190 s.
    MISTRAL_ORCHESTRATOR_MODEL: str = "mistral-large-4"
    #: Reasoning effort for decisions on the orchestrator model: high | medium |
    #: low | none | omit. A model that rejects the value is retried without it.
    ORCHESTRATOR_REASONING_EFFORT: str = "high"
    #: The second model: used when the orchestrator model fails, and raced
    #: against it when it is slow. When it names the orchestrator model itself,
    #: the other default (mistral-large-4 / mistral-medium-2604) is used.
    ORCHESTRATOR_FALLBACK_MODEL: str = "mistral-medium-2604"
    # Retired: code-related decisions now use model routes (app/llm_routes.py,
    # override with ROUTE_<ROLE>_MODEL). Kept so an existing .env still loads.
    MISTRAL_CODING_MODEL: str = ""

    # ── Models ──────────────────────────────────────────────────────────
    # Every one of these is editable on the Settings page, which also lists
    # where each is read (app/app_settings/registry.py).
    #: Measured 2026-11-16 on a deployed agent's own prompt: mistral-large-latest
    #: 148 s, mistral-medium-latest 1.7 s. The designer still picks the large
    #: tier when the work needs it (AGENT_MODEL_LARGE).
    DEFAULT_AGENT_MODEL: str = "mistral-medium-latest"
    #: An agent step whose own model has not answered after AGENT_HEDGE_SECONDS
    #: is also run — same instructions, function tools and guardrails — on this
    #: model, and the first answer is used. "none": never (the step then waits
    #: for its own model). Not used for agents with built-in connectors.
    AGENT_FALLBACK_MODEL: str = "mistral-medium-2604"
    AGENT_HEDGE_SECONDS: int = 40
    #: Time limit of one agent completion (the HTTP client's own is 120 s).
    AGENT_CALL_TIMEOUT_SECONDS: int = 180
    #: Before an agent is created, check its model answers a short test task in time;
    #: a model that does not is replaced by the next tier that does.
    AGENT_MODEL_HEALTH_CHECK: bool = True
    #: For agents whose archetype prefers reasoning (goal agents, planners).
    AGENT_MODEL_REASONING: str = "magistral-medium-latest"
    CHAT_DEFAULT_MODEL: str = "mistral-large-4"
    # The agent designers' prompts choose a tier by these labels
    # (mistral-large-latest / -medium- / -small-); each resolves to the model
    # configured for that tier. See resolve_agent_model().
    AGENT_MODEL_LARGE: str = "mistral-large-4"
    AGENT_MODEL_MEDIUM: str = "mistral-medium-3.5"
    AGENT_MODEL_SMALL: str = "mistral-small-latest"
    # Comma-separated: the models every model picker offers. (open-mistral-nemo
    # was dropped: Mistral's /v1/models no longer lists it.)
    AGENT_MODEL_CHOICES: str = (
        "mistral-large-4,mistral-large-latest,mistral-medium-latest,mistral-small-latest,"
        "codestral-latest"
    )

    # ── Model catalog (read from Mistral's /v1/models) ──────────────────
    #: The platform key's endpoint: the Default workspace's until it is given
    #: its own, and every call made outside a workspace.
    MISTRAL_API_BASE_URL: str = "https://api.mistral.ai"
    #: The URLs a new workspace is prefilled with, one per Mistral environment
    #: (app/auth/mistral_keys.py ENVIRONMENTS). A workspace keeps its own copy,
    #: so changing these does not move a workspace that already exists.
    MISTRAL_SERVERLESS_BASE_URL: str = "https://api.mistral.ai"
    MISTRAL_DEVELOPMENT_BASE_URL: str = ""
    MODEL_CATALOG_REFRESH_HOURS: float = 24.0
    AUTO_UPGRADE_DEPRECATED_MODELS: bool = False
    #: After a refresh, a configured model missing from a workspace's own list is
    #: replaced, for that workspace, by the closest model on it (model_match.py).
    AUTO_MATCH_MODELS: bool = True

    # Dynamic Tools
    AUTO_APPROVE_DYNAMIC_TOOLS: bool = True

    # Docker Tool Service
    TOOL_SERVICE_URL: str = "http://localhost:9000"
    # How long a call waits for the Tool Service to come back when its
    # connection is refused — a container restart takes 15-30s, and a workflow
    # step that fails on the first refusal fails the whole run.
    TOOL_SERVICE_WAIT_SECONDS: float = 90.0
    # Run approved tool code inside the backend (app/services/local_tools.py):
    # the source is fetched from the Tool Service once and cached, and each
    # call skips the HTTP round trip. Tools it cannot run here go to the Tool
    # Service as before.
    TOOL_EXECUTION_IN_BACKEND: bool = True

    # Database
    DATABASE_URL: str = f"sqlite:///{os.path.join(os.path.dirname(os.path.dirname(__file__)), 'sql_app.db')}"
    # The database the SQL tools (execute_sql_query, get_database_schema) work
    # on. Empty: DATABASE_URL. A deployed workflow points it at its own
    # database — a PostgreSQL container or an existing one — so agents never
    # query the worker's bookkeeping.
    SQL_TOOLS_DATABASE_URL: str = ""

    # CORS
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:5173"

    # API
    API_PREFIX: str = "/api"

    # Workflow engine (future)
    # ── Decision-call pacing ────────────────────────────────────────────
    # The orchestrators ask many small questions instead of one large one, and
    # the agent pipeline's facet layers ask five of them at once. That is fine
    # against a generous quota and a 429 storm against a modest one, so the
    # concurrency is capped and every call retries on a rate limit.
    DECISION_CONCURRENCY: int = 6
    #: A decision whose model has not answered after this many seconds is also
    #: asked of the fallback model, and the first good answer is used. 0: never.
    DECISION_HEDGE_SECONDS: int = 45
    DECISION_MAX_RETRIES: int = 4
    DECISION_RETRY_BASE_SECONDS: float = 2.0
    # Seconds a build waits for an unreachable model server before it stops (no defaults saved).
    MODEL_SERVER_WAIT_SECONDS: float = 180.0
    #: After a model times out, decisions that have a fallback model use the
    #: fallback for this long instead of waiting on it again (0: never skip).
    MODEL_SLOW_COOLDOWN_SECONDS: float = 600.0
    # Fan-out caps for the workflow planner's parallel layers.
    WORKFLOW_DESIGN_CONCURRENCY: int = 4
    AGENT_CREATION_CONCURRENCY: int = 5
    RULE_SELECTION_CONCURRENCY: int = 4
    TOOL_SYNTHESIS_CONCURRENCY: int = 6
    # Background runs (agent design, workflow planning, tool synthesis,
    # rebuilds) running at once per workspace; more wait in line, in order.
    RUN_CONCURRENCY: int = 4
    # Below this the planner designs a new agent instead of reusing one.
    REUSE_MIN_CONFIDENCE: float = 0.6

    #: How long a question a run asks (review, failed build, prerequisites)
    #: waits before its recommended choice is taken. 0: wait up to 6 hours.
    RUN_DECISION_TIMEOUT_SECONDS: int = 120

    # ── Verification (planner Verify stage, agent evaluation) ───────────
    #: Run a planned workflow end to end on designed scenarios before review,
    #: repairing what fails (workflow edits and activity code).
    #: Build attempts an activity or agent gets before the planner stops
    #: recommending "retry" (the choice taken when a question times out).
    WORKFLOW_BUILD_AUTO_ATTEMPTS: int = 3
    #: Times an unanswered review re-tests (and repairs) a workflow that has
    #: not passed verification before it is kept as a draft.
    WORKFLOW_REVIEW_AUTO_TESTS: int = 1
    WORKFLOW_DRY_RUN: bool = True
    WORKFLOW_DRY_RUN_SCENARIOS: int = 3
    WORKFLOW_DRY_RUN_REPAIRS: int = 2
    #: Times a scenario is run again when a step failed because the model
    #: service did not answer (timeout, rate limit) — never sent for repair.
    WORKFLOW_DRY_RUN_TRANSIENT_RETRIES: int = 2
    # ── Run-ready generation (docs/RUN_READY_WORKFLOW_PLAN.md) ─────────
    #: Turn the request into a numbered list of quoted requirements before
    #: planning. Each layer reads the part it needs, each requirement is traced
    #: to the step that carries it out, and the code is given its own verbatim.
    REQUIREMENT_LEDGER: bool = True
    #: Characters of the request read by one extraction call; a longer request
    #: is split on paragraph boundaries and read in parallel.
    LEDGER_CHUNK_CHARS: int = 8000
    #: A request at least this long is replaced in planning prompts by a short
    #: summary — its requirements list carries every detail. Shorter requests
    #: are kept whole.
    LEDGER_SUMMARY_FROM_CHARS: int = 2500
    #: Before anything is built, show the planned workflow (its graph, the data
    #: passed between steps, which requirement each step carries out, what will
    #: be created) and wait for approval. A requested change re-plans from the
    #: earliest decision it affects and shows the plan again. Off: plans are
    #: built without stopping, as before.
    PLAN_REVIEW: bool = True
    #: How long the plan review waits for an answer ("Keep waiting" extends it).
    PLAN_REVIEW_TIMEOUT_SECONDS: int = 1800
    #: What happens when nobody answers the plan review in time.
    PLAN_REVIEW_ON_TIMEOUT: str = "cancel"
    # A build nobody can be asked in stops when the compiled plan has blockers.
    PLAN_REVIEW_BLOCK_UNATTENDED: bool = True
    #: How many times the plan can be changed before only approve or cancel remain.
    PLAN_REVIEW_MAX_ROUNDS: int = 5
    #: Design the example runs with the plan, before anything is built: every
    #: record's expected value in each run. Each activity's worked examples are
    #: its slice of them (so neighbouring steps agree by construction), and the
    #: dry run starts from them.
    SCENARIO_FIRST: bool = True
    #: How many example runs are designed with the plan.
    SCENARIO_FIRST_COUNT: int = 3
    #: Build activities in the order data flows. Each is written knowing what the
    #: ones before it really returned on the example runs, and must run on it.
    #: Off: all at once when the data contract fixes their fields — faster, with
    #: disagreements found after the build.
    BUILD_IN_ORDER: bool = True
    #: After the build, run the example runs through the built activities
    #: together (each fed the real output of the ones before it) and rebuild
    #: one that gives the wrong result.
    CHAIN_CHECK: bool = True
    #: How many times a failing activity is rebuilt before the user is asked.
    CHAIN_CHECK_REBUILDS: int = 2
    #: After the dry run, check live what it stubbed (secrets, connectors,
    #: database statements, activity versions, agents) and mark the workflow
    #: ready or not ready. Also routes each dry-run failure to its fix.
    RUN_READY_GATE: bool = True
    #: Dry-run repair rounds when the gate is on (each fixes only failing steps).
    RUN_READY_REPAIR_ROUNDS: int = 4
    #: A workflow that is not ready is registered only when the user accepts it as it is.
    RUN_READY_BLOCK_REGISTRATION: bool = True
    #: Run independent planning layers at the same time: activities are built
    #: while agents are designed and created, and the requirements list is read
    #: while knowledge is looked up. Off: one after another, as before.
    PIPELINE_PARALLEL: bool = True
    #: A mandatory process control no step covers blocks the plan (else a warning).
    PROCESS_COVERAGE_BLOCKING: bool = True
    #: Test a newly created agent on designed prompts and revise it once if it fails.
    AGENT_EVALUATION: bool = True
    AGENT_EVALUATION_TESTS: int = 3

    WORKFLOW_REGISTRATION_WAIT: float = 30.0
    WORKFLOW_MAX_VERSIONS: int = 50
    UPLOAD_MAX_MB: int = 20

    # Process knowledge (Processes page, orchestration toggle)
    PROCESS_KNOWLEDGE_DEFAULT: bool = False
    PROCESS_DOC_MAX_KB: int = 10240
    PROCESS_MATCH_MIN_SCORE: float = 3.0
    #: Largest process-knowledge block one planning decision is shown (characters).
    PROCESS_VIEW_CHARS: int = 10000

    # Knowledge (Knowledge page): build guidance and reference items.
    # GUIDANCE_DEFAULT_MODE: auto — used whenever active guidance is in scope;
    # off — only when a request asks for it.
    GUIDANCE_DEFAULT_MODE: str = "auto"
    # Distilled items wait for review unless this is on (then high-confidence ones go live).
    GUIDANCE_AUTO_APPROVE: bool = False
    GUIDANCE_PACK_SIZE: int = 24
    GUIDANCE_VIEW_SIZE: int = 6
    #: Every layer view keeps at least this many candidates in the pack. 0: off.
    GUIDANCE_VIEW_MIN: int = 3
    # Picking guidance with process knowledge (app/knowledge/retrieval.py).
    #: Rank guidance against the run's process document as well as the goal.
    GUIDANCE_PROCESS_RANKING: bool = True
    #: Re-rank a workflow agent's guidance for its own process stage.
    GUIDANCE_STAGE_RANKING: bool = True
    #: Workflow builds: complexity / task type from the process document, so
    #: guidance conditioned on them is checked rather than "unknown".
    GUIDANCE_PROCESS_REQUIREMENTS: bool = True
    # Ranking weights. The goal should stay the strongest signal.
    GUIDANCE_GOAL_WEIGHT: float = 6.0
    GUIDANCE_PROCESS_WEIGHT: float = 3.5
    GUIDANCE_PROCESS_WORD_WEIGHT: float = 0.4
    GUIDANCE_PROCESS_WORDS_MAX: int = 6
    GUIDANCE_STAGE_WEIGHT: float = 5.0
    GUIDANCE_STAGE_WORD_WEIGHT: float = 0.6
    GUIDANCE_STAGE_WORDS_MAX: int = 8
    GUIDANCE_CONDITION_BOOST: float = 3.0
    KNOWLEDGE_EMBED_MODEL: str = "mistral-embed"
    #: Also reads PDFs and images attached to chats and runs (services/attachments.py).
    KNOWLEDGE_OCR_MODEL: str = "mistral-ocr-latest"
    #: For attached recordings: speech to text, and describing one without speech.
    ATTACHMENT_TRANSCRIBE_MODEL: str = "voxtral-mini-latest"
    ATTACHMENT_LISTEN_MODEL: str = "voxtral-small-latest"
    KNOWLEDGE_DISTILL_MODEL: str = "mistral-large-4"
    KNOWLEDGE_SOURCE_MAX_MB: int = 25

    # Industry knowledge (Catalog → Industry knowledge): facts filed on the domain
    # tree, read while planning and generating tool/activity code.
    #: auto — every plan in a matched industry uses it; off — only when a request asks.
    INDUSTRY_KNOWLEDGE_MODE: str = "auto"
    #: Best-ranked items one build takes into account.
    INDUSTRY_PACK_SIZE: int = 20
    #: Most items one planning decision is shown.
    INDUSTRY_VIEW_SIZE: int = 6
    #: Longest item text shown to a decision or the code author (characters).
    INDUSTRY_BODY_CHARS: int = 700
    #: Also use items filed below the matched node, when they match the request.
    INDUSTRY_INCLUDE_NARROWER: bool = True
    #: Comma-separated jurisdictions planning may use (global always counts). Empty: all.
    INDUSTRY_JURISDICTIONS: str = ""
    #: Give tool and activity code generation the industry rules, metrics and standards.
    INDUSTRY_IN_CODEGEN: bool = True
    #: Most items one tool or activity specification is given.
    INDUSTRY_CODE_ITEMS: int = 6
    #: Distilled items wait for review unless this is on (then high-confidence ones go live).
    INDUSTRY_AUTO_APPROVE: bool = False
    INDUSTRY_SOURCE_MAX_MB: int = 25
    #: Excerpts of one document that are read (about 12,000 characters each).
    INDUSTRY_MAX_EXCERPTS: int = 40
    #: Model that extracts industry facts from documents. Empty: the distillation model.
    INDUSTRY_DISTILL_MODEL: str = "mistral-large-latest"

    # Business rules (Business rules page): filed on an industry, domain,
    # subdomain, process or subprocess, fetched for each plan's use case.
    #: auto — every plan uses the approved rules that match it; off — none.
    BUSINESS_RULES_MODE: str = "auto"
    #: Rules one build takes into account / one decision sees / one activity's code follows.
    BUSINESS_RULES_PACK_SIZE: int = 20
    BUSINESS_RULES_VIEW_SIZE: int = 8
    BUSINESS_RULES_CODE_ITEMS: int = 6
    #: Read each process document for rules when it becomes the active version.
    BUSINESS_RULES_FROM_PROCESSES: bool = True
    #: Approve high-confidence rules whose quote and numbers are found in the
    #: document; the others wait for review.
    BUSINESS_RULES_AUTO_APPROVE: bool = True

    # Governance runtime: human review steps and reflective agents.
    HUMAN_REVIEW_TIMEOUT_SECONDS: int = 86400
    REFLECTION_MODEL: str = "mistral-medium-latest"
    #: Iterations a goal agent may take before it must stop and report.
    GOAL_MAX_ITERATIONS: int = 3

    # Vault (Settings → Vault): encrypted credentials and service URLs that
    # tools, activities and connectors receive at run time. The master keys
    # (VAULT_MASTER_KEYS) and the admin token (VAULT_ADMIN_TOKEN) are read
    # from the environment only — see app/vault/crypto.py and guard.py.
    VAULT_ENABLED: bool = True
    VAULT_ALLOW_REVEAL: bool = False
    VAULT_ENV_FALLBACK: bool = True
    VAULT_REDACT_RESULTS: bool = True
    VAULT_AUDIT_USE: bool = True
    VAULT_AUDIT_RETENTION_DAYS: int = 180
    VAULT_VERSION_HISTORY: int = 5
    VAULT_DEFAULT_EXPIRY_DAYS: int = 0
    VAULT_ROTATION_REMINDER_DAYS: int = 90

    # Build prerequisites: what an agent or workflow needs from the user
    # (credentials, service URLs, facts), worked out and settled before
    # anything is built. See app/build_prereqs.
    PREREQ_CHECK_ENABLED: bool = True
    PREREQ_AUTO_USE_VAULT: bool = True
    PREREQ_ASK_WHEN_SATISFIED: bool = False
    PREREQ_ASK_FOR_INFORMATION: bool = True
    PREREQ_ASK_INTEGRATIONS: bool = True
    #: A database connection's schema snapshot older than this is re-read before
    #: planning writes SQL against it (0 = every build; negative = never).
    DB_SCHEMA_MAX_AGE_MINUTES: float = 60

    # Connection gateway (app/gateway, design §4): saved query activities and
    # agents' database tools go through one component that checks policy,
    # resolves credentials, dedupes writes and audits every call.
    GATEWAY_ENABLED: bool = True
    GATEWAY_SECRET_CACHE_SECONDS: int = 60
    #: Rate-limit buckets in the backend database, shared by every gateway process
    #: (design §4.9.2). Off: each process keeps its own.
    GATEWAY_SHARED_LIMITS: bool = False
    GATEWAY_SQL_POOL_IDLE_SECONDS: int = 120
    GATEWAY_AUDIT_DAYS: int = 90
    GATEWAY_AUDIT_PREVIEW_DAYS: int = 14
    DATA_WRITE_SET_MAX_STATEMENTS: int = 12
    #: Serve the gateway's endpoint for code in the runner at /gateway/v1/…
    #: (app/gateway/server.py; run-token auth). Off when a standalone gateway
    #: server on the runner network serves it instead.
    GATEWAY_SERVER_MOUNT: bool = True
    #: The gateway as code in the runner reaches it ("" = http://127.0.0.1:8000/gateway).
    GATEWAY_RUNNER_URL: str = ""

    # Isolated step runner (runner/, design §5). RUNNER_URL empty: this process
    # runs the runner's entrypoint in a child process (process isolation —
    # development only). RUNNER_TOKEN and the GATEWAY_TOKEN_KEYs are secrets: set
    # in the environment or .env only, never on the Settings page.
    GATEWAY_TOKEN_KEY: str = ""
    GATEWAY_TOKEN_KEY_PREVIOUS: str = ""
    RUNNER_URL: str = ""
    RUNNER_TOKEN: str = ""
    RUNNER_HOME: str = ""
    RUNNER_TIMEOUT_SECONDS: int = 20
    RUNNER_MEMORY_MB: int = 512
    RUNNER_OUTPUT_BYTES: int = 2_000_000
    #: Contract for newly built activities: "v3" run(inputs, ports) — no I/O but
    #: through ports, run in the runner (the default from phase 7, when legacy
    #: activities lost in-process execution), or "v2" run(**kwargs) as before.
    CODE_CONTRACT: str = "v3"

    # System catalog (app/systems, design §6–7).
    #: A business system is linked to a connection without asking at this score
    #: or above, with at least SYSTEMS_LINK_MARGIN over the next candidate.
    SYSTEMS_LINK_AUTO: float = 0.85
    SYSTEMS_LINK_MARGIN: float = 0.15
    SYSTEMS_SAMPLE_ROWS: int = 20
    SYSTEMS_MAX_ENTITIES: int = 500
    #: Rows a copy may hold in all; a bigger source is copied as a subset
    #: (app/systems/subset.py) that keeps every foreign key whole.
    SYSTEMS_SNAPSHOT_MAX_ROWS: int = 200_000
    #: Rows sampled per table in a subset, beyond those the scenarios need.
    SYSTEMS_SNAPSHOT_ROWS: int = 2000
    #: container_snapshot: with no copy server, start one from the engine's
    #: official image in Docker (PostgreSQL, MySQL, MariaDB), on 127.0.0.1 only.
    SYSTEMS_COPY_DOCKER: bool = False
    SYSTEMS_COPY_DOCKER_BIN: str = "docker"
    SYSTEMS_COPY_DOCKER_START_SECONDS: int = 90
    SYSTEMS_COPY_IMAGE_POSTGRES: str = "postgres:16-alpine"
    SYSTEMS_COPY_IMAGE_MYSQL: str = "mysql:8.4"
    SYSTEMS_COPY_IMAGE_MARIADB: str = "mariadb:11"
    #: A platform-owned PostgreSQL server for copies of PostgreSQL databases
    #: (template clones). Environment-only: it holds a password.
    SYSTEMS_COPY_SERVER_URL: str = ""
    #: Where copies of SQLite databases are written ("" = beside the platform database).
    SYSTEMS_COPY_DIR: str = ""
    SYSTEMS_COPY_TTL_MINUTES: int = 60

    #: Check the planned workflow as a typed graph against the catalog before
    #: plan review (app/workflow_ir, design §8): links, access, types, value domains.
    IR_COMPILER: bool = True
    #: Wire the built saved-query steps' arguments from the compiled plan's data
    #: edges (design §8.8; layers/workflow/ir_final_check_layer.py).
    IR_LOWERING: bool = True
    # Phase 5 (design §9.5–9.6): deterministic steps are made as transforms and
    # decision tables in the expression language before falling back to code.
    EXPRESSION_STEPS: bool = True
    # Phase 4 (design §9.3–9.4): steps that call a business system's API become
    # api/action steps on a gateway operation instead of generated code.
    API_STEPS: bool = True

    # Phase 6 (design §11, §12.5, §13): verification on copies, promotion, shadow, drift.
    #: The build's dry run runs its scenarios on copies of the linked databases
    #: (copy mode, recordings, every other effect simulated) instead of rolled-back writes.
    # Phase 7: activities never run in the backend's process. True keeps legacy
    # (contract v2) activities running here while they are rebuilt as v3.
    LEGACY_ACTIVITIES_IN_PROCESS: bool = False
    #: In a deployment package, old-style (v2) code runs in the shipped runner
    #: (process isolation; API code limited to public addresses). True runs it
    #: in the worker's process as before, while a package is being migrated.
    PACKAGE_V2_IN_PROCESS: bool = False
    VERIFY_ON_COPIES: bool = True
    #: Scenarios verified at once (each on its own copy when the workflow writes).
    VERIFY_PARALLEL: int = 4
    #: Allow simulate-mode reads of a production connection that cannot be copied.
    VERIFY_READ_PRODUCTION: bool = False
    #: A written table with more rows than this is compared by count, not row by row.
    VERIFY_DIFF_MAX_ROWS: int = 50_000
    #: Promote a verified version with no write or external effects to live without a person.
    AUTO_PROMOTE: bool = False
    #: A version runs in shadow (writes simulated) before it may go live.
    SHADOW_BEFORE_LIVE: bool = True
    SHADOW_RUNS: int = 20
    SHADOW_DAYS: float = 3.0
    #: A breaking change to a system a live version writes, or a removed field or
    #: table one of its statements names, blocks the version from starting runs.
    BLOCK_ON_BREAKING_DRIFT: bool = True
    #: When every connection is rediscovered ("minute hour * * *", UTC; "" = never).
    SYSTEMS_DISCOVERY_CRON: str = "0 2 * * *"
    PREREQ_UNATTENDED_POLICY: str = "proceed"
    PREREQ_CODE_CHECK: bool = True
    PREREQ_BLOCK_RUN_ON_MISSING: bool = True

    WORKFLOW_MAX_STEPS: int = 20
    WORKFLOW_STEP_TIMEOUT: int = 60

    # How a connector step on the local engine (and the UI's "test tool") calls
    # the connector tool. "direct": POST /v1/connectors/{id}/tools/{tool}/call,
    # which Mistral has deprecated (no removal date yet). "conversation": a
    # one-tool conversation with the connector attached, which Mistral runs
    # server-side. Deployed workflows use the Workflows SDK's connector client
    # either way. See app/services/connector_service.py.
    CONNECTOR_CALL_MODE: str = "direct"
    # 5.8: agents served on Mistral get the Tool Service's tools through a
    # custom connector (the Tool Service's POST /mcp-server), so Mistral runs
    # them server-side. Off, unset URL/token, or any failure: function tools
    # and this backend's call-tool loop, as before. See
    # app/services/tool_service_connector.py.
    TOOLS_VIA_MCP_CONNECTOR: bool = False
    # 5.10 (Mistral private preview): an integration whose API publishes an
    # OpenAPI 3.x document can be registered as an HTTP connector (protocol
    # "http") instead of being written as code. Off: MCP connectors and code
    # only. See connector_service.create_http_connector.
    HTTP_CONNECTORS_ENABLED: bool = False
    # Where Mistral reaches the Tool Service's MCP endpoint, e.g.
    # https://tools.example.com/mcp-server (must be public).
    TOOL_SERVICE_PUBLIC_MCP_URL: str = ""
    # The Tool Service's MCP_SERVER_TOKEN. Environment only, never a setting row.
    TOOL_SERVICE_MCP_TOKEN: str = ""
    # Which runtime runs an agent that names none (app.agents_runtime.registry):
    # beta_api (Mistral-hosted agents, today's path) or sdk (Mistral Agents SDK,
    # needs mistralai-agents; agents it cannot run stay on beta_api).
    AGENT_RUNTIME_DEFAULT: str = "beta_api"
    #: The model that drives a "conversation" connector call.
    CONNECTOR_CALL_MODEL: str = "mistral-medium-latest"

    # Hold each workflow step to the agent version it was published against
    # (app/services/workflow_engine/agent_versions.py). Off: steps run the
    # live agent, so an agent edit changes every workflow using it.
    WORKFLOW_PIN_AGENT_VERSIONS: bool = False
    # How long a stopping worker may drain before it is killed. Workflows SDK
    # v4 lets running activities finish for up to 25 s after SIGTERM.
    WORKER_STOP_GRACE_SECONDS: float = 30.0
    # Deployment packages install the exact package versions this platform
    # runs (backend/constraints.txt in the package), so a deploy months later
    # gets what the workflow was built and tested with.
    PACKAGE_PIN_VERSIONS: bool = True

    # ── Agent serving (Mistral 2.0) ─────────────────────────────────────
    # Off: planners and the Create Agent form only design an agent (kept in
    # agent_definitions, addressed as local_<id>); it runs locally until a
    # person serves it. On: Mistral-model agents are created on Mistral at once.
    AGENT_SERVE_ON_CREATE: bool = False
    # Where `agents serve` projects for SDK-worker agents are generated.
    AGENT_SERVE_DIR: str = "../agent_serve"
    # Restart SDK-worker agents when the backend starts.
    AGENT_SDK_WORKERS_ENABLED: bool = True
    # Local chats (unserved agents): entries replayed before older ones are
    # summarised, and the model that writes the summary ("" = the default agent model).
    LOCAL_CHAT_MAX_ENTRIES: int = 40
    LOCAL_CHAT_SUMMARY_MODEL: str = ""

    # Mistral Workflows Worker
    DEPLOYMENT_NAME: str = "default"
    MISTRAL_WORKER_ENABLED: bool = True
    MISTRAL_WORKFLOWS_DIR: str = "../mistral_workflows"


    # ── Knowledge graph (Neo4j) ────────────────────────────────────────
    # The graph store for document RAG. Started by docker-compose.yml at the
    # repository root; the backend runs on the host and speaks Bolt to it.
    # Every call is guarded — an unreachable graph degrades RAG to the
    # document_library tool alone, it never fails a request.
    NEO4J_URI: str = "bolt://localhost:7687"
    NEO4J_USER: str = "neo4j"
    NEO4J_PASSWORD: str = "mistral-graph-rag"
    NEO4J_DATABASE: str = "neo4j"

    # ── Graph RAG ingestion ────────────────────────────────────────────
    # Entity/relation extraction is one LLM call per chunk, so these knobs are
    # the cost control. RAG_MAX_CHUNKS_PER_DOC is a hard ceiling: a 400-page
    # PDF would otherwise quietly spend a hundred calls on one upload.
    RAG_EXTRACTION_MODEL: str = "mistral-medium-2604"
    RAG_CHUNK_CHARS: int = 6000
    RAG_CHUNK_OVERLAP: int = 400
    RAG_MAX_CHUNKS_PER_DOC: int = 40
    RAG_EXTRACTION_CONCURRENCY: int = 4
    # Mistral extracts library text asynchronously. Poll rather than block, and
    # give up rather than leave a document "extracting" forever.
    RAG_TEXT_POLL_SECONDS: int = 5
    RAG_TEXT_POLL_ATTEMPTS: int = 60

    # ── Observability (traces on Mistral) ──────────────────────────────
    # Every API action, workflow run, step, rule verdict, tool call, pipeline
    # layer and model call is exported as an OpenTelemetry span to Mistral's
    # telemetry endpoint, and read back by the Logs page. See
    # app/observability/tracing.py.
    OBSERVABILITY_ENABLED: bool = True
    OBSERVABILITY_SERVICE_NAME: str = "mistral-dynamic-agent-tools"
    OBSERVABILITY_ENVIRONMENT: str = "development"
    # Empty = Mistral's endpoint (https://api.mistral.ai/telemetry/v1/traces).
    OBSERVABILITY_ENDPOINT: str = ""
    # Mask secrets and PII in span attributes before they leave the process,
    # with the Mistral SDK's default policy. Turn off only if the workspace is
    # allowed to hold raw customer data.
    OBSERVABILITY_REDACT: bool = True
    # Large inputs/outputs are clipped so one span stays well under the
    # exporter's payload limits.
    OBSERVABILITY_MAX_ATTR_CHARS: int = 16000
    OBSERVABILITY_MAX_LOG_LINES: int = 200
    # Where the "Open in Mistral" links on the Logs page point.
    OBSERVABILITY_CONSOLE_URL: str = "https://console.mistral.ai/observability/traces"

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse comma-separated CORS origins into a list."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def agent_model_choices(self) -> List[str]:
        return [m.strip() for m in self.AGENT_MODEL_CHOICES.split(",") if m.strip()]

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


def env_file() -> str | None:
    """The .env file settings and model routes read: ``APP_ENV_FILE``, else ``.env``.

    Empty: none. The test suites set it empty so a developer's own ``.env`` (real
    models, a real key) never changes what the tests see.
    """
    value = os.environ.get("APP_ENV_FILE")
    return ".env" if value is None else (value or None)


# Singleton settings instance
settings = Settings(_env_file=env_file())

# Overrides saved from the Settings page win over the environment.
from app.app_settings.core import MISSING as _MISSING  # noqa: E402
from app.app_settings.store import apply_overrides, get_store  # noqa: E402

apply_overrides(settings)
_workspace_attr = get_store().workspace_attr

#: The tier labels the agent designers' prompts choose between.
TIER_LABELS = ("mistral-large-latest", "mistral-medium-latest", "mistral-small-latest")


def resolve_agent_model(choice: str | None) -> str:
    """The model an agent runs on, for the model a designer (LLM or form) chose.

    A tier label resolves to the model configured for that tier; any other
    selectable model is kept; anything else falls back to DEFAULT_AGENT_MODEL.
    """
    name = map_model_name((choice or "").strip())
    tiers = {
        "mistral-large-latest": settings.AGENT_MODEL_LARGE,
        "mistral-medium-latest": settings.AGENT_MODEL_MEDIUM,
        "mistral-small-latest": settings.AGENT_MODEL_SMALL,
    }
    if name in tiers:
        return tiers[name]
    from app.agents_runtime import providers

    # Another provider's model: any this workspace can call, pinned or not.
    if name and (name in settings.agent_model_choices or providers.is_external(name)) and providers.usable(name):
        return name
    return settings.DEFAULT_AGENT_MODEL


def selectable_models_block() -> str:
    """For a planner's prompt: every model it may pick beyond the three tiers.

    The Settings list (AGENT_MODEL_CHOICES) less the models of providers this
    workspace cannot use.
    "" when the tiers are all there is.
    """
    from app.agents_runtime import providers

    tiers = {"mistral-large-latest", "mistral-medium-latest", "mistral-small-latest"}
    extra = [m for m in providers.usable_choices(settings.agent_model_choices) if m not in tiers]
    if not extra:
        return ""
    lines = "\n".join(f"- {m}" for m in extra)
    return ("\n\nMODELS YOU MAY ALSO CHOOSE (put the exact id in \"model\"; prefer a tier unless "
            "the task needs one of these; an id with a provider prefix such as openai: or "
            "anthropic: runs on that provider's model):\n" + lines + "\n")


def map_model_name(model_name: str) -> str:
    """Map frontend/alias model names to official Mistral model names."""
    if not model_name or not isinstance(model_name, str):
        return model_name
    mapping = {
        "default-large-latest": "mistral-large-latest",
        "default-medium-latest": "mistral-medium-latest",
        "default-small-latest": "mistral-small-latest",
        "open-default-nemo": "open-mistral-nemo",
    }
    return mapping.get(model_name, model_name)

