/** The controls the chat shows while a workflow is being filled in. */
import { useQuery } from "@tanstack/react-query";
import { FileText, Loader2, Pencil, Play, WandSparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { errorMessage, QK, workflowsApi } from "@/api";
import { Button } from "@/components/ui/button";
import { DocumentInput } from "@/components/workflows/runForm/DocumentInput";
import {
  exampleValue,
  holdsExample,
  isDocumentValue,
  maxFiles,
  resolveFields,
  type FieldValue,
  type ResolvedField,
} from "@/components/workflows/runForm/fieldModel";
import { FieldRow } from "@/components/workflows/runForm/WorkflowRunForm";
import {
  useWorkflowPrerequisites,
  WorkflowPrerequisites,
} from "@/components/workflows/WorkflowPrerequisites";
import { cn } from "@/lib/utils";
import type { WorkflowDraft } from "@/types";
import type { FileChoice, WorkflowChat } from "./useWorkflowChat";
import { hasExamples, nextField, problemWith, valueLine } from "./workflowChat";

const MAX_BUTTONS = 8;

function useFields(workflow: string) {
  const query = useQuery({
    queryKey: QK.workflow(workflow),
    queryFn: () => workflowsApi.get(workflow),
  });
  const fields = useMemo(() => resolveFields(query.data), [query.data]);
  return { query, fields };
}

const optionButton =
  "rounded-xl border border-border bg-background-elevated/70 px-3.5 py-2 text-sm text-foreground transition hover:border-primary/50 hover:bg-primary/10 hover:text-primary focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none";
const quietButton =
  "inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs text-muted-foreground transition hover:bg-surface-hover hover:text-foreground";

/** A value picked or built with a control, sent when the person says so. */
function PickedValue({
  r,
  workflow,
  onUse,
}: {
  r: ResolvedField;
  workflow: string;
  onUse: (v: FieldValue) => void;
}) {
  const [value, setValue] = useState<FieldValue>(r.control === "list" ? [] : "");
  const [touched, setTouched] = useState(false);
  const problem = problemWith(r, { [r.name]: value });
  return (
    <div className="space-y-3 rounded-2xl border border-border bg-surface/50 p-4">
      <FieldRow
        r={r}
        workflowName={workflow}
        value={value}
        error={problem}
        showError={touched}
        onChange={setValue}
        onUpdateDocuments={() => undefined}
        onBlur={() => undefined}
      />
      <Button
        size="sm"
        onClick={() => {
          setTouched(true);
          if (!problem) onUse(value);
        }}
      >
        Use this
      </Button>
    </div>
  );
}

export function AskCard({
  sid,
  draft,
  field,
  chat,
}: {
  sid: string;
  draft: WorkflowDraft;
  field: string;
  chat: WorkflowChat;
}) {
  const { fields } = useFields(draft.workflow);
  const r = fields.find((f) => f.name === field);
  if (!r) return null;
  const value = draft.values[r.name];
  const use = (v: FieldValue) => void chat.answer(sid, r, v);

  let control = null;
  if (r.control === "file") {
    const doc = isDocumentValue(value) ? value : null;
    const byHand = doc?.mode === "paste" || maxFiles(r.field) > 1;
    control = (
      <div className="space-y-3 rounded-2xl border border-border bg-surface/50 p-4">
        <DocumentInput
          r={r}
          id={`ask-${r.name}`}
          workflowName={draft.workflow}
          value={value}
          invalid={false}
          update={(fn) => chat.setDocuments(sid, r.name, fn)}
          // Called when an upload lands. One file is all this input takes: go on.
          onBlur={() => {
            if (!byHand) void chat.documentsGiven(sid, r);
          }}
        />
        {byHand ? (
          <Button
            size="sm"
            disabled={problemWith(r, draft.values) !== null}
            onClick={() => void chat.documentsGiven(sid, r)}
          >
            Continue
          </Button>
        ) : null}
      </div>
    );
  } else if (r.control === "boolean") {
    control = (
      <div className="flex gap-2">
        <button type="button" className={optionButton} onClick={() => use(true)}>
          Yes
        </button>
        <button type="button" className={optionButton} onClick={() => use(false)}>
          No
        </button>
      </div>
    );
  } else if (r.options.length && r.options.length <= MAX_BUTTONS) {
    control = (
      <div className="flex flex-wrap gap-2">
        {r.options.map((o) => (
          <button key={o} type="button" className={optionButton} onClick={() => use(o)}>
            {o}
          </button>
        ))}
      </div>
    );
  } else if (["select", "date", "datetime", "json"].includes(r.control)) {
    control = <PickedValue key={r.name} r={r} workflow={draft.workflow} onUse={use} />;
  }

  const example =
    r.control !== "file" && r.field.example != null && typeof r.field.example !== "object"
      ? exampleValue(r)
      : null;
  return (
    <div className="space-y-2.5">
      {control}
      <div className="flex flex-wrap items-center gap-1">
        {example !== null && !r.options.length && r.control !== "boolean" ? (
          <button type="button" className={quietButton} onClick={() => use(example)}>
            <WandSparkles className="size-3.5" />
            <span className="max-w-64 truncate">Use the example: {valueLine(r, example)}</span>
          </button>
        ) : null}
        {hasExamples(fields, draft.values) && fields.length > 1 ? (
          <button type="button" className={quietButton} onClick={() => void chat.useExamples(sid)}>
            <WandSparkles className="size-3.5" /> Use examples for all
          </button>
        ) : null}
        {fields.length > 1 ? (
          <button type="button" className={quietButton} onClick={() => chat.showForm(sid)}>
            <Pencil className="size-3.5" /> Fill in as a form
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function ReviewCard({
  sid,
  draft,
  chat,
}: {
  sid: string;
  draft: WorkflowDraft;
  chat: WorkflowChat;
}) {
  const { query, fields } = useFields(draft.workflow);
  const prereq = useWorkflowPrerequisites(draft.workflow);
  // Inputs missing when the card opened stay open while they are typed in.
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [initial, setInitial] = useState<string[] | null>(null);
  if (!initial && fields.length)
    setInitial(fields.filter((r) => problemWith(r, draft.values)).map((r) => r.name));

  if (query.isLoading)
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" /> Loading the inputs…
      </p>
    );
  if (query.isError) return <p className="text-sm text-red">{errorMessage(query.error)}</p>;

  const missing = nextField(fields, draft.values);
  const blocked = prereq.data ? !prereq.data.ready : false;
  const examples = fields.filter((r) => holdsExample(r, draft.values[r.name])).length;
  const why = missing
    ? `${missing.label}: ${problemWith(missing, draft.values)}`
    : prereq.isLoading
      ? "Checking what the workflow needs…"
      : blocked
        ? "Complete the items above first."
        : null;

  return (
    <div className="space-y-3">
      {blocked ? <WorkflowPrerequisites workflowName={draft.workflow} /> : null}
      <div className="overflow-hidden rounded-2xl border border-border bg-surface/50">
        {fields.length ? (
          <ul className="divide-y divide-border">
            {fields.map((r) => {
              const editing = open[r.name] ?? initial?.includes(r.name) ?? false;
              const problem = problemWith(r, draft.values);
              const toggle = () => setOpen((o) => ({ ...o, [r.name]: !editing }));
              return (
                <li key={r.name} className="px-4 py-3">
                  {editing ? (
                    <div>
                      <FieldRow
                        r={r}
                        workflowName={draft.workflow}
                        value={draft.values[r.name]}
                        error={problem}
                        showError={problem !== null && problem !== "Required"}
                        onChange={(v) => chat.setValue(sid, r.name, v)}
                        onUpdateDocuments={(fn) => chat.setDocuments(sid, r.name, fn)}
                        onBlur={() => undefined}
                      />
                      {!problem ? (
                        <button type="button" onClick={toggle} className={cn(quietButton, "mt-2")}>
                          Done
                        </button>
                      ) : null}
                    </div>
                  ) : (
                    <div className="flex items-start gap-3">
                      <div className="min-w-0 flex-1">
                        <p className="text-xs text-muted-foreground">
                          {r.label}
                          {r.required ? "" : " (optional)"}
                        </p>
                        <p
                          className={cn(
                            "mt-0.5 text-sm break-words",
                            problem ? "text-red" : "text-foreground",
                          )}
                        >
                          {problem ??
                            (valueLine(r, draft.values[r.name]) || (
                              <span className="text-muted-foreground">Not given</span>
                            ))}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={toggle}
                        aria-label={`Change ${r.label}`}
                        className={quietButton}
                      >
                        <Pencil className="size-3.5" /> Change
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        ) : null}
        <div
          className={cn(
            "flex flex-wrap items-center gap-2 px-4 py-3",
            fields.length && "border-t border-border bg-background/40",
          )}
        >
          <Button disabled={chat.starting || why !== null} onClick={() => void chat.run(sid)}>
            {chat.starting ? (
              <Loader2 className="size-4 animate-spin" />
            ) : (
              <Play className="size-4" />
            )}
            {chat.starting ? "Starting…" : "Run workflow"}
          </Button>
          <Button variant="ghost" disabled={chat.starting} onClick={() => chat.leave(sid)}>
            Cancel
          </Button>
          {why ? (
            <span className="text-xs text-muted-foreground">{why}</span>
          ) : examples ? (
            <span className="text-xs text-amber">
              {examples} example value{examples === 1 ? "" : "s"}
            </span>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** Which input a file belongs to, when it fits more than one. */
export function FileChoices({
  choices,
  onChoose,
}: {
  choices: FileChoice[];
  onChoose: WorkflowChat["choose"];
}) {
  return (
    <>
      {choices.map((c) => (
        <div
          key={c.id}
          className="mb-2 flex flex-wrap items-center gap-2 rounded-xl border border-cyan/30 bg-cyan/8 px-3 py-2 text-xs"
        >
          <FileText className="size-4 shrink-0 text-cyan" />
          <span className="min-w-0 text-foreground">
            What is <span className="font-medium break-all">{c.file.name}</span>?
          </span>
          {c.options.map((o) => (
            <button
              key={o.name}
              type="button"
              onClick={() => onChoose(c, o.name)}
              className="rounded-lg border border-border bg-background-elevated px-2.5 py-1 font-medium text-foreground transition hover:border-cyan/50 hover:text-cyan"
            >
              {o.label}
            </button>
          ))}
          <button type="button" className={quietButton} onClick={() => onChoose(c, null)}>
            Do not use it
          </button>
        </div>
      ))}
    </>
  );
}
