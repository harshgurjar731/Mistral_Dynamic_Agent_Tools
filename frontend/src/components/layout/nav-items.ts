import {
  Cpu,
  Database,
  GitBranch,
  HardDrive,
  Library,
  Lightbulb,
  Network,
  Plug,
  Scale,
  ScrollText,
  Server,
  Settings,
  ShieldCheck,
  Terminal,
  UserCheck,
  Workflow,
  Wrench,
  Zap,
  type LucideIcon,
} from "lucide-react";

/** The built-in words of a feature's own page, as plain text. */
export interface PageText {
  /** Page heading. */
  title: string;
  /** The line under the heading; null when the page has none. */
  description: string | null;
  /** Name in the browser tab, before " — <product>". */
  tab: string;
}

export type NavGroupId = "build" | "operate" | "knowledge" | "integrations" | "system";

/**
 * The built-in sections, in order, and (by each page's `group`) what they hold.
 * Only the starting point: the saved layout (Admin console → Navigation menu,
 * also Settings → Layout) adds, renames, orders and removes sections, and puts
 * any page in any of them.
 */
export const NAV_GROUPS: { id: NavGroupId; label: string }[] = [
  { id: "build", label: "Build" },
  { id: "operate", label: "Operate" },
  { id: "knowledge", label: "Knowledge" },
  { id: "integrations", label: "Integrations" },
  { id: "system", label: "System" },
];

const GROUP_INDEX = new Map(NAV_GROUPS.map((g, i) => [g.id, i]));

export interface NavItem {
  label: string;
  to: string;
  /** The built-in section this page starts in; the saved layout may move it. */
  group: NavGroupId;
  icon: LucideIcon;
  expandable?: "playground";
  page: PageText;
}

const ITEMS: NavItem[] = [
  {
    label: "Playground",
    to: "/playground",
    group: "build",
    icon: Terminal,
    expandable: "playground",
    page: {
      title: "What would you like to work on?",
      description: "Ask any model a question, or start building an agent or a workflow.",
      tab: "Playground",
    },
  },
  {
    label: "Agents",
    to: "/agents",
    group: "build",
    icon: Cpu,
    page: {
      title: "Agent Studio",
      description: "Create, configure, and manage your AI agents.",
      tab: "Agent Studio",
    },
  },
  {
    label: "Tools",
    to: "/tools",
    group: "build",
    icon: Wrench,
    page: {
      title: "Tool Lifecycle",
      description: "Synthesize, review, and manage dynamic tools.",
      tab: "Tool Lifecycle",
    },
  },
  {
    label: "Workflows",
    to: "/workflows",
    group: "build",
    icon: GitBranch,
    page: {
      title: "Workflows",
      description:
        "Deterministic multi-step pipelines. Save keeps edits local; publish compiles the definition and registers it with the Mistral worker.",
      tab: "Workflows",
    },
  },
  {
    label: "Activities",
    to: "/workflows/activities",
    group: "build",
    icon: Zap,
    page: {
      title: "Activity Gallery",
      description:
        "Isolated, retryable units of work a workflow can run directly — no LLM in the loop.",
      tab: "Activity Gallery",
    },
  },
  {
    label: "Connectors",
    to: "/connectors",
    group: "integrations",
    icon: Plug,
    page: {
      title: "Connector Registry",
      description: "Manage MCP connectors registered with Mistral.",
      tab: "Connectors",
    },
  },
  {
    label: "Databases",
    to: "/databases",
    group: "integrations",
    icon: Database,
    page: {
      title: "Databases",
      description:
        "Your own databases, connected once: agents query them, workflow steps run saved SQL on them.",
      tab: "Databases",
    },
  },
  {
    label: "API connections",
    to: "/connections",
    group: "integrations",
    icon: Plug,
    page: {
      title: "API connections",
      description:
        "Services, MCP servers, queues and directories that workflow steps reach through the gateway.",
      tab: "API connections",
    },
  },
  {
    label: "Systems",
    to: "/systems",
    group: "integrations",
    icon: Network,
    page: {
      title: "Systems",
      description:
        "What each connected system holds: its tables, fields, allowed values and personal data.",
      tab: "Systems",
    },
  },
  {
    label: "Rules",
    to: "/rules",
    group: "operate",
    icon: ShieldCheck,
    page: {
      title: "Rules & Gates",
      description:
        "The rules your agents and workflows must follow. Always-on rules apply everywhere; the orchestrator adds the others where they fit — and you can add them by hand.",
      tab: "Rules",
    },
  },
  {
    label: "Business rules",
    to: "/business-rules",
    group: "operate",
    icon: Scale,
    page: {
      title: "Business Rules",
      description:
        "The rules your business holds its work to, taken from your process and policy documents and filed by industry, domain, process and subprocess. Every agent and workflow plan fetches the ones its use case needs.",
      tab: "Business rules",
    },
  },
  {
    label: "Reviews",
    to: "/reviews",
    group: "operate",
    icon: UserCheck,
    page: {
      title: "Human reviews",
      description: "Workflow steps waiting for a person to approve, correct or reject.",
      tab: "Reviews",
    },
  },
  {
    label: "Logs",
    to: "/logs",
    group: "operate",
    icon: ScrollText,
    page: {
      title: "Logs & Traces",
      description:
        "Every action this platform takes — API calls, workflow runs and each of their steps, rule verdicts, tool calls, pipeline layers and model calls — is traced to Mistral Observability and read back here.",
      tab: "Logs",
    },
  },
  {
    label: "Catalog",
    to: "/ontology",
    group: "knowledge",
    icon: Network,
    page: {
      title: "Catalog",
      description:
        "Where everything belongs: one tree of industries, domains and processes, and the tags that file agents, tools, connectors, workflows and libraries under it. The planner narrows on it before it chooses agents; the graphs show it whole.",
      tab: "Catalog",
    },
  },
  {
    label: "Knowledge",
    to: "/knowledge",
    group: "knowledge",
    icon: Lightbulb,
    page: {
      title: "Knowledge",
      description:
        "Build guidance the orchestrator follows when it designs agents and workflows, and chooses each agent's type.",
      tab: "Knowledge",
    },
  },
  {
    label: "MCP Servers",
    to: "/mcp",
    group: "integrations",
    icon: Server,
    page: {
      title: "MCP Servers",
      description:
        "Model Context Protocol servers whose tools your agents can call. Register one, check its health, and try its tools before wiring them in.",
      tab: "MCP Servers",
    },
  },
  {
    label: "Remote Servers",
    to: "/remote-servers",
    group: "integrations",
    icon: HardDrive,
    page: {
      title: "Remote Servers",
      description:
        "Where dynamic tools and workflow packages get deployed. Add a VM or endpoint, check it, then deploy to it from a tool or a workflow.",
      tab: "Remote Servers",
    },
  },
  {
    label: "Libraries",
    to: "/libraries",
    group: "knowledge",
    icon: Library,
    page: {
      title: "Libraries",
      description:
        "Document sets an agent can be pointed at. Attach one to an agent from its detail page to give it retrieval over these files.",
      tab: "Libraries",
    },
  },
  {
    label: "Processes",
    to: "/processes",
    group: "knowledge",
    icon: Workflow,
    page: {
      title: "Processes",
      description:
        "The business processes each industry runs, filed by domain and subdomain like the ontology, with a process and subprocess level below. A process document attached here grounds agent and workflow design when Process knowledge is turned on.",
      tab: "Processes",
    },
  },
  {
    label: "Settings",
    to: "/settings",
    group: "system",
    icon: Settings,
    page: {
      title: "Settings",
      description:
        "Every model and configuration value of the backend, the Tool Service and this interface. Saved values take effect immediately wherever they are used.",
      tab: "Settings",
    },
  },
];

