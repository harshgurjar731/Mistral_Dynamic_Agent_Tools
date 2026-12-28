/**
 * The playground before the first message — the app's landing page: a greeting,
 * the message box, prompts to start from, the ways to build something, and the
 * last few chats.
 */
import { Link } from "@tanstack/react-router";
import {
  ArrowRight,
  Bot,
  Code2,
  FileText,
  GitBranch,
  Lightbulb,
  MessageSquare,
  Scale,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { FeatureDescription, FeatureTitle } from "@/components/layout/FeatureText";
import { canOpen, useCurrentUser } from "@/lib/auth";
import { formatRelative } from "@/lib/status";
import { cn } from "@/lib/utils";
import type { ChatSession } from "@/types";

const STARTERS: { icon: LucideIcon; tone: string; label: string; prompt: string }[] = [
  {
    icon: FileText,
    tone: "text-blue bg-blue/10 border-blue/25",
    label: "Summarise",
    prompt: "Summarise this text in five bullet points, then list any open questions:\n\n",
  },
  {
    icon: Scale,
    tone: "text-amber bg-amber/10 border-amber/25",
    label: "Compare options",
    prompt: "Compare these options in a table with cost, effort and risk, then recommend one:\n\n",
  },
  {
    icon: Code2,
    tone: "text-emerald bg-emerald/10 border-emerald/25",
    label: "Write code",
    prompt: "Write a Python function, with tests, that ",
  },
  {
    icon: Lightbulb,
    tone: "text-pink bg-pink/10 border-pink/25",
    label: "Brainstorm",
    prompt: "Give me ten ideas for automating this process, ordered by expected impact:\n\n",
  },
];

const BUILD: {
  to: "/agents/new" | "/workflows/new" | "/tools";
  icon: LucideIcon;
  tone: string;
  glow: string;
  title: string;
  text: string;
}[] = [
  {
    to: "/agents/new",
    icon: Bot,
    tone: "border-purple/30 bg-purple/12 text-purple",
    glow: "var(--purple)",
    title: "Create an agent",
    text: "Describe a goal, fill in a form, or copy one that works.",
  },
  {
    to: "/workflows/new",
    icon: GitBranch,
    tone: "border-cyan/30 bg-cyan/12 text-cyan",
    glow: "var(--cyan)",
    title: "Build a workflow",
    text: "Plan it from a sentence or draw it on a canvas.",
  },
  {
    to: "/tools",
    icon: Wrench,
    tone: "border-emerald/30 bg-emerald/12 text-emerald",
    glow: "var(--emerald)",
    title: "Explore tools",
    text: "See what your agents can use, or have a new tool written.",
  },
];

const RECENT = 3;

function greetingAt(hour: number): string {
  if (hour < 5 || hour >= 18) return "Good evening";
  return hour < 12 ? "Good morning" : "Good afternoon";
}

/** "Good morning, Asha" — from the clock of the person looking at it. */
function useGreeting(): string {
  const user = useCurrentUser();
  const [greeting, setGreeting] = useState("Welcome");
  useEffect(() => setGreeting(greetingAt(new Date().getHours())), []);
  const first = user?.name.trim().split(/\s+/)[0];
  return first ? `${greeting}, ${first}` : greeting;
}

export function PlaygroundHome({
  composer,
  sessions,
  onPrompt,
  onOpenSession,
}: {
  composer: ReactNode;
  /** Newest first. */
  sessions: ChatSession[];
  onPrompt: (text: string) => void;
  onOpenSession: (id: string) => void;
}) {
  const greeting = useGreeting();
  const user = useCurrentUser();
  const build = BUILD.filter((b) => canOpen(user, b.to));
  const recent = sessions.filter((s) => s.messages.length > 0).slice(0, RECENT);

  return (
    <div className="relative isolate min-h-full overflow-hidden">
      {/* backdrop */}
      <div
        aria-hidden
        className="grid-backdrop pointer-events-none absolute inset-x-0 top-0 -z-10 h-[32rem]"
        style={{
          maskImage: "radial-gradient(65% 65% at 50% 30%, black, transparent)",
          WebkitMaskImage: "radial-gradient(65% 65% at 50% 30%, black, transparent)",
        }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute -top-24 left-1/2 -z-10 h-80 w-[52rem] max-w-full -translate-x-1/2 rounded-full opacity-20 blur-3xl"
        style={{ background: "var(--gradient-brand)" }}
      />

      <div className="mx-auto flex min-h-full w-full max-w-4xl flex-col justify-center px-5 py-10 sm:px-8">
        <header className="text-center">
          <p className="text-sm font-medium text-primary">{greeting}</p>
          <h1 className="mt-3 font-display text-3xl leading-tight font-bold text-balance text-foreground sm:text-[2.6rem]">
            <FeatureTitle route="/playground">
              What would you like to <span className="text-gradient-brand">work on?</span>
            </FeatureTitle>
          </h1>
          <p className="mx-auto mt-3 max-w-xl text-sm text-muted-foreground sm:text-base">
            <FeatureDescription route="/playground">
              Ask any model a question, or start building an agent or a workflow.
            </FeatureDescription>
          </p>
        </header>

        <div className="mx-auto mt-8 w-full max-w-3xl">
          {composer}
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            {STARTERS.map((s) => (
              <button
                key={s.label}
                type="button"
                onClick={() => onPrompt(s.prompt)}
                className="inline-flex items-center gap-2 rounded-full border border-border bg-background-elevated/70 py-1.5 pr-3.5 pl-1.5 text-xs font-medium text-muted-foreground backdrop-blur transition-colors hover:border-border-strong hover:bg-surface-hover hover:text-foreground"
              >
                <span className={cn("grid size-6 place-items-center rounded-full border", s.tone)}>
                  <s.icon className="size-3" />
                </span>
                {s.label}
              </button>
            ))}
          </div>
        </div>

        {build.length ? (
          <section className="mt-12" aria-labelledby="home-build">
            <h2 id="home-build" className="text-sm font-semibold text-foreground">
              Build something
            </h2>
            <div className="mt-3 grid gap-3 sm:grid-cols-[repeat(auto-fit,minmax(14rem,1fr))]">
              {build.map((b) => (
                <Link
                  key={b.to}
                  to={b.to}
                  className="group relative overflow-hidden rounded-2xl border border-border bg-surface p-4 shadow-panel backdrop-blur-xl transition-colors hover:border-border-strong"
                >
                  <span
                    aria-hidden
                    className="pointer-events-none absolute inset-0 opacity-60 transition-opacity duration-300 group-hover:opacity-100"
                    style={{
                      background: `radial-gradient(90% 90% at 0% 0%, color-mix(in oklch, ${b.glow} 16%, transparent), transparent 70%)`,
                    }}
                  />
                  <span className="relative flex items-center justify-between">
                    <span
                      className={cn("grid size-9 place-items-center rounded-xl border", b.tone)}
                    >
                      <b.icon className="size-[18px]" />
                    </span>
                    <ArrowRight className="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
                  </span>
                  <span className="relative mt-3 block text-sm font-semibold text-foreground">
                    {b.title}
                  </span>
                  <span className="relative mt-1 block text-xs leading-relaxed text-muted-foreground">
                    {b.text}
                  </span>
                </Link>
              ))}
            </div>
          </section>
        ) : null}

        {recent.length ? (
          <section className="mt-8" aria-labelledby="home-recent">
            <h2 id="home-recent" className="text-sm font-semibold text-foreground">
              Recent chats
            </h2>
            <ul className="mt-3 divide-y divide-border overflow-hidden rounded-2xl border border-border bg-surface/60 backdrop-blur">
              {recent.map((s) => (
                <li key={s.id}>
                  <button
                    type="button"
                    onClick={() => onOpenSession(s.id)}
                    className="flex w-full items-center gap-3 px-4 py-2.5 text-left transition-colors hover:bg-surface-hover"
                  >
                    <MessageSquare className="size-3.5 shrink-0 text-muted-foreground" />
                    <span className="min-w-0 flex-1 truncate text-sm text-foreground">
                      {s.title}
                    </span>
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {formatRelative(new Date(s.updatedAt).toISOString())}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>
    </div>
  );
}
