/**
 * The run form's model: how each declared input is shown, checked and sent.
 *
 * Planner-made workflows declare inputs as `name` / `type` / `description` /
 * `required`, sometimes with richer hints (`format`, `enum`, `example`…). When
 * a hint is missing the control is inferred from the type and the name, so an
 * input called `loss_date` gets a date picker and `claim_description` a
 * multi-line box without anyone having annotated them. Inference only picks
 * between controls for the declared type — a name never changes what type an
 * input is, and a document input (`type: "file"`) is always an upload.
 */
import type { DocumentRef, InputField, WorkflowDefinition, WorkflowStep } from "@/types";

export type Control =
  | "text"
  | "long_text"
  | "email"
  | "url"
  | "date"
  | "datetime"
  | "number"
  | "integer"
  | "currency"
  | "percent"
  | "boolean"
  | "select"
  | "choice"
  | "list"
  | "json"
  | "file";

export interface ResolvedField {
  field: InputField;
  name: string;
  label: string;
  control: Control;
  required: boolean;
  description: string;
  options: string[];
  placeholder: string;
  /** Declared type, normalised: string | number | integer | boolean | object | array | file. */
  type: string;
  /** For list controls: what each entry is. */
  itemType: "string" | "number";
  /** True when the control was inferred rather than declared. */
  inferred: boolean;
  /** Read by the entry step but missing from the workflow's input schema. */
  undeclared: boolean;
  /** Steps that read this input, so the user sees why it is asked for. */
  usedBy: Array<{ id: string; type: string }>;
  /** For JSON inputs with a declared schema: the expected value, as a placeholder. */
  shape: string;
}

/* ── Inference ────────────────────────────────────────────────────────── */

const has = (name: string, re: RegExp) => re.test(name.toLowerCase());

const LONG_TEXT =
  /(description|text|content|body|notes?|message|document|paragraph|summary|details|query|question|prompt|request|ticket|claim|report|letter|feedback|comment|narrative|transcript|email_body|instructions|context|case|(^|_)input$|(^|_)data$)/;

function inferControl(f: InputField): { control: Control; inferred: boolean } {
  const type = normaliseType(f.type);
  const name = f.name ?? "";

  if (type === "file") return { control: "file", inferred: false };

  if (Array.isArray(f.enum) && f.enum.length > 0) {
    return { control: f.enum.length <= 4 ? "choice" : "select", inferred: false };
  }
  const declared = (f.format ?? "").toLowerCase();
  if (declared) {
    const map: Record<string, Control> = {
      text: "text",
      long_text: "long_text",
      textarea: "long_text",
      email: "email",
      url: "url",
      uri: "url",
      date: "date",
      datetime: "datetime",
      "date-time": "datetime",
      integer: "integer",
      currency: "currency",
      money: "currency",
      percent: "percent",
      percentage: "percent",
    };
    const c = map[declared];
    if (c) return { control: c, inferred: false };
  }

  switch (type) {
    case "boolean":
      return { control: "boolean", inferred: false };
    case "object":
      return { control: "json", inferred: false };
    case "array":
      // Chips only when the entries are declared scalars; anything else — line
      // items, records — needs structure, so it gets a JSON editor.
      return {
        control: ["string", "number", "integer"].includes(f.items ?? "") ? "list" : "json",
        inferred: false,
      };
    case "integer":
      return { control: "integer", inferred: false };
    case "number":
      if (
        has(
          name,
          /(amount|price|cost|total|salary|premium|fee|budget|revenue|income|payment|balance|limit|principal|loan|deposit)/,
        )
      )
        return { control: "currency", inferred: true };
      if (has(name, /(percent|pct|rate|ratio)/)) return { control: "percent", inferred: true };
      if (has(name, /(count|qty|quantity|days|months|years|age|number_of|num_)/))
        return { control: "integer", inferred: true };
      return { control: "number", inferred: false };
    default:
      break;
  }

  if (has(name, /e_?mail/) && !has(name, /body|content|text/))
    return { control: "email", inferred: true };
  if (has(name, /(^|_)(url|uri|link|website|endpoint|homepage)(_|$)/))
    return { control: "url", inferred: true };
  if (has(name, /(datetime|timestamp|_at$)/)) return { control: "datetime", inferred: true };
  if (has(name, /(date|_on$|(^|_)dob($|_)|deadline|birthday)/))
    return { control: "date", inferred: true };
  if (has(name, LONG_TEXT) || (f.description ?? "").length > 90)
    return { control: "long_text", inferred: true };
  return { control: "text", inferred: true };
}

