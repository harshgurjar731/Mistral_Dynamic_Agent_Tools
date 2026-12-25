# Replication descriptions still to be written

Snapshot of 2026-12-25 at commit `2ab483a` on `dev-4`. The descriptions live in `replication/`, which is not in git, so this list applies to the machine that holds that folder.

## What is left

| Work | Count | What it needs |
|---|---|---|
| Out-of-date file descriptions | 286 | Compare with the code and correct. 159 of them have 10 or fewer changed lines. |
| Files with no description | 200 | Write from scratch. 21 are test data or SQL and may be better excluded. |
| Out-of-date project sections | 18 | Re-check against the code they cover. |

The other 706 of 1192 files are up to date.

## Effect on commits

The pre-commit hook blocks a commit when a staged file's description is out of date, or when **any** project section is. Files with no description only give a warning. So until all the sections in part 1 are current, every commit is blocked unless the check is skipped with `git commit --no-verify`.

Most sections cover whole folders, so they go out of date again as soon as one of those files changes. To have the hook report this without blocking, set `stale = "warn"` under `[check]` in `replication/docsync.toml`.

## Suggested order

1. Decide whether to exclude the test data and SQL files, under `exclude` in `replication/docsync.toml`.
2. Correct the out-of-date file descriptions (part 2), largest changes first.
3. Write the missing ones (part 3), starting with `backend/app/gateway`, `backend/app/systems` and `backend/app/verification`.
4. Do the project sections (part 1) last, because they summarise the files.

In the last full pass, `deploy/.env.example` was left out because Claude's permission settings blocked reading it, so a person may need to describe that one.

After correcting a description, mark it as reviewed. Do this only once the text matches the code:

```powershell
python replication/_tooling/docsync.py review <path> --note "what changed"
python replication/_tooling/docsync.py status --all   # current list
```

The description of `path/to/file.py` is `replication/files/path/to/file.py.md`. `/replikit:document` in Claude Code can do this work folder by folder.

## 1. Project sections

| Section | Last reviewed | Covers |
|---|---|---|
| replication/01_overview/01_product_summary.md | 2026-12-14 | `README.md`, `frontend/src/routes/**` |
| replication/01_overview/03_feature_inventory.md | 2026-12-14 | `frontend/src/routes/**`, `backend/app/routes/**`, `backend/app/*_routes.py` |
| replication/01_overview/04_user_journeys.md | 2026-12-14 | `frontend/src/routes/**`, `frontend/src/components/**` |
| replication/02_architecture/01_system_context.md | 2026-12-14 | `docker-compose.yml`, `deploy/**`, `**/Dockerfile`, `backend/app/main.py` and 1 more |
| replication/02_architecture/02_component_map.md | 2026-12-16 | `backend/app/*/__init__.py`, `backend/app/layers/**`, `backend/app/services/**`, `tool-service/app/**` and 2 more |
| replication/02_architecture/03_runtime_flows.md | 2026-12-16 | `backend/app/services/workflow_engine/**`, `backend/app/services/*orchestrator*.py`, `backend/app/services/workflow_planner.py`, `backend/app/services/mistral_worker.py` and 2 more |
| replication/02_architecture/04_data_model.md | 2026-12-13 | `**/models.py`, `**/*_model.py`, `backend/app/database.py`, `backend/app/db_setup.py` and 2 more |
| replication/02_architecture/05_api_contracts.md | 2026-12-14 | `backend/app/routes/**`, `backend/app/*_routes.py`, `backend/app/*/routes.py`, `tool-service/app/routes/**` and 2 more |
| replication/03_environment/01_prerequisites.md | 2026-12-14 | `**/Dockerfile`, `**/requirements*.txt`, `**/package.json`, `**/.python-version` and 1 more |
| replication/03_environment/02_dependencies.md | 2026-12-14 | `**/requirements*.txt`, `**/package.json`, `**/pyproject.toml` |
| replication/03_environment/03_configuration.md | 2026-12-14 | `**/config.py`, `**/.env.example`, `backend/app/app_settings/**`, `frontend/vite.config.ts` and 2 more |
| replication/03_environment/04_external_services_and_secrets.md | 2026-12-13 | `backend/app/vault/**`, `backend/app/remote_servers/secrets.py`, `backend/app/dependencies.py`, `**/.env.example` |
| replication/04_build_and_run/01_local_setup.md | 2026-12-14 | `README.md`, `package.json`, `**/package.json`, `**/requirements*.txt` and 1 more |
| replication/04_build_and_run/02_build_and_deploy.md | 2026-12-14 | `**/Dockerfile`, `**/docker-compose*.yml`, `deploy/**`, `docs/DEPLOYMENT.md` and 1 more |
| replication/04_build_and_run/03_operations.md | 2026-12-14 | `backend/app/observability/**`, `backend/app/health.py`, `backend/app/cleanup/**`, `backend/*.py` |
| replication/05_quality/01_testing.md | 2026-12-16 | `**/tests/**`, `**/evals/**`, `test_assets/**` |
| replication/06_nuances/03_ai_models_and_prompts.md | 2026-12-14 | `backend/app/prompts*.py`, `backend/app/llm_routes.py`, `backend/app/core/**`, `backend/model_catalog.json` and 1 more |
| replication/06_nuances/04_security_and_access.md | 2026-12-13 | `backend/app/auth/**`, `backend/app/safety/**`, `backend/app/vault/**`, `tool-service/app/**/sandbox*` |

## 2. Out-of-date file descriptions

"Changed" is the number of lines added plus removed since the description was last reviewed. **(new)** marks files changed in `2ab483a`.

### backend/app/layers (28)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/layers/workflow/verify_layers.py](../backend/app/layers/workflow/verify_layers.py) **(new)** | 652 | 1579 | 2026-12-14 |
| [backend/app/layers/workflow/topology_layer.py](../backend/app/layers/workflow/topology_layer.py) | 599 | 732 | 2026-11-19 |
| [backend/app/layers/workflow/database_layer.py](../backend/app/layers/workflow/database_layer.py) | 328 | 637 | 2026-12-16 |
| [backend/app/layers/codegen/layers.py](../backend/app/layers/codegen/layers.py) | 230 | 912 | 2026-12-14 |
| [backend/app/layers/workflow/database_contract_layer.py](../backend/app/layers/workflow/database_contract_layer.py) | 130 | 579 | 2026-12-16 |
| [backend/app/layers/workflow/tool_gap_layer.py](../backend/app/layers/workflow/tool_gap_layer.py) | 91 | 528 | 2026-12-14 |
| [backend/app/layers/workflow/data_contract_layer.py](../backend/app/layers/workflow/data_contract_layer.py) | 80 | 483 | 2026-11-19 |
| [backend/app/layers/__init__.py](../backend/app/layers/__init__.py) | 66 | 332 | 2026-12-16 |
| [backend/app/layers/workflow/decomposition_layer.py](../backend/app/layers/workflow/decomposition_layer.py) | 59 | 257 | 2026-11-19 |
| [backend/app/layers/workflow/input_schema_layer.py](../backend/app/layers/workflow/input_schema_layer.py) | 50 | 233 | 2026-12-16 |
| [backend/app/layers/codegen/profiles.py](../backend/app/layers/codegen/profiles.py) | 48 | 435 | 2026-12-14 |
| [backend/app/layers/workflow/oversight_layer.py](../backend/app/layers/workflow/oversight_layer.py) | 47 | 234 | 2026-11-19 |
| [backend/app/layers/workflow/finalize_layers.py](../backend/app/layers/workflow/finalize_layers.py) | 43 | 772 | 2026-12-12 |
| [backend/app/layers/execution_layer.py](../backend/app/layers/execution_layer.py) **(new)** | 36 | 808 | 2026-12-12 |
| [backend/app/layers/codegen/smoke.py](../backend/app/layers/codegen/smoke.py) | 33 | 209 | 2026-11-19 |
| [backend/app/layers/agent/guardrail_layer.py](../backend/app/layers/agent/guardrail_layer.py) | 30 | 315 | 2026-11-19 |
| [backend/app/layers/workflow/design_layer.py](../backend/app/layers/workflow/design_layer.py) | 23 | 394 | 2026-12-16 |
| [backend/app/layers/workflow/plan_control.py](../backend/app/layers/workflow/plan_control.py) | 23 | 283 | 2026-12-12 |
| [backend/app/layers/workflow/dataflow_layer.py](../backend/app/layers/workflow/dataflow_layer.py) | 12 | 424 | 2026-11-19 |
| [backend/app/layers/codegen/pipeline.py](../backend/app/layers/codegen/pipeline.py) | 7 | 267 | 2026-11-19 |
| [backend/app/layers/workflow/provisioning_layer.py](../backend/app/layers/workflow/provisioning_layer.py) | 7 | 394 | 2026-12-12 |
| [backend/app/layers/workflow/execution_mode_layer.py](../backend/app/layers/workflow/execution_mode_layer.py) | 6 | 229 | 2026-11-19 |
| [backend/app/layers/workflow/rule_layers.py](../backend/app/layers/workflow/rule_layers.py) | 5 | 161 | 2026-11-26 |
| [backend/app/layers/workflow/template_context.py](../backend/app/layers/workflow/template_context.py) | 5 | 293 | 2026-11-19 |
| [backend/app/layers/codegen/feedback.py](../backend/app/layers/codegen/feedback.py) | 4 | 214 | 2026-11-19 |
| [backend/app/layers/workflow/guardrail_layer.py](../backend/app/layers/workflow/guardrail_layer.py) | 4 | 169 | 2026-11-19 |
| [backend/app/layers/workflow/__init__.py](../backend/app/layers/workflow/__init__.py) | 3 | 74 | 2026-11-19 |
| [backend/app/layers/workflow/reuse_layer.py](../backend/app/layers/workflow/reuse_layer.py) | 3 | 244 | 2026-11-19 |

