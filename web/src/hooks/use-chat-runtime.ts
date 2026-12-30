import {
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useState,
  type Dispatch,
  type MutableRefObject,
} from "react";
import {
  useExternalStoreRuntime,
  SimpleImageAttachmentAdapter,
  CompositeAttachmentAdapter,
  type AppendMessage,
  type AttachmentAdapter,
  type CompleteAttachment,
  type ExternalThreadQueueAdapter,
  type PendingAttachment,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import {
  cancelItem,
  compactSession,
  decideApproval,
  getSessionState,
  sendMessage,
  stopSession,
  watchSession,
} from "../api/chat";
import type { FileAttachment, ReasoningEffort } from "../api/chat";
import { ApiError } from "../api/client";
import {
  chatReducer,
  INITIAL_CHAT_STATE,
  type ChatAction,
} from "../lib/chat-state";
import { getSessionTitle, setSessionTitle } from "../lib/session-titles";
import { firstUserText, toThread } from "../lib/thread";

const RECONNECT_DELAY_MS = 1000;

const getFileDataURL = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = (error) => reject(error);
    reader.readAsDataURL(file);
  });

/**
 * Attachment adapter for PDF files.
 * Reads the PDF as a base64 data URI so the server can convert pages to images.
 */
class PdfAttachmentAdapter implements AttachmentAdapter {
  accept = "application/pdf";

  async add(state: { file: File }) {
    return {
      id: state.file.name,
      type: "document" as const,
      name: state.file.name,
      contentType: state.file.type,
      file: state.file,
      status: { type: "requires-action" as const, reason: "composer-send" as const },
    };
  }

  async send(attachment: PendingAttachment): Promise<CompleteAttachment> {
    return {
      ...attachment,
      status: { type: "complete" as const },
      content: [
        {
          type: "file" as const,
          filename: attachment.name,
          data: await getFileDataURL(attachment.file),
          mimeType: "application/pdf",
        },
      ],
    };
  }

  async remove() {
    // noop
  }
}

