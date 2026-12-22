/**
 * System catalog (backend `app/systems`, `/api/systems`): what discovery found in
 * each connected system — entities, fields with types, allowed values, personal
 * data classes — and which business system (as process documents name it) each
 * connection is.
 */
import { del, get, patch, post } from "./client";

const enc = encodeURIComponent;

export interface SystemSummary {
  connection: string;
  kind: string;
  label: string | null;
  description: string | null;
  engine: string | null;
  timezone: string | null;
  fingerprint: string | null;
  discovery_status: string;
  discovery_error: string | null;
  discovered_at: string | null;
  stats: Record<string, unknown>;
}

export interface CatalogField {
  name: string;
  type: string;
  nullable?: boolean;
  max_length?: number | null;
  precision?: number | null;
  scale?: number | null;
  domain?: { kind: string; values?: unknown[]; min?: unknown; max?: unknown } | null;
  /** none | contact | identity | financial | health | secret */
  pii?: string | null;
  unit?: string | null;
  timezone?: string | null;
  description?: string | null;
}

export interface CatalogEntity {
  name: string;
  kind: string;
  description: string | null;
  row_estimate: number | null;
  fingerprint: string | null;
  connection: string;
  fields: CatalogField[];
  primary_key?: string[];
  business_key?: string[];
  relations?: { name?: string; fields?: string[]; to?: string; to_fields?: string[] }[];
}

export interface SystemLink {
  id: string;
  business_system: string;
  connection: string;
  entities: string[];
  confidence: number | null;
  confirmed_by: string | null;
  confirmed_at: string | null;
}

export const PII_CLASSES = [
  "none",
  "contact",
  "identity",
  "financial",
  "health",
  "secret",
] as const;

export const systemsApi = {
  list: () => get<{ systems: SystemSummary[] }>("/api/systems").then((r) => r.systems),
  get: (connection: string) =>
    get<SystemSummary & { entities: CatalogEntity[] }>(`/api/systems/${enc(connection)}`),
  entity: (connection: string, entity: string) =>
    get<CatalogEntity & { sample: { rows: Record<string, unknown>[] } }>(
      `/api/systems/${enc(connection)}/entities/${enc(entity)}`,
    ),
  discover: (connection: string) =>
    post<Record<string, unknown>>(`/api/systems/${enc(connection)}/discover`),
  correctField: (
    connection: string,
    entity: string,
    field: string,
    changes: {
      pii?: string;
      unit?: string;
      timezone?: string;
      description?: string;
      business_key?: string[];
    },
  ) =>
    patch<CatalogField>(
      `/api/systems/${enc(connection)}/entities/${enc(entity)}/fields/${enc(field)}`,
      changes,
    ),
  links: () => get<{ links: SystemLink[] }>("/api/systems/links").then((r) => r.links),
  link: (business_system: string, connection: string) =>
    post<SystemLink>("/api/systems/links", { business_system, connection }),
  unlink: (id: string) => del<{ deleted: string }>(`/api/systems/links/${enc(id)}`),
};
