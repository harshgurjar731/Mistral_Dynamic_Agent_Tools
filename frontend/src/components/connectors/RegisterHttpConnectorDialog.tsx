/**
 * Register an API as an HTTP connector from its OpenAPI 3.x document — the
 * other way an integration can avoid generated code (Mistral private preview,
 * offered only when HTTP_CONNECTORS_ENABLED is on).
 *
 * The document is checked first (it must be OpenAPI 3.x with operations); the
 * connector is then created with `protocol: "http"`, so agents and workflow
 * steps call the API through Mistral like any other connector. An API key can
 * be sent as a header; Mistral keeps secret header values encrypted.
 */
import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { CheckCircle2, FileJson, Loader2 } from "lucide-react";
import { connectorsApi, errorMessage, QK } from "@/api";
import type { Connector } from "@/types";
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

export function RegisterHttpConnectorDialog({
  open,
  onOpenChange,
  service,
  openapiUrl,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  service?: string | undefined;
  /** The planner's suggestion, if it knew the document. */
  openapiUrl?: string | undefined;
  onSaved?: ((connector: Connector) => void) | undefined;
}) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [headerName, setHeaderName] = useState("");
  const [headerValue, setHeaderValue] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(service ?? "");
    setUrl(openapiUrl ?? "");
    setHeaderName("");
    setHeaderValue("");
  }, [open, service, openapiUrl]);

  const check = useMutation({ mutationFn: () => connectorsApi.checkOpenapi(url.trim()) });
  useEffect(() => check.reset(), [url]); // eslint-disable-line react-hooks/exhaustive-deps

  const create = useMutation({
    mutationFn: () =>
      connectorsApi.createHttp({
        name: name.trim(),
        openapi_url: url.trim(),
        ...(headerName.trim() && headerValue
          ? { headers: { [headerName.trim()]: headerValue } }
          : {}),
      }),
    onSuccess: (connector) => {
      toast.success(
        `HTTP connector ${connector.name} registered` +
          (connector.operations ? ` (${connector.operations} operations)` : ""),
      );
      void qc.invalidateQueries({ queryKey: QK.connectors() });
      onSaved?.(connector);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const checked = check.data;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Register an HTTP connector</DialogTitle>
          <DialogDescription>
            From the API's OpenAPI 3.x document. Mistral calls the API from the document, so no code
            is written for {service || "it"}. Preview feature.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="http-conn-url">OpenAPI document URL</Label>
            <div className="flex gap-2">
              <Input
                id="http-conn-url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://api.example.com/openapi.json"
              />
              <Button
                type="button"
                variant="outline"
                disabled={!url.trim() || check.isPending}
                onClick={() => check.mutate()}
              >
                {check.isPending ? <Loader2 className="size-3.5 animate-spin" /> : "Check"}
              </Button>
            </div>
            {checked ? (
              checked.ok ? (
                <p className="flex items-center gap-1 text-[11px] text-emerald">
                  <CheckCircle2 className="size-3" />
                  {checked.title || "OpenAPI"} {checked.version} — {checked.operations} operation(s)
                </p>
              ) : (
                <p className="text-[11px] text-red">{checked.problem}</p>
              )
            ) : openapiUrl && url === openapiUrl ? (
              <p className="text-[11px] text-muted-foreground">
                Suggested by the planner — check it before registering.
              </p>
            ) : null}
          </div>
          <div className="space-y-1">
            <Label htmlFor="http-conn-name">Name</Label>
            <Input
              id="http-conn-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Defaults to the document's title"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div className="space-y-1">
              <Label htmlFor="http-conn-header">API key header (optional)</Label>
              <Input
                id="http-conn-header"
                value={headerName}
                onChange={(e) => setHeaderName(e.target.value)}
                placeholder="X-API-Key"
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="http-conn-value">Value</Label>
              <Input
                id="http-conn-value"
                type="password"
                value={headerValue}
                onChange={(e) => setHeaderValue(e.target.value)}
                autoComplete="off"
              />
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            disabled={!url.trim() || create.isPending || checked?.ok === false}
            onClick={() => create.mutate()}
          >
            {create.isPending ? (
              <Loader2 className="mr-1.5 size-3.5 animate-spin" />
            ) : (
              <FileJson className="mr-1.5 size-3.5" />
            )}
            Register
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
