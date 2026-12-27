/**
 * Shown after "Use last input" when the run that input started failed or was
 * stopped: carry on from the step it stopped at instead of running every step
 * again.
 */
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { executionsApi } from "@/api";
import { isFailedStatus } from "@/components/workflows/live/runModel";
import { ResumeRun } from "@/components/workflows/live/ResumeRun";
import { useCanCall } from "@/lib/policy";
import type { ExecutionDetail } from "@/types";

/** The newest run in the chain: a run that was resumed is carried on by another. */
async function newestRun(executionId: string): Promise<ExecutionDetail> {
  const seen = new Set([executionId]);
  let run = await executionsApi.get(executionId);
  while (run.resumed_as && !seen.has(run.resumed_as)) {
    seen.add(run.resumed_as);
    run = await executionsApi.get(run.resumed_as);
  }
  return run;
}

export function ResumeLastRun({
  executionId,
  edited,
  onOpenRun,
}: {
  executionId: string;
  /** The input was changed after it was filled in; a resumed run would not use the change. */
  edited: boolean;
  onOpenRun: (executionId: string) => void;
}) {
  const canResume = useCanCall("POST", "/api/workflows/executions/x/resume");
  const last = useQuery({
    queryKey: ["last-run", executionId],
    queryFn: () => newestRun(executionId),
    enabled: canResume,
    // It may have failed, or been resumed, since it was last looked at.
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const run = last.data;
  if (!canResume || !run || !isFailedStatus(run.status)) return null;
  const failed = ["FAILED", "TIMED_OUT"].includes(run.status.toUpperCase());

  return (
    <div className="mt-2.5 rounded-md border border-amber/30 bg-amber/5 px-2.5 py-2 text-[11px] leading-relaxed">
      <p className="flex items-start gap-2 text-foreground">
        <AlertTriangle className="mt-0.5 size-3 shrink-0 text-amber" />
        <span>
          The last run with this input {failed ? "failed" : "was stopped"}.{" "}
          <span className="text-muted-foreground">
            {edited
              ? "You have changed the input since. Resuming would use the old input, so run the workflow from the start."
              : "Resume it, or use Run workflow below to run every step again."}
          </span>
        </span>
      </p>
      {edited ? null : (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <ResumeRun executionId={run.execution_id} resumedAs={null} onOpenRun={onOpenRun} />
        </div>
      )}
    </div>
  );
}
