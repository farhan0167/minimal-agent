import {
  AuiIf,
  ComposerPrimitive,
  QueueItemPrimitive,
} from "@assistant-ui/react";
import {
  ArrowUpIcon,
  FoldVerticalIcon,
  PaperclipIcon,
  SquareIcon,
  XIcon,
} from "lucide-react";
import type { ModelChoice, ReasoningState } from "../../hooks/use-chat-runtime";
import type { Compacting, EventWait, Wakeup } from "../../lib/chat-state";
import { Button } from "../ui/Button";
import { Text } from "../ui/Text";
import { AttachmentImage } from "./AttachmentImage";
import { AttachmentChip } from "./AttachmentChip";
import { ModelControls } from "./ModelControls";
import { ReasoningControls } from "./ReasoningControls";

/**
 * Pending-attachment preview in the composer: images as real thumbnails,
 * everything else (PDFs) as the generic chip.
 */
function ComposerAttachment() {
  return (
    <AttachmentImage
      Fallback={AttachmentChip}
      className="rounded-ctl"
      maxHeight="8rem"
    />
  );
}

/** A message sent mid-run that the agent hasn't seen yet. It reaches the
 *  agent after its current tool calls; × takes it back before then. */
function QueuedMessage() {
  return (
    <div className="flex items-center gap-2">
      <Text variant="caption">Queued</Text>
      <Text variant="caption" className="min-w-0 flex-1 truncate">
        <QueueItemPrimitive.Text />
      </Text>
      <QueueItemPrimitive.Remove asChild>
        <Button variant="icon" size="sm" aria-label="Cancel queued message">
          <XIcon className="w-3.5 h-3.5" />
        </Button>
      </QueueItemPrimitive.Remove>
    </div>
  );
}

/** The wake-up the agent booked with its sleep tool. When it is due the
 *  agent carries on by itself; Cancel means it won't. */
function SleepingUntil({
  wakeup,
  onCancel,
}: {
  wakeup: Wakeup;
  onCancel: () => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <Text variant="caption">Sleeping until {formatWakeTime(wakeup.at)}</Text>
      <Text
        variant="caption"
        muted
        className="min-w-0 flex-1 truncate"
        title={wakeup.note}
      >
        {wakeup.note}
      </Text>
      <Button variant="ghost" size="sm" onClick={onCancel}>
        Cancel
      </Button>
    </div>
  );
}

/** A wait the agent booked with wait_for. When the event comes (or the time
 *  limit passes) the agent carries on; Cancel means it won't. */
function WaitingForEvent({
  wait,
  onCancel,
}: {
  wait: EventWait;
  onCancel: () => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <Text variant="caption" className="min-w-0 flex-1 truncate">
        Waiting for {wait.event}
        {wait.key && ` (${wait.key})`}
        {wait.until && ` until ${formatWakeTime(wait.until)}`}
      </Text>
      <Button variant="ghost" size="sm" onClick={onCancel}>
        Cancel
      </Button>
    </div>
  );
}

const COMPACTING_TEXT: Record<Exclude<Compacting, null>, string> = {
  queued: "Compacting once the agent finishes this run",
  running: "Compacting the conversation…",
  skipped: "Nothing to compact yet: the conversation since the last summary is still short",
};

/** A compaction asked for with the Compact button: waiting for the current
 *  run to end, running, or skipped. The summary shows in the thread when
 *  done. */
function CompactingStatus({
  compacting,
}: {
  compacting: Exclude<Compacting, null>;
}) {
  return <Text variant="caption">{COMPACTING_TEXT[compacting]}</Text>;
}

function formatWakeTime(iso: string): string {
  const at = new Date(iso);
  const today = at.toDateString() === new Date().toDateString();
  return at.toLocaleString(
    undefined,
    today ? { timeStyle: "short" } : { dateStyle: "medium", timeStyle: "short" },
  );
}

