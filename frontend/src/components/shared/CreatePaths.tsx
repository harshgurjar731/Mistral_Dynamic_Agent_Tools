/**
 * What the "New workflow" and "New agent" pages share: the backdrop and hero,
 * the three path cards with their small drawings, the runs still going and
 * the comparison table.
 */
import { Link } from "@tanstack/react-router";
import { ArrowLeft, ArrowRight, Loader2, Sparkles, type LucideIcon } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { formatElapsed } from "@/components/runs/runMeta";
import { useElapsed } from "@/lib/runs/useRun";
import { cn } from "@/lib/utils";

/* ── Page frame ───────────────────────────────────────────────────────── */

export function CreatePage({
  backTo,
  backLabel,
  icon: Icon,
  kicker,
  title,
  description,
  children,
}: {
  backTo: "/workflows" | "/agents";
  backLabel: string;
  icon: LucideIcon;
  kicker: string;
  title: ReactNode;
  description: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="relative mx-auto max-w-6xl px-6 pt-6 pb-12">
      {/* backdrop */}
      <div
        className="grid-backdrop pointer-events-none absolute inset-x-0 top-0 h-[28rem]"
        style={{
          maskImage: "radial-gradient(70% 60% at 50% 25%, black, transparent)",
          WebkitMaskImage: "radial-gradient(70% 60% at 50% 25%, black, transparent)",
        }}
      />
      <div
        className="pointer-events-none absolute top-0 left-1/2 h-64 w-[44rem] -translate-x-1/2 rounded-full opacity-20 blur-3xl"
        style={{
          background: "linear-gradient(90deg, var(--purple), var(--cyan) 50%, var(--emerald))",
        }}
      />

      <div className="relative">
        <Button variant="ghost" size="sm" asChild className="-ml-2 text-muted-foreground">
          <Link to={backTo}>
            <ArrowLeft className="size-3.5" /> {backLabel}
          </Link>
        </Button>

        <header className="mx-auto mt-4 max-w-3xl text-center">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/10 px-3 py-1 text-[11px] font-semibold text-primary">
            <Icon className="size-3" /> {kicker}
          </span>
          <h1 className="mt-4 font-display text-3xl leading-tight font-bold text-foreground sm:text-[2.6rem]">
            {title}
          </h1>
          <p className="mx-auto mt-3 max-w-xl text-sm text-muted-foreground sm:text-base">
            {description}
          </p>
        </header>

        {children}
      </div>
    </div>
  );
}

/* ── Drawings ─────────────────────────────────────────────────────────── */

export type Tone = "purple" | "pink" | "indigo" | "cyan" | "emerald" | "muted";

export const NODE_TONE: Record<Tone, string> = {
  purple: "fill-purple/15 stroke-purple/70 text-purple",
  pink: "fill-pink/15 stroke-pink/70 text-pink",
  indigo: "fill-indigo/15 stroke-indigo/70 text-indigo",
  cyan: "fill-cyan/15 stroke-cyan/70 text-cyan",
  emerald: "fill-emerald/15 stroke-emerald/70 text-emerald",
  muted: "fill-muted/40 stroke-border-strong text-muted-foreground",
};
export const EDGE_TONE: Record<Tone, string> = {
  purple: "stroke-purple/70",
  pink: "stroke-pink/70",
  indigo: "stroke-indigo/70",
  cyan: "stroke-cyan/70",
  emerald: "stroke-emerald/70",
  muted: "stroke-border-strong",
};

export function SvgNode({
  x,
  y,
  tone,
  icon: Icon,
  dashed,
}: {
  x: number;
  y: number;
  tone: Tone;
  icon: LucideIcon;
  dashed?: boolean;
}) {
  return (
    <g className={NODE_TONE[tone]}>
      <rect
        x={x}
        y={y}
        width={36}
        height={26}
        rx={8}
        strokeWidth={1.25}
        strokeDasharray={dashed ? "3 3" : undefined}
      />
      <Icon x={x + 11} y={y + 6} width={14} height={14} className="fill-none" />
    </g>
  );
}

/** An edge; `flow` animates data moving along it. */
export function Edge({ d, tone = "muted", flow }: { d: string; tone?: Tone; flow?: boolean }) {
  return (
    <path
      d={d}
      fill="none"
      strokeWidth={1.4}
      strokeLinecap="round"
      className={EDGE_TONE[tone]}
      strokeDasharray={flow ? "4 5" : undefined}
    >
      {flow ? (
        <animate
          attributeName="stroke-dashoffset"
          from="0"
          to="-18"
          dur="1.1s"
          repeatCount="indefinite"
        />
      ) : null}
    </path>
  );
}

/* ── One path ─────────────────────────────────────────────────────────── */

const PATH_TONE = {
  purple: {
    glow: "var(--purple)",
    text: "text-purple",
    chip: "border-purple/25 bg-purple/10 text-purple",
    hover: "hover:border-purple/45 hover:shadow-[0_24px_50px_-28px_var(--purple)]",
  },
  cyan: {
    glow: "var(--cyan)",
    text: "text-cyan",
    chip: "border-cyan/25 bg-cyan/10 text-cyan",
    hover: "hover:border-cyan/45 hover:shadow-[0_24px_50px_-28px_var(--cyan)]",
  },
  emerald: {
    glow: "var(--emerald)",
    text: "text-emerald",
    chip: "border-emerald/25 bg-emerald/10 text-emerald",
    hover: "hover:border-emerald/45 hover:shadow-[0_24px_50px_-28px_var(--emerald)]",
  },
} as const;

