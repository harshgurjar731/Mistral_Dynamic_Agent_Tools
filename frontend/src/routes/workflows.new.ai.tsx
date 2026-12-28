import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import { toast } from "@/lib/notify";
import { z } from "zod";
import {
  ArrowLeft,
  ArrowRight,
  CalendarClock,
  ChevronDown,
  Clock,
  Pencil,
  GitBranch,
  History,
  Layers,
  Loader2,
  Play,
  Plus,
  Sparkles,
  Square,
  Wand2,
  Zap,
} from "lucide-react";
import { parseEventData, type SSEEvent } from "@/api/sse";
import { errorMessage, QK, runsApi, workflowsApi, type RunDecision, type RunStatus } from "@/api";
import type { WorkflowDefinition } from "@/types";
import { usePlannerHistory } from "@/stores/plannerHistory";
import { useRunsStore } from "@/stores/runs";
import {
  LegacyPlannerTimeline,
  PLANNER_CARD_EVENTS,
  PLANNER_CARD_OWNER,
  plannerLayerCards,
  plannerLayerRaw,
  RollbackReportCard,
  type RollbackData,
  type PlannerStep,
  type PlannerStepType,
} from "@/components/workflows/PlannerCards";
import { type PlannerHistoryEntry } from "@/components/workflows/PlannerHistorySheet";
import { PlanningHistory, type OlderEntry } from "@/components/runs/PlanningHistory";
import { PlanningReport } from "@/components/runs/PlanningReport";
import { RUN_STATUS_META } from "@/components/runs/runMeta";
import { usePageCrumbs } from "@/components/layout/pageCrumbs";
import {
  ProcessKnowledgeControl,
  useProcessKnowledge,
} from "@/components/processes/ProcessKnowledgeControl";
import { PipelineTimeline } from "@/components/pipeline/PipelineTimeline";
import { BuildingBlockLegend } from "@/components/workflows/BuildingBlockLegend";
import { PlanDecisionDialog } from "@/components/workflows/PlanDecisionPanel";
import { RefineWorkspace } from "@/components/workflows/refine/RefineWorkspace";
import {
  useWorkflowPrerequisites,
  WorkflowPrerequisites,
} from "@/components/workflows/WorkflowPrerequisites";
import {
  applyPipelineEvent,
  EMPTY_PIPELINE,
  failPipeline,
  settlePipeline,
  type PipelineRun,
} from "@/components/pipeline/usePipelineRun";
import { formatElapsed } from "@/components/runs/runMeta";
import { stopRun, trackStartedRun } from "@/lib/runs/connections";
import { rulesLayerOpen } from "@/components/business-rules/BusinessRulesCard";
import type { FetchedBusinessRules } from "@/api/businessRules";
import { useElapsed, useRunReducer, useRunView, useTrackedRun } from "@/lib/runs/useRun";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useHostRunQuestions } from "@/lib/runs/questionHosts";

const searchSchema = z.object({
  /** The background planning run on screen. */
  run: z.string().optional(),
});

export const Route = createFileRoute("/workflows/new/ai")({
  validateSearch: searchSchema,
  head: () => ({
    meta: [
      { title: "Plan a workflow — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "Describe an outcome and watch the planner design, compile and register the DAG.",
      },
      { property: "og:title", content: "Plan a workflow — Agentic AI Design Patterns" },
      {
        property: "og:description",
        content: "Describe an outcome and watch the planner design, compile and register the DAG.",
      },
    ],
  }),
  component: AiPlannerPage,
});

const EXAMPLES = [
  "Assess a commercial property insurance claim end to end and produce a settlement recommendation",
  "Screen a supplier for sanctions and financial risk, then draft an onboarding decision memo",
  "Triage an inbound support ticket, gather account context and draft a reply for review",
];

const isErrorStep = (s: PlannerStep) => s.type === "error" || s.type === "fatal_error";

/* ── Run → view ────────────────────────────────────────────────────────── */

interface PlannerView {
  pipeline: PipelineRun;
  steps: PlannerStep[];
  /** Set once the run's `run_end` has been replayed. */
  end: { status: RunStatus; error: string | null } | null;
  /** Questions the run stopped to ask, by id, with the answer once given. */
  decisions: Record<string, { question: RunDecision; choice?: string; by?: string }>;
  /** Set when the user rolled the plan back. */
  rolledBack: RollbackData | null;
}