export function normaliseType(type: string | undefined): string {
  const t = (type ?? "string").toLowerCase();
  if (["file", "document", "upload", "attachment"].includes(t)) return "file";
  if (["int", "integer"].includes(t)) return "integer";
  if (["float", "double", "decimal", "number"].includes(t)) return "number";
  if (["bool", "boolean"].includes(t)) return "boolean";
  if (["dict", "object", "json", "map"].includes(t)) return "object";
  if (["list", "array"].includes(t)) return "array";
  return "string";
}

export function humanise(name: string): string {
  const words = name
    .replace(/[_-]+/g, " ")
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : name;
}

const PLACEHOLDER: Partial<Record<Control, string>> = {
  email: "name@company.com",
  url: "https://",
  currency: "e.g. 250000",
  percent: "e.g. 7.5",
  integer: "Whole number",
  number: "Number",
  list: "Type a value and press Enter",
};

/* ── Where each input is used ─────────────────────────────────────────── */

const REF = /\{{2,}\s*([^{}\s]+?)\s*\}{2,}/g;

function collectRefs(value: unknown, into: Set<string>) {
  if (typeof value === "string") {
    for (const m of value.matchAll(REF)) {
      const root = (m[1] ?? "").split(".")[0];
      if (root) into.add(root);
    }
  } else if (Array.isArray(value)) {
    value.forEach((v) => collectRefs(v, into));
  } else if (value && typeof value === "object") {
    Object.values(value).forEach((v) => collectRefs(v, into));
  }
}

function refsOf(step: WorkflowStep): Set<string> {
  const refs = new Set<string>();
  collectRefs(step.config, refs);
  return refs;
}

/**
 * Variables the entry step reads that nothing declares. The entry step runs
 * first, so anything it references can only come from the run's input — a
 * name missing from the schema is an input the planner forgot to declare.
 */
export function undeclaredEntryInputs(def: WorkflowDefinition): string[] {
  const entry = def.steps.find((s) => s.id === def.entry_step);
  if (!entry) return [];
  const declared = new Set((def.input_schema ?? []).map((f) => f.name));
  const seeded = new Set(Object.keys(def.variables ?? {}));
  return [...refsOf(entry)].filter(
    (r) => !declared.has(r) && !seeded.has(r) && !/^step_.+_output$/.test(r),
  );
}

/* ── Resolve ──────────────────────────────────────────────────────────── */

export function resolveFields(def: WorkflowDefinition | undefined): ResolvedField[] {
  if (!def) return [];
  const stepRefs = def.steps.map((s) => ({ step: s, refs: refsOf(s) }));

  const declared = (def.input_schema ?? []).filter((f) => f && f.name);
  const undeclared = new Set(undeclaredEntryInputs(def));
  const extra: InputField[] = [...undeclared].map((name) => ({
    name,
    type: "string",
    required: true,
    description: "Read by the first step but not declared by the workflow.",
  }));

  return [...declared, ...extra].map((f) => {
    const { control, inferred } = inferControl(f);
    const type = normaliseType(f.type);
    const example = f.example ?? f.default;
    return {
      field: f,
      name: f.name,
      label: f.label || humanise(f.name),
      control,
      required: f.required !== false,
      description: f.description ?? "",
      options: (f.enum ?? []).map(String),
      placeholder:
        example !== undefined && example !== null && typeof example !== "object"
          ? String(example)
          : control === "json" && example !== undefined && example !== null
            ? JSON.stringify(example, null, 2)
            : (PLACEHOLDER[control] ?? ""),
      type,
      itemType: f.items === "number" || f.items === "integer" ? "number" : "string",
      shape: shapeOf(f),
      inferred,
      undeclared: undeclared.has(f.name) && !declared.some((d) => d.name === f.name),
      usedBy: stepRefs
        .filter(({ refs }) => refs.has(f.name))
        .map(({ step }) => ({ id: step.id, type: String(step.type) })),
    };
  });
}

