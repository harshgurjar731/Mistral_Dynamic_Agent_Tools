import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Globe, RotateCcw } from "lucide-react";
import { useEffect, useRef } from "react";
import { adminApi, authKeys, type MistralEnvironment, type MistralEnvironmentId } from "@/api/auth";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

/** What the field edits: the environment and the base URL its key is used at. */
export interface MistralEnvironmentValue {
  environment: MistralEnvironmentId;
  baseUrl: string;
}

const CUSTOM: { id: "custom"; label: string } = { id: "custom", label: "Custom" };

/** The environment choices with their suggested URLs (platform settings). */
export function useMistralEnvironments() {
  return useQuery({
    queryKey: authKeys.admin.environments(),
    queryFn: adminApi.mistralEnvironments,
    staleTime: 60_000,
  });
}

export function environmentLabel(id: MistralEnvironmentId | undefined | null): string {
  if (id === "serverless") return "Serverless";
  if (id === "development") return "Development";
  return "Custom";
}

/** The URL ``environment`` is prefilled with ("" when it has none). */
export function suggestedUrl(
  environments: MistralEnvironment[] | undefined,
  environment: MistralEnvironmentId,
): string {
  return environments?.find((e) => e.id === environment)?.suggested_url ?? "";
}

/**
 * Pick the workspace's Mistral environment and its base URL.
 *
 * Choosing an environment fills the URL with its suggested one (a platform
 * setting); the URL stays editable, and an edited URL is what is saved.
 * ``prefill`` fills the suggested URL once the choices load, for a new
 * workspace whose URL is still empty.
 */
export function MistralEnvironmentField({
  value,
  onChange,
  idPrefix = "ws-env",
  prefill = false,
  disabled = false,
}: {
  value: MistralEnvironmentValue;
  onChange: (v: MistralEnvironmentValue) => void;
  idPrefix?: string;
  prefill?: boolean;
  disabled?: boolean;
}) {
  const q = useMistralEnvironments();
  const environments = q.data?.environments;
  const choices = [...(environments ?? []), CUSTOM];
  const suggested =
    value.environment === "custom" ? "" : suggestedUrl(environments, value.environment);
  const edited = value.environment !== "custom" && !!value.baseUrl && value.baseUrl !== suggested;

  // A new workspace starts on the default environment's suggested URL.
  const prefilled = useRef(false);
  useEffect(() => {
    if (!prefill || prefilled.current || !environments) return;
    prefilled.current = true;
    if (!value.baseUrl && value.environment !== "custom") {
      onChange({ ...value, baseUrl: suggestedUrl(environments, value.environment) });
    }
  }, [prefill, environments, value, onChange]);

  function choose(id: MistralEnvironmentId) {
    if (id === value.environment) return;
    // Custom keeps what is typed; an environment takes its suggested URL.
    onChange({
      environment: id,
      baseUrl: id === "custom" ? value.baseUrl : suggestedUrl(environments, id),
    });
  }

  return (
    <div className="space-y-2">
      <Label className="text-xs" id={`${idPrefix}-label`}>
        Mistral environment
      </Label>
      <div
        role="radiogroup"
        aria-labelledby={`${idPrefix}-label`}
        className="grid grid-cols-3 gap-1 rounded-md border border-border bg-background-elevated p-1"
      >
        {choices.map((c) => {
          const active = value.environment === c.id;
          return (
            <button
              key={c.id}
              type="button"
              role="radio"
              aria-checked={active}
              disabled={disabled}
              onClick={() => choose(c.id)}
              className={cn(
                "rounded px-2 py-1.5 text-xs font-medium transition",
                active
                  ? "bg-primary/15 text-primary shadow-sm"
                  : "text-muted-foreground hover:bg-surface-hover hover:text-foreground",
                disabled && "cursor-not-allowed opacity-60",
              )}
            >
              {c.label}
            </button>
          );
        })}
      </div>

      <div className="space-y-1.5">
        <Label htmlFor={`${idPrefix}-url`} className="text-xs">
          Base URL
        </Label>
        <div className="relative">
          <Globe className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            id={`${idPrefix}-url`}
            type="url"
            inputMode="url"
            spellCheck={false}
            autoComplete="off"
            value={value.baseUrl}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, baseUrl: e.target.value })}
            placeholder={suggested || "https://…"}
            className="pl-8 font-mono text-xs"
            required
          />
        </div>
        {value.environment === "custom" ? (
          <p className="text-[11px] text-muted-foreground">
            Any Mistral-compatible endpoint, such as a proxy or a regional URL.
          </p>
        ) : q.isLoading ? (
          <p className="text-[11px] text-muted-foreground">Loading the suggested URL…</p>
        ) : !suggested ? (
          <p className="text-[11px] text-amber">
            No URL is suggested for {environmentLabel(value.environment)} yet. Enter it here, or set
            it once for everyone in{" "}
            <Link to="/settings" className="underline underline-offset-2">
              Platform settings
            </Link>{" "}
            (Model catalog sync).
          </p>
        ) : edited ? (
          <p className="flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
            Changed from the suggested <span className="font-mono">{suggested}</span>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onChange({ ...value, baseUrl: suggested })}
              className="inline-flex items-center gap-0.5 text-primary hover:underline"
            >
              <RotateCcw className="size-3" /> Use suggested
            </button>
          </p>
        ) : (
          <p className="text-[11px] text-muted-foreground">
            Suggested for {environmentLabel(value.environment)}. Change it if this workspace's key
            uses another URL.
          </p>
        )}
      </div>
    </div>
  );
}