### frontend/src/components (84)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/components/workflows/PlannerCards.tsx](../frontend/src/components/workflows/PlannerCards.tsx) | 302 | 2463 | 2026-11-20 |
| [frontend/src/components/workflows/PlanDecisionPanel.tsx](../frontend/src/components/workflows/PlanDecisionPanel.tsx) | 167 | 733 | 2026-11-20 |
| [frontend/src/components/workflows/ExecutionStepTimeline.tsx](../frontend/src/components/workflows/ExecutionStepTimeline.tsx) | 82 | 511 | 2026-11-20 |
| [frontend/src/components/runs/NotificationsIndicator.tsx](../frontend/src/components/runs/NotificationsIndicator.tsx) | 54 | 288 | 2026-11-20 |
| [frontend/src/components/pipeline/PipelineTimeline.tsx](../frontend/src/components/pipeline/PipelineTimeline.tsx) | 52 | 680 | 2026-11-20 |
| [frontend/src/components/runs/ExecutionWatcher.tsx](../frontend/src/components/runs/ExecutionWatcher.tsx) **(new)** | 31 | 271 | 2026-11-20 |
| [frontend/src/components/workflows/WorkflowCard.tsx](../frontend/src/components/workflows/WorkflowCard.tsx) | 25 | 378 | 2026-11-20 |
| [frontend/src/components/layout/nav-items.ts](../frontend/src/components/layout/nav-items.ts) | 24 | 442 | 2026-11-27 |
| [frontend/src/components/workflows/StepInspector.tsx](../frontend/src/components/workflows/StepInspector.tsx) | 22 | 719 | 2026-11-20 |
| [frontend/src/components/graph/layout.ts](../frontend/src/components/graph/layout.ts) | 16 | 38 | 2026-11-20 |
| [frontend/src/components/runs/DecisionCountdown.tsx](../frontend/src/components/runs/DecisionCountdown.tsx) | 16 | 143 | 2026-11-20 |
| [frontend/src/components/settings/SettingControls.tsx](../frontend/src/components/settings/SettingControls.tsx) | 9 | 602 | 2026-11-20 |
| [frontend/src/components/databases/SqlConsole.tsx](../frontend/src/components/databases/SqlConsole.tsx) | 4 | 471 | 2026-12-11 |
| [frontend/src/components/workflows/ExecutionMonitor.tsx](../frontend/src/components/workflows/ExecutionMonitor.tsx) | 3 | 1150 | 2026-11-20 |
| [frontend/src/components/workflows/WorkflowExecutionModal.tsx](../frontend/src/components/workflows/WorkflowExecutionModal.tsx) | 3 | 266 | 2026-11-20 |
| [frontend/src/components/admin/parts.tsx](../frontend/src/components/admin/parts.tsx) | 2 | 570 | 2026-11-20 |
| [frontend/src/components/agents/AgentServing.tsx](../frontend/src/components/agents/AgentServing.tsx) | 2 | 239 | 2026-12-12 |
| [frontend/src/components/auth/AccountCards.tsx](../frontend/src/components/auth/AccountCards.tsx) | 2 | 282 | 2026-12-04 |
| [frontend/src/components/auth/AccountMenus.tsx](../frontend/src/components/auth/AccountMenus.tsx) | 2 | 218 | 2026-12-04 |
| [frontend/src/components/chat/AttachmentChip.tsx](../frontend/src/components/chat/AttachmentChip.tsx) | 2 | 239 | 2026-11-20 |
| [frontend/src/components/connectors/RegisterHttpConnectorDialog.tsx](../frontend/src/components/connectors/RegisterHttpConnectorDialog.tsx) | 2 | 176 | 2026-12-12 |
| [frontend/src/components/connectors/RegisterMcpConnectorDialog.tsx](../frontend/src/components/connectors/RegisterMcpConnectorDialog.tsx) | 2 | 229 | 2026-11-27 |
| [frontend/src/components/databases/DatabaseConnectionDialog.tsx](../frontend/src/components/databases/DatabaseConnectionDialog.tsx) | 2 | 579 | 2026-11-27 |
| [frontend/src/components/industry/IndustryDocuments.tsx](../frontend/src/components/industry/IndustryDocuments.tsx) | 2 | 410 | 2026-11-26 |
| [frontend/src/components/industry/IndustryItems.tsx](../frontend/src/components/industry/IndustryItems.tsx) | 2 | 515 | 2026-11-26 |
| [frontend/src/components/industry/IndustryPreview.tsx](../frontend/src/components/industry/IndustryPreview.tsx) | 2 | 247 | 2026-11-26 |
| [frontend/src/components/knowledge/GuidancePanel.tsx](../frontend/src/components/knowledge/GuidancePanel.tsx) | 2 | 309 | 2026-11-20 |
| [frontend/src/components/knowledge/RetrievalPanels.tsx](../frontend/src/components/knowledge/RetrievalPanels.tsx) | 2 | 129 | 2026-11-20 |
| [frontend/src/components/knowledge/SourcesPanel.tsx](../frontend/src/components/knowledge/SourcesPanel.tsx) | 2 | 150 | 2026-11-20 |
| [frontend/src/components/libraries/LibraryFormDialog.tsx](../frontend/src/components/libraries/LibraryFormDialog.tsx) | 2 | 100 | 2026-11-20 |
| [frontend/src/components/libraries/LibraryPanels.tsx](../frontend/src/components/libraries/LibraryPanels.tsx) | 2 | 381 | 2026-11-20 |
| [frontend/src/components/mcp/McpServerCard.tsx](../frontend/src/components/mcp/McpServerCard.tsx) | 2 | 235 | 2026-11-20 |
| [frontend/src/components/mcp/RegisterMcpDialog.tsx](../frontend/src/components/mcp/RegisterMcpDialog.tsx) | 2 | 132 | 2026-11-20 |
| [frontend/src/components/ontology/AnnotationsTab.tsx](../frontend/src/components/ontology/AnnotationsTab.tsx) | 2 | 241 | 2026-11-20 |
| [frontend/src/components/ontology/LibraryDetail.tsx](../frontend/src/components/ontology/LibraryDetail.tsx) | 2 | 804 | 2026-11-20 |
| [frontend/src/components/ontology/RetrievalTab.tsx](../frontend/src/components/ontology/RetrievalTab.tsx) | 2 | 238 | 2026-11-20 |
| [frontend/src/components/ontology/ScopeTab.tsx](../frontend/src/components/ontology/ScopeTab.tsx) | 2 | 368 | 2026-11-20 |
| [frontend/src/components/ontology/VocabularyTab.tsx](../frontend/src/components/ontology/VocabularyTab.tsx) | 2 | 703 | 2026-11-20 |
| [frontend/src/components/processes/NodeFormDialog.tsx](../frontend/src/components/processes/NodeFormDialog.tsx) | 2 | 216 | 2026-11-20 |
| [frontend/src/components/processes/ProcessKnowledgeControl.tsx](../frontend/src/components/processes/ProcessKnowledgeControl.tsx) | 2 | 544 | 2026-11-20 |
| [frontend/src/components/processes/ProcessPanel.tsx](../frontend/src/components/processes/ProcessPanel.tsx) | 2 | 580 | 2026-11-25 |
| [frontend/src/components/processes/RecommendationImportDialog.tsx](../frontend/src/components/processes/RecommendationImportDialog.tsx) | 2 | 164 | 2026-11-20 |
| [frontend/src/components/processes/shared.tsx](../frontend/src/components/processes/shared.tsx) | 2 | 407 | 2026-11-20 |
| [frontend/src/components/processes/useDocumentIngest.tsx](../frontend/src/components/processes/useDocumentIngest.tsx) | 2 | 206 | 2026-11-20 |
| [frontend/src/components/remote-servers/BuildWorkflowPanel.tsx](../frontend/src/components/remote-servers/BuildWorkflowPanel.tsx) | 2 | 189 | 2026-11-20 |
| [frontend/src/components/remote-servers/DeleteRemoteWorkflowDialog.tsx](../frontend/src/components/remote-servers/DeleteRemoteWorkflowDialog.tsx) | 2 | 167 | 2026-11-20 |
| [frontend/src/components/remote-servers/DeployWorkflowPanel.tsx](../frontend/src/components/remote-servers/DeployWorkflowPanel.tsx) | 2 | 247 | 2026-11-20 |
| [frontend/src/components/remote-servers/ProviderAccounts.tsx](../frontend/src/components/remote-servers/ProviderAccounts.tsx) | 2 | 631 | 2026-11-20 |
| [frontend/src/components/remote-servers/RemoteConsole.tsx](../frontend/src/components/remote-servers/RemoteConsole.tsx) | 2 | 203 | 2026-11-20 |
| [frontend/src/components/remote-servers/RunOnServerPanel.tsx](../frontend/src/components/remote-servers/RunOnServerPanel.tsx) | 2 | 173 | 2026-11-20 |
| [frontend/src/components/remote-servers/ServerCard.tsx](../frontend/src/components/remote-servers/ServerCard.tsx) | 2 | 216 | 2026-11-20 |
| [frontend/src/components/remote-servers/ServerForm.tsx](../frontend/src/components/remote-servers/ServerForm.tsx) | 2 | 981 | 2026-12-13 |
| [frontend/src/components/remote-servers/detail/ServerHeader.tsx](../frontend/src/components/remote-servers/detail/ServerHeader.tsx) | 2 | 169 | 2026-11-20 |
| [frontend/src/components/remote-servers/detail/ServerPanels.tsx](../frontend/src/components/remote-servers/detail/ServerPanels.tsx) | 2 | 366 | 2026-11-20 |
| [frontend/src/components/remote-servers/remoteShared.tsx](../frontend/src/components/remote-servers/remoteShared.tsx) | 2 | 176 | 2026-11-20 |
| [frontend/src/components/reviews/ReviewDecisionForm.tsx](../frontend/src/components/reviews/ReviewDecisionForm.tsx) | 2 | 384 | 2026-11-20 |
| [frontend/src/components/rules/CategoryEditorDialog.tsx](../frontend/src/components/rules/CategoryEditorDialog.tsx) | 2 | 469 | 2026-11-20 |
| [frontend/src/components/rules/ManageCategoriesDialog.tsx](../frontend/src/components/rules/ManageCategoriesDialog.tsx) | 2 | 189 | 2026-11-20 |
| [frontend/src/components/rules/RuleCreateDialog.tsx](../frontend/src/components/rules/RuleCreateDialog.tsx) | 2 | 429 | 2026-11-20 |
| [frontend/src/components/rules/RuleScopingControls.tsx](../frontend/src/components/rules/RuleScopingControls.tsx) | 2 | 269 | 2026-11-20 |
| [frontend/src/components/rules/RuleSelector.tsx](../frontend/src/components/rules/RuleSelector.tsx) | 2 | 237 | 2026-11-20 |
| [frontend/src/components/runs/BackgroundRuns.tsx](../frontend/src/components/runs/BackgroundRuns.tsx) | 2 | 118 | 2026-11-20 |
| [frontend/src/components/settings/CleanupPanel.tsx](../frontend/src/components/settings/CleanupPanel.tsx) | 2 | 605 | 2026-11-20 |
| [frontend/src/components/settings/ToolSafetyPanel.tsx](../frontend/src/components/settings/ToolSafetyPanel.tsx) | 2 | 546 | 2026-11-20 |
| [frontend/src/components/settings/VaultPanel.tsx](../frontend/src/components/settings/VaultPanel.tsx) | 2 | 920 | 2026-11-20 |
| [frontend/src/components/settings/process-templates/TemplateDetail.tsx](../frontend/src/components/settings/process-templates/TemplateDetail.tsx) | 2 | 344 | 2026-11-20 |
| [frontend/src/components/settings/process-templates/UploadTemplateDialog.tsx](../frontend/src/components/settings/process-templates/UploadTemplateDialog.tsx) | 2 | 237 | 2026-11-20 |
| [frontend/src/components/tools/RebuildFromErrorDialog.tsx](../frontend/src/components/tools/RebuildFromErrorDialog.tsx) | 2 | 388 | 2026-11-20 |
| [frontend/src/components/tools/ToolDetail.tsx](../frontend/src/components/tools/ToolDetail.tsx) | 2 | 660 | 2026-11-20 |
| [frontend/src/components/tools/VerificationPanels.tsx](../frontend/src/components/tools/VerificationPanels.tsx) | 2 | 234 | 2026-11-20 |
| [frontend/src/components/vault/PrerequisitesForm.tsx](../frontend/src/components/vault/PrerequisitesForm.tsx) | 2 | 967 | 2026-12-13 |
| [frontend/src/components/vault/VaultSecretDialog.tsx](../frontend/src/components/vault/VaultSecretDialog.tsx) | 2 | 391 | 2026-11-20 |
| [frontend/src/components/workflows/CreateModals.tsx](../frontend/src/components/workflows/CreateModals.tsx) | 2 | 963 | 2026-12-13 |
| [frontend/src/components/workflows/DeployAndRunPanel.tsx](../frontend/src/components/workflows/DeployAndRunPanel.tsx) | 2 | 367 | 2026-11-20 |
| [frontend/src/components/workflows/DeployPackageModal.tsx](../frontend/src/components/workflows/DeployPackageModal.tsx) | 2 | 297 | 2026-11-20 |
| [frontend/src/components/workflows/FixStepButton.tsx](../frontend/src/components/workflows/FixStepButton.tsx) | 2 | 164 | 2026-11-20 |
| [frontend/src/components/workflows/HistoryPanel.tsx](../frontend/src/components/workflows/HistoryPanel.tsx) | 2 | 173 | 2026-11-20 |
| [frontend/src/components/workflows/PublishAgentsDialog.tsx](../frontend/src/components/workflows/PublishAgentsDialog.tsx) | 2 | 175 | 2026-12-12 |
| [frontend/src/components/workflows/WorkflowBuilder.tsx](../frontend/src/components/workflows/WorkflowBuilder.tsx) | 2 | 1509 | 2026-12-13 |
| [frontend/src/components/workflows/WorkflowPrerequisites.tsx](../frontend/src/components/workflows/WorkflowPrerequisites.tsx) | 2 | 333 | 2026-11-20 |
| [frontend/src/components/workflows/WorkflowTriggersPanel.tsx](../frontend/src/components/workflows/WorkflowTriggersPanel.tsx) | 2 | 418 | 2026-12-12 |
| [frontend/src/components/workflows/live/LiveRunPanel.tsx](../frontend/src/components/workflows/live/LiveRunPanel.tsx) | 2 | 656 | 2026-11-25 |
| [frontend/src/components/workflows/refine/useWorkflowRefine.ts](../frontend/src/components/workflows/refine/useWorkflowRefine.ts) | 2 | 280 | 2026-11-20 |
| [frontend/src/components/workflows/result/ExecutionResult.tsx](../frontend/src/components/workflows/result/ExecutionResult.tsx) | 2 | 444 | 2026-11-20 |

