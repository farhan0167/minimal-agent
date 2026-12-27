import { useEffect, useState } from "react";
import { ApiError } from "../../api/client";
import { notifyConfigChanged } from "../../api/config";
import {
  type MCPServerEntry,
  type MCPServerList,
  type MCPServerStatus,
  listMCPServers,
  reconnectMCPServer,
  removeMCPServer,
  saveMCPServer,
} from "../../api/mcp";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Disclosure } from "../ui/Disclosure";
import { Field, Select } from "../ui/Field";
import { Surface } from "../ui/Surface";
import { Switch } from "../ui/Switch";
import { Text } from "../ui/Text";

/**
 * MCP servers: each one's status and tools, Reconnect and Remove, and a
 * form to add one. The server connects before it is saved, and its tools
 * reach every agent from its next message.
 */
export function MCPServersSection({ open }: { open: boolean }) {
  const [list, setList] = useState<MCPServerList | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let current = true;
    listMCPServers().then(
      (next) => {
        if (current) setList(next);
      },
      (err) => {
        if (current) setLoadError(loadErrorMessage(err));
      },
    );
    return () => {
      current = false;
    };
  }, [open]);

  const changed = async () => {
    setList(await listMCPServers());
    notifyConfigChanged();
  };

  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <Text variant="label" as="h3">
          MCP servers
        </Text>
        <Text variant="caption">
          Tools from these servers reach every agent, from its next message.
        </Text>
      </div>
      {loadError ? (
        <Text variant="caption" role="alert">
          {loadError}
        </Text>
      ) : list === null ? (
        <Text variant="caption">Loading…</Text>
      ) : !list.available ? (
        <Text variant="caption">
          This server was installed without MCP support. Install it with the mcp
          extra: pip install "mini-agent-kit[mcp]".
        </Text>
      ) : (
        <>
          {list.servers.map((server) => (
            <ServerRow key={server.name} server={server} onChange={changed} />
          ))}
          <AddServerForm onAdded={changed} />
        </>
      )}
    </section>
  );
}

function ServerRow({
  server,
  onChange,
}: {
  server: MCPServerStatus;
  onChange: () => Promise<void>;
}) {
  const [busy, setBusy] = useState<"reconnect" | "remove" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (kind: "reconnect" | "remove", request: () => Promise<unknown>) => {
    setBusy(kind);
    setError(null);
    try {
      await request();
      await onChange();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't do that");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Surface variant="inset" className="flex flex-col gap-2 p-3">
      <div className="flex items-center gap-2">
        <Text variant="label" as="span">
          {server.name}
        </Text>
        <Badge variant={server.connected ? "success" : "danger"}>
          {server.connected ? "Connected" : "Not connected"}
        </Badge>
        <Badge>{server.transport}</Badge>
      </div>
      <Text variant="code" className="break-all">
        {server.target}
      </Text>
      {server.error && (
        <Text variant="caption" role="alert">
          {server.error}
        </Text>
      )}
      {server.left_out.length > 0 && (
        <Text variant="caption" role="alert">
          Not given to the agent, which has its own tool of the same name:{" "}
          {server.left_out.join(", ")}
        </Text>
      )}
      {server.tools.length > 0 && (
        <Disclosure
          variant="inline"
          summary={
            <Text variant="caption" as="span">
              {server.tools.length} {server.tools.length === 1 ? "tool" : "tools"}
            </Text>
          }
        >
          <ul className="flex flex-col gap-0.5 pt-1 pl-4">
            {server.tools.map((tool) => (
              <li key={tool}>
                <Text variant="code">{tool}</Text>
              </li>
            ))}
          </ul>
        </Disclosure>
      )}
      {error && (
        <Text variant="caption" role="alert">
          {error}
        </Text>
      )}
      <div className="flex justify-end gap-2">
        <Button
          variant="ghost"
          size="sm"
          disabled={busy !== null}
          onClick={() => void run("reconnect", () => reconnectMCPServer(server.name))}
        >
          {busy === "reconnect" ? "Reconnecting…" : "Reconnect"}
        </Button>
        <Button
          variant="danger"
          size="sm"
          disabled={busy !== null}
          onClick={() => void run("remove", () => removeMCPServer(server.name))}
        >
          {busy === "remove" ? "Removing…" : "Remove"}
        </Button>
      </div>
    </Surface>
  );
}

function loadErrorMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 404) {
    return "This server's version has no MCP settings. Restart it on the latest code.";
  }
  return `Couldn't load the MCP servers: ${err instanceof Error ? err.message : err}`;
}

type AddBy = "command" | "url" | "json";

const NAME = /^[a-zA-Z0-9_-]+$/;

