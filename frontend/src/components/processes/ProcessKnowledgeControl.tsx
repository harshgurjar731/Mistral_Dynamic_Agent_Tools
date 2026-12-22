/**
 * The process-knowledge bar on the agent and workflow orchestration pages.
 *
 * A toggle (to build with and without, and compare), the documents attached to
 * this request, and — when none are attached — a live preview of which process
 * the layer would match from the inventory for what is being typed.
 */
import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { toast } from "@/lib/notify";
import { BookOpenCheck, FolderInput, Lightbulb, Loader2, Paperclip, Search, Sparkles, X } from "lucide-react";
import { errorMessage, knowledgeApi, processesApi, QK } from "@/api";
import type { ProcessDocument, ProcessKnowledgeRequest } from "@/api/processes";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { ProcessCascadePicker } from "./ProcessCascadePicker";
import { DocumentStatusBadge, FileDrop, TemplateDownloadMenu } from "./shared";
import { useDocumentIngest } from "./useDocumentIngest";
import { LivePercent } from "@/components/activity/LiveProgress";

export interface AttachedDoc {
  id: number;
  title: string;
  version: number;
  status: ProcessDocument["status"];
  concept_id: string | null;
  source: string;
}

const storageKey = (page: string) => `process_knowledge:${page}`;
const guidanceKey = (page: string) => `guidance_mode:${page}`;

type GuidanceMode = "auto" | "off";

function readGuidance(page: string): GuidanceMode | null {
  try {
    const v = window.localStorage.getItem(guidanceKey(page));
    return v === "auto" || v === "off" ? v : null;
  } catch {
    return null;
  }
}

function readStored(page: string): boolean | null {
  try {
    const v = window.localStorage.getItem(storageKey(page));
    return v === null ? null : v === "1";
  } catch {
    return null;
  }
}

/** The toggle and attachments for one orchestration page. */
export function useProcessKnowledge(page: "agent" | "workflow") {
  const config = useQuery({
    queryKey: QK.processConfig(),
    queryFn: processesApi.config,
    staleTime: 60_000,
  });
  const [stored, setStored] = useState<boolean | null>(null);
  const [attached, setAttached] = useState<AttachedDoc[]>([]);
  const [guidance, setGuidanceState] = useState<GuidanceMode>("auto");

  useEffect(() => setStored(readStored(page)), [page]);
  useEffect(() => setGuidanceState(readGuidance(page) ?? "auto"), [page]);

  const setGuidance = (mode: GuidanceMode) => {
    setGuidanceState(mode);
    try {
      window.localStorage.setItem(guidanceKey(page), mode);
    } catch {
      // Storage disabled: the choice lasts for this visit only.
    }
  };

  const enabled = stored ?? Boolean(config.data?.default_enabled);
  const setEnabled = (on: boolean) => {
    setStored(on);
    try {
      window.localStorage.setItem(storageKey(page), on ? "1" : "0");
    } catch {
      // Storage disabled: the choice lasts for this visit only.
    }
  };

  const request: ProcessKnowledgeRequest = useMemo(
    () => ({
      enabled,
      document_ids: enabled ? attached.map((d) => d.id) : [],
      guidance: { mode: guidance },
    }),
    [enabled, attached, guidance],
  );

  const attach = (doc: AttachedDoc) =>
    setAttached((prev) => (prev.some((d) => d.id === doc.id) ? prev : [...prev, doc]));
  const detach = (id: number) => setAttached((prev) => prev.filter((d) => d.id !== id));
  const replace = (doc: AttachedDoc) =>
    setAttached((prev) => prev.map((d) => (d.id === doc.id ? doc : d)));

  return {
    enabled,
    setEnabled,
    attached,
    attach,
    detach,
    replace,
    request,
    guidance,
    setGuidance,
    config: config.data,
  };
}

export type ProcessKnowledgeState = ReturnType<typeof useProcessKnowledge>;