### backend/app/services (20)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/services/workflow_engine/step_runners.py](../backend/app/services/workflow_engine/step_runners.py) **(new)** | 123 | 2419 | 2026-12-12 |
| [backend/app/services/bundled_tools.py](../backend/app/services/bundled_tools.py) | 119 | 378 | 2026-12-12 |
| [backend/app/services/workflow_engine/engine.py](../backend/app/services/workflow_engine/engine.py) **(new)** | 108 | 763 | 2026-11-19 |
| [backend/app/services/workflow_packager.py](../backend/app/services/workflow_packager.py) | 97 | 1025 | 2026-12-12 |
| [backend/app/services/workflow_engine/prerequisites.py](../backend/app/services/workflow_engine/prerequisites.py) | 77 | 489 | 2026-12-12 |
| [backend/app/services/workflow_engine/validation.py](../backend/app/services/workflow_engine/validation.py) **(new)** | 50 | 655 | 2026-11-19 |
| [backend/app/services/remote_workflows.py](../backend/app/services/remote_workflows.py) | 26 | 170 | 2026-12-12 |
| [backend/app/services/deploy_templates/bootstrap_deploy.py](../backend/app/services/deploy_templates/bootstrap_deploy.py) | 22 | 345 | 2026-12-12 |
| [backend/app/services/local_tools.py](../backend/app/services/local_tools.py) | 20 | 260 | 2026-12-12 |
| [backend/app/services/workflow_engine/agent_call.py](../backend/app/services/workflow_engine/agent_call.py) **(new)** | 19 | 397 | 2026-12-12 |
| [backend/app/services/workflow_engine/models.py](../backend/app/services/workflow_engine/models.py) | 17 | 487 | 2026-12-12 |
| [backend/app/services/mistral_worker.py](../backend/app/services/mistral_worker.py) | 13 | 319 | 2026-12-12 |
| [backend/app/services/workflow_engine/dry_run.py](../backend/app/services/workflow_engine/dry_run.py) | 8 | 76 | 2026-11-19 |
| [backend/app/services/tool_registry.py](../backend/app/services/tool_registry.py) | 7 | 610 | 2026-12-12 |
| [backend/app/services/_worker_inner.py](../backend/app/services/_worker_inner.py) | 6 | 328 | 2026-12-12 |
| [backend/app/services/code_rebuild.py](../backend/app/services/code_rebuild.py) | 6 | 172 | 2026-12-14 |
| [backend/app/services/mistral_workflows_compiler.py](../backend/app/services/mistral_workflows_compiler.py) | 6 | 476 | 2026-12-12 |
| [backend/app/services/workflow_engine/plan_test.py](../backend/app/services/workflow_engine/plan_test.py) | 3 | 102 | 2026-12-12 |
| [backend/app/services/connector_service.py](../backend/app/services/connector_service.py) | 2 | 752 | 2026-12-12 |
| [backend/app/services/workflow_engine/execution_logs.py](../backend/app/services/workflow_engine/execution_logs.py) | 2 | 193 | 2026-11-19 |

