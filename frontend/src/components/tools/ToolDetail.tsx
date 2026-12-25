import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  ArrowLeft,
  Check,
  Code2,
  FileCode,
  Hammer,
  Hash,
  Loader2,
  Pencil,
  Play,
  Radio,
  Save,
  Send,
  Trash2,
  Wrench,
  X,
  Zap,
} from "lucide-react";
import { toolsApi, mcpApi, remoteServersApi, QK, errorMessage } from "@/api";
import type { Tool } from "@/types";
import { toolSource, TOOL_SOURCE_IDENTITY } from "@/lib/status";
import { StatusPill } from "@/components/ui/StatusPill";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { CodeBlock } from "@/components/shared/CodeBlock";
import { GlassPanel, GlassPanelHeader } from "@/components/glass/GlassPanel";
import { DetailSkeleton } from "@/components/ui/Skeletons";
import { ErrorState } from "@/components/ui/ErrorState";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import {
  OutputContractPanel,
  VerificationReportPanel,
  VersionHistoryPanel,
} from "@/components/tools/VerificationPanels";
import { ToolTestDialog, type RebuildPrefill } from "@/components/tools/ToolTestDialog";
import { RebuildFromErrorDialog } from "@/components/tools/RebuildFromErrorDialog";
import { takeRebuildHandoff } from "@/lib/rebuildHandoff";
import { isRebuildOf, useRunningRebuild, useRunOpenRequest } from "@/lib/runs/synthesis";
import { LivePercent } from "@/components/activity/LiveProgress";
import { useAllowed } from "@/lib/policy";
import { usePageCrumbs } from "@/components/layout/pageCrumbs";

/** Which section the detail page belongs to — drives the back link and wording. */
export type ToolDetailVariant = "tool" | "activity";

function schemaEntries(tool: Tool): Record<string, unknown> | null {
  const schema = tool.schema_json ?? tool.schema;
  if (!schema) return null;
  if (typeof schema === "string") {
    try {
      return JSON.parse(schema) as Record<string, unknown>;
    } catch {
      return null;
    }
  }
  return schema;
}

function toolDescription(tool: Tool): string {
  if (tool.description) return tool.description;
  const fn = schemaEntries(tool)?.["function"] as { description?: string } | undefined;
  return fn?.description ?? "";
}

function paramCount(tool: Tool): number {
  const schema = schemaEntries(tool);
  if (!schema) return 0;
  const fn = schema["function"] as
    { parameters?: { properties?: Record<string, unknown> } } | undefined;
  const props =
    fn?.parameters?.properties ?? (schema as { properties?: Record<string, unknown> })?.properties;
  return props ? Object.keys(props).length : 0;
}

