/* Shared models — mirror the backend Pydantic models. Copied from the spec. */
import type { FormValues } from "@/components/workflows/runForm/fieldModel";

/* ── Agents ─────────────────────────────────────────────────────────── */
export interface GuardrailCategoryThresholds {
  sexual?: number | null;
  hate_and_discrimination?: number | null;
  violence_and_threats?: number | null;
  dangerous?: number | null;
  criminal?: number | null;
  dangerous_and_criminal_content?: number | null;
  selfharm?: number | null;
  health?: number | null;
  financial?: number | null;
  law?: number | null;
  pii?: number | null;
  jailbreaking?: number | null;
}

export interface GuardrailModerationConfig {
  model_name?: string | null;
  custom_category_thresholds?: GuardrailCategoryThresholds | null;
  ignore_other_categories?: boolean;
  action?: "none" | "block" | null;
}

export interface GuardrailConfig {
  block_on_error?: boolean;
  moderation_llm_v1?: GuardrailModerationConfig | null;
  moderation_llm_v2?: GuardrailModerationConfig | null;
}

export interface Agent {
  id: string;
  name: string;
  model: string;
  description?: string;
  instructions?: string;
  tools?: unknown[];
  connectors?: ConnectorRef[];
  tier?: string;
  /** Platform-owned; DELETE returns 403. Hide the delete control. */
  protected?: boolean;
  created_at?: string;
  temperature?: number | null;
  top_p?: number | null;
  max_tokens?: number | null;
  random_seed?: number | null;
  frequency_penalty?: number | null;
  presence_penalty?: number | null;
  document_library_ids?: string[];
  /** The guardrail the forms edit; null when the agent has none. */
  guardrails?: GuardrailConfig | null;
  /** Further guardrails (Mistral allows several); kept as they are on a save. */
  more_guardrails?: GuardrailConfig[];
  /** False for an agent designed here and not served anywhere: it runs locally. */
  served?: boolean;
  /** Where it is served: "" (not served), "mistral", "sdk_worker" or "backend". */
  serve_mode?: AgentServeMode;
  /** "mistral", "openai" or "anthropic"; the model carries no prefix. */
  provider?: string;
  /** "beta_api" or "sdk". */
  runtime?: string;
  /** Set when an agent designed here is also served on Mistral. */
  mistral_id?: string;
}

export type AgentServeMode = "" | "mistral" | "sdk_worker" | "backend";

/** GET /api/agents/{id}/serving. */
export interface AgentServingStatus {
  agent_id: string;
  known: boolean;
  served: boolean;
  serve_mode: AgentServeMode;
  mistral_id?: string | null;
  runtime?: string | null;
  provider?: string | null;
  model?: string | null;
  /** "mistral", "sdk_worker", "backend", "local", "local-sdk" or "unknown". */
  runs: string;
  default_serve_mode?: AgentServeMode;
  sdk_worker?: { running?: boolean; pid?: number | null; name?: string; dir?: string } | null;
}

/** A model provider and whether this workspace has its key in the vault. */
export interface AgentProviderStatus {
  provider: string;
  secret: string | null;
  usable: boolean;
  reason: string;
}

/** An agent in a workflow that is not served; publishing asks what to do with it. */
export interface UnservedAgent {
  agent_id: string;
  name: string;
  provider: string;
  model: string;
  runtime: string;
  steps: string[];
  can_serve_on_mistral: boolean;
}

export type PublishAgentsDecision = "serve" | "local";

/** Phase 7: a workflow's cron schedule (applied on Mistral once published). */
export interface WorkflowSchedule {
  id: string;
  workflow_name: string;
  kind: "schedule";
  enabled: boolean;
  cron: string;
  time_zone: string;
  input?: Record<string, unknown>;
  suggested_from?: string;
  applied: boolean;
  remote_schedule_id?: string | null;
  remote_error?: string | null;
}

/** Phase 7: an inbound webhook that starts the workflow (its token is shown once). */
export interface WorkflowWebhook {
  id: string;
  workflow_name: string;
  kind: "webhook";
  enabled: boolean;
  note?: string;
  last_fired_at?: string | null;
  created_at?: string | null;
}

export interface WorkflowTriggers {
  workflow_name: string;
  published: boolean;
  available_in_chat: boolean;
  schedule: WorkflowSchedule | null;
  schedule_suggestion: { cron: string; time_zone: string } | null;
  webhooks: WorkflowWebhook[];
}

export interface PaginatedAgents {
  items: Agent[];
  page: number;
  page_size: number;
  total_pages: number;
  count: number;
}

/* ── Workflow definition ────────────────────────────────────────────── */
export type StepType = "agent" | "tool" | "connector" | "condition" | "transform" | "human_review";
export type WorkflowSourceKind = "planner" | "builder";

export interface NodeLayout {
  x: number;
  y: number;
}

export interface WorkflowStep {
  id: string;
  type: StepType;
  tier?: string | null;
  config: Record<string, unknown>;
  next_steps: string[];
  description?: string | null;
  /** Steps sharing a group id run concurrently. */
  parallel_group?: string | null;
}

