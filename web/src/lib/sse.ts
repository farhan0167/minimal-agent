import type { SessionEvent } from "../types/message";

/**
 * Parse the session event stream from a fetch Response.
 *
 * A pure async generator with no React dependency: it reads the body as
 * text, splits on SSE boundaries, and yields each block's JSON data. Each
 * block's data is the whole event ({seq, type, run_id, data}), so the SSE
 * `event:` and `id:` lines are not needed here. Pings carry no data and are
 * skipped.
 */
export async function* parseSSEStream(
  response: Response,
  signal: AbortSignal,
): AsyncGenerator<SessionEvent> {
  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error("Response body is not readable");
  }

  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() ?? "";

      for (const block of blocks) {
        const event = parseSSEBlock(block);
        if (event) yield event;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseSSEBlock(block: string): SessionEvent | null {
  const data = block
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice("data:".length).trim())
    .join("\n");
  if (!data) return null;

  try {
    return JSON.parse(data) as SessionEvent;
  } catch (err) {
    console.warn("Dropping a malformed event:", err, data);
    return null;
  }
}
