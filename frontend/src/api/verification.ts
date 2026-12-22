import { del, get, post } from "./client";
import { createSSEStream } from "./sse";

/**
 * Verification, promotion and drift (design §11–13).
 *
 * A version is verified on copies of its databases (or in simulate mode),
 * promoted through a gate — verified → shadow (optional) → live — and marked
 * at risk or blocked when a database it uses changes under it.
 */
const base = (name: string) => `/api/workflows/${encodeURIComponent(name)}`;

export type Stage = "draft" | "verified" | "shadow" | "live" | "retired";
export type DriftStatus = "ok" | "at_risk" | "blocked";

export interface DriftChange {
  connection: string;
  entity: string;
  field?: string;
  change: string;
  class: string;
  detail: string;
  effect: DriftStatus;
  step: string | null;
  reason: string;
}

export interface StagedVersion {
  version_no: number;
  label: string;
  source: string;
  step_count: number;
  created_at: string | null;
  stage: Stage;
  stage_changed_at: string | null;
  promoted_by: string | null;
  drift_status: DriftStatus | null;
  drift_detail: { changes: DriftChange[]; checked_at?: string } | null;
  has_manifest: boolean;
}

export interface Stages {
  versions: StagedVersion[];
  live: number | null;
  blocked: string | null;
  shadow: number | null;
}

export interface Attribution {
  target: string;
  step: string | null;
  kind: string;
  reason: string;
}

export interface ScenarioOutcome {
  id: string;
  title?: string;
  source?: string;
  passed: boolean;
  inconclusive: boolean;
  problems: string[];
  warnings: string[];
  attributions: Attribution[];
  status?: string;
  execution_id?: string;
}

export interface VerificationReport {
  run_id: string;
  workflow: string;
  version: number;
  kind?: string;
  status: "passed" | "failed" | "inconclusive" | "running" | string;
  passed: number;
  total: number;
  inconclusive?: number;
  scenarios: ScenarioOutcome[];
  coverage?: { covered: string[]; missing: string[] };
  untrusted?: string[];
  isolation?: string;
  started_at?: string;
  finished_at?: string;
}

export interface GateItem {
  id: string;
  title: string;
  ok: boolean;
  detail: string;
}

export interface Gate {
  workflow: string;
  version: number;
  ok: boolean;
  items: GateItem[];
}

export interface Scenario {
  id: string;
  title: string;
  source: string;
  approved_by: string | null;
  status: string;
  [key: string]: unknown;
}

export interface CoverageTarget {
  id: string;
  kind: "decision" | "effect";
  step: string;
  rule?: number;
  then?: unknown;
}

export interface GapFill {
  gaps: CoverageTarget[];
  added: { id: string; target: string; title: string }[];
  rejected: { name: string; target?: string; why: string }[];
}

export interface ShadowReport {
  workflow: string;
  version: number;
  runs: number;
  needed_runs: number;
  days: number;
  needed_days: number;
  passed: boolean;
  reason: string;
  regressions: { shadow: string; live: string | null; failed_steps?: string[]; error?: string }[];
  differing_decisions: {
    step: string;
    shadow: unknown;
    live: unknown;
    live_execution: string | null;
  }[];
  writes_per_run: { min: number; max: number } | null;
}

/** One event of a streamed verification (``POST …/verify/stream``). */
export type VerifyEvent =
  | { type: "start"; run_id: string; version: number; scenarios: number }
  | { type: "scenario_start"; id: string }
  | { type: "scenario"; id: string; passed: boolean; [key: string]: unknown }
  | { type: "report"; report: VerificationReport }
  | { type: "error"; kind: string; detail: string };

/**
 * Verify with live progress. Calls ``onEvent`` for each event and resolves
 * with the report (rejects with the server's reason). ``stop`` stops listening;
 * the verification itself carries on and its report is kept.
 */
function verifyStream(
  name: string,
  version: number | undefined,
  onEvent: (e: VerifyEvent) => void,
): { done: Promise<VerificationReport>; stop: () => void } {
  let stop = () => {};
  const done = new Promise<VerificationReport>((resolve, reject) => {
    let report: VerificationReport | null = null;
    let failure: string | null = null;
    stop = createSSEStream(`${base(name)}/verify/stream`, {
      method: "POST",
      body: version ? { version } : {},
      onEvent: (e) => {
        let data: Record<string, unknown> = {};
        try {
          data = JSON.parse(e.data) as Record<string, unknown>;
        } catch {
          return;
        }
        if (e.type === "report") {
          report = data as unknown as VerificationReport;
          onEvent({ type: "report", report });
        } else if (e.type === "error") {
          failure = String(data["detail"] ?? "Verification failed");
          onEvent({ type: "error", kind: String(data["kind"] ?? ""), detail: failure });
        } else if (e.type === "start" || e.type === "scenario_start" || e.type === "scenario") {
          onEvent({ ...(data as object), type: e.type } as VerifyEvent);
        }
      },
      onDone: () =>
        report
          ? resolve(report)
          : reject(new Error(failure ?? "The verification stream ended early")),
      onError: (err) => reject(err instanceof Error ? err : new Error(String(err))),
    });
  });
  return { done, stop: () => stop() };
}

export const verificationApi = {
  verifyStream,
  coverageGaps: (name: string) =>
    get<{ gaps: CoverageTarget[] }>(`${base(name)}/coverage/gaps`).then((r) => r.gaps),
  fillGaps: (name: string, count = 3) => post<GapFill>(`${base(name)}/coverage/gaps`, { count }),
  shadow: (name: string, version: number) =>
    get<ShadowReport>(`${base(name)}/versions/${version}/shadow`),
  stages: (name: string) => get<Stages>(`${base(name)}/stages`),
  verify: (name: string, version?: number) =>
    post<VerificationReport>(`${base(name)}/verify`, version ? { version } : {}),
  runs: (name: string) =>
    get<{ runs: VerificationReport[] }>(`${base(name)}/verifications`).then((r) => r.runs),
  report: (name: string, runId: string) =>
    get<VerificationReport>(`${base(name)}/verifications/${runId}`),
  gate: (name: string, version: number) => get<Gate>(`${base(name)}/versions/${version}/gate`),
  promote: (
    name: string,
    version: number,
    target: "verified" | "shadow" | "live",
    acceptSimulate?: string[],
  ) =>
    post<StagedVersion>(`${base(name)}/versions/${version}/promote`, {
      target,
      accept_simulate: acceptSimulate,
    }),
  retire: (name: string, version: number) =>
    post<StagedVersion>(`${base(name)}/versions/${version}/retire`),
  drift: (name: string, version: number) =>
    get<{ status: DriftStatus; changes: DriftChange[] }>(`${base(name)}/versions/${version}/drift`),
  repair: (name: string, version: number) =>
    post<{
      status: string;
      version?: number;
      steps: Record<string, { status: string; reason?: string }>;
    }>(`${base(name)}/versions/${version}/repair`),
  scenarios: (name: string) =>
    get<{ scenarios: Scenario[] }>(`${base(name)}/scenarios`).then((r) => r.scenarios),
  approveScenario: (name: string, id: string) =>
    post<Scenario>(`${base(name)}/scenarios/${id}/approve`),
  retireScenario: (name: string, id: string) =>
    del<{ retired: string }>(`${base(name)}/scenarios/${id}`),
};

/** The gate a refused promotion (HTTP 409) carries, when it carries one. */
export function refusedGate(err: unknown): Gate | null {
  const detail = (err as { response?: { data?: { detail?: { gate?: Gate } } } })?.response?.data
    ?.detail;
  return detail && typeof detail === "object" && detail.gate ? detail.gate : null;
}
