# Run-ready workflow generation: implementation plan

Branch: `dev-3`. Date: 2026-12-20. Status: proposed, nothing built yet.

**Goal.** A workflow the orchestration layer delivers runs correctly the first time. The user never has to fix generated activities, tools or wiring after generation finishes.

**How.** Six changes:

1. The user's text, however long, is turned once into a numbered list of requirements. Every later step works from that list, and every item must be covered.
2. The plan and its workflow graph are shown to the user **before** anything is built. The user can ask for changes in a text box, and the build starts only after the user approves.
3. Test scenarios are written first. Each activity's worked examples are its slice of those scenarios, so neighbouring steps agree by construction.
4. Right after the activities are built, they are run in a chain on the scenarios. A step that fails is rebuilt on its own, with the exact failing input.
5. A final readiness check: the workflow is marked ready only when every scenario passes and every credential, connector and database it needs is reachable. Each failure is fixed automatically by the part of the pipeline that caused it.
6. Generation layers that don't depend on each other run at the same time. For example, code activities are built while agents are designed and created. Independence is declared by each layer and checked by code, never assumed.

---

## 1. Principles

1. **Decide before building.** Everything the user can change (steps, who does each step, branches, human checkpoints, data records, examples) is settled and approved before any activity, agent or library is created. Changing a plan costs a few model calls; changing a built workflow costs a rebuild.
2. **Each fact is extracted once, and each use of it can be traced.** Layers get the requirements that apply to them, not the whole raw text. Each output names the requirement ids it applied, and coverage is checked by code.
3. **Tests come from the requirements, not from the code's author.** The person who writes a function should not also write the only test that judges it.
4. **Check each piece against its real neighbours as soon as it exists.** Don't wait for the end-to-end run to find out that two steps disagree.
5. **Fix at the source, with the evidence.** Each failure goes back to the layer that owns it, along with the failing input and the difference from what was expected. No whole-workflow rewrites.
6. **Run what is independent at the same time, and prove it is independent.** Each layer declares what it reads and writes. Two layers run together only when code has checked that neither writes anything the other reads or writes.
7. **Every phase ships on its own,** behind a setting, and passes the existing backend, tool-service and frontend checks before the next phase starts.

---

## 2. Present state and target state

### 2.1 Present: why workflows fail after generation

| Problem | Where in code | Effect |
|---|---|---|
| The raw user text is the goal | `layers/workflow/inventory_layer.py:73` (`goal = ctx.query`) | The whole text is pasted into about 15 prompts. Each layer re-reads it and finds the few rules it needs on its own, so layers interpret it differently. |
| Activity specs get the whole goal | `layers/workflow/tool_gap_layer.py:120`, `layers/codegen/profiles.py` (`## Wider goal`) | The spec author has to pick the right rules out of a long text. Whatever it leaves out never reaches the code writer, which sees only the spec (`tool-service/app/synthesis/prompts/common.py` `spec_block`). |
| No coverage check on the user's own requirements | — (exists only for process knowledge: `stage:`/`control:` refs) | A rule the user wrote can drop out silently. |
| JSON cut to a character limit in prompts | `data_contract_layer.py:395,398,417`, `verify_layers.py:181-182`, `database_layer.py:304,306` | The model receives broken JSON, and fields past the cut are lost. |
| An activity's examples are written by its own spec author | `prompts_codegen.py` `ACTIVITY_SPEC_SYSTEM` | Code passes the tests the author wrote; a misread requirement passes too. |
| Neighbouring steps are first run together at the very end | `layers/__init__.py`: scenarios are designed in the "verify" stage, after compile | A mismatch between step 3 and step 4 shows up as a failed end-to-end run, far from its cause. |
| The graph exists only after everything is built | `StepTopologyLayer` needs `provisioned_agents` and `activity_bindings` (`topology_layer.py:214-241`) | The user sees the workflow only at the end. Any change means a rebuild. |
| A dry run that still fails is handed over | `verify_layers.py:984` ("the rest are listed for your review"); `WORKFLOW_DRY_RUN_REPAIRS = 2` | The user has to fix errors after generation. |
| Rewind budget is small and shared | `core/stages.py:36` `MAX_REWINDS = 2` | Validation, and any new review loop, compete for 2 rewinds. |
| The workflow pipeline runs strictly in sequence | `layers/__init__.py:171` ("Strictly sequential: every layer consumes the previous one's output") | Layers that work on separate things wait for each other. Building code activities and designing and creating agents handle different steps, yet run one after the other, so the build stage takes the sum of the two instead of the longer one. |
| The existing parallel group isn't safe for workflow layers | `core/layer.py` `ParallelGroup`, `core/context.py` `merge` | `merge` replaces `workflow_spec` as a whole and does a shallow `metadata.update`. A branch can't be a sequence of layers, and a rewind can't target a layer inside the group. It is used only for the agent facets today. |

What already works and stays: one decision per layer, data contracts (`DataContractLayer`, `_hold_to_contract`), the tool service's generate → test → repair loop with a reference check, smoke tests with rollback, prerequisites asked before building, `ask_user_with_message`, rollback of created items, and the dry run's "keep a repair only if it helps".

### 2.2 Target pipeline

New layers are in **bold**; moved layers are *in italics*. `→` means "then". Lines that start with `┌ ├ └` are lanes that run **at the same time**; the next `→` waits for all of them (Phase 6).

```
understand   ResourceInventory
             → ┌ KnowledgeContext
               ├ IndustryKnowledge
               └ **RequirementLedger**
             → GoalDecomposition → ExecutionMode
contract     ┌ DataContract
             └ *AgentArchetype*                   (moved up from plan)
plan         BuildPrerequisites
             → ┌ DatabaseContract
               └ CapabilityReuse → PatternExpansion → **PlanTopology** → *OversightPlacement*
             → **ScenarioBlueprint**
review  NEW  **PlanBlueprint** (no LLM) → **PlanReview** (asks the user: approve / change / cancel)
             ── nothing has been created up to here ──
build        DatabaseQuery
             → ┌ ActivityGap (examples = scenario slices) → **ActivityChainCheck**
               └ AgentDesign → WorkflowAgentRules → AgentProvisioning
             → **AgentHandover** (only for steps switched from code to an agent; usually nothing to do)
assemble     **StepBinding** (binding half of StepTopology, no LLM) → DataFlow
             → ┌ InputSchema (seeded from the scenario inputs)
               └ WorkflowGuardrail → WorkflowRuleSelection      (the govern stage)
check        WorkflowValidation (+ requirement coverage) → Persistence → Compilation
verify       ┌ ScenarioDesign (reuses the approved scenarios) → WorkflowDryRun (repairs routed to the owning step)
             └ **ReadinessGate**: external checks (vault, connectors, database, models)
             → **ReadinessGate**: internal checks (activity versions, agents) and the ready status
deliver      WorkflowReview → WorkflowRegistration
```

