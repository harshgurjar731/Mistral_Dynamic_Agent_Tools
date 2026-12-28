import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { SettingsVersions, type Confirm } from "./SettingsVersions";

const settings = (n: number) => `${n} setting${n === 1 ? "" : "s"}`;

/** The configuration as a whole: versions of it, its defaults, and starting over. */
export function ConfigurationPanel({
  canEdit,
  unsaved,
  changed,
  savedDefaults,
  scopeName,
  busy,
  onConfirm,
  onSaveDefaults,
  onClearDefaults,
  onReset,
}: {
  canEdit: boolean;
  unsaved: boolean;
  /** Settings changed for whom the page shows. */
  changed: number;
  savedDefaults: number;
  /** The picked workspaces, or "" for the platform. */
  scopeName: string;
  busy: boolean;
  onConfirm: (c: Confirm) => void;
  onSaveDefaults: () => void;
  onClearDefaults: () => void;
  onReset: () => void;
}) {
  if (!canEdit)
    return (
      <p className="text-sm text-muted-foreground">Versions and resets are for platform admins.</p>
    );
  if (scopeName)
    return (
      <Rows>
        <Row
          title="Follow the platform again"
          body={
            changed
              ? `Removes the ${settings(changed)} set only for ${scopeName}.`
              : `${scopeName} already uses the platform's values everywhere.`
          }
        >
          <Button
            variant="outline"
            size="sm"
            className="text-red hover:text-red"
            disabled={busy || !changed}
            onClick={() =>
              onConfirm({
                title: `Use the platform's values in ${scopeName}?`,
                body: "Every value set for these workspaces is removed, on the backend, the Tool Service and the interface.",
                action: "Use the platform's values",
                run: onReset,
              })
            }
          >
            Remove own values
          </Button>
        </Row>
        <p className="px-5 py-4 text-xs text-muted-foreground">
          Versions and defaults belong to the whole platform. Choose “All workspaces” above to use
          them.
        </p>
      </Rows>
    );
  return (
    <div className="space-y-4">
      <SettingsVersions canEdit unsaved={unsaved} onConfirm={onConfirm} />
      <Rows>
        <Row
          title="My defaults"
          body={
            savedDefaults
              ? `${settings(savedDefaults)} saved. “Reset” returns to these, and they are kept when the app is rebuilt.`
              : "Keep today's values as the ones “Reset” returns to, also after a rebuild."
          }
        >
          <Button
            variant="outline"
            size="sm"
            disabled={!changed || unsaved || busy}
            title={
              unsaved
                ? "Save or discard your unsaved changes first"
                : changed
                  ? undefined
                  : "No changed values to save"
            }
            onClick={() =>
              onConfirm({
                title: `Make ${changed} changed value${changed === 1 ? "" : "s"} your defaults?`,
                body: "Nothing changes in how the app runs now. These values are kept when the app is rebuilt, and “Reset” returns to them instead of the built-in defaults.",
                action: "Save as my defaults",
                run: onSaveDefaults,
              })
            }
          >
            Save as my defaults
          </Button>
          {savedDefaults ? (
            <Button
              variant="ghost"
              size="sm"
              disabled={busy}
              onClick={() =>
                onConfirm({
                  title: `Remove your ${savedDefaults} saved default${savedDefaults === 1 ? "" : "s"}?`,
                  body: "Those settings go back to .env, else the built-in defaults. Changed values you have not saved as defaults stay.",
                  action: "Remove my defaults",
                  run: onClearDefaults,
                })
              }
            >
              Remove
            </Button>
          ) : null}
        </Row>
        <Row
          title="Reset everything"
          body={
            changed
              ? `${settings(changed)} changed for the platform. Workspaces keep the values set only for them.`
              : "Every setting already has its default."
          }
        >
          <Button
            variant="outline"
            size="sm"
            className="text-red hover:text-red"
            disabled={busy || !changed}
            onClick={() =>
              onConfirm({
                title: "Reset every setting to default?",
                body: "All values changed here — backend, Tool Service and interface — go back to their defaults (yours if saved, else .env, else built-in). Workspaces with their own values keep them.",
                action: "Reset to defaults",
                run: onReset,
              })
            }
          >
            Reset all
          </Button>
        </Row>
      </Rows>
    </div>
  );
}

function Rows({ children }: { children: ReactNode }) {
  return (
    <div
      className="divide-y divide-border/40 rounded-2xl border border-border/60"
      style={{ background: "var(--surface)" }}
    >
      {children}
    </div>
  );
}

function Row({ title, body, children }: { title: string; body: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4">
      <div className="min-w-0 flex-1 basis-64">
        <p className="text-sm font-medium text-foreground">{title}</p>
        <p className="mt-0.5 text-xs text-muted-foreground">{body}</p>
      </div>
      <div className="flex flex-wrap gap-2">{children}</div>
    </div>
  );
}
