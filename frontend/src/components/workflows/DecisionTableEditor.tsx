/**
 * Decision table editor (design §9.6): the rules of a decision step, one row
 * per rule, one column per input; each cell a test (`-` any, `< 5`,
 * `in(['a','b'])`, `@null` …) and each rule's outcome as JSON.
 *
 * "Check" compiles the table on the server (POST /api/expressions/check): type
 * errors, values outside an output's allowed list, rules that can never fire,
 * inputs no rule covers. "Try" runs it on inputs you give. Nothing is saved
 * here — the step changes in the builder, and saving the workflow compiles it again.
 */
import { useMemo, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  Loader2,
  Play,
  Plus,
  Trash2,
} from "lucide-react";
import { post } from "@/api/client";
import { errorMessage } from "@/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

export interface DecisionTable {
  hit_policy?: "first" | "unique" | "collect";
  inputs: { name: string; expr: string }[];
  outputs?: Record<string, unknown>;
  rules: { when: unknown[]; then: Record<string, unknown> }[];
  for_each?: string;
  as?: string;
  into?: string;
  carry?: Record<string, string>;
  [key: string]: unknown;
}

interface CheckResult {
  ok: boolean;
  problems: { code?: string; message: string; severity?: string }[];
  warnings: string[];
}

const cellText = (v: unknown) =>
  v === null || v === undefined ? "-" : typeof v === "string" ? v : JSON.stringify(v);

/** A typed cell: `-`/empty is "any"; numbers and booleans stay values; the rest is text. */
function cellValue(text: string): unknown {
  const t = text.trim();
  if (t === "" || t === "-") return "-";
  if (t === "true") return true;
  if (t === "false") return false;
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  return t;
}

