/**
 * Databases — the user's own databases, connected once and used by the agents
 * and workflows built for them.
 *
 * Each connection shows its status, tables and columns, the query activities
 * workflow steps run on it (their SQL can be edited), a read-only preview
 * box, and a SQL console that runs typed SQL or uploaded .sql files (schema
 * scripts, seed data) for those allowed to. Connecting one here is the same
 * form a build opens when it needs one.
 */
import { useMemo, useState } from "react";
import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Save,
  Table2,
  Trash2,
} from "lucide-react";
import { databasesApi, errorMessage, QK } from "@/api";
import type { DatabaseConnection, DatabasePreview, DatabaseQueryActivity } from "@/api/databases";
import { DatabaseConnectionDialog } from "@/components/databases/DatabaseConnectionDialog";
import { SqlConsole } from "@/components/databases/SqlConsole";
import { GlassPanel } from "@/components/glass/GlassPanel";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { Textarea } from "@/components/ui/textarea";
import { useCanCall } from "@/lib/policy";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/databases")({
  head: () => ({
    meta: [
      { title: "Databases — Agentic AI Design Patterns" },
      {
        name: "description",
        content:
          "Your own databases, connected once: agents query them, workflow steps run saved SQL on them.",
      },
    ],
  }),
  component: DatabasesPage,
});

const STATUS = {
  ok: { icon: CheckCircle2, tone: "text-emerald", text: "Connected" },
  failed: { icon: AlertTriangle, tone: "text-destructive", text: "Failing" },
  untested: { icon: Clock, tone: "text-amber", text: "Not tested" },
} as const;

function DatabasesPage() {
  const qc = useQueryClient();
  const canManage = useCanCall("POST", "/api/gateway/databases");
  const overview = useQuery({ queryKey: QK.databases(), queryFn: databasesApi.overview });
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const connections = useMemo(() => overview.data?.connections ?? [], [overview.data]);
  const current = selected ?? connections[0]?.name ?? null;

  return (
    <div className="px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
            <FeatureTitle route="/databases">
              <span className="text-gradient-brand">Databases</span>
            </FeatureTitle>
          </h1>
          <p className="mt-1.5 max-w-3xl text-sm text-muted-foreground">
            <FeatureDescription route="/databases">
              Your own databases, connected once. Agents query them with the database tools;
              workflow steps run one saved, tested SQL statement each. Passwords are kept in the
              vault, and a read-only connection never runs anything but SELECT.
            </FeatureDescription>
          </p>
        </div>
        {canManage ? (
          <Button
            onClick={() => setCreating(true)}
            disabled={overview.data?.vault_enabled === false}
          >
            <Plus className="size-4" /> Connect a database
          </Button>
        ) : null}
      </div>

      {overview.isLoading ? (
        <div className="mt-6">
          <TableSkeleton rows={4} />
        </div>
      ) : overview.isError ? (
        <div className="mt-6">
          <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />
        </div>
      ) : !connections.length ? (
        <div className="mt-6">
          <EmptyState
            icon={<Database className="size-8" />}
            title="No database connected yet"
            description="Connect one here, or when a workflow or agent you are building asks for it."
          />
        </div>
      ) : (
        <div className="mt-6 grid gap-4 lg:grid-cols-[280px_1fr]">
          <div className="space-y-1.5">
            {connections.map((c) => {
              const s = STATUS[c.status] ?? STATUS.untested;
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setSelected(c.name)}
                  className={cn(
                    "w-full rounded-lg border px-3 py-2 text-left transition",
                    current === c.name
                      ? "border-primary bg-primary/10"
                      : "border-border hover:border-primary/40",
                  )}
                >
                  <p className="flex items-center gap-1.5 font-mono text-xs font-semibold text-foreground">
                    <s.icon className={cn("size-3.5", s.tone)} /> {c.name}
                  </p>
                  <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                    {c.label} · {c.engine_label} · {c.table_count} table(s) ·{" "}
                    {c.access === "read_write" ? "read-write" : "read-only"}
                  </p>
                </button>
              );
            })}
          </div>
          {current ? (
            <ConnectionDetail
              key={current}
              name={current}
              canManage={canManage}
              onDeleted={() => {
                setSelected(null);
                void qc.invalidateQueries({ queryKey: QK.databases() });
              }}
            />
          ) : null}
        </div>
      )}

      <DatabaseConnectionDialog
        open={creating}
        onOpenChange={setCreating}
        onSaved={(c) => setSelected(c.name)}
      />
    </div>
  );
}

