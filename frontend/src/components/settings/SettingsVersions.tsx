/**
 * Settings versions: pick a named configuration and every setting on both
 * services takes its values. "Manage" saves the current settings under a name,
 * updates a saved version and deletes one.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Layers, Plus, Settings2, Trash2 } from "lucide-react";
import { errorMessage, QK, settingsApi } from "@/api";
import type { SettingsVersion } from "@/api/settings";
import { formatWhen } from "@/components/settings/settingsModel";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "@/lib/notify";

export interface Confirm {
  title: string;
  body: string;
  action: string;
  run: () => void;
}

export function SettingsVersions({
  canEdit,
  unsaved,
  onConfirm,
}: {
  canEdit: boolean;
  /** The page has edits that are not saved yet. */
  unsaved: boolean;
  onConfirm: (c: Confirm) => void;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const versionsQ = useQuery({
    queryKey: QK.settingsVersions(),
    queryFn: settingsApi.versions,
    enabled: canEdit,
  });
  const versions = versionsQ.data?.versions ?? [];
  const current = versions.find((v) => v.in_use);

  const refresh = () => qc.invalidateQueries({ queryKey: QK.settings() });
  const onError = (e: unknown) => toast.error(errorMessage(e));

  const apply = useMutation({
    mutationFn: (v: SettingsVersion) => settingsApi.applyVersion(v.id),
    onSuccess: (res, v) => {
      qc.setQueryData(QK.settings(), res);
      const n = res.changed.backend.length + res.changed.tool_service.length;
      const notes = [
        res.skipped.length ? `Not applied (no longer valid): ${res.skipped.join(", ")}.` : "",
        res.restart_pending ? "Some values apply after a restart." : "",
      ].filter(Boolean);
      toast.success(`Now using “${v.name}” — ${n} setting${n === 1 ? "" : "s"} changed`, {
        description: notes.join(" ") || undefined,
      });
      refresh();
    },
    onError,
  });
  const create = useMutation({
    mutationFn: (n: string) => settingsApi.saveVersion(n),
    onSuccess: (_res, n) => {
      setName("");
      toast.success(`Saved the current settings as “${n}”`);
      refresh();
    },
    onError,
  });
  const overwrite = useMutation({
    mutationFn: (v: SettingsVersion) => settingsApi.overwriteVersion(v.id),
    onSuccess: (_res, v) => {
      toast.success(`Updated “${v.name}” with the current settings`);
      refresh();
    },
    onError,
  });
  const remove = useMutation({
    mutationFn: (v: SettingsVersion) => settingsApi.deleteVersion(v.id),
    onSuccess: (_res, v) => {
      toast.success(`Deleted “${v.name}”`);
      refresh();
    },
    onError,
  });
  const busy = apply.isPending || create.isPending || overwrite.isPending || remove.isPending;

  if (!canEdit) return null;

  const askApply = (id: string) => {
    const v = versions.find((x) => x.id === id);
    if (!v || v.in_use) return;
    onConfirm({
      title: `Switch to “${v.name}”?`,
      body:
        "Every setting on the backend, the Tool Service and this interface takes this version's value." +
        (current
          ? ""
          : " Your current settings are not saved as a version and will be lost — cancel and save them first if you want them back later."),
      action: "Switch version",
      run: () => apply.mutate(v),
    });
  };
  const ask = (c: Confirm) => {
    setOpen(false);
    onConfirm(c);
  };

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/60 bg-background-elevated/50 px-3 py-2">
      <Layers className="size-4 text-muted-foreground" />
      <span className="text-sm text-foreground">Settings version</span>
      {versionsQ.isError ? (
        <span className="text-xs text-red">{errorMessage(versionsQ.error)}</span>
      ) : (
        <Select
          value={current?.id ?? ""}
          onValueChange={askApply}
          disabled={busy || unsaved || !versions.length}
        >
          <SelectTrigger className="h-8 w-60" aria-label="Settings version">
            <SelectValue placeholder={versionsQ.isLoading ? "Loading…" : "Custom (not saved)"} />
          </SelectTrigger>
          <SelectContent>
            {versions.map((v) => (
              <SelectItem key={v.id} value={v.id}>
                {v.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <Button
        variant="outline"
        size="sm"
        disabled={busy || unsaved || !versionsQ.data}
        onClick={() => setOpen(true)}
      >
        <Settings2 className="size-3.5" />
        Save or manage
      </Button>
      {unsaved ? (
        <span className="text-xs text-muted-foreground">
          Save or discard your changes to use versions.
        </span>
      ) : null}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Settings versions</DialogTitle>
            <DialogDescription>
              A version keeps every setting on this page except secrets and values set in .env.
            </DialogDescription>
          </DialogHeader>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) create.mutate(name.trim());
            }}
          >
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={60}
              placeholder="Name for the current settings"
              aria-label="Name for the current settings"
            />
            <Button type="submit" size="sm" disabled={!name.trim() || busy}>
              <Plus className="size-3.5" />
              Save
            </Button>
          </form>
          <ul className="max-h-80 space-y-2 overflow-y-auto">
            {versions.map((v) => (
              <li
                key={v.id}
                className="flex items-center gap-2 rounded-lg border border-border/60 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm text-foreground">
                    {v.name}
                    {v.in_use ? <span className="ml-2 text-xs text-emerald">In use</span> : null}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {v.builtin ? `Built-in. ${v.description}` : `Saved ${formatWhen(v.saved_at)}`}
                  </p>
                </div>
                {!v.builtin ? (
                  <>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy || v.in_use}
                      onClick={() =>
                        ask({
                          title: `Update “${v.name}”?`,
                          body: "Its saved values are replaced with the current settings.",
                          action: "Update version",
                          run: () => overwrite.mutate(v),
                        })
                      }
                    >
                      Update
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="text-red hover:text-red"
                      aria-label={`Delete ${v.name}`}
                      disabled={busy}
                      onClick={() =>
                        ask({
                          title: `Delete “${v.name}”?`,
                          body: "The saved version is removed. The settings in effect do not change.",
                          action: "Delete version",
                          run: () => remove.mutate(v),
                        })
                      }
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        </DialogContent>
      </Dialog>
    </div>
  );
}
