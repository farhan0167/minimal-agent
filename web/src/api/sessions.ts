import type {
  CreateSessionRequest,
  Session,
  SessionListResponse,
} from "../types/session";
import { stopSession } from "./chat";
import { ApiError, apiFetch } from "./client";

const DELETE_RETRY_MS = 500;
const DELETE_TIMEOUT_MS = 60_000;

export async function createSession(
  req: CreateSessionRequest,
): Promise<Session> {
  const res = await apiFetch("/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  return res.json();
}

export async function listSessions(): Promise<Session[]> {
  const res = await apiFetch("/sessions");
  const data: SessionListResponse = await res.json();
  return data.sessions;
}

export async function getSession(sessionId: string): Promise<Session> {
  const res = await apiFetch(`/sessions/${sessionId}`);
  return res.json();
}

/**
 * Delete a session. The server refuses (409) while its agent is running, so
 * this stops the agent and retries until the run has ended.
 */
export async function deleteSession(sessionId: string): Promise<void> {
  const deadline = Date.now() + DELETE_TIMEOUT_MS;
  let stopped = false;
  while (true) {
    try {
      await apiFetch(`/sessions/${sessionId}`, { method: "DELETE" });
      return;
    } catch (err) {
      const running = err instanceof ApiError && err.status === 409;
      if (!running || Date.now() > deadline) throw err;
    }
    if (!stopped) {
      await stopSession(sessionId);
      stopped = true;
    }
    await new Promise((resolve) => setTimeout(resolve, DELETE_RETRY_MS));
  }
}