/** Every page in its built-in order: section by section (a stable sort keeps the order within one). */
export const NAV_ITEMS: NavItem[] = ITEMS.slice().sort(
  (a, b) => (GROUP_INDEX.get(a.group) ?? 0) - (GROUP_INDEX.get(b.group) ?? 0),
);

/** Always shown — hiding it would leave no way back to this setting. */
export const LOCKED_NAV = new Set(["/settings"]);

/** The texts of one feature that can be renamed; a missing field keeps the built-in one. */
export interface FeatureTextOverride {
  label?: string;
  title?: string;
  description?: string;
  tab?: string;
}

export const TEXT_FIELDS = ["label", "title", "description", "tab"] as const;
export type TextField = (typeof TEXT_FIELDS)[number];

/** One section as saved: `pages` are routes, in order. */
export interface SavedNavSection {
  /** A built-in section's id, or a generated one. Stable across renames. */
  id: string;
  label: string;
  pages: string[];
}

/** The UI_NAV_LAYOUT setting: the sections with their pages, hidden pages and renamed texts. */
export interface NavLayout {
  sections: SavedNavSection[];
  hidden: string[];
  text: Record<string, FeatureTextOverride>;
}

export interface NavRow {
  item: NavItem;
  hidden: boolean;
  text: FeatureTextOverride;
}

/** A section of the menu with its pages. `label` is as typed; show `sectionLabel()`. */
export interface NavMenuSection {
  id: string;
  label: string;
  rows: NavRow[];
}

function cleanText(raw: unknown): Record<string, FeatureTextOverride> {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: Record<string, FeatureTextOverride> = {};
  for (const [route, fields] of Object.entries(raw as Record<string, unknown>)) {
    if (!fields || typeof fields !== "object") continue;
    const kept: FeatureTextOverride = {};
    for (const f of TEXT_FIELDS) {
      const v = (fields as Record<string, unknown>)[f];
      if (typeof v === "string" && v.trim()) kept[f] = v;
    }
    if (Object.keys(kept).length) out[route] = kept;
  }
  return out;
}