const asAttached = (d: ProcessDocument): AttachedDoc => ({
  id: d.id,
  title: d.title,
  version: d.version,
  status: d.status,
  concept_id: d.concept_id,
  source: d.source,
});

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function ProcessKnowledgeControl({
  state,
  goal,
  disabled,
  className,
}: {
  state: ProcessKnowledgeState;
  /** What is being typed — previews the inventory match. */
  goal: string;
  disabled?: boolean;
  className?: string;
}) {
  const [attachOpen, setAttachOpen] = useState(false);
  const [filing, setFiling] = useState<AttachedDoc | null>(null);
  const debounced = useDebounced(goal.trim(), 700);
  const preview = useQuery({
    queryKey: QK.processResolve(debounced),
    queryFn: () => processesApi.resolve(debounced),
    enabled: state.enabled && state.attached.length === 0 && debounced.length >= 8,
    staleTime: 30_000,
  });

  const best = preview.data?.candidates?.[0];
  const chosen = preview.data?.documents?.[0];

  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2 rounded-xl border px-3 py-2 text-xs backdrop-blur-md transition-colors",
        state.enabled
          ? "border-indigo/30 bg-indigo/5"
          : "border-border/60 bg-background-elevated/70",
        className,
      )}
    >
      <label className="flex cursor-pointer items-center gap-2">
        <Switch
          checked={state.enabled}
          onCheckedChange={state.setEnabled}
          disabled={disabled}
          aria-label="Build with process knowledge"
        />
        <span
          className={cn("font-medium", state.enabled ? "text-indigo" : "text-muted-foreground")}
        >
          <BookOpenCheck className="mr-1 inline size-3.5" />
          Process knowledge {state.enabled ? "on" : "off"}
        </span>
      </label>

      {state.enabled ? (
        <>
          {state.attached.map((d) => (
            <span
              key={d.id}
              className="inline-flex max-w-[18rem] items-center gap-1 rounded-full border border-indigo/30 bg-background py-0.5 pr-1 pl-2 text-[11px]"
            >
              <span className="truncate text-foreground">
                {d.title} <span className="text-muted-foreground">v{d.version}</span>
              </span>
              <DocumentStatusBadge status={d.status} className="px-1 py-0" />
              {!d.concept_id ? (
                <button
                  type="button"
                  title="Save to the Processes page"
                  onClick={() => setFiling(d)}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground hover:bg-surface-hover hover:text-foreground"
                >
                  <FolderInput className="size-3" />
                </button>
              ) : null}
              <button
                type="button"
                aria-label={`Remove ${d.title}`}
                onClick={() => state.detach(d.id)}
                className="grid size-5 place-items-center rounded-full text-muted-foreground hover:bg-surface-hover hover:text-foreground"
              >
                <X className="size-3" />
              </button>
            </span>
          ))}
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-[11px]"
            disabled={disabled}
            onClick={() => setAttachOpen(true)}
          >
            <Paperclip className="size-3.5" /> Attach process document
          </Button>
          {state.attached.length === 0 ? (
            <span className="min-w-0 flex-1 truncate text-[11px] text-muted-foreground">
              {preview.isFetching ? (
                <>
                  <Loader2 className="inline size-3 animate-spin" />
                  <LivePercent mode="load" />
                </>
              ) : debounced.length < 8 ? (
                "Nothing attached — a matching process will be looked up from the inventory."
              ) : chosen ? (
                <>
                  <Search className="mr-1 inline size-3" />
                  Will use <span className="text-foreground">{chosen.title}</span> v{chosen.version}{" "}
                  <span className="text-muted-foreground/70">({chosen.path})</span>
                </>
              ) : best ? (
                <>
                  No close match (best: {best.label}, score {best.score}) — will continue without.
                </>
              ) : (
                <>
                  No process defined for {preview.data?.scope.label ?? "this request"} —{" "}
                  <Link to="/processes" className="text-primary hover:underline">
                    add one
                  </Link>
                  .
                </>
              )}
            </span>
          ) : null}
        </>
      ) : (
        <span className="text-[11px] text-muted-foreground">
          Builds exactly as before. Turn on to ground the design in a business process.
        </span>
      )}

      <GuidanceToggle state={state} disabled={disabled} />

      <AttachDialog
        open={attachOpen}
        onOpenChange={setAttachOpen}
        goal={goal}
        onAttach={(doc) => {
          state.attach(doc);
          setAttachOpen(false);
        }}
      />
      <FileUnderDialog
        doc={filing}
        onClose={() => setFiling(null)}
        onFiled={(doc) => {
          state.detach(filing!.id);
          state.attach(doc);
          setFiling(null);
        }}
      />
    </div>
  );
}

