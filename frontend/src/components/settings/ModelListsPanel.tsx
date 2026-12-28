import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  CircleCheck,
  List,
  Loader2,
  RefreshCw,
  Wand2,
} from "lucide-react";
import { errorMessage, QK, settingsApi } from "@/api";
import type {
  CatalogMeta,
  ModelChange,
  ModelMatch,
  RefreshReport,
  SettingItem,
  SettingsWorkspace,
} from "@/api/settings";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "@/lib/notify";
import { cn } from "@/lib/utils";
import { ModelCatalogBrowser } from "./ModelPanels";
import { formatWhen, listNames, modelProblems } from "./settingsModel";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const names = (v: string | string[] | undefined) => (Array.isArray(v) ? v.join(", ") : (v ?? ""));

/**
 * The models each key can use — the platform's and every workspace's own — and
 * whether the model settings fit them. Refreshing reads them from Mistral;
 * matching gives every setting that does not fit a model from the list.
 */
export function ModelListsPanel({
  platform,
  lists,
  items,
  workspaces,
  picked,
  canEdit,
  unsaved,
}: {
  platform: CatalogMeta;
  lists: CatalogMeta[];
  /** Every setting as the server sent it, not as seen from the picked workspaces. */
  items: SettingItem[];
  workspaces: SettingsWorkspace[];
  picked: SettingsWorkspace[];
  canEdit: boolean;
  /** The page has edits that are not saved yet. */
  unsaved: boolean;
}) {
  const qc = useQueryClient();
  const [browsing, setBrowsing] = useState<{ id: string | null; name: string } | null>(null);
  const [match, setMatch] = useState<ModelMatch | null>(null);
  const [report, setReport] = useState<RefreshReport | null>(null);
  const changed = () => qc.invalidateQueries({ queryKey: QK.settings() });
  const onError = (e: unknown) => toast.error(errorMessage(e));
  const scope = picked.length ? picked.map((w) => w.id) : undefined;

  const refresh = useMutation({
    mutationFn: (ids: string[] | undefined) => settingsApi.refreshModels(ids),
    onSuccess: ({ report }) => {
      setReport(report);
      const failed = report.lists.filter((l) => l.error);
      if (failed.length)
        toast.error(`The list of ${listNames(failed.map((l) => l.name))} could not be read`);
      else toast.success(report.lists.length === 1 ? "Model list read" : "Model lists read");
      changed();
    },
    onError: (e) => {
      onError(e);
      changed(); // the failure is recorded on the list
    },
  });
  const findMatches = useMutation({
    mutationFn: () => settingsApi.matchModels({ workspace_ids: scope ?? null }),
    onSuccess: setMatch,
    onError,
  });
  const applyMatches = useMutation({
    mutationFn: () => settingsApi.matchModels({ workspace_ids: scope ?? null, apply: true }),
    onSuccess: (res) => {
      const saved = res.changes.length - res.failed.length;
      if (res.failed.length)
        toast.error(`${plural(res.failed.length, "model setting")} could not be saved`, {
          description: res.failed[0]?.error,
        });
      if (saved) toast.success(`Changed ${plural(saved, "model setting")}`);
      setMatch(null);
      setReport(null);
      changed();
    },
    onError,
  });
  const busy = refresh.isPending || findMatches.isPending || applyMatches.isPending;

  const rows = [
    ...(canEdit && !picked.length ? [{ id: null, name: "Platform", meta: platform }] : []),
    ...(picked.length ? picked : workspaces).map((w) => ({
      id: w.id,
      name: w.name,
      meta: lists.find((l) => l.workspace_id === w.id) ?? platform,
    })),
  ].map((r) => ({ ...r, problems: modelProblems(items, r.id).length }));
  const problems = rows.reduce((n, r) => n + r.problems, 0);

  return (
    <section
      id="model-lists"
      className="overflow-hidden rounded-2xl border border-border/60 backdrop-blur-md"
      style={{ background: "var(--surface)" }}
    >
      <header className="flex flex-wrap items-start gap-3 border-b border-border/40 px-5 py-4">
        <List className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1 basis-64">
          <h3 className="text-sm font-semibold text-foreground">Available models</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {canEdit
              ? "Read from Mistral with each workspace's own key. The choices below come from these lists."
              : "Read from Mistral with your workspace's key."}
          </p>
        </div>
        {canEdit ? (
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => refresh.mutate(scope)}
            >
              <RefreshCw className={cn("size-3.5", refresh.isPending && "animate-spin")} />
              {rows.length > 1 ? "Refresh all" : "Refresh"}
            </Button>
            <Button
              size="sm"
              variant={problems ? "default" : "outline"}
              disabled={busy || unsaved || !problems}
              title={
                unsaved
                  ? "Save or discard your changes first"
                  : problems
                    ? "Choose a model from its list for every setting that needs one"
                    : "Every model setting already fits its list"
              }
              onClick={() => findMatches.mutate()}
            >
              {findMatches.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Wand2 className="size-3.5" />
              )}
              Match settings to lists
            </Button>
          </div>
        ) : null}
      </header>

      <ul className="divide-y divide-border/40">
        {rows.map(({ id, name, meta, problems }) => (
          <li
            key={id ?? "platform"}
            className="grid items-center gap-x-6 gap-y-2 px-5 py-3 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_minmax(0,1.3fr)_9rem]"
          >
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-foreground">{name}</p>
              <p className="text-xs text-muted-foreground">
                {id === null
                  ? "MISTRAL_API_KEY"
                  : meta.own
                    ? "Its own key"
                    : canEdit
                      ? "The platform's list"
                      : "Shared list"}
              </p>
            </div>
            <div className="text-xs">
              <p className="text-foreground">
                {meta.model_count ? plural(meta.model_count, "model") : "No models read"}
              </p>
              <p className="text-muted-foreground">Read {formatWhen(meta.fetched_at)}</p>
            </div>
            <p
              className={cn(
                "flex items-start gap-1.5 text-xs",
                meta.error ? "text-red" : problems ? "text-amber" : "text-muted-foreground",
              )}
            >
              {meta.error || problems ? (
                <AlertTriangle className="mt-px size-3.5 shrink-0" />
              ) : meta.model_count ? (
                <CircleCheck className="mt-px size-3.5 shrink-0 text-emerald" />
              ) : null}
              <span className="min-w-0 break-words">
                {meta.error
                  ? `Last refresh failed: ${meta.error}`
                  : problems
                    ? `${plural(problems, "setting")} ${problems === 1 ? "needs" : "need"} another model`
                    : meta.model_count
                      ? "Every model setting fits"
                      : ""}
              </span>
            </p>
            <div className="flex gap-1 md:justify-end">
              <Button
                variant="ghost"
                size="sm"
                disabled={!meta.model_count}
                onClick={() => setBrowsing({ id, name })}
              >
                View models
              </Button>
              {canEdit && id && rows.length > 1 ? (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  aria-label={`Refresh the models of ${name}`}
                  onClick={() => refresh.mutate([id])}
                >
                  <RefreshCw className="size-3.5" />
                </Button>
              ) : rows.length > 1 ? (
                <span className="hidden w-10 md:block" />
              ) : null}
            </div>
          </li>
        ))}
      </ul>

      {report ? <RefreshResult report={report} onClose={() => setReport(null)} /> : null}

      <BrowseDialog list={browsing} onClose={() => setBrowsing(null)} />

      <Dialog open={match != null} onOpenChange={(open) => !open && setMatch(null)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Match settings to lists</DialogTitle>
            <DialogDescription>
              Each setting gets the closest model its key can use. Settings that already work stay
              as they are.
            </DialogDescription>
          </DialogHeader>
          <div className="max-h-[55vh] space-y-5 overflow-y-auto pr-1">
            {match?.changes.length ? (
              <ChangeList changes={match.changes} />
            ) : (
              <p className="text-sm text-muted-foreground">There is nothing to change.</p>
            )}
            {match?.unmatched.length ? (
              <div>
                <p className="text-sm font-medium text-amber">Needs your choice</p>
                <ul className="mt-2 space-y-2 text-xs">
                  {match.unmatched.map((u) => (
                    <li key={`${u.workspace_id ?? ""}:${u.target}:${u.key}`}>
                      <p className="text-foreground">
                        {u.workspace_name ? `${u.workspace_name}, ` : ""}
                        {u.label}: <span className="font-mono">{names(u.from)}</span>
                      </p>
                      <p className="text-muted-foreground">
                        {u.message}. {u.reason}.
                      </p>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setMatch(null)}>
              Cancel
            </Button>
            <Button
              size="sm"
              disabled={!match?.changes.length || applyMatches.isPending}
              onClick={() => applyMatches.mutate()}
            >
              {applyMatches.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Change {plural(match?.changes.length ?? 0, "setting")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}

/** Changes by scope: which setting goes from which model to which. */
function ChangeList({ changes }: { changes: ModelChange[] }) {
  const scopes = new Map<string, ModelChange[]>();
  for (const c of changes) {
    const name = c.workspace_name ?? "Platform";
    scopes.set(name, [...(scopes.get(name) ?? []), c]);
  }
  return (
    <>
      {[...scopes].map(([name, rows]) => (
        <div key={name}>
          <p className="text-sm font-medium text-foreground">{name}</p>
          <ul className="mt-1.5 divide-y divide-border/40 text-xs">
            {rows.map((c) => (
              <li
                key={`${c.target}:${c.key}`}
                className="py-2"
                title={`${c.message}. ${c.reason}.`}
              >
                <p className="text-foreground">{c.label}</p>
                <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 font-mono text-[11px] break-all">
                  <span className="text-muted-foreground">{names(c.from)}</span>
                  <ArrowRight className="size-3 shrink-0 text-muted-foreground" aria-label="to" />
                  <span className="text-foreground">{names(c.model)}</span>
                </p>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </>
  );
}

/** What a refresh found: new and removed models, and settings changed because of them. */
function RefreshResult({ report, onClose }: { report: RefreshReport; onClose: () => void }) {
  const moved = report.lists.filter((l) => !l.shared && (l.added.length || l.removed.length));
  if (!moved.length && !report.upgraded.length) return null;
  return (
    <div className="space-y-3 border-t border-border/40 bg-background-elevated/40 px-5 py-4 text-xs">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-foreground">What changed</p>
        <Button variant="ghost" size="sm" onClick={onClose}>
          Dismiss
        </Button>
      </div>
      {moved.map((l) => (
        <div key={l.workspace_id ?? "platform"} className="text-muted-foreground">
          <p className="text-foreground">{l.name}</p>
          {l.added.length ? <p>New: {l.added.join(", ")}</p> : null}
          {l.removed.length ? <p>No longer available: {l.removed.join(", ")}</p> : null}
        </div>
      ))}
      {report.upgraded.length ? (
        <div>
          <p className="mb-2 text-muted-foreground">
            {plural(report.upgraded.length, "setting")} got another model, because the one{" "}
            {report.upgraded.length === 1 ? "it" : "they"} had cannot be used:
          </p>
          <ChangeList changes={report.upgraded} />
        </div>
      ) : null}
    </div>
  );
}

function BrowseDialog({
  list,
  onClose,
}: {
  list: { id: string | null; name: string } | null;
  onClose: () => void;
}) {
  const q = useQuery({
    queryKey: QK.modelCatalog(list?.id),
    queryFn: () => settingsApi.catalog(list?.id),
    enabled: list != null,
  });
  return (
    <Dialog open={list != null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <DialogTitle>Models: {list?.name}</DialogTitle>
          <DialogDescription>
            {q.data?.source ?? "What this key can use on Mistral."}
          </DialogDescription>
        </DialogHeader>
        {q.isError ? (
          <p className="text-sm text-red">{errorMessage(q.error)}</p>
        ) : q.data ? (
          <ModelCatalogBrowser models={q.data.models} />
        ) : (
          <Loader2 className="mx-auto my-10 size-5 animate-spin text-muted-foreground" />
        )}
      </DialogContent>
    </Dialog>
  );
}