export function ToolDetail({ id, variant }: { id: string; variant: ToolDetailVariant }) {
  const allowed = useAllowed();
  const canManage = allowed("PUT", `/api/tools/${id}`);
  const canSend = allowed("POST", "/api/remote-servers/x/send-tool");
  const qc = useQueryClient();
  const navigate = useNavigate();
  const backTo = variant === "activity" ? "/workflows/activities" : "/tools";
  const detailPath = variant === "activity" ? "/workflows/activities/$id" : "/tools/$id";
  const noun = variant === "activity" ? "Activity" : "Tool";

  const toolQuery = useQuery({
    queryKey: QK.tool(id),
    queryFn: () => toolsApi.get(id),
    retry: 1,
  });

  const tool = toolQuery.data;
  usePageCrumbs([tool?.name]);
  const src = tool ? toolSource(tool.id) : "dynamic";
  const editable = src === "dynamic";
  const isActivity = (tool?.purpose ?? "tool") === "activity";
  const identity = TOOL_SOURCE_IDENTITY[src];
  const schema = tool ? schemaEntries(tool) : null;
  const summary = tool ? toolDescription(tool) : "";
  const params = tool ? paramCount(tool) : 0;

  // Edit state
  const [editing, setEditing] = useState(false);
  const [editSource, setEditSource] = useState("");
  const [editDescription, setEditDescription] = useState("");
  const [editPurpose, setEditPurpose] = useState("tool");

  // Dialogs
  const [publishOpen, setPublishOpen] = useState(false);
  const [sendOpen, setSendOpen] = useState(false);
  const [testOpen, setTestOpen] = useState(false);
  const [serverName, setServerName] = useState("");
  const [remoteServerId, setRemoteServerId] = useState("");
  const [remoteResponse, setRemoteResponse] = useState<unknown>(null);

  // Rebuild from an error: opened from a failed test, the header, or a
  // failed workflow step handed over from a run (see lib/rebuildHandoff).
  const [rebuildOpen, setRebuildOpen] = useState(false);
  const [rebuildPrefill, setRebuildPrefill] = useState<RebuildPrefill | null>(null);
  // A specific rebuild run to open on (from its progress notice or a toast).
  const [rebuildRunId, setRebuildRunId] = useState<string | null>(null);
  const openRebuild = (prefill: RebuildPrefill | null, runId: string | null = null) => {
    setRebuildPrefill(prefill);
    setRebuildRunId(runId);
    setTestOpen(false);
    setRebuildOpen(true);
  };
  const runningRebuild = useRunningRebuild(tool);
  useRunOpenRequest(
    (run) => Boolean(tool) && isRebuildOf(run, tool!),
    (run) => openRebuild(null, run.id),
  );

  const invalidateLists = () => {
    qc.invalidateQueries({ queryKey: QK.tools() });
    qc.invalidateQueries({ queryKey: QK.pendingTools() });
    qc.invalidateQueries({ queryKey: QK.tool(id) });
  };

  const update = useMutation({
    mutationFn: () =>
      toolsApi.update(id, {
        source_code: editSource,
        description: editDescription,
        purpose: editPurpose,
      }),
    onSuccess: (res) => {
      // Shown, unlike routine confirmations: which version runs is not obvious.
      const unchanged = res?.tool_id != null && String(res.tool_id) === String(id);
      toast.success(
        unchanged
          ? "Nothing to save: this is the same code."
          : (res?.message ?? `${noun} updated.`),
        {
          important: true,
          ...(isActivity && !unchanged
            ? { description: "Workflow steps set to an earlier version keep running that version." }
            : {}),
        },
      );
      setEditing(false);
      invalidateLists();
      if (tool) qc.invalidateQueries({ queryKey: QK.toolVersions(tool.name) });
      if (res?.tool_id != null && String(res.tool_id) !== String(id)) {
        navigate({ to: detailPath, params: { id: String(res.tool_id) } });
      }
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const remove = useMutation({
    mutationFn: () => toolsApi.remove(id),
    onSuccess: () => {
      toast.success(`${noun} deleted.`);
      invalidateLists();
      navigate({ to: backTo });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const approve = useMutation({
    mutationFn: () => toolsApi.approve(id),
    onSuccess: () => {
      toast.success(`${noun} approved.`);
      invalidateLists();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const reject = useMutation({
    mutationFn: () => toolsApi.reject(id),
    onSuccess: () => {
      toast.success(`${noun} rejected.`);
      invalidateLists();
      navigate({ to: backTo });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const publish = useMutation({
    mutationFn: () => toolsApi.publishMcp(id, serverName),
    onSuccess: () => {
      toast.success(`Published to MCP server "${serverName}".`);
      setPublishOpen(false);
      invalidateLists();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const sendTool = useMutation({
    mutationFn: () => remoteServersApi.sendTool(remoteServerId, id),
    onSuccess: (res) => {
      setRemoteResponse(res);
      toast.success("Sent to remote server.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const { data: mcpServers } = useQuery({
    queryKey: QK.mcpServers(),
    enabled: publishOpen,
    queryFn: () => mcpApi.servers(),
  });
  const mcpServerNames: string[] = (
    Array.isArray(mcpServers)
      ? mcpServers.map((s: { name?: string }) => s?.name)
      : Array.isArray((mcpServers as { servers?: unknown[] })?.servers)
        ? ((mcpServers as { servers: { name?: string }[] }).servers ?? []).map((s) => s?.name)
        : []
  ).filter((n): n is string => Boolean(n));

  const { data: remoteServers } = useQuery({
    queryKey: [...QK.remoteServers(), "tool"],
    enabled: sendOpen,
    queryFn: () => remoteServersApi.list("tool"),
  });
  const remoteList = remoteServers ?? [];

  const toolName = tool?.name;
  useEffect(() => {
    if (!toolName || !editable) return;
    const handed = takeRebuildHandoff(toolName);
    if (handed) openRebuild(handed);
  }, [toolName, editable]);

  const startEditing = () => {
    if (!tool) return;
    setEditSource(tool.source_code ?? "");
    setEditDescription(toolDescription(tool));
    setEditPurpose(tool.purpose ?? "tool");
    update.reset();
    setEditing(true);
  };

  const isPending = tool?.status === "pending" || tool?.status === "pending_approval";

  if (toolQuery.isLoading) return <DetailSkeleton />;
  if (toolQuery.isError)
    return (
      <div className="px-6 py-8">
        <ErrorState error={toolQuery.error} onRetry={() => toolQuery.refetch()} />
      </div>
    );
  if (!tool)
    return (
      <div className="px-6 py-8">
        <ErrorState error={`${noun} not found`} />
      </div>
    );

  return (
    <div className="px-6 py-8">
      {/* ── Header ── */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-start gap-4">
          <Link
            to={backTo}
            aria-label={`Back to ${variant === "activity" ? "activities" : "tools"}`}
            className="mt-1 grid size-9 place-items-center rounded-xl border border-border/60 bg-surface/30 text-muted-foreground transition hover:border-primary/30 hover:text-foreground"
          >
            <ArrowLeft className="size-4" />
          </Link>
          <div>
            <div className="flex items-center gap-3">
              <div
                className={cn(
                  "grid size-11 shrink-0 place-items-center rounded-xl border transition-all duration-300",
                  "border-border/60 bg-background-elevated text-muted-foreground",
                )}
              >
                {isActivity ? <Zap className="size-5" /> : <Wrench className="size-5" />}
              </div>
              <div>
                <h1 className="text-2xl font-semibold tracking-tight text-foreground">
                  {tool.name}
                </h1>
                <p className="mt-0.5 text-sm text-muted-foreground">
                  {summary || "No description provided"}
                </p>
              </div>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {isPending && canManage && (
            <>
              <Button size="sm" onClick={() => approve.mutate()} disabled={approve.isPending}>
                <Check className="size-3.5" /> Approve
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="text-red hover:text-red"
                onClick={() => reject.mutate()}
                disabled={reject.isPending}
              >
                <X className="size-3.5" /> Reject
              </Button>
            </>
          )}
          {!isPending && canManage && (
            <>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setTestOpen(true)}
                disabled={!editable}
                title={
                  editable ? undefined : "Only synthesized tools and activities can be tested here"
                }
              >
                <Play className="size-3.5 text-primary" /> Test
              </Button>
              {editable && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => openRebuild(null)}
                  title={runningRebuild ? "Show the rebuild progress" : undefined}
                >
                  {runningRebuild ? (
                    <>
                      <Loader2 className="size-3.5 animate-spin text-primary" /> Rebuilding…{" "}
                      <LivePercent /> · View
                    </>
                  ) : (
                    <>
                      <Hammer className="size-3.5" /> Rebuild from error
                    </>
                  )}
                </Button>
              )}
              {editable && !editing && (
                <Button size="sm" variant="outline" onClick={startEditing}>
                  <Pencil className="size-3.5" /> Edit
                </Button>
              )}
              <Button size="sm" variant="outline" onClick={() => setPublishOpen(true)}>
                <Radio className="size-3.5" /> Publish to MCP
              </Button>
              {canSend ? (
                <Button size="sm" variant="outline" onClick={() => setSendOpen(true)}>
                  <Send className="size-3.5" /> Send to Remote
                </Button>
              ) : null}
              {editable && (
                <Button
                  size="sm"
                  variant="outline"
                  className="text-red hover:text-red"
                  onClick={() =>
                    window.confirm(`Delete ${noun.toLowerCase()} "${tool.name}"?`) &&
                    remove.mutate()
                  }
                  disabled={remove.isPending}
                >
                  <Trash2 className="size-3.5" />
                </Button>
              )}
            </>
          )}
        </div>
      </div>

      {/* ── Badges ── */}
      <div className="mt-5 flex flex-wrap items-center gap-2">
        <StatusPill identity={identity} />
        <span
          className={cn(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium",
            isActivity
              ? "border-violet-500/25 bg-violet-500/10 text-violet-400"
              : "border-emerald-500/25 bg-emerald-500/10 text-emerald-400",
          )}
        >
          {isActivity ? <Zap className="size-3" /> : <Wrench className="size-3" />}
          {isActivity ? "Activity" : "Agent Tool"}
        </span>
        <span className="inline-flex items-center gap-1 rounded-md border border-blue/20 bg-blue/8 px-2 py-0.5 font-mono text-xs text-blue">
          <Hash className="size-3" />v{tool.version_no ?? tool.version ?? 1}
        </span>
        {editable && tool.version_no != null && (
          <span
            className={cn(
              "rounded-md border px-2 py-0.5 text-xs",
              tool.is_active
                ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-400"
                : "border-border/60 bg-muted/30 text-muted-foreground",
            )}
          >
            {tool.is_active ? "active version" : "not the active version"}
          </span>
        )}
        {tool.kind === "http" && (
          <span className="rounded-md border border-border/60 bg-muted/30 px-2 py-0.5 text-xs text-muted-foreground">
            calls an external API
          </span>
        )}
        {tool.review_required && (
          <span className="rounded-md border border-amber/20 bg-amber/8 px-2 py-0.5 text-xs font-medium text-amber">
            needs human review
          </span>
        )}
        {params > 0 && (
          <span className="inline-flex items-center gap-1 rounded-md border border-cyan/20 bg-cyan/8 px-2 py-0.5 text-xs font-medium text-cyan">
            <Code2 className="size-3" />
            {params} param{params !== 1 ? "s" : ""}
          </span>
        )}
        {tool.source_code && (
          <span className="inline-flex items-center gap-1 rounded-md border border-amber/20 bg-amber/8 px-2 py-0.5 text-xs font-medium text-amber">
            <FileCode className="size-3" />
            Has Source
          </span>
        )}
        {tool.mcp_published && (
          <span className="inline-flex items-center gap-1 rounded-md border border-emerald/20 bg-emerald/8 px-2 py-0.5 text-xs font-medium text-emerald">
            <Radio className="size-3" />
            MCP Published
          </span>
        )}
        {tool.status && (
          <span className="rounded-md border border-border/60 bg-muted/30 px-2 py-0.5 text-xs text-muted-foreground">
            {tool.status}
          </span>
        )}
      </div>

      {/* ── Content ── */}
      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        {/* Left: Source Code */}
        <GlassPanel>
          <GlassPanelHeader
            title="Source Code"
            description={
              editable ? `Editable dynamic ${noun.toLowerCase()} source.` : "Read-only source."
            }
          />
          <div className="p-4">
            {editing ? (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="text-xs font-medium text-muted-foreground">Description</label>
                    <Textarea
                      value={editDescription}
                      onChange={(e) => setEditDescription(e.target.value)}
                      rows={2}
                      placeholder="Description"
                      className="mt-1"
                    />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-muted-foreground">Purpose</label>
                    <Select value={editPurpose} onValueChange={setEditPurpose}>
                      <SelectTrigger className="mt-1 bg-background text-foreground">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="tool">Agent Tool</SelectItem>
                        <SelectItem value="activity">Workflow Activity</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
                <div>
                  <label className="text-xs font-medium text-muted-foreground">Source Code</label>
                  <Textarea
                    value={editSource}
                    onChange={(e) => setEditSource(e.target.value)}
                    rows={18}
                    className="mt-1 font-mono text-xs"
                  />
                </div>
                {update.isError ? (
                  <div
                    role="alert"
                    className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs"
                  >
                    <p className="font-medium text-destructive">
                      Not saved. Your edit is still in the editor above.
                    </p>
                    <pre className="custom-scrollbar mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] text-foreground">
                      {errorMessage(update.error)}
                    </pre>
                  </div>
                ) : null}
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                    Cancel
                  </Button>
                  <Button size="sm" onClick={() => update.mutate()} disabled={update.isPending}>
                    <Save className="size-3.5" />
                    {update.isPending ? "Saving…" : "Save"}
                  </Button>
                </div>
              </div>
            ) : (
              <CodeBlock code={tool.source_code ?? "// no source available"} />
            )}
          </div>
        </GlassPanel>

        {/* Right: Schema + Sandbox */}
        <div className="space-y-6">
          {schema && (
            <GlassPanel>
              <GlassPanelHeader
                title="Parameters Schema"
                description={`JSON schema for the ${noun.toLowerCase()} parameters.`}
              />
              <div className="p-4">
                <CodeBlock code={JSON.stringify(schema, null, 2)} language="json" />
              </div>
            </GlassPanel>
          )}

          {tool.output_schema && <OutputContractPanel schema={tool.output_schema} />}

          {tool.report ? (
            <VerificationReportPanel report={tool.report} />
          ) : (
            tool.sandbox_output && (
              <GlassPanel>
                <GlassPanelHeader
                  title="Sandbox Output"
                  description="Output from sandbox execution."
                />
                <div className="p-4">
                  <CodeBlock code={tool.sandbox_output} language="text" />
                </div>
              </GlassPanel>
            )
          )}

          {editable && tool.version_no != null && (
            <VersionHistoryPanel tool={tool} detailPath={detailPath} />
          )}

          {remoteResponse != null && (
            <GlassPanel>
              <GlassPanelHeader title="Remote Server Response" />
              <div className="p-4">
                <CodeBlock code={JSON.stringify(remoteResponse, null, 2)} language="json" />
              </div>
            </GlassPanel>
          )}
        </div>
      </div>

      {/* ── Dialogs ── */}
      <Dialog open={publishOpen} onOpenChange={setPublishOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Publish "{tool.name}" to MCP</DialogTitle>
          </DialogHeader>
          <Select value={serverName} onValueChange={setServerName}>
            <SelectTrigger>
              <SelectValue placeholder="Choose an MCP server…" />
            </SelectTrigger>
            <SelectContent>
              {mcpServerNames.map((n) => (
                <SelectItem key={n} value={n}>
                  {n}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <DialogFooter>
            <Button onClick={() => publish.mutate()} disabled={!serverName || publish.isPending}>
              {publish.isPending ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <LivePercent />
                </>
              ) : null}
              Publish
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={sendOpen} onOpenChange={setSendOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Send "{tool.name}" to Remote Server</DialogTitle>
          </DialogHeader>
          <Select value={remoteServerId} onValueChange={setRemoteServerId}>
            <SelectTrigger>
              <SelectValue placeholder="Choose a remote server…" />
            </SelectTrigger>
            <SelectContent>
              {remoteList.map((s) => (
                <SelectItem key={s.id} value={String(s.id)}>
                  {s.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <p className="text-xs text-muted-foreground">
            {remoteList.length === 0 ? "No tool deployment servers yet. " : null}
            <Link
              to="/remote-servers"
              search={{ purpose: "tool" }}
              className="text-primary hover:underline"
            >
              Manage remote servers
            </Link>
          </p>
          <DialogFooter>
            <Button
              onClick={() => sendTool.mutate()}
              disabled={!remoteServerId || sendTool.isPending}
            >
              {sendTool.isPending ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <LivePercent />
                </>
              ) : null}
              Send
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {editable ? (
        <>
          <ToolTestDialog
            key={`test-${tool.id}`}
            tool={tool}
            open={testOpen}
            onOpenChange={setTestOpen}
            onRebuild={openRebuild}
          />
          <RebuildFromErrorDialog
            tool={tool}
            open={rebuildOpen}
            onOpenChange={setRebuildOpen}
            prefill={rebuildPrefill}
            detailPath={detailPath}
            resumeRunId={rebuildRunId}
          />
        </>
      ) : null}
    </div>
  );
}
