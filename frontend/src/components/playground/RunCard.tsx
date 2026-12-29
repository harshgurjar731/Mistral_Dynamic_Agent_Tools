/** A workflow run inside the chat: live progress, then its result or what went wrong. */
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronDown,
  ExternalLink,
  Lightbulb,
  ListTree,
  MessageCircleQuestion,
  RotateCcw,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { QK, reviewsApi, workflowsApi } from "@/api";
import type { HumanReview } from "@/api/knowledge";
import { HumanReviewDialog } from "@/components/reviews/HumanReviewDialog";
import { Button } from "@/components/ui/button";
import { ExecutionMonitor } from "@/components/workflows/ExecutionMonitor";
import { LiveRunPanel } from "@/components/workflows/live/LiveRunPanel";
import { buildLiveRun, isTerminalStatus } from "@/components/workflows/live/runModel";
import { ExecutionResult } from "@/components/workflows/result/ExecutionResult";
import { useExecutionStream } from "@/components/workflows/useExecutionStream";
import { useCanCall } from "@/lib/policy";
import { formatDuration } from "@/lib/status";
import { cn } from "@/lib/utils";
import { useExecutionWatch } from "@/stores/executionWatch";
import type { Message, WorkflowCard } from "@/types";
import { readFailure } from "./failureModel";
import type { WorkflowChat } from "./useWorkflowChat";

const EXPLAIN =
  "Why did this workflow run fail? Explain it simply, then tell me what to check or change.";

