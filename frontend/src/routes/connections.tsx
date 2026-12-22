/**
 * API connections — everything the gateway reaches that is not a SQL database
 * (those are on the Databases page): HTTP/OpenAPI, GraphQL and SOAP services,
 * remote MCP servers, message queues and LDAP directories.
 *
 * A connection names its vault entry for the credential; nothing secret is
 * entered or shown here. "Discover" reads its operations (OpenAPI document,
 * GraphQL introspection, WSDL, MCP tool list) so builds plan api steps on
 * them instead of writing code that calls the service itself. "Move connector
 * steps" turns a saved workflow's Mistral-connector steps into api steps on
 * the same tools, checked and audited by the gateway.
 */
import { useMemo, useState } from "react";
import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  ArrowRightLeft,
  CheckCircle2,
  Clock,
  Loader2,
  Plug,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { errorMessage, gatewayApi } from "@/api";
import type { ConnectionForm, GatewayConnection, MigrationPlan } from "@/api/gateway";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { Input } from "@/components/ui/input";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { useCanCall } from "@/lib/policy";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/connections")({
  head: () => ({
    meta: [
      { title: "API connections — Agentic AI Design Patterns" },
      {
        name: "description",
        content: "APIs, connectors, queues and directories workflows reach through the gateway.",
      },
    ],
  }),
  component: ConnectionsPage,
});

const KEY = {
  list: ["gateway", "connections"] as const,
  ops: (n: string) => ["gateway", "operations", n] as const,
};
const SELECT =
  "h-9 w-full rounded-md border border-input bg-background-elevated/70 px-2 text-xs text-foreground";

/** What each kind of connection needs (backend app/gateway/connections.py AUTH_KINDS). */
const KINDS: Record<
  string,
  {
    label: string;
    auth: string[];
    fields: { key: string; label: string; hint?: string; list?: boolean }[];
  }
> = {
  http: {
    label: "HTTP / OpenAPI service",
    auth: ["none", "api_key", "bearer", "basic", "oauth2_client_credentials"],
    fields: [
      { key: "base_url", label: "Base URL", hint: "https://api.example.com" },
      {
        key: "openapi_url",
        label: "OpenAPI document URL (optional)",
        hint: "Discover reads its operations from it",
      },
    ],
  },
  graphql: {
    label: "GraphQL endpoint",
    auth: ["none", "api_key", "bearer", "basic", "oauth2_client_credentials"],
    fields: [{ key: "base_url", label: "Endpoint URL", hint: "https://api.example.com/graphql" }],
  },
  soap: {
    label: "SOAP service",
    auth: ["none", "api_key", "bearer", "basic", "oauth2_client_credentials"],
    fields: [
      { key: "base_url", label: "Service URL" },
      { key: "wsdl_url", label: "WSDL URL", hint: "Discover reads its operations from it" },
    ],
  },
  mcp_remote: {
    label: "Remote MCP server",
    auth: ["none", "api_key", "bearer", "basic", "oauth2_client_credentials"],
    fields: [
      { key: "base_url", label: "Server URL", hint: "https://mcp.example.com" },
      { key: "path", label: "Path (optional)", hint: "/mcp" },
    ],
  },
  queue: {
    label: "Message queue",
    auth: ["secret"],
    fields: [
      { key: "broker", label: "Broker", hint: "redis, amqp or sqs" },
      {
        key: "queues",
        label: "Queues",
        hint: "Comma-separated: the only queues steps may use",
        list: true,
      },
      { key: "region", label: "Region (SQS only)" },
    ],
  },
  ldap: {
    label: "LDAP directory",
    auth: ["none", "basic"],
    fields: [
      { key: "server", label: "Server", hint: "ldaps://ldap.example.com" },
      {
        key: "base_dn",
        label: "Base DN",
        hint: "Searches stay under it: ou=people,dc=example,dc=com",
      },
    ],
  },
};

const STATUS = {
  ok: { icon: CheckCircle2, tone: "text-emerald" },
  failed: { icon: AlertTriangle, tone: "text-destructive" },
  untested: { icon: Clock, tone: "text-amber" },
} as const;

