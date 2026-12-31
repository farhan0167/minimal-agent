# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Dependency management uses `uv` (see [uv.lock](uv.lock) and [pyproject.toml](pyproject.toml)). Python >= 3.10.

- Install deps: `uv sync`
- Run the CLI: `python ../cli_main.py` (from repo root, with `minimal_agent` installed)
- Add a dependency: `uv add <pkg>`
- Format: `make format` (runs `uv run ruff format .`)
- Lint: `make lint` (runs `uv run ruff check .`)
- Auto-fix lint: `make lint-fix` (runs `uv run ruff check --fix .`)
- Run tests: `make test` (runs `uv run pytest`)

Ruff is the only linter/formatter. Its config lives in [pyproject.toml](pyproject.toml) under `[tool.ruff.lint]` and `[tool.ruff.format]` — enabled rule groups are `E`, `F`, `B`, `I`, `W` (with `B008` ignored).

## Testing

- Tests live in `tests/`, mirroring the source layout. pytest-asyncio is in auto mode, so `async def test_*` works without decorators.
- Run `make test` as the final step after any change that could affect behavior — new code, refactors, dependency bumps, config changes — and fix failures before handing back.
- **Skip `make test` for trivial edits** that cannot plausibly break tests: renaming a local variable, fixing a typo in a comment or docstring, editing a markdown file, touching `CLAUDE.md`, or adjusting whitespace. If in doubt, run them.

