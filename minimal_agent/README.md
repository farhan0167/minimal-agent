# minimal_agent: User Guide

This is the full reference guide to building with `minimal_agent` — everything the library can do. If you're just getting started, the [Install](#install) and [Quickstart](#quickstart) sections below get you to a working agent; the rest of the guide picks up from there.

Built on top of the OpenAI SDK (works with any OpenAI-compatible API), Pydantic for schemas, and `asyncio` for concurrency.

## Install

Requires Python >= 3.11.

```bash
pip install mini-agent-kit
# with the bundled web UI server:
pip install "mini-agent-kit[server]"
# to run the agents in many processes, on Postgres:
pip install "mini-agent-kit[server,postgres]"
```

The distribution is named `mini-agent-kit` on PyPI; the import name is `minimal_agent` (`from minimal_agent import Agent`).

Set your provider and API key — either as environment variables or in a `.env` file in the working directory (see [Configuring providers](#configuring-providers)):

```bash
LLM_BACKEND=openai
LLM_BACKEND_API_KEY=sk-...
```

## Quickstart

Create a project that depends on `minimal_agent`, wire up the tools you want, and run the agent loop:

```python
# my_app.py
from pathlib import Path

from minimal_agent import LLM, Agent, App, LocalFiles, LocalShell, Settings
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
    files=LocalFiles(workspace),   # what read_file reads
    shell=LocalShell(workspace),   # where run_shell runs
)

app = App(agents=agent)          # or {"swe": swe_agent, "research": research_agent}

if __name__ == "__main__":
    app.serve()                  # → http://localhost:8000
```

That's a working agent served over HTTP with a bundled chat web UI — one process, one port, no Node required. `App` needs the server extra (`pip install "mini-agent-kit[server]"`). Run `python my_app.py` and it serves the chat UI at `/`, the JSON API under `/api`, and interactive docs at `/docs`. A worker in the same process runs the agents (see [Hosting agents](#hosting-agents)): a message sent while the agent works joins its run, a refresh mid-run picks the run back up, and sessions persist to disk and resume across restarts.

`App` subclasses `FastAPI`, so routes, middleware, `lifespan`, and `uvicorn my_app:app --reload` all work as usual. Prefer to drive the agent loop yourself instead of serving it? See [Streaming responses](#streaming-responses) for the `async for message in agent.run(...)` pattern.

## Imports

The import surface is two tiers.

The **top-level package** is the curated common case: everything you need to build, run, and serve an agent — `Agent`, `LLM`, `Settings`, `settings`, `Backend`, `Message`, `Role`, `App`, `LocalFiles`, `LocalShell` — plus the two extension points for writing a tool, `BaseTool` and `ToolContext`. Built-in tools come from `minimal_agent.tools.builtin` **by name, not by module layout**:

```python
from minimal_agent import LLM, Agent, BaseTool, ToolContext
from minimal_agent.tools.builtin import ReadFile, Grep, RunShell
```

**Submodules** hold the full surface for everything past the basics:

| Module | Holds |
|---|---|
| `minimal_agent.llm` | `ReasoningConfig`, `StreamChunk`, `LLMTool`, content parts (`TextPart`, `ImagePart`, …) |
| `minimal_agent.tools.builtin` | Every built-in tool and its input schema |
| `minimal_agent.audit` | Session introspection — `session_runs`, `reconstruct_call`, `read_events`, … (see [Observability](#observability)) |
| `minimal_agent.prompt` | `Value`, the type of a prompt template's variables (see [System Prompt](#system-prompt)) |
| `minimal_agent.agent` | `SessionConfigMismatchError`, `MessageStore`, `MessageQueue`, and the scope internals |
| `minimal_agent.sessions` | `SessionClient`, `LocalInbox`, `LocalWorker`, `MemoryFeed` — hosting agents (see [Hosting agents](#hosting-agents)) |

Both paths resolve to the same object — `from minimal_agent import LLM` and `from minimal_agent.llm import LLM` are interchangeable — so the deep form never breaks. The short form is just the one worth typing.

## Configuring providers

The LLM facade talks to any OpenAI-compatible provider through one `Backend` enum. You pick the backend and model on the `LLM`, and supply credentials through environment variables (a `.env` file in the working directory works too — see [.env.example](.env.example)).

```python
from minimal_agent import LLM, Backend

llm = LLM(model="gpt-4o-mini", backend=Backend.OPENAI)
```

### Environment variables

Config is loaded once into `settings` ([config.py](src/minimal_agent/config.py)) via `pydantic-settings`, reading process env vars first, then `.env`. The `LLM` reads these as defaults when the corresponding constructor argument isn't passed.

| Variable | Purpose |
|---|---|
| `LLM_BACKEND` | Which provider: `openai` (default), `openrouter`, `anthropic`, or `localhost` |
| `LLM_BACKEND_API_KEY` | API key for the active backend |
| `LLM_BACKEND_BASE_URL` | Override the provider's base URL. **Required** for `localhost` |
| `LLM_MODEL` | Default model name (default `gpt-4o-mini`) |
| `LLM_BACKEND_SITE_URL` / `LLM_BACKEND_APP_NAME` | OpenRouter leaderboard attribution — ignored by other backends |
| `OPENAI_TIMEOUT` / `OPENAI_MAX_RETRIES` | Per-request timeout (seconds) and SDK retry count |

Each backend sets a sensible default base URL — OpenRouter and Anthropic point at their OpenAI-compatible endpoints, OpenAI uses the SDK default. An explicit `LLM_BACKEND_BASE_URL` (or `base_url=` on `LLM`) always wins.

**API key resolution.** Set `LLM_BACKEND_API_KEY` and it's used for whatever backend is active. If it's unset, the active backend falls back to its conventional key — `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, or `ANTHROPIC_API_KEY` — so existing `.env` files keep working. The `localhost` backend needs no key (it sends `not-needed`).

### Per backend

| Backend | Key | `LLM_MODEL` examples | Notes |
|---|---|---|---|
| `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` | Default backend |
| `openrouter` | `OPENROUTER_API_KEY` | `anthropic/claude-opus-4-5`, `openai/gpt-4o-mini` | Any model on OpenRouter |
| `anthropic` | `ANTHROPIC_API_KEY` | `claude-opus-4-6`, `claude-sonnet-4-6` | Anthropic's OpenAI-compat layer silently ignores `response_format`, `seed`, and some other params |
| `localhost` | none | whatever your server expects | For vLLM, llama.cpp, LM Studio, Ollama — you **must** set `LLM_BACKEND_BASE_URL` (e.g. `http://localhost:8000/v1`) |

A minimal `.env` for, say, OpenRouter:

```bash
LLM_BACKEND=openrouter
LLM_BACKEND_API_KEY=sk-or-...
LLM_MODEL=anthropic/claude-opus-4-5
```

Constructor arguments override the environment — pass `api_key=`, `base_url=`, `timeout=`, or `max_retries=` to `LLM(...)` to bypass `settings` entirely, which is handy for wiring multiple providers in one process.

## Streaming responses

By default `agent.run()` yields one complete `Message` per step. Pass `stream=True` to also receive incremental `StreamChunk`s as tokens arrive — useful for live-printing the assistant's reply. Each assistant turn yields its chunks first, then the committed `Message` (the one added to the conversation); tool-result steps are always plain `Message`s. Switch on the type to tell a live delta from a committed message:

```python
from minimal_agent.llm import StreamChunk

async for item in agent.run(session.context, stream=True):
    if isinstance(item, StreamChunk):
        print(item.text, end="", flush=True)  # live token
    elif item.role == Role.ASSISTANT and item.content:
        print()  # assistant turn committed — finish the line
```

Token usage rides the final chunk of each turn, so `on_usage` works the same in both modes. (`on_usage` is a display hook for live counters — session accounting happens automatically, no wiring needed.)

### Resuming a session

Sessions are persisted to disk automatically. To pick up where you left off:

```python
session = await agent.load_session("20260408-143022-a1b2")  # id from a previous create_session()
```

The agent rebuilds the system prompt fresh (rebuild, don't restore — nothing stale is replayed), with the session's files and shell from the agent's `files` and `shell`, and raises `SessionConfigMismatchError` if the session was created with a different Context class. A session on another model resumes: the model is the session's own (`session.set_model(backend=..., model=...)`), and you run it with `agent.run(context, llm=...)`.

### Messages mid-run and stopping

Two optional arguments let you steer a run that is already going:

- `queue` takes messages that arrive mid-run, such as a user's correction. Pass any object with two async methods: `drain()` returns the messages waiting now, and `delivered(messages)` is told once they're saved to the conversation.
- `stop` is an `asyncio.Event`. Set it to end the run early.

The loop checks both at one point: after a batch of tool calls, once every call has its result. A running tool is never cut off, and the next LLM call sees any new messages. A stopped run ends with status `stopped` in its trace.

```python
# steer.py
import asyncio
from pathlib import Path

from minimal_agent import LLM, Agent, LocalShell, Message, Role, Settings
from minimal_agent.tools.builtin import RunShell


class ListQueue:
    """Holds messages until the agent reaches a safe point."""

    def __init__(self) -> None:
        self.waiting: list[Message] = []

    async def drain(self) -> list[Message]:
        taken, self.waiting = self.waiting, []
        return taken

    async def delivered(self, messages: list[Message]) -> None:
        pass  # a durable store would mark them done here


async def main() -> None:
    settings = Settings()
    workspace = Path.cwd()
    llm = LLM(model=settings.LLM_MODEL, backend=settings.LLM_BACKEND)
    agent = Agent(
        llm=llm, tools=[RunShell()], shell=LocalShell(workspace)
    )
    session = await agent.create_session()
    session.context.add(Message(role=Role.USER, content="Count the Python files here, one folder at a time."))

    queue = ListQueue()
    stop = asyncio.Event()

    async def change_of_plan() -> None:
        await asyncio.sleep(5)
        queue.waiting.append(Message(role=Role.USER, content="Skip the tests folder."))
        await asyncio.sleep(30)
        stop.set()  # still going after 35 seconds: end the run

    steering = asyncio.create_task(change_of_plan())
    async for message in agent.run(session.context, queue=queue, stop=stop):
        print(f"{message.role}: {message.content}")
    steering.cancel()


asyncio.run(main())
```

A message that arrives during the final LLM call (the one with no tool calls), or when `max_turns` is reached, stays in the queue. Start a new run for it.

A third argument, `suspend` (an `asyncio.Event`), is set by a tool rather than by you: a tool such as `sleep` sets it to pause the session, and the run ends after the batch with status `suspended`. A message from `queue` in the same batch drops the pause, and the agent answers it instead. Pass your own Event to see whether a run was suspended.

### Asking before a tool runs

Some calls need the user's permission first, such as `run_shell` with a command that changes things, or `write_file`. Pass `permission_callback` to `agent.run()`: it gets a `PermissionRequest` and returns a `Permission`. Without a callback, every call runs.

```python
# confirm.py
import asyncio
from pathlib import Path

from minimal_agent import LLM, Agent, LocalShell, Message, Role, Settings
from minimal_agent.tools import Permission, PermissionRequest
from minimal_agent.tools.builtin import RunShell


async def ask(request: PermissionRequest) -> Permission:
    answer = await asyncio.to_thread(input, f"{request.description}. Allow? [y/N] ")
    return Permission.ALLOW if answer.strip().lower() == "y" else Permission.DENY


async def main() -> None:
    settings = Settings()
    workspace = Path.cwd()
    llm = LLM(model=settings.LLM_MODEL, backend=settings.LLM_BACKEND)
    agent = Agent(
        llm=llm, tools=[RunShell()], shell=LocalShell(workspace)
    )
    session = await agent.create_session()
    session.context.add(Message(role=Role.USER, content="Delete the build folder."))
    async for message in agent.run(session.context, permission_callback=ask):
        print(f"{message.role}: {message.content}")


asyncio.run(main())
```

`request.tool_call` is the whole call (`id`, `name`, `arguments`); `request.description` is the tool's own summary for the user, such as "Run shell command: rm -rf build". Return `ALLOW` to run it, `DENY` to refuse (the model is told the user rejected it), or `PENDING` to decide later: the call isn't run, its result is the `PENDING_APPROVAL` text, and the run ends after the batch with status `suspended`. A host that returns `PENDING` must apply the decision itself; `SessionClient`'s worker does (see [Approving tool calls](#approving-tool-calls)).

The callback used to take `(tool_name, description)` and return a bool. A callback of that shape now fails on every call that needs permission, with a `permission error` the model sees.

## Hosting agents

`agent.run()` is the right tool when your code drives one conversation itself. To host agents inside an app (a Slack bot, a web API, a batch job) use `SessionClient` instead. Your code sends messages and watches what happens; a worker runs the agents. Each session runs one turn at a time, a message sent while the agent works reaches it after its current tool calls, and queued messages and reminders survive a restart.

```python
# hello.py
import asyncio

from minimal_agent import LLM, Agent, Settings
from minimal_agent.sessions import (
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    SessionClient,
    SessionEventType,
)


async def main() -> None:
    settings = Settings()
    llm = LLM(model=settings.LLM_MODEL, backend=settings.LLM_BACKEND)
    agents = {
        "support": Agent(llm, tools=[], prompt="You answer support questions."),
    }
    inbox = LocalInbox()  # what's waiting for each session, saved in its folder
    feed = MemoryFeed()  # what each agent does, for watchers in this process
    client = SessionClient(agents, inbox, feed)
    worker = LocalWorker(agents, inbox, feed)

    async with worker:  # runs agents in the background until the block ends
        session_id = await client.create("support")
        await client.send(session_id, "How do I reset my password?")
        async for event in client.watch(session_id):
            if event.type == SessionEventType.DELTA:
                print(event.data["text"], end="", flush=True)
            if event.type == SessionEventType.RUN_ENDED:
                print()
                break


asyncio.run(main())
```

| Method | Use it for |
|---|---|
| `create(agent_name, variables=...)` | Start a session on a registered agent, with values for its prompt template (see [System Prompt](#system-prompt)); returns its id |
| `send(session_id, content)` | A message from a person. Mid-run, the agent sees it after its current tool calls |
| `notify(session_id, text)` | Something that happened outside (CI, a payment). Tagged so the model knows no person wrote it; waits for the current run |
| `remind(session_id, text, at=)` | Delivered at a set time (timezone-aware), tagged as a reminder |
| `stop(session_id)` | End the current run, and cancel what the agent booked to carry on later: its `sleep`, the time limit of an `ask_user`, and its waits for events. A reply being written is cut off and saved as interrupted; a running tool call finishes first. Calls waiting for approval keep waiting |
| `publish(event, text, key=)` | Something happened that agents may be waiting for (see [Waiting for an event](#waiting-for-an-event)). Returns the ids of the sessions it woke |
| `awaiting_approval(session_id)` | Tool calls waiting for the user's permission |
| `approve(session_id, tool_call_id)`, `deny(...)` | Decide a waiting call. Allowed, it runs; either way the agent carries on |
| `compact(session_id)` | Summarize the older part of the conversation once the current run ends (see [Compaction](#compaction)). Does nothing unless the agent's Context is a `CompactingContext` |
| `cancel(item_id)` | Take back something queued before the agent sees it |
| `pending(session_id)` | What's waiting, including reminders not yet due |
| `transcript(session_id)` | The saved conversation |
| `state(session_id)` | The transcript, what's pending, the calls awaiting approval, whether the agent is running, and the feed's `seq`, read together |
| `watch(session_id, after=)` | What the agent does, live. Replays from `after`, so a late start or a reconnect misses nothing |
| `delete(session_id)` | Delete the transcript and everything queued. Raises `SessionBusyError` while the agent runs |

`send` also takes `reasoning` and `effort` for the run the message starts (see [Reasoning](#reasoning)); a message that joins a run already going doesn't change them. `send`, `notify` and `remind` take an optional `dedupe_key`: a repeat with the same key stores nothing and returns the first item's id, so retries are safe. Use the source's own id, such as a Slack message id or a webhook delivery id.

`LocalInbox` serves one process and locks its sessions folder; a second process on the same folder fails at start. For more than one, see [Running on Postgres](#running-on-postgres). For a batch job, call `await worker.run_until_idle()` instead of `async with worker:` — it returns once nothing is due.

### Letting the agent sleep

Give a hosted agent the `Sleep` and `CancelSleep` tools and it can wait on something slow, such as CI or a deploy, then carry on by itself. In hello.py above, give the agent the tools:

```python
from minimal_agent.tools.builtin import CancelSleep, CurrentTime, Sleep

agents = {
    "support": Agent(
        llm,
        tools=[CurrentTime(), Sleep(), CancelSleep()],
        prompt="You answer support questions.",
    ),
}
```

`sleep` books a wake-up, either an exact time (`until`, ISO 8601 with a timezone) or a wait of 30 seconds to a day (`seconds`), plus a note for later. The model sends both fields and sets the unused one to `null`. The run then ends with status `suspended`; nothing waits in the worker. When the wake-up is due, the agent runs again and gets its note back as a reminder.

- A session has one wake-up. Sleeping again moves it. `cancel_sleep` or `stop()` cancels it. A message from the user keeps it.
- `current_time` gives the date and time now, with the day of the week, in any time zone. Give it to an agent that sleeps, so it can work out an exact time such as "Friday at 9".
- The `sleep` call and its result stay in the conversation, so the agent can see the wake-up it booked and cancel it when it no longer needs it.
- `pending()` lists the wake-up as a reminder with `slot="sleep"`; `cancel()` on its id cancels it.
- Only a worker can resume a session later. Under `agent.run()` alone, in the CLI, or in a sub-agent, `sleep` returns a tool error.

### Letting the agent ask you

Give a hosted agent the `AskUser` tool and it can ask you something only you can answer, then wait for the reply:

```python
from minimal_agent.tools.builtin import AskUser, CancelSleep, Sleep

agents = {
    "support": Agent(llm, tools=[Sleep(), CancelSleep(), AskUser()], prompt="You answer support questions."),
}
```

`ask_user` takes a question and up to four options; the web UI shows them as buttons, or as checkboxes when the agent sets `multiple` (the picks arrive joined by ", "). An "Other…" field is always there for an answer of your own. The run ends with status `suspended`, and your reply, a normal `send()`, starts the next run. To wait only so long, the agent gives `wait_until` or `wait_seconds` and says in `if_no_reply` what it will do then. If no reply comes in time, it is woken with a reminder that repeats the question and its plan. Your reply cancels that time limit; a booked sleep stays booked.

Where the user is right there, pass `ask_callback` to `agent.run()`: an `async (question, options, multiple) -> answer` function. `ask_user` then asks through it and gets the answer as its result, with no pause. The CLI does this. With neither a worker nor a callback, as in a sub-agent, `ask_user` returns a tool error.

### Approving tool calls

A hosted agent's calls that need permission wait for you. The worker runs the agent with a permission callback that returns `PENDING`: the call isn't run, and the run ends `suspended`. Nothing waits in the worker, so a call can wait for hours.

```python
for request in await client.awaiting_approval(session_id):
    print(request.tool_call.id, request.description)
    await client.approve(session_id, request.tool_call.id)  # or client.deny(...)
```

On `approve`, the worker runs that exact call, with the arguments you saw, and the agent gets its result as a message; on `deny`, it's told you refused. Either way it then carries on. A call can be decided once: a second decision, or one for a call that isn't waiting, raises `ApprovalNotFoundError`. The feed announces each waiting call as `approval.requested`, and the web UI shows Allow and Deny on the call. If you send a message instead, the agent answers it and the call keeps waiting.

Sub-agents (`spawn_agents`) are run without a permission callback, so their calls don't wait for approval.

### Waiting for an event

Give a hosted agent `WaitFor` with the events your app publishes, and it can wait for one instead of checking again and again:

```python
# ci_events.py
from pathlib import Path

from fastapi import Request

from minimal_agent import LLM, Agent, App, LocalShell, Settings
from minimal_agent.tools.builtin import CancelWait, Event, RunShell, WaitFor

settings = Settings()
workspace = Path.cwd()
agent = Agent(
    LLM(model=settings.LLM_MODEL, backend=settings.LLM_BACKEND),
    tools=[
        RunShell(),
        WaitFor([
            Event("ci.finished", "a CI run finished; the text says whether it passed", key="the commit sha"),
        ]),
        CancelWait(),
    ],
    shell=LocalShell(workspace),
)
app = App(agents=agent)


@app.post("/webhooks/ci")
async def ci_finished(request: Request) -> dict:
    run = await request.json()
    woken = await request.app.client.publish(
        "ci.finished",
        f"Run {run['id']} on {run['branch']}: {run['conclusion']}.",
        key=run["head_sha"],
    )
    return {"woken": woken}


if __name__ == "__main__":
    app.serve()
```

Each `Event` has a name, a description for the model, and, if one occurrence must be told from another, a `key`: what says which one, such as "the commit sha" or "the PR number". The agent then has to wait with that key, and your app publishes with it. An event without `key` is waited for and published without one.

`wait_for` takes an event from the list, its key, and optionally a time limit (`wait_until` or `wait_seconds`) with a plan in `if_no_event`. The run ends `suspended`. `publish(event, text, key=)` wakes every session waiting for that event with that key, with `"<event> (<key>): <text>"` as a notification (`"<event>: <text>"` without a key), and they stop waiting; a session that isn't waiting isn't told. If the limit comes first, the agent gets its plan back instead.

- A session can wait for several events, and for one event with several keys. Waiting again for the same event and key replaces the wait. `cancel_wait` or `stop()` cancels it; a message from the user keeps it.
- `pending()` lists each wait as a notification with its `event` and `event_key`; `cancel()` on its id cancels it.
- Waits survive a restart. The server also has `POST /api/events` for trying it out.

### Background jobs

Give an agent `StartJob`, `JobOutput` and `StopJob` and it can run something slow, such as a build or a test suite, and get on with other work:

```python
from minimal_agent.tools.builtin import JobOutput, StartJob, StopJob

tools = [StartJob(), JobOutput(), StopJob()]
```

Jobs run in the session's shell, so the agent needs one (`shell=`, see [Files and shell](#files-and-shell)). `start_job` returns a job id at once. When the job ends, a hosted session gets a notification with its exit code and last lines of output; elsewhere the agent checks with `job_output`. `start_job` asks permission like `run_shell`. With `LocalShell`, jobs run in the worker's process and end when it stops, or when the session is deleted.

### The server

`App` is built on the same pieces: while it runs, a `LocalWorker` runs the agents (a `PostgresWorker` with a database; see [Running on Postgres](#running-on-postgres)) and `app.client` is the `SessionClient` its routes use. Your own routes can use it too, for example a webhook that calls `request.app.client.notify(...)`.

| Route | Does |
|---|---|
| `POST /api/sessions/{id}/messages` | `send()`. Body: `message`, optional `attachments`, `reasoning`, `effort`, `dedupe_key`. Returns `202 {"item_id"}` |
| `GET /api/sessions/{id}/messages` | `state()`: `messages`, `pending`, `awaiting_approval`, `running`, `seq` |
| `GET /api/sessions/{id}/events?after=N` | `watch()` as server-sent events. Each event's name is its type, its id is its `seq`, its data is the whole event |
| `POST /api/sessions/{id}/stop` | `stop()` |
| `POST /api/sessions/{id}/compact` | `compact()`. Returns `202 {"item_id"}`; `compaction.started` and `compaction.done` follow on the events |
| `DELETE /api/sessions/{id}/items/{item_id}` | `cancel()` a queued item |
| `POST /api/sessions/{id}/approvals/{tool_call_id}` | `approve()` or `deny()`. Body: `{"allowed": true}`. Returns `202 {"item_id"}`, or `404` if the call isn't waiting |
| `POST /api/events` | `publish()`. Body: `event`, `text`, optional `key`. Returns `{"session_ids"}` |
| `DELETE /api/sessions/{id}` | `delete()`. `409` while the agent runs |

To follow a session from a page: read `GET .../messages`, then watch `.../events?after=<seq>`. If the stream drops, read again and watch from the new `seq`; seq starts over when the server restarts.

### Running on Postgres

By default, sessions are kept in files and one process runs them. With Postgres, any number of processes share the sessions: a web app and a few workers, on one machine or many. Any of them can run any session, so you can add workers when it's busy and deploy without losing a run.

```bash
pip install "mini-agent-kit[server,postgres]"
```

Any Postgres works: one you already run, a managed one (Neon, Supabase, RDS), or one in Docker:

```yaml
# compose.yaml — `docker compose up -d`
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: agents
      POSTGRES_PASSWORD: agents
      POSTGRES_DB: agents
    ports:
      - "5432:5432"
    volumes:
      - postgres:/var/lib/postgresql/data
volumes:
  postgres:
```

Pass its URL where you'd use files:

```python
# app.py: the API and chat UI. It runs sessions too.
app = App(agents=agent, database="postgresql://agents:agents@localhost:5432/agents")
app.serve()
```

```python
# worker.py: runs sessions, with no web server. Start as many as you like.
import asyncio

from minimal_agent.postgres import run_worker

asyncio.run(run_worker(agent, database="postgresql://agents:agents@localhost:5432/agents"))
```

```python
# Anywhere else, such as a webhook handler or a script: talk to the agents.
async with SessionClient(agent, database="postgresql://agents:agents@localhost:5432/agents") as client:
    session_id = await client.create()
    await client.send(session_id, "hi")
```

There's nothing to set up in the database. On startup, the tables are created in a schema of their own, `minimal_agent`, apart from your app's tables. When you upgrade the package, they're brought up to date the next time it starts.

Things to know:

- **Every process needs the same agents.** Use the same names and the same tools: any worker may run any session.
- **Local files, shells and jobs stay on their machine.** A session may run on a different worker each time, and each worker has its own disk and processes: a `LocalFiles` folder, a `LocalShell` and its jobs, and the session's `state_dir`. Give `LocalFiles` a folder every worker mounts if file work must follow the session.
- **Connect directly, or through a pooler in session mode.** A worker holds a lock on its connection for as long as it runs a session, and PgBouncer's default transaction mode breaks that.
- **Stopping a worker is safe.** On Ctrl+C or SIGTERM (`docker stop`), its runs stop at their next step, and another worker carries them on.
- **Failures are retried.** An error around the agent, such as the database going away, is retried 5 times with backoff, then the items are marked failed. Errors inside the agent end the run, as with files.
- **Connection problems say what's wrong.** If startup can't reach the database, it raises `DatabaseConnectionError`, for example `Can't connect to Postgres at localhost:5432/agents: nothing answered there. Is Postgres running?`

[example/postgres](../example/postgres/) runs all of this in Docker: Postgres, the app, and two workers.

## Concepts

![minimal-agent](../docs/images/minimal-agent-overview.png)

### Agent

The `Agent` is the core loop. It takes an LLM, a list of tools, and a prompt that defines its personality. Each call to `agent.run(context)` drives a decide-act-observe cycle: ask the LLM what to do → execute tool calls → feed results back → repeat until the LLM is done or `max_turns` is hit.

The agent owns its **identity** — the same agent instance can drive many sessions, and every session inherits its prompt and behavior.

### Session

A `Session` is a single conversation. It holds the message history and metadata (model, backend, timestamps, token usage). Sessions are created with `agent.create_session()` and resumed with `agent.load_session()` — the factories stamp the agent's identity onto the session, so the prompt template and settings are always consistent. `create_session(variables={...})` gives the session its own values for the template (see [System Prompt](#system-prompt)).

Where sessions live — and how they're recorded — is a `SessionManager`. A default one records under `.minimal_agent/sessions/`; construct one only to change policy:

```python
from minimal_agent import SessionManager

agent = Agent(llm=llm, tools=[...],
              session_manager=SessionManager(base_dir=Path("/srv/sessions")))
recent = agent.session_manager.list_sessions()
```

Every session records itself as it runs: the transcript (`messages.jsonl`), a timeline of everything that happened (`events.jsonl`), and a byte-exact audit of every LLM call (`calls.jsonl` + `blobs/`). Token usage — including usage from any sub-agents — is accounted into `session.json` automatically.

### Context

`Context` is the agent's view of the conversation. It wraps a `MessageStore` (append-only message log) with the session's prompt and a projection strategy. Each LLM call goes through `context.assemble()`, which prepends the prompt and projects the history. Nothing else is added: the model sees the messages as stored, so its input only grows at the end, which is what prompt caching needs. The prompt is rendered from the agent's template at the start of the session's first run (see [System Prompt](#system-prompt)); `get_messages()` is the same list without any I/O.

The **projection** is the seam between the two: the store is the durable transcript, and `context.project()` decides which of it the model actually sees. It returns everything by default. `CompactingContext` summarizes the older part of a long session and sends the summary in its place; or subclass `Context`, override `project()`, and hand the class to the agent to shape history yourself — a sliding window, a token budget, tool-result decay. See [Manage the context window](#6-manage-the-context-window).

### Session view

`SessionView` is the session as seen *from inside* — the handle every tool invocation (`ctx.session`) receives, and the prompt's built-in variables are gathered from. Its facets:

| Facet | What it is |
|---|---|
| `session.files`, `session.shell` | Where the agent *acts*: the session's files and shell, or `None` (see [Files and shell](#files-and-shell)) |
| `session.state_dir` | Where the agent *remembers* — a per-session directory (`<session_dir>/state/`), yours to write, never touched by the framework, re-attached on `load_session()` |
| `session.transcript` | The conversation so far, read-only, with a `tool_calls(name=...)` helper |
| `session.events` | The session's event emitter — fire-and-forget, lands in `events.jsonl` |
| `session.id` | The session's id (`None` for a bare, unrecorded `Context`) |
| `session.variables` | The host's variables for the session, read-only (see [System Prompt](#system-prompt)) |
| `session.spawn(...)` | Open a recorded child scope for a nested agent (see [Scope](#scope), next) |

Everything session-specific reaches a tool through the view, per call — never through its constructor. That's what makes tools stateless objects: one instance safely serves every session its agent runs, even concurrently. An unrecorded `Context()` still gets a fully functional view (tempdir-backed `state_dir`, empty transcript), so the same code runs everywhere — it just doesn't persist.

### Scope

A `Scope` is one node in a session's recording tree. Concretely: one directory in the session's on-disk layout (the tree under [Observability](#observability)), plus the writers that fill it — the transcript (`messages.jsonl`), the timeline (`events.jsonl`), and the call audit (`calls.jsonl`). Bundling them in one object is what guarantees everything about one agent lands in the same directory.

The session root is a scope. A tool that runs its own agent opens a *child scope* under it (`ctx.session.spawn(...)`), which allocates `agents/<agent-id>/` inside the session directory with the identical artifact kit — full transcript, timeline, and call audit for the nested agent, linked to the exact tool call that spawned it. The child scope also builds the nested agent's `Context` (`scope.new_context(...)`): the conversation is born already wired to the child's own files, so it cannot record into the wrong directory.

You only touch scopes when writing a tool that embeds an agent; everything else records itself.

### Files and shell

The file tools (`read_file`, `write_file`, `edit_file`, `glob`, `grep`) work on the session's **files**, and `run_shell` and the job tools on its **shell**. The tools are built with nothing. The agent says what each session gets:

```python
from pathlib import Path

from minimal_agent import Agent, LocalFiles, LocalShell
from minimal_agent.tools.builtin import Glob, Grep, ReadFile, RunShell, WriteFile

repo = Path("/Users/me/my-repo")
coder = Agent(
    llm=llm,
    tools=[ReadFile(), WriteFile(), Grep(), Glob(), RunShell()],
    files=LocalFiles(repo),
    shell=LocalShell(repo),
)

notes = Path("/data/notes")
research_bot = Agent(
    llm=llm,
    tools=[ReadFile(), WriteFile(), Grep()],
    files=lambda session_id: LocalFiles(notes / session_id),
)

support_bot = Agent(llm=llm, tools=[])
```

- The coding agent: every session works on your repo. The `LocalShell` you pass is a template: each session gets a shell of its own that starts there (`shell.for_session()`), so a `cd` in one session is never seen in another.
- The research bot: a function from the session's id gives each session its own folder. No shell.
- The support bot: no files and no shell. A file or shell tool given to it fails with "This session has no files" or "...no shell".

Pass an object when every session gets the same thing, and a function from the session's id when the answer depends on the session. For files per user, the function looks up who owns the session id and returns that user's folder. What it returns is what the session can see: the SDK doesn't know your users, so giving each session the right folder (or, with a sandbox, the right volume) is up to your app. The agent makes each session's files and shell once per session in a process, the first time the session runs, so a shell keeps its state between runs. Deleting the session (`client.delete()`) closes its shell and stops its jobs.

The model sees paths relative to the root of the files, such as `notes/todo.md`. An absolute path inside the root works too; one outside it is refused. `edit_file` and `write_file` refuse a file the session hasn't read, or that changed since it read it.

`Files` and `Shell` are interfaces (`minimal_agent.files`, `minimal_agent.shell`), so files can live anywhere: write a class with the same methods as `LocalFiles` (`info`, `read`, `write`, `delete`, `glob`, `search`) over S3 or a database. A shell needs a machine, such as a sandbox per session.

### Tools

Tools are how the agent interacts with the world. Each tool is a class that inherits from `BaseTool` and defines an input schema (Pydantic model) and an `invoke()` method. The framework handles argument parsing, validation, permission checks, and error handling — your tool just does its job.

**Built-in tools:**

| Tool | What it does |
|---|---|
| `ReadFile` | Read files with optional offset/limit |
| `WriteFile` | Create or overwrite files |
| `EditFile` | Replace one exact piece of a file |
| `RunShell` | Execute shell commands with timeout and permission checks |
| `Grep` | Search file contents (ripgrep, with `LocalFiles`) |
| `Glob` | Find files by name pattern |
| `Sleep`, `CancelSleep` | Pause a hosted session until a set time, then carry on (see [Letting the agent sleep](#letting-the-agent-sleep)) |
| `AskUser` | Ask the user a question and wait for the answer (see [Letting the agent ask you](#letting-the-agent-ask-you)) |
| `WaitFor`, `CancelWait` | Pause a hosted session until an event your app publishes (see [Waiting for an event](#waiting-for-an-event)) |
| `StartJob`, `JobOutput`, `StopJob` | Run a shell command in the background (see [Background jobs](#background-jobs)) |

### MCP tools

Tools from any [MCP](https://modelcontextprotocol.io) server can sit alongside the built-ins — same dispatcher, same permission flow, same observability. Requires the mcp extra (`pip install "mini-agent-kit[mcp]"`).

Servers are entries in the ecosystem-standard `mcpServers` format that MCP marketplaces publish, so a server's install snippet pastes in unchanged:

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

Entries with `command` run as stdio subprocesses; entries with `url` connect over streamable HTTP. `${VAR}` references are expanded from the environment when the server connects and saved as written, so tokens can stay in `.env`.

`MCPServers` keeps the servers in the "mcp" setting connected and hands their tools to agents. It's an async context manager: entering connects the saved servers, leaving closes them. `add(name, entry)` connects and saves only if that worked, `remove(name)` and `reconnect(name)` do what they say, and `status()` reports each server, with the error of one that failed. The tools sit beside each agent's own (`agent.set_mcp_tools()`); a run that's going keeps the tools it started with, and the next run gets the new set.

```python
from minimal_agent.settings_store import FileSettings, MemorySettings
from minimal_agent.tools.mcp import MCPServers

agent = Agent(llm=llm, tools=my_tools)

# FileSettings(".minimal_agent") reads and saves .minimal_agent/mcp.json;
# MemorySettings() keeps servers only while this runs.
async with MCPServers(MemorySettings(), agents=[agent]) as mcp:
    await mcp.add("fs", {"command": "npx",
                         "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]})
    ...   # agent.run(...) now has mcp__fs__* tools
```

`App` does this for you: it opens `MCPServers` on its settings folder at startup (`app.mcp_servers`), and the UI's Settings adds and removes servers through `/api/mcp-servers`.

Remote tool names are prefixed `mcp__<server>__<tool>` so nothing collides. The server's own JSON Schema is shipped to the model verbatim, and the server validates arguments authoritatively — a bad call comes back as an ordinary tool error the model can correct. Tools the server declares read-only (`readOnlyHint`) skip permission prompts; everything else asks through the session's `permission_callback` unless its entry sets `"require_permission": false`.

### Spawning sub-agents

The built-in `spawn_agents` tool lets the orchestrator LLM fan work out to concurrent sub-agents. Each sub-agent is a fully separate `Agent` with its own isolated `Context` — it doesn't share history with the orchestrator or with other sub-agents. It runs to completion inside the tool call and returns its final text as the tool result. It works on the session's files and shell. Sub-agents cannot spawn further sub-agents (the tool excludes itself from any sub-agent's tool set, so there's no recursion).

Wire it up like any other tool, but it needs the orchestrator's `LLM` and a name→tool map so it knows what it's allowed to hand out:

```python
from pathlib import Path

from minimal_agent import LLM, Agent, LocalFiles
from minimal_agent.tools.builtin import Glob, Grep, ReadFile, SpawnAgents

llm = LLM(model="gpt-4o", backend="openai")
workspace = Path.cwd()

builtin_tools = [ReadFile(), Grep(), Glob()]
tools_by_name = {t.name: t for t in builtin_tools}

spawn_agents = SpawnAgents(
    llm=llm,                        # sub-agents reuse the orchestrator's LLM
    available_tools=tools_by_name,   # pool sub-agents can be given tools from
)

agent = Agent(
    llm=llm,
    tools=[*builtin_tools, spawn_agents],
    files=LocalFiles(workspace),
)
```

The orchestrator LLM decides at call time how many sub-agents to spawn, what each one's task is, and which tools (by name) each gets — up to 10 concurrently. Each `SubAgentSpec` accepts:

| Field | Meaning |
|---|---|
| `task` | Self-contained instructions — the sub-agent sees *only* this task, no orchestrator history |
| `tools` | Tool names from `available_tools` to hand out; `None` gives it everything except `spawn_agents` itself |
| `max_turns` | Agent-loop turn cap for this sub-agent (1–20, default 5) |

Results come back concatenated, each labeled `[Sub-agent N: <task>]`, with failures captured inline as `ERROR: <type>: <message>` rather than raised — a crashing sub-agent doesn't take down the others or the orchestrator.

Every sub-agent is fully recorded under the session's `agents/` directory: its own transcript, timeline, and call audit, plus an `agent.json` naming who spawned it, its task, final status, and token usage. The parent session's timeline gains `agent.spawn` / `agent.end` events, and sub-agent usage rolls up into the session's totals — nothing an agent does in a session is off the record.

If you write your own tool that runs an agent inside it, ask the session view for a child scope and you get the same recording:

```python
async def invoke(self, args, ctx: ToolContext) -> str:
    with ctx.session.spawn(
        spawned_by=self.name, task=args.task, tool_call_id=ctx.tool_call_id
    ) as scope:
        # the scope builds the sub-agent's context: its conversation and
        # events record into the child's own directory, never the parent's
        context = scope.new_context(behavior_prompt=...)
        context.add(Message(role=Role.USER, content=args.task))
        async for msg in my_agent.run(context):
            ...
    return final_answer
```

The child scope allocates its directory, records the nested run end to end, and closes with a truthful status (`completed` / `error` / `abandoned`) even if the body raises. Under a bare `ToolContext()` (unit tests), the same code runs unrecorded.

### Reasoning

To turn on a model's reasoning ("thinking"), give the agent a `ReasoningConfig`. Providers differ on how you enable reasoning and what field the trace comes back on, so you supply both:

```python
from minimal_agent.llm import ReasoningConfig

agent = Agent(
    llm=llm,
    tools=[...],
    reasoning=ReasoningConfig(
        request_params={"reasoning_effort": "high"},  # how to turn thinking on
        response_field="reasoning",                   # where the trace comes back
    ),
)
```

The reasoning trace then rides on each assistant message as `message.reasoning` (and on streamed chunks as `chunk.reasoning`, arriving before the answer):

```python
async for message in agent.run(session.context):
    if message.role == Role.ASSISTANT:
        if message.reasoning:
            print("thinking:", message.reasoning)
        print("answer:", message.content)
```

Settings for common providers:

| Provider | `request_params` | `response_field` |
|---|---|---|
| OpenAI reasoning models (o-series, gpt-5.x) | `{"reasoning_effort": "high"}` | `"reasoning"` |
| OpenRouter | `{"reasoning_effort": "high"}` | `"reasoning"` |
| Qwen (DashScope) | `{"enable_thinking": True}` | `"reasoning_content"` |
| Local llama.cpp | `{}` — many models think by default | `"reasoning_content"` |

If `message.reasoning` comes back empty, the `response_field` usually doesn't match what your provider returns — try `reasoning_content` instead of `reasoning`, or vice versa.

### Observability

Sessions record what happens as they run — no wiring needed. Everything that happens in a session, including every sub-agent, lands in one directory tree:

```
.minimal_agent/sessions/<session-id>/
├── session.json     # identity, aggregate usage (sub-agents included)
├── messages.jsonl   # the conversation
├── events.jsonl     # the timeline: one timestamped event per line
├── calls.jsonl      # one provenance record per LLM call
├── blobs/           # content-addressed system prompts and tool schemas,
│                    # shared by every agent in the session
├── state/           # user land: written via session.state_dir, never touched
│                    # by the framework
└── agents/          # one directory per nested agent
    └── a-3f9c21ab/
        ├── agent.json       # who spawned it, task, status, usage, model
        ├── messages.jsonl   # the sub-agent's full transcript
        ├── events.jsonl     # its own timeline
        └── calls.jsonl      # its own call audit
```

`events.jsonl` answers *"what happened, when?"* — a run started, a call took 2.7s and used 876 tokens, a tool was denied after 8 seconds of deliberation, a sub-agent was spawned and completed. `calls.jsonl` + `blobs/` answer *"what exactly did the model see?"* — every call's full input (system prompt, projected messages, injected live blocks, tool schemas) is reconstructible, byte-exactly, from the session directory alone. Both guarantees hold for every agent in the tree: a sub-agent's record is the same shape as the main agent's, just one directory down.

Read it back with the audit API:

```python
from minimal_agent import (
    find_agent_scope,
    reconstruct_call,
    run_summaries,
    single_run,
)

# The cheap index: one summary row per run (id, model, status, calls) —
# reads runs.jsonl, reconstructs nothing. Pick the run you want, then
# drill in.
for s in run_summaries(session.session_dir):
    print(s.run_id, s.status, f"{s.calls} calls")

# One run, fully expanded — its calls, each carrying its full input,
# response, latency, usage, tool executions, and any sub-agents it
# spawned. Returns None for an unknown run_id.
run = single_run(session.session_dir, "r-4c7d01ab")
for call in run.calls:
    print(f"  {call.call_id}: {call.latency_ms}ms, "
          f"{len(call.input.messages)} input messages")
    for agent in call.spawned_agents:
        print(f"    spawned {agent.agent_id}: {agent.task} → {agent.status}")

# A spawned sub-agent records the same kit under its own scope. Resolve it
# by id (at any nesting depth) and the same readers apply, one level down.
scope = find_agent_scope(session.session_dir, "a-1434198a")
for s in run_summaries(scope):
    sub_run = single_run(scope, s.run_id)

# Or one call's exact input, verified against its recorded hash. Works
# on the session root and on any agents/<id>/ directory alike.
call = reconstruct_call(session.session_dir, "r-4c7d01ab:c1")
assert call.verified
call.messages   # exactly what the model saw, in order
```

Recording is fire-and-forget — it can never fail or slow a run — and a bare in-memory `Context()` records nothing. Because system prompts and tool schemas are content-addressed, *"the agent behaves differently since yesterday"* is answered by diffing two blobs.

### System Prompt

The prompt is a [Jinja](https://jinja.palletsprojects.com/) template, rendered once per session. Everything that happens after that is a message in the history. A plain markdown file is a valid template: it renders as written.

The template renders with two kinds of variables:

- **The host's variables**, given when the session is created and saved with it: `agent.create_session(variables={"plan": "pro"})`, `client.create("support", variables=...)` or `POST /api/sessions` with `{"variables": {...}}`. They must be plain data: text, numbers, true/false, null, and lists and dicts of those.
- **Built-in variables**, gathered from the session by the framework:

| Variable | What it holds |
|---|---|
| `workspace` | `{"root", "platform", "date", "is_git", "has_files"}`: where the agent acts. `root` and `platform` are `None` without a shell |
| `agents_md` | `AGENTS.md` at the root of the session's files, with `@path` lines replaced by that file. `""` without one |
| `git_status` | `{"branch", "status": [...], "more", "commits": [...]}`, as of the session's start. `{}` outside a git repo |
| `directory_tree` | A file tree of the shell's root, 3 levels deep, up to 200 lines |
| `skills` | `[{"name", "description"}, ...]` for the agent's skills (see [Skills](#skills)) |

Each built-in has a **partial** that formats it the default way, and renders nothing when it's empty:

```markdown
{# support.md #}
You are the support assistant for Acme's customer portal.
{% include "returns.md" %}
{% if plan == "enterprise" %}{% include "enterprise_sla.md" %}{% endif %}

{% include "builtin/workspace.md" %}
{% include "builtin/agents_md.md" %}
```

Includes come from the template's own folder, and `builtin/...` names the framework's partials (`workspace`, `agents_md`, `git_status`, `directory_tree`, `skills`). The agent gathers only the built-ins its template uses, so a template without `git_status` never runs git. The default prompt ([agent/defaults/behavior.md](src/minimal_agent/agent/defaults/behavior.md)) is the software engineer plus all five partials; copy it to start your own.

Rules worth knowing:

- **A name the template uses but nobody gave fails the session's first run**, naming it, rather than rendering as nothing. For an optional host variable, write `{% if locale is defined %}`.
- **Text in variables is inserted as text, never rendered.** An `AGENTS.md` containing `{{ }}` is safe.
- **Block tags leave no blank lines** (Jinja's `trim_blocks` and `lstrip_blocks` are on), so `{% if %}` can go on a line of its own. Write literal braces inside `{% raw %}...{% endraw %}`.
- **Put fixed text first and per-session text last.** Sessions then share the longest identical beginning, which providers cache.
- **The prompt doesn't change mid-session.** For something that happens later, add a message instead, such as `client.notify(session_id, "The user upgraded to enterprise.")`. After a compaction the next run renders it again, picking up changes to AGENTS.md and the rest, since compaction breaks the cache anyway.
- **A resumed session reuses the prompt it rendered**, as long as the agent's template is the same. A new template is rendered at the next run.

To see what a session would get without starting one:

```bash
minimal-agent render support.md --var plan=enterprise --workspace .
minimal-agent render --workspace .   # the default prompt
```

It prints the rendered prompt, then says on stderr which built-ins it gathered and which names the template uses that weren't given.

### Skills

Skills are reusable prompts stored as markdown files on disk. Instead of baking every specialized instruction into the system prompt, you write a `SKILL.md` per task (e.g. "create a git commit", "review a PR") and the agent loads it on demand.

The model sees a lightweight list of available skills (just names + descriptions) in its system prompt. When one is relevant, it calls the built-in `skill` tool to load the full instructions. This is the same two-phase pattern Anthropic's own agents use — cheap metadata always, expensive prompt only when needed. See the official [Agent Skills Specification](https://agentskills.io/specification) for the file format.

Skills are discovered when you pass `skills_from` to the `Agent`: a folder, such as your project. Drop a skill at `.minimal_agent/skills/<name>/SKILL.md` there or in a folder above it (or `~/.minimal_agent/skills/` for user-level skills), and it shows up in the agent's skill list. Project-level skills shadow user-level skills with the same name.

## Building a Custom Agent

The default agent is a software engineer, but you can build anything. Here's a code review agent with a custom prompt and no shell access:

### 1. Write the prompt

Create a markdown file with instructions for the LLM. The include lines at the end give it the workspace and git status (see [System Prompt](#system-prompt)); leave a line out and the model doesn't get that piece.

```markdown
<!-- review_agent.md -->
You are a code review assistant. You help developers improve their code
by finding bugs, suggesting simplifications, and enforcing project conventions.

# Tool usage

- Use grep and glob to understand the codebase before commenting.
- Use read_file to see the full context of files mentioned in a review.
- Do not modify any files. You are read-only.

# Style

- Be direct. Say what's wrong, why, and how to fix it.
- Cite specific line numbers when pointing out issues.

{% include "builtin/workspace.md" %}
{% include "builtin/git_status.md" %}
```

### 2. Build the agent

Point the agent at your prompt file. Since this isn't a general coding agent, we skip the shell and write tools.

```python
from pathlib import Path

from minimal_agent import LLM, Agent, LocalFiles, LocalShell
from minimal_agent.tools.builtin import Glob, Grep, ReadFile


llm = LLM(model="gpt-4o", backend="openai")
workspace = Path.cwd()

agent = Agent(
    llm=llm,
    tools=[ReadFile(), Grep(), Glob()],
    prompt=Path("review_agent.md"),
    files=LocalFiles(workspace),
    shell=LocalShell(workspace),
)
```

The `git_status` built-in runs git in the session's shell. Without `RunShell`, the model itself can't run commands. Git status is a snapshot from the start of the session; the partial says so, and the model checks the current state with its tools when it matters.

Run `minimal-agent render review_agent.md --workspace .` to see the prompt a session would get.

### 3. Write a custom tool

Tools are just async classes with a Pydantic schema. Here's a minimal example:

```python
from pydantic import BaseModel, Field

from minimal_agent import BaseTool, ToolContext


class GreetInput(BaseModel):
    """Say hello to someone."""
    name: str = Field(..., description="The person's name")


class Greet(BaseTool[GreetInput, str]):
    name = "greet"
    input_schema = GreetInput

    async def invoke(self, args: GreetInput, ctx: ToolContext) -> str:
        return f"Hello, {args.name}!"

    def render_result_for_assistant(self, out: str) -> str:
        return out
```

The `input_schema` docstring becomes the tool description the LLM sees. Field descriptions become parameter descriptions. That's all the LLM needs to know how to call your tool.

**Optional hooks you can override:**

- `validate(args, ctx)` — reject bad inputs before execution
- `needs_permission(args)` — return `True` if this invocation needs user approval
- `permission_description(args)` — what the call will do, as the user reads it when asked
- `render_result_for_assistant(out)` — control what the LLM sees as the tool result

`ctx.session` is the [session view](#session-view) — read the conversation so far (`ctx.session.transcript`), remember things across calls and runs (`ctx.session.state_dir`), or spawn a recorded sub-agent (`ctx.session.spawn(...)`). Keep session state out of your tool's constructor: one tool instance serves every session its agent runs.

### 4. Give each session its own variables

One agent can serve many users, each with a prompt of their own. Pass the values when the session is created; they're saved with it, so a resumed session renders the same prompt.

```markdown
{# assistant.md #}
You are the assistant for Acme's customer portal.
{% include "policies.md" %}
{% if role == "admin" %}{% include "admin_guide.md" %}{% endif %}
{% if locale is defined %}Answer in {{ locale }}.{% endif %}

<user>
Plan: {{ plan }}
</user>
```

```python
session = await agent.create_session(variables={"role": "admin", "plan": "pro"})
# or, hosted:
session_id = await app.client.create("assistant", variables={"role": "admin", "plan": "pro"})
```

Tools read them as `ctx.session.variables`. Three things to keep in mind:

- **The prompt is not access control.** "Only admins may issue refunds" doesn't stop a non-admin's session from calling the refund tool. Check in the tool or the permission callback.
- **Text the user controls lands in the system prompt.** Keep it short and in a labeled block like `<user>`, or out of the prompt.
- **No secrets.** Variables are saved with the session and appear in the prompt, so the model can repeat them. Pass an id the tools can use instead.

A built-in's name (`workspace`, `skills`, ...) can't be used for a host variable, and a value that isn't plain data is refused when the session is created.

### 5. Write a skill

Skills are markdown files with YAML frontmatter. The frontmatter gives the skill a name and a one-line description (this is what the model reads to decide when to use it); the body is the full prompt the model follows once the skill is invoked.

```markdown
<!-- .minimal_agent/skills/commit/SKILL.md -->
---
name: commit
description: Create a well-structured git commit with a conventional message. Use when the user asks to commit staged changes.
---

# Creating a commit

1. Run `git status` and `git diff --staged` to see what's being committed.
2. Write a commit message in conventional-commits style (`feat:`, `fix:`, `refactor:`, etc.).
3. Keep the subject under 72 characters. Add a body if the change needs context.
4. Run `git commit -m "<message>"` and report the resulting commit hash.
```

Two frontmatter fields are required:

- `name` — 1–64 chars, lowercase letters, numbers, and hyphens only. **Must match the parent directory name.**
- `description` — 1–1024 chars. This is what the model sees in the skill list, so make it specific enough that the model knows when to invoke the skill.

Optional fields (`license`, `compatibility`, `metadata`, `allowed-tools`) are described in the [official specification](https://agentskills.io/specification).

Skills are discovered from two roots, in priority order:

1. **Project-local:** `.minimal_agent/skills/<name>/SKILL.md` in the `skills_from` folder or any folder above it. A skill defined at the repo root is found from any subdirectory.
2. **User-level:** `~/.minimal_agent/skills/<name>/SKILL.md`. Available across every project.

Project-level skills shadow user-level skills with the same name (case-insensitive). Shadowed skills are still tracked so you can see what's being overridden.

#### Enabling skills

Skills are enabled when you pass `skills_from` to the `Agent`, the folder to look in:

```python
agent = Agent(
    llm=llm,
    tools=[...],
    skills_from=Path.cwd(),
)
```

The agent scans for skills once at construction, registers the built-in `skill` tool, and gives the skill list to the prompt as the `skills` variable. `{% include "builtin/skills.md" %}` places it as a `<skills>` block; a template that doesn't use `skills` gets that block at the end. Without `skills_from`, the agent has no skills.

#### How the model uses a skill

The model reads the skill list in its system prompt, decides a skill matches the user's request, and calls the `skill` tool with the skill name. The tool reads the full `SKILL.md` from disk and returns its contents as the tool result. The model then follows those instructions for the rest of the turn.

This is progressive disclosure: the skill list costs ~100 tokens, but the full prompt is only loaded when it's actually needed. You can have dozens of skills available without paying the token cost of any specific one until the model decides to use it.

Skills can reference additional files (`scripts/`, `references/`, `assets/`) alongside the `SKILL.md` — the skill prompt just tells the model to read them with its existing tools. See the [official specification](https://agentskills.io/specification) for the full directory layout and progressive-disclosure pattern.

### 6. Manage the context window

Long conversations eventually outgrow the model's context window. `max_turns` doesn't help — it caps LLM *calls*, not tokens. The lever is the **projection**: the store is the durable transcript, and `Context.project()` decides which of it the model actually sees on each call. It returns everything by default.

#### Compaction

`CompactingContext` summarizes the older part of a session once it gets big, and sends the summary in its place. Its limits are fractions of the model's context window; subclass it to set your own:

```python
from minimal_agent import Agent, CompactingContext


class SweContext(CompactingContext):
    compact_at = 0.7  # compact when the prompt reaches this much of the window (default 0.8)
    keep_recent = 0.1  # keep this much of the window in the newest messages, word for word (default 0.15)
    context_window = 200_000  # optional: the window in tokens, instead of asking the model's backend


agent = Agent(llm=llm, tools=[...], context_cls=SweContext)
```

How it works:

- **The window.** Unless `context_window` is set, it's `await llm.context_window()`, found once per model. OpenRouter's public model list gives the `context_length` of its own models and of OpenAI's, as `openai/<model>` (OpenAI's API doesn't say); the list is fetched once per process, with no key and no model name sent. Anthropic is asked for `max_input_tokens`, and on `localhost` a vLLM (`max_model_len`), LM Studio (the loaded context) or llama.cpp (`n_ctx`) server. A model none of these know is assumed to take `DEFAULT_CONTEXT_WINDOW`, 1,000,000 tokens, until a refusal names the real limit ("maximum context length is 128000 tokens"); from then on that is the window.
- **When.** After each call, the context keeps the prompt size the backend reported (`usage.prompt_tokens`), and the session saves it in `session.json` as `last_call`, so a resumed session (and the worker's next turn) knows it too. Before each call it adds an estimate, four characters a token, for the messages since. At `compact_at` of the window it compacts before sending.
- **The cut.** The latest assistant message with at least `keep_recent` tokens from it to the end. The loop answers every tool call before the next LLM call, so a cut there never separates a call from its result.
- **The summary.** Everything before the cut goes to the run's own model as a plain-text transcript (long tool results clipped), with `summary_prompt` as the system prompt. The call is recorded like a sub-agent: an `agent.spawn` with `spawned_by: "compaction"`, then `context.compacted` on the session's trace. If the model refuses the transcript as too long, its first half is summarized, then that summary with the second half.
- **What's stored.** The summary is appended to the store as a user message with `message.compaction` set (`through`, `tokens_before`, `reason`). Nothing is deleted. From then on `project()` sends the summary, then the messages from the cut on. The next compaction summarizes the previous summary and what came after it.
- **Too long anyway.** When the backend refuses a call as too long (`ContextLengthExceeded`, recognized for OpenAI, OpenRouter, Anthropic, vLLM and llama.cpp), the context compacts and the call is tried once more. The trace has a `call.failed` before it. The window is then taken as the limit the refusal names or, failing that, as smaller than the prompt that didn't fit. For a model whose window isn't known this is how the first compaction comes, so set `context_window` to compact before a refusal instead.
- **On demand.** `client.compact(session_id)` (`POST /api/sessions/{id}/compact`) compacts once the current run ends; the feed reports `compaction.started` and `compaction.done`. The web UI has a Compact button for agents whose sessions compact.

`Agent.run()` yields a summary it makes mid-run, so a host can show it; the worker publishes it as `compaction.done`. The projection only picks stored messages, so every call is still recorded as store ranges and replays exactly.

#### Your own projection

To shape history another way, subclass `Context`, override `project()`, and pass the class to the agent:

```python
from minimal_agent import Agent, Context, Message


class WindowedContext(Context):
    """Pin the task, keep the last 40 messages, drop the middle."""

    def project(self) -> list[Message]:
        msgs = self._store.messages
        if len(msgs) <= 40:
            return msgs
        return msgs[:1] + msgs[-40:]


agent = Agent(llm=llm, tools=[...], context_cls=WindowedContext)
```

That's the whole seam. The class is part of the agent's **identity**, like its prompt and tools, so it reaches every context the agent mints — sessions it creates, sessions it resumes, and sub-agents it spawns (each sub-agent uses *its own* agent's class, not its parent's).

Note the pin. A naive `msgs[-40:]` drops the *first* user message — the actual task — which is the one message you can never afford to lose.

**The contract.** `project()` must not mutate the store: the store is the durable transcript, the projection is only a view of it. Filter and copy. It's called on every LLM call, so keep it cheap.

Because it's a class and not a callable, you can override the rest of `Context` too. `add()` is the write path — every message enters the conversation through it, which makes it the place to redact secrets *before* they reach `messages.jsonl`, or to keep a running token count as messages land:

```python
class RedactingContext(Context):
    def add(self, msg: Message) -> None:
        if isinstance(msg.content, str):
            msg = msg.model_copy(
                update={"content": SECRET_RE.sub("[REDACTED]", msg.content)}
            )
        super().add(msg)
```

`assemble()` is `async`, so a subclass can do real work per call — consult a token budget against the model's true limit, fetch from a vector store, summarize when the transcript crosses a threshold. It gets the run's LLM as `assemble(llm=...)`. Three more hooks are how `CompactingContext` works, and do nothing on `Context`: `record_usage(usage)` after each call, `restore_last_call(last_call)` when a session is loaded, and `on_overflow(llm)` when the backend refuses a call as too long (return `True` once `project()` returns less, to have the call tried again). And since a subclass gets `self._session.state_dir` (a real directory the framework never touches), it can cache what it computes and survive a resume.

#### Projection and the audit trail

Every LLM call records which slices of the store it sent, so `reconstruct_call()` can rebuild the exact model input and verify it against a hash (see [Observability](#observability)). A projection that **selects** stored messages — windows, filters, budgets, pins — is recorded as store-index ranges and stays fully reconstructible, even when the ranges are disjoint.

A projection that **rewrites or synthesizes** messages (a summary it makes up on the fly, an elided tool result — anything the store doesn't literally contain) is recorded by value: those messages go into `blobs/`, the record refers to them in the order the model saw them, and the call still replays exactly. Records written before this (`projected: null`, from early versions) are reported non-reconstructible, with a reason. `CompactingContext` needs neither: its summaries are stored messages, so its calls are all ranges.

#### Resuming

The Context class is persisted in `session.json` and validated on resume. Loading a `WindowedContext` session with a plain `Context` raises `SessionConfigMismatchError` — otherwise you'd silently ship the entire transcript to the model (a context blowout and a cost spike), and the reverse would silently truncate history you believe is live.

The check compares the class's import path, so it catches a *swap*, not an *edit*: renaming or moving your Context class orphans its existing sessions (loudly), and changing the body of `project()` in place is invisible to it.
## Upgrading from 0.5

Context sources are gone; the prompt is a template (see [System Prompt](#system-prompt)).

- **`Agent(context_sources=...)` and `minimal_agent.context_sources` are removed.** Each built-in source is now a partial you include in the prompt: `GitStatusSource` is `{% include "builtin/git_status.md" %}`, and likewise `workspace`, `agents_md`, `directory_tree` and `skills`.
- **A custom prompt gets only what it includes.** Before, every agent got the workspace block, and AGENTS.md unless `context_sources` was passed. Add `{% include "builtin/workspace.md" %}` and `{% include "builtin/agents_md.md" %}` to keep them. The default prompt is unchanged in what it gives the model.
- **Git status and AGENTS.md are now part of the system prompt, as of the session's start**, instead of fresh each run. They're read again after a compaction. Tell a session about a change with `client.notify()`, or let the model check with its tools.
- **The agent isn't told the time each run any more.** Give an agent that sleeps the `CurrentTime` tool.
- **A custom context source** becomes a host variable (`create_session(variables=...)`), an `@path` import in AGENTS.md, or a tool the model calls.
- **Prompt text is read as a template**, so `{{`, `{%` and `{#` in a prompt need `{% raw %}...{% endraw %}`.
- **Saved sessions keep working.** Their transcripts never held injected blocks; a session from 0.5 renders the prompt at its next run, and its old calls still rebuild in the audit.
