import {
  Building2,
  Cpu,
  Database,
  Gauge,
  Hammer,
  History,
  KeyRound,
  LayoutDashboard,
  Network,
  Palette,
  Play,
  Server,
  ShieldAlert,
  Trash2,
  Workflow,
  Wrench,
  type LucideIcon,
} from "lucide-react";

export type CategoryId =
  | "overview"
  | "models"
  | "performance"
  | "building"
  | "tools"
  | "safety"
  | "running"
  | "process"
  | "industry"
  | "graph"
  | "vault"
  | "systems"
  | "frontend"
  | "server"
  | "versions"
  | "cleanup";

export interface SettingsCategory {
  id: CategoryId;
  title: string;
  blurb: string;
  icon: LucideIcon;
}

/**
 * The pages of Settings, grouped by what someone comes to do. A section of
 * settings names its page in `category` (backend app_settings/registry.py and
 * tool-service runtime_settings.py).
 */
export const CATEGORY_GROUPS: { title: string | null; categories: SettingsCategory[] }[] = [
  {
    title: null,
    categories: [
      {
        id: "overview",
        title: "Overview",
        blurb: "What needs attention, and where to find each setting.",
        icon: LayoutDashboard,
      },
    ],
  },
  {
    title: "AI",
    categories: [
      {
        id: "models",
        title: "AI models",
        blurb: "Which model does each job, from the models each workspace's key can use.",
        icon: Cpu,
      },
      {
        id: "performance",
        title: "Speed & limits",
        blurb: "How much runs at once, and what happens when a model is slow or rate limited.",
        icon: Gauge,
      },
    ],
  },
  {
    title: "Build and run",
    categories: [
      {
        id: "building",
        title: "Planning & building",
        blurb: "How a request becomes a tested agent or workflow, and when you are asked.",
        icon: Hammer,
      },
      {
        id: "running",
        title: "Agents & workflows",
        blurb: "How finished agents and workflows run.",
        icon: Play,
      },
      {
        id: "tools",
        title: "Tools & code",
        blurb: "How tools and workflow code are built, checked and run.",
        icon: Wrench,
      },
      {
        id: "safety",
        title: "Tool safety",
        blurb: "Which kinds of tool the AI may not design or build. Off by default.",
        icon: ShieldAlert,
      },
    ],
  },
  {
    title: "Knowledge",
    categories: [
      {
        id: "process",
        title: "Process knowledge",
        blurb: "Process document templates, when they are used, and the guidance builds follow.",
        icon: Workflow,
      },
      {
        id: "industry",
        title: "Industry knowledge",
        blurb: "Industry facts and business rules: when plans use them and how they are approved.",
        icon: Building2,
      },
      {
        id: "graph",
        title: "Knowledge graph",
        blurb: "The graph database, and how library documents are read into it.",
        icon: Network,
      },
    ],
  },
  {
    title: "Connections",
    categories: [
      {
        id: "vault",
        title: "Vault",
        blurb: "Encrypted credentials and service URLs for the code that calls other services.",
        icon: KeyRound,
      },
      {
        id: "systems",
        title: "Databases & systems",
        blurb: "How your databases are reached, understood and copied for tests.",
        icon: Database,
      },
    ],
  },
  {
    title: "Application",
    categories: [
      {
        id: "frontend",
        title: "Look & menu",
        blurb: "Theme, product name and the navigation menu.",
        icon: Palette,
      },
      {
        id: "server",
        title: "Server & monitoring",
        blurb: "The server, the workflow worker and the traces sent to Mistral.",
        icon: Server,
      },
      {
        id: "versions",
        title: "Versions & reset",
        blurb: "Save the whole configuration under a name, switch to another, or start over.",
        icon: History,
      },
      {
        id: "cleanup",
        title: "Cleanup",
        blurb: "Delete agents, workflows, tools, data and history, by area or all at once.",
        icon: Trash2,
      },
    ],
  },
];

export const CATEGORIES = CATEGORY_GROUPS.flatMap((g) => g.categories);

/** Ids from before the pages were regrouped: old links, and an older Tool Service. */
const FORMER: Record<string, CategoryId> = { tool_service: "tools", platform: "server" };

export function categoryOf(id: string | undefined): CategoryId | undefined {
  if (!id) return undefined;
  return FORMER[id] ?? CATEGORIES.find((c) => c.id === id)?.id;
}