/* ── A whole record where its rows were expected ──────────────────────── */

/**
 * `[{ invoice_number, …, line_items: [{…}, {…}] }]` given to a list input:
 * one record wrapping one list of records. Returns the inner field and rows,
 * or null. Mirrors the backend's check, which retries a tool with the rows
 * only after the tool rejects the record.
 */
export function wrappedCollection(
  value: unknown,
): { field: string; rows: Record<string, unknown>[] } | null {
  let record = value;
  if (Array.isArray(record)) {
    if (record.length !== 1) return null;
    record = record[0];
  }
  if (!record || typeof record !== "object" || Array.isArray(record)) return null;
  const entries = Object.entries(record as Record<string, unknown>);
  const lists = entries.filter(
    ([, v]) =>
      Array.isArray(v) &&
      v.length > 0 &&
      v.every((i) => i && typeof i === "object" && !Array.isArray(i)),
  );
  if (lists.length !== 1) return null;
  const [field, rows] = lists[0] as [string, Record<string, unknown>[]];
  const othersScalar = entries.every(
    ([k, v]) => k === field || v === null || typeof v !== "object",
  );
  return othersScalar ? { field, rows } : null;
}

/* ── Document inputs ──────────────────────────────────────────────────── */

/** The kinds of file a document input may accept — mirrors the backend's groups. */
export const ACCEPT_GROUPS: Record<string, { label: string; ext: string[]; mime: string[] }> = {
  pdf: { label: "PDF", ext: [".pdf"], mime: ["application/pdf"] },
  docx: {
    label: "Word",
    ext: [".docx"],
    mime: ["application/vnd.openxmlformats-officedocument.wordprocessingml.document"],
  },
  pptx: {
    label: "PowerPoint",
    ext: [".pptx"],
    mime: ["application/vnd.openxmlformats-officedocument.presentationml.presentation"],
  },
  xlsx: {
    label: "Excel",
    ext: [".xlsx"],
    mime: ["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
  },
  csv: { label: "CSV", ext: [".csv"], mime: ["text/csv"] },
  text: { label: "Text", ext: [".txt", ".md"], mime: ["text/plain", "text/markdown"] },
  image: {
    label: "Image",
    ext: [".png", ".jpg", ".jpeg", ".webp"],
    mime: ["image/png", "image/jpeg", "image/webp"],
  },
  audio: {
    label: "Audio",
    ext: [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".webm"],
    mime: [
      "audio/mpeg",
      "audio/wav",
      "audio/x-wav",
      "audio/mp4",
      "audio/ogg",
      "audio/flac",
      "audio/webm",
    ],
  },
};
const DEFAULT_ACCEPT = ["pdf", "docx", "text"];

export function acceptOf(f: InputField): string[] {
  const known = (f.accept ?? []).map((g) => g.toLowerCase()).filter((g) => g in ACCEPT_GROUPS);
  return known.length ? known : DEFAULT_ACCEPT;
}

/** The `accept` attribute for the file picker. */
export function acceptAttribute(f: InputField): string {
  return acceptOf(f)
    .flatMap((g) => [...(ACCEPT_GROUPS[g]?.ext ?? []), ...(ACCEPT_GROUPS[g]?.mime ?? [])])
    .join(",");
}

export function acceptsFile(f: InputField, file: File): boolean {
  const dot = file.name.lastIndexOf(".");
  const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
  return acceptOf(f).some((g) => {
    const spec = ACCEPT_GROUPS[g];
    if (!spec) return false;
    return ext ? spec.ext.includes(ext) : spec.mime.includes(file.type);
  });
}

export function maxSizeMb(f: InputField): number {
  return Math.max(1, Math.min(f.max_size_mb ?? 20, 50));
}

export function maxFiles(f: InputField): number {
  return f.multiple ? Math.max(1, Math.min(f.max_files ?? 5, 10)) : 1;
}

/** One uploaded document, as the run form shows it. */
export interface UploadedDocument {
  ref: DocumentRef;
  name: string;
  size: number;
  chars: number;
  preview: string;
}

/** A document input's state: uploaded documents, or the document's text pasted in. */
export interface DocumentValue {
  kind: "documents";
  mode: "upload" | "paste";
  docs: UploadedDocument[];
  text: string;
  /** Uploads still in flight — the run cannot start until they land. */
  pending: number;
}

export function isDocumentValue(v: unknown): v is DocumentValue {
  return Boolean(v) && typeof v === "object" && (v as DocumentValue).kind === "documents";
}

export function emptyDocuments(): DocumentValue {
  return { kind: "documents", mode: "upload", docs: [], text: "", pending: 0 };
}

function isDocumentRef(v: unknown): v is DocumentRef {
  return Boolean(v) && typeof v === "object" && Boolean((v as DocumentRef).$document?.document_id);
}

/* ── Values ───────────────────────────────────────────────────────────── */

/** Form state: strings for text-like controls, booleans, string lists, documents. */
export type FieldValue = string | boolean | string[] | DocumentValue;
export type FormValues = Record<string, FieldValue>;

export function initialValue(r: ResolvedField): FieldValue {
  const d = r.field.default;
  if (r.control === "file") return emptyDocuments();
  if (r.control === "boolean") return d === true || d === "true";
  if (r.control === "list") return Array.isArray(d) ? d.map(String) : [];
  if (d === undefined || d === null) return "";
  return typeof d === "object" ? JSON.stringify(d, null, 2) : String(d);
}

export function isEmpty(v: FieldValue | undefined): boolean {
  if (v === undefined) return true;
  if (isDocumentValue(v)) return v.mode === "paste" ? v.text.trim() === "" : v.docs.length === 0;
  if (typeof v === "boolean") return false;
  if (Array.isArray(v)) return v.length === 0;
  return v.trim() === "";
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** A human message when the value cannot be sent, else null. */
export function validate(r: ResolvedField, v: FieldValue | undefined): string | null {
  if (isDocumentValue(v) && v.mode === "upload" && v.pending > 0)
    return "Wait for the upload to finish";
  if (v === undefined || isEmpty(v)) return r.required ? "Required" : null;
  if (isDocumentValue(v)) {
    const limit = maxFiles(r.field);
    if (v.mode === "upload" && v.docs.length > limit)
      return `At most ${limit} document${limit === 1 ? "" : "s"}`;
    return null;
  }
  if (typeof v === "boolean") return null;
  if (Array.isArray(v)) {
    if (r.itemType === "number" && v.some((x) => Number.isNaN(Number(x))))
      return "Every entry must be a number";
    return null;
  }
  const s = v.trim();
  switch (r.control) {
    case "email":
      return EMAIL.test(s) ? null : "Enter a valid email address";
    case "url":
      try {
        const u = new URL(s);
        return u.protocol.startsWith("http") ? null : "Use an http(s) address";
      } catch {
        return "Enter a full URL, including https://";
      }
    case "number":
    case "integer":
    case "currency":
    case "percent": {
      const n = Number(s);
      if (Number.isNaN(n)) return "Enter a number";
      if (r.control === "integer" && !Number.isInteger(n)) return "Enter a whole number";
      if (r.field.min !== undefined && n < r.field.min) return `Must be at least ${r.field.min}`;
      if (r.field.max !== undefined && n > r.field.max) return `Must be at most ${r.field.max}`;
      return null;
    }
    case "select":
    case "choice":
      return r.options.includes(s) ? null : "Choose one of the options";
    case "json":
      try {
        const parsed: unknown = JSON.parse(s);
        if (r.type === "array" && !Array.isArray(parsed)) return "Must be a JSON array";
        if (
          r.type === "object" &&
          (parsed === null || typeof parsed !== "object" || Array.isArray(parsed))
        )
          return "Must be a JSON object";
        return schemaProblem(r.field.schema, parsed);
      } catch {
        return "Invalid JSON";
      }
    default:
      return null;
  }
}

/** The value as the workflow expects to receive it. */
export function toPayload(r: ResolvedField, v: FieldValue | undefined): unknown {
  if (isDocumentValue(v)) {
    if (v.mode === "paste") return v.text.trim();
    const refs = v.docs.map((d) => d.ref);
    return r.field.multiple ? refs : refs[0];
  }
  if (typeof v === "boolean") return v;
  if (Array.isArray(v)) return r.itemType === "number" ? v.map(Number) : v;
  const s = (v ?? "").trim();
  switch (r.control) {
    case "number":
    case "integer":
    case "currency":
    case "percent":
      return Number(s);
    case "json":
      return JSON.parse(s) as unknown;
    case "datetime": {
      const d = new Date(s);
      return Number.isNaN(d.getTime()) ? s : d.toISOString();
    }
    case "select":
    case "choice": {
      // Keep numeric enums numeric.
      const original = r.field.enum?.find((o) => String(o) === s);
      return original ?? s;
    }
    default:
      return r.type === "number" || r.type === "integer" ? Number(s) : s;
  }
}

/** Build the run payload; optional empty fields are left out. */
export function buildPayload(fields: ResolvedField[], values: FormValues): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const r of fields) {
    const v = values[r.name];
    if (isEmpty(v) && r.control !== "boolean") continue;
    out[r.name] = toPayload(r, v);
  }
  return out;
}