function AddServerForm({ onAdded }: { onAdded: () => Promise<void> }) {
  const [addBy, setAddBy] = useState<AddBy>("command");
  const [name, setName] = useState("");
  const [target, setTarget] = useState("");
  const [pairs, setPairs] = useState("");
  const [json, setJson] = useState("");
  const [askFirst, setAskFirst] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isJson = addBy === "json";
  const ready = isJson ? json.trim() !== "" : NAME.test(name) && target.trim() !== "";
  const literalSecret = !isJson && hasLiteralValue(pairs);

  const reset = () => {
    setName("");
    setTarget("");
    setPairs("");
    setJson("");
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const servers = isJson
        ? parseSnippet(json)
        : [[name, entryFromForm(addBy, target, pairs)] as const];
      for (const [serverName, entry] of servers) {
        await saveMCPServer(serverName, {
          ...entry,
          require_permission: entry.require_permission ?? askFirst,
        });
      }
      reset();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't add it");
    } finally {
      setBusy(false);
      await onAdded();
    }
  };

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <Text variant="label" as="h4">
        Add a server
      </Text>
      <Select
        label="How it connects"
        value={addBy}
        onChange={(e) => setAddBy(e.target.value as AddBy)}
        disabled={busy}
      >
        <option value="command">Run a command (stdio)</option>
        <option value="url">A URL (streamable HTTP)</option>
        <option value="json">Paste an mcpServers snippet</option>
      </Select>
      {isJson ? (
        <Field
          label="Snippet"
          hint={'The JSON a server\'s install page gives: {"mcpServers": {...}}. Each server in it is added.'}
        >
          {({ id, className }) => (
            <textarea
              id={id}
              className={className}
              rows={6}
              spellCheck={false}
              value={json}
              placeholder={SNIPPET_PLACEHOLDER}
              onChange={(e) => setJson(e.target.value)}
              disabled={busy}
            />
          )}
        </Field>
      ) : (
        <>
          <Field label="Name" hint="Letters, digits, - and _. Its tools are named mcp__<name>__<tool>.">
            {({ id, className }) => (
              <input
                id={id}
                className={className}
                value={name}
                spellCheck={false}
                placeholder="e.g. notion"
                onChange={(e) => setName(e.target.value)}
                disabled={busy}
              />
            )}
          </Field>
          <Field label={addBy === "command" ? "Command" : "URL"}>
            {({ id, className }) => (
              <input
                id={id}
                className={className}
                value={target}
                spellCheck={false}
                placeholder={
                  addBy === "command"
                    ? "npx -y @notionhq/notion-mcp-server"
                    : "https://mcp.linear.app/mcp"
                }
                onChange={(e) => setTarget(e.target.value)}
                disabled={busy}
              />
            )}
          </Field>
          <Field
            label={addBy === "command" ? "Environment" : "Headers"}
            hint={
              literalSecret
                ? "Values are saved as typed, in a file only you can read. To keep a token out of it, write ${VAR} and set VAR in the server's environment."
                : addBy === "command"
                  ? "One KEY=value per line. ${VAR} is read from the server's environment."
                  : "One Name: value per line. ${VAR} is read from the server's environment."
            }
          >
            {({ id, className }) => (
              <textarea
                id={id}
                className={className}
                rows={2}
                spellCheck={false}
                value={pairs}
                placeholder={
                  addBy === "command"
                    ? "NOTION_TOKEN=${NOTION_TOKEN}"
                    : "Authorization: Bearer ${LINEAR_TOKEN}"
                }
                onChange={(e) => setPairs(e.target.value)}
                disabled={busy}
              />
            )}
          </Field>
        </>
      )}
      <Switch
        checked={askFirst}
        onChange={setAskFirst}
        label="Ask before running its tools"
        disabled={busy}
      />
      {error && (
        <Text variant="caption" role="alert">
          {error}
        </Text>
      )}
      <div className="flex justify-end">
        <Button variant="primary" type="submit" disabled={busy || !ready}>
          {busy ? "Connecting…" : "Add"}
        </Button>
      </div>
    </form>
  );
}

const SNIPPET_PLACEHOLDER = `{
  "mcpServers": {
    "notion": {
      "command": "npx",
      "args": ["-y", "@notionhq/notion-mcp-server"],
      "env": { "NOTION_TOKEN": "\${NOTION_TOKEN}" }
    }
  }
}`;

function entryFromForm(addBy: AddBy, target: string, pairs: string): MCPServerEntry {
  if (addBy === "url") {
    return { url: target.trim(), headers: parsePairs(pairs, ":") };
  }
  const [command, ...args] = splitCommandLine(target);
  return { command, args, env: parsePairs(pairs, "=") };
}

function parsePairs(text: string, separator: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const at = line.indexOf(separator);
    if (line.trim() === "") continue;
    if (at <= 0) throw new Error(`Can't read "${line.trim()}": expected KEY${separator}value`);
    out[line.slice(0, at).trim()] = line.slice(at + 1).trim();
  }
  return out;
}

function hasLiteralValue(pairs: string): boolean {
  return pairs
    .split("\n")
    .some((line) => /[=:]\s*\S/.test(line) && !line.includes("${"));
}

/** Split on spaces, keeping "quoted parts" and 'quoted parts' whole. */
function splitCommandLine(line: string): string[] {
  const parts = line.match(/"[^"]*"|'[^']*'|\S+/g) ?? [];
  return parts.map((part) =>
    /^(["']).*\1$/.test(part) ? part.slice(1, -1) : part,
  );
}

/** The servers in a pasted snippet: {"mcpServers": {...}}, or the inner
 *  object on its own. */
function parseSnippet(text: string): [string, MCPServerEntry][] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new Error("That isn't valid JSON.");
  }
  const document = parsed as { mcpServers?: unknown };
  const servers = (document && typeof document === "object" && "mcpServers" in document
    ? document.mcpServers
    : parsed) as Record<string, MCPServerEntry & { type?: string }>;
  if (!servers || typeof servers !== "object" || Array.isArray(servers)) {
    throw new Error('Expected {"mcpServers": {"<name>": {...}}}.');
  }
  const entries = Object.entries(servers);
  if (entries.length === 0) throw new Error("The snippet has no servers in it.");
  return entries.map(([name, entry]) => {
    const rest = { ...entry };
    delete rest.type;
    return [name, rest];
  });
}