### tool-service/app/synthesis (16)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/app/synthesis/verifiers.py](../tool-service/app/synthesis/verifiers.py) | 216 | 615 | 2026-11-20 |
| [tool-service/app/synthesis/prompts/common.py](../tool-service/app/synthesis/prompts/common.py) | 115 | 385 | 2026-12-14 |
| [tool-service/app/synthesis/spec.py](../tool-service/app/synthesis/spec.py) | 109 | 509 | 2026-12-14 |
| [tool-service/app/synthesis/testplan.py](../tool-service/app/synthesis/testplan.py) | 79 | 298 | 2026-11-20 |
| [tool-service/app/synthesis/policy.py](../tool-service/app/synthesis/policy.py) | 40 | 122 | 2026-11-20 |
| [tool-service/app/synthesis/profiles/base.py](../tool-service/app/synthesis/profiles/base.py) | 38 | 262 | 2026-11-20 |
| [tool-service/app/synthesis/prompts/activity.py](../tool-service/app/synthesis/prompts/activity.py) | 35 | 91 | 2026-12-12 |
| [tool-service/app/synthesis/profiles/activity.py](../tool-service/app/synthesis/profiles/activity.py) | 20 | 93 | 2026-11-20 |
| [tool-service/app/synthesis/registry.py](../tool-service/app/synthesis/registry.py) | 19 | 316 | 2026-11-20 |
| [tool-service/app/synthesis/layers/build.py](../tool-service/app/synthesis/layers/build.py) | 18 | 412 | 2026-12-13 |
| [tool-service/app/synthesis/jobs.py](../tool-service/app/synthesis/jobs.py) | 9 | 238 | 2026-12-12 |
| [tool-service/app/synthesis/sandbox.py](../tool-service/app/synthesis/sandbox.py) | 8 | 177 | 2026-11-20 |
| [tool-service/app/synthesis/layers/finalize.py](../tool-service/app/synthesis/layers/finalize.py) | 7 | 91 | 2026-11-20 |
| [tool-service/app/synthesis/layers/base.py](../tool-service/app/synthesis/layers/base.py) | 6 | 106 | 2026-12-13 |
| [tool-service/app/synthesis/prompts/testplan.py](../tool-service/app/synthesis/prompts/testplan.py) | 6 | 57 | 2026-12-14 |
| [tool-service/app/synthesis/prompts/oracle.py](../tool-service/app/synthesis/prompts/oracle.py) | 2 | 56 | 2026-12-14 |

### backend/app/app_settings (4)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/app_settings/registry.py](../backend/app/app_settings/registry.py) | 462 | 1836 | 2026-12-14 |
| [backend/app/app_settings/core.py](../backend/app/app_settings/core.py) | 128 | 515 | 2026-11-20 |
| [backend/app/app_settings/tool_service.py](../backend/app/app_settings/tool_service.py) | 21 | 74 | 2026-11-19 |
| [backend/app/app_settings/store.py](../backend/app/app_settings/store.py) | 4 | 65 | 2026-11-19 |

### backend/app/core (5)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/core/decision.py](../backend/app/core/decision.py) | 368 | 957 | 2026-12-14 |
| [backend/app/core/specs.py](../backend/app/core/specs.py) | 65 | 695 | 2026-12-14 |
| [backend/app/core/stages.py](../backend/app/core/stages.py) | 38 | 155 | 2026-11-19 |
| [backend/app/core/pipeline.py](../backend/app/core/pipeline.py) | 32 | 371 | 2026-11-19 |
| [backend/app/core/layer.py](../backend/app/core/layer.py) | 8 | 158 | 2026-11-19 |

### backend/app (9)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/config.py](../backend/app/config.py) | 202 | 619 | 2026-12-14 |
| [backend/app/dependencies.py](../backend/app/dependencies.py) | 87 | 230 | 2026-12-12 |
| [backend/app/llm_routes.py](../backend/app/llm_routes.py) | 74 | 226 | 2026-11-27 |
| [backend/app/prompts_codegen.py](../backend/app/prompts_codegen.py) | 35 | 240 | 2026-11-19 |
| [backend/app/main.py](../backend/app/main.py) | 25 | 646 | 2026-12-12 |
| [backend/app/db_setup.py](../backend/app/db_setup.py) | 24 | 118 | 2026-12-12 |
| [backend/app/prompts.py](../backend/app/prompts.py) | 16 | 1117 | 2026-11-26 |
| [backend/app/health.py](../backend/app/health.py) | 13 | 389 | 2026-11-19 |
| [backend/app/prompts_decisions.py](../backend/app/prompts_decisions.py) | 12 | 1804 | 2026-11-19 |

### backend/tests (17)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/tests/test_app_settings.py](../backend/tests/test_app_settings.py) | 94 | 327 | 2026-11-20 |
| [backend/tests/test_prerequisites.py](../backend/tests/test_prerequisites.py) | 54 | 229 | 2026-11-20 |
| [backend/tests/conftest.py](../backend/tests/conftest.py) | 48 | 141 | 2026-12-12 |
| [backend/tests/test_database_contracts_and_scenarios.py](../backend/tests/test_database_contracts_and_scenarios.py) | 48 | 364 | 2026-12-14 |
| [backend/tests/test_database_contract_alignment.py](../backend/tests/test_database_contract_alignment.py) | 40 | 347 | 2026-12-16 |
| [backend/tests/test_integrations_and_databases.py](../backend/tests/test_integrations_and_databases.py) | 35 | 373 | 2026-12-16 |
| [backend/tests/test_codegen_pipeline.py](../backend/tests/test_codegen_pipeline.py) | 29 | 397 | 2026-11-20 |
| [backend/tests/test_stages.py](../backend/tests/test_stages.py) | 25 | 161 | 2026-11-20 |
| [backend/tests/test_database_sql_console.py](../backend/tests/test_database_sql_console.py) | 16 | 217 | 2026-12-11 |
| [backend/tests/test_mistral2_local_tools.py](../backend/tests/test_mistral2_local_tools.py) | 12 | 244 | 2026-12-12 |
| [backend/tests/test_tool_service_key.py](../backend/tests/test_tool_service_key.py) | 9 | 69 | 2026-12-12 |
| [backend/tests/test_auth.py](../backend/tests/test_auth.py) | 7 | 685 | 2026-11-26 |
| [backend/tests/test_fast_and_verified.py](../backend/tests/test_fast_and_verified.py) | 7 | 457 | 2026-11-20 |
| [backend/tests/test_rebuild_and_refine.py](../backend/tests/test_rebuild_and_refine.py) | 6 | 258 | 2026-11-20 |
| [backend/tests/test_resilient_runs.py](../backend/tests/test_resilient_runs.py) | 4 | 485 | 2026-11-20 |
| [backend/tests/test_health.py](../backend/tests/test_health.py) | 2 | 108 | 2026-11-20 |
| [backend/tests/test_verify_layers.py](../backend/tests/test_verify_layers.py) | 1 | 238 | 2026-11-20 |

