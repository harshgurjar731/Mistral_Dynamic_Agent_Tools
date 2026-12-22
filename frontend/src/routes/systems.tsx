/**
 * Systems — the catalog of what each connected system holds (design §6):
 * tables or resources, their fields with types and allowed values, and which
 * fields hold personal data (masked wherever a build or a test reads them).
 *
 * Corrections made here (a field's personal-data class, unit, description, an
 * entity's business key) survive rediscovery. Links say which connection a
 * business system named in a process document ("ERP order management") is,
 * so builds stop asking.
 */
import { useMemo, useState } from "react";
import { createFileRoute } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Link2,
  Loader2,
  Network,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { errorMessage, gatewayApi, PII_CLASSES, systemsApi } from "@/api";
import type { CatalogEntity, CatalogField } from "@/api/systems";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorState } from "@/components/ui/ErrorState";
import { Input } from "@/components/ui/input";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { useCanCall } from "@/lib/policy";
import { formatTimestamp } from "@/lib/status";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/systems")({
  head: () => ({
    meta: [
      { title: "Systems — Agentic AI Design Patterns" },
      {
        name: "description",
        content:
          "What each connected system holds: its tables, fields, allowed values and personal data.",
      },
    ],
  }),
  component: SystemsPage,
});

const KEY = {
  systems: ["systems"] as const,
  system: (c: string) => ["systems", c] as const,
  links: ["systems", "links"] as const,
};

const SELECT =
  "h-7 rounded-md border border-input bg-background-elevated/70 px-1.5 text-[11px] text-foreground";

function SystemsPage() {
  const systems = useQuery({ queryKey: KEY.systems, queryFn: systemsApi.list });
  const [selected, setSelected] = useState<string | null>(null);
  const list = systems.data ?? [];
  const current = selected ?? list[0]?.connection ?? null;

  return (
    <div className="px-6 py-8">
      <h1 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
        <FeatureTitle route="/systems">
          <span className="text-gradient-brand">Systems</span>
        </FeatureTitle>
      </h1>
      <p className="mt-1.5 max-w-3xl text-sm text-muted-foreground">
        <FeatureDescription route="/systems">
          What each connected system holds, as builds see it: tables, fields, allowed values, and
          which fields are personal data. Builds plan against this catalog, so a workflow only reads
          and writes what exists. Corrections here survive rediscovery.
        </FeatureDescription>
      </p>

      <LinksPanel />

      {systems.isLoading ? (
        <div className="mt-6">
          <TableSkeleton rows={4} />
        </div>
      ) : systems.isError ? (
        <div className="mt-6">
          <ErrorState error={systems.error} onRetry={() => void systems.refetch()} />
        </div>
      ) : !list.length ? (
        <div className="mt-6">
          <EmptyState
            icon={<Network className="size-8" />}
            title="Nothing discovered yet"
            description="Connect a database or an API; it is discovered when a build first uses it, or here."
          />
        </div>
      ) : (
        <div className="mt-6 grid gap-4 lg:grid-cols-[260px_1fr]">
          <div className="space-y-1.5">
            {list.map((s) => (
              <button
                key={s.connection}
                type="button"
                onClick={() => setSelected(s.connection)}
                className={cn(
                  "w-full rounded-lg border px-3 py-2 text-left transition",
                  current === s.connection
                    ? "border-primary bg-primary/10"
                    : "border-border hover:border-primary/40",
                )}
              >
                <p className="flex items-center gap-1.5 font-mono text-xs font-semibold text-foreground">
                  {s.discovery_status === "ok" ? (
                    <CheckCircle2 className="size-3.5 text-emerald" />
                  ) : s.discovery_status === "failed" ? (
                    <AlertTriangle className="size-3.5 text-destructive" />
                  ) : (
                    <Clock className="size-3.5 text-amber" />
                  )}
                  {s.connection}
                </p>
                <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                  {s.kind}
                  {s.engine ? ` · ${s.engine}` : ""} · {formatTimestamp(s.discovered_at)}
                </p>
              </button>
            ))}
          </div>
          {current ? <SystemDetail key={current} connection={current} /> : null}
        </div>
      )}
    </div>
  );
}

