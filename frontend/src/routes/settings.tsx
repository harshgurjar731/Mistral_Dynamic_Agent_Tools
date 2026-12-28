import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { z } from "zod";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  KeyRound,
  Loader2,
  Save,
  Search,
  Server,
  X,
} from "lucide-react";
import { toast } from "@/lib/notify";
import { agentsApi, errorMessage, QK, settingsApi } from "@/api";
import type {
  SettingItem,
  SettingsChanges,
  SettingsSection,
  SettingTarget,
  SettingValue,
} from "@/api/settings";
import { ErrorState } from "@/components/ui/ErrorState";
import { CardGridSkeleton } from "@/components/ui/Skeletons";
import { Button } from "@/components/ui/button";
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
import {
  CATEGORIES,
  CATEGORY_GROUPS,
  categoryOf,
  type CategoryId,
} from "@/components/settings/categories";
import { CleanupPanel } from "@/components/settings/CleanupPanel";
import { ConfigurationPanel } from "@/components/settings/ConfigurationPanel";
import { ModelListsPanel } from "@/components/settings/ModelListsPanel";
import { ModelProvidersList } from "@/components/settings/ModelPanels";
import { ProcessTemplatesPanel } from "@/components/settings/ProcessTemplatesPanel";
import { SectionCard } from "@/components/settings/SectionCard";
import { SettingsHome } from "@/components/settings/SettingsHome";
import type { Confirm } from "@/components/settings/SettingsVersions";
import { ToolSafetyPanel } from "@/components/settings/ToolSafetyPanel";
import { VaultPanel } from "@/components/settings/VaultPanel";
import {
  LevelChip,
  LevelFilterButtons,
  SettingsScopeBar,
} from "@/components/settings/SettingsScopeBar";
import {
  draftKey,
  indexCatalog,
  inEveryList,
  inScope,
  isCustom,
  levelOf,
  listNames,
  matchesQuery,
  sameValue,
  type LevelFilter,
} from "@/components/settings/settingsModel";
import { Checkbox } from "@/components/ui/checkbox";
import { cn } from "@/lib/utils";
import { LivePercent } from "@/components/activity/LiveProgress";
import { EditGuard, useAllowed, usePolicy, ViewOnlyNote } from "@/lib/policy";

const searchSchema = z.object({
  /** Open on this category — e.g. "process" from the Processes page. */
  category: z.string().optional(),
  /** Process knowledge: the industry, domain or process whose template to show. */
  scope: z.string().optional(),
  /** Vault: the entry to show, or a name to add (from a prerequisite's action). */
  secret: z.string().optional(),
  create: z.string().optional(),
  /** Open on this workspace's values (admins). */
  workspace: z.string().optional(),
});

export const Route = createFileRoute("/settings")({
  validateSearch: searchSchema,
  head: () => ({
    meta: [
      { title: "Settings — Agentic AI Design Patterns" },
      {
        name: "description",
        content:
          "Every model and configuration value of the platform, the Tool Service and the interface.",
      },
    ],
  }),
  component: SettingsPage,
});

/** Categories whose own panel (not a list of settings) holds data every workspace shares. */
const SHARED_PANELS: Partial<Record<CategoryId, string>> = {
  safety: "Every workspace follows the same tool safety rules.",
  cleanup: "It deletes the data of every workspace.",
};

type ResetBody = { target?: SettingTarget; section?: string; keys?: string[] };