Configuration is loaded via `pydantic-settings` from environment variables and a `.env` file in the working directory. Copy [.env.example](.env.example) to `.env` and fill in `OPENAI_API_KEY` (and optionally `OPENAI_BASE_URL` to point at a local OpenAI-compatible server like vLLM / llama.cpp / LM Studio / Ollama's `/v1`).

## Style

- Prefer type-safe constructs over magic strings. Use `StrEnum`, `Literal`, or similar typed constants for fixed sets of values (e.g. `Backend.OPENAI` instead of `"openai"`). This catches typos at the type-checker level and enables autocompletion.

## Architecture

A minimal async agent framework: an **agent loop** drives an LLM that can call tools, with the LLM details abstracted behind a provider-agnostic facade. The four pillars are the agent loop, the prompt template, the tool system, and the LLM facade.

The installable package lives under `src/minimal_agent/` (src layout). The CLI (`cli/`, `main.py`) is a standalone consumer at the project root — not part of the installed package.

### Agent loop ([src/minimal_agent/agent/](src/minimal_agent/agent/))

`Agent` ([src/minimal_agent/agent/agent.py](src/minimal_agent/agent/agent.py)) owns the agent's identity and the decide-act-observe loop. Identity is defined by the prompt template (`prompt`, a `PromptTemplate` built at construction, with the skills list) and tools. `Agent.run()` is an iterative async generator: `await context.ensure_prompt_rendered()` once, emit run.start, then per iteration call the LLM with `await context.assemble()` and the tool schemas → yield the assistant message → if it contains tool calls, dispatch each via `src/minimal_agent/tools/dispatcher.py`, yield the tool-result messages → repeat. Stops when the model produces no tool calls or `max_turns` (default 10, counts LLM calls per run) is exhausted. The agent is stateless per-run; conversation state lives in `Context`, and the loop never edits the message list itself.

Sessions are created through the agent's factories — `agent.create_session(variables=...)` / `agent.load_session()` — which pass the template, never a rendered prompt, and forward model/backend from the agent's LLM. `prompt` is a `Path` (a file, whose folder its includes come from) or the template's text; without it, `DEFAULT_PROMPT` ([agent/defaults/behavior.md](src/minimal_agent/agent/defaults/behavior.md)), the software engineering agent, which includes all five built-in partials. A custom prompt gets only what it includes.

**Prompt template.** [src/minimal_agent/prompt/](src/minimal_agent/prompt/) holds `PromptTemplate` (`template.py`), the built-in variables (`built_ins.py`) and their partials (`builtin/*.md`). A template is Jinja with `StrictUndefined`, autoescape off, `trim_blocks` and `lstrip_blocks`; includes come from the prompt file's folder, and `builtin/...` from the package (looked up first). It renders with the host's variables (`SessionMeta.variables`, plain data per `check_plain`, refused with a built-in's name by `check_variables`) and the built-ins it uses: `workspace` (dict), `agents_md` (text, `@path` lines expanded one level, no size limit), `git_status` (dict, 50 status lines), `directory_tree` (text, depth 3, 200 lines), each from the `SessionView`, and `skills` (list, from the agent). `uses` is found by parsing the template and its fixed-name includes; an include with a computed name makes it gather every built-in. Empty built-ins are `""`, `[]` or `{}`, and each partial renders nothing for one. Skills the template doesn't use are appended as `builtin/skills.md`. Gathered text is inserted, never rendered. `PromptTemplate.sha256` hashes the sources it found and the skills. `minimal-agent render` (`render.py`, the package's console script) prints a rendered prompt without a session.

**Context & storage.** `Context` ([src/minimal_agent/agent/context.py](src/minimal_agent/agent/context.py)) is the agent's interface to conversation state. It composes a `MessageStore` ([src/minimal_agent/agent/message_store.py](src/minimal_agent/agent/message_store.py)) with the prompt template, the host's variables and a projection strategy (default: return all messages). `ensure_prompt_rendered()` renders the template once (Agent.run() calls it before run.start; `assemble()` calls it only if it never ran, so the prompt never changes mid-run); `restore_prompt(text)` uses a saved one; `render_again()` (CompactingContext calls it after a compaction) has the next run's start render it again. A failed render keeps nothing and is tried again. `assemble()` is the system message (the rendered prompt, none if empty) plus `project()`: nothing is injected, so the input only grows at the end, and every call rebuilds from run.start's prompt and the store's ranges. `get_messages()` stays sync and pure (no I/O, no rendering) — before the first render it has no system message. `MessageStore` is append-only; when constructed with `save=`, each append is handed to it (a `Recording.save_message`, so the session's `Storage` keeps it).

**Compaction.** `CompactingContext` ([src/minimal_agent/agent/compaction.py](src/minimal_agent/agent/compaction.py)) is a Context subclass (opt in with `context_cls=`; settings are class attributes `context_window`, `compact_at`, `keep_recent`, `summary_prompt`). `compact_at` and `keep_recent` are fractions of the window: the class's `context_window`, else `LLM.context_window()` (found once per model and kept on the client, shared by `with_model()` copies: OpenRouter's public `/models` list, fetched once per process without a key, for OpenRouter models and OpenAI ones as `openai/<model>`; Anthropic `/v1/models/{id}` `max_input_tokens`, localhost vLLM `max_model_len` / LM Studio `/api/v0/models/{id}` / llama.cpp `/props` `n_ctx`; else `DEFAULT_CONTEXT_WINDOW` = 1M; a refusal's named limit, `ContextLengthExceeded.limit`, replaces it). On overflow the window is at most the prompt that didn't fit. A summary call the model refuses is split in two halves, the second summarized with the first's summary. It uses three `Context` hooks that are no-ops on the base class: `record_usage(usage)` (the loop calls it after each call), `restore_last_call(LastCall)` (`load_session()` calls it with `SessionMeta.last_call`, the main agent's latest `prompt_tokens` and store length, which `ScopeMetaSink` reports to the root `Session` from its own call.response only), and `on_overflow(llm)` (the loop calls it on `ContextLengthExceeded`; True means retry the call once). `assemble(llm=)` gets the run's LLM. When the last prompt plus an estimate (chars/4) for messages since reaches `compact_at` of the window, `assemble()` cuts at the latest assistant message keeping `keep_recent` of it after it, summarizes the earlier messages (plus the previous summary) in a one-call child scope spawned by "compaction" (a tool-less `Agent`), and appends the summary as a user message with `Message.compaction` set (`through`, `tokens_before`, `reason`), emitting `context.compacted`. After a compaction it calls `render_again()`, so the next run renders the prompt again. `project()` returns the latest summary plus the non-summary messages from its `through` on: all stored objects, so calls stay range-reconstructible. `Message` serializes `compaction` only when set, so earlier hashes still match. A summary is never answered: `MessageStore.resume()`'s heal and the worker's `needs_reply()` look at the last message that isn't one. `Agent.run()` yields messages the context appended itself during `assemble()` (a summary), after flushing them.

**Sessions.** `Session` ([src/minimal_agent/agent/session.py](src/minimal_agent/agent/session.py)) is the user-facing root of a conversation: a `SessionMeta` dataclass (identity, model, backend, timestamps, usage), the root scope's `Context`, and automatic usage rollup (it subscribes to the root scope's totals — hosts never call an accounting method). Persistence policy lives in `SessionManager` (same file): its `Storage`, sink wiring, and the async `create_session()` / `load_session()` / `read_meta()` / `read_messages()` / `list_sessions()` / `delete_session()`. Where records go is the `Storage` protocol ([src/minimal_agent/agent/storage.py](src/minimal_agent/agent/storage.py)): sessions, each scope's logs (`Log`: messages, events, runs, calls), sub-agents, blobs and a local `state_dir`. Its writes are sync and may be buffered; `flush()` saves them, and `Agent.run()` and the worker flush after every step. Reads are async. `Recording` is one scope's handle on it (scope paths: `""` is the main agent, `"a-1/a-2"` a nested sub-agent). `FileStorage` ([src/minimal_agent/agent/file_storage.py](src/minimal_agent/agent/file_storage.py)) is the default and keeps the folder layout below; `PostgresStorage` is the other. `load_session()` validates that the Context class matches, and passes the session's saved variables to its Context; the model and backend are the session's own choice (`Session.set_model()`), and a host runs it with `agent.run(llm=...)`, an override for that run (`run.start` records the one used; tools see it as `ToolContext.llm`, which `spawn_agents` runs its sub-agents on). The Agent holds a manager (`Agent(..., session_manager=...)`, default records under `.minimal_agent/sessions`) and its factories delegate to it — prefer those, they keep the prompt and settings consistent by construction.