### frontend/src/routes (32)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/routes/admin.workspaces.$id.tsx](../frontend/src/routes/admin.workspaces.$id.tsx) | 128 | 610 | 2026-11-20 |
| [frontend/src/routes/settings.tsx](../frontend/src/routes/settings.tsx) | 97 | 1199 | 2026-12-13 |
| [frontend/src/routes/admin.workspaces.index.tsx](../frontend/src/routes/admin.workspaces.index.tsx) | 56 | 323 | 2026-11-20 |
| [frontend/src/routes/workflows.$workflowName.index.tsx](../frontend/src/routes/workflows.$workflowName.index.tsx) | 19 | 633 | 2026-12-13 |
| [frontend/src/routes/__root.tsx](../frontend/src/routes/__root.tsx) | 7 | 351 | 2026-12-04 |
| [frontend/src/routes/databases.tsx](../frontend/src/routes/databases.tsx) | 6 | 471 | 2026-12-11 |
| [frontend/src/routes/account.tsx](../frontend/src/routes/account.tsx) | 2 | 122 | 2026-11-20 |
| [frontend/src/routes/admin.admins.tsx](../frontend/src/routes/admin.admins.tsx) | 2 | 259 | 2026-11-20 |
| [frontend/src/routes/admin.roles.$id.tsx](../frontend/src/routes/admin.roles.$id.tsx) | 2 | 335 | 2026-11-20 |
| [frontend/src/routes/admin.users.$id.tsx](../frontend/src/routes/admin.users.$id.tsx) | 2 | 466 | 2026-11-20 |
| [frontend/src/routes/admin.users.index.tsx](../frontend/src/routes/admin.users.index.tsx) | 2 | 319 | 2026-11-20 |
| [frontend/src/routes/agents.$id.tsx](../frontend/src/routes/agents.$id.tsx) | 2 | 1225 | 2026-12-13 |
| [frontend/src/routes/agents.index.tsx](../frontend/src/routes/agents.index.tsx) | 2 | 364 | 2026-11-20 |
| [frontend/src/routes/connectors.$id.tsx](../frontend/src/routes/connectors.$id.tsx) | 2 | 596 | 2026-11-20 |
| [frontend/src/routes/connectors.index.tsx](../frontend/src/routes/connectors.index.tsx) | 2 | 544 | 2026-11-20 |
| [frontend/src/routes/index.tsx](../frontend/src/routes/index.tsx) | 2 | 764 | 2026-11-20 |
| [frontend/src/routes/industry-knowledge.tsx](../frontend/src/routes/industry-knowledge.tsx) | 2 | 491 | 2026-11-26 |
| [frontend/src/routes/libraries.$id.tsx](../frontend/src/routes/libraries.$id.tsx) | 2 | 142 | 2026-11-20 |
| [frontend/src/routes/libraries.index.tsx](../frontend/src/routes/libraries.index.tsx) | 2 | 232 | 2026-11-20 |
| [frontend/src/routes/mcp.$serverName.tsx](../frontend/src/routes/mcp.$serverName.tsx) | 2 | 612 | 2026-11-20 |
| [frontend/src/routes/mcp.index.tsx](../frontend/src/routes/mcp.index.tsx) | 2 | 374 | 2026-11-20 |
| [frontend/src/routes/playground.tsx](../frontend/src/routes/playground.tsx) | 2 | 515 | 2026-11-20 |
| [frontend/src/routes/remote-servers.$id.tsx](../frontend/src/routes/remote-servers.$id.tsx) | 2 | 292 | 2026-11-20 |
| [frontend/src/routes/remote-servers.index.tsx](../frontend/src/routes/remote-servers.index.tsx) | 2 | 477 | 2026-11-20 |
| [frontend/src/routes/rules.$id.tsx](../frontend/src/routes/rules.$id.tsx) | 2 | 524 | 2026-11-20 |
| [frontend/src/routes/rules.index.tsx](../frontend/src/routes/rules.index.tsx) | 2 | 565 | 2026-11-20 |
| [frontend/src/routes/tools.index.tsx](../frontend/src/routes/tools.index.tsx) | 2 | 425 | 2026-11-20 |
| [frontend/src/routes/workflows.$workflowName.execute.tsx](../frontend/src/routes/workflows.$workflowName.execute.tsx) | 2 | 347 | 2026-11-20 |
| [frontend/src/routes/workflows.activities.index.tsx](../frontend/src/routes/workflows.activities.index.tsx) | 2 | 364 | 2026-11-20 |
| [frontend/src/routes/workflows.archived.tsx](../frontend/src/routes/workflows.archived.tsx) | 2 | 147 | 2026-11-20 |
| [frontend/src/routes/workflows.index.tsx](../frontend/src/routes/workflows.index.tsx) | 2 | 373 | 2026-12-13 |
| [frontend/src/routes/workflows.new.ai.tsx](../frontend/src/routes/workflows.new.ai.tsx) | 2 | 1002 | 2026-11-20 |

### backend/evals (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/evals/planner_benchmark.py](../backend/evals/planner_benchmark.py) | 338 | 438 | 2026-11-20 |

### backend/app/auth (6)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/auth/store.py](../backend/app/auth/store.py) | 142 | 1603 | 2026-11-19 |
| [backend/app/auth/mistral_keys.py](../backend/app/auth/mistral_keys.py) | 101 | 193 | 2026-12-12 |
| [backend/app/auth/setup.py](../backend/app/auth/setup.py) | 40 | 92 | 2026-12-12 |
| [backend/app/auth/permissions.py](../backend/app/auth/permissions.py) | 29 | 364 | 2026-12-12 |
| [backend/app/auth/workers.py](../backend/app/auth/workers.py) | 8 | 230 | 2026-11-19 |
| [backend/app/auth/models.py](../backend/app/auth/models.py) | 6 | 162 | 2026-11-19 |

### tool-service/app (5)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/app/runtime_config.py](../tool-service/app/runtime_config.py) | 128 | 504 | 2026-11-20 |
| [tool-service/app/runtime_settings.py](../tool-service/app/runtime_settings.py) | 65 | 364 | 2026-12-13 |
| [tool-service/app/config.py](../tool-service/app/config.py) | 56 | 158 | 2026-12-13 |
| [tool-service/app/workspace_key.py](../tool-service/app/workspace_key.py) | 56 | 130 | 2026-12-12 |
| [tool-service/app/schemas.py](../tool-service/app/schemas.py) | 6 | 169 | 2026-12-14 |

### tool-service/app/llm (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/app/llm/client.py](../tool-service/app/llm/client.py) | 173 | 608 | 2026-12-13 |
| [tool-service/app/llm/routes.py](../tool-service/app/llm/routes.py) | 103 | 196 | 2026-11-20 |

### backend/app/db_connections (4)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/db_connections/queries.py](../backend/app/db_connections/queries.py) | 99 | 652 | 2026-12-14 |
| [backend/app/db_connections/tools.py](../backend/app/db_connections/tools.py) | 44 | 161 | 2026-11-27 |
| [backend/app/db_connections/engines.py](../backend/app/db_connections/engines.py) | 10 | 510 | 2026-12-14 |
| [backend/app/db_connections/store.py](../backend/app/db_connections/store.py) | 1 | 493 | 2026-12-16 |

### frontend/src/api (6)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/api/auth.ts](../frontend/src/api/auth.ts) | 60 | 541 | 2026-11-20 |
| [frontend/src/api/databases.ts](../frontend/src/api/databases.ts) | 37 | 243 | 2026-12-11 |
| [frontend/src/api/settings.ts](../frontend/src/api/settings.ts) | 37 | 230 | 2026-12-13 |
| [frontend/src/api/runs.ts](../frontend/src/api/runs.ts) | 11 | 361 | 2026-12-13 |
| [frontend/src/api/index.ts](../frontend/src/api/index.ts) | 5 | 704 | 2026-12-13 |
| [frontend/src/api/queryKeys.ts](../frontend/src/api/queryKeys.ts) | 4 | 131 | 2026-11-27 |

### backend/app/routes (4)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/routes/settings.py](../backend/app/routes/settings.py) | 99 | 299 | 2026-12-12 |
| [backend/app/routes/admin.py](../backend/app/routes/admin.py) | 28 | 576 | 2026-11-26 |
| [backend/app/routes/workflows.py](../backend/app/routes/workflows.py) | 11 | 1422 | 2026-12-12 |
| [backend/app/routes/observability.py](../backend/app/routes/observability.py) | 9 | 515 | 2026-11-19 |

### frontend/src/types (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/types/index.ts](../frontend/src/types/index.ts) | 140 | 1514 | 2026-12-13 |

### deploy (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [deploy/docker-compose.yml](../deploy/docker-compose.yml) | 76 | 205 | 2026-12-14 |
| [deploy/.env.example](../deploy/.env.example) | 53 | 221 | 2026-11-25 |

### tool-service/tests (5)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/tests/test_workspace_key.py](../tool-service/tests/test_workspace_key.py) | 55 | 132 | 2026-12-12 |
| [tool-service/tests/test_registry_execution.py](../tool-service/tests/test_registry_execution.py) | 35 | 221 | 2026-11-20 |
| [tool-service/tests/test_rebuild_directives.py](../tool-service/tests/test_rebuild_directives.py) | 16 | 123 | 2026-11-20 |
| [tool-service/tests/conftest.py](../tool-service/tests/conftest.py) | 13 | 112 | 2026-12-12 |
| [tool-service/tests/test_mcp_server.py](../tool-service/tests/test_mcp_server.py) | 2 | 113 | 2026-12-12 |

### backend/app/build_prereqs (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/build_prereqs/layer.py](../backend/app/build_prereqs/layer.py) | 60 | 255 | 2026-11-27 |
| [backend/app/build_prereqs/resolve.py](../backend/app/build_prereqs/resolve.py) | 39 | 285 | 2026-11-27 |

### tool-service/app/services (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/app/services/execution_service.py](../tool-service/app/services/execution_service.py) | 93 | 373 | 2026-11-20 |
| [tool-service/app/services/mcp_publisher.py](../tool-service/app/services/mcp_publisher.py) | 4 | 95 | 2026-12-13 |

### backend (3)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/.env.example](../backend/.env.example) | 74 | 208 | 2026-11-20 |
| [backend/Dockerfile](../backend/Dockerfile) | 11 | 83 | 2026-12-12 |
| [backend/requirements.txt](../backend/requirements.txt) | 4 | 45 | 2026-12-12 |

### tool-service (3)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/.env.example](../tool-service/.env.example) | 31 | 65 | 2026-11-20 |
| [tool-service/docker-compose.yml](../tool-service/docker-compose.yml) | 30 | 74 | 2026-11-20 |
| [tool-service/Dockerfile](../tool-service/Dockerfile) | 5 | 28 | 2026-12-12 |

### deploy/azure (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [deploy/azure/deploy.sh](../deploy/azure/deploy.sh) | 46 | 97 | 2026-11-20 |
| [deploy/azure/vm-setup.sh](../deploy/azure/vm-setup.sh) | 17 | 52 | 2026-11-20 |

