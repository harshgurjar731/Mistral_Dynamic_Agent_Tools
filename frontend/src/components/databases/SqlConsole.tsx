/**
 * Run SQL on a connected database — typed in, or uploaded as .sql files.
 *
 * Any number of statements in one go: CREATE TABLE, INSERT, COPY … FROM stdin,
 * DO blocks, functions. By default the whole run is one transaction, so a
 * failure part-way undoes everything. A test run executes the script and then
 * undoes it. Statements that drop or empty tables are listed for confirmation
 * before anything runs. A read-only connection runs SELECT only.
 *
 * Backend: POST /api/gateway/databases/{name}/sql and /sql/files
 * (app/db_connections/console.py).
 */
import { useState, type DragEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  FileCode2,
  Loader2,
  Play,
  RotateCcw,
  SquareTerminal,
  Upload,
  X,
} from "lucide-react";
import { databasesApi, errorMessage, QK } from "@/api";
import type { SqlRunOptions, SqlRunResult, SqlStatementResult } from "@/api/databases";
import { GlassPanel } from "@/components/glass/GlassPanel";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

const SQL_SUFFIXES = [".sql", ".txt", ".psql", ".pgsql", ".ddl", ".dml"];
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;

type Mode = "write" | "upload";
type Job = { kind: "sql"; sql: string } | { kind: "files"; files: File[] };

