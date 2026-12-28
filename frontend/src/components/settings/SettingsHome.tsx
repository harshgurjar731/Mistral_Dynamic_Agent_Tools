import { AlertTriangle, ArrowRight, CircleCheck } from "lucide-react";
import type { SettingItem, SettingsPayload } from "@/api/settings";
import { CATEGORY_GROUPS, type CategoryId } from "./categories";
import { listNames, modelProblems } from "./settingsModel";

interface Notice {
  title: string;
  body: string;
  /** The page that deals with it. */
  open?: CategoryId;
}

/** What is wrong with the configuration, in the order it matters. */
function notices(data: SettingsPayload, items: SettingItem[]): Notice[] {
  const out: Notice[] = [];
  if (!data.tool_service.reachable)
    out.push({
      title: "The Tool Service does not answer",
      body: "Tools cannot be built, and its settings are missing here until it does.",
      open: "tools",
    });
  const scopes = [
    ...(data.workspaces.length === 1 ? [] : [{ id: null, name: "the platform" }]),
    ...data.workspaces,
  ];
  const affected = scopes.filter((s) => modelProblems(items, s.id).length);
  if (affected.length)
    out.push({
      title: `Some models cannot be used by ${listNames(affected.map((s) => s.name))}`,
      body: "Match those settings to the models each key can use, or choose others.",
      open: "models",
    });
  const failed = data.catalogs.filter((c) => c.own && c.error);
  if (failed.length || data.catalog.error)
    out.push({
      title: "A model list could not be read",
      body: failed.length
        ? listNames(
            failed.map((c) => data.workspaces.find((w) => w.id === c.workspace_id)?.name ?? ""),
          )
        : "The platform's, with MISTRAL_API_KEY.",
      open: "models",
    });
  if (data.restart_pending)
    out.push({
      title: "Some saved values wait for a restart",
      body: "They are marked “Restart pending” and apply when their service starts again.",
    });
  return out;
}

export function SettingsHome({
  data,
  items,
  changedIn,
  onOpen,
}: {
  data: SettingsPayload;
  /** Every setting as the server sent it. */
  items: SettingItem[];
  changedIn: (id: CategoryId) => number;
  onOpen: (id: CategoryId) => void;
}) {
  const open = notices(data, items);
  return (
    <div className="space-y-8">
      {open.length ? (
        <ul className="divide-y divide-amber/20 rounded-2xl border border-amber/30 bg-amber/5">
          {open.map((n) => (
            <li key={n.title} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3.5">
              <AlertTriangle className="size-4 shrink-0 text-amber" />
              <div className="min-w-0 flex-1 basis-60">
                <p className="text-sm font-medium text-foreground">{n.title}</p>
                <p className="text-xs text-muted-foreground">{n.body}</p>
              </div>
              {n.open ? (
                <button
                  type="button"
                  onClick={() => onOpen(n.open!)}
                  className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
                >
                  Open <ArrowRight className="size-3" />
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <CircleCheck className="size-4 text-emerald" /> Nothing needs attention.
        </p>
      )}
      {CATEGORY_GROUPS.filter((g) => g.title).map((g) => (
        <section key={g.title}>
          <h2 className="mb-2.5 text-sm font-semibold text-foreground">{g.title}</h2>
          <div className="grid gap-3 sm:grid-cols-2 2xl:grid-cols-4">
            {g.categories.map((c) => {
              const changed = changedIn(c.id);
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => onOpen(c.id)}
                  className="flex items-start gap-3 rounded-xl border border-border/60 bg-background-elevated/40 p-4 text-left transition hover:border-border-strong hover:bg-accent/40"
                >
                  <c.icon className="mt-0.5 size-4 shrink-0 text-primary" />
                  <span className="min-w-0">
                    <span className="block text-sm font-medium text-foreground">{c.title}</span>
                    <span className="mt-1 block text-xs leading-relaxed text-muted-foreground">
                      {c.blurb}
                    </span>
                    {changed ? (
                      <span className="mt-1.5 block text-xs text-primary">{changed} changed</span>
                    ) : null}
                  </span>
                </button>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
