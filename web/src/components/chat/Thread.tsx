import { AuiIf, ThreadPrimitive } from "@assistant-ui/react";
import { ArrowDownIcon } from "lucide-react";
import type { ModelChoice, ReasoningState } from "../../hooks/use-chat-runtime";
import type { Compacting, EventWait, Wakeup } from "../../lib/chat-state";
import { Button } from "../ui/Button";
import { Text } from "../ui/Text";
import { AssistantMessage } from "./AssistantMessage";
import { HarnessMessage } from "./HarnessMessage";
import { UserMessage } from "./UserMessage";
import { Composer } from "./Composer";

interface ThreadProps {
  /** Per-turn reasoning knobs, owned by ChatPanel, rendered in the composer. */
  reasoning: ReasoningState;
  onReasoningChange: (next: ReasoningState) => void;
  /** The session's model, owned by ChatPanel, rendered in the composer. */
  model: ModelChoice | null;
  backends: string[];
  onModelChange: (next: ModelChoice) => void;
  /** The agent's booked wake-up, shown in the composer with a Cancel. */
  wakeup: Wakeup | null;
  onCancelWakeup: () => void;
  /** The events the agent waits for, each shown with a Cancel. */
  waits: EventWait[];
  onCancelWait: (itemId: string) => void;
  /** A compaction asked for and not done yet, shown in the composer. */
  compacting: Compacting;
  /** Ask for a compaction; null when the agent's sessions don't compact. */
  onCompact: (() => void) | null;
}

/**
 * The chat shell: scrollable viewport, message list, and the sticky composer
 * footer, built directly on ThreadPrimitive. Auto-scroll, scroll-to-bottom
 * state, and footer height tracking all come from the primitives; this file
 * owns only the column layout (one centered 50rem column, the same width for
 * messages and composer).
 */
export function Thread({
  reasoning,
  onReasoningChange,
  model,
  backends,
  onModelChange,
  wakeup,
  onCancelWakeup,
  waits,
  onCancelWait,
  compacting,
  onCompact,
}: ThreadProps) {
  return (
    <ThreadPrimitive.Root className="chat-thread flex h-full flex-col bg-app-bg">
      <ThreadPrimitive.Viewport className="flex flex-1 flex-col overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[50rem] flex-1 flex-col px-4 pt-8">
          <AuiIf condition={(s) => s.thread.isEmpty}>
            <div className="flex flex-1 items-center justify-center">
              <Text variant="prose" muted className="text-xl">
                How can I help you today?
              </Text>
            </div>
          </AuiIf>
          <ThreadPrimitive.Messages>
            {({ message }) =>
              message.role === "user" ? (
                <UserMessage />
              ) : message.role === "system" ? (
                <HarnessMessage />
              ) : (
                <AssistantMessage />
              )
            }
          </ThreadPrimitive.Messages>
        </div>
        <ThreadPrimitive.ViewportFooter className="sticky bottom-0 mx-auto w-full max-w-[50rem] bg-app-bg px-4 pb-5 pt-2">
          <div className="relative">
            <ThreadPrimitive.ScrollToBottom asChild>
              <Button
                variant="icon"
                aria-label="Scroll to bottom"
                className="absolute -top-10 left-1/2 -translate-x-1/2 rounded-full border border-app-border bg-app-surface p-2 disabled:hidden"
              >
                <ArrowDownIcon className="w-4 h-4" />
              </Button>
            </ThreadPrimitive.ScrollToBottom>
            <Composer
              reasoning={reasoning}
              onReasoningChange={onReasoningChange}
              model={model}
              backends={backends}
              onModelChange={onModelChange}
              wakeup={wakeup}
              onCancelWakeup={onCancelWakeup}
              waits={waits}
              onCancelWait={onCancelWait}
              compacting={compacting}
              onCompact={onCompact}
            />
          </div>
        </ThreadPrimitive.ViewportFooter>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  );
}
