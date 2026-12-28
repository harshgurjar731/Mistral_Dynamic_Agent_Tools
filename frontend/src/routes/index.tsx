import { createFileRoute, Navigate, useRouterState } from "@tanstack/react-router";
import { z } from "zod";

const searchSchema = z.object({
  /** An agent run: links saved when the orchestrator was the home page. */
  run: z.string().optional(),
});

/**
 * Home is the playground. The redirect is a component, not a `beforeLoad`:
 * signed-out visitors get the public landing page at this address (AuthGate in
 * __root.tsx), and a route-level redirect would run before that check.
 */
export const Route = createFileRoute("/")({
  validateSearch: searchSchema,
  component: Home,
});

function Home() {
  const { run } = Route.useSearch();
  const pathname = useRouterState({ select: (st) => st.location.pathname });
  // Someone whose role has no playground is already being sent elsewhere
  // (GuardedOutlet). This page still shows until that one has loaded, and
  // redirecting again now would win over it.
  if (pathname !== "/") return null;
  if (run) return <Navigate to="/agents/new/ai" search={{ run }} replace />;
  return <Navigate to="/playground" replace />;
}
