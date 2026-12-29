/**
 * What a refine turn has to say about an error: the one being fixed, what
 * stopped the turn, whether the fix was tried and worked, what is still wrong,
 * and the turn's log.
 *
 * Error text is shown as it was reported — in full, never replaced by a general
 * phrase — because it is what the person needs to decide what to do next.
 */
import { useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  CircleSlash,
  Copy,
  RotateCcw,
  ScrollText,
  Stethoscope,
  XCircle,
} from "lucide-react";
import type {
  RevisionDiagnosis,
  RevisionLogRow,
  RevisionProblem,
  RevisionProof,
  RevisionValidation,
} from "@/types";
import { Button } from "@/components/ui/button";
import { toast } from "@/lib/notify";
import { cn } from "@/lib/utils";

/** Longer than this, an error starts folded to the part that names its cause. */
const LONG_ERROR = 320;

/** The part of a long error that names its cause: a traceback's last line, else its start. */
function causeOf(text: string): string {
  if (/Traceback \(most recent call last\)/.test(text)) {
    const last = text.trim().split("\n").at(-1)?.trim() ?? "";
    if (last) return last.length > LONG_ERROR ? `${last.slice(0, LONG_ERROR)}…` : last;
  }
  return `${text.slice(0, LONG_ERROR).trimEnd()}…`;
}

/** An error's own words, foldable when long. */
export function ErrorText({ text, tone = "red" }: { text: string; tone?: "red" | "amber" }) {
  const [open, setOpen] = useState(false);
  const long = text.length > LONG_ERROR;
  const shown = !long || open ? text : causeOf(text);
  return (
    <div>
      <pre
        className={cn(
          "custom-scrollbar max-h-64 overflow-auto rounded-md border px-2 py-1.5 font-mono text-[10px] leading-relaxed break-words whitespace-pre-wrap",
          tone === "red"
            ? "border-red/20 bg-red/5 text-red"
            : "border-amber/20 bg-amber/5 text-amber",
        )}
      >
        {shown}
      </pre>
      {long ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="mt-1 text-[10px] text-muted-foreground underline hover:text-foreground"
        >
          {open ? "Show less" : "Show the whole error"}
        </button>
      ) : null}
    </div>
  );
}

function Row({
  icon: Icon,
  tone,
  title,
  children,
}: {
  icon: typeof Check;
  tone: string;
  title: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="flex gap-2 text-[11px] leading-relaxed">
      <Icon className={cn("mt-0.5 size-3.5 shrink-0", tone)} />
      <div className="min-w-0 flex-1 space-y-1 break-words">
        <p className="font-medium text-foreground">{title}</p>
        {children}
      </div>
    </div>
  );
}

/** The failed run a turn works from: which step, and its error. */
export function DiagnosisCard({ diagnosis }: { diagnosis: RevisionDiagnosis }) {
  const failed = diagnosis.failed_steps ?? [];
  return (
    <div className="space-y-2 rounded-xl border border-border/50 bg-background-elevated/40 px-3 py-2.5">
      {diagnosis.unreadable ? (
        <Row icon={AlertTriangle} tone="text-amber" title="The failed run could not be read">
          <ErrorText text={diagnosis.unreadable} tone="amber" />
        </Row>
      ) : null}
      {failed.map((f, i) => (
        <Row
          key={`${f.step_id ?? "run"}-${i}`}
          icon={Stethoscope}
          tone="text-amber"
          title={
            f.step_id ? (
              <>
                The error in <code className="font-mono break-all">{f.step_id}</code>
              </>
            ) : (
              "The error in the run"
            )
          }
        >
          <ErrorText text={f.error || "The step failed without saying why."} tone="amber" />
        </Row>
      ))}
      {diagnosis.outdated ? (
        <p className="text-[10px] leading-relaxed text-muted-foreground">
          The workflow was saved again after this run, so this may already be fixed.
        </p>
      ) : null}
      {diagnosis.execution_id ? (
        <Link
          to="/logs/execution/$executionId"
          params={{ executionId: diagnosis.execution_id }}
          className="inline-block text-[10px] text-primary hover:underline"
        >
          Open the failed run
        </Link>
      ) : null}
    </div>
  );
}

