import { useEffect, useRef, useState } from "react";
import { AssistantRuntimeProvider } from "@assistant-ui/react";
import { useChatRuntime } from "../../hooks/use-chat-runtime";
import type { ModelChoice, ReasoningState } from "../../hooks/use-chat-runtime";
import { getConfig, onConfigChanged } from "../../api/config";
import { getSession } from "../../api/sessions";
import { getTools } from "../../api/tools";
import { buildToolUIs } from "../tools";
import { DecideApprovalContext } from "../tools/approval";
import { Thread } from "./Thread";

interface ChatPanelProps {
  sessionId: string;
  agent: string | null;
  /** Called after a message that chose a model was sent. */
  onModelSent: (sessionId: string, choice: ModelChoice) => void;
}

export function ChatPanel({ sessionId, agent, onModelSent }: ChatPanelProps) {
  // Per-turn reasoning knobs. Held in state (to drive the controls) and
  // mirrored to a ref the runtime adapter reads at send time — the ref keeps
  // the memoized adapter stable across toggles (no runtime rebuild).
  // effort starts undefined ("Default"): nothing is sent for it until the
  // user picks a level, so the provider's default effort stays in charge.
  const [reasoning, setReasoning] = useState<ReasoningState>({ on: true });
  const reasoningRef = useRef(reasoning);
  useEffect(() => {
    reasoningRef.current = reasoning;
  }, [reasoning]);

  // The session's model, the same way: state for the picker, a ref for
  // send(). It starts as what the session is on, and is kept with the id of
  // the session it was loaded for, so a switch to another session shows no
  // stale picker. An empty model sends no choice.
  const [picked, setPicked] = useState<{
    sessionId: string;
    choice: ModelChoice;
  } | null>(null);
  const [backends, setBackends] = useState<string[]>([]);
  const model = picked?.sessionId === sessionId ? picked.choice : null;
  const modelRef = useRef<ModelChoice | null>(null);
  useEffect(() => {
    modelRef.current = model?.model.trim()
      ? { backend: model.backend, model: model.model.trim() }
      : null;
  }, [model]);
  useEffect(() => {
    let current = true;
    Promise.all([getSession(sessionId), getConfig()]).then(([session, config]) => {
      if (!current) return;
      setPicked({
        sessionId,
        choice: { backend: session.backend, model: session.model },
      });
      setBackends(config.backends);
    });
    return () => {
      current = false;
    };
  }, [sessionId]);
  useEffect(
    () =>
      onConfigChanged(() => {
        getConfig().then((config) => setBackends(config.backends));
      }),
    [],
  );

  const { runtime, isLoaded, wakeup, cancelWakeup, waits, cancelWait, decide } =
    useChatRuntime(sessionId, reasoningRef, modelRef, onModelSent);
  const [toolUIs, setToolUIs] = useState<ReturnType<typeof buildToolUIs>>([]);

  useEffect(() => {
    getTools(agent).then((tools) => {
      setToolUIs(buildToolUIs(tools.map((t) => t.name)));
    });
  }, [agent]);

  if (!isLoaded) {
    return (
      <div className="flex items-center justify-center h-full text-sm text-app-fg-muted">
        Loading conversation...
      </div>
    );
  }

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      {toolUIs.map((ToolUI, i) => (
        <ToolUI key={i} />
      ))}

      <DecideApprovalContext.Provider value={decide}>
        <div className="h-full min-h-0">
          <Thread
            reasoning={reasoning}
            onReasoningChange={setReasoning}
            model={model}
            backends={backends}
            onModelChange={(choice) => setPicked({ sessionId, choice })}
            wakeup={wakeup}
            onCancelWakeup={cancelWakeup}
            waits={waits}
            onCancelWait={cancelWait}
          />
        </div>
      </DecideApprovalContext.Provider>
    </AssistantRuntimeProvider>
  );
}
