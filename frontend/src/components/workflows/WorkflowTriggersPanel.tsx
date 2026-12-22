/**
 * Phase 7 — what starts a workflow besides a person pressing "Run":
 *
 * - Le Chat: the published workflow is offered as an assistant in Le Chat
 *   (`available_in_chat_assistant` on Mistral).
 * - Schedule: one cron schedule per workflow, applied on Mistral once the
 *   workflow is published. The planner suggests one when the request reads
 *   like recurring work; it starts switched off.
 * - Webhooks: inbound URLs that start a run with the POSTed JSON as input.
 *   The secret URL is shown once, when it is created or rotated.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "@/lib/notify";
import {
  CalendarClock,
  Copy,
  Loader2,
  MessageSquare,
  Play,
  RotateCw,
  Trash2,
  Webhook,
} from "lucide-react";
import { errorMessage, workflowsApi } from "@/api";
import type { WorkflowSchedule, WorkflowTriggers } from "@/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ErrorState } from "@/components/ui/ErrorState";
import { TableSkeleton } from "@/components/ui/Skeletons";
import { formatTimestamp } from "@/lib/status";
import { useAllowed } from "@/lib/policy";

const block = "rounded-xl border border-border/50 bg-background/40 p-4";

function triggersKey(name: string) {
  return ["workflow-triggers", name] as const;
}

export function WorkflowTriggersPanel({ workflowName }: { workflowName: string }) {
  const allowed = useAllowed();
  const canEdit = allowed("PUT", `/api/workflows/${encodeURIComponent(workflowName)}/schedule`);
  const query = useQuery({
    queryKey: triggersKey(workflowName),
    queryFn: () => workflowsApi.triggers(workflowName),
  });

  if (query.isLoading) return <TableSkeleton rows={3} />;
  if (query.isError || !query.data)
    return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;

  const data = query.data;
  return (
    <div className="space-y-4 p-4">
      {data.published ? null : (
        <p className="rounded-lg bg-amber-500/10 px-3 py-2 text-xs text-amber-600 dark:text-amber-400">
          This workflow is not published yet. Settings are saved now and take effect on Mistral when
          you publish it.
        </p>
      )}
      <ChatAssistantBlock workflowName={workflowName} data={data} canEdit={canEdit} />
      <ScheduleBlock
        key={data.schedule?.id ?? "new"}
        workflowName={workflowName}
        data={data}
        canEdit={canEdit}
      />
      <WebhooksBlock workflowName={workflowName} data={data} canEdit={canEdit} />
    </div>
  );
}

function ChatAssistantBlock({
  workflowName,
  data,
  canEdit,
}: {
  workflowName: string;
  data: WorkflowTriggers;
  canEdit: boolean;
}) {
  const qc = useQueryClient();
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => workflowsApi.setChatAssistant(workflowName, enabled),
    onSuccess: (res) => {
      toast.success(res.available_in_chat ? "Offered in Le Chat" : "Removed from Le Chat");
      if (res.note) toast.message(res.note);
      void qc.invalidateQueries({ queryKey: triggersKey(workflowName) });
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  return (
    <div className={block}>
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-start gap-2">
          <MessageSquare className="mt-0.5 size-4 text-muted-foreground" />
          <div>
            <p className="text-sm font-medium">Available in Le Chat</p>
            <p className="text-xs text-muted-foreground">
              People in your Mistral organisation can start this workflow from Le Chat.
            </p>
          </div>
        </div>
        <Switch
          checked={data.available_in_chat}
          disabled={!canEdit || toggle.isPending}
          onCheckedChange={(v) => toggle.mutate(v)}
          aria-label="Available in Le Chat"
        />
      </div>
    </div>
  );
}

function scheduleStatus(s: WorkflowSchedule | null, published: boolean): string {
  if (!s) return "No schedule.";
  if (!s.enabled) return "Saved, switched off.";
  if (s.remote_error) return `Not applied on Mistral: ${s.remote_error}`;
  if (s.applied) return "Active on Mistral.";
  return published ? "Waiting to be applied." : "Applied when the workflow is published.";
}

function ScheduleBlock({
  workflowName,
  data,
  canEdit,
}: {
  workflowName: string;
  data: WorkflowTriggers;
  canEdit: boolean;
}) {
  const qc = useQueryClient();
  const current = data.schedule;
  const [cron, setCron] = useState(current?.cron ?? "");
  const [timeZone, setTimeZone] = useState(
    current?.time_zone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC",
  );
  const [enabled, setEnabled] = useState(current?.enabled ?? true);
  const refresh = () => void qc.invalidateQueries({ queryKey: triggersKey(workflowName) });

  const save = useMutation({
    mutationFn: () =>
      workflowsApi.setSchedule(workflowName, {
        cron: cron.trim(),
        time_zone: timeZone.trim() || "UTC",
        input: current?.input ?? {},
        enabled,
      }),
    onSuccess: (res) => {
      if (res.schedule.remote_error) toast.error(res.schedule.remote_error);
      else toast.success("Schedule saved");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: () => workflowsApi.deleteSchedule(workflowName),
    onSuccess: () => {
      toast.success("Schedule removed");
      setCron("");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const runNow = useMutation({
    mutationFn: () => workflowsApi.runSchedule(workflowName),
    onSuccess: () => toast.success("Scheduled run started"),
    onError: (e) => toast.error(errorMessage(e)),
  });

  const suggestion = data.schedule_suggestion;
  const busy = save.isPending || remove.isPending;

  return (
    <div className={block}>
      <div className="flex items-start gap-2">
        <CalendarClock className="mt-0.5 size-4 text-muted-foreground" />
        <div className="flex-1">
          <p className="text-sm font-medium">Schedule</p>
          <p className="text-xs text-muted-foreground">
            {scheduleStatus(current, data.published)}
            {current?.suggested_from ? ` Suggested from: “${current.suggested_from}”.` : ""}
          </p>
        </div>
      </div>
      <div className="mt-3 grid gap-3 sm:grid-cols-[1fr_1fr_auto]">
        <div className="space-y-1">
          <Label htmlFor="wf-cron" className="text-xs">
            Cron (minute hour day month weekday)
          </Label>
          <Input
            id="wf-cron"
            value={cron}
            placeholder="0 9 * * 1"
            disabled={!canEdit}
            onChange={(e) => setCron(e.target.value)}
            className="font-mono text-xs"
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="wf-tz" className="text-xs">
            Time zone
          </Label>
          <Input
            id="wf-tz"
            value={timeZone}
            placeholder="UTC"
            disabled={!canEdit}
            onChange={(e) => setTimeZone(e.target.value)}
            className="text-xs"
          />
        </div>
        <div className="flex items-end gap-2 pb-2">
          <Switch
            id="wf-sched-on"
            checked={enabled}
            disabled={!canEdit}
            onCheckedChange={setEnabled}
          />
          <Label htmlFor="wf-sched-on" className="text-xs">
            On
          </Label>
        </div>
      </div>
      {canEdit ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={busy || !cron.trim()} onClick={() => save.mutate()}>
            {save.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save schedule
          </Button>
          {suggestion && suggestion.cron !== cron ? (
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                setCron(suggestion.cron);
                setTimeZone(suggestion.time_zone);
              }}
            >
              Use suggestion <span className="font-mono">{suggestion.cron}</span>
            </Button>
          ) : null}
          {current?.applied ? (
            <Button
              size="sm"
              variant="outline"
              disabled={runNow.isPending}
              onClick={() => runNow.mutate()}
            >
              <Play className="size-3.5" /> Run now
            </Button>
          ) : null}
          {current ? (
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => remove.mutate()}
              className="text-destructive"
            >
              <Trash2 className="size-3.5" /> Remove
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function WebhooksBlock({
  workflowName,
  data,
  canEdit,
}: {
  workflowName: string;
  data: WorkflowTriggers;
  canEdit: boolean;
}) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const [shown, setShown] = useState<{ id: string; url: string } | null>(null);
  const refresh = () => void qc.invalidateQueries({ queryKey: triggersKey(workflowName) });

  const create = useMutation({
    mutationFn: () => workflowsApi.createWebhook(workflowName, note.trim()),
    onSuccess: (res) => {
      setShown({ id: res.webhook.id, url: res.url });
      setNote("");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const rotate = useMutation({
    mutationFn: (id: string) => workflowsApi.rotateWebhook(workflowName, id),
    onSuccess: (res) => {
      setShown({ id: res.webhook.id, url: res.url });
      toast.success("New URL created; the old one no longer works");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const enable = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      workflowsApi.enableWebhook(workflowName, id, enabled),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => workflowsApi.deleteWebhook(workflowName, id),
    onSuccess: (_res, id) => {
      if (shown?.id === id) setShown(null);
      toast.success("Webhook deleted");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <div className={block}>
      <div className="flex items-start gap-2">
        <Webhook className="mt-0.5 size-4 text-muted-foreground" />
        <div>
          <p className="text-sm font-medium">Webhooks</p>
          <p className="text-xs text-muted-foreground">
            A POST to the URL starts a run; its JSON body is the workflow input. Anyone with the URL
            can start the workflow, so treat it as a secret.
          </p>
        </div>
      </div>

      {shown ? (
        <div className="mt-3 rounded-lg border border-primary/30 bg-primary/5 p-3">
          <p className="text-xs font-medium">Copy this URL now — it is not shown again.</p>
          <div className="mt-2 flex items-center gap-2">
            <code className="flex-1 truncate rounded bg-background/60 px-2 py-1 text-xs">
              {shown.url}
            </code>
            <Button
              size="sm"
              variant="outline"
              onClick={() => {
                void navigator.clipboard.writeText(shown.url);
                toast.success("Copied");
              }}
            >
              <Copy className="size-3.5" /> Copy
            </Button>
          </div>
        </div>
      ) : null}

      {data.webhooks.length > 0 ? (
        <ul className="mt-3 divide-y divide-border/40">
          {data.webhooks.map((hook) => (
            <li key={hook.id} className="flex items-center gap-3 py-2 text-xs">
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium">{hook.note || "Webhook"}</p>
                <p className="text-muted-foreground">
                  {hook.last_fired_at
                    ? `Last fired ${formatTimestamp(hook.last_fired_at)}`
                    : "Never fired"}
                </p>
              </div>
              <Switch
                checked={hook.enabled}
                disabled={!canEdit || enable.isPending}
                onCheckedChange={(v) => enable.mutate({ id: hook.id, enabled: v })}
                aria-label="Webhook on"
              />
              {canEdit ? (
                <>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={rotate.isPending}
                    onClick={() => rotate.mutate(hook.id)}
                    title="Replace the URL"
                  >
                    <RotateCw className="size-3.5" />
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(hook.id)}
                    className="text-destructive"
                    title="Delete"
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-3 text-xs text-muted-foreground">No webhooks.</p>
      )}

      {canEdit ? (
        <div className="mt-3 flex items-center gap-2">
          <Input
            value={note}
            placeholder="What sends it (optional), e.g. CRM new order"
            onChange={(e) => setNote(e.target.value)}
            className="text-xs"
          />
          <Button size="sm" disabled={create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            New webhook
          </Button>
        </div>
      ) : null}
    </div>
  );
}
