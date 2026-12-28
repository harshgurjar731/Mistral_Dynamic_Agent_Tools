/**
 * Business rules — the rules a business holds its work to, filed on an industry,
 * domain, subdomain, process or subprocess, and fetched for every agent and
 * workflow plan its use case matches. The technical rules agents and workflows
 * are checked against are `rulesApi`.
 */
import { del, get, post, postForm, put } from "./client";
import type {
  IndustryForce,
  IndustryItem,
  IndustryItemInput,
  IndustryNode,
  IndustryRelation,
  IndustryUsageRow,
} from "./industry";
import type { ItemStatus } from "./knowledge";

export interface BusinessRulesConfig {
  mode: "auto" | "off";
  pack_size: number;
  view_size: number;
  from_processes: boolean;
  auto_approve: boolean;
  source_max_mb: number;
  max_excerpts: number;
}

export interface BusinessRulesTree {
  nodes: IndustryNode[];
  totals: Record<ItemStatus, number>;
  sources: number;
  /** Active process documents that were never read for rules. */
  unread_process_documents: number;
}

export interface BusinessRuleSource {
  id: number;
  title: string;
  source_type: "file" | "url" | "text" | "process_document";
  filename: string | null;
  concept_id: string | null;
  path: string;
  level: string;
  status: "pending" | "extracted" | "distilled" | "failed";
  message: string | null;
  item_count: number;
  text_chars: number;
  created_at: string | null;
}

export interface BusinessRuleExtraction {
  source_id: number;
  document_type: "document" | "rule_list";
  created: number;
  approved: number;
  waiting: number;
  skipped_duplicates: number;
  duplicates: number;
  notes: string[];
  item_ids: number[];
  /** New rules per level: `{ process: 4, subprocess: 2 }`. */
  by_level: Record<string, number>;
}

/** The rules a plan was given — also the `business_rules` event of both planners. */
export interface FetchedBusinessRules {
  enabled: boolean;
  message: string;
  domains: { id: string; path: string }[];
  processes: { id: string; path: string }[];
  rules: {
    id: number;
    ref: string;
    title: string;
    body: string;
    strength: IndustryForce | null;
    concept_id: string;
    path: string;
    level: string;
    relation: IndustryRelation;
    score: number;
  }[];
}

const B = "/api/business-rules";

export const businessRulesApi = {
  config: () => get<BusinessRulesConfig>(`${B}/config`),
  tree: () => get<BusinessRulesTree>(`${B}/tree`),
  items: (params: {
    concept_id?: string;
    inherit?: boolean;
    below?: boolean;
    status?: string;
    source_id?: number;
  }) => get<{ items: IndustryItem[]; count: number }>(`${B}/items`, params),
  create: (body: IndustryItemInput) => post<IndustryItem>(`${B}/items`, body),
  update: (id: number, body: Partial<IndustryItemInput>) =>
    put<IndustryItem>(`${B}/items/${id}`, body),
  remove: (id: number) => del<{ deleted: number }>(`${B}/items/${id}`),
  setStatus: (ids: number[], status: ItemStatus) =>
    post<{ updated: number }>(`${B}/items/status`, { ids, status }),
  usage: (id: number) =>
    get<{ item: IndustryItem; usage: IndustryUsageRow[]; count: number }>(`${B}/items/${id}/usage`),
  sources: () => get<{ sources: BusinessRuleSource[] }>(`${B}/sources`),
  addSource: (input: {
    /** Empty: the level is predicted from the document. */
    concept_id: string;
    file?: File;
    url?: string;
    text?: string;
    title?: string;
    jurisdiction?: string;
  }) => {
    const form = new FormData();
    form.append("concept_id", input.concept_id);
    if (input.file) form.append("file", input.file);
    if (input.url) form.append("url", input.url);
    if (input.text) form.append("text", input.text);
    if (input.title) form.append("title", input.title);
    form.append("jurisdiction", input.jurisdiction || "global");
    return postForm<{ source: BusinessRuleSource; result: BusinessRuleExtraction }>(
      `${B}/sources`,
      form,
    );
  },
  readAgain: (id: number) => post<BusinessRuleExtraction>(`${B}/sources/${id}/distill`),
  removeSource: (id: number) =>
    del<{ deleted: boolean; items_removed: number }>(`${B}/sources/${id}`),
  fromProcesses: (concept_id?: string) =>
    post<{ started: number }>(`${B}/from-processes`, { concept_id: concept_id ?? null }),
  preview: (goal: string) => post<FetchedBusinessRules>(`${B}/preview`, { goal }),
};