---

## 3. Phases at a glance

| Phase | What it delivers | Fixes | Size | Depends on |
|---|---|---|---|---|
| 0 | Benchmark goals and metrics | Measures before and after | S | — |
| 1 | Requirements list, coverage, no cut JSON | Large context not used | M | 0 |
| 2 | Plan graph before build, changes in a text box, approval | Late graph, costly changes | L | 1 (coverage shown in the review) |
| 3 | Scenarios first, activity examples from scenarios | Self-written tests, neighbour mismatch | M | 2 (scenarios shown in the review) |
| 4 | Chain check right after build, targeted rebuilds | Integration found too late | M | 3 |
| 5 | Repairs routed to their owner, readiness check, ready status | Errors left for the user | M | 4 |
| 6 | Independent layers run at the same time; independence checked by code | Slow generation | M | 0 for the build, assemble and verify lanes (they can ship right after Phase 0); 1–2 for the understand and plan lanes |

S = a few days, M = about a week, L = about two weeks, for one engineer. These are rough estimates, not measured.

---

## 4. Phase 0: baseline

1. Pick 8–10 real goals that fail today. Include at least 2 long-context goals (over 20,000 characters, for example a pasted policy document), and at least 2 with branching decisions and a database step.
2. Extend `backend/evals/planner_benchmark.py` to record, for each run:
   - time until the plan is shown (new) and time until delivered
   - activity builds that failed on the first attempt
   - chain-check failures (new)
   - dry-run scenarios that pass on the first run
   - repairs needed
   - final status (`ready` or `not_ready`, new)
   - requirement coverage (new)
   - number of model calls and tokens in
3. Run it on the current `dev-3` and save the numbers in `backend/evals/results/baseline.json`.

---

## 5. Phase 1: requirements list (the "ledger")

### 5.1 What it is

`RequirementLedgerLayer` runs after `IndustryKnowledgeLayer` and before `GoalDecompositionLayer`. It turns the user's text into atomic items:

```json
{"id": "req:dti_limit", "type": "threshold",
 "text": "Decline when debt-to-income is above 43%.",
 "quote": "applications with a DTI over 43% must be declined",
 "source": "request"}
```

- **Types:** `rule`, `formula`, `threshold`, `field` (a data item and its format), `output` (something the workflow must produce), `exception` (an edge case and how it is handled), `data_source`, `integration`, `constraint` (non-functional: approvals, timing, who may see what), `out_of_scope`.
- **`quote` must be word-for-word from the source.** Code checks this after whitespace is normalised. An item whose quote isn't found is sent back once, then dropped and logged. This catches invented requirements.
- **Long text:** split into chunks of `LEDGER_CHUNK_CHARS` (default 8,000) on paragraph boundaries, with a small overlap. Extract from all chunks in parallel, then merge in one call that removes duplicates and keeps the ids stable.
- **Short goals (under about 1,500 characters):** one call, no chunking.
- Attached documents that are part of the request go through the same extraction, with `source` set to the file name.

### 5.2 How layers use it

- `WorkflowSpec` gains `ledger: list[dict]` and `goal_summary: str` (at most 1,000 characters). `spec.goal` keeps the raw text for storage and display only.
- A new helper, `goal_block(spec, *, types=None, capability_id=None)` in `layers/workflow/base.py`, returns the summary plus the matching items. Every prompt that now formats `goal=spec.goal` switches to it:
  - decomposition gets everything
  - topology gets rules, thresholds, exceptions and constraints
  - data contract gets fields, outputs and data sources
  - guardrails get constraints
- `GoalDecompositionLayer` gives each capability `requirement_refs`, the same way it gives `process_stage` today. `CapabilitySpec` gains `requirement_refs: list[str]`.
- `CodeNeed` gains `requirements: list[dict]`, holding only that capability's items, and loses its use of the whole `goal`.
  - `RequirementProfile.author_user` renders them as `## Requirements this activity must meet (verbatim)` instead of `## Wider goal`.
  - The spec author returns `requirement_refs`.
- The items also go to the tool service, so the code writer sees the exact rule and not just the spec author's paraphrase. Add `requirements` to `CodeRequirement.as_request` (`core/specs.py`), `SynthesizeRequest` (`tool-service/app/schemas.py`) and `SynthesisSpec` (`tool-service/app/synthesis/spec.py`), and a `requirements_block` in `prompts/common.py` next to `industry_block`.

### 5.3 Coverage checks (code, no LLM)

- **After decomposition:** every item except `out_of_scope` is referenced by at least one capability. Missing items go back to decomposition through the existing repair-issues path (`core/stages.repair_block`), once.
- **Spec preflight** (`layers/codegen/preflight.py`):
  - every `rule`, `formula` and `threshold` item assigned to the activity appears in its `requirement_refs`
  - every `threshold` has a worked example on each side of the limit
  - a miss is a preflight issue, so the spec goes back to its author like any other rejection
- **`WorkflowValidationLayer`:** a final coverage table is stored on the workflow and shown in the review. Uncovered items are a warning here, because the user already saw them in the plan review in Phase 2.

### 5.4 Stop cutting JSON

Add `fit_json(value, limit)` in `core/decision.py`. It drops whole records or list items, least relevant first, and appends `"…N more omitted"`. It never cuts text mid-way. Replace the slices listed in §2.1.

### 5.5 Tests

- extraction merge and id stability
- quote checking
- chunking on a 40,000-character fixture
- `goal_block` filtering
- the decomposition coverage repair
- the preflight threshold rule
- the tool-service prompt includes the requirements block

---

## 6. Phase 2: plan preview, changes and approval

