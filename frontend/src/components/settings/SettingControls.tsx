import { useState } from "react";
import { AlertTriangle, ChevronDown, Lock, RotateCcw, RotateCw, X } from "lucide-react";
import type { CatalogModel, SettingItem, SettingsWorkspace, SettingValue } from "@/api/settings";
import { ModelPicker } from "@/components/shared/ModelPicker";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import {
  displayValue,
  formatContext,
  isCustom,
  isExternalModel,
  levelOf,
  supports,
  valueIn,
} from "./settingsModel";
import { NavLayoutEditor } from "./NavLayoutEditor";
import { LevelChip } from "./SettingsScopeBar";

/* ── Badges ─────────────────────────────────────────────────────────── */

function Chip({
  className,
  children,
  title,
}: {
  className?: string;
  children: React.ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-px font-mono text-[9.5px] font-semibold tracking-wide uppercase",
        className,
      )}
    >
      {children}
    </span>
  );
}

export function SourceChip({ item, dirty }: { item: SettingItem; dirty: boolean }) {
  if (dirty) return <Chip className="border-blue/30 bg-blue/10 text-blue">Unsaved</Chip>;
  if (item.mixed)
    return (
      <Chip
        className="border-amber/30 bg-amber/10 text-amber"
        title="The picked workspaces have different values"
      >
        Mixed
      </Chip>
    );
  if (item.source === "workspace")
    return (
      <Chip
        className="border-primary/30 bg-primary/10 text-primary"
        title="Set for this workspace; the platform's value is not used"
      >
        Own value
      </Chip>
    );
  if (item.source === "override")
    return (
      <Chip className="border-primary/30 bg-primary/10 text-primary" title="Changed on this page">
        Custom
      </Chip>
    );
  if (item.source === "saved_default")
    return (
      <Chip
        className="border-emerald/30 bg-emerald/10 text-emerald"
        title="Your saved default — kept when the app is rebuilt"
      >
        My default
      </Chip>
    );
  if (item.source === "env")
    return (
      <Chip className="border-border bg-secondary text-muted-foreground" title="Set in .env">
        .env
      </Chip>
    );
  return null;
}

/** Context length, reasoning, tools and default temperature for a model. */
export function ModelFacts({ card }: { card: CatalogModel | undefined }) {
  if (!card) return null;
  const c = card.capabilities;
  const facts = [
    formatContext(card.max_context_length),
    c["reasoning"] ? "reasoning" : null,
    c["function_calling"] ? "tool use" : null,
    c["vision"] ? "vision" : null,
    card.default_model_temperature != null ? `temp ${card.default_model_temperature}` : null,
    card.id !== card.name && card.name
      ? card.provider
        ? card.name
        : `resolves to ${card.name}`
      : null,
  ].filter(Boolean);
  return <p className="mt-1.5 font-mono text-[10px] text-muted-foreground">{facts.join(" · ")}</p>;
}

/* ── Swatches for the design enums ─────────────────────────────────── */

const SWATCHES: Record<string, Record<string, string>> = {
  UI_ACCENT: {
    ember: "oklch(0.65 0.18 36)",
    indigo: "oklch(0.585 0.216 277)",
    violet: "oklch(0.628 0.226 302)",
    blue: "oklch(0.623 0.19 259)",
    cyan: "oklch(0.72 0.13 214)",
    emerald: "oklch(0.7 0.147 162)",
    amber: "oklch(0.77 0.166 70)",
    rose: "oklch(0.646 0.222 4)",
  },
  UI_SURFACE_TONE: {
    neutral: "oklch(0.2 0 0)",
    warm: "oklch(0.22 0.025 60)",
    cool: "oklch(0.22 0.025 250)",
    midnight: "oklch(0.22 0.05 265)",
  },
};

function SwatchPicker({
  item,
  value,
  onChange,
}: {
  item: SettingItem;
  value: string;
  onChange: (v: string) => void;
}) {
  const colors = SWATCHES[item.key]!;
  return (
    <div className="flex flex-wrap gap-2">
      {item.options.map((o) => (
        <button
          key={o}
          type="button"
          title={item.option_labels[o] ?? o}
          onClick={() => onChange(o)}
          className={cn(
            "flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs transition",
            value === o
              ? "border-primary/60 bg-primary/10 text-foreground"
              : "border-border text-muted-foreground hover:border-border-strong hover:text-foreground",
          )}
        >
          <span
            className="size-3.5 rounded-full ring-1 ring-white/15"
            style={{ background: colors[o] }}
          />
          {(item.option_labels[o] ?? o).replace(" (default)", "")}
        </button>
      ))}
    </div>
  );
}