/** Inverse of buildPayload, for switching back from the JSON editor. */
export function valuesFromPayload(
  fields: ResolvedField[],
  payload: Record<string, unknown>,
): FormValues {
  const out: FormValues = {};
  for (const r of fields) {
    const v = payload[r.name];
    if (v === undefined || v === null) {
      out[r.name] = initialValue(r);
    } else if (r.control === "file") {
      if (typeof v === "string") {
        out[r.name] = { ...emptyDocuments(), mode: "paste", text: v };
      } else {
        const refs = (Array.isArray(v) ? v : [v]).filter(isDocumentRef);
        out[r.name] = {
          ...emptyDocuments(),
          docs: refs.map((ref) => ({
            ref,
            name: ref.$document.name,
            size: ref.$document.size,
            chars: 0,
            preview: "",
          })),
        };
      }
    } else if (r.control === "boolean") {
      out[r.name] = v === true || v === "true";
    } else if (r.control === "list") {
      out[r.name] = Array.isArray(v) ? v.map(String) : [String(v)];
    } else if (r.control === "datetime" && typeof v === "string") {
      out[r.name] = toLocalDateTime(v);
    } else {
      out[r.name] = typeof v === "object" ? JSON.stringify(v, null, 2) : String(v);
    }
  }
  return out;
}

function toLocalDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** A plausible value, for "Fill example" — the declared example wins. */
export function exampleValue(r: ResolvedField): FieldValue {
  // A document cannot be made up: it has to be uploaded.
  if (r.control === "file") return emptyDocuments();
  const ex = r.field.example ?? r.field.default;
  if (ex !== undefined && ex !== null) {
    if (r.control === "boolean") return ex === true || ex === "true";
    if (r.control === "list") return Array.isArray(ex) ? ex.map(String) : [String(ex)];
    // Date inputs only show their own format.
    if (r.control === "datetime" && typeof ex === "string") return toLocalDateTime(ex);
    if (r.control === "date" && typeof ex === "string") return ex.slice(0, 10);
    return typeof ex === "object" ? JSON.stringify(ex, null, 2) : String(ex);
  }
  const today = new Date();
  switch (r.control) {
    case "boolean":
      return false;
    case "email":
      return "jane.doe@example.com";
    case "url":
      return "https://example.com";
    case "date":
      return today.toISOString().slice(0, 10);
    case "datetime":
      return toLocalDateTime(today.toISOString());
    case "currency":
      return String(r.field.min ?? 1000);
    case "percent":
      return String(r.field.min ?? 10);
    case "integer":
    case "number":
      return String(r.field.min ?? 1);
    case "select":
    case "choice":
      return r.options[0] ?? "";
    case "list":
      return r.itemType === "number" ? ["1", "2"] : ["first item", "second item"];
    case "json": {
      const sample = r.field.schema ? sampleFromSchema(r.field.schema, r.name) : undefined;
      if (sample !== undefined) return JSON.stringify(sample, null, 2);
      return r.type === "array" ? "[]" : "{}";
    }
    case "long_text":
      return `Sample ${r.label.toLowerCase()} for a test run — replace it with the real one.`;
    default:
      return `Sample ${r.label.toLowerCase()}`;
  }
}

