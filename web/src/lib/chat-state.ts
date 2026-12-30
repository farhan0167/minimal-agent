import type {
  ContentPart,
  Message,
  PendingItem,
  SessionEvent,
  SessionState,
} from "../types/message";

/** A tool call the model is still writing. The first fragment brings id and
 *  name; argsText grows as argument fragments arrive. */
export interface ToolCallDraft {
  id: string | null;
  name: string | null;
  argsText: string;
}

/** What the model is writing right now. Not saved yet: the `assistant` event
 *  that follows carries the saved message and the draft is dropped. */
export interface Draft {
  text: string;
  reasoning: string;
  toolCalls: Record<number, ToolCallDraft>;
}

/** A message a person sent that the agent hasn't seen yet. */
export interface QueuedMessage {
  id: string;
  prompt: string;
}

/** The wake-up the agent booked with its sleep tool. When it is due, the
 *  agent runs again and gets the note back. */
export interface Wakeup {
  id: string;
  at: string;
  note: string;
}

/** A wait the agent booked with wait_for. It carries on when the host
 *  publishes the event with this key (null: without one), or at `until` if
 *  that is set. */
export interface EventWait {
  id: string;
  event: string;
  key: string | null;
  until: string | null;
}

/** A tool call that waited for the user's permission. `allowed` is null
 *  while it waits; once decided it stays here, and the approval message in
 *  the transcript (lib/harness.ts) then has the outcome. */
export interface Approval {
  toolCallId: string;
  description: string;
  allowed: boolean | null;
}

/** A compaction asked for with POST /compact: "queued" until the server
 *  starts it (after the current run), then "running". "skipped" when there
 *  was nothing old enough to summarize, until the next run or request. */
export type Compacting = "queued" | "running" | "skipped" | null;

export interface ChatState {
  /** The saved transcript, in the server's order. */
  messages: Message[];
  queue: QueuedMessage[];
  wakeup: Wakeup | null;
  waits: EventWait[];
  approvals: Approval[];
  running: boolean;
  compacting: Compacting;
  draft: Draft;
  /** Why the last run or send failed, until the next run starts. */
  error: string | null;
}

export type ChatAction =
  | { type: "loaded"; state: SessionState }
  | { type: "event"; event: SessionEvent }
  | { type: "compact_requested" }
  | { type: "send_failed"; error: string }
  | { type: "approval_decided"; toolCallId: string; allowed: boolean }
  | { type: "approval_failed"; toolCallId: string; error: string };

const EMPTY_DRAFT: Draft = { text: "", reasoning: "", toolCalls: {} };

export const INITIAL_CHAT_STATE: ChatState = {
  messages: [],
  queue: [],
  wakeup: null,
  waits: [],
  approvals: [],
  running: false,
  compacting: null,
  draft: EMPTY_DRAFT,
  error: null,
};

/**
 * Fold the session's events into what the chat shows. "loaded" replaces
 * everything with a fresh GET /messages; events after its seq then apply
 * on top, so the state always matches the server's.
 */
export function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case "loaded":
      return {
        messages: action.state.messages,
        queue: action.state.pending
          .filter((item) => item.kind === "user")
          .map((item) => ({ id: item.id, prompt: promptText(item.content) })),
        wakeup: findWakeup(action.state.pending),
        waits: action.state.pending.flatMap((item) =>
          item.event
            ? [
                {
                  id: item.id,
                  event: item.event,
                  key: item.event_key,
                  until: item.run_at,
                },
              ]
            : [],
        ),
        approvals: [
          ...action.state.awaiting_approval.map((call) => ({
            toolCallId: call.tool_call_id,
            description: call.description,
            allowed: null,
          })),
          ...action.state.pending.flatMap((item) =>
            item.decision
              ? [
                  {
                    toolCallId: item.decision.tool_call_id,
                    description: "",
                    allowed: item.decision.allowed,
                  },
                ]
              : [],
          ),
        ],
        running: action.state.running,
        compacting: action.state.pending.some((item) => item.kind === "compact")
          ? "queued"
          : null,
        draft: EMPTY_DRAFT,
        error: null,
      };
    case "compact_requested":
      return {
        ...state,
        compacting: state.compacting === "running" ? "running" : "queued",
        error: null,
      };
    case "send_failed":
      return { ...state, error: action.error };
    case "approval_decided":
      return {
        ...state,
        approvals: withDecision(state.approvals, action.toolCallId, action.allowed),
      };
    case "approval_failed":
      return {
        ...state,
        approvals: withDecision(state.approvals, action.toolCallId, null),
        error: action.error,
      };
    case "event":
      return applyEvent(state, action.event);
  }
}