### backend/app/workflow_revisions (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/workflow_revisions/models.py](../backend/app/workflow_revisions/models.py) | 44 | 151 | 2026-11-20 |
| [backend/app/workflow_revisions/store.py](../backend/app/workflow_revisions/store.py) | 13 | 313 | 2026-11-20 |

### tool-service/app/routes (3)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [tool-service/app/routes/management.py](../tool-service/app/routes/management.py) | 21 | 362 | 2026-11-20 |
| [tool-service/app/routes/settings.py](../tool-service/app/routes/settings.py) | 21 | 64 | 2026-11-20 |
| [tool-service/app/routes/execution.py](../tool-service/app/routes/execution.py) | 3 | 52 | 2026-11-20 |

### frontend/src (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/routeTree.gen.ts](../frontend/src/routeTree.gen.ts) | 42 | 1433 | 2026-11-27 |

### backend/app/observability (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/observability/tracing.py](../backend/app/observability/tracing.py) | 40 | 789 | 2026-11-20 |

### backend/app/runs (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/runs/manager.py](../backend/app/runs/manager.py) | 28 | 638 | 2026-11-20 |
| [backend/app/runs/runners.py](../backend/app/runs/runners.py) | 9 | 493 | 2026-11-20 |

### docs (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md) | 29 | 121 | 2026-12-14 |

### backend/app/workflow_inputs (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/workflow_inputs/schema.py](../backend/app/workflow_inputs/schema.py) | 18 | 326 | 2026-11-20 |
| [backend/app/workflow_inputs/designer.py](../backend/app/workflow_inputs/designer.py) | 7 | 955 | 2026-11-20 |

### backend/app/agents_runtime (2)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/agents_runtime/providers.py](../backend/app/agents_runtime/providers.py) | 7 | 180 | 2026-12-12 |
| [backend/app/agents_runtime/sdk_serving.py](../backend/app/agents_runtime/sdk_serving.py) | 7 | 306 | 2026-12-12 |

### backend/app/cleanup (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [backend/app/cleanup/targets.py](../backend/app/cleanup/targets.py) | 9 | 734 | 2026-12-12 |

### frontend/src/lib (4)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/lib/auth.ts](../frontend/src/lib/auth.ts) | 2 | 195 | 2026-12-04 |
| [frontend/src/lib/bulkSelection.ts](../frontend/src/lib/bulkSelection.ts) | 2 | 184 | 2026-11-20 |
| [frontend/src/lib/runs/connections.ts](../frontend/src/lib/runs/connections.ts) | 2 | 365 | 2026-11-20 |
| [frontend/src/lib/runs/useSynthesisRun.ts](../frontend/src/lib/runs/useSynthesisRun.ts) | 2 | 88 | 2026-11-20 |

### test_assets/process_templates (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [test_assets/process_templates/enterprise_ontology_instance/README.md](../test_assets/process_templates/enterprise_ontology_instance/README.md) | 8 | 53 | 2026-12-11 |

### frontend/src/stores (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [frontend/src/stores/executionWatch.ts](../frontend/src/stores/executionWatch.ts) | 6 | 141 | 2026-11-20 |

### (repo root) (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [.gitignore](../.gitignore) | 5 | 145 | 2026-12-14 |

### test_assets (1)

| File | Changed | File length | Last reviewed |
|---|---:|---:|---|
| [test_assets/README.md](../test_assets/README.md) | 4 | 138 | 2026-11-26 |

## 3. Files with no description

### backend/tests (37)

| File | File length |
|---|---:|
| [backend/tests/test_gateway.py](../backend/tests/test_gateway.py) | 629 |
| [backend/tests/test_gateway_http.py](../backend/tests/test_gateway_http.py) | 593 |
| [backend/tests/test_run_ready_phase2.py](../backend/tests/test_run_ready_phase2.py) | 510 |
| [backend/tests/test_verification.py](../backend/tests/test_verification.py) | 506 |
| [backend/tests/test_run_ready_phase6.py](../backend/tests/test_run_ready_phase6.py) | 475 |
| [backend/tests/test_systems.py](../backend/tests/test_systems.py) | 449 |
| [backend/tests/test_run_ready_phase1.py](../backend/tests/test_run_ready_phase1.py) | 437 |
| [backend/tests/test_run_ready_live_fixes.py](../backend/tests/test_run_ready_live_fixes.py) | 412 |
| [backend/tests/test_run_ready_phase4.py](../backend/tests/test_run_ready_phase4.py) | 366 |
| [backend/tests/test_run_ready_phase5.py](../backend/tests/test_run_ready_phase5.py) | 364 |
| [backend/tests/test_run_ready_phase3.py](../backend/tests/test_run_ready_phase3.py) | 359 |
| [backend/tests/test_gateway_adapters_more.py](../backend/tests/test_gateway_adapters_more.py) | 345 |
| [backend/tests/test_workflow_ir.py](../backend/tests/test_workflow_ir.py) | 323 |
| [backend/tests/test_expressions.py](../backend/tests/test_expressions.py) | 278 |
| [backend/tests/test_workspace_base_url.py](../backend/tests/test_workspace_base_url.py) | 262 |
| [backend/tests/test_grounded_scenarios.py](../backend/tests/test_grounded_scenarios.py) | 226 |
| [backend/tests/test_expression_steps.py](../backend/tests/test_expression_steps.py) | 197 |
| [backend/tests/test_unbound_agents_and_retries.py](../backend/tests/test_unbound_agents_and_retries.py) **(new)** | 192 |
| [backend/tests/test_copy_subsets.py](../backend/tests/test_copy_subsets.py) | 182 |
| [backend/tests/test_model_server_unreachable.py](../backend/tests/test_model_server_unreachable.py) | 157 |
| [backend/tests/test_ir_effect_checks.py](../backend/tests/test_ir_effect_checks.py) | 151 |
| [backend/tests/test_example_values.py](../backend/tests/test_example_values.py) | 147 |
| [backend/tests/fixtures/receive_verify_erp_context.json](../backend/tests/fixtures/receive_verify_erp_context.json) | 126 |
| [backend/tests/test_settings_versions.py](../backend/tests/test_settings_versions.py) | 125 |
| [backend/tests/test_verification_routes.py](../backend/tests/test_verification_routes.py) | 116 |
| [backend/tests/test_run_ready_phase0.py](../backend/tests/test_run_ready_phase0.py) | 107 |
| [backend/tests/test_package_gateway.py](../backend/tests/test_package_gateway.py) | 102 |
| [backend/tests/test_sql_domains.py](../backend/tests/test_sql_domains.py) | 94 |
| [backend/tests/test_per_item_decisions.py](../backend/tests/test_per_item_decisions.py) | 79 |
| [backend/tests/test_gateway_extras.py](../backend/tests/test_gateway_extras.py) | 77 |
| [backend/tests/test_sql_semantics.py](../backend/tests/test_sql_semantics.py) | 70 |
| [backend/tests/_platform_db.py](../backend/tests/_platform_db.py) | 65 |
| [backend/tests/test_migrate_steps.py](../backend/tests/test_migrate_steps.py) | 59 |
| [backend/tests/test_promotion_shadow.py](../backend/tests/test_promotion_shadow.py) | 58 |
| [backend/tests/test_decision_fallback.py](../backend/tests/test_decision_fallback.py) | 56 |
| [backend/tests/test_topology_reachability.py](../backend/tests/test_topology_reachability.py) | 48 |
| [backend/tests/test_query_parameters.py](../backend/tests/test_query_parameters.py) | 39 |

### backend/app/gateway (35)

