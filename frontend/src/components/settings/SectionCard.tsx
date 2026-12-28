import { useState } from "react";
import {
  Activity,
  Box,
  ChevronDown,
  Cpu,
  Gauge,
  GitBranch,
  LayoutTemplate,
  Monitor,
  Network,
  Palette,
  Plug,
  RefreshCw,
  RotateCcw,
  Route as RouteIcon,
  Scale,
  ShieldCheck,
  SlidersHorizontal,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type {
  CatalogModel,
  SettingItem,
  SettingsSection,
  SettingsWorkspace,
  SettingValue,
} from "@/api/settings";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Details, SettingField, SettingRow } from "./SettingControls";
import { LevelChip } from "./SettingsScopeBar";
import { draftKey, isCustom, levelOf } from "./settingsModel";

const ICONS: Record<string, LucideIcon> = {
  cpu: Cpu,
  route: RouteIcon,
  refresh: RefreshCw,
  gauge: Gauge,
  workflow: GitBranch,
  plug: Plug,
  network: Network,
  activity: Activity,
  shield: ShieldCheck,
  wrench: Wrench,
  box: Box,
  scale: Scale,
  palette: Palette,
  layout: LayoutTemplate,
  monitor: Monitor,
};

export interface SectionProps {
  valueOf: (item: SettingItem) => SettingValue;
  dirty: (item: SettingItem) => boolean;
  onChange: (item: SettingItem, v: SettingValue) => void;
  onResetOne: (item: SettingItem) => void;
  /** The models the page's scope can use. */
  models: CatalogModel[];
  catalog: Map<string, CatalogModel>;
  picked: SettingsWorkspace[];
  workspaces: SettingsWorkspace[];
  onOpenWorkspace: (id: string) => void;
}

/** One section: its everyday settings, and the rest folded away below them. */
export function SectionCard({
  section,
  items,
  searching = false,
  onResetSection,
  ...props
}: SectionProps & {
  section: SettingsSection;
  /** The section's settings to show. */
  items: SettingItem[];
  /** The items are search results: nothing is folded away. */
  searching?: boolean;
  onResetSection: () => void;
}) {
  const [asked, setAsked] = useState(false);
  const Icon = ICONS[section.icon] ?? SlidersHorizontal;
  const custom = section.settings.filter(isCustom).length;
  const levels = new Set(items.map(levelOf));
  const [only] = levels;

  const advanced = items.filter((i) => i.advanced);
  const changed = advanced.filter((i) => isCustom(i) || props.dirty(i)).length;
  const open = searching || asked || advanced.some(props.dirty);
  const shown = open ? items : items.filter((i) => !i.advanced);

  // Grouped fields stand where the first of them does.
  const blocks: SettingItem[][] = [];
  for (const item of shown) {
    const block = item.group ? blocks.find((b) => b[0]!.group === item.group) : undefined;
    if (block) block.push(item);
    else blocks.push([item]);
  }

  /** A route asking for reasoning on a model that has none. */
  const effortHint = (row: SettingItem): string | null => {
    if (!row.key.endsWith("_EFFORT") || props.valueOf(row) !== "high") return null;
    const model = section.settings.find((r) => r.group === row.group && r.key.endsWith("_MODEL"));
    const card = model && row.group ? props.catalog.get(String(props.valueOf(model))) : undefined;
    return card && !card.capabilities["reasoning"]
      ? `${card.id} does not reason — the call is retried without it.`
      : null;
  };
  const rowProps = (item: SettingItem) => ({
    item,
    value: props.valueOf(item),
    dirty: props.dirty(item),
    onChange: (v: SettingValue) => props.onChange(item, v),
    onReset: () => props.onResetOne(item),
    models: props.models,
    catalog: props.catalog,
    hint: effortHint(item),
    anchorId: `setting-${draftKey(item)}`,
    picked: props.picked,
    workspaces: props.workspaces,
    onOpenWorkspace: props.onOpenWorkspace,
  });

  return (
    <section
      id={`section-${section.target}-${section.id}`}
      className="scroll-mt-6 overflow-hidden rounded-2xl border border-border/60 backdrop-blur-md"
      style={{ background: "var(--surface)" }}
    >
      <header className="flex flex-wrap items-start gap-3 border-b border-border/40 px-5 py-4">
        <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-foreground">{section.title}</h3>
            {levels.size === 1 && only ? <LevelChip level={only} /> : null}
          </div>
          <p className="mt-0.5 text-xs text-muted-foreground">{section.description}</p>
        </div>
        {custom ? (
          <Button variant="ghost" size="sm" onClick={onResetSection}>
            <RotateCcw className="size-3.5" />
            {props.picked.length ? `Use platform values (${custom})` : `Reset ${custom} changed`}
          </Button>
        ) : null}
      </header>

      <div className="divide-y divide-border/40">
        {blocks.map((block) => {
          const lead = block[0]!;
          if (!lead.group)
            return <SettingRow key={lead.key} {...rowProps(lead)} showLevel={levels.size > 1} />;
          const route = lead.key.startsWith("ROUTE_");
          return (
            <div
              key={lead.group}
              className={cn(
                "grid gap-x-8 gap-y-3 px-5 py-4",
                route && "xl:grid-cols-[minmax(0,1fr)_minmax(0,34rem)]",
              )}
            >
              <div className="min-w-0">
                <p className="text-sm font-medium text-foreground">{lead.group}</p>
                {route && lead.key.endsWith("_MODEL") ? (
                  <>
                    <p className="mt-1 max-w-prose text-xs leading-relaxed text-muted-foreground">
                      {lead.description}
                    </p>
                    <Details item={lead} />
                  </>
                ) : null}
              </div>
              <div className="grid content-start gap-x-5 gap-y-4 sm:grid-cols-2">
                {block.map((item) => (
                  <SettingField key={item.key} {...rowProps(item)} />
                ))}
              </div>
            </div>
          );
        })}
      </div>

      {advanced.length && !searching ? (
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setAsked(!open)}
          className="flex w-full items-center gap-2 border-t border-border/40 px-5 py-3 text-left text-xs text-muted-foreground transition hover:bg-accent/50 hover:text-foreground"
        >
          <ChevronDown className={cn("size-3.5 transition", open && "rotate-180")} />
          {open ? "Hide" : "Show"} {advanced.length} advanced setting
          {advanced.length === 1 ? "" : "s"}
          {changed && !open ? <span className="text-primary">· {changed} changed</span> : null}
        </button>
      ) : null}
    </section>
  );
}
