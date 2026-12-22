/**
 * The planned workflow as the user reviews it, before anything is built.
 *
 * The graph on the left (who does each step, new or reused, how many of the
 * user's requirements it carries out, what changed since the last round); the
 * selected step's details on the right; tabs below for the requirements and
 * their coverage, the records passed between steps, the example runs, what the
 * build needs from the user, and what will be created.
 */
import { useMemo, useState } from "react";
import {
  Background,
  BackgroundVariant,
  Handle,
  Position,
  ReactFlow,
  ReactFlowProvider,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  AlertTriangle,
  Bot,
  Code2,
  Database,
  GitBranch,
  ListChecks,
  Minus,
  PencilLine,
  Plug,
  Plus,
  Recycle,
  Shuffle,
  UserCheck,
  type LucideIcon,
} from "lucide-react";
import type { PlanBlueprint, PlanCheck, PlanPerformer, PlanStep } from "@/types";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  PLAN_NODE_HEIGHT,
  PLAN_NODE_WIDTH,
  blueprintToGraph,
  type PlanFlowNode,
} from "@/components/graph/fromBlueprint";

const PERFORMER: Record<PlanPerformer, { label: string; icon: LucideIcon; tone: string }> = {
  agent: { label: "AI agent", icon: Bot, tone: "text-primary border-primary/40 bg-primary/10" },
  code: { label: "Code", icon: Code2, tone: "text-emerald border-emerald/40 bg-emerald/10" },
  database: {
    label: "Database query",
    icon: Database,
    tone: "text-cyan border-cyan/40 bg-cyan/10",
  },
  integration: {
    label: "Integration",
    icon: Plug,
    tone: "text-purple border-purple/40 bg-purple/10",
  },
  human: {
    label: "Person approves",
    icon: UserCheck,
    tone: "text-amber border-amber/40 bg-amber/10",
  },
  condition: {
    label: "Condition",
    icon: GitBranch,
    tone: "text-muted-foreground border-border bg-background-elevated",
  },
  transform: {
    label: "Transform",
    icon: Shuffle,
    tone: "text-muted-foreground border-border bg-background-elevated",
  },
};

const DIFF = {
  added: { ring: "border-emerald/70 ring-2 ring-emerald/30", label: "New", icon: Plus },
  modified: { ring: "border-amber/70 ring-2 ring-amber/25", label: "Changed", icon: PencilLine },
  removed: { ring: "border-red/60 border-dashed opacity-55", label: "Removed", icon: Minus },
} as const;

function PlanNode({ data }: NodeProps<PlanFlowNode>) {
  const { step, isEntry, diff, requirementCount, selected } = data;
  const performer = PERFORMER[step.performer] ?? PERFORMER.agent;
  const Icon = performer.icon;
  const diffStyle = diff ? DIFF[diff] : null;
  return (
    <div
      style={{ width: PLAN_NODE_WIDTH, minHeight: PLAN_NODE_HEIGHT - 16 }}
      className={cn(
        "cursor-pointer rounded-xl border bg-background px-3 py-2 text-left shadow-sm transition",
        selected ? "border-primary ring-2 ring-primary/30" : "border-border",
        diffStyle?.ring,
      )}
    >
      <Handle type="target" position={Position.Left} className="!bg-primary" />
      <div className="flex items-center gap-1.5">
        <span
          className={cn(
            "inline-flex items-center gap-1 rounded border px-1.5 py-px text-[9px] font-semibold uppercase",
            performer.tone,
          )}
        >
          <Icon className="size-2.5" /> {performer.label}
        </span>
        {step.origin.status === "reuse" ? (
          <span className="inline-flex items-center gap-0.5 rounded border border-border px-1 py-px text-[9px] text-muted-foreground">
            <Recycle className="size-2.5" /> reuse
          </span>
        ) : step.origin.status === "new" ? (
          <span className="rounded border border-border px-1 py-px text-[9px] text-muted-foreground">
            new
          </span>
        ) : null}
        {diffStyle ? (
          <span className="ml-auto inline-flex items-center gap-0.5 text-[9px] font-semibold text-foreground">
            <diffStyle.icon className="size-2.5" /> {diffStyle.label}
          </span>
        ) : null}
      </div>
      <p className="mt-1 truncate text-xs font-semibold text-foreground">
        {isEntry ? "▶ " : ""}
        {step.name}
      </p>
      <p className="line-clamp-2 text-[10px] leading-snug text-muted-foreground">{step.purpose}</p>
      {requirementCount ? (
        <p className="mt-1 inline-flex items-center gap-1 text-[9px] text-muted-foreground">
          <ListChecks className="size-2.5" /> {requirementCount} requirement
          {requirementCount === 1 ? "" : "s"}
        </p>
      ) : null}
      <Handle type="source" position={Position.Right} className="!bg-primary" />
    </div>
  );
}

