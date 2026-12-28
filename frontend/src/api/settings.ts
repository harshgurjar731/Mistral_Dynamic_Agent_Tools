import { api, del, get, post, put, unwrap } from "./client";

export type SettingTarget = "backend" | "tool_service";
export type SettingType =
  "string" | "int" | "float" | "bool" | "enum" | "model" | "model_list" | "secret" | "json";
export type SettingValue = string | number | boolean | string[] | null;

export interface ModelStatus {
  status: "ok" | "unchecked" | "unknown" | "deprecated" | "retired" | "incapable";
  message: string;
  replacement?: string | null;
  deprecation?: string | null;
}

export interface SettingItem {
  key: string;
  target: SettingTarget;
  section: string;
  label: string;
  description: string;
  type: SettingType;
  value: SettingValue;
  is_set: boolean;
  /** What "Reset to default" gives: the saved default, else .env, else built-in. */
  default: SettingValue;
  builtin_default: SettingValue;
  /** "workspace" and "inherited" are set by the page (settingsModel.inScope): the
   * picked workspaces' own value, or the platform's value they use. */
  source: "override" | "saved_default" | "env" | "default" | "workspace" | "inherited";
  /** "Save as my defaults" set this one. Absent on an older Tool Service. */
  has_saved_default?: boolean;
  apply: "live" | "restart";
  restart_pending: boolean;
  editable: boolean;
  used_in: string[];
  /** Plain-language areas of the product a change affects. */
  impact: string[];
  options: string[];
  option_labels: Record<string, string>;
  unit: string | null;
  min: number | null;
  max: number | null;
  /** Numeric settings: what happens at the minimum / maximum, in a sentence. */
  min_effect?: string;
  max_effect?: string;
  capability: string | null;
  group: string | null;
  allow_none: boolean;
  /** Model-name prefixes this setting refuses (e.g. Codestral on code routes). */
  exclude_models?: string[];
  exclude_reason?: string;
  model_status?: Record<string, ModelStatus>;
  /** workspace: a workspace may have its own value. Absent on an older Tool Service. */
  scope?: "platform" | "workspace";
  /** Why a platform-level setting cannot differ per workspace. */
  scope_reason?: string;
  /** Workspace id → its own value, for those that have one. `value` is the platform's. */
  workspace_values?: Record<string, SettingValue>;
  /** Set by the page: the picked workspaces have different values. */
  mixed?: boolean;
  /** Set by the page: platform level, so not editable for picked workspaces. */
  locked?: boolean;
}

export interface SettingsWorkspace {
  id: string;
  name: string;
  disabled: boolean;
}

export interface SettingsSection {
  id: string;
  title: string;
  description: string;
  icon: string;
  category: "models" | "tool_service" | "platform" | "frontend" | string;
  target: SettingTarget;
  settings: SettingItem[];
}

export interface CatalogMeta {
  fetched_at: number | null;
  source: string | null;
  model_count: number;
  error: string | null;
  error_at?: number | null;
  refresh_hours: number;
}

export interface SettingsPayload {
  sections: SettingsSection[];
  /** Every workspace for an admin; for anyone else, the one they are in. */
  workspaces: SettingsWorkspace[];
  tool_service: { reachable: boolean; error: string | null; url: string };
  catalog: CatalogMeta;
  restart_pending: boolean;
}

/** A named, complete configuration of both services. */
export interface SettingsVersion {
  id: string;
  name: string;
  description: string;
  /** Shipped with the app: can be used, not changed. */
  builtin: boolean;
  saved_at: number | null;
  /** Every setting has this version's value right now. */
  in_use: boolean;
}

export interface CatalogModel {
  id: string;
  name: string | null;
  description: string | null;
  type: string;
  owned_by: string | null;
  created: number | null;
  max_context_length: number | null;
  aliases: string[];
  deprecation: string | null;
  deprecation_replacement_model: string | null;
  default_model_temperature: number | null;
  capabilities: Record<string, boolean>;
}

export interface CatalogIssue {
  target: SettingTarget;
  key: string;
  label: string;
  model: string;
  status: ModelStatus["status"];
  message: string;
  replacement?: string | null;
  /** The workspace whose own value this is; absent for the platform's. */
  workspace_id?: string;
}

export interface RefreshReport {
  issues: CatalogIssue[];
  upgraded: { target: SettingTarget; key: string; model: string; workspace_id?: string }[];
  fetched_at: number;
  model_count: number;
  added: string[];
  removed: string[];
}

