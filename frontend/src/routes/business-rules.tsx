/**
 * Business rules: what the business holds its work to, on the industry › domain ›
 * subdomain › process › subprocess tree. Extracted from process documents and
 * uploads, reviewed here, and fetched for every plan whose use case they match.
 */
import { useMemo, useState } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Ban,
  Building2,
  Check,
  FileStack,
  Lightbulb,
  Loader2,
  Plus,
  Scale,
  Search,
  Settings2,
  Upload,
  Workflow,
  X,
} from "lucide-react";
import { z } from "zod";
import { businessRulesApi, errorMessage, QK } from "@/api";
import type { IndustryForce, IndustryItem } from "@/api/industry";
import { RulesSources, RulesUploadDialog } from "@/components/business-rules/RulesDocuments";
import { RulesPreview } from "@/components/business-rules/RulesPreview";
import { GlassPanel } from "@/components/glass/GlassPanel";
import {
  IndustryItemCard,
  IndustryItemDialog,
  IndustryUsageDialog,
} from "@/components/industry/IndustryItems";
import { IndustryTree } from "@/components/industry/IndustryTree";
import { FORCE, FORCE_ORDER, forceOf, nodePath, SELECT_CLASS } from "@/components/industry/labels";
import { buildIndex } from "@/components/industry/tree";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/lib/notify";
import { useCanCall } from "@/lib/policy";
import { cn } from "@/lib/utils";

const TABS = ["rules", "documents", "try"] as const;

export const Route = createFileRoute("/business-rules")({
  validateSearch: z.object({
    node: z.string().optional(),
    tab: z.enum(TABS).optional().catch(undefined),
  }),
  head: () => ({
    meta: [
      { title: "Business rules — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "The business rules every agent and workflow plan fetches for its use case.",
      },
    ],
  }),
  component: BusinessRulesPage,
});

const STATUS_FILTERS = [
  { value: "all", label: "In use or in review" },
  { value: "active", label: "Approved" },
  { value: "review", label: "Waiting for review" },
  { value: "retired", label: "Retired" },
] as const;
type StatusFilter = (typeof STATUS_FILTERS)[number]["value"];

const RELATION_ORDER = { exact: 0, narrower: 1, inherited: 2, matched: 3 } as const;

const matchesStatus = (item: IndustryItem, filter: StatusFilter) =>
  filter === "review"
    ? item.status === "proposed" || item.status === "conflicting"
    : filter === "all"
      ? item.status !== "retired"
      : item.status === filter;