> **As built (differs from 6.1 below).** A rewind re-runs every layer from its target onwards, including the ones that create agents, so validation must never rewind to a layer before the build. Therefore:
> - `PlanTopologyLayer` (`plan_topology`, before the build) plans the structure and keeps it in `ctx.metadata["planned_topology"]`.
> - There is no separate `StepBindingLayer`: `StepTopologyLayer` keeps its name and place after the build. With an approved plan it binds it step by step without a model call; only when validation sends problems back does it ask the model, starting from the approved plan. The validation owner map is unchanged.
> - `OversightPlacementLayer` stays after the build. The blueprint previews it by running the same `place()` on a copy of the plan.
> - Fixed on the way: oversight used to read `spec.dag`, which does not exist until data flow runs after it, so on a fresh build it placed nothing. It now works on the topology, and data flow keeps the config of the steps it adds (`keep_config`) and each agent step's `archetype`.
> - A change round also remembers settled prerequisites (`build_prereqs.layer.MEMORY_KEY`), so you are asked again only about new needs.

### 6.1 Split topology into structure and binding

- **`PlanTopologyLayer`** (LLM, before build, rewindable):
  - Decides the graph: steps with **ids equal to capability ids**, edges, conditions with their branches, parallel groups, and extra `transform`/`condition` steps.
  - Has no `agent_id` or `tool_name` yet. It uses the structure parts of the current `STEP_TOPOLOGY_*` prompts.
  - Keeps `_repair_fan_outs` and `_dependency_order`.
  - Reused agents are known already (`CapabilityReuseLayer` sets `reuse_agent_id`), so they appear as "reuse".
- **`OversightPlacementLayer`** moves into the plan stage, after `PlanTopology`. It works on structure only. Verify that no part of it reads bindings.
- **`StepBindingLayer`** (no LLM, after build) fills `agent_id`, `tool_name` and `connector_id` per step from `provisioned_agents`, `activity_bindings` and `connector_id`, keyed by capability id, and writes `spec.topology` exactly as `StepTopologyLayer` does today. `DataFlowLayer` and everything after it stay the same.
- If a binding is missing (a build failed and the user chose "manual"), it is handled the way it is today.

### 6.2 The blueprint

`PlanBlueprintLayer` (no LLM) assembles `ctx.metadata["plan_blueprint"]`, which is also emitted as a `plan_blueprint` event:

| Part | Content |
|---|---|
| `steps` | id, name, purpose, **who does it** (agent, code activity, integration, database query, human review, condition), new or reused (and what is reused), records it reads and writes, requirement ids it covers |
| `edges` | from, to, branch label for conditions |
| `records` | the data contract: each record's fields, types and units, and which step produces and reads it |
| `requirements` | the ledger with coverage: each item → steps, uncovered items highlighted, items marked out of scope with the reason |
| `scenarios` | the example runs from Phase 3: input, the expected record after each step, the final outcome |
| `needs` | credentials, connectors and databases the build and runs need, and their state (settled or still to ask) |
| `build_summary` | activities to build, agents to create, libraries, an estimated build time from past runs (`app.core.model_speed`) |
| `round`, `diff` | which review round this is, and what changed since the last round (added, modified, removed steps and records) |

### 6.3 Asking the user

`PlanReviewLayer` calls `plan_control.ask_user_with_message`:

- `kind="plan_review"`, with the blueprint as the question
- options `["approve", "change", "cancel"]`, `message_options=["change"]`
- timeout `PLAN_REVIEW_TIMEOUT_SECONDS` (default 1,800). The default 120-second decision timeout is too short to read a plan. "Keep waiting" already exists.

What each answer does:

- **approve** → the build continues with exactly this plan.
- **cancel** → stop. Nothing has been created, so there is nothing to roll back. The blueprint stays in the run report.
- **change** with text → see §6.4.
- **No answer before the deadline** → `PLAN_REVIEW_ON_TIMEOUT` (default `cancel`, because the user asked to confirm before building; see §12).
- **Not an interactive run** (the plain streaming endpoint or API callers; `can_ask` is false) → approve, so existing callers keep working.

### 6.4 Applying a requested change

1. **Record the change as requirements.** The message is turned into ledger items with `source: "plan_review"`, for example `req:change_1_dti_45`, using the same extraction (one call). The change then reaches the code like any other requirement. Without this, "use 45% instead of 43%" would change the plan but not the activity.
   - An item that contradicts an earlier one marks the old item `superseded_by`.
2. **Decide where to restart.** A small routing call (`PlanChangeRouter`) picks the earliest layer the change affects:
   - `goal_decomposition`: steps added or removed, or work redefined
   - `execution_mode`: agent vs code vs integration
   - `data_contract`: fields or records
   - `plan_topology`: order, branches, parallel steps
   - `oversight_placement`: human checkpoints
   - `scenario_blueprint`: examples only

   It also rewrites the message as a short checklist. If routing fails, start from `goal_decomposition`.
3. **Re-run from there** through the existing rewind mechanism, with the checklist and the previous plan as repair input: "change only what is asked; keep ids and everything else".
   - Make `GoalDecompositionLayer`, `ExecutionModeLayer`, `DataContractLayer`, `PlanTopologyLayer` and `ScenarioBlueprintLayer` `rewindable`.
   - Plan-review rewinds get their **own counter** (`PLAN_REVIEW_MAX_ROUNDS`, default 5), separate from validation's `MAX_REWINDS`. Add a `budget_key` argument to `core/stages.request_rewind` and to `Pipeline._rewind`.
   - `Pipeline._restore` must keep across a rewind: the review counter, the ledger's `plan_review` items, the previous blueprint (for the diff), and settled prerequisites.
4. **Rebuild the blueprint with a diff and ask again.**

### 6.5 Frontend

- **`src/components/graph/fromBlueprint.ts`:** turns blueprint steps and edges into React Flow nodes and edges, reusing `layoutGraph` (dagre) and the step node from `nodes.tsx`, with:
  - a colour or icon per "who does it"
  - a "new" or "reuse" badge
  - a requirement count
  - diff rings from `StepDiffKind` for added, modified and removed steps
- **`src/components/plan/PlanBlueprintView.tsx`:**
  - the graph on the left
  - selecting a step opens its details: purpose, records in and out, the requirements it covers, who does it and why (`mode_rationale`)
  - tabs: **Requirements** (coverage, uncovered first), **Data** (records), **Example runs** (scenarios, step by step), **Needs** (credentials and integrations), **Build** (what will be created)
- **`PlanDecisionPanel.tsx`:** for `kind === "plan_review"`, open a full-width review instead of the small dialog, with:
  - a text box for changes, with a placeholder like "e.g. add a manager approval before the loan is paid out"
  - buttons **Approve and build**, **Request changes**, **Cancel**
  - the existing countdown and "Keep waiting"
