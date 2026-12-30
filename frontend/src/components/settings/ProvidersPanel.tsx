import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, Pencil, Plug, Plus, RefreshCw, Trash2 } from "lucide-react";
import { agentsApi, errorMessage, QK } from "@/api";
import { type ModelProvider, modelProvidersApi } from "@/api/modelProviders";
import type { SettingsWorkspace } from "@/api/settings";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";

import { toast } from "@/lib/notify";
import { useAllowed } from "@/lib/policy";
import { cn } from "@/lib/utils";
import { ProviderDialog } from "./ProviderDialog";
import { formatWhen, listNames } from "./settingsModel";

const VAULT_NAMES: Record<string, string> = { openai: "OpenAI", anthropic: "Anthropic" };
const SHOWN = 8;

/** The connected providers: their models, who gets them, and whether they work. */
export function ProvidersPanel({
  canEdit,
  picked,
}: {
  canEdit: boolean;
  picked: SettingsWorkspace[];
}) {
  const allowed = useAllowed();
  const [editing, setEditing] = useState<ModelProvider | "new" | null>(null);
  const [removing, setRemoving] = useState<ModelProvider | null>(null);
  const q = useQuery({ queryKey: QK.modelProviders(), queryFn: modelProvidersApi.list });
  // Keys kept in the workspace's own vault; an admin outside a workspace has none.
  const vault = useQuery({
    enabled: allowed("GET", "/api/agent-providers"),
    queryKey: QK.agentProviders(),
    queryFn: agentsApi.providers,
  });

  const rows = q.data?.providers ?? [];
  const workspaces = q.data?.workspaces ?? [];
  const inVault = (vault.data?.providers ?? []).filter(
    (p) => p.usable && VAULT_NAMES[p.provider] && !rows.some((r) => r.slug === p.provider),
  );
  if (!canEdit && !rows.length && !inVault.length) return null;

  return (
    <section
      id="model-providers"
      className="overflow-hidden rounded-2xl border border-border/60 backdrop-blur-md"
      style={{ background: "var(--surface)" }}
    >
      <header className="flex flex-wrap items-start gap-3 px-5 py-4">
        <Plug className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="text-sm font-semibold text-foreground">Models from other providers</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {canEdit
              ? "OpenAI, Anthropic, Google and others. Once added, their models appear in every model list of the workspaces you choose."
              : "Your workspace can use these beside its Mistral models."}
          </p>
        </div>
        {canEdit ? (
          <Button size="sm" disabled={!q.data} onClick={() => setEditing("new")}>
            <Plus className="size-3.5" />
            Add models
          </Button>
        ) : null}
      </header>

      {q.error ? (
        <p className="border-t border-border/40 px-5 py-3 text-xs text-red">
          {errorMessage(q.error)}
        </p>
      ) : null}
      {rows.length || inVault.length ? (
        <ul className="divide-y divide-border/40 border-t border-border/40">
          {rows.map((p) => (
            <ProviderRow
              key={p.id}
              provider={p}
              workspaces={workspaces}
              canEdit={canEdit}
              onEdit={() => setEditing(p)}
              onRemove={() => setRemoving(p)}
            />
          ))}
          {inVault.map((p) => (
            <li key={p.provider} className="px-5 py-3 text-xs text-muted-foreground">
              <span className="text-sm font-medium text-foreground">{VAULT_NAMES[p.provider]}</span>
              <p className="mt-0.5">
                Uses {p.secret} from this workspace&apos;s vault. Type{" "}
                <span className="font-mono">{p.provider}:model-name</span> in any model list.
              </p>
            </li>
          ))}
        </ul>
      ) : null}

      {editing && q.data ? (
        <ProviderDialog
          kinds={q.data.kinds}
          provider={editing === "new" ? null : editing}
          workspaces={workspaces}
          startWith={picked.map((w) => w.id)}
          approvalRule={q.data.approval_rule}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {removing ? <RemoveDialog provider={removing} onClose={() => setRemoving(null)} /> : null}
    </section>
  );
}

function ProviderRow({
  provider: p,
  workspaces,
  canEdit,
  onEdit,
  onRemove,
}: {
  provider: ModelProvider;
  workspaces: SettingsWorkspace[];
  canEdit: boolean;
  onEdit: () => void;
  onRemove: () => void;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const changed = () => qc.invalidateQueries({ queryKey: QK.settings() });
  const onError = (e: unknown) => {
    toast.error(errorMessage(e));
    void changed(); // a failed read is recorded on the row
  };
  const refresh = useMutation({
    mutationFn: () => modelProvidersApi.refresh(p.id),
    onSuccess: ({ missing, available }) => {
      if (missing.length) toast.error(`${p.name} no longer offers ${listNames(missing)}`);
      else
        toast.success(`${p.name}: details are up to date`, {
          description: available ? `${available} more can be added with Edit.` : undefined,
        });
      void changed();
    },
    onError,
  });
  const enable = useMutation({
    mutationFn: (enabled: boolean) => modelProvidersApi.update(p.id, { enabled }),
    onSuccess: () => void changed(),
    onError,
  });
  const approve = useMutation({
    mutationFn: () => modelProvidersApi.update(p.id, { approve_for_agents: true }),
    onSuccess: () => {
      toast.success(`Agents can use the models of ${p.name}`);
      void changed();
    },
    onError,
  });
  const unapproved = p.unapproved ?? [];
  const who = p.all_workspaces
    ? "All workspaces"
    : listNames(
        (p.workspace_ids ?? []).map((id) => workspaces.find((w) => w.id === id)?.name ?? id),
      ) || "No workspace";
  const models = open ? p.models : p.models.slice(0, SHOWN);

  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-56">
          <p className="text-sm font-medium text-foreground">
            {p.name}
            {p.name !== p.kind_name ? (
              <span className="ml-2 text-xs font-normal text-muted-foreground">{p.kind_name}</span>
            ) : null}
          </p>
          {canEdit ? (
            <p className="mt-0.5 text-xs text-muted-foreground">
              <span className="text-foreground">{who}</span>
              <span className="mx-1.5">·</span>
              {p.kind === "vertex"
                ? "VM service account"
                : p.has_key
                  ? `Key ${p.key_hint}`
                  : "No key"}
              <span className="mx-1.5">·</span>
              Read {formatWhen(p.checked_at ? Date.parse(p.checked_at) / 1000 : null)}
            </p>
          ) : null}
        </div>
        {canEdit ? (
          <div className="flex items-center gap-1">
            <label className="mr-2 flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
              <Switch
                checked={p.enabled}
                disabled={enable.isPending}
                onCheckedChange={(on) => enable.mutate(on)}
                aria-label={`${p.name} can be used`}
              />
              {p.enabled ? "On" : "Off"}
            </label>
            <Button variant="ghost" size="sm" onClick={onEdit}>
              <Pencil className="size-3.5" />
              Edit
            </Button>
            <Button
              variant="ghost"
              size="sm"
              disabled={refresh.isPending}
              title="Read the details of its models again"
              aria-label={`Refresh ${p.name}`}
              onClick={() => refresh.mutate()}
            >
              <RefreshCw className={cn("size-3.5", refresh.isPending && "animate-spin")} />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              title="Remove"
              aria-label={`Remove ${p.name}`}
              onClick={onRemove}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </div>
        ) : null}
      </div>
      <div className={cn("mt-2.5 flex flex-wrap gap-1.5", !p.enabled && "opacity-50")}>
        {models.map((m) => (
          <span
            key={m.id}
            title={m.name ?? undefined}
            className="max-w-full truncate rounded-md border border-border bg-secondary px-2 py-1 font-mono text-[11px] text-foreground"
          >
            {p.slug}:{m.id}
          </span>
        ))}
        {p.models.length > SHOWN ? (
          <button
            type="button"
            onClick={() => setOpen(!open)}
            className="px-1.5 py-1 text-xs text-muted-foreground hover:text-foreground"
          >
            {open ? "Show fewer" : `${p.models.length - SHOWN} more`}
          </button>
        ) : null}
      </div>
      {unapproved.length ? (
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-amber">
          <span className="flex min-w-0 items-start gap-1.5">
            <AlertTriangle className="mt-px size-3.5 shrink-0" />
            <span className="min-w-0 break-words">
              Agents can&apos;t use {listNames(unapproved)}: not on the approved models rule.
            </span>
          </span>
          <Button
            variant="outline"
            size="sm"
            className="h-7"
            disabled={approve.isPending}
            onClick={() => approve.mutate()}
          >
            Approve
          </Button>
        </div>
      ) : null}
      {p.error ? (
        <p className="mt-2 flex items-start gap-1.5 text-xs text-amber">
          <AlertTriangle className="mt-px size-3.5 shrink-0" />
          <span className="min-w-0 break-words">{p.error}</span>
        </p>
      ) : null}
    </li>
  );
}

/** Removing a provider, with what would stop working. */
function RemoveDialog({ provider, onClose }: { provider: ModelProvider; onClose: () => void }) {
  const qc = useQueryClient();
  const usage = useQuery({
    queryKey: [...QK.modelProviders(), provider.id, "usage"],
    queryFn: () => modelProvidersApi.usage(provider.id),
    staleTime: 0,
  });
  const remove = useMutation({
    mutationFn: () => modelProvidersApi.remove(provider.id),
    onSuccess: () => {
      toast.success(`Removed ${provider.name}`);
      void qc.invalidateQueries({ queryKey: QK.settings() });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const used = [
    ...(usage.data?.settings ?? []).map((u) => ({ ...u, what: u.setting })),
    ...(usage.data?.agents ?? []).map((u) => ({ ...u, what: `Agent ${u.agent}` })),
  ];
  return (
    <AlertDialog open onOpenChange={(open) => !open && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Remove {provider.name}?</AlertDialogTitle>
          <AlertDialogDescription>
            {used.length
              ? "These use its models and will fail until you choose another model for them:"
              : usage.isPending
                ? "Checking what uses its models…"
                : usage.error
                  ? `Could not check what uses its models: ${errorMessage(usage.error)}`
                  : "Nothing uses its models. Its saved key is deleted too."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {used.length ? (
          <ul className="max-h-56 space-y-1.5 overflow-y-auto text-xs">
            {used.map((u, i) => (
              <li key={i} className="flex flex-wrap justify-between gap-x-3">
                <span className="text-foreground">
                  {u.what}
                  <span className="text-muted-foreground"> in {u.workspace ?? "the platform"}</span>
                </span>
                <span className="font-mono text-muted-foreground">{u.model}</span>
              </li>
            ))}
          </ul>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={usage.isPending || remove.isPending}
            onClick={(e) => {
              e.preventDefault();
              remove.mutate();
            }}
          >
            {remove.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Remove
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
