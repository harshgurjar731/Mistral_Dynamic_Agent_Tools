# Mistral 2.0 upgrade: implementation plan

Branch: `dev-3` (created from `dev-2`). Date: 2026-12-12.

This plan moves the project onto Mistral's current platform: the Workflows SDK v4, `mistralai` 3.x, the Agents SDK (managed agents, agent serving, model-agnostic providers), managed deployments, and the Secrets Manager. It also fixes everything Mistral has deprecated, and applies the performance work that the move makes possible.

Every phase leaves the product working.

## Implementation status (2026-12-13, uncommitted on `dev-3`)

- **Backend suite:** 848 passed and 2 failed in the last full run. Both failures were test fakes missing the new `available_in_chat` keyword; they are fixed and those files re-run green.
- **Tool Service suite:** 161 passed and 1 failed (a missing settings effects text); fixed.
- **Frontend (frontend):** `tsc` and `vite build` pass.
- **Live calls:** none were made to OpenAI or Anthropic, and no Docker, CLI or GitHub runs; everything external is faked in tests.

| Phase | Status | What was built | Not built, and why |
|---|---|---|---|
| 0 | Done | SDK pins (`mistralai>=2.9.3,<3`), `requirements-workflows.txt`, Python 3.12 images, `scripts/mistral2_inventory.py` | `mistralai` 3.x: the Workflows SDK v4 allows it, but no 3.x was tested; the cap stays `<3` |
| 1 | Done | Cursor agent listing, connector call modes (`CONNECTOR_CALL_MODE`), agent version pinning (`WORKFLOW_PIN_AGENT_VERSIONS`), `RETRYING_AFTER_ERROR`, execute body | — |
| 2 | Done | Native `*_async` SDK calls (52 sites), pooled HTTP clients (`http_pool`, `LoopLocalAsyncClient`), Tool Service client cache | — |
| 3 | Done | Workflows SDK v4: compiler output for v3 and v4, metadata via `PUT /v1/workflows/{id}`, `DEPLOYMENT_NAME`, ACTIVITY events, drain grace, cancel events, stream nudge, `scripts/recompile_workflows.py` (2 modules regenerated) | — |
| 4 | Done | Runtime interface, `agent_definitions`, `AGENT_RUNTIME_DEFAULT`. **Added:** design-only agents with serve / unserve (`agents_runtime/serving.py`; `AGENT_SERVE_ON_CREATE` off), unserved agents answered locally (`local_agents_http.py`), one model list with provider prefixes and vault keys per workspace (`providers.py`, Settings → Model providers), planners may pick any configured model, SDK fallback to another provider before any tool ran (4.8), typed SDK steps use `output_type` (4.9), local chats with full history and summaries that carry over on serve/unserve (`local_conversations.py`, 4.10), SDK serving "both, per agent": in the backend or as `agents serve` workers (`sdk_serving.py`, 4.11), publish asks about unserved agents | 4.8 is a fallback, not a concurrent cross-provider hedge. 4.10 local chats run SDK turns with a replayed transcript, not SDK sessions with `Interrupted` handling. Real OpenAI / Anthropic runs and a live `agents serve` worker were not tried |
| 5 | Done (5.9 skipped) | 5.1 approved tools run in-process in the backend (on by default), 5.2 async model client (`acomplete`, `acomplete_json`, asyncio hedge), 5.3 json_schema test plans, 5.4 prompts registry, 5.5 per-role routes, 5.6 agent build session (`SYNTHESIS_AGENT_LOOP`, off), 5.7 advisory live Docker run of HTTP tools (`SYNTHESIS_LIVE_SANDBOX`, off), 5.8 Tool Service MCP server (`/mcp-server`) and connector attachment for served agents (`TOOLS_VIA_MCP_CONNECTOR`, off; call-tool path kept as fallback), 5.10 HTTP connectors from OpenAPI 3.x (`HTTP_CONNECTORS_ENABLED`, off) | 5.2 is partial: the synthesis pipeline still runs threaded and calls the sync client. 5.9 secrets work skipped (user decision). 5.6 and 5.7 stay off until their metrics beat the current loop |
| 6 | Done (6.2 skipped) | Packages carry runtimes and providers (other providers' agents stay designs, `design_external`), pinned versions via `constraints.txt` (kept instead of uv, user decision), compose drain. **6.5/6.6:** "Mistral managed" deploy target (`remote_servers/mistral_managed.py`): GitHub push, CLI command templates, secrets bound by name, hardened deployment when connectors are used | 6.1 uv: kept `constraints.txt` (decision). 6.2 slim runtime skipped (decision). 6.4 Secrets Manager skipped (decision). **6.5/6.6 untested live:** no `mistral` CLI here, so its flags are templates on the server settings |
| 7 | Done (chosen parts) | Triggers and schedules: one cron schedule per workflow, applied on Mistral at publish (`client.workflows.schedules`), suggested (off) from the request; inbound webhooks (`/api/hooks/workflows/{token}`, token shown once, stored hashed); Le Chat availability (`available_in_chat_assistant`). Triggers tab on the workflow page | Webhooks are this backend's own endpoint: mistralai 2.10 has no client for `/v1/triggers` or `/v1/webhooks`. Other phase 7 items were not chosen |

---

## 1. Principles

1. **Current behaviour keeps working at every step.** Each phase ships on its own, behind a setting where behaviour changes, and passes the existing tests before the next phase starts.
2. **New runtimes are added beside the old ones, not in place of them.** The beta Agents API stays available behind an interface until every agent type has moved, because the Agents SDK and managed deployments are in public preview.
3. **The knowledge graph and ontology code stay intact.** New Mistral features (managed search index, skills) are added alongside it, never as a replacement.
4. **Versions are pinned.** Every Mistral package has an upper bound, and upgrades happen on purpose.
5. **Small slices, each with tests.** No phase is merged as one large change.

---

## 2. Present state and target state

### 2.1 Present

```
Frontend ──► Backend (FastAPI)
              ├─ Agent pipeline (layers/agent/*) ──► beta.agents.create/update   (agent lives on Mistral, id = Mistral UUID)
              ├─ Chat pipeline (execution_layer) ──► beta.conversations.start/append + own function-call loop
              ├─ Workflow planner (layers/workflow/*) ──► chat.complete (sync, in threads)
              ├─ Workflow engine (workflow_engine/*)
              │     agent step ──► agents.complete + own tool loop + hedge to chat.complete (Mistral models only)
              │     tool step  ──► HTTP ──► Tool Service ──► runs the tool module
              ├─ Compiler ──► mistral_workflows/workflow_*.py  (Workflows SDK v3 syntax; activities call backend run_step)
              ├─ Worker supervisor (mistral_worker.py) ──► one v3 worker per workspace, queue via env vars
              └─ Packager ──► bundle with full backend + bootstrap that re-creates agents by name
                              deployed over SSH / Brev / cloud; secrets in .env
Tool Service ──► chat.complete (sync) to write tools; own sandbox; own MCP proxy; Python 3.11
```

Key facts about today:

| Area | Today |
|---|---|
| SDK versions | `mistralai>=2.6.0` (2.8.0 installed), `mistralai-workflows` 3.4.0 not pinned, `temporalio` 1.24.0 |
| Deploy image | `pip install mistralai-workflows` with no version: a package built now gets **v4.2.0** and the v3 code fails |
| Agent identity | Mistral agent UUID, stored only on Mistral (no local agent table except `rag_system_agents`) |
| Model calls | 267 `asyncio.to_thread(...)` wrappers around sync SDK calls; 1 native async call |
| Providers | Mistral only; fallback = another Mistral model through `chat.complete` |
| Run status | Polled; `WorkflowStatus` lacks `RETRYING_AFTER_ERROR` |
| Deprecated calls in use | page-number `beta.agents.list` (4 places), connector `.../tools/{tool}/call`, `moderation_llm_v1` default, `task_queue`-style routing |

### 2.2 Target

```
Frontend ──► Backend (FastAPI)
              ├─ Agent pipeline ──► AgentSpec (stored locally, versioned)
              │                       └─► AgentRuntime interface
              │                             ├─ BetaApiRuntime   (today's path; kept for built-in Mistral tools)
              │                             └─ SdkRuntime       (Agents SDK; provider = mistral | openai | anthropic)
              ├─ Chat pipeline ──► AgentRuntime.session(...)  (no hand-written tool loop)
              ├─ Workflow planner ──► async client, structured outputs, prompts from the Prompts registry
              ├─ Workflow engine
              │     agent step ──► AgentRuntime.run(...)  (hedge across providers)
              │     tool step  ──► tool runs in-process (approved code), Tool Service only builds tools
              ├─ Compiler ──► Workflows SDK v4 modules: thin activities, execute_activities_in_parallel,
              │               updates for human review, metadata set through PUT /v1/workflows/{id}
              ├─ Worker supervisor ──► v4 workers with deployment_name; event categories; graceful drain
              ├─ Run monitoring ──► event stream (/v1/workflows/executions/{id}/stream), polling as fallback
              └─ Packager ──► uv project (pyproject + uv.lock + .python-version + Dockerfile), slim runtime
                              targets: SSH / Brev / cloud (self-hosted)  +  Mistral managed deployment (GitHub)
                              secrets: Secrets Manager references, not .env values
Tool Service ──► async client, structured outputs, versioned prompts, Python 3.12;
                 publishes approved tools as code (agent tools + activities) and as a remote MCP connector
```

---

## 3. Phases at a glance

| Phase | Name | Changes behaviour? | Depends on | Estimate |
|---|---|---|---|---|
| 0 | Safety pins and baseline | No | none | 1–2 days |
| 1 | Deprecation fixes on the current stack | No (same results) | 0 | 3–4 days |
| 2 | Performance on the current stack | No (faster) | 1 | 4–5 days |
| 3 | Workflows SDK v4 | Generated code and worker change | 1 | 8–10 days |
| 4 | Agent runtime interface and Agents SDK | Behind a setting | 2 | 12–15 days |
| 5 | Tool Service | Behind a setting | 3, 4 | 7–9 days |
| 6 | Packaging and deployment | New target added | 3, 4, 5 | 8–10 days |
| 7 | Optional new capabilities | Additive | 3–6 | as chosen |

Estimates are for one developer and include tests. Phases 2 and 3 can run in parallel once phase 1 is done.

---

## 4. Phase 0: safety pins and baseline

**Goal:** stop the deploy break and record how the system behaves today, so later phases can be compared against it.

| Before | After |
|---|---|
| Deploy Dockerfile and `run.sh` install any `mistralai-workflows` | Pinned `mistralai-workflows[mistralai]>=3.19,<4` |
| `mistralai>=2.6.0` / `>=2.8.0`, no upper bound | `mistralai>=2.9.3,<3` (what workflows 3.19+ needs), one pinned file per service |
| No record of current timings | Baseline report of planning, run and tool-call timings |

Tasks:
1. Pin in [backend/app/services/deploy_templates/Dockerfile](backend/app/services/deploy_templates/Dockerfile) and [run.sh](backend/app/services/deploy_templates/run.sh).
2. Create `backend/requirements-workflows.txt` with the workflows pin, and use it from the backend Dockerfile, the deploy template and the docs. Remove the comment-only note in [backend/requirements.txt](backend/requirements.txt).
3. Pin `mistralai` in [backend/requirements.txt](backend/requirements.txt) and [tool-service/requirements.txt](tool-service/requirements.txt).
4. Upgrade to workflows 3.19+ (the last v3 line) and run the worker once, with warnings shown. Save the list of `FutureWarning`s. These are the exact places phase 3 must change.
5. Baseline measurements (script under `backend/scripts/`): plan one workflow, run three stored workflows locally and on Mistral, and run the chat pipeline 10 times. Record step durations, thread-pool waits and model latencies.
6. Inventory stored workflows: count by workspace, step types used, connectors used, parallel groups and human reviews. This is the regeneration list for phase 3.

Tests: full `backend/tests` (70 files) and `tool-service/tests` (17 files) pass. A package build installs v3.

Done when a package built from `dev-3` installs the same SDK versions every time.

---

## 5. Phase 1: deprecation fixes on the current stack

**Goal:** remove every call Mistral has marked deprecated, without changing results.

| # | Before | After | Files |
|---|---|---|---|
| 1.1 | `beta.agents.list(page=…)` | One helper `list_agents()` using cursor pages (`/v1/agents/pages`, `page_token`), cached per workspace | new `app/services/agent_listing.py`; [ontology_agent.py:130](backend/app/rag/ontology_agent.py#L130), [optimizer.py:416](backend/app/rag/optimizer.py#L416), [conversational_workflow_service.py:96](backend/app/services/conversational_workflow_service.py#L96), [documents.py:180](backend/app/workflow_inputs/documents.py#L180); direct HTTP in [mistral_keys.py:82](backend/app/auth/mistral_keys.py#L82), [agent_service.py:408](backend/app/services/agent_service.py#L408), [delete_rules.py:54](backend/app/services/delete_rules.py#L54) |
| 1.2 | Connector tool run through `POST /v1/connectors/{id}/tools/{tool}/call` | Connector steps run through an agent with the connector attached (local engine), or through `ConnectorClient` in the workflow (Mistral engine). The direct call is kept only as a last fallback, behind `CONNECTOR_DIRECT_CALL_ENABLED`, default off | [connector_service.py:298](backend/app/services/connector_service.py#L298), `run_connector_step` in [step_runners.py:2028](backend/app/services/workflow_engine/step_runners.py#L2028) |
| 1.3 | Connector credentials might be sent with a request | Credentials only through the Connectors credentials API; add a check that no agent tool payload carries `authorization` | [connector_service.py](backend/app/services/connector_service.py), [agent_service.py](backend/app/services/agent_service.py) |
| 1.4 | `moderation_llm_v1` offered as an equal choice | `moderation_llm_v2` is the default for new agents; v1 still readable and editable for existing agents, marked "legacy" in the UI | [agent_service.py](backend/app/services/agent_service.py), [core/specs.py](backend/app/core/specs.py), [rules/engine.py](backend/app/rules/engine.py), [verify_layers.py](backend/app/layers/workflow/verify_layers.py), [routes/agents.py](backend/app/routes/agents.py), `frontend/src/features/agents/GuardrailEditor.tsx` |
| 1.5 | `WorkflowStatus` has no `RETRYING_AFTER_ERROR` | Added in backend and frontend; shown as "Retrying" | [models.py:23](backend/app/services/workflow_engine/models.py#L23), `frontend/src/api/executions.ts`, `ExecutionStatusBadge.tsx` |
| 1.6 | Execute body sends `worker_deployment`, `worker_identifier`, `deployment_name` | Sends `deployment_name` only | [routes/workflows.py:917](backend/app/routes/workflows.py#L917) |
| 1.7 | Tool Service on Python 3.11 | Python 3.12 image | [tool-service/Dockerfile](tool-service/Dockerfile) |
| 1.8 | Every run uses the latest agent version | Workflow revisions store `agent_version` per agent step; the runtime passes it when starting a conversation; "update agent" writes a `version_message` | [workflow_revision_service.py](backend/app/services/workflow_revision_service.py), [step_runners.py](backend/app/services/workflow_engine/step_runners.py), [agent_service.py](backend/app/services/agent_service.py) |

Tests:
- Unit tests for cursor listing (two pages, empty, error).
- A guard test that fails if `beta.agents.list(` or `/tools/` + `/call` appears outside the allowed fallback.
- Status mapping tests.
- A revision test that pins `agent_version`.

Done when no deprecated endpoint is called in a normal run (checked from request logs) and all tests pass.

---

## 6. Phase 2: performance on the current stack

**Goal:** make the same work faster before the runtime changes, so phases 3 and 4 start from a fast base.

| # | Before | After | Expected gain |
|---|---|---|---|
| 2.1 | 267 `asyncio.to_thread(client.x.y, …)` calls; each holds a thread of a small pool | Native async SDK methods (`complete_async`, `start_async`, `append_async`, `append_stream_async`, `get_async`, …) through a small helper module `app/services/mistral_async.py` that keeps the current timeout, retry and trace behaviour | Parallel steps and concurrent users stop waiting on each other in the thread pool |
| 2.2 | `httpx.post(...)` inside threads, a new connection per call (workflows, connectors, executions) | One `httpx.AsyncClient` per workspace key, created in `dependencies.py`, closed on shutdown | Fewer TLS handshakes per run |
| 2.3 | Agent name → id resolved by listing agents, in-memory cache only | Workspace-scoped cache with invalidation on create, update and delete (uses 1.1) | Removes list calls from the run path |
| 2.4 | Run status and steps polled (`executions.py`, fast-poll window then back-off) | Subscribe to `GET /v1/workflows/executions/{id}/stream` (and `/v1/workflows/events/stream`); polling stays as fallback when the stream drops | Faster UI updates, fewer API calls |
| 2.5 | Verify scenarios and plan tests start a run then poll | `execute` with `wait_for_result=true` and `timeout_seconds` for short runs | One call instead of many |
| 2.6 | Model speed table keyed by model | Keyed by `provider:model` (ready for phase 4) | none now; prepares phase 4 |
| 2.7 | Large step outputs sent inline | Install `mistralai[workflow-payload-compression]`; configure external payload storage when available | Smaller payloads, no 2 MB limit errors |

Order: 2.2 → 2.1 (file by file: `agent_call.py`, `step_runners.py`, `execution_layer.py`, planner layers, RAG, routes) → 2.3 → 2.4 → 2.5 → 2.6 → 2.7.

Tests:
- Existing tests keep passing.
- New test: 10 parallel agent steps finish in roughly the time of the slowest one, not 10× (mocked client with delays).
- Rerun the phase 0 baseline and compare.

Done when the baseline shows lower run times and no regressions.

---

## 7. Phase 3: Workflows SDK v4

**Goal:** generated workflows, the worker and run monitoring on v4, with every stored workflow regenerated.

### 7.1 How generated code changes

Before (v3, today):
```python
from mistralai.workflows.plugins.mistralai.connectors import ToolCallClient, connector, uses_connectors

@workflows.activity(start_to_close_timeout=timedelta(seconds=300), retry_policy_max_attempts=3)
async def step_x(variables, _client: ToolCallClient = Depends(slot)): ...

@workflows.workflow.define(
    name="loan_approval",
    workflow_display_name="Loan Approval",
    workflow_description="...",
    execution_timeout=timedelta(hours=24),
    on_behalf_of=True,
)
class LoanApproval:
    # parallel groups: asyncio.gather(...) inside the workflow
    # human review: signal + polled query
```

After (v4):
```python
from mistralai.workflows.plugins.mistralai.connectors import ConnectorClient, connector, uses_connectors
from mistralai.workflows.client import get_mistral_client
from mistralai.workflows.core.auth import RunAs

@workflows.activity(start_to_close_timeout=timedelta(seconds=300), retry_policy_max_attempts=3)
async def step_x(variables, _client: ConnectorClient = Depends(slot)): ...

@workflows.workflow.define(name="loan_approval", execution_timeout=timedelta(hours=24), on_behalf_of=True)
class LoanApproval:
    # parallel groups: workflows.execute_activities_in_parallel(...)
    # human review: an update handler that returns the decision
```
Display name and description are set after registration with `PUT /v1/workflows/{id}`.

### 7.2 Tasks

| # | Task | Files |
|---|---|---|
| 3.1 | Fix every `FutureWarning` from phase 0 while still on 3.19+ | compiler, worker |
| 3.2 | Bump pins: `mistralai-workflows[mistralai]>=4,<5`, `mistralai>=3,<4`, `temporalio>=1.35,<1.38` (check what `mistralai-agents` needs before choosing: it asks for `temporalio>=1.37`) | requirement files, deploy template |
| 3.3 | Compiler: drop `workflow_display_name`/`workflow_description`; keyword-only arguments; `ToolCallClient`→`ConnectorClient`; `ConnectorRunAs`→`RunAs`; `use_executor_credentials`→`run_as`; `execute_activities_in_parallel` for parallel groups; update handler for human review | [mistral_workflows_compiler.py](backend/app/services/mistral_workflows_compiler.py) |
| 3.4 | Metadata after registration: `PUT /v1/workflows/{id}` with `display_name`, `description`, tags (workspace, source, industry) | [finalize_layers.py](backend/app/layers/workflow/finalize_layers.py) |
| 3.5 | Worker: remove the `MISTRAL_WORKER__TEMPORAL__TASK_QUEUE` workaround; set `DEPLOYMENT_NAME` / `config.worker.deployment_name`; `EMITTED_EVENT_CATEGORIES=WORKFLOW,CUSTOM_TASK,ACTIVITY`; call `setup_default_logging()`; handle the 25 s graceful drain in the supervisor's restart logic | [_worker_inner.py](backend/app/services/_worker_inner.py), [mistral_worker.py](backend/app/services/mistral_worker.py), [auth/workers.py](backend/app/auth/workers.py) |
| 3.6 | Re-test the "restart the process on every file change" rule; v4 may allow lighter reloads | [mistral_worker.py](backend/app/services/mistral_worker.py) |
| 3.7 | Telemetry: `OTEL_ENDPOINT` → `OTEL_TRACES_ENDPOINT`, `OTEL_METRICS_ENDPOINT`, `OTEL_LOGS_ENDPOINT` | [observability/tracing.py](backend/app/observability/tracing.py), settings registry |
| 3.8 | Status and event mapping: `WORKFLOW_EXECUTION_CANCELED`; `ApplicationError(non_retryable=True)` no longer retried; errors calling child workflows outside workflow code | [executions.py](backend/app/services/workflow_engine/executions.py), step runners |
| 3.9 | Human review through Workflows API updates (`POST /v1/workflows/executions/{id}/updates`) instead of signal + query | [reviews.py](backend/app/services/workflow_engine/reviews.py), review routes |
| 3.10 | Remote server checks read `deployment_name`, not `task_queue=` from the log; use `GET /v1/workflows/deployments` and workers for health | [deployers.py:556](backend/app/remote_servers/deployers.py#L556), [checks.py](backend/app/remote_servers/checks.py) |
| 3.11 | Migration command: regenerate every stored workflow's module with the v4 compiler, run its smoke and verify scenarios, and keep the v3 file in `_archived_workflows/` | new `backend/scripts/migrate_workflows_v4.py`; [mistral_workflows/](mistral_workflows/) |
| 3.12 | Code checks on generated code (codegen preflight and smoke) updated to the v4 API | [layers/codegen/preflight.py](backend/app/layers/codegen/preflight.py), [smoke.py](backend/app/layers/codegen/smoke.py) |

Rollout: one workspace first. The setting `WORKFLOWS_SDK_MAJOR` = 3 | 4 picks the compiler template until the migration command has run everywhere, then the v3 template is removed.

Tests:
- Compiler snapshot tests for each step type: agent, tool, connector, condition, transform, human review, and a parallel group.
- A worker start test that checks it refuses to start without `DEPLOYMENT_NAME`.
- An end-to-end run of the three baseline workflows on Mistral.
- Human review approve, correct and reject through updates.

Done when every stored workflow is regenerated, runs, and the timeline shows activity events.

---

## 8. Phase 4: agent runtime interface and the Agents SDK

**Goal:** agents defined from a stored spec and run through one interface, with a choice of runtime and provider. Today's path keeps working for agents that need Mistral's built-in tools.

### 8.1 How an agent changes

Before:
```
AgentSpec (in memory during the pipeline)
  └─► beta.agents.create(model, instructions, tools, guardrails, completion_args)  ──► Mistral agent UUID
run: agents.complete(agent_id, messages) + own tool loop + own retries + hedge (Mistral models)
rules change: beta.agents.update(...)
```

After:
```
AgentSpec (stored locally, versioned: table agent_definitions)
  ├─ runtime = "beta_api" ─► BetaApiRuntime  (same as today; needed for web_search, document_library, code_interpreter)
  └─ runtime = "sdk"      ─► SdkRuntime:
        agents.Agent(name=..., model=..., provider="mistral"|"openai"|"anthropic",
                     instructions=..., keyed_instructions={"rules:<id>": ...},
                     tools=[<approved tool functions>], connectors=[...], mcps={...},
                     subagents=[...], skills=[...], guardrails=[...], hooks=[...],
                     output_type=<step schema model>, permission_mode="auto"|"ask",
                     secrets={...}, redaction=...)
run: AgentRuntime.run(spec, input) / AgentRuntime.session(spec, session_id)
rules change: session.upsert_instructions("rules:<id>", text)  (no agent update call)
```

### 8.2 Tasks

| # | Task | Files |
|---|---|---|
| 4.1 | `AgentRuntime` protocol: `ensure(spec)`, `run(spec, input, *, version, output_type)`, `stream(...)`, `session(...)`, `cancel(...)`. Results are normalised to today's `StepResult` and SSE event shapes | new `app/agents_runtime/` (`base.py`, `beta_api.py`, `sdk.py`, `registry.py`) |
| 4.2 | `BetaApiRuntime`: move today's code behind the interface (conversations, `agents.complete`, tool loop, hedge) with no behaviour change | [execution_layer.py](backend/app/layers/execution_layer.py), [agent_call.py](backend/app/services/workflow_engine/agent_call.py), [step_runners.py](backend/app/services/workflow_engine/step_runners.py) |
| 4.3 | Local `agent_definitions` table: spec JSON, version, runtime, provider, model, workspace, Mistral id (for `beta_api`), created/updated. Added with the existing in-code `ALTER TABLE` style | new model; [agent_service.py](backend/app/services/agent_service.py) |
| 4.4 | Backfill: import every existing Mistral agent of each workspace into `agent_definitions` as `runtime="beta_api"`, so nothing changes for existing agents | new script |
| 4.5 | Provider in specs and settings: `provider` next to `model` in `AgentSpec`, the LLM routes, the settings registry and the agent editor; `map_model_name` becomes provider-aware | [core/specs.py](backend/app/core/specs.py), [llm_routes.py](backend/app/llm_routes.py), [config.py:343](backend/app/config.py#L343), [app_settings/registry.py](backend/app/app_settings/registry.py), frontend agent forms |
| 4.6 | Capability matrix: what each runtime and provider can do (built-in Mistral tools, connectors acting as the user, Mistral moderation, `temperature` on Anthropic). Assembly and the verify layers use it to choose `runtime` and to block invalid choices with a clear message | new `app/agents_runtime/capabilities.py`; [assembly_layer.py](backend/app/layers/agent/assembly_layer.py), [verification_layers.py](backend/app/layers/agent/verification_layers.py), [provisioning_layer.py](backend/app/layers/workflow/provisioning_layer.py) |
| 4.7 | `SdkRuntime`: build `agents.Agent(...)` from a spec. Mapping: instructions → `instructions`; rules → `keyed_instructions`; tools → Python tools from phase 5 (until then, a thin tool that calls the Tool Service); guardrails → `guardrails` hooks; step schema → `output_type`; handoffs → `subagents`; approvals → `permission_policy`; connectors → `connectors` / `mcps` | `app/agents_runtime/sdk.py` |
| 4.8 | Hedge across providers: first answer wins between the agent's model and a fallback `provider:model`; remove the project's own retries where the SDK already retries (5×), so calls are not retried twice | [agent_call.py](backend/app/services/workflow_engine/agent_call.py), [core/model_speed.py](backend/app/core/model_speed.py) |
| 4.9 | Structured output: when `output_type` is set, skip the prompt-based schema text and the conform/repair pass (keep them for `beta_api`) | [structured_output.py](backend/app/services/workflow_engine/structured_output.py), [conform.py](backend/app/services/workflow_engine/conform.py) |
| 4.10 | Chat pipeline sessions: the chat pipeline calls `AgentRuntime.session(...)`. For SDK agents the hand-written function-call loop is not used. Handle `agents.Interrupted` at session limits (24 h idle and 24 h total by default) by starting a new session with a summary | [execution_layer.py](backend/app/layers/execution_layer.py), [orchestrator_service.py](backend/app/services/orchestrator_service.py), [conversation_service.py](backend/app/services/conversation_service.py) |
| 4.11 | Agent serving for SDK agents: the worker supervisor also runs `mistral agents serve` per workspace (same pattern as workflow workers), or each agent runs in-process for the local engine | [mistral_worker.py](backend/app/services/mistral_worker.py), [auth/workers.py](backend/app/auth/workers.py) |
| 4.12 | Rollout setting `AGENT_RUNTIME_DEFAULT` = `beta_api` (default) or `sdk`, plus a per-agent override. Move agent types one at a time, starting with agents that use no Mistral built-in tools | settings registry |

Workflow engine impact: `run_agent_step` calls `AgentRuntime.run(...)` and needs no other change. The compiled v4 module calls the same runtime from its thin activities (phase 3 sets this up).

Tests:
- Contract tests that run the same inputs through both runtimes (mocked SDK) and expect the same `StepResult` shape.
- Capability-matrix tests.
- Rule injection through `keyed_instructions`.
- Hedge across providers.
- Session limit handling.
- Backfill script run against a recorded workspace listing.

Done when agent steps and chat run on either runtime, chosen per agent, and existing agents behave exactly as before on `beta_api`.

---

## 9. Phase 5: Tool Service

**Goal:** tools are built better and faster, and run without an HTTP hop in production.

| # | Before | After | Files |
|---|---|---|---|
| 5.1 | Every agent tool call and tool step goes over HTTP to the Tool Service (`_execute_tool_via_service`) | Approved tool versions are loaded as Python functions where they run: in the backend for the local engine, as `@agents.tool` for SDK agents, and as real `@workflows.activity` functions in compiled modules. The Tool Service HTTP path stays as fallback and for tools not yet approved | [step_runners.py:807](backend/app/services/workflow_engine/step_runners.py#L807), [bundled_tools.py](backend/app/services/bundled_tools.py), compiler, `app/agents_runtime/sdk.py` |
| 5.2 | Sync model client used from threads | Async client; synthesis jobs await model calls, so more builds run at once on the same pool | [tool-service/app/llm/client.py](tool-service/app/llm/client.py), [synthesis/jobs.py](tool-service/app/synthesis/jobs.py) |
| 5.3 | Spec, test plan and arbiter outputs parsed from text | `response_format` with a JSON schema for each stage | [synthesis/spec.py](tool-service/app/synthesis/spec.py), [testplan.py](tool-service/app/synthesis/testplan.py), [layers/build.py](tool-service/app/synthesis/layers/build.py) |
| 5.4 | Prompts as Python strings (640 lines) | Prompts registry entries with `production` / `staging` aliases, fetched by alias with the local copy as fallback | [tool-service/app/prompts.py](tool-service/app/prompts.py), [synthesis/prompts/](tool-service/app/synthesis/prompts/) |
| 5.5 | One model per service | Model and provider chosen per stage (spec, generate, repair, arbiter) from settings; measure before choosing defaults | [runtime_config.py](tool-service/app/runtime_config.py), [runtime_settings.py](tool-service/app/runtime_settings.py) |
| 5.6 | Repair loop: re-prompt, verify, repeat | Option behind `SYNTHESIS_AGENT_LOOP`: an agent session with a "tool-writing" skill (policy rules) and two tools (`verify`, `run_cases`), so the model runs the tests itself. The verifier ladder stays as the gate. Kept only if it beats the current loop on the build success rate and time | new `synthesis/agent_loop.py` |
| 5.7 | Own sandbox only, HTTP stubbed | Own sandbox stays the gate; optional extra run in a `LocalDockerSandbox` or `MistralSandbox` with real dependencies for HTTP tools | [synthesis/sandbox.py](tool-service/app/synthesis/sandbox.py) |
| 5.8 | Own MCP JSON-RPC proxy; connector call-tool | Tool Service published as a remote MCP connector (already partly done); agents attach it with `mcps=` / `connectors=`; the call-tool path removed | [mcp_manager.py](tool-service/app/services/mcp_manager.py), [mcp_publisher.py](tool-service/app/services/mcp_publisher.py) |
| 5.9 | Tool secrets in `.env` | Secrets Manager references (`secret:workspace:<name>`), read through `MistralSecret` in agents and bound at deploy | tool registry, packager |
| 5.10 | Integrations always written as code | If an API has an OpenAPI 3.x spec, the tool-gap layer can propose an HTTP connector instead (private preview: behind a setting) | [tool_gap_layer.py](backend/app/layers/workflow/tool_gap_layer.py), [build_prereqs/](backend/app/build_prereqs/) |

Tests:
- In-process tool execution matches Tool Service HTTP results on the existing tool tests.
- Synthesis with mocked structured outputs.
- Prompt registry fallback when the API is unreachable.
- Agent-loop comparison report (success rate, time, cost) before turning 5.6 on.

Done when production runs make no HTTP call to the Tool Service for approved tools.

---

## 10. Phase 6: packaging and deployment

**Goal:** packages are reproducible, smaller, use secrets properly, and can also be deployed as Mistral managed deployments.

### 10.1 How the package changes

Before:
```
package/
  backend/  (whole backend) + app/bundled_tools/ + seed/*.json + requirements-tools.txt
  bootstrap_deploy.py   connectors, AGENTS (re-created by name), rules, knowledge
  Dockerfile            python:3.12-slim; pip install -r ...; pip install mistralai-workflows (unpinned)
  mistral_workflows/    compiled v3 module
  docker-compose.deploy.yml, run.sh, .env (holds MISTRAL_API_KEY and all secrets)
deploy: SSH / Brev / cloud
```

After:
```
package/
  pyproject.toml, uv.lock, .python-version (3.12)     pinned, reproducible
  runtime/            slim runtime: step runners, agent runtime, bundled tools (not the whole backend)
  agents/             SDK agent definitions generated from agent_definitions (runtime = sdk)
  workflows/          compiled v4 module
  seed/*.json         rules, knowledge, database connections (unchanged)
  bootstrap_deploy.py connectors, rules, knowledge (beta_api agents only are still created)
  Dockerfile          uv sync --frozen; CMD starts the worker (and agents run-worker if any SDK agents)
  docker-compose.deploy.yml (self-hosted), .env.template with secret references
deploy targets: SSH / Brev / cloud (self-hosted)  +  Mistral managed (GitHub repo + mistral apps deploy / mistral agents deploy)
secrets: Secrets Manager, bound by reference on every deploy
```

### 10.2 Tasks

| # | Task | Files |
|---|---|---|
| 6.1 | Generate a uv project (`pyproject.toml`, `uv.lock`, `.python-version`) instead of pip requirement files | [workflow_packager.py](backend/app/services/workflow_packager.py), [deploy_templates/](backend/app/services/deploy_templates/) |
| 6.2 | Slim runtime package: move the code the workers need (step runners, agent runtime, bundled tools, structured output) into one importable `runtime` package; the package ships that instead of the whole backend | backend layout, compiler imports, packager |
| 6.3 | SDK agents in the package: emit `agents/<name>.py` from `agent_definitions`; `bootstrap_deploy.py` creates only `beta_api` agents; drop the agent id remapping for SDK agents | [workflow_packager.py:383-478](backend/app/services/workflow_packager.py#L383-L478), [bootstrap_deploy.py](backend/app/services/deploy_templates/bootstrap_deploy.py) |
| 6.4 | Secrets: the deployment setup form writes Secrets Manager entries (or asks the operator to) and the package holds references; database URLs and connector credentials included. Warn that managed-deploy bindings travel as Docker build arguments | packager, [build_prereqs/](backend/app/build_prereqs/), [remote_servers/secrets.py](backend/app/remote_servers/secrets.py), frontend deployment setup |
| 6.5 | New target "Mistral managed": push the package to a GitHub repo (needs the GitHub connector in Studio), run `mistral apps deploy` (workflows) and `mistral agents deploy` (SDK agents) with `--secret-binding` per secret; read status and logs through the deployments API | [deployers.py](backend/app/remote_servers/deployers.py), [providers.py](backend/app/remote_servers/providers.py), [routes/workflow_deployment.py](backend/app/routes/workflow_deployment.py), frontend deploy screen |
| 6.6 | Hardened deployments when a workflow uses connectors as the user (`on_behalf_of=True`) | deployers |
| 6.7 | Self-hosted targets: worker command with `DEPLOYMENT_NAME`, `stop_grace_period: 30s` in compose, health from the deployments API | deploy templates, [checks.py](backend/app/remote_servers/checks.py) |
| 6.8 | Exported bundles and replication docs updated to the new package layout | [replication/](replication/), packaging docs, [DEPLOYMENT.md](DEPLOYMENT.md) |

Tests:
- Build a package for each baseline workflow, `uv sync --frozen` in a clean container, start the worker and run the workflow.
- Managed deploy in a test workspace.
- The secret binding check fails the deploy when a secret is missing.

Done when one workflow is deployed both self-hosted and managed from the same package and gives the same results.

---

## 11. Phase 7: optional new capabilities

Add each only if wanted; all are additive.

| Capability | What it adds | Where |
|---|---|---|
| Triggers and webhooks (`/v1/triggers`, `/v1/webhooks`) | Start a workflow from an outside event (Jira, Notion, a webhook) | planner output, workflow settings UI |
| Schedules API | "Run every Monday" from the plan | planner, finalize layer |
| `available_in_chat_assistant` | Workflow usable from Vibe Work | finalize layer, workflow settings |
| Prompts registry for planning prompts | Version and roll back planner prompts without a deploy | [prompts.py](backend/app/prompts.py), [prompts_decisions.py](backend/app/prompts_decisions.py) |
| Skills | Industry and process knowledge as loadable skills for SDK agents | industry knowledge layer |
| Managed search index | A Mistral-hosted index next to the knowledge graph (never replacing it) | RAG layer |
| Agent tracing in Studio | Per-turn traces with no setup for SDK agents | observability |

---

## 12. Cross-cutting work

### 12.1 Settings added (settings registry)

| Setting | Values | Phase |
|---|---|---|
| `CONNECTOR_DIRECT_CALL_ENABLED` | false | 1 |
| `WORKFLOWS_SDK_MAJOR` | 3 / 4 | 3 |
| `EMITTED_EVENT_CATEGORIES` | `WORKFLOW,CUSTOM_TASK,ACTIVITY` | 3 |
| `OTEL_TRACES_ENDPOINT`, `OTEL_METRICS_ENDPOINT`, `OTEL_LOGS_ENDPOINT` | URLs | 3 |
| `AGENT_RUNTIME_DEFAULT` | `beta_api` / `sdk` | 4 |
| `AGENT_FALLBACK_PROVIDER`, `AGENT_FALLBACK_MODEL` | provider, model | 4 |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` (per workspace, stored like the Mistral key) | secret | 4 |
| `SYNTHESIS_AGENT_LOOP` | false | 5 |
| `DEPLOY_TARGET_MANAGED_ENABLED` | false | 6 |

### 12.2 Data changes

| Change | Phase |
|---|---|
| `agent_version` in agent step config (JSON, no schema change) | 1 |
| `agent_definitions` table (spec, version, runtime, provider, model, workspace, mistral_id) | 4 |
| `provider` next to `model` in specs and LLM routes | 4 |
| Workflow module version marker (v3 / v4) on stored workflows | 3 |

### 12.3 Frontend

| Change | Phase |
|---|---|
| "Retrying" status; cancelled status from the new event | 1, 3 |
| Moderation v1 marked legacy | 1 |
| Run timeline fed by the event stream | 2 |
| Human review through updates | 3 |
| Provider picker and runtime badge on agents; capability warnings | 4 |
| Deployment target "Mistral managed", secret references in the setup form | 6 |

### 12.4 Observability

- Every model call keeps its trace span; SDK agents add Studio tracing (content can be turned off with `AGENTS_SDK_STUDIO_TRACING_INCLUDE_CONTENT=0`).
- Trace attributes include `provider`, `runtime`, `agent_version` and `deployment_name`.

### 12.5 Tests and checks per phase

- Unit tests for each new module; contract tests between the two agent runtimes.
- The phase 0 baseline is rerun at the end of phases 2, 3, 4 and 5.
- A guard test lists forbidden calls (deprecated endpoints, unpinned installs) and fails if they reappear.

---

## 13. Before and after by area

| Area | Before | After |
|---|---|---|
| **SDK versions** | Unpinned; deploy installs whatever is latest | Pinned majors; v4 workflows, `mistralai` 3.x; upgrades on purpose |
| **Agent creation** | Created on Mistral by the API; identity = Mistral UUID; rules applied by updating the agent | Spec stored locally and versioned; runtime chosen per agent; SDK agents defined in code; rules injected per session |
| **Model choice** | Mistral models only | Mistral, OpenAI or Anthropic per agent, with a capability check |
| **Agent run** | `agents.complete` + own tool loop + own retries; hedge to another Mistral model | `AgentRuntime.run`; SDK handles the tool loop, retries, structured output, approvals; hedge across providers |
| **Chat** | Conversations API + hand-written function-call loop | Agent sessions; history kept by Mistral; session limits handled |
| **Workflow creation** | v3 module with display name in code; `asyncio.gather` for parallel steps; signal + query for review | v4 module; metadata set through the API; parallel activities; update handlers for review |
| **Planning** | Sync model calls in threads; prompt text in code; free-text outputs | Async calls; structured outputs; versioned prompts |
| **Running** | Status polled; 267 thread hops; new HTTP connection per call | Event stream; native async; shared clients; short runs return in one call |
| **Orchestration** | One pipeline bound to the beta API | Same pipeline layers, runtime behind one interface |
| **Tool Service** | Writes tools with sync calls; every tool call is an HTTP hop; own MCP proxy | Async and structured; approved tools run in-process; MCP connector; secrets from the Secrets Manager |
| **Worker** | v3, queue set through an environment-variable workaround | v4 with `deployment_name`, event categories, graceful drain; agent workers for SDK agents |
| **Packaging** | Whole backend; pip; agents re-created at start; secrets in `.env` | uv project; slim runtime; SDK agents shipped as code; secret references |
| **Deployment** | SSH, Brev, cloud | Same, plus Mistral managed deployments from GitHub, hardened when needed |

---

## 14. Risks and open questions

| Risk or question | Handling |
|---|---|
| Agents SDK and managed deployments are public preview (the SDK package is labelled alpha); APIs may change | Behind the `AgentRuntime` interface and settings; `beta_api` remains the default until stable |
| No documented REST API for SDK sessions (Python only) | The backend is Python, so this is fine; any non-Python caller goes through the backend |
| Built-in Mistral tools only on server-side agents | Agents that need them stay on `beta_api`; capability matrix enforces it |
| Session limits (24 h idle, 24 h total by default; one week maximum when deployed) | Detect `agents.Interrupted`; start a new session with a summary |
| v4 needs the Workflows API v2 event route | Confirmed on Mistral's hosted platform; self-hosted Mistral platforms stay on v3 |
| `mistralai-agents` pins `mistralai-vibe-harness==0.1.35` and `temporalio>=1.37` | Check the combined dependency set in phase 3.2 before choosing pins |
| Managed-deploy secret bindings are passed as Docker build arguments and stay in image history | Document it; prefer self-hosted for workflows with sensitive secrets until Mistral changes this |
| Workflows SDK v3 support ends 2027-05-31 | Phase 3 finishes well before that |
| Not yet confirmed from Mistral docs: names of conversation streaming events, managed-deployment archive upload fields, how workflows bind secrets | Confirm at the start of the phase that needs each one |
