import { apiFetch } from "./client";
import type { SessionDefault } from "./config";

export interface AgentInfo {
  name: string;
  display_name: string;
}

interface AgentListResponse {
  agents: AgentInfo[];
}

export async function listAgents(): Promise<AgentInfo[]> {
  const res = await apiFetch("/agents");
  const data: AgentListResponse = await res.json();
  return data.agents;
}

/** Start the agent's new sessions on this model. Sessions already open keep
 *  their own. Throws an ApiError with status 400 for a backend the server
 *  has no key for. */
export async function setSessionDefault(
  agent: string,
  choice: { backend: string; model: string },
): Promise<SessionDefault> {
  const res = await apiFetch(`/agents/${encodeURIComponent(agent)}/session-default`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(choice),
  });
  return res.json();
}

/** Go back to starting the agent's new sessions on its own LLM. */
export async function resetSessionDefault(agent: string): Promise<SessionDefault> {
  const res = await apiFetch(`/agents/${encodeURIComponent(agent)}/session-default`, {
    method: "DELETE",
  });
  return res.json();
}