const initPlannerView = (): PlannerView => ({
  pipeline: EMPTY_PIPELINE,
  steps: [],
  end: null,
  decisions: {},
  rolledBack: null,
});

/** The question the run is waiting on, if any. */
const pendingDecision = (view: PlannerView): RunDecision | null =>
  view.end
    ? null
    : (Object.values(view.decisions).find((d) => d.choice === undefined)?.question ?? null);

/**
 * The planner's event handling as a pure fold, so a run watched live, reopened
 * mid-way, or replayed after a reload renders the same timeline.
 */
function reducePlanner(view: PlannerView, event: SSEEvent): PlannerView {
  const pipeline = applyPipelineEvent(view.pipeline, event.type, event.data);
  if (pipeline) return { ...view, pipeline };

  const withStep = (type: PlannerStepType, content: unknown): PlannerStep[] => [
    ...view.steps,
    { id: `${view.steps.length}-${type}`, type, content },
  ];

  if (PLANNER_CARD_EVENTS.has(event.type)) {
    const parsed = parseEventData<unknown>(event);
    if (typeof parsed === "string") return view;
    // Sent again, whole, each time a decision uses a rule: only the last one counts.
    if (event.type === "business_rules_applied")
      return {
        ...view,
        steps: [
          ...view.steps.filter((s) => s.type !== event.type),
          { id: event.type, type: event.type, content: parsed },
        ],
      };
    return { ...view, steps: withStep(event.type as PlannerStepType, parsed) };
  }

  switch (event.type) {
    case "decision_required": {
      const q = parseEventData<RunDecision>(event);
      if (typeof q === "string" || !q.id) return view;
      return { ...view, decisions: { ...view.decisions, [q.id]: { question: q } } };
    }
    case "decision_made": {
      const a = parseEventData<{ id?: string; choice?: string; by?: string }>(event);
      const entry = typeof a === "string" || !a.id ? undefined : view.decisions[a.id];
      if (typeof a === "string" || !a.id || !entry) return view;
      return {
        ...view,
        decisions: {
          ...view.decisions,
          [a.id]: { question: entry.question, choice: a.choice ?? "", by: a.by ?? "user" },
        },
      };
    }
    case "plan_rolled_back": {
      const r = parseEventData<RollbackData>(event);
      return typeof r === "string" ? view : { ...view, rolledBack: r };
    }
    case "error":
      return {
        ...view,
        steps: withStep("error", event.data),
        pipeline: failPipeline(view.pipeline, event.data),
      };
    case "fatal_error": {
      const f = parseEventData<{ error?: string }>(event);
      return {
        ...view,
        steps: withStep("fatal_error", typeof f === "string" ? f : (f.error ?? "Planning failed")),
        pipeline: failPipeline(view.pipeline, "This step could not be completed."),
      };
    }
    case "run_end": {
      const end = parseEventData<{ status?: RunStatus; error?: string | null }>(event);
      const status: RunStatus = typeof end === "string" ? "completed" : (end.status ?? "completed");
      const error = typeof end === "string" ? null : (end.error ?? null);
      if (status === "completed") {
        return { ...view, end: { status, error }, pipeline: settlePipeline(view.pipeline) };
      }
      if (status === "cancelled") {
        return {
          ...view,
          end: { status, error },
          pipeline: failPipeline(
            view.pipeline,
            view.rolledBack ? "Rolled back at your request." : "Stopped before it finished.",
          ),
        };
      }
      // Failed or interrupted: make sure there is an error row to restart from.
      const message = error ?? "Planning failed";
      return {
        ...view,
        end: { status, error },
        pipeline: failPipeline(view.pipeline, message),
        steps: view.steps.some(isErrorStep) ? view.steps : withStep("error", message),
      };
    }
    default:
      return view;
  }
}

/**
 * A minimal timeline reconstructed from a saved workflow definition, for
 * workflows this browser never watched being planned. The planner's own
 * decomposition is not recoverable — dependency edges and stated purposes are
 * not persisted — so this shows what the steps became, not what was asked for.
 * A "tool"-type step is a standalone activity, never an agent capability.
 */
