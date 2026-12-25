import { createContext } from "react";
import type { CallApproval } from "../../lib/thread";

/** Allows or denies a tool call waiting for the user's permission. ChatPanel
 *  provides the session's. */
export const DecideApprovalContext = createContext<
  (toolCallId: string, allowed: boolean) => void
>(() => {});

/** The approval of the tool call a card shows, when it needed one. Set per
 *  call by buildToolUIs, read by ToolCallCard's ApprovalBar. */
export const CallApprovalContext = createContext<
  (CallApproval & { toolCallId: string }) | null
>(null);
