# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

- **Dev server:** `npm run dev` (Vite, serves on localhost:5173)
- **Build:** `npm run build` (runs `tsc -b && vite build`, output in `dist/`)
- **Lint:** `npm run lint` (ESLint with TypeScript + React hooks rules)
- **Preview production build:** `npm run preview`

No test framework is configured.

## Backend Proxy

Vite proxies `/api/*` to `http://localhost:8000` (prefix preserved — the backend serves under `/api`). The FastAPI backend must be running separately for the app to function. In production, set `VITE_API_BASE_URL` to the server's URL.

## Architecture

This is a React + TypeScript chat frontend for the `minimal-agent` project. It uses `@assistant-ui/react` as the chat UI framework with an `ExternalStoreRuntime`: the page holds the thread itself and keeps it in step with the server's per-session event stream (SSE).

### Key layers

- **`api/`** — HTTP and SSE client functions. `client.ts` provides `apiFetch` (base URL + error handling wrapper). `chat.ts`: `sendMessage` (queues a message, returns its item id), `getSessionState`, `watchSession` (async generator over the event stream), `stopSession`, `cancelItem` (a queued message or a wait), `decideApproval`. `sessions.ts` handles CRUD for chat sessions; `deleteSession` stops a running agent first (the server answers 409 until the run ends).
- **`lib/sse.ts`** — Pure async generator that parses the event stream into `SessionEvent` objects (`types/message.ts`). Each SSE message's data is the whole event: `{seq, type, run_id, data}`.
- **`lib/chat-state.ts`** — `chatReducer`: folds a `GET /messages` snapshot (`loaded`) and the events after its `seq` into `ChatState` — the saved transcript, the queue of messages the agent hasn't seen, the `wakeup` the agent booked with its sleep tool (the pending item with `slot: "sleep"`), the `waits` it booked with `wait_for` (pending items with `event` set), the `approvals` (tool calls waiting for permission, or decided and not yet applied), `running`, `compacting` (a compaction asked for: `queued`, `running`, or `skipped` until the next run), and the draft (what the model is writing; the `assistant` event that follows replaces it).
- **`lib/harness.ts`** — `readHarnessMessage`: tells user-role messages the server wrote (`<reminder>`, `<notification>`, `<approval tool_call_id="…">`, and summaries, which have `message.compaction` set) from typed ones; `linkApprovals`: each approval message by the id of its tool call, when that call is in the transcript.
- **`lib/thread.ts`** — `toThread(state)`: the saved transcript as assistant-ui messages (assistant + tool messages between two typed user messages become ONE turn), plus the draft and the last error on the current turn. Reminders, notifications and approval messages without their call become `system` messages (`metadata.custom.harness` is the kind), shown by `HarnessMessage.tsx` as one muted line. A linked approval message stays inside the turn, unshown; its outcome goes into the call's card. Ids come from transcript positions so messages stay mounted as the transcript grows.
- **`hooks/use-chat-runtime.ts`** — The integration layer. `followSession` loads the state, watches events after its `seq`, and on a dropped stream loads again. Wires `useExternalStoreRuntime`: every send goes through its `queue` adapter (POST; shown queued until `item.delivered`), cancel is POST `/stop`, removing a queued item or a wait is `DELETE /items/{id}`, `decide` shows a decision at once and POSTs it (a 404 means already decided).
- **`hooks/use-sessions.ts`** — Session state management (list, create, select, delete). The open session is in the address as `/session/<id>`: a link opens it, Back and Forward switch sessions, and a plain `/` opens the last one.
- **`components/chat/`** — The chat surface, built directly on `@assistant-ui/react` primitives (no prebuilt/styled vendor components). `Thread.tsx` owns the shell (viewport, message list, sticky composer footer); `Composer.tsx` the input form ("Sleeping until …", "Waiting for <event>", each with Cancel, and queued messages above the input, Stop beside Send during a run); there is no message editing or branching, because the server keeps one linear transcript; `AssistantMessage.tsx`/`UserMessage.tsx` the per-role message bodies via `MessagePrimitive.Parts` slots (`Text`, `Reasoning`, `Image`); `MarkdownText.tsx` the markdown renderer (`MarkdownTextPrimitive` + Shiki + per-language fence renderers). Structural styles live in `index.css` under "chat chrome" (`.chat-*` classes).
- **`components/settings/`** — `SettingsDialog.tsx`, opened by the gear in `Header.tsx`, is split into pages by a `SideNav` (`ui/SideNav.tsx`): Models, Local server, MCP servers. `MCPServersSection.tsx` lists each server's status and tools (`GET /mcp-servers`), with Reconnect and Remove, and adds one by command, by URL, or from a pasted `mcpServers` snippet (`PUT /mcp-servers/{name}`, which connects before it saves); after a change, `notifyConfigChanged()` makes the chat reload `GET /tools` so the new tools get cards (tool names only grow, so calls already in the transcript keep theirs). The other pages: the local server the `localhost` backend talks to (`PUT`/`DELETE /local-server`; saving checks it answers and lists its models, then `notifyConfigChanged()` makes the composer reload its backends), and per agent, the backend and model new sessions start on (`PUT`/`DELETE /agents/{name}/session-default`), or back to the agent's own. A session's own model is changed in the composer (`ModelControls.tsx`, sent with each message), not here.
- **`components/tools/`** — Tool call rendering system. `index.tsx` registers a `makeAssistantToolUI` for each tool name fetched from `GET /tools`. `registry.ts` maps tool names to dedicated renderers (file, shell, search, web tools, `wait_for`); `ToolCallRenderer` is the generic fallback. All renderers compose the `ToolCallCard` shell. `ToolCall.tsx` sits between the registration and the renderer: a call that needed permission (its part's `artifact` is a `CallApproval`) gets no result until it has run, and `ToolCallCard`'s `ApprovalBar` reads it from `CallApprovalContext` (`approval.ts`) to show Allow / Deny, then the decision. See `README.md` — "Writing a renderer for a new tool".
- **`types/`** — Shared TypeScript interfaces mirroring the backend API schema (`Message`, `Session`, `SessionState`, `SessionEvent`, etc.).

### Styling

Tailwind CSS v4 via `@tailwindcss/vite` plugin — no separate config file; CSS-based configuration lives in `index.css`.

Styling is a four-floor system, each floor reaching only one floor down:

- **features** (`components/chat · session · layout · tools`) compose primitives and pass props — **no** color/shape/font classes, no hex.
- **primitives** (`components/ui/`) are the only place raw Tailwind utilities touch tokens; each decides what a widget *is* (padding, radius, focus ring) once.
- **tokens** — `tokens.css` names every `--app-*` role (no values), and `index.css`'s `@theme` bridge exposes them as utilities (`bg-app-surface`, `rounded-ctl`, `font-prose`).
- **themes** (`themes/*.css` + `*.ts`) hold the actual values, filling every token for light and dark. Identity (`data-theme`) and mode (`.dark`) are independent axes on `<html>`.

`npm run check:tokens` fails the build on raw hex, Tailwind palette classes, `bg-[hsl(var(…))]`, or `font-serif` outside `components/ui/` and `themes/`.

To add a theme or a primitive, read **[docs/design-system.md](docs/design-system.md)** — it is the maintainer's guide to this system.

### Message flow

1. On session load, `GET /sessions/{id}/messages` returns `{messages, pending, awaiting_approval, running, seq}`; the reducer takes it as `loaded`.
2. `GET /sessions/{id}/events?after=<seq>` streams everything after that point, for as long as the session is open — including runs the page didn't start (reminders, notifications, other tabs).
3. Sending is `POST /sessions/{id}/messages` (202). The message shows as queued until `item.delivered`, then joins the transcript where the agent saw it. Mid-run that's after the agent's current tool calls.
4. `delta` / `reasoning` / `tool_call_delta` build the draft; `assistant`, `tool_result` and `user_parts` append saved messages; `run.ended` clears `running` and shows any error.
5. A run that ends `suspended` is waiting. If its last tool call is `ask_user` (result starting `Asked.`), `renderers/AskUser.tsx` shows the question with its options as buttons (checkboxes and Send when `multiple`) and an "Other…" field; the answer is appended as one user message, the same as typing it. Otherwise it has booked a wake-up: its `item.queued` (with `slot: "sleep"`) shows "Sleeping until …". Cancel is `DELETE /items/{id}`; `item.cancelled` or `item.delivered` (the wake-up firing) clears it.
6. A call that needs permission (`run_shell` with an unsafe command, `write_file`, …) isn't run: `approval.requested` adds it to `approvals`, its result is a placeholder, and the run ends `suspended`. Its card shows the description with Allow / Deny (`POST /approvals/{tool_call_id}`). The decision shows at once; `item.queued` with `kind: "approval"` (never a queued message) records it from any tab. Once applied, the server adds an `<approval tool_call_id="…">` user message with the outcome (and the real result when allowed); the card shows it and the agent carries on. Several calls can wait at once; a call waits until decided, even if the agent moved on.
7. A summary (a user message with `compaction` set) is a harness line: "Compacted: Earlier messages were summarized at N tokens…", with Show summary. The agent makes one by itself at its token threshold, mid-run (it splits that run's turn, and arrives as `compaction.done`). The composer's Compact button (shown when `GET /config` says the session's agent `compacts`) POSTs `/compact`; the composer shows "Compacting once the agent finishes this run", then "Compacting the conversation…" (`compaction.started`), until `compaction.done` adds the summary, says there was nothing to compact yet (`skipped`), or shows the error. A pending `kind: "compact"` item is never a queued message.
8. `wait_for` books a pending `notification` with `event` set (and `run_at` as a time limit, if any); the composer shows "Waiting for <event> (<key>)" with Cancel. A new wait for the same event and key (`event_key`) replaces the old one. `POST /api/events` turns it into a plain notification (an `item.queued` for the same id with `event: null`), delivered as a `<notification>` line. `item.cancelled` (Cancel, `/stop`) clears it.
