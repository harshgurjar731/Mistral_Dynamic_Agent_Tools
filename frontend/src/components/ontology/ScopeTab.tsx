import { useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { Crosshair, Loader2, Sparkles } from "lucide-react";
import { errorMessage, ontologyApi, QK } from "@/api";
import type { ClassificationResult } from "@/types";
import { GlassPanel, GlassPanelHeader } from "@/components/glass/GlassPanel";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { GraphCanvas, type SimpleEdge, type SimpleNode } from "./GraphCanvas";
import { kindColor, kindLabel } from "./graphTones";
import { LivePercent } from "@/components/activity/LiveProgress";
import { useCanCall } from "@/lib/policy";

/**
 * Two rehearsals of the same machinery the planner uses: what a goal narrows
 * the ontology down to, and how a resource description gets classified.
 */
export function ScopeTab() {
  const [submitted, setSubmitted] = useState("");
  const canClassify = useCanCall("POST", "/api/ontology/classify");
  return (
    <div className="grid gap-5 xl:grid-cols-2">
      <ScopePanel submitted={submitted} onSubmit={setSubmitted} />
      {canClassify ? <ClassifyPanel /> : null}
      {submitted ? <ScopedGraph goal={submitted} /> : null}
    </div>
  );
}

/** The scoped subgraph, full width under both panels so it has room to read. */
function ScopedGraph({ goal }: { goal: string }) {
  const graph = useQuery({
    queryKey: QK.scopeGraph(goal),
    queryFn: () => ontologyApi.scopeGraph(goal),
  });
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const nodes = useMemo<SimpleNode[]>(
    () =>
      (graph.data?.nodes ?? []).map((n) => ({
        id: n.id,
        label: n.label,
        sublabel: kindLabel(n.kind),
        color: kindColor(n.kind),
        group: n.kind,
        weight: n.degree,
      })),
    [graph.data],
  );
  const edges = useMemo<SimpleEdge[]>(
    () =>
      (graph.data?.edges ?? []).map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.label,
        dashed: e.reveal === "reverse",
      })),
    [graph.data],
  );

  return (
    <GlassPanel className="xl:col-span-2">
      <GlassPanelHeader
        title="Scoped subgraph"
        description={
          graph.data?.scoped
            ? `${nodes.length} nodes the planner would work within for this goal.`
            : "The goal matched no domain, so the planner would see everything."
        }
      />
      <div className="p-4">
        {graph.isLoading ? (
          <p className="technical-label">Drawing…</p>
        ) : graph.isError ? (
          <ErrorState error={graph.error} onRetry={() => graph.refetch()} />
        ) : (
          <GraphCanvas
            nodes={nodes}
            edges={edges}
            layout="network"
            nodeStyle="dot"
            groupLabel={kindLabel}
            selectedId={selectedId}
            onNodeClick={(id) => setSelectedId((cur) => (cur === id ? null : id))}
            onPaneClick={() => setSelectedId(null)}
            className="h-[32rem]"
            empty={
              <EmptyState
                title="Nothing to draw."
                description="No domain matched, so there is no narrower graph."
              />
            }
          />
        )}
      </div>
    </GlassPanel>
  );
}