- **`routes/workflows.new.ai.tsx`:** show a "Review the plan" stage in the timeline and keep the last blueprint visible during the build, so progress can be drawn on the approved graph.
- **`src/api/runs.ts`** and **`src/types`:** add the `plan_review` decision type and the `PlanBlueprint` type.

### 6.6 Tests

- `StepBindingLayer` produces the same `topology` as today's `StepTopologyLayer` on recorded fixtures
- a change round re-runs from the routed layer only
- the review counter is independent of `MAX_REWINDS`
- `_restore` keeps the review state
- non-interactive runs approve automatically
- timeout follows the setting
- frontend `tsc` and `vite build` pass
- a component test for `fromBlueprint`

---

## 7. Phase 3: scenarios first

> **As built (differs from 7.1–7.3 below).**
>
> - **Where the runs live:** `ctx.metadata["scenario_blueprint"]`, written by `layers/workflow/scenario_blueprint_layer.py`, which runs after `plan_topology` and before the review. A change request can restart at it alone (`restart_at: "scenario_blueprint"`). Settings: `SCENARIO_FIRST`, `SCENARIO_FIRST_COUNT`.
> - **No separate `input` field.** The run input is the run-input records inside `records`. Free text a model writes is `null` in a run. A slice fills it with a placeholder on the input side and leaves it out on the output side.
> - **Invalid runs are dropped.** Runs still failing their checks after the repairs are left out, not used: a fixed example must not be wrong. If none pass, each activity writes its own examples, as before.
> - **Fixed examples are merged, not checked.** `requirement_from_answer` puts the slice first, exactly as given, and keeps the author's own examples whose inputs differ. So an author can't change one, and there's no "examples unchanged" preflight.
> - **A dispute doesn't re-derive the record.** It's recorded (`example_disputes` event) and the example stays. The tool service's independent reference check still corrects an example the rules disagree with (`corrected_examples`). Updating the run from that correction is left to Phase 4.
> - **Agents** get their slice in the design prompt (`design_layer._example_runs`), not as an output-contract stub. The Phase 4 stubs read the same runs.
> - **The dry run:** approved runs become scenarios (`dry_run_scenarios`). Code steps are expected to match every figure; agent steps only their flags and enum decisions, since a figure an agent judges varies. Without a database and with enough valid runs, `ScenarioDesignLayer` makes no model call. With a database, the runs guide the designer, which swaps in identifiers the database holds.
> - **The run form's example** is the typical run's input (`input_schema_layer._approved_example_block`).
> - **Tests:** `backend/tests/test_run_ready_phase3.py` (21).

### 7.1 `ScenarioBlueprintLayer` (LLM, in the plan stage, rewindable)

Designs `SCENARIO_FIRST_COUNT` (default 3) scenarios: the typical case, plus one per decision outcome and threshold from the ledger and the process rules. Each scenario holds:

- `input`: values for the run-input records of the data contract
- `records`: the expected value of **every record** after the step that produces it
- `outcome`: the expected final result
- `covers`: the requirement ids it tests

Checks done by code:

- each record validates against its contract schema (`jsonschema`)
- records are stored by record name, so the record step A produces is by construction the record step B reads
- each `threshold` item has a scenario on each side of the limit
- composed text (letters, summaries) is not given exact values; `profiles.drop_composed_text` already handles this

Derived numbers: the prompt asks for the calculation in `note`. If the tool service's reference check later corrects a value (`corrected_examples`), the scenario record is updated, and steps downstream of it are re-checked in Phase 4.

### 7.2 Activity examples are the scenario slices

In `ActivityGapLayer`, for each activity:

- `CodeNeed.examples` = for each scenario, input = the records it consumes (mapped to its parameter names by the contract), output = the record it produces
- `ACTIVITY_SPEC_SYSTEM` changes from "write 3 worked examples" to "these examples are fixed: write a description that produces them; you may add more"
- preflight checks that the given examples are present and unchanged
- if the author thinks an example is wrong, it returns `example_disputes` with a reason. That runs one focused `ScenarioBlueprintLayer` call for that record, and the correction is logged in the run report.

### 7.3 Downstream uses

- **Agent steps:** the scenario's expected record becomes that agent's output expectation (`workflow_engine/output_contracts.py`) and its stub in Phase 4.
- **`InputSchemaLayer`:** seeded from the scenario inputs, so the run form's example is a real scenario.
- **`ScenarioDesignLayer`** (verify stage): reuses the approved scenarios and only adds edge cases. `_align_example` stays.

### 7.4 Tests

- slices map to parameter names correctly
- the preflight "examples unchanged" check
- a dispute triggers a re-derive of one record
- the threshold coverage rule
- the dry run uses the approved scenarios

---

## 8. Phase 4: chain check right after build

> **As built.** `layers/workflow/chain_check_layer.py`, right after `activity_gap`. Settings: `CHAIN_CHECK`, `CHAIN_CHECK_REBUILDS`.
>
> - **Executions are cached** by activity version and input. After a rebuild, only the rebuilt step runs again, plus any later step whose input actually changed.
> - **After a failure, later steps are fed the run's record**, so one wrong step is reported once.
> - **Rebuilds** go through `code_rebuild.rebuild_from_failure`, with the failing input and the expected record, and `update_workflows=False`. Only activities this plan built are rebuilt (`activity_built`, with version ids in `activity_tool_ids`); a reused, shared activity is reported, not rebuilt.
> - **When the reference check disagrees with a run.** If the tool service's reference check corrects the run's record for the failing input, the run takes the correction. Records computed from it are marked `stale`: they're no longer compared by value here, nor expected by the dry run.
> - **Activities that call a live service or write data** are stubbed with the run's record, not run.
> - **Still failing:** the user gets the usual build-failed question: rebuild with a note, an agent does the step, roll back, or keep it. "Keep" records an `activity.chain_check` warning for the Phase 5 gate.
> - **Tests:** `backend/tests/test_run_ready_phase4.py` (14).

### 8.1 `ActivityChainCheckLayer` (no LLM, after `ActivityGapLayer`)

For each scenario, walk the plan topology in dependency order:

- **Activity steps:** run the built activity through the same execution path the smoke test uses (`layers/codegen/smoke.py`). Its input is built from the **actual** outputs produced so far, not the expected ones.
- **Agent, connector, database and human steps:** use the scenario's expected record as a stub.
- **Compare** the actual output with the expected record, using the tool service's `values_match` rules: exact for numbers (with rounding), codes, enums, ids and copied values; composed text is ignored. Also flag schema-legal surprises: a missing optional field, an int where a float is expected, extra nesting.

