import { createFileRoute } from "@tanstack/react-router";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { Zap, Inbox, Search, Sparkles, Loader2 } from "lucide-react";
import { toolsApi, QK } from "@/api";
import { RunProgressCard } from "@/components/runs/RunProgress";
import { stopRun } from "@/lib/runs/connections";
import { runOutputName } from "@/components/runs/runMeta";
import { useSynthesisRun } from "@/lib/runs/useSynthesisRun";
import { isRebuildRun, synthesisTask, useRunOpenRequest } from "@/lib/runs/synthesis";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { ToolCard } from "@/components/tools/ToolCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { SortSelect } from "@/components/shared/SortSelect";
import { applySort, standardSorts, useSortKey } from "@/lib/sorting";
import { isDeletableTool } from "@/lib/status";
import { BulkActionBar, SelectableItem } from "@/components/shared/BulkSelection";
import { useBulkDelete, useBulkSelection } from "@/lib/bulkSelection";
import { LivePercent } from "@/components/activity/LiveProgress";
import { useAllowed } from "@/lib/policy";

export const Route = createFileRoute("/workflows/activities/")({
  head: () => ({
    meta: [
      { title: "Activity Gallery — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "Isolated, retryable units of work a workflow can run directly.",
      },
      { property: "og:title", content: "Activity Gallery — Agentic AI Design Patterns" },
      {
        property: "og:description",
        content: "Isolated, retryable units of work a workflow can run directly.",
      },
    ],
  }),
  component: ActivityGalleryPage,
});

export function toolPurpose(tool: Record<string, unknown>): "activity" | "tool" {
  const explicit = tool["purpose"];
  if (explicit === "activity" || explicit === "tool") return explicit;
  const kind = tool["kind"];
  if (kind === "activity") return "activity";
  return "tool";
}

const ACTIVITY_SORTS = standardSorts<{ name: string; created_at?: string | undefined }>(
  (t) => t.name,
  (t) => t.created_at,
);