function ScopePanel({
  submitted,
  onSubmit,
}: {
  submitted: string;
  onSubmit: (goal: string) => void;
}) {
  const [goal, setGoal] = useState(submitted);

  const scope = useQuery({
    queryKey: QK.scope(submitted),
    queryFn: () => ontologyApi.scope(submitted),
    enabled: submitted.length > 0,
  });

  return (
    <GlassPanel>
      <GlassPanelHeader
        title="Goal scoping"
        description="What the planner narrows to before it picks agents."
      />
      <div className="space-y-3 p-4">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            onSubmit(goal.trim());
          }}
          className="flex gap-2"
        >
          <Input
            placeholder="e.g. settle a commercial property claim"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />
          <Button type="submit" disabled={!goal.trim()}>
            <Crosshair className="size-4" /> Scope
          </Button>
        </form>

        {!submitted ? (
          <EmptyState
            title="Nothing scoped yet."
            description="Enter a goal to see which domains it matches and how strongly."
            className="py-10"
          />
        ) : scope.isLoading ? (
          <p className="technical-label">Scoping…</p>
        ) : scope.isError ? (
          <ErrorState error={scope.error} onRetry={() => scope.refetch()} />
        ) : scope.data ? (
          <div className="space-y-3">
            <div className="rounded-lg border border-border bg-background-elevated/60 p-3">
              <p className="eyebrow mb-1">Result</p>
              <p className="text-sm text-foreground">
                {scope.data.scoped
                  ? scope.data.label
                  : "No domain matched — planning stays global."}
              </p>
              {scope.data.domains.length > 0 ? (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {scope.data.domains.map((d) => (
                    <span
                      key={d}
                      className="rounded border border-indigo/30 bg-indigo/10 px-2 py-0.5 font-mono text-[10px] text-indigo"
                    >
                      {d}
                    </span>
                  ))}
                </div>
              ) : null}
            </div>

            {scope.data.scores.length > 0 ? (
              <div>
                <p className="eyebrow mb-1.5">Match strength</p>
                <ul className="space-y-1">
                  {scope.data.scores.slice(0, 8).map(([id, score]) => (
                    <li key={id} className="flex items-center gap-2">
                      <span className="w-40 shrink-0 truncate font-mono text-[10px] text-muted-foreground">
                        {id}
                      </span>
                      <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted/50">
                        <span
                          className="block h-full bg-gradient-brand"
                          style={{ width: `${Math.min(100, Math.round(score * 100))}%` }}
                        />
                      </span>
                      <span className="technical-label w-10 text-right">{score.toFixed(2)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {scope.data.processes?.length ? (
              <div>
                <p className="eyebrow mb-1.5">
                  Process knowledge — what would be used
                  {scope.data.process_threshold != null
                    ? ` (needs a score of ${scope.data.process_threshold})`
                    : ""}
                </p>
                <ul className="space-y-1">
                  {scope.data.processes.map((p, i) => {
                    const picked =
                      i === scope.data.processes!.findIndex((c) => c.has_document) &&
                      p.has_document &&
                      p.score >= (scope.data.process_threshold ?? 0);
                    return (
                      <li
                        key={p.concept_id}
                        className={
                          picked
                            ? "rounded-md border border-indigo/30 bg-indigo/5 px-2 py-1.5"
                            : "rounded-md border border-border/50 px-2 py-1.5"
                        }
                      >
                        <div className="flex items-center gap-2 text-[11px]">
                          <span className="min-w-0 flex-1 truncate text-foreground">{p.label}</span>
                          <span className="technical-label">{p.score.toFixed(1)}</span>
                          {picked ? (
                            <span className="text-[10px] font-semibold text-indigo">USED</span>
                          ) : !p.has_document ? (
                            <span className="text-[10px] text-muted-foreground">no document</span>
                          ) : null}
                        </div>
                        <p className="truncate text-[10px] text-muted-foreground">
                          {p.path}
                          {p.why.length ? ` — ${p.why.join("; ")}` : ""}
                        </p>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ) : scope.data.scoped ? (
              <p className="text-[11px] text-muted-foreground">
                No business process is filed under this scope yet.
              </p>
            ) : null}
          </div>
        ) : null}
      </div>
    </GlassPanel>
  );
}

function ClassifyPanel() {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [result, setResult] = useState<ClassificationResult | null>(null);

  const classify = useMutation({
    mutationFn: () =>
      ontologyApi.classify({
        name,
        description,
        instructions,
        subject_kind: "agent",
      }),
    onSuccess: (r) => {
      setResult(r.result);
      toast.success(r.classified ? "Classified." : "Nothing matched the vocabulary.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <GlassPanel>
      <GlassPanelHeader
        title="Classifier rehearsal"
        description="How a description maps onto the vocabulary — no annotation is written."
      />
      <div className="space-y-3 p-4">
        <div>
          <label className="eyebrow mb-1.5 block">Name</label>
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <label className="eyebrow mb-1.5 block">Description</label>
          <Textarea rows={3} value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div>
          <label className="eyebrow mb-1.5 block">Instructions</label>
          <Textarea
            rows={5}
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </div>
        <Button
          onClick={() => classify.mutate()}
          disabled={classify.isPending || !name.trim()}
          className="w-full"
        >
          {classify.isPending ? (
            <>
              <Loader2 className="size-4 animate-spin" />
              <LivePercent />
            </>
          ) : (
            <Sparkles className="size-4" />
          )}
          Classify
        </Button>

        {result ? (
          <div className="space-y-2.5 border-t border-border pt-3">
            <ConceptRow label="Tier" values={result.tier ? [result.tier] : []} tone="amber" />
            <ConceptRow label="Domains" values={result.domains} tone="indigo" />
            <ConceptRow label="Requires" values={result.requires_capability} tone="cyan" />
            <ConceptRow label="Provides" values={result.provides_capability} tone="emerald" />
            <ConceptRow label="Data classes" values={result.data_classes} tone="purple" />
            {result.reasoning ? (
              <div>
                <p className="eyebrow mb-1">Reasoning</p>
                <p className="text-xs text-muted-foreground">{result.reasoning}</p>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </GlassPanel>
  );
}

function ConceptRow({
  label,
  values,
  tone,
}: {
  label: string;
  values: string[];
  tone: "indigo" | "cyan" | "emerald" | "purple" | "amber";
}) {
  const toneClass = {
    indigo: "border-indigo/30 bg-indigo/10 text-indigo",
    cyan: "border-cyan/30 bg-cyan/10 text-cyan",
    emerald: "border-emerald/30 bg-emerald/10 text-emerald",
    purple: "border-purple/30 bg-purple/10 text-purple",
    amber: "border-amber/30 bg-amber/10 text-amber",
  }[tone];

  return (
    <div className="flex items-start gap-2">
      <span className="technical-label w-24 shrink-0 pt-1">{label}</span>
      <div className="flex min-w-0 flex-1 flex-wrap gap-1.5">
        {values.length === 0 ? (
          <span className="text-[11px] text-muted-foreground">—</span>
        ) : (
          values.map((v) => (
            <span
              key={v}
              className={`rounded border px-2 py-0.5 font-mono text-[10px] ${toneClass}`}
            >
              {v}
            </span>
          ))
        )}
      </div>
    </div>
  );
}
