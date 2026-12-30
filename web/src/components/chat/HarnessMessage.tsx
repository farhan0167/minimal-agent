import { useState } from "react";
import { MessagePrimitive, useAuiState } from "@assistant-ui/react";
import {
  AlarmClockIcon,
  BellIcon,
  FoldVerticalIcon,
  ShieldCheckIcon,
} from "lucide-react";
import { formatTokens } from "../../lib/format";
import type { HarnessKind } from "../../lib/harness";
import { Button } from "../ui/Button";
import { Text } from "../ui/Text";

const LABELS: Record<HarnessKind, string> = {
  reminder: "Reminder",
  notification: "Notification",
  approval: "Approval",
  compaction: "Compacted",
};

const ICONS: Record<HarnessKind, typeof BellIcon> = {
  reminder: AlarmClockIcon,
  notification: BellIcon,
  approval: ShieldCheckIcon,
  compaction: FoldVerticalIcon,
};

const CLAMPED_LENGTH = 200;

/**
 * A message the server wrote rather than a person — a reminder, a
 * notification, an approval with no card to show it in, a summary — as one
 * quiet line between turns (a system message; lib/thread.ts). Long text is
 * clamped to two lines, with "Show more". A summary shows only that the
 * conversation was compacted, with "Show summary".
 */
export function HarnessMessage() {
  const kind = useAuiState((s) => s.message.metadata.custom.harness) as HarnessKind;
  const text = useAuiState((s) => {
    const part = s.message.content[0];
    return part?.type === "text" ? part.text : "";
  });
  const tokensBefore = useAuiState(
    (s) => s.message.metadata.custom.tokensBefore,
  ) as number | undefined;
  const [expanded, setExpanded] = useState(false);
  const Icon = ICONS[kind] ?? BellIcon;

  if (kind === "compaction") {
    return (
      <MessagePrimitive.Root className="flex w-full items-start gap-2 py-2">
        <Text variant="caption" muted as="div" className="mt-0.5 shrink-0">
          <Icon aria-hidden className="h-3.5 w-3.5" />
        </Text>
        <div className="min-w-0 flex-1">
          <Text variant="caption" as="p">
            <Text variant="label" muted>
              {LABELS.compaction}:
            </Text>{" "}
            Earlier messages were summarized
            {tokensBefore ? ` at ${formatTokens(tokensBefore)} tokens` : ""}. The
            agent works from the summary and the latest messages.
          </Text>
          {expanded && (
            <Text
              variant="caption"
              as="p"
              className="mt-1 whitespace-pre-wrap break-words"
            >
              {text}
            </Text>
          )}
          <Button
            variant="ghost"
            size="sm"
            className="-ml-3 mt-0.5"
            onClick={() => setExpanded((open) => !open)}
          >
            {expanded ? "Hide summary" : "Show summary"}
          </Button>
        </div>
      </MessagePrimitive.Root>
    );
  }

  const long = text.length > CLAMPED_LENGTH || text.split("\n").length > 2;

  return (
    <MessagePrimitive.Root className="flex w-full items-start gap-2 py-2">
      <Text variant="caption" muted as="div" className="mt-0.5 shrink-0">
        <Icon aria-hidden className="h-3.5 w-3.5" />
      </Text>
      <div className="min-w-0 flex-1">
        <Text
          variant="caption"
          as="p"
          className={`whitespace-pre-wrap break-words ${expanded ? "" : "line-clamp-2"}`}
        >
          <Text variant="label" muted>
            {LABELS[kind] ?? kind}:
          </Text>{" "}
          {text}
        </Text>
        {long && (
          <Button
            variant="ghost"
            size="sm"
            className="-ml-3 mt-0.5"
            onClick={() => setExpanded((open) => !open)}
          >
            {expanded ? "Show less" : "Show more"}
          </Button>
        )}
      </div>
    </MessagePrimitive.Root>
  );
}