function ConnectionsPage() {
  const canManage = useCanCall("POST", "/api/gateway/connections");
  const list = useQuery({ queryKey: KEY.list, queryFn: gatewayApi.connections });
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const own = useMemo(
    () => (list.data?.connections ?? []).filter((c) => c.adapter !== "sql"),
    [list.data],
  );
  const current = selected ?? own[0]?.name ?? null;

  return (
    <div className="px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
            <FeatureTitle route="/connections">
              <span className="text-gradient-brand">API connections</span>
            </FeatureTitle>
          </h1>
          <p className="mt-1.5 max-w-3xl text-sm text-muted-foreground">
            <FeatureDescription route="/connections">
              Services, MCP servers, queues and directories that workflow steps reach through the
              gateway — checked against each operation's schema, limited, audited and simulated in
              tests. Credentials stay in the vault under the name each connection gives. Databases
              are on the Databases page.
            </FeatureDescription>
          </p>
        </div>
        {canManage ? (
          <Button onClick={() => setCreating(true)}>
            <Plus className="size-4" /> Add a connection
          </Button>
        ) : null}
      </div>

      {list.isLoading ? (
        <div className="mt-6">
          <TableSkeleton rows={4} />
        </div>
      ) : list.isError ? (
        <div className="mt-6">
          <ErrorState error={list.error} onRetry={() => void list.refetch()} />
        </div>
      ) : !own.length ? (
        <div className="mt-6">
          <EmptyState
            icon={<Plug className="size-8" />}
            title="No API connection yet"
            description="Add one, then discover its operations so builds can use them."
          />
        </div>
      ) : (
        <div className="mt-6 grid gap-4 lg:grid-cols-[260px_1fr]">
          <div className="space-y-1.5">
            {own.map((c) => {
              const s = STATUS[c.status as keyof typeof STATUS] ?? STATUS.untested;
              return (
                <button
                  key={c.name}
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
                    {KINDS[c.adapter]?.label ?? c.adapter} ·{" "}
                    {c.access === "read_write" ? "read-write" : "read-only"}
                  </p>
                </button>
              );
            })}
          </div>
          {current ? (
            <ConnectionDetail
              key={current}
              conn={own.find((c) => c.name === current)!}
              canManage={canManage}
              onDeleted={() => setSelected(null)}
            />
          ) : null}
        </div>
      )}

      {canManage ? <MigratePanel /> : null}
      <NewConnectionDialog open={creating} onOpenChange={setCreating} onSaved={setSelected} />
    </div>
  );
}

