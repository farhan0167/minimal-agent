import { apiFetch } from "./client";

/** One server in the standard mcpServers format: a command to run, or a
 *  URL. String values may reference environment variables as ${VAR}. */
export interface MCPServerEntry {
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  require_permission?: boolean;
}

export interface MCPServerStatus {
  name: string;
  transport: "stdio" | "http";
  /** The command line it runs, or its URL. */
  target: string;
  connected: boolean;
  error: string | null;
  tools: string[];
  /** Its tools no agent got, because the agent has its own tool of that name. */
  left_out: string[];
}

export interface MCPServerList {
  /** False when the server was installed without the mcp extra. */
  available: boolean;
  servers: MCPServerStatus[];
}

export async function listMCPServers(): Promise<MCPServerList> {
  const res = await apiFetch("/mcp-servers");
  return res.json();
}

/** Connect, then save (adding it, or replacing the one of that name).
 *  ApiError 400 with the reason if it doesn't connect. */
export async function saveMCPServer(
  name: string,
  entry: MCPServerEntry,
): Promise<MCPServerStatus> {
  const res = await apiFetch(`/mcp-servers/${encodeURIComponent(name)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(entry),
  });
  return res.json();
}

export async function removeMCPServer(name: string): Promise<void> {
  await apiFetch(`/mcp-servers/${encodeURIComponent(name)}`, { method: "DELETE" });
}

export async function reconnectMCPServer(name: string): Promise<MCPServerStatus> {
  const res = await apiFetch(`/mcp-servers/${encodeURIComponent(name)}/reconnect`, {
    method: "POST",
  });
  return res.json();
}