function AttachDialog({
  open,
  onOpenChange,
  onAttach,
  goal,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onAttach: (doc: AttachedDoc) => void;
  /** The request being typed — classifies an upload when nothing else does. */
  goal: string;
}) {
  const tree = useQuery({ queryKey: QK.processTree(), queryFn: processesApi.tree, enabled: open });
  const [picked, setPicked] = useState("");
  /** Where the upload belongs, which picks its template. Empty: detect it. */
  const [belongsTo, setBelongsTo] = useState("");
  const ingest = useDocumentIngest({
    goal,
    classifyAs: belongsTo || null,
    onSaved: (d) => onAttach(asAttached(d)),
  });
  const pickedNode = tree.data?.processes.find((p) => p.id === picked);
  const scoped = useQuery({
    queryKey: QK.processTemplate(`for:${belongsTo || "global"}`),
    queryFn: () => processesApi.templateFor(belongsTo || null),
    enabled: open && Boolean(belongsTo),
  });

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle className="text-base">Attach a process document</DialogTitle>
            <DialogDescription className="text-xs">
              Used for this request only. It is checked against the template first — anything that
              does not match is shown with how to fix it.
            </DialogDescription>
          </DialogHeader>
          <Tabs defaultValue="upload">
            <TabsList>
              <TabsTrigger value="upload">Upload a file</TabsTrigger>
              <TabsTrigger value="inventory">From Processes</TabsTrigger>
            </TabsList>
            <TabsContent value="upload" className="space-y-3 pt-2">
              <div className="rounded-lg border border-border/60 p-3">
                <p className="text-xs font-medium text-foreground">Belongs to</p>
                <p className="mt-0.5 mb-2 text-[11px] text-muted-foreground">
                  The document is checked against the template of its industry, domain or process.
                  Leave this empty to detect it from the document's own classification, or from your
                  request.
                </p>
                {tree.isLoading ? (
                  <>
                    <Loader2 className="size-4 animate-spin text-muted-foreground" />
                    <LivePercent mode="load" />
                  </>
                ) : (
                  <ProcessCascadePicker
                    key={open ? "open" : "closed"}
                    tree={tree.data}
                    value={belongsTo}
                    onChange={setBelongsTo}
                    anyLevel
                    showDocuments={false}
                  />
                )}
                <p className="mt-2 text-[11px] text-muted-foreground">
                  {belongsTo ? (
                    scoped.data ? (
                      <>
                        Will be checked against{" "}
                        <span className="text-foreground">
                          {scoped.data.name} v{scoped.data.version}
                        </span>{" "}
                        —{" "}
                        {scoped.data.inherited
                          ? `inherited from ${scoped.data.scope_path}`
                          : scoped.data.concept_id
                            ? `set for ${scoped.data.scope_path}`
                            : "the global default"}
                        .
                      </>
                    ) : (
                      <Loader2 className="inline size-3 animate-spin" />
                    )
                  ) : (
                    "Auto-detect — the report says where it was classified and which template checked it."
                  )}
                </p>
              </div>
              <FileDrop
                onFile={(f) => void ingest.upload(f)}
                busy={ingest.busy}
                hint="JSON in the format of its domain's template"
              />
              <div className="flex flex-wrap items-center justify-between gap-2">
                <TemplateDownloadMenu conceptId={belongsTo || null} />
                <Button size="sm" variant="ghost" onClick={ingest.draft}>
                  <Sparkles className="size-3.5" /> Draft one from text with AI
                </Button>
              </div>
            </TabsContent>
            <TabsContent value="inventory" className="space-y-3 pt-2">
              {tree.isLoading ? (
                <>
                  <Loader2 className="size-4 animate-spin text-muted-foreground" />
                  <LivePercent mode="load" />
                </>
              ) : (
                <ProcessCascadePicker
                  tree={tree.data}
                  value={picked}
                  onChange={setPicked}
                  onlyWithDocuments
                />
              )}
              {pickedNode ? (
                <p className="text-[11px] text-muted-foreground">
                  {pickedNode.documents.active_id
                    ? `${pickedNode.documents.active_title ?? pickedNode.label} v${pickedNode.documents.active_version} will be attached.`
                    : "This process has no valid document yet."}
                </p>
              ) : null}
              <DialogFooter>
                <Button
                  size="sm"
                  disabled={!pickedNode?.documents.active_id}
                  onClick={async () => {
                    try {
                      const d = await processesApi.document(pickedNode!.documents.active_id!);
                      onAttach(asAttached(d));
                    } catch (e) {
                      toast.error(errorMessage(e));
                    }
                  }}
                >
                  Attach
                </Button>
              </DialogFooter>
            </TabsContent>
          </Tabs>
        </DialogContent>
      </Dialog>
      {ingest.dialogs}
    </>
  );
}