/** Why a turn made no change, and what to do about it. */
export function ProblemCard({
  problem,
  onRetry,
}: {
  problem: RevisionProblem;
  onRetry?: (() => void) | undefined;
}) {
  // Not a fault of the workflow or the request: said calmly.
  const calm = ["service_failure", "guardrail", "no_change", "stopped"].includes(problem.kind);
  return (
    <div className="space-y-2">
      <p
        className={cn(
          "flex items-center gap-1.5 text-[13px] font-semibold",
          calm ? "text-amber" : "text-red",
        )}
      >
        <AlertTriangle className="size-3.5 shrink-0" /> {problem.title}
      </p>
      <ErrorText text={problem.message} tone={calm ? "amber" : "red"} />
      {problem.next_step ? (
        <p className="text-xs leading-relaxed text-foreground/90">
          <span className="font-medium">What to do: </span>
          {problem.next_step}
        </p>
      ) : null}
      {onRetry && problem.retry ? (
        <Button variant="outline" size="sm" className="h-7 text-xs" onClick={onRetry}>
          <RotateCcw className="size-3" /> Try again
        </Button>
      ) : null}
    </div>
  );
}

/** Whether the fix was run on the step that failed, and what came of it. */
export function ProofCard({ proof }: { proof: RevisionProof }) {
  if (proof.status === "passed") {
    return (
      <Row
        icon={CheckCircle2}
        tone="text-emerald"
        title="Tried on the step that failed: it works now"
      >
        <p className="text-[10px] text-muted-foreground">
          Ran {proof.steps.join(", ")} again with what the failed run gave it.
        </p>
      </Row>
    );
  }
  if (proof.status === "failed") {
    return (
      <Row
        icon={XCircle}
        tone="text-red"
        title={
          <>
            Tried on the failed run: <code className="font-mono">{proof.step_id}</code> still fails
          </>
        }
      >
        <ErrorText text={proof.error ?? ""} />
      </Row>
    );
  }
  return (
    <Row icon={CircleSlash} tone="text-muted-foreground" title="The fix was not tried yet">
      <p className="text-[10px] text-muted-foreground">
        Because {proof.reason}. Run the workflow after applying to check it.
      </p>
    </Row>
  );
}

/** The errors the workflow would still have, each in words. */
export function RemainingErrors({ validation }: { validation: RevisionValidation | null }) {
  const errors = validation?.issues?.filter((i) => i.severity === "error") ?? [];
  if (!errors.length) return null;
  const isNew = new Set(validation?.introduced.map((i) => `${i.code}:${i.step_id}`));
  return (
    <ul className="space-y-1 rounded-lg border border-red/20 bg-red/5 px-2.5 py-2">
      {errors.map((e, i) => (
        <li key={i} className="flex gap-1.5 text-[10px] leading-relaxed text-red">
          <AlertTriangle className="mt-0.5 size-2.5 shrink-0" />
          <span className="min-w-0 break-words">
            {e.step_id ? <code className="font-mono">{e.step_id}: </code> : null}
            {e.message}
            {isNew.has(`${e.code}:${e.step_id}`) ? " (new with this change)" : ""}
          </span>
        </li>
      ))}
    </ul>
  );
}

const LEVEL_TONE: Record<string, string> = {
  error: "text-red",
  critical: "text-red",
  warning: "text-amber",
};

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

/** The turn's log, folded, with a way to copy all of it. */
export function TurnLog({ rows }: { rows: RevisionLogRow[] }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  if (!rows.length) return null;
  const problems = rows.filter((r) => LEVEL_TONE[r.level]).length;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(
        rows.map((r) => `${seconds(r.ms)}\t${r.level}\t${r.message}`).join("\n"),
      );
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("The browser did not allow copying — select the lines instead.");
    }
  };
  return (
    <div>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-1 text-[10px] font-semibold tracking-wider text-muted-foreground uppercase transition hover:text-foreground"
        >
          <ChevronDown className={cn("size-3 transition-transform", !open && "-rotate-90")} />
          <ScrollText className="size-3" /> Log
          <span className="font-normal tracking-normal normal-case">
            {rows.length} lines{problems ? `, ${problems} to look at` : ""}
          </span>
        </button>
        {open ? (
          <button
            type="button"
            onClick={() => void copy()}
            className="inline-flex items-center gap-1 text-[10px] text-muted-foreground hover:text-foreground"
          >
            {copied ? <Check className="size-2.5" /> : <Copy className="size-2.5" />}
            {copied ? "Copied" : "Copy"}
          </button>
        ) : null}
      </div>
      {open ? (
        <ol className="custom-scrollbar mt-2 max-h-64 space-y-0.5 overflow-auto rounded-md border border-border/50 bg-background-elevated/40 px-2 py-1.5 font-mono text-[10px] leading-relaxed">
          {rows.map((r, i) => (
            <li key={i} className="flex gap-2">
              <span className="w-10 shrink-0 text-right text-muted-foreground/70 tabular-nums">
                {seconds(r.ms)}
              </span>
              <span
                className={cn(
                  "min-w-0 break-words",
                  LEVEL_TONE[r.level] ?? "text-muted-foreground",
                )}
              >
                {r.message}
              </span>
            </li>
          ))}
        </ol>
      ) : null}
    </div>
  );
}