function ConnectionDetail({
  conn,
  canManage,
  onDeleted,
}: {
  conn: GatewayConnection;
  canManage: boolean;
  onDeleted: () => void;
}) {
  const qc = useQueryClient();
  const ops = useQuery({
    queryKey: KEY.ops(conn.name),
    queryFn: () => gatewayApi.operations(conn.name),
  });
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: KEY.list });
    void qc.invalidateQueries({ queryKey: KEY.ops(conn.name) });
  };
  const test = useMutation({
    mutationFn: () => gatewayApi.testConnection(conn.name),
    onSuccess: (r) => {
      if (r.ok) toast.success(`${conn.name} answered`);
      else toast.error(r.message ?? "The test failed");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const discover = useMutation({
    mutationFn: () => gatewayApi.discover(conn.name),
    onSuccess: () => {
      toast.success(`Operations of ${conn.name} read`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => gatewayApi.deleteConnection(conn.name),
    onSuccess: () => {
      onDeleted();
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-mono text-sm font-semibold text-foreground">{conn.name}</p>
        <span className="text-xs text-muted-foreground">
          {conn.auth?.kind && conn.auth.kind !== "none"
            ? `credential: vault entry ${conn.secret_name || "(none set)"}`
            : "no credential"}
        </span>
        <div className="ml-auto flex flex-wrap gap-1.5">
          <Button
            size="sm"
            variant="outline"
            disabled={test.isPending}
            onClick={() => test.mutate()}
          >
            {test.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null} Test
          </Button>
          {canManage ? (
            <Button
              size="sm"
              variant="outline"
              disabled={discover.isPending}
              onClick={() => discover.mutate()}
            >
              {discover.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <RefreshCw className="size-3.5" />
              )}
              Discover operations
            </Button>
          ) : null}
          {canManage ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={remove.isPending}
              onClick={() => {
                if (window.confirm(`Remove ${conn.name}? Steps that call it will fail.`))
                  remove.mutate();
              }}
            >
              <Trash2 className="size-3.5" /> Remove
            </Button>
          ) : null}
        </div>
      </div>
      {conn.last_error ? (
        <p className="rounded-lg border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">
          {conn.last_error}
        </p>
      ) : null}
      <pre className="overflow-x-auto rounded-lg bg-muted/40 p-2 font-mono text-[10px] text-muted-foreground">
        {JSON.stringify(conn.config, null, 2)}
      </pre>
      {ops.isLoading ? (
        <TableSkeleton rows={3} />
      ) : (ops.data ?? []).length === 0 ? (
        <p className="text-xs text-muted-foreground">No operations yet — discover them.</p>
      ) : (
        <table className="w-full text-left text-[11px]">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-2 font-medium">Operation</th>
              <th className="py-1 pr-2 font-medium">Effect</th>
              <th className="py-1 pr-2 font-medium">Repeats</th>
              <th className="py-1 font-medium">Version</th>
            </tr>
          </thead>
          <tbody>
            {(ops.data ?? []).map((o) => (
              <tr key={o.ref} className="border-t border-border">
                <td className="py-1 pr-2 font-mono text-foreground">{o.name}</td>
                <td
                  className={cn(
                    "py-1 pr-2",
                    o.effect === "read" || o.effect === "none" ? "" : "text-amber",
                  )}
                >
                  {o.effect}
                </td>
                <td className="py-1 pr-2 text-muted-foreground">{o.idempotency}</td>
                <td className="py-1 text-muted-foreground">v{o.version}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function NewConnectionDialog({
  open,
  onOpenChange,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  onSaved: (name: string) => void;
}) {
  const qc = useQueryClient();
  const [adapter, setAdapter] = useState("http");
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [authKind, setAuthKind] = useState("none");
  const [secret, setSecret] = useState("");
  const [access, setAccess] = useState<"read_only" | "read_write">("read_only");
  const kind = KINDS[adapter] ?? KINDS["http"]!;
  const needsSecret = authKind !== "none";

  const save = useMutation({
    mutationFn: () => {
      const config: Record<string, unknown> = {};
      for (const f of kind.fields) {
        const v = (values[f.key] ?? "").trim();
        if (!v) continue;
        config[f.key] = f.list
          ? v
              .split(",")
              .map((x) => x.trim())
              .filter(Boolean)
          : v;
      }
      const form: ConnectionForm = {
        name: name.trim(),
        adapter,
        config,
        auth: { kind: authKind },
        access,
        ...(needsSecret ? { secret_name: secret.trim() } : {}),
      };
      return gatewayApi.saveConnection(form);
    },
    onSuccess: (c) => {
      toast.success(`${c.name} added — discover its operations next`);
      void qc.invalidateQueries({ queryKey: KEY.list });
      onSaved(c.name);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Add a connection</DialogTitle>
        </DialogHeader>
        <div className="space-y-3 text-xs">
          <label className="block">
            <span className="eyebrow mb-1 block">Kind</span>
            <select
              className={SELECT}
              value={adapter}
              onChange={(e) => {
                setAdapter(e.target.value);
                setValues({});
                setAuthKind(KINDS[e.target.value]?.auth[0] ?? "none");
              }}
            >
              {Object.entries(KINDS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v.label}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="eyebrow mb-1 block">Name</span>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="crm api" />
            <span className="mt-1 block text-[11px] text-muted-foreground">
              Becomes upper case with underscores (CRM_API); operations are CRM_API.&lt;name&gt;.
            </span>
          </label>
          {kind.fields.map((f) => (
            <label key={f.key} className="block">
              <span className="eyebrow mb-1 block">{f.label}</span>
              <Input
                value={values[f.key] ?? ""}
                onChange={(e) => setValues((v) => ({ ...v, [f.key]: e.target.value }))}
                placeholder={f.hint}
              />
            </label>
          ))}
          <label className="block">
            <span className="eyebrow mb-1 block">Authentication</span>
            <select
              className={SELECT}
              value={authKind}
              onChange={(e) => setAuthKind(e.target.value)}
            >
              {kind.auth.map((a) => (
                <option key={a} value={a}>
                  {a === "secret"
                    ? "the vault entry holds the whole connection URL"
                    : a.replace(/_/g, " ")}
                </option>
              ))}
            </select>
          </label>
          {needsSecret ? (
            <label className="block">
              <span className="eyebrow mb-1 block">Vault entry</span>
              <Input
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                placeholder="CRM_API_TOKEN"
              />
              <span className="mt-1 block text-[11px] text-muted-foreground">
                The name of the vault entry holding the credential. Add its value in Settings →
                Vault.
              </span>
            </label>
          ) : null}
          <label className="block">
            <span className="eyebrow mb-1 block">Access</span>
            <select
              className={SELECT}
              value={access}
              onChange={(e) => setAccess(e.target.value as "read_only" | "read_write")}
            >
              <option value="read_only">
                Read-only — steps may only call operations that read
              </option>
              <option value="read_write">
                Read-write — steps may also call operations that change things
              </option>
            </select>
          </label>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button
              disabled={!name.trim() || (needsSecret && !secret.trim()) || save.isPending}
              onClick={() => save.mutate()}
            >
              {save.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null} Add
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Move a saved workflow's connector steps onto gateway operations. */
function MigratePanel() {
  const [workflow, setWorkflow] = useState("");
  const [plan, setPlan] = useState<MigrationPlan | null>(null);
  const check = useMutation({
    mutationFn: () => gatewayApi.migrationPlan(workflow.trim()),
    onSuccess: setPlan,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const apply = useMutation({
    mutationFn: () => gatewayApi.migrate(workflow.trim()),
    onSuccess: (r) => {
      setPlan(r);
      if (r.saved)
        toast.success(
          `${r.migrated.length} step(s) moved; the old definition is kept as a version`,
        );
      else toast.error("Nothing could be moved");
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="mt-8 rounded-xl border border-border p-3">
      <p className="mb-2 flex items-center gap-1.5 text-xs font-medium text-foreground">
        <ArrowRightLeft className="size-3.5" /> Move connector steps to the gateway
      </p>
      <p className="mb-2 text-[11px] text-muted-foreground">
        A workflow's Mistral-connector steps become api steps on the same tools, so their arguments
        are checked, their calls audited and simulated in tests. Old-style activities that call an
        API themselves are listed with the operations that could replace them.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          className="h-8 w-64 text-xs"
          placeholder="workflow name"
          value={workflow}
          onChange={(e) => {
            setWorkflow(e.target.value);
            setPlan(null);
          }}
        />
        <Button
          size="sm"
          variant="outline"
          disabled={!workflow.trim() || check.isPending}
          onClick={() => check.mutate()}
        >
          {check.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null} See what would
          change
        </Button>
        {plan && plan.migrated.length && !plan.saved ? (
          <Button size="sm" disabled={apply.isPending} onClick={() => apply.mutate()}>
            {apply.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null} Move{" "}
            {plan.migrated.length} step(s)
          </Button>
        ) : null}
      </div>
      {plan ? (
        <div className="mt-2 space-y-1 text-[11px]">
          {plan.migrated.map((m) => (
            <p key={m.step}>
              <span className="font-mono">{m.step}</span> → {m.kind} step on{" "}
              <span className="font-mono">{m.operation}</span>
            </p>
          ))}
          {plan.skipped.map((s) => (
            <p key={s.step} className="text-amber">
              <span className="font-mono">{s.step}</span> stays: {s.reason}
            </p>
          ))}
          {plan.legacy_http.map((l) => (
            <p key={l.tool} className="text-muted-foreground">
              <span className="font-mono">{l.tool}</span> calls {l.reaches} itself
              {l.candidate_operations.length
                ? ` — could use ${l.candidate_operations.slice(0, 4).join(", ")}`
                : ""}
            </p>
          ))}
          {!plan.migrated.length && !plan.skipped.length && !plan.legacy_http.length ? (
            <p className="text-muted-foreground">Nothing to move.</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
