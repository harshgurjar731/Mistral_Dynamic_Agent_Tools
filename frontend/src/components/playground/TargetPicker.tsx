/** Choose the agent to chat with, or the workflow to run. */
import { useQuery } from "@tanstack/react-query";
import { Bot, FileUp, GitBranch, Loader2 } from "lucide-react";
import { agentsApi, errorMessage, QK, workflowsApi } from "@/api";
import { Button } from "@/components/ui/button";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { DeployBadge, ReadinessBadge } from "@/components/workflows/WorkflowCard";
import { humanise, resolveFields } from "@/components/workflows/runForm/fieldModel";
import type { Agent, ChatTarget } from "@/types";

const PAGE = 100;
const MAX_PAGES = 10;

async function everyAgent(): Promise<Agent[]> {
  const first = await agentsApi.list(0, PAGE);
  const pages = Math.min(first.total_pages, MAX_PAGES);
  const rest = await Promise.all(
    Array.from({ length: Math.max(0, pages - 1) }, (_, i) => agentsApi.list(i + 1, PAGE)),
  );
  return [first, ...rest].flatMap((p) => p.items);
}

function Loading({ what }: { what: string }) {
  return (
    <p className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
      <Loader2 className="size-4 animate-spin" /> Loading {what}…
    </p>
  );
}

function Failed({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <div className="px-4 py-8 text-center">
      <p className="text-sm text-red">{errorMessage(error)}</p>
      <Button size="sm" variant="outline" className="mt-3" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}

function Agents({ onPick }: { onPick: (t: ChatTarget) => void }) {
  const agents = useQuery({ queryKey: [...QK.agents(), "every"], queryFn: everyAgent });
  if (agents.isLoading) return <Loading what="agents" />;
  if (agents.isError) return <Failed error={agents.error} onRetry={() => void agents.refetch()} />;
  return (
    <>
      <CommandEmpty>
        {agents.data?.length ? "No agent matches." : "This workspace has no agents yet."}
      </CommandEmpty>
      <CommandGroup>
        {(agents.data ?? []).map((a) => (
          <CommandItem
            key={a.id}
            value={a.id}
            keywords={[a.name, a.description ?? "", a.model]}
            onSelect={() => onPick({ kind: "agent", id: a.id, name: a.name })}
            className="cursor-pointer items-start gap-3 rounded-lg px-3 py-2.5"
          >
            <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-purple/30 bg-purple/12 text-purple">
              <Bot className="size-4" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-2">
                <span className="truncate text-sm font-medium text-foreground">{a.name}</span>
                <span className="ml-auto shrink-0 font-mono text-[10px] text-muted-foreground">
                  {a.model}
                </span>
              </span>
              {a.description ? (
                <span className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">
                  {a.description}
                </span>
              ) : null}
            </span>
          </CommandItem>
        ))}
      </CommandGroup>
    </>
  );
}

function Workflows({ onPick }: { onPick: (t: ChatTarget) => void }) {
  const list = useQuery({ queryKey: QK.workflows(), queryFn: workflowsApi.list });
  if (list.isLoading) return <Loading what="workflows" />;
  if (list.isError) return <Failed error={list.error} onRetry={() => void list.refetch()} />;
  const active = (list.data?.workflows ?? []).filter((w) => !w.archived);
  return (
    <>
      <CommandEmpty>
        {active.length ? "No workflow matches." : "This workspace has no workflows yet."}
      </CommandEmpty>
      <CommandGroup>
        {active.map((w) => {
          const fields = resolveFields(w);
          const files = fields.filter((f) => f.control === "file").length;
          return (
            <CommandItem
              key={w.name}
              value={w.name}
              keywords={[humanise(w.name), w.description ?? ""]}
              onSelect={() => onPick({ kind: "workflow", id: w.name, name: humanise(w.name) })}
              className="cursor-pointer items-start gap-3 rounded-lg px-3 py-2.5"
            >
              <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-cyan/30 bg-cyan/12 text-cyan">
                <GitBranch className="size-4" />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium text-foreground">
                  {humanise(w.name)}
                </span>
                {w.description ? (
                  <span className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">
                    {w.description}
                  </span>
                ) : null}
                <span className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                  <span>
                    {w.steps.length} step{w.steps.length === 1 ? "" : "s"} · {fields.length} input
                    {fields.length === 1 ? "" : "s"}
                  </span>
                  {files ? (
                    <span className="inline-flex items-center gap-1">
                      <FileUp className="size-3" /> needs a file
                    </span>
                  ) : null}
                  <DeployBadge workflow={w} />
                  <ReadinessBadge workflow={w} />
                </span>
              </span>
            </CommandItem>
          );
        })}
      </CommandGroup>
    </>
  );
}

export function TargetPicker({
  kind,
  onClose,
  onPick,
}: {
  /** What to choose; null while closed. */
  kind: ChatTarget["kind"] | null;
  onClose: () => void;
  onPick: (target: ChatTarget) => void;
}) {
  const agent = kind === "agent";
  const pick = (t: ChatTarget) => {
    onClose();
    onPick(t);
  };
  return (
    <Dialog open={kind !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="gap-0 overflow-hidden p-0 sm:max-w-xl">
        <div className="px-5 pt-5 pb-3">
          <DialogTitle className="text-base">
            {agent ? "Chat with an agent" : "Run a workflow"}
          </DialogTitle>
          <DialogDescription className="mt-1 text-xs">
            {agent
              ? "Your next messages go to this agent, with its own model, tools and knowledge."
              : "The chat asks for what the workflow needs, then runs it here."}
          </DialogDescription>
        </div>
        <Command className="bg-transparent">
          <CommandInput placeholder={agent ? "Search agents…" : "Search workflows…"} />
          <CommandList className="custom-scrollbar max-h-[min(24rem,55vh)] p-1.5">
            {kind === "agent" ? <Agents onPick={pick} /> : null}
            {kind === "workflow" ? <Workflows onPick={pick} /> : null}
          </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