/* ── Inputs ─────────────────────────────────────────────────────────── */

function ModelListInput({
  item,
  value,
  onChange,
  models,
  catalog,
}: {
  item: SettingItem;
  value: string[];
  onChange: (v: string[]) => void;
  models: CatalogModel[];
  catalog: Map<string, CatalogModel>;
}) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5">
        {value.map((m) => {
          const status = item.model_status?.[m];
          const missing = catalog.size > 0 && !catalog.has(m) && !isExternalModel(m);
          const bad =
            (status && status.status !== "ok" && status.status !== "unchecked") || missing;
          return (
            <span
              key={m}
              title={status?.message || (missing ? "Not on this key's model list" : "")}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-md border px-2 py-1 font-mono text-[11px]",
                bad
                  ? "border-amber/40 bg-amber/10 text-amber"
                  : "border-border bg-secondary text-foreground",
              )}
            >
              {bad ? <AlertTriangle className="size-3" /> : null}
              {m}
              {item.editable && value.length > 1 ? (
                <button
                  type="button"
                  aria-label={`Remove ${m}`}
                  onClick={() => onChange(value.filter((v) => v !== m))}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              ) : null}
            </span>
          );
        })}
      </div>
      {item.editable ? (
        <ModelPicker
          value=""
          onChange={(m) => !value.includes(m) && onChange([...value, m])}
          models={models}
          capability={item.capability}
          placeholder="Add a model…"
        />
      ) : null}
    </div>
  );
}