This catches what the per-activity smoke test cannot: the activity fed by its real upstream output instead of its own example.

### 8.2 When a step fails

1. Rebuild only that activity, through the code-requirement pipeline with `origin="feedback"`:
   - `must_succeed = [failing input]` (already supported: `RequirementContext.must_succeed`)
   - issues = the field-by-field difference
2. Do this up to `CHAIN_CHECK_REBUILDS` times (default 2). Then re-check that step and the steps after it.
3. If it still fails, use the existing `plan_control.ask_build_failed` flow (retry with a message, use an agent for this step, roll back, or manual), with the evidence attached.

### 8.3 Tests

- a chain with a deliberately renamed field fails at the right step
- a rebuild receives `must_succeed`
- stubs are used for non-activity steps
- re-checking runs only the failed step and those after it

---

## 9. Phase 5: run-ready gate

> **As built (differs from 9.1–9.3 below).** Settings: `RUN_READY_GATE`, `RUN_READY_REPAIR_ROUNDS` (4), `RUN_READY_BLOCK_REGISTRATION`.
>
> - **Routing without rewinds.** A rewind re-runs every layer after its target, persistence and compilation included. So nothing here rewinds:
>   - Each design problem is classified (`verify_layers.classify`: activity, wiring, agent, input or other).
>   - An **activity** problem rebuilds that activity (`rebuild_failed_activities`). The rebuild gets the exact arguments the step received in the run (`step_inputs`, from `_resolve_arguments` on the run's variables) and the scenario's expected values for that step. It goes through `rebuild_from_failure(update_workflows=True)`, which re-pins the step.
>   - **Every other problem** goes to the existing AI repair, each one labelled with its kind and step.
>   - "Keep a repair only if it helps" applies to both, through the existing snapshot and restore.
>   - Only activities this plan built are rebuilt.
> - **What the gate checks** (`layers/workflow/readiness_layer.py`, after the dry run):
>   - what the build left open: failing scenarios, chain-check failures, unbuilt or deferred activities;
>   - live: activity versions approved, secrets in the vault, connectors existing and active, database statements tried on the real connection (always rolled back), agents existing.
>   - **Not checked yet:** model availability.
>   - A check that can't run is listed as *unchecked*, not as a problem. An empty version lookup counts as unchecked, since the tool service answers `[]` both for a missing tool and when it's down.
> - **Blocking uses the existing path.** `verification_state` also requires readiness, so the review defaults to "keep as draft", and registration happens only on an explicit "accept". A "test" in the review re-runs the gate.
> - **Stored on the workflow:** `WorkflowDefinition.readiness`, outside the semantic hash. It's shown as a badge on the workflow list and page.
> - **Tests:** `backend/tests/test_run_ready_phase5.py` (26). Two existing test helpers now also set `RUN_READY_REPAIR_ROUNDS`.

### 9.1 Repairs routed to the step that caused them

Extend `layers/workflow/issue_owners.py` with run-time failure kinds from `workflow_engine/failures.py`:

| Failure in the dry run | Fixed by |
|---|---|
| Activity raised an error or returned a wrong value | Rebuild that activity with the failing input as `must_succeed` (as in Phase 4) |
| Template or argument wiring (missing variable, wrong path, wrong type) | Rewind `data_flow` with the failure |
| Condition took the wrong branch, or could not be evaluated | Rewind `data_flow` (the condition expression) |
| Agent output does not match its record | Agent instruction fix and structured output (`output_contracts`), through the revision pipeline's agent fix |
| Run input rejected | Rewind `input_schema` |
| Model service did not answer | Retry, never repair (already done) |
| Anything else | The existing "Refine with AI" repair, as the fallback |

`RUN_READY_REPAIR_ROUNDS` (default 4) replaces `WORKFLOW_DRY_RUN_REPAIRS` for routed repairs. Each round fixes only the failing steps. "Keep a repair only if it helps" stays.

### 9.2 `ReadinessGateLayer` (no LLM, after the dry run)

Live checks of what the dry run stubbed:

- every credential the workflow reads exists in the vault (or the tool service environment)
- every connector responds and lists the tools the steps call
- every database statement passes `EXPLAIN` on the real connection (read-only)
- every bound activity version is approved and active
- every agent exists, and is served if the runtime requires it
- every model id the steps use is available

### 9.3 Status

- **`ready`:** all scenarios pass and every readiness check is green. This is the only status that is registered without asking.
- **`not_ready`:** for each remaining problem: the step, the cause in plain words, what was tried, and one-click options (rebuild with my instruction, use an agent for this step, accept as is). `WorkflowReviewLayer` shows this, and registration needs an explicit "accept as is" (`RUN_READY_BLOCK_REGISTRATION`, default on).
- Stored on the workflow definition, and shown on the workflow list and page.

This guarantees that the approved scenarios run, not every possible input. The way to widen it is more and better scenarios (Phase 3), which the user sees and can add to in the plan review.

### 9.4 Tests

- each failure kind is routed to its owner
- routed repairs touch only the failing steps
- each readiness check, with fakes for vault, connector and database
- `not_ready` blocks registration unless accepted

---

## 10. Phase 6: run independent layers in parallel

> **As built (differs from 10.1–10.3 below).** Setting: `PIPELINE_PARALLEL`. Checking each group against the code changed what is run together:
>
> - **Build: on.** `Concurrent("build_lanes")` in `core/concurrent.py` runs two lanes at once: activities (`activity_gap` → `activity_chain_check`) and agents (`agent_design` → `agent_rule_selection` → `agent_provisioning`). `AgentHandoverLayer` comes after both, and does two things:
>   - It makes agents for steps handed over during the build. The activity lane records them in `handed_to_agent`. Provisioning only creates agents that were designed, so a step switched mid-lane is never half-made.
>   - It applies the chain check's run corrections. Inside a group they're held in `scenario_corrections`, because the agent lane reads the runs.
> - **Understand: changed.**
>   - The knowledge layers can't be lanes: they wrap the rest of the pipeline, recording what was used after the plan, and the industry layer ranks against the process pack.
>   - Instead, `RequirementPrefetchLayer` (hidden) starts reading the requirements in the background. That's the slow call on a long request, and it needs only the goal. `RequirementLedgerLayer` takes the result.
>   - The task is kept on the context, not in metadata, which rewinds deep-copy.
> - **Assemble: not done.** The guardrail prompt includes `spec.dag`, which the input-schema layer rewrites, so the result would depend on timing.
> - **Contract, Plan, Verify: not done.** Phase 2 and Phase 3 put the plan graph and the example runs between them, and the gain was small.
> - **Declarations.**
>   - Layers declare `reads`, `writes` and `appends` (shared, append-only lists such as `meta.build_issues` and `meta.created`). `Concurrent` refuses at build time a lane that writes what another uses, or a layer that declares nothing.
>   - Instead of recording proxies, a test checks that every metadata key a lane module touches is declared.
>   - The shared step fields (`capabilities.plan`) are read by both lanes. The one write to them, handing a failed activity to an agent, is settled by the hand-over.
> - **Rewinds:** a rewind to a layer inside a group re-runs the whole group from the group's snapshot, not only that lane.
> - **Failures:** a failed lane stops the other lanes from starting another layer; the layer each is in finishes. A rollback chosen inside a group waits until every lane has stopped, then removes everything created, including the other lane's items. The first error is raised after that.
> - **Questions:** `LiveRun.ask` holds a lock, so questions come one at a time, and each carries the lane label, shown in the dialog.
> - **Timeline:** each lane is drawn with its layers, their live steps and their cards.
> - **Tests:** `backend/tests/test_run_ready_phase6.py` (21), with stub layers; including a test that parallel and sequential runs give the same plan.
>   - **Not done:** an end-to-end comparison on the real build layers. The live benchmark (`planner_benchmark.py --compare`) should be run with `PIPELINE_PARALLEL` on and off.

### 10.1 What runs together

These groups come from what each layer reads and writes today: `spec.*` fields, capability fields and `metadata` keys. The "check" column says what the tests in §10.3 must confirm before a group is switched on.

| Group | Lanes that run together | Why they are independent | Check |
|---|---|---|---|
| Understand | KnowledgeContext · IndustryKnowledge · RequirementLedger | All three read the goal and the inventory's scope. Each writes only its own pack (process, industry, ledger). | — |
| Contract | DataContract · AgentArchetype | DataContract writes the records and `cap.inputs`/`cap.outputs`. Archetype writes `cap.archetype` for agent steps. | That Archetype does not read `cap.inputs`/`cap.outputs`. If it does, this group is dropped. |
| Plan | DatabaseContract · (CapabilityReuse → PatternExpansion → PlanTopology → OversightPlacement) | DatabaseContract changes the records of database steps. The other lane decides reuse and the graph, which don't read record fields. ScenarioBlueprint waits for both lanes. | That PlanTopology and OversightPlacement don't read `data_contract`. |
| Build | (ActivityGap → ActivityChainCheck) · (AgentDesign → WorkflowAgentRules → AgentProvisioning) | They handle different steps: activities take `kind == "activity"`, agents take `kind == "agent"`. Each writes its own bindings. | See the hand-over below. |
| Assemble | InputSchema · (WorkflowGuardrail → WorkflowRuleSelection) | All read the wired graph (`spec.dag`). InputSchema writes the run inputs; the guardrail lane writes `spec.guardrails` and `spec.rules`. | That neither lane reads what the other writes. |
| Verify | (ScenarioDesign → WorkflowDryRun) · ReadinessGate external checks | External checks (vault, connectors, database `EXPLAIN`, models) don't depend on the dry run. Checks of activity versions and agents run after the dry run, because its repairs can rebuild them. | — |

The build group saves the most time: the build stage then takes as long as its longer lane instead of the sum of both. The Phase 0 benchmark records time per stage so the gain is measured, not assumed.

**The hand-over in the build group.** When an activity can't be built, the user can choose "use an agent for this step" (`tool_gap_layer.py:217`, `cap.kind = "agent"`). Today that works because agents are designed after activities. With the lanes running together, the agent lane has already taken its list of steps. The new `AgentHandoverLayer` runs after both lanes. It designs, applies rules to and creates agents for just those switched steps, using the same three layers on that subset. With nothing switched, it does nothing.

`DatabaseQueryLayer` stays first in the build stage. It is quick, and a database step it can't serve is handed to an agent or an activity, which both lanes need to know.

### 10.2 A parallel stage the workflow pipeline can use

New `Concurrent` entry in `core/layer.py`, next to `ParallelGroup`. `ParallelGroup` stays as it is for the agent pipeline.

- **Lanes are sequences.** `Concurrent("build_lanes", [[ActivityGapLayer(), ActivityChainCheckLayer()], [AgentDesignLayer(), WorkflowAgentRulesLayer(), AgentProvisioningLayer()]])`. Each lane is a small chain of its own. The group calls `next(ctx)` once, after every lane has finished.
- **One shared context, no merge.** All lanes work on the same `ctx` and `workflow_spec`. This is safe because §10.3 proves their writes don't overlap, and everything runs on one event loop. It avoids the copy-and-merge step that makes `ParallelGroup` unsafe for workflow layers.
- **Same per-layer handling as the main chain.** Move the per-layer code in `Pipeline._execute` (`_make_next`: events, spans, logs, snapshots) into one `run_layer()` function that both the main chain and the lanes use. Timeline rows, traces and layer summaries then behave the same in a lane.
- **Rewinds into a lane.** The pipeline maps each lane's layers to the group's position. A rewind to a layer inside a lane (for example from validation to `input_schema`) restores the snapshot, re-runs **only that lane** from that layer, keeps the other lanes' results (they don't read anything that changed, which §10.3 proves), then continues after the group.
- **Failures.**
  - A lane that raises or sets `ctx.error` sets `ctx.stop_requested`.
  - Pure decision lanes (model calls only) are cancelled at once.
  - Lanes that create things (activities, agents, libraries) check `stop_requested` between items, so nothing is left half-created and unrecorded.
  - Only after every lane has stopped does a rollback the user chose run (`plan_control.roll_back_plan`). Otherwise a rollback could race with a lane that is still creating.