function SettingsPage() {
  const allowed = useAllowed();
  // Platform settings are changed by platform admins only (the API agrees).
  const canEdit = allowed("PUT", "/api/settings");
  const qc = useQueryClient();
  const settingsQ = useQuery({ queryKey: QK.settings(), queryFn: settingsApi.get });

  const search = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  // The page is in the address, so Back, a reload and a shared link keep it.
  const category = categoryOf(search.category) ?? "overview";
  const openCategory = (id: CategoryId) => {
    setQuery("");
    void navigate({ search: { category: id } });
    window.scrollTo({ top: 0 });
  };
  const [query, setQuery] = useState("");
  const [draft, setDraft] = useState<Record<string, SettingValue>>({});
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const [level, setLevel] = useState<LevelFilter>("all");
  /** Workspaces to show and change; empty means the platform's values, for all. */
  const [wanted, setWanted] = useState<string[]>(() =>
    search.workspace ? [search.workspace] : [],
  );
  const [replaceOwn, setReplaceOwn] = useState(true);
  const searchRef = useRef<HTMLInputElement>(null);

  // "/" focuses search, Escape clears it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest("input, textarea, [contenteditable]");
      if (e.key === "/" && !typing) {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const workspaces = useMemo(() => settingsQ.data?.workspaces ?? [], [settingsQ.data]);
  // Without edit rights the page shows the one workspace the server names.
  const picked = useMemo(
    () => (canEdit ? workspaces.filter((w) => wanted.includes(w.id)) : workspaces),
    [canEdit, workspaces, wanted],
  );
  // The models every picked workspace can use; for the platform, its own list.
  const lists = useQueries({
    queries: (picked.length ? picked.map((w) => w.id) : [null]).map((id) => ({
      queryKey: QK.modelCatalog(id),
      queryFn: () => settingsApi.catalog(id),
    })),
    combine: (results) => results.map((r) => r.data?.models ?? []),
  });
  const models = useMemo(() => inEveryList(lists), [lists]);
  const catalog = useMemo(() => indexCatalog(models), [models]);
  const sections = useMemo(
    () =>
      (settingsQ.data?.sections ?? []).map((s) => ({
        ...s,
        settings: s.settings.map((i) => inScope(i, picked)),
      })),
    [settingsQ.data, picked],
  );
  const items = useMemo(() => sections.flatMap((s) => s.settings), [sections]);
  const byKey = useMemo(() => new Map(items.map((i) => [draftKey(i), i])), [items]);

  const valueOf = (item: SettingItem): SettingValue => {
    const k = draftKey(item);
    return k in draft ? (draft[k] ?? null) : item.value;
  };
  const dirtyKeys = Object.keys(draft).filter((k) => {
    const item = byKey.get(k);
    return item?.editable && (item.mixed || !sameValue(draft[k] ?? null, item.value));
  });
  /** Saving for everyone: the workspaces with their own value of a changed setting. */
  const conflicts = picked.length
    ? []
    : workspaces.filter((w) =>
        dirtyKeys.some((k) => w.id in (byKey.get(k)?.workspace_values ?? {})),
      );
  const dirtySet = new Set(dirtyKeys);
  const setValue = (item: SettingItem, v: SettingValue) =>
    setDraft((d) => ({ ...d, [draftKey(item)]: v }));

  const afterWrite = () => qc.invalidateQueries({ queryKey: QK.settings() });

  const save = useMutation({
    mutationFn: () => {
      const changes: SettingsChanges = {};
      for (const k of dirtyKeys) {
        const item = byKey.get(k)!;
        (changes[item.target] ??= {})[item.key] = draft[k] ?? null;
      }
      return settingsApi.update(
        changes,
        picked.length
          ? { workspace_ids: picked.map((w) => w.id) }
          : conflicts.length && replaceOwn
            ? { replace_workspace_values: true }
            : {},
      );
    },
    onMutate: () => ({ keys: dirtyKeys, names: picked.map((w) => w.name) }),
    onSuccess: (res, _vars, sent) => {
      qc.setQueryData(QK.settings(), res);
      // Only what was sent: an edit locked for these workspaces stays a draft.
      setDraft((d) =>
        Object.fromEntries(Object.entries(d).filter(([k]) => !sent.keys.includes(k))),
      );
      const n = res.changed.backend.length + res.changed.tool_service.length;
      toast.success(`Saved ${n} setting${n === 1 ? "" : "s"}`, {
        description: res.restart_pending
          ? "Live settings are already in effect; ones marked “Restart pending” apply after a restart."
          : sent.names.length
            ? `In effect now in ${listNames(sent.names)}.`
            : "In effect now on the backend, the Tool Service and this interface.",
      });
      afterWrite();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const reset = useMutation({
    mutationFn: (body: ResetBody) =>
      settingsApi.reset({
        ...body,
        ...(picked.length ? { workspace_ids: picked.map((w) => w.id) } : {}),
      }),
    onMutate: () => ({ scoped: picked.length > 0 }),
    onSuccess: (res, body, sent) => {
      qc.setQueryData(QK.settings(), res);
      setDraft((d) => {
        const next = { ...d };
        for (const k of Object.keys(next)) {
          const item = byKey.get(k);
          if (!item) continue;
          const hit =
            (body.keys ? body.keys.includes(item.key) : true) &&
            (body.section ? item.section === body.section : true) &&
            (body.target ? item.target === body.target : true);
          if (hit) delete next[k];
        }
        return next;
      });
      const n = res.reset.backend.length + res.reset.tool_service.length;
      toast.success(
        sent.scoped
          ? n
            ? `${n} setting${n === 1 ? " now follows" : "s now follow"} the platform`
            : "Already following the platform"
          : n
            ? `Restored ${n} setting${n === 1 ? "" : "s"} to default`
            : "Already at defaults",
      );
      afterWrite();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const saveDefaults = useMutation({
    mutationFn: settingsApi.saveDefaults,
    onSuccess: (res) => {
      qc.setQueryData(QK.settings(), res);
      const n = res.saved.backend.length + res.saved.tool_service.length;
      toast.success(`Saved ${n} value${n === 1 ? "" : "s"} as your defaults`, {
        description: "They are kept when the app is rebuilt, and “Reset” now returns to them.",
      });
      afterWrite();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const clearDefaults = useMutation({
    mutationFn: settingsApi.clearDefaults,
    onSuccess: (res) => {
      qc.setQueryData(QK.settings(), res);
      const n = res.cleared.backend.length + res.cleared.tool_service.length;
      toast.success(`Removed ${n} saved default${n === 1 ? "" : "s"}`);
      afterWrite();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const resetOne = (item: SettingItem) => {
    if (!isCustom(item)) {
      setDraft((d) => {
        const next = { ...d };
        delete next[draftKey(item)];
        return next;
      });
      return;
    }
    reset.mutate({ target: item.target, keys: [item.key] });
  };

  if (settingsQ.isLoading) {
    return (
      <div className="px-6 py-8">
        <CardGridSkeleton />
      </div>
    );
  }
  if (settingsQ.isError || !settingsQ.data) {
    return (
      <div className="px-6 py-8">
        <ErrorState
          title="Settings didn't load"
          error={settingsQ.error}
          onRetry={() => settingsQ.refetch()}
        />
      </div>
    );
  }

  const data = settingsQ.data;
  const q = query.trim();
  const searching = q.length > 0;
  const shown = sections
    .map((s) => ({
      ...s,
      settings: level === "all" ? s.settings : s.settings.filter((i) => levelOf(i) === level),
    }))
    .filter((s) => s.settings.length)
    // The Tool Service's models join the others; how lists are kept up to date comes last.
    .sort((a, b) => Number(a.id === "catalog") - Number(b.id === "catalog"));
  const matches = (s: SettingsSection) => s.settings.filter((i) => matchesQuery(i, s, q));
  const sectionsIn = (cat: CategoryId) =>
    shown.filter((s) => (categoryOf(s.category) ?? "server") === cat);
  const changedIn = (cat: CategoryId) =>
    sectionsIn(cat).reduce((n, s) => n + s.settings.filter(isCustom).length, 0);
  const hitsIn = (cat: CategoryId) => sectionsIn(cat).reduce((n, s) => n + matches(s).length, 0);
  const changedCount = items.filter(isCustom).length;
  const workspaceLevel = items.filter((i) => levelOf(i) === "workspace").length;
  const pickedNames = listNames(picked.map((w) => w.name));
  const totalHits = searching ? shown.reduce((n, s) => n + matches(s).length, 0) : 0;
  const words = q.toLowerCase().split(/\s+/);
  const pages = searching
    ? CATEGORIES.filter((c) =>
        words.every((w) => `${c.title} ${c.blurb}`.toLowerCase().includes(w)),
      )
    : [];
  const active = CATEGORIES.find((c) => c.id === category)!;
  const rawItems = data.sections.flatMap((s) => s.settings);

  const sectionProps = {
    valueOf,
    dirty: (item: SettingItem) => dirtySet.has(draftKey(item)),
    onChange: setValue,
    onResetOne: resetOne,
    models,
    catalog,
    picked,
    workspaces,
    onOpenWorkspace: (id: string) => setWanted([id]),
  };
  const askResetSection = (section: SettingsSection) =>
    setConfirm({
      ...(picked.length
        ? {
            title: `Use the platform's values for “${section.title}”?`,
            body: `The values ${pickedNames} had set in this section are removed.`,
            action: "Use the platform's values",
          }
        : {
            title: `Reset “${section.title}” to defaults?`,
            body: "Values changed on this page in this section go back to their defaults (yours if saved, else .env, else built-in). Workspaces with their own values keep them.",
            action: "Reset to defaults",
          }),
      run: () => reset.mutate({ target: section.target, section: section.id }),
    });

  return (
    <div className="px-4 pt-6 pb-28 sm:px-6 lg:px-8">
      <header className="flex flex-col gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">
            <FeatureTitle route="/settings" gradient={false}>
              Settings
            </FeatureTitle>
          </h1>
          <p className="mt-1.5 max-w-2xl text-sm text-muted-foreground">
            <FeatureDescription route="/settings">
              Choose the models and how agents, workflows and tools are built and run.
            </FeatureDescription>
          </p>
        </div>

        <SettingsScopeBar
          workspaces={workspaces}
          selected={picked.map((w) => w.id)}
          onSelect={setWanted}
          canEdit={canEdit}
        />

        <div className="flex flex-col gap-3 xl:flex-row xl:items-center">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <input
              ref={searchRef}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Escape" && setQuery("")}
              placeholder="Search all settings"
              aria-label="Search all settings"
              className="h-10 w-full rounded-xl border border-border bg-background-elevated/70 pr-20 pl-10 text-sm text-foreground transition outline-none placeholder:text-muted-foreground focus:border-primary/50 focus:ring-2 focus:ring-primary/20"
            />
            {searching ? (
              <button
                type="button"
                onClick={() => setQuery("")}
                aria-label="Clear search"
                className="absolute top-1/2 right-3 -translate-y-1/2 rounded p-1 text-muted-foreground hover:text-foreground"
              >
                <X className="size-4" />
              </button>
            ) : (
              <kbd className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 rounded border border-border bg-secondary px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                /
              </kbd>
            )}
          </div>
          <LevelFilterButtons
            level={level}
            onLevel={setLevel}
            counts={{ workspace: workspaceLevel, platform: items.length - workspaceLevel }}
          />
        </div>
      </header>

      <div className="mt-6 grid gap-6 lg:grid-cols-[220px_minmax(0,1fr)]">
        <nav
          aria-label="Settings pages"
          className="lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:self-start lg:overflow-y-auto"
        >
          {/* Narrow screens: one menu instead of a rail. */}
          <select
            aria-label="Settings page"
            value={category}
            onChange={(e) => openCategory(e.target.value as CategoryId)}
            className="h-10 w-full rounded-xl border border-border bg-background-elevated px-3 text-sm text-foreground lg:hidden"
          >
            {CATEGORY_GROUPS.map((g) =>
              g.title ? (
                <optgroup key={g.title} label={g.title}>
                  {g.categories.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.title}
                    </option>
                  ))}
                </optgroup>
              ) : (
                g.categories.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.title}
                  </option>
                ))
              ),
            )}
          </select>
          <div className="hidden space-y-4 lg:block">
            {CATEGORY_GROUPS.map((g) => (
              <div key={g.title ?? "top"}>
                {g.title ? (
                  <p className="mb-1 px-3 text-xs text-muted-foreground/80">{g.title}</p>
                ) : null}
                <ul className="space-y-0.5">
                  {g.categories.map((c) => {
                    const isActive = !searching && category === c.id;
                    const count = searching ? hitsIn(c.id) : changedIn(c.id);
                    return (
                      <li key={c.id}>
                        <button
                          type="button"
                          aria-current={isActive ? "page" : undefined}
                          onClick={() => openCategory(c.id)}
                          className={cn(
                            "flex w-full items-center gap-2.5 rounded-lg px-3 py-1.5 text-left text-sm transition",
                            isActive
                              ? "bg-primary/10 font-medium text-foreground"
                              : "text-muted-foreground hover:bg-accent hover:text-foreground",
                          )}
                        >
                          <c.icon className={cn("size-4 shrink-0", isActive && "text-primary")} />
                          <span className="truncate">{c.title}</span>
                          {count > 0 ? (
                            <span
                              className={cn(
                                "ml-auto rounded-full px-1.5 font-mono text-[10px]",
                                searching ? "bg-blue/15 text-blue" : "bg-primary/15 text-primary",
                              )}
                              title={searching ? "Matches" : "Changed settings"}
                            >
                              {count}
                            </span>
                          ) : null}
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
          </div>
        </nav>

        <div className="min-w-0 space-y-6">
          {searching ? (
            <>
              <p className="text-sm text-muted-foreground">
                {totalHits} setting{totalHits === 1 ? "" : "s"} match{totalHits === 1 ? "es" : ""}{" "}
                <span className="text-foreground">“{q}”</span>
              </p>
              {pages.length ? (
                <div className="flex flex-wrap gap-2">
                  {pages.map((c) => (
                    <Button
                      key={c.id}
                      variant="outline"
                      size="sm"
                      onClick={() => openCategory(c.id)}
                    >
                      <c.icon className="size-3.5" />
                      {c.title}
                      <ArrowRight className="size-3" />
                    </Button>
                  ))}
                </div>
              ) : null}
              {totalHits === 0 && !pages.length ? (
                <p className="rounded-2xl border border-dashed border-border p-10 text-center text-sm text-muted-foreground">
                  Nothing matches. Try a model name, a page such as “Playground”, or a name such as{" "}
                  <span className="font-mono">TOOL_SERVICE_URL</span>.
                </p>
              ) : null}
              <EditGuard allowed={canEdit} note={false} className="space-y-6">
                {shown.map((s) => {
                  const hits = matches(s);
                  return hits.length ? (
                    <SectionCard
                      key={`${s.target}-${s.id}`}
                      section={s}
                      items={hits}
                      searching
                      onResetSection={() => askResetSection(s)}
                      {...sectionProps}
                    />
                  ) : null;
                })}
              </EditGuard>
            </>
          ) : category === "overview" ? (
            <SettingsHome
              data={data}
              items={rawItems}
              changedIn={changedIn}
              onOpen={openCategory}
            />
          ) : (
            <>
              <div>
                <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold text-foreground">
                  {active.title}
                  {SHARED_PANELS[category] ? (
                    <LevelChip level="platform" reason={SHARED_PANELS[category]} />
                  ) : null}
                </h2>
                <p className="mt-0.5 text-sm text-muted-foreground">{active.blurb}</p>
              </div>
              {["models", "tools", "performance"].includes(category) &&
              !data.tool_service.reachable ? (
                <div className="flex items-start gap-3 rounded-2xl border border-red/30 bg-red/5 p-4 text-sm">
                  <Server className="mt-0.5 size-4 shrink-0 text-red" />
                  <div>
                    <p className="font-medium text-foreground">The Tool Service does not answer</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      Its settings appear here once{" "}
                      <span className="font-mono">{data.tool_service.url}</span> answers. Start or
                      rebuild the container, then reload.
                    </p>
                    {data.tool_service.error ? (
                      <p className="mt-1.5 font-mono text-[11px] text-red">
                        {data.tool_service.error}
                      </p>
                    ) : null}
                  </div>
                </div>
              ) : null}
              {category === "models" ? (
                <ModelListsPanel
                  platform={data.catalog}
                  lists={data.catalogs}
                  items={rawItems}
                  workspaces={workspaces}
                  picked={picked}
                  canEdit={canEdit}
                  unsaved={dirtyKeys.length > 0}
                />
              ) : null}
              {category === "process" ? (
                <InWorkspace path="/api/processes/tree" what="Document templates">
                  <ProcessTemplatesPanel initialScope={search.scope} />
                </InWorkspace>
              ) : null}
              {category === "safety" ? (
                <InWorkspace path="/api/safety-rules" what="Tool safety rules">
                  <EditGuard
                    allowed={allowed("POST", "/api/safety-rules")}
                    what="tool safety rules"
                  >
                    <ToolSafetyPanel />
                  </EditGuard>
                </InWorkspace>
              ) : null}
              {category === "cleanup" ? (
                allowed("POST", "/api/settings/cleanup") ? (
                  <CleanupPanel />
                ) : (
                  <ViewOnlyNote what="cleanup — it is for platform admins" />
                )
              ) : null}
              {category === "vault" ? (
                <InWorkspace path="/api/vault" what="Stored credentials">
                  <VaultPanel focusId={search.secret} createName={search.create} />
                </InWorkspace>
              ) : null}
              {category === "versions" ? (
                <ConfigurationPanel
                  canEdit={canEdit}
                  unsaved={dirtyKeys.length > 0}
                  changed={changedCount}
                  savedDefaults={items.filter((i) => i.has_saved_default).length}
                  scopeName={pickedNames}
                  busy={reset.isPending || saveDefaults.isPending || clearDefaults.isPending}
                  onConfirm={setConfirm}
                  onSaveDefaults={() => saveDefaults.mutate()}
                  onClearDefaults={() => clearDefaults.mutate()}
                  onReset={() => reset.mutate({})}
                />
              ) : null}
              {level !== "all" &&
              !sectionsIn(category).length &&
              sections.some((s) => categoryOf(s.category) === category) ? (
                <p className="rounded-2xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
                  No {level}-level settings on this page.
                </p>
              ) : null}
              <EditGuard allowed={canEdit} note={false} className="space-y-6">
                {sectionsIn(category).map((s) => (
                  <SectionCard
                    key={`${s.target}-${s.id}`}
                    section={s}
                    items={s.settings}
                    onResetSection={() => askResetSection(s)}
                    {...sectionProps}
                  />
                ))}
              </EditGuard>
              {category === "models" ? <Providers /> : null}
            </>
          )}
        </div>
      </div>

      {/* ── Save bar ── */}
      {dirtyKeys.length && canEdit ? (
        <div className="fixed right-4 bottom-4 left-4 z-40 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-primary/30 bg-background/95 px-4 py-3 shadow-lg backdrop-blur-xl sm:left-auto sm:min-w-[420px]">
          <div>
            <p className="text-sm font-medium text-foreground">
              {dirtyKeys.length} unsaved change{dirtyKeys.length > 1 ? "s" : ""}
            </p>
            <p className="text-[11px] text-muted-foreground">
              {picked.length
                ? `For ${pickedNames} only. Applied immediately when saved.`
                : "For all workspaces. Applied immediately when saved."}
            </p>
            {conflicts.length ? (
              <label className="mt-1.5 flex max-w-sm cursor-pointer items-start gap-2 text-xs text-foreground">
                <Checkbox
                  className="mt-px"
                  checked={replaceOwn}
                  onCheckedChange={(on) => setReplaceOwn(on === true)}
                />
                Also replace the value set for {listNames(conflicts.map((w) => w.name))}
              </label>
            ) : null}
          </div>
          <div className="flex gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setDraft({})}
              disabled={save.isPending}
            >
              Discard
            </Button>
            <Button size="sm" onClick={() => save.mutate()} disabled={save.isPending}>
              {save.isPending ? (
                <>
                  <Loader2 className="size-3.5 animate-spin" />
                  <LivePercent />
                </>
              ) : (
                <Save className="size-3.5" />
              )}
              {picked.length === 1
                ? "Save for this workspace"
                : picked.length
                  ? `Save for ${picked.length} workspaces`
                  : "Save for all workspaces"}
            </Button>
          </div>
        </div>
      ) : null}

      <AlertDialog open={confirm != null} onOpenChange={(o) => !o && setConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{confirm?.title}</AlertDialogTitle>
            <AlertDialogDescription>{confirm?.body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                confirm?.run();
                setConfirm(null);
              }}
            >
              {confirm?.action}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

/** Which other providers' models agents can use in the caller's workspace. */
/** What only a workspace's own users can open: a platform admin outside one gets a note. */
function InWorkspace({
  path,
  what,
  children,
}: {
  path: string;
  what: string;
  children: ReactNode;
}) {
  const allowed = useAllowed();
  if (!usePolicy().isSuccess) return null;
  if (allowed("GET", path)) return <>{children}</>;
  return (
    <p className="rounded-2xl border border-dashed border-border p-5 text-sm text-muted-foreground">
      {what} are managed inside each workspace. Sign in with an account that has access to them
      there.
    </p>
  );
}

function Providers() {
  const allowed = useAllowed(); // it reads the workspace's vault: not for an admin outside one
  const q = useQuery({
    enabled: allowed("GET", "/api/agent-providers"),
    queryKey: ["agent-providers"],
    queryFn: agentsApi.providers,
    staleTime: 30_000,
  });
  if (!q.data?.providers?.length) return null;
  return (
    <section
      className="rounded-2xl border border-border/60 backdrop-blur-md"
      style={{ background: "var(--surface)" }}
    >
      <header className="flex items-start gap-3 border-b border-border/40 px-5 py-4">
        <KeyRound className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div>
          <h3 className="text-sm font-semibold text-foreground">Other model providers</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">
            Agents can also use OpenAI and Anthropic models once the workspace's vault holds their
            key.
          </p>
        </div>
      </header>
      <div className="p-5">
        <ModelProvidersList providers={q.data.providers} />
      </div>
    </section>
  );
}
