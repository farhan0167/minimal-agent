import type { ThreadMessageLike } from "@assistant-ui/react";
import { parsePartialJsonObject } from "assistant-stream/utils";
import type { Approval, ChatState, Draft } from "./chat-state";
import {
  linkApprovals,
  readHarnessMessage,
  type ApprovalMessage,
} from "./harness";
import type { Message, ContentPart as ServerContentPart } from "../types/message";

/** How a tool call that needed the user's permission stands, for its card:
 *  `allowed` is null while it waits; `done` once its approval message is in
 *  the transcript (then an allowed call's result is the real one). The
 *  tool-call part carries it as its `artifact`. */
export interface CallApproval {
  description: string;
  allowed: boolean | null;
  done: boolean;
}

type TurnPart =
  | { type: "text"; text: string }
  | { type: "reasoning"; text: string }
  | { type: "image"; image: string }
  | {
      type: "tool-call";
      toolCallId: string;
      toolName: string;
      argsText: string;
      args: Record<string, unknown>;
      result?: unknown;
      artifact?: CallApproval;
    };

type ThreadContent = Exclude<ThreadMessageLike["content"], string>;

/**
 * Convert server content parts (the wire format) into assistant-ui thread
 * parts. The single source of truth for this mapping — used for typed
 * multimodal user messages and for the loop's image flushes inside a turn,
 * so the live and reload renderings of the same message can't drift apart.
 * Parts outside the typed union surface as a visible placeholder rather than
 * disappearing.
 */
function convertContentParts(
  content: ServerContentPart[],
): ({ type: "text"; text: string } | { type: "image"; image: string })[] {
  return content.map((part) => {
    switch (part.type) {
      case "text":
        return { type: "text" as const, text: part.text };
      case "image_url":
        return { type: "image" as const, image: part.image_url.url };
      default:
        return { type: "text" as const, text: "[unsupported content]" };
    }
  });
}

/**
 * Is the user-role message at `i` one the agent loop generated, rather than
 * one a person typed?
 *
 * The loop flushes non-text parts (images from an image/PDF read) as a user
 * message right after the tool batch, because a `tool` message can't carry
 * them. Those belong *inside* the assistant turn, not in a bubble of their
 * own. The multimodal-tool-results ordering guarantees
 * `assistant → tool → tool → user(parts)`, so a flush always directly follows
 * a `tool` message; a typed message never does.
 */
function isHarnessParts(messages: Message[], i: number): boolean {
  const msg = messages[i];
  const prev = messages[i - 1];
  return (
    msg.role === "user" &&
    Array.isArray(msg.content) &&
    !!prev &&
    prev.role === "tool"
  );
}

/**
 * Does the user-role message at `i` belong inside an agent turn? An image
 * flush does, and so does an approval message whose call is in the
 * transcript: its outcome shows in that call's card. Reminders,
 * notifications and other approval messages show on their own.
 */
function isInTurn(
  messages: Message[],
  i: number,
  linked: Map<string, ApprovalMessage>,
): boolean {
  const harness = readHarnessMessage(messages[i]);
  if (harness) return harness.kind === "approval" && linked.has(harness.toolCallId);
  return isHarnessParts(messages, i);
}

function callApproval(
  toolCallId: string,
  linked: Map<string, ApprovalMessage>,
  approvals: Approval[],
): CallApproval | undefined {
  const outcome = linked.get(toolCallId);
  if (outcome) {
    return { description: outcome.description, allowed: outcome.allowed, done: true };
  }
  const approval = approvals.find((a) => a.toolCallId === toolCallId);
  if (!approval) return undefined;
  return { description: approval.description, allowed: approval.allowed, done: false };
}

/**
 * Flatten one agent turn — the saved messages between two typed user
 * messages — into ordered assistant-ui parts.
 *
 * Order is message order: each assistant message contributes its reasoning,
 * then its tool calls, then its text; tool results attach to their call by
 * id; a harness flush contributes its parts where it sits in the sequence.
 */
function turnToParts(
  turn: Message[],
  linked: Map<string, ApprovalMessage>,
  approvals: Approval[],
): TurnPart[] {
  const toolResults = new Map<string, string>();
  for (const m of turn) {
    if (m.role === "tool" && m.tool_call_id) {
      toolResults.set(m.tool_call_id, (m.content as string) ?? "");
    }
  }

  const parts: TurnPart[] = [];
  for (const m of turn) {
    if (m.role === "user" && Array.isArray(m.content)) {
      const shown = readHarnessMessage(m)
        ? m.content.filter((part) => part.type !== "text")
        : m.content;
      parts.push(...convertContentParts(shown));
    }
    if (m.role !== "assistant") continue;

    if (m.reasoning) {
      parts.push({ type: "reasoning", text: m.reasoning });
    }
    for (const tc of m.tool_calls ?? []) {
      parts.push({
        type: "tool-call",
        toolCallId: tc.id,
        toolName: tc.name,
        argsText: JSON.stringify(tc.arguments),
        args: tc.arguments,
        result: linked.get(tc.id)?.result ?? toolResults.get(tc.id),
        artifact: callApproval(tc.id, linked, approvals),
      });
    }
    if (m.content) {
      parts.push({ type: "text", text: m.content as string });
    }
  }
  return parts;
}

