import type { ModelChoice } from "../../hooks/use-chat-runtime";
import { Select, ToolbarInput } from "../ui/Field";

interface ModelControlsProps {
  value: ModelChoice;
  /** The backends the server can switch to (GET /config). */
  backends: string[];
  onChange: (next: ModelChoice) => void;
}

/**
 * The session's backend and model, sent with the next message.
 *
 * Sits in the composer's bottom row beside the Thinking controls, and like
 * them its state lives in ChatPanel, which hands the runtime a ref to read at
 * send time. A backend the session is on but the server can no longer build
 * (its key was removed) stays in the list so the picker shows the truth; a
 * message sent on it is refused.
 */
export function ModelControls({ value, backends, onChange }: ModelControlsProps) {
  const options = backends.includes(value.backend)
    ? backends
    : [value.backend, ...backends];

  return (
    <div className="flex items-center gap-1">
      <Select
        size="toolbar"
        aria-label="Backend"
        value={value.backend}
        onChange={(e) => onChange({ ...value, backend: e.target.value })}
      >
        {options.map((backend) => (
          <option key={backend} value={backend}>
            {backend}
          </option>
        ))}
      </Select>
      <ToolbarInput
        aria-label="Model"
        placeholder="Model"
        spellCheck={false}
        value={value.model}
        onChange={(e) => onChange({ ...value, model: e.target.value })}
      />
    </div>
  );
}
