/**
 * Connect a database — from the Databases page, or while answering a build's
 * "what this needs from you" question.
 *
 * The user fills in the engine, host, port, database, user and password (or
 * pastes a connection URL), tests it, sees the tables it can reach, chooses the
 * access (read-only by default) and optionally the tables the work may use,
 * then saves. The password travels once, to `POST /databases`, and is kept
 * with the full URL in the vault; the caller receives the saved connection.
 */
import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  Eye,
  EyeOff,
  Link2,
  Loader2,
  LockKeyhole,
  PlugZap,
  Table2,
} from "lucide-react";
import { databasesApi, errorMessage, QK, vaultToken } from "@/api";
import type {
  DatabaseAccess,
  DatabaseConnection,
  DatabaseEngine,
  DatabaseForm,
  DatabaseTestResult,
} from "@/api/databases";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

export interface DatabasePreset {
  name?: string | undefined;
  label?: string | undefined;
  description?: string | undefined;
  engine?: string | undefined;
  access?: DatabaseAccess | undefined;
  /** Tables the build said it needs: preselected as allowed once the test sees them. */
  tables?: string[] | undefined;
  origin?: "settings" | "build" | undefined;
  originRef?: string | null | undefined;
}

const SELECT =
  "h-9 w-full rounded-md border border-input bg-background-elevated px-2.5 text-xs text-foreground focus:outline-none";
const ENGINES: DatabaseEngine[] = ["postgresql", "mysql", "mariadb", "mssql", "sqlite"];

/** `claims database` → `CLAIMS_DB`, as the backend normalises names. */
export function normaliseConnectionName(text: string): string {
  let name = text
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/_(URL|DATABASE_URL|CONNECTION|CONN)$/, "");
  if (name && !/^[A-Z]/.test(name)) name = `DB_${name}`;
  return name.slice(0, 40);
}
const NAME_RE = /^[A-Z][A-Z0-9_]{1,40}$/;

function isUnauthorised(e: unknown): boolean {
  return (e as { response?: { status?: number } })?.response?.status === 401;
}

