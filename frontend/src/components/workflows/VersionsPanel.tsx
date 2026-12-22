import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  Loader2,
  ShieldAlert,
  Sparkles,
  XCircle,
} from "lucide-react";
import { errorMessage, QK, refusedGate, verificationApi } from "@/api";
import type {
  GapFill,
  Gate,
  ShadowReport,
  Stage,
  StagedVersion,
  VerificationReport,
  VerifyEvent,
} from "@/api/verification";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusPill } from "@/components/ui/StatusPill";
import { TableSkeleton } from "@/components/ui/Skeletons";
import type { StatusIdentity } from "@/lib/status";
import { formatTimestamp } from "@/lib/status";
import { useCanCall } from "@/lib/policy";
import { cn } from "@/lib/utils";

const STAGE: Record<Stage, StatusIdentity> = {
  draft: {
    label: "Draft",
    text: "text-muted-foreground",
    bg: "bg-muted/30",
    border: "border-border",
  },
  verified: {
    label: "Verified",
    text: "text-primary",
    bg: "bg-primary/10",
    border: "border-primary/30",
  },
  shadow: { label: "Shadow", text: "text-amber", bg: "bg-amber/10", border: "border-amber/30" },
  live: { label: "Live", text: "text-green", bg: "bg-green/10", border: "border-green/30" },
  retired: {
    label: "Retired",
    text: "text-muted-foreground",
    bg: "bg-muted/20",
    border: "border-border",
  },
};

const DRIFT: Record<string, StatusIdentity> = {
  at_risk: { label: "At risk", text: "text-amber", bg: "bg-amber/10", border: "border-amber/30" },
  blocked: { label: "Blocked", text: "text-red", bg: "bg-red/10", border: "border-red/30" },
};

