import { useMutation, useQuery } from "@tanstack/react-query";
import { Loader2, Play } from "lucide-react";
import { errorMessage, executionsApi } from "@/api";
import { Button } from "@/components/ui/button";
import { toast } from "@/lib/notify";
import { useCanCall } from "@/lib/policy";

/** Carry on from the step a run stopped at, in a new run that reuses the steps that passed. */
export function ResumeRun({
  executionId,
  resumedAs,
  onOpenRun,
}: {
  executionId: string;
  resumedAs: string | null;
  onOpenRun: (executionId: string) => void;
}) {
  const canResume = useCanCall("POST", "/api/workflows/executions/x/resume");
  const preview = useQuery({
    queryKey: ["execution-resume", executionId],
    queryFn: () => executionsApi.resumePreview(executionId),
    enabled: canResume && !resumedAs,
    // The workflow may be fixed or published again in between.
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    retry: false,
  });
  const resume = useMutation({
    mutationFn: () => executionsApi.resume(executionId),
    onSuccess: (res) => {
      toast.success(`Resumed from ${res.step_id}.`);
      onOpenRun(res.execution_id);
    },
    onError: (e) => {
      toast.error(errorMessage(e));
      void preview.refetch();
    },
  });

  if (resumedAs)
    return (
      <Button
        size="sm"
        variant="outline"
        className="h-7 text-[11px]"
        onClick={() => onOpenRun(resumedAs)}
      >
        <Play className="size-3" /> Open the resumed run
      </Button>
    );
  if (!canResume || !preview.data) return null;
  const { available, reason, step_id, reused_steps, warnings } = preview.data;
  if (!available)
    return (
      <p className="basis-full text-[11px] text-muted-foreground">Cannot be resumed: {reason}</p>
    );
  const count = reused_steps.length;
  const reused = count
    ? `${count} step${count === 1 ? "" : "s"} that passed will not run again.`
    : "No step had passed yet.";
  return (
    <>
      <Button
        size="sm"
        className="h-7 text-[11px]"
        disabled={resume.isPending}
        onClick={() => {
          const question = [`Resume this run from "${step_id}"? ${reused}`, ...warnings];
          if (window.confirm(question.join("\n\n"))) resume.mutate();
        }}
      >
        {resume.isPending ? (
          <Loader2 className="size-3 animate-spin" />
        ) : (
          <Play className="size-3" />
        )}
        Resume from {step_id}
      </Button>
      <span className="text-[11px] text-muted-foreground">{reused}</span>
    </>
  );
}