export interface PublicConfig {
  models: {
    default_agent_model: string;
    chat_default_model: string;
    orchestrator_model: string;
    tiers: { large: string; medium: string; small: string };
    /** The allow list; another provider's models carry a prefix ("openai:gpt-5") and are
     * listed only when this workspace's vault holds that provider's key. */
    choices: { value: string; label: string }[];
    /** Each model provider and whether its key is in this workspace's vault. */
    providers?: { provider: string; secret: string | null; usable: boolean; reason: string }[];
    /** Every model the account can call. */
    catalog: SlimModel[];
  };
  /** The frontend's own settings (UI_*). */
  ui: Record<string, SettingValue>;
  /** Backend features offered only when on. */
  features?: { http_connectors?: boolean };
  catalog: CatalogMeta;
}

export interface SlimModel {
  id: string;
  aliases: string[];
  max_context_length: number | null;
  deprecation: string | null;
  capabilities: Record<string, boolean>;
}

/** One area Settings → Cleanup can delete. */
export interface CleanupTarget {
  id: string;
  title: string;
  description: string;
  group: string;
  /** Deletes on Mistral's side too, not only locally. */
  remote: boolean;
  /** What it holds now, by plain-language label. */
  counts: Record<string, number>;
  /** Why the counts could not be read (the cleanup itself may still work). */
  error: string | null;
}

export interface CleanupPreview {
  targets: CleanupTarget[];
  /** Runs in progress — cleanup is refused until they finish. */
  busy: string[];
  confirm_phrase: string;
}

export interface CleanupResult {
  id: string;
  title: string;
  ok: boolean;
  removed: Record<string, number>;
  errors: string[];
  seconds: number;
}

export type SettingsChanges = Partial<Record<SettingTarget, Record<string, SettingValue>>>;

/** Where a save goes. Neither: the platform's values. */
export interface ApplyTo {
  /** Save as these workspaces' own values. */
  workspace_ids?: string[];
  /** Also drop what workspaces had set for the same settings. */
  replace_workspace_values?: boolean;
}

export const settingsApi = {
  get: () => get<SettingsPayload>("/api/settings"),
  update: (changes: SettingsChanges, to: ApplyTo = {}) =>
    put<SettingsPayload & { changed: Record<SettingTarget, string[]> }>("/api/settings", {
      ...changes,
      ...to,
    }),
  /** With `workspace_ids`: drop those workspaces' own values instead of the platform's. */
  reset: (body: {
    target?: SettingTarget;
    section?: string;
    keys?: string[];
    workspace_ids?: string[];
  }) =>
    post<SettingsPayload & { reset: Record<SettingTarget, string[]> }>("/api/settings/reset", body),
  /** Make every value changed on this page the default, on both services. */
  saveDefaults: () =>
    post<SettingsPayload & { saved: Record<SettingTarget, string[]> }>("/api/settings/defaults"),
  /** Forget the saved defaults: .env, else built-in, applies again. */
  clearDefaults: () =>
    del<SettingsPayload & { cleared: Record<SettingTarget, string[]> }>("/api/settings/defaults"),
  versions: () => get<{ versions: SettingsVersion[] }>("/api/settings/versions"),
  saveVersion: (name: string) =>
    post<{ id: string; versions: SettingsVersion[] }>("/api/settings/versions", { name }),
  /** Replace a saved version's values with the current settings. */
  overwriteVersion: (id: string) =>
    put<{ versions: SettingsVersion[] }>(`/api/settings/versions/${id}`),
  deleteVersion: (id: string) => del<{ deleted: string }>(`/api/settings/versions/${id}`),
  applyVersion: (id: string) =>
    post<SettingsPayload & { changed: Record<SettingTarget, string[]>; skipped: string[] }>(
      `/api/settings/versions/${id}/apply`,
    ),
  catalog: () => get<CatalogMeta & { models: CatalogModel[] }>("/api/settings/models/catalog"),
  refreshModels: () =>
    post<{ report: RefreshReport; catalog: CatalogMeta }>("/api/settings/models/refresh"),
  reviewModels: (apply: boolean) =>
    post<{ issues: CatalogIssue[]; upgraded: RefreshReport["upgraded"] }>(
      `/api/settings/models/review?apply=${apply}`,
    ),
  /** The values of the workspace the signed-in user is in, else the platform's. */
  public: () => get<PublicConfig>("/api/settings/public"),
  publicPlatform: () => get<PublicConfig>("/api/settings/public?platform=true"),
  cleanupPreview: () => get<CleanupPreview>("/api/settings/cleanup"),
  /** The vault token rides along: wiping the vault is a vault write. */
  cleanup: async (
    body: { targets?: string[]; everything?: boolean; confirm: string },
    vaultToken?: string | null,
  ) => {
    const res = await api.post<{ results: CleanupResult[]; ok: boolean }>(
      "/api/settings/cleanup",
      body,
      { headers: vaultToken ? { "X-Vault-Token": vaultToken } : {}, timeout: 900_000 },
    );
    return unwrap(res.data);
  },
};