export function DatabaseConnectionDialog({
  open,
  onOpenChange,
  preset,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  preset?: DatabasePreset | undefined;
  onSaved?: ((connection: DatabaseConnection) => void) | undefined;
}) {
  const qc = useQueryClient();
  const overview = useQuery({
    queryKey: QK.databases(),
    queryFn: databasesApi.overview,
    enabled: open,
  });
  const engines = overview.data?.engines ?? [];
  const sslModes = overview.data?.ssl_modes ?? ["disable", "require"];

  const [mode, setMode] = useState<"parts" | "url">("parts");
  const [name, setName] = useState("");
  const [label, setLabel] = useState("");
  const [description, setDescription] = useState("");
  const [engine, setEngine] = useState<DatabaseEngine>("postgresql");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("");
  const [database, setDatabase] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [url, setUrl] = useState("");
  const [schemaName, setSchemaName] = useState("");
  const [ssl, setSsl] = useState("");
  const [access, setAccess] = useState<DatabaseAccess>("read_only");
  const [allowed, setAllowed] = useState<string[]>([]);
  const [saveUntested, setSaveUntested] = useState(false);
  const [result, setResult] = useState<DatabaseTestResult | null>(null);
  const [needToken, setNeedToken] = useState(false);
  const [token, setToken] = useState("");

  useEffect(() => {
    if (!open) return;
    const e = ENGINES.includes(preset?.engine as DatabaseEngine)
      ? (preset!.engine as DatabaseEngine)
      : "postgresql";
    setMode("parts");
    setName(preset?.name ? normaliseConnectionName(preset.name) : "");
    setLabel(preset?.label ?? "");
    setDescription(preset?.description ?? "");
    setEngine(e);
    setHost("");
    setPort("");
    setDatabase("");
    setUsername("");
    setPassword("");
    setShowPassword(false);
    setUrl("");
    setSchemaName("");
    setSsl("");
    setAccess(preset?.access ?? "read_only");
    setAllowed([]);
    setSaveUntested(false);
    setResult(null);
    setNeedToken(false);
    setToken(vaultToken.get() ?? "");
  }, [open, preset?.name, preset?.label, preset?.description, preset?.engine, preset?.access]);

  const engineInfo = useMemo(() => engines.find((x) => x.engine === engine), [engines, engine]);
  const isSqlite = mode === "parts" && engine === "sqlite";

  const form = (): DatabaseForm => ({
    name,
    engine,
    access,
    ...(label.trim() ? { label: label.trim() } : {}),
    ...(description.trim() ? { description: description.trim() } : {}),
    ...(mode === "url"
      ? { url: url.trim() }
      : {
          host: host.trim(),
          port: port ? Number(port) : null,
          database: database.trim(),
          username: username.trim(),
          password,
          ssl_mode: ssl,
        }),
    ...(schemaName.trim() ? { schema_name: schemaName.trim() } : {}),
    ...(allowed.length ? { allowed_tables: allowed } : {}),
    save_untested: saveUntested,
    origin: preset?.origin ?? "settings",
    ...(preset?.originRef ? { origin_ref: preset.originRef } : {}),
  });

  const test = useMutation({
    mutationFn: () => databasesApi.test(form()),
    onSuccess: (r) => {
      setResult(r);
      if (r.ok) {
        // The tables the build named, as far as the database has them.
        const wanted = new Set((preset?.tables ?? []).map((t) => t.toLowerCase()));
        const hits = r.tables.filter((t) => wanted.has(t.toLowerCase()));
        if (hits.length && !allowed.length) setAllowed(hits);
      }
    },
    onError: (e) => setResult({ ok: false, error: errorMessage(e), latency_ms: 0, tables: [] }),
  });

  const save = useMutation({
    mutationFn: async () => {
      if (needToken) vaultToken.set(token.trim() || null);
      return databasesApi.create(form());
    },
    onSuccess: (conn) => {
      setPassword("");
      toast.success(`${conn.name} connected — ${conn.table_count} table(s) found.`);
      void qc.invalidateQueries({ queryKey: QK.databases() });
      void qc.invalidateQueries({ queryKey: QK.vault() });
      onSaved?.(conn);
      onOpenChange(false);
    },
    onError: (e) => {
      if (isUnauthorised(e)) {
        setNeedToken(true);
        toast.error("Saving a connection writes the vault — enter the vault admin token.");
        return;
      }
      toast.error(errorMessage(e));
    },
  });

  const filled =
    mode === "url"
      ? url.includes("://")
      : isSqlite
        ? Boolean(database.trim())
        : Boolean(host.trim() && database.trim());
  const nameOk = NAME_RE.test(name);
  const canSave =
    filled &&
    nameOk &&
    (result?.ok || saveUntested) &&
    !save.isPending &&
    overview.data?.vault_enabled !== false;
  const toggleTable = (t: string) =>
    setAllowed((a) => (a.includes(t) ? a.filter((x) => x !== t) : [...a, t]));

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <Database className="size-4 text-primary" /> Connect a database
          </DialogTitle>
          <DialogDescription className="text-xs">
            Test it before saving. The password is stored with the connection URL, encrypted, in the
            vault as <code className="font-mono">{nameOk ? `${name}_URL` : "<NAME>_URL"}</code> and
            is never shown again. Builds and agents use the connection by its name.
          </DialogDescription>
        </DialogHeader>

        {overview.data?.vault_enabled === false ? (
          <p className="rounded-lg border border-amber/40 bg-amber/5 px-3 py-2 text-[11px] text-amber">
            The vault is switched off (Settings → Vault), so a connection cannot be saved.
          </p>
        ) : null}

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <Label className="text-xs">Connection name</Label>
            <Input
              value={name}
              onChange={(e) => setName(normaliseConnectionName(e.target.value))}
              placeholder="CLAIMS_DB"
              className="font-mono text-xs"
            />
            {!nameOk && name ? (
              <p className="text-[10px] text-destructive">Capital letters, digits, underscores.</p>
            ) : null}
          </div>
          <div className="space-y-1">
            <Label className="text-xs">Label</Label>
            <Input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Claims database (production replica)"
              className="text-xs"
            />
          </div>
        </div>

        <div role="radiogroup" className="flex gap-1.5">
          {(
            [
              ["parts", "Fill in the details", Database],
              ["url", "Paste a connection URL", Link2],
            ] as const
          ).map(([m, text, Icon]) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={mode === m}
              onClick={() => {
                setMode(m);
                setResult(null);
              }}
              className={cn(
                "flex flex-1 items-center justify-center gap-1.5 rounded-lg border px-2 py-1.5 text-[11px]",
                mode === m
                  ? "border-primary bg-primary/10 text-foreground"
                  : "border-border text-muted-foreground",
              )}
            >
              <Icon className="size-3.5" /> {text}
            </button>
          ))}
        </div>

        {mode === "url" ? (
          <div className="space-y-1">
            <Label className="text-xs">Connection URL</Label>
            <Input
              type={showPassword ? "text" : "password"}
              value={url}
              onChange={(e) => {
                setUrl(e.target.value);
                setResult(null);
              }}
              placeholder="postgresql://user:password@db.example.com:5432/claims?sslmode=require"
              className="font-mono text-xs"
              autoComplete="off"
            />
            <p className="text-[10px] text-muted-foreground">
              PostgreSQL, MySQL, MariaDB, SQL Server (mssql://) or SQLite (sqlite:///path).
            </p>
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-6">
            <div className="space-y-1 sm:col-span-2">
              <Label className="text-xs">Engine</Label>
              <select
                value={engine}
                onChange={(e) => {
                  setEngine(e.target.value as DatabaseEngine);
                  setPort("");
                  setResult(null);
                }}
                className={SELECT}
              >
                {(engines.length ? engines.map((x) => x.engine) : ENGINES).map((e) => (
                  <option key={e} value={e}>
                    {engines.find((x) => x.engine === e)?.label ?? e}
                  </option>
                ))}
              </select>
            </div>
            {isSqlite ? (
              <div className="space-y-1 sm:col-span-4">
                <Label className="text-xs">Database file (path on the server)</Label>
                <Input
                  value={database}
                  onChange={(e) => setDatabase(e.target.value)}
                  placeholder="/data/claims.db"
                  className="font-mono text-xs"
                />
              </div>
            ) : (
              <>
                <div className="space-y-1 sm:col-span-3">
                  <Label className="text-xs">Host</Label>
                  <Input
                    value={host}
                    onChange={(e) => {
                      setHost(e.target.value);
                      setResult(null);
                    }}
                    placeholder="db.example.com"
                    className="font-mono text-xs"
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">Port</Label>
                  <Input
                    value={port}
                    onChange={(e) => setPort(e.target.value.replace(/\D/g, "").slice(0, 5))}
                    placeholder={String(engineInfo?.default_port ?? "")}
                    className="font-mono text-xs"
                    inputMode="numeric"
                  />
                </div>
                <div className="space-y-1 sm:col-span-2">
                  <Label className="text-xs">Database</Label>
                  <Input
                    value={database}
                    onChange={(e) => setDatabase(e.target.value)}
                    placeholder="claims"
                    className="font-mono text-xs"
                  />
                </div>
                <div className="space-y-1 sm:col-span-2">
                  <Label className="text-xs">User</Label>
                  <Input
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="readonly_service"
                    className="font-mono text-xs"
                    autoComplete="off"
                  />
                </div>
                <div className="space-y-1 sm:col-span-2">
                  <Label className="text-xs">Password</Label>
                  <div className="flex gap-1">
                    <Input
                      type={showPassword ? "text" : "password"}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      className="font-mono text-xs"
                      autoComplete="new-password"
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="size-9 shrink-0"
                      onClick={() => setShowPassword((s) => !s)}
                      aria-label={showPassword ? "Hide password" : "Show password"}
                    >
                      {showPassword ? (
                        <EyeOff className="size-3.5" />
                      ) : (
                        <Eye className="size-3.5" />
                      )}
                    </Button>
                  </div>
                </div>
                <div className="space-y-1 sm:col-span-3">
                  <Label className="text-xs">SSL</Label>
                  <select value={ssl} onChange={(e) => setSsl(e.target.value)} className={SELECT}>
                    <option value="">Driver default</option>
                    {sslModes.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </select>
                </div>
                {engineInfo?.supports_schemas ? (
                  <div className="space-y-1 sm:col-span-3">
                    <Label className="text-xs">Schema (optional)</Label>
                    <Input
                      value={schemaName}
                      onChange={(e) => setSchemaName(e.target.value)}
                      placeholder={engine === "mssql" ? "dbo" : "public"}
                      className="font-mono text-xs"
                    />
                  </div>
                ) : null}
              </>
            )}
            {engineInfo && !engineInfo.driver_installed ? (
              <p className="flex items-center gap-1 text-[11px] text-amber sm:col-span-6">
                <AlertTriangle className="size-3.5" /> The {engineInfo.label} driver is not
                installed on this server (pip install {engineInfo.pip}). You can still save it
                untested for a deployment that has it.
              </p>
            ) : null}
          </div>
        )}

        <div className="space-y-1">
          <Label className="text-xs">Access</Label>
          <div role="radiogroup" className="flex flex-wrap gap-1.5">
            {(
              [
                ["read_only", "Read-only", "Only SELECT runs — recommended"],
                [
                  "read_write",
                  "Read and write",
                  "INSERT, UPDATE and DELETE may run; never schema changes",
                ],
              ] as const
            ).map(([a, text, detail]) => (
              <button
                key={a}
                type="button"
                role="radio"
                aria-checked={access === a}
                onClick={() => setAccess(a)}
                className={cn(
                  "min-w-40 flex-1 rounded-lg border px-2.5 py-1.5 text-left text-[11px]",
                  access === a
                    ? "border-primary bg-primary/10"
                    : "border-border hover:border-primary/40",
                )}
              >
                <span className="block font-medium text-foreground">{text}</span>
                <span className="block text-muted-foreground">{detail}</span>
              </button>
            ))}
          </div>
          {preset?.access === "read_write" && access === "read_only" ? (
            <p className="text-[10px] text-amber">
              This build needs to change data — it needs read-write.
            </p>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!filled || test.isPending}
            onClick={() => test.mutate()}
          >
            {test.isPending ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <PlugZap className="size-3.5" />
            )}
            Test connection
          </Button>
          {result ? (
            result.ok ? (
              <span className="flex items-center gap-1 text-[11px] text-emerald">
                <CheckCircle2 className="size-3.5" /> Connected in {result.latency_ms} ms
                {result.server_version ? ` · ${result.server_version.slice(0, 60)}` : ""} ·{" "}
                {result.table_count ?? result.tables.length} table(s)
              </span>
            ) : (
              <span className="flex items-start gap-1 text-[11px] text-destructive">
                <AlertTriangle className="mt-px size-3.5 shrink-0" /> {result.error}
              </span>
            )
          ) : null}
        </div>

        {result?.ok && result.tables.length ? (
          <div className="rounded-lg border border-border p-2.5">
            <p className="mb-1.5 flex items-center gap-1 text-[11px] font-medium text-foreground">
              <Table2 className="size-3.5" /> Tables the work may use
              <span className="font-normal text-muted-foreground">
                — {allowed.length ? `${allowed.length} chosen` : "none chosen = all"}
              </span>
            </p>
            <div className="flex max-h-36 flex-wrap gap-1 overflow-y-auto">
              {result.tables.map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => toggleTable(t)}
                  className={cn(
                    "rounded border px-1.5 py-0.5 font-mono text-[10px]",
                    allowed.includes(t)
                      ? "border-primary bg-primary/10 text-foreground"
                      : "border-border text-muted-foreground hover:border-primary/40",
                  )}
                >
                  {t}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {result && !result.ok ? (
          <label className="flex items-center gap-2 text-[11px] text-muted-foreground">
            <Switch checked={saveUntested} onCheckedChange={setSaveUntested} />
            Save it anyway — only the deployed worker can reach this database.
          </label>
        ) : null}

        {needToken ? (
          <div className="space-y-1 rounded-lg border border-amber/40 bg-amber/5 p-2.5">
            <Label className="flex items-center gap-1 text-xs">
              <LockKeyhole className="size-3.5" /> Vault admin token
            </Label>
            <Input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              className="font-mono text-xs"
            />
          </div>
        ) : null}

        <DialogFooter className="gap-2">
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button size="sm" disabled={!canSave} onClick={() => save.mutate()}>
            {save.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save connection
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