function historyFromWorkflow(wf: WorkflowDefinition): PlannerHistoryEntry {
  const text = (v: unknown) => (typeof v === "string" && v ? v : undefined);
  const wfSteps = wf.steps ?? [];
  const agentSteps = wfSteps.filter((s) => s.type === "agent");
  const activitySteps = wfSteps.filter((s) => s.type === "tool");
  const agentName = (s: (typeof wfSteps)[number]) =>
    text(s.config["agent_name"]) ?? text(s.config["agent_id"]) ?? s.id;

  const steps: PlannerStep[] = [
    {
      id: `${wf.name}-capabilities`,
      type: "capabilities",
      content: {
        description: wf.description ?? "",
        capabilities: wfSteps.map((s) => ({
          id: s.id,
          name: text(s.config["agent_name"]) ?? text(s.config["tool_name"]) ?? s.id,
          purpose: s.description ?? "",
          tier: s.tier ?? undefined,
          kind:
            s.type === "tool" ? "activity" : String(s.type) === "connector" ? "connector" : "agent",
          parallelisable: Boolean(s.parallel_group),
        })),
      },
    },
    ...activitySteps.map((s) => ({
      id: `${wf.name}-activity-${s.id}`,
      type: "activity_new" as const,
      content: { tool_name: text(s.config["tool_name"]) ?? s.id, status: "existing" },
    })),
    ...agentSteps.map((s) => ({
      id: `${wf.name}-agent-${s.id}`,
      type: "agent_exists" as const,
      content: {
        agent_name: agentName(s),
        model: text(s.config["model"]) ?? "",
        tools: Array.isArray(s.config["tools"]) ? s.config["tools"] : [],
        tier: s.tier ?? undefined,
      },
    })),
    {
      id: `${wf.name}-ready`,
      type: "workflow_ready",
      content: {
        workflow_name: wf.name,
        description: wf.description ?? "",
        step_count: wfSteps.length,
        agents: agentSteps.map(agentName),
        entry_step: wf.entry_step,
        dag: { steps: wfSteps },
      },
    },
  ];

  return {
    id: `backend-${wf.name}`,
    goal: wf.description || `Build the "${wf.name}" workflow`,
    workflowName: wf.name,
    status: "completed",
    createdAt: 0,
    steps,
    fromBackend: true,
  };
}