const nodeTypes = { plan: PlanNode };

export function PlanBlueprintView({
  blueprint,
  previous,
  className,
}: {
  blueprint: PlanBlueprint;
  /** The plan shown in the previous round, so removed steps can still be drawn. */
  previous?: PlanBlueprint | undefined;
  className?: string;
}) {
  const { resolved: theme } = useTheme();
  const [selectedId, setSelectedId] = useState<string | null>(blueprint.entry_step ?? null);
  const { nodes, edges } = useMemo(
    () => blueprintToGraph(blueprint, { previous, selectedId }),
    [blueprint, previous, selectedId],
  );
  const selected = blueprint.steps.find((s) => s.id === selectedId) ?? null;
  const summary = blueprint.build_summary;
  const req = blueprint.requirements;
  const checks = blueprint.checks ?? [];
  const stopping = checks.filter((c) => c.severity === "blocker" || c.severity === "error");
  const [tab, setTab] = useState<string>(stopping.length ? "checks" : "requirements");

  return (
    <div className={cn("flex min-h-0 flex-col gap-3", className)}>
      {stopping.length ? (
        <button
          type="button"
          onClick={() => setTab("checks")}
          className="flex items-start gap-2 rounded-xl border border-red/30 bg-red/10 p-2.5 text-left text-[11px] text-red"
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <span>
            {stopping.length} check{stopping.length === 1 ? "" : "s"} say this plan would fail when
            built — see Checks. Ask for a change, or fix what it needs, before approving.
          </span>
        </button>
      ) : null}
      <div className="flex flex-wrap gap-1.5 text-[11px]">
        <Stat label="steps" value={blueprint.steps.length} />
        <Stat label="activities to build" value={summary.activities_to_build} />
        <Stat label="agents to create" value={summary.agents_to_create} />
        {summary.agents_reused ? (
          <Stat label="agents reused" value={summary.agents_reused} />
        ) : null}
        {summary.approvals ? <Stat label="approvals" value={summary.approvals} /> : null}
        {checks.length ? (
          <Stat label="checks to look at" value={checks.length} warn={stopping.length > 0} />
        ) : null}
        {req.total ? (
          <Stat
            label="requirements carried out"
            value={`${req.covered}/${req.total}`}
            warn={req.uncovered.length > 0}
          />
        ) : null}
      </div>

      <div className="grid min-h-0 gap-3 lg:grid-cols-[1fr_300px]">
        <div className="h-[340px] overflow-hidden rounded-xl border border-border">
          <ReactFlowProvider>
            <ReactFlow
              colorMode={theme}
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              nodesDraggable={false}
              nodesConnectable={false}
              onNodeClick={(_, node) => setSelectedId(node.id)}
              fitView
              fitViewOptions={{ maxZoom: 1, padding: 0.2 }}
              proOptions={{ hideAttribution: true }}
            >
              <Background
                variant={BackgroundVariant.Dots}
                gap={22}
                size={1}
                color="var(--border-strong)"
              />
            </ReactFlow>
          </ReactFlowProvider>
        </div>
        <StepDetail step={selected} blueprint={blueprint} />
      </div>

      <Tabs value={tab} onValueChange={setTab} className="min-h-0">
        <TabsList>
          {checks.length ? (
            <TabsTrigger value="checks">
              Checks
              {stopping.length ? ` (${stopping.length} stop the build)` : ` (${checks.length})`}
            </TabsTrigger>
          ) : null}
          <TabsTrigger value="requirements">
            Requirements{req.uncovered.length ? ` (${req.uncovered.length} open)` : ""}
          </TabsTrigger>
          <TabsTrigger value="data">Data</TabsTrigger>
          <TabsTrigger value="examples">Example runs</TabsTrigger>
          <TabsTrigger value="needs">Needs</TabsTrigger>
          <TabsTrigger value="build">Build</TabsTrigger>
        </TabsList>
        {checks.length ? (
          <TabsContent value="checks">
            <ChecksTab checks={checks} onSelect={setSelectedId} />
          </TabsContent>
        ) : null}
        <TabsContent value="requirements">
          <RequirementsTab blueprint={blueprint} onSelect={setSelectedId} />
        </TabsContent>
        <TabsContent value="data">
          <DataTab blueprint={blueprint} />
        </TabsContent>
        <TabsContent value="examples">
          <ExamplesTab blueprint={blueprint} />
        </TabsContent>
        <TabsContent value="needs">
          <NeedsTab blueprint={blueprint} />
        </TabsContent>
        <TabsContent value="build">
          <BuildTab blueprint={blueprint} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

function Stat({ label, value, warn }: { label: string; value: number | string; warn?: boolean }) {
  return (
    <span
      className={cn(
        "rounded-full border px-2 py-0.5",
        warn ? "border-amber/40 bg-amber/10 text-amber" : "border-border text-muted-foreground",
      )}
    >
      <span className="font-semibold text-foreground">{value}</span> {label}
    </span>
  );
}

function StepDetail({ step, blueprint }: { step: PlanStep | null; blueprint: PlanBlueprint }) {
  if (!step) {
    return (
      <div className="rounded-xl border border-border p-3 text-[11px] text-muted-foreground">
        Select a step to see what it does.
      </div>
    );
  }
  const performer = PERFORMER[step.performer] ?? PERFORMER.agent;
  const requirements = blueprint.requirements.items.filter((r) => step.requirements.includes(r.id));
  return (
    <div className="space-y-2 overflow-y-auto rounded-xl border border-border p-3 text-[11px]">
      <p className="text-sm font-semibold text-foreground">{step.name}</p>
      <p className="text-muted-foreground">{step.purpose}</p>
      <p>
        <span className="text-muted-foreground">Done by:</span> {performer.label}
        {step.origin.status === "reuse" ? ` — reuses ${step.origin.reuses}` : ""}
        {step.database ? ` — on ${step.database}` : ""}
        {step.reviewer_role ? ` — ${step.reviewer_role}` : ""}
      </p>
      {step.why ? <p className="text-muted-foreground">Why: {step.why}</p> : null}
      {step.expression ? (
        <p className="font-mono text-[10px] text-muted-foreground">{step.expression}</p>
      ) : null}
      {step.reads.length || step.writes ? (
        <p>
          <span className="text-muted-foreground">Reads</span> {step.reads.join(", ") || "—"}{" "}
          <span className="text-muted-foreground">· writes</span> {step.writes ?? "—"}
        </p>
      ) : null}
      {requirements.length ? (
        <div>
          <p className="font-medium text-foreground">Requirements it carries out</p>
          <ul className="mt-0.5 space-y-0.5">
            {requirements.map((r) => (
              <li key={r.id} className="text-muted-foreground">
                <span className="font-mono">{r.type}</span> {r.text}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function RequirementsTab({
  blueprint,
  onSelect,
}: {
  blueprint: PlanBlueprint;
  onSelect: (id: string) => void;
}) {
  const items = [...blueprint.requirements.items].sort(
    (a, b) => Number(b.steps.length === 0) - Number(a.steps.length === 0),
  );
  if (!items.length) {
    return <p className="text-[11px] text-muted-foreground">No requirements were listed.</p>;
  }
  return (
    <ul className="max-h-56 space-y-1 overflow-y-auto text-[11px]">
      {items.map((r) => {
        const out = r.status === "out_of_scope" || Boolean(r.superseded_by);
        return (
          <li key={r.id} className={cn(out && "opacity-60")}>
            <span className="font-mono text-muted-foreground">{r.type}</span> {r.text}
            {r.source === "plan_review" ? (
              <span className="ml-1 rounded border border-primary/40 px-1 text-[9px] text-primary">
                your change
              </span>
            ) : null}{" "}
            {r.superseded_by ? (
              <span className="text-muted-foreground">→ replaced by your change</span>
            ) : r.status === "out_of_scope" ? (
              <span className="text-muted-foreground">→ out of scope: {r.reason}</span>
            ) : r.steps.length ? (
              <span className="text-muted-foreground">
                →{" "}
                {r.steps.map((s, i) => (
                  <button
                    key={s}
                    type="button"
                    className="text-primary hover:underline"
                    onClick={() => onSelect(s)}
                  >
                    {i ? ", " : ""}
                    {s}
                  </button>
                ))}
              </span>
            ) : (
              <span className="text-amber">→ no step carries it out</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function DataTab({ blueprint }: { blueprint: PlanBlueprint }) {
  if (!blueprint.records.length) {
    return <p className="text-[11px] text-muted-foreground">No data contract was decided.</p>;
  }
  return (
    <div className="max-h-56 space-y-2 overflow-y-auto text-[11px]">
      {blueprint.records.map((r) => (
        <div key={r.name} className="rounded-lg border border-border px-2.5 py-1.5">
          <p>
            <span className="font-mono font-semibold text-foreground">{r.name}</span>{" "}
            <span className="text-muted-foreground">{r.description}</span>
          </p>
          <p className="text-muted-foreground">
            from {r.produced_by.join(", ") || r.origin || "the run input"} → read by{" "}
            {r.read_by.join(", ") || "—"}
          </p>
          <p className="mt-0.5 font-mono text-[10px] text-muted-foreground">
            {r.fields.map((f) => `${f.name}${f.type ? `: ${f.type}` : ""}`).join(" · ")}
          </p>
        </div>
      ))}
    </div>
  );
}

function ExamplesTab({ blueprint }: { blueprint: PlanBlueprint }) {
  const scenarios = blueprint.scenarios ?? [];
  if (!scenarios.length) {
    return (
      <p className="text-[11px] text-muted-foreground">
        Example runs are designed after the build, from the finished workflow.
      </p>
    );
  }
  return (
    <div className="max-h-56 space-y-2 overflow-y-auto text-[11px]">
      <p className="text-muted-foreground">
        Every step is built and tested against these runs. To change a value or add a case, say so
        in your change request.
      </p>
      {scenarios.map((s) => (
        <div key={s.name} className="rounded-lg border border-border px-2.5 py-1.5">
          <p className="font-semibold text-foreground">{s.name}</p>
          {s.description ? <p className="text-muted-foreground">{s.description}</p> : null}
          {s.outcome ? <p className="mt-0.5">Outcome: {s.outcome}</p> : null}
          {s.covers?.length ? (
            <p className="mt-0.5 font-mono text-muted-foreground">Tests {s.covers.join(", ")}</p>
          ) : null}
          {s.records && Object.keys(s.records).length ? (
            <details className="mt-1">
              <summary className="cursor-pointer text-muted-foreground">
                Records ({Object.keys(s.records).length})
              </summary>
              {Object.entries(s.records).map(([name, value]) => (
                <div key={name} className="mt-1">
                  <p className="font-mono text-foreground">{name}</p>
                  {s.notes?.[name] ? (
                    <p className="text-muted-foreground">{s.notes[name]}</p>
                  ) : null}
                  <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[10px]">
                    {JSON.stringify(value, null, 2)}
                  </pre>
                </div>
              ))}
            </details>
          ) : null}
        </div>
      ))}
    </div>
  );
}

function NeedsTab({ blueprint }: { blueprint: PlanBlueprint }) {
  if (!blueprint.needs.length) {
    return <p className="text-[11px] text-muted-foreground">Nothing is needed from you.</p>;
  }
  return (
    <ul className="max-h-56 space-y-1 overflow-y-auto text-[11px]">
      {blueprint.needs.map((n, i) => (
        <li key={n.key ?? i}>
          <span className="font-mono text-muted-foreground">{n.category}</span>{" "}
          {n.label || n.service || n.key}{" "}
          <span className="text-muted-foreground">
            → {n.connector_name || n.connection_name || n.secret_name || n.status}
          </span>
        </li>
      ))}
    </ul>
  );
}

function BuildTab({ blueprint }: { blueprint: PlanBlueprint }) {
  const s = blueprint.build_summary;
  return (
    <div className="space-y-1 text-[11px] text-muted-foreground">
      <p>
        {s.activities_to_build} activit{s.activities_to_build === 1 ? "y" : "ies"} written and
        tested; {s.agents_to_create} agent{s.agents_to_create === 1 ? "" : "s"} created
        {s.sub_agents ? ` (${s.sub_agents} sub-agents)` : ""}; {s.agents_reused} reused;{" "}
        {s.integrations} integration step{s.integrations === 1 ? "" : "s"}.
      </p>
      {blueprint.oversight.length ? <p>Human review: {blueprint.oversight.join("; ")}.</p> : null}
      {blueprint.reasoning ? <p>Why this shape: {blueprint.reasoning}</p> : null}
    </div>
  );
}

/** What approving the plan with these warnings accepts (plan_review.record_approvals). */
const ACCEPTED: Record<string, string> = {
  E2: "Approving accepts that these writes run without a person reviewing them, and could repeat if a run is retried.",
  E3: "Approving accepts that these steps send or publish to the outside world automatically.",
  E5: "Approving accepts that a run can stop part-way, with earlier systems already changed.",
};

const CHECK_TITLE: Record<string, string> = {
  C1: "Inputs wired",
  C2: "Field types",
  C3: "Linked systems",
  C4: "Allowed values",
  C5: "Reachable steps",
  C6: "Row limits",
  C7: "Type conversions",
  C8: "Decision tables",
  C10: "Run input",
  C11: "Code access",
  C12: "Agent text",
  E1: "Write access",
  E2: "Repeated writes",
  E3: "Outside actions",
  E5: "Partial runs",
  E6: "Items in loops",
  E7: "Untested writes",
};

function ChecksTab({ checks, onSelect }: { checks: PlanCheck[]; onSelect: (id: string) => void }) {
  const order = { blocker: 0, error: 1, warning: 2, info: 3 } as const;
  const sorted = [...checks].sort(
    (a, b) => order[a.severity] - order[b.severity] || a.code.localeCompare(b.code),
  );
  const accepted = [
    ...new Set(
      sorted.filter((c) => c.severity === "warning" && ACCEPTED[c.code]).map((c) => c.code),
    ),
  ];
  return (
    <div className="max-h-64 space-y-1.5 overflow-y-auto text-[11px]">
      {sorted.map((c, i) => {
        const stops = c.severity === "blocker" || c.severity === "error";
        return (
          <div
            key={`${c.code}-${c.node ?? ""}-${i}`}
            className={cn(
              "rounded-lg border px-2.5 py-1.5",
              stops ? "border-red/30 bg-red/5" : "border-amber/30",
            )}
          >
            <p className="flex flex-wrap items-center gap-1.5">
              <span className={cn("font-mono font-semibold", stops ? "text-red" : "text-amber")}>
                {c.code}
              </span>
              <span className="text-muted-foreground">{CHECK_TITLE[c.code] ?? ""}</span>
              {c.node ? (
                <button
                  type="button"
                  className="font-mono text-primary underline-offset-2 hover:underline"
                  onClick={() => onSelect(c.node as string)}
                >
                  {c.node}
                </button>
              ) : null}
              {c.port ? <span className="font-mono text-muted-foreground">· {c.port}</span> : null}
              <span className={cn("ml-auto", stops ? "text-red" : "text-amber")}>
                {stops ? "stops the build" : "warning"}
              </span>
            </p>
            <p className="mt-0.5 text-foreground">{c.message}</p>
            {c.fix ? <p className="mt-0.5 text-muted-foreground">Fix: {c.fix}</p> : null}
          </div>
        );
      })}
      {accepted.length ? (
        <div className="rounded-lg border border-border p-2 text-muted-foreground">
          {accepted.map((code) => (
            <p key={code}>{ACCEPTED[code]}</p>
          ))}
        </div>
      ) : null}
    </div>
  );
}
