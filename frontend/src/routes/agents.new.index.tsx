import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  ArrowRight,
  BookOpen,
  Bot,
  Check,
  Clock,
  Copy,
  FileText,
  Layers,
  ListChecks,
  Lock,
  MessageSquare,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wrench,
  Zap,
} from "lucide-react";
import { agentsApi, errorMessage, QK, rulesApi } from "@/api";
import type { AgentCreate } from "@/api/agents";
import { CreateAgentModal } from "@/components/agents/CreateAgentModal";
import {
  AtAGlance,
  CreatePage,
  Edge,
  LiveRunRow,
  PathCard,
  SvgNode,
  type CompareRow,
} from "@/components/shared/CreatePaths";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { AgentCopySource } from "@/lib/agentCopy";
import { useCan } from "@/lib/auth";
import { toast } from "@/lib/notify";
import { formatRelative } from "@/lib/status";
import { useRunsStore } from "@/stores/runs";

export const Route = createFileRoute("/agents/new/")({
  head: () => ({
    meta: [
      { title: "New agent — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "Design an agent from a goal, set one up yourself, or start from a copy.",
      },
      { property: "og:title", content: "New agent — Agentic AI Design Patterns" },
      {
        property: "og:description",
        content: "Design an agent from a goal, set one up yourself, or start from a copy.",
      },
    ],
  }),
  component: NewAgentPage,
});

/* ── Illustrations: an agent coming together the way each path makes it ── */

/** A goal goes in; the orchestrator equips one agent. */
function DesignArt() {
  return (
    <svg viewBox="0 0 300 130" className="h-full w-full" aria-hidden>
      <rect
        x={6}
        y={46}
        width={84}
        height={38}
        rx={10}
        className="fill-background/80 stroke-border-strong"
      />
      <MessageSquare x={14} y={57} width={14} height={14} className="text-purple" />
      <rect x={34} y={57} width={46} height={4} rx={2} className="fill-foreground/35" />
      <rect x={34} y={67} width={32} height={4} rx={2} className="fill-foreground/20" />
      <Edge d="M90 65 H132" tone="purple" flow />
      <circle cx={158} cy={65} r={24} className="fill-purple/10 stroke-purple/40">
        <animate attributeName="r" values="24;36" dur="2.2s" repeatCount="indefinite" />
        <animate attributeName="opacity" values="0.9;0" dur="2.2s" repeatCount="indefinite" />
      </circle>
      <circle cx={158} cy={65} r={24} className="fill-purple/20 stroke-purple" strokeWidth={1.4} />
      <Bot x={146} y={53} width={24} height={24} className="text-purple" />
      <Edge d="M246 27 C206 27 212 58 183 60" tone="purple" flow />
      <Edge d="M246 65 H183" tone="purple" flow />
      <Edge d="M246 103 C206 103 212 72 183 70" tone="purple" flow />
      <SvgNode x={246} y={14} tone="cyan" icon={Wrench} />
      <SvgNode x={246} y={52} tone="pink" icon={BookOpen} />
      <SvgNode x={246} y={90} tone="emerald" icon={ShieldCheck} />
    </svg>
  );
}

/** The form, filled in by hand. */
function FormArt() {
  return (
    <svg viewBox="0 0 300 130" className="h-full w-full" aria-hidden>
      <rect
        x={62}
        y={8}
        width={176}
        height={114}
        rx={12}
        className="fill-background/85 stroke-cyan/50"
        strokeWidth={1.25}
      />
      <Bot x={76} y={18} width={16} height={16} className="text-cyan" />
      <rect x={100} y={24} width={64} height={5} rx={2.5} className="fill-foreground/35" />
      <rect
        x={76}
        y={42}
        width={148}
        height={26}
        rx={6}
        className="fill-cyan/5 stroke-border-strong"
      />
      <rect x={84} y={49} width={0} height={4} rx={2} className="fill-foreground/35">
        <animate
          attributeName="width"
          values="0;118;118"
          keyTimes="0;0.5;1"
          dur="3.6s"
          repeatCount="indefinite"
        />
      </rect>
      <rect x={84} y={58} width={0} height={4} rx={2} className="fill-foreground/20">
        <animate
          attributeName="width"
          values="0;0;84;84"
          keyTimes="0;0.4;0.75;1"
          dur="3.6s"
          repeatCount="indefinite"
        />
      </rect>
      <line x1={76} y1={83} x2={148} y2={83} className="stroke-border-strong" strokeWidth={3} />
      <circle cx={112} cy={83} r={6} className="fill-cyan">
        <animate attributeName="cx" values="94;132;94" dur="3.6s" repeatCount="indefinite" />
      </circle>
      <rect x={172} y={75} width={52} height={16} rx={8} className="fill-cyan/15 stroke-cyan/60" />
      <Check x={192} y={77} width={12} height={12} className="text-cyan" />
      <rect x={76} y={101} width={50} height={10} rx={5} className="fill-foreground/10" />
      <rect x={132} y={101} width={36} height={10} rx={5} className="fill-foreground/10" />
    </svg>
  );
}