/**
 * Convert the saved transcript to assistant-ui messages.
 *
 * Typed user messages become user bubbles; reminders, notifications,
 * summaries and approval messages without their call become system messages
 * (a harness line, its kind in `metadata.custom.harness`). A summary the
 * agent made mid-run splits that run into two turns, with the line between. Everything between them is
 * one agent turn, rendered as ONE assistant message whose parts sit in
 * message order (turnToParts). Ids come from transcript positions —
 * `msg-<i>` for a user message, `turn-<i>` for a turn starting at message
 * i — so they stay the same as the transcript grows and React keeps each
 * message mounted.
 */
function toThreadMessages(
  messages: Message[],
  approvals: Approval[],
): ThreadMessageLike[] {
  const result: ThreadMessageLike[] = [];
  const linked = linkApprovals(messages);

  let i = 0;
  while (i < messages.length) {
    const msg = messages[i];

    if (msg.role === "system") {
      i++;
      continue;
    }

    if (msg.role === "user" && !isInTurn(messages, i, linked)) {
      const harness = readHarnessMessage(msg);
      result.push(
        harness
          ? {
              id: `msg-${i}`,
              role: "system",
              content: [{ type: "text", text: harness.text }],
              metadata: {
                custom: {
                  harness: harness.kind,
                  ...(harness.kind === "compaction" && {
                    tokensBefore: harness.tokensBefore,
                  }),
                },
              },
            }
          : {
              id: `msg-${i}`,
              role: "user",
              content: Array.isArray(msg.content)
                ? convertContentParts(msg.content)
                : (msg.content ?? ""),
            },
      );
      i++;
      continue;
    }

    const start = i;
    while (
      i < messages.length &&
      (messages[i].role !== "user" || isInTurn(messages, i, linked))
    ) {
      i++;
    }
    const parts = turnToParts(messages.slice(start, i), linked, approvals);
    if (parts.length > 0) {
      result.push({
        id: `turn-${start}`,
        role: "assistant",
        content: parts as ThreadContent,
      });
    }
  }

  return result;
}

/**
 * Parts for what the model is writing now: reasoning, then tool calls with
 * best-effort parsed args (so renderers can preview, e.g. write_file content
 * filling in), then text — the order turnToParts gives them once saved, so
 * nothing jumps when the saved message replaces the draft. A tool call
 * without its id and name yet can't be routed to a renderer, so it waits.
 */
function draftParts(draft: Draft): TurnPart[] {
  const parts: TurnPart[] = [];
  if (draft.reasoning) {
    parts.push({ type: "reasoning", text: draft.reasoning });
  }
  for (const [, call] of Object.entries(draft.toolCalls).sort(
    ([a], [b]) => Number(a) - Number(b),
  )) {
    if (call.id === null || call.name === null) continue;
    parts.push({
      type: "tool-call",
      toolCallId: call.id,
      toolName: call.name,
      argsText: call.argsText,
      args: (parsePartialJsonObject(call.argsText) ?? {}) as Record<
        string,
        unknown
      >,
    });
  }
  if (draft.text) {
    parts.push({ type: "text", text: draft.text });
  }
  return parts;
}

/**
 * The whole thread the chat shows: the saved transcript, then the current
 * turn's draft and the last error, added to the turn they belong to.
 */
export function toThread(state: ChatState): ThreadMessageLike[] {
  const thread = toThreadMessages(state.messages, state.approvals);
  const extra: TurnPart[] = draftParts(state.draft);
  if (state.error) {
    extra.push({ type: "text", text: `**Error:** ${state.error}` });
  }
  if (!state.running && extra.length === 0) return thread;

  const status: ThreadMessageLike["status"] = state.running
    ? { type: "running" }
    : { type: "complete", reason: "stop" };
  const last = thread.at(-1);
  if (last?.role === "assistant") {
    const content = [...(last.content as ThreadContent), ...extra];
    return [
      ...thread.slice(0, -1),
      { ...last, content: content as ThreadContent, status },
    ];
  }
  return [
    ...thread,
    {
      id: `turn-${state.messages.length}`,
      role: "assistant",
      content: extra as ThreadContent,
      status,
    },
  ];
}

/** The display text of the first message a person typed, for session titles. */
export function firstUserText(messages: Message[]): string | null {
  const first = messages.find((m) => m.role === "user" && !readHarnessMessage(m));
  if (!first) return null;
  if (typeof first.content === "string") return first.content;
  if (Array.isArray(first.content)) {
    const text = first.content
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join(" ");
    return text || null;
  }
  return null;
}