- **Questions to the user are asked one at a time.** An `asyncio.Lock` in `plan_control.ask_user_with_message` and `build_prereqs.ask` ensures that. The question carries the lane's name, for example "Activities" or "Agents". The other lanes keep working while one waits for an answer.
- **Load stays bounded.** Model calls still go through the shared gate (`DECISION_CONCURRENCY` in `core/decision.py`), and builds through `TOOL_SYNTHESIS_CONCURRENCY`. More lanes means more calls in flight, so raise `DECISION_CONCURRENCY` to at least the widest group's lane count plus each layer's own concurrency, and watch rate-limit retries in the benchmark.

### 10.3 Making sure the lanes really are independent

1. **Each layer declares what it reads and writes.**
   - Add `reads` and `writes` class attributes on `Layer`, listing resource names such as `capabilities.agent`, `capabilities.activity`, `data_contract`, `archetypes`, `topology`, `dag`, `guardrails`, `rules`, `input_schema`, `meta.activity_bindings` and `meta.created`.
   - When the pipeline is assembled, `Concurrent` checks every pair of lanes: nothing one lane writes may be read or written by another.
   - A clash stops start-up with a message naming both layers and the resource. A unit test does the same check, so it fails in CI before any deployment.
2. **The declarations are checked against what layers really do.**
   - A test runs each workflow layer on recorded fixtures with a fake model. `WorkflowSpec`, each `CapabilitySpec` and `ctx.metadata` are wrapped in recording proxies that log every attribute and key read or written.
   - The test fails if a layer touches anything it did not declare. This keeps the declarations true when someone changes a layer later.