function ConnectionDetail({
  name,
  canManage,
  onDeleted,
}: {
  name: string;
  canManage: boolean;
  onDeleted: () => void;
}) {
  const qc = useQueryClient();
  const canRunSql = useCanCall("POST", `/api/gateway/databases/${encodeURIComponent(name)}/sql`);
  const detail = useQuery({ queryKey: QK.database(name), queryFn: () => databasesApi.get(name) });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: QK.database(name) });
    void qc.invalidateQueries({ queryKey: QK.databases() });
  };
  const retest = useMutation({
    mutationFn: () => databasesApi.retest(name),
    onSuccess: (c) => {
      refresh();
      if (c.test?.ok) toast.success(`${c.name} connected — ${c.table_count} table(s).`);
      else toast.error(c.test?.error ?? c.last_error ?? "The test failed.");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const setAccess = useMutation({
    mutationFn: (access: "read_only" | "read_write") => databasesApi.update(name, { access }),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => databasesApi.remove(name),
    onSuccess: (c) => {
      toast.success(`${c.name} removed, and its vault entry ${c.secret_name}.`);
      onDeleted();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  if (detail.isLoading) return <TableSkeleton rows={6} />;
  if (detail.isError || !detail.data)
    return <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />;
  const c: DatabaseConnection = detail.data;
  const s = STATUS[c.status] ?? STATUS.untested;

  return (
    <div className="space-y-4">
      <GlassPanel inset>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-base font-semibold text-foreground">
              <Database className="size-4 text-primary" /> {c.label}
              <code className="font-mono text-xs text-muted-foreground">{c.name}</code>
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {c.engine_label}
              {c.host ? ` · ${c.host}${c.port ? `:${c.port}` : ""}` : ""}
              {c.database ? ` · ${c.database}` : ""}
              {c.username ? ` · as ${c.username}` : ""}
              {c.schema_name ? ` · schema ${c.schema_name}` : ""}
            </p>
            <p className={cn("mt-1 flex items-center gap-1 text-xs", s.tone)}>
              <s.icon className="size-3.5" /> {s.text}
              {c.last_tested_at ? ` · tested ${new Date(c.last_tested_at).toLocaleString()}` : ""}
              {c.server_version ? ` · ${c.server_version.slice(0, 50)}` : ""}
            </p>
            {c.last_error ? (
              <p className="mt-1 text-[11px] text-destructive">{c.last_error}</p>
            ) : null}
            {!c.driver_installed ? (
              <p className="mt-1 text-[11px] text-amber">
                Its driver is not installed on this server — it can only run where it is.
              </p>
            ) : null}
            <p className="mt-1 text-[11px] text-muted-foreground">
              URL kept in the vault as <code className="font-mono">{c.secret_name}</code>
              {c.allowed_tables.length ? ` · limited to ${c.allowed_tables.join(", ")}` : ""}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => retest.mutate()}
              disabled={retest.isPending}
            >
              {retest.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <RefreshCw className="size-3.5" />
              )}
              Test again
            </Button>
            {canManage ? (
              <>
                <select
                  aria-label="Access"
                  value={c.access}
                  onChange={(e) => setAccess.mutate(e.target.value as "read_only" | "read_write")}
                  className="h-8 rounded-md border border-input bg-background-elevated px-2 text-xs"
                >
                  <option value="read_only">Read-only</option>
                  <option value="read_write">Read and write</option>
                </select>
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-destructive"
                  onClick={() =>
                    window.confirm(
                      `Remove ${c.name}? Its vault entry goes too, and the agents and workflow steps that use it fail until it is connected again.`,
                    ) && remove.mutate()
                  }
                >
                  <Trash2 className="size-3.5" /> Remove
                </Button>
              </>
            ) : null}
          </div>
        </div>
      </GlassPanel>

      <div className="grid gap-4 xl:grid-cols-2">
        <GlassPanel inset>
          <p className="eyebrow mb-2 flex items-center gap-1.5">
            <Table2 className="size-3.5" /> Tables ({c.schema?.length ?? 0})
          </p>
          <div className="max-h-96 space-y-2 overflow-y-auto">
            {(c.schema ?? []).map((t) => (
              <details key={t.name} className="rounded-md border border-border px-2 py-1">
                <summary className="cursor-pointer font-mono text-xs text-foreground">
                  {t.name} <span className="text-muted-foreground">({t.columns.length})</span>
                </summary>
                <ul className="mt-1 space-y-0.5 pl-2">
                  {t.columns.map((col) => (
                    <li key={col.name} className="font-mono text-[11px] text-muted-foreground">
                      <span className="text-foreground">{col.name}</span> {col.type}
                      {col.primary_key ? " · PK" : ""}
                      {col.nullable ? "" : " · NOT NULL"}
                    </li>
                  ))}
                </ul>
              </details>
            ))}
            {!c.schema?.length ? (
              <p className="text-xs text-muted-foreground">
                No tables seen yet — test the connection.
              </p>
            ) : null}
          </div>
        </GlassPanel>
        <PreviewPanel name={c.name} />
      </div>

      {canRunSql ? (
        <SqlConsole
          name={c.name}
          readOnly={c.access !== "read_write"}
          engineLabel={c.engine_label}
        />
      ) : null}

      <GlassPanel inset>
        <p className="eyebrow mb-2">Query activities ({c.queries?.length ?? 0})</p>
        <p className="mb-2 text-[11px] text-muted-foreground">
          The statements workflow steps run on this database, written against its tables when the
          workflow was planned.
        </p>
        <div className="space-y-2">
          {(c.queries ?? []).map((q) => (
            <QueryRow key={q.id} query={q} canManage={canManage} onChanged={refresh} />
          ))}
          {!c.queries?.length ? <p className="text-xs text-muted-foreground">None yet.</p> : null}
        </div>
      </GlassPanel>
    </div>
  );
}

function PreviewPanel({ name }: { name: string }) {
  const [sql, setSql] = useState("");
  const [result, setResult] = useState<DatabasePreview | null>(null);
  const run = useMutation({
    mutationFn: () => databasesApi.preview(name, sql),
    onSuccess: setResult,
    onError: (e) => {
      setResult(null);
      toast.error(errorMessage(e));
    },
  });
  return (
    <GlassPanel inset>
      <p className="eyebrow mb-2 flex items-center gap-1.5">
        <Play className="size-3.5" /> Try a query (read-only, 50 rows)
      </p>
      <Textarea
        value={sql}
        onChange={(e) => setSql(e.target.value)}
        rows={4}
        placeholder="SELECT * FROM claims ORDER BY id DESC LIMIT 10"
        className="font-mono text-xs"
      />
      <Button
        size="sm"
        className="mt-2"
        disabled={!sql.trim() || run.isPending}
        onClick={() => run.mutate()}
      >
        {run.isPending ? (
          <Loader2 className="size-3.5 animate-spin" />
        ) : (
          <Play className="size-3.5" />
        )}
        Run
      </Button>
      {result ? (
        <div className="mt-2 max-h-72 overflow-auto rounded-md border border-border">
          <table className="w-full text-left text-[11px]">
            <thead className="sticky top-0 bg-background-elevated">
              <tr>
                {result.columns.map((col) => (
                  <th key={col} className="px-2 py-1 font-mono font-semibold">
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {result.rows.map((row, i) => (
                <tr key={i} className="border-t border-border">
                  {result.columns.map((col) => (
                    <td key={col} className="px-2 py-1 font-mono text-muted-foreground">
                      {row[col] === null || row[col] === undefined ? "∅" : String(row[col])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="px-2 py-1 text-[10px] text-muted-foreground">
            {result.row_count} row(s){result.truncated ? " — more not shown" : ""}
          </p>
        </div>
      ) : null}
    </GlassPanel>
  );
}

function QueryRow({
  query,
  canManage,
  onChanged,
}: {
  query: DatabaseQueryActivity;
  canManage: boolean;
  onChanged: () => void;
}) {
  const [sql, setSql] = useState(query.sql);
  const save = useMutation({
    mutationFn: () => databasesApi.updateQuery(query.name, { sql }),
    onSuccess: (q) => {
      toast.success(`${q.name} saved — version ${q.version}.`);
      onChanged();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const params = Object.entries(query.param_map ?? {});
  return (
    <details className="rounded-md border border-border px-2.5 py-1.5">
      <summary className="cursor-pointer text-xs">
        <code className="font-mono font-semibold text-foreground">{query.name}</code>{" "}
        <span className="text-muted-foreground">
          · {query.mode} · {query.returns === "one" ? "one record" : "records"}
          {query.workflow_name ? ` · ${query.workflow_name}` : ""}
        </span>
        {query.description ? (
          <span className="block text-[11px] text-muted-foreground">{query.description}</span>
        ) : null}
      </summary>
      <Textarea
        value={sql}
        onChange={(e) => setSql(e.target.value)}
        rows={5}
        readOnly={!canManage}
        className="mt-2 font-mono text-[11px]"
      />
      {params.length ? (
        <p className="mt-1 text-[10px] text-muted-foreground">
          Parameters: {params.map(([p, path]) => `:${p} ← ${path}`).join(" · ")}
        </p>
      ) : null}
      {query.output_path ? (
        <p className="text-[10px] text-muted-foreground">Result goes to: {query.output_path}</p>
      ) : null}
      {canManage && sql.trim() !== query.sql ? (
        <Button
          size="sm"
          className="mt-1.5"
          onClick={() => save.mutate()}
          disabled={save.isPending}
        >
          <Save className="size-3.5" /> Save SQL
        </Button>
      ) : null}
    </details>
  );
}