function ValueInput({
  item,
  value,
  onChange,
  models,
  catalog,
}: {
  item: SettingItem;
  value: SettingValue;
  onChange: (v: SettingValue) => void;
  models: CatalogModel[];
  catalog: Map<string, CatalogModel>;
}) {
  if (SWATCHES[item.key]) {
    return <SwatchPicker item={item} value={String(value ?? "")} onChange={onChange} />;
  }
  if (item.key === "UI_NAV_LAYOUT") {
    return (
      <NavLayoutEditor value={String(value ?? "")} onChange={onChange} disabled={!item.editable} />
    );
  }
  switch (item.type) {
    case "bool":
      return (
        <label className="inline-flex cursor-pointer items-center gap-2.5 text-xs text-muted-foreground">
          <Switch
            checked={Boolean(value)}
            disabled={!item.editable}
            onCheckedChange={(v) => onChange(v)}
          />
          <span className={cn(value ? "text-foreground" : "")}>{value ? "On" : "Off"}</span>
        </label>
      );
    case "enum":
      return (
        <Select value={String(value ?? "")} disabled={!item.editable} onValueChange={onChange}>
          <SelectTrigger className="h-9 w-full bg-background text-xs">
            <SelectValue placeholder="Choose…" />
          </SelectTrigger>
          <SelectContent>
            {item.options.map((o) => (
              <SelectItem key={o} value={o} className="text-xs">
                {item.option_labels[o] ?? o}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      );
    case "model":
      return (
        <ModelPicker
          value={String(value ?? "")}
          onChange={onChange}
          models={models.filter((m) => !isExcludedModel(m.id, item.exclude_models))}
          capability={item.capability}
          allowNone={item.allow_none}
          disabled={!item.editable}
        />
      );
    case "model_list":
      return (
        <ModelListInput
          item={item}
          value={Array.isArray(value) ? value : []}
          onChange={onChange}
          models={models}
          catalog={catalog}
        />
      );
    case "secret":
      return (
        <div className="flex h-9 items-center gap-2 rounded-md border border-border bg-secondary/50 px-3 font-mono text-xs text-muted-foreground">
          <Lock className="size-3.5" />
          {item.is_set ? "Set — hidden" : "Not set"}
        </div>
      );
    case "int":
    case "float":
      return (
        <div className="flex items-center gap-2">
          <Input
            type="number"
            value={value === null || value === undefined ? "" : String(value)}
            min={item.min ?? undefined}
            max={item.max ?? undefined}
            step={item.type === "float" ? "any" : 1}
            disabled={!item.editable}
            onChange={(e) => onChange(e.target.value === "" ? "" : Number(e.target.value))}
            className="h-9 font-mono text-xs"
          />
          {item.unit ? (
            <span className="shrink-0 text-[11px] text-muted-foreground">{item.unit}</span>
          ) : null}
        </div>
      );
    default:
      return (
        <Input
          value={String(value ?? "")}
          disabled={!item.editable}
          onChange={(e) => onChange(e.target.value)}
          className="h-9 font-mono text-xs"
        />
      );
  }
}

/** True when `name` belongs to a model family this setting refuses. */
function isExcludedModel(name: string, prefixes: string[] | undefined): boolean {
  const low = name.trim().toLowerCase();
  return Boolean(low) && (prefixes ?? []).some((p) => low.startsWith(p.toLowerCase()));
}

/** Warning under a model field: catalog review result, else a local check. */
function ModelWarning({
  item,
  value,
  catalog,
}: {
  item: SettingItem;
  value: SettingValue;
  catalog: Map<string, CatalogModel>;
}) {
  if (item.type !== "model" || typeof value !== "string" || !value || value === "none") return null;
  const status = item.model_status?.[value];
  const card = catalog.get(value);
  let message: string | null = null;
  if (isExcludedModel(value, item.exclude_models))
    message = `'${value}' cannot be used here. ${item.exclude_reason ?? ""}`.trim();
  else if (status && status.status !== "ok" && status.status !== "unchecked")
    message = status.message;
  else if (!status && catalog.size > 0) {
    if (!card) {
      // Another provider's may work with a key from the vault, which is not known here.
      if (!isExternalModel(value)) message = `'${value}' is not on this key's model list`;
    } else if (!supports(card, item.capability))
      message = `'${value}' does not support ${item.capability?.replace("_", " ")}`;
  }
  return (
    <>
      <ModelFacts card={card} />
      {message ? (
        <p className="mt-1 flex items-start gap-1 text-[11px] text-amber">
          <AlertTriangle className="mt-px size-3 shrink-0" />
          {message}
        </p>
      ) : null}
    </>
  );
}

/* ── One setting ────────────────────────────────────────────────────── */

export interface SettingRowProps {
  item: SettingItem;
  value: SettingValue;
  dirty: boolean;
  onChange: (v: SettingValue) => void;
  onReset: () => void;
  models: CatalogModel[];
  catalog: Map<string, CatalogModel>;
  hint?: string | null;
  /** Scroll target id. */
  anchorId?: string;
  /** The workspaces the page shows values for; empty means the platform's. */
  picked: SettingsWorkspace[];
  /** Every workspace the viewer may see. */
  workspaces: SettingsWorkspace[];
  onOpenWorkspace: (id: string) => void;
}

function ResetButton({ item, dirty, picked, onReset }: SettingRowProps) {
  if (!item.editable || !(isCustom(item) || dirty)) return null;
  const title = `${picked.length ? "Use the platform's value" : "Reset to default"} (${displayValue(item.default)})`;
  return (
    <button
      type="button"
      onClick={onReset}
      title={title}
      aria-label={`${item.label}: ${title}`}
      className="shrink-0 rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
    >
      <RotateCcw className="size-3.5" />
    </button>
  );
}

function RestartChip({ item }: { item: SettingItem }) {
  if (item.apply !== "restart" || !item.editable) return null;
  return (
    <Chip
      className={
        item.restart_pending
          ? "border-amber/30 bg-amber/10 text-amber"
          : "border-border text-muted-foreground"
      }
      title="Saved at once, takes effect when the service restarts"
    >
      <RotateCw className="size-2.5" />
      {item.restart_pending ? "Restart pending" : "Needs a restart"}
    </Chip>
  );
}

/** The control, and what must be known to use it: warnings, limits, who differs. */
function SettingControl(props: SettingRowProps) {
  const { item, value, dirty, onChange, models, catalog, hint, picked, workspaces } = props;
  // Seen from the platform: who does not follow this value.
  const owners = picked.length
    ? []
    : workspaces.filter((w) => w.id in (item.workspace_values ?? {}));
  return (
    <div className="min-w-0">
      <ValueInput item={item} value={value} onChange={onChange} models={models} catalog={catalog} />
      <ModelWarning item={item} value={value} catalog={catalog} />
      <Limits item={item} />
      {item.mixed && !dirty ? (
        <p className="mt-1.5 text-[11px] text-muted-foreground">
          {picked.map((w) => `${w.name}: ${displayValue(valueInMixed(item, w.id))}`).join(" · ")}
        </p>
      ) : null}
      {owners.length ? (
        <p className="mt-1.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] text-muted-foreground">
          Different in
          {owners.map((w) => (
            <button
              key={w.id}
              type="button"
              title={`${displayValue(valueIn(item, w.id))} — show this workspace's settings`}
              onClick={() => props.onOpenWorkspace(w.id)}
              className="rounded border border-purple/30 bg-purple/10 px-1.5 text-purple hover:bg-purple/20"
            >
              {w.name}
            </button>
          ))}
        </p>
      ) : null}
      {hint ? (
        <p className="mt-1 flex items-start gap-1 text-[11px] text-amber">
          <AlertTriangle className="mt-px size-3 shrink-0" />
          {hint}
        </p>
      ) : null}
    </div>
  );
}

/** What it is and does on the left, its control on the right. */
export function SettingRow(props: SettingRowProps & { showLevel: boolean }) {
  const { item, dirty, anchorId, showLevel } = props;
  const wide = item.type === "model_list" || item.type === "json" || Boolean(SWATCHES[item.key]);
  return (
    <div
      id={anchorId}
      className={cn(
        "grid scroll-mt-24 gap-x-8 gap-y-3 px-5 py-4",
        !wide && "md:grid-cols-[minmax(0,1fr)_minmax(0,19rem)]",
        dirty && "bg-blue/5",
      )}
    >
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-sm font-medium text-foreground">{item.label}</p>
          <SourceChip item={item} dirty={dirty} />
          {showLevel ? <LevelChip level={levelOf(item)} reason={item.scope_reason} /> : null}
          <RestartChip item={item} />
          {!item.editable && !item.locked && item.type !== "secret" ? (
            <Chip className="border-border text-muted-foreground" title="Change it in .env">
              <Lock className="size-2.5" /> .env only
            </Chip>
          ) : null}
          <ResetButton {...props} />
        </div>
        <p className="mt-1 max-w-prose text-xs leading-relaxed text-muted-foreground">
          {item.description}
        </p>
        <Details item={item} />
      </div>
      <SettingControl {...props} />
    </div>
  );
}

/** One of several fields that belong together: a model, its fallback, its effort. */
export function SettingField(props: SettingRowProps) {
  const { item, dirty, anchorId } = props;
  return (
    <div id={anchorId} className="min-w-0 scroll-mt-24">
      <div className="mb-1.5 flex min-h-6 flex-wrap items-center gap-1.5">
        <p className="text-xs font-medium text-foreground">{item.label}</p>
        <SourceChip item={item} dirty={dirty} />
        <RestartChip item={item} />
        <ResetButton {...props} />
      </div>
      <SettingControl {...props} />
    </div>
  );
}

/** `inScope` moved the platform's value to `default`; read a workspace's value from there. */
function valueInMixed(item: SettingItem, workspaceId: string): SettingValue {
  return valueIn({ ...item, value: item.default }, workspaceId);
}

/** The allowed range, in one line under a number. */
function Limits({ item }: { item: SettingItem }) {
  if (item.type !== "int" && item.type !== "float") return null;
  const { min, max } = item;
  const range =
    min != null && max != null
      ? `${displayValue(min)} to ${displayValue(max)}`
      : min != null
        ? `At least ${displayValue(min)}`
        : max != null
          ? `At most ${displayValue(max)}`
          : null;
  return range ? <p className="mt-1 text-[11px] text-muted-foreground">{range}</p> : null;
}

/** For whoever wants to know more: effects, default, what it touches, where it is read. */
export function Details({ item }: { item: SettingItem }) {
  const [open, setOpen] = useState(false);
  const fallback = item.default ?? item.builtin_default;
  const rows: [string, React.ReactNode][] = [
    ["At the lowest", item.min_effect],
    ["At the highest", item.max_effect],
    ["Used in", item.impact.join(", ")],
    ["Same for everyone", levelOf(item) === "platform" ? item.scope_reason : null],
    [
      item.source === "inherited" || item.source === "workspace" ? "Platform value" : "Default",
      item.type === "secret" || item.type === "json" ? null : displayValue(fallback),
    ],
    ["Name", <span className="font-mono break-all">{item.key}</span>],
    [
      "Read by",
      item.used_in.length ? (
        <ul className="font-mono text-[10.5px]">
          {item.used_in.map((u) => (
            <li key={u} className="break-words">
              {u}
            </li>
          ))}
        </ul>
      ) : null,
    ],
  ];
  return (
    <div className="mt-1.5">
      <button
        type="button"
        aria-expanded={open}
        aria-label={`Details of ${item.group ? `${item.group}, ` : ""}${item.label}`}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
      >
        Details
        <ChevronDown className={cn("size-3 transition", open && "rotate-180")} />
      </button>
      {open ? (
        <dl className="mt-2 grid gap-x-4 gap-y-1.5 text-[11.5px] sm:grid-cols-[7.5rem_minmax(0,1fr)]">
          {rows.map(([name, text]) =>
            text ? (
              <div key={name} className="contents">
                <dt className="text-muted-foreground">{name}</dt>
                <dd className="text-foreground/85">{text}</dd>
              </div>
            ) : null,
          )}
        </dl>
      ) : null}
    </div>
  );
}