3. **Parallel gives the same result as sequential.** The benchmark fixtures run twice with a deterministic fake model, once in sequence and once in parallel. The saved workflow definitions, created items and requirement coverage must be identical.
4. **Off switch.** With `PIPELINE_PARALLEL` off, the same layers run one after the other in lane order: exactly today's behaviour, and the fallback if a problem shows up.

### 10.4 Frontend

- `components/pipeline/PipelineTimeline.tsx` already draws `concurrent` blocks for the agent facets. Extend it to draw lanes with several layers each, side by side, each lane with its own active, done and failed state.
- `describe()` for `Concurrent` returns `{"concurrent": [{"name", "label", "layers": [...]}]}`.
- The question dialog shows which lane asked.

### 10.5 Tests

- the clash check refuses two lanes that write the same resource
- the read/write recording test for every workflow layer
- sequential and parallel runs give identical results
- a rewind into one lane re-runs only that lane
- a lane failure stops the other lanes before a rollback runs
- questions from two lanes are asked one at a time
- the agent hand-over designs and creates exactly the switched steps
- the timeline draws lanes (frontend `tsc` and `vite build`)

---

## 11. Cross-cutting work

### 11.1 Settings (settings registry: `app/app_settings/catalog.py`)

| Setting | Default | Phase |
|---|---|---|
| `REQUIREMENT_LEDGER` | on | 1 |
| `LEDGER_CHUNK_CHARS` | 8000 | 1 |
| `WORKFLOW_PLAN_REVIEW` | on | 2 |
| `PLAN_REVIEW_TIMEOUT_SECONDS` | 1800 | 2 |
| `PLAN_REVIEW_MAX_ROUNDS` | 5 | 2 |
| `PLAN_REVIEW_ON_TIMEOUT` | cancel | 2 |
| `SCENARIO_FIRST` | on | 3 |
| `SCENARIO_FIRST_COUNT` | 3 | 3 |
| `ACTIVITY_CHAIN_CHECK` | on | 4 |
| `CHAIN_CHECK_REBUILDS` | 2 | 4 |
| `RUN_READY_GATE` | on | 5 |
| `RUN_READY_REPAIR_ROUNDS` | 4 | 5 |
| `RUN_READY_BLOCK_REGISTRATION` | on | 5 |
| `PIPELINE_PARALLEL` | on | 6 |
| `DECISION_CONCURRENCY` (exists) | raise to fit the widest group | 6 |

With each setting off, the pipeline behaves exactly as it does today.

### 11.2 Data changes

- **Workflow definition:** new JSON fields `requirements` (the ledger with coverage), `scenarios` (approved) and `readiness` (status and problems). Revisions and runtime rebuilds keep traceability.
- **Stored code requirement** (backend and tool service): `requirements` and `requirement_refs`.
- **Run report** (`runs/report.py`): `plan_blueprint` and each review round with its message and diff.

### 11.3 Events

`plan_blueprint`, `decision_required` with kind `plan_review`, `ledger` (summary counts), chain-check sublayers, and `readiness`.

### 11.4 Checks per phase

- backend `pytest`
- tool-service `pytest`
- frontend `tsc` and `vite build`
- the Phase 0 benchmark, compared with the baseline

A phase is done when its own numbers improve and none of the others get worse.

---

## 12. Risks and open questions

1. **Prerequisites before or after approval.** `BuildPrerequisitesLayer` asks for credentials and database connections before the review, because `DatabaseContractLayer` needs the real tables. The plan keeps that order and remembers settled answers across change rounds. Alternative: show needs in the review and ask after approval, at the cost of database records not yet being final in the preview. **Decision needed.**
2. **Timeout on the review.** The default is `cancel`, so nothing is built without confirmation. Alternative: auto-approve after the deadline. **Decision needed.**
3. **Not ready after all repairs.** The default blocks registration until the user accepts explicitly. **Decision needed.**
4. **Topology split.** The topology prompt today sees provisioned agents and the activity inventory. Moving it before build must keep its quality. Verify with recorded fixtures that `PlanTopology` + `StepBinding` gives the same graphs.
5. **Change rounds re-asking questions.** A rewind to decomposition re-runs `BuildPrerequisitesLayer`. Settled items must be reused (`CodeCheck.settled`) so the user isn't asked twice. Verify this across the restore.
6. **Scenario arithmetic.** Expected values computed by a model can be wrong. The tool service's reference check and `example_disputes` correct them. An optional later step: compute derived fields from formulas with `workflow_engine/expression_sandbox.py`.
7. **Time to the preview.** It grows by the ledger, plan-topology and scenario calls, which is still minutes, against building everything first today. Measure it in Phase 0.
8. **Editing on the graph** (dragging, deleting nodes) is out of scope. Changes are made in text, as requested. It could be added later on top of the same change-routing path.
9. **Hidden dependencies between lanes.** The groups in §10.1 come from reading the code, not from running it. The read/write recording test (§10.3) decides each group. A group whose layers turn out to share data is not switched on.
10. **More model calls at once.** Parallel lanes raise the number of calls in flight and can hit rate limits more often. Retries on rate limits already exist (`core/decision.py`). The benchmark watches retries, and `DECISION_CONCURRENCY` caps the total.
11. **Two questions at once.** If two lanes need the user at the same moment, the second waits until the first is answered. Its lane pauses; the other lanes keep working.