| File | File length |
|---|---:|
| [backend/app/gateway/adapters/sql.py](../backend/app/gateway/adapters/sql.py) | 633 |
| [backend/app/gateway/adapters/http.py](../backend/app/gateway/adapters/http.py) | 530 |
| [backend/app/gateway/operations.py](../backend/app/gateway/operations.py) | 487 |
| [backend/app/gateway/client.py](../backend/app/gateway/client.py) | 401 |
| [backend/app/gateway/connections.py](../backend/app/gateway/connections.py) | 367 |
| [backend/app/gateway/adapters/sql_guard.py](../backend/app/gateway/adapters/sql_guard.py) | 307 |
| [backend/app/gateway/adapters/queue.py](../backend/app/gateway/adapters/queue.py) | 287 |
| [backend/app/gateway/adapters/soap.py](../backend/app/gateway/adapters/soap.py) | 264 |
| [backend/app/gateway/adapters/ldap.py](../backend/app/gateway/adapters/ldap.py) | 236 |
| [backend/app/gateway/idempotency.py](../backend/app/gateway/idempotency.py) | 229 |
| [backend/app/gateway/adapters/mcp_remote.py](../backend/app/gateway/adapters/mcp_remote.py) | 215 |
| [backend/app/gateway/limits.py](../backend/app/gateway/limits.py) | 197 |
| [backend/app/gateway/models.py](../backend/app/gateway/models.py) | 197 |
| [backend/app/gateway/adapters/graphql.py](../backend/app/gateway/adapters/graphql.py) | 194 |
| [backend/app/gateway/migrate_steps.py](../backend/app/gateway/migrate_steps.py) | 191 |
| [backend/app/gateway/recordings.py](../backend/app/gateway/recordings.py) | 191 |
| [backend/app/gateway/adapters/openapi.py](../backend/app/gateway/adapters/openapi.py) | 189 |
| [backend/app/gateway/tokens.py](../backend/app/gateway/tokens.py) | 184 |
| [backend/app/gateway/adapters/files.py](../backend/app/gateway/adapters/files.py) | 181 |
| [backend/app/gateway/adapters/mail.py](../backend/app/gateway/adapters/mail.py) | 173 |
| [backend/app/gateway/adapters/egress.py](../backend/app/gateway/adapters/egress.py) | 171 |
| [backend/app/gateway/audit.py](../backend/app/gateway/audit.py) | 145 |
| [backend/app/gateway/server.py](../backend/app/gateway/server.py) | 143 |
| [backend/app/gateway/envelope.py](../backend/app/gateway/envelope.py) | 138 |
| [backend/app/gateway/adapters/mcp.py](../backend/app/gateway/adapters/mcp.py) | 133 |
| [backend/app/gateway/__init__.py](../backend/app/gateway/__init__.py) | 127 |
| [backend/app/gateway/policy.py](../backend/app/gateway/policy.py) | 126 |
| [backend/app/gateway/context.py](../backend/app/gateway/context.py) | 118 |
| [backend/app/gateway/portable.py](../backend/app/gateway/portable.py) | 117 |
| [backend/app/gateway/observe.py](../backend/app/gateway/observe.py) | 116 |
| [backend/app/gateway/credentials.py](../backend/app/gateway/credentials.py) | 86 |
| [backend/app/gateway/adapters/base.py](../backend/app/gateway/adapters/base.py) | 76 |
| [backend/app/gateway/adapters/web.py](../backend/app/gateway/adapters/web.py) | 70 |
| [backend/app/gateway/adapters/__init__.py](../backend/app/gateway/adapters/__init__.py) | 48 |
| [backend/app/gateway/modes.py](../backend/app/gateway/modes.py) | 38 |

### docs (2)

| File | File length |
|---|---:|
| [docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md](../docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md) | 3592 |
| [docs/RUN_READY_WORKFLOW_PLAN.md](../docs/RUN_READY_WORKFLOW_PLAN.md) | 626 |

### backend/app/systems (15)

| File | File length |
|---|---:|
| [backend/app/systems/copies.py](../backend/app/systems/copies.py) | 690 |
| [backend/app/systems/sql_discovery.py](../backend/app/systems/sql_discovery.py) | 345 |
| [backend/app/systems/example_values.py](../backend/app/systems/example_values.py) | 329 |
| [backend/app/systems/linking.py](../backend/app/systems/linking.py) | 287 |
| [backend/app/systems/drift.py](../backend/app/systems/drift.py) | 236 |
| [backend/app/systems/catalog.py](../backend/app/systems/catalog.py) | 189 |
| [backend/app/systems/discovery.py](../backend/app/systems/discovery.py) | 174 |
| [backend/app/systems/subset.py](../backend/app/systems/subset.py) | 167 |
| [backend/app/systems/masking.py](../backend/app/systems/masking.py) | 145 |
| [backend/app/systems/rows.py](../backend/app/systems/rows.py) | 141 |
| [backend/app/systems/types.py](../backend/app/systems/types.py) | 139 |
| [backend/app/systems/models.py](../backend/app/systems/models.py) | 128 |
| [backend/app/systems/repair.py](../backend/app/systems/repair.py) | 107 |
| [backend/app/systems/fingerprints.py](../backend/app/systems/fingerprints.py) | 89 |
| [backend/app/systems/__init__.py](../backend/app/systems/__init__.py) | 15 |

### backend/app/verification (12)

| File | File length |
|---|---:|
| [backend/app/verification/run.py](../backend/app/verification/run.py) | 564 |
| [backend/app/verification/promotion.py](../backend/app/verification/promotion.py) | 493 |
| [backend/app/verification/scenarios.py](../backend/app/verification/scenarios.py) | 485 |
| [backend/app/verification/assertions.py](../backend/app/verification/assertions.py) | 359 |
| [backend/app/verification/effects.py](../backend/app/verification/effects.py) | 234 |
| [backend/app/verification/gaps.py](../backend/app/verification/gaps.py) | 194 |
| [backend/app/verification/environment.py](../backend/app/verification/environment.py) | 166 |
| [backend/app/verification/shadow.py](../backend/app/verification/shadow.py) | 152 |
| [backend/app/verification/attribution.py](../backend/app/verification/attribution.py) | 91 |
| [backend/app/verification/context.py](../backend/app/verification/context.py) | 86 |
| [backend/app/verification/models.py](../backend/app/verification/models.py) | 54 |
| [backend/app/verification/__init__.py](../backend/app/verification/__init__.py) | 36 |

### backend/app/expressions (7)

| File | File length |
|---|---:|
| [backend/app/expressions/functions.py](../backend/app/expressions/functions.py) | 644 |
| [backend/app/expressions/program.py](../backend/app/expressions/program.py) | 625 |
| [backend/app/expressions/decisions.py](../backend/app/expressions/decisions.py) | 411 |
| [backend/app/expressions/syntax.py](../backend/app/expressions/syntax.py) | 401 |
| [backend/app/expressions/types.py](../backend/app/expressions/types.py) | 230 |
| [backend/app/expressions/transforms.py](../backend/app/expressions/transforms.py) | 89 |
| [backend/app/expressions/__init__.py](../backend/app/expressions/__init__.py) | 13 |

### backend/app/layers (10)

| File | File length |
|---|---:|
| [backend/app/layers/workflow/scenario_blueprint_layer.py](../backend/app/layers/workflow/scenario_blueprint_layer.py) | 599 |
| [backend/app/layers/workflow/chain_check_layer.py](../backend/app/layers/workflow/chain_check_layer.py) | 492 |
| [backend/app/layers/workflow/readiness_layer.py](../backend/app/layers/workflow/readiness_layer.py) | 357 |
| [backend/app/layers/workflow/api_step_layer.py](../backend/app/layers/workflow/api_step_layer.py) | 154 |
| [backend/app/layers/codegen/v3.py](../backend/app/layers/codegen/v3.py) | 129 |
| [backend/app/layers/workflow/expression_step_layer.py](../backend/app/layers/workflow/expression_step_layer.py) | 127 |
| [backend/app/layers/workflow/ir_final_check_layer.py](../backend/app/layers/workflow/ir_final_check_layer.py) | 125 |
| [backend/app/layers/workflow/ledger_layer.py](../backend/app/layers/workflow/ledger_layer.py) | 119 |
| [backend/app/layers/workflow/handover_layer.py](../backend/app/layers/workflow/handover_layer.py) | 88 |
| [backend/app/layers/workflow/ir_compile_layer.py](../backend/app/layers/workflow/ir_compile_layer.py) | 83 |

### frontend/src/components (7)

| File | File length |
|---|---:|
| [frontend/src/components/workflows/VersionsPanel.tsx](../frontend/src/components/workflows/VersionsPanel.tsx) | 605 |
| [frontend/src/components/plan/PlanBlueprintView.tsx](../frontend/src/components/plan/PlanBlueprintView.tsx) | 569 |
| [frontend/src/components/workflows/DecisionTableEditor.tsx](../frontend/src/components/workflows/DecisionTableEditor.tsx) | 368 |
| [frontend/src/components/settings/SettingsVersions.tsx](../frontend/src/components/settings/SettingsVersions.tsx) | 249 |
| [frontend/src/components/admin/MistralEnvironmentField.tsx](../frontend/src/components/admin/MistralEnvironmentField.tsx) | 178 |
| [frontend/src/components/graph/fromBlueprint.ts](../frontend/src/components/graph/fromBlueprint.ts) | 71 |
| [frontend/src/components/runs/RunNoticeToasts.tsx](../frontend/src/components/runs/RunNoticeToasts.tsx) | 51 |

### backend/app/workflow_ir (7)

| File | File length |
|---|---:|
| [backend/app/workflow_ir/check.py](../backend/app/workflow_ir/check.py) | 587 |
| [backend/app/workflow_ir/lift.py](../backend/app/workflow_ir/lift.py) | 317 |
| [backend/app/workflow_ir/sql_domains.py](../backend/app/workflow_ir/sql_domains.py) | 252 |
| [backend/app/workflow_ir/sql_semantics.py](../backend/app/workflow_ir/sql_semantics.py) | 191 |
| [backend/app/workflow_ir/model.py](../backend/app/workflow_ir/model.py) | 109 |
| [backend/app/workflow_ir/lower.py](../backend/app/workflow_ir/lower.py) | 100 |
| [backend/app/workflow_ir/__init__.py](../backend/app/workflow_ir/__init__.py) | 8 |

### backend/app/routes (5)

| File | File length |
|---|---:|
| [backend/app/routes/verification.py](../backend/app/routes/verification.py) | 348 |
| [backend/app/routes/gateway.py](../backend/app/routes/gateway.py) | 272 |
| [backend/app/routes/gateway_databases.py](../backend/app/routes/gateway_databases.py) | 218 |
| [backend/app/routes/systems.py](../backend/app/routes/systems.py) | 133 |
| [backend/app/routes/expressions.py](../backend/app/routes/expressions.py) | 74 |