export function DecisionTableEditor({
  table,
  inputSchemas,
  outputSchema,
  onChange,
}: {
  table: DecisionTable;
  inputSchemas?: Record<string, unknown> | undefined;
  outputSchema?: Record<string, unknown> | undefined;
  onChange: (next: DecisionTable) => void;
}) {
  const [thenDrafts, setThenDrafts] = useState<Record<number, string>>({});
  const [tryInputs, setTryInputs] = useState("{}");
  const [tryOutput, setTryOutput] = useState<string | null>(null);
  const [result, setResult] = useState<CheckResult | null>(null);
  const columns = table.inputs ?? [];
  const rules = table.rules ?? [];

  const body = useMemo(
    () => ({
      kind: "decision" as const,
      definition: table,
      input_schemas: inputSchemas ?? {},
      output_schema: outputSchema ?? {},
    }),
    [table, inputSchemas, outputSchema],
  );

  const check = useMutation({
    mutationFn: () => post<CheckResult>("/api/expressions/check", body),
    onSuccess: setResult,
    onError: (e) =>
      setResult({ ok: false, problems: [{ message: errorMessage(e) }], warnings: [] }),
  });
  const evaluate = useMutation({
    mutationFn: () => {
      const inputs = JSON.parse(tryInputs) as Record<string, unknown>;
      return post<{ output: unknown }>("/api/expressions/evaluate", { ...body, inputs });
    },
    onSuccess: (r) => setTryOutput(JSON.stringify(r.output, null, 2)),
    onError: (e) => setTryOutput(`Error: ${errorMessage(e)}`),
  });

  const update = (patch: Partial<DecisionTable>) => {
    setResult(null);
    onChange({ ...table, ...patch });
  };
  const setCell = (r: number, c: number, text: string) =>
    update({
      rules: rules.map((rule, i) =>
        i === r
          ? {
              ...rule,
              when: columns.map((_, j) => (j === c ? cellValue(text) : (rule.when[j] ?? "-"))),
            }
          : rule,
      ),
    });
  const setThen = (r: number, text: string) => {
    setThenDrafts((d) => ({ ...d, [r]: text }));
    try {
      const parsed = JSON.parse(text) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        update({
          rules: rules.map((rule, i) =>
            i === r ? { ...rule, then: parsed as Record<string, unknown> } : rule,
          ),
        });
        setThenDrafts((d) => {
          const { [r]: _, ...rest } = d;
          return rest;
        });
      }
    } catch {
      /* kept as a draft until it parses */
    }
  };
  const move = (r: number, by: number) => {
    const next = [...rules];
    const [rule] = next.splice(r, 1);
    if (!rule) return;
    next.splice(r + by, 0, rule);
    setThenDrafts({});
    update({ rules: next });
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <label className="text-muted-foreground">Hit policy</label>
        <select
          className="h-7 rounded-md border border-input bg-background-elevated/70 px-1.5 text-[11px]"
          value={table.hit_policy ?? "first"}
          onChange={(e) => update({ hit_policy: e.target.value as "first" | "unique" | "collect" })}
        >
          <option value="first">first — the first rule that matches</option>
          <option value="unique">unique — exactly one rule may match</option>
          <option value="collect">collect — every rule that matches</option>
        </select>
        {table.for_each ? (
          <span className="text-muted-foreground">
            decides each item of <span className="font-mono">{table.for_each}</span> as{" "}
            <span className="font-mono">{table.as}</span>
          </span>
        ) : null}
      </div>

      <div className="overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-left text-[11px]">
          <thead className="bg-muted/30">
            <tr>
              <th className="px-1.5 py-1 font-medium">#</th>
              {columns.map((col, c) => (
                <th key={c} className="min-w-[110px] px-1.5 py-1 font-medium">
                  <Input
                    aria-label={`Input ${c + 1} name`}
                    className="h-6 px-1 font-mono text-[11px]"
                    value={col.name}
                    onChange={(e) =>
                      update({
                        inputs: columns.map((x, j) =>
                          j === c ? { ...x, name: e.target.value } : x,
                        ),
                      })
                    }
                  />
                  <Input
                    aria-label={`Input ${c + 1} expression`}
                    className="mt-1 h-6 px-1 font-mono text-[10px] text-muted-foreground"
                    value={col.expr}
                    onChange={(e) =>
                      update({
                        inputs: columns.map((x, j) =>
                          j === c ? { ...x, expr: e.target.value } : x,
                        ),
                      })
                    }
                  />
                </th>
              ))}
              <th className="min-w-[200px] px-1.5 py-1 font-medium">Then</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rules.map((rule, r) => (
              <tr key={r} className="border-t border-border align-top">
                <td className="px-1.5 py-1 font-mono text-muted-foreground">{r + 1}</td>
                {columns.map((_, c) => (
                  <td key={c} className="px-1.5 py-1">
                    <Input
                      aria-label={`Rule ${r + 1}, ${columns[c]?.name}`}
                      className="h-6 px-1 font-mono text-[11px]"
                      value={cellText(rule.when?.[c])}
                      onChange={(e) => setCell(r, c, e.target.value)}
                    />
                  </td>
                ))}
                <td className="px-1.5 py-1">
                  <Textarea
                    aria-label={`Rule ${r + 1} outcome`}
                    rows={2}
                    className={cn(
                      "min-h-0 font-mono text-[10px]",
                      thenDrafts[r] !== undefined && "border-amber",
                    )}
                    value={thenDrafts[r] ?? JSON.stringify(rule.then)}
                    onChange={(e) => setThen(r, e.target.value)}
                  />
                </td>
                <td className="whitespace-nowrap px-1 py-1">
                  <Button
                    size="icon"
                    variant="ghost"
                    className="size-6"
                    disabled={r === 0}
                    onClick={() => move(r, -1)}
                    aria-label="Move up"
                  >
                    <ArrowUp className="size-3" />
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="size-6"
                    disabled={r === rules.length - 1}
                    onClick={() => move(r, 1)}
                    aria-label="Move down"
                  >
                    <ArrowDown className="size-3" />
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="size-6"
                    onClick={() => {
                      setThenDrafts({});
                      update({ rules: rules.filter((_, i) => i !== r) });
                    }}
                    aria-label="Delete rule"
                  >
                    <Trash2 className="size-3" />
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap gap-1.5">
        <Button
          size="sm"
          variant="outline"
          onClick={() => update({ rules: [...rules, { when: columns.map(() => "-"), then: {} }] })}
        >
          <Plus className="size-3.5" /> Rule
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            update({
              inputs: [...columns, { name: `input_${columns.length + 1}`, expr: "" }],
              rules: rules.map((rule) => ({ ...rule, when: [...(rule.when ?? []), "-"] })),
            })
          }
        >
          <Plus className="size-3.5" /> Input column
        </Button>
        <Button size="sm" onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? (
            <Loader2 className="size-3.5 animate-spin" />
          ) : (
            <CheckCircle2 className="size-3.5" />
          )}
          Check
        </Button>
      </div>
      <p className="text-[10px] text-muted-foreground">
        Cells: <span className="font-mono">-</span> any · <span className="font-mono">&lt; 5</span>{" "}
        · <span className="font-mono">in(['a','b'])</span> ·{" "}
        <span className="font-mono">between(1, 9)</span> · <span className="font-mono">@null</span>{" "}
        · <span className="font-mono">_ &gt; 0 &amp;&amp; _ &lt; 10</span> · a value. Rules are
        tried top to bottom.
      </p>

      {result ? (
        <div
          className={cn(
            "rounded-lg border p-2 text-[11px]",
            result.ok ? "border-green/30 text-green" : "border-red/30 text-red",
          )}
        >
          {result.ok ? (
            <p className="flex items-center gap-1.5">
              <CheckCircle2 className="size-3.5" /> The table compiles and covers every input.
            </p>
          ) : (
            <ul className="space-y-0.5">
              {result.problems.map((p, i) => (
                <li key={i}>
                  {p.code ? <span className="font-mono">{p.code} </span> : null}
                  {p.message}
                </li>
              ))}
            </ul>
          )}
          {result.warnings.length ? (
            <ul className="mt-1 space-y-0.5 text-amber">
              {result.warnings.map((w, i) => (
                <li key={i} className="flex items-start gap-1">
                  <AlertTriangle className="mt-0.5 size-3 shrink-0" />
                  {w}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      <details className="text-[11px]">
        <summary className="cursor-pointer text-muted-foreground">Try it on inputs</summary>
        <Textarea
          aria-label="Inputs to try"
          rows={4}
          className="mt-1 font-mono text-[10px]"
          value={tryInputs}
          onChange={(e) => setTryInputs(e.target.value)}
        />
        <Button
          size="sm"
          variant="outline"
          className="mt-1"
          onClick={() => evaluate.mutate()}
          disabled={evaluate.isPending}
        >
          <Play className="size-3.5" /> Run
        </Button>
        {tryOutput ? (
          <pre className="mt-1 overflow-x-auto rounded bg-muted/50 p-1.5 font-mono text-[10px]">
            {tryOutput}
          </pre>
        ) : null}
      </details>
    </div>
  );
}