## 13. First live runs (as built)

The first end-to-end runs of `sme_equipment_finance` used `mistral-large-latest`. The tool service ran in Docker on Python 3.12, so generated code ran in its Linux sandbox. The order-to-cash test database ran in Docker Postgres.

Each run took 35–45 minutes, mostly in Mistral's answers. `mistral-large-latest` often stalled past 45 s, dropped connections, or answered 429 although the key's limits were far from reached. So the planner kept falling back to `mistral-large-2512`, which refuses `reasoning_effort` and is retried without it.

The runs found these problems. Each is fixed, with a test in `backend/tests/test_run_ready_live_fixes.py`:

| Seen | Cause | Fix |
|---|---|---|
| Every example run: `Missing required inputs: #raw_request, /raw_request` | A model wrote a Mustache section (`{{#x}}…{{/x}}`) in a prompt, and its tags were read as input names | `schema.ref_name` reads a section as its variable and ignores closing tags, comments and partials. Prompts render sections (`expand_sections`). |
| The input-safety agent was refused (403, `jailbreaking`) on every run | The agent whose job is spotting jailbreaks had its own jailbreak guardrail on | `screens_for_attacks`, on the agent's own name and purpose only, exempts `jailbreaking`, as `pii` is exempted for agents that read personal records |
| An activity was never built, then deferred | Phase 3's fixed examples carried planned numbers (an instalment of 3195.55). The tool service's arbiter corrected them, but every re-author and retry put the planned value back. | `keep_corrections` writes the arbiter's correction into the step's fixed examples. `corrections_from` and `apply_corrections` give the example runs the corrected record. Records made from it are no longer compared by value. |
| The chain check ran a deferred activity (404) and called it "reused from the catalogue" | A deferred activity is bound to its specification but not built | It is skipped with "not built yet". The readiness gate still reports it as unbuilt. |
| Example runs were rejected over `routing_reason: '(text written by an earlier step)' is not one of [...]` | The free-text placeholder went into fixed-choice fields | Fixed-choice fields are never filled. An optional null counts as absent. A required null reads "is empty: give one of …". |
| Example runs were rejected over `letter_metadata: 'recipient_name' is a required property` | Text an agent writes was left out of a nested record | A required free-text field left out is treated like one left null |
| The data contract failed its checks after two repairs: a metrics activity produced no record, and its three figures were three records | The model split one step's output into one record per figure, or added a side record | `_fold_extra_records`: a step's extra records become fields of the one record it produces, and their readers read that record |
| The tool service approved `input_safety_screening`, then the backend's smoke test rolled it back over an issue line's wording | The tool service treats an expected string of 6 or more words as composed text; the smoke test compared it exactly | `smoke.values_match` follows the same rule (`PROSE_WORDS`) |
| All three example runs were dropped, leaving no fixed examples and no chain check | Each run's deeply nested records had a mistake left after two repairs, and a run with any invalid record was dropped whole | `_keep_valid` drops a run only when its run input is invalid. Any other invalid record is dropped on its own (`dropped_records`), and the steps that read or make it get no example from that run. |
| `input_safety_validation` was never built (an exact escaped name and a count of 3 issues), so every later step ran on nothing and all three runs failed | A fixed example the code and the arbiter could not reproduce acted as a veto on the build | `release_disputed`: after a failed build, a fixed example still disputed is released, and the author writes that input's example from the rules. Examples the reference check confirmed (`code_wrong`) stay. The chain check and the dry run still hold the step to the runs. |
| With `mistral-medium-2604`: all three runs left out the run input's required `equipment_details`, through two repairs, so there were no example runs | `fit_json(records, 16000)` shortened the contract by dropping the last properties of the largest schema, so `required` named a field the model was never shown | The run designer gets `compact_schema`: every field, type, choice and requirement, without descriptions, as compact JSON up to 60,000 characters (`records_block`) |
| Mid-benchmark, every layer used its default and seven goals each "failed goal decomposition" in 2 s, with 0 model calls | The workspace's API spending limit was reached (402). Each decision treated the 402 as an ordinary failure and fell back. | `access_refused` / `DecisionAccessDenied`: a 401 or 402 stops the plan with Mistral's own reason (`model_access_denied`), and the benchmark stops at the first goal that hits it. A guardrail's 403 and a 429 are handled as before. |
| A policy agent was blocked on `jailbreaking`, with no score shown | Not reproduced: in direct tests, the step's message scored 0.002–0.09 | The block message now gives each category's score (`guardrail_scores`), so a false positive can be told from a finding. Jailbreak blocks are still never relaxed automatically (§9). |

**Measured against the guardrail.** The agent's own instructions, with their anti-injection wording, score 0.91 on `jailbreaking` when sent as a user message. In the system role, where the step runner puts them, they are not scored. So the anti-injection wording is not what blocks agents.

**Four runs of one goal.** No run was ready yet. Each run got past the failure of the one before and ran into the next, and every failure was in a different place.

| Run | Minutes | Contract | Activities built | Requirements covered | What stopped it |
|---|---|---|---|---|---|
| 1 | 44 | ✓ | 5 of 6 | 18 of 18 | Section tags read as inputs; the input-safety agent blocked by its own guardrail; corrections undone |
| 2 | 35 | ✗ | 6 of 6 | — | Contract records split per figure; a policy agent blocked on `jailbreaking` |
| 3 | 64 | ✓ | 4 of 6 | 15 of 15 | Smoke test stricter than the tool service; all example runs dropped |
| 4 | 102 | ✗ | 1 of 3 | 17 of 17 | A fixed example vetoed an activity, and its missing output emptied every later step |

The goal was re-planned each time, so its steps differ from run to run: run 4 made agents of steps that earlier runs built as code. Measuring the effect of each fix takes several goals run more than once (the §4 benchmark), not one goal once.

**Before/after benchmark: not yet measured.** On 21 December the benchmark was run on `mistral-medium-2604` (`mistral-small-2603` for the light roles, `mistral-large-2512` as the fallback), for the old commit and the new code at once. It stopped when the workspace reached its 80 USD API spending limit, which resets on 1 January 2027.

Only the old commit's first goal finished before the limit: contract ✓, valid ✓, dry run ✗ (1 of 3 runs), 23 min, with no readiness verdict. The new code hit the limit during its first goal's build, so none of its numbers count.

To run the benchmark again, once the limit is raised or has reset:

    backend> python -m evals.planner_benchmark --out new.json --compare baseline.json
