/** Documents read for business rules: the upload dialog, and the list with how each one went. */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  FileUp,
  Globe,
  Loader2,
  RefreshCw,
  ScrollText,
  Trash2,
  Workflow,
} from "lucide-react";
import { businessRulesApi, errorMessage, QK } from "@/api";
import type { BusinessRulesConfig, BusinessRuleSource } from "@/api/businessRules";
import type { IndustryLevel } from "@/api/industry";
import { NodeSelect } from "@/components/industry/IndustryTree";
import { LEVEL, nodePath } from "@/components/industry/labels";
import type { TreeIndex } from "@/components/industry/tree";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { Input } from "@/components/ui/input";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "@/lib/notify";
import { formatRelative } from "@/lib/status";
import { cn } from "@/lib/utils";

const levelName = (level: string) => (LEVEL[level as IndustryLevel] ?? level).toLowerCase();

export function RulesUploadDialog({
  open,
  onOpenChange,
  index,
  config,
  defaultNode,
  onShowRules,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  index: TreeIndex;
  config: BusinessRulesConfig | undefined;
  defaultNode: string | null;
  onShowRules: (sourceId: number) => void;
}) {
  const qc = useQueryClient();
  const fileInput = useRef<HTMLInputElement>(null);
  const [node, setNode] = useState("");
  const [title, setTitle] = useState("");
  const [jurisdiction, setJurisdiction] = useState("global");
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [tab, setTab] = useState("file");

  const add = useMutation({
    mutationFn: () =>
      businessRulesApi.addSource({
        concept_id: node,
        title: title.trim(),
        jurisdiction: jurisdiction.trim() || "global",
        ...(tab === "file" && file ? { file } : {}),
        ...(tab === "url" ? { url: url.trim() } : {}),
        ...(tab === "text" ? { text } : {}),
      }),
    onSettled: () => void qc.invalidateQueries({ queryKey: QK.industry() }),
  });
  const { reset } = add;

  useEffect(() => {
    if (!open) return;
    setNode(defaultNode ?? "");
    setFile(null);
    setUrl("");
    setText("");
    setTitle("");
    reset();
  }, [open, defaultNode, reset]);

  const ready =
    tab === "file" ? Boolean(file) : tab === "url" ? Boolean(url.trim()) : Boolean(text.trim());
  const done = add.data;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{done ? "Document read" : "Extract rules from a document"}</DialogTitle>
          <DialogDescription>
            {done
              ? done.source.title
              : "A process description, policy, manual or regulation. Each rule found is filed on the level it belongs to."}
          </DialogDescription>
        </DialogHeader>

        {done ? (
          <div className="space-y-2 text-xs" role="status">
            <p className="text-sm font-medium text-foreground">
              {done.result.created} rule{done.result.created === 1 ? "" : "s"} added
              {done.result.created
                ? ` — ${done.result.approved} approved, ${done.result.waiting} waiting for review`
                : ""}
            </p>
            <p className="text-muted-foreground">
              Document filed on <span className="text-cyan">{done.source.path}</span>
              {node ? "" : " (predicted from its text)"}
            </p>
            {done.result.created ? (
              <p className="text-muted-foreground">
                Rules by level:{" "}
                {Object.entries(done.result.by_level)
                  .map(([level, n]) => `${n} on ${levelName(level)}`)
                  .join(", ")}
              </p>
            ) : null}
            {done.result.skipped_duplicates + done.result.duplicates ? (
              <p className="text-muted-foreground">
                {done.result.skipped_duplicates + done.result.duplicates} already there, not added
                again.
              </p>
            ) : null}
            {done.result.notes.map((n) => (
              <p key={n} className="text-amber">
                {n}
              </p>
            ))}
          </div>
        ) : (
          <div className="space-y-3">
            <div>
              <label className="eyebrow mb-1.5 block">What it is about</label>
              <NodeSelect
                index={index}
                value={node}
                onChange={setNode}
                disabled={add.isPending}
                emptyLabel="Decide from the document"
              />
              <p className="mt-1 text-[10px] text-muted-foreground">
                {node
                  ? `${nodePath(index.byId, node)}. A rule that belongs to a level above or below it is filed there.`
                  : "The industry, domain, process or subprocess is predicted from the text. Choose it here if you know it."}
              </p>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label className="eyebrow mb-1.5 block">Title (optional)</label>
                <Input
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Underwriting manual"
                />
              </div>
              <div>
                <label className="eyebrow mb-1.5 block">Jurisdiction</label>
                <Input
                  value={jurisdiction}
                  onChange={(e) => setJurisdiction(e.target.value)}
                  placeholder="global, EU, UK, US…"
                />
              </div>
            </div>
            <Tabs value={tab} onValueChange={setTab}>
              <TabsList>
                <TabsTrigger value="file">
                  <FileUp className="mr-1 size-3.5" /> File
                </TabsTrigger>
                <TabsTrigger value="url">
                  <Globe className="mr-1 size-3.5" /> URL
                </TabsTrigger>
                <TabsTrigger value="text">
                  <ScrollText className="mr-1 size-3.5" /> Text
                </TabsTrigger>
              </TabsList>
              <TabsContent value="file" className="pt-3">
                <input
                  ref={fileInput}
                  type="file"
                  className="hidden"
                  aria-label="Document"
                  accept=".pdf,.docx,.pptx,.doc,.ppt,.png,.jpg,.jpeg,.webp,.tif,.tiff,.txt,.md,.html,.htm,.json,.yaml,.yml,.csv"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                />
                <button
                  type="button"
                  onClick={() => fileInput.current?.click()}
                  className="flex w-full flex-col items-center justify-center gap-1.5 rounded-xl border border-dashed border-border/70 bg-surface/30 px-4 py-6 text-center transition hover:border-primary/40"
                >
                  <FileUp className="size-5 text-primary" />
                  <span className="text-xs font-medium text-foreground">
                    {file ? file.name : "Choose a document"}
                  </span>
                  <span className="text-[10px] text-muted-foreground">
                    PDF, Word, PowerPoint, image, text, HTML or JSON, up to{" "}
                    {config?.source_max_mb ?? 25} MB
                  </span>
                </button>
              </TabsContent>
              <TabsContent value="url" className="pt-3">
                <Input
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://… (a page or a PDF)"
                />
              </TabsContent>
              <TabsContent value="text" className="pt-3">
                <Textarea
                  rows={7}
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  placeholder="Paste the text…"
                />
              </TabsContent>
            </Tabs>
            <p className="text-[11px] text-muted-foreground">
              {config?.auto_approve
                ? "Rules stated clearly, whose quote and numbers are found in the document, are approved at once. The others wait for your review."
                : "Every extracted rule waits for your review before plans use it."}
            </p>
            {add.isError ? <p className="text-xs text-red">{errorMessage(add.error)}</p> : null}
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {done ? "Close" : "Cancel"}
          </Button>
          {done ? (
            done.result.created ? (
              <Button
                onClick={() => {
                  onShowRules(done.source.id);
                  onOpenChange(false);
                }}
              >
                Show these rules
              </Button>
            ) : null
          ) : (
            <Button onClick={() => add.mutate()} disabled={!ready || add.isPending}>
              {add.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" /> Reading…
                </>
              ) : (
                "Extract rules"
              )}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

const SOURCE_STATE: Record<BusinessRuleSource["status"], { label: string; tone: string }> = {
  pending: { label: "Reading…", tone: "text-cyan" },
  extracted: { label: "Reading…", tone: "text-cyan" },
  distilled: { label: "Read", tone: "text-emerald" },
  failed: { label: "Failed", tone: "text-red" },
};

/** Reading in the background: worth asking again soon. */
const isReading = (s: BusinessRuleSource) => s.status === "pending";

export function RulesSources({
  canManage,
  onShowRules,
}: {
  canManage: boolean;
  onShowRules: (sourceId: number) => void;
}) {
  const qc = useQueryClient();
  const sources = useQuery({
    queryKey: QK.businessRuleSources(),
    queryFn: businessRulesApi.sources,
    refetchInterval: (q) => (q.state.data?.sources.some(isReading) ? 4000 : false),
  });
  const refresh = () => void qc.invalidateQueries({ queryKey: QK.industry() });
  const again = useMutation({
    mutationFn: (id: number) => businessRulesApi.readAgain(id),
    onSettled: refresh,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: number) => businessRulesApi.removeSource(id),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e)),
  });

  if (sources.isLoading) return <TableSkeleton rows={4} />;
  if (sources.isError)
    return <ErrorState error={sources.error} onRetry={() => sources.refetch()} />;
  const rows = sources.data?.sources ?? [];
  if (!rows.length)
    return (
      <EmptyState
        icon={<ScrollText className="size-6" />}
        title="No documents read yet."
        description="Upload a policy, a manual or a process description here. Process documents uploaded on the Processes page are read by themselves."
      />
    );
  return (
    <ul className="space-y-2">
      {rows.map((s) => (
        <li key={s.id} className="rounded-xl border border-border/60 bg-background-elevated/60 p-3">
          <div className="flex flex-wrap items-start gap-2">
            <div className="min-w-0 flex-1">
              <p className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
                {s.source_type === "process_document" ? (
                  <Workflow className="size-3.5 shrink-0 text-cyan" />
                ) : null}
                <span className="truncate">{s.title}</span>
              </p>
              {s.path ? <p className="mt-0.5 text-[10px] text-cyan">{s.path}</p> : null}
              <p className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
                <span className={cn("font-medium", SOURCE_STATE[s.status].tone)}>
                  {SOURCE_STATE[s.status].label}
                </span>
                {s.status === "distilled"
                  ? `· ${s.item_count} rule${s.item_count === 1 ? "" : "s"} added`
                  : ""}
                {s.source_type === "process_document" ? " · from the Processes page" : ""}
                {s.created_at ? ` · ${formatRelative(s.created_at)}` : ""}
              </p>
              {s.message && !isReading(s) ? (
                <p
                  className={cn(
                    "mt-1 text-[11px]",
                    s.status === "failed" ? "text-red" : "text-muted-foreground",
                  )}
                >
                  {s.message}
                </p>
              ) : null}
            </div>
            <div className="flex shrink-0 items-center gap-1">
              {s.item_count ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 px-2 text-[11px]"
                  onClick={() => onShowRules(s.id)}
                >
                  <CheckCircle2 className="size-3.5" /> Rules
                </Button>
              ) : null}
              {canManage ? (
                <>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2"
                    title="Read again (replaces the rules still waiting for review)"
                    aria-label={`Read ${s.title} again`}
                    onClick={() => again.mutate(s.id)}
                    disabled={again.isPending || isReading(s) || !s.text_chars}
                  >
                    {isReading(s) || (again.isPending && again.variables === s.id) ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <RefreshCw className="size-3.5" />
                    )}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2 text-muted-foreground hover:text-red"
                    title="Delete with its rules"
                    aria-label={`Delete ${s.title} and its rules`}
                    onClick={() => remove.mutate(s.id)}
                    disabled={remove.isPending || isReading(s)}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </>
              ) : null}
            </div>
          </div>
        </li>
      ))}
    </ul>
  );
}
