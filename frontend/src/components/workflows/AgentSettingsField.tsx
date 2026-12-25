/**
 * The model and guardrails of an agent step's agent, editable in the builder.
 *
 * They belong to the agent, not to the step: they have their own Save, which
 * writes the agent (PATCH /api/agents/{id}), and the change reaches every
 * workflow that uses it. Everything else about the agent is on its own page.
 */
import { useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, Loader2, Save, TriangleAlert } from "lucide-react";
import { agentsApi, errorMessage, QK } from "@/api";
import type { AgentPatch } from "@/api/agents";
import type { Agent, GuardrailConfig } from "@/types";
import { GuardrailEditor } from "@/components/agents/GuardrailEditor";
import { ModelCapabilities, ModelPicker, modelSupports } from "@/components/shared/ModelPicker";
import { Button } from "@/components/ui/button";
import { useModelConfig } from "@/lib/models";
import { toast } from "@/lib/notify";
import { EditGuard, useAllowed } from "@/lib/policy";

/** Give it `key={agentId}`: another agent starts from its own saved values. */
export function AgentSettingsField({ agentId }: { agentId: string }) {
  const query = useQuery({
    queryKey: QK.agent(agentId),
    queryFn: () => agentsApi.get(agentId),
    retry: 1,
  });

  if (query.isLoading) {
    return (
      <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Loader2 className="size-3 animate-spin" /> Loading the agent's settings…
      </p>
    );
  }
  if (!query.data) {
    return (
      <p className="text-xs text-amber">
        This agent's settings could not be loaded: {errorMessage(query.error)}. If it was deleted,
        choose another agent above.
      </p>
    );
  }
  return <AgentSettingsForm agent={query.data} />;
}

function AgentSettingsForm({ agent }: { agent: Agent }) {
  const qc = useQueryClient();
  const canEdit = useAllowed()("PATCH", `/api/agents/${agent.id}`);
  const { choices, allModels } = useModelConfig();

  const savedGuardrails = agent.guardrails ?? null;
  const [model, setModel] = useState(agent.model);
  const [guardrails, setGuardrails] = useState<GuardrailConfig | null>(savedGuardrails);
  useEffect(() => {
    setModel(agent.model);
    setGuardrails(agent.guardrails ?? null);
  }, [agent]);

  // The builder's Details window sits above the page's popovers, and the canvas can be
  // full screen: the model list has to open inside the window to be reachable.
  const [section, setSection] = useState<HTMLElement | null>(null);
  const dialog = section?.closest<HTMLElement>('[role="dialog"]') ?? null;

  const modelChanged = model !== agent.model;
  const guardrailsChanged = JSON.stringify(guardrails) !== JSON.stringify(savedGuardrails);
  const dirty = modelChanged || guardrailsChanged;

  const save = useMutation({
    mutationFn: () => {
      const patch: AgentPatch = {};
      if (modelChanged) patch.model = model;
      if (guardrailsChanged) {
        patch.guardrails = guardrails;
        if (agent.more_guardrails) patch.more_guardrails = agent.more_guardrails;
      }
      return agentsApi.update(agent.id, patch);
    },
    onSuccess: () => {
      toast.success(`Agent "${agent.name}" updated`);
      void qc.invalidateQueries({ queryKey: QK.agent(agent.id) });
      void qc.invalidateQueries({ queryKey: QK.agents() });
      void qc.invalidateQueries({ queryKey: QK.builderCatalog() });
    },
    onError: (err) => toast.error(errorMessage(err)),
  });

  const toolCount = agent.tools?.length ?? 0;
  const warnings =
    toolCount && !modelSupports(allModels, model, "function_calling")
      ? [`${model} has no tool use, so this agent's tools would not be called.`]
      : [];

  return (
    <section
      ref={setSection}
      aria-label="Agent settings"
      className="space-y-3 rounded-lg border border-border bg-background/40 p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <h3 className="eyebrow">Agent settings</h3>
        <Button asChild type="button" size="sm" variant="ghost" className="h-7 text-[11px]">
          <Link to="/agents/$id" params={{ id: agent.id }} target="_blank">
            All settings <ExternalLink className="size-3" />
          </Link>
        </Button>
      </div>
      <p className="flex items-start gap-1.5 text-[11px] text-amber">
        <TriangleAlert className="mt-0.5 size-3 shrink-0" />
        <span>
          These belong to the agent, so a change affects every workflow that uses it. Save them
          here; saving the workflow does not.
        </span>
      </p>

      <EditGuard allowed={canEdit} what="this agent" className="space-y-3">
        <div>
          <span className="eyebrow mb-1.5 block">Model</span>
          <ModelPicker
            value={model}
            onChange={setModel}
            models={allModels}
            pinned={choices}
            capability="function_calling"
            allowListOnly
            container={dialog}
          />
          <ModelCapabilities
            model={model}
            models={allModels}
            warnings={warnings}
            className="mt-2"
          />
        </div>

        <GuardrailEditor value={guardrails} onChange={setGuardrails} />

        {canEdit ? (
          <div className="flex items-center justify-end gap-2">
            {dirty ? (
              <>
                <span className="mr-auto text-[11px] text-amber">Not saved yet</span>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={save.isPending}
                  onClick={() => {
                    setModel(agent.model);
                    setGuardrails(savedGuardrails);
                  }}
                >
                  Reset
                </Button>
              </>
            ) : save.isSuccess ? (
              <span className="mr-auto text-[11px] text-emerald">Saved to the agent</span>
            ) : null}
            <Button
              type="button"
              size="sm"
              disabled={!dirty || save.isPending}
              onClick={() => save.mutate()}
            >
              {save.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              Save agent
            </Button>
          </div>
        ) : null}
      </EditGuard>
    </section>
  );
}
