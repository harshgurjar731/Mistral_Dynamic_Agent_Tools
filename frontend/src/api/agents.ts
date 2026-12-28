import { del, get, patch, post } from "./client";
import type {
  Agent,
  AgentProviderStatus,
  AgentServeMode,
  AgentServingStatus,
  GuardrailConfig,
  PaginatedAgents,
  RuleRef,
} from "@/types";

export interface AgentCreate {
  name: string;
  model: string;
  instructions: string;
  description?: string;
  tier?: string;
  tools?: unknown[];
  document_library_ids?: string[];
  connectors?: Agent["connectors"];
  /** Opt-in grounded retrieval over the knowledge graph. */
  knowledge_graph?: boolean;
  temperature?: number | null;
  top_p?: number | null;
  max_tokens?: number | null;
  random_seed?: number | null;
  frequency_penalty?: number | null;
  presence_penalty?: number | null;
  guardrails?: Agent["guardrails"];
  /** Further guardrails, carried over when an agent is copied. */
  more_guardrails?: GuardrailConfig[];
  /** Optional agent rules; always-on rules apply without being listed. */
  rules?: RuleRef[];
  /** Serve it now (Mistral agents only). Omit to follow the workspace setting: design only by default. */
  serve?: boolean;
}

export type AgentPatch = Partial<
  Pick<
    Agent,
    | "name"
    | "model"
    | "instructions"
    | "description"
    | "tier"
    | "temperature"
    | "top_p"
    | "max_tokens"
    | "random_seed"
    | "frequency_penalty"
    | "presence_penalty"
    | "tools"
    | "document_library_ids"
    | "connectors"
    | "guardrails"
    | "more_guardrails"
  >
>;

/**
 * The forms edit one guardrail config; the API takes a list (mirroring Mistral,
 * which allows several). Omitted stays omitted, `null` clears, one becomes [one]
 * followed by the agent's further guardrails, which would otherwise be dropped.
 */
function withGuardrailList<
  T extends { guardrails?: Agent["guardrails"]; more_guardrails?: GuardrailConfig[] },
>(body: T) {
  const { guardrails, more_guardrails, ...rest } = body;
  if (!("guardrails" in body)) return rest;
  return { ...rest, guardrails: guardrails ? [guardrails, ...(more_guardrails ?? [])] : [] };
}

/** GET /api/agents/{id} as sent: `guardrails` is a list, as on Mistral. */
type AgentResponse = Omit<Agent, "guardrails" | "more_guardrails"> & {
  guardrails?: GuardrailConfig[] | null;
};

/** The reverse of `withGuardrailList`: the list becomes the one config the app reads. */
function readAgent({ guardrails, ...agent }: AgentResponse): Agent {
  const [first, ...more] = guardrails ?? [];
  return { ...agent, guardrails: first ?? null, ...(more.length ? { more_guardrails: more } : {}) };
}

export const agentsApi = {
  list: (page = 0, pageSize = 20, sort?: string) =>
    get<PaginatedAgents>("/api/agents", { page, page_size: pageSize, ...(sort ? { sort } : {}) }),
  get: (id: string) => get<AgentResponse>(`/api/agents/${id}`).then(readAgent),
  create: (body: AgentCreate) => post<Agent>("/api/agents", withGuardrailList(body)),
  /** Omit `connectors` to keep them; send [] to detach all. */
  update: (id: string, body: AgentPatch) =>
    patch<Agent>(`/api/agents/${id}`, withGuardrailList(body)),
  remove: (id: string) => del<unknown>(`/api/agents/${id}`),
  /** Where the agent runs: served on Mistral, on the Agents SDK, or locally. */
  serving: (id: string) => get<AgentServingStatus>(`/api/agents/${id}/serving`),
  /** Serve it; with no mode the runtime decides (Mistral, or the Agents SDK in the backend). */
  serve: (id: string, mode?: AgentServeMode) =>
    post<AgentServingStatus>(`/api/agents/${id}/serve`, mode ? { mode } : {}),
  /** Stop serving it. Its definition stays, it runs locally and its chats keep their history. */
  unserve: (id: string) => post<AgentServingStatus>(`/api/agents/${id}/unserve`),
  providers: () =>
    get<{ providers: AgentProviderStatus[]; key_names: Record<string, string> }>(
      "/api/agent-providers",
    ),
};