/**
 * What a field starts with when the form opens: its default, else the
 * workflow's own example — the input designer gives every field one that
 * passes the run check, so the form can be run as it opens. A structured
 * input without an example starts as the empty shape of its schema, so its
 * fields show. A field with neither starts empty.
 */
export function prefillValue(r: ResolvedField): FieldValue {
  if (r.control === "file") return emptyDocuments();
  const d = r.field.default;
  if (d !== undefined && d !== null) return initialValue(r);
  const ex = r.field.example;
  if (ex !== undefined && ex !== null && ex !== "") return exampleValue(r);
  if (r.control === "json" && r.field.schema) return exampleValue(r);
  return initialValue(r);
}

/** True while the field holds exactly the workflow's example. */
export function holdsExample(r: ResolvedField, v: FieldValue | undefined): boolean {
  const ex = r.field.example;
  if (r.control === "file" || ex === undefined || ex === null || ex === "" || v === undefined)
    return false;
  const sample = exampleValue(r);
  if (Array.isArray(v) && Array.isArray(sample)) return v.join("\u0000") === sample.join("\u0000");
  if (typeof v === "string" && typeof sample === "string" && r.control === "json") {
    try {
      return JSON.stringify(JSON.parse(v)) === JSON.stringify(JSON.parse(sample));
    } catch {
      return false;
    }
  }
  return v === sample;
}

/** The whole example run, as the JSON editor shows it. Documents are left out. */
export function examplePayload(fields: ResolvedField[]): Record<string, unknown> {
  const values: FormValues = {};
  for (const r of fields) if (r.control !== "file") values[r.name] = exampleValue(r);
  return buildPayload(
    fields.filter((r) => r.control !== "file"),
    values,
  );
}

/* ── Nested schemas (object / array inputs) ───────────────────────────── */

type Schema = Record<string, unknown>;

function typeOf(schema: Schema): string {
  const t = schema["type"];
  if (Array.isArray(t)) return String(t.find((x) => x !== "null") ?? "string");
  if (typeof t === "string") return t;
  return schema["properties"] ? "object" : "string";
}

function propsOf(schema: Schema): Record<string, Schema> {
  const p = schema["properties"];
  return p && typeof p === "object" ? (p as Record<string, Schema>) : {};
}

function requiredOf(schema: Schema): string[] {
  const r = schema["required"];
  return Array.isArray(r) ? r.map(String) : [];
}

