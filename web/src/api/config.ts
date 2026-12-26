import { apiFetch } from "./client";

/** The model an agent's new sessions start on. `saved` is true when it was
 *  set from Settings, false when it is the agent's own LLM. */
export interface SessionDefault {
  backend: string;
  model: string;
  saved: boolean;
}

/** One registered agent, as reported by GET /config. */
export interface AgentConfig {
  name: string;
  display_name: string;
  workspace_root: string | null;
  /** The agent's own LLM, as built in code. */
  model: string;
  backend: string;
  tools: string[];
  session_default: SessionDefault;
}

export interface ServerConfig {
  version: string;
  agents: AgentConfig[];
  /** Set when exactly one agent is registered. */
  default_agent: string | null;
  /** Backends a session can switch to: the agents' own, and any other with
   *  an API key in the server's environment. */
  backends: string[];
}

export async function getConfig(): Promise<ServerConfig> {
  const res = await apiFetch("/config");
  return res.json();
}
