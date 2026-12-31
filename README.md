# Minimal Agent

![Architecture diagram](docs/images/cover.png)

A minimal toolkit for building your own agent harness in Python — tools, skills, sub-agents, and observability on top of any OpenAI-compatible backend (OpenAI, Anthropic, OpenRouter, or a local server).


## Install

Requires Python >= 3.11.

```bash
pip install mini-agent-kit
# with the bundled web UI server:
pip install "mini-agent-kit[server]"
```

The distribution is named `mini-agent-kit` on PyPI; the import name is `minimal_agent` (`from minimal_agent import Agent`).

To hack on the framework itself, clone the repo and use [uv](https://docs.astral.sh/uv/):

```bash
cd minimal_agent
uv sync
```

Copy `.env.example` to `.env` and set your API key:

```bash
cp .env.example .env
# Edit .env — set LLM_BACKEND and LLM_BACKEND_API_KEY
```

| Backend | `LLM_BACKEND` | Notes |
|---|---|---|
| OpenAI | `openai` | Default. Uses `gpt-4o-mini` by default |
| Anthropic | `anthropic` | Via OpenAI-compatible endpoint |
| OpenRouter | `openrouter` | Any model on OpenRouter |
| Local server | `localhost` | vLLM, llama.cpp, LM Studio, Ollama — set `LLM_BACKEND_BASE_URL` |

## Quickstart

`minimal_agent` is an installable library. You create a new project that depends on it, wire up the tools you want, and run it however you like.

```python
import asyncio
from pathlib import Path

from minimal_agent import LLM, Agent, LocalFiles, LocalShell, Message, Role, Settings
from minimal_agent.tools.builtin import ReadFile, RunShell

settings = Settings()
workspace = Path.cwd()

llm = LLM(
    model=settings.LLM_MODEL,
    backend=settings.LLM_BACKEND,
)

agent = Agent(
    llm=llm,
    tools=[ReadFile(), RunShell()],
    files=LocalFiles(workspace),
    shell=LocalShell(workspace),
)


async def main():
    session = await agent.create_session()
    session.context.add(Message(role=Role.USER, content="List the files in this directory"))

    async for message in agent.run(session.context):
        if message.role == Role.ASSISTANT and message.content:
            print(message.content)

asyncio.run(main())
```

That's a working agent. It reads the user message, calls the LLM, uses tools if needed, and prints the response. Sessions are persisted to disk automatically and can be resumed with `agent.load_session(session_id)`.

For the full guide to building your own agent — custom tools, prompt templates, reasoning, skills, sub-agents, and the observability model — see **[minimal_agent/README.md](minimal_agent/README.md)**.

## What you get

- **Tools** — subclass `BaseTool` with a Pydantic input schema and an `invoke()` method. Built-in: `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `run_shell`, `spawn_agents`, `web_search`, `web_extract`. See [Tools](minimal_agent/README.md#tools).
- **MCP** — plug any [MCP](https://modelcontextprotocol.io) server's tools in alongside the built-ins, over stdio or streamable HTTP. See [Connect MCP servers](#connect-mcp-servers).
- **Compaction** — `CompactingContext` summarizes the older part of a long session and sends the summary in its place, at a token threshold, when a call is too long, or on demand. See [Compaction](minimal_agent/README.md#compaction).
- **Prompt templates** — the prompt is a Jinja template rendered once per session, with per-session variables you pass (a user's plan, role, language) and built-ins the framework gathers (workspace, AGENTS.md, git status, directory tree). Nothing is injected afterwards, so the model's input only grows at the end and caches well. See [System Prompt](minimal_agent/README.md#system-prompt).
- **Reasoning** — turn on a model's "thinking" via `ReasoningConfig`; the trace rides on `message.reasoning`. See [Reasoning](minimal_agent/README.md#reasoning).
- **Skills** — reusable prompt templates loaded on demand from `.minimal_agent/skills/`, following the [Agent Skills Specification](https://agentskills.io/specification). See [Skills](minimal_agent/README.md#5-write-a-skill).
- **Sub-agents** — the built-in `spawn_agents` tool fans work out to concurrent sub-agents, each fully recorded under the parent session. See [Spawning sub-agents](minimal_agent/README.md#spawning-sub-agents).
- **Observability** — every session records its transcript, timeline, and a byte-exact audit of every LLM call to disk, with no wiring required — sub-agents included. See [Observability](minimal_agent/README.md#observability).

## Serve it in the browser

Any agent you build can be served over HTTP with a bundled chat web UI — one process, one port, no Node required.

```bash
pip install "mini-agent-kit[server]"
```

```python
# my_app.py
from minimal_agent import App

app = App(agents=agent)          # or {"swe": swe_agent, "research": research_agent}

if __name__ == "__main__":
    app.serve()                  # → http://localhost:8000
```

`python my_app.py` serves the chat UI at `/`, the JSON API under `/api`, and interactive docs at `/docs`. Responses stream over SSE, sessions persist to disk and resume across restarts, and with multiple agents registered the UI's new-session dialog lets you pick one. `App` subclasses `FastAPI`, so routes, middleware, `lifespan`, and `uvicorn my_app:app --reload` all work as usual.

Ready-to-run examples live in [example/](example/) — a [swe_agent/](example/swe_agent/) (full read/write/shell toolset plus sub-agents) and a [research_agent/](example/research_agent/) (web search + read-only files, reasoning on). Each is one `main.py` you can copy as a starting point; see [example/README.md](example/README.md). The UI's source is in [web/](web/); from a source checkout, build it once into the package with `make ui` (needs Node), or hack on it live with `npm run dev` against a running `App`.

## Connect MCP servers

Any [MCP](https://modelcontextprotocol.io) server's tools can sit alongside the built-ins. Install the extra:

```bash
pip install "mini-agent-kit[mcp]"
```

Served with `App`, there's nothing to write: open **Settings → MCP servers** in the browser and add one by command, by URL, or by pasting the `mcpServers` snippet from its install page. It connects before it's saved, and its tools reach every agent from the next message. Settings saves the servers in `.minimal_agent/mcp.json`, in the standard `mcpServers` format MCP marketplaces publish and Claude Desktop / Cursor read, and the App connects them at startup. You can write that file by hand too:

```json
{
  "mcpServers": {
    "notionApi": {
      "command": "npx",
      "args": ["-y", "@notionhq/notion-mcp-server"],
      "env": {
        "OPENAPI_MCP_HEADERS": "{\"Authorization\": \"Bearer ${NOTION_TOKEN}\", \"Notion-Version\": \"2022-06-28\"}"
      }
    },
    "linear": {
      "url": "https://mcp.linear.app/mcp",
      "headers": { "Authorization": "Bearer ${LINEAR_TOKEN}" }
    }
  }
}
```

Entries with `command` run as stdio subprocesses; entries with `url` connect over streamable HTTP. `${VAR}` references are expanded from the environment when the server connects and saved as written, so tokens can stay in your `.env`. A server that fails to connect shows its error in Settings; the app still starts.

Without the App, `MCPServers` does the same in code. Give it a settings store and the agents to hand tools to:

```python
import asyncio
from pathlib import Path

from minimal_agent import LLM, Agent, LocalFiles, Message, Role, Settings
from minimal_agent.settings_store import FileSettings, MemorySettings
from minimal_agent.tools.builtin import ReadFile
from minimal_agent.tools.mcp import MCPServers

settings = Settings()
workspace = Path.cwd()
agent = Agent(
    llm=LLM(model=settings.LLM_MODEL, backend=settings.LLM_BACKEND),
    tools=[ReadFile()],
    files=LocalFiles(workspace),
)


async def main():
    # MemorySettings(): servers added below exist only while this runs.
    # FileSettings(".minimal_agent") instead: connect what's in mcp.json, and save to it.
    async with MCPServers(MemorySettings(), agents=[agent]) as mcp:
        status = await mcp.add("fs", {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", str(workspace)],
        })
        if not status.connected:
            raise SystemExit(status.error)

        session = await agent.create_session()
        session.context.add(Message(role=Role.USER, content="Summarize the TODOs here"))
        async for message in agent.run(session.context):
            if message.role == Role.ASSISTANT and message.content:
                print(message.content)
    # leaving the block closes every connection


asyncio.run(main())
```

`add()` connects first and saves only if that worked; `remove()` and `reconnect()` do what they say, and `status()` reports each server. A run that's going keeps the tools it started with; the next run gets the new set.

Tool names are prefixed `mcp__<server>__<tool>`, so nothing collides with your local tools. Non-read-only MCP tools ask for permission through the same `permission_callback` as built-in tools; for a server you trust, set `"require_permission": false` in its entry (in Settings, turn off "Ask before running its tools").

## Development

```bash
cd minimal_agent
make format    # ruff format
make lint      # ruff check
make test      # pytest
```
