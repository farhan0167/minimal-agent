import type { Usage } from "./session";

export interface ToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
}

/** A text segment in a multimodal message. */
export interface TextContentPart {
  type: "text";
  text: string;
}

/** An image segment in a multimodal message. */
export interface ImageContentPart {
  type: "image_url";
  image_url: { url: string; detail?: "auto" | "low" | "high" };
}

export type ContentPart = TextContentPart | ImageContentPart;

/** Why a session was compacted: its last prompt reached the agent's
 *  threshold, a call was too long for the model, or a person asked. */
export type CompactionReason = "threshold" | "overflow" | "manual";

/** Set on a summary: the messages before `through` were compacted into it,
 *  and the agent now works from it in their place. */
export interface Compaction {
  through: number;
  /** How big the prompt was, in tokens, when the session was compacted. */
  tokens_before: number;
  reason: CompactionReason;
}

export interface Message {
  role: "system" | "user" | "assistant" | "tool";
  content: string | ContentPart[] | null;
  tool_call_id?: string | null;
  tool_calls?: ToolCall[] | null;
  /** Provider "thinking" trace, when the agent was configured for reasoning. */
  reasoning?: string | null;
  compaction?: Compaction | null;
}

/**
 * A fragment of an in-flight tool call, streamed while the model is still
 * generating it. Fragments are keyed by `index`: the first one carries `id`
 * and `name`, later ones carry `arguments` as incremental JSON string chunks
 * to concatenate. The committed `assistant` event that follows is
 * authoritative and replaces whatever was accumulated.
 */
export interface ToolCallDelta {
  index: number;
  id?: string;
  name?: string;
  arguments?: string;
}

export type InboxKind =
  | "user"
  | "reminder"
  | "notification"
  | "approval"
  | "compact";

/** Marks an item a session keeps one of: "sleep" is the agent's wake-up. */
export type WakeupSlot = "sleep";

/** The user's answer to a tool call waiting for their permission. */
export interface Decision {
  tool_call_id: string;
  allowed: boolean;
}

/** Something waiting for the agent: a queued message, notification or
 *  reminder, a wait for an event (`event` set, with `event_key` saying
 *  which one if the event has a key), or a decision the server
 *  hasn't applied yet (`kind: "approval"`). */
export interface PendingItem {
  id: string;
  kind: InboxKind;
  content: string | ContentPart[];
  run_at: string | null;
  created_at: string;
  slot: WakeupSlot | null;
  event: string | null;
  event_key: string | null;
  decision: Decision | null;
}

/** A tool call that waits, unrun, for the user to allow or deny it. */
export interface AwaitingApproval {
  tool_call_id: string;
  /** What the call will do, for the user, e.g. "Run shell command: rm -rf build". */
  description: string;
}

/** GET /sessions/{id}/messages */
export interface SessionState {
  messages: Message[];
  pending: PendingItem[];
  /** Oldest first. A call stays here until it is decided. */
  awaiting_approval: AwaitingApproval[];
  running: boolean;
  /** Pass as `after` to the events stream to get what happens from here on. */
  seq: number;
}

export type RunEndStatus =
  | "completed"
  | "max_turns"
  | "abandoned"
  | "stopped"
  | "suspended"
  | "error";

type EventOf<T extends string, D> = {
  seq: number;
  type: T;
  run_id: string | null;
  data: D;
};

/** One event from GET /sessions/{id}/events. */
export type SessionEvent =
  | EventOf<
      "item.queued",
      {
        item_id: string;
        kind: InboxKind;
        content: string | ContentPart[];
        run_at: string | null;
        slot: WakeupSlot | null;
        event: string | null;
        event_key: string | null;
        decision: Decision | null;
      }
    >
  | EventOf<"item.cancelled", { item_id: string }>
  | EventOf<"item.delivered", { item_id: string; kind: InboxKind; message: Message }>
  | EventOf<"item.failed", { item_ids: string[]; error: string }>
  | EventOf<"run.started", { item_ids: string[] }>
  | EventOf<"delta", { text: string }>
  | EventOf<"reasoning", { text: string }>
  | EventOf<"tool_call_delta", { tool_calls: ToolCallDelta[] }>
  | EventOf<"assistant", { message: Message }>
  | EventOf<"tool_result", { message: Message }>
  /**
   * Non-text parts (images from an image/PDF read) that the agent loop flushes
   * after a tool batch. Harness-generated, not user-typed, despite the
   * user role it carries.
   */
  | EventOf<"user_parts", { message: Message }>
  | EventOf<"approval.requested", AwaitingApproval>
  /** A compaction asked for with POST /compact has begun. */
  | EventOf<"compaction.started", Record<string, never>>
  /**
   * A compaction ended: `message` is the summary now in the transcript, or
   * it was `skipped` (nothing old enough), or it failed with `error`. One
   * the agent did by itself at its threshold comes without a started event.
   */
  | EventOf<
      "compaction.done",
      { message?: Message; skipped?: true; error?: string }
    >
  | EventOf<"run.ended", { status: RunEndStatus; usage: Usage; error?: string }>;
