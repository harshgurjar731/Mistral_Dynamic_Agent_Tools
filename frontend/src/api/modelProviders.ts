import { del, get, post, put } from "./client";
import type { SettingsWorkspace } from "./settings";

/** A provider a connection can be made to. */
export interface ProviderKind {
  id: string;
  name: string;
  base_url: string;
  /** none: it signs in as the service account of the VM the app runs on. */
  key: "required" | "optional" | "none";
  /** The admin enters the address; otherwise it is the provider's own. */
  ask_url: boolean;
  /** Its model list says what each model can do. */
  lists_details: boolean;
  url_hint: string;
  note: string;
}

export interface ProviderModel {
  id: string;
  name: string | null;
  description: string | null;
  max_context_length: number | null;
  max_output: number | null;
  capabilities: Record<string, boolean>;
  /** Where the details come from: the provider's list, its model names, or a person. */
  source: "provider" | "assumed" | "manual";
}

/** A connected provider. The optional fields are for platform admins only. */
export interface ModelProvider {
  id: string;
  /** The prefix of its models' names: "acme" in "acme:model". */
  slug: string;
  kind: string;
  kind_name: string;
  name: string;
  models: ProviderModel[];
  enabled: boolean;
  checked_at: string | null;
  base_url?: string;
  has_key?: boolean;
  key_hint?: string | null;
  all_workspaces?: boolean;
  workspace_ids?: string[];
  error?: string | null;
  /** Its models that the "Approved models" rule keeps agents from using. */
  unapproved?: string[];
}

/** What a provider is reached with. With `provider_id`, an empty key means the saved one. */
export interface ProviderAccess {
  provider_id?: string;
  kind: string;
  base_url: string;
  key: string;
}

export interface ProviderSave {
  name: string;
  base_url: string;
  key: string;
  models: ProviderModel[];
  all_workspaces: boolean;
  workspace_ids: string[];
  /** Also add the models to the "Approved models" rule. */
  approve_for_agents: boolean;
}

/** The service account of the VM the app runs on. */
export interface GoogleIdentity {
  available: boolean;
  email: string | null;
  project: string | null;
  /** What to change before it can be used; empty when nothing. */
  message: string;
}

interface UsedModel {
  model: string;
  /** null: the platform. */
  workspace: string | null;
}

const ROOT = "/api/settings/providers";

export const modelProvidersApi = {
  list: () =>
    get<{
      kinds: ProviderKind[];
      providers: ModelProvider[];
      workspaces: SettingsWorkspace[];
      /** The rule that limits which models agents run on, if one is on. */
      approval_rule: string | null;
    }>(ROOT),
  googleIdentity: () => get<GoogleIdentity>(`${ROOT}/google-identity`),
  /** The models a key can call, with their details. Saves nothing. */
  models: (access: ProviderAccess) =>
    post<{ models: ProviderModel[]; base_url: string }>(`${ROOT}/models`, access),
  /** Send one short message to a model. */
  test: (access: ProviderAccess, model: string) =>
    post<{ ok: boolean; message: string; ms?: number }>(`${ROOT}/test`, { ...access, model }),
  create: (kind: string, body: ProviderSave) => post<ModelProvider>(ROOT, { kind, ...body }),
  update: (id: string, body: Partial<ProviderSave> & { enabled?: boolean }) =>
    put<ModelProvider>(`${ROOT}/${id}`, body),
  refresh: (id: string) => post<{ missing: string[]; available: number }>(`${ROOT}/${id}/refresh`),
  usage: (id: string) =>
    get<{
      settings: (UsedModel & { setting: string })[];
      agents: (UsedModel & { agent: string })[];
    }>(`${ROOT}/${id}/usage`),
  remove: (id: string) => del<{ deleted: string }>(`${ROOT}/${id}`),
};