function AiPlannerPage() {
  const navigate = useNavigate({ from: Route.fullPath });
  const { run: runId } = Route.useSearch();
  const runs = usePlannerHistory((s) => s.runs);
  const addRun = usePlannerHistory((s) => s.addRun);
  const clearRuns = usePlannerHistory((s) => s.clear);

  const [goal, setGoal] = useState("");
  const [starting, setStarting] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [timelineOpen, setTimelineOpen] = useState(true);
  /** The timeline card's view: the layer chain, or the run's timings and details. */
  const [tab, setTab] = useState<"pipeline" | "details">("pipeline");
  /** Editing the goal of a run on screen, to plan it again. */
  const [editing, setEditing] = useState(false);
  /** A locally saved history entry being replayed, instead of a live run. */
  const [replay, setReplay] = useState<PlannerHistoryEntry | null>(null);

  const bottomRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const process = useProcessKnowledge("workflow");

  const tracked = useTrackedRun(runId);
  const { missing } = useRunView(runId);
  const view = useRunReducer(runId, reducePlanner, initPlannerView);
  // This page shows the plan's questions itself (PlanDecisionDialog below).
  useHostRunQuestions(runId);

  // Until the run's summary loads, a run without a replayed ending counts as live.
  const running =
    Boolean(runId) && !missing && !view.end && (tracked ? tracked.status === "running" : true);
  const elapsed = useElapsed(tracked?.created_at, running, tracked?.finished_at);

  // Coming back to the planner lands on the run still in flight (or one that
  // finished while the user was away), rather than on an empty form.
  const attachedRef = useRef(false);
  useEffect(() => {
    if (attachedRef.current) return;
    attachedRef.current = true;
    if (runId) return;
    const candidate = Object.values(useRunsStore.getState().runs)
      .filter((r) => r.kind === "workflow_plan" && (r.status === "running" || !r.seen))
      .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""))[0];
    if (candidate) void navigate({ search: { run: candidate.id }, replace: true });
  }, [navigate, runId]);

  // Show the goal of whichever run is on screen.
  useEffect(() => {
    if (runId && tracked?.title) setGoal(tracked.title);
  }, [runId, tracked?.title]);

  // Saved workflows fill in history for plans this browser never watched.
  const { data: savedWorkflows } = useQuery({
    queryKey: QK.workflows(),
    queryFn: workflowsApi.list,
    enabled: historyOpen,
  });

  const history = useMemo<PlannerHistoryEntry[]>(() => {
    const known = new Set(runs.map((r) => r.workflowName).filter(Boolean));
    const synthetic = (savedWorkflows?.workflows ?? [])
      .filter((wf) => !wf.archived && wf.name && !known.has(wf.name))
      .map(historyFromWorkflow);
    return [...runs, ...synthetic];
  }, [runs, savedWorkflows]);

  // What the server's history cannot show: this browser's records of runs the
  // server has dropped, and saved workflows with no planning record.
  const olderEntries = useMemo<OlderEntry[]>(
    () =>
      history.map((h) => ({
        id: h.id,
        runId: h.runId,
        title: h.goal,
        status: h.status,
        createdAt: h.createdAt,
        output: h.workflowName,
        detail: h.detail,
        note: h.fromBackend ? "Saved workflow — no planning record" : undefined,
      })),
    [history],
  );

  const steps = useMemo(() => (replay ? (replay.steps ?? []) : view.steps), [replay, view.steps]);
  const pipeline = useMemo<PipelineRun>(
    () =>
      replay
        ? {
            manifest: replay.manifest ?? [],
            runtime: replay.runtime ?? {},
            activeNote: "",
            started: (replay.manifest?.length ?? 0) > 0,
          }
        : view.pipeline,
    [replay, view.pipeline],
  );

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [steps.length, pipeline.runtime, pipeline.activeNote]);

  // Grow the goal box with its content, up to a cap.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(Math.max(el.scrollHeight, 180), 320)}px`;
  }, [goal]);

  const workflowName = useMemo(() => {
    const step = steps.find((s) => s.type === "workflow_ready");
    return step ? ((step.content as { workflow_name?: string }).workflow_name ?? null) : null;
  }, [steps]);
  const hasFailure = useMemo(() => steps.some(isErrorStep), [steps]);
  // Once the plan has a name, the header shows it.
  usePageCrumbs(
    workflowName ? [{ label: "Plan with AI", to: "/workflows/new/ai" }, workflowName] : [],
  );
  const decision = replay ? null : pendingDecision(view);
  // Once the workflow is saved: while it is reviewed, and after planning ends.
  const showPrereqs =
    Boolean(workflowName) &&
    !replay &&
    !view.rolledBack &&
    (decision?.kind === "review_workflow" || (!running && !hasFailure));
  const prereq = useWorkflowPrerequisites(showPrereqs ? workflowName : null);
  const reviewing = decision?.kind === "review_workflow";
  // Once the workflow is saved it can be refined: while it is under review
  // (applied changes are re-checked and compiled when it is accepted) and
  // after planning ends.
  const showRefine =
    Boolean(workflowName) && !replay && !view.rolledBack && (reviewing || !running);
  const layerCards = useMemo(() => plannerLayerCards(steps), [steps]);
  const layerRaw = useMemo(() => plannerLayerRaw(steps), [steps]);
  // A live run leaves only errors outside the chain; a run replayed without a
  // manifest renders all its steps as plain rows.
  const unowned = useMemo(
    () => (pipeline.manifest.length > 0 ? steps.filter((s) => !PLANNER_CARD_OWNER[s.type]) : steps),
    [steps, pipeline.manifest.length],
  );

  // Record a finished run in local history, once per run.
  useEffect(() => {
    if (!runId || !view.end || replay) return;
    if (usePlannerHistory.getState().runs.some((r) => r.runId === runId)) return;
    const failed = view.steps.find(isErrorStep);
    const { status, error } = view.end;
    const name = view.steps.find((s) => s.type === "workflow_ready");
    addRun({
      runId,
      goal: tracked?.title ?? goal,
      status:
        status === "cancelled"
          ? "cancelled"
          : status === "completed" && !failed
            ? "completed"
            : "failed",
      detail: failed ? String(failed.content) : (error ?? undefined),
      workflowName: name
        ? ((name.content as { workflow_name?: string }).workflow_name ?? null)
        : null,
      manifest: view.pipeline.manifest,
      runtime: view.pipeline.runtime,
      steps: view.steps,
    });
  }, [runId, view, replay, tracked?.title, goal, addRun]);

  const submit = useCallback(
    async (override?: string) => {
      const value = (override ?? goal).trim();
      if (!value || running || starting) return;
      setStarting(true);
      try {
        const run = await runsApi.startWorkflowPlan(value, process.request);
        trackStartedRun(run);
        setReplay(null);
        setEditing(false);
        setTab("pipeline");
        setGoal(value);
        void navigate({ search: { run: run.id } });
      } catch (err) {
        toast.error(`Could not start planning: ${errorMessage(err)}`);
      } finally {
        setStarting(false);
      }
    },
    [goal, navigate, running, starting, process.request],
  );

  const newPlan = () => {
    setReplay(null);
    setEditing(false);
    setTab("pipeline");
    setGoal("");
    void navigate({ search: {} });
    textareaRef.current?.focus();
  };

  const openServerRun = (id: string) => {
    setHistoryOpen(false);
    setReplay(null);
    setEditing(false);
    void navigate({ search: { run: id } });
  };

  const openHistoryEntry = (entry: PlannerHistoryEntry) => {
    setHistoryOpen(false);
    setEditing(false);
    setGoal(entry.goal);
    if (entry.runId && useRunsStore.getState().runs[entry.runId]) {
      // Still tracked: reopen the run itself, which replays from the server.
      setReplay(null);
      void navigate({ search: { run: entry.runId } });
      return;
    }
    setReplay(entry);
    void navigate({ search: {} });
  };

  const activeHistoryId =
    replay?.id ?? (runId ? (runs.find((r) => r.runId === runId)?.id ?? null) : null);
  const started = Boolean(runId) || replay !== null || starting;
  const bareReplay = replay !== null && !pipeline.started && steps.length === 0;
  const busy = running || starting;
  // A run on screen gets a compact header instead of the goal form.
  const compact = (Boolean(runId) || replay !== null) && !editing && !starting;
  const headerStatus: RunStatus =
    (replay?.status as RunStatus | undefined) ??
    (running ? "running" : (view.end?.status ?? tracked?.status ?? "running"));
  const statusMeta = RUN_STATUS_META[headerStatus] ?? RUN_STATUS_META.running;
  const StatusIcon = statusMeta.icon;
  const startedAt = tracked?.created_at
    ? new Date(tracked.created_at)
    : replay?.createdAt
      ? new Date(replay.createdAt)
      : null;
  const layerProgress = tracked?.progress;

  return (
    <div
      className={cn(
        "relative mx-auto flex min-h-[calc(100dvh-3.5rem)] w-full flex-col px-5 py-6 transition-[max-width] duration-500",
        showRefine ? "max-w-6xl" : "max-w-3xl",
      )}
    >
      {/* ── Hero / goal ── */}
      <motion.div
        layout
        className={cn(
          "mx-auto w-full max-w-3xl transition-all duration-500",
          compact ? "mb-6" : started ? "mb-10" : "mt-[10vh]",
        )}
      >
        <div className="mb-4 flex items-center justify-between">
          <Link
            to="/workflows/new"
            className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-surface-hover hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" /> Back
          </Link>
          <div className="flex items-center gap-2">
            {started ? (
              <button
                type="button"
                onClick={newPlan}
                className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-surface-hover hover:text-foreground"
              >
                <Plus className="size-3.5" /> New plan
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => setHistoryOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border/60 px-3 py-1.5 text-xs font-medium text-muted-foreground transition hover:border-border hover:bg-surface-hover hover:text-foreground"
            >
              <History className="size-3.5" />
              View History{runs.length > 0 ? ` (${runs.length})` : ""}
            </button>
          </div>
        </div>

        {compact ? (
          <div className="rounded-2xl border border-border/60 p-4 glass">
            <div className="flex items-start gap-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-xl border border-primary/25 bg-primary/10 text-primary">
                <GitBranch className="size-4.5" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-[10px] font-semibold tracking-wider text-muted-foreground uppercase">
                  {replay ? "Past plan" : "Planning goal"}
                </p>
                <p className="mt-0.5 line-clamp-3 text-sm leading-relaxed text-foreground">
                  {tracked?.title ?? replay?.goal ?? goal}
                </p>
              </div>
              <span
                className={cn(
                  "flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                  statusMeta.chip,
                )}
              >
                <StatusIcon
                  className={cn("size-2.5", headerStatus === "running" && "animate-spin")}
                />
                {statusMeta.label}
              </span>
            </div>

            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 pl-[3.25rem] text-[11px] text-muted-foreground">
              {startedAt ? (
                <span className="flex items-center gap-1 tabular-nums">
                  <CalendarClock className="size-3" />
                  {startedAt.toLocaleString(undefined, {
                    day: "numeric",
                    month: "short",
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                  })}
                </span>
              ) : null}
              {elapsed != null ? (
                <span className="flex items-center gap-1 tabular-nums">
                  <Clock className="size-3" />
                  {formatElapsed(elapsed)}
                  {running ? " so far" : ""}
                </span>
              ) : null}
              {layerProgress?.total ? (
                <span className="flex items-center gap-1 tabular-nums">
                  <Layers className="size-3" />
                  {layerProgress.done}/{layerProgress.total} layers
                </span>
              ) : null}
              {running && (layerProgress?.note || layerProgress?.label) ? (
                <span className="min-w-0 truncate text-primary">
                  {layerProgress.note || layerProgress.label}
                </span>
              ) : null}
            </div>
            {layerProgress?.total ? (
              <div className="mt-2.5 ml-[3.25rem] h-1 overflow-hidden rounded-full bg-border/60">
                <div
                  className={cn(
                    "h-full rounded-full transition-[width] duration-500",
                    statusMeta.bar,
                  )}
                  style={{
                    width: `${Math.round(
                      (layerProgress.fraction ?? layerProgress.done / layerProgress.total) * 100,
                    )}%`,
                  }}
                />
              </div>
            ) : null}

            <div className="mt-3 flex flex-wrap justify-end gap-2 border-t border-border/60 pt-3">
              {running && runId ? (
                <Button variant="outline" size="sm" onClick={() => void stopRun(runId)}>
                  <Square className="size-3.5" /> Stop
                </Button>
              ) : null}
              <Button
                variant="outline"
                size="sm"
                disabled={running}
                title={running ? "Stop the run to plan again" : undefined}
                onClick={() => {
                  setGoal(tracked?.title ?? replay?.goal ?? goal);
                  setEditing(true);
                }}
              >
                <Pencil className="size-3.5" /> Edit goal and plan again
              </Button>
            </div>
          </div>
        ) : (
          <>
            <div className="mb-8 text-center">
              <div className="relative mx-auto mb-6 w-fit">
                <div
                  className="absolute -inset-10 rounded-full opacity-20 blur-3xl"
                  style={{ background: "var(--gradient-brand)" }}
                />
                <div className="relative grid size-16 place-items-center rounded-2xl border border-border/60 glass">
                  <GitBranch className="size-7 text-primary" />
                </div>
              </div>
              <h1 className="text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">
                What <span className="text-gradient-brand">workflow</span> do you want to build?
              </h1>
              <p className="mt-3 text-sm text-muted-foreground">
                Describe your goal — agents, tools, and the entire pipeline will be assembled
                automatically.
              </p>
            </div>

            <div className="rounded-2xl border border-border/60 p-2 shadow-2xl glass transition focus-within:border-primary/40 focus-within:ring-2 focus-within:ring-primary/20">
              <textarea
                ref={textareaRef}
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    void submit();
                  }
                }}
                placeholder="e.g. Build a multi-step insurance claim processing pipeline that validates claims, queries the database, checks weather, and generates a report…"
                rows={6}
                disabled={busy}
                className="custom-scrollbar min-h-[180px] w-full resize-none overflow-y-auto bg-transparent px-4 py-3 text-base text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
              />
              <ProcessKnowledgeControl
                state={process}
                goal={goal}
                disabled={busy}
                className="mx-2 mt-1"
              />
              <div className="mt-2 flex items-center justify-between gap-3 border-t border-border/60 p-2">
                <span className="flex items-center gap-2 text-xs text-muted-foreground">
                  <Sparkles className="size-3.5 text-primary" />
                  <span className="hidden sm:inline">
                    Enter to plan · Shift + Enter for a new line
                  </span>
                </span>
                <div className="flex items-center gap-2">
                  {editing ? (
                    <Button variant="ghost" onClick={() => setEditing(false)}>
                      Cancel
                    </Button>
                  ) : null}
                  {running && runId ? (
                    <Button variant="outline" onClick={() => void stopRun(runId)}>
                      <Square className="size-3.5" /> Stop
                    </Button>
                  ) : null}
                  <button
                    type="button"
                    onClick={() => void submit()}
                    disabled={!goal.trim() || busy}
                    className="inline-flex items-center gap-2 rounded-xl bg-gradient-brand px-5 py-2.5 text-sm font-medium text-primary-foreground shadow-lg transition hover:opacity-90 disabled:opacity-50"
                  >
                    {busy ? (
                      <>
                        <Loader2 className="size-4 animate-spin" />{" "}
                        {starting ? "Starting…" : "Planning…"}
                      </>
                    ) : (
                      <>
                        Plan Workflow <ArrowRight className="size-4" />
                      </>
                    )}
                  </button>
                </div>
              </div>
            </div>
          </>
        )}

        {!started ? (
          <div className="mt-6 grid gap-2 sm:grid-cols-3">
            {EXAMPLES.map((ex) => (
              <button
                key={ex}
                type="button"
                onClick={() => setGoal(ex)}
                className="rounded-xl border border-border/60 px-3 py-2.5 text-left text-xs leading-relaxed text-muted-foreground transition hover:border-primary/40 hover:bg-surface-hover hover:text-foreground"
              >
                {ex}
              </button>
            ))}
          </div>
        ) : null}
      </motion.div>

      {/* ── Timeline ── */}
      {started ? (
        <div className="space-y-5 pb-24">
          <div className="mx-auto w-full max-w-3xl space-y-5">
            <div className="rounded-2xl border border-border/50 bg-surface/40 p-5 backdrop-blur-sm">
              <div className={cn("flex items-center gap-2", timelineOpen && "mb-4")}>
                <Zap className="size-3.5 text-primary" />
                {runId && !replay ? (
                  <div
                    role="tablist"
                    className="flex rounded-lg border border-border bg-background-elevated/60 p-0.5"
                  >
                    {(
                      [
                        ["pipeline", "Pipeline"],
                        ["details", "Details & timing"],
                      ] as const
                    ).map(([value, label]) => (
                      <button
                        key={value}
                        type="button"
                        role="tab"
                        aria-selected={tab === value}
                        onClick={() => {
                          setTab(value);
                          setTimelineOpen(true);
                        }}
                        className={cn(
                          "rounded-md px-2.5 py-1 text-[11px] font-medium transition",
                          tab === value
                            ? "bg-surface text-foreground shadow-sm"
                            : "text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                ) : (
                  <span className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
                    {replay ? "Planning Timeline" : "Planning Pipeline"}
                  </span>
                )}
                {showRefine ? (
                  <button
                    type="button"
                    onClick={() => setTimelineOpen((o) => !o)}
                    aria-expanded={timelineOpen}
                    className="ml-auto inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-muted-foreground transition hover:bg-surface-hover hover:text-foreground"
                  >
                    {timelineOpen ? "Hide details" : "Show details"}
                    <ChevronDown
                      className={cn("size-3 transition-transform", !timelineOpen && "-rotate-90")}
                    />
                  </button>
                ) : null}
                {running ? (
                  <span className="ml-auto inline-flex items-center gap-1.5 rounded-full border border-primary/25 bg-primary/10 px-2 py-0.5 text-[10px] font-medium text-primary">
                    <span className="size-1.5 animate-pulse rounded-full bg-primary" />
                    Planning
                    {elapsed != null ? (
                      <span className="font-mono tabular-nums opacity-80">
                        {formatElapsed(elapsed)}
                      </span>
                    ) : null}
                  </span>
                ) : null}
              </div>

              {timelineOpen && tab === "details" && runId && !replay ? (
                <PlanningReport runId={runId} live={running} />
              ) : timelineOpen ? (
                <>
                  {running ? (
                    <p className="mb-4 flex items-start gap-2 rounded-lg border border-border/50 bg-background-elevated/40 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
                      <Layers className="mt-0.5 size-3 shrink-0 text-primary" />
                      Planning runs in the background. You can leave this page — it keeps going, and
                      this timeline picks up where it is when you come back.
                    </p>
                  ) : null}

                  <div className="space-y-5">
                    {missing ? (
                      <p className="text-xs text-muted-foreground">
                        This planning run is no longer available — it may have been cleared from the
                        server’s run log.
                      </p>
                    ) : pipeline.manifest.length > 0 ? (
                      <>
                        <BuildingBlockLegend />
                        <PipelineTimeline
                          manifest={pipeline.manifest}
                          runtime={pipeline.runtime}
                          activeNote={pipeline.activeNote}
                          activeFraction={pipeline.activeFraction}
                          rewinds={pipeline.rewinds}
                          openLayers={rulesLayerOpen(
                            steps.find((s) => s.type === "business_rules")?.content as
                              FetchedBusinessRules | undefined,
                          )}
                          cards={layerCards}
                          raw={layerRaw}
                        />
                      </>
                    ) : busy || (runId && !view.end) ? (
                      <div className="shimmer h-16 rounded-xl border border-border/50" />
                    ) : null}

                    <LegacyPlannerTimeline
                      steps={unowned}
                      onRestart={() => void submit(tracked?.title ?? goal)}
                      restartDisabled={busy}
                    />

                    {view.rolledBack && !replay ? (
                      <RollbackReportCard data={view.rolledBack} />
                    ) : view.end?.status === "cancelled" && !replay ? (
                      <p className="text-xs text-muted-foreground">
                        Planning was stopped before it finished. Anything already created is kept.
                      </p>
                    ) : null}

                    {bareReplay ? (
                      <p className="text-xs text-muted-foreground">
                        This browser kept only the outcome of this run, so its steps can’t be shown.
                      </p>
                    ) : null}
                  </div>
                </>
              ) : null}
            </div>

            {decision && runId ? <PlanDecisionDialog runId={runId} decision={decision} /> : null}

            {showPrereqs && workflowName ? (
              <WorkflowPrerequisites workflowName={workflowName} />
            ) : null}
          </div>

          {/* ── Refine ── */}
          {showRefine && workflowName ? (
            <motion.section
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              className="space-y-3"
              aria-labelledby="refine-heading"
            >
              <div className="flex flex-wrap items-end justify-between gap-3">
                <div>
                  <h2
                    id="refine-heading"
                    className="flex items-center gap-2 text-lg font-semibold tracking-tight text-foreground"
                  >
                    <Wand2 className="size-4 text-primary" /> Refine your workflow
                  </h2>
                  <p className="mt-1 max-w-2xl text-xs leading-relaxed text-muted-foreground">
                    Something missing, wrong, or not needed? Say what to change — each request is
                    previewed on the graph before you apply it.
                    {reviewing
                      ? " Applied changes are checked and compiled again when you accept the workflow above."
                      : " Publish when you are happy with it."}
                  </p>
                </div>
                <Link
                  to="/workflows/$workflowName/refine"
                  params={{ workflowName }}
                  className="text-xs font-medium text-primary transition hover:underline"
                >
                  Open full screen
                </Link>
              </div>
              <RefineWorkspace
                workflowName={workflowName}
                origin={reviewing ? "planner" : "editor"}
                allowPublish={!reviewing}
                className="h-[640px]"
              />
            </motion.section>
          ) : null}

          {/* ── Final CTA ── */}
          {workflowName && !running && !hasFailure && !view.rolledBack ? (
            <motion.div
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              className="mx-auto flex w-full max-w-3xl flex-wrap gap-3"
            >
              <button
                type="button"
                onClick={() =>
                  navigate({
                    to: "/workflows/$workflowName",
                    params: { workflowName },
                  })
                }
                className="inline-flex min-w-[160px] flex-1 items-center justify-center gap-2 rounded-xl bg-gradient-brand py-4 text-base font-semibold text-primary-foreground shadow-xl transition hover:opacity-90"
              >
                <GitBranch className="size-5" /> View Workflow DAG
              </button>
              <Button
                variant="outline"
                disabled={!prereq.data?.ready}
                title={
                  prereq.data?.ready ? undefined : "Complete the prerequisites above before running"
                }
                onClick={() =>
                  navigate({ to: "/workflows/$workflowName/execute", params: { workflowName } })
                }
                className="h-auto rounded-xl px-5 py-4"
              >
                <Play className="size-4" />
                {prereq.data?.ready ? "Run workflow" : "Run (prerequisites pending)"}
              </Button>
              <Button variant="outline" asChild className="h-auto rounded-xl px-5 py-4">
                <Link to="/workflows">Manage Workflows</Link>
              </Button>
            </motion.div>
          ) : null}

          <div ref={bottomRef} />
        </div>
      ) : null}

      <PlanningHistory
        kind="workflow_plan"
        title="Planning history"
        open={historyOpen}
        onOpenChange={setHistoryOpen}
        activeRunId={runId ?? null}
        onOpenRun={openServerRun}
        older={olderEntries}
        activeOlderId={activeHistoryId}
        onOpenOlder={(id) => {
          const entry = history.find((h) => h.id === id);
          if (entry) openHistoryEntry(entry);
        }}
        onClearOlder={clearRuns}
      />
    </div>
  );
}