function ActivityGalleryPage() {
  const [tab, setTab] = useState<"active" | "pending">("active");
  const [search, setSearch] = useState("");
  const [synthesizeOpen, setSynthesizeOpen] = useState(false);
  const [task, setTask] = useState("");

  const toolsQuery = useQuery({ queryKey: QK.tools(), queryFn: toolsApi.list });
  const pendingQuery = useQuery({ queryKey: QK.pendingTools(), queryFn: toolsApi.pending });

  const activeActivities = useMemo(() => {
    const list = toolsQuery.data ?? [];
    return list.filter((t) => toolPurpose(t as unknown as Record<string, unknown>) === "activity");
  }, [toolsQuery.data]);

  const pendingActivities = useMemo(() => {
    const list = pendingQuery.data?.tools ?? [];
    return list.filter((t) => toolPurpose(t as unknown as Record<string, unknown>) === "activity");
  }, [pendingQuery.data?.tools]);

  const [sort, setSort] = useSortKey("activities");
  const filteredActive = useMemo(() => {
    const q = search.trim().toLowerCase();
    const rows = !q
      ? activeActivities
      : activeActivities.filter(
          (t) =>
            t.name.toLowerCase().includes(q) || (t.description ?? "").toLowerCase().includes(q),
        );
    return applySort(rows, ACTIVITY_SORTS, sort);
  }, [activeActivities, search, sort]);

  const filteredPending = useMemo(() => {
    const q = search.trim().toLowerCase();
    const rows = !q
      ? pendingActivities
      : pendingActivities.filter(
          (t) =>
            t.name.toLowerCase().includes(q) || (t.description ?? "").toLowerCase().includes(q),
        );
    return applySort(rows, ACTIVITY_SORTS, sort);
  }, [pendingActivities, search, sort]);

  // The visible tab's list is what can be selected and deleted.
  const visible = tab === "active" ? filteredActive : filteredPending;
  const allowed = useAllowed();
  const selection = useBulkSelection(
    visible,
    (t) => t.id,
    isDeletableTool,
    (t) => t.name,
    allowed("DELETE", "/api/tools/x"),
  );
  const bulkDelete = useBulkDelete({
    noun: "activity",
    deleteOne: (id) => toolsApi.remove(id),
    invalidate: [QK.tools(), QK.pendingTools()],
    selection,
  });

  const [synthError, setSynthError] = useState<string | null>(null);
  // A background run: closing the dialog does not stop it, and the global
  // notification reports the outcome if the dialog is no longer open.
  // It is also picked back up after leaving the page, so the dialog can be
  // reopened on it from the header button, its progress notice, or a toast.
  const synthesizeMut = useSynthesisRun("activity", {
    watching: synthesizeOpen,
    adopt: true,
    onFinished: (run, watching) => {
      synthesizeMut.clear();
      if (run.status === "completed") {
        setTask("");
        setTab("pending");
        if (watching) {
          toast.success(
            `Activity “${runOutputName(run) ?? "new"}” synthesised and sent to Pending Review.`,
          );
          setSynthesizeOpen(false);
        }
      } else if (run.status !== "cancelled") {
        // Kept for when the dialog is reopened, with the task, to edit and retry.
        setSynthError(run.error ?? "Synthesis failed.");
        setTask((t) => t || synthesisTask(run));
      }
    },
  });

  // A run picked up from elsewhere brings its task into the (disabled) box.
  const adoptedTask =
    synthesizeMut.run?.status === "running" ? synthesisTask(synthesizeMut.run) : "";
  useEffect(() => {
    if (adoptedTask) setTask((t) => t || adoptedTask);
  }, [adoptedTask]);

  useRunOpenRequest(
    (run) => run.kind === "activity_synthesis" && !isRebuildRun(run),
    (run) => {
      if (run.status === "running") {
        synthesizeMut.attach(run.id);
        setSynthesizeOpen(true);
      } else if (run.status === "completed") {
        setTab("pending");
      } else {
        setTask(synthesisTask(run));
        setSynthError(run.status === "cancelled" ? null : (run.error ?? "Synthesis failed."));
        setSynthesizeOpen(true);
      }
    },
  );

  return (
    <div className="px-6 py-8">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground flex items-center gap-2">
            <Zap className="size-6 text-pink-400" />{" "}
            <FeatureTitle route="/workflows/activities" gradient={false}>
              Activity Gallery
            </FeatureTitle>
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            <FeatureDescription route="/workflows/activities">
              Isolated, retryable units of work a workflow can run directly — no LLM in the loop.
            </FeatureDescription>
          </p>
        </div>
        {allowed("POST", "/api/tools/synthesize") ? (
          <Button
            onClick={() => setSynthesizeOpen(true)}
            title={synthesizeMut.busy ? "Show the synthesis progress" : undefined}
            className="bg-primary hover:bg-primary/90 self-start sm:self-auto gap-1.5"
          >
            {synthesizeMut.busy ? (
              <>
                <Loader2 className="size-4 animate-spin" /> Synthesizing… <LivePercent /> · View
              </>
            ) : (
              <>
                <Sparkles className="size-4" /> Synthesize Activity
              </>
            )}
          </Button>
        ) : null}
      </div>

      <div className="mt-6 flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-4">
        <Tabs
          value={tab}
          onValueChange={(v) => setTab(v as "active" | "pending")}
          className="w-fit"
        >
          <TabsList>
            <TabsTrigger value="active">Active Activities ({activeActivities.length})</TabsTrigger>
            <TabsTrigger value="pending">Pending Review ({pendingActivities.length})</TabsTrigger>
          </TabsList>
        </Tabs>

        <div className="flex w-full items-center gap-2 sm:w-auto">
          <SortSelect value={sort} onChange={setSort} options={ACTIVITY_SORTS} />
          <div className="relative w-full sm:w-72">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 size-4 text-muted-foreground" />
            <Input
              placeholder="Search activities..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="pl-9"
            />
          </div>
        </div>
      </div>

      <div className="mt-6">
        <BulkActionBar
          className="mb-4"
          selection={selection}
          noun="activity"
          onDelete={bulkDelete.run}
          deleting={bulkDelete.running}
          warning="An activity still used by any workflow (archived ones included) is refused — remove it from those workflows first. The rest are deleted with all their versions and knowledge-graph links."
        />
        {tab === "active" ? (
          toolsQuery.isLoading ? (
            <TableSkeleton rows={4} />
          ) : toolsQuery.isError ? (
            <ErrorState error={toolsQuery.error} onRetry={() => toolsQuery.refetch()} />
          ) : filteredActive.length === 0 ? (
            <EmptyState
              icon={<Zap className="size-6 text-pink-400" />}
              title="No active activities."
              description="Activities are tools tagged for standalone workflow use."
            />
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {filteredActive.map((activity) => (
                <SelectableItem
                  key={activity.id}
                  selection={selection}
                  id={activity.id}
                  label={activity.name}
                >
                  <ToolCard tool={activity} variant="activity" />
                </SelectableItem>
              ))}
            </div>
          )
        ) : pendingQuery.isLoading ? (
          <TableSkeleton rows={3} />
        ) : pendingQuery.isError ? (
          <ErrorState error={pendingQuery.error} onRetry={() => pendingQuery.refetch()} />
        ) : filteredPending.length === 0 ? (
          <EmptyState
            icon={<Inbox className="size-6 text-muted-foreground" />}
            title="No activities awaiting review."
            description="Newly synthesized activities land here for review before activation."
          />
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {filteredPending.map((activity) => (
              <SelectableItem
                key={activity.id}
                selection={selection}
                id={activity.id}
                label={activity.name}
              >
                <ToolCard tool={activity} variant="activity" pending />
              </SelectableItem>
            ))}
          </div>
        )}
      </div>

      {/* Synthesize Activity Dialog */}
      <Dialog open={synthesizeOpen} onOpenChange={setSynthesizeOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Sparkles className="size-4 text-pink-400" /> Synthesize Activity
            </DialogTitle>
            <DialogDescription>
              Describe what the activity should do. The code model chosen in Settings will generate
              Python code and parameters.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <Textarea
              placeholder="e.g. Fetch the latest stock price for a ticker using Yahoo Finance and return the open, high, low, close..."
              rows={4}
              value={task}
              onChange={(e) => setTask(e.target.value)}
              className="resize-none"
              disabled={synthesizeMut.busy}
            />
            {synthError && !synthesizeMut.busy ? (
              <p className="rounded-lg border border-red/30 bg-red/10 p-2.5 text-xs text-red">
                {synthError}
              </p>
            ) : null}
            {synthesizeMut.run?.status === "running" ? (
              <>
                <RunProgressCard
                  run={synthesizeMut.run}
                  onStop={() => synthesizeMut.run && void stopRun(synthesizeMut.run.id)}
                />
                <p className="text-[11px] text-muted-foreground">
                  You can close this dialog — synthesis continues in the background and you will be
                  notified when it is ready.
                </p>
              </>
            ) : null}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setSynthesizeOpen(false)}>
              {synthesizeMut.busy ? "Run in background" : "Cancel"}
            </Button>
            <Button
              disabled={!task.trim() || synthesizeMut.busy}
              onClick={() => {
                setSynthError(null);
                void synthesizeMut.start(task.trim());
              }}
              className="gap-2"
            >
              {synthesizeMut.busy ? (
                <>
                  <Loader2 className="size-4 animate-spin" />
                  <LivePercent />
                </>
              ) : (
                <Sparkles className="size-4" />
              )}
              Synthesize
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