function MiniAgent({ x, y, copy }: { x: number; y: number; copy?: boolean }) {
  return (
    <g>
      <rect
        x={x}
        y={y}
        width={104}
        height={76}
        rx={12}
        className={
          copy ? "fill-background/90 stroke-emerald/70" : "fill-background/60 stroke-border-strong"
        }
        strokeWidth={1.25}
      />
      <Bot
        x={x + 12}
        y={y + 12}
        width={20}
        height={20}
        className={copy ? "text-emerald" : "text-muted-foreground"}
      />
      <rect x={x + 40} y={y + 15} width={48} height={5} rx={2.5} className="fill-foreground/30" />
      <rect x={x + 40} y={y + 25} width={32} height={4} rx={2} className="fill-foreground/15" />
      {[0, 1, 2].map((i) => (
        <rect
          key={i}
          x={x + 12 + i * 28}
          y={y + 48}
          width={22}
          height={14}
          rx={5}
          className={
            copy ? "fill-emerald/15 stroke-emerald/60" : "fill-muted/40 stroke-border-strong"
          }
        />
      ))}
    </g>
  );
}

function CopyArt() {
  return (
    <svg viewBox="0 0 300 130" className="h-full w-full" aria-hidden>
      <MiniAgent x={44} y={18} />
      <g>
        <animateTransform
          attributeName="transform"
          type="translate"
          values="-100 -18; 0 0; 0 0"
          keyTimes="0; 0.45; 1"
          dur="3.2s"
          repeatCount="indefinite"
        />
        <MiniAgent x={152} y={36} copy />
      </g>
      <circle
        cx={150}
        cy={36}
        r={13}
        className="fill-background stroke-emerald"
        strokeWidth={1.4}
      />
      <Copy x={143} y={29} width={14} height={14} className="text-emerald" />
    </svg>
  );
}

/* ── At a glance ──────────────────────────────────────────────────────── */

const COMPARE: CompareRow[] = [
  {
    label: "What you provide",
    values: ["One sentence", "Instructions & settings", "What differs"],
  },
  {
    label: "Tools",
    values: ["Chosen, or built if missing", "Added afterwards", "Same as the original"],
  },
  {
    label: "Rules",
    values: ["Matched to the goal", "Yours, or suggested", "Same as the original"],
  },
  { label: "Good for", values: ["A new capability", "Full control", "A variant of what works"] },
];
const COMPARE_HEAD = [
  { label: "With AI", className: "text-purple" },
  { label: "By hand", className: "text-cyan" },
  { label: "Copy", className: "text-emerald" },
];

/** Agents offered as a starting point, newest first. */
const COPY_LIMIT = 100;

const NO_ROLE = "Not included in your role";

/* ── Page ─────────────────────────────────────────────────────────────── */