**Scopes & observability.** `Scope` ([src/minimal_agent/agent/scope.py](src/minimal_agent/agent/scope.py)) is a node in the session's recording tree: an `EventEmitter` + `MessageStore` + `child()` for spawning nested recorded agents. It is *plumbing* — how a session records itself — and reaches extension code only as what `session.spawn()` yields. The session root is a `RecordedScope` (sinks: `TraceSink` → `events.jsonl`, `CallLogSink` → `calls.jsonl` + shared session-root `blobs/`, `ScopeMetaSink` → usage/fingerprint); a bare `Context()` gets a `NullScope` (zero-sink emitter, in-memory store) so there are no `None` checks anywhere. A tool that runs its own agent opens `with ctx.session.spawn(spawned_by=..., task=..., tool_call_id=ctx.tool_call_id) as scope:` — this allocates `agents/a-<id>/` under the session with the identical artifact kit, emits `agent.spawn`/`agent.end` on the parent's trace (truthful status even on crash/cancel, via the CM exit), writes `agent.json` parentage, and forwards the child's usage to the session totals. `spawn_agents` is the reference implementation: each sub-agent renders its own template, `sub_agent.md` (the workspace and AGENTS.md partials), without the parent's variables, and its task is its first user message, never part of the prompt. Concurrency safety across sibling scopes is isolation (per-scope emitters and files), not locking. Events live in [src/minimal_agent/events.py](src/minimal_agent/events.py); emission is fire-and-forget and can never break a run.

**The session, from inside (`SessionView`).** `SessionView` ([src/minimal_agent/agent/view.py](src/minimal_agent/agent/view.py)) is what code *running within* a session sees, as opposed to the host's outside view (`Session`/`SessionManager`) or the recording plumbing (`Scope`). One view is minted alongside every `Context` (in `Scope.new_context()`) and threaded to both extension surfaces: tools get it as `ToolContext.session`, and the built-in variables are gathered from it. Its facets are each the narrowest interface that serves its consumer: `id`; `workspace` with `files` and `shell` (where the agent *acts*; see below); `transcript` (a read-only `Sequence[Message]` over the store, with a `tool_calls(name=...)` helper — no `append`, because writing the conversation is the loop's job exclusively); `events` (the emitter, fire-and-forget); `state_dir` (where the agent *remembers*); `wakeup` (have the session carry on later: at a booked time, when an event is published (`wait_for`), or now with a notification (`notify`, for work that finishes after its call) — a host that can resume sessions passes one to `load_session(wakeup=)`, everywhere else it is `NoWakeup`, whose `schedule()`, `wait_for()` and `notify()` raise `WakeupUnavailable`); and `spawn()`. **All session-specific data reaches tools through the view, per call — never through their constructors**, which would be agent-level state shared across every session that agent serves (one Agent serves N sessions, serially via resume and concurrently in the server). Tools are therefore stateless objects, constructed once. `variables` is the host's variables, read-only (none in a sub-agent's view unless its tool passes them to `new_context`). `state_dir` is `<session_dir>/state/` for a recorded session (re-attached by `load_session()`, so a note written in run 1 is readable in run 40) and a lazily minted tempdir for a bare context — always a real writable directory, so no consumer branches on `None`. It is **user land**: the framework never reads, writes, migrates, or garbage-collects anything under it, and never puts its own artifacts there. See [.claude/specifications/session-env.md](.claude/specifications/session-env.md).

