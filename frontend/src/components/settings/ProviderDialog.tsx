import { type ReactNode, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CircleCheck, Download, Loader2, Plus, Search, X } from "lucide-react";
import { errorMessage, QK } from "@/api";
import {
  type ModelProvider,
  modelProvidersApi,
  type ProviderAccess,
  type ProviderKind,
  type ProviderModel,
} from "@/api/modelProviders";
import type { SettingsWorkspace } from "@/api/settings";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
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
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { toast } from "@/lib/notify";
import { cn } from "@/lib/utils";

const CAPABILITIES = [
  { flag: "function_calling", label: "Tools" },
  { flag: "vision", label: "Images" },
  { flag: "reasoning", label: "Reasoning" },
  { flag: "audio", label: "Audio" },
] as const;

const tokens = (n: number | null) =>
  !n ? "–" : n >= 1_000_000 ? `${+(n / 1_000_000).toFixed(1)}M` : `${Math.round(n / 1000)}k`;

type TestResult = "running" | { ok: boolean; message: string; ms?: number | undefined };

/** Connect a provider, or change a connection: how it is reached, which of its
 * models to offer, and which workspaces get them. */
export function ProviderDialog({
  kinds,
  provider,
  workspaces,
  startWith,
  approvalRule,
  onClose,
}: {
  kinds: ProviderKind[];
  /** The connection to change; null adds one. */
  provider: ModelProvider | null;
  workspaces: SettingsWorkspace[];
  /** Workspaces ticked to begin with. None: every workspace. */
  startWith: string[];
  /** The rule that limits which models agents run on, if one is on. */
  approvalRule: string | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const [kindId, setKindId] = useState(provider?.kind ?? "");
  const [name, setName] = useState(provider?.name ?? "");
  const [key, setKey] = useState("");
  const [baseUrl, setBaseUrl] = useState(provider?.base_url ?? "");
  const [listed, setListed] = useState<ProviderModel[]>(provider?.models ?? []);
  const [chosen, setChosen] = useState(() => new Set(provider?.models.map((m) => m.id)));
  const [tests, setTests] = useState<Record<string, TestResult>>({});
  const [everywhere, setEverywhere] = useState(
    provider ? Boolean(provider.all_workspaces) : startWith.length === 0,
  );
  const [ids, setIds] = useState(() => new Set(provider ? provider.workspace_ids : startWith));
  const [approve, setApprove] = useState(true);
  const kind = kinds.find((k) => k.id === kindId);
  const keyless = kind?.key === "none";
  const saved = provider?.base_url?.match(/\/projects\/([^/]+)\/locations\/([^/]+)\//);
  const [project, setProject] = useState(saved?.[1] ?? "");
  const [location, setLocation] = useState(saved?.[2] ?? "global");
  const identity = useQuery({
    enabled: keyless,
    queryKey: [...QK.modelProviders(), "google-identity"],
    queryFn: modelProvidersApi.googleIdentity,
  });
  // Google Cloud is reached by project and location; the server makes the address of them.
  const address = keyless ? `${project.trim()}/${location.trim()}` : baseUrl;
  const approved = new Set(
    provider?.models.map((m) => m.id).filter((id) => !provider.unapproved?.includes(id)),
  );
  const askApproval = approvalRule != null && [...chosen].some((id) => !approved.has(id));

  const access: ProviderAccess = {
    ...(provider ? { provider_id: provider.id } : {}),
    kind: kindId,
    base_url: address,
    key,
  };
  const reachable =
    kind &&
    (!kind.ask_url || baseUrl.trim()) &&
    (kind.key !== "required" || key.trim() || provider?.has_key);

  const read = useMutation({
    mutationFn: () => modelProvidersApi.models(access),
    onSuccess: ({ models }) => {
      if (!models.length)
        toast.success(keyless ? "Google Cloud answered" : "The key works", {
          description: "Add your models by name below.",
        });
      // What was entered by hand stays as entered.
      setListed((old) => {
        const manual = old.filter((m) => m.source === "manual");
        const kept = old.filter(
          (m) => m.source !== "manual" && chosen.has(m.id) && !models.some((n) => n.id === m.id),
        );
        const taken = new Set([...manual, ...kept].map((m) => m.id));
        return [...manual, ...kept, ...models.filter((m) => !taken.has(m.id))];
      });
    },
  });

  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: name.trim(),
        base_url: address,
        key,
        models: listed.filter((m) => chosen.has(m.id)),
        all_workspaces: everywhere,
        workspace_ids: everywhere ? [] : [...ids],
        approve_for_agents: askApproval && approve,
      };
      return provider
        ? modelProvidersApi.update(provider.id, body)
        : modelProvidersApi.create(kindId, body);
    },
    onSuccess: (saved) => {
      toast.success(provider ? `Saved ${saved.name}` : `Added ${saved.name}`, {
        description: `Its models are named ${saved.slug}:… in every model list.`,
      });
      void qc.invalidateQueries({ queryKey: QK.settings() });
      onClose();
    },
  });

  const test = async (model: string) => {
    setTests((t) => ({ ...t, [model]: "running" }));
    let result: TestResult;
    try {
      result = await modelProvidersApi.test(access, model);
    } catch (e) {
      result = { ok: false, message: errorMessage(e) };
    }
    setTests((t) => ({ ...t, [model]: result }));
  };

  const pickKind = (k: ProviderKind) => {
    if (!name.trim() || kinds.some((other) => other.name === name)) setName(k.name);
    setKindId(k.id);
    setBaseUrl("");
    setListed([]);
    setChosen(new Set());
    setTests({});
    read.reset();
  };
  const change = (id: string, patch: Partial<ProviderModel>) =>
    setListed((all) => all.map((m) => (m.id === id ? { ...m, ...patch, source: "manual" } : m)));

  const missing = !kind
    ? "Choose a provider"
    : !name.trim()
      ? "Enter a name"
      : !reachable
        ? kind.ask_url && !baseUrl.trim()
          ? "Enter the base URL"
          : "Enter the API key"
        : !chosen.size
          ? "Choose at least one model"
          : !everywhere && !ids.size
            ? "Choose at least one workspace"
            : null;

  return (
    <Dialog open onOpenChange={(open) => !open && !save.isPending && onClose()}>
      <DialogContent className="max-w-4xl grid-rows-[auto_minmax(0,1fr)_auto] gap-0 overflow-hidden p-0">
        <DialogHeader className="border-b border-border/60 px-6 py-4 pr-12">
          <DialogTitle>
            {provider ? `Edit ${provider.name}` : "Add models from another provider"}
          </DialogTitle>
          <DialogDescription>
            The models can be chosen wherever a Mistral model can: agents, chats, workflows, tool
            building and settings.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-7 overflow-y-auto px-6 py-5">
          <Step n={1} title="Provider">
            {provider ? null : (
              <div
                role="radiogroup"
                aria-label="Provider"
                className="grid grid-cols-2 gap-2 sm:grid-cols-3"
              >
                {kinds.map((k) => (
                  <button
                    key={k.id}
                    type="button"
                    role="radio"
                    aria-checked={kindId === k.id}
                    onClick={() => pickKind(k)}
                    className={cn(
                      "rounded-lg border px-3 py-2.5 text-left text-xs font-medium transition focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none",
                      kindId === k.id
                        ? "border-primary/60 bg-primary/10 text-foreground"
                        : "border-border text-muted-foreground hover:border-border-strong hover:text-foreground",
                    )}
                  >
                    {k.name}
                  </button>
                ))}
              </div>
            )}
            {kind ? (
              <>
                {kind.note ? <p className="text-xs text-muted-foreground">{kind.note}</p> : null}
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Name" id="provider-name">
                    <Input
                      id="provider-name"
                      value={name}
                      maxLength={60}
                      onChange={(e) => setName(e.target.value)}
                    />
                  </Field>
                  {keyless ? null : (
                    <Field
                      label={kind.key === "optional" ? "API key (if it needs one)" : "API key"}
                      id="provider-key"
                    >
                      <Input
                        id="provider-key"
                        type="password"
                        autoComplete="new-password"
                        value={key}
                        placeholder={
                          provider?.has_key ? `Saved (${provider.key_hint}). Empty keeps it` : ""
                        }
                        onChange={(e) => setKey(e.target.value)}
                      />
                    </Field>
                  )}
                  {keyless ? (
                    <>
                      <Field label="Location" id="provider-location">
                        <Input
                          id="provider-location"
                          value={location}
                          placeholder="global"
                          onChange={(e) => setLocation(e.target.value)}
                        />
                      </Field>
                      <Field label="Project ID" id="provider-project" className="sm:col-span-2">
                        <Input
                          id="provider-project"
                          value={project}
                          placeholder={identity.data?.project ?? "The VM's own project"}
                          onChange={(e) => setProject(e.target.value)}
                        />
                      </Field>
                      <div className="sm:col-span-2">
                        {identity.isPending ? (
                          <p className="text-xs text-muted-foreground">
                            Looking for the VM&apos;s service account…
                          </p>
                        ) : null}
                        {identity.data?.available ? (
                          <p className="text-xs break-all text-muted-foreground">
                            Signs in as{" "}
                            <span className="text-foreground">{identity.data.email}</span>
                          </p>
                        ) : null}
                        {identity.error || identity.data?.message ? (
                          <Problem>
                            {identity.error ? errorMessage(identity.error) : identity.data?.message}
                          </Problem>
                        ) : null}
                      </div>
                    </>
                  ) : null}
                  {kind.ask_url ? (
                    <Field label="Base URL" id="provider-url" className="sm:col-span-2">
                      <Input
                        id="provider-url"
                        value={baseUrl}
                        placeholder={kind.url_hint}
                        className="font-mono text-xs"
                        onChange={(e) => setBaseUrl(e.target.value)}
                      />
                    </Field>
                  ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <Button
                    size="sm"
                    variant={listed.length ? "outline" : "default"}
                    disabled={!reachable || read.isPending}
                    onClick={() => read.mutate()}
                  >
                    {read.isPending ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <Download className="size-3.5" />
                    )}
                    {kind.id === "azure" ? "Check the key" : "Get models"}
                  </Button>
                  {read.error ? <Problem>{errorMessage(read.error)}</Problem> : null}
                </div>
              </>
            ) : null}
          </Step>

          {kind ? (
            <>
              <Step
                n={2}
                title="Models"
                aside={listed.length ? `${chosen.size} of ${listed.length} chosen` : undefined}
              >
                <ModelTable
                  models={listed}
                  chosen={chosen}
                  setChosen={setChosen}
                  tests={tests}
                  canTest={Boolean(reachable)}
                  onTest={test}
                  onChange={change}
                />
                <AddByName
                  label={kind.id === "azure" ? "Deployment name" : "Add a model by name"}
                  taken={listed}
                  onAdd={(m) => {
                    setListed((all) => (all.some((o) => o.id === m.id) ? all : [m, ...all]));
                    setChosen((c) => new Set(c).add(m.id));
                  }}
                />
              </Step>

              <Step n={3} title="Workspaces">
                <RadioGroup
                  value={everywhere ? "all" : "some"}
                  onValueChange={(v) => setEverywhere(v === "all")}
                  className="gap-3"
                >
                  <Label className="flex cursor-pointer items-start gap-2.5 font-normal">
                    <RadioGroupItem value="all" className="mt-0.5" />
                    <span>
                      <span className="block text-sm text-foreground">All workspaces</span>
                      <span className="mt-0.5 block text-xs text-muted-foreground">
                        Also the platform&apos;s own settings, and workspaces added later.
                      </span>
                    </span>
                  </Label>
                  <Label className="flex cursor-pointer items-start gap-2.5 font-normal">
                    <RadioGroupItem value="some" className="mt-0.5" />
                    <span className="block text-sm text-foreground">Only the ones I choose</span>
                  </Label>
                </RadioGroup>
                {everywhere ? null : (
                  <div className="grid max-h-48 gap-1 overflow-y-auto rounded-lg border border-border/60 p-2 sm:grid-cols-2">
                    {workspaces.map((w) => (
                      <Label
                        key={w.id}
                        className="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-sm font-normal hover:bg-secondary/60"
                      >
                        <Checkbox
                          checked={ids.has(w.id)}
                          onCheckedChange={(on) => setIds((old) => toggled(old, w.id, on === true))}
                        />
                        <span className="truncate">{w.name}</span>
                        {w.disabled ? (
                          <span className="text-xs text-muted-foreground">disabled</span>
                        ) : null}
                      </Label>
                    ))}
                  </div>
                )}
              </Step>

              {askApproval ? (
                <Label className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-border/60 px-4 py-3 font-normal">
                  <Checkbox
                    checked={approve}
                    onCheckedChange={(on) => setApprove(on === true)}
                    className="mt-0.5"
                  />
                  <span>
                    <span className="block text-sm text-foreground">
                      Approve these models for agents
                    </span>
                    <span className="mt-0.5 block text-xs text-muted-foreground">
                      Adds them to the rule &ldquo;{approvalRule}&rdquo;. Agents can&apos;t run on
                      models that are not on it.
                    </span>
                  </span>
                </Label>
              ) : null}
            </>
          ) : null}
        </div>

        <DialogFooter className="items-center border-t border-border/60 px-6 py-3">
          <div className="min-w-0 flex-1 text-xs text-muted-foreground">
            {save.error ? <Problem>{errorMessage(save.error)}</Problem> : missing}
          </div>
          <Button variant="ghost" size="sm" disabled={save.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            disabled={missing != null || save.isPending}
            onClick={() => save.mutate()}
          >
            {save.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {provider
              ? "Save"
              : chosen.size
                ? `Add ${chosen.size} ${chosen.size === 1 ? "model" : "models"}`
                : "Add models"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function toggled(set: Set<string>, id: string, on: boolean): Set<string> {
  const next = new Set(set);
  if (on) next.add(id);
  else next.delete(id);
  return next;
}

function Step({
  n,
  title,
  aside,
  children,
}: {
  n: number;
  title: string;
  aside?: string | undefined;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3">
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-semibold text-foreground">
          <span className="mr-2 text-muted-foreground">{n}</span>
          {title}
        </h3>
        {aside ? <span className="text-xs text-muted-foreground">{aside}</span> : null}
      </div>
      {children}
    </section>
  );
}

function Field({
  label,
  id,
  className,
  children,
}: {
  label: string;
  id: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <Label htmlFor={id} className="text-xs text-muted-foreground">
        {label}
      </Label>
      {children}
    </div>
  );
}

function Problem({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="flex min-w-0 items-start gap-1.5 text-xs text-red">
      <AlertTriangle className="mt-px size-3.5 shrink-0" />
      <span className="min-w-0 break-words">{children}</span>
    </p>
  );
}

function ModelTable({
  models,
  chosen,
  setChosen,
  tests,
  canTest,
  onTest,
  onChange,
}: {
  models: ProviderModel[];
  chosen: Set<string>;
  setChosen: (next: Set<string>) => void;
  tests: Record<string, TestResult>;
  canTest: boolean;
  onTest: (model: string) => void;
  onChange: (id: string, patch: Partial<ProviderModel>) => void;
}) {
  const [query, setQuery] = useState("");
  const shown = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return models.filter((m) => {
      const text = `${m.id} ${m.name ?? ""}`.toLowerCase();
      return words.every((w) => text.includes(w));
    });
  }, [models, query]);

  if (!models.length)
    return (
      <p className="rounded-lg border border-dashed border-border px-4 py-5 text-center text-xs text-muted-foreground">
        No models yet. Get them from the provider, or add one by name.
      </p>
    );

  const all = shown.length > 0 && shown.every((m) => chosen.has(m.id));
  return (
    <div className="overflow-hidden rounded-lg border border-border/60">
      <div className="flex items-center gap-3 border-b border-border/60 px-3 py-2">
        <Checkbox
          aria-label="Choose every model shown"
          checked={all}
          onCheckedChange={() => {
            const next = new Set(chosen);
            for (const m of shown) {
              if (all) next.delete(m.id);
              else next.add(m.id);
            }
            setChosen(next);
          }}
        />
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={query}
            aria-label="Search models"
            placeholder="Search models"
            onChange={(e) => setQuery(e.target.value)}
            className="h-8 pl-8 text-xs"
          />
        </div>
      </div>
      <ul className="max-h-80 divide-y divide-border/40 overflow-y-auto">
        {shown.map((m) => {
          const test = tests[m.id];
          const on = chosen.has(m.id);
          return (
            <li key={m.id} className={cn("px-3 py-2.5", on && "bg-primary/5")}>
              <div className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-start gap-x-3 gap-y-2 md:grid-cols-[auto_minmax(0,1fr)_15.5rem_7rem_4rem] md:items-center">
                <Checkbox
                  id={`model-${m.id}`}
                  checked={on}
                  onCheckedChange={(v) => setChosen(toggled(chosen, m.id, v === true))}
                  className="mt-0.5 md:mt-0"
                />
                <label htmlFor={`model-${m.id}`} className="min-w-0 cursor-pointer">
                  <span className="block font-mono text-xs break-all text-foreground">{m.id}</span>
                  {m.name && m.name !== m.id ? (
                    <span className="block truncate text-xs text-muted-foreground">{m.name}</span>
                  ) : null}
                </label>
                <div className="col-span-2 col-start-2 row-start-2 flex flex-wrap gap-1 md:col-span-1 md:col-start-3 md:row-start-1">
                  {CAPABILITIES.map(({ flag, label }) => (
                    <Capability
                      key={flag}
                      label={label}
                      on={Boolean(m.capabilities[flag])}
                      fixed={m.source === "provider"}
                      onToggle={() =>
                        onChange(m.id, {
                          capabilities: { ...m.capabilities, [flag]: !m.capabilities[flag] },
                        })
                      }
                    />
                  ))}
                </div>
                <p
                  className="col-start-2 row-start-3 text-xs text-muted-foreground md:col-start-4 md:row-start-1"
                  title="Tokens it can read, and write"
                >
                  {m.max_context_length || m.max_output
                    ? `${tokens(m.max_context_length)} in, ${tokens(m.max_output)} out`
                    : "Size not given"}
                </p>
                <Button
                  size="sm"
                  variant="ghost"
                  className="col-start-3 row-start-1 h-7 md:col-start-5"
                  disabled={!canTest || test === "running"}
                  aria-label={`Test ${m.id}`}
                  title="Sends one short message. The provider may charge for it."
                  onClick={() => onTest(m.id)}
                >
                  {test === "running" ? <Loader2 className="size-3.5 animate-spin" /> : "Test"}
                </Button>
              </div>
              {test && test !== "running" ? (
                <div className="mt-1.5 pl-7">
                  {test.ok ? (
                    <p className="flex items-center gap-1.5 text-xs text-emerald">
                      <CircleCheck className="size-3.5" />
                      Answered in {((test.ms ?? 0) / 1000).toFixed(1)} s
                    </p>
                  ) : (
                    <Problem>{test.message}</Problem>
                  )}
                </div>
              ) : null}
            </li>
          );
        })}
        {shown.length === 0 ? (
          <li className="px-3 py-5 text-center text-xs text-muted-foreground">No models match.</li>
        ) : null}
      </ul>
      {models.some((m) => m.source !== "provider") ? (
        <p className="border-t border-border/60 px-3 py-2 text-xs text-muted-foreground">
          This provider doesn&apos;t say what some models can do, so it is judged from their names.
          Click a label with a dashed border to correct it.
        </p>
      ) : null}
    </div>
  );
}

function Capability({
  label,
  on,
  fixed,
  onToggle,
}: {
  label: string;
  on: boolean;
  /** The provider said so: nothing to correct. */
  fixed: boolean;
  onToggle: () => void;
}) {
  const look = cn(
    "rounded border px-1.5 py-0.5 text-[11px]",
    on
      ? "border-emerald/30 bg-emerald/10 text-emerald"
      : "border-border/60 text-muted-foreground/70 line-through",
  );
  if (fixed) return on ? <span className={look}>{label}</span> : null;
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onToggle}
      className={cn(look, "border-dashed hover:border-border-strong")}
    >
      {label}
    </button>
  );
}

function AddByName({
  label,
  taken,
  onAdd,
}: {
  label: string;
  taken: ProviderModel[];
  onAdd: (model: ProviderModel) => void;
}) {
  const [id, setId] = useState("");
  const typed = id.trim();
  const bad = /[\s,"\\]/.test(typed);
  const add = () => {
    if (!typed || bad) return;
    const known = taken.find((m) => m.id === typed);
    onAdd(
      known ?? {
        id: typed,
        name: null,
        description: null,
        max_context_length: null,
        max_output: null,
        capabilities: { completion_chat: true, function_calling: true },
        source: "manual",
      },
    );
    setId("");
  };
  return (
    <div className="space-y-1.5">
      <Label htmlFor="model-by-name" className="text-xs text-muted-foreground">
        {label}
      </Label>
      <div className="flex gap-2">
        <Input
          id="model-by-name"
          value={id}
          className="h-9 font-mono text-xs"
          onChange={(e) => setId(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        {typed ? (
          <Button size="sm" variant="ghost" aria-label="Clear" onClick={() => setId("")}>
            <X className="size-3.5" />
          </Button>
        ) : null}
        <Button size="sm" variant="outline" disabled={!typed || bad} onClick={add}>
          <Plus className="size-3.5" />
          Add
        </Button>
      </div>
      {bad ? <Problem>A model name has no spaces, commas or quotes.</Problem> : null}
    </div>
  );
}
