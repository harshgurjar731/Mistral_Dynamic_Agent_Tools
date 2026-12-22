/**
 * The app's notifications: one `toast` for every caller (import it from here,
 * never from "sonner").
 *
 * Only what matters is shown, top right, and kept in the notification tab:
 *
 * - errors and warnings;
 * - anything with an action (a button that opens a run, a result, a review);
 * - a toast marked `important`.
 *
 * Routine confirmations ("Saved", "Copied", "Started") are not shown: the page
 * already shows the change. Each notification that is shown is also recorded
 * in the notification tab (unless `record: false`, for callers that record
 * their own), where clicking it runs its action — or, after a reload, opens
 * the page it happened on.
 */
import type { ReactNode } from "react";
import { toast as sonner, type ExternalToast } from "sonner";
import { useExecutionWatch } from "@/stores/executionWatch";

export type NotifyOptions = ExternalToast & {
  /** Show it even without an action (a success that matters). */
  important?: boolean;
  /** Also list it in the notification tab (default true). */
  record?: boolean;
};

type Level = "success" | "error" | "warning" | "info" | "message";
type Message = Parameters<typeof sonner.success>[0];

/** What each recorded notification does when clicked, while this page lives. */
const actions = new Map<string, () => void>();
/** The same notification twice in a row is recorded once. */
const recent = new Map<string, number>();
const DEDUPE_MS = 10_000;

export function notificationAction(id: string): (() => void) | undefined {
  return actions.get(id);
}

function text(value: ReactNode | (() => ReactNode) | undefined): string {
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return "";
}

function shown(level: Level, options: NotifyOptions | undefined): boolean {
  if (level === "error" || level === "warning") return true;
  return Boolean(options?.important || (options?.action && typeof options.action === "object"));
}

function record(level: Level, message: Message, options: ExternalToast | undefined): void {
  const title = text(message as ReactNode);
  if (!title) return;
  const body = text(options?.description as ReactNode);
  const key = `${level}|${title}|${body}`;
  const now = Date.now();
  if ((recent.get(key) ?? 0) > now - DEDUPE_MS) return;
  recent.set(key, now);
  const id = `alert:${now}:${Math.random().toString(36).slice(2, 8)}`;
  const action = options?.action;
  if (action && typeof action === "object" && "onClick" in action) {
    const onClick = action.onClick as (e?: unknown) => void;
    actions.set(id, () => onClick(undefined));
  }
  const route =
    typeof window !== "undefined" ? `${window.location.pathname}${window.location.search}` : "/";
  useExecutionWatch.getState().notify({
    id,
    kind: "alert",
    level: level === "message" ? "info" : level,
    title,
    body,
    workflow_name: null,
    execution_id: "",
    route,
    action_label:
      action && typeof action === "object" && "label" in action
        ? text(action.label as ReactNode)
        : undefined,
  });
}

function show(level: Level, message: Message, options?: NotifyOptions) {
  if (!shown(level, options)) return undefined;
  const { important: _important, record: keep = true, ...rest } = options ?? {};
  const id = level === "message" ? sonner.message(message, rest) : sonner[level](message, rest);
  if (keep) record(level, message, rest);
  return id;
}

function base(message: Message, options?: NotifyOptions) {
  return show("message", message, options);
}

export const toast = Object.assign(base, sonner, {
  success: (message: Message, options?: NotifyOptions) => show("success", message, options),
  error: (message: Message, options?: NotifyOptions) => show("error", message, options),
  warning: (message: Message, options?: NotifyOptions) => show("warning", message, options),
  info: (message: Message, options?: NotifyOptions) => show("info", message, options),
  message: (message: Message, options?: NotifyOptions) => show("message", message, options),
});