/** Versions with their stage, verification and promotion (design §11–13). */
export function VersionsPanel({ workflowName }: { workflowName: string }) {
  const qc = useQueryClient();
  const canVerify = useCanCall("POST", `/api/workflows/${workflowName}/verify`);
  const canPromote = useCanCall("POST", `/api/workflows/${workflowName}/versions/1/promote`);
  const [report, setReport] = useState<VerificationReport | null>(null);
  const [gate, setGate] = useState<Gate | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [gapFill, setGapFill] = useState<GapFill | null>(null);
  const [shadowOf, setShadowOf] = useState<number | null>(null);
  const stopStream = useRef<(() => void) | null>(null);
  useEffect(() => () => stopStream.current?.(), []);

  const stages = useQuery({
    queryKey: QK.workflowStages(workflowName),
    queryFn: () => verificationApi.stages(workflowName),
  });
  const runs = useQuery({
    queryKey: QK.workflowVerifications(workflowName),
    queryFn: () => verificationApi.runs(workflowName),
  });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: QK.workflowStages(workflowName) });
    qc.invalidateQueries({ queryKey: QK.workflowVerifications(workflowName) });
    qc.invalidateQueries({ queryKey: QK.workflowVersions(workflowName) });
  };

  const verify = useMutation({
    mutationFn: (version?: number) => {
      // Live progress: each scenario's result as it finishes (POST …/verify/stream).
      setProgress({ version, total: null, done: [], running: [] });
      const { done, stop } = verificationApi.verifyStream(workflowName, version, (e: VerifyEvent) =>
        setProgress((p) => (p ? step(p, e) : p)),
      );
      stopStream.current = stop;
      return done.finally(() => {
        stopStream.current = null;
      });
    },
    onSettled: () => setProgress(null),
    onSuccess: (r) => {
      setReport(r);
      setGate(null);
      setGapFill(null);
      if (r.status === "passed")
        toast.success(`Version ${r.version} verified: ${r.passed}/${r.total} scenarios`);
      else toast.error(`Version ${r.version}: ${r.passed}/${r.total} scenarios passed`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const promote = useMutation({
    mutationFn: ({
      version,
      target,
    }: {
      version: number;
      target: "verified" | "shadow" | "live";
    }) => verificationApi.promote(workflowName, version, target),
    onSuccess: (v) => {
      setGate(null);
      toast.success(`Version ${v.version_no} is now ${v.stage}`);
      refresh();
    },
    onError: (e) => {
      const refused = refusedGate(e);
      if (refused) setGate(refused);
      toast.error(errorMessage(e));
    },
  });

  const retire = useMutation({
    mutationFn: (version: number) => verificationApi.retire(workflowName, version),
    onSuccess: (v) => {
      toast.success(`Version ${v.version_no} retired`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const fillGaps = useMutation({
    mutationFn: () => verificationApi.fillGaps(workflowName),
    onSuccess: (r) => {
      setGapFill(r);
      if (r.added.length)
        toast.success(`${r.added.length} scenario(s) added for coverage gaps — verify again`);
      else toast.error("No scenario for the gaps could be bound to real rows");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const repair = useMutation({
    mutationFn: (version: number) => verificationApi.repair(workflowName, version),
    onSuccess: (r) => {
      if (r.status === "proposed")
        toast.success(`Version ${r.version} proposed: verify it, then promote it`);
      else toast.error(`No repair proposed (${r.status})`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const versions = stages.data?.versions ?? [];
  const latest = report ?? runs.data?.[0] ?? null;
  const busy =
    verify.isPending ||
    promote.isPending ||
    retire.isPending ||
    repair.isPending ||
    fillGaps.isPending;

  return (
    <div className="space-y-4 p-5">
      {stages.data?.blocked ? (
        <div className="flex items-start gap-2 rounded-xl border border-red/30 bg-red/10 p-3 text-xs text-red">
          <ShieldAlert className="mt-0.5 size-3.5 shrink-0" />
          <span>
            The live version starts no runs: {stages.data.blocked}. Repair it, or promote another
            version.
          </span>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <p className="text-xs text-muted-foreground">
          Runs use{" "}
          {stages.data?.live ? (
            <span className="font-medium text-foreground">version {stages.data.live} (live)</span>
          ) : (
            <span className="font-medium text-foreground">
              the working definition (nothing promoted yet)
            </span>
          )}
          {stages.data?.shadow ? <> · version {stages.data.shadow} runs in shadow</> : null}
        </p>
        {canVerify ? (
          <Button
            size="sm"
            variant="outline"
            className="ml-auto"
            disabled={busy}
            onClick={() => verify.mutate(undefined)}
          >
            {verify.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Verify the working definition
          </Button>
        ) : null}
      </div>

      {stages.isLoading ? (
        <TableSkeleton rows={3} />
      ) : versions.length === 0 ? (
        <EmptyState
          title="No versions yet."
          description="Verify the workflow to record its first version."
        />
      ) : (
        <ul className="space-y-2">
          {versions.slice(0, 12).map((v) => (
            <VersionRow
              key={v.version_no}
              v={v}
              busy={busy}
              canVerify={canVerify}
              canPromote={canPromote}
              onVerify={() => verify.mutate(v.version_no)}
              onPromote={(target) => promote.mutate({ version: v.version_no, target })}
              onRetire={() => retire.mutate(v.version_no)}
              onRepair={() => repair.mutate(v.version_no)}
              onShadow={() => setShadowOf(shadowOf === v.version_no ? null : v.version_no)}
              showingShadow={shadowOf === v.version_no}
            />
          ))}
        </ul>
      )}

      {progress ? <ProgressView progress={progress} /> : null}
      {shadowOf !== null ? <ShadowView workflowName={workflowName} version={shadowOf} /> : null}
      {gate ? <GateView gate={gate} /> : null}
      {latest && !progress ? (
        <ReportView
          report={latest}
          canFill={canVerify}
          filling={fillGaps.isPending}
          onFill={() => fillGaps.mutate()}
          fill={gapFill}
        />
      ) : null}
    </div>
  );
}

function VersionRow({
  v,
  busy,
  canVerify,
  canPromote,
  onVerify,
  onPromote,
  onRetire,
  onRepair,
  onShadow,
  showingShadow,
}: {
  v: StagedVersion;
  busy: boolean;
  canVerify: boolean;
  canPromote: boolean;
  onVerify: () => void;
  onPromote: (target: "verified" | "shadow" | "live") => void;
  onRetire: () => void;
  onRepair: () => void;
  onShadow: () => void;
  showingShadow: boolean;
}) {
  const drift = v.drift_status && v.drift_status !== "ok" ? DRIFT[v.drift_status] : null;
  const changes = v.drift_detail?.changes?.filter((c) => c.effect !== "ok") ?? [];
  return (
    <li className="rounded-xl border border-border bg-background-elevated/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-foreground">v{v.version_no}</span>
        <StatusPill identity={STAGE[v.stage] ?? STAGE.draft} size="xs" />
        {drift ? <StatusPill identity={drift} size="xs" /> : null}
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
          {v.label} · {formatTimestamp(v.stage_changed_at ?? v.created_at)}
          {v.promoted_by ? ` · ${v.promoted_by.replace(/^\w+:/, "")}` : ""}
        </span>
        <div className="flex flex-wrap gap-1.5">
          {canVerify && v.stage !== "retired" ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onVerify}>
              Verify
            </Button>
          ) : null}
          {canPromote && (v.stage === "draft" || v.stage === "retired") ? (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => onPromote("verified")}
            >
              Promote
            </Button>
          ) : null}
          {canPromote && v.stage === "verified" ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => onPromote("shadow")}>
              Shadow
            </Button>
          ) : null}
          {v.stage === "shadow" || v.stage === "live" ? (
            <Button size="sm" variant={showingShadow ? "secondary" : "ghost"} onClick={onShadow}>
              <Eye className="size-3.5" />
              Shadow report
            </Button>
          ) : null}
          {canPromote && (v.stage === "verified" || v.stage === "shadow") ? (
            <Button size="sm" disabled={busy} onClick={() => onPromote("live")}>
              Go live
            </Button>
          ) : null}
          {canVerify && drift ? (
            <Button size="sm" variant="outline" disabled={busy} onClick={onRepair}>
              Repair
            </Button>
          ) : null}
          {canPromote && v.stage !== "retired" && v.stage !== "draft" ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onRetire}>
              Retire
            </Button>
          ) : null}
        </div>
      </div>
      {changes.length > 0 ? (
        <ul className="mt-2 space-y-1">
          {changes.slice(0, 6).map((c, i) => (
            <li
              key={i}
              className={cn("text-[11px]", c.effect === "blocked" ? "text-red" : "text-amber")}
            >
              {c.reason}
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

function GateView({ gate }: { gate: Gate }) {
  return (
    <div className="rounded-xl border border-border bg-background-elevated/60 p-3">
      <p className="mb-2 text-xs font-medium text-foreground">
        Promotion gate for version {gate.version}
      </p>
      <ul className="space-y-1">
        {gate.items.map((i) => (
          <li key={i.id} className="flex items-start gap-2 text-xs">
            {i.ok ? (
              <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-green" />
            ) : (
              <XCircle className="mt-0.5 size-3.5 shrink-0 text-red" />
            )}
            <span>
              <span className="text-foreground">{i.title}</span>
              {i.detail ? <span className="text-muted-foreground"> — {i.detail}</span> : null}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ReportView({
  report,
  canFill,
  filling,
  onFill,
  fill,
}: {
  report: VerificationReport;
  canFill: boolean;
  filling: boolean;
  onFill: () => void;
  fill: GapFill | null;
}) {
  return (
    <div className="rounded-xl border border-border bg-background-elevated/60 p-3">
      <p className="mb-2 text-xs font-medium text-foreground">
        Verification of version {report.version}: {report.passed}/{report.total} scenarios passed
        {report.isolation ? (
          <span className="text-muted-foreground"> · code isolation {report.isolation}</span>
        ) : null}
      </p>
      {report.coverage?.missing?.length ? (
        <div className="mb-2 flex flex-wrap items-start gap-2 text-[11px] text-amber">
          <AlertTriangle className="mt-0.5 size-3 shrink-0" />
          <span className="min-w-0 flex-1">
            Not reached by a passing scenario: {report.coverage.missing.join(", ")}
          </span>
          {canFill ? (
            <Button size="sm" variant="outline" disabled={filling} onClick={onFill}>
              {filling ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Sparkles className="size-3.5" />
              )}
              Add scenarios for these
            </Button>
          ) : null}
        </div>
      ) : null}
      {fill ? <GapFillView fill={fill} /> : null}
      <ul className="space-y-1.5">
        {(report.scenarios ?? []).map((s) => (
          <li key={s.id} className="text-xs">
            <div className="flex items-center gap-2">
              {s.passed ? (
                <CheckCircle2 className="size-3.5 shrink-0 text-green" />
              ) : s.inconclusive ? (
                <AlertTriangle className="size-3.5 shrink-0 text-amber" />
              ) : (
                <XCircle className="size-3.5 shrink-0 text-red" />
              )}
              <span className="text-foreground">{s.title || s.id}</span>
              {s.source && s.source !== "user" ? (
                <span className="text-[10px] text-muted-foreground">({s.source})</span>
              ) : null}
            </div>
            {!s.passed && s.problems.length > 0 ? (
              <ul className="mt-1 ml-5 space-y-0.5">
                {s.problems.slice(0, 4).map((p, i) => (
                  <li key={i} className="text-[11px] text-muted-foreground">
                    {p}
                    {s.attributions[i]?.step ? (
                      <span className="text-foreground"> — fix step {s.attributions[i].step}</span>
                    ) : null}
                  </li>
                ))}
              </ul>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

interface Progress {
  version: number | undefined;
  total: number | null;
  done: { id: string; passed: boolean }[];
  running: string[];
}

function step(p: Progress, e: VerifyEvent): Progress {
  if (e.type === "start") return { ...p, version: e.version, total: e.scenarios };
  if (e.type === "scenario_start") return { ...p, running: [...p.running, e.id] };
  if (e.type === "scenario")
    return {
      ...p,
      running: p.running.filter((id) => id !== e.id),
      done: [...p.done, { id: e.id, passed: Boolean(e.passed) }],
    };
  return p;
}

function ProgressView({ progress }: { progress: Progress }) {
  const total = progress.total ?? 0;
  const pct = total ? Math.round((progress.done.length / total) * 100) : 0;
  return (
    <div
      className="rounded-xl border border-border bg-background-elevated/60 p-3"
      aria-live="polite"
    >
      <p className="mb-2 flex items-center gap-2 text-xs font-medium text-foreground">
        <Loader2 className="size-3.5 animate-spin" />
        Verifying{progress.version ? ` version ${progress.version}` : ""}:{" "}
        {total
          ? `${progress.done.length} of ${total} scenarios`
          : "preparing copies of the databases"}
      </p>
      <div className="mb-2 h-1.5 overflow-hidden rounded-full bg-muted/40">
        <div className="h-full bg-primary transition-all" style={{ width: `${pct}%` }} />
      </div>
      <ul className="flex flex-wrap gap-1.5 text-[11px]">
        {progress.done.map((d) => (
          <li
            key={d.id}
            className={cn(
              "flex items-center gap-1 rounded-md border px-1.5 py-0.5",
              d.passed ? "border-green/30 text-green" : "border-red/30 text-red",
            )}
          >
            {d.passed ? <CheckCircle2 className="size-3" /> : <XCircle className="size-3" />}
            {d.id}
          </li>
        ))}
        {progress.running.map((id) => (
          <li
            key={id}
            className="flex items-center gap-1 rounded-md border border-border px-1.5 py-0.5 text-muted-foreground"
          >
            <Loader2 className="size-3 animate-spin" />
            {id}
          </li>
        ))}
      </ul>
    </div>
  );
}

function GapFillView({ fill }: { fill: GapFill }) {
  return (
    <div className="mb-2 rounded-lg border border-border p-2 text-[11px]">
      {fill.added.length ? (
        <p className="text-foreground">
          Added (the model's, so their guesses only warn until you approve them):{" "}
          {fill.added.map((a) => `${a.title} → ${a.target}`).join("; ")}
        </p>
      ) : null}
      {fill.rejected.length ? (
        <ul className="mt-1 space-y-0.5 text-muted-foreground">
          {fill.rejected.map((r, i) => (
            <li key={i}>
              Not added — {r.name}
              {r.target ? ` (${r.target})` : ""}: {r.why}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** The shadow period of a version: its runs beside the live runs they shadowed. */
function ShadowView({ workflowName, version }: { workflowName: string; version: number }) {
  const q = useQuery<ShadowReport>({
    queryKey: ["workflows", workflowName, "shadow", version],
    queryFn: () => verificationApi.shadow(workflowName, version),
  });
  if (q.isLoading) return <TableSkeleton rows={2} />;
  if (!q.data) return null;
  const r = q.data;
  return (
    <div className="rounded-xl border border-border bg-background-elevated/60 p-3">
      <p className="mb-1 flex items-center gap-2 text-xs font-medium text-foreground">
        {r.passed ? (
          <CheckCircle2 className="size-3.5 text-green" />
        ) : (
          <AlertTriangle className="size-3.5 text-amber" />
        )}
        Shadow of version {r.version}: {r.runs} of {r.needed_runs} runs · {r.days} of{" "}
        {r.needed_days} days
      </p>
      {r.reason ? <p className="mb-2 text-[11px] text-muted-foreground">{r.reason}</p> : null}
      {r.writes_per_run ? (
        <p className="mb-2 text-[11px] text-muted-foreground">
          Writes it would have made per run (simulated): {r.writes_per_run.min}–
          {r.writes_per_run.max}
        </p>
      ) : null}
      {r.regressions.length ? (
        <div className="mb-2">
          <p className="text-[11px] font-medium text-red">Failed where the live run completed</p>
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {r.regressions.map((g) => (
              <li key={g.shadow} className="text-muted-foreground">
                {g.failed_steps?.length ? `steps ${g.failed_steps.join(", ")}` : "failed"}
                {g.error ? ` — ${g.error}` : ""}
                {g.live ? (
                  <span className="font-mono"> · live run {g.live.slice(0, 8)}</span>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {r.differing_decisions.length ? (
        <table className="w-full text-left text-[11px]">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-2 font-medium">Step</th>
              <th className="py-1 pr-2 font-medium">This version decided</th>
              <th className="py-1 pr-2 font-medium">Live decided</th>
              <th className="py-1 font-medium">Live run</th>
            </tr>
          </thead>
          <tbody>
            {r.differing_decisions.map((d, i) => (
              <tr key={i} className="border-t border-border">
                <td className="py-1 pr-2 font-mono">{d.step}</td>
                <td className="py-1 pr-2 text-amber">{JSON.stringify(d.shadow)}</td>
                <td className="py-1 pr-2">{JSON.stringify(d.live)}</td>
                <td className="py-1 font-mono">{d.live_execution?.slice(0, 8) ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : r.runs ? (
        <p className="text-[11px] text-muted-foreground">Every decision matched the live runs.</p>
      ) : null}
    </div>
  );
}