**Files and shell.** A session's `Workspace` ([src/minimal_agent/agent/workspace.py](src/minimal_agent/agent/workspace.py)) is its `files` (the `Files` protocol, [src/minimal_agent/files/](src/minimal_agent/files/): `info`, `read`, `write`, `delete`, `glob`, `search`, paths relative to the root with "/"), its `shell` (the `Shell` protocol, [src/minimal_agent/shell/](src/minimal_agent/shell/): `root`, `run`, and background jobs with `start`, `job`, `stop`, plus `close`), and `file_versions` (the `FileInfo.version` of each file as the session last read or wrote it). Either may be None. The agent builds it from `Agent(files=, shell=)` once per session per process (`agent.workspace(session_id)`, cached), so a shell keeps its `cd` and its jobs between runs. `files` is a `Files` every session shares or a function from a session id; `shell` is a `Shell` template, of which each session gets `for_session(session_id)`, or a function. `SessionManager.create_session()`/`load_session()` take `agent.workspace` as `workspace=`. `client.delete()` calls `agent.close_workspace()`, which closes the shell. A sub-agent shares its parent's workspace. `LocalFiles(folder)` refuses a path outside its folder (`PathOutsideFiles`) and searches with ripgrep's `--json`; `LocalShell(folder)` is one `PersistentShell` (`shell/persistent.py`) and its jobs, in this process. The file tools (`read_file`, `write_file`, `edit_file`, `glob`, `grep`) and `run_shell` and the job tools take nothing in their constructors; they say "This session has no files/shell." without one, and `edit_file`/`write_file` check `file_versions` (helpers in `tools/builtin/_filesystem/`). The `workspace` and `agents_md` built-ins read the files; `git_status` and `directory_tree` run git and find in the shell, at its root. Skills come from `Agent(skills_from=folder)`, discovered at construction.

### System prompt

