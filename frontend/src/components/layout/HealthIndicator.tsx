import { useQuery } from "@tanstack/react-query";
import { authKeys, statusApi } from "@/api/auth";
import { StatusPill } from "@/components/ui/StatusPill";
import { useUiConfig } from "@/lib/uiConfig";

/** Is the platform live? Polls the user-level status (the caller's workspace). */
function useSystemStatus() {
  const ui = useUiConfig();
  return useQuery({
    queryKey: authKeys.status(),
    queryFn: statusApi.get,
    refetchInterval: Math.max(5, Number(ui.UI_HEALTH_POLL_SECONDS) || 30) * 1000,
    retry: 1,
  });
}

/** The header's live badge. It names what is affected on hover. */
export function HealthIndicator() {
  const { data, isError, isLoading } = useSystemStatus();
  const problems = data?.issues.filter((i) => i.state === "down" || i.state === "degraded") ?? [];

  const identity = isLoading
    ? {
        label: "Checking",
        text: "text-muted-foreground",
        bg: "bg-muted/40",
        border: "border-border",
        pulse: true,
      }
    : isError
      ? {
          label: "Can't reach the platform",
          text: "text-red",
          bg: "bg-red/10",
          border: "border-red/30",
        }
      : data?.status === "operational"
        ? { label: "Live", text: "text-emerald", bg: "bg-emerald/10", border: "border-emerald/30" }
        : data?.status === "outage"
          ? { label: "Outage", text: "text-red", bg: "bg-red/10", border: "border-red/30" }
          : {
              label:
                problems.length === 1 ? `${problems[0]!.name} affected` : "Some features affected",
              text: "text-amber",
              bg: "bg-amber/10",
              border: "border-amber/30",
            };

  const affected = problems.map((p) => `${p.name}: ${p.message}`).join("\n");

  return (
    <span role="status" title={affected || "System status"}>
      <StatusPill identity={identity} size="xs" />
    </span>
  );
}
