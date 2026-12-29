import type {
  CatalogModel,
  ModelStatus,
  SettingItem,
  SettingsSection,
  SettingsWorkspace,
  SettingValue,
} from "@/api/settings";

/** Draft and override keys: the same key can exist on both services. */
export const draftKey = (s: Pick<SettingItem, "target" | "key">) => `${s.target}:${s.key}`;

export type SettingLevel = "platform" | "workspace";
export type LevelFilter = "all" | SettingLevel;

export const levelOf = (item: SettingItem): SettingLevel => item.scope ?? "platform";

/** Changed on this page, for whom the page shows: the platform, or the picked workspaces. */
export const isCustom = (item: SettingItem) =>
  !item.locked && (item.source === "override" || item.source === "workspace");

/** "A", "A and B", "A, B and 3 more". */
export function listNames(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length <= 3) return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `${names.slice(0, 2).join(", ")} and ${names.length - 2} more`;
}

/** The value a workspace uses: its own, else the platform's. */
export const valueIn = (item: SettingItem, workspaceId: string): SettingValue => {
  const own = item.workspace_values ?? {};
  return workspaceId in own ? (own[workspaceId] ?? null) : item.value;
};

const works = (s: ModelStatus | undefined) => !s || s.status === "ok" || s.status === "unchecked";

/** How a setting's models do on the list `workspaceId` calls with (null: the platform's). */
const statusIn = (item: SettingItem, workspaceId: string | null) =>
  (workspaceId && item.workspace_model_status?.[workspaceId]) || item.model_status || {};

/** Settings whose model a scope cannot use, or should not (null: the platform). */
export function modelProblems(items: SettingItem[], workspaceId: string | null): SettingItem[] {
  return items.filter((item) => {
    if (item.type !== "model" && item.type !== "model_list") return false;
    if (workspaceId) {
      if (levelOf(item) !== "workspace") return false;
      const own = workspaceId in (item.workspace_values ?? {});
      // On the platform's list, an inherited value is the platform's problem.
      if (!own && !item.workspace_model_status?.[workspaceId]) return false;
    }
    const value = workspaceId ? valueIn(item, workspaceId) : item.value;
    const status = statusIn(item, workspaceId);
    return (Array.isArray(value) ? value : [String(value ?? "")]).some((m) => !works(status[m]));
  });
}

/**
 * A setting as the picked workspaces have it: their value (none when they
 * differ), and the platform's as what a reset returns to. No workspaces: as is.
 */
export function inScope(item: SettingItem, picked: SettingsWorkspace[]): SettingItem {
  const [first, ...rest] = picked;
  if (first === undefined) return item;
  if (levelOf(item) === "platform") return { ...item, editable: false, locked: true };
  const value = valueIn(item, first.id);
  const mixed = rest.some((w) => !sameValue(valueIn(item, w.id), value));
  const own = picked.some((w) => w.id in (item.workspace_values ?? {}));
  const model_status: Record<string, ModelStatus> = {};
  for (const w of picked)
    for (const [model, status] of Object.entries(statusIn(item, w.id))) {
      if (!works(status) && works(model_status[model]))
        model_status[model] =
          picked.length > 1 ? { ...status, message: `${w.name}: ${status.message}` } : status;
      else model_status[model] ??= status;
    }
  return {
    ...item,
    value: mixed ? null : value,
    mixed,
    default: item.value,
    source: own ? "workspace" : "inherited",
    model_status,
  };
}

/** The models every one of `lists` has. A Mistral list not read yet (empty) rules nothing out. */
export function inEveryList(lists: CatalogModel[][]): CatalogModel[] {
  const shared = (all: CatalogModel[][]) => {
    const [first = [], ...rest] = all;
    const indexes = rest.map(indexCatalog);
    return first.filter((m) => indexes.every((i) => i.has(m.id)));
  };
  const mistral = lists.map((l) => l.filter((m) => !m.provider)).filter((l) => l.length);
  return [...shared(mistral), ...shared(lists.map((l) => l.filter((m) => m.provider)))];
}

/** A model of another provider ("openai:gpt-5"), which Mistral's list never has.
 * "ft:" starts the name of a fine-tuned Mistral model. */
export const isExternalModel = (name: string) => /^(?!ft:)[a-z0-9-]+:./i.test(name);

/** Capability a setting asks for → the catalog flag that satisfies it. */
const CAPABILITY_FLAG: Record<string, string> = {
  chat: "completion_chat",
  function_calling: "function_calling",
  moderation: "moderation",
  ocr: "ocr",
  vision: "vision",
  reasoning: "reasoning",
  transcription: "audio_transcription",
  audio: "audio",
};

export function supports(card: CatalogModel | undefined, capability: string | null): boolean {
  if (!card || !capability) return true;
  if (capability === "embedding")
    return [card.id, ...card.aliases].some((n) => n.includes("embed"));
  const flag = CAPABILITY_FLAG[capability];
  return !flag || Boolean(card.capabilities[flag]);
}

/** Every id and alias → its card. */
export function indexCatalog(models: CatalogModel[]): Map<string, CatalogModel> {
  const out = new Map<string, CatalogModel>();
  for (const m of models) {
    if (!out.has(m.id)) out.set(m.id, m);
    for (const a of m.aliases) if (!out.has(a)) out.set(a, m);
  }
  return out;
}

export function sameValue(a: SettingValue, b: SettingValue): boolean {
  if (Array.isArray(a) || Array.isArray(b)) return JSON.stringify(a) === JSON.stringify(b);
  return a === b;
}

export function formatContext(n: number | null | undefined): string {
  if (!n) return "";
  return n >= 1000 ? `${Math.round(n / 1024)}k ctx` : `${n} ctx`;
}

export function formatWhen(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "never";
  const diff = Date.now() / 1000 - epochSeconds;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  return new Date(epochSeconds * 1000).toLocaleString();
}

export function displayValue(v: SettingValue): string {
  if (v === null || v === undefined || v === "") return "—";
  if (Array.isArray(v)) return v.join(", ");
  if (typeof v === "boolean") return v ? "On" : "Off";
  return String(v);
}

/** Every word of ``query`` appears somewhere in what the setting says about itself. */
export function matchesQuery(item: SettingItem, section: SettingsSection, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const value = Array.isArray(item.value) ? item.value.join(" ") : String(item.value ?? "");
  const hay = [
    item.label,
    item.key,
    item.description,
    item.group ?? "",
    section.title,
    item.type === "secret" ? "" : value,
    ...item.impact,
    ...item.used_in,
    ...Object.values(item.option_labels ?? {}),
  ]
    .join(" ")
    .toLowerCase();
  return words.every((w) => hay.includes(w));
}
