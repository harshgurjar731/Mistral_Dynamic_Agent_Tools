import { useEffect, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { useModelConfig } from "@/lib/models";
import { rulesApi } from "@/api";
import type { AgentCreate } from "@/api/agents";
import type { GuardrailConfig, RuleRef } from "@/types";
import { RuleSelector } from "@/components/rules/RuleSelector";
import { GuardrailEditor } from "./GuardrailEditor";
import { ModelPicker } from "@/components/shared/ModelPicker";
import { ServeNowToggle, agentModelLabel } from "./AgentServing";
import {
  attachmentSummary,
  copiedAttachments,
  copiedRules,
  type AgentCopySource,
} from "@/lib/agentCopy";

const TIERS = [
  { value: "foundation", label: "Foundation" },
  { value: "domain", label: "Domain" },
  { value: "use_case", label: "Use Case" },
];

export function CreateAgentModal({
  open,
  onOpenChange,
  onCreate,
  isCreating,
  source = null,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  onCreate: (body: AgentCreate) => void;
  isCreating: boolean;
  /** Start from this agent: the form opens filled in, and what it does not show is kept. */
  source?: AgentCopySource | null;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const { choices: modelChoices, allModels, defaultAgentModel } = useModelConfig();
  const [model, setModel] = useState(defaultAgentModel);
  // Open on the configured default (it may arrive after the first render).
  useEffect(() => {
    if (open) setModel(defaultAgentModel);
  }, [open, defaultAgentModel]);
  const [tier, setTier] = useState("foundation");
  const [instructions, setInstructions] = useState("");
  const [temperature, setTemperature] = useState<number | null>(0.7);
  const [top_p, setTopP] = useState<number | null>(1.0);
  const [guardrails, setGuardrails] = useState<GuardrailConfig | null>(null);
  const [rules, setRules] = useState<RuleRef[]>([]);
  const [serveNow, setServeNow] = useState(false);

  // A copy opens with the source's own values.
  useEffect(() => {
    if (!open || !source) return;
    const a = source.agent;
    setName(`${a.name} (copy)`);
    setDescription(a.description ?? "");
    setModel(agentModelLabel(a));
    setTier(a.tier ?? "foundation");
    setInstructions(a.instructions ?? "");
    setTemperature(a.temperature ?? null);
    setTopP(a.top_p ?? null);
    setGuardrails(a.guardrails ?? null);
    setRules(copiedRules(source.rules));
  }, [open, source]);
  const kept = source ? attachmentSummary(source.agent) : null;

  const reset = () => {
    setRules([]);
    setServeNow(false);
    setName("");
    setDescription("");
    setModel(defaultAgentModel);
    setTier("foundation");
    setInstructions("");
    setTemperature(0.7);
    setTopP(1.0);
    setGuardrails(null);
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(v) => {
        onOpenChange(v);
        if (!v) reset();
      }}
    >
      <DialogContent className="bg-background-elevated text-foreground sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{source ? "Copy an agent" : "Create New Agent"}</DialogTitle>
        </DialogHeader>
        <div className="custom-scrollbar -mx-1 max-h-[70vh] space-y-3 overflow-y-auto px-1">
          {source ? (
            <p className="rounded-lg border border-emerald/25 bg-emerald/10 px-3 py-2 text-xs text-foreground">
              Based on <span className="font-medium">{source.agent.name}</span>
              {kept ? `, with its ${kept}` : ""}. The original does not change.
              {source.rules === null
                ? " Its optional rules could not be read, so choose them again below."
                : ""}
            </p>
          ) : null}
          <div>
            <label className="text-xs font-medium text-muted-foreground">Name</label>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Code Reviewer"
              className="mt-1 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </div>
          <div>
            <label className="text-xs font-medium text-muted-foreground">Description</label>
            <input
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Brief description of the agent's purpose"
              className="mt-1 w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="text-xs font-medium text-muted-foreground">Model</label>
              <ModelPicker
                value={model}
                onChange={setModel}
                models={allModels}
                pinned={modelChoices}
                capability="function_calling"
                className="mt-1"
              />
            </div>
            <div>
              <label className="text-xs font-medium text-muted-foreground">Tier</label>
              <Select value={tier} onValueChange={setTier}>
                <SelectTrigger className="mt-1 bg-background text-foreground">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TIERS.map((t) => (
                    <SelectItem key={t.value} value={t.value}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <div className="flex items-center justify-between">
                <label className="text-xs font-medium text-muted-foreground">Temperature</label>
                <span className="font-mono text-xs text-muted-foreground">
                  {temperature ?? (source ? "model default" : 0.7)}
                </span>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={temperature ?? 0.7}
                onChange={(e) => setTemperature(parseFloat(e.target.value))}
                className="mt-1 w-full accent-primary"
              />
            </div>
            <div>
              <div className="flex items-center justify-between">
                <label className="text-xs font-medium text-muted-foreground">Top P</label>
                <span className="font-mono text-xs text-muted-foreground">
                  {top_p ?? (source ? "model default" : 1.0)}
                </span>
              </div>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={top_p ?? 1.0}
                onChange={(e) => setTopP(parseFloat(e.target.value))}
                className="mt-1 w-full accent-primary"
              />
            </div>
          </div>

          <div>
            <label className="text-xs font-medium text-muted-foreground">System Instructions</label>
            <textarea
              value={instructions}
              onChange={(e) => setInstructions(e.target.value)}
              placeholder="You are a helpful assistant that…"
              rows={3}
              className="custom-scrollbar mt-1 w-full resize-none rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </div>

          <ServeNowToggle model={model} checked={serveNow} onChange={setServeNow} />

          <div className="rounded-xl border border-border bg-background/50 p-3">
            <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              Safety Guardrails (Mistral Moderation)
            </h4>
            <GuardrailEditor value={guardrails} onChange={setGuardrails} />
          </div>

          <div className="rounded-xl border border-border bg-background/50 p-3">
            <h4 className="mb-1 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              Rules
            </h4>
            <p className="mb-3 text-[11px] text-muted-foreground">
              Always-on rules apply to every agent. Add optional rules, or let the AI suggest the
              ones that fit what this agent does.
            </p>
            <RuleSelector
              scope="agent"
              value={rules}
              onChange={setRules}
              suggestHint={
                name.trim() && instructions.trim() ? undefined : "Add a name and instructions first"
              }
              onSuggest={async () =>
                (
                  await rulesApi.suggest({
                    scope: "agent",
                    name,
                    description,
                    instructions,
                    tier,
                    model,
                  })
                ).selected
              }
            />
          </div>
        </div>
        <DialogFooter>
          <button
            type="button"
            onClick={() => onOpenChange(false)}
            className="rounded-xl border border-border px-4 py-2 text-sm font-medium text-foreground transition hover:bg-surface-hover"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={!name.trim() || isCreating}
            onClick={() =>
              onCreate({
                ...(source ? copiedAttachments(source.agent) : {}),
                name: name.trim(),
                model,
                tier,
                instructions,
                description,
                // A copy keeps "model default" where its source has no value.
                temperature: source ? temperature : (temperature ?? 0.7),
                top_p: source ? top_p : (top_p ?? 1.0),
                guardrails: guardrails || undefined,
                rules,
                ...(serveNow && !model.includes(":") ? { serve: true } : {}),
              })
            }
            className="rounded-xl bg-gradient-brand px-4 py-2 text-sm font-medium text-primary-foreground transition hover:opacity-90 disabled:opacity-50"
          >
            {isCreating ? "Creating…" : "Create"}
          </button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