function toFileAttachments(message: AppendMessage): FileAttachment[] {
  return (message.attachments ?? []).flatMap((att) =>
    (att.content ?? []).flatMap((part): FileAttachment[] => {
      if (part.type === "image") {
        return [{ data: part.image, mime_type: att.contentType ?? "image/png" }];
      }
      if (part.type === "file" && part.mimeType === "application/pdf") {
        return [{ data: part.data, mime_type: "application/pdf" }];
      }
      return [];
    }),
  );
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

/**
 * Keep the chat in step with the server until `signal` aborts: load the
 * session's state, then apply every event after it. If the stream drops (a
 * network blip, a server restart), load again and carry on from there.
 */
async function followSession(
  sessionId: string,
  signal: AbortSignal,
  dispatch: Dispatch<ChatAction>,
  onLoaded: () => void,
): Promise<void> {
  while (!signal.aborted) {
    try {
      const state = await getSessionState(sessionId);
      if (signal.aborted) return;
      dispatch({ type: "loaded", state });
      const title = firstUserText(state.messages);
      if (title) setSessionTitle(sessionId, title);
      onLoaded();
      for await (const event of watchSession(sessionId, state.seq, signal)) {
        if (signal.aborted) return;
        dispatch({ type: "event", event });
      }
    } catch (err) {
      if (signal.aborted) return;
      if (err instanceof ApiError && err.status === 404) return;
      console.warn("Lost the session's event stream; reconnecting.", err);
    }
    await sleep(RECONNECT_DELAY_MS, signal);
  }
}

const asIs = (message: ThreadMessageLike) => message;

/** The per-turn reasoning knobs the composer controls own. `effort`
 *  undefined means "provider default" — nothing is sent for it. */
export type ReasoningState = { on: boolean; effort?: ReasoningEffort };

/** The model the composer has picked for the session, sent with each
 *  message. The server ignores a choice that matches what it has. */
export type ModelChoice = { backend: string; model: string };

/**
 * The assistant-ui runtime for one session.
 *
 * The page holds the thread (an external store): it loads the session, then
 * follows its event stream. So it also shows runs it didn't start — a
 * reminder, a script's notify(), another tab — and a refresh mid-run picks
 * the run back up.
 *
 * Every send goes through the queue: it POSTs the message, and the message
 * shows as queued until the agent picks it up (item.delivered). Mid-run that
 * is after the agent's current tool calls; otherwise right away.
 *
 * `reasoningRef` carries the live Thinking on/off + effort selection. It's a
 * ref, not a prop, so toggling reasoning doesn't rebuild the runtime; send()
 * reads `.current` at send time. `modelRef` is the same for the picked
 * model; null (not loaded yet, or no model typed) sends no choice.
 * `onModelSent` hears about each choice the server took, so the session
 * list can show it.
 */
export function useChatRuntime(
  sessionId: string,
  reasoningRef: MutableRefObject<ReasoningState>,
  modelRef: MutableRefObject<ModelChoice | null>,
  onModelSent: (sessionId: string, choice: ModelChoice) => void,
) {
  const [state, dispatch] = useReducer(chatReducer, INITIAL_CHAT_STATE);
  const [loadedSessionId, setLoadedSessionId] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    followSession(sessionId, abort.signal, dispatch, () =>
      setLoadedSessionId(sessionId),
    );
    return () => abort.abort();
  }, [sessionId]);

  const send = useCallback(
    async (message: AppendMessage) => {
      const text = message.content
        .flatMap((part) => (part.type === "text" ? [part.text] : []))
        .join("\n");
      const attachments = toFileAttachments(message);
      if (!text && attachments.length === 0) return;

      if (text && !getSessionTitle(sessionId)) {
        setSessionTitle(sessionId, text);
      }
      const { on, effort } = reasoningRef.current;
      const choice = modelRef.current;
      try {
        await sendMessage(sessionId, {
          message: text,
          attachments: attachments.length > 0 ? attachments : undefined,
          reasoning: on,
          effort: on ? effort : undefined,
          backend: choice?.backend,
          model: choice?.model,
        });
        if (choice) onModelSent(sessionId, choice);
      } catch (err) {
        const error = err instanceof Error ? err.message : String(err);
        dispatch({ type: "send_failed", error });
      }
    },
    [sessionId, reasoningRef, modelRef, onModelSent],
  );

  /** Stop leaves queued messages queued on the server, so clear() does
   *  nothing. Every queued message already reaches the agent at its next
   *  step, so steer() has nothing to add. */
  const queue = useMemo<ExternalThreadQueueAdapter>(
    () => ({
      items: state.queue,
      enqueue: (message) => void send(message),
      steer: () => {},
      remove: (itemId) =>
        void cancelItem(sessionId, itemId).catch((err) =>
          console.warn("Couldn't cancel the queued message.", err),
        ),
      clear: () => {},
    }),
    [state.queue, send, sessionId],
  );

  const wakeupId = state.wakeup?.id;
  const cancelWakeup = useCallback(() => {
    if (!wakeupId) return;
    cancelItem(sessionId, wakeupId).catch((err) =>
      console.warn("Couldn't cancel the wake-up.", err),
    );
  }, [sessionId, wakeupId]);

  const cancelWait = useCallback(
    (itemId: string) => {
      cancelItem(sessionId, itemId).catch((err) =>
        console.warn("Couldn't cancel the wait.", err),
      );
    },
    [sessionId],
  );

  /** Shows the decision at once. A 404 means the call was already decided
   *  (in another tab, say), so the server's outcome follows anyway. */
  const decide = useCallback(
    (toolCallId: string, allowed: boolean) => {
      dispatch({ type: "approval_decided", toolCallId, allowed });
      decideApproval(sessionId, toolCallId, allowed).catch((err) => {
        if (err instanceof ApiError && err.status === 404) return;
        const error = err instanceof Error ? err.message : String(err);
        dispatch({ type: "approval_failed", toolCallId, error });
      });
    },
    [sessionId],
  );

  /** Shows "queued" at once; compaction.started and compaction.done
   *  follow on the event stream. */
  const compact = useCallback(() => {
    dispatch({ type: "compact_requested" });
    compactSession(sessionId).catch((err) => {
      const error = err instanceof Error ? err.message : String(err);
      dispatch({ type: "send_failed", error });
    });
  }, [sessionId]);

  const attachments = useMemo(
    () =>
      new CompositeAttachmentAdapter([
        new SimpleImageAttachmentAdapter(),
        new PdfAttachmentAdapter(),
      ]),
    [],
  );

  const messages = useMemo(() => toThread(state), [state]);

  const runtime = useExternalStoreRuntime({
    messages,
    convertMessage: asIs,
    isRunning: state.running,
    onNew: send,
    onCancel: () => stopSession(sessionId),
    queue,
    adapters: { attachments },
  });

  return {
    runtime,
    isLoaded: loadedSessionId === sessionId,
    wakeup: state.wakeup,
    cancelWakeup,
    waits: state.waits,
    cancelWait,
    decide,
    compacting: state.compacting,
    compact,
  };
}
