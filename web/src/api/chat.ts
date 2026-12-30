import { parseSSEStream } from "../lib/sse";
import type { SessionEvent, SessionState } from "../types/message";
import { apiFetch } from "./client";

export interface FileAttachment {
  data: string; // base64 data URI
  mime_type: string; // e.g. "image/png", "application/pdf"
  detail?: "auto" | "low" | "high";
}

/**
 * Reasoning effort levels, mirroring the backend's neutral ReasoningEffort set.
 * The value passes through to the provider verbatim.
 */
export type ReasoningEffort =
  | "none"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh";

export interface SendMessageRequest {
  message: string;
  attachments?: FileAttachment[];
  /** Thinking for the run this message starts; no-op unless the agent has a
   *  reasoning config. Ignored when the message joins a run already going. */
  reasoning?: boolean;
  effort?: ReasoningEffort;
  /** Together: switch the session to this model, from the run this message
   *  starts (or the next one, when it joins a run already going). The server
   *  answers 400 for a backend it has no key for. */
  backend?: string;
  model?: string;
}

/**
 * Queue a message for the session's agent. If the agent is working, it sees
 * the message once its current tool calls finish. The reply arrives on
 * watchSession(). Returns the queued item's id.
 */
export async function sendMessage(
  sessionId: string,
  req: SendMessageRequest,
): Promise<string> {
  const res = await apiFetch(`/sessions/${sessionId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
  const body: { item_id: string } = await res.json();
  return body.item_id;
}

/** The transcript, what's queued, whether the agent is running, and the
 *  event seq to watch from — read at one moment. */
export async function getSessionState(sessionId: string): Promise<SessionState> {
  const res = await apiFetch(`/sessions/${sessionId}/messages`);
  return res.json();
}

/**
 * Everything the session's agent does after event `after`, live. The stream
 * stays open until `signal` aborts or the connection drops.
 */
export async function* watchSession(
  sessionId: string,
  after: number,
  signal: AbortSignal,
): AsyncGenerator<SessionEvent> {
  const response = await apiFetch(
    `/sessions/${sessionId}/events?after=${after}`,
    { signal },
  );
  yield* parseSSEStream(response, signal);
}

/** End the current run. A reply being written is cut off; a running tool
 *  call finishes first. Queued messages stay queued. */
export async function stopSession(sessionId: string): Promise<void> {
  await apiFetch(`/sessions/${sessionId}/stop`, { method: "POST" });
}

/** Summarize the older part of the conversation, so the agent works from
 *  the summary instead. It runs once the current run ends; the result comes
 *  on watchSession() as compaction.started and compaction.done. */
export async function compactSession(sessionId: string): Promise<void> {
  await apiFetch(`/sessions/${sessionId}/compact`, { method: "POST" });
}

/** Take back a queued message, or a wait for an event, before the agent
 *  sees it. */
export async function cancelItem(sessionId: string, itemId: string): Promise<void> {
  await apiFetch(`/sessions/${sessionId}/items/${itemId}`, { method: "DELETE" });
}

/** Allow or deny a tool call waiting for the user's permission. If allowed,
 *  the server runs it; either way the agent then carries on. Throws an
 *  ApiError with status 404 if the call isn't waiting (already decided). */
export async function decideApproval(
  sessionId: string,
  toolCallId: string,
  allowed: boolean,
): Promise<void> {
  await apiFetch(`/sessions/${sessionId}/approvals/${toolCallId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allowed }),
  });
}
