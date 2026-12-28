import type { AgentCreate } from "@/api/agents";
import type { Agent, AgentRuleEntry, RuleRef } from "@/types";

/** What a copy starts from: the agent, and its optional rules if they could be read. */
export interface AgentCopySource {
  agent: Agent;
  rules: AgentRuleEntry[] | null;
}

/** The knowledge-graph tool: switched on by a flag, not listed as a tool. */
const KNOWLEDGE_TOOL = "search_domain_knowledge";

type ToolSpec = {
  type?: string;
  name?: string;
  function?: { name?: string };
  library_ids?: string[];
};

/**
 * The parts of an agent its create form does not show, in the shape the create
 * endpoint takes: tools by name (not the stored specs), with libraries,
 * connectors and the knowledge graph in fields of their own.
 */
export function copiedAttachments(agent: Agent) {
  const tools: string[] = [];
  const libraries: string[] = [];
  let knowledgeGraph = false;
  for (const raw of agent.tools ?? []) {
    const spec: ToolSpec = typeof raw === "string" ? { name: raw } : ((raw ?? {}) as ToolSpec);
    if (spec.type === "connector") continue; // in agent.connectors
    if (spec.type === "document_library") {
      libraries.push(...(spec.library_ids ?? []));
      continue;
    }
    const name = spec.function?.name ?? spec.name ?? spec.type;
    if (name === KNOWLEDGE_TOOL) knowledgeGraph = true;
    else if (name) tools.push(name);
  }
  return {
    // The endpoint attaches the libraries only when "document_library" is listed or no tool is.
    tools: libraries.length ? [...tools, "document_library"] : tools,
    document_library_ids: libraries,
    connectors: agent.connectors ?? [],
    knowledge_graph: knowledgeGraph,
    max_tokens: agent.max_tokens ?? null,
    random_seed: agent.random_seed ?? null,
    frequency_penalty: agent.frequency_penalty ?? null,
    presence_penalty: agent.presence_penalty ?? null,
    ...(agent.more_guardrails ? { more_guardrails: agent.more_guardrails } : {}),
  } satisfies Partial<AgentCreate>;
}

/** Always-on and targeted rules apply by themselves; only the chosen ones are carried over. */
export function copiedRules(rules: AgentRuleEntry[] | null): RuleRef[] {
  return (rules ?? [])
    .filter((r) => r.applied_by === "ai" || r.applied_by === "user")
    .map((r) => ({
      rule_id: r.id,
      source: r.applied_by === "ai" ? "ai" : "user",
      reason: r.reason,
    }));
}

/** "3 tools, 1 library and 2 connectors", or null when there is nothing attached. */
export function attachmentSummary(agent: Agent): string | null {
  const a = copiedAttachments(agent);
  const count = (n: number, one: string, many: string) => (n ? `${n} ${n === 1 ? one : many}` : "");
  const parts = [
    count(a.tools.filter((t) => t !== "document_library").length, "tool", "tools"),
    count(a.document_library_ids.length, "library", "libraries"),
    count(a.connectors.length, "connector", "connectors"),
    a.knowledge_graph ? "knowledge graph access" : "",
  ].filter(Boolean);
  if (!parts.length) return null;
  return parts.length === 1
    ? parts[0]!
    : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]!}`;
}
