import { useEffect, useState } from "react";
import { resetSessionDefault, setSessionDefault } from "../../api/agents";
import { type AgentConfig, type ServerConfig, getConfig } from "../../api/config";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field, Select } from "../ui/Field";
import { Text } from "../ui/Text";

interface SettingsDialogProps {
  open: boolean;
  onClose: () => void;
}

/**
 * App settings. Today one setting per agent: the model its new sessions
 * start on. A session's own model is changed from the chat box and is not
 * here; changing the default never moves an open session.
 */
export function SettingsDialog({ open, onClose }: SettingsDialogProps) {
  const [config, setConfig] = useState<ServerConfig | null>(null);

  useEffect(() => {
    if (!open) return;
    let current = true;
    getConfig().then((cfg) => {
      if (current) setConfig(cfg);
    });
    return () => {
      current = false;
    };
  }, [open]);

  return (
    <Dialog open={open} onClose={onClose} title="Settings">
      <div className="flex flex-col gap-6 p-6">
        <div className="flex flex-col gap-1">
          <Text variant="label" as="h3">
            New sessions
          </Text>
          <Text variant="caption">
            The model a new session starts on. Open sessions keep theirs; change
            one from its chat box.
          </Text>
        </div>
        {config === null ? (
          <Text variant="caption">Loading…</Text>
        ) : (
          config.agents.map((agent) => (
            <SessionDefaultForm
              key={agent.name}
              agent={agent}
              backends={config.backends}
              showName={config.agents.length > 1}
            />
          ))
        )}
      </div>
    </Dialog>
  );
}

interface SessionDefaultFormProps {
  agent: AgentConfig;
  backends: string[];
  showName: boolean;
}

function SessionDefaultForm({ agent, backends, showName }: SessionDefaultFormProps) {
  const [current, setCurrent] = useState(agent.session_default);
  const [backend, setBackend] = useState(current.backend);
  const [model, setModel] = useState(current.model);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const trimmed = model.trim();
  const changed = backend !== current.backend || trimmed !== current.model;
  const options = backends.includes(backend) ? backends : [backend, ...backends];

  const apply = async (request: () => Promise<typeof current>) => {
    setBusy(true);
    setError(null);
    try {
      const next = await request();
      setCurrent(next);
      setBackend(next.backend);
      setModel(next.model);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  };

  const save = (e: React.FormEvent) => {
    e.preventDefault();
    void apply(() => setSessionDefault(agent.name, { backend, model: trimmed }));
  };

  return (
    <form onSubmit={save} className="flex flex-col gap-3">
      {showName && (
        <Text variant="label" as="h4">
          {agent.display_name}
        </Text>
      )}
      <Select
        label="Backend"
        value={backend}
        onChange={(e) => setBackend(e.target.value)}
        disabled={busy}
      >
        {options.map((b) => (
          <option key={b} value={b}>
            {b}
          </option>
        ))}
      </Select>
      <Field
        label="Model"
        hint={
          current.saved
            ? `Set here. The agent's own is ${agent.model} on ${agent.backend}.`
            : "The agent's own, as set in its code or environment."
        }
      >
        {({ id, className }) => (
          <input
            id={id}
            className={className}
            value={model}
            spellCheck={false}
            placeholder="e.g. qwen/qwen3-coder"
            onChange={(e) => setModel(e.target.value)}
            disabled={busy}
          />
        )}
      </Field>
      {error && (
        <Text variant="caption" role="alert">
          {error}
        </Text>
      )}
      <div className="flex justify-end gap-2">
        <Button
          variant="ghost"
          onClick={() => void apply(() => resetSessionDefault(agent.name))}
          disabled={busy || !current.saved}
        >
          Use the agent's own
        </Button>
        <Button variant="primary" type="submit" disabled={busy || !changed || !trimmed}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </div>
    </form>
  );
}
