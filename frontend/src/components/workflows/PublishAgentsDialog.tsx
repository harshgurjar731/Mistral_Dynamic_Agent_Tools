import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import { toast } from "@/lib/notify";
import { Bot, Cloud, HardDrive, Loader2 } from "lucide-react";
import { QK, errorMessage, workflowsApi } from "@/api";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import type { PublishAgentsDecision, UnservedAgent } from "@/types";

interface UnservedQuestion {
  agents: UnservedAgent[];
  message: string;
}

/** The 409 publishing answers when agents in the workflow are not served. */
function unservedQuestion(err: unknown): UnservedQuestion | null {
  const e = err as AxiosError<{
    detail?: { code?: string; agents?: UnservedAgent[]; message?: string };
  }>;
  const detail = e?.response?.data?.detail;
  if (e?.response?.status !== 409 || !detail || typeof detail !== "object") return null;
  if (detail.code !== "unserved_agents") return null;
  return { agents: detail.agents ?? [], message: detail.message ?? "" };
}

interface PublishVars {
  name: string;
  decision?: PublishAgentsDecision;
}

/**
 * Publish a workflow, asking first what to do with agents that are not served:
 * serve them (Mistral-model agents on Mistral, others on the Agents SDK) or keep
 * them local, where the workflow worker runs them from their stored definitions.
 *
 * `prepare` runs once before the first attempt (e.g. save unsaved edits).
 * Render `dialog` somewhere in the caller.
 */
export function usePublishWorkflow({
  prepare,
  onPublished,
}: {
  prepare?: () => Promise<void>;
  onPublished?: (result: Record<string, unknown>, name: string) => void;
} = {}) {
  const qc = useQueryClient();
  const [question, setQuestion] = useState<(UnservedQuestion & { name: string }) | null>(null);

  const mutation = useMutation({
    mutationFn: async ({ name, decision }: PublishVars) => {
      if (!decision && prepare) await prepare();
      return workflowsApi.publish(name, decision);
    },
    onSuccess: (res, { name }) => {
      setQuestion(null);
      const served = (res["agents_served"] as unknown[] | undefined)?.length ?? 0;
      const local = (res["agents_local"] as unknown[] | undefined)?.length ?? 0;
      const extra = served
        ? ` ${served} agent${served === 1 ? "" : "s"} now served.`
        : local
          ? ` ${local} agent${local === 1 ? "" : "s"} kept local.`
          : "";
      toast.success(`${String(res["message"] ?? "Workflow published")}${extra}`);
      qc.invalidateQueries({ queryKey: QK.workflows() });
      qc.invalidateQueries({ queryKey: QK.workflow(name) });
      if (served) qc.invalidateQueries({ queryKey: QK.agents() });
      onPublished?.(res, name);
    },
    onError: (e, { name }) => {
      const asked = unservedQuestion(e);
      if (asked) {
        setQuestion({ ...asked, name });
        return;
      }
      toast.error(errorMessage(e));
    },
  });

  const decide = (decision: PublishAgentsDecision) => {
    if (question) mutation.mutate({ name: question.name, decision });
  };

  const dialog = (
    <PublishAgentsDialog
      question={question}
      busy={mutation.isPending ? (mutation.variables?.decision ?? null) : null}
      onDecide={decide}
      onCancel={() => setQuestion(null)}
    />
  );

  return {
    mutate: (name: string) => mutation.mutate({ name }),
    isPending: mutation.isPending,
    /** The workflow being published, while pending. */
    variables: mutation.isPending ? mutation.variables?.name : undefined,
    dialog,
  };
}

function PublishAgentsDialog({
  question,
  busy,
  onDecide,
  onCancel,
}: {
  question: (UnservedQuestion & { name: string }) | null;
  busy: PublishAgentsDecision | null;
  onDecide: (decision: PublishAgentsDecision) => void;
  onCancel: () => void;
}) {
  const agents = question?.agents ?? [];
  return (
    <AlertDialog open={Boolean(question)} onOpenChange={(open) => !open && !busy && onCancel()}>
      <AlertDialogContent className="max-w-lg">
        <AlertDialogHeader>
          <AlertDialogTitle>Serve this workflow's agents?</AlertDialogTitle>
          <AlertDialogDescription>
            {agents.length} agent{agents.length === 1 ? " is" : "s are"} in “{question?.name}” but
            not served. Serve them now, or keep them local: the workflow worker then runs them from
            their stored definitions, and you can serve them later.
          </AlertDialogDescription>
        </AlertDialogHeader>

        <ul className="max-h-56 space-y-1.5 overflow-auto">
          {agents.map((a) => (
            <li
              key={a.agent_id}
              className="flex items-center gap-2 rounded-lg border border-border/60 px-3 py-2 text-xs"
            >
              <Bot className="size-3.5 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate font-medium text-foreground">{a.name}</span>
              <span className="font-mono text-[10px] text-muted-foreground">
                {a.provider && a.provider !== "mistral" ? `${a.provider}:` : ""}
                {a.model}
              </span>
              <span className="rounded border border-border/60 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {a.can_serve_on_mistral ? "→ Mistral" : "→ Agents SDK"}
              </span>
            </li>
          ))}
        </ul>

        <AlertDialogFooter>
          <AlertDialogCancel disabled={Boolean(busy)}>Cancel</AlertDialogCancel>
          <Button variant="outline" disabled={Boolean(busy)} onClick={() => onDecide("local")}>
            {busy === "local" ? (
              <Loader2 className="mr-1.5 size-3.5 animate-spin" />
            ) : (
              <HardDrive className="mr-1.5 size-3.5" />
            )}
            Keep local and publish
          </Button>
          <Button disabled={Boolean(busy)} onClick={() => onDecide("serve")}>
            {busy === "serve" ? (
              <Loader2 className="mr-1.5 size-3.5 animate-spin" />
            ) : (
              <Cloud className="mr-1.5 size-3.5" />
            )}
            Serve and publish
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
