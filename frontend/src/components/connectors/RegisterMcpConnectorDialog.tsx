/**
 * Register an MCP server as a connector — from a build's "what this needs from
 * you" question, when the integration it needs has no connector yet.
 *
 * The server is created as a Mistral custom connector (`POST /connectors`), so
 * agents and workflow steps use it like any other connector and a deployment
 * package can recreate it on another workspace. Authentication: none, a bearer
 * token (stored as the connector's credential), or OAuth client credentials
 * (sign in afterwards from the Connectors page).
 */
import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import { Loader2, Plug } from "lucide-react";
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
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

type Auth = "none" | "bearer" | "oauth2";

function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 64);
}

export function RegisterMcpConnectorDialog({
  open,
  onOpenChange,
  service,
  operations,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The service the build needs (prefills the name and description). */
  service?: string | undefined;
  operations?: string | undefined;
  onSaved?: ((connector: Connector) => void) | undefined;
}) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [server, setServer] = useState("");
  const [auth, setAuth] = useState<Auth>("none");
  const [token, setToken] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(slug(service ? `${service}_mcp` : ""));
    setDescription(
      service ? `${service} through its MCP server${operations ? ` — ${operations}` : ""}.` : "",
    );
    setServer("");
    setAuth("none");
    setToken("");
    setClientId("");
    setClientSecret("");
  }, [open, service, operations]);

  const create = useMutation({
    mutationFn: async () => {
      const connector = await connectorsApi.create({
        name,
        description,
        server: server.trim(),
        ...(auth === "oauth2"
          ? { auth_data: { client_id: clientId.trim(), client_secret: clientSecret } }
          : {}),
      });
      if (auth === "bearer" && token.trim() && connector.id) {
        await connectorsApi.createCredentials(connector.id, {
          name: "default",
          credentials: { bearer_token: token.trim() },
          is_default: true,
        });
      }
      return connector;
    },
    onSuccess: (connector) => {
      setToken("");
      setClientSecret("");
      toast.success(
        auth === "oauth2"
          ? `Connector "${connector.name}" registered — sign in to it from the Connectors page before the build runs it.`
          : `Connector "${connector.name}" registered.`,
      );
      void qc.invalidateQueries({ queryKey: QK.connectors() });
      onSaved?.(connector);
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  const ok =
    /^[A-Za-z0-9_-]{1,64}$/.test(name) &&
    description.trim().length > 0 &&
    /^https?:\/\//.test(server.trim()) &&
    (auth !== "oauth2" || (clientId.trim() && clientSecret)) &&
    (auth !== "bearer" || token.trim());

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <Plug className="size-4 text-primary" /> Register an MCP server
          </DialogTitle>
          <DialogDescription className="text-xs">
            It becomes a connector: the build uses it for {service || "this integration"}, and an
            exported workflow recreates it on the target workspace. The server must be reachable
            from Mistral (a public HTTPS URL).
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2.5">
          <div className="space-y-1">
            <Label className="text-xs">Server URL</Label>
            <Input
              value={server}
              onChange={(e) => setServer(e.target.value)}
              placeholder="https://mcp.example.com/sse"
              className="font-mono text-xs"
              autoFocus
            />
          </div>
          <div className="space-y-1">
            <Label className="text-xs">Name</Label>
            <Input
              value={name}
              onChange={(e) => setName(slug(e.target.value))}
              placeholder="jira_mcp"
              className="font-mono text-xs"
            />
          </div>
          <div className="space-y-1">
            <Label className="text-xs">What it does</Label>
            <Textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={2}
              className="text-xs"
            />
          </div>
          <div className="space-y-1">
            <Label className="text-xs">Authentication</Label>
            <div role="radiogroup" className="flex gap-1.5">
              {(
                [
                  ["none", "None"],
                  ["bearer", "Bearer token"],
                  ["oauth2", "OAuth app"],
                ] as const
              ).map(([a, text]) => (
                <button
                  key={a}
                  type="button"
                  role="radio"
                  aria-checked={auth === a}
                  onClick={() => setAuth(a)}
                  className={cn(
                    "flex-1 rounded-lg border px-2 py-1.5 text-[11px]",
                    auth === a
                      ? "border-primary bg-primary/10"
                      : "border-border text-muted-foreground",
                  )}
                >
                  {text}
                </button>
              ))}
            </div>
          </div>
          {auth === "bearer" ? (
            <Input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Access token"
              className="font-mono text-xs"
              autoComplete="off"
            />
          ) : null}
          {auth === "oauth2" ? (
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                placeholder="Client ID"
                className="font-mono text-xs"
              />
              <Input
                type="password"
                value={clientSecret}
                onChange={(e) => setClientSecret(e.target.value)}
                placeholder="Client secret"
                className="font-mono text-xs"
                autoComplete="off"
              />
            </div>
          ) : null}
        </div>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button size="sm" disabled={!ok || create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Register and use it
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