/** A value matching the schema — the shape a person has to fill in. */
export function sampleFromSchema(schema: Schema, name = "", depth = 0): unknown {
  if (depth > 5) return undefined;
  if (schema["example"] !== undefined) return schema["example"];
  const en = schema["enum"];
  if (Array.isArray(en) && en.length) return en[0];
  switch (typeOf(schema)) {
    case "object": {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(propsOf(schema)))
        out[k] = sampleFromSchema(v ?? {}, k, depth + 1);
      return out;
    }
    case "array": {
      const items = (schema["items"] as Schema | undefined) ?? { type: "string" };
      return [sampleFromSchema(items, name, depth + 1)];
    }
    case "boolean":
      return false;
    case "integer":
    case "number": {
      const min = schema["minimum"];
      return typeof min === "number" ? min : 0;
    }
    default:
      return "";
  }
}

/** The expected shape of a JSON input, for its placeholder. */
function shapeOf(f: InputField): string {
  if (!f.schema) return "";
  const sample = sampleFromSchema(f.schema, f.name);
  return sample === undefined ? "" : JSON.stringify(sample, null, 2);
}

/**
 * The first missing required field or wrong-typed value against the input's
 * schema, in words — the backend enforces the full schema; this catches the
 * common mistakes before the run is sent.
 */
export function schemaProblem(
  schema: Schema | undefined,
  value: unknown,
  path = "",
): string | null {
  if (!schema) return null;
  const at = path ? `“${path}”` : "The value";
  const t = typeOf(schema);
  if (value === null || value === undefined) return null;
  if (t === "object") {
    if (typeof value !== "object" || Array.isArray(value)) return `${at} must be an object`;
    const record = value as Record<string, unknown>;
    for (const key of requiredOf(schema))
      if (!(key in record) || record[key] === null || record[key] === "")
        return `Missing required field “${path ? `${path}.` : ""}${key}”`;
    for (const [k, v] of Object.entries(propsOf(schema))) {
      if (!(k in record)) continue;
      const problem = schemaProblem(v, record[k], path ? `${path}.${k}` : k);
      if (problem) return problem;
    }
    return null;
  }
  if (t === "array") {
    if (!Array.isArray(value)) return `${at} must be a list`;
    const items = schema["items"] as Schema | undefined;
    for (let i = 0; i < value.length; i++) {
      const problem = schemaProblem(items, value[i], `${path}[${i}]`);
      if (problem) return problem;
    }
    return null;
  }
  if ((t === "number" || t === "integer") && typeof value !== "number")
    return `${at} must be a number`;
  if (t === "integer" && typeof value === "number" && !Number.isInteger(value))
    return `${at} must be a whole number`;
  if (t === "boolean" && typeof value !== "boolean") return `${at} must be true or false`;
  if (t === "string" && typeof value !== "string") return `${at} must be text`;
  const en = schema["enum"];
  if (Array.isArray(en) && en.length && !en.includes(value as never))
    return `${at} must be one of: ${en.join(", ")}`;
  return null;
}

/* ── Last input ───────────────────────────────────────────────────────── */

const lastInputKey = (workflow: string) => `workflow_last_input:${workflow}`;

const lastRunKey = (workflow: string) => `workflow_last_run:${workflow}`;

/**
 * Remember a payload that started a run, for "Use last input". `executionId` is
 * the run it started, when this app can resume it; without one, no run is kept,
 * so an earlier run is never taken for the one this input started.
 */
export function rememberRunInput(
  workflow: string,
  payload: Record<string, unknown>,
  executionId?: string,
) {
  try {
    localStorage.removeItem(lastRunKey(workflow));
    localStorage.setItem(lastInputKey(workflow), JSON.stringify(payload));
    if (executionId) localStorage.setItem(lastRunKey(workflow), executionId);
  } catch {
    /* storage full or disabled — the shortcut is a convenience */
  }
}

/** The run the last input started, if it is known. */
export function readLastRun(workflow: string): string | null {
  try {
    return localStorage.getItem(lastRunKey(workflow));
  } catch {
    return null;
  }
}

export function readLastInput(workflow: string): Record<string, unknown> | null {
  try {
    const raw = localStorage.getItem(lastInputKey(workflow));
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}
