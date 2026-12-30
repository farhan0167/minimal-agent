import type { Message } from "../types/message";

/** The message the server adds once the user decides a call that waited for
 *  their permission. `result` is the call's real result when it was allowed. */
export interface ApprovalMessage {
  kind: "approval";
  toolCallId: string;
  allowed: boolean;
  description: string;
  result: string | null;
  text: string;
}

/** A summary the earlier messages were compacted into. `text` is the
 *  summary itself, without its tags and opening line. */
export interface CompactionMessage {
  kind: "compaction";
  tokensBefore: number;
  text: string;
}

/** A user-role message the server wrote, not a person: a reminder, a
 *  notification, the outcome of an approval, or a summary. `text` is
 *  without the tags. */
export type HarnessMessage =
  | { kind: "reminder" | "notification"; text: string }
  | ApprovalMessage
  | CompactionMessage;

export type HarnessKind = HarnessMessage["kind"];

const TAGGED = /^<(reminder|notification)>\n?([\s\S]*?)\n?<\/\1>$/;
const APPROVAL = /^<approval tool_call_id="([^"]+)">\n?([\s\S]*?)\n?<\/approval>$/;
const APPROVED = /^The user approved "([\s\S]*?)"\.(?: Result:\n([\s\S]*))?/;
const DENIED = /^The user denied "([\s\S]*?)"\./;
const SUMMARY = /^<conversation-summary>\n?[^\n]*\n*([\s\S]*?)\n?<\/conversation-summary>$/;

/** The message as a harness message, or null if a person typed it. */
export function readHarnessMessage(message: Message): HarnessMessage | null {
  if (message.role !== "user") return null;
  const text = Array.isArray(message.content)
    ? (message.content.find((part) => part.type === "text")?.text ?? "")
    : (message.content ?? "");
  if (message.compaction) {
    return {
      kind: "compaction",
      tokensBefore: message.compaction.tokens_before,
      text: SUMMARY.exec(text)?.[1] ?? text,
    };
  }
  if (!text.startsWith("<")) return null;

  const tagged = TAGGED.exec(text);
  if (tagged) {
    return { kind: tagged[1] as "reminder" | "notification", text: tagged[2] };
  }
  const approval = APPROVAL.exec(text);
  if (!approval) return null;
  const [, toolCallId, body] = approval;
  const approved = APPROVED.exec(body);
  const denied = DENIED.exec(body);
  return {
    kind: "approval",
    toolCallId,
    allowed: approved !== null,
    description: approved?.[1] ?? denied?.[1] ?? "",
    result: approved?.[2] ?? null,
    text: body,
  };
}

/** Each approval message in the transcript whose tool call is there too, by
 *  that call's id. The rest have no card to show them in. */
export function linkApprovals(messages: Message[]): Map<string, ApprovalMessage> {
  const callIds = new Set(
    messages.flatMap((m) => (m.tool_calls ?? []).map((call) => call.id)),
  );
  const linked = new Map<string, ApprovalMessage>();
  for (const message of messages) {
    const harness = readHarnessMessage(message);
    if (harness?.kind === "approval" && callIds.has(harness.toolCallId)) {
      linked.set(harness.toolCallId, harness);
    }
  }
  return linked;
}
