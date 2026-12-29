import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { errorMessage, QK, revisionsApi, runsApi, workflowsApi } from "@/api";
import type { RevisionOperation, WorkflowRevision } from "@/types";
import { trackStartedRun } from "@/lib/runs/connections";
import { useRunsStore, type TrackedRun } from "@/stores/runs";

/**
 * Everything the refine workspace needs: the workflow, the conversation of
 * proposals, what is previewed and focused, and the actions on them.
 *
 * Proposing never changes the workflow, so the only writes are apply,
 * restore and undo — and each refreshes the workflow, its validation, its
 * versions and the suggestions, since all four depend on the definition.
 */
export function useWorkflowRefine(
  workflowName: string,
  origin: "editor" | "planner" = "editor",
  /** A failed run to fix, when the page was opened from it ("Fix with AI"). */
  executionId?: string,
) {
  const qc = useQueryClient();
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [focus, setFocus] = useState<string[]>([]);
  /** The instruction in flight, shown as the user's turn until the answer lands. */
  const [pending, setPending] = useState<{ instruction: string; focus: string[] } | null>(null);
  /** A request the server did not take, kept in the conversation with its error. */
  const [refused, setRefused] = useState<FailedStart | null>(null);

  const workflow = useQuery({
    queryKey: QK.workflow(workflowName),
    queryFn: () => workflowsApi.get(workflowName),
  });
  const definition = workflow.data;

  const validation = useQuery({
    queryKey: [...QK.workflow(workflowName), "validation", definition?.updated_at ?? ""],
    queryFn: () => workflowsApi.validate(definition!),
    enabled: Boolean(definition?.steps?.length),
  });

  const revisions = useQuery({
    queryKey: QK.workflowRevisions(workflowName),
    queryFn: () => revisionsApi.list(workflowName),
    enabled: Boolean(definition),
  });

  const versions = useQuery({
    queryKey: QK.workflowVersions(workflowName),
    queryFn: () => revisionsApi.versions(workflowName),
    enabled: Boolean(definition),
  });

  const suggestions = useQuery({
    queryKey: [...QK.revisionSuggestions(workflowName), definition?.updated_at ?? ""],
    queryFn: () => revisionsApi.suggestions(workflowName),
    enabled: Boolean(definition?.steps?.length),
    staleTime: 30_000,
  });

  const catalog = useQuery({
    queryKey: QK.builderCatalog(),
    queryFn: workflowsApi.catalog,
    enabled: Boolean(definition),
    staleTime: 60_000,
  });

  const refreshAll = useCallback(() => {
    void qc.invalidateQueries({ queryKey: QK.workflow(workflowName) });
    void qc.invalidateQueries({ queryKey: QK.workflows() });
    void qc.invalidateQueries({ queryKey: QK.workflowPrerequisites(workflowName) });
  }, [qc, workflowName]);

  const upsertRevision = useCallback(
    (rev: WorkflowRevision) => {
      qc.setQueryData<WorkflowRevision[]>(QK.workflowRevisions(workflowName), (old) => {
        const list = old ?? [];
        return list.some((r) => r.id === rev.id)
          ? list.map((r) => (r.id === rev.id ? { ...r, ...rev } : r))
          : [...list, rev];
      });
    },
    [qc, workflowName],
  );

  /**
   * The Refine-with-AI run in progress for this workflow, if any. Found among
   * the tracked runs (persisted), so a reload or a return to the page picks
   * the live view back up.
   */
  const activeRun = useRunsStore((s) => newestRefineRun(s.runs, workflowName, true));
  const refineRunId = activeRun?.id ?? null;
  const refineInstruction = String(activeRun?.request?.["instruction"] ?? "");
  const refineFocus = Array.isArray(activeRun?.request?.["focus_step_ids"])
    ? (activeRun.request["focus_step_ids"] as string[])
    : [];

  // When a run this page watched ends: load the revision it recorded and preview it.
  const [watchedId, setWatchedId] = useState<string | null>(null);
  const watched = useRunsStore((s) => (watchedId ? s.runs[watchedId] : undefined));
  useEffect(() => {
    if (refineRunId && refineRunId !== watchedId) setWatchedId(refineRunId);
  }, [refineRunId, watchedId]);
  useEffect(() => {
    if (!watched || watched.status === "running") return;
    setWatchedId(null);
    const id = watched.result?.["revision_id"];
    const status = watched.result?.["revision_status"];
    void qc.invalidateQueries({ queryKey: QK.workflowRevisions(workflowName) }).then(() => {
      if (typeof id === "string" && status === "proposed") setPreviewId(id);
    });
    void qc.invalidateQueries({ queryKey: QK.workflowPrerequisites(workflowName) });
  }, [watched, qc, workflowName]);

  const list = useMemo(() => revisions.data ?? [], [revisions.data]);

  // The server records every turn it finishes. One cut off with the server itself
  // leaves only its run: show that, rather than a request nobody answered.
  const newest = useRunsStore((s) => newestRefineRun(s.runs, workflowName, false));
  const cutOff = useMemo<FailedStart | null>(() => {
    if (!newest || newest.status === "running" || newest.status === "completed") return null;
    if (revisions.isFetching || !revisions.data || newest.result?.["revision_id"]) return null;
    const started = Date.parse(newest.created_at ?? "");
    if (Number.isNaN(started)) return null;
    if (list.some((r) => Date.parse(r.created_at ?? "") >= started)) return null;
    const focusIds = newest.request?.["focus_step_ids"];
    return {
      instruction: String(newest.request?.["instruction"] ?? ""),
      focus: Array.isArray(focusIds) ? (focusIds as string[]) : [],
      message: newest.error ?? "The run ended without saying why.",
    };
  }, [newest, list, revisions.isFetching, revisions.data]);

  // Once a fix for the failed run is applied, later requests are about the workflow as it is now.
  const runToFix = list.some(
    (r) => r.status === "applied" && r.diagnosis?.execution_id === executionId,
  )
    ? undefined
    : executionId;

  const propose = useMutation({
    mutationFn: async (body: { instruction?: string; operations?: RevisionOperation[] }) => {
      // An edit picked on the canvas is applied deterministically, at once.
      if (body.operations?.length) {
        const revision = await revisionsApi.propose(workflowName, {
          ...body,
          focus_step_ids: focus,
          origin,
        });
        return { kind: "revision" as const, revision };
      }
      // An instruction is analysed, planned and carried out as a run with live progress.
      const run = await runsApi.startWorkflowRefine({
        workflow_name: workflowName,
        instruction: body.instruction?.trim() ?? "",
        focus_step_ids: focus,
        origin,
        ...(runToFix ? { execution_id: runToFix } : {}),
      });
      return { kind: "run" as const, run };
    },
    onMutate: (body) => {
      setRefused(null);
      setPending({ instruction: body.instruction?.trim() || "Applying your edit…", focus });
    },
    onSuccess: (res) => {
      if (res.kind === "run") {
        trackStartedRun(res.run);
        setWatchedId(res.run.id);
      } else {
        upsertRevision(res.revision);
        // Show a fresh proposal on the canvas straight away.
        if (res.revision.status === "proposed") setPreviewId(res.revision.id);
      }
      setFocus([]);
    },
    onError: (e, body) =>
      setRefused({ instruction: body.instruction?.trim() ?? "", focus, message: errorMessage(e) }),
    onSettled: () => setPending(null),
  });

  const apply = useMutation({
    mutationFn: ({ id, allowErrors }: { id: string; allowErrors?: boolean }) =>
      revisionsApi.apply(workflowName, id, allowErrors),
    onSuccess: (res) => {
      upsertRevision(res.revision);
      if (res.workflow) qc.setQueryData(QK.workflow(workflowName), res.workflow);
      setPreviewId(null);
      refreshAll();
      toast.success(
        res.version_no ? `Change applied — saved as version ${res.version_no}` : "Change applied",
        {
          action: { label: "Undo", onClick: () => undo.mutate() },
        },
      );
    },
    onError: (e) => {
      toast.error(errorMessage(e));
      void qc.invalidateQueries({ queryKey: QK.workflowRevisions(workflowName) });
    },
  });

  const discard = useMutation({
    mutationFn: (id: string) => revisionsApi.discard(workflowName, id),
    onSuccess: (rev) => {
      upsertRevision(rev);
      setPreviewId((p) => (p === rev.id ? null : p));
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const undo = useMutation({
    mutationFn: () => revisionsApi.undo(workflowName),
    onSuccess: (res) => {
      if (res.workflow) qc.setQueryData(QK.workflow(workflowName), res.workflow);
      setPreviewId(null);
      refreshAll();
      toast.success(`Reverted to version ${res.restored_version}`);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const restore = useMutation({
    mutationFn: (versionNo: number) => revisionsApi.restore(workflowName, versionNo),
    onSuccess: (res) => {
      if (res.workflow) qc.setQueryData(QK.workflow(workflowName), res.workflow);
      setPreviewId(null);
      refreshAll();
      toast.success(`Restored version ${res.restored_version}`);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const publish = useMutation({
    mutationFn: () => workflowsApi.publish(workflowName),
    onSuccess: (res) => {
      toast.success(String(res["message"] ?? "Workflow published"));
      refreshAll();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const preview = useMemo(
    () => list.find((r) => r.id === previewId && r.status === "proposed") ?? null,
    [list, previewId],
  );

  // A previewed proposal that stops being open (applied elsewhere, superseded)
  // leaves preview mode rather than showing a stale picture.
  const lastPreview = useRef<string | null>(null);
  useEffect(() => {
    if (previewId && !preview && lastPreview.current === previewId) setPreviewId(null);
    lastPreview.current = previewId;
  }, [preview, previewId]);

  const toggleFocus = useCallback(
    (stepId: string) =>
      setFocus((f) => (f.includes(stepId) ? f.filter((x) => x !== stepId) : [...f, stepId])),
    [],
  );

  return {
    workflow,
    definition,
    validation,
    revisions: list,
    revisionsLoading: revisions.isLoading,
    revisionsError: revisions.isError ? errorMessage(revisions.error) : null,
    reloadRevisions: () => void revisions.refetch(),
    versions,
    suggestions: suggestions.data?.suggestions ?? [],
    catalog: catalog.data,
    preview,
    previewId,
    setPreviewId,
    focus,
    setFocus,
    toggleFocus,
    pending,
    /** The last request, when it ended without a recorded answer. */
    unanswered: refused ?? cutOff,
    executionId: runToFix,
    refineRunId,
    refineInstruction,
    refineFocus,
    propose,
    apply,
    discard,
    undo,
    restore,
    publish,
  };
}

export interface FailedStart {
  instruction: string;
  focus: string[];
  message: string;
}

export type WorkflowRefine = ReturnType<typeof useWorkflowRefine>;

/** The newest Refine-with-AI run for a workflow (only running ones, when `running`). */
function newestRefineRun(
  runs: Record<string, TrackedRun>,
  workflowName: string,
  running: boolean,
): TrackedRun | null {
  let best: TrackedRun | null = null;
  for (const r of Object.values(runs)) {
    if (r.kind !== "workflow_refine" || r.request?.["workflow_name"] !== workflowName) continue;
    if (running && r.status !== "running") continue;
    if (!best || (r.created_at ?? "") > (best.created_at ?? "")) best = r;
  }
  return best;
}
