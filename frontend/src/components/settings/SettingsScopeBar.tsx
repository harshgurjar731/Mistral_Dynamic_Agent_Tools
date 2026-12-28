import { Building2, Check, ChevronDown, Globe, Lock } from "lucide-react";
import type { SettingsWorkspace } from "@/api/settings";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { listNames, type LevelFilter, type SettingLevel } from "./settingsModel";

const LEVEL_TEXT: Record<SettingLevel, { label: string; title: string }> = {
  workspace: {
    label: "Workspace level",
    title: "Each workspace can have its own value. Without one it uses the platform's.",
  },
  platform: { label: "Platform level", title: "One value for every workspace." },
};

/** Says whether a setting can differ per workspace. */
export function LevelChip({ level, reason }: { level: SettingLevel; reason?: string | undefined }) {
  const Icon = level === "workspace" ? Building2 : Globe;
  return (
    <span
      title={[LEVEL_TEXT[level].title, reason].filter(Boolean).join(" ")}
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-px font-mono text-[9.5px] font-semibold tracking-wide uppercase",
        level === "workspace"
          ? "border-purple/30 bg-purple/10 text-purple"
          : "border-border bg-secondary text-muted-foreground",
      )}
    >
      <Icon className="size-2.5" />
      {LEVEL_TEXT[level].label}
    </span>
  );
}

/** Which level of setting to show. */
export function LevelFilterButtons({
  level,
  onLevel,
  counts,
}: {
  level: LevelFilter;
  onLevel: (level: LevelFilter) => void;
  counts: Record<SettingLevel, number>;
}) {
  return (
    <div role="group" aria-label="Show settings" className="flex flex-wrap items-center gap-1">
      {(["all", "workspace", "platform"] as const).map((l) => (
        <button
          key={l}
          type="button"
          aria-pressed={level === l}
          title={l === "all" ? undefined : LEVEL_TEXT[l].title}
          onClick={() => onLevel(l)}
          className={cn(
            "rounded-md border px-2.5 py-1 text-xs transition",
            level === l
              ? "border-primary/40 bg-primary/10 text-foreground"
              : "border-transparent text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
        >
          {l === "all" ? "All" : LEVEL_TEXT[l].label}{" "}
          <span className="font-mono text-[10px] opacity-70">
            {l === "all" ? counts.workspace + counts.platform : counts[l]}
          </span>
        </button>
      ))}
    </div>
  );
}

/** Who the values on the page belong to and where a change goes: every workspace, or the ones picked. */
export function SettingsScopeBar({
  workspaces,
  selected,
  onSelect,
  canEdit,
}: {
  workspaces: SettingsWorkspace[];
  /** Picked workspaces; empty means every workspace. */
  selected: string[];
  onSelect: (ids: string[]) => void;
  canEdit: boolean;
}) {
  const names = workspaces.filter((w) => selected.includes(w.id)).map((w) => w.name);
  const toggle = (id: string, on: boolean) =>
    onSelect(on ? [...selected, id] : selected.filter((s) => s !== id));

  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-3 rounded-xl border border-border/60 bg-background-elevated/50 px-3 py-2.5">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-2">
        <span className="text-sm text-foreground">{canEdit ? "Apply to" : "Workspace"}</span>
        {canEdit ? (
          <Popover>
            <PopoverTrigger asChild>
              <Button
                variant="outline"
                size="sm"
                className="max-w-72 min-w-48 justify-between"
                aria-label={`Apply to: ${names.length ? names.join(", ") : "All workspaces"}`}
              >
                <span className="flex min-w-0 items-center gap-2">
                  {names.length ? (
                    <Building2 className="size-3.5 shrink-0 text-purple" />
                  ) : (
                    <Globe className="size-3.5 shrink-0" />
                  )}
                  <span className="truncate">
                    {names.length ? listNames(names) : "All workspaces"}
                  </span>
                </span>
                <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="w-72 p-1.5">
              <button
                type="button"
                aria-pressed={!selected.length}
                onClick={() => onSelect([])}
                className="flex w-full items-center gap-2.5 rounded px-2 py-2 text-left text-sm hover:bg-accent"
              >
                <Globe className="size-4 text-muted-foreground" />
                <span className="flex-1">All workspaces</span>
                {!selected.length ? <Check className="size-4 text-primary" /> : null}
              </button>
              <div className="mt-1 flex items-center justify-between border-t border-border/60 px-2 pt-2 pb-1">
                <span className="text-xs text-muted-foreground">Selected workspaces</span>
                {workspaces.length > 1 && selected.length < workspaces.length ? (
                  <button
                    type="button"
                    onClick={() => onSelect(workspaces.map((w) => w.id))}
                    className="text-xs text-primary hover:underline"
                  >
                    Select all
                  </button>
                ) : null}
              </div>
              <ul className="max-h-64 overflow-y-auto">
                {workspaces.map((w) => (
                  <li key={w.id}>
                    <label className="flex cursor-pointer items-center gap-2.5 rounded px-2 py-1.5 text-sm hover:bg-accent">
                      <Checkbox
                        checked={selected.includes(w.id)}
                        onCheckedChange={(on) => toggle(w.id, on === true)}
                      />
                      <span className="min-w-0 flex-1 truncate">{w.name}</span>
                      {w.disabled ? (
                        <span className="text-xs text-muted-foreground">disabled</span>
                      ) : null}
                    </label>
                  </li>
                ))}
              </ul>
            </PopoverContent>
          </Popover>
        ) : (
          <span className="text-sm font-medium text-foreground">{listNames(names) || "—"}</span>
        )}
        <p className="min-w-56 flex-1 text-xs text-muted-foreground">
          {!canEdit ? (
            "These are the values your workspace uses."
          ) : names.length ? (
            <>
              <Lock className="mr-1 inline size-3" />
              Only {listNames(names)} {names.length > 1 ? "get" : "gets"} your changes.
              Platform-level settings are locked here.
            </>
          ) : (
            "Every workspace uses these values, except where it has its own."
          )}
        </p>
      </div>
    </div>
  );
}