function applyEvent(state: ChatState, event: SessionEvent): ChatState {
  switch (event.type) {
    case "item.queued": {
      const { item_id, kind, content, run_at, slot, decision } = event.data;
      const { event: eventName, event_key: key } = event.data;
      if (kind === "compact") {
        return {
          ...state,
          compacting: state.compacting === "running" ? "running" : "queued",
        };
      }
      if (decision) {
        return {
          ...state,
          approvals: withDecision(
            state.approvals,
            decision.tool_call_id,
            decision.allowed,
          ),
        };
      }
      if (eventName) {
        const others = state.waits.filter(
          (wait) =>
            !(wait.event === eventName && wait.key === key) && wait.id !== item_id,
        );
        return {
          ...state,
          waits: [...others, { id: item_id, event: eventName, key, until: run_at }],
        };
      }
      if (state.waits.some((wait) => wait.id === item_id)) {
        return { ...state, waits: without(state.waits, [item_id]) };
      }
      if (slot === "sleep" && run_at && typeof content === "string") {
        return { ...state, wakeup: { id: item_id, at: run_at, note: content } };
      }
      if (kind !== "user" || state.queue.some((q) => q.id === item_id)) {
        return state;
      }
      return {
        ...state,
        queue: [...state.queue, { id: item_id, prompt: promptText(content) }],
      };
    }
    case "item.cancelled":
      return {
        ...state,
        queue: without(state.queue, [event.data.item_id]),
        wakeup: unlessGone(state.wakeup, [event.data.item_id]),
        waits: without(state.waits, [event.data.item_id]),
      };
    case "item.failed":
      return {
        ...state,
        queue: without(state.queue, event.data.item_ids),
        wakeup: unlessGone(state.wakeup, event.data.item_ids),
        waits: without(state.waits, event.data.item_ids),
        compacting: null,
        error: event.data.error,
      };
    case "item.delivered":
      return {
        ...state,
        queue: without(state.queue, [event.data.item_id]),
        wakeup: unlessGone(state.wakeup, [event.data.item_id]),
        waits: without(state.waits, [event.data.item_id]),
        messages: [...state.messages, event.data.message],
      };
    case "approval.requested": {
      const { tool_call_id, description } = event.data;
      if (state.approvals.some((a) => a.toolCallId === tool_call_id)) return state;
      return {
        ...state,
        approvals: [
          ...state.approvals,
          { toolCallId: tool_call_id, description, allowed: null },
        ],
      };
    }
    case "compaction.started":
      return { ...state, compacting: "running" };
    case "compaction.done": {
      const { message, skipped, error } = event.data;
      return {
        ...state,
        compacting: skipped ? "skipped" : null,
        messages: message ? [...state.messages, message] : state.messages,
        error: error ? `Couldn't compact the conversation: ${error}` : state.error,
      };
    }
    case "run.started":
      return {
        ...state,
        running: true,
        compacting: state.compacting === "skipped" ? null : state.compacting,
        draft: EMPTY_DRAFT,
        error: null,
      };
    case "reasoning":
      return {
        ...state,
        draft: {
          ...state.draft,
          reasoning: state.draft.reasoning + event.data.text,
        },
      };
    case "delta":
      return {
        ...state,
        draft: { ...state.draft, text: state.draft.text + event.data.text },
      };
    case "tool_call_delta": {
      const toolCalls = { ...state.draft.toolCalls };
      for (const fragment of event.data.tool_calls) {
        const call = toolCalls[fragment.index] ?? {
          id: null,
          name: null,
          argsText: "",
        };
        toolCalls[fragment.index] = {
          id: fragment.id ?? call.id,
          name: fragment.name ?? call.name,
          argsText: call.argsText + (fragment.arguments ?? ""),
        };
      }
      return { ...state, draft: { ...state.draft, toolCalls } };
    }
    case "assistant":
      return {
        ...state,
        messages: [...state.messages, event.data.message],
        draft: EMPTY_DRAFT,
      };
    case "tool_result":
    case "user_parts":
      return { ...state, messages: [...state.messages, event.data.message] };
    case "run.ended":
      return {
        ...state,
        running: false,
        draft: EMPTY_DRAFT,
        error: event.data.error ?? null,
      };
    default:
      return state;
  }
}

function without<T extends { id: string }>(items: T[], ids: string[]): T[] {
  return items.filter((item) => !ids.includes(item.id));
}

function withDecision(
  approvals: Approval[],
  toolCallId: string,
  allowed: boolean | null,
): Approval[] {
  if (!approvals.some((a) => a.toolCallId === toolCallId)) {
    return [...approvals, { toolCallId, description: "", allowed }];
  }
  return approvals.map((a) => (a.toolCallId === toolCallId ? { ...a, allowed } : a));
}

function unlessGone(wakeup: Wakeup | null, ids: string[]): Wakeup | null {
  return wakeup && ids.includes(wakeup.id) ? null : wakeup;
}

function findWakeup(pending: PendingItem[]): Wakeup | null {
  const item = pending.find((p) => p.slot === "sleep");
  if (!item?.run_at || typeof item.content !== "string") return null;
  return { id: item.id, at: item.run_at, note: item.content };
}

function promptText(content: string | ContentPart[]): string {
  if (typeof content === "string") return content;
  const texts = content.flatMap((part) => (part.type === "text" ? [part.text] : []));
  const attached = content.length - texts.length;
  const text = texts.join(" ");
  return attached > 0 ? `${text} [+${attached} attached]` : text;
}
