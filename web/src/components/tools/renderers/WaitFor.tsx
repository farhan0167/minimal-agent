import { Text } from "../../ui/Text";
import { ToolCallCard, ResultSection, SectionLabel } from "../ToolCallCard";
import type { ToolRenderProps } from "../types";

/**
 * wait_for: the event the agent waits for, and its key, in the header. The
 * composer shows the wait itself ("Waiting for …" with Cancel) while it lasts.
 */
export function WaitForRenderer({ name, args, result, status }: ToolRenderProps) {
  const event = typeof args.event === "string" ? args.event : "";
  const key = typeof args.key === "string" ? args.key : null;
  const ifNoEvent = typeof args.if_no_event === "string" ? args.if_no_event : null;

  return (
    <ToolCallCard
      name={name}
      status={status}
      subtitle={key ? `${event} (${key})` : event}
    >
      {ifNoEvent && (
        <div>
          <SectionLabel>If it doesn't come in time</SectionLabel>
          <Text variant="caption" as="p">
            {ifNoEvent}
          </Text>
        </div>
      )}
      <ResultSection result={result} status={status} />
    </ToolCallCard>
  );
}
