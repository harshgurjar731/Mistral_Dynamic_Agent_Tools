import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { ChevronDown, Cloud, CloudOff, Cpu, HardDrive, Loader2 } from "lucide-react";
import { agentsApi, QK } from "@/api";
import { errorMessage } from "@/api/client";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Agent, AgentServeMode, AgentServingStatus } from "@/types";
import { cn } from "@/lib/utils";

const MODE_LABEL: Record<string, string> = {
  mistral: "Served on Mistral",
  backend: "Served · Agents SDK",
  sdk_worker: "Served · SDK worker",
};

const MODE_HINT: Record<string, string> = {
  mistral: "Hosted on Mistral (/v1/agents). Chats keep their history if you unserve it.",
  backend: "Served by the Agents SDK inside this backend.",
  sdk_worker: "Served by its own Agents SDK worker process, registered in the workspace.",
};

/** The agent's model as people choose it: provider prefix for non-Mistral models. */
export function agentModelLabel(agent: Pick<Agent, "model" | "provider">): string {
  const provider = agent.provider ?? "mistral";
  return provider !== "mistral" && !agent.model.includes(":")
    ? `${provider}:${agent.model}`
    : agent.model;
}

/**
 * Where an agent runs, as a small badge. `served === false` means designed here
 * and running locally from its stored definition. Agents made on Mistral (no
 * flag) are served.
 */
export function ServedBadge({
  agent,
  size = "xs",
}: {
  agent: Pick<Agent, "served" | "serve_mode">;
  size?: "xs" | "sm";
}) {
  const served = agent.served !== false;
  const mode = agent.serve_mode || (served ? "mistral" : "");
  const text = served ? (MODE_LABEL[mode] ?? "Served") : "Local";
  return (
    <span
      title={
        served
          ? (MODE_HINT[mode] ?? "Served")
          : "Designed here, not served: runs locally from its definition"
      }
      className={cn(
        "inline-flex items-center gap-1 rounded-md border font-medium",
        size === "xs" ? "px-1.5 py-0.5 text-[10px]" : "rounded-lg px-2 py-1 text-[10px]",
        served
          ? "border-emerald/25 bg-emerald/10 text-emerald"
          : "border-border/70 bg-background-elevated text-muted-foreground",
      )}
    >
      {served ? <Cloud className="size-2.5" /> : <HardDrive className="size-2.5" />}
      {text}
    </span>
  );
}

function serveChoices(
  status: AgentServingStatus,
): { mode: AgentServeMode; label: string; hint: string }[] {
  const mistralModel = (status.provider ?? "mistral") === "mistral";
  const choices: { mode: AgentServeMode; label: string; hint: string }[] = [];
  if (mistralModel) {
    choices.push({
      mode: "mistral",
      label: "On Mistral",
      hint: "Hosted agent, usable from Le Chat and the API",
    });
  }
  choices.push(
    { mode: "backend", label: "Agents SDK in this backend", hint: "Runs in the backend process" },
    {
      mode: "sdk_worker",
      label: "Agents SDK worker",
      hint: "Its own worker, registered in the workspace",
    },
  );
  return choices;
}

/**
 * Serve / unserve an agent. Agents are designed here and run locally until
 * someone serves them; unserving keeps the definition and its chats.
 */
export function AgentServingControl({ agentId, canEdit }: { agentId: string; canEdit: boolean }) {
  const qc = useQueryClient();
  const status = useQuery({
    queryKey: [...QK.agent(agentId), "serving"],
    queryFn: () => agentsApi.serving(agentId),
  });

  const refresh = (next: AgentServingStatus) => {
    qc.setQueryData([...QK.agent(agentId), "serving"], next);
    void qc.invalidateQueries({ queryKey: QK.agent(agentId) });
    void qc.invalidateQueries({ queryKey: QK.agents() });
  };

  const serve = useMutation({
    mutationFn: (mode?: AgentServeMode) => agentsApi.serve(agentId, mode),
    onSuccess: (next) => {
      toast.success(MODE_LABEL[next.serve_mode] ?? "Agent served");
      refresh(next);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const unserve = useMutation({
    mutationFn: () => agentsApi.unserve(agentId),
    onSuccess: (next) => {
      toast.success("Agent unserved. It runs locally; its chats keep their history.");
      refresh(next);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const s = status.data;
  if (!s) return null;
  const busy = serve.isPending || unserve.isPending;
  const badge = <ServedBadge agent={{ served: s.served, serve_mode: s.serve_mode }} size="sm" />;
  if (!canEdit) return badge;

  const choices = serveChoices(s);
  const preferred = s.default_serve_mode || choices[0]?.mode;

  return (
    <div className="flex items-center gap-1.5">
      {badge}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-1 rounded-lg border border-border/60 px-2 py-1 text-[11px] font-medium text-muted-foreground transition hover:border-primary/40 hover:text-foreground disabled:opacity-50"
          >
            {busy ? <Loader2 className="size-3 animate-spin" /> : <Cpu className="size-3" />}
            Serving
            <ChevronDown className="size-3" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-64">
          <DropdownMenuLabel className="text-[11px] font-medium text-muted-foreground">
            {s.served
              ? (MODE_HINT[s.serve_mode] ?? "Served")
              : "Not served: runs locally from its definition"}
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          {choices
            .filter((c) => c.mode !== s.serve_mode)
            .map((c) => (
              <DropdownMenuItem key={c.mode} onSelect={() => serve.mutate(c.mode)}>
                <Cloud className="mr-2 size-3.5" />
                <div className="flex flex-col">
                  <span className="text-xs">
                    {s.served ? "Move to: " : "Serve: "}
                    {c.label}
                    {c.mode === preferred && !s.served ? " (default)" : ""}
                  </span>
                  <span className="text-[10px] text-muted-foreground">{c.hint}</span>
                </div>
              </DropdownMenuItem>
            ))}
          {s.served && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                onSelect={() => unserve.mutate()}
                className="text-red focus:text-red"
              >
                <CloudOff className="mr-2 size-3.5" />
                <div className="flex flex-col">
                  <span className="text-xs">Unserve</span>
                  <span className="text-[10px] text-muted-foreground">
                    Keeps the definition; runs locally from now on
                  </span>
                </div>
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

/**
 * "Serve now" when creating an agent. Off by default: the agent is designed
 * here and runs locally until someone serves it. Only Mistral models can be
 * served on create (another provider's agent is served from its page).
 */
export function ServeNowToggle({
  model,
  checked,
  onChange,
}: {
  model: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const external = model.includes(":");
  return (
    <label
      className={cn(
        "flex items-start gap-2 rounded-lg border border-border/60 px-3 py-2 text-xs",
        external ? "opacity-60" : "cursor-pointer",
      )}
    >
      <input
        type="checkbox"
        className="mt-0.5 accent-primary"
        checked={checked && !external}
        disabled={external}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="flex flex-col">
        <span className="font-medium text-foreground">Serve on Mistral now</span>
        <span className="text-[11px] text-muted-foreground">
          {external
            ? "Another provider's model: it runs locally; serve it on the Agents SDK from its page."
            : "Off: designed here and runs locally until you serve it. A workflow asks when you publish."}
        </span>
      </span>
    </label>
  );
}
