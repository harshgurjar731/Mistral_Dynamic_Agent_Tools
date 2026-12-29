/**
 * Filling in a workflow through chat: what is still missing, how to ask for
 * it, and what has been given — on top of the run form's own field model, so
 * the chat and the form accept and send exactly the same values.
 */
import type { Message, WorkflowDefinition } from "@/types";
import {
  ACCEPT_GROUPS,
  acceptOf,
  acceptsFile,
  buildPayload,
  emptyDocuments,
  humanise,
  initialValue,
  isDocumentValue,
  isEmpty,
  maxFiles,
  prefillValue,
  validate,
  type Control,
  type FieldValue,
  type FormValues,
  type ResolvedField,
} from "@/components/workflows/runForm/fieldModel";

const has = (v: unknown) => v !== undefined && v !== null;

/** What a workflow starts with: its defaults. Anything else has to be given. */
export function startValues(fields: ResolvedField[]): FormValues {
  const out: FormValues = {};
  for (const r of fields) {
    if (r.control === "file") out[r.name] = emptyDocuments();
    else if (has(r.field.default)) out[r.name] = initialValue(r);
    // As the form sends it: an optional yes/no nobody touched is "no".
    else if (r.control === "boolean" && !r.required) out[r.name] = false;
  }
  return out;
}

/** Why a value cannot be sent yet, or null. A required yes/no must be answered. */
export function problemWith(r: ResolvedField, values: FormValues): string | null {
  if (values[r.name] === undefined) return r.required ? "Required" : null;
  return validate(r, values[r.name]);
}

/** The first input that still stops the run. */
export function nextField(fields: ResolvedField[], values: FormValues): ResolvedField | null {
  return (
    fields.find((r) => r.required && problemWith(r, values)) ??
    fields.find((r) => problemWith(r, values)) ??
    null
  );
}

/** The run's input from every value that can be sent. */
export function payloadOf(fields: ResolvedField[], values: FormValues): Record<string, unknown> {
  return buildPayload(
    fields.filter((r) => values[r.name] !== undefined && !problemWith(r, values)),
    values,
  );
}

/** Example values for every input that has none yet. Documents cannot be made up. */
export function withExamples(fields: ResolvedField[], values: FormValues): FormValues {
  const next = { ...values };
  for (const r of fields)
    if (r.control !== "file" && has(r.field.example) && problemWith(r, values))
      next[r.name] = prefillValue(r);
  return next;
}

export const hasExamples = (fields: ResolvedField[], values: FormValues) =>
  fields.some((r) => r.control !== "file" && has(r.field.example) && problemWith(r, values));

/** The document inputs a picked file could go to. */
export function inputsFor(
  file: File,
  fields: ResolvedField[],
  values: FormValues,
): ResolvedField[] {
  return fields.filter((r) => {
    if (r.control !== "file" || !acceptsFile(r.field, file)) return false;
    const v = values[r.name];
    return !isDocumentValue(v) || v.docs.length + v.pending < maxFiles(r.field);
  });
}

/* ── Words ────────────────────────────────────────────────────────────── */

const KIND: Record<Control, string> = {
  text: "text",
  long_text: "text",
  email: "an email address",
  url: "a web address",
  date: "a date",
  datetime: "a date and time",
  number: "a number",
  integer: "a whole number",
  currency: "an amount",
  percent: "a percentage",
  boolean: "yes or no",
  select: "one of the options",
  choice: "one of the options",
  list: "a list",
  json: "structured data",
  file: "a file",
};

const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

/** A value as one readable line. */
export function valueLine(r: ResolvedField, v: FieldValue | undefined): string {
  if (v === undefined || isEmpty(v)) return "";
  if (isDocumentValue(v))
    return v.mode === "paste"
      ? `Pasted text, ${v.text.trim().length.toLocaleString()} characters`
      : v.docs.map((d) => d.name).join(", ");
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (Array.isArray(v)) return clip(v.join(", "), 160);
  if (r.control === "json") {
    try {
      const parsed: unknown = JSON.parse(v);
      if (Array.isArray(parsed))
        return `${parsed.length} item${parsed.length === 1 ? "" : "s"}: ${clip(JSON.stringify(parsed), 120)}`;
      return clip(JSON.stringify(parsed), 160);
    } catch {
      return clip(v, 160);
    }
  }
  return clip(v.trim().replace(/\s+/g, " "), 160);
}

/** Text from a workflow or a file, safe inside the chat's markdown. */
export const plain = (s: string) => s.replace(/([\\`*_[\]<>#|~])/g, "\\$1");

function limits(r: ResolvedField): string {
  if (r.control === "file") {
    const kinds = acceptOf(r.field)
      .map((g) => ACCEPT_GROUPS[g]?.label ?? g)
      .join(", ");
    const n = maxFiles(r.field);
    return `${kinds}${n > 1 ? `, up to ${n} files` : ""}`;
  }
  if (r.options.length) return r.options.map(plain).join(", ");
  const { min, max } = r.field;
  const range =
    min !== undefined && max !== undefined
      ? `, from ${min} to ${max}`
      : min !== undefined
        ? `, at least ${min}`
        : max !== undefined
          ? `, at most ${max}`
          : "";
  return `${KIND[r.control]}${range}`;
}

/** The question for one input. */
export function question(r: ResolvedField): string {
  const about = r.description ? ` ${plain(r.description)}` : "";
  const lead = r.control === "file" ? "Please upload" : "Please give me";
  return `${lead} **${plain(r.label)}** (${limits(r)}).${about}`;
}

export function introduction(def: WorkflowDefinition, fields: ResolvedField[]): string {
  const title = `**${plain(humanise(def.name))}**${def.description ? ` — ${plain(def.description)}` : ""}`;
  if (!fields.length) return `${title}\n\nIt needs no inputs, so it is ready to run.`;
  const needed = fields.filter((r) => r.required);
  const optional = fields.filter((r) => !r.required);
  const lines = needed.map((r) => `- **${plain(r.label)}**: ${limits(r)}`);
  const parts = [title];
  if (needed.length > 1)
    parts.push(
      `To run it I need:\n\n${lines.join("\n")}`,
      needed.every((r) => r.control === "file")
        ? "You can add them all at once with the + button."
        : "Answer in your own words. You can give several at once.",
    );
  if (optional.length) parts.push(`Optional: ${optional.map((r) => plain(r.label)).join(", ")}.`);
  return parts.join("\n\n");
}

/** The inputs a message set, as a list. */
export function captured(fields: ResolvedField[], values: FormValues, names: string[]): string {
  return fields
    .filter((r) => names.includes(r.name) && values[r.name] !== undefined)
    .map((r) => `- **${plain(r.label)}**: ${plain(valueLine(r, values[r.name])) || "empty"}`)
    .join("\n");
}

/* ── History ──────────────────────────────────────────────────────────── */

/** What a message says to a model: its text, and a run's outcome. */
export const messageText = (m: Message) => [m.content, m.context].filter(Boolean).join("\n\n");