The prompt is the agent's `PromptTemplate`, rendered by the session's `Context` once per session (see **Prompt template** and **Context & storage** above). `run.start` always carries the rendered prompt because `Agent.run()` renders before emitting it; audit rebuilds every call of the run from it. A session saves the prompt it rendered (`SessionMeta.prompt_blob`, a blob ref, and `template_sha256`, the template's `sha256`) through `Session`'s prompt listener on run.start (`RecordedScope.subscribe_prompts`), and `load_session()` restores it while the template's hash matches; otherwise, or if the blob is missing, the next run renders it. Call records are v4: no `injected` (audit still re-applies the injected blocks of earlier records).

### Tool system ([src/minimal_agent/tools/](src/minimal_agent/tools/))

Three layers:

1. **Definition** — `BaseTool[InputT, OutputT]` ([src/minimal_agent/tools/base.py](src/minimal_agent/tools/base.py)) is the abstract class tool authors implement. Requires `name`, `input_schema` (a Pydantic model), and `invoke()`. Optional hooks: `validate()`, `needs_permission()`, `render_result_for_assistant()`. `as_llm_tool()` projects the Pydantic schema into an `LLMTool` for the wire format.
2. **Dispatch** — `dispatch()` ([src/minimal_agent/tools/dispatcher.py](src/minimal_agent/tools/dispatcher.py)) runs the full pipeline: lookup → parse/validate args → semantic validation → permission check → invoke → serialize result. All errors are caught and returned as tool-result messages so the agent loop never crashes. The permission check calls `permission_callback(PermissionRequest(tool_call, description))`, which returns a `Permission`: `ALLOW` runs the call, `PENDING` leaves it unrun with the `PENDING_APPROVAL` result and sets `ctx.suspend`, anything else is a denial.
3. **Context** — `ToolContext` ([src/minimal_agent/tools/context.py](src/minimal_agent/tools/context.py)) is a per-call bag passed to every tool invocation. Carries `permission_callback` (asks before a call that needs permission; may answer later), `session` (the `SessionView`), `tool_call_id` (stamped per call by the dispatcher), `ask_callback` (ask the user and wait, where the user is right there), and `suspend` (an `asyncio.Event` shared by every call in the run; a tool sets it to pause the session). New fields (cancellation tokens, loggers) land here as concrete tools need them.

Concrete tools live under [src/minimal_agent/tools/builtin/](src/minimal_agent/tools/builtin/) (e.g. `read_file`), each in its own sub-package alongside its input schema. The package `__init__.py` re-exports them all, so callers import by name rather than layout: `from minimal_agent.tools.builtin import ReadFile`. See [.claude/specifications/tool-system.md](.claude/specifications/tool-system.md) for the full tool-authoring contract and [.claude/specifications/public-api-surface.md](.claude/specifications/public-api-surface.md) for the two-tier import surface.

### LLM facade ([src/minimal_agent/llm/](src/minimal_agent/llm/))

The rest of the codebase never imports `openai` directly. [src/minimal_agent/llm/llm.py](src/minimal_agent/llm/llm.py) wraps `AsyncOpenAI` with three public coroutines (`generate`, `generate_structured`, `stream`) and translates between the neutral Pydantic types in [src/minimal_agent/llm/types.py](src/minimal_agent/llm/types.py) and OpenAI's SDK shapes.

**Backends.** `Backend` enum selects provider: `OPENAI` (default), `OPENROUTER`, `ANTHROPIC`, `LOCALHOST`. Each sets an appropriate `base_url`; an explicit `base_url` still wins. Anthropic's OpenAI-compat layer silently ignores `response_format`, `seed`, and several other params — see docstrings for details.

**Errors.** A `BadRequestError` that says the input is too long (`is_context_overflow`: the `context_length_exceeded` code or phrases from OpenAI, OpenRouter, Anthropic, vLLM, llama.cpp) is raised as `ContextLengthExceeded` from `generate`, `generate_structured` and `stream` (before the first chunk).

**Key types** in [src/minimal_agent/llm/types.py](src/minimal_agent/llm/types.py): `Message` (supports multimodal content and tool-result role), `ToolCall` (arguments stored as parsed dict), `LLMTool` (provider-neutral tool schema), `GenerateResponse`, `StreamChunk`.

### Hosting sessions ([src/minimal_agent/sessions/](src/minimal_agent/sessions/))

Runs agents for a host without the host calling `agent.run()` itself. Host code uses `SessionClient` (`client.py`: `create`, `send`, `notify`, `remind`, `publish`, `stop`, `compact`, `cancel`, `pending`, `awaiting_approval`, `approve`, `deny`, `transcript`, `state`, `watch`, `delete`); everything below it is for backend authors. Three parts: an **inbox** of work per session (`Inbox` protocol in `inbox.py`; items and their states in `items.py`), a **worker** that claims a session's due items, adds them to the transcript and runs the agent (`Worker` in `worker.py`), and a **feed** of what each agent does (`SessionFeed`, `SessionEventType` in `feed.py`). Items move `pending → claimed → delivered → done` (or `cancelled` / `failed`); `delivered` means saved to the transcript, so a retry after a crash never adds an item twice. USER items that arrive mid-run reach the running agent through `InboxQueue`, the worker's `MessageQueue`. Agent errors end the run with status `error` and are not retried; errors around the agent (loading, the inbox) are retried by the subclass, then the items are marked `failed`. A stop request while the model is still writing closes the run there and saves the partial reply with `INTERRUPTED_RESPONSE_MARKER`; a running tool is never cut off. A USER item's `reasoning`/`effort` apply to the run it starts. Its `backend`/`model` (together) become the session's model from that run, or from the next one if it joined a run going; the worker builds the LLM with an `LLMRegistry` (`llm/registry.py`: one client per backend, the agents' own LLMs as seeds, any other backend from its key in settings) and passes no override when the session is on the agent's own model. A saved backend that can't be built falls back to the agent's model.

Pausing: the worker loads each session with `InboxWakeup` (`wakeup.py`) as its wakeup facet. A wake-up is a REMINDER item in a `WakeupSlot` (defined in `agent/wakeup.py`, one pending item per slot: booking cancels the old one). The `sleep` tool ([src/minimal_agent/tools/builtin/sleep/](src/minimal_agent/tools/builtin/sleep/)) books the SLEEP slot and sets `ctx.suspend`, so the run ends `suspended` and nothing waits in the worker; the item starts the next run when due. `ask_user` ([src/minimal_agent/tools/builtin/ask_user/](src/minimal_agent/tools/builtin/ask_user/)) asks through `ctx.ask_callback` when there is one; otherwise it sets `ctx.suspend` and the user's reply starts the next run, and a time limit books the REPLY_TIMEOUT slot, which `Inbox.put()` of any USER item cancels. Both tools take an exact time or a wait in seconds; the limits and the forgiving of near-misses live in `tools/builtin/_wake_time.py`. `wait_for` ([src/minimal_agent/tools/builtin/wait_for/](src/minimal_agent/tools/builtin/wait_for/), constructed with the `Event`s the host publishes: name, description, and optionally what its `key` is) puts a NOTIFICATION item with that `event` and `event_key`: not due until `Inbox.publish(event, text, key)` (behind `client.publish`) with the same key gives it the text and makes it due, or until its `run_at` time limit. Keys match exactly: an event with a key needs one, an event without one rejects one. One wait per event and key per session: a new one replaces the old. `stop()` cancels both slots and every wait, and so does a run that ends stopped, except when the worker is shutting down. Nothing tells the agent the time on its own: give an agent that sleeps the `current_time` tool ([src/minimal_agent/tools/builtin/current_time/](src/minimal_agent/tools/builtin/current_time/)), which gives the time in an IANA zone with the weekday and an ISO 8601 form `sleep` accepts. Background jobs ([src/minimal_agent/tools/builtin/jobs/](src/minimal_agent/tools/builtin/jobs/): `start_job`, `job_output`, `stop_job`) run in the session's shell (`Shell.start` with an `on_exit` that calls `wakeup.notify()` when a job ends on its own).

Compacting on demand: `client.compact()` puts a COMPACT item (empty content). The worker handles it in `add_to_transcript`: for a `CompactingContext` it publishes `compaction.started`, calls `compact(reason=MANUAL)` on the session's model, flushes, and publishes `compaction.done` with the summary `message`, `{"skipped": true}` (nothing old enough), or `error` (not retried; the transcript is unchanged). Other contexts ignore it. A summary made mid-run reaches the feed as `compaction.done` through `publish_output`. `GET /config` reports each agent's `compacts`.

Approvals (`approvals.py`): the worker runs the agent with `ask_later()`, a permission callback that publishes `approval.requested` and returns `PENDING`. Nothing is stored for a waiting call but the transcript: its result is `PENDING_APPROVAL`. `client.approve()`/`deny()` put an APPROVAL item with a `Decision` (deduped by call id). The worker applies it in `add_to_transcript`, before the agent runs: if allowed, it dispatches that exact call, then adds one user message `<approval tool_call_id="...">` with the result (or the denial). `awaiting_approval()` is the calls whose result is the placeholder and that no approval message answers yet, so a call never runs twice.

Readers never heal: `SessionManager.read_messages()` (behind `transcript()` and `state()`) returns the records as written, because a run may be going. Healing happens only when the worker loads a session (`MessageStore.resume`).

The local setup is `LocalInbox` (memory + `<session_dir>/inbox.json`, one process, enforced by a lock on the sessions folder), `LocalWorker` (one asyncio task per session is the session lock) and `MemoryFeed`. `owners.py` records which registered agent owns a session (`Storage.save_agent_name`; `agent_type.json` in files) and loads it with that agent. The package must not import the server extra.

The Postgres setup ([src/minimal_agent/postgres/](src/minimal_agent/postgres/), the `postgres` extra) lets the agents run in any number of processes. `Database` holds a SQLAlchemy async engine on its own schema (`minimal_agent` by default); `open()` applies the Alembic migrations in `postgres/migrations/` and installs PgQueuer's tables there, under an advisory lock, so nobody migrates by hand. A change to `models.py` needs a migration (see `postgres/migrations/README.md`). `PostgresStorage` buffers writes and saves them in one transaction per flush. `PostgresInbox.put()`/`publish()` enqueue a PgQueuer `run_session` job (delayed to `run_at`) in the same transaction as the items. `PostgresWorker` runs those jobs: it holds the session with `Database.lock()` (a `pg_try_advisory_lock` on its own connection), loops `while has_work`, and exits when another worker holds it. PgQueuer retries a failed job (`DatabaseRetryEntrypointExecutor`, `MAX_ATTEMPTS`), and on the last try the items are marked failed. `PostgresFeed` and `PostgresSettings` reach other processes through NOTIFY. `PostgresSetup` builds and opens all of them; `App(database=url)`, `async with SessionClient(agents, database=url)` and `run_worker(agents, database=url)` (a worker process without the web server, until SIGINT/SIGTERM, with the local server and MCP servers from settings like `App`) use it. Every process names its agents with `named_agents()` (`sessions/owners.py`: a lone agent is "default"), so they agree. `Database.open()` checks the connection first and raises `DatabaseConnectionError` with the host, port and database, never the password. Its tests (`tests/postgres/`) run when `MINIMAL_AGENT_TEST_DATABASE_URL` is set, each on a schema of its own; `make test-postgres` starts the database in `compose.yaml` and runs them. `example/postgres/` runs the app and two workers in Docker.

The server (`src/minimal_agent/server/`) is one user of this package: `App`'s lifespan builds `LocalInbox`/`MemoryFeed`/`LocalWorker`/`SessionClient` on its sessions folder and exposes the client as `app.client`. The chat routes (`routes/chat.py`) only call the client: `POST /messages` → `send`, `GET /messages` → `state`, `GET /events` → `watch` as SSE (each stream ends on server shutdown via sse-starlette's `shutdown_event`), `POST /stop`, `POST /compact` → `compact`, `DELETE /items/{id}`, `POST /approvals/{tool_call_id}` → `approve`/`deny`, and `POST /api/events` → `publish`. Under the server, every call that needs permission waits for approval. The model a new session starts on can be set per agent from the UI's Settings: `PUT`/`DELETE /api/agents/{name}/session-default`, saved by `SessionDefaults` (`server/session_defaults.py`) as the "session_defaults" setting (`<settings_dir>/session_defaults.json`) (`App(settings_dir=)`, default `settings.SETTINGS_DIR` = `.minimal_agent`, apart from the sessions folder), reported as each agent's `session_default` in `GET /config`; `POST /sessions` starts there (`agent.create_session(backend=, model=)`), else on the agent's own LLM. A saved backend that can no longer be built is ignored. The `localhost` backend's server is set from Settings too: `PUT /api/local-server` (`{base_url, api_key}`; it must answer `GET /models` first, else 400) and `DELETE`, saved by `LocalServerStore` (`llm/local_server.py`, so a worker without the server extra applies it too) as the "local_server" setting (key never sent back) and handed to `LLMRegistry.set_local_server()` at startup and on each change; `GET /config` reports it as `local_server`. MCP servers: `App`'s lifespan opens `MCPServers` (`tools/mcp/servers.py`) on the same settings store before the worker starts, through `connect_mcp_servers()` (`tools/mcp_extra.py`, which `run_worker` uses too) (`app.mcp_servers`, None without the mcp extra). It connects the servers in the "mcp" setting (`<settings_dir>/mcp.json`, the standard `mcpServers` format), each held by its own task because the SDK's transports must close in the task that opened them, and hands their tools to every agent with `agent.set_mcp_tools()`: kept beside the agent's own tools, taken once per run at its start (`run.start`'s `tools_json` records them). `add` connects before saving, `remove`/`reconnect` by name, and a change to the setting from anywhere makes every manager on that store connect and disconnect to match. A server that fails is a status with its error, never a failed startup. Routes: `GET /api/mcp-servers` (statuses, never env or header values), `PUT /{name}` (400 if it doesn't connect), `DELETE /{name}`, `POST /{name}/reconnect`. Settings go through `SettingsStore` (`settings_store.py`: `get`/`set`/`delete`/`subscribe`); `FileSettings(folder)` is one 0600 file per setting, `MemorySettings` is for scripts and tests. `SessionDefaults` and `LocalServerStore` take the store too, and `LocalServerStore` applies every change to the `LLMRegistry` through its listener. The UI is mounted last, at `/`; `/session/<id>` is a page of the UI, so it gets `index.html`. Server tests that read the event stream run the app on real uvicorn (the `serve` fixture), because `TestClient` waits for a response body that never ends.

### Config ([src/minimal_agent/config.py](src/minimal_agent/config.py))

`Settings` (pydantic-settings) reads from env vars / `.env`. Env vars are prefixed `LLM_BACKEND_*` for backend/API key/base URL, plus `LLM_MODEL` (default `gpt-4o-mini`) and `SESSIONS_DIR` (default `.minimal_agent/sessions`). Filter out `None` values before forwarding to `LLM()` — the SDK has its own defaults worth preserving.

### CLI ([../cli/](../cli/), [../cli_main.py](../cli_main.py))

The CLI is a standalone consumer of the `minimal_agent` package — not part of the installed library. It lives at the repo root as a sibling project alongside `streamlit_client/`. Depends on `rich` and `prompt-toolkit` (dev dependencies). Run via `python ../cli_main.py` from the repo root.

## Adding Callbacks to the Agent Loop

The agent loop supports callbacks — functions passed into `agent.run()` that get invoked at specific points during execution. This is how the framework hooks into the host environment (CLI, web server, tests) without the core loop knowing about UI or I/O.

### How it works

`Agent.run()` accepts optional callback parameters. These flow into `ToolContext`, which is created fresh each turn and passed to every tool invocation via the dispatcher.

```
agent.run(context, permission_callback=my_fn)
    → ToolContext(permission_callback=my_fn)       # created per turn
        → dispatcher checks needs_permission()
            → calls my_fn(PermissionRequest(...))  # your code runs here
```

### Existing callbacks

| Callback | Signature | Purpose |
|---|---|---|
| `on_usage` | `(Usage) -> None` | Called after each LLM API call with token counts. Display-only (live counters) — session accounting is automatic via the scope's usage sink |
| `permission_callback` | `async (PermissionRequest) -> Permission` | Called when a tool needs user confirmation. The request has the whole `tool_call` and the tool's `description`. Returns `ALLOW`, `DENY`, or `PENDING` (not run; the run pauses until the host applies a decision) |
| `ask_callback` | `async (str, list[str], bool) -> str` | Called by `ask_user` where the user is right there (the CLI). Receives `(question, options, multiple)`, returns the answer (several picks joined by ", "). Without it, `ask_user` pauses the session |

### Run hooks: `queue`, `stop` and `suspend`

Three more optional `Agent.run()` arguments are loop-level. `queue` and `stop` steer a run from outside and do **not** go through `ToolContext`; `suspend` is set from inside, so it rides `ToolContext.suspend`.

| Hook | Type | Purpose |
|---|---|---|
| `queue` | `MessageQueue` ([src/minimal_agent/agent/queue.py](src/minimal_agent/agent/queue.py)) | Messages that arrive mid-run. The loop calls `drain()`, adds what it gets to the context, calls `delivered(messages)`, then yields them |
| `stop` | `asyncio.Event` | Set by the host to end the run early. The run ends with `RunEndStatus.STOPPED` |
| `suspend` | `asyncio.Event` | Set by a tool (`sleep`, `ask_user`, `wait_for`) or by the dispatcher (a `PENDING` permission) to pause the session. The run ends with `RunEndStatus.SUSPENDED`. The loop makes its own when none is passed |

All three are checked at one point only: after a tool batch, once every tool call has its result (the API rejects a tool call without one). `stop` is checked first, and when it's set the queue is not drained. Then the queue: a message waiting there clears `suspend`, so the agent answers it instead of pausing. Then `suspend`. The queue is not drained after the final answer or on the last turn — those messages stay queued for the host's next run. `MessageQueue` is a Protocol rather than a callback because its two methods are a pair.

### Adding a new callback

**1. Define the type in `src/minimal_agent/tools/context.py`:**

```python
NewCallback = Callable[[SomeInput], Awaitable[SomeOutput]]
```

**2. Add the field to `ToolContext`:**

```python
@dataclass
class ToolContext:
    permission_callback: Optional[PermissionCallback] = field(default=None)
    new_callback: Optional[NewCallback] = field(default=None)  # add here
```

**3. Accept it in `Agent.run()` and pass it into `ToolContext`:**

```python
async def run(
    self,
    context: Context,
    *,
    on_usage: Optional[OnUsageCallback] = None,
    permission_callback: Optional[PermissionCallback] = None,
    new_callback: Optional[NewCallback] = None,  # add here
) -> AsyncGenerator[Message, None]:
    for _turn in range(self._max_turns):
        ctx = ToolContext(
            permission_callback=permission_callback,
            new_callback=new_callback,  # pass through
        )
        ...
```

**4. Use it where needed** (dispatcher, a specific tool, etc.):

```python
if ctx.new_callback is not None:
    result = await ctx.new_callback(some_input)
```

**5. Provide the implementation in the host** (CLI, tests, etc.):

```python
# In the REPL
async for msg in agent.run(
    session.context,
    new_callback=my_implementation,
)
```

### Design rules

- **Callbacks are always optional.** If no callback is set, the behavior should degrade gracefully (skip the check, use a default, etc.). This keeps tests simple and makes the agent usable in non-interactive contexts.
- **Callbacks are async.** Even if your implementation is synchronous, wrap it in an `async def`. This keeps the interface uniform and avoids blocking the event loop.
- **`ToolContext` is the carrier.** Don't pass callbacks directly to tools or the dispatcher — route them through `ToolContext` so every tool has access without changing signatures.
- **No field lands speculatively.** Only add a callback when a concrete tool or feature genuinely needs it.
