/**
 * Connection gateway — the record of every call a workflow step or agent made
 * to a connected system (backend `app/gateway`, `/api/gateway`).
 */
import { del, get, post } from "./client";

export interface GatewayCall {
  id: string;
  call_id: string;
  actor: string | null;
  workflow: string | null;
  run_id: string | null;
  step_id: string | null;
  attempt: number | null;
  /** `<CONNECTION>.<operation>`, e.g. O2C_DB.fetch_erp_shipment_context */
  op_ref: string;
  op_version: number | null;
  /** live | simulate */
  mode: string;
  /** none | read | write | external */
  effect: string | null;
  decision: "allowed" | "denied";
  deny_reason: string | null;
  status: "success" | "error";
  error_type: string | null;
  message: string | null;
  rows: number | null;
  bytes: number | null;
  ms: number | null;
  idempotency_key: string | null;
  idempotent_replay: boolean;
  args_preview: string | null;
  result_preview: string | null;
  /** live | simulated */
  provenance: string | null;
  created_at: string | null;
}

/** A connection the gateway holds: a database (from the Databases page) or an API, connector, queue, directory … */
export interface GatewayConnection {
  id: string;
  name: string;
  adapter: string;
  label: string;
  description: string;
  config: Record<string, unknown>;
  secret_name: string;
  auth: { kind: string; [key: string]: unknown };
  access: "read_only" | "read_write";
  environment: string;
  policy: Record<string, unknown>;
  status: string;
  last_error: string;
}

export interface GatewayOperation {
  ref: string;
  connection: string;
  name: string;
  source: string;
  /** none | read | write | external */
  effect: string;
  input_schema: Record<string, unknown>;
  output_schema: Record<string, unknown>;
  definition: Record<string, unknown>;
  idempotency: string;
  probe: string;
  version: number;
  status: string;
}

export interface ConnectionForm {
  name: string;
  adapter: string;
  label?: string;
  description?: string;
  config: Record<string, unknown>;
  auth: { kind: string; [key: string]: unknown };
  secret_name?: string;
  access: "read_only" | "read_write";
  environment?: string;
}

export interface MigrationPlan {
  migrated: { step: string; operation: string; kind: string }[];
  skipped: { step: string; reason: string }[];
  legacy_http: { tool: string; reaches: string; candidate_operations: string[] }[];
  saved?: boolean;
}

const enc = encodeURIComponent;

export const gatewayApi = {
  calls: (params: { run_id?: string; step_id?: string; op_ref?: string; limit?: number }) =>
    get<{ calls: GatewayCall[] }>("/api/gateway/calls", params),
  connections: () =>
    get<{ enabled: boolean; connections: GatewayConnection[] }>("/api/gateway/connections"),
  saveConnection: (form: ConnectionForm) =>
    post<GatewayConnection>("/api/gateway/connections", form),
  deleteConnection: (name: string) =>
    del<{ deleted: string }>(`/api/gateway/connections/${enc(name)}`),
  testConnection: (name: string) =>
    post<{ ok: boolean; message?: string; [key: string]: unknown }>(
      `/api/gateway/connections/${enc(name)}/test`,
    ),
  discover: (name: string) =>
    post<Record<string, unknown>>(`/api/gateway/connections/${enc(name)}/discover`),
  operations: (connection: string) =>
    get<{ operations: GatewayOperation[] }>("/api/gateway/operations", { connection }).then(
      (r) => r.operations,
    ),
  migrationPlan: (workflow: string) =>
    get<MigrationPlan>(`/api/gateway/workflows/${enc(workflow)}/migration`),
  migrate: (workflow: string) =>
    post<MigrationPlan>(`/api/gateway/workflows/${enc(workflow)}/migration`),
};
