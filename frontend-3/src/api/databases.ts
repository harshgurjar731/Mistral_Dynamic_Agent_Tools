/**
 * Database connections — the Databases page and the build dialog's
 * "Connect a database" form.
 *
 * A password goes in once (on create, or when changed) and is stored with the
 * full connection URL in the vault (`<NAME>_URL`); nothing here ever returns it.
 */
import { del, get, patch, post } from "./client";

export type DatabaseEngine = "postgresql" | "mysql" | "mariadb" | "mssql" | "sqlite";
export type DatabaseAccess = "read_only" | "read_write";

export interface DatabaseEngineInfo {
  engine: DatabaseEngine;
  label: string;
  default_port: number | null;
  supports_schemas: boolean;
  driver_installed: boolean;
  pip: string;
}

export interface DatabaseColumn {
  name: string;
  type: string;
  nullable: boolean;
  primary_key: boolean;
}

export interface DatabaseTable {
  name: string;
  columns: DatabaseColumn[];
  error?: string;
}

export interface DatabaseQueryActivity {
  id: string;
  name: string;
  description: string;
  connection_name: string;
  sql: string;
  mode: "read" | "write";
  input_schema: Record<string, unknown>;
  output_schema: Record<string, unknown>;
  returns: "one" | "many";
  param_map: Record<string, string>;
  output_path: string;
  max_rows: number;
  workflow_name: string | null;
  capability_id: string | null;
  version: number;
}

export interface DatabaseConnection {
  id: string;
  /** What builds, tools and steps call it, e.g. CLAIMS_DB. */
  name: string;
  label: string;
  description: string;
  engine: DatabaseEngine;
  engine_label: string;
  host: string;
  port: number | null;
  database: string;
  username: string;
  schema_name: string;
  ssl_mode: string;
  options: Record<string, string>;
  access: DatabaseAccess;
  /** The vault entry holding the URL. */
  secret_name: string;
  allowed_tables: string[];
  status: "ok" | "failed" | "untested";
  last_error: string;
  last_tested_at: string | null;
  server_version: string;
  table_count: number;
  tables: string[];
  origin: "settings" | "build" | "import";
  origin_ref: string | null;
  created_at: string | null;
  updated_at: string | null;
  driver_installed: boolean;
  /** Single read only. */
  schema?: DatabaseTable[];
  queries?: DatabaseQueryActivity[];
  /** After a test. */
  test?: DatabaseTestResult;
}

export interface DatabaseTestResult {
  ok: boolean;
  error?: string;
  latency_ms: number;
  server_version?: string;
  tables: string[];
  table_count?: number;
  engine?: string;
  schema_error?: string;
}

export interface DatabaseForm {
  name: string;
  label?: string;
  description?: string;
  engine: DatabaseEngine;
  host?: string;
  port?: number | null;
  database?: string;
  username?: string;
  password?: string;
  /** Instead of the parts. */
  url?: string;
  schema_name?: string;
  ssl_mode?: string;
  options?: Record<string, string>;
  access?: DatabaseAccess;
  allowed_tables?: string[];
  save_untested?: boolean;
  origin?: "settings" | "build";
  origin_ref?: string | null;
}

export interface DatabasesOverview {
  connections: DatabaseConnection[];
  engines: DatabaseEngineInfo[];
  ssl_modes: string[];
  vault_enabled: boolean;
  admin_token_required: boolean;
}

export interface DatabasePreview {
  kind: "read";
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated: boolean;
}

export const databasesApi = {
  overview: () => get<DatabasesOverview>("/api/databases"),
  test: (form: DatabaseForm) => post<DatabaseTestResult>("/api/databases/test", form),
  create: (form: DatabaseForm) => post<DatabaseConnection>("/api/databases", form),
  get: (ref: string) => get<DatabaseConnection>(`/api/databases/${encodeURIComponent(ref)}`),
  update: (ref: string, body: Partial<DatabaseForm>) =>
    patch<DatabaseConnection>(`/api/databases/${encodeURIComponent(ref)}`, body),
  remove: (ref: string) => del<DatabaseConnection>(`/api/databases/${encodeURIComponent(ref)}`),
  retest: (ref: string) =>
    post<DatabaseConnection>(`/api/databases/${encodeURIComponent(ref)}/test`),
  preview: (ref: string, sql: string, params: Record<string, unknown> = {}) =>
    post<DatabasePreview>(`/api/databases/${encodeURIComponent(ref)}/preview`, { sql, params }),
  queries: (connection?: string) =>
    get<{ queries: DatabaseQueryActivity[] }>(
      "/api/databases/queries",
      connection ? { connection } : {},
    ),
  updateQuery: (name: string, body: { sql?: string; description?: string; max_rows?: number }) =>
    patch<DatabaseQueryActivity>(`/api/databases/queries/${encodeURIComponent(name)}`, body),
  removeQuery: (name: string) =>
    del<{ deleted: string }>(`/api/databases/queries/${encodeURIComponent(name)}`),
};