interface ComposerProps {
  reasoning: ReasoningState;
  onReasoningChange: (next: ReasoningState) => void;
  /** null until the session and server config have loaded. */
  model: ModelChoice | null;
  backends: string[];
  onModelChange: (next: ModelChoice) => void;
  wakeup: Wakeup | null;
  onCancelWakeup: () => void;
  waits: EventWait[];
  onCancelWait: (itemId: string) => void;
  compacting: Compacting;
  /** null when the agent's sessions don't compact: no Compact button. */
  onCompact: (() => void) | null;
}

/**
 * The thread composer — the floating input at the bottom of the chat.
 *
 * Built on ComposerPrimitive (form submission, Enter-to-send, focus
 * management, paste-to-attach all come from the primitive); this file owns
 * only the layout: wake-up, waits, a compaction and queued messages →
 * attachments strip → input → attach + compact + reasoning and model
 * controls / stop + send. Sending works
 * mid-run too: the message queues and the agent sees it at its next step.
 * The frame's look is `.chat-composer` in index.css.
 */
export function Composer({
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
}: ComposerProps) {
  return (
    <ComposerPrimitive.Root className="chat-composer flex flex-col">
      <div className="flex flex-col gap-1 px-4 pt-3 empty:hidden">
        {wakeup && <SleepingUntil wakeup={wakeup} onCancel={onCancelWakeup} />}
        {waits.map((wait) => (
          <WaitingForEvent
            key={wait.id}
            wait={wait}
            onCancel={() => onCancelWait(wait.id)}
          />
        ))}
        {compacting && <CompactingStatus compacting={compacting} />}
        <ComposerPrimitive.Queue>{() => <QueuedMessage />}</ComposerPrimitive.Queue>
      </div>
      {/* align-items:end so mixed-height items (image thumbnails vs. file
          chips) sit on a common baseline; flex-wrap so multiple uploads
          don't overflow the row. Collapses entirely when empty. */}
      <div className="flex flex-wrap items-end gap-2 px-4 pt-3 empty:hidden">
        <ComposerPrimitive.Attachments>
          {() => <ComposerAttachment />}
        </ComposerPrimitive.Attachments>
      </div>
      <ComposerPrimitive.Input
        autoFocus
        rows={1}
        placeholder="Send a message..."
        className="w-full resize-none bg-transparent outline-none text-base px-6 pt-5 pb-2 placeholder:text-app-fg-muted"
      />
      <div className="flex items-center px-2.5 pb-2.5 pt-1">
        <ComposerPrimitive.AddAttachment asChild>
          <Button variant="icon" aria-label="Attach a file">
            <PaperclipIcon className="w-4 h-4" />
          </Button>
        </ComposerPrimitive.AddAttachment>
        {onCompact && (
          <Button
            variant="icon"
            aria-label="Compact the conversation"
            title="Compact: summarize the conversation so far"
            disabled={compacting === "queued" || compacting === "running"}
            onClick={onCompact}
          >
            <FoldVerticalIcon className="w-4 h-4" />
          </Button>
        )}
        <div className="ml-2">
          <ReasoningControls value={reasoning} onChange={onReasoningChange} />
        </div>
        {model && (
          <div className="ml-3">
            <ModelControls
              value={model}
              backends={backends}
              onChange={onModelChange}
            />
          </div>
        )}
        <div className="flex-1" />
        <div className="flex items-center gap-2">
          <AuiIf condition={(s) => s.thread.isRunning}>
            <ComposerPrimitive.Cancel asChild>
              <Button variant="primary" size="icon" aria-label="Stop the agent">
                <SquareIcon className="w-3.5 h-3.5 fill-current" />
              </Button>
            </ComposerPrimitive.Cancel>
          </AuiIf>
          {/* No type="submit": the action button sends via onClick, and the
              form's own submit handler would send a second time. */}
          <ComposerPrimitive.Send asChild>
            <Button variant="primary" size="icon" aria-label="Send message">
              <ArrowUpIcon className="w-4 h-4" />
            </Button>
          </ComposerPrimitive.Send>
        </div>
      </div>
    </ComposerPrimitive.Root>
  );
}
