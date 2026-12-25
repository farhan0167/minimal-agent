import type { ToolCallMessagePartStatus } from "@assistant-ui/react";
import type { FC } from "react";
import type { CallApproval } from "../../lib/thread";
import { CallApprovalContext } from "./approval";
import type { ToolStatus } from "./ToolCallCard";
import type { ToolRenderProps } from "./types";

// The backend reports tool failures as plain strings with a stable prefix
// rather than a structured flag — one prefix per exit in the dispatch
// pipeline (see minimal_agent tools/dispatcher.py _dispatch_inner).
const ERROR_RESULT_PREFIX =
  /^(error|invalid arguments|validation failed|permission error|permission denied|tool error):/;

function toToolStatus(
  status: ToolCallMessagePartStatus,
  result: unknown,
): ToolStatus {
  if (status.type === "running" || status.type === "requires-action") {
    return "running";
  }
  if (status.type === "incomplete") {
    return status.reason === "cancelled" ? "interrupted" : "error";
  }
  if (typeof result === "string" && ERROR_RESULT_PREFIX.test(result)) {
    return "error";
  }
  return "complete";
}

interface ToolCallProps {
  Renderer: FC<ToolRenderProps>;
  name: string;
  toolCallId: string;
  args: Record<string, unknown>;
  result: unknown;
  status: ToolCallMessagePartStatus;
  approval: CallApproval | undefined;
}

/**
 * One tool call through its renderer. A call that needed the user's
 * permission shows no result until it has run (the server's placeholder text
 * isn't one), and ToolCallCard's ApprovalBar shows where it stands.
 */
export function ToolCall({
  Renderer,
  name,
  toolCallId,
  args,
  result,
  status,
  approval,
}: ToolCallProps) {
  if (!approval) {
    return (
      <Renderer
        name={name}
        args={args}
        result={result}
        status={toToolStatus(status, result)}
      />
    );
  }
  const ran = approval.allowed === true && approval.done;
  const notRunStatus: ToolStatus = approval.allowed ? "running" : "complete";
  return (
    <CallApprovalContext.Provider value={{ ...approval, toolCallId }}>
      <Renderer
        name={name}
        args={args}
        result={ran ? result : undefined}
        status={ran ? toToolStatus(status, result) : notRunStatus}
      />
    </CallApprovalContext.Provider>
  );
}