const strings = (v: unknown) =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];

/** The built-in sections, each with the pages of `order` that start in it. */
function builtinSections(order: string[]): SavedNavSection[] {
  const groupOf = new Map(NAV_ITEMS.map((i) => [i.to, i.group]));
  return NAV_GROUPS.map((g) => ({
    id: g.id,
    label: g.label,
    pages: order.filter((to) => groupOf.get(to) === g.id),
  }));
}

function cleanSections(raw: unknown[]): SavedNavSection[] {
  const seen = new Set<string>();
  const out: SavedNavSection[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== "object") continue;
    const { id, label, pages } = entry as Record<string, unknown>;
    if (typeof id !== "string" || !id || seen.has(id)) continue;
    seen.add(id);
    out.push({ id, label: typeof label === "string" ? label : "", pages: strings(pages) });
  }
  return out;
}

export function parseNavLayout(raw: unknown): NavLayout {
  const empty: NavLayout = { sections: builtinSections([]), hidden: [], text: {} };
  if (typeof raw !== "string" || !raw.trim()) return empty;
  try {
    const data = JSON.parse(raw) as Record<string, unknown>;
    const saved = Array.isArray(data["sections"]) ? cleanSections(data["sections"]) : [];
    return {
      // Layouts saved before sections were editable hold one flat page `order`.
      sections: saved.length ? saved : builtinSections(strings(data["order"])),
      hidden: strings(data["hidden"]),
      text: cleanText(data["text"]),
    };
  } catch {
    return empty;
  }
}

/**
 * The whole menu: every section in the saved order, empty ones included, and
 * every page exactly once, flagged hidden or not, with its renamed texts.
 * Pages the layout does not mention (added since it was saved) go to their
 * built-in section, or to where that section's pages went if it was removed;
 * routes that no longer exist are dropped.
 */
export function arrangeNav(layout: NavLayout): NavMenuSection[] {
  const unplaced = new Map(NAV_ITEMS.map((i) => [i.to, i]));
  const placed = layout.sections.map(({ id, label, pages }) => {
    const items: NavItem[] = [];
    for (const to of pages) {
      const item = unplaced.get(to);
      if (!item) continue;
      unplaced.delete(to);
      items.push(item);
    }
    return { id, label, items };
  });
  for (const item of unplaced.values()) {
    const home =
      placed.find((s) => s.id === item.group) ??
      placed.find((s) => s.items.some((i) => i.group === item.group)) ??
      placed[placed.length - 1]!;
    // Slot it after the nearest built-in predecessor in that section.
    const before = NAV_ITEMS.slice(0, NAV_ITEMS.indexOf(item))
      .reverse()
      .find((p) => home.items.includes(p));
    home.items.splice(before ? home.items.indexOf(before) + 1 : 0, 0, item);
  }
  const hidden = new Set(layout.hidden);
  return placed.map(({ id, label, items }) => ({
    id,
    label,
    rows: items.map((item) => ({
      item,
      hidden: hidden.has(item.to) && !LOCKED_NAV.has(item.to),
      text: layout.text[item.to] ?? {},
    })),
  }));
}

/** Back to the setting's text; the built-in menu is saved as "" (no override). */
export function serializeNavLayout(menu: NavMenuSection[]): string {
  const sections = menu.map((s) => ({
    id: s.id,
    label: s.label,
    pages: s.rows.map((r) => r.item.to),
  }));
  const rows = menu.flatMap((s) => s.rows);
  const hidden = rows.filter((r) => r.hidden).map((r) => r.item.to);
  const text = cleanText(Object.fromEntries(rows.map((r) => [r.item.to, r.text])));
  const renamed = Object.keys(text).length > 0;
  const builtin = builtinSections(NAV_ITEMS.map((i) => i.to));
  if (!hidden.length && !renamed && JSON.stringify(sections) === JSON.stringify(builtin)) return "";
  return JSON.stringify(renamed ? { sections, hidden, text } : { sections, hidden });
}

/** A section's name as shown; one left blank falls back to its built-in name. */
export function sectionLabel(section: { id: string; label: string }): string {
  return (
    section.label.trim() || NAV_GROUPS.find((g) => g.id === section.id)?.label || "Untitled section"
  );
}

/** Built-in tab name → renamed one, for every feature with a renamed tab. */
export function tabRenames(layoutRaw: unknown): Record<string, string> {
  const text = parseNavLayout(layoutRaw).text;
  const out: Record<string, string> = {};
  for (const item of NAV_ITEMS) {
    const tab = text[item.to]?.tab?.trim();
    if (tab && tab !== item.page.tab) out[item.page.tab] = tab;
  }
  return out;
}

/** A feature's label as shown: the renamed one, else the built-in. */
export function navLabel(row: NavRow): string {
  return row.text.label?.trim() || row.item.label;
}