function SystemDetail({ connection }: { connection: string }) {
  const qc = useQueryClient();
  const canDiscover = useCanCall("POST", `/api/systems/${encodeURIComponent(connection)}/discover`);
  const canCorrect = useCanCall(
    "PATCH",
    `/api/systems/${encodeURIComponent(connection)}/entities/x/fields/y`,
  );
  const detail = useQuery({
    queryKey: KEY.system(connection),
    queryFn: () => systemsApi.get(connection),
  });
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const discover = useMutation({
    mutationFn: () => systemsApi.discover(connection),
    onSuccess: () => {
      toast.success(`${connection} discovered again`);
      void qc.invalidateQueries({ queryKey: KEY.systems });
      void qc.invalidateQueries({ queryKey: KEY.system(connection) });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const entities = useMemo(
    () =>
      (detail.data?.entities ?? []).filter(
        (e) => !filter || e.name.toLowerCase().includes(filter.toLowerCase()),
      ),
    [detail.data, filter],
  );

  if (detail.isLoading) return <TableSkeleton rows={6} />;
  if (detail.isError)
    return <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />;
  const s = detail.data;
  if (!s) return null;
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-mono text-sm font-semibold text-foreground">{s.connection}</p>
        <span className="text-xs text-muted-foreground">
          {s.entities.length} entit{s.entities.length === 1 ? "y" : "ies"}
          {s.timezone ? ` · times in ${s.timezone}` : ""}
        </span>
        <Input
          placeholder="Filter"
          className="ml-auto h-8 w-40 text-xs"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        {canDiscover ? (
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
            Discover again
          </Button>
        ) : null}
      </div>
      {s.discovery_error ? (
        <p className="rounded-lg border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">
          {s.discovery_error}
        </p>
      ) : null}
      <ul className="space-y-1.5">
        {entities.map((e) => (
          <li key={e.name} className="rounded-lg border border-border">
            <button
              type="button"
              className="flex w-full items-center gap-2 px-3 py-2 text-left"
              onClick={() => setOpen(open === e.name ? null : e.name)}
            >
              <span className="font-mono text-xs font-semibold text-foreground">{e.name}</span>
              <span className="text-[11px] text-muted-foreground">
                {e.kind} · {e.fields?.length ?? 0} fields
                {e.row_estimate != null ? ` · ~${e.row_estimate} rows` : ""}
                {e.business_key?.length ? ` · key ${e.business_key.join(", ")}` : ""}
              </span>
              {(e.fields ?? []).some((f) => f.pii && f.pii !== "none") ? (
                <span className="ml-auto rounded-full border border-amber/40 px-1.5 text-[10px] text-amber">
                  personal data
                </span>
              ) : null}
            </button>
            {open === e.name ? (
              <EntityFields connection={connection} entity={e} canCorrect={canCorrect} />
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function EntityFields({
  connection,
  entity,
  canCorrect,
}: {
  connection: string;
  entity: CatalogEntity;
  canCorrect: boolean;
}) {
  const qc = useQueryClient();
  const correct = useMutation({
    mutationFn: ({
      field,
      changes,
    }: {
      field: string;
      changes: { pii?: string; description?: string };
    }) => systemsApi.correctField(connection, entity.name, field, changes),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY.system(connection) }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className="overflow-x-auto border-t border-border">
      <table className="w-full text-left text-[11px]">
        <thead className="text-muted-foreground">
          <tr>
            <th className="px-3 py-1 font-medium">Field</th>
            <th className="px-2 py-1 font-medium">Type</th>
            <th className="px-2 py-1 font-medium">Allowed values</th>
            <th className="px-2 py-1 font-medium">Personal data</th>
            <th className="px-2 py-1 font-medium">Description</th>
          </tr>
        </thead>
        <tbody>
          {(entity.fields ?? []).map((f) => (
            <tr key={f.name} className="border-t border-border align-top">
              <td className="px-3 py-1 font-mono text-foreground">
                {f.name}
                {entity.primary_key?.includes(f.name) ? (
                  <span className="ml-1 text-primary">pk</span>
                ) : null}
              </td>
              <td className="px-2 py-1 font-mono text-muted-foreground">
                {f.type}
                {f.nullable === false ? " not null" : ""}
              </td>
              <td className="max-w-[260px] px-2 py-1 text-muted-foreground">{domainText(f)}</td>
              <td className="px-2 py-1">
                {canCorrect ? (
                  <select
                    aria-label={`${f.name} personal data class`}
                    className={SELECT}
                    value={f.pii ?? "none"}
                    onChange={(e) =>
                      correct.mutate({ field: f.name, changes: { pii: e.target.value } })
                    }
                  >
                    {PII_CLASSES.map((p) => (
                      <option key={p} value={p}>
                        {p}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span
                    className={f.pii && f.pii !== "none" ? "text-amber" : "text-muted-foreground"}
                  >
                    {f.pii ?? "none"}
                  </span>
                )}
              </td>
              <td className="px-2 py-1 text-muted-foreground">
                {canCorrect ? (
                  <Input
                    aria-label={`${f.name} description`}
                    className="h-7 text-[11px]"
                    defaultValue={f.description ?? ""}
                    onBlur={(e) => {
                      if (e.target.value !== (f.description ?? ""))
                        correct.mutate({ field: f.name, changes: { description: e.target.value } });
                    }}
                  />
                ) : (
                  f.description
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function domainText(f: CatalogField): string {
  const d = f.domain;
  if (!d) return "";
  if (d.kind === "enum") return (d.values ?? []).map(String).join(" | ");
  if (d.kind === "range") return `${d.min ?? "…"} to ${d.max ?? "…"}`;
  return d.kind;
}

/** Business system → connection: what builds use instead of asking. */
function LinksPanel() {
  const qc = useQueryClient();
  const canLink = useCanCall("POST", "/api/systems/links");
  const links = useQuery({ queryKey: KEY.links, queryFn: systemsApi.links });
  const conns = useQuery({
    queryKey: ["gateway", "connections"],
    queryFn: gatewayApi.connections,
    enabled: canLink,
  });
  const [name, setName] = useState("");
  const [conn, setConn] = useState("");
  const add = useMutation({
    mutationFn: () => systemsApi.link(name.trim(), conn),
    onSuccess: () => {
      setName("");
      void qc.invalidateQueries({ queryKey: KEY.links });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => systemsApi.unlink(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY.links }),
    onError: (e) => toast.error(errorMessage(e)),
  });
  const items = links.data ?? [];
  if (!items.length && !canLink) return null;
  return (
    <div className="mt-5 rounded-xl border border-border p-3">
      <p className="mb-2 flex items-center gap-1.5 text-xs font-medium text-foreground">
        <Link2 className="size-3.5" /> Business systems
        <span className="font-normal text-muted-foreground">
          — the names process documents use, and the connection each one is
        </span>
      </p>
      {items.length ? (
        <ul className="mb-2 space-y-1 text-[11px]">
          {items.map((l) => (
            <li key={l.id} className="flex items-center gap-2">
              <span className="text-foreground">{l.business_system}</span>
              <span className="text-muted-foreground">→</span>
              <span className="font-mono">{l.connection}</span>
              <span className="text-muted-foreground">
                {l.confirmed_by
                  ? `confirmed by ${l.confirmed_by.replace(/^\w+:/, "")}`
                  : "linked automatically"}
                {l.confidence != null ? ` · ${Math.round(l.confidence * 100)}%` : ""}
              </span>
              {canLink ? (
                <Button
                  size="icon"
                  variant="ghost"
                  className="ml-auto size-6"
                  aria-label={`Remove the link for ${l.business_system}`}
                  onClick={() => remove.mutate(l.id)}
                >
                  <Trash2 className="size-3" />
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {canLink ? (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            placeholder='e.g. "ERP order management"'
            className="h-8 w-64 text-xs"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <select
            className={cn(SELECT, "h-8")}
            value={conn}
            onChange={(e) => setConn(e.target.value)}
          >
            <option value="">— connection —</option>
            {(conns.data?.connections ?? []).map((c) => (
              <option key={c.name} value={c.name}>
                {c.name} ({c.adapter})
              </option>
            ))}
          </select>
          <Button
            size="sm"
            disabled={!name.trim() || !conn || add.isPending}
            onClick={() => add.mutate()}
          >
            Link
          </Button>
        </div>
      ) : null}
    </div>
  );
}