function FileUnderDialog({
  doc,
  onClose,
  onFiled,
}: {
  doc: AttachedDoc | null;
  onClose: () => void;
  onFiled: (doc: AttachedDoc) => void;
}) {
  const qc = useQueryClient();
  const tree = useQuery({
    queryKey: QK.processTree(),
    queryFn: processesApi.tree,
    enabled: Boolean(doc),
  });
  const [target, setTarget] = useState("");
  const file = useMutation({
    mutationFn: () => processesApi.fileUnder(doc!.id, target),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: QK.processes() });
      if (!r.report.valid) {
        toast.error(
          "Filed, but it does not fit this process — open it on the Processes page to fix.",
        );
      } else {
        toast.success(`Saved to Processes as version ${r.document.version}.`);
      }
      onFiled(asAttached(r.document));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <Dialog open={Boolean(doc)} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle className="text-base">Save to Processes</DialogTitle>
          <DialogDescription className="text-xs">
            File “{doc?.title}” under a process so later requests in that scope can find it. It is
            re-checked there, including that it describes that process.
          </DialogDescription>
        </DialogHeader>
        <ProcessCascadePicker tree={tree.data} value={target} onChange={setTarget} />
        <DialogFooter>
          <Button size="sm" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button size="sm" disabled={!target || file.isPending} onClick={() => file.mutate()}>
            {file.isPending ? (
              <>
                <Loader2 className="size-3.5 animate-spin" />
                <LivePercent />
              </>
            ) : (
              <FolderInput className="size-3.5" />
            )}
            Save here
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


/**
 * Build guidance — best practices from the Knowledge page. Auto uses whatever
 * active guidance is in scope for the request; with none it changes nothing.
 */
function GuidanceToggle({ state, disabled }: { state: ProcessKnowledgeState; disabled?: boolean | undefined }) {
  const counts = useQuery({
    queryKey: QK.knowledgeCounts(),
    queryFn: knowledgeApi.counts,
    staleTime: 60_000,
  });
  const active = counts.data?.counts.guidance?.active ?? 0;
  const on = state.guidance === "auto";
  return (
    <label
      className="ml-auto flex cursor-pointer items-center gap-2 border-l border-border/60 pl-2"
      title={
        active
          ? `${active} active guidance item(s) on the Knowledge page; the ones in scope are applied.`
          : "No active guidance yet — add some on the Knowledge page."
      }
    >
      <Switch
        checked={on}
        onCheckedChange={(v) => state.setGuidance(v ? "auto" : "off")}
        disabled={disabled}
        aria-label="Build with guidance"
      />
      <span className={cn("font-medium", on ? "text-amber" : "text-muted-foreground")}>
        <Lightbulb className="mr-1 inline size-3.5" />
        Guidance {on ? "auto" : "off"}
        <span className="ml-1 text-[10px] text-muted-foreground">({active})</span>
      </span>
    </label>
  );
}
