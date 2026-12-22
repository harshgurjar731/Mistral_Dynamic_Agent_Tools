/**
 * Background builds, rebuilds and test runs in progress, top right with the
 * other notifications: one live card per run whose dialog is not open, with
 * its progress, a way back into it, and Stop. It goes when the run ends (the
 * ending is then a notification of its own) or when the user closes it — the
 * run itself keeps going.
 */
import { useEffect, useRef } from "react";
import { toast } from "@/lib/notify";
import { useRunNotices } from "@/lib/runs/synthesis";
import { useRunsStore } from "@/stores/runs";
import { RunNotice } from "./RunNotices";

const toastId = (runId: string) => `run-notice-${runId}`;

function LiveRunNotice({ id }: { id: string }) {
  const run = useRunsStore((s) => s.runs[id]);
  if (!run) return null;
  return (
    <div className="w-[min(356px,calc(100vw-2rem))]">
      <RunNotice run={run} />
    </div>
  );
}

export function RunNoticeToasts() {
  const notices = useRunNotices();
  const shown = useRef(new Set<string>());
  const signature = notices.map((r) => r.id).join("|");

  useEffect(() => {
    const current = new Set(notices.map((r) => r.id));
    for (const run of notices) {
      if (shown.current.has(run.id)) continue;
      shown.current.add(run.id);
      toast.custom(() => <LiveRunNotice id={run.id} />, {
        id: toastId(run.id),
        duration: Infinity,
        unstyled: true,
      });
    }
    for (const id of [...shown.current]) {
      if (current.has(id)) continue;
      toast.dismiss(toastId(id));
      shown.current.delete(id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature]);

  return null;
}