function sizeLabel(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function SqlConsole({
  name,
  readOnly,
  engineLabel,
}: {
  name: string;
  readOnly: boolean;
  engineLabel: string;
}) {
  const qc = useQueryClient();
  const [mode, setMode] = useState<Mode>("write");
  const [sql, setSql] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [atomic, setAtomic] = useState(true);
  const [dryRun, setDryRun] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [result, setResult] = useState<SqlRunResult | null>(null);

  const run = useMutation({
    mutationFn: ({ job, opts }: { job: Job; opts: SqlRunOptions }) =>
      job.kind === "sql"
        ? databasesApi.runSql(name, job.sql, opts)
        : databasesApi.runSqlFiles(name, job.files, opts),
    onSuccess: (r, { job, opts }) => {
      if (r.needs_confirmation) {
        const list = (r.destructive ?? [])
          .map((d) => `• ${d.source} line ${d.line}: ${d.sql}`)
          .join("\n");
        const more =
          (r.destructive_count ?? 0) > (r.destructive?.length ?? 0)
            ? `\n…and ${(r.destructive_count ?? 0) - (r.destructive?.length ?? 0)} more.`
            : "";
        const ok = window.confirm(
          `This script drops or empties data on ${name}:\n\n${list}${more}\n\nRun it anyway?`,
        );
        if (ok) run.mutate({ job, opts: { ...opts, confirm_destructive: true } });
        else setResult(null);
        return;
      }
      setResult(r);
      if (r.schema_refreshed || r.committed) {
        void qc.invalidateQueries({ queryKey: QK.database(name) });
        void qc.invalidateQueries({ queryKey: QK.databases() });
      }
      if (r.ok && r.dry_run)
        toast.success(`Test run passed: ${r.statements_run} statement(s), all undone.`);
      else if (r.ok)
        toast.success(
          `${r.statements_run} statement(s) run${r.rows_affected ? `, ${r.rows_affected.toLocaleString()} row(s) changed` : ""}.`,
        );
      else toast.error(r.error?.error ?? "The script failed.");
    },
    onError: (e) => {
      setResult(null);
      toast.error(errorMessage(e));
    },
  });

  const opts: SqlRunOptions = { atomic, dry_run: dryRun };
  const canRun = !run.isPending && (mode === "write" ? !!sql.trim() : files.length > 0);
  const start = () => {
    if (!canRun) return;
    setResult(null);
    run.mutate({
      job: mode === "write" ? { kind: "sql", sql } : { kind: "files", files },
      opts,
    });
  };

  const addFiles = (list: FileList | null) => {
    if (!list?.length) return;
    const picked = Array.from(list);
    const bad = picked.filter((f) => !SQL_SUFFIXES.some((s) => f.name.toLowerCase().endsWith(s)));
    if (bad.length) toast.error(`Not SQL files: ${bad.map((f) => f.name).join(", ")}`);
    const good = picked.filter((f) => !bad.includes(f));
    setFiles((prev) => {
      const names = new Set(good.map((f) => f.name));
      // A file picked again replaces the earlier copy; new ones sort by name,
      // so 01_schema.sql runs before 02_seed.sql.
      const next = [...prev.filter((f) => !names.has(f.name)), ...good].sort((a, b) =>
        a.name.localeCompare(b.name, undefined, { numeric: true }),
      );
      const total = next.reduce((n, f) => n + f.size, 0);
      if (total > MAX_UPLOAD_BYTES) {
        toast.error(`Together these are ${sizeLabel(total)}; one run takes at most 50 MB.`);
        return prev;
      }
      return next;
    });
    setResult(null);
  };
  const move = (i: number, by: number) =>
    setFiles((prev) => {
      const next = [...prev];
      const j = i + by;
      if (j < 0 || j >= next.length) return prev;
      const [a, b] = [next[i], next[j]];
      if (!a || !b) return prev;
      next[i] = b;
      next[j] = a;
      return next;
    });
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    addFiles(e.dataTransfer.files);
  };

  return (
    <GlassPanel inset>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="eyebrow flex items-center gap-1.5">
          <SquareTerminal className="size-3.5" /> Run SQL
        </p>
        <div className="flex rounded-md border border-border p-0.5 text-xs">
          {(
            [
              ["write", "Write SQL"],
              ["upload", "Upload .sql files"],
            ] as const
          ).map(([m, label]) => (
            <button
              key={m}
              type="button"
              onClick={() => {
                setMode(m);
                setResult(null);
              }}
              className={cn(
                "rounded px-2.5 py-1 transition",
                mode === m
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <p className="mb-2 text-[11px] text-muted-foreground">
        {readOnly
          ? "This connection is read-only, so only SELECT statements run. Switch it to read and write above to create tables or load data."
          : `Any number of statements, run in order on ${engineLabel}: CREATE TABLE, INSERT, COPY … FROM stdin, DO blocks, functions. psql commands such as \\connect are skipped.`}
      </p>

      {mode === "write" ? (
        <Textarea
          value={sql}
          onChange={(e) => setSql(e.target.value)}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              start();
            }
          }}
          rows={10}
          spellCheck={false}
          placeholder={
            readOnly
              ? "SELECT count(*) FROM orders;\nSELECT * FROM orders ORDER BY id DESC LIMIT 20;"
              : "CREATE TABLE notes (id SERIAL PRIMARY KEY, body TEXT NOT NULL);\nINSERT INTO notes (body) VALUES ('first'), ('second');\nSELECT * FROM notes;"
          }
          className="font-mono text-xs"
        />
      ) : (
        <div>
          <label
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={cn(
              "flex cursor-pointer flex-col items-center justify-center gap-1 rounded-md border border-dashed px-3 py-5 text-center text-xs transition",
              dragging ? "border-primary bg-primary/10" : "border-border hover:border-primary/40",
            )}
          >
            <Upload className="size-5 text-muted-foreground" />
            <span className="text-foreground">Drop .sql files here, or click to choose</span>
            <span className="text-[11px] text-muted-foreground">
              Several files run as one script, top to bottom — up to 50 MB in all.
            </span>
            <input
              type="file"
              multiple
              accept={SQL_SUFFIXES.join(",")}
              className="hidden"
              onChange={(e) => {
                addFiles(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
          {files.length ? (
            <ol className="mt-2 space-y-1">
              {files.map((f, i) => (
                <li
                  key={f.name}
                  className="flex items-center gap-2 rounded-md border border-border px-2 py-1 text-xs"
                >
                  <span className="w-4 text-right text-muted-foreground">{i + 1}.</span>
                  <FileCode2 className="size-3.5 text-primary" />
                  <span className="min-w-0 flex-1 truncate font-mono text-foreground">
                    {f.name}
                  </span>
                  <span className="text-[11px] text-muted-foreground">{sizeLabel(f.size)}</span>
                  <button
                    type="button"
                    aria-label={`Move ${f.name} up`}
                    disabled={i === 0}
                    onClick={() => move(i, -1)}
                    className="text-muted-foreground hover:text-foreground disabled:opacity-30"
                  >
                    <ArrowUp className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Move ${f.name} down`}
                    disabled={i === files.length - 1}
                    onClick={() => move(i, 1)}
                    className="text-muted-foreground hover:text-foreground disabled:opacity-30"
                  >
                    <ArrowDown className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove ${f.name}`}
                    onClick={() => setFiles((prev) => prev.filter((x) => x !== f))}
                    className="text-muted-foreground hover:text-destructive"
                  >
                    <X className="size-3.5" />
                  </button>
                </li>
              ))}
            </ol>
          ) : null}
        </div>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button size="sm" disabled={!canRun} onClick={start}>
          {run.isPending ? (
            <Loader2 className="size-3.5 animate-spin" />
          ) : dryRun ? (
            <RotateCcw className="size-3.5" />
          ) : (
            <Play className="size-3.5" />
          )}
          {run.isPending ? "Running…" : dryRun ? "Test run" : "Run"}
        </Button>
        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
          <Checkbox checked={atomic} onCheckedChange={(v) => setAtomic(v === true)} />
          One transaction — a failure undoes everything
        </label>
        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
          <Checkbox checked={dryRun} onCheckedChange={(v) => setDryRun(v === true)} />
          Test run — run it, then undo it
        </label>
        {mode === "write" ? (
          <span className="text-[10px] text-muted-foreground">Ctrl+Enter runs</span>
        ) : null}
      </div>
      {!atomic && !dryRun ? (
        <p className="mt-1 text-[11px] text-amber">
          Each statement is saved as it runs: if one fails, the ones before it stay. Use this for
          statements that cannot run inside a transaction, such as CREATE INDEX CONCURRENTLY or
          VACUUM.
        </p>
      ) : null}

      {result ? <RunResult result={result} /> : null}
    </GlassPanel>
  );
}

function RunResult({ result: r }: { result: SqlRunResult }) {
  const statements = r.statements ?? [];
  const lastRead = [...statements].reverse().find((s) => s.columns?.length);
  const outcome = r.ok
    ? r.dry_run
      ? "Test run passed — everything was undone"
      : r.committed
        ? "Done — saved"
        : "Done"
    : r.atomic
      ? "Failed — nothing was saved"
      : `Failed — the ${r.statements_kept ?? 0} statement(s) before it were saved`;

  return (
    <div className="mt-3 space-y-2">
      <div
        className={cn(
          "rounded-md border px-3 py-2 text-xs",
          r.ok ? "border-emerald/40 bg-emerald/5" : "border-destructive/40 bg-destructive/5",
        )}
      >
        <p
          className={cn(
            "flex items-center gap-1.5 font-semibold",
            r.ok ? "text-emerald" : "text-destructive",
          )}
        >
          {r.ok ? <CheckCircle2 className="size-3.5" /> : <AlertTriangle className="size-3.5" />}
          {outcome}
        </p>
        <p className="mt-0.5 text-muted-foreground">
          {r.statements_run ?? 0} of {r.statements_total} statement(s) run
          {r.rows_affected ? ` · ${r.rows_affected.toLocaleString()} row(s) changed` : ""}
          {r.duration_ms !== undefined ? ` · ${(r.duration_ms / 1000).toFixed(2)} s` : ""}
          {r.sources.length > 1 || r.sources[0] !== "console" ? ` · ${r.sources.join(" → ")}` : ""}
          {r.schema_refreshed ? ` · tables refreshed (${r.table_count ?? 0})` : ""}
        </p>
        {r.error ? (
          <div className="mt-1.5 rounded border border-destructive/30 bg-background/60 px-2 py-1.5">
            <p className="font-mono text-[11px] text-foreground">
              {r.error.source} line {r.error.line}: {r.error.sql}
            </p>
            <p className="mt-0.5 whitespace-pre-wrap text-[11px] text-destructive">
              {r.error.error}
            </p>
          </div>
        ) : null}
      </div>

      {lastRead ? <ResultTable s={lastRead} /> : null}

      {statements.length ? (
        <details className="rounded-md border border-border px-2 py-1">
          <summary className="cursor-pointer text-xs text-foreground">
            Statements ({statements.length}
            {r.statements_truncated ? `, first ${statements.length} shown` : ""})
          </summary>
          <ol className="mt-1 max-h-72 space-y-0.5 overflow-y-auto">
            {statements.map((s) => (
              <li key={s.index} className="flex gap-2 font-mono text-[11px]">
                <span
                  className={cn(
                    "w-10 shrink-0 text-right",
                    s.error ? "text-destructive" : "text-muted-foreground",
                  )}
                >
                  {s.index}
                </span>
                <span className="w-20 shrink-0 text-muted-foreground">{s.kind}</span>
                <span className="min-w-0 flex-1 truncate text-foreground" title={s.sql}>
                  {s.sql}
                </span>
                <span className="shrink-0 text-muted-foreground">
                  {s.error
                    ? "failed"
                    : s.row_count !== undefined
                      ? `${s.row_count} row(s)`
                      : s.rows_affected !== undefined && s.rows_affected >= 0
                        ? `${s.rows_affected} changed`
                        : "ok"}
                </span>
              </li>
            ))}
          </ol>
        </details>
      ) : null}

      {r.skipped_count ? (
        <details className="rounded-md border border-border px-2 py-1">
          <summary className="cursor-pointer text-xs text-muted-foreground">
            Skipped ({r.skipped_count})
          </summary>
          <ul className="mt-1 space-y-0.5">
            {r.skipped.map((k, i) => (
              <li key={i} className="font-mono text-[11px] text-muted-foreground">
                {k.source} line {k.line}: <span className="text-foreground">{k.text}</span> —{" "}
                {k.why}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function ResultTable({ s }: { s: SqlStatementResult }) {
  const columns = s.columns ?? [];
  const rows = s.rows ?? [];
  return (
    <div className="max-h-80 overflow-auto rounded-md border border-border">
      <p className="sticky left-0 px-2 py-1 font-mono text-[10px] text-muted-foreground">
        Result of statement {s.index} ({s.source} line {s.line})
      </p>
      <table className="w-full text-left text-[11px]">
        <thead className="sticky top-0 bg-background-elevated">
          <tr>
            {columns.map((col) => (
              <th key={col} className="px-2 py-1 font-mono font-semibold">
                {col}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-t border-border">
              {columns.map((col) => (
                <td key={col} className="px-2 py-1 font-mono text-muted-foreground">
                  {row[col] === null || row[col] === undefined
                    ? "∅"
                    : typeof row[col] === "object"
                      ? JSON.stringify(row[col])
                      : String(row[col])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="px-2 py-1 text-[10px] text-muted-foreground">
        {s.row_count ?? rows.length} row(s){s.truncated ? " — more not shown" : ""}
      </p>
    </div>
  );
}
