/**
 * The business rules of a plan, on both planning pages: which were fetched for
 * the use case and from where, and what each decision did with them. Fills in
 * while planning runs — a rule moves up as soon as a decision uses it.
 */
import { Link } from "@tanstack/react-router";
import { CheckCircle2, Scale } from "lucide-react";
import type { FetchedBusinessRules } from "@/api/businessRules";
import type { IndustryForce } from "@/api/industry";
import { FORCE, forceOf, RELATION } from "@/components/industry/labels";
import { layerLabel } from "@/components/processes/ProcessKnowledgeCards";
import { cn } from "@/lib/utils";

export interface BusinessRulesAppliedEvent {
  usage: Record<
    string,
    Array<{
      ref: string;
      item_id: number;
      title: string;
      strength?: IndustryForce | null;
      target?: string | null;
      how?: string;
    }>
  >;
}

/** The planning timeline shows this card without a click when there are rules in it. */
export const rulesLayerOpen = (fetched: FetchedBusinessRules | undefined): string[] =>
  fetched?.rules.length ? ["industry_knowledge"] : [];

type FetchedRule = FetchedBusinessRules["rules"][number];
interface Use {
  layer: string;
  target?: string | null | undefined;
  how?: string | undefined;
}

function RuleRow({ rule, uses }: { rule: Partial<FetchedRule> & { title: string }; uses: Use[] }) {
  const force = FORCE[forceOf(rule.strength)];
  return (
    <li className="rounded-lg border border-border/60 bg-background px-2.5 py-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <span
          className={cn("rounded-md border px-1.5 py-0.5 text-[10px] font-medium", force.tone)}
          title={force.hint}
        >
          {force.label}
        </span>
        <span className="font-medium text-foreground">{rule.title}</span>
      </div>
      {rule.body ? <p className="mt-1 text-muted-foreground">{rule.body}</p> : null}
      {rule.path ? (
        <p className="mt-1 text-[10px] text-cyan">
          {rule.path}
          {rule.relation && rule.relation !== "exact" ? (
            <span className="text-muted-foreground"> · {RELATION[rule.relation]}</span>
          ) : null}
        </p>
      ) : null}
      {uses.length ? (
        <ul className="mt-1.5 space-y-0.5 border-t border-border/40 pt-1.5">
          {uses.map((u, i) => (
            <li key={i} className="flex gap-1.5 text-[11px]">
              <CheckCircle2 className="mt-0.5 size-3 shrink-0 text-emerald" />
              <span className="text-muted-foreground">
                <span className="font-medium text-foreground">{layerLabel(u.layer)}</span>
                {u.target ? ` (${u.target})` : ""}
                {u.how ? ` — ${u.how}` : ""}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

export function BusinessRulesCard({
  fetched,
  applied,
}: {
  fetched?: FetchedBusinessRules | undefined;
  applied?: BusinessRulesAppliedEvent | undefined;
}) {
  const uses = new Map<number, Use[]>();
  const known = new Map<number, Partial<FetchedRule> & { title: string }>(
    (fetched?.rules ?? []).map((r) => [r.id, r]),
  );
  for (const [layer, entries] of Object.entries(applied?.usage ?? {}))
    for (const e of entries) {
      if (!known.has(e.item_id))
        known.set(e.item_id, { title: e.title, strength: e.strength ?? null });
      uses.set(e.item_id, [
        ...(uses.get(e.item_id) ?? []),
        { layer, target: e.target, how: e.how },
      ]);
    }
  const rules = [...known.entries()];
  const used = rules.filter(([id]) => uses.has(id));
  const unused = rules.filter(([id]) => !uses.has(id));
  const from = fetched?.processes.length ? fetched.processes : (fetched?.domains ?? []);

  if (!rules.length)
    return (
      <div className="mt-2.5 rounded-xl border border-border bg-background-elevated/40 p-3 text-xs text-muted-foreground">
        <p className="flex items-center gap-1.5 font-medium text-foreground">
          <Scale className="size-3.5" /> No business rules used
        </p>
        <p className="mt-1">{fetched?.message}</p>
        <Link
          to="/business-rules"
          className="mt-1.5 inline-block text-[11px] text-primary hover:underline"
        >
          Open Business rules
        </Link>
      </div>
    );

  return (
    <div className="mt-2.5 rounded-xl border border-amber/25 bg-amber/5 p-3.5 text-xs">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <p className="flex items-center gap-1.5 font-medium text-amber">
          <Scale className="size-3.5" />
          Business rules — {rules.length} fetched, {used.length} used
        </p>
        <Link
          to="/business-rules"
          className="ml-auto text-[11px] text-muted-foreground hover:text-foreground hover:underline"
        >
          Open Business rules
        </Link>
      </div>
      {from.length ? (
        <p className="mt-0.5 text-[11px] text-muted-foreground">
          For {from.map((f) => f.path).join("; ")}
        </p>
      ) : null}
      {used.length ? (
        <ul className="mt-2.5 space-y-1.5" aria-label="Rules used">
          {used.map(([id, rule]) => (
            <RuleRow key={id} rule={rule} uses={uses.get(id) ?? []} />
          ))}
        </ul>
      ) : null}
      {unused.length ? (
        <details className="mt-2.5" open={!used.length}>
          <summary className="cursor-pointer text-[11px] text-muted-foreground hover:text-foreground">
            {unused.length} given to the planner, not named by a decision
          </summary>
          <ul className="mt-1.5 space-y-1.5">
            {unused.map(([id, rule]) => (
              <RuleRow key={id} rule={rule} uses={[]} />
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
