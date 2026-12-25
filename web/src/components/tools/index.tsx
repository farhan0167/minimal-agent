/**
 * Tool UI registrations.
 *
 * assistant-ui hides tool-call parts that have no registered UI.
 * To ensure every tool renders, we register a UI for each known tool name
 * (fetched from the server via GET /tools): a dedicated renderer from
 * registry.ts when one exists, else the generic ToolCallRenderer.
 *
 * A call that needed the user's permission carries a CallApproval as its
 * part's artifact (lib/thread.ts); ToolCall passes it on.
 */
import { makeAssistantToolUI } from "@assistant-ui/react";
import type { CallApproval } from "../../lib/thread";
import { ToolCall } from "./ToolCall";
import { ToolCallRenderer } from "./ToolCallRenderer";
import { TOOL_RENDERERS } from "./registry";

/** Build assistant-ui tool UIs dynamically from server-provided names. */
export function buildToolUIs(toolNames: string[]) {
  return toolNames.map((name) => {
    const Renderer = TOOL_RENDERERS[name] ?? ToolCallRenderer;
    return makeAssistantToolUI({
      toolName: name,
      render: ({ toolCallId, args, result, status, artifact }) => (
        <ToolCall
          Renderer={Renderer}
          name={name}
          toolCallId={toolCallId}
          args={args as Record<string, unknown>}
          result={result}
          status={status}
          approval={artifact as CallApproval | undefined}
        />
      ),
    });
  });
}