function NewAgentPage() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const can = useCan();
  const canDesign = can("orchestrator.use");
  const canManage = can("agents.manage");
  const canList = can("agents.view");

  const [sourceId, setSourceId] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [source, setSource] = useState<AgentCopySource | null>(null);

  const agents = useQuery({
    queryKey: QK.agentsPage(0, COPY_LIMIT, "newest"),
    queryFn: () => agentsApi.list(0, COPY_LIMIT, "newest"),
    enabled: canManage && canList,
  });
  const copyable = agents.data?.items ?? [];

  const runs = useRunsStore((s) => s.runs);
  const designing = useMemo(
    () =>
      Object.values(runs)
        .filter((r) => r.kind === "agent" && r.status === "running")
        .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? "")),
    [runs],
  );

  const create = useMutation({
    mutationFn: (body: AgentCreate) => agentsApi.create(body),
    onSuccess: (agent) => {
      toast.success("Agent created");
      void qc.invalidateQueries({ queryKey: QK.agents() });
      void navigate({ to: "/agents/$id", params: { id: agent.id } });
    },
    onError: (err) => toast.error(errorMessage(err)),
  });

  // The list leaves some fields out, so the copy starts from the agent itself.
  const loadSource = useMutation({
    mutationFn: async (id: string): Promise<AgentCopySource> => {
      const [agent, rules] = await Promise.all([
        agentsApi.get(id),
        rulesApi.agentRules(id).then(
          (r) => r.rules,
          () => null,
        ),
      ]);
      return { agent, rules };
    },
    onSuccess: (loaded) => {
      setSource(loaded);
      setFormOpen(true);
    },
    onError: (err) => toast.error(`Could not open the agent: ${errorMessage(err)}`),
  });

  const openBlankForm = () => {
    setSource(null);
    setFormOpen(true);
  };

  return (
    <CreatePage
      backTo="/agents"
      backLabel="All agents"
      icon={Bot}
      kicker="New agent"
      title={
        <>
          How do you want to <span className="text-gradient-brand">create</span> it?
        </>
      }
      description="Three ways in, one result — an agent you can chat with, run in a workflow and keep changing from its own page."
    >
      {designing.length > 0 ? (
        <section className="mx-auto mt-8 max-w-3xl space-y-2">
          <h2 className="flex items-center gap-1.5 text-[11px] font-semibold text-muted-foreground uppercase">
            <span className="pulse-dot size-1.5 rounded-full bg-primary text-primary" /> Still
            designing ({designing.length})
          </h2>
          <div className="grid grid-cols-1 gap-2">
            {designing.map((r) => (
              <LiveRunRow
                key={r.id}
                to="/agents/new/ai"
                id={r.id}
                title={r.title}
                createdAt={r.created_at}
                label={r.progress?.label}
              />
            ))}
          </div>
        </section>
      ) : null}

      <div className="mt-10 grid gap-5 lg:grid-cols-3">
        <PathCard
          tone="purple"
          step="01"
          icon={Sparkles}
          kicker="AI orchestrator"
          title="Describe the goal"
          description="Say what the agent should do in plain words. The orchestrator writes its instructions, picks or builds its tools, applies your rules and creates it."
          art={<DesignArt />}
          recommended
          traits={[
            { icon: MessageSquare, label: "One sentence" },
            { icon: Wrench, label: "Builds what's missing" },
            { icon: Clock, label: "Runs in background" },
          ]}
        >
          {canDesign ? (
            <Button asChild className="w-full bg-purple text-white hover:bg-purple/90">
              <Link to="/agents/new/ai">
                Design with AI <ArrowRight className="size-4" />
              </Link>
            </Button>
          ) : (
            <NoRole />
          )}
        </PathCard>

        <PathCard
          tone="cyan"
          step="02"
          icon={SlidersHorizontal}
          kicker="Manual setup"
          title="Set it up yourself"
          description="Write the instructions and choose the model, tier, guardrails and rules — for when you already know exactly what you want."
          art={<FormArt />}
          traits={[
            { icon: FileText, label: "Your instructions" },
            { icon: ShieldCheck, label: "Guardrails" },
            { icon: ListChecks, label: "Rule suggestions" },
          ]}
        >
          {canManage ? (
            <Button
              variant="outline"
              className="w-full border-cyan/40 text-cyan hover:bg-cyan/10 hover:text-cyan"
              onClick={openBlankForm}
            >
              Open the form <ArrowRight className="size-4" />
            </Button>
          ) : (
            <NoRole />
          )}
        </PathCard>

        <PathCard
          tone="emerald"
          step="03"
          icon={Copy}
          kicker="From an agent"
          title="Copy an agent"
          description="Start from one that already works. Its instructions, tools, libraries, connectors and rules open in the form under a new name."
          art={<CopyArt />}
          traits={[
            { icon: Layers, label: "Keeps its tools" },
            { icon: Zap, label: "Seconds to start" },
            { icon: Lock, label: "Original untouched" },
          ]}
        >
          {canManage && canList ? (
            <div className="flex gap-2">
              <Select value={sourceId} onValueChange={setSourceId}>
                <SelectTrigger
                  aria-label="Agent to copy"
                  className="h-9 min-w-0 flex-1 rounded-lg border-border/60 bg-background-elevated text-xs"
                >
                  <SelectValue
                    placeholder={
                      agents.isLoading
                        ? "Loading agents…"
                        : agents.isError
                          ? "Could not load agents"
                          : copyable.length
                            ? "Choose an agent"
                            : "No agents yet"
                    }
                  />
                </SelectTrigger>
                <SelectContent className="max-h-72 rounded-lg border-border-strong bg-popover/95 backdrop-blur-xl">
                  {copyable.map((a) => (
                    <SelectItem key={a.id} value={a.id} className="text-xs">
                      <span className="flex items-center gap-2">
                        <Bot className="size-3 text-muted-foreground" />
                        <span className="truncate">{a.name}</span>
                        {a.created_at ? (
                          <span className="text-[10px] text-muted-foreground">
                            {formatRelative(a.created_at)}
                          </span>
                        ) : null}
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button
                variant="outline"
                className="border-emerald/40 text-emerald hover:bg-emerald/10 hover:text-emerald"
                disabled={!sourceId || loadSource.isPending}
                onClick={() => loadSource.mutate(sourceId)}
              >
                {loadSource.isPending ? "Opening…" : "Copy"} <ArrowRight className="size-4" />
              </Button>
            </div>
          ) : (
            <NoRole />
          )}
        </PathCard>
      </div>

      <div className="mt-8 hidden md:block">
        <AtAGlance head={COMPARE_HEAD} rows={COMPARE} />
      </div>

      <CreateAgentModal
        open={formOpen}
        onOpenChange={setFormOpen}
        onCreate={(body) => create.mutate(body)}
        isCreating={create.isPending}
        source={source}
      />
    </CreatePage>
  );
}

function NoRole() {
  return (
    <p className="flex h-9 items-center justify-center gap-1.5 rounded-md border border-dashed border-border text-xs text-muted-foreground">
      <Lock className="size-3" /> {NO_ROLE}
    </p>
  );
}
