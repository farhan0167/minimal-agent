import { useState } from "react";
import { useAui, useAuiState } from "@assistant-ui/react";
import { Button } from "../../ui/Button";
import { Checkbox } from "../../ui/Checkbox";
import { Field } from "../../ui/Field";
import { Surface } from "../../ui/Surface";
import { Text } from "../../ui/Text";
import { ResultSection } from "../ToolCallCard";
import type { ToolRenderProps } from "../types";

/** How ask_user's result starts when it paused the session for the reply
 *  (minimal_agent tools/builtin/ask_user). In a terminal the answer comes
 *  back as the result instead, and there is nothing to wait for. */
const ASKED = "Asked.";

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/**
 * ask_user: the agent's question as a card. While the agent waits for the
 * reply — this is the last message and nothing is running — the user can
 * answer here. Options are buttons that send at once; when the agent allows
 * several picks they are checkboxes, and Send sends the picked ones joined by
 * ", ". The "Other…" field is always there for an answer of the user's own;
 * with checkboxes it is sent after the picks. Either way the answer is one
 * ordinary user message, the same as typing it in the composer.
 */
export function AskUserRenderer({ name, args, result, status }: ToolRenderProps) {
  const aui = useAui();
  const isLast = useAuiState((s) => s.message.isLast);
  const isRunning = useAuiState((s) => s.thread.isRunning);
  const [picked, setPicked] = useState<string[]>([]);
  const [other, setOther] = useState("");

  if (status === "error") {
    return (
      <Surface variant="card" className="my-2 px-4 py-3">
        <Text variant="label">{name}</Text>
        <ResultSection result={result} status={status} />
      </Surface>
    );
  }

  const question = typeof args.question === "string" ? args.question : "";
  const options = stringList(args.options);
  const multiple = args.multiple === true;
  const ifNoReply = typeof args.if_no_reply === "string" ? args.if_no_reply : null;
  const waiting =
    isLast && !isRunning && typeof result === "string" && result.startsWith(ASKED);

  const reply = (text: string) =>
    aui.thread().append({ content: [{ type: "text", text }] });
  const toggle = (option: string) =>
    setPicked((current) =>
      current.includes(option)
        ? current.filter((o) => o !== option)
        : [...current, option],
    );
  const answer = [
    ...options.filter((o) => picked.includes(o)),
    ...(other.trim() ? [other.trim()] : []),
  ].join(", ");
  const send = () => {
    if (answer) reply(answer);
  };

  return (
    <Surface variant="card" className="my-2 px-4 py-3 space-y-3">
      <Text variant="label" muted as="div">
        {waiting ? "Waiting for your answer" : "Asked you"}
      </Text>
      <Text variant="prose" as="p">
        {question}
      </Text>
      {waiting && !multiple && options.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {options.map((option) => (
            <Button
              key={option}
              variant="primary"
              size="sm"
              onClick={() => reply(option)}
            >
              {option}
            </Button>
          ))}
        </div>
      )}
      {waiting && multiple && (
        <div className="flex flex-col gap-2">
          {options.map((option) => (
            <Checkbox
              key={option}
              label={option}
              checked={picked.includes(option)}
              onChange={() => toggle(option)}
            />
          ))}
        </div>
      )}
      {waiting && (
        <div className="flex items-end gap-2">
          <Field className="flex-1">
            {({ id, className }) => (
              <input
                id={id}
                className={className}
                aria-label="Your own answer"
                placeholder={options.length > 0 ? "Other…" : "Your answer…"}
                value={other}
                onChange={(event) => setOther(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") send();
                }}
              />
            )}
          </Field>
          {(multiple || other.trim()) && (
            <Button variant="primary" size="sm" disabled={!answer} onClick={send}>
              Send
            </Button>
          )}
        </div>
      )}
      {waiting && ifNoReply && (
        <Text variant="caption" muted as="p">
          If you don't answer in time: {ifNoReply}
        </Text>
      )}
    </Surface>
  );
}