### frontend/src/routes (2)

| File | File length |
|---|---:|
| [frontend/src/routes/connections.tsx](../frontend/src/routes/connections.tsx) | 609 |
| [frontend/src/routes/systems.tsx](../frontend/src/routes/systems.tsx) | 434 |

### tool-service/tests (7)

| File | File length |
|---|---:|
| [tool-service/tests/test_contract_v3.py](../tool-service/tests/test_contract_v3.py) | 230 |
| [tool-service/tests/test_rate_limits.py](../tool-service/tests/test_rate_limits.py) | 160 |
| [tool-service/tests/test_verifier_extras.py](../tool-service/tests/test_verifier_extras.py) | 84 |
| [tool-service/tests/test_review_hold.py](../tool-service/tests/test_review_hold.py) | 59 |
| [tool-service/tests/test_saved_defaults.py](../tool-service/tests/test_saved_defaults.py) | 52 |
| [tool-service/tests/test_requirements_field.py](../tool-service/tests/test_requirements_field.py) | 48 |
| [tool-service/tests/test_could_not_run.py](../tool-service/tests/test_could_not_run.py) | 39 |

### backend/app/step_makers (5)

| File | File length |
|---|---:|
| [backend/app/step_makers/expression.py](../backend/app/step_makers/expression.py) | 308 |
| [backend/app/step_makers/api.py](../backend/app/step_makers/api.py) | 254 |
| [backend/app/step_makers/kind.py](../backend/app/step_makers/kind.py) | 60 |
| [backend/app/step_makers/action.py](../backend/app/step_makers/action.py) | 36 |
| [backend/app/step_makers/__init__.py](../backend/app/step_makers/__init__.py) | 1 |

### backend/app/plan_review (4)

| File | File length |
|---|---:|
| [backend/app/plan_review/layer.py](../backend/app/plan_review/layer.py) | 289 |
| [backend/app/plan_review/blueprint.py](../backend/app/plan_review/blueprint.py) | 214 |
| [backend/app/plan_review/prompts.py](../backend/app/plan_review/prompts.py) | 46 |
| [backend/app/plan_review/__init__.py](../backend/app/plan_review/__init__.py) | 4 |

### frontend/src/api (3)

| File | File length |
|---|---:|
| [frontend/src/api/verification.ts](../frontend/src/api/verification.ts) | 242 |
| [frontend/src/api/gateway.ts](../frontend/src/api/gateway.ts) | 116 |
| [frontend/src/api/systems.ts](../frontend/src/api/systems.ts) | 102 |

### backend/app/requirements (3)

| File | File length |
|---|---:|
| [backend/app/requirements/ledger.py](../backend/app/requirements/ledger.py) | 405 |
| [backend/app/requirements/prompts.py](../backend/app/requirements/prompts.py) | 50 |
| [backend/app/requirements/__init__.py](../backend/app/requirements/__init__.py) | 4 |

### runner (5)

| File | File length |
|---|---:|
| [runner/entrypoint.py](../runner/entrypoint.py) | 314 |
| [runner/allowed_packages.toml](../runner/allowed_packages.toml) | 31 |
| [runner/Dockerfile](../runner/Dockerfile) | 19 |
| [runner/Dockerfile.base](../runner/Dockerfile.base) | 11 |
| [runner/requirements.txt](../runner/requirements.txt) | 4 |

### runner/service (3)

| File | File length |
|---|---:|
| [runner/service/execution.py](../runner/service/execution.py) | 248 |
| [runner/service/main.py](../runner/service/main.py) | 119 |
| [runner/service/__init__.py](../runner/service/__init__.py) | 1 |

### tool-service/app/synthesis (2)

| File | File length |
|---|---:|
| [tool-service/app/synthesis/v3_checks.py](../tool-service/app/synthesis/v3_checks.py) | 239 |
| [tool-service/app/synthesis/runner_client.py](../tool-service/app/synthesis/runner_client.py) | 121 |

### runner/ports (1)

| File | File length |
|---|---:|
| [runner/ports/__init__.py](../runner/ports/__init__.py) | 288 |

### runner/tests (2)

| File | File length |
|---|---:|
| [runner/tests/test_runner.py](../runner/tests/test_runner.py) | 271 |
| [runner/tests/__init__.py](../runner/tests/__init__.py) | 0 |

### backend/app/core (1)

| File | File length |
|---|---:|
| [backend/app/core/concurrent.py](../backend/app/core/concurrent.py) | 233 |

### backend/app/app_settings (1)

| File | File length |
|---|---:|
| [backend/app/app_settings/versions.py](../backend/app/app_settings/versions.py) | 186 |

### backend/app (1)

| File | File length |
|---|---:|
| [backend/app/runner_client.py](../backend/app/runner_client.py) | 174 |

### frontend/src/lib (1)

| File | File length |
|---|---:|
| [frontend/src/lib/notify.ts](../frontend/src/lib/notify.ts) | 102 |

### backend (1)

| File | File length |
|---|---:|
| [backend/requirements-adapters.txt](../backend/requirements-adapters.txt) | 8 |

### test_assets/o2c_postgres (9)

| File | File length |
|---|---:|
| [test_assets/o2c_postgres/02_seed.sql](../test_assets/o2c_postgres/02_seed.sql) | 11935 |
| [test_assets/o2c_postgres/paste_parts/part_05_data.sql](../test_assets/o2c_postgres/paste_parts/part_05_data.sql) | 2831 |
| [test_assets/o2c_postgres/paste_parts/part_04_data.sql](../test_assets/o2c_postgres/paste_parts/part_04_data.sql) | 2511 |
| [test_assets/o2c_postgres/paste_parts/part_03_data.sql](../test_assets/o2c_postgres/paste_parts/part_03_data.sql) | 1810 |
| [test_assets/o2c_postgres/paste_parts/part_06_data.sql](../test_assets/o2c_postgres/paste_parts/part_06_data.sql) | 1412 |
| [test_assets/o2c_postgres/paste_parts/part_07_data.sql](../test_assets/o2c_postgres/paste_parts/part_07_data.sql) | 1412 |
| [test_assets/o2c_postgres/paste_parts/part_02_data.sql](../test_assets/o2c_postgres/paste_parts/part_02_data.sql) | 1124 |
| [test_assets/o2c_postgres/paste_parts/part_08_data.sql](../test_assets/o2c_postgres/paste_parts/part_08_data.sql) | 797 |
| [test_assets/o2c_postgres/paste_parts/part_01_schema.sql](../test_assets/o2c_postgres/paste_parts/part_01_schema.sql) | 404 |

### test_assets/process_documents (2)

| File | File length |
|---|---:|
| [test_assets/process_documents/o2c_receive_verify_by_customer_v0_1.json](../test_assets/process_documents/o2c_receive_verify_by_customer_v0_1.json) | 13255 |
| [test_assets/process_documents/customer_order_management_v1_1.json](../test_assets/process_documents/customer_order_management_v1_1.json) **(new)** | 3662 |

### test_assets/process_templates (5)

| File | File length |
|---|---:|
| [test_assets/process_templates/customer_order_management/customer_order_management_process_template_v1_1.schema.json](../test_assets/process_templates/customer_order_management/customer_order_management_process_template_v1_1.schema.json) **(new)** | 1680 |
| [test_assets/process_templates/enterprise_ontology_instance/receive_verify_by_customer.blank.json](../test_assets/process_templates/enterprise_ontology_instance/receive_verify_by_customer.blank.json) | 1599 |
| [test_assets/process_templates/enterprise_ontology_instance/build_receive_verify_example.py](../test_assets/process_templates/enterprise_ontology_instance/build_receive_verify_example.py) | 1114 |
| [test_assets/process_templates/customer_order_management/build_template.py](../test_assets/process_templates/customer_order_management/build_template.py) **(new)** | 355 |
| [test_assets/process_templates/enterprise_ontology_instance/RECEIVE_VERIFY_EXAMPLE.md](../test_assets/process_templates/enterprise_ontology_instance/RECEIVE_VERIFY_EXAMPLE.md) | 188 |

### (repo root) (1)

| File | File length |
|---|---:|
| [CustomerOrderMgmt_All_Tables.sql](../CustomerOrderMgmt_All_Tables.sql) **(new)** | 2440 |

### test_assets/run_inputs (4)

| File | File length |
|---|---:|
| [test_assets/run_inputs/o2c_receive_verify_inputs.sql](../test_assets/run_inputs/o2c_receive_verify_inputs.sql) | 101 |
| [test_assets/run_inputs/dbq_fetch_erp_shipment_context.sql](../test_assets/run_inputs/dbq_fetch_erp_shipment_context.sql) | 89 |
| [test_assets/run_inputs/o2c_receive_verify_inputs.json](../test_assets/run_inputs/o2c_receive_verify_inputs.json) | 72 |
| [test_assets/run_inputs/o2c_01_load_reference_data.json](../test_assets/run_inputs/o2c_01_load_reference_data.json) **(new)** | 25 |