export interface InputField {
  name: string;
  type: string;
  description?: string;
  required?: boolean;
  /* Optional presentation hints — the run form infers them when absent. */
  /** Human label; defaults to the name, humanised. */
  label?: string | undefined;
  /** text | long_text | email | url | date | datetime | integer | currency | percent. */
  format?: string | undefined;
  /** The only values the input accepts. */
  enum?: Array<string | number> | undefined;
  /** A realistic sample value, used as placeholder and by "Fill example". */
  example?: unknown;
  default?: unknown;
  min?: number | undefined;
  max?: number | undefined;
  /** Element type for arrays: string | number | integer | boolean | object. */
  items?: string | undefined;
  /**
   * JSON Schema of an object/array input's value — the fields of a record,
   * the shape of a list's entries. Taken from the activity parameter the input
   * feeds, so the run is refused when a required field is missing.
   */
  schema?: Record<string, unknown> | undefined;
  /* Document inputs (`type: "file"`) only. */
  /** Kinds of file accepted: pdf | docx | pptx | xlsx | csv | text | image. */
  accept?: string[] | undefined;
  /** Several documents of the same kind, up to `max_files`. */
  multiple?: boolean | undefined;
  max_files?: number | undefined;
  max_size_mb?: number | undefined;
}

/** A document uploaded for a document input — the value a run sends for it. */
export interface DocumentRef {
  $document: {
    library_id: string;
    document_id: string;
    name: string;
    mime: string;
    size: number;
  };
}

export interface InputDocumentUpload {
  ref: DocumentRef;
  name: string;
  mime: string;
  size: number;
  /** Characters of text Mistral read from it. */
  chars: number;
  preview: string;
  library_id: string;
  agent_ids: string[];
}

export interface WorkflowDefinition {
  id?: string | null;
  name: string;
  description?: string | null;
  steps: WorkflowStep[];
  entry_step: string;
  input_schema: InputField[];
  variables: Record<string, unknown>;
  is_deployed: boolean;
  archived: boolean;
  source: WorkflowSourceKind;
  /** Canvas coordinates; excluded from the semantic hash. */
  ui_layout: Record<string, NodeLayout>;
  published_hash?: string | null;
  has_unpublished_changes?: boolean;
  /** Optional workflow rules selected for this workflow; always-on rules apply regardless. */
  rules?: RuleRef[];
  /** Whether the planner found it ready to run; absent before the check existed. */
  readiness?: WorkflowReadiness | null;
  /** From the storage record; absent on definitions built in the browser. */
  created_at?: string | null;
  updated_at?: string | null;
}

/** The planner's ready-to-run check, kept on the workflow. */
export interface WorkflowReadiness {
  status: "ready" | "not_ready";
  problems: number;
  causes: string[];
  unchecked: string[];
}

/* ── Validation ─────────────────────────────────────────────────────── */
export type IssueSeverity = "error" | "warning";
export interface ValidationIssue {
  severity: IssueSeverity;
  code: string;
  message: string;
  step_id?: string | null;
  field?: string | null;
}
export interface ValidationResult {
  valid: boolean;
  issues: ValidationIssue[];
  error_count: number;
  warning_count: number;
}

/* ── Workflow revisions ─────────────────────────────────────────────── */
/** One edit a revision is made of — see backend `workflow_revisions/operations.py`. */
export interface RevisionOperation {
  op:
    | "add_step"
    | "remove_step"
    | "update_step"
    | "rename_step"
    | "move_step"
    | "set_next_steps"
    | "set_parallel_group"
    | "set_entry_step"
    | "update_workflow"
    | "upsert_input"
    | "remove_input";
  reason?: string;
  [key: string]: unknown;
}

export interface RevisionFieldChange {
  field: string;
  before: unknown;
  after: unknown;
}

export interface RevisionDiff {
  changed: boolean;
  steps_added: string[];
  steps_removed: string[];
  steps_modified: Array<{ step_id: string; changes: RevisionFieldChange[] }>;
  edges_added: Array<[string, string]>;
  edges_removed: Array<[string, string]>;
  entry_step: { before: string | null; after: string | null } | null;
  description: { before: string | null; after: string | null } | null;
  inputs: { added: string[]; removed: string[]; modified: string[] };
  stats: { added: number; removed: number; modified: number; edges: number; inputs: number };
}

export interface RevisionValidation extends ValidationResult {
  /** Issues the change creates… */
  introduced: ValidationIssue[];
  /** …and ones it clears. */
  resolved: ValidationIssue[];
}

export type RevisionStatus =
  "proposed" | "needs_clarification" | "applied" | "discarded" | "superseded" | "failed";

export interface RevisionTraceRow {
  name: string;
  label: string;
  state: "completed" | "skipped" | "failed";
  summary?: string | null;
  ms?: number | null;
  error?: string | null;
}

/** Why a Refine-with-AI turn made no change (`app/workflow_revisions/problems.py`). */
export interface RevisionProblem {
  kind: string;
  title: string;
  /** The actual cause, in the words it was reported. */
  message: string;
  next_step?: string | null;
  /** Sending the same request again can help. */
  retry: boolean;
  step_id?: string | null;
}

/** The failed run a turn worked from. */
export interface RevisionDiagnosis {
  execution_id?: string | null;
  status?: string | null;
  error?: string | null;
  /** The run could not be read, and why. */
  unreadable?: string | null;
  /** The workflow was saved again after the run. */
  outdated?: boolean;
  failed_steps?: Array<{
    step_id: string | null;
    step_type?: string | null;
    error?: string | null;
    tool_name?: string | null;
    failure_kind?: string | null;
  }>;
}

/** The fix, run on the step that failed with what it was given. */
export interface RevisionProof {
  status: "passed" | "failed" | "not_tried";
  steps: string[];
  step_id?: string | null;
  error?: string | null;
  reason?: string | null;
  ms?: number;
}

