import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Loader2, Save } from "lucide-react";
import { useState } from "react";
import { errorMessage, QK, settingsApi } from "@/api";
import { AdminPage, PageHeader } from "@/components/admin/parts";
import { NavLayoutEditor } from "@/components/settings/NavLayoutEditor";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/ErrorState";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/lib/notify";

export const Route = createFileRoute("/admin/navigation")({
  head: () => ({ meta: [{ title: "Navigation menu — Admin console" }] }),
  component: AdminNavigationPage,
});

/** The app's menu for everyone: the platform's UI_NAV_LAYOUT value, edited on its own. */
function AdminNavigationPage() {
  const qc = useQueryClient();
  const config = useQuery({
    queryKey: QK.platformConfig(),
    queryFn: settingsApi.publicPlatform,
  });
  const saved = String(config.data?.ui["UI_NAV_LAYOUT"] ?? "");
  /** Null: nothing edited since the last save. */
  const [draft, setDraft] = useState<string | null>(null);
  const value = draft ?? saved;
  const dirty = value !== saved;

  const save = useMutation({
    mutationFn: (layout: string) => settingsApi.update({ backend: { UI_NAV_LAYOUT: layout } }),
    onSuccess: async () => {
      // Covers the public config too, which the app's sidebar reads.
      await qc.invalidateQueries({ queryKey: QK.settings() });
      setDraft(null);
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <AdminPage>
      <PageHeader
        title="Navigation menu"
        description="The app's sidebar, for every workspace. Add and rename sections, and put any page in any of them. A hidden page still opens from a link, and people only see pages their role allows. A workspace given its own menu in Settings keeps it."
      />
      {config.isLoading ? (
        <Skeleton className="h-96 w-full rounded-lg" />
      ) : config.isError && !config.data ? (
        <ErrorState error={config.error} onRetry={() => void config.refetch()} />
      ) : (
        <>
          <NavLayoutEditor value={value} onChange={setDraft} disabled={save.isPending} />
          {/* Stays in view: the menu is longer than most screens. */}
          <div className="sticky bottom-4 z-10 mt-4 flex items-center gap-2 rounded-xl border border-border bg-background-elevated px-4 py-3 shadow-lg">
            <span role="status" className="mr-auto text-xs text-muted-foreground">
              {dirty ? "Unsaved changes" : save.isSuccess ? "Saved" : "No changes"}
            </span>
            {dirty ? (
              <Button
                variant="ghost"
                size="sm"
                disabled={save.isPending}
                onClick={() => setDraft(null)}
              >
                Discard
              </Button>
            ) : null}
            <Button
              size="sm"
              disabled={!dirty || save.isPending}
              onClick={() => save.mutate(value)}
              className="gap-1.5"
            >
              {save.isPending ? (
                <Loader2 className="size-4 animate-spin" />
              ) : (
                <Save className="size-4" />
              )}
              Save menu
            </Button>
          </div>
        </>
      )}
    </AdminPage>
  );
}
