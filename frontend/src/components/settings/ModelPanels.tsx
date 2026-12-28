import { useMemo, useState } from "react";
import { CheckCircle2, KeyRound, Search } from "lucide-react";
import type { CatalogModel } from "@/api/settings";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { formatContext } from "./settingsModel";

const CAP_FILTERS = [
  { id: "all", label: "All" },
  { id: "completion_chat", label: "Chat" },
  { id: "function_calling", label: "Tools" },
  { id: "reasoning", label: "Reasoning" },
  { id: "vision", label: "Vision" },
  { id: "ocr", label: "OCR" },
  { id: "moderation", label: "Moderation" },
  { id: "audio", label: "Audio" },
] as const;

const SHOWN_CAPS = [
  "completion_chat",
  "function_calling",
  "reasoning",
  "vision",
  "ocr",
  "moderation",
  "audio_transcription",
  "completion_fim",
];
const CAP_SHORT: Record<string, string> = {
  completion_chat: "chat",
  function_calling: "tools",
  completion_fim: "fim",
  audio_transcription: "transcribe",
};

/** One model list, searchable and filterable by capability. */
export function ModelCatalogBrowser({ models }: { models: CatalogModel[] }) {
  const [query, setQuery] = useState("");
  const [cap, setCap] = useState<(typeof CAP_FILTERS)[number]["id"]>("all");
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return models.filter(
      (m) =>
        (cap === "all" || m.capabilities[cap]) &&
        (!q ||
          m.id.toLowerCase().includes(q) ||
          m.aliases.some((a) => a.toLowerCase().includes(q))),
    );
  }, [models, query, cap]);

  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[200px] flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search models or aliases…"
            className="h-8 pl-8 text-xs"
          />
        </div>
        <div className="flex flex-wrap gap-1">
          {CAP_FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => setCap(f.id)}
              className={cn(
                "rounded-md border px-2 py-1 text-[11px]",
                cap === f.id
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border text-muted-foreground hover:text-foreground",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>
      <div className="mt-3 max-h-[420px] overflow-auto rounded-lg border border-border/60">
        <table className="w-full min-w-[640px] text-left text-xs">
          <thead className="sticky top-0 bg-background-elevated">
            <tr className="text-[10px] tracking-wider text-muted-foreground uppercase">
              <th className="px-3 py-2 font-medium">Model</th>
              <th className="px-3 py-2 font-medium">Capabilities</th>
              <th className="px-3 py-2 font-medium">Context</th>
              <th className="px-3 py-2 font-medium">Status</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((m) => (
              <tr key={m.id} className="border-t border-border/30 align-top">
                <td className="px-3 py-2">
                  <p className="font-mono text-foreground">{m.id}</p>
                  {m.aliases.length ? (
                    <p className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                      = {m.aliases.join(", ")}
                    </p>
                  ) : null}
                </td>
                <td className="px-3 py-2">
                  <div className="flex flex-wrap gap-1">
                    {SHOWN_CAPS.filter((c) => m.capabilities[c]).map((c) => (
                      <span
                        key={c}
                        className="rounded border border-border bg-secondary px-1.5 py-0.5 text-[10px] text-muted-foreground"
                      >
                        {CAP_SHORT[c] ?? c}
                      </span>
                    ))}
                  </div>
                </td>
                <td className="px-3 py-2 font-mono text-muted-foreground">
                  {formatContext(m.max_context_length)}
                </td>
                <td className="px-3 py-2">
                  {m.deprecation ? (
                    <span className="text-amber">
                      Deprecated {new Date(m.deprecation).toLocaleDateString()}
                      {m.deprecation_replacement_model
                        ? ` → ${m.deprecation_replacement_model}`
                        : ""}
                    </span>
                  ) : (
                    <span className="text-emerald">Active</span>
                  )}
                </td>
              </tr>
            ))}
            {shown.length === 0 ? (
              <tr>
                <td colSpan={4} className="px-3 py-6 text-center text-muted-foreground">
                  No models match.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const PROVIDER_NAME: Record<string, string> = {
  mistral: "Mistral",
  openai: "OpenAI",
  anthropic: "Anthropic",
};

/**
 * Which model providers agents can use in this workspace. Mistral always; OpenAI
 * and Anthropic once the workspace's vault holds their key (allowed for the
 * "agents" consumer). Their models then appear in every model list with a
 * provider prefix, e.g. "openai:gpt-5", and run on the Agents SDK.
 */
export function ModelProvidersList({
  providers,
}: {
  providers: { provider: string; secret: string | null; usable: boolean; reason: string }[];
}) {
  return (
    <ul className="space-y-1.5">
      {providers.map((p) => (
        <li
          key={p.provider}
          className="flex items-center gap-2 rounded-lg border border-border/60 px-3 py-2 text-xs"
        >
          {p.usable ? (
            <CheckCircle2 className="size-3.5 text-emerald" />
          ) : (
            <KeyRound className="size-3.5 text-muted-foreground" />
          )}
          <span className="font-medium text-foreground">
            {PROVIDER_NAME[p.provider] ?? p.provider}
          </span>
          <span className="ml-auto text-[11px] text-muted-foreground">
            {p.provider === "mistral"
              ? "The workspace's Mistral key"
              : p.usable
                ? `Key ${p.secret} in the vault — models usable as "${p.provider}:<model>"`
                : `Add ${p.secret} to the vault (Settings → Vault), allowed for "agents"`}
          </span>
        </li>
      ))}
    </ul>
  );
}