export interface RevisionLogRow {
  /** Milliseconds since the turn started. */
  ms: number;
  level: string;
  message: string;
}

/** One item of a Refine-with-AI fix plan, updated live while the turn runs. */
export interface FixPlanItem {
  id: string;
  kind: "workflow" | "code" | "check";
  title: string;
  detail?: string;
  status: "pending" | "in_progress" | "completed" | "failed" | "skipped";
  note?: string;
  /** Code fixes: the activity and the version the rebuild produced. */
  tool_name?: string | null;
  version?: number | null;
}

export interface WorkflowRevision {
  id: string;
  workflow_name: string;
  status: RevisionStatus;
  origin: "editor" | "planner";
  instruction: string;
  focus_step_ids: string[];
  base_hash: string | null;
  summary: string | null;
  clarification: string | null;
  reasoning: string | null;
  operations: RevisionOperation[];
  /** Edits that could not be made, and repairs made around the ones that were. */
  notes: string[];
  diff: RevisionDiff | null;
  validation: RevisionValidation | null;
  proposed_definition?: WorkflowDefinition | null;
  trace: RevisionTraceRow[];
  /** The fix plan this turn carried out, with how each item ended. */
  plan?: FixPlanItem[];
  error: string | null;
  problem?: RevisionProblem | null;
  diagnosis?: RevisionDiagnosis | null;
  proof?: RevisionProof | null;
  log?: RevisionLogRow[];
  applied_version: number | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface ProposeRevisionRequest {
  instruction?: string;
  focus_step_ids?: string[];
  operations?: RevisionOperation[];
  origin?: "editor" | "planner";
}

export interface ApplyRevisionResult {
  revision: WorkflowRevision;
  version_no: number | null;
  workflow: WorkflowDefinition | null;
  valid: boolean;
}

export interface WorkflowVersion {
  version_no: number;
  workflow_name: string;
  semantic_hash: string;
  source: "baseline" | "revision" | "builder" | "restore";
  label: string;
  revision_id: string | null;
  step_count: number;
  created_at: string | null;
  is_current: boolean;
  is_published: boolean;
}

export interface WorkflowVersionList {
  workflow_name: string;
  current_hash: string;
  versions: WorkflowVersion[];
  can_undo: boolean;
}

export interface RestoreVersionResult {
  restored_version: number;
  version_no: number | null;
  workflow: WorkflowDefinition | null;
}

export interface RevisionSuggestion {
  kind: "fix" | "improve" | "simplify";
  severity: IssueSeverity | null;
  code: string | null;
  step_id: string | null;
  title: string | null;
  prompt: string;
}

/** Where a prerequisite is fixed: a page, an in-place build, or an approval. */
export type PrerequisiteAction =
  | { type: "link"; to: string; label: string }
  | { type: "rebuild"; step_id: string; label: string }
  | { type: "approve"; tool_id: number; label: string; to?: string }
  /** A credential the step needs: add it to the vault (no id) or open its entry. */
  | { type: "vault"; name: string; id?: string | null; label: string; to: string };

/** One thing that must (or should) be true before a workflow runs. */
export interface Prerequisite {
  id: string;
  category: string;
  title: string;
  /** unmet blocks the run; warning lets it start but it may not work fully. */
  status: "met" | "unmet" | "warning" | "info";
  blocking: boolean;
  detail: string;
  step_id: string | null;
  instructions: string[];
  action: PrerequisiteAction | null;
}

export interface PrerequisiteReport {
  workflow_name: string;
  ready: boolean;
  blocking_count: number;
  warning_count: number;
  items: Prerequisite[];
}

/** Outcome of retrying one activity step's build (smoke-tested; broken builds roll back). */
export interface RebuildActivityResult {
  workflow_name: string;
  step_id: string;
  status: "reused" | "built" | "pending_approval" | "failed" | "blocked";
  tool_name: string;
  version: number | null;
  message: string;
  issues: string[];
  rolled_back: boolean;
  /** True when the step was re-bound and the workflow saved. */
  saved: boolean;
  valid: boolean;
  validation_issues: ValidationIssue[];
}

export interface ScriptResult {
  workflow_name: string;
  code: string;
  line_count: number;
  stale: boolean;
}

/* ── Builder catalog ────────────────────────────────────────────────── */
export interface CatalogAgent {
  id: string;
  name: string;
  model: string;
  description?: string | null;
  tier?: string | null;
  tools: string[];
  connectors: string[];
  domains: string[];
}
export interface CatalogTool {
  name: string;
  description?: string | null;
  parameters: Record<string, { type?: string; description?: string }>;
  required: string[];
  status: string;
  source: "builtin" | "native" | "dynamic";
}
export interface CatalogConnector {
  id: string;
  name: string;
  description?: string | null;
  icon_url?: string | null;
  is_directory: boolean;
  is_authenticated: boolean;
  active: boolean;
  tools: CatalogTool[];
}
export interface CatalogDomain {
  id: string;
  label: string;
  parent_id?: string | null;
  agent_count: number;
}
export interface BuilderCatalog {
  agents: CatalogAgent[];
  tools: CatalogTool[];
  /** Standalone workflow steps (synthesised with purpose "activity"). */
  activities?: CatalogTool[];
  connectors: CatalogConnector[];
  domains: CatalogDomain[];
  models: string[];
  tiers: string[];
}

/* ── Tools ──────────────────────────────────────────────────────────── */
export type ToolSource = "builtin" | "native" | "dynamic";
export interface Tool {
  id: string | number;
  name: string;
  version?: number | string;
  status?: string;
  description?: string;
  /**
   * The Tool Service returns `schema`; the native and built-in records the
   * backend appends return `schema_json`. Both shapes reach the UI, so both
   * are declared and `toolSchema()` picks whichever is present.
   */
  schema_json?: Record<string, unknown> | string | null;
  schema?: Record<string, unknown> | string | null;
  source_code?: string | null;
  hash?: string | null;
  sandbox_output?: string | null;
  mcp_published?: boolean;
  mcp_server_name?: string | null;
  created_at?: string;
  purpose?: string;
  /** "pure" (computation only) or "http" (calls an external API). */
  kind?: string;
  /** Version number within this tool's history; `version` is a free-text label. */
  version_no?: number;
  /** The version `/execute/{name}` runs when no version is pinned. */
  is_active?: boolean;
  side_effects?: string;
  /** A person must approve this version (declared write/delete side effects). */
  review_required?: boolean;
  /** JSON Schema for `data` on success — the fields later workflow steps read. */
  output_schema?: Record<string, unknown> | null;
  /** The SynthesisSpec this version was built from. */
  spec?: ToolSpec | null;
  /** How this version was verified. */
  report?: ToolReport | null;
}

/** The verdict of running one version by hand (`POST /api/tools/{id}/test`). */
export interface ToolTestResult {
  tool_id: number;
  tool_name: string;
  version: number | null;
  arguments: Record<string, unknown>;
  duration_ms: number;
  /** passed: matched the example · succeeded: ran, nothing to compare · the rest are failures. */
  outcome: "passed" | "succeeded" | "wrong_output" | "returned_error" | "call_failed";
  ok: boolean;
  error: string | null;
  expected: unknown;
  mismatch?: string | null;
  missing_fields?: string[];
  result: unknown;
  data?: unknown;
}

/** What to rebuild a version from (`POST /api/runs/rebuild`). */
export interface RebuildRequest {
  tool_id: number;
  error: string;
  comment: string;
  failing_input?: Record<string, unknown> | null;
  /** What the failing input should have produced — kept as a worked example. */
  expected_output?: unknown;
  update_workflows?: boolean;
}

export interface ToolSpecExample {
  input: Record<string, unknown>;
  output?: unknown;
  note?: string;
}

export interface ToolSpec {
  description?: string;
  input_schema?: Record<string, unknown>;
  output_schema?: Record<string, unknown> | null;
  examples?: ToolSpecExample[];
  api_details?: string;
  origin?: string;
}

export interface ToolCaseReport {
  case_id: string;
  origin: string;
  ok: boolean;
  expectation: string;
  detail?: string;
  input?: unknown;
  expected?: unknown;
  actual?: unknown;
}

export interface ToolAttempt {
  number: number;
  stage: string;
  ok: boolean;
  fault?: string | null;
  mode?: string;
  model?: string;
  cases_passed?: number;
  cases_total?: number;
}

export interface ToolReport {
  history?: string;
  model?: string;
  attempts?: ToolAttempt[];
  cases?: ToolCaseReport[];
  weak_plan?: boolean;
  warnings?: string[];
  corrected_examples?: { case_id: string; was: unknown; now: unknown }[];
  elapsed_seconds?: number;
  review?: { auto_approve?: boolean; review_required?: boolean; reason?: string };
}

/* ── Executions ─────────────────────────────────────────────────────── */
export const EXECUTION_STATUSES = [
  "PENDING",
  "RUNNING",
  "RETRYING_AFTER_ERROR",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
  "TERMINATED",
  "TIMED_OUT",
  "CONTINUED_AS_NEW",
] as const;
export type ExecutionStatus = (typeof EXECUTION_STATUSES)[number];

export const TERMINAL_STATUSES: ReadonlySet<string> = new Set([
  "COMPLETED",
  "FAILED",
  "CANCELLED",
  "TERMINATED",
  "TIMED_OUT",
  "CONTINUED_AS_NEW",
]);
export const ACTIVE_STATUSES: ReadonlySet<string> = new Set([
  "PENDING",
  "RUNNING",
  "RETRYING_AFTER_ERROR",
]);
export const isTerminal = (s?: string | null) => TERMINAL_STATUSES.has((s ?? "").toUpperCase());
export const isActive = (s?: string | null) => ACTIVE_STATUSES.has((s ?? "").toUpperCase());

export interface ExecutionStep {
  id: string;
  name: string;
  /** RUNNING | COMPLETED | FAILED */
  status: string;
  start_time_ms?: number | null;
  end_time_ms?: number | null;
  duration_ms?: number | null;
  error?: string | null;
  internal?: boolean;
  attributes?: Record<string, unknown>;
  input_preview?: string | null;
  output_preview?: string | null;
  parallel_group?: string | null;
}

export interface ExecutionDetail {
  execution_id: string;
  workflow_name: string;
  status: string;
  start_time?: string | null;
  end_time?: string | null;
  result?: unknown;
  error?: string | null;
  root_execution_id?: string | null;
  parent_execution_id?: string | null;
  run_id?: string | null;
  user_id?: string | null;
  deployment_name?: string | null;
  total_duration_ms?: number | null;
  source: "mistral" | "local";
  steps: ExecutionStep[];
  /** The failed run this one carries on from. */
  resumed_from?: string | null;
  /** The run that carries on from this one. */
  resumed_as?: string | null;
}

/** Whether a failed run can carry on, from which step, and what it would reuse. */
export interface ResumePreview {
  available: boolean;
  reason: string | null;
  step_id: string | null;
  reused_steps: string[];
  warnings: string[];
}

export interface ResumeResult {
  execution_id: string;
  resumed_from: string;
  workflow_name: string;
  step_id: string;
  reused_steps: string[];
  source: "mistral" | "local";
}

export interface ExecutionSummary {
  execution_id: string;
  workflow_name: string;
  status: string;
  start_time?: string | null;
  end_time?: string | null;
  total_duration_ms?: number | null;
  run_id?: string | null;
  root_execution_id?: string | null;
  parent_execution_id?: string | null;
  user_id?: string | null;
  source: "mistral" | "local";
}

export interface ExecutionListResponse {
  executions: ExecutionSummary[];
  next_page_token?: string | null;
  count: number;
  remote_available: boolean;
}

export interface TraceSpan {
  span_id: string;
  name: string;
  start_time_unix_nano: number;
  end_time_unix_nano?: number | null;
  attributes?: Record<string, unknown>;
  events?: Array<Record<string, unknown>>;
  children?: TraceSpan[] | null;
}
export interface TraceSummary {
  workflow_name?: string;
  execution_id?: string;
  status?: string;
  start_time?: string | null;
  end_time?: string | null;
  total_duration_ms?: number | null;
  span_tree?: TraceSpan | null;
}
export interface LogLine {
  seq: number;
  timestamp: string;
  level: "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL" | string;
  logger: string;
  message: string;
  step_id?: string | null;
}
export interface ExecutionLogsResponse {
  execution_id: string;
  logs: LogLine[];
  platform_logs: unknown[];
  next_seq: number;
  source: "local" | "mistral" | "none";
  detail?: string;
}
export interface WorkflowMetrics {
  execution_count?: number | null;
  success_count?: number | null;
  error_count?: number | null;
  average_latency_ms?: number | null;
  latency_over_time?: unknown;
  retry_rate?: number | null;
  available?: boolean;
  detail?: string;
}

/* ── Connectors ─────────────────────────────────────────────────────── */
export type ConnectorVisibility = "shared_org" | "shared_workspace" | "private";
export type ConnectorScope = "organization" | "workspace" | "user";

export interface Connector {
  id: string;
  name: string;
  title?: string;
  description: string;
  server?: string | null;
  icon_url?: string | null;
  system_prompt?: string | null;
  protocol: string;
  visibility: ConnectorVisibility | string;
  is_directory: boolean;
  is_authenticated: boolean;
  active: boolean;
  auth_type?: string | null;
  supported_auth_methods: string[];
  tool_count?: number | null;
  created_at?: string;
  modified_at?: string;
}
export interface ConnectorTool {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  required: string[];
}
export interface ConnectorRef {
  connector_id: string;
  include?: string[];
  exclude?: string[];
  requires_confirmation?: string[];
}

/* ── Libraries ──────────────────────────────────────────────────────── */
export interface Library {
  id: string;
  name: string;
  description?: string;
  document_count?: number;
  created_at?: string;
}
export interface LibraryDocument {
  id: string;
  filename: string;
  size?: number;
  created_at?: string;
  mime_type?: string;
}

/* ── Ontology ───────────────────────────────────────────────────────── */
export type SchemeId = "agent_tier" | "domain" | "capability" | "data_class" | "process";
export type Predicate =
  | "has_tier"
  | "serves_domain"
  | "handles_data_class"
  | "requires_capability"
  | "provides_capability"
  | "egresses_to"
  | "implements_process";
export type SubjectType = "agent" | "tool" | "connector" | "workflow" | "library";

export interface ConceptScheme {
  id: string;
  label: string;
  description: string;
}
export interface Concept {
  id: string;
  scheme_id: string;
  parent_id: string | null;
  label: string;
  definition: string;
  synonyms: string[];
  level?: number;
  /** domain scheme only: industry | domain | subdomain */
  level_name?: string;
}
export type AnnotationMap = Partial<Record<Predicate, string[]>>;
export interface AnnotationRow {
  id: number;
  subject_type: string;
  subject_id: string;
  predicate: string;
  concept_id: string;
  source: string;
}
export interface ConceptUsage {
  concept_id: string;
  children: string[];
  annotations: number;
  subjects: Array<{ subject_type: string; subject_id: string }>;
}
export interface ClassificationResult {
  domains: string[];
  requires_capability: string[];
  provides_capability: string[];
  data_classes: string[];
  tier: string;
  reasoning: string;
}
export interface KnowledgeEntry {
  id: number;
  concept_id: string;
  kind: string;
  title: string;
  body: string;
  tags: string[];
  as_of?: string | null;
  source: string;
  score?: number;
}
export interface TierOption {
  value: string;
  label: string;
  description: string;
}
export interface OntologyOverview {
  seeded: boolean;
  counts: { schemes: number; concepts: number; annotations: number };
  schemes: ConceptScheme[];
  predicates: Predicate[];
  subject_types: SubjectType[];
}

/* Ontology graph */
export interface OntologyGraphNode {
  id: string;
  kind: string;
  label: string;
  degree: number;
  scheme_id?: string;
  parent_id?: string | null;
  level?: number;
  definition?: string;
  synonyms?: string[];
  subject_id?: string;
  subject_type?: string;
  tier?: string;
  model?: string;
  status?: string;
  steps?: number;
  is_deployed?: boolean;
  archived?: boolean;
  description?: string;
  rollup?: Record<string, number>;
  rollup_total?: number;
  /** domain concepts: processes linked at or below this one. */
  process_count?: number;
  /** process concepts: the document shown with it. */
  document?: { id: number; version: number; status: string; title: string };
  /** process_document nodes. */
  document_id?: number;
  concept_id?: string;
  version?: number;
  stats?: Record<string, number>;
}
export interface OntologyGraphEdge {
  id: string;
  source: string;
  target: string;
  kind: string;
  label: string;
  source_of?: string;
  /** forward: source reveals target. reverse: target reveals source. */
  reveal?: "forward" | "reverse";
}
export interface OntologyGraph {
  nodes: OntologyGraphNode[];
  edges: OntologyGraphEdge[];
  counts: Record<string, number>;
  totals: { nodes: number; edges: number; concepts: number; annotations: number };
  kinds: string[];
  predicates: string[];
  scoped?: boolean;
  label?: string;
  matched_domains?: string[];
  goal?: string;
}

export const PREDICATE_LABELS: Record<Predicate, string> = {
  has_tier: "Tier",
  serves_domain: "Serves domain",
  handles_data_class: "Handles data",
  requires_capability: "Requires capability",
  provides_capability: "Provides capability",
  egresses_to: "Sends data to",
  implements_process: "Implements process",
};
export const PREDICATE_SCHEME: Record<Predicate, SchemeId> = {
  has_tier: "agent_tier",
  serves_domain: "domain",
  handles_data_class: "data_class",
  requires_capability: "capability",
  provides_capability: "capability",
  egresses_to: "data_class",
  implements_process: "process",
};

/* ── Graph RAG ──────────────────────────────────────────────────────── */
export type DocumentStatus =
  | "uploaded"
  | "indexing"
  | "extracted"
  | "extracting"
  | "proposed"
  | "graphed"
  | "unsupported"
  | "failed";

export interface RagDocument {
  id: number;
  library_id: string;
  mistral_doc_id: string;
  filename: string;
  mime_type: string;
  status: DocumentStatus;
  error: string | null;
  char_count: number;
  chunk_count: number;
  rules: string;
  trace_id: string | null;
  created_at: string | null;
  updated_at: string | null;
  in_library?: boolean;
  size?: number;
}
export interface DraftEntity {
  name: string;
  normalized: string;
  type: string;
  description: string;
  aliases: string[];
  confidence: number;
  source: string;
  mentions: { chunk_index: number; quote: string }[];
}
export interface DraftRelation {
  source: string;
  source_normalized: string;
  source_type: string;
  predicate: string;
  target: string;
  target_normalized: string;
  target_type: string;
  evidence: string;
  confidence: number;
  source_kind?: string;
}
export interface ExtractionDraft {
  id: number;
  document_id: number;
  status: "pending" | "edited" | "committed";
  model: string | null;
  rules: string;
  entity_count: number;
  relation_count: number;
  entities: DraftEntity[];
  relations: DraftRelation[];
  created_at: string | null;
  updated_at: string | null;
}
export interface LibraryCard {
  id: string;
  name: string;
  description: string;
  document_count: number;
  created_at: string;
  tracked_documents: number;
  graphed_documents: number;
  pending_documents: number;
  failed_documents: number;
  entities: number;
  relations: number;
  has_rules: boolean;
  /** Domain concepts the library is annotated as serving. */
  serves_domain?: string[];
  /** Entity types in the library's approved extraction ontology. */
  content_types?: string[];
  ontology_version?: number | null;
}
export interface GraphStatus {
  available: boolean;
  uri: string;
  database: string;
  reason: string | null;
}
export interface RagGraphNode {
  id: string;
  label: string;
  type: string;
  description: string;
  library_id: string | null;
  confidence: number | null;
  degree: number;
}
export interface RagGraphEdge {
  source: string;
  target: string;
  predicate: string;
  evidence: string;
  doc_id: string | null;
  confidence: number | null;
}
export interface GraphSnapshot {
  available: boolean;
  nodes: RagGraphNode[];
  edges: RagGraphEdge[];
  truncated: boolean;
  scope: "document" | "library" | "all";
  library_id: string | null;
  document_id: number | null;
}
export interface TimelineEvent {
  id: number;
  trace_id: string;
  parent_id: number | null;
  scope: "ingest" | "query";
  subject: string;
  stage: string;
  status: "running" | "ok" | "failed" | "skipped";
  message: string | null;
  meta: Record<string, unknown>;
  seq: number;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number | null;
}
export interface TimelineTrace {
  trace_id: string;
  scope: "ingest" | "query";
  subject: string;
  stages: number;
  failed: number;
  running: number;
  duration_ms: number;
  started_at: string | null;
  ended_at: string | null;
  root_stage: string | null;
  status: "ok" | "failed" | "running";
}
export interface QueryPlan {
  query: string;
  rewritten: string;
  sub_queries: string[];
  entity_hints: string[];
  intent: string;
  backend: string;
  agent_id?: string | null;
  reason?: string;
  cached?: boolean;
}
export interface MatchedEntity {
  name: string;
  normalized: string;
  type: string;
  description: string;
  aliases: string[];
  library_id: string;
  confidence: number;
  score: number;
}
export interface RetrievedRelation {
  source_name: string;
  source_type: string;
  target_name: string;
  target_type: string;
  predicate: string;
  evidence: string;
  confidence: number;
  doc_id: string | null;
  filename: string | null;
  hops: number;
  score: number;
  sources: string[];
}
export interface SearchResult {
  plan: QueryPlan;
  entities: MatchedEntity[];
  relations: RetrievedRelation[];
  passages: {
    name: string;
    type: string;
    description: string;
    doc_id: string;
    filename: string;
    quote: string;
    chunk_index: number;
  }[];
  available: boolean;
  reason: string;
  /** Exactly what the agent's tool hands the model. */
  rendered: string;
}

/* ── Uploads ────────────────────────────────────────────────────────── */
/** A file attached to a message (POST /api/uploads/file). */
export type AttachmentKind = "image" | "audio" | "document" | "text";
export interface Attachment {
  upload_id: string;
  filename: string;
  kind: AttachmentKind;
  mime: string;
  size: number;
  url: string;
}
/** How each kind reaches a model: as it is ("native") or converted to text ("text"). */
export interface InputSupport {
  model: string | null;
  api: string;
  kinds: Record<AttachmentKind, { mode: "native" | "text"; extensions: string[] }>;
}

export interface UploadResult {
  filename: string;
  content_type: string;
  size_bytes: number;
  image_base64: string;
  image_url: string;
  image_mime: string;
}

/* ── Chat sessions (client-side only, persisted) ────────────────────── */
export interface Message {
  id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  streaming?: boolean | undefined;
  timestamp?: string | undefined;
  imageUrl?: string | undefined;
  imageBase64?: string | undefined;
  imageMime?: string | undefined;
  /** What each agent rule decided on this turn (assistant messages only). */
  ruleOutcomes?: RuleOutcome[] | undefined;
  /** Files attached to this (user) message. */
  attachments?: Attachment[] | undefined;
  /** A reasoning model's thinking before its answer — shown, never sent back as history. */
  thinking?: string | undefined;
  /** Why this reply has no answer (the model or the request failed). */
  error?: string | undefined;
  /** The agent that answered, when it was not the chat model. */
  agentName?: string | undefined;
  /** What a model is told besides `content`: a run's result, or why it failed. */
  context?: string | undefined;
  /** The workflow card shown under this message. */
  card?: WorkflowCard | undefined;
}

/** Who the next playground message goes to. None means the chat model. */
export interface ChatTarget {
  kind: "agent" | "workflow";
  /** Agent id, or workflow name. */
  id: string;
  name: string;
}

/** A workflow being filled in through chat. */
export interface WorkflowDraft {
  workflow: string;
  values: FormValues;
  /** The input the person was last asked for. */
  asked: string | null;
}

export type WorkflowCard =
  /** The control for one input, under the question that asks for it. */
  | { kind: "ask"; workflow: string; field: string }
  /** Every input with its value, and the Run button. */
  | { kind: "review"; workflow: string }
  | {
      kind: "run";
      workflow: string;
      executionId: string;
      /** What it was started with, for "Run again". */
      values: FormValues;
      /** Set once the run has ended. */
      status?: string | undefined;
    };

export interface ChatSession {
  id: string;
  type: "general" | "agent";
  agentId?: string | null;
  /** Mistral conversation id, once the first response arrives. */
  conversationId?: string | null;
  /** Playground: who the next message goes to. */
  target?: ChatTarget | null;
  /** Playground: the conversation held with each agent, by agent id. */
  agentConversations?: Record<string, string>;
  /** Playground: the workflow being filled in. */
  draft?: WorkflowDraft | null;
  title: string;
  messages: Message[];
  updatedAt: number;
}

/* ── Health ─────────────────────────────────────────────────────────── */
export interface HealthResponse {
  status?: string;
  service?: string;
  version?: string;
  docker_tool_service?: string;
  [k: string]: unknown;
}

/* ── Orchestrator SSE payloads ──────────────────────────────────────── */
export interface AgentConfigEvent {
  agent_name: string;
  model?: string;
  tier?: string;
  tools?: Array<string | Record<string, unknown>>;
  connectors?: Array<string | Record<string, unknown>>;
}

export interface OrchestrateDoneEvent {
  agent_id: string;
  agent_name?: string;
}

/* ── Rules ──────────────────────────────────────────────────────────── */
export type RuleScope = "agent" | "workflow";
export type RuleEnforcement = "block" | "warn" | "fix";
export type RuleOutcomeKind = "passed" | "blocked" | "warned" | "fixed" | "applied";
export type RuleAppliedBy = "always" | "ai" | "user" | "targeted";

export interface RuleParamField {
  key: string;
  label: string;
  kind: "tags" | "multiselect" | "number" | "select" | "checkboxes" | "toggle" | "text";
  default?: unknown;
  help?: string;
  options: { value: string; label: string }[];
  /** Live inventory the options come from, when not fixed. */
  options_source?: "tools" | "connectors" | "models" | null;
  min?: number | null;
  max?: number | null;
}

export interface RuleType {
  key: string;
  scope: RuleScope;
  name: string;
  description: string;
  category: string;
  icon: string;
  checkpoints: string[];
  checkpoint_labels: string[];
  enforcements: RuleEnforcement[];
  default_enforcement: RuleEnforcement;
  /** Sentence template with {param} placeholders. */
  summary: string;
  params: RuleParamField[];
  enforcement_help: Partial<Record<RuleEnforcement, string>>;
}

export interface RuleUsage {
  agents: number;
  passed?: number;
  blocked?: number;
  warned?: number;
  fixed?: number;
  applied?: number;
}

export interface Rule {
  id: string;
  scope: RuleScope;
  type: string;
  name: string;
  description: string;
  params: Record<string, unknown>;
  enforcement: RuleEnforcement;
  always_on: boolean;
  /** Agent ids or workflow names the rule is limited to; empty when not targeted. */
  targets?: string[];
  /** always — everywhere; targeted — only ``targets``; ai — the orchestrator decides. */
  applies?: RuleApplies;
  enabled: boolean;
  source: "recommended" | "user";
  summary: string;
  /** A built-in category id, or a custom one. */
  category: string;
  /** The category the rule type ships in, before any override. */
  type_category?: string;
  icon: string;
  checkpoints: string[];
  updated_at?: string | null;
  created_at?: string | null;
  usage?: RuleUsage;
}

export type RuleApplies = "always" | "targeted" | "ai";

export interface RuleCategory {
  id: string;
  name: string;
  description: string;
  color: string;
  icon: string;
  builtin: boolean;
  rules: number;
  /** agent | workflow | both — which rule types it offers. */
  scope?: string;
  /** Rule type keys offered under this category in "New rule". */
  rule_types?: string[];
  /** Defaults for rules created from it; null keeps the rule type's own. */
  default_enforcement?: string | null;
  default_applies?: string | null;
  created_at?: string | null;
}

export interface RuleRef {
  rule_id: string;
  source?: "ai" | "user";
  reason?: string;
}

export interface RuleSuggestion extends RuleRef {
  name?: string;
}

export interface AgentRuleEntry extends Rule {
  applied_by: RuleAppliedBy;
  reason: string;
}

export interface RuleEvent {
  id: number;
  rule_id: string;
  rule_name: string;
  scope: RuleScope;
  subject_id: string;
  checkpoint: string;
  outcome: RuleOutcomeKind;
  message: string;
  detail?: unknown;
  conversation_id?: string | null;
  execution_id?: string | null;
  step_id?: string | null;
  created_at?: string | null;
}

/** One rule's result for one turn, as streamed in the `rule_outcomes` event. */
export interface RuleOutcome {
  rule_id: string;
  name: string;
  outcome: RuleOutcomeKind;
  message: string;
  checkpoint?: string;
}

export interface AgentRuleActivity {
  rule: AgentRuleEntry;
  counts: Record<RuleOutcomeKind, number>;
  last: RuleEvent | null;
  recent: RuleEvent[];
}

/** `rules_selected` / `workflow_rules_selected` SSE payload. */
export interface RulesSelectedEvent {
  scope: RuleScope;
  selected: RuleSuggestion[];
  always_on: { rule_id: string; name: string; summary: string }[];
  reasoning: string;
  decided: boolean;
}

/* ── Plan review (the plan shown before anything is built) ───────────── */

/** How a planned step is carried out. */
export type PlanPerformer =
  "agent" | "code" | "database" | "integration" | "human" | "condition" | "transform";

export interface PlanStep {
  id: string;
  name: string;
  purpose: string;
  type: StepType;
  performer: PlanPerformer;
  /** New, or reused (and what is reused); "none" for conditions and transforms. */
  origin: { status: "new" | "reuse" | "none"; reuses?: string };
  /** Why it is done this way (execution mode's rationale). */
  why?: string;
  next_steps: string[];
  parallel_group?: string | null;
  reads: string[];
  writes?: string | null;
  /** The requirement ids this step carries out. */
  requirements: string[];
  database?: string;
  reviewer_role?: string;
  review_of?: string;
  expression?: string;
}

export interface PlanEdge {
  from: string;
  to: string;
  label?: string;
}

export interface PlanRecord {
  name: string;
  description: string;
  origin: string;
  fields: { name: string; type?: string; description?: string }[];
  produced_by: string[];
  read_by: string[];
}

export interface PlanRequirement {
  id: string;
  type: string;
  text: string;
  quote?: string;
  source?: string;
  status?: string;
  reason?: string;
  superseded_by?: string;
  steps: string[];
}

export interface PlanScenario {
  name: string;
  description?: string;
  /** Every record of the run by its contract name; null fields are free text. */
  records?: Record<string, unknown>;
  outcome?: string;
  /** The requirement ids the run tests. */
  covers?: string[];
  /** How each record's figures were computed. */
  notes?: Record<string, string>;
}

export interface PlanCheck {
  /** C1–C12 (contract), E1–E7 (effects). */
  code: string;
  severity: "blocker" | "error" | "warning" | "info";
  node?: string | null;
  port?: string | null;
  message: string;
  fix?: string;
  owner?: string | null;
}

export interface PlanBlueprint {
  workflow_name?: string | null;
  description: string;
  entry_step?: string | null;
  steps: PlanStep[];
  edges: PlanEdge[];
  records: PlanRecord[];
  requirements: {
    items: PlanRequirement[];
    total: number;
    covered: number;
    out_of_scope?: number;
    uncovered: string[];
  };
  needs: {
    key?: string;
    category?: string;
    label?: string;
    service?: string;
    status?: string;
    used_by?: string[];
    connector_name?: string;
    connection_name?: string;
    secret_name?: string;
  }[];
  build_summary: {
    activities_to_build: number;
    agents_to_create: number;
    agents_reused: number;
    sub_agents: number;
    integrations: number;
    approvals: number;
  };
  oversight: string[];
  reasoning: string;
  round: number;
  scenarios?: PlanScenario[];
  /** The compiled plan's checks (backend app/workflow_ir/check.py), info left out. */
  checks?: PlanCheck[];
  /** Messages of the checks that stop the build (blocker or error). */
  blockers?: string[];
  typed_fields?: string[];
  diff: {
    added?: string[];
    removed?: string[];
    modified?: string[];
    records_added?: string[];
    records_removed?: string[];
    records_modified?: string[];
  };
}