export function PathCard({
  tone,
  step,
  icon: Icon,
  kicker,
  title,
  description,
  art,
  traits,
  recommended,
  children,
}: {
  tone: keyof typeof PATH_TONE;
  step: string;
  icon: LucideIcon;
  kicker: string;
  title: string;
  description: string;
  art: ReactNode;
  traits: Array<{ icon: LucideIcon; label: string }>;
  recommended?: boolean;
  children: ReactNode;
}) {
  const t = PATH_TONE[tone];
  const artStyle: CSSProperties = {
    background: `radial-gradient(120% 100% at 50% 0%, color-mix(in oklch, ${t.glow} 24%, transparent), transparent 72%)`,
  };
  return (
    <article
      className={cn(
        "group glass relative flex flex-col overflow-hidden rounded-2xl transition duration-300 hover:-translate-y-1",
        t.hover,
        recommended && "border-purple/35",
      )}
    >
      <div className="relative h-52 border-b border-border/60" style={artStyle}>
        <div className="absolute inset-x-4 top-8 bottom-2 transition duration-500 group-hover:scale-[1.04]">
          {art}
        </div>
        <span className="technical-label absolute top-3 left-4">{step}</span>
        {recommended ? (
          <span className="absolute top-3 right-3 inline-flex items-center gap-1 rounded-full bg-purple px-2.5 py-1 text-[10px] font-semibold text-white shadow-[0_6px_20px_-6px_var(--purple)]">
            <Sparkles className="size-3" /> Recommended
          </span>
        ) : null}
      </div>

      <div className="flex flex-1 flex-col p-5">
        <p className={cn("flex items-center gap-1.5 text-[11px] font-semibold uppercase", t.text)}>
          <Icon className="size-3.5" /> {kicker}
        </p>
        <h3 className="mt-1.5 font-display text-xl font-bold text-foreground">{title}</h3>
        <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{description}</p>

        <ul className="mt-4 flex flex-wrap gap-1.5">
          {traits.map((tr) => (
            <li
              key={tr.label}
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
                t.chip,
              )}
            >
              <tr.icon className="size-3" /> {tr.label}
            </li>
          ))}
        </ul>

        <div className="mt-auto pt-6">{children}</div>
      </div>
    </article>
  );
}

/* ── Runs still going ─────────────────────────────────────────────────── */

/** A background run that is still working, linking to the page that shows it. */
export function LiveRunRow({
  to,
  id,
  title,
  createdAt,
  label,
}: {
  to: "/workflows/new/ai" | "/agents/new/ai";
  id: string;
  title: string;
  createdAt: string | null;
  label: string | null | undefined;
}) {
  const elapsed = useElapsed(createdAt, true);
  return (
    <Link
      to={to}
      search={{ run: id }}
      title={title}
      className="group flex min-w-0 items-center gap-3 rounded-xl border border-primary/25 bg-primary/5 px-3.5 py-2.5 transition hover:border-primary/50 hover:bg-primary/10"
    >
      <span className="grid size-7 shrink-0 place-items-center rounded-lg bg-primary/15">
        <Loader2 className="size-3.5 animate-spin text-primary" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="line-clamp-2 text-xs leading-snug font-medium break-words text-foreground">
          {title}
        </span>
        <span className="block truncate text-[11px] text-muted-foreground">
          {label ?? "Starting…"}
        </span>
      </span>
      <span className="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
        {formatElapsed(elapsed)}
      </span>
      <span className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-primary">
        Watch <ArrowRight className="size-3 transition group-hover:translate-x-0.5" />
      </span>
    </Link>
  );
}

/* ── At a glance ──────────────────────────────────────────────────────── */

export interface CompareRow {
  label: string;
  values: [string, string, string];
}

/** The three paths side by side. */
export function AtAGlance({
  head,
  rows,
}: {
  head: Array<{ label: string; className: string }>;
  rows: CompareRow[];
}) {
  return (
    <section className="glass overflow-hidden rounded-2xl">
      <div className="grid grid-cols-[1.4fr_repeat(3,1fr)] gap-2 border-b border-border/60 bg-background/40 px-5 py-3 text-[11px] font-semibold uppercase">
        <span className="text-muted-foreground">At a glance</span>
        {head.map((h) => (
          <span key={h.label} className={h.className}>
            {h.label}
          </span>
        ))}
      </div>
      {rows.map((row) => (
        <div
          key={row.label}
          className="grid grid-cols-[1.4fr_repeat(3,1fr)] items-center gap-2 border-b border-border/40 px-5 py-2.5 text-xs last:border-b-0"
        >
          <span className="text-muted-foreground">{row.label}</span>
          {row.values.map((v, i) => (
            <span key={i} className="font-medium text-foreground">
              {v}
            </span>
          ))}
        </div>
      ))}
    </section>
  );
}
