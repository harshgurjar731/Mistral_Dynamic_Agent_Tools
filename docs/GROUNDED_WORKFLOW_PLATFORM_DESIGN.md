# Grounded workflow platform: detailed design

> **Status.** Design, not built. Written 2026-12-21 against branch `dev-4`.
>
> **Scope.** How every step of a generated workflow reaches outside systems (databases,
> HTTP APIs, MCP connectors, files, mail, queues, the web), how the code and configuration
> for each step are generated, and how a workflow is proven to work before anyone relies
> on it. It replaces the parts of the current design that make generated code use mock
> data, and it extends, rather than replaces, the parts that already work.
>
> **Audience.** Engineers (and coding agents) implementing the change. Every section says
> which module it changes or adds, the data it stores, the interfaces it exposes, the
> rules it enforces, and the tests that prove it. Where a decision was made between
> options, the options and the reason are recorded (§24).

---

## Contents

0. [How to read this document](#0-how-to-read-this-document)
1. [Why: the failures this design removes](#1-why-the-failures-this-design-removes)
2. [Invariants](#2-invariants)
3. [Target architecture](#3-target-architecture)
4. [Component A: Connection Gateway](#4-component-a-connection-gateway)
5. [Component B: Isolated Step Runner and the Ports SDK](#5-component-b-isolated-step-runner-and-the-ports-sdk)
6. [Component C: System Catalog](#6-component-c-system-catalog)
7. [Component D: Test data, recording and replay](#7-component-d-test-data-recording-and-replay)
8. [Component E: Typed workflow graph and compiler](#8-component-e-typed-workflow-graph-and-compiler)
9. [Component F: Step kinds and how each is made](#9-component-f-step-kinds-and-how-each-is-made)
10. [Component G: Code generation pipeline](#10-component-g-code-generation-pipeline)
11. [Component H: Whole-workflow verification](#11-component-h-whole-workflow-verification)
12. [Component I: Run time](#12-component-i-run-time)
13. [Drift detection and lifecycle](#13-drift-detection-and-lifecycle)
14. [Security model](#14-security-model)
15. [Data model](#15-data-model)
16. [APIs](#16-apis)
17. [Settings](#17-settings)
18. [Frontend](#18-frontend)
19. [Migration plan](#19-migration-plan)
20. [Testing the platform](#20-testing-the-platform)
21. [Worked example: Receive and verify product by customer](#21-worked-example-receive-and-verify-product-by-customer)
22. [Situations and how each is handled](#22-situations-and-how-each-is-handled)
23. [Risks and open questions](#23-risks-and-open-questions)
24. [Decision record](#24-decision-record)
25. [Appendices](#25-appendices)

---

## 0. How to read this document

### 0.1 Vocabulary

| Term | Meaning in this document |
|---|---|
| **System** | Anything outside the platform a workflow reads from or acts on: a database, an HTTP API, an MCP server or Mistral connector, an SFTP server, a mailbox, a queue, the public web. |
| **Connection** | A configured way to reach one system: its adapter type, address, credential reference, access level and policy. One system may have several connections (read-only and read-write). |
| **Adapter** | Platform code that speaks one protocol (SQL, HTTP, MCP, SFTP …). Written by platform engineers, never generated. |
| **Operation** | One typed action on a connection: `o2c.select_shipment_context`, `erp_api.getShipment`, `mail.send`. Has an input schema, an output schema and an effect class. |
| **Effect class** | What an operation does to the world: `read`, `write`, `external` (a side effect the platform cannot undo, such as sending an email), `none`. |
| **Gateway** | The component that owns every connection and is the only thing that performs I/O against systems (§4). |
| **Port** | The client object generated code receives to call the gateway (`ports.db`, `ports.api` …). Code has no other way to reach anything (§5.4). |
| **System Catalog** | What the platform knows about each connected system: entities, fields, types, allowed values, operations, sample data, fingerprints (§6). Not the existing `app/catalog` (the business-concept tree); the new package is `app/systems`. |
| **Copy** | An isolated, disposable copy of a system's data used for tests: a cloned database, a replay of recorded API traffic (§7). |
| **Recording** | A saved request and response through the gateway, used to replay a system in tests. |
| **Workflow IR** | The typed graph the planner produces and the compiler checks (§8). Lowered into the existing `WorkflowDefinition`. |
| **Step kind** | `data`, `api`, `action`, `transform`, `decision`, `code`, `agent`, `human_review`, `condition` (§9). |
| **Scenario** | A complete test run of a workflow: run input, preconditions on the data, and expected outcomes (§11). |
| **Promotion** | Moving a workflow version from `verified` to `live` (§11.6). |

### 0.2 Conventions

- Paths are relative to the repository root. New modules are marked **(new)**.
- "Must" is a rule the implementation enforces in code and covers with a test. "Should"
  is a default that can be changed by a setting.
- Every new table carries `workspace_id` (string, indexed, not null), like the existing
  tables, and is created by `prepare_database` in `backend/app/db_setup.py`, which creates
  missing tables and adds missing columns on start. There is no migration tool; schema
  changes must be additive (§15.1).
- Every new setting is a `SettingDef` in `backend/app/app_settings/registry.py` with a
  default in `backend/app/config.py` (§17).
- JSON envelopes keep the platform's existing shape:
  `{"status": "success", "data": …, "source": …}` or
  `{"status": "error", "error_type": …, "message": …, "detail": …}`.

---

## 1. Why: the failures this design removes

### 1.1 What happened (the Receive-and-verify workflow, 2026-12-21)

A workflow was generated for **Receive and verify product by customer** on the O2C demo
database (`test_assets/o2c_postgres`). Each of the following broke a run, a test or the
build:

| # | Failure | Where it came from |
|---|---|---|
| F1 | The activity `dbq_fetch_erp_shipment_context` was generated as Python that queried a hard-coded `_MOCK_DB` (`SHP-1001`, `ORD-5001`), not the database. | The code generator cannot open a database connection (import policy forbids `sqlalchemy`, `socket`; no driver installed; network blocked), and its tests require it to reproduce example outputs exactly, so embedding the examples is the only way to pass. |
| F2 | The prerequisites asked for `ERP_DB_CONNECTION_STRING`, a credential nothing could use. | The planner treated "ERP order management" as a service reached by code with a credential, because nothing linked that business system to the registered connection `O2C_DB`. |
| F3 | A `dbq_` step failed with "Missing parameter(s): shipment_confirmations (from parsed_confirmations.confirmations)". | The engine stores a step's dict output as JSON text (`engine.py`: `json.dumps(result.output)`), and the query's path lookup could not read through text. (Patched on 2026-12-21 in `queries._dig`.) |
| F4 | A list of confirmation objects could not be bound to the query. | `psycopg2` cannot bind a list of dicts. (Patched: `queries._bindable` sends JSON text.) |
| F5 | `line_no: 1 is not of type 'string'` at run start. | The run input's types were set by the example the user pasted, not by the database column (`customer_order_lines.line_no INTEGER`). Nothing checked the two against each other. |
| F6 | Timestamps with and without `Z` were treated differently by a parse step. | No single rule for time values; the database stores `TIMESTAMP` without zone. |
| F7 | `O2C_DB` is registered read-only, but the workflow writes five tables. | Nothing compared the workflow's writes with the connection's access before building. Write steps silently fall back to agents or code. |
| F8 | The prerequisites check treated a `dbq_` step as a code activity. | Two step representations with one name prefix; the check knew only one. (Patched.) |
| F9 | The planner's process context ignores ontology-instance documents. | `backend/app/process/context.py` reads only its own section names. |

### 1.2 Root causes

| Root cause | Failures | Removed by |
|---|---|---|
| **R1. Generated code is expected to do I/O it cannot do.** Only `requests` is importable; HTTP tests replay responses a model wrote (`http_fixtures` in `backend/app/prompts_codegen.py`). | F1 | Gateway and ports (§4, §5): code does no I/O of its own. |
| **R2. Tests are graded against invented data.** Worked examples and HTTP fixtures are model-written; the generator must match them exactly. | F1 | Test data from copies and recordings; expected values computed (§7, §10.3). |
| **R3. Systems named in the request are not tied to connections.** | F2, F7 | System Catalog and system links (§6.5), checked before building (§8.6). |
| **R4. Types are decided per step, not per graph, and not from the systems.** | F3, F4, F5, F6 | Typed graph compiler with catalog types (§8). |
| **R5. Run-time isolation is the opposite of test-time isolation.** Tests run in a locked subprocess; at run time the Tool Service imports and runs generated code in its own process (`tool-service/app/synthesis/registry.py: load`, `execution_service.py`). | (latent security and fidelity gap) | One isolated runner for tests and runs (§5). |
| **R6. Integration logic is regenerated per step.** Auth, pagination, retries and SQL connection handling are written by a model each time. | F1, F2 | Declarative data/API/action steps; code only for computation (§9). |

### 1.3 What already works and is kept

These parts of the current pipeline are sound and become building blocks:

- **Saved database queries** (`backend/app/db_connections/queries.py`, `DatabaseQueryLayer`
  in `backend/app/layers/workflow/database_layer.py`): SQL written against the real
  schema, test-run in a rolled-back transaction, bound as an activity. Becomes the `data`
  step kind (§9.2).
- **Database engines** (`backend/app/db_connections/engines.py`): URL composition, statement
  classification, guarded execution. Becomes the core of the SQL adapter (§4.6.1).
- **Vault** (`backend/app/vault/store.py`: `resolve`, `status`, consumer allow-lists).
  Remains the only credential store; the gateway is its main consumer (§4.10).
- **Mistral connectors** (`backend/app/services/connector_service.py`) including OpenAPI
  HTTP connectors (`HTTP_CONNECTORS_ENABLED`). Become gateway adapters (§4.6.3, §4.6.2).
- **Scenario-first planning** (`ScenarioBlueprintLayer`), **chain check**
  (`ActivityChainCheckLayer`), **dry run** (`WorkflowDryRunLayer`,
  `workflow_engine/dry_run.py`), **readiness gate** (`ReadinessGateLayer`), **failure
  kinds** (`workflow_engine/failures.py`). Become the verification stage (§11), with their
  data sources replaced by copies and recordings.
- **Code synthesis pipeline G1–G10** (`tool-service/app/synthesis/`). Kept as the engine of
  the `code` step kind with a new contract and a stronger verification ladder (§10).
- **Workflow compiler and worker** (`backend/app/services/mistral_workflows_compiler.py`,
  `mistral_worker.py`). The compiled module stays a thin shell calling `run_step` (§12).
- **Deployment packages** (`backend/app/services/workflow_packager.py`,
  `bundled_tools.py`, `db_connections/portable.py`). Extended to carry the gateway and
  runner (§12.7).

---

## 2. Invariants

Each invariant is enforced in code and has at least one test named after it
(`test_invariant_i1_…`). A change that breaks one is a design change, not a bug fix.

| # | Invariant | Enforced by |
|---|---|---|
| **I1** | Generated code performs no I/O. It reaches systems only through ports, which call the gateway. | Runner network namespace (§5.5); import policy (§10.5 V1); AST check for socket/HTTP libraries. |
| **I2** | Credentials never leave the gateway. Code, agents, logs and step outputs never contain a secret value. | Gateway is the only `vault.resolve` consumer for connections (§4.10); redaction on every log path (`backend/app/vault/redact.py`). |
| **I3** | A plan may reference only systems, entities, fields and operations that exist in the System Catalog for a connection the workflow is allowed to use. | Compiler check C3 (§8.5). |
| **I4** | Expected values in automated tests are computed, replayed or approved, never written by a model for that test. | Test-plan provenance field (§10.3); verifier rejects cases whose `expected` has provenance `model`. |
| **I5** | Code runs in the same isolated runner, with the same ports, in tests, in dry runs, in live runs and in deployment packages. | One runner image and protocol (§5); a test that runs the same module through every path. |
| **I6** | Every data flow between steps has a type, and the compiler rejects a graph whose types do not match. | Compiler check C1/C2 (§8.4). |
| **I7** | Every write to a system carries an idempotency key; a retried write never applies twice. | Gateway idempotency ledger (§4.11). |
| **I8** | The step kind is chosen by deterministic rules from the catalog and the plan; a model only fills in the chosen kind. | `step_kind.select` (§9.1) is pure code with a decision table and tests. |
| **I9** | A promoted workflow version is reproducible: its IR, step artifacts, catalog fingerprints, recordings and scenario results are pinned and stored. | Version manifest (§12.5). |
| **I10** | Fail closed. Anything the platform cannot check (no copy, no recording, unknown type) blocks promotion with a named reason; it is never assumed fine. | Promotion gate (§11.6). |
| **I11** | No model invents data that is presented as data. Model-written text is labelled as such. | Envelope `provenance` field (§4.7.3); the existing `_fallback` tag is removed from activities (§12.2). |

---

## 3. Target architecture

### 3.1 Components

```mermaid
graph TB
    subgraph Build["Build time (backend)"]
        DISC["Discovery<br/>app/systems"]
        PLAN["Planner layers<br/>app/layers/workflow"]
        COMP["IR compiler<br/>app/workflow_ir"]
        MAKE["Step makers<br/>data · api · action · transform · decision · code · agent"]
        VERIFY["Verification<br/>scenarios on copies"]
    end

    subgraph TS["Tool Service (code generation only)"]
        SYN["Synthesis G1–G10<br/>contract v3"]
    end

    subgraph RT["Run time"]
        ENG["Engine<br/>Mistral Workflows (Temporal) / local engine"]
        RUN["Step Runner<br/>isolated containers<br/>runner/"]
        GW["Connection Gateway<br/>app/gateway (library + server)"]
    end

    subgraph Stores["Stores"]
        CAT[("System Catalog")]
        REC[("Recordings and copies")]
        VAULT[("Vault")]
        AUD[("Gateway audit")]
    end

    SYS["Systems<br/>databases · HTTP APIs · MCP · SFTP · mail · queues · web"]

    DISC --> CAT
    PLAN --> CAT
    PLAN --> COMP --> MAKE
    MAKE --> SYN
    SYN --> RUN
    MAKE --> VERIFY
    VERIFY --> ENG
    ENG --> RUN
    ENG --> GW
    RUN -->|ports, per-run token| GW
    GW --> VAULT
    GW --> AUD
    GW --> REC
    GW --> SYS
    DISC --> GW
```

| Component | Lives in | Deployed as | Owns |
|---|---|---|---|
| **Connection Gateway** (§4) | `backend/app/gateway/` **(new)** | A library imported by the backend and the worker, and the same code served over HTTP by `python -m app.gateway.server` for the runner | Connections, adapters, policy, credentials resolution, idempotency ledger, audit, recordings |
| **Step Runner** (§5) | `runner/` **(new)** at the repository root | A small service that starts isolated containers (gVisor by default) from a runner image | Isolated execution of `code` steps and of synthesis tests |
| **Ports SDK** (§5.4) | `runner/ports/` **(new)** | A Python package baked into the runner image | The only API generated code uses to reach systems |
| **System Catalog** (§6) | `backend/app/systems/` **(new)** | Part of the backend | Discovered entities, fields, operations, value domains, samples, fingerprints, links to business systems |
| **Copies and recordings** (§7) | `backend/app/systems/copies.py`, `backend/app/gateway/recording.py` **(new)** | Part of the backend; database copies run as containers or cloned databases | Test data |
| **Workflow IR and compiler** (§8) | `backend/app/workflow_ir/` **(new)** | Part of the backend | The typed graph, type checking, lowering to `WorkflowDefinition` |
| **Step makers** (§9) | `backend/app/step_makers/` **(new)**, reusing `database_layer.py`, `connector_service.py` | Part of the backend | One maker per step kind |
| **Code generation** (§10) | `tool-service/app/synthesis/` (changed) | Tool Service | Generating and verifying `code` steps |
| **Verification** (§11) | `backend/app/layers/workflow/verify_layers.py`, `readiness_layer.py` (changed), `backend/app/verification/` **(new)** | Part of the backend | Scenarios, environments, assertions, promotion |
| **Engine** (§12) | `backend/app/services/workflow_engine/`, the compiled modules | Backend (local) and worker | Running steps, retries, review steps |

### 3.2 Trust boundaries

| Boundary | What crosses it | Control |
|---|---|---|
| Runner container → gateway | Port calls with a per-run, per-step token | Token scoped to the step's grants (§4.9); network allows only the gateway address (§5.5) |
| Gateway → systems | Adapter protocol traffic | Connection policy, egress allow-list, SSRF guard (§14) |
| Backend → Tool Service | Specs, generated source, test plans | Unchanged HTTP API (`ToolResolver`); the Tool Service no longer executes code at run time |
| Tool Service → runner | Candidate modules and test cases | Same runner protocol as run time (§5.3) |
| Model provider ← platform | Prompts containing schemas and masked samples | Masking of sample values (§6.7); no secrets ever (I2) |

### 3.3 Build flow

```mermaid
sequenceDiagram
    participant U as User
    participant P as Planner
    participant C as System Catalog
    participant X as Compiler
    participant M as Step makers
    participant T as Tool Service
    participant V as Verification
    participant G as Gateway

    U->>P: goal (+ process document)
    P->>C: systems linked to the request (§6.5)
    C-->>P: entities, fields, operations, value domains
    P->>P: decomposition, data contract on catalog types
    P->>X: Workflow IR
    X-->>P: diagnostics (types, constants, effects, access)
    P->>U: plan review (graph, systems, writes, scenarios)
    U->>P: approve
    P->>M: make each step by kind (§9)
    M->>G: test data/api/action steps on copies/recordings
    M->>T: code steps only (contract v3)
    T->>T: generate, verify in runner (§10)
    M-->>X: step artifacts
    X->>X: lower IR to WorkflowDefinition + compiled module
    X->>V: verify workflow (§11)
    V->>G: copy mode / replay / simulate writes
    V-->>U: verified or not, with causes
    U->>V: promote (or shadow first)
```

### 3.4 Run flow

```mermaid
sequenceDiagram
    participant E as Engine (Temporal activity)
    participant S as step_runners.run_step
    participant G as Gateway
    participant R as Runner
    participant Y as System

    E->>S: run step (definition, variables)
    alt data / api / action step
        S->>G: invoke(operation, args, idempotency key)
        G->>Y: adapter call (credentials from vault)
        Y-->>G: result
        G-->>S: envelope (typed, provenance)
    else code step
        S->>R: execute(module ref, inputs, grants)
        R->>G: ports calls (token)
        G->>Y: adapter calls
        G-->>R: results
        R-->>S: envelope
    else agent step
        S->>S: agent with gateway tools (§9.8)
    end
    S-->>E: StepResult (objects, not JSON text)
```

### 3.5 What changes for each current mechanism

| Current | Becomes |
|---|---|
| `dbq_*` saved query (one statement) | `data` step: one read statement, or a write set of statements in one transaction (§9.2) |
| Code activity with `kind: "http"`, `requests`, `http_fixtures` | `api` step (declarative call of a catalogued operation) when the API is catalogued; otherwise a `code` step using `ports.api` with recordings (§9.3, §9.7) |
| Code activity with `kind: "pure"` | `transform` or `decision` step when expressible (§9.5, §9.6); otherwise `code` step with no ports |
| Connector step (Mistral connector) | `action` or `api` step through the gateway's MCP adapter; the compiled module keeps using the SDK's connector client when deployed on Mistral (§4.6.3) |
| Agent with `query_database` / `describe_database` | Agent with gateway tools generated from the step's grants (§9.8) |
| Transform/condition with `expression_sandbox` | Kept for conditions; transforms move to the expression language (§9.5) |
| Tool Service `POST /execute/{name}` running code in-process | Runner execution (§5); the endpoint stays for agent tools during migration, then routes to the runner |
| `bundled_tools.py` running code in the package's process | The package runs the runner locally (§12.7) |
| Tool Service LLM fallback (`llm_fallback.py`) for activities | Removed for workflow steps (I11); already off for activities by `TOOL_RUNTIME_FALLBACK`; stays optional for chat agent tools with its `_fallback` label |

---

## 4. Component A: Connection Gateway

### 4.1 Responsibilities

The gateway is the only component that performs I/O against systems. It:

1. Holds the definition of every connection and resolves its credential from the vault at
   call time.
2. Exposes each connection's **operations** as typed functions with an effect class.
3. Decides, per call, whether the caller may make it (**grants** and **policy**).
4. Runs the call through the right **adapter**, in the right **mode** (live, record,
   replay, simulate, copy, observe).
5. Makes writes **idempotent** and records what each write did.
6. Writes an **audit** record for every call and returns a typed **envelope**.

It does not plan, generate code or decide workflow logic.

### 4.2 Package layout (new)

```
backend/app/gateway/
  __init__.py          public API: invoke(), invoke_many(), describe(), test_connection(), Mode, CallContext
  models.py            SQLAlchemy tables (§15)
  connections.py       connection CRUD, migration from database_connections, access levels
  operations.py        operation registry: built-in, discovered, statement, user-defined
  policy.py            grants, policy evaluation, deny reasons
  credentials.py       vault resolution, OAuth2 token cache and refresh, rotation handling
  idempotency.py       ledger, key derivation, probes, outcome replay
  modes.py             live / record / replay / simulate / copy / observe routing
  recording.py         recording store, canonicalisation, matching (§7.3)
  audit.py             call records, redaction, retention
  limits.py            rate limits, concurrency, circuit breakers
  egress.py            host allow-list, SSRF guard, DNS pinning (§14.3)
  envelope.py          result and error envelopes, provenance
  tokens.py            run tokens for the runner (sign, verify, rotate)
  server.py            HTTP server for the runner (python -m app.gateway.server)
  client.py            in-process client used by step runners and agents' tools
  adapters/
    base.py            Adapter protocol (§4.5)
    sql.py             SQL databases (wraps db_connections/engines.py)
    http.py            HTTP with OpenAPI operations, plain REST, GraphQL
    mcp.py             Mistral connectors and remote MCP servers
    files.py           SFTP, FTPS, S3-compatible and Azure Blob storage, platform document store
    mail.py            SMTP send, IMAP read, Microsoft Graph and Gmail API mail
    queue.py           Kafka, RabbitMQ (AMQP), Amazon SQS, Azure Service Bus
    ldap.py            LDAP / Active Directory lookups
    soap.py            SOAP/WSDL services
    web.py             public web fetch through the egress proxy
```

`backend/app/db_connections/` stays as the SQL adapter's internals and keeps its current
routes; its `store.py` becomes a thin facade over `gateway.connections` during migration
(§19, phase 1). `db_connections/tools.py` (`query_database`, `describe_database`) becomes
a gateway client (§9.8).

### 4.3 Concepts and their fields

**Connection** (`gateway_connections`, §15):

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `name` | string | Upper snake case, unique per workspace (`O2C_DB`, `ERP_API`). Existing database connection names are kept unchanged. |
| `adapter` | enum | `sql`, `http`, `mcp`, `files`, `mail`, `queue`, `ldap`, `soap`, `web` |
| `label`, `description` | string | Shown in the UI and given to the planner and the system linker (§6.5). The description should name the business systems it serves ("ERP order management, parts order management"). |
| `config` | JSON | Adapter-specific, non-secret: host, port, database, schema, base URL, OpenAPI URL, bucket, queue names. Validated against the adapter's `config_schema`. |
| `secret_name` | string | Vault entry holding the secret part: `<NAME>_URL` for SQL (as today), `<NAME>_TOKEN`, `<NAME>_OAUTH`, `<NAME>_PASSWORD` … |
| `auth` | JSON | `none`, `basic`, `bearer`, `api_key{in: header\|query, name}`, `oauth2_client_credentials{token_url, scopes}`, `oauth2_refresh{token_url}`, `mtls`, `connection_string` |
| `access` | enum | `read_only`, `read_write`. A grant can never exceed it. |
| `environment` | enum | `production`, `staging`, `sandbox`. Record mode refuses writes to `production` (§4.8). |
| `copy_strategy` | JSON | How to make a copy of this system for tests (§7.2), or `{"kind": "none"}` |
| `policy` | JSON | Connection-wide limits: `max_rows`, `max_request_bytes`, `rate_limit{per_second, burst}`, `max_concurrency`, `allowed_hours`, `masks`, `allowed_hosts` (http/web) |
| `status` | enum | `untested`, `ok`, `failing`, `disabled`, with `last_error`, `last_tested_at` |
| `fingerprint` | string | Catalog fingerprint at last discovery (§6.8) |

**Operation** (`gateway_operations`):

| Field | Type | Notes |
|---|---|---|
| `ref` | string | `<CONNECTION>.<operation>`, unique per workspace. Example: `O2C_DB.fetch_shipment_context`. |
| `source` | enum | `builtin` (adapter primitives), `discovered` (OpenAPI operation, MCP tool, WSDL operation), `statement` (saved SQL, the evolution of `dbq_*`), `user` (registered by hand) |
| `effect` | enum | `none`, `read`, `write`, `external` |
| `input_schema`, `output_schema` | JSON Schema | Draft 2020-12; catalog type references allowed (§8.2) |
| `definition` | JSON | Adapter-specific: SQL statements and parameter map; HTTP method, path and parameter mapping; MCP tool name; file path template |
| `idempotency` | enum | `natural` (repeating has no further effect), `keyed` (the system honours a key we send), `ledger` (the gateway dedupes, with a probe), `none` (cannot be made idempotent) |
| `probe` | string | `ref` of a read operation that tells whether a `ledger` write already happened (§4.11) |
| `compensation` | string | `ref` of an operation that undoes this one (§12.3), or empty |
| `version` | int | Incremented on change; steps pin a version |
| `status` | enum | `active`, `missing` (gone from the system at last discovery), `disabled` |
| `workflow_name`, `step_id` | string | Set for operations made for one workflow step (statements, API mappings) |

**Grant**: what one caller may do. Built for each step at lowering time (§8.8) from the IR
and stored with the workflow version:

```json
{
  "grant_id": "g_9f2c…",
  "workflow": "receive_verify_by_customer", "version": 3, "step_id": "fetch_context",
  "operations": ["O2C_DB.fetch_shipment_context"],
  "limits": {"max_calls": 50, "max_rows": 2000, "max_bytes": 5000000, "timeout_ms": 15000},
  "masks": [],
  "modes": ["live", "replay", "copy", "simulate", "observe"]
}
```

**Call context**, passed on every invocation:

```python
@dataclass(frozen=True)
class CallContext:
    workspace_id: str
    workflow: str | None          # None for planning-time and console calls
    version: int | None
    run_id: str | None            # execution id; None at build time
    step_id: str | None
    attempt: int                  # 1-based engine attempt number
    mode: Mode                    # live | record | replay | simulate | copy | observe
    copy_id: str | None           # which copy, in copy mode (§7.2)
    recording_set: str | None     # which recordings, in replay mode (§7.3)
    grant_id: str | None
    actor: str                    # "workflow", "planner", "verification", "user:<id>", "agent:<id>"
    deadline_ms: int              # absolute epoch ms; adapter calls must stop by then
    trace_id: str                 # observability (§12.6)
```

### 4.4 Public API (library)

```python
# backend/app/gateway/__init__.py
async def invoke(ref: str, args: dict, ctx: CallContext, *,
                 idempotency_key: str | None = None,
                 op_version: int | None = None) -> Envelope: ...
async def invoke_many(calls: list[Call], ctx: CallContext, *,
                      transaction: bool) -> list[Envelope]: ...   # ordered; one transaction when the adapter supports it
async def describe(connection: str, *, refresh: bool = False) -> SystemDescription: ...
async def test_connection(connection: str) -> TestResult: ...
def operations(connection: str | None = None, *, status: str = "active") -> list[OperationInfo]: ...
def register_operation(op: OperationSpec, *, validate_mode: str | None = "copy") -> OperationInfo: ...
```

Rules:

- `invoke` never raises for an expected failure; it returns an error envelope (§4.7.2). It
  raises only `GatewayInternalError` for a defect in the gateway itself.
- `invoke` validates `args` against `input_schema` before policy and the result against
  `output_schema` after the adapter returns (§4.7.4).
- Every call writes exactly one audit record (§4.13), including denied calls.
- Sync callers (the current `queries.execute` runs in a thread) use
  `gateway.client.invoke_sync`, which runs the coroutine on the gateway's own event loop
  thread; it must not be called from inside a running event loop (a test asserts this
  raises a clear error).

### 4.5 Adapter protocol

```python
# backend/app/gateway/adapters/base.py
class Adapter(Protocol):
    kind: ClassVar[str]                          # "sql", "http", …
    config_schema: ClassVar[dict]                # JSON Schema of Connection.config
    supports: ClassVar[frozenset[str]]           # "transactions", "keyed_idempotency",
                                                 # "pagination", "streaming", "copy", "discover"

    async def test(self, conn: ConnectionInfo, secret: Secret) -> TestResult: ...
    async def discover(self, conn: ConnectionInfo, secret: Secret,
                       scope: DiscoverScope) -> SystemDescription: ...
    async def builtin_operations(self, conn: ConnectionInfo) -> list[OperationSpec]: ...
    async def execute(self, conn: ConnectionInfo, secret: Secret, op: OperationInfo,
                      args: dict, ctx: CallContext, key: str | None) -> AdapterResult: ...
    async def execute_many(self, conn: ConnectionInfo, secret: Secret,
                           items: list[tuple[OperationInfo, dict, str | None]],
                           ctx: CallContext, transaction: bool) -> list[AdapterResult]: ...
    async def simulate(self, conn: ConnectionInfo, secret: Secret, op: OperationInfo,
                       args: dict, ctx: CallContext) -> AdapterResult: ...
    def canonical_request(self, op: OperationInfo, args: dict) -> dict: ...   # recordings (§7.3)
```

`AdapterResult`:

```python
@dataclass
class AdapterResult:
    ok: bool
    data: Any = None
    error_type: str | None = None
    message: str = ""
    detail: Any = None
    retryable: bool = False
    retry_after_ms: int | None = None
    rows_affected: int | None = None
    truncated: bool = False
    effects: list[Effect] = field(default_factory=list)
    cost: Cost = field(default_factory=Cost)          # calls, rows, bytes, ms
```

`Effect` names what a write changed:
`{"entity": "customer_receipts", "action": "insert|update|delete|send|publish|put",
"keys": {"receipt_id": 412}, "count": 1}`. Effects feed idempotency (§4.11),
compensation (§12.3) and verification assertions (§11.4).

`Secret` is an opaque object holding the resolved value; `str()` and `repr()` return
`"<secret NAME>"`. Adapters read the value with `secret.reveal()` and must not log it. A
test runs every adapter's test suite with known secret values and greps all captured logs
and exception texts for them.

### 4.6 Adapters

Each adapter ships with: `config_schema`; `test`; `discover` (fills the catalog, §6.4);
built-in operations; `execute` and `execute_many`; `simulate` for every writing
operation; canonicalisation; a copy or recording strategy (§7); an error map onto the
platform's `error_type` set (Appendix A.3); and integration tests (§20.2).

#### 4.6.1 SQL (`adapters/sql.py`)

- **Engines:** PostgreSQL, MySQL, MariaDB, SQL Server, SQLite, as in `engines.ENGINES`.
  Oracle and Snowflake later, through SQLAlchemy dialects, without design changes.
- **Pooling:** changes from "open per operation and dispose" (`engines.py`) to a small
  pool per connection: `pool_size=2`, `max_overflow=4`, `pool_recycle=300`,
  `pool_pre_ping=True`, disposed after `GATEWAY_SQL_POOL_IDLE_SECONDS` (default 120)
  without use. Reason: a run makes several calls per step and a fresh connection costs
  50–300 ms on hosted databases.
- **Built-in operations:** `describe` (schema snapshot), `query` (read-only, parameterised;
  granted to agents and the console only, never to `code` steps), `explain`.
- **Statement operations** (`source = statement`): the current `DatabaseQuery` row (name,
  SQL, `param_map`, `output_path`, `returns`, `output_schema`) plus:
  - `statements`: a list, for write sets (§9.2.4); a read has exactly one;
  - `param_types`: catalog type per parameter (§8.2);
  - `json_params`: parameters bound as JSON text;
  - `effects`: tables and actions, derived by parsing with `sqlglot`;
  - `business_keys`: the written entity's key columns, for idempotency keys and probes.
- **Parameter binding:** scalars as-is; lists of scalars as arrays on PostgreSQL and as
  expanded `IN (…)` lists elsewhere (the statement is rewritten with `sqlglot` from
  `= ANY(:p)`); objects and lists of objects as JSON text (`queries._bindable`, already in
  place); dates and timestamps as ISO 8601 strings cast by the statement
  (`CAST(:at AS timestamp)`), never as driver-dependent Python objects.
- **Reads** run in a read-only transaction that is rolled back, with a server-side timeout
  from the deadline: `SET LOCAL statement_timeout` (PostgreSQL), `MAX_EXECUTION_TIME` hint
  (MySQL), `SET LOCK_TIMEOUT` plus a client cancel (SQL Server), `sqlite3` progress
  handler (SQLite).
- **Writes** run in one transaction per call or per write set; committed in `live` mode
  and in `copy` mode; rolled back in `simulate` mode after collecting `RETURNING` rows and
  `rows_affected` (§4.8).
- **Guards** (from `engines.classify`, moved onto the `sqlglot` AST): one statement per
  operation unless it is a write set; no DDL; no `COPY … PROGRAM`, `pg_read_file`,
  `lo_import`, `xp_cmdshell`, `OPENROWSET`, `LOAD DATA LOCAL`, `INTO OUTFILE`,
  `ATTACH DATABASE`. Unknown function names on the deny list fail the statement at
  registration time, not at run time.
- **Idempotency:** `ledger` with a probe by default (§4.11). A statement may declare
  `natural` when it is `INSERT … ON CONFLICT DO NOTHING/UPDATE`, `MERGE`, or an `UPDATE`
  whose `SET` values do not depend on the row's current values; the compiler verifies the
  claim on the AST and against a unique index in the catalog (§8.6 rule E2).
- **Copy strategies:** §7.2.1.

#### 4.6.2 HTTP (`adapters/http.py`)

- **Client:** `httpx.AsyncClient`, connect timeout 5 s, read timeout from the deadline,
  `follow_redirects=False`; redirects are followed manually and only to allow-listed
  hosts (§14.3). TLS verification is always on; a custom CA bundle can be set per
  connection (`config.ca_bundle_secret`).
- **Operations, in order of preference:**
  1. **OpenAPI 3.x** (`config.openapi_url` or an uploaded document; reuses
     `connector_service.fetch_openapi`). Each operation becomes `<CONN>.<operationId>`
     (or a `method_path` slug when `operationId` is missing). Input schema: one object
     with `path`, `query`, `header` and `body` members flattened to named fields (a name
     that appears in two places gets a `_path`/`_query` suffix). Output schema: the
     schema of the lowest 2xx response with a JSON body. Effect: `GET`/`HEAD` → `read`;
     `POST`/`PUT`/`PATCH`/`DELETE` → `write`, or `external` when tagged
     `x-effect: external` or marked so on the connection page.
  2. **GraphQL** endpoint: introspection; queries become `read` operations and mutations
     `write` operations. The selection set is chosen when the step is made (§9.3) from
     the fields the IR needs.
  3. **Operations by example**: no machine-readable description. A user or engineer
     registers operations (method, path template, parameters, a sample call) on the
     connection page; the gateway records real responses and infers the output schema
     (§7.3.3). The planner may not invent an endpoint (I3).
- **Auth:** per `Connection.auth`. OAuth2 tokens cached in memory per connection until
  60 s before expiry and refreshed under a lock. User-delegated OAuth (authorisation
  code) is supported through Mistral connectors, or through a refresh token stored in the
  vault by the connection page's "Sign in" flow (§18).
- **Pagination:** declared per operation (`x-pagination` extension, or set when the step
  is made): `cursor{param, response_path}`, `page{param, size_param, total_path}`,
  `link_header`, `offset{param, limit_param}`. The adapter pages until done, the grant's
  row limit, or the deadline, and sets `truncated: true` when it stopped early.
- **Error map:** 400/422 → `validation_error`; 401/403 → `auth_error`; 404 → `not_found`;
  409 → `conflict`; 429 → `rate_limited` (retryable, honours `Retry-After`); 5xx →
  `upstream_error` (retryable); timeout → `timeout` (retryable for reads and keyed
  writes only); connection failure → `network_error` (retryable); a 2xx whose body does
  not match the output schema → `output_contract_error`.
- **Idempotency:** `keyed` when the API documents an idempotency header (OpenAPI
  `x-idempotency-header`, or `config.idempotency_header`, e.g. `Idempotency-Key`);
  `natural` for `PUT` and `DELETE` unless configured otherwise; else `ledger` with a probe.

#### 4.6.3 MCP and Mistral connectors (`adapters/mcp.py`)

- Two sources: **Mistral connectors** through `connector_service.call_connector_tool`, and
  **remote MCP servers** through the Tool Service's MCP manager (`/mcp/execute`).
- Discovery lists tools with input schemas; output schemas come from the tool's
  `outputSchema` when present, otherwise from recordings (§7.3.3).
- Effect class: from MCP tool annotations (`readOnlyHint` → `read`;
  `destructiveHint` → `write`; `idempotentHint` → `natural`) when present. Otherwise the
  user confirms it once per tool on the connection page; until then the tool counts as
  `external` (fail closed, I10).
- When a workflow is compiled for Mistral-hosted execution, connector calls keep going
  through the SDK's injected connector client so credentials resolve against the
  triggering user (current behaviour in `mistral_workflows_compiler.py`). The gateway then
  runs in **observe** mode for that call: it checks the grant before and writes the audit
  record after, without making the call itself. One policy and one audit trail cover both
  paths.

#### 4.6.4 Files (`adapters/files.py`)

- Backends: SFTP (`asyncssh`), FTPS (`aioftp`), S3-compatible (`aioboto3`), Azure Blob
  (`azure-storage-blob`), the platform's own document store.
- Built-in operations: `list(prefix)`; `read(path) → {content_base64 | text, size,
  content_type, modified}`; `write(path, content, if_absent)`; `move`; `delete`; `stat`.
  Paths are normalised and checked against `config.root`; `..`, absolute paths and
  symlinks that leave the root are refused.
- Parsed reads: `read_table(path, format: csv|xlsx|parquet|json)` returns rows validated
  against the catalog entity inferred for that file pattern (§6.4.5).
- Size: files larger than `GATEWAY_INLINE_FILE_BYTES` (default 1 MB) are streamed into the
  document store and passed between steps by reference (`{"$file": "doc://<id>"}`); ports
  and data steps resolve references lazily.
- Idempotency: `write` with `if_absent` is `natural`; otherwise `ledger`, key = path +
  sha256(content), probe = `stat`.

#### 4.6.5 Mail (`adapters/mail.py`)

- Send through SMTP (`aiosmtplib`), Microsoft Graph or the Gmail API; read through IMAP or
  the APIs.
- Sending is `external`. A workflow that sends mail must have a human review step before
  the send, or the user must mark that send as automatic at plan review (§8.6 rule E3).
- Simulate mode renders the message (headers, body, attachment names and sizes) and
  returns it without sending; verification asserts on the rendered message (§11.4).

#### 4.6.6 Queues (`adapters/queue.py`)

- Kafka (`aiokafka`), RabbitMQ (`aio-pika`), Amazon SQS, Azure Service Bus.
- `publish(destination, message, key)` is `external`, or `keyed` when the connection
  declares that consumers dedupe on the message key. `consume(n, timeout)` is `read` and
  is used by triggers, not ordinary steps.
- Message schemas from a schema registry when configured; otherwise from recordings.

#### 4.6.7 LDAP, SOAP and web

- **LDAP** (`ldap3`): `search(base, filter_template, attributes)`; values escaped per
  RFC 4515; read-only unless the connection is read-write and the operation is
  registered by a user.
- **SOAP** (`zeep`): operations from the WSDL; effects confirmed per operation as for MCP.
- **Web** (`adapters/web.py`): `fetch(url, method=GET)` for the public web, only through
  the egress proxy and only to hosts on the workflow's allow-list (§14.3); returns status,
  headers, text, and extracted main content for HTML; honours `robots.txt`; effect
  `read`. This replaces generated code calling `requests.get` on arbitrary URLs.

#### 4.6.8 Adding an adapter

An adapter is accepted when it has the protocol methods, a config schema, discovery into
the catalog, a copy or recording strategy, simulate semantics for each writing operation,
an error map, and integration tests (§20.2). Adapters are platform code, reviewed like
any other; they are never generated.

### 4.7 Invocation protocol

#### 4.7.1 HTTP endpoint for the runner (`app/gateway/server.py`)

`POST /v1/invoke`

```json
{
  "call_id": "01JF8Z…",
  "ref": "O2C_DB.fetch_shipment_context",
  "args": {"shipment_nos": ["SH-700093"]},
  "idempotency_key": null,
  "item_key": null,
  "deadline_ms": 1766312345000
}
```

- Header `Authorization: Bearer <run token>`. The token (`tokens.py`) is an HS256 JWT
  signed with `GATEWAY_TOKEN_KEY` (two keys accepted during rotation) with claims
  `{ws, wf, ver, run, step, attempt, mode, copy, rec, grant, exp}`; `exp` = step deadline
  plus 60 s. The server builds `CallContext` from the claims only; the body cannot change
  mode, grant, workflow or copy.
- For writes, the server derives the idempotency key itself from the claims and
  `item_key` (§4.11); a client-supplied `idempotency_key` is ignored unless the claims
  belong to the `planner` or `verification` actor.
- `deadline_ms` may only shorten the token's deadline.

`POST /v1/invoke_many` takes `{"calls": [...], "transaction": true|false}` and returns the
envelopes in order. `transaction: true` requires all calls on one SQL connection.

`GET /v1/health` serves the runner's readiness check. No other endpoints exist on the
runner network. The server binds `GATEWAY_RUNNER_BIND` (default `0.0.0.0:8100`) on the
runner network only (§5.5) and is never published on the host's public interfaces.

#### 4.7.2 Envelope

Success:

```json
{"status": "success",
 "data": {"rows": []},
 "source": "gateway:O2C_DB.fetch_shipment_context@3",
 "provenance": "live",
 "truncated": false,
 "effects": [],
 "idempotent_replay": false,
 "cost": {"calls": 1, "rows": 2, "bytes": 1834, "ms": 41}}
```

Error:

```json
{"status": "error",
 "error_type": "not_permitted",
 "message": "Step 'fetch_context' may not call O2C_DB.update_line_status.",
 "detail": {"ref": "O2C_DB.update_line_status", "grant": "g_9f2c…"},
 "retryable": false,
 "provenance": "live"}
```

The closed set of `error_type` values, with retry behaviour, is in Appendix A.3.

#### 4.7.3 Provenance

Every envelope says where its data came from: `live`, `copy`, `replay` or `simulated`. A
step's result carries the weakest provenance among the calls it made and the inputs it
read (`live` > `copy` > `replay` > `simulated`), so a verification report shows which
outcomes rest on simulated writes. Generated code cannot set provenance; the runner sets
it from the port calls it saw (§5.4.4).

#### 4.7.4 Validation order

1. Token and context (server path) or caller context (library path).
2. The operation exists, is `active`, and the pinned version matches when given.
3. The grant allows the operation, the mode and one more call (§4.9).
4. `args` validate against `input_schema`, after the coercions in §8.3 only.
5. Connection policy: rate, hours, concurrency, request size.
6. For writes: idempotency ledger lookup (§4.11). A completed key returns its stored
   outcome without calling the system.
7. Mode routing (§4.8) and adapter execution under the deadline.
8. Output validates against `output_schema`; masks applied (§4.9.3).
9. Audit record written; envelope returned.

A failure at any step returns an error envelope and still writes the audit record.

### 4.8 Modes

| Mode | Reads | Writes (`write`) | External (`external`) | Used by |
|---|---|---|---|---|
| `live` | real system | real system, idempotent | real system | live runs |
| `record` | real system, saved as recordings | refused when `environment = production`; else applied and recorded | applied only when `environment = sandbox` | building recordings (§7.3) |
| `replay` | from recordings; `replay_miss` when none matches | recorded outcome of the same canonical write, else simulated result | simulated | code-step tests, chain checks |
| `simulate` | real system, read-only transaction | not applied: SQL runs and is rolled back after capturing `RETURNING` and `rows_affected`; HTTP returns the request that would be sent | rendered, not sent | dry runs without a copy, shadow runs (§11.7) |
| `copy` | the copy named by `copy_id` | applied to the copy | simulated | verification (§11) |
| `observe` | not executed by the gateway | not executed | not executed | Mistral connector calls in compiled workflows (§4.6.3) |

Rules:

- The mode comes from the run (`CallContext.mode`), never from the step or the code.
- Reading a `production` connection in `simulate` mode during verification is allowed
  only when `VERIFY_READ_PRODUCTION` is on (default off) and the connection's policy
  allows it; otherwise verification needs a copy or recordings (I10).
- SQL `simulate` uses a `SAVEPOINT` per statement, so a failing statement in a write set
  is named and the earlier statements' effects are still reported. Database triggers run
  inside the rolled-back transaction; trigger side effects outside the database
  (`pg_notify`, linked servers, `dblink`) are a known limitation (§23).

### 4.9 Policy

#### 4.9.1 Grants

Built at lowering time (§8.8) from the IR: a step's grant lists exactly the operations its
node declares. An agent step's grant is also its tool list (§9.8). Console and planner
calls use the built-in `planner` grant: read-only built-ins and discovery only, never
writes.

#### 4.9.2 Evaluation

`policy.check(op, ctx, grant, connection) -> Decision{allow, reason, limits}`, in order:

1. `op.ref in grant.operations`, else `not_permitted`.
2. `op.effect in ("write", "external")` requires `connection.access == "read_write"`, else
   `not_permitted` ("connection O2C_DB is read-only").
3. `ctx.mode in grant.modes`, else `not_permitted`.
4. Call count per `(run_id, step_id, attempt)` ≤ `grant.limits.max_calls`, else
   `limit_exceeded`.
5. Connection policy: `allowed_hours` windows in the connection's time zone; rate limit
   (token bucket per connection; buckets live in the shared table `gateway_rate_buckets`
   when `GATEWAY_SHARED_LIMITS` is on, so several gateway processes share them);
   request size.
6. Workflow rules (`app/rules`): evaluated through `rules_runtime.guard_tool_call` as today,
   with the operation ref as the tool name, so a rule can deny by tag (for example "no
   external effects outside business hours").

#### 4.9.3 Masking

Connection policy may list masked fields:
`{"entity": "customers", "fields": ["email", "phone"], "mask": "hash|redact|partial"}`.
Masks apply to results returned to `code` and `agent` steps, to catalog samples (§6.7) and
to recordings. A `data` step whose result flows straight into a write keeps real values
only when the IR marks that edge `unmasked` and the user approved it at plan review.

### 4.10 Credentials

- The gateway resolves `connection.secret_name` with
  `vault.resolve([name], consumer=f"gateway:{connection.name}", actor=ctx.actor)` per call,
  cached in memory for `GATEWAY_SECRET_CACHE_SECONDS` (default 60) keyed by name and vault
  version. When a connection is created, its vault entry's consumer allow-list is set to
  `gateway:<CONNECTION>`.
- It falls back to the process environment only when `VAULT_ENV_FALLBACK` is on, as
  `store.url_for` does today, so deployment packages keep working (§12.7).
- OAuth2 tokens are cached in memory only.
- On `auth_error`, the gateway drops the cached secret and token and retries once (covers
  rotation). A second `auth_error` is returned to the caller.
- Secret values never appear in envelopes, audit records, exceptions or logs. Driver
  exception texts pass through `vault/redact.py` before use, because drivers often echo
  connection strings.

### 4.11 Idempotency

**Key derivation** (deterministic, attempt-independent):

```
key = sha256( workspace_id | workflow | version | run_id | step_id | op_ref | item_key )
```

`item_key` distinguishes several writes of one operation in one step: the business key of
the written record (`SH-700093`) or the item's position in a batch. Data steps derive it
from the IR's declared business key of the written entity; the ports SDK requires it for
writes made inside a loop (§5.4.2).

**Ledger** (`gateway_idempotency`): `key` (PK), `op_ref`, `status` (`in_progress`,
`succeeded`, `failed_permanent`), `outcome` (redacted envelope), `effects`, `created_at`,
`completed_at`, `expires_at` (default 30 days).

**Write call with key K:**

1. `INSERT … ON CONFLICT DO NOTHING` the row `(K, in_progress)`.
2. If the row already existed:
   - `succeeded` → return the stored outcome with `idempotent_replay: true`;
   - `failed_permanent` → return the stored error;
   - `in_progress` and younger than the operation timeout → `conflict`,
     `retryable: true` (another attempt is still running);
   - `in_progress` and older → a crashed attempt; go to step 4.
3. Execute through the adapter, passing K as the native key when the operation is `keyed`.
4. Crashed-attempt recovery: `keyed` operations simply re-execute with the same native key.
   `ledger` operations run their `probe`; if it shows the write happened, record
   `succeeded` with the probed effects and return them; otherwise execute.
5. Record `succeeded`, or `failed_permanent` for non-retryable errors. A retryable error
   deletes the row so the next attempt starts clean.

For SQL write sets on a user's database the gateway does not create tables there. If the
user allows it (`config.idempotency_table = true`), the key is inserted into a
`_platform_idempotency` table in the same transaction as the write, which makes step 4
unnecessary.

`none` operations (no key, no probe, not natural) may appear in a workflow only directly
after a human review step or with the user's explicit approval at plan review (§8.6
rule E2).

### 4.12 Transactions

- A SQL write set runs in one transaction (§9.2.4).
- There are no distributed transactions across connections; cross-system consistency
  uses compensation (§12.3).

### 4.13 Audit

`gateway_calls` records every call: `id`, `workspace_id`, `call_id`, `trace_id`, `actor`,
`workflow`, `version`, `run_id`, `step_id`, `attempt`, `op_ref`, `op_version`, `mode`,
`effect`, `decision` (`allowed`/`denied`) and `deny_reason`, `status`, `error_type`,
`rows`, `bytes`, `ms`, `idempotency_key`, `idempotent_replay`, `args_digest` (sha256 of the
canonical args), `args_preview` and `result_preview` (redacted, masked, at most 2 KB
each), `created_at`.

Retention: rows `GATEWAY_AUDIT_DAYS` (default 90); previews `GATEWAY_AUDIT_PREVIEW_DAYS`
(default 14). The run view links each step to its gateway calls (§18).

### 4.14 Limits, timeouts and circuit breakers

- Every call has a deadline; adapters pass it to driver timeouts.
- Concurrency per connection: `policy.max_concurrency` (default 4), an `asyncio.Semaphore`
  per process.
- Circuit breaker per connection: opens after 5 consecutive `network_error`, `timeout` or
  `upstream_error` within 60 s; while open, calls fail fast with `upstream_error`,
  `retryable: true`; half-open after 30 s with one probe call.
- Payload limits: request ≤ `policy.max_request_bytes` (default 2 MB); response ≤
  `grant.limits.max_bytes`; rows ≤ `grant.limits.max_rows`. Exceeding a response limit
  returns `limit_exceeded`, never silent truncation, unless the operation paginates; then
  `truncated: true` is set and the IR must say what to do with a partial result (§8.4
  check C6).

### 4.15 Failure scenarios (gateway)

| Situation | Behaviour |
|---|---|
| Vault entry missing | `configuration_error` naming the entry and the connection; shown by prerequisites before the run (§12.8). |
| Credential rotated during a run | One drop-and-retry (§4.10). |
| System down | `network_error`/`upstream_error`, `retryable: true`; the engine retries (§12.2); the breaker opens on repeated failures. |
| Rate limited | `rate_limited` with `retry_after_ms`; the engine waits at least that long. |
| Write crashed after the system applied it | Ledger `in_progress` plus probe (§4.11 step 4). |
| Response does not match `output_schema` | `output_contract_error` naming the fields; not retried. |
| Operation gone from the system | Discovery marks it `missing` (§13); calls return `not_found`; affected workflows are blocked from promotion and flagged. |
| Gateway server unreachable from the runner | The port raises `GatewayUnavailable`; the runner returns `network_error`, `retryable: true`. |
| More than one gateway process | Idempotency ledger and (optionally) rate buckets are shared through the backend database; breakers are per process. |
| Clock skew between runner and gateway | Deadlines are absolute; the runner computes them from the token's `exp` sent by the gateway, not from its own clock. |

---

## 5. Component B: Isolated Step Runner and the Ports SDK

### 5.1 Goals

1. Run generated code with **no route to anything but the gateway** (I1).
2. Use **the same** isolation, image, protocol and ports in synthesis tests, dry runs,
   verification, live runs and deployment packages (I5).
3. Allow **any vetted Python package** a step needs, pinned per step, instead of the fixed
   five in `tool-service/sandbox_requirements.txt`.
4. Keep latency acceptable: p50 overhead ≤ 150 ms per step with warm pools, ≤ 2 s cold.

### 5.2 Isolation technology

| Option | Isolation | Start time | Host requirements | Decision |
|---|---|---|---|---|
| Subprocess with rlimits (today's test sandbox) | Weak: same kernel, same filesystem view, network blocked by monkeypatching `socket` | 50 ms | none | Allowed only as `RUNNER_ISOLATION=process` for local development; promotion refuses it (§11.6) |
| Docker container (runc) | Namespaces, cgroups, seccomp default profile | 300–800 ms (warm pool: ~30 ms) | Docker | Allowed (`docker`) |
| **gVisor (`runsc`) container** | Kernel syscalls served by a user-space kernel | 400–900 ms (warm pool: ~40 ms) | Docker plus gVisor runtime | **Default** (`gvisor`) where available |
| Firecracker microVM | Hardware virtualisation | 150–300 ms | KVM | Optional (`firecracker`) for multi-tenant hosting |
| WebAssembly (Pyodide/wasmtime) | Strong, no syscalls | fast | none | Not now: native wheels (numpy, pandas, lxml) are unreliable; revisit (§23) |

`RUNNER_ISOLATION` selects one. The runner reports the active level in every result;
verification records it, and promotion requires `docker` or stronger unless
`RUNNER_ALLOW_PROCESS_ISOLATION` is on (development only).

### 5.3 Runner service (new, `runner/`)

```
runner/
  Dockerfile.base          python:3.11-slim + ports SDK + runner entrypoint, non-root uid 10001
  entrypoint.py            reads one request on stdin, runs cases, writes results (protocol §5.3.2)
  ports/                   the Ports SDK (§5.4)
  service/
    main.py                FastAPI service: POST /v1/execute, POST /v1/test, GET /v1/health
    pools.py               warm container pools per image digest
    images.py              per-step image builds from lockfiles (§5.6)
    network.py             runner network and egress rules (§5.5)
  tests/
```

The service runs on the host (or as a container with access to the container runtime) and
is the only component that starts step containers. The backend and the Tool Service call
it over HTTP (`RUNNER_URL`, default `http://localhost:9100`) with a shared secret
(`RUNNER_TOKEN`).

#### 5.3.1 API

`POST /v1/execute` — run one step once (run time):

```json
{
  "artifact": {"name": "compute_inspection", "version": 4,
               "source_sha256": "…", "image": "sha256:…"},
  "inputs": {"confirmation": {...}, "shipment": {...}},
  "gateway": {"url": "http://gateway:8100", "token": "<run token>"},
  "limits": {"timeout_ms": 20000, "memory_mb": 512, "cpu": 1.0, "output_bytes": 2000000},
  "trace_id": "…"
}
```

Response: `{"envelope": {...}, "provenance": "live", "isolation": "gvisor",
"ports_calls": [{"ref", "status", "ms"}], "stdout_tail": "…", "duration_ms": 183}`.

`POST /v1/test` — run a candidate module on a list of cases (synthesis, §10.5): same body
plus `"source"` (the candidate text, not yet an artifact) and `"cases": [{id, inputs}]`;
the gateway token's mode is `replay` or `copy`. Returns one result per case in the shape
`sandbox_runner.py` returns today (`raised`, `result`, `exception`, `traceback`,
`serialisable`, `stdout`), so the verifiers keep working (§10.5).

#### 5.3.2 Container protocol

The container gets one JSON request on stdin and writes one JSON result to stdout; stderr
carries case markers (`@@case <id>`) as today. `entrypoint.py` is a port of
`tool-service/app/synthesis/sandbox_runner.py`: it applies limits, imports the module,
calls `run(inputs, ports)` per case, checks JSON-serialisability, and reports. It must not
monkeypatch the network; the network namespace does the blocking (§5.5).

#### 5.3.3 Lifecycle and pools

- A container serves one step invocation (or one test request) and is destroyed. No
  state survives between invocations.
- Warm pools: `RUNNER_POOL_SIZE` (default 2) idle containers per hot image digest,
  pre-started and paused; a request takes one, writes the module into `/work` (tmpfs),
  unpauses, runs. Pools for images unused for `RUNNER_POOL_IDLE_SECONDS` (default 600) are
  drained.
- The module file is written read-only; `/work` is a 64 MB tmpfs; the root filesystem is
  read-only; `/tmp` is a 64 MB tmpfs.

#### 5.3.4 Limits

| Limit | Default | Setting |
|---|---|---|
| Wall clock | 20 s per invocation (step may raise to 120 s in its IR node) | `RUNNER_TIMEOUT_SECONDS` |
| Memory | 512 MB | `RUNNER_MEMORY_MB` |
| CPU | 1 core | `RUNNER_CPUS` |
| Processes | 32 | pids limit |
| Output | 2 MB | `RUNNER_OUTPUT_BYTES` |
| Port calls | from the grant | gateway |

Exceeding a limit kills the container and returns `timeout` or `limit_exceeded`
(`retryable: false` for memory and output, `true` for wall clock on reads only).

### 5.4 Ports SDK (`runner/ports/`)

#### 5.4.1 The contract of generated code

```python
from ports import Ports            # the only platform import a code step needs

def run(inputs: dict, ports: Ports) -> dict:
    """…"""
```

- `inputs` holds the step's declared inputs as Python objects (never JSON text).
- The function returns the envelope (`{"status": "success", "data": …}` or an error
  envelope), as today. The runner adds `source` and `provenance`.
- Credentials are never passed; `_secrets` disappears from the contract (I2).
- The old contract `run(**kwargs)` keeps working for existing artifacts during migration:
  the entrypoint calls `run(**inputs)` when the signature has no `ports` parameter, and
  such artifacts get no network at all (§19 phase 2).

#### 5.4.2 Port methods

```python
class Ports(Protocol):
    db: DataPort          # data steps' operations, never ad-hoc SQL
    api: ApiPort          # catalogued HTTP / MCP / SOAP operations
    files: FilesPort
    mail: MailPort
    queue: QueuePort
    web: WebPort          # allow-listed public web fetch
    clock: ClockPort      # now(), today(); deterministic in replay/copy modes
    random: RandomPort    # seeded per run in tests
    log: LogPort          # structured logs into the run's trace

class DataPort(Protocol):
    def call(self, ref: str, args: dict, *, item_key: str | None = None) -> Result: ...

class ApiPort(Protocol):
    def call(self, ref: str, args: dict, *, item_key: str | None = None) -> Result: ...
    def paginate(self, ref: str, args: dict, *, max_items: int) -> Iterator[dict]: ...

class FilesPort(Protocol):
    def read(self, ref: str, path: str) -> FileContent: ...
    def read_table(self, ref: str, path: str) -> list[dict]: ...
    def write(self, ref: str, path: str, content: bytes | str, *, if_absent: bool = False) -> Result: ...

class WebPort(Protocol):
    def fetch(self, url: str) -> WebPage: ...

class Result:                       # never raises for system errors
    ok: bool
    data: Any
    error_type: str | None
    message: str
    retryable: bool
```

Rules enforced by the SDK:

- `ref` must be in the step's grant; otherwise `Result(ok=False, error_type="not_permitted")`
  returned locally before any network call (the gateway checks again).
- A write (`effect` `write`/`external`, known from the grant's operation table shipped in
  the token) made more than once in one invocation without distinct `item_key`s raises
  `PortUsageError` (a programming error, so it fails verification rather than silently
  deduplicating).
- The SDK is synchronous (generated code stays simple); it uses `httpx.Client` to the
  gateway with the token and the remaining deadline.
- `clock.now()` returns the run's frozen "now" in `replay`, `copy` and `simulate` modes
  (the scenario's `as_of`, §11.2) and real time in `live`. Generated code must use it
  instead of `datetime.now()`; the verifier rejects direct calls to `datetime.now`,
  `date.today`, `time.time` and `random` (§10.5 V1).

#### 5.4.3 Typed stubs

For each code step, the code maker writes a stub module `ports_step.pyi` listing exactly
the step's operations as typed functions:

```python
# generated for step compute_inspection
class _O2C_DB:
    def fetch_shipment_context(self, args: FetchShipmentContextIn) -> Result[FetchShipmentContextOut]: ...
```

The generator sees these stubs in its prompt, and the verifier type-checks the candidate
against them with pyright (§10.5 V2). This catches calls to operations the step may not
use, wrong argument names and wrong field reads before any test runs.

#### 5.4.4 Provenance and recording hooks

The SDK records every call's `provenance` and returns the weakest to the entrypoint,
which puts it on the result (§4.7.3). In `record` mode nothing changes for the code; the
gateway does the recording.

### 5.5 Network

- Each container joins `runner-net`, an internal Docker network with no default route.
  Its only reachable address is the gateway server (`gateway:8100`), provided by a
  network alias; DNS inside the container resolves only that name (an embedded resolver
  with a single record).
- Egress firewall rules (`iptables`/`nftables` on the runner network bridge) drop
  everything except TCP to the gateway's address and port. A test opens sockets to
  public IPs, the host's IPs, the metadata address `169.254.169.254` and the Docker host
  gateway, and asserts all fail.
- The gateway server joins both `runner-net` and the host-side network; it is the only
  bridge.
- The public web is reached only through `ports.web` → gateway → egress proxy (§14.3).

### 5.6 Dependencies

- **Base image** contains Python 3.11, the ports SDK, `pydantic`, `python-dateutil`,
  `jsonschema`, and nothing else.
- A code step may declare `requirements` (package names with version ranges) in its spec.
  The code maker resolves them against the **vetted index** (`RUNNER_PACKAGE_INDEX`, a
  devpi/Artifactory proxy or a local wheelhouse) with `uv pip compile` into a lockfile
  with hashes.
- Allowed packages: the list in `runner/allowed_packages.toml` (name, version range,
  reason, reviewer), maintained by platform engineers. Packages that open sockets
  themselves are allowed only when their I/O is irrelevant (it is blocked anyway);
  packages with native code must have wheels on the index.
- The image for a lockfile is built once (`FROM runner-base`, `pip install --require-hashes`),
  tagged by the lockfile hash, and reused by every step with the same lockfile.
- Steps without `requirements` use the base image directly.
- The synthesis import policy (`tool-service/app/synthesis/policy.py`) changes from a
  fixed allow-list to: stdlib allow-list (as now) + the step's declared requirements +
  `ports`. `requests`, `httpx`, `urllib.request`, `socket`, `sqlalchemy`, database
  drivers and cloud SDKs stay forbidden in code steps, because I/O goes through ports.

### 5.7 Runner in each environment

| Environment | Runner | Gateway | Isolation |
|---|---|---|---|
| Developer machine | `runner` service via Docker Desktop | backend process (library) + `app.gateway.server` | `docker` (gVisor not on Docker Desktop for Windows/macOS) |
| Hosted platform (Linux) | `runner` service | `app.gateway.server` | `gvisor` |
| Deployment package (VM) | `runner` service in the package's compose file | the worker's gateway server | `gvisor` if installed by `run.sh`, else `docker` |
| Unit tests of the platform | in-process fake runner (`runner/testing.py`) | in-process gateway with fake adapters | `process` (test only) |

### 5.8 Failure scenarios (runner)

| Situation | Behaviour |
|---|---|
| Docker not available | Runner health is `unavailable`; prerequisites block runs that contain code steps (§12.8); planning prefers non-code step kinds (§9.1) and says why. |
| Image build fails (package missing from index) | The code maker gets `dependency_error` naming the package; the code generator is told the package is not available and must work without it. |
| Code hangs | Killed at the wall clock; `timeout`. |
| Code prints secrets | Impossible: it never receives any (I2). |
| Code tries to reach the internet | Connection refused by the network; code sees an `OSError`; verification fails with the exception. |
| Code returns non-serialisable data | `output_contract_error` from the entrypoint (as `serialisable: false` today). |
| Pool exhausted under load | Requests queue up to `RUNNER_QUEUE_SECONDS` (default 10), then a cold start; beyond `RUNNER_MAX_CONTAINERS` the request fails with `rate_limited`, `retryable: true`. |

---

## 6. Component C: System Catalog

### 6.1 Purpose

The catalog is what the planner, the compiler, the step makers and verification know
about each connected system. Everything a plan references must be in it (I3). It is built
by discovery through the gateway and kept fresh (§13).

### 6.2 Package layout (new)

```
backend/app/systems/
  __init__.py       public API (§6.9)
  models.py         tables (§15)
  discovery.py      runs adapter discovery, normalises into the catalog model
  sql_discovery.py  constraints, CHECK parsing, foreign keys, statistics, samples
  api_discovery.py  OpenAPI / GraphQL / MCP / WSDL normalisation
  file_discovery.py schema inference from sample files
  types.py          catalog types and their JSON Schema form (§8.2)
  linking.py        business systems → connections (§6.5)
  masking.py        PII classification and sample masking (§6.7)
  fingerprints.py   fingerprints and diffs (§6.8)
  copies.py         copy provisioning (§7.2)
  scenario_data.py  entities that satisfy scenario preconditions (§7.4); absorbs db_connections/scenario_data.py
```

### 6.3 Model

```mermaid
erDiagram
    SYSTEM ||--o{ ENTITY : has
    SYSTEM ||--o{ OPERATION : exposes
    ENTITY ||--o{ FIELD : has
    ENTITY ||--o{ RELATION : "from"
    FIELD ||--o| VALUE_DOMAIN : constrained_by
    ENTITY ||--o{ SAMPLE : sampled_as
    SYSTEM ||--o{ SYSTEM_LINK : "serves"
    OPERATION }o--o{ ENTITY : "reads/writes"
```

| Object | Key fields |
|---|---|
| **System** (`sys_systems`) | `connection` (one system per connection), `kind`, `label`, `description`, `fingerprint`, `discovered_at`, `discovery_status`, `stats{entities, operations}` |
| **Entity** (`sys_entities`) | `system`, `name` (`customer_order_lines`, `Shipment`), `kind` (`table`, `view`, `resource`, `file_pattern`, `message`, `tool_result`), `primary_key` (list), `unique_keys` (list of lists), `business_key` (list, chosen §6.4.1), `row_estimate`, `description` (comments, OpenAPI descriptions) |
| **Field** (`sys_fields`) | `entity`, `name`, `type` (catalog type, §8.2), `nullable`, `default`, `max_length`, `precision`, `scale`, `timezone` (`aware`, `naive`, `n/a`), `unit`, `pii` (§6.7), `description`, `domain` |
| **Value domain** (`sys_domains`) | `kind` (`enum`, `range`, `pattern`, `reference`), `values` (for enums: `["open","scheduled",…]`), `min`, `max`, `pattern`, `source` (`check_constraint`, `enum_type`, `openapi_enum`, `observed`) |
| **Relation** (`sys_relations`) | `from_entity`, `from_fields`, `to_entity`, `to_fields`, `kind` (`foreign_key`, `inferred`, `api_link`), `cardinality` |
| **Operation** | the gateway's `gateway_operations` row (one source of truth), joined by `ref` |
| **Sample** (`sys_samples`) | `entity`, `rows` (masked, at most `SYSTEMS_SAMPLE_ROWS`, default 20), `taken_at`, `query` used |
| **Statistics** (`sys_field_stats`) | `field`, `null_fraction`, `distinct_estimate`, `top_values` (masked, ≤ 20), `min`, `max` |
| **System link** (`sys_links`) | `business_system` (text from the process document or request, e.g. "ERP order management"), `connection`, `entities` (optional subset), `confidence`, `confirmed_by`, `confirmed_at` |

### 6.4 Discovery per adapter

#### 6.4.1 SQL

From the database's own metadata, never by guessing:

- Tables and views with comments (`information_schema`, `pg_catalog` / `sys.*` /
  `sqlite_master`), filtered by the connection's `allowed_tables` (today's field).
- Columns: type mapped to catalog types (Appendix A.1), nullability, default, length,
  precision, scale; PostgreSQL `timestamp` → `datetime` with `timezone: naive`,
  `timestamptz` → `aware` (this is what decides time handling, F6).
- Keys: primary keys, unique constraints and unique indexes, foreign keys.
- **CHECK constraints parsed into value domains** with `sqlglot`: `col IN ('a','b')` → enum;
  `col > 0`, `col BETWEEN …` → range; other expressions kept as text in `check_text`.
  PostgreSQL enum types → enum. For the O2C database this yields, for example,
  `customer_order_lines.line_status ∈ {open, scheduled, reserved, picked, packed, shipped,
  delivered, returned, invoiced, cancelled}`.
- Business key: the first of (a unique key whose column names end with `_no`, `_code`,
  `_number`, `_ref`) else the primary key; overridable on the system page.
- Statistics: `pg_stats`/`pg_class.reltuples` on PostgreSQL; `COUNT(*)` with a 2 s timeout
  elsewhere, else unknown.
- Samples: `SELECT … LIMIT n` ordered by primary key descending (recent rows), masked
  (§6.7).
- Views and stored procedures: views as read-only entities; procedures listed but not
  callable until a user registers an operation for one.

#### 6.4.2 OpenAPI / GraphQL / SOAP

- Each schema component becomes an entity (`resource`), each property a field; `enum`
  → value domain; `format: date-time` → `datetime` with `aware`; `format: date` → `date`.
- Each operation becomes a gateway operation (§4.6.2) linked to the entities it reads or
  writes (from request/response schema references).
- Response examples in the document are stored as samples flagged `source: document`.

#### 6.4.3 MCP

Tools become operations; input schemas give fields; output schemas come from
`outputSchema` or from recordings. Entities are created per distinct output object shape
(`tool_result` kind).

#### 6.4.4 Mail, queues, LDAP

Built-in entities (`MailMessage`, `QueueMessage{key, headers, value}`, LDAP object
classes from the schema subentry) plus message value schemas from a schema registry.

#### 6.4.5 Files

The user registers a **file pattern** (`/inbound/asn/*.csv`). Discovery reads up to 5
recent matching files, infers a schema (`pandas` for CSV/XLSX/Parquet with dtype
inference, `genson` for JSON), and records it as an entity of kind `file_pattern`. Types
inferred from files are marked `inferred: true`; the compiler treats inferred types as
checked only after the user confirms them on the system page or a recording confirms them
over ≥ 20 files.

### 6.5 Linking business systems to connections

The process document and the request name systems ("ERP order management", "core finance
ERP"). The linker decides which connection serves each.

1. **Collect names:** from the process document (systems section, `data_entities` with
   their system, the ontology instance's `System` entities), the requirement ledger, and
   the request text.
2. **Candidates per name**, each scored 0–1:
   - exact or alias match with a connection's `label`/`description` (0.9);
   - the system's data entities (from the process document) overlap the connection's
     entities by name, using normalised singular snake case and synonyms from the
     industry pack (`overlap = |matched| / |named|`, weight 0.6);
   - embedding similarity of the name + entity names with the connection's description +
     entity names (`mistral-embed`, weight 0.3);
   - an existing confirmed link for this workspace (1.0).
3. **Decide:** score ≥ `SYSTEMS_LINK_AUTO` (default 0.85) and a margin ≥ 0.15 over the next
   candidate → linked automatically, shown at plan review. Otherwise the build asks the
   user (the existing prerequisite question, now listing candidate connections first,
   §9.1 rule K0). Unattended builds (`BUILD_UNATTENDED` policy) use the best candidate
   only above 0.85; below that they stop with a clear reason (I10).
4. **Store** the link (`sys_links`) with who confirmed it. Later builds reuse it.

This replaces the free-text classification that turned "ERP order management" into a
credential named `ERP_DB_CONNECTION_STRING` (F2). `build_prereqs/analysis.py` is changed
to produce `database`/`integration` items **only** for names the linker could not link,
and `apply.py` takes linked systems straight from `sys_links`.

### 6.6 Access check at link time

When a link is made, the linker compares what the plan needs (reads and writes per
entity, from the IR's effects, §8.6) with the connection's `access`. A write on a
`read_only` connection is reported immediately at plan review ("The plan writes
customer_receipts, customer_returns, shipment_errors, shipments, customer_order_lines on
O2C_DB, which is read-only. Make it read-write, choose another connection, or remove the
writes."), not discovered later as a silent fallback (F7).

### 6.7 PII and masking

- Classification per field: by name patterns (`email`, `phone`, `iban`, `ssn`, `dob`,
  `address`, `name` with entity context), by value patterns in samples (email regex,
  Luhn for card numbers, IBAN checksum), and by OpenAPI `format: email`. Result:
  `pii: none|contact|identity|financial|health|secret`.
- Samples and statistics are stored masked for `pii != none`: `contact` → partial
  (`j***@example.com`), `identity`/`financial`/`health` → hashed with a per-workspace salt,
  `secret` → dropped.
- Prompts to models receive only masked samples (§3.2).
- Users can correct the classification on the system page; corrections are kept across
  rediscovery.

### 6.8 Fingerprints

- `fingerprint(entity)` = sha256 of the canonical JSON of its fields (name, type,
  nullability, domain) and keys; `fingerprint(operation)` = sha256 of its schemas, effect
  and definition; `fingerprint(system)` = sha256 of the sorted entity and operation
  fingerprints.
- Workflow versions pin the fingerprints of every entity and operation they use (§12.5).
- A diff between two discoveries lists added, removed and changed entities, fields,
  domains and operations, each classified `compatible` (added nullable field, added enum
  value read only, widened length) or `breaking` (removed or renamed field, type change,
  removed enum value that a plan writes, narrowed length) (§13.2).

### 6.9 API for the planner and makers

```python
systems.linked(workspace, names: list[str]) -> list[Link]
systems.entities(connection, names: list[str] | None = None) -> list[EntityInfo]
systems.entity(connection, name) -> EntityInfo                       # fields, keys, domains, relations
systems.domain(connection, entity, field) -> DomainInfo | None
systems.operations(connection, *, entity: str | None = None, effect: str | None = None) -> list[OperationInfo]
systems.describe_for_prompt(connection, entities, *, budget_chars) -> str   # masked, compact, deterministic order
systems.find_rows(connection, precondition: Precondition, *, limit) -> list[dict]   # §7.4
systems.fingerprints(refs: list[str]) -> dict[str, str]
```

`describe_for_prompt` replaces the ad-hoc schema text that `store.describe` builds for
`database_layer.py` today; it lists entities first that the plan names (as
`tables_first` does today), includes domains and keys, and never exceeds the budget.

### 6.10 Failure scenarios (catalog)

| Situation | Behaviour |
|---|---|
| Discovery fails (no permission on `information_schema`) | System `discovery_status = failed` with the driver message (redacted); the planner cannot use the system; plan review shows why. |
| Very large schema (thousands of tables) | `allowed_tables` or a schema filter is required above `SYSTEMS_MAX_ENTITIES` (default 500); discovery lists names only and fetches details on demand for entities a plan names. |
| API without any description | Operations by example (§4.6.2) before the planner can use it. |
| CHECK constraint too complex to parse | Kept as `check_text`; the compiler cannot check constants against it and records an `unchecked` note (fails closed only for writes of that field: the write step must be verified on a copy, §11). |
| Two connections serve the same business system (read-only and read-write) | The linker links both; reads use the read-only one, writes the read-write one; the IR records which (§8.6). |

---

## 7. Component D: Test data, recording and replay

### 7.1 Principle

Tests run against **real structure and real values**: a copy of the system's data, or a
replay of real traffic. A model never writes the data a test compares against (I4).

| System kind | Preferred test source | Fallback | Last resort (blocks promotion, I10) |
|---|---|---|---|
| SQL database | A copy (§7.2.1) | Simulate mode on a non-production connection | Simulate on production with `VERIFY_READ_PRODUCTION` |
| HTTP API with sandbox account | Record against the sandbox, replay | Record reads against production, simulate writes | None |
| HTTP API, production only | Record reads (read-only operations), simulate writes | — | — |
| MCP / Mistral connector | Record reads, simulate writes | — | — |
| Files | A copy of the folder (files listed by pattern, copied to the document store) | Record reads | — |
| Mail | Simulate sends; IMAP reads recorded | — | — |
| Queues | Simulate publishes; consumed messages recorded | — | — |

### 7.2 Copies

#### 7.2.1 SQL copy strategies

| Strategy | Engines | How | When |
|---|---|---|---|
| `template_clone` | PostgreSQL | `CREATE DATABASE copy_<id> TEMPLATE <snapshot_db>` on a platform-owned PostgreSQL server; the snapshot database is loaded once per snapshot | Default for PostgreSQL |
| `container_snapshot` | PostgreSQL, MySQL, MariaDB, SQL Server | A container from the engine's official image, loaded from a snapshot dump (`pg_dump -Fc`, `mysqldump`, `bacpac`/`sqlpackage`), started from a pre-loaded volume snapshot for speed | When the platform has Docker |
| `file_copy` | SQLite | Copy the database file | SQLite |
| `branch` | Neon, PlanetScale, Azure SQL (database copy), Aurora (fast clone) | The provider's branching API through a user-supplied management credential | Hosted databases that support it |
| `transaction` | any | Run the whole scenario inside one outer transaction on a staging database and roll back at the end | Last resort; only for workflows whose steps run in one process and one connection |
| `none` | — | — | No copy; verification uses simulate mode |

**Snapshots.** A snapshot is a point-in-time extract used to make copies quickly:

1. **Schema**: `pg_dump --schema-only` (or engine equivalent) of the allowed tables.
2. **Data subset**: for each table the workflow touches, select rows needed by the
   scenarios (§7.4) plus a random sample (`SYSTEMS_SNAPSHOT_ROWS`, default 2,000 per table),
   then close over foreign keys: add referenced parent rows recursively, and child rows
   of the selected parents for tables the workflow reads through relations. A cap
   (`SYSTEMS_SNAPSHOT_MAX_ROWS`, default 200,000) stops runaway closure; hitting it is
   reported.
3. **Masking**: PII fields replaced consistently (same input → same output within a
   snapshot, so joins still work) using the masking rules of §6.7; business keys are not
   masked unless PII.
4. **Sequences** set past the maximum ids.
5. Stored as a dump file in the platform's object store with a manifest
   (`tables, row_counts, taken_at, source_fingerprint, masking_version`).

Snapshots are refreshed on demand, when the source fingerprint changes (§13), or every
`SYSTEMS_SNAPSHOT_MAX_AGE_DAYS` (default 7). Demo and test databases may use the full
database as the snapshot (`subset: false`) — the O2C demo database is small enough.

**Copies** are made from a snapshot per verification run (or per scenario when scenarios
write conflicting data; §11.2) and dropped after the run (`SYSTEMS_COPY_TTL_MINUTES`,
default 60, as a backstop). A copy is a new `copy_id` the gateway maps to a connection
URL on the platform's copy server; the user's database is never written.

#### 7.2.2 Folder copies

Files matching the step's patterns are copied into a scratch prefix of the document
store; the files adapter in `copy` mode maps the connection root to that prefix.

### 7.3 Recordings

#### 7.3.1 Format

One recording = one canonical request and its response:

```json
{
  "id": "rec_01JF…",
  "set": "erp_api@2026-12-20",
  "op_ref": "ERP_API.getShipment",
  "op_fingerprint": "…",
  "request": {"canonical": {"path": {"id": "SH-700093"}}, "digest": "sha256:…"},
  "response": {"status": 200, "data": {...}, "headers": {"content-type": "application/json"}},
  "effect": "read",
  "recorded_at": "2026-12-20T10:12:03Z",
  "environment": "production",
  "masked": true
}
```

Stored in `gateway_recordings` (metadata) with bodies in the object store when larger than
64 KB.

#### 7.3.2 Canonicalisation and matching

- The adapter's `canonical_request` produces a dict with sorted keys, volatile fields
  removed (request ids, timestamps the caller adds, auth headers, pagination tokens
  replaced by page numbers), and numbers normalised.
- Replay looks up `(op_ref, digest)` in the run's recording set; if missing, it tries
  **lenient matching** declared per operation (`match_on: ["path.id"]`), then returns
  `replay_miss` naming the request. A miss fails the test with fault `test_data` (not
  `code`), so the repair loop does not rewrite correct code (§10.6).
- Writes in replay: a recording of the same canonical write returns its recorded
  response; otherwise `simulate` produces the result.

#### 7.3.3 Making recordings

- **During discovery**: for each read operation with no required inputs, or with inputs
  satisfiable from samples (an id field filled with a sampled id), one call in `record`
  mode, if the connection allows recording.
- **During scenario preparation** (§11.2): every read a scenario will need, discovered by
  running the workflow once in `record` mode against `staging`/`sandbox` connections or
  read-only against production with writes simulated.
- **By hand**: the connection page's "Try operation" records its call when the user ticks
  "keep as test data".
- Output schemas for operations without one are inferred from ≥ 3 recordings with
  `genson`, and marked `inferred` until confirmed.
- Masking (§6.7) is applied before storage; secrets in headers are never stored.

#### 7.3.4 Expiry

A recording set is tied to operation fingerprints. When an operation's fingerprint
changes, its recordings are marked stale and are not used; verification re-records or
reports `copy_unavailable`.

### 7.4 Finding real data for scenarios

A scenario states **preconditions** on the data instead of inventing records:

```json
{
  "scenario": "clean_customer_delivery",
  "preconditions": [
    {"entity": "shipments", "where": {"shipment_status": {"in": ["departed", "in_transit"]},
                                      "transport_arrangement": {"eq": "ship_to_customer"}},
     "not_exists": {"entity": "customer_receipts", "on": {"shipment_id": "shipment_id"}},
     "bind": "shipment"}
  ]
}
```

`systems.find_rows` compiles preconditions to a parameterised query on the copy (or a
replayable read through the gateway for APIs), picks rows deterministically (ordered by
business key, seeded by the scenario id), and binds them. Run inputs are then built from
bound rows (the same way the hand-written query in
`test_assets/run_inputs/o2c_receive_verify_inputs.sql` builds them), with every value's
type coming from the catalog (F5 cannot happen: `line_no` is whatever type the IR says,
and the IR's type for it comes from `customer_order_lines.line_no`).

When no row satisfies a precondition, the scenario **creates** the needed rows on the copy
using the entity's insert operation with values drawn from value domains and samples,
recorded as part of the scenario's setup (copy mode only; never on a real system).

---

## 8. Component E: Typed workflow graph and compiler

### 8.1 Why a separate IR

Today the planner writes a `WorkflowDefinition` (steps, `next_steps`, argument templates
such as `"{{step_parse_output.confirmations}}"`) and validation checks its structure
(`workflow_engine/validation.py`). Types live in per-step schemas (the data contract,
`DataContractLayer`) and are reconciled at run time by coercion (`_coerce`,
`_unwrapped_arguments`, `_as_data`, lenient JSON parsing of prose). Mismatches surface as
run-time errors (F3–F6). The IR makes the graph typed and checkable **before** anything
is built, and the `WorkflowDefinition` becomes a lowering target only.

### 8.2 Type system

Types are JSON Schema (draft 2020-12) restricted to a checkable subset, plus references
to catalog fields.

| Catalog type | JSON Schema | Python value at run time | Notes |
|---|---|---|---|
| `string` | `{"type": "string"}` | `str` | `maxLength` from the field |
| `text` | `{"type": "string", "x-text": true}` | `str` | Free text written by a model or person; never compared for equality in tests (§11.4) |
| `integer` | `{"type": "integer"}` | `int` | |
| `decimal(p,s)` | `{"type": "string", "format": "decimal", "x-precision": p, "x-scale": s}` | `decimal.Decimal` in code; JSON string on the wire | Money and quantities with scale; never float (Appendix A.1) |
| `number` | `{"type": "number"}` | `float` | Only for genuinely approximate values |
| `boolean` | `{"type": "boolean"}` | `bool` | |
| `date` | `{"type": "string", "format": "date"}` | `str` (ISO) | |
| `datetime_aware` | `{"type": "string", "format": "date-time"}` | `str` ISO 8601 with offset (`Z` or `+05:30`) | |
| `datetime_naive` | `{"type": "string", "format": "x-local-date-time", "x-timezone": "<IANA zone>"}` | `str` ISO without offset | The zone is the connection's configured zone (`config.timezone`, default the database server's `timezone` setting); conversions are explicit nodes (§8.3) |
| `enum(domain)` | `{"type": "string", "enum": [...]}` | `str` | Values from the catalog domain |
| `ref(entity)` | `{"$ref": "catalog:O2C_DB/shipments"}` | `dict` | Expanded at compile time to the entity's fields |
| `list(T)` | `{"type": "array", "items": T}` | `list` | |
| `object` | `{"type": "object", "properties": …, "required": …, "additionalProperties": false}` | `dict` | Closed by default |
| `file` | `{"type": "object", "x-file": true}` | `{"$file": "doc://…"}` | Large content by reference (§4.6.4) |

A field type written as `catalog:O2C_DB/customer_order_lines.line_no` resolves to the
catalog field's type (`integer`). Data-contract records (`DataContractLayer`) are written
with such references wherever a field corresponds to a system field, so the contract and
the database cannot disagree (F5).

### 8.3 Coercions

The compiler inserts a coercion only when it is lossless and unambiguous; everything else
is a diagnostic.

| From | To | Allowed implicitly | Rule |
|---|---|---|---|
| `integer` | `string` | yes | `str(n)` |
| `string` matching `^-?\d+$` | `integer` | yes, at run-input boundaries only | Run inputs typed by people; inside the graph a mismatch is an error |
| `integer` | `decimal` | yes | |
| `decimal` | `number` | no | Explicit `to_number` node with a stated reason |
| `datetime_aware` | `datetime_naive(zone)` | no | Explicit `to_zone(zone)` node |
| `datetime_naive(zone)` | `datetime_aware` | no | Explicit `assume_zone(zone)` node |
| `date` | `datetime_*` | no | Explicit node with the time of day |
| `enum(A)` | `enum(B)` | yes when A ⊆ B | Else an explicit `map_values` node with a table |
| `object` | `string` (JSON text) | no | Only into a parameter declared `json_text` (SQL `json_params`) — done by the gateway, not by steps |
| `string` (JSON text) | `object` | never | Outputs are objects; text that holds JSON is a bug in the producer |
| `list(T)` with one element | `T` | no | Explicit `single` node that errors on 0 or >1 |

### 8.4 Checks

The compiler (`backend/app/workflow_ir/check.py`) runs these checks; each failure is a
diagnostic with a code, the node and port, a message, and a suggested fix.

| Code | Check |
|---|---|
| **C1** | Every input port of every node is connected to an output port, a run input, a constant or a declared default. |
| **C2** | Every edge's source type is assignable to its target type (identical, or an allowed coercion from §8.3). Object types are compared structurally: every required target property is present in the source with an assignable type; extra source properties are dropped by an explicit projection the compiler inserts and reports. |
| **C3** | Every reference to a system object (connection, entity, field, operation) exists in the catalog and is `active` (I3). |
| **C4** | Every constant compared with, or written to, a field with a value domain is in the domain (`'delivered'` ∈ `line_status`). Every constant in a decision table output that is written to a field is in its domain. |
| **C5** | No cycles except through declared loop nodes; every node is reachable; every terminal output is produced on every path or declared optional. |
| **C6** | A node reading a possibly truncated result (paginated read, `max_rows`) declares what happens on truncation: `fail`, `process_partial` (with a flag downstream) or `page_all` (within limits). |
| **C7** | Nullable values reaching non-nullable ports go through an explicit `default`, `require` (fails the run with a named error) or a branch. |
| **C8** | Every `decision` node's outcomes are exhaustive (§9.6) and every outcome edge exists. |
| **C9** | Effects: see §8.6. |
| **C10** | Every run input has a catalog-derived or explicitly declared type, an example value, and (when it identifies a record) a lookup that proves the example exists in the copy (§7.4). |
| **C11** | Every `code` node declares the ports it uses; they are a subset of its grant; the grant is a subset of the operations of the linked connections. |
| **C12** | Every `agent` node has a structured output schema when any downstream node reads a field of its output; free-text outputs are typed `text` and may only flow into `text` ports. |

### 8.5 IR format

`backend/app/workflow_ir/model.py` (Pydantic, version `ir_version: 1`):

```python
class Port(BaseModel):
    name: str
    type: dict                           # JSON Schema subset, catalog refs allowed
    required: bool = True

class Node(BaseModel):
    id: str                              # snake_case, unique
    kind: Literal["data", "api", "action", "transform", "decision", "code",
                  "agent", "human_review", "condition", "loop", "subflow"]
    label: str
    purpose: str                         # one sentence, from decomposition
    inputs: list[Port]
    outputs: list[Port]
    uses: list[str] = []                 # operation refs (data/api/action/code/agent)
    effects: list[EffectDecl] = []       # declared writes (§8.6)
    config: dict = {}                    # kind-specific, filled by the maker (§9)
    process_refs: list[str] = []         # [stage:…], [control:…] … from process knowledge
    requirement_refs: list[str] = []     # req:… from the ledger
    timeout_ms: int | None = None
    retry: RetryPolicy | None = None

class Edge(BaseModel):
    source: str                          # "node_id.port" or "input.name"
    target: str                          # "node_id.port" or "output.name"
    when: str | None = None              # outcome name for decision/condition edges
    masked: bool = True                  # §4.9.3

class WorkflowIR(BaseModel):
    ir_version: Literal[1] = 1
    name: str
    inputs: list[Port]
    outputs: list[Port]
    nodes: list[Node]
    edges: list[Edge]
    systems: list[SystemUse]             # connection, entities, access needed
    scenarios: list[ScenarioRef] = []
    fingerprints: dict[str, str] = {}    # pinned at verification (§12.5)
```

Stored on the workflow as `workflow_definitions.ir_json` (new column) and per version in
`workflow_versions` (existing table, new column `ir_json`).

### 8.6 Effects analysis

Each node declares `effects`: `{"connection", "entity", "action": insert|update|delete|
upsert|send|publish|put, "business_key": [...], "operation": ref}`. The compiler derives
effects for data steps from the SQL (`sqlglot`) and for API/action steps from the
operation, and checks the declaration matches.

| Rule | Check |
|---|---|
| **E1** | Every effect's connection is `read_write`, else a plan-review blocker naming the connection and entities (F7). |
| **E2** | Every writing operation is `natural`, `keyed`, or `ledger` with a `probe`; `none` requires a preceding `human_review` node on every path or an explicit approval recorded at plan review. |
| **E3** | Every `external` effect (mail, queue publish, irreversible API call) is preceded by a `human_review` node, or is listed in the plan-review "automatic actions" list the user approved. |
| **E4** | Two nodes that write the same entity and business key on the same path are ordered by edges (no parallel group contains both). |
| **E5** | When a path contains writes to more than one connection, each write after the first has a compensation operation or the plan records the user's acceptance of partial completion (§12.3). |
| **E6** | Writes inside a loop declare an `item_key` expression (§4.11). |
| **E7** | A node with effects is never inside a `condition` branch that the dry run cannot reach with any scenario (verification coverage, §11.3). |

### 8.7 Where the IR comes from

The existing planner layers produce it; they are changed, not replaced:

| Layer (today) | Change |
|---|---|
| `GoalDecompositionLayer` | Unchanged; capabilities become nodes. |
| `ExecutionModeLayer` | Replaced by `step_kind.select` (§9.1) for kinds it can decide; the model is asked only for nodes the rules leave open (`agent` vs `code` for judgement-free text processing, for example). |
| `DataContractLayer` | Writes records with catalog references (§8.2); its prompt gets `systems.describe_for_prompt` for linked systems. |
| `BuildPrerequisitesLayer` | Uses the linker (§6.5) before asking anything; asks only for unlinked names, missing access and missing credentials. |
| `DatabaseContractLayer` | Absorbed into the compiler: records' fields are catalog references, so no separate alignment is needed. |
| `PlanTopologyLayer` | Emits IR nodes and edges instead of `WorkflowDefinition` steps. |
| `ScenarioBlueprintLayer` | Emits scenarios with preconditions and expected outcomes (§11.1), not invented records. |
| new `IRCompileLayer` (after `ScenarioBlueprintLayer`, before `PlanReviewLayer`) | Runs §8.4 and §8.6; diagnostics go back to the layer at fault through the existing `plan_control`/`issue_owners` routing; blockers are shown at plan review. |
| `StepTopologyLayer`, `DataFlowLayer` | Replaced by lowering (§8.8): argument templates are generated from edges, not decided by a model. |
| `InputSchemaLayer` | Run inputs come from IR inputs with catalog types and examples from real rows (C10). |

### 8.8 Lowering to `WorkflowDefinition`

`backend/app/workflow_ir/lower.py` produces the executable definition the engine and the
compiler already understand, so the worker, the builder and the packager keep working.

- Each node → one `WorkflowStep` with `type` mapped: `data`/`api`/`action` → `tool` with
  `tool_name` = the operation ref and `config.gateway: true`; `transform`/`decision` →
  `transform` with `config.expression_program` (§9.5); `code` → `tool` with the code
  artifact; `agent` → `agent`; `human_review` → `human_review`; `condition` → `condition`.
- Arguments: for each input port, the template is the exact reference
  `{{step_<source>_output.<port path>}}` or `{{<run input>}}`; the type is carried in
  `config.param_types` so `_coerce` never guesses.
- Grants (§4.9.1) are created and stored with the version.
- Parallel groups are derived from the graph (independent nodes with no shared effects,
  E4), not chosen by a model.

### 8.9 Engine change: outputs are objects

`engine.py` stores dict outputs as JSON text (`run.variables[f"step_{id}_output"] =
json.dumps(result.output)`). A whole-value reference (`{{step_x_output}}`) therefore
passes text, and any consumer that digs into it must parse it (F3). Change:

1. Store the object: `run.variables[key] = result.output` for dicts and lists.
2. Where a string is genuinely wanted (string interpolation inside a longer template,
   agent prompt text), `substitute_double_brackets` already `json.dumps` non-strings; keep
   that.
3. `_lookup`/`_as_data` keep accepting text for old executions and agent prose.
4. Mistral-hosted runs: the compiled module's state is JSON-serialised by Temporal anyway;
   the shell passes objects through `run_step` unchanged.
5. Tests: every step kind's output reaches a `data` step parameter, a `code` step input,
   an agent prompt and a condition as the right Python type.

This is the general fix for the class of failure patched locally in `queries._dig`.

---

## 9. Component F: Step kinds and how each is made

### 9.1 Choosing the kind (`backend/app/step_makers/kind.py`, deterministic)

Inputs: the node's purpose and requirement refs, its inputs and outputs, the systems it
touches (from the data contract and links), the operations available in the catalog, and
the process stage's rules. Output: one kind and a reason. Rules are evaluated in order;
the first that applies wins.

| # | Rule | Kind |
|---|---|---|
| K0 | The node touches a business system with no linked connection | **blocked**: ask the user to link or connect it (prerequisites), never code with a credential |
| K1 | A person must approve, correct or decide (process control with a human owner, `none`-idempotent write, `external` effect without automatic approval) | `human_review` (inserted before the effect) |
| K2 | The node reads or writes SQL entities, and its inputs/outputs are records of those entities or derivable by SQL from them | `data` |
| K3 | The node calls one catalogued API/MCP/SOAP operation (or a fixed short sequence on one connection) and maps fields | `api` |
| K4 | The node sends mail, publishes a message, writes or moves a file | `action` |
| K5 | The node chooses one of a finite set of outcomes from field values by rules in the process document (thresholds, codes, eligibility) | `decision` |
| K6 | The node computes new fields from its inputs with arithmetic, string, date and collection functions expressible in the expression language (§9.5) | `transform` |
| K7 | The node needs judgement, reading unstructured text, writing prose, or choosing tools dynamically | `agent` |
| K8 | Anything else deterministic (parsing a file format, a non-trivial algorithm, a library such as `pandas`, `numpy`, `lxml`) | `code` |

The model is consulted only when K5/K6 vs K8 is unclear (is the computation expressible?);
then the expression maker tries first and falls back to `code` only if it cannot express
the node within its validation (§9.5.4). Every choice and reason is shown at plan review.

### 9.2 `data` steps (SQL)

The current `DatabaseQueryLayer` becomes `step_makers/data.py`, with these changes.

#### 9.2.1 Inputs to the SQL writer

- The node's input and output types with catalog references.
- `systems.describe_for_prompt` for the linked connection, entities first (keys, domains,
  relations, masked samples).
- The process stage's rules (as today).
- Binding rules: the new rule in `database_layer._SYSTEM` (lists of objects as JSON text,
  `jsonb_array_elements(CAST(:p AS jsonb))`), extended per dialect: MySQL `JSON_TABLE`,
  SQL Server `OPENJSON`, SQLite `json_each`.

#### 9.2.2 Output shape

As today (`output_path`, `returns`), plus `output_schema` = the node's output port types,
so `queries.output_problems` is checked against catalog types.

#### 9.2.3 Verification of a read statement

1. Parse with `sqlglot` in the connection's dialect; reject anything but one `SELECT` (CTEs
   allowed).
2. Resolve every table and column against the catalog (fails fast with the name and the
   closest matches; replaces running it with empty parameters to discover typos).
3. Check every parameter's use: compared with a field → the parameter's type must be
   assignable to the field's type; JSON params used only inside JSON functions.
4. Run on the copy with parameter values bound from the scenarios' run inputs (§7.4) and
   with `queries.sample_inputs` values; every run must return rows shaped like the output
   type. A run that returns no rows for a scenario that expects rows fails with the
   scenario and parameters named.
5. Run `EXPLAIN` on the copy; a sequential scan on a table whose estimate exceeds
   `DATA_STEP_SEQSCAN_ROWS` (default 1,000,000) is a warning shown at review.

#### 9.2.4 Write sets

A write node may need several statements in one transaction (Receive and verify writes a
receipt, returns, a claim, status updates and events). A write set is:

```json
{
  "statements": [
    {"id": "receipt", "sql": "INSERT INTO customer_receipts (...) VALUES (...) RETURNING receipt_id",
     "params": {...}, "for_each": null},
    {"id": "returns", "sql": "INSERT INTO customer_returns (...) SELECT ... FROM jsonb_to_recordset(CAST(:rejected AS jsonb)) AS r(...)",
     "params": {...}},
    {"id": "lines", "sql": "UPDATE customer_order_lines SET line_status = CASE ... END WHERE ...",
     "params": {...}}
  ],
  "returns": {"receipt_id": "receipt.receipt_id"}
}
```

Rules:

- Statements run in order in one transaction; later statements may reference earlier
  `RETURNING` values as `:receipt.receipt_id`.
- No statement may be a read; reads belong in a preceding `data` read node (keeps
  writes idempotency-checkable).
- At most `DATA_WRITE_SET_MAX_STATEMENTS` (default 12).
- Set-based statements over JSON parameters are preferred to `for_each`; `for_each` is
  allowed for engines without JSON table functions, and runs the statement once per item
  inside the same transaction.
- The probe (§4.11) is generated with the write set: a read that checks the first
  statement's business key (`SELECT 1 FROM customer_receipts WHERE shipment_id = :id`).
- Verification on a copy: run the write set for each scenario and compare the database
  diff with the scenario's expected effects (§11.4); run it twice with the same key and
  assert the second run changes nothing (idempotency test).

### 9.3 `api` steps (declarative calls)

An `api` step calls one operation (or a fixed sequence on one connection) and maps fields.
No code is generated.

```json
{
  "operation": "ERP_API.createReturn",
  "request": {
    "body.orderId": "inputs.line.order_no",
    "body.lineNumber": "inputs.line.line_no",
    "body.quantity": "inputs.line.rejected_qty",
    "body.reason": "map(inputs.line.reject_reason, {'damaged': 'DMG', 'wrong_item': 'WRG'})"
  },
  "response": {
    "return_id": "response.data.id",
    "status": "response.data.status"
  },
  "pagination": null,
  "on_error": {"not_found": "fail", "conflict": "treat_as_success_if_probe"}
}
```

- Mapping values are expressions in the expression language (§9.5) over `inputs` and
  `response`.
- The maker (`step_makers/api.py`) asks a model to choose the operation from the
  catalogued candidates (filtered by entity and effect) and to write the mapping; the
  compiler type-checks every mapping expression against the operation's schemas.
- Verification: replay with recordings for reads; simulate for writes (asserting the
  rendered request against the scenario's expectations); copy mode is not available for
  APIs unless a sandbox connection exists.
- GraphQL: the mapping also fixes the selection set to the fields the response mapping
  reads.

### 9.4 `action` steps

Gateway built-ins (`mail.send`, `queue.publish`, `files.write`, `files.move`) with a
mapping like `api` steps. Mail bodies that need prose are produced by an `agent` node
upstream and typed `text`; the action only places them.

### 9.5 `transform` steps and the expression language

#### 9.5.1 Choice

**CEL** (Common Expression Language) via `cel-python`, extended with platform functions.
Reasons: non-Turing-complete, side-effect free, typed, with a checker; well specified;
already used for policy languages; small surface a model writes reliably (§24 D5).

#### 9.5.2 Platform functions (all pure, all typed)

Collections: `map`, `filter`, `all`, `exists`, `size`, `sum`, `min`, `max`, `sort_by`,
`group_by`, `distinct`, `first`, `index_by`, `zip`, `flatten`.
Numbers: `decimal(x)`, `round(x, places, mode)` (`half_even`, `half_up`), `abs`, `clamp`.
Text: `lower`, `upper`, `trim`, `matches`, `replace`, `split`, `join`, `format(template,
args)`, `pad_left`.
Dates: `date(s)`, `datetime(s)`, `to_zone(dt, zone)`, `assume_zone(naive, zone)`,
`days_between`, `add_days`, `business_days_between(a, b, calendar)`, `date_part`.
Values: `coalesce`, `default`, `map_values(x, table)`, `require(x, message)`.

#### 9.5.3 Transform definition

```json
{
  "outputs": {
    "inspection_result": "lines.all(l, l.rejected_qty == 0) ? 'accepted' : lines.all(l, l.accepted_qty == 0) ? 'rejected' : 'partial'",
    "on_time": "date(confirmation.delivered_at) <= shipment.promise_date",
    "claim_amount": "sum(lines.filter(l, l.reject_reason == 'damaged').map(l, decimal(l.rejected_qty) * order_lines[l.order_no + '/' + string(l.line_no)].unit_price))"
  }
}
```

#### 9.5.4 Making and verifying

- The maker asks a model for one expression per output port, given input types, output
  types, the process rules and the function list.
- Each expression is parsed and type-checked against the input types (the CEL checker with
  the platform's type environment); type errors go back once with the checker's message.
- Each expression is evaluated on every scenario's inputs (computed from upstream nodes on
  the copy, §11.2). The expected outputs are **not** written by the model: for `decision`
  outputs they come from the decision table (§9.6); for derived values they come from
  the scenario's approved expectations (§11.1) where the user fixed them, else the
  expression's result is shown at review for confirmation (I4: approved).
- If the model cannot express an output after two attempts, the node becomes `code`.

The existing `expression_sandbox.py` stays for `condition` steps and old transforms.

### 9.6 `decision` steps (decision tables)

Decisions in the process document (reason codes, approval thresholds, eligibility) become
tables, not code:

```json
{
  "hit_policy": "first",
  "inputs": ["shipment.shipment_status", "has_receipt", "times_ordered", "lines_match"],
  "rules": [
    {"when": ["@not_found", "-", "-", "-"],                    "then": {"decision": "rejected", "reason": "UNKNOWN_SHIPMENT"}},
    {"when": ["in(['planned','picking','packed','loaded'])", "-", "-", "-"], "then": {"decision": "rejected", "reason": "NOT_SHIPPED"}},
    {"when": ["in(['delivered','closed'])", "-", "-", "-"],    "then": {"decision": "rejected", "reason": "DUPLICATE_RECEIPT"}},
    {"when": ["-", "true", "-", "-"],                           "then": {"decision": "rejected", "reason": "DUPLICATE_RECEIPT"}},
    {"when": ["-", "-", "false", "-"],                          "then": {"decision": "rejected", "reason": "TIME_ORDER"}},
    {"when": ["-", "-", "-", "false"],                          "then": {"decision": "rejected", "reason": "QTY_MISMATCH"}},
    {"when": ["-", "-", "-", "-"],                              "then": {"decision": "recorded", "reason": null}}
  ]
}
```

- Cells are CEL predicates on the column's value (`-` = any).
- Hit policies: `first`, `unique` (exactly one rule must match), `collect` (all matching
  outputs, ordered).
- Checks at compile time: output values are in their domains (C4); with `unique`,
  overlapping rules are detected by evaluating every rule pair on the cartesian product of
  boundary values from the input domains; completeness: an `else` row or proof that the
  inputs' domains are covered (C8).
- The table is built by a model from the process document's decision and its outcome
  conditions, then shown at plan review as a table the user can edit. Scenario
  expectations for decisions are computed from the approved table (I4).

### 9.7 `code` steps

Generated Python for what nothing else expresses. Made by the Tool Service (§10) with the
new contract `run(inputs, ports)`, its declared ports and typed stubs, and run in the
runner (§5). A `code` step that reads or writes a system does so only through `ports`
with granted operations; it cannot run SQL text or call URLs.

### 9.8 `agent` steps

- Tools: generated from the step's grant. Each granted operation becomes a function tool
  named after the operation, with its input schema; the agent's calls go through
  `gateway.client.invoke` with the agent step's context (mode, grant, run). The current
  `query_database`/`describe_database` tools remain only for agents explicitly granted the
  SQL `query` built-in (read-only, never in a `code` step).
- Output: a structured output schema whenever any downstream node reads a field (C12),
  enforced through the existing `structured_output.py` path.
- Verification: model calls run live in verification (they are what is tested); tool
  calls go through the gateway in the verification's mode (copy/replay/simulate).
  Scenario expectations on agent outputs are limited to typed fields and decisions; text
  fields are checked by rubric (§11.4), not equality.

### 9.9 `human_review` steps

Unchanged in behaviour (`reviews.py`). New: the review shows the effects the following
nodes will cause (rendered from simulate mode), so the reviewer approves concrete writes.

---

## 10. Component G: Code generation pipeline

The Tool Service's G1–G10 pipeline stays; what goes in, what the code may do, and how it
is judged change.

### 10.1 Spec v3 (`backend/app/core/specs.py: CodeRequirement`, `tool-service/app/synthesis/spec.py`)

New and changed fields:

| Field | Change |
|---|---|
| `contract` | `"v3"`; selects `run(inputs, ports)` |
| `inputs_schema`, `output_schema` | From IR ports with catalog types expanded; closed objects |
| `ports` | List of granted operations with their schemas and effects; rendered as typed stubs (§5.4.3) |
| `requirements` | Python packages requested, resolved against the vetted index (§5.6) |
| `examples` | Only examples with provenance `computed`, `replayed` or `approved` (I4); each example has `provenance` |
| `recording_set`, `copy_snapshot` | The test data the runner's gateway token points at |
| `properties` | Property-based checks derived from the IR (§10.3.2) |
| `kind` | `pure` or `ported`; `http` is retired (HTTP goes through `ports.api`) |
| `secrets`, `http_fixtures`, `api_details` | Removed for v3 (I2, R2) |

### 10.2 Prompt changes (`tool-service/app/synthesis/prompts/`)

- `common.py`: the PRIME DIRECTIVE stays. `HTTP_RULES` is replaced by `PORT_RULES`: use
  only `ports.<x>.call(ref, …)` with the refs in the stubs; handle `Result.ok == False`
  with the matching error envelope; never embed records, lookup tables of business data or
  example values in the module; use `ports.clock` for time.
- `activity.py`: the activity profile adds the stubs, the IR node's process rules and the
  upstream/downstream record types.
- The import section is rendered from the new policy (§5.6).

### 10.3 Test plan (`tool-service/app/synthesis/testplan.py`)

#### 10.3.1 Case sources and provenance

| Source | Provenance | Expectation |
|---|---|---|
| Scenario slices computed by running upstream nodes on the copy (§11.2) | `computed` | `success`, compare typed fields of `expected` |
| Recorded port responses (replay) driving the code | `replayed` | `success` |
| Values the user approved at plan review (scenario expectations, decision tables) | `approved` | `success` |
| Schema-sampled inputs (`schema_cases`) | `synthetic` | `envelope` (no crash), as today |
| Missing-required inputs | `synthetic` | `error`, as today |
| Port failures injected (each granted operation returns each retryable and non-retryable error once) | `synthetic` | `error` envelope with a matching `error_type`, never a raise |
| Model-proposed inputs | `model` | `envelope` only; a model may propose inputs, never expected outputs (I4) |

`TestCase` gains `provenance`; the verifier refuses `expect = success` with `expected` set
when provenance is `model`.

#### 10.3.2 Properties

Derived from the IR and checked on every success case (and on `hypothesis`-generated
inputs within the input types, 200 examples, seeded):

- the output validates against the output type (closed object, catalog domains);
- outputs that are enums are in their domains;
- declared invariants from the process document, compiled to CEL (for example
  `accepted_qty + rejected_qty == shipped_qty` for every line; `claim_amount >= 0`);
- determinism: same inputs and same port responses → same output (run twice);
- no port call outside the grant; writes have distinct `item_key`s.

### 10.4 Generation

- **N-best:** `SYNTHESIS_CANDIDATES` (default 3) candidates per round with different
  temperatures/models from the `codegen` route; all go through verification; the first
  that passes every rung wins; ties go to the shortest module.
- **Reference implementation (oracle):** the existing oracle prompt (`prompts/oracle.py`)
  may still write an independent implementation; its outputs are used to cross-check
  candidates on synthetic inputs (disagreement → both inspected by the review model), but
  never as expected values for `success` cases.

### 10.5 Verification ladder (`tool-service/app/synthesis/verifiers.py`)

| Rung | Check | Fault class on failure |
|---|---|---|
| **V1 static** | ruff format and fix; AST policy (imports from §5.6, forbidden builtins and attributes as today); forbidden calls: `datetime.now`, `date.today`, `time.time`, `random.*`, `os.*`, `open`, `eval`; `run(inputs, ports)` signature | code |
| **V1b data-literal check** | No module-level or function-level literal collection with more than `SYNTHESIS_MAX_LITERAL_ITEMS` (default 8) elements of dicts, or more than 32 scalars, unless the spec declares it (a fixed code table from the process document, listed in `spec.constants`). No string or number literal equal to a value in the test cases' inputs or expected outputs, except values in catalog domains and declared constants. A module whose spec has ports but whose code never calls one fails. | code (with message "do not embed data; read it through ports") |
| **V2 types** | pyright `strict` against the typed stubs and input/output `TypedDict`s generated from the IR | code |
| **V3 import** | module imports in the runner | code |
| **V4 cases** | every case meets its expectation (computed/replayed/approved compared on typed fields) | code, or `test_data` on `replay_miss` |
| **V5 output** | success `data` validates against the output schema | code |
| **V6 negative** | missing required input and injected port failures → error envelopes | code |
| **V7 properties** | §10.3.2 on cases and `hypothesis` inputs | code |
| **V8 determinism** | two runs, same result | code |
| **V9 review** | a second model reads the code, the spec and the process rules and lists any rule not implemented or any data invented; a finding with severity `blocker` fails | code (repairable) or spec |

Fault classes stay as today (`code` → repair, `harness` → abort, `spec` → back to the
caller), with one addition: `test_data` (a replay miss, an empty copy result for a
precondition) → back to verification to fix the data, never to code repair.

### 10.6 Repair

The conversational repair loop stays. Changes: the repair prompt gets the failing rung's
structured report (case id, inputs, expected vs actual on the differing paths, port calls
made, the data-literal finding); repairs that remove a passing case's success are
rejected (regression inputs as today); at most `SYNTHESIS_REPAIR_ROUNDS` (default 3)
rounds per candidate.

### 10.7 Approval

Unchanged rule: code with `write`/`external` ports is held for a person
(`review_required`); pure code auto-approves when every rung passes and
`AUTO_APPROVE_DYNAMIC_TOOLS` is on. The approval page shows the stubs, the ports used and
the test results with provenance.

### 10.8 Budgets

Per code step: wall clock `SYNTHESIS_WALL_CLOCK_SECONDS` (as today), model tokens
`SYNTHESIS_TOKEN_BUDGET`, runner minutes `SYNTHESIS_RUNNER_SECONDS` (default 300). Exceeding
a budget ends synthesis with `spec` fault and the reason, and the planner may re-choose
the kind (for example `agent`) at plan review.

---

## 11. Component H: Whole-workflow verification

Today: `ScenarioDesignLayer` designs scenarios, `WorkflowDryRunLayer` runs them with
connectors and reviews stubbed and repairs failures, `ReadinessGateLayer` checks live what
was stubbed. This stays as the shape; the data and the expectations change, and promotion
becomes a gate.

### 11.1 Scenarios

```json
{
  "id": "partial_with_damage",
  "title": "Inter-unit delivery with transit damage",
  "source": "decision:damage_claim_needed=yes",
  "as_of": "2026-12-11T08:00:00",
  "preconditions": [ {"entity": "shipments", "where": {...}, "bind": "shipment"} ],
  "setup": [],
  "run_input": {"from": "template", "template": {...}, "bindings": {"shipment_no": "shipment.shipment_no"}},
  "expect": {
    "outputs": {"results[0].decision": "recorded",
                "results[0].reason_codes": ["ITEMS_REJECTED", "CARRIER_CLAIM"]},
    "decisions": {"validate.reason": null, "inspection.result": "partial"},
    "effects": [
      {"entity": "customer_receipts", "action": "insert", "count": 1,
       "where": {"shipment_id": "$shipment.shipment_id"}, "values": {"inspection_result": "partial"}},
      {"entity": "customer_returns", "action": "insert", "count": 1, "values": {"return_reason": "damaged", "return_qty": 3}},
      {"entity": "shipment_errors", "action": "insert", "count": 1, "values": {"error_type": "damaged", "claim_status": "open"}}
    ],
    "no_effects": ["invoices"],
    "reviews": [{"step": "review_rejected_items", "decision": "approved"}],
    "text": [{"path": "damage_notice", "rubric": "names the shipment, carrier, damaged items and claim amount"}]
  },
  "expect_provenance": {"outputs": "approved", "decisions": "computed", "effects": "approved"}
}
```

Where scenarios come from (`backend/app/verification/scenarios.py`, used by
`ScenarioBlueprintLayer` and `ScenarioDesignLayer`):

1. **Decision coverage**: one scenario per outcome of every decision table (§9.6), plus one
   per side of each numeric threshold in a rule cell, plus the typical case.
2. **Error coverage**: one scenario per process exception that the workflow handles (from
   the process document's exceptions), for example duplicate receipt, not shipped.
3. **Effect coverage**: every node with effects is reached by at least one scenario (E7).
4. **User scenarios**: scenarios the user adds at plan review or later from a failed run
   ("turn this run into a test").

A model drafts preconditions, run-input templates and text rubrics. Expected decisions
are computed from the approved decision tables. Expected effects and outputs that are not
computed are shown at plan review for approval. A scenario with any `model`-provenance
expectation that was not approved is not used for promotion (I4).

### 11.2 Environment per verification run (`backend/app/verification/environment.py`)

1. For each linked SQL connection: make a copy from its snapshot (§7.2). One copy per
   verification run; scenarios that write conflicting rows get their own copies
   (conflict = two scenarios' expected effects touch the same business key).
2. For each API/MCP connection: select the recording set; re-record missing reads when the
   connection allows recording (§7.3.3).
3. Bind preconditions (§7.4) and build run inputs; apply `setup` on the copy.
4. Freeze `as_of`: `ports.clock` and SQL `CURRENT_TIMESTAMP` replacements. SQL statements
   that use `now()`/`CURRENT_DATE` are rewritten by the data maker to read a `:as_of`
   parameter supplied by the gateway (in live mode the real time), so scenario results do
   not depend on the day the test runs.
5. Gateway mode per connection: `copy` for copied SQL, `replay` for recorded APIs,
   `simulate` for everything else; external effects always simulated.

### 11.3 Running

- The local engine runs each scenario end to end (`workflow_engine.execute_workflow` with
  `dry_run` replaced by a `VerificationContext` carrying modes, copy ids and the recording
  set). Human review steps take the scenario's `reviews` decisions (default `approved`).
- Every step's result is recorded with its provenance and gateway calls.
- Scenarios run in parallel up to `VERIFY_PARALLEL` (default 4), each on its own copy when
  they write.

### 11.4 Assertions

| Kind | How |
|---|---|
| Outputs | Typed comparison at paths: exact for strings, integers, enums, booleans; `decimal` equal after quantising to the field's scale; dates exact; `text` never compared exactly |
| Decisions | The node's outputs equal the decision table's result for its inputs |
| Effects (SQL copy) | Diff the copy before and after the scenario on the tables in the IR's effects (row-level by primary key, using a `pg_dump`-free query per table: `SELECT * … ORDER BY pk` before and after, limited to rows matching the scenario's business keys plus a count check on the whole table); compare against `expect.effects` (`count`, `where`, `values`) and `no_effects` |
| Effects (simulated) | Compare the simulated requests/messages the gateway rendered |
| Idempotency | Re-run the scenario with the same run id on the same copy; assert no new effects and the same outputs (`idempotent_replay` on every write) |
| Text | A rubric check by the review model: pass/fail per rubric line with a quoted reason; failing text is a warning unless the rubric line is marked `required` |
| Provenance | Report per expectation which provenance its data had |

### 11.5 Failure attribution and repair

The existing `workflow_engine/failures.py` kinds stay (`transient` is retried, never
repaired). New attribution, from the first failing assertion back along the edges:

| Failure | Sent to |
|---|---|
| Wrong decision | The decision table (shown to the user if it contradicts an approved expectation) |
| Wrong derived value | The transform expression or the code step that produced it |
| Missing or extra effect | The data/api/action step that wrote it |
| Type or contract error | The compiler (a lowering bug or an IR edge) |
| `replay_miss`, empty precondition | Verification data (re-record, re-bind), never a step |
| Agent output field wrong | The agent's instructions (existing repair path) |

A repair is kept only if it increases the number of passing scenarios and breaks none
(existing rule in `verify_layers.py`).

### 11.6 Promotion gate (`backend/app/verification/promotion.py`)

A workflow version moves `draft → verified → live`. `verified` requires all of:

1. Compiler: no error diagnostics (§8.4, §8.6).
2. Every node made; every code artifact approved.
3. Every scenario passes, including the idempotency re-run.
4. Coverage: every decision outcome, every node with effects, every handled exception.
5. Every expectation used has provenance `computed`, `replayed` or `approved`.
6. Every linked connection was exercised in `copy` or `replay` mode, or the user accepted
   simulate-only verification for that connection at review (recorded).
7. Runner isolation was `docker` or stronger.
8. Readiness: every credential present, every connection `ok`, the runner and gateway
   healthy (the existing `ReadinessGateLayer` checks, extended to gateway connections).

`live` additionally requires a person's promotion (or `AUTO_PROMOTE` for workflows with no
`write`/`external` effects) and, when `SHADOW_BEFORE_LIVE` is on, a passed shadow period.

A failed gate lists every unmet item with its cause, like the prerequisites report.

### 11.7 Shadow runs

A `shadow` deployment runs the new version on real triggers alongside the live version
(or alone, for a new workflow) with every write and external effect in `simulate` mode.
For `SHADOW_RUNS` (default 20) runs or `SHADOW_DAYS` (default 3), the platform compares:
step failures, decisions against the live version's (when one exists), and the simulated
effects for plausibility (rows per run within the scenarios' range). The shadow report is
shown before promotion to live.

---

## 12. Component I: Run time

### 12.1 Step execution

`step_runners.run_tool_step` routes by `config`:

- `config.gateway: true` (data/api/action) → `gateway.client.invoke` (or `invoke_many`
  for write sets) with a `CallContext` built from the run.
- code artifact (contract v3) → `runner` `POST /v1/execute` with a run token for the
  step's grant.
- legacy activities → Tool Service `POST /execute/{name}` until migrated (§19).

`tool_registry.execute_tool` keeps its tiers for agents' tools; tier 1b (database queries)
becomes "gateway operation".

### 12.2 Retries

Per node `retry` (from the IR; defaults by kind):

| Error type | Retry | Backoff |
|---|---|---|
| `network_error`, `upstream_error`, `timeout` (reads) | up to 5 attempts | exponential, base 2 s, max 60 s, jitter 20 % |
| `rate_limited` | up to 8 | `max(retry_after_ms, backoff)` |
| `conflict` with `retryable` (idempotency in progress) | up to 10 | 3 s fixed |
| `timeout` on a `ledger` write | up to 3, each guarded by the probe (§4.11) | as network |
| everything else | none | — |

On Mistral-hosted execution, the compiled module sets each activity's Temporal
`RetryPolicy` from the same table, with `non_retryable_error_types` for the rest. The
Tool Service's LLM fallback is never used for workflow steps (I11).

### 12.3 Compensation (cross-system writes)

When a path writes to more than one connection (E5), the IR records for each write its
compensation operation. On a permanent failure after some writes succeeded:

1. The engine stops the path.
2. It runs the compensations of the completed writes in reverse order, each idempotent
   with its own key (`…|compensate`).
3. A compensation that fails creates a human review task ("ERP return RT-88 was created
   but the database update failed and the return could not be cancelled automatically").
4. The run ends `FAILED_COMPENSATED` or `FAILED_NEEDS_ATTENTION` (new statuses in
   `WorkflowStatus`).

Writes without a compensation are allowed only with the user's acceptance at plan review
(E5); then step 3 happens directly.

### 12.4 Human review

Unchanged mechanism; reviews show the pending effects (§9.9).

### 12.5 Versions and pinning

A promoted version stores a manifest (`workflow_versions.manifest_json`, new column):

```json
{
  "ir_sha256": "…",
  "steps": {"fetch_context": {"operation": "O2C_DB.fetch_shipment_context", "version": 3},
            "compute_inspection": {"artifact": "compute_inspection", "version": 4, "image": "sha256:…"}},
  "grants": ["g_…"],
  "fingerprints": {"O2C_DB/shipments": "…", "O2C_DB.fetch_shipment_context": "…"},
  "verification": {"run_id": "…", "scenarios": 7, "passed": 7, "isolation": "gvisor"},
  "promoted_by": "user:…", "promoted_at": "…"
}
```

Runs always execute a pinned version; in-flight runs finish on the version they started
on. A new version never changes operations or artifacts used by an older version
(operations and artifacts are versioned, never edited in place).

### 12.6 Observability

- Each run has a trace; each step a span; each gateway call a child span with the
  operation ref, mode, effect, rows, ms and error type (no previews in spans), using the
  existing tracing (`app/observability/tracing.py`).
- The run view lists gateway calls per step (from `gateway_calls`) and the runner's
  isolation level and duration.
- Metrics: calls per connection and operation, error rate by type, p50/p95 latency,
  idempotent replays, compensations, runner cold starts.

### 12.7 Deployment packages

`workflow_packager.py` changes:

- Ships the gateway (it is backend code, already copied) and a `seed/gateway.json` with the
  connections (no secrets), operations, grants and the version manifest
  (`db_connections/portable.py` is generalised to all adapters).
- Ships the runner (`runner/` and its base image build) and the code artifacts with their
  lockfiles instead of `app/bundled_tools/` running code in-process; the compose file adds
  the runner service and the runner network.
- Secrets: each connection's secret from the server's `.env` under its vault name, as
  today (`VAULT_ENV_FALLBACK`).
- Recordings and copies are not shipped.
- `run.sh` (no Docker) is no longer allowed for packages with `code` steps; packages
  without code steps still run without Docker.

### 12.8 Prerequisites

`workflow_engine/prerequisites.py` checks, per node kind: gateway operations exist and are
`active`; connections `ok` with their credentials usable (the `_query_items` check added
on 2026-12-21, generalised); runner healthy for code steps; artifacts approved; grants
present; the version promoted (or the user is starting a test run).

---

## 13. Drift detection and lifecycle

### 13.1 When discovery runs

- On connection create and test, on demand, and on a schedule
  (`SYSTEMS_DISCOVERY_CRON`, default daily at 02:00 per workspace time zone).
- Before every promotion (§11.6) for the connections the version uses.
- On a run failure with `not_found`, `output_contract_error` or a SQL error naming an
  unknown column/table (triggers a targeted rediscovery of that entity).

### 13.2 Diff and impact

The diff (§6.8) is classified per change. Impact analysis finds every workflow version
that pins a changed fingerprint (`workflow_versions.manifest_json.fingerprints`):

| Change | Live versions using it |
|---|---|
| Compatible (added nullable field, added read-only enum value, widened type) | Stay live; re-verification scheduled; notice |
| Breaking for a read (removed/renamed field a step reads, type change) | Marked `at_risk`; runs continue, but a run failure is attributed to drift; re-verification runs now; the user is notified with the failing steps |
| Breaking for a write (removed enum value written, new NOT NULL column without default on a written table, removed write endpoint) | Version blocked from starting new runs (`BLOCK_ON_BREAKING_DRIFT`, default on); in-flight runs continue; user notified |

### 13.3 Repair after drift

The revision pipeline (`app/layers/revision/`) gets a `DriftRepairLayer`: it rebuilds only
the nodes that reference changed objects (data statements re-written against the new
schema, mappings re-checked, code steps rebuilt if their stubs changed), re-runs
verification, and proposes a new version. Nothing is promoted automatically unless
`AUTO_PROMOTE` applies.

### 13.4 Retiring

Operations and artifacts not used by any version for `RETENTION_UNUSED_DAYS` (default 90)
are archived; recordings and snapshots follow their retention settings; audit rows their
own (§4.13).

---

## 14. Security model

### 14.1 Threats and controls

| Threat | Control |
|---|---|
| Generated code exfiltrates data or reaches internal services | No network but the gateway (§5.5); grants (§4.9); egress proxy for web with allow-list (§14.3) |
| Generated code escapes its container | gVisor by default; read-only root; non-root user; seccomp; no capabilities; no Docker socket; pids/memory limits |
| Prompt injection through system data (a row or an API response containing instructions) | Data reaches models only as data blocks labelled untrusted; agents can only call granted operations; writes need grants and effects declared at build time, so an injected instruction cannot create new writes |
| A model writes SQL that reads more than intended | Statements are fixed at build time and reviewed; read-only transactions; row limits; masking; per-step grants |
| SQL injection | Only named parameters; statements built at build time; no string concatenation of inputs; `sqlglot` guards |
| SSRF through API base URLs or web fetch | Egress guard (§14.3) |
| Credential leakage | I2; redaction; secrets never in prompts, recordings or audit |
| Replay of a run token | Short expiry; bound to run, step, attempt, grant; mode and copy cannot be changed |
| Cross-workspace access | `workspace_id` on every gateway table and in every token; adapters get connections only via the workspace's registry |
| Writes to production during tests | Modes come from the run; copy/replay/simulate never write to real systems; `record` refuses production writes |
| Malicious package | Vetted index, allow-list with reviewers, hashes in lockfiles |

### 14.2 Model inputs

Prompts may contain: schemas, catalog descriptions, masked samples, scenario values from
copies (masked), process documents. Never secrets, unmasked PII, or full recordings.

### 14.3 Egress guard (`backend/app/gateway/egress.py`)

For `http`, `web`, `soap`, `mcp` (remote) and OAuth token URLs:

1. Host must be on the connection's `allowed_hosts` (http/soap: the base URL's host by
   default) or the workflow's web allow-list.
2. Resolve DNS once; reject private, loopback, link-local, multicast, unique-local and
   cloud metadata addresses (`10/8`, `172.16/12`, `192.168/16`, `127/8`, `169.254/16`,
   `::1`, `fc00::/7`, `fe80::/10`), unless the connection is explicitly marked `internal`
   by an admin (for on-premises systems).
3. Connect to the resolved IP (pinning), with SNI and `Host` set to the name, so DNS
   rebinding cannot switch the target.
4. Redirects: re-check each hop with rules 1–3; at most 5.
5. Response size limit before reading the body.

---

## 15. Data model

### 15.1 Rules

- All tables in the backend database, created by `prepare_database` (import the new
  models modules there).
- Additive only: new tables and new nullable columns. No renames or drops in the
  migration period; old tables stay readable.
- Every table: `workspace_id` (indexed), `created_at`, `updated_at` where rows change.
- JSON stored as text columns (`Text`) with `json.dumps`/`loads` helpers, matching the
  existing models.

### 15.2 New tables

| Table | Module | Key columns |
|---|---|---|
| `gateway_connections` | `app/gateway/models.py` | `id`, `workspace_id`, `name` (unique per workspace), `adapter`, `label`, `description`, `config`, `secret_name`, `auth`, `access`, `environment`, `copy_strategy`, `policy`, `status`, `last_error`, `last_tested_at`, `fingerprint`, `legacy_db_connection_id` |
| `gateway_operations` | same | `id`, `workspace_id`, `ref` (unique), `connection`, `name`, `source`, `effect`, `input_schema`, `output_schema`, `definition`, `idempotency`, `probe`, `compensation`, `version`, `status`, `workflow_name`, `step_id`, `fingerprint`, `legacy_query_name` |
| `gateway_operation_versions` | same | `ref`, `version`, full row snapshot (immutable) |
| `gateway_grants` | same | `grant_id`, `workspace_id`, `workflow`, `version`, `step_id`, `operations`, `limits`, `masks`, `modes` |
| `gateway_calls` | same | §4.13 |
| `gateway_idempotency` | same | §4.11 |
| `gateway_recordings` | same | `id`, `workspace_id`, `set`, `op_ref`, `op_fingerprint`, `digest`, `request`, `response` (or object-store key), `effect`, `environment`, `recorded_at`, `stale` |
| `gateway_rate_buckets` | same | `connection`, `tokens`, `updated_at` |
| `sys_systems`, `sys_entities`, `sys_fields`, `sys_domains`, `sys_relations`, `sys_samples`, `sys_field_stats`, `sys_links` | `app/systems/models.py` | §6.3 |
| `sys_snapshots` | same | `id`, `workspace_id`, `connection`, `storage_key`, `manifest`, `source_fingerprint`, `taken_at`, `status` |
| `sys_copies` | same | `id`, `workspace_id`, `snapshot_id`, `connection`, `strategy`, `target` (copy server database name or container id; never a password), `status`, `expires_at` |
| `runner_artifacts` | `app/step_makers/models.py` | `name`, `version`, `workspace_id`, `source_sha256`, `lockfile`, `image_digest`, `contract`, `ports`, `status` (`pending_approval`, `approved`, `rejected`, `archived`) |
| `verification_runs` | `app/verification/models.py` | `id`, `workspace_id`, `workflow`, `version`, `started_at`, `finished_at`, `status`, `isolation`, `report` |
| `verification_scenarios` | same | `id`, `workspace_id`, `workflow`, `scenario_id`, `definition`, `approved_by`, `approved_at`, `source` |

### 15.3 New columns

| Table | Column | Purpose |
|---|---|---|
| `workflow_definitions` | `ir_json` | The IR (§8.5) |
| `workflow_versions` | `ir_json`, `manifest_json`, `stage` (`draft`, `verified`, `shadow`, `live`, `retired`) | Pinning and promotion (§12.5, §11.6) |
| `database_connections` | `gateway_connection_id` | Migration link (§19) |
| `database_queries` | `gateway_operation_ref` | Migration link |

---

## 16. APIs

New backend routes (all under `/api`, behind the existing auth middleware; admin-only
where marked):

| Method and path | Purpose |
|---|---|
| `GET /gateway/connections` · `POST` (admin) · `GET/PATCH/DELETE /gateway/connections/{name}` | Connection CRUD; PATCH cannot change `adapter` |
| `POST /gateway/connections/{name}/test` | Test; refreshes status |
| `POST /gateway/connections/{name}/discover` | Run discovery now; returns the diff |
| `GET /gateway/operations?connection=&entity=&effect=` | List operations |
| `POST /gateway/operations` (admin) | Register a user operation (by example) |
| `POST /gateway/operations/{ref}/try` | Call an operation in `simulate` or `record` mode with given args; optional "keep as recording" |
| `GET /gateway/calls?run_id=&step_id=` | Audit records for a run |
| `GET /systems` · `GET /systems/{connection}` · `GET /systems/{connection}/entities/{name}` | Catalog browsing |
| `PATCH /systems/{connection}/fields/{entity}.{field}` | Correct PII class, business key, unit, time zone |
| `GET /systems/links` · `POST /systems/links` · `DELETE /systems/links/{id}` | Business-system links |
| `POST /systems/{connection}/snapshots` · `GET …/snapshots` | Snapshots |
| `GET /workflows/{name}/ir` · `POST /workflows/{name}/ir/check` | IR and diagnostics |
| `POST /workflows/{name}/verify` | Start a verification run; SSE progress like the dry run |
| `GET /workflows/{name}/verifications/{id}` | Report |
| `POST /workflows/{name}/versions/{v}/promote` · `/shadow` · `/retire` | Promotion |
| `GET/POST/PATCH /workflows/{name}/scenarios` | Scenario management and approval |

Gateway server (runner network only): `POST /v1/invoke`, `POST /v1/invoke_many`,
`GET /v1/health` (§4.7.1).

Runner service: `POST /v1/execute`, `POST /v1/test`, `GET /v1/health` (§5.3.1).

Existing `/api/databases/*` routes keep working as a facade over the gateway during
migration.

---

## 17. Settings

Added to `backend/app/config.py` with `SettingDef` entries in
`backend/app/app_settings/registry.py` (category in brackets):

| Setting | Default | Meaning |
|---|---|---|
| `GATEWAY_ENABLED` [integrations] | `false` → `true` at phase 1 end | Route data steps through the gateway |
| `GATEWAY_RUNNER_BIND` [integrations] | `0.0.0.0:8100` | Gateway server bind address on the runner network |
| `GATEWAY_TOKEN_KEY` | env only | Run-token signing key (never a settings row) |
| `GATEWAY_SECRET_CACHE_SECONDS` | 60 | Secret cache |
| `GATEWAY_SQL_POOL_IDLE_SECONDS` | 120 | Pool disposal |
| `GATEWAY_INLINE_FILE_BYTES` | 1000000 | Inline file limit |
| `GATEWAY_AUDIT_DAYS`, `GATEWAY_AUDIT_PREVIEW_DAYS` | 90, 14 | Retention |
| `GATEWAY_SHARED_LIMITS` | `false` | Share rate buckets via the database |
| `RUNNER_URL`, `RUNNER_TOKEN` | `http://localhost:9100`, env only | Runner service |
| `RUNNER_ISOLATION` | `gvisor` | `process`, `docker`, `gvisor`, `firecracker` |
| `RUNNER_ALLOW_PROCESS_ISOLATION` | `false` | Development only |
| `RUNNER_TIMEOUT_SECONDS`, `RUNNER_MEMORY_MB`, `RUNNER_CPUS`, `RUNNER_OUTPUT_BYTES` | 20, 512, 1, 2000000 | Limits |
| `RUNNER_POOL_SIZE`, `RUNNER_POOL_IDLE_SECONDS`, `RUNNER_MAX_CONTAINERS`, `RUNNER_QUEUE_SECONDS` | 2, 600, 32, 10 | Pools |
| `RUNNER_PACKAGE_INDEX` | empty (base image only) | Vetted package index |
| `SYSTEMS_LINK_AUTO` | 0.85 | Auto-link threshold |
| `SYSTEMS_SAMPLE_ROWS`, `SYSTEMS_MAX_ENTITIES` | 20, 500 | Discovery |
| `SYSTEMS_DISCOVERY_CRON` | `0 2 * * *` | Scheduled discovery |
| `SYSTEMS_SNAPSHOT_ROWS`, `SYSTEMS_SNAPSHOT_MAX_ROWS`, `SYSTEMS_SNAPSHOT_MAX_AGE_DAYS` | 2000, 200000, 7 | Snapshots |
| `SYSTEMS_COPY_SERVER_URL` | env only | Platform-owned PostgreSQL for template clones |
| `SYSTEMS_COPY_TTL_MINUTES` | 60 | Copy backstop |
| `VERIFY_PARALLEL` | 4 | Scenario concurrency |
| `VERIFY_READ_PRODUCTION` | `false` | Allow simulate-mode reads of production in verification |
| `AUTO_PROMOTE` | `false` | Promote read-only workflows automatically |
| `SHADOW_BEFORE_LIVE`, `SHADOW_RUNS`, `SHADOW_DAYS` | `false`, 20, 3 | Shadow period |
| `BLOCK_ON_BREAKING_DRIFT` | `true` | §13.2 |
| `SYNTHESIS_CANDIDATES`, `SYNTHESIS_REPAIR_ROUNDS`, `SYNTHESIS_MAX_LITERAL_ITEMS`, `SYNTHESIS_RUNNER_SECONDS` | 3, 3, 8, 300 | §10 |
| `DATA_WRITE_SET_MAX_STATEMENTS`, `DATA_STEP_SEQSCAN_ROWS` | 12, 1000000 | §9.2 |
| `IR_COMPILER` | `false` → `true` at phase 3 end | Use the IR path in planning |

---

## 18. Frontend

| Page | Change |
|---|---|
| `/databases` → **Systems** (`frontend/src/routes/systems.*`, new; `/databases` redirects) | One list of connections of every adapter type; per connection: status, access, environment, test, discover, operations (with "Try"), entities with fields, domains, PII classes, samples (masked), links to business systems, snapshots, recordings |
| Connection create | Adapter picker; config form from the adapter's `config_schema`; credential entry written to the vault; OAuth "Sign in" for `oauth2_refresh` |
| Plan review (`frontend/src/components/plan`) | New panels: systems and links (with access warnings), step kinds with reasons, decision tables (editable), scenarios with expectations to approve, writes and external actions to approve, compiler diagnostics |
| Workflow page | Versions with stages (`draft`, `verified`, `shadow`, `live`); verification reports; promote/shadow buttons; drift notices |
| Run view (`logs.execution.$executionId`) | Per step: kind, provenance, gateway calls (operation, mode, rows, ms, error), runner isolation |
| Activities page (`workflows.activities.*`) | Code artifacts show ports, stubs, lockfile, test cases with provenance, data-literal findings |
| Settings | New settings under Integrations and Verification |

---

## 19. Migration plan

Each phase ends with the platform working end to end, behind a feature flag, with the
previous behaviour still available. A phase is done when its exit tests pass.

### Phase 0 — already done (2026-12-21) and to keep

- `queries._dig` reads through JSON text; `queries._bindable` binds objects as JSON text;
  `prerequisites._query_items` checks `dbq_` steps as saved queries;
  `database_layer._SYSTEM` tells the SQL writer how list parameters arrive. Tests:
  `backend/tests/test_query_parameters.py`, `test_prerequisites.py` (dbq cases).

### Phase 1 — Gateway with the SQL adapter

Goal: every database read and write in workflows goes through the gateway; nothing
visible changes for users except the audit trail.

1. Create `backend/app/gateway/` with `models.py`, `connections.py`, `operations.py`,
   `policy.py`, `credentials.py`, `idempotency.py`, `modes.py` (live, simulate only),
   `audit.py`, `limits.py`, `envelope.py`, `client.py`, `adapters/base.py`,
   `adapters/sql.py`.
2. `adapters/sql.py` wraps `db_connections/engines.py`: pooling, `sqlglot` guards,
   binding rules (§4.6.1), read-only reads, transactional writes, simulate.
3. Migration on start (`gateway/connections.py: migrate_legacy()`): for each
   `database_connections` row create a `gateway_connections` row (same name, `adapter =
   sql`, `secret_name` unchanged, `environment = production` unless the name or description
   says demo/test/staging, then `staging`), and for each `database_queries` row a
   `gateway_operations` row (`source = statement`, `legacy_query_name` set). Idempotent:
   rows with a link are skipped.
4. `queries.execute` becomes `gateway.client.invoke_sync(ref, args, ctx)` for the query's
   operation; `tool_registry` tier 1b calls it with a `CallContext` built from the step.
5. `db_connections/tools.py` (agent tools) calls the gateway with the `query` built-in.
6. Write sets: `DatabaseQueryLayer` may now save multi-statement writes (§9.2.4).
7. Idempotency ledger and probes for SQL writes; the data maker generates probes.
8. Audit records and the run-view list of gateway calls.
9. Settings: `GATEWAY_ENABLED` (default off until exit), audit and pool settings.

Exit tests: the O2C receive-and-verify workflow's data steps run through the gateway in
live and simulate mode; a write retried after a crash between commit and response does
not insert twice (fault injection test); audit records exist for every call; secrets
never appear in logs (grep test); all existing backend tests pass.

#### Phase 1 — as built (2026-12-21)

Code: `backend/app/gateway/` (`context`, `envelope`, `models`, `connections`, `operations`,
`policy`, `credentials`, `idempotency`, `modes`, `limits`, `audit`, `client`,
`adapters/base`, `adapters/sql`, `adapters/sql_guard`), `backend/app/routes/gateway.py`,
the run timeline's per-step "System calls" list
(`frontend/src/components/workflows/ExecutionStepTimeline.tsx`). Tests:
`backend/tests/test_gateway.py` (46 tests, including the crash fault injection and the
secrets grep). `GATEWAY_ENABLED` stays off by default; turning it on routes saved query
activities and agents' `query_database` through the gateway.

Where the build differs from the sections above, and why:

- **Adapters are synchronous** in phase 1 (§4.5). The core runs each call in a worker
  thread; `invoke()` awaits `asyncio.to_thread`. The only adapter drives blocking
  SQLAlchemy drivers, so an async protocol would only add loop hand-offs. An async
  adapter (HTTP, phase 4) runs its coroutine to completion inside that thread.
- **Mirrors, not new legacy columns** (§15.3). The Databases page still owns
  connections and saved queries; `gateway_connections` / `gateway_operations` rows hold
  the link (`legacy_db_connection_id`, `legacy_query_name`) and are brought up to date
  on every lookup, so a hand-edited query runs as edited. Only the four tables phase 1
  uses exist (`gateway_connections`, `gateway_operations`, `gateway_calls`,
  `gateway_idempotency`).
- **Built-in `execute`** for agents (§4.6.1 lists `query`, `describe`, `explain`):
  `query_database` always allowed writes on a read-write connection; removing that
  would have changed agents silently. `execute` is `idempotency: none` and never used by
  workflow data steps.
- **Grants are implicit** per call (a step is granted the one operation it names; an
  agent its connection's built-ins) until the IR stores them (phase 3). Workflow rules
  are applied by `tool_registry._route_tool` before the gateway, not again inside it.
- **Ledger and arguments** (§4.11): the ledger keeps an argument digest. A permanently
  failed key called again with *different* arguments runs (the step runner's corrected
  retry); a succeeded key called with different arguments returns `conflict` instead of
  replaying a different write.
- **Probes**: the data maker does not generate them yet. A probe is set per operation
  (`PATCH /api/gateway/operations/{ref}`). An interrupted ledger write without a probe
  returns `conflict` (not retryable) naming the key, to be cleared with
  `DELETE /api/gateway/idempotency/{key}` after a person checks the data (fail closed, I10).
- **Write sets** (§9.2.4) are one SQL text with the statements separated by semicolons;
  statement *n*'s `RETURNING` column is `:s<n>.<column>`. The SQL writer is offered write
  sets only when the gateway is on and the connection is read-write; with the gateway
  off, saved queries stay single statements.
- **Truncation**: a contract read (one with `output_path`) that hits its row limit
  returns `limit_exceeded`; a generic `rows`/`row_count` read keeps returning
  `truncated: true` as before.
- **Not yet**: masking (§4.9.3), shared rate buckets, operation version snapshots, the
  runner HTTP server and run tokens (phase 2), per-call server timeouts other than
  PostgreSQL's `SET LOCAL statement_timeout` (other engines keep the driver's 30 s),
  savepoints in SQLite simulate mode (the whole set is still rolled back).

### Phase 2 — Runner and ports; code steps stop doing I/O

1. Create `runner/` (base image, entrypoint ported from `sandbox_runner.py`, service with
   pools, runner network rules) and `runner/ports/`.
2. Gateway server (`app/gateway/server.py`, `tokens.py`).
3. Tool Service: contract v3 (`spec.py`, `profiles/activity`), prompts (`PORT_RULES`),
   policy (§5.6), test plan provenance (§10.3), verifiers V1b/V2/V7/V8/V9, sandbox calls
   go to the runner `POST /v1/test` (`sandbox.py` becomes a runner client; the subprocess
   path stays behind `RUNNER_ISOLATION=process` for development).
4. Run time: `step_runners.run_tool_step` sends v3 artifacts to the runner.
5. Legacy artifacts (`run(**kwargs)`): run in the runner with no gateway token (no I/O at
   all). HTTP-kind legacy activities keep running in the Tool Service until phase 4
   replaces them; they are listed on a migration page.
6. `bundled_tools.py` is replaced by the runner in packages built after this phase.
7. Mock prevention lands with V1b; the backend's activity spec author (`prompts_codegen.py`)
   stops producing `http_fixtures`, `secrets`, `api_details` for v3.

Exit tests: a code step that tries to open a socket fails; a code step reads a shipment
through `ports.db` in copy mode and passes; a candidate embedding the example records
fails V1b; the same artifact produces identical results through synthesis tests, the
local engine and a package worker (I5 test).

#### Phase 2 — as built (2026-12-22)

Code: `runner/` (`entrypoint.py`, `ports/__init__.py`, `service/execution.py`,
`service/main.py`, `Dockerfile`, `Dockerfile.base`, `allowed_packages.toml`),
`backend/app/gateway/tokens.py`, `backend/app/gateway/server.py`,
`backend/app/runner_client.py`, `backend/app/layers/codegen/v3.py`, the Tool Service's
`synthesis/v3_checks.py` and `synthesis/runner_client.py`, and contract v3 in
`spec.py`, `policy.py`, `verifiers.py`, `testplan.py`, `profiles/`, `prompts/`,
`registry.py` and `execution_service.py`. Tests: `runner/tests/test_runner.py` (13),
`tool-service/tests/test_contract_v3.py` (18), `backend/tests/test_systems.py` (run
tokens, the gateway server, copy mode, the I5 test, v3 requirements). All four exit tests
pass. `CODE_CONTRACT` stays `v2` by default; with `v3`, new activities are generated
as `run(inputs, ports)` and tested in the runner.

Where the build differs from the sections above, and why:

- **Run tokens are HS256 JWTs signed with the standard library** (`hmac`), not PyJWT, so
  the backend needs no new dependency. Keys: `GATEWAY_TOKEN_KEY` and
  `GATEWAY_TOKEN_KEY_PREVIOUS` (rotation). Without a key a per-process key is generated
  and a warning logged: tokens then die with the process, which is right for one backend
  and wrong for several, so production sets the key.
- **The gateway server is mounted on the backend** at `/gateway` (outside `/api`; the
  run token is its only credential), with a standalone mode (`uvicorn
  app.gateway.server:app`) for the hosted layout. `invoke_many` with `transaction: true`
  is refused: a transaction across calls needs one session held over several requests.
  Use one write-set operation instead.
- **Isolation.** The runner supports `process`, `docker` and `gvisor`. Only `process` is
  tested here: Docker is not installed on the development machine. In `process`
  isolation a network guard inside the child allows only the gateway's host and port;
  it is a check, not a boundary, so production uses `docker` or `gvisor`. No warm pools:
  each invocation starts its container.
- **The runner is loaded in-process when `RUNNER_URL` is empty.** The backend and the
  Tool Service import `runner/service/execution.py` by path and run `process`
  isolation; with `RUNNER_URL` set they call the runner service. Packages built with a
  v3 tool carry the runner's four files under `backend/runner/`.
- **Legacy (v2) artifacts** run as before (in-process in packages, in the Tool Service
  for HTTP activities). Moving them into the runner with no gateway token waits for
  phase 4, which replaces their HTTP calls.
- **Provenance comes from the port calls, never from the code.** `execute_one` sets the
  envelope's `provenance` to the weakest of its calls (`live` > `copy` > `replay` >
  `simulated`) and strips any value the code wrote.
- **Verifiers.** V1 (the v3 signature, no clock or random calls, no private `ports`
  attributes) and V1b (data literals: more than 8 records or 32 scalars that repeat
  example or test values) are in. Not yet: V2 (pyright), V7 property tests, V8 injected
  port failures, V9 review. Untrusted examples (`model` provenance) are checked for
  shape only; `approved`, `computed` and `replayed` outputs are held as expected values
  (I4). A v3 module that writes is held for a person's review.
- **The backend's spec author** is unchanged; `v3.apply` converts what it writes: no
  secrets, fixtures or API details, the step's ports, and each example tagged `approved`
  (a fixed example from the approved runs) or `model`. The test token is minted for a
  masked copy of each connection the ports name (`copy` mode), or `simulate` when no
  copy can be made, and the copies are dropped after the build.
- **Ports a code step gets.** A database step whose SQL could not be written falls back
  to code with its connection's `query` and, when the plan writes and the connection is
  read-write, `execute`. HTTP and MCP ports arrive with phase 4's adapters.

### Phase 3 — System Catalog, links, copies, IR compiler

1. `backend/app/systems/` with SQL discovery (CHECK parsing, keys, statistics, masked
   samples), fingerprints, links, PII classification.
2. Linker in `BuildPrerequisitesLayer` (§6.5) and access checks (§6.6).
3. Snapshots and copies for PostgreSQL (`template_clone`, `container_snapshot`) and
   SQLite (`file_copy`); `copy` mode in the gateway.
4. `backend/app/workflow_ir/` (model, check, lower), `IRCompileLayer`, the
   `DataContractLayer` and `PlanTopologyLayer` changes (§8.7), `step_makers/kind.py`.
5. Engine stores outputs as objects (§8.9).
6. Scenario preconditions and `systems.find_rows` (§7.4); `ScenarioBlueprintLayer` emits
   scenarios with preconditions; run inputs typed from the catalog.
7. Settings: `IR_COMPILER` (default off until exit).

Exit tests: planning the receive-and-verify workflow links "ERP order management" to
`O2C_DB` without asking, reports the read-only access as a blocker, types `line_no` as
integer everywhere, rejects a plan that writes `'shipped_late'` to `line_status` (C4), and
lowers to a definition that runs.

#### Phase 3 — as built (2026-12-22)

Code: `backend/app/systems/` (`models`, `types`, `masking`, `sql_discovery`,
`fingerprints`, `discovery`, `catalog`, `linking`, `copies`, `rows`),
`backend/app/routes/systems.py`, `backend/app/workflow_ir/` (`model`, `lift`, `check`,
`sql_domains`, `lower`), `backend/app/step_makers/kind.py`,
`backend/app/layers/workflow/ir_compile_layer.py`, the linker in
`build_prereqs/resolve.py`, the C4 check in the SQL writer (`database_layer.py`), and
step outputs stored as objects in `engine.py`. Tests: `backend/tests/test_systems.py`
and `backend/tests/test_workflow_ir.py`. All five exit tests pass on SQLite. Discovery
and C4 were also checked read-only against the O2C PostgreSQL database: 34 tables,
`line_no` typed integer, the `line_status` domain read from its CHECK constraint,
`'shipped_late'` rejected. `IR_COMPILER` stays off by default; it switches on the
linker, the compile layer and the SQL writer's domain check together.

Where the build differs from the sections above, and why:

- **Entity definitions are JSON** on `sys_entities.definition` (fields, keys, domains,
  relations, checks), with a person's corrections in `sys_entities.overrides`, instead of
  separate field, domain and relation tables. The catalog is read whole per entity and
  never queried by field, so separate tables would add joins and migrations and nothing
  else.
- **The IR is lifted from the plan** (`workflow_ir.lift.from_context`) rather than
  emitted by `PlanTopologyLayer`, whose prompt and output are unchanged. Its sources:
  - **nodes:** the capabilities, plus the planned graph's approval and condition steps;
  - **ports and data edges:** the data contract;
  - **ordering:** `next_steps`;
  - **systems:** the database steps and the build prerequisites.

  `StepTopologyLayer`, `DataFlowLayer` and `InputSchemaLayer` still produce the
  definition; `lower.py` exists and is tested (the lowered definition validates and runs
  in the engine), but the build does not use it yet.
- **Record types are corrected, not only checked.** A record field that is a system
  field takes the catalog's type (C2 info diagnostic), its enum, and an `x-catalog`
  reference. The data contract is updated, so the activities, saved queries and run
  inputs built after review use them. This is how `line_no` becomes an integer
  everywhere. Decimal fields keep the record's type until decimals travel as strings end
  to end.
- **Checks implemented:** C1, C2, C3, C4 (SQL literals in INSERT, UPDATE SET, `=`,
  `<>` and IN; record enums; `config.constants`), C5, a C7 warning, E1 (blocker) and E4.
  Not yet: C6, C8–C12, E2, E3, E5–E7. Write effects come from the step's SQL when it is
  written, else from the prerequisite's access plus write verbs in the step's name and
  purpose (a heuristic, marked as such).
- **Blockers** are listed at plan review as problems beside the plan, and in the
  blueprint (`checks`, `blockers`, `typed_fields`). They do not stop an automatic
  approval: a build nobody can be asked about continues, and the E1 write fails at run
  time with the gateway's `not_permitted`.
- **The linker** scores a business system against each connection's name, label,
  description and tables (with expansions such as O2C → order to cash) and against the
  tables the work names. Embedding similarity is not used. A clear winner (≥
  `SYSTEMS_LINK_AUTO`, ahead by `SYSTEMS_LINK_MARGIN`) settles the prerequisite without
  asking and is stored in `sys_links`. Access is not asked about there: it is E1's
  blocker at review.
- **Copies:** `file_copy` for SQLite (the online backup API) and `template_clone` for
  PostgreSQL. `template_clone` needs `SYSTEMS_COPY_SERVER_URL` and is written but
  untested here (no spare PostgreSQL server). A database over
  `SYSTEMS_SNAPSHOT_MAX_ROWS` is refused; subsets and `container_snapshot` are not built.
  PII fields are masked in every copy; key and reference columns (`*_id`, `*_no`,
  `*_code`) are never classed as PII, so joins survive.
- **Scenarios:** `systems.rows.find_rows` exists (conditions checked against fields and
  domains, `absent` for NOT EXISTS, values bound). `ScenarioBlueprintLayer` does not use
  it yet: its scenarios still carry invented records.
- **Outputs as objects (§8.9)** are unconditional. The full backend suite passed
  unchanged; string interpolation still writes JSON text.

### Phase 4 — HTTP, MCP and other adapters; recordings; api/action steps

1. `adapters/http.py` (OpenAPI, GraphQL, by-example), `adapters/mcp.py` (connectors, remote
   MCP, observe mode), `adapters/files.py`, `adapters/mail.py`, then queue, LDAP, SOAP,
   web with the egress guard.
2. Recordings (`recording.py`), `record` and `replay` modes.
3. `step_makers/api.py`, `step_makers/action.py`.
4. Connector steps migrate to `api`/`action` steps through the MCP adapter; the compiled
   module keeps the SDK connector client on Mistral with observe-mode audit.
5. Legacy HTTP activities are rebuilt as `api` steps or v3 code steps with `ports.api`.

Exit tests: an OpenAPI-described sandbox API (a local test server in CI) is discovered,
an `api` step is made and verified with recordings; SSRF tests pass; a Mistral connector
call in a compiled workflow produces an observe-mode audit record.

#### Phase 4 — as built (2026-12-22)

Code: `backend/app/gateway/adapters/` (`egress`, `openapi`, `http`, `web`, `mcp`, `files`,
`mail`), `backend/app/gateway/recordings.py` and the `gateway_recordings` table,
`backend/app/gateway/observe.py`, record and replay in `client.py` and `modes.py`,
`connections.save` / `delete`, `operations.register_discovered` / `register_operation`,
`gateway.discover`, `backend/app/step_makers/api.py` and `action.py`,
`backend/app/layers/workflow/api_step_layer.py`, api steps in `run_tool_step` and in
workflow validation, and new routes in `routes/gateway.py`. Tests:
`backend/tests/test_gateway_http.py` (35). All three exit tests pass:

* a local FastAPI app serves its own OpenAPI 3.1 document; discovery makes typed
  operations from it (`$ref`s resolved, path/query/body inputs, effects and idempotency
  classes); an `api` step is made (the fake model's first answer names a wrong input and
  is corrected on the retry), recorded against the live sandbox, then replayed with the
  sandbox's hit counter unchanged and the credential removed;
* SSRF: loopback, private, link-local, carrier-grade NAT, IPv6 and IPv4-mapped loopback,
  unspecified and metadata addresses refused; one private answer among public ones is
  enough to refuse; the metadata address is refused even on a `private_network`
  connection; hosts outside the connection, other schemes and user-info URLs refused;
  path injection (`..`, `/`, `\`, CR/LF) refused; a redirect to another host refused,
  and a redirect to another *allowed* host carries no credential header of any name;
* a connector step in a compiled module (loaded with the Workflows SDK stubbed) leaves
  one `observe` audit record; a disabled connector connection refuses the call before it
  is made and audits the denial.

Where the build differs from the sections above, and why:

* **The connection is pinned to the checked address.** Rather than re-checking after
  connecting, the request is sent to the IP the guard checked, with the original `Host`
  header and TLS server name (`sni_hostname`), so DNS rebinding cannot reach another host.
  The HTTP client never reads proxy settings from the environment (a proxy would bypass
  the guard).
* **Inputs are flat with the body under `body`.** Parameters keep their names; the JSON
  request body is one `body` input rather than being merged with them, so a body field and
  a query parameter with the same name cannot collide.
* **GraphQL, remote MCP servers by URL, queue, LDAP and SOAP adapters, and the document
  store side of the files adapter are not built.** The MCP adapter reaches Mistral
  connectors only. A connector's MCP annotations (`readOnlyHint`, `destructiveHint`,
  `idempotentHint`) are now kept by `connector_service` and give the operation's effect.
* **Connector steps are observed, not migrated.** Both the local engine and compiled
  modules wrap the connector call (`observe.connector_call`); migrating connector steps to
  `api`/`action` steps over the MCP adapter, and rebuilding legacy HTTP activities, are
  left for phase 7 with the other removals.
* **Record mode refuses writes to production connections** (policy rule 2b), and stores
  every outcome except transient ones (timeout, network, rate limit, internal error). A
  replay needs no credential and never reaches the adapter; a miss is `replay_miss` with
  the canonical request in its detail.
* **`match_on` / `match_ignore`** on an operation's definition narrow the request key, as
  designed; there is no fuzzy fallback on a miss.
* **Schema inference** is a small merger in `recordings.infer_schema` (no genson): a field is
  required when every sample has it; integer and number widen to number.
* **Operation names no longer shadow.** A stored operation called `query` or `describe` on
  an API connection is found before the SQL built-ins of the same names; non-SQL
  connections supply their own built-ins (web `fetch`; files `list`, `read`, `write`; mail
  `send`).
* **Api steps are tool steps carrying `operation`** (no `tool_name`), made by
  `ApiStepLayer` behind `API_STEPS` (off by default) for integrations settled as code and
  linked to an `http` or `mcp` connection; reads on a non-production connection are
  recorded during the build (`build:<workflow>:<step>`). The prerequisite check and the
  plan test skip them (they need no Tool Service and have no code). Deployment packages do
  not yet carry API connections or their vault entries.
* **Connections the gateway owns** (http, web, mcp, files, mail) are created through
  `POST /api/gateway/connections`, administrators only; `private_network` and a files root
  are therefore always an administrator's choice. Config keys that look like secrets are
  refused. There is no frontend page for them yet.

### Phase 5 — Expression language and decision tables

1. `backend/app/expressions/` (CEL environment, platform functions, type checker
   integration with catalog types).
2. `step_makers/transform.py`, `step_makers/decision.py`; plan-review editing of decision
   tables.
3. Kind selection prefers transform/decision over code (§9.1).

Exit tests: the receive-and-verify validation becomes a decision table whose outcomes
match the expected reason codes for the four test confirmations; overlapping `unique`
rules are reported.

#### Phase 5 — as built (2026-12-22)

Code: `backend/app/expressions/` (`syntax`, `types`, `functions`, `program`, `decisions`,
`transforms`), `backend/app/step_makers/expression.py` (run time, checks and the model
maker for both transforms and decision tables, in one module rather than the planned
`transform.py` and `decision.py`), `backend/app/layers/workflow/expression_step_layer.py`,
the `expression_step` model route, expression steps in `run_transform_step` and in
workflow validation, and `backend/app/routes/expressions.py`. Tests:
`backend/tests/test_expressions.py` (13) and `backend/tests/test_expression_steps.py` (12).
Both exit tests pass: for the four test confirmations (shipment state frozen read-only from
the O2C database), a transform derives the facts and a first-hit table decides — decision,
reason codes, inspection result, on-time flag and claim amount (22 200.00) all match;
overlapping `unique` rules are reported with the input that both match.

Where the build differs from the sections above, and why:

* **Our own typed CEL subset, not `cel-python` (departs from D5).** cel-python pulls in
  google-re2 and pendulum and has no checker that takes the catalog's types; the subset
  here is a tokenizer, a Pratt parser, a type checker over JSON-Schema-derived types and an
  evaluator with a step limit (200 000) and length and depth limits. It keeps CEL's syntax
  for what it covers (`a.b`, `has()`, `?:`, `in`, comprehension macros) and adds the
  platform functions (exact decimals, dates and business days, `coalesce`, `require` …).
  Differences from CEL to note: `/` never truncates (int / int gives a decimal); reading a
  field of a null record gives null; comparing an enum field with a value outside its
  domain is a type error ("'x' is never a value here").
* **Decision tables** support `first`, `unique` and `collect`. The checker reports outputs
  outside their domain (C4), unknown outputs (C2), overlaps for `unique`, gaps, and
  unreachable rules for `first` (a warning), by evaluating every combination of boundary
  values per column (at most 20 000). A table the model makes must be `first` or `unique`,
  because a step produces one record; `collect` tables are for people to write.
* **Kind selection** is a build layer (`ExpressionStepLayer`, behind `EXPRESSION_STEPS`,
  off by default) before code generation: for each activity that touches no system it asks
  for a decision table when the step's purpose or process stage is a decision (validate,
  classify, approve, reason codes …), else a transform; the result is type-checked, a table
  checked, and both run on the step's approved examples. Problems go back to the model
  once; after two failures the step stays code. Made steps are `transform` steps with
  `expression_program` or `decision_table`; their config is kept through data flow.
* **Plan-review editing** is an API, not a screen yet: `POST /api/expressions/check`
  compiles and checks an edited table or transform (and runs it on examples), `POST
  /api/expressions/evaluate` runs it on given inputs, and a saved workflow's validation
  compiles every expression step again.

### Phase 6 — Verification, promotion, shadow, drift

1. `backend/app/verification/` (scenarios, environment, assertions with database diffs,
   idempotency re-runs, attribution, promotion, shadow).
2. `WorkflowDryRunLayer` and `ReadinessGateLayer` run on the verification context;
   `ScenarioDesignLayer` uses the scenario generator.
3. Versions with stages; promotion API and UI.
4. Scheduled discovery, diffs, impact analysis, `DriftRepairLayer`.

Exit tests: §21's scenarios all pass on a copy of the O2C database; deliberately breaking
a statement makes the gate fail with the right attribution; dropping a column a step
reads blocks the live version (`BLOCK_ON_BREAKING_DRIFT`).

#### Phase 6 — as built (2026-12-22)

Code: `backend/app/verification/` (`context`, `models`, `scenarios`, `effects`,
`assertions`, `environment`, `attribution`, `run`, `promotion`, `shadow`),
`backend/app/systems/drift.py`, `backend/app/systems/repair.py` (with
`database_layer.rewrite_query`), `backend/app/routes/verification.py`, stages on
`workflow_versions`, pinning in the engine and the run route, and the Versions tab on a
workflow's page (`frontend/src/components/workflows/VersionsPanel.tsx`). Tests:
`backend/tests/test_verification.py` (8), on an embedded PostgreSQL (`pgserver`) that is
both the "source" O2C database (loaded from `test_assets/o2c_postgres`) and the copy server.
All three exit tests pass: the eight §21 scenarios (clean delivery, partial with damage —
claim 22 200.00 —, not shipped, two duplicate cases, time order, quantity mismatch,
unknown shipment) pass on copies with every write re-sent unchanged and the source
untouched; an `inspection_result` the CHECK constraint refuses fails the two writing
scenarios, attributed to the `record` step, and the gate refuses promotion; dropping
`shipments.asn_sent_at` (read by `fetch`) marks the live version blocked and the engine
refuses to start it (`VersionBlocked`, HTTP 409 on the run route).

Where the build differs from the sections above, and why:

* **Drift compares with the structure the version was proved with.** The manifest keeps
  each named table's shape (`entities`); drift is the difference from that, however many
  discoveries happened since. Impact: a gone table, or a gone field a statement names, is
  `blocked`; a breaking change to a written field (or a new required field on a table a
  step inserts into) is `blocked`; a breaking change to a read field is `at_risk`; anything
  else is `ok` and noted. (The design table had read-breaking as `at_risk` only; the exit
  test needs a dropped read column to block, so "gone" blocks for reads too.)
* **Idempotency is checked by re-sending each journalled write** with its own ledger key
  and checking the tables do not change, rather than re-running the whole scenario (which
  would re-read the changed data and take a different path). The ledger applies in `copy`
  mode for this.
* **A promoted workflow runs its live version; one never promoted runs its working
  definition** as before. `ExecuteWorkflowRequest.version = "draft"` runs the draft.
  Readers of the version table tolerate a database not yet migrated (nothing is live).
* **Build dry runs** use copies when `VERIFY_ON_COPIES` is on (each scenario its own copy);
  scenarios the build designs are stored (source `model`) for later verification, and a
  scenario a person wrote or approved is never replaced by a rebuild. Decision-rule and
  write coverage targets are numbered from 1, as decision tables number their rules.
* **`ReadinessGateLayer`** gained a `gateway` check (connection exists, enabled, writable
  when written). Saved-query steps no longer require the Tool Service in prerequisites.
* **Drift repair** rewrites only saved-query steps (`dbq_…`), as new queries, records a
  draft version and verifies it; it never promotes. Other steps are reported for a person.
* **PostgreSQL copies were fixed under real use**: snapshots are built under a temporary
  name and renamed when whole, builds and clones are serialised per snapshot in-process,
  and server defaults that are SQL expressions no longer crash reflection.
* **Not built yet**: SSE progress for `/verify`, scenario generation from the coverage gaps
  as its own endpoint, and shadow comparison in the UI (the API reports it).

### Phase 7 — Hardening and removal

1. gVisor in hosted environments; Firecracker optional.
2. Remove the Tool Service's in-process execution for activities; keep it only for chat
   agent tools that have not been migrated (then remove).
3. Remove `http_fixtures`, `secrets` and `_secrets` from v3 paths and the spec author.
4. Remove the legacy `/api/databases` facade after the UI uses `/api/gateway` and
   `/api/systems` only.

#### Phase 7 — as built (2026-12-22)

1. **Isolation.** The runner knows `firecracker` (Docker with a microVM runtime,
   `RUNNER_FIRECRACKER_RUNTIME`, default `kata-fc`); the hosted compose defaults to
   `gvisor` (`RUNNER_ISOLATION`, `docker` on Docker Desktop); the runner service refuses
   `process` unless `RUNNER_ALLOW_PROCESS_ISOLATION` is set, and `/v1/health` reports the
   isolations and whether `process` is allowed. The backend and Tool Service still load the
   runner's core directly with process isolation in development (no `RUNNER_URL`).
2. **No activity runs in-process.** In the Tool Service a legacy (v2) activity runs in the
   runner's compatibility mode — no gateway, no network; one that reads secrets or imports
   an HTTP or database client gets a `legacy_activity` error saying to rebuild it. The
   backend's `local_tools` hands every legacy activity to the Tool Service.
   `LEGACY_ACTIVITIES_IN_PROCESS` (both services, default off) keeps the old path while
   migrating; `GET /tools/legacy-activities` lists what is left and what must be rebuilt.
   Chat agent tools keep in-process execution. `CODE_CONTRACT` now defaults to `v3`.
   Deployment packages (`bundled_tools`) still run v2 entries themselves.
3. **v3 has no credentials or fixtures anywhere**: the spec author gets a v3 prompt without
   `http_fixtures`/`secrets` (`prompts_codegen.for_contract`), a spec revision cannot add
   them, and the code prompt and test plan ignore them for v3.
4. **`/api/databases` is gone**: its routes are `/api/gateway/databases`
   (`routes/gateway_databases.py`); the frontend, permissions and tests use that path. The
   Databases page itself stays at `/databases`.

#### End-to-end on the development server (2026-12-22)

The §21 workflow was built from its prompt on Mistral's development server against a
local copy of the O2C database (embedded PostgreSQL; the hosted database was not used),
with the gateway, copies, the IR compiler, expression steps and `CODE_CONTRACT=v3` on.
Each build takes 45–60 minutes there: `mistral-medium-latest` answers the planner's large
requests in 45 s to over 4 minutes, and several timed out. The runs found these defects,
now fixed (with tests):

| Found | Cause | Fix |
|---|---|---|
| Data contract and topology decisions failed; every later step lost its contract | The fallback model `mistral-medium-2604` and the routes' default model are not served by the development server, so a slow primary had no working fallback | `decision._served`: a model the server's model list lacks is swapped for its family's `-latest` alias, else `mistral-large-latest`, else no fallback (`tests/test_decision_fallback.py`) |
| A usable data contract was discarded | Its repair call timed out, and the failure replaced the first answer with the layer's default | A failed repair keeps the applied answer and records its open problems (`tests/test_stages.py`) |
| Without a contract, a validation step became an INSERT returning only `rows_affected` | The SQL prompt said only "no contract — return rows" | Without a contract the SQL prompt lists what the step gives and that a row count is not enough (`database_layer._loose_outputs`) |
| Seven values the CHECK constraints reject (`'SHIPPED'`, `'DAMAGED'`, `'CARRIER_CLM'`, `'damage'`, event types …) passed the C4 check | `sql_domains` read only top-level `INSERT … VALUES` and plain-literal `SET`, and compared only real-table columns; sqlglot ≥ 26 names FROM `from_` | INSERT … SELECT by position, CASE/COALESCE branches, writes inside data-modifying CTEs, CTE and scalar-subquery columns traced to their table, case hints; comparisons check plain constants only (`tests/test_sql_domains.py`) |
| C5 reported five reachable steps as unreachable | The lift read a condition's branches only from `binding` (the topology keeps them in `config`); parallel groups were not followed | Both read; a parallel group's members are reached together (`tests/test_workflow_ir.py`) |
| The damage-notice agent could never run | The planned graph left it alone in a parallel group with nothing leading to it | `_wire_unreachable_steps`: an unreachable step runs after its deepest reachable producer (`tests/test_topology_reachability.py`) |
| Every transform and decision table fell back to code | The model wrote `list.map(xs, _.f)`: the reference listed the macros as `list.map(x, e)` | The reference shows macros called on the list (`lines.map(l, l.f)`), and the error for `list`/`_` says so |
| Activity specifications re-authored in a loop | The contract made `reason_code` a required `string` that is empty when nothing failed | The contract prompt: a field that can be empty is optional or nullable; one fact keeps one type |
| The first step failed: `'.confirmations' on str` | An expression step's input arrived as JSON text; activity arguments and gateway parameters are conformed to their schema, expression inputs were not | Expression inputs are conformed to their schemas (`step_runners.run_transform_step`) |
| The chain check rejected pass-through records (`line_no: '1'` where the record says integer) | It judged a record before any consumer reshaped it, though every consumer conforms what it is given | The record is conformed to its schema first; a value that cannot be reshaped still fails (`tests/test_run_ready_phase4.py`) |
| Specifications re-authored because an example input had `"1"` for an integer | Example inputs were checked more strictly than run-time arguments | Example inputs are conformed as arguments are; outputs stay strict (`codegen/profiles.normalise_example_nulls`) |
| `POST /workflows/{name}/verify` answered 500 for a workflow with no scenarios | `VerificationError` was not mapped | 409 with the reason (`tests/test_verification_routes.py`) |
| The chain check failed activities with 422 (`'1' is not of type 'integer'`) and `expected '1', got 1` | It called the Tool Service with unconformed arguments (the step runner conforms them first) and compared a conformed record with an unconformed one | Arguments and the expected record are conformed as a run would (`tests/test_run_ready_phase4.py`) |

Run 5, with every fix above, built the workflow (data contract on the first try, both SQL
statements free of C4 problems, the scenario design and dry runs on copies done) and
`POST /verify` ran its three scenarios each on its own template clone, attributed every
failure to a step, marked model-written expectations as untrusted, and left the source
database byte-for-byte as seeded. All three scenarios failed — the workflow itself was
wrong: `compile_results` read an `updates` key its predecessor never returns; the write
step used `NOW()` and a constant `acknowledged_by` instead of the confirmation's values
and `MAX(id) + 1` instead of the tables' sequences (semantic errors C4 cannot see); the
example data used a shipment status (`shipped`) the database does not have; and the
validation steps omit `reject_reason` for valid shipments where the scenarios expected it.

After run 5, three changes so the next build cannot repeat those defects, and so
verification does not rest on what the model expected:

1. **What a write puts in each column (S1–S3, `workflow_ir/sql_semantics.py`).** C4 checks
   that a written constant is an allowed value; it cannot see that the constant is the wrong
   value. The SQL writer's repair loop now also rejects, against the catalog and the step's
   input record (with `IR_COMPILER`):
   * **S1** — a column the database numbers (a `nextval(…)` default or identity column) filled
     on INSERT, e.g. `MAX(receipt_id) + ROW_NUMBER()`: it is left out and read back with
     `RETURNING`;
   * **S2** — `NOW()`/`CURRENT_TIMESTAMP`/`CURRENT_DATE` written to a column whose name the
     input carries (`received_at`, `delivered_at`): the input's time is written
     (`COALESCE(:received_at, NOW())` is accepted);
   * **S3** — a constant written to a column the input carries and that has no fixed set of
     values (`acknowledged_by = 'customer'`); a status or result written as a constant is
     the write's own job and is not flagged.

   Writes are found in every INSERT (VALUES, SELECT and UNION by position, inside CTEs) and
   UPDATE … SET. The schema the SQL writer sees marks numbered columns `GENERATED`
   (`db_connections/engines._numbered`); discovery records identity columns in the catalog
   (`identity: true`); the SQL prompt states both rules (`tests/test_sql_semantics.py`).
2. **Example data holds only values the database allows (`systems/example_values.py`).** The
   example runs (`ScenarioBlueprintLayer`) and the run form's example (`InputSchemaLayer`)
   are checked field by field: a record field is a database field by the source the
   database contract agreed for it (`SOURCES_KEY`), else by name in the step's tables, else
   by name in the connection when every such field allows the same values. A value outside
   the field's enum domain is a repair problem (with the spelling when only case differs);
   a record still wrong after the repairs is dropped like any invalid record. The example-run
   prompt lists the allowed values (`ALLOWED VALUES`). With `IR_COMPILER` and a catalog
   only (`tests/test_example_values.py`).
3. **Scenarios start from real rows (§11.1, `verify_layers.ScenarioDesignLayer`).** When
   the workflow uses one SQL connection that has a catalog (`IR_COMPILER`), the scenario
   designer is shown its tables and the expression language and writes each scenario as
   preconditions (rows found by `find_rows`), a run input template of `$bind.field`
   values and expressions, expectations, effects and no-effects — the §11.1 format. Before
   they are accepted, each scenario is bound read-only on the live system: rows that do
   not exist, an input the run form refuses or a value the database does not allow is a
   repair problem. In the build's dry run each scenario is bound again on its own copy,
   and its input built from those rows. The scenarios are stored in the verification
   format (source `model`).

   **Provenance decides what can fail.** An expectation whose value is a bound value or an
   expression (`scenarios.is_derived`), or that a person wrote or approved, is trusted: a
   miss fails the scenario, and the expectation review may not rewrite it. A literal the
   model chose (a decision word it guessed) is advisory in both the build's dry run and
   `POST /verify`: a miss is reported under `advisory` and in the warnings, never as a
   failure, and never sent to a repair. What the run itself shows — a failed step, an output
   off its record, a re-sent write that changes rows, a status other than the expected one
   — fails a scenario whoever wrote it. A precondition that finds no rows makes the
   scenario inconclusive (the test data's fault, not repaired, not retried).

   The check before acceptance reads the live system, where personal data comes back
   masked (§6.7). The first scenario's input becomes the run form's example, so
   `find_rows(masked_values=…)` reports what it masked, the scenario records which input
   values those are (`masked_inputs`), and the example keeps its own value at each of
   them — or, when it has none there, that field keeps its example as it was. Runs on
   copies are unaffected: a copy is masked the same way when it is made. Without a
   catalog, scenarios are designed and checked as before (`tests/test_grounded_scenarios.py`;
   `tests/test_verification.py::test_a_model_guess_is_advisory_and_a_value_from_the_rows_fails`
   on PostgreSQL copies).

Still open after run 5 (each resolved below, in "Remaining items — as built"):

* The planner's requests are too large for this server's medium model within the layer
  timeouts: a timeout costs minutes before the fallback answers, because the speed
  estimate assumes "large" models are slower. → *slow models are skipped*.
* An unattended build approves its plan even when the compiled plan has C5 findings.
  → *unattended plans with blockers stop*.
* Decision tables decide one record, but this workflow's records carry a batch
  (`confirmations: [...]`); every candidate step fell back to code. → *per-item tables*.
* When the model server became unreachable near the end of a build (run 4), the last
  decisions fell back to local defaults and a degraded definition was saved as a draft.
  → *an unreachable server stops the build*.
* The database contract can stay with open problems after its repairs (34 in run 4).
  → *repairs settle*.

### Remaining items — as built (2026-12-22)

Everything the phases above left out, and the problems run 5 left open. Each is off by
default where it changes behaviour; none has run in a real build on the development
server yet (the last full build is run 5).

**Build robustness**

* **Per-item decision tables** (`expressions/decisions.py`, `step_makers/expression.py`):
  `for_each`/`as`/`into`/`carry` apply a table to each item of a list; one decision per
  item, matched rules one list per item; coverage counts per-item matches
  (`tests/test_per_item_decisions.py`).
* **An unreachable model server stops the build** (`core/decision.py`:
  `server_unreachable`, `wait_for_server`, `MODEL_SERVER_WAIT_SECONDS`): a connection
  failure waits for the server, then raises instead of falling back to local defaults, so
  no degraded draft is saved (`tests/test_model_server_unreachable.py`).
* **Slow models are skipped** (`core/decision.py`: `mark_slow`, `model_is_slow`,
  `MODEL_SLOW_COOLDOWN_SECONDS`): a model that timed out with a fallback available goes
  straight to the fallback for the cool-down.
* **Unattended plans with blockers stop** (`plan_review/layer.py`,
  `PLAN_REVIEW_BLOCK_UNATTENDED`): with nobody to ask, a plan whose compiled checks have
  blockers is not auto-approved; the build stops naming them.
* **Database contract repairs settle** (`database_contract_layer.py`: `normalise_source`,
  `restore_lost`): a repair may return only the records with problems; the rest are kept
  from the last answer, lost fields restored as optional, sources normalised
  (`col -> table`, `table(col)`) (`tests/test_database_contract_alignment.py`).
* **Example data names real records** (`systems/example_values.py`: `key_map`,
  `key_samples`, `missing_keys`; `scenario_blueprint_layer.real_block`): example runs are
  shown real business keys (masked values excluded) and an identifier that names no row
  is a repair problem unless declared `absent` (`tests/test_example_values.py`).

**Gateway**

* **Write probes generated** (`database_layer._probe_for`): a write whose operation is
  ledger-idempotent gets a SELECT that finds its result, checked as one read over a subset
  of the write's parameters and stored on the operation (`operations.update(probe=)`).
* **Operation versions kept** (`GatewayOperationVersion`, `operations._snapshot`,
  `at_version`): a step pinned to an older `op_version` runs that version; a version not
  kept is a conflict, not a silent upgrade.
* **Masks at the gateway** (`client._masks_for`, `apply_masks`): a connection policy's
  masks (hash, redact, partial) apply to what code and agents read.
* **Shared rate limits** (`GatewayRateBucket`, `limits._take_shared`,
  `GATEWAY_SHARED_LIMITS`): token buckets in the platform database (row lock on
  PostgreSQL) so several backend processes share one limit.
* **More adapters** (`gateway/adapters/`): `graphql` (introspection discovery), `soap`
  (WSDL discovery; DOCTYPE/ENTITY refused), `mcp_remote` (JSON-RPC over streamable HTTP),
  `queue` (redis, amqp, sqs; publish is external + ledger), `ldap` (RFC 4515 escaping,
  searches confined to `base_dn`) (`tests/test_gateway_adapters_more.py`).
* **Connector steps moved to api steps** (`gateway/migrate_steps.py`,
  `GET|POST /api/gateway/workflows/{name}/migration`): each connector step becomes an api
  or action step on the connector's `mcp` connection (made and discovered when missing),
  checked by `step_makers/api.check`; an argument mixing text and references stays a
  connector step with the reason; the old definition is kept as a version. Legacy HTTP
  activities are reported with the operations of API connections on the host they call
  (`tests/test_migrate_steps.py`).

**Generated code (Tool Service)**

* **V2 types** (`verifiers.type_problems`: pyright, else mypy; skipped when neither is
  installed), **V7 property cases** (`testplan.property_cases`, `VERIFY_PROPERTY_CASES`,
  only for specs without writes or HTTP fixtures), **V8 determinism re-run** with another
  hash seed (`VERIFY_DETERMINISM_RERUN`), **V9 second-model review** (`VERIFY_REVIEW`, off)
  (`tool-service/tests/test_verifier_extras.py`).

**Compiled plan (IR)**

* New checks in `workflow_ir/check.py`: **E2** (a write that can repeat needs a review on
  every path, or approval), **E3** (send/publish needs a review or approval), **E5**
  (partial completion across connections), **E6** (loop without `item_key`), **C6**
  (row limit without `on_truncation`), **C8** (decision tables compile and cover), **C10**
  (run input typed and with an example), **C11** (code ports within its grant), **C12**
  (agent prose read by code). E7 (writes no passing scenario reached) is in the
  verification report. Plan approval records what it accepted
  (`plan_review.record_approvals`: `automatic_actions`, `unreviewed_writes`,
  `partial_completion`).
* **Final check after the build** (`ir_final_check_layer.py`): the built workflow is
  lifted again with the saved queries' and operations' facts and compiled; new findings
  join the build issues. With `IR_LOWERING` (off), steps are re-wired from the lowered
  plan where the saved query takes the argument (`tests/test_ir_effect_checks.py`).

**Copies**

* **Subsets** (`systems/subset.py`): a source over `SYSTEMS_SNAPSHOT_MAX_ROWS` is copied
  as the scenarios' rows (`scenarios.required_rows` — literal precondition conditions),
  their children one level down, a sample per table (`SYSTEMS_SNAPSHOT_ROWS`, newest by
  key first) and every parent those reference (forced past the cap, so foreign keys
  hold). The manifest says `subset`, `truncated` and counts; a subset snapshot made for
  particular scenarios has its own name.
* **`container_snapshot`** (`copies.container_server`, `SYSTEMS_COPY_DOCKER`): with no copy
  server, the platform starts `platform-copies-<engine>` from the official PostgreSQL,
  MySQL or MariaDB image, published on 127.0.0.1 only, with a generated password kept in
  an owner-only file beside the copies. PostgreSQL copies are template clones there;
  MySQL/MariaDB have no templates, so the snapshot database is marked whole by a
  `_snapshot_complete` table and each copy is `CREATE TABLE … LIKE` + `INSERT … SELECT`.
  SQL Server is not supported. Tested with a stand-in for Docker (no Docker daemon here)
  and on embedded PostgreSQL for subsets (`tests/test_copy_subsets.py`).

**Verification**

* **Live progress** (`POST /api/workflows/{name}/verify/stream`): server-sent events
  `start`, `scenario_start`, `scenario`, `ping` (15 s), then `report` or `error`
  (`kind`: conflict, not_found, invalid, internal), then `done`. The run carries on if
  the client leaves.
* **Scenarios for coverage gaps** (`verification/gaps.py`,
  `GET|POST /api/workflows/{name}/coverage/gaps`): targets no passing scenario reached
  (from the latest report, else unclaimed by any scenario's source); the model designs
  one per gap on real rows; each is bound read-only on the live system and its input
  checked before it is stored, with source `gap:<target>` — not `decision:<step>:<n>`,
  which would make its decision expectation computed — so its guesses stay advisory
  until a person approves it.

**Deployment packages**

* **API connections travel** (`gateway/portable.py`): `seed/gateway.json` holds the
  gateway-owned connections and operations the api/action steps and v3 ports call — no
  secrets; each operation keeps its version, so pinned steps still match. Each
  connection's vault entry is a setup field; `bootstrap_deploy.load_gateway` imports it.
* **No code in the worker's process**: every packaged activity runs in the shipped runner
  (`bundled_tools.run_legacy`). v2 code without secrets gets no network; v2 code that
  reads secrets (it calls an API itself) gets `legacy_internet` — public addresses only,
  checked on every lookup and connect (`runner/entrypoint._public`); private, loopback,
  link-local, CGNAT and metadata addresses are refused. `PACKAGE_V2_IN_PROCESS` restores
  the old behaviour while a package is migrated (`tests/test_package_gateway.py`).

**Frontend** (type-checked and linted; not tried in a browser)

* **Notifications**: the bottom-left activity tray is gone (validation results and
  "started" notices no longer pop up). `lib/notify.ts` is the one `toast` for every
  caller: routine confirmations are not shown; errors, warnings, notices with an action
  and those marked `important` show top right (`UI_TOAST_POSITION`) and are listed in the
  notification tab, where clicking one runs its action or opens its page. Run results
  come as clickable notices that open the run (`RunNoticeToasts.tsx`).
* **Systems** page (`routes/systems.tsx`): systems, entities and fields with types and
  allowed values; personal-data class and descriptions editable; rediscover; business
  system → connection links.
* **API connections** page (`routes/connections.tsx`): add http, GraphQL, SOAP, remote
  MCP, queue and LDAP connections (vault entry by name, never a secret), test, discover
  operations, remove; move a workflow's connector steps to the gateway.
* **Decision tables** are edited in the step inspector (`DecisionTableEditor.tsx`): rules
  × input columns, outcomes as JSON, reorder, check (`/api/expressions/check`) and try
  (`/api/expressions/evaluate`).
* **Plan review** has a Checks tab (`PlanBlueprintView.tsx`): blockers first with a banner,
  each check's step selectable, its fix, and what approving with warnings accepts.
* **Versions panel**: live verification progress, "Add scenarios for these" for coverage
  gaps, and a shadow report (runs and days against the gate, regressions, decisions that
  differed from the live runs).

### Dependencies between phases

```mermaid
graph LR
    P0[Phase 0] --> P1[1 Gateway + SQL]
    P1 --> P2[2 Runner + ports]
    P1 --> P3[3 Catalog + IR]
    P2 --> P4[4 Other adapters]
    P3 --> P4
    P3 --> P5[5 Expressions]
    P4 --> P6[6 Verification + promotion]
    P5 --> P6
    P6 --> P7[7 Hardening]
```

Phases 2 and 3 can run in parallel teams after phase 1.

---

## 20. Testing the platform

### 20.1 Unit tests (backend `tests/`, tool-service `tests/`, runner `tests/`)

One test module per new module, with these mandatory cases:

| Module | Must test |
|---|---|
| `gateway/policy.py` | each rule in §4.9.2 allows and denies with the right reason |
| `gateway/idempotency.py` | key derivation stable across attempts; succeeded replay; in-progress conflict; crashed attempt with probe true/false; retryable error clears the row |
| `gateway/modes.py` | the mode table §4.8, cell by cell, with a fake adapter |
| `gateway/adapters/sql.py` | binding of each value kind per dialect; guards reject each forbidden construct; simulate rolls back and reports `RETURNING`; pool disposal |
| `gateway/egress.py` | every blocked range; rebinding (two DNS answers); redirect to a private address |
| `gateway/tokens.py` | claims cannot be altered; expired and wrong-key tokens rejected; rotation |
| `systems/sql_discovery.py` | CHECK parsing for `IN`, ranges, `BETWEEN`, enums; keys; business key choice |
| `systems/linking.py` | scoring, auto-link threshold and margin, ask path, unattended stop |
| `workflow_ir/check.py` | each diagnostic code C1–C12 and E1–E7 with a minimal failing and passing graph |
| `workflow_ir/lower.py` | each node kind lowers to a runnable step; grants created; parallel groups derived |
| `expressions/` | every platform function; type errors; decimal rounding modes |
| decision tables | hit policies; overlap and completeness detection |
| `synthesis/verifiers.py` | V1b catches embedded records and example values; does not flag domain values or declared constants |
| `runner/ports` | `not_permitted` locally; `item_key` rule; clock frozen in non-live modes |

Invariant tests `test_invariant_i1…i11` live in `backend/tests/invariants/`.

### 20.2 Integration tests

- **Adapters:** PostgreSQL, MySQL, SQL Server and SQLite in containers (`testcontainers`);
  an OpenAPI test server (FastAPI app in `backend/tests/fixtures/erp_api/` with
  idempotency-key support and pagination); an MCP test server; SFTP (`atmoz/sftp`); SMTP
  (`mailpit`); RabbitMQ.
- **Runner:** network isolation tests (§5.5); limits; pools; same results through every
  path (I5).
- **Copies:** snapshot with closure and masking from the O2C database; template clone;
  diff assertions.

### 20.3 End-to-end acceptance

`backend/tests/e2e/test_receive_verify.py` (marked `e2e`, needs Docker): loads the O2C
schema and seed into a container, registers it as `O2C_DB` (read-write), plans the
receive-and-verify workflow from the process document with model calls recorded (a
recorded model-response cassette for CI; live models in a nightly job), verifies it on a
copy, promotes it, runs it live on the container with
`test_assets/run_inputs/o2c_receive_verify_inputs.json`, and compares every result and
database change with that file's `expected` block. Then runs it again with the same run
id and asserts nothing changes.

### 20.4 Chaos and fault injection

- Kill the gateway between a SQL commit and the response; rerun; assert one receipt.
- Return 429 and 503 from the test API; assert backoff and eventual success.
- Rotate a secret mid-run; assert one retry and success.
- Fill the runner pool; assert queueing then `rate_limited`.

---

## 21. Worked example: Receive and verify product by customer

This shows how the design builds the workflow that failed on 2026-12-21. Source: the
process document `test_assets/process_documents/o2c_receive_verify_by_customer_v0_1.json`
and the prompt in `test_assets/process_templates/enterprise_ontology_instance/RECEIVE_VERIFY_EXAMPLE.md`.

### 21.1 Linking and access

- Names collected: "ERP order management" (process systems), entities shipments,
  shipment lines, order lines, customer receipts, customer returns, shipment errors,
  process events.
- `O2C_DB` description "Order to Cash demo database …" plus entity overlap 7/7 → score
  0.93, next candidate none → auto-linked, shown at review.
- Effects need `read_write`; `O2C_DB` is `read_only` → **blocker at plan review** with the
  fix. (Today this was discovered only after build, as code with a fake credential.)

### 21.2 Nodes and kinds

| Node | Kind | Why (rule) | Made as |
|---|---|---|---|
| `parse_confirmations` | — (run input) | The run input is already structured; typed from the IR | IR input `confirmations: list(Confirmation)` with `line_no: catalog:O2C_DB/customer_order_lines.line_no` (integer) |
| `fetch_context` | `data` | K2 | One read statement (the SQL in `test_assets/run_inputs/dbq_fetch_erp_shipment_context.sql`), parameter `:shipment_confirmations` as JSON text |
| `validate` | `decision` | K5 | The decision table in §9.6 (UNKNOWN_SHIPMENT, NOT_SHIPPED, DUPLICATE_RECEIPT, TIME_ORDER, QTY_MISMATCH, else recorded) |
| `derive` | `transform` | K6 | CEL expressions for `inspection_result`, `on_time`, `asn_missing`, `claim_amount`, `line_status_after` (§9.5.3) |
| `review_rejected_items` | `human_review` | K1 (process control, account representative) | Review step on the `ITEMS_REJECTED` path; shows the pending writes from simulate mode |
| `record_receipt` | `data` (write set) | K2 | Statements: insert receipt; insert returns from JSON; insert claim when damaged; update shipment; update lines; update orders when complete; insert process events. Probe: receipt exists for shipment. Idempotency: `ledger`, item key = `shipment_no` |
| `record_rejection` | `data` (write) | K2 | Insert the exception process event; `natural` via `ON CONFLICT DO NOTHING` on `(shipment_id, step, outcome, event_at)` |
| `draft_damage_notice` | `agent` | K7 | Structured output `{subject, body}`; reads typed fields only; no tools |
| `results` | `transform` | K6 | Assemble the per-confirmation result object |

No `code` step remains. If one did (for example parsing a carrier's PDF proof of delivery),
it would get `ports.files.read` for the granted folder only.

### 21.3 Types that the compiler fixes or rejects

- `line_no` is integer from the catalog; the run form and examples use integers; a pasted
  example with `"1"` is coerced at the run-input boundary only (§8.3).
- `delivered_at`, `received_at`: the run input is `datetime_aware` (people send zones);
  `shipments.departed_at` is `datetime_naive(UTC)` (the O2C server's `timezone` is
  `Etc/UTC`); the compiler requires a `to_zone('Etc/UTC')` node before the TIME_ORDER
  comparison and before writing `customer_receipts.received_at` (F6).
- `'delivered'`, `'returned'`, `'partial'`, `'damaged'`, `'open'` are checked against the
  domains of `line_status`, `inspection_result`, `return_reason`, `error_type`,
  `claim_status` (C4).
- `claim_amount` is `decimal(12,2)` (`shipment_errors.claim_amount NUMERIC(12,2)`):
  `rejected_qty × unit_price` computed in decimal, rounded half-even to 2 places.

### 21.4 Scenarios and expectations

| Scenario | Preconditions (on the copy) | Expected (provenance) |
|---|---|---|
| clean delivery | shipment `in_transit`, `ship_to_customer`, no receipt | recorded, accepted, on time, no review (computed from the table and transforms; approved at review) |
| partial with damage | shipment `in_transit`, `inter_unit_facility`, ≥ 2 lines | recorded after review; return 3 × item; claim `22200.00` open (computed: 3 × 7400.00) |
| not shipped | shipment `picking` | rejected NOT_SHIPPED; only an exception event (computed) |
| duplicate | shipment `delivered` with a receipt | rejected DUPLICATE_RECEIPT (computed) |
| time order | delivered_at before departed_at | rejected TIME_ORDER (computed) |
| quantity mismatch | accepted + rejected ≠ shipped on one line | rejected QTY_MISMATCH (computed) |
| unknown shipment | shipment number absent | rejected UNKNOWN_SHIPMENT (computed) |
| idempotent re-run | each recorded scenario re-run with the same run id | no new rows (I7) |

Every effect expectation is checked by diffing the copy (§11.4). This replaces the
hand-written `expected` block, which stays as the e2e oracle (§20.3).

---

## 22. Situations and how each is handled

| # | Situation | Handling |
|---|---|---|
| S1 | The user names a system that is not connected | K0: the build asks to connect or link it before planning that part; unattended builds stop with the reason |
| S2 | The connection is read-only but the plan writes | E1 blocker at plan review (§6.6) |
| S3 | Two connections could serve a system | Linker asks unless one scores ≥ 0.85 with margin; reads may use a read-only connection and writes a read-write one |
| S4 | A database without a copy strategy (no Docker, managed DB without branching) | Verification in `simulate` mode on a staging connection; promotion requires the user's acceptance of simulate-only for that connection; noted on the version |
| S5 | Production only, no staging | Reads in simulate with `VERIFY_READ_PRODUCTION` and the user's approval; writes simulated; shadow period recommended (`SHADOW_BEFORE_LIVE` suggested at promotion) |
| S6 | An API without OpenAPI | Operations by example (§4.6.2); planner cannot use undocumented endpoints until registered |
| S7 | An API needing per-user OAuth | Mistral connector (credentials of the triggering user) with observe-mode audit, or a stored refresh token for a service account |
| S8 | An API with no sandbox and side-effecting writes | `simulate` in verification; human review before the first live writes (E3) or a shadow period |
| S9 | Very large reads (exports) | Pagination with `page_all` and file outputs by reference; step timeout raised in the IR; grant limits raised explicitly at review |
| S10 | Binary files (PDF, images) | Files adapter with document-store references; parsing in a `code` step (`pypdf` from the vetted index) or an agent with document tools |
| S11 | Rate-limited API under load | Token bucket per connection; `rate_limited` retries with `Retry-After`; shared buckets when several gateway processes run |
| S12 | Partial failure across two systems | Compensation (§12.3); review task when compensation fails |
| S13 | Duplicate trigger (same message twice) | Same run id derivation from the trigger's event id → same idempotency keys → no double writes |
| S14 | Replay miss in tests | `test_data` fault; re-record or re-bind; never code repair |
| S15 | Secret rotated | One retry after cache drop |
| S16 | Schema changed after promotion | Drift handling (§13) |
| S17 | A step must call an internal on-premises service | Connection marked `internal` by an admin (egress guard exception); the gateway (or a gateway agent installed on-premises, §23 Q3) reaches it |
| S18 | Deployment package on a VM without Docker | Allowed only for workflows without `code` steps; otherwise `run.sh` refuses and explains |
| S19 | PII in samples sent to models | Masking (§6.7) before any prompt |
| S20 | Time zones mixed (naive database, aware inputs) | Explicit zone nodes required by the compiler (§8.3) |
| S21 | Money arithmetic | `decimal` types; rounding mode explicit in expressions |
| S22 | A decision depends on judgement ("is the damage caused in transit?") | `agent` node producing a typed outcome; scenarios assert on it with rubric checks; the decision table consumes it |
| S23 | A model proposes an operation that does not exist | C3 diagnostic back to the planner with the closest existing operations |
| S24 | Code needs a package not on the index | `dependency_error`; the generator is told to work without it, or an engineer adds it to the allow-list |
| S25 | The Mistral-hosted worker cannot reach the gateway | The worker runs the gateway as a library in-process; only the runner needs the server; the worker host runs both |
| S26 | Very long-running steps (minutes) | Runner timeout raised per node up to `RUNNER_MAX_TIMEOUT_SECONDS` (default 900); Temporal heartbeats from the step runner |
| S27 | Workflow edited in the visual builder without the IR | The builder works on the IR (phase 3 onward); legacy definitions without IR are converted by `workflow_ir/import_definition.py` (best effort, types from contracts and the catalog), with diagnostics |

---

## 23. Risks and open questions

| # | Risk or question | Mitigation or decision needed |
|---|---|---|
| Q1 | gVisor is not available on Docker Desktop (Windows/macOS) | Development uses `docker` isolation; CI and hosted environments use gVisor; promotion records isolation |
| Q2 | Copy server cost and disk for large databases | Subset snapshots with caps; template clones are cheap; copies expire after an hour |
| Q3 | On-premises systems behind firewalls | A "gateway agent": the same gateway package running inside the customer network, connected outbound to the platform over mTLS; the central gateway forwards calls for `internal` connections. Designed later; the adapter interface does not change |
| Q4 | Triggers and procedures in user databases with external side effects during simulate | Documented; connections can be marked `has_external_triggers` so verification requires a copy |
| Q5 | CEL expressiveness for some transforms | Falls back to `code`; track the fallback rate per function family and add functions |
| Q6 | Model cost of N-best generation | Code steps become rare (most nodes are declarative); `SYNTHESIS_CANDIDATES` adjustable |
| Q7 | Mistral-hosted execution and the runner | The worker host runs the runner; Mistral only schedules; no change to the SDK contract |
| Q8 | Users who need to write ad-hoc SQL at run time (reporting agents) | Agents with the SQL `query` built-in on read-only connections only, with row limits and masking |
| Q9 | Migration of existing workflows | Old definitions keep running on the legacy paths until rebuilt; a migration page lists them with the steps that would change |

---

## 24. Decision record

| ID | Decision | Options considered | Reason |
|---|---|---|---|
| D1 | All I/O through one gateway; code gets ports | Let code import drivers/SDKs with network egress filtering | Credentials would reach code; tests could not substitute copies/recordings transparently; every step would re-implement auth, pagination, retries |
| D2 | Gateway as a backend package with a server mode | Separate microservice | Deployment packages already ship the backend; one code base for in-process and runner calls; can be split out later without API change |
| D3 | gVisor containers by default | Subprocess, plain Docker, Firecracker, WASM | Best isolation available on ordinary Linux hosts with Docker tooling; WASM lacks native wheels |
| D4 | Test data from copies and recordings; expectations computed or approved | Model-written examples and fixtures (today) | Model-written expectations reward mocks and imagined APIs (F1) |
| D5 | CEL for expressions; decision tables for decisions | JSONata, JMESPath, Python subset, DMN FEEL | CEL is typed, non-Turing-complete, side-effect free, with a checker and Python implementation; decision tables are reviewable by business users; FEEL tooling in Python is weak |
| D6 | Typed IR lowered to the existing `WorkflowDefinition` | Replace the engine and definition | Keeps the worker, compiler, builder and packager working; the IR adds checking without a rewrite of execution |
| D7 | Write sets as multiple statements in one transaction | One statement per step (today) | Real processes write several tables atomically; splitting them across steps loses atomicity and complicates idempotency |
| D8 | Idempotency by ledger plus probe, without creating tables in user databases by default | Always create a table in the user's database | Many users will not allow schema changes; the probe gives correctness with an extra read; the optional table removes the probe when allowed |
| D9 | Step kind chosen by rules | Model chooses (today, `ExecutionModeLayer`) | Deterministic, explainable, testable; the model fills in, it does not decide where code is generated |
| D10 | `sqlglot` for SQL parsing | Regex classification (today) | Correct handling of dialects, CTEs, comments and functions; enables effects derivation and parameter type checks |

---

## 25. Appendices

### A.1 Type mapping from SQL

| PostgreSQL | MySQL/MariaDB | SQL Server | SQLite | Catalog type |
|---|---|---|---|---|
| `smallint`, `integer`, `bigint`, `serial` | `tinyint`(≠1), `smallint`, `int`, `bigint` | `smallint`, `int`, `bigint` | `INTEGER` | `integer` |
| `numeric(p,s)`, `money` | `decimal(p,s)` | `decimal(p,s)`, `numeric`, `money` | `NUMERIC` with declared p,s | `decimal(p,s)` |
| `real`, `double precision` | `float`, `double` | `real`, `float` | `REAL` | `number` |
| `boolean` | `tinyint(1)`, `boolean` | `bit` | `INTEGER` named `is_*`/`has_*` with CHECK 0/1 | `boolean` |
| `char`, `varchar`, `text` | `char`, `varchar`, `text` | `char`, `varchar`, `nvarchar`, `text` | `TEXT` | `string` (`text` when length > 1000 or unbounded and described as notes/description) |
| `date` | `date` | `date` | `TEXT` with date CHECK or name `*_date` | `date` |
| `timestamp` | `datetime` | `datetime`, `datetime2` | `TEXT`/`NUMERIC` named `*_at` | `datetime_naive(zone)` |
| `timestamptz` | `timestamp` (stored UTC) | `datetimeoffset` | — | `datetime_aware` |
| `json`, `jsonb` | `json` | `nvarchar` with `ISJSON` check | `TEXT` with `json_valid` | `object` (schema from samples, `inferred`) |
| `uuid` | `char(36)` | `uniqueidentifier` | `TEXT` | `string` with `format: uuid` |
| enum type, `CHECK (x IN …)` | `enum(...)`, `CHECK` | `CHECK` | `CHECK` | `enum(domain)` |
| `bytea` | `blob` | `varbinary` | `BLOB` | `file` |

### A.2 Example typed stub for a code step

```python
# ports_step.pyi — generated for step "parse_pod_pdf"
from typing import TypedDict, Literal
from ports import Result

class ReadFileOut(TypedDict):
    content_base64: str
    size: int
    content_type: str

class _CarrierFiles:
    def read(self, ref: Literal["CARRIER_SFTP.read"], path: str) -> Result[ReadFileOut]: ...

class StepPorts:
    files: _CarrierFiles

class Inputs(TypedDict):
    pod_path: str
    shipment_no: str

class Output(TypedDict):
    signed_by: str | None
    delivered_at: str        # datetime_aware
    pages: int
```

### A.3 Error types

| `error_type` | Meaning | Retryable |
|---|---|---|
| `validation_error` | Arguments do not match the input schema, or the system rejected them as invalid | no |
| `not_permitted` | Grant, access or rule denies the call | no |
| `not_found` | The record or operation does not exist | no |
| `conflict` | The system reports a conflict, or an idempotent attempt is in progress | only when `retryable: true` |
| `auth_error` | Authentication or authorisation failed after one credential refresh | no |
| `configuration_error` | Missing credential, connection disabled, adapter misconfigured | no |
| `rate_limited` | The system or the policy limits the rate | yes, after `retry_after_ms` |
| `timeout` | The deadline passed | reads and keyed writes yes; ledger writes with probe |
| `network_error` | Could not reach the system | yes |
| `upstream_error` | The system failed (5xx, driver error not caused by input) | yes |
| `output_contract_error` | The system's answer does not match the output schema | no |
| `limit_exceeded` | Rows, bytes, calls or runner resources over the limit | no |
| `replay_miss` | No recording matches (tests only) | no (fault `test_data`) |
| `copy_unavailable` | No copy could be provided (tests only) | no |
| `simulated_only` | The call cannot be simulated and the mode forbids executing it | no |
| `dependency_error` | A code step's package could not be installed (build only) | no |
| `internal_error` | A gateway or runner defect | yes once, then no |

### A.4 Recording canonicalisation example (HTTP)

Request `GET /v2/shipments/SH-700093?expand=lines&requestId=8f1c…` with header
`Authorization: Bearer …` canonicalises to:

```json
{"method": "GET", "path_template": "/v2/shipments/{id}",
 "path": {"id": "SH-700093"}, "query": {"expand": "lines"}, "body": null}
```

(`requestId` is declared volatile for the connection; auth headers are never part of the
canonical request.)

### A.5 IR fragment for the example (abridged)

```json
{
  "ir_version": 1,
  "name": "receive_verify_by_customer",
  "inputs": [{"name": "confirmations", "type": {"type": "array", "items": {"$ref": "#/defs/Confirmation"}}}],
  "nodes": [
    {"id": "fetch_context", "kind": "data", "label": "Fetch shipment context",
     "inputs": [{"name": "confirmations", "type": {"type": "array", "items": {"$ref": "#/defs/Confirmation"}}}],
     "outputs": [{"name": "context", "type": {"type": "array", "items": {"$ref": "#/defs/ShipmentContext"}}}],
     "uses": ["O2C_DB.fetch_shipment_context"]},
    {"id": "validate", "kind": "decision", "label": "Validate confirmation",
     "inputs": [{"name": "confirmation", "type": {"$ref": "#/defs/Confirmation"}},
                {"name": "context", "type": {"$ref": "#/defs/ShipmentContext"}}],
     "outputs": [{"name": "decision", "type": {"type": "string", "enum": ["recorded", "rejected"]}},
                 {"name": "reason", "type": {"type": ["string", "null"],
                   "enum": ["UNKNOWN_SHIPMENT", "NOT_SHIPPED", "DUPLICATE_RECEIPT", "TIME_ORDER", "QTY_MISMATCH", null]}}]},
    {"id": "record_receipt", "kind": "data", "label": "Record receipt and effects",
     "uses": ["O2C_DB.record_receipt"],
     "effects": [{"connection": "O2C_DB", "entity": "customer_receipts", "action": "insert", "business_key": ["shipment_id"]},
                 {"connection": "O2C_DB", "entity": "customer_returns", "action": "insert", "business_key": ["order_id", "line_no", "shipment_id"]},
                 {"connection": "O2C_DB", "entity": "shipment_errors", "action": "insert", "business_key": ["shipment_id", "error_type"]},
                 {"connection": "O2C_DB", "entity": "shipments", "action": "update", "business_key": ["shipment_no"]},
                 {"connection": "O2C_DB", "entity": "customer_order_lines", "action": "update", "business_key": ["order_id", "line_no"]}]}
  ],
  "defs": {
    "Confirmation": {"type": "object", "additionalProperties": false,
      "required": ["shipment_no", "delivered_at", "received_at", "acknowledged_by", "source", "lines"],
      "properties": {
        "shipment_no": {"$ref": "catalog:O2C_DB/shipments.shipment_no"},
        "delivered_at": {"type": "string", "format": "date-time"},
        "received_at": {"type": "string", "format": "date-time"},
        "acknowledged_by": {"$ref": "catalog:O2C_DB/customer_receipts.acknowledged_by"},
        "source": {"type": "string"},
        "note": {"type": ["string", "null"], "maxLength": 300},
        "lines": {"type": "array", "items": {"type": "object", "additionalProperties": false,
          "required": ["order_no", "line_no", "accepted_qty", "rejected_qty"],
          "properties": {
            "order_no": {"$ref": "catalog:O2C_DB/customer_orders.order_no"},
            "line_no": {"$ref": "catalog:O2C_DB/customer_order_lines.line_no"},
            "accepted_qty": {"type": "integer", "minimum": 0},
            "rejected_qty": {"type": "integer", "minimum": 0},
            "reject_reason": {"anyOf": [{"$ref": "catalog:O2C_DB/customer_returns.return_reason"}, {"type": "null"}]}}}}}}
  }
}
```
