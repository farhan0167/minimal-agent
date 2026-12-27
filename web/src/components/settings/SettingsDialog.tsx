import { useCallback, useEffect, useState } from "react";
import { Cpu, Plug, Server } from "lucide-react";
import { resetSessionDefault, setSessionDefault } from "../../api/agents";
import {
  type AgentConfig,
  type LocalServerInfo,
  type ServerConfig,
  clearLocalServer,
  getConfig,
  notifyConfigChanged,
  setLocalServer,
} from "../../api/config";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { Field, Select } from "../ui/Field";
import { SideNav, type SideNavItem } from "../ui/SideNav";
import { Text } from "../ui/Text";
import { MCPServersSection } from "./MCPServersSection";

interface SettingsDialogProps {
  open: boolean;
  onClose: () => void;
}

/**
 * App settings: the local server the `localhost` backend talks to, per
 * agent the model its new sessions start on, and the MCP servers whose
 * tools every agent gets. A session's own model is
 * changed from the chat box and is not here; changing the default never
 * moves an open session.
 */
type Page = "models" | "local-server" | "mcp";

const PAGES: SideNavItem<Page>[] = [
  { id: "models", label: "Models", icon: Cpu },
  { id: "local-server", label: "Local server", icon: Server },
  { id: "mcp", label: "MCP servers", icon: Plug },
];

export function SettingsDialog({ open, onClose }: SettingsDialogProps) {
  const [config, setConfig] = useState<ServerConfig | null>(null);
  const [page, setPage] = useState<Page>("models");

  const reload = useCallback(async () => {
    setConfig(await getConfig());
  }, []);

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

  const onLocalServerChange = async () => {
    await reload();
    notifyConfigChanged();
  };

  return (
    <Dialog open={open} onClose={onClose} title="Settings" size="lg">
      <div className="flex flex-1 min-h-0">
        <SideNav
          label="Settings sections"
          items={PAGES}
          current={page}
          onSelect={setPage}
        />
        <div className="flex flex-col gap-6 flex-1 min-w-0 overflow-y-auto p-6">
          {page === "models" && (
            <>
              <div className="flex flex-col gap-1">
                <Text variant="label" as="h3">
                  New sessions
                </Text>
                <Text variant="caption">
                  The model a new session starts on. Open sessions keep theirs;
                  change one from its chat box.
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
            </>
          )}
          {page === "local-server" &&
            (config === null ? (
              <Text variant="caption">Loading…</Text>
            ) : (
              <LocalServerForm
                saved={config.local_server}
                onChange={onLocalServerChange}
              />
            ))}
          {page === "mcp" && <MCPServersSection open={open} />}
        </div>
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

interface LocalServerFormProps {
  saved: LocalServerInfo | null;
  onChange: () => Promise<void>;
}

/** Where the `localhost` backend sends requests: an OpenAI-compatible server
 *  such as Ollama, vLLM, llama.cpp or LM Studio. Saving checks it answers. */
function LocalServerForm({ saved, onChange }: LocalServerFormProps) {
  const [baseUrl, setBaseUrl] = useState(saved?.base_url ?? "");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [found, setFound] = useState<string[] | null>(null);

  const trimmed = baseUrl.trim();
  const changed = trimmed !== (saved?.base_url ?? "") || apiKey !== "";

  const run = async (request: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await request();
      setApiKey("");
      await onChange();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  };

  const save = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const result = await setLocalServer({
        base_url: trimmed,
        api_key: apiKey === "" ? undefined : apiKey,
      });
      setBaseUrl(result.base_url);
      setFound(result.models);
    });
  };

  const remove = () =>
    void run(async () => {
      await clearLocalServer();
      setBaseUrl("");
      setFound(null);
    });

  let status: string;
  if (found) {
    status =
      found.length > 0
        ? `Connected. It serves ${found.slice(0, 5).join(", ")}${found.length > 5 ? ", …" : ""}.`
        : "Connected. It lists no models; type the name yours expects.";
  } else if (saved) {
    status = "The localhost backend uses this server.";
  } else {
    status = "Set one to make the localhost backend available.";
  }

  return (
    <form onSubmit={save} className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <Text variant="label" as="h3">
          Local server
        </Text>
        <Text variant="caption">
          An OpenAI-compatible server on your machine or network: Ollama, vLLM,
          llama.cpp, LM Studio.
        </Text>
      </div>
      <Field label="Base URL" hint={status}>
        {({ id, className }) => (
          <input
            id={id}
            className={className}
            value={baseUrl}
            spellCheck={false}
            placeholder="http://localhost:11434/v1"
            onChange={(e) => {
              setBaseUrl(e.target.value);
              setFound(null);
            }}
            disabled={busy}
          />
        )}
      </Field>
      <Field label="API key">
        {({ id, className }) => (
          <input
            id={id}
            type="password"
            autoComplete="off"
            className={className}
            value={apiKey}
            placeholder={
              saved?.has_api_key ? "Saved. Type to replace it." : "Optional"
            }
            onChange={(e) => setApiKey(e.target.value)}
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
        <Button variant="ghost" onClick={remove} disabled={busy || !saved}>
          Remove
        </Button>
        <Button variant="primary" type="submit" disabled={busy || !changed || !trimmed}>
          {busy ? "Checking…" : "Save"}
        </Button>
      </div>
    </form>
  );
}