export function RunCard({
  sid,
  message,
  card,
  chat,
  onAskModel,
}: {
  sid: string;
  message: Message;
  card: Extract<WorkflowCard, { kind: "run" }>;
  chat: WorkflowChat;
  /** Send a question to the chat model; it is told how this run went. */
  onAskModel?: ((text: string) => void) | undefined;
}) {
  const { executionId, workflow } = card;
  const qc = useQueryClient();
  const canSeeReviews = useCanCall("GET", "/api/reviews");
  const [showSteps, setShowSteps] = useState(false);
  const [showDetails, setShowDetails] = useState(false);

  const stream = useExecutionStream(executionId);
  const detail = stream.detail?.execution_id === executionId ? stream.detail : null;
  const status = detail?.status ?? card.status ?? null;
  const terminal = isTerminalStatus(status);
  const definition = useQuery({
    queryKey: QK.workflow(workflow),
    queryFn: () => workflowsApi.get(workflow),
    retry: 1,
  });
  const def = definition.data ?? null;
  const known = definition.isSuccess || definition.isError;

  // Once, when the run ends: the chat says so, and a follow-up can refer to it.
  const { finished } = chat;
  useEffect(() => {
    if (detail && terminal && known && card.status !== detail.status.toUpperCase())
      finished(sid, message, detail, def);
  }, [detail, terminal, known, card.status, finished, sid, message, def]);

  /* ── A step waiting for a person ────────────────────────────────────── */
  const hasReviews = def ? def.steps.some((s) => s.type === "human_review") : true;
  const reviews = useQuery({
    queryKey: QK.executionReviews(executionId),
    queryFn: () => reviewsApi.list(null, executionId),
    enabled: canSeeReviews && hasReviews && !terminal,
    refetchInterval: 3000,
  });
  const runReviews = useMemo(() => reviews.data?.reviews ?? [], [reviews.data]);
  const [review, setReview] = useState<HumanReview | null>(null);
  const opened = useRef(new Set<number>());
  useEffect(() => {
    const next = runReviews.find((r) => r.status === "pending" && !opened.current.has(r.id));
    if (!next || review) return;
    opened.current.add(next.id);
    setReview(next);
    useExecutionWatch.getState().announceReview(next.id);
  }, [runReviews, review]);

  const live = useMemo(() => buildLiveRun(detail, def, runReviews), [detail, def, runReviews]);
  const completed = detail != null && terminal && !live.failed;
  const reading =
    detail && live.failed
      ? readFailure(live.failure, live.status, live.failedStep?.type ?? null)
      : null;

  return (
    <div className="space-y-3">
      {completed ? (
        <>
          <ExecutionResult
            executionId={executionId}
            detail={detail}
            phase={stream.phase}
            error={stream.error}
            definition={def}
            className="min-h-0"
          />
          <button
            type="button"
            onClick={() => setShowSteps((s) => !s)}
            aria-expanded={showSteps}
            className="flex w-full items-center gap-2 rounded-xl border border-emerald/30 bg-emerald/5 px-4 py-2.5 text-left text-xs text-foreground transition hover:bg-emerald/10"
          >
            <Check className="size-4 shrink-0 text-emerald" />
            <span>
              {live.finished} step{live.finished === 1 ? "" : "s"} done
              {detail.total_duration_ms ? ` in ${formatDuration(detail.total_duration_ms)}` : ""}
            </span>
            <span className="ml-auto text-muted-foreground">
              {showSteps ? "Hide steps" : "Show steps"}
            </span>
            <ChevronDown
              className={cn(
                "size-4 text-muted-foreground transition-transform",
                !showSteps && "-rotate-90",
              )}
            />
          </button>
        </>
      ) : null}

      {!completed || showSteps ? (
        <LiveRunPanel
          executionId={executionId}
          detail={detail}
          phase={stream.phase}
          streamError={stream.error}
          definition={def}
          reviews={runReviews}
          onOpenReview={(r) => {
            opened.current.add(r.id);
            setReview(r);
          }}
          onReconnect={stream.reconnect}
          onOpenRun={(id) => chat.showRun(sid, message, id)}
        />
      ) : null}

      {reading ? (
        <div className="rounded-2xl border border-amber/30 bg-amber/5 p-4">
          <div className="flex items-start gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-amber/15 text-amber">
              <Lightbulb className="size-4.5" />
            </span>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium text-foreground">{reading.title}</p>
              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                {reading.meaning}
              </p>
              {live.failedStep?.description ? (
                <p className="mt-2 text-xs leading-relaxed text-muted-foreground">
                  <span className="text-foreground">What the step does:</span>{" "}
                  {live.failedStep.description}
                </p>
              ) : null}
              <p className="mt-3 text-xs font-medium text-foreground">What you can do</p>
              <ol className="mt-1 list-decimal space-y-1 pl-4 text-xs leading-relaxed text-muted-foreground">
                {reading.next.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ol>
            </div>
          </div>
        </div>
      ) : null}

      {live.failed && detail?.result != null && live.steps.some((s) => s.state === "done") ? (
        <details className="group rounded-xl border border-border bg-surface/40">
          <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5 text-xs text-foreground">
            What the finished steps produced
            <ChevronDown className="ml-auto size-4 -rotate-90 text-muted-foreground transition-transform group-open:rotate-0" />
          </summary>
          <div className="border-t border-border p-3">
            <ExecutionResult
              executionId={executionId}
              // The error itself is already shown above.
              detail={{ ...detail, error: null }}
              phase={stream.phase}
              error={null}
              definition={def}
              className="min-h-0"
            />
          </div>
        </details>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {terminal ? (
          <Button size="sm" variant="outline" onClick={() => void chat.again(sid, card)}>
            <RotateCcw className="size-3.5" />
            {live.failed ? "Change inputs and run again" : "Run again"}
          </Button>
        ) : null}
        {reading && onAskModel && card.status ? (
          <Button size="sm" variant="outline" onClick={() => onAskModel(EXPLAIN)}>
            <MessageCircleQuestion className="size-3.5" /> Explain the error
          </Button>
        ) : null}
        <Button size="sm" variant="ghost" onClick={() => setShowDetails((s) => !s)}>
          <ListTree className="size-3.5" />
          {showDetails ? "Hide logs and trace" : "Logs and trace"}
        </Button>
        <Button size="sm" variant="ghost" asChild>
          <Link
            to="/workflows/$workflowName/execute"
            params={{ workflowName: workflow }}
            search={{ execId: executionId }}
          >
            <ExternalLink className="size-3.5" /> Open run page
          </Link>
        </Button>
      </div>
      {showDetails ? (
        <div className="h-[520px]">
          <ExecutionMonitor
            executionId={executionId}
            stream={stream}
            hideResult
            title={`Run ${executionId.slice(0, 8)}`}
          />
        </div>
      ) : null}

      <HumanReviewDialog
        review={review}
        open={Boolean(review)}
        onOpenChange={(o) => {
          if (!o) setReview(null);
        }}
        onDecided={() => {
          void qc.invalidateQueries({ queryKey: QK.executionReviews(executionId) });
          useExecutionWatch.getState().markExecutionRead(executionId, "review");
        }}
      />
    </div>
  );
}
