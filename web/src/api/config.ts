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
  /** The agent's own LLM, as built in code. */
  model: string;
  backend: string;
  tools: string[];
  session_default: SessionDefault;
  /** Whether the agent's sessions compact, so POST /compact does something. */
  compacts: boolean;
}

/** The local server the `localhost` backend talks to. The key itself is
 *  never sent back. */
export interface LocalServerInfo {
  base_url: string;
  has_api_key: boolean;
}

export interface ServerConfig {
  version: string;
  agents: AgentConfig[];
  /** Set when exactly one agent is registered. */
  default_agent: string | null;
  /** Backends a session can switch to: the agents' own, and any other with
   *  an API key in the server's environment. */
  backends: string[];
  /** Set from Settings; null when none is. */
  local_server: LocalServerInfo | null;
}

export async function getConfig(): Promise<ServerConfig> {
  const res = await apiFetch("/config");
  return res.json();
}

/**
 * Point the localhost backend at an OpenAI-compatible server. The server
 * checks it answers GET /models first (ApiError 400 if not) and returns the
 * models it found. `api_key`: undefined keeps the saved key, "" removes it.
 */
export async function setLocalServer(req: {
  base_url: string;
  api_key?: string;
}): Promise<LocalServerInfo & { models: string[] }> {
  const res = await apiFetch("/local-server", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  return res.json();
}

export async function clearLocalServer(): Promise<void> {
  await apiFetch("/local-server", { method: "DELETE" });
}

const CONFIG_CHANGED = "minimal-agent:config-changed";

/** Tell views showing GET /config facts (the composer's backends) to load
 *  them again. */
export function notifyConfigChanged(): void {
  window.dispatchEvent(new Event(CONFIG_CHANGED));
}

export function onConfigChanged(listener: () => void): () => void {
  window.addEventListener(CONFIG_CHANGED, listener);
  return () => window.removeEventListener(CONFIG_CHANGED, listener);
}