function BusinessRulesPage() {
  const search = Route.useSearch();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const canManage = useCanCall("POST", "/api/business-rules/items");
  const node = search.node ?? null;
  const tab = search.tab ?? "rules";
  const go = (next: { node?: string | null; tab?: (typeof TABS)[number] }) =>
    void navigate({
      to: "/business-rules",
      search: {
        node: "node" in next ? (next.node ?? undefined) : search.node,
        tab: next.tab ?? search.tab,
      },
      replace: true,
    });

  const [status, setStatus] = useState<StatusFilter>("all");
  const [force, setForce] = useState<IndustryForce | "">("");
  const [query, setQuery] = useState("");
  const [inherit, setInherit] = useState(true);
  const [below, setBelow] = useState(true);
  const [sourceId, setSourceId] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [editing, setEditing] = useState<IndustryItem | null>(null);
  const [creating, setCreating] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [usageOf, setUsageOf] = useState<number | null>(null);

  const config = useQuery({ queryKey: QK.businessRulesConfig(), queryFn: businessRulesApi.config });
  const tree = useQuery({ queryKey: QK.businessRulesTree(), queryFn: businessRulesApi.tree });
  const index = useMemo(() => buildIndex(tree.data?.nodes ?? []), [tree.data]);
  const params = useMemo(
    () => ({
      ...(node ? { concept_id: node, inherit, below } : {}),
      ...(sourceId ? { source_id: sourceId } : {}),
    }),
    [node, inherit, below, sourceId],
  );
  const items = useQuery({
    queryKey: QK.businessRuleItems(params),
    queryFn: () => businessRulesApi.items(params),
  });

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (items.data?.items ?? [])
      .filter(
        (i) =>
          matchesStatus(i, status) &&
          (!force || forceOf(i.strength) === force) &&
          (!q || `${i.title} ${i.body} ${i.tags.join(" ")}`.toLowerCase().includes(q)),
      )
      .sort(
        (a, b) =>
          RELATION_ORDER[a.relation ?? "exact"] - RELATION_ORDER[b.relation ?? "exact"] ||
          (a.path ?? "").localeCompare(b.path ?? "") ||
          FORCE_ORDER.indexOf(forceOf(a.strength)) - FORCE_ORDER.indexOf(forceOf(b.strength)) ||
          a.title.localeCompare(b.title),
      );
  }, [items.data, status, force, query]);
  // Only what is on screen: a filter must not leave a hidden rule selected.
  const chosen = visible.filter((i) => selected.has(i.id)).map((i) => i.id);

  const bulk = useMutation({
    mutationFn: (next: "active" | "retired") => businessRulesApi.setStatus(chosen, next),
    onSuccess: () => {
      setSelected(new Set());
      void qc.invalidateQueries({ queryKey: QK.industry() });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const fromProcesses = useMutation({
    mutationFn: () => businessRulesApi.fromProcesses(),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: QK.industry() });
      go({ tab: "documents" });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const showRulesOf = (id: number) => {
    setSourceId(id);
    setStatus("all");
    go({ node: null, tab: "rules" });
  };
  const cfg = config.data;
  const totals = tree.data?.totals;
  const unread = tree.data?.unread_process_documents ?? 0;

  return (
    <div className="px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
            <FeatureTitle route="/business-rules">
              Business <span className="text-gradient-brand">Rules</span>
            </FeatureTitle>
          </h1>
          <p className="mt-1.5 max-w-2xl text-sm text-muted-foreground">
            <FeatureDescription route="/business-rules">
              The rules your business holds its work to, taken from your process and policy
              documents and filed by industry, domain, process and subprocess. Every agent and
              workflow plan fetches the ones its use case needs.
            </FeatureDescription>
          </p>
        </div>
        {canManage ? (
          <div className="flex shrink-0 items-center gap-2">
            <Button
              variant="outline"
              onClick={() => setCreating(true)}
              disabled={!index.roots.length}
            >
              <Plus className="size-4" /> New rule
            </Button>
            <button
              type="button"
              onClick={() => setUploading(true)}
              disabled={!index.roots.length}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-gradient-brand px-4 py-2.5 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-50"
            >
              <Upload className="size-4" /> Upload document
            </button>
          </div>
        ) : null}
      </div>

      <div className="mt-5 flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl border border-border/40 bg-surface/20 px-4 py-2.5 text-[11px] text-muted-foreground">
        {cfg ? (
          <span
            className={cn(
              "rounded-md border px-1.5 py-0.5 font-medium",
              cfg.mode === "auto"
                ? "border-emerald/25 bg-emerald/10 text-emerald"
                : "border-amber/25 bg-amber/10 text-amber",
            )}
          >
            Used in planning: {cfg.mode === "auto" ? "on" : "off"}
          </span>
        ) : null}
        {totals ? (
          <span className="tabular-nums">
            {totals.active} approved · {totals.proposed + totals.conflicting} waiting for review ·{" "}
            {tree.data?.sources ?? 0} document{tree.data?.sources === 1 ? "" : "s"}
          </span>
        ) : null}
        <Link
          to="/settings"
          search={{ category: "industry" }}
          className="ml-auto inline-flex items-center gap-1 text-primary hover:underline"
        >
          <Settings2 className="size-3" /> Change in Settings
        </Link>
      </div>

      {canManage && unread ? (
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-xl border border-cyan/25 bg-cyan/5 px-4 py-2.5 text-xs">
          <Workflow className="size-4 text-cyan" />
          <span className="text-foreground">
            {unread} process document{unread === 1 ? " has" : "s have"} not been read for business
            rules yet.
          </span>
          <Button
            size="sm"
            variant="outline"
            className="ml-auto h-7 text-[11px]"
            onClick={() => fromProcesses.mutate()}
            disabled={fromProcesses.isPending}
          >
            {fromProcesses.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Extract their rules
          </Button>
        </div>
      ) : null}

      {tree.isError ? (
        <div className="mt-6">
          <ErrorState error={tree.error} onRetry={() => tree.refetch()} />
        </div>
      ) : (
        <div className="mt-6 grid gap-5 lg:grid-cols-[320px_minmax(0,1fr)]">
          <GlassPanel className="flex max-h-[70vh] min-w-0 flex-col self-start overflow-hidden p-3 lg:sticky lg:top-0 lg:max-h-[calc(100dvh-12rem)]">
            {tree.isLoading ? (
              <TableSkeleton rows={8} />
            ) : index.roots.length ? (
              <IndustryTree
                index={index}
                selected={node}
                placeholder="Find an industry, domain or process…"
                note="Green: approved rules on the level (+ below it). Amber: waiting for review."
                onSelect={(id) => {
                  setSelected(new Set());
                  setSourceId(null);
                  go({ node: id, tab: "rules" });
                }}
              />
            ) : (
              <EmptyState
                icon={<Building2 className="size-5" />}
                title="No industries yet."
                description="Industries, domains and processes are created on the Processes page."
              />
            )}
          </GlassPanel>

          <Tabs
            value={tab}
            onValueChange={(v) => go({ tab: v as (typeof TABS)[number] })}
            className="min-w-0"
          >
            <TabsList>
              <TabsTrigger value="rules">
                <Scale className="mr-1 size-3.5" /> Rules
              </TabsTrigger>
              <TabsTrigger value="documents">
                <FileStack className="mr-1 size-3.5" /> Documents
              </TabsTrigger>
              <TabsTrigger value="try">
                <Lightbulb className="mr-1 size-3.5" /> Try a use case
              </TabsTrigger>
            </TabsList>

            <TabsContent value="rules" className="space-y-3 pt-4">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex rounded-lg border border-border/60 p-0.5">
                  {STATUS_FILTERS.map((f) => (
                    <button
                      key={f.value}
                      type="button"
                      aria-pressed={status === f.value}
                      onClick={() => setStatus(f.value)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-[11px] transition",
                        status === f.value
                          ? "bg-primary/15 font-medium text-foreground"
                          : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {f.label}
                    </button>
                  ))}
                </div>
                <select
                  className={SELECT_CLASS}
                  value={force}
                  onChange={(e) => setForce(e.target.value as IndustryForce | "")}
                  aria-label="Force"
                >
                  <option value="">Every force</option>
                  {FORCE_ORDER.map((f) => (
                    <option key={f} value={f}>
                      {FORCE[f].label}
                    </option>
                  ))}
                </select>
                <div className="relative min-w-[180px] flex-1">
                  <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
                  <input
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="Search rules…"
                    className="h-9 w-full rounded-md border border-input bg-background-elevated/70 pr-2 pl-8 text-xs text-foreground focus:ring-1 focus:ring-primary focus:outline-none"
                  />
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                {node ? (
                  <>
                    <span className="font-medium text-foreground">
                      {nodePath(index.byId, node)}
                    </span>
                    {(
                      [
                        ["with rules from above", inherit, setInherit],
                        ["with rules below", below, setBelow],
                      ] as const
                    ).map(([label, value, set]) => (
                      <label key={label} className="flex cursor-pointer items-center gap-1.5">
                        <input
                          type="checkbox"
                          checked={value}
                          onChange={(e) => set(e.target.checked)}
                          className="accent-[var(--primary)]"
                        />
                        {label}
                      </label>
                    ))}
                  </>
                ) : null}
                {sourceId ? (
                  <button
                    type="button"
                    onClick={() => setSourceId(null)}
                    className="inline-flex items-center gap-1 rounded-md border border-primary/30 bg-primary/10 px-1.5 py-0.5 text-primary"
                  >
                    From one document <X className="size-3" />
                  </button>
                ) : null}
                {canManage && visible.length ? (
                  <span className="ml-auto flex items-center gap-1.5">
                    <button
                      type="button"
                      className="hover:text-foreground"
                      onClick={() =>
                        setSelected(
                          chosen.length === visible.length
                            ? new Set()
                            : new Set(visible.map((i) => i.id)),
                        )
                      }
                    >
                      {chosen.length === visible.length ? "Clear selection" : "Select all"}
                    </button>
                    {chosen.length ? (
                      <>
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-[11px]"
                          onClick={() => bulk.mutate("active")}
                          disabled={bulk.isPending}
                        >
                          <Check className="size-3.5" /> Approve {chosen.length}
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          className="h-7 px-2 text-[11px]"
                          onClick={() => bulk.mutate("retired")}
                          disabled={bulk.isPending}
                        >
                          <Ban className="size-3.5" /> Retire {chosen.length}
                        </Button>
                      </>
                    ) : null}
                  </span>
                ) : null}
              </div>

              {items.isLoading ? (
                <TableSkeleton rows={6} />
              ) : items.isError ? (
                <ErrorState error={items.error} onRetry={() => items.refetch()} />
              ) : visible.length === 0 ? (
                <EmptyState
                  icon={<Scale className="size-6" />}
                  title={
                    items.data?.count ? "No rule matches these filters." : "No business rules yet."
                  }
                  description={
                    items.data?.count
                      ? "Change the filters above."
                      : "Upload a document here, or a process document on the Processes page, and its rules appear here."
                  }
                />
              ) : (
                <ul className="space-y-2">
                  {visible.map((item) => (
                    <IndustryItemCard
                      key={item.id}
                      rules
                      item={item}
                      selected={selected.has(item.id)}
                      onToggle={() =>
                        setSelected((prev) => {
                          const next = new Set(prev);
                          if (!next.delete(item.id)) next.add(item.id);
                          return next;
                        })
                      }
                      canManage={canManage}
                      onEdit={() => setEditing(item)}
                      onUsage={() => setUsageOf(item.id)}
                    />
                  ))}
                </ul>
              )}
            </TabsContent>

            <TabsContent value="documents" className="pt-4">
              <RulesSources canManage={canManage} onShowRules={showRulesOf} />
            </TabsContent>
            <TabsContent value="try" className="pt-4">
              <RulesPreview />
            </TabsContent>
          </Tabs>
        </div>
      )}

      <RulesUploadDialog
        open={uploading}
        onOpenChange={setUploading}
        index={index}
        config={cfg}
        defaultNode={node}
        onShowRules={showRulesOf}
      />
      <IndustryItemDialog
        rules
        open={creating || Boolean(editing)}
        onOpenChange={(o) => {
          if (o) return;
          setCreating(false);
          setEditing(null);
        }}
        index={index}
        item={editing}
        defaultNode={node}
      />
      <IndustryUsageDialog rules itemId={usageOf} onClose={() => setUsageOf(null)} />
    </div>
  );
}
