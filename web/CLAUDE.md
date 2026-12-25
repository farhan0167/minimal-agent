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

- **`api/`** — HTTP and SSE client functions. `client.ts` provides `apiFetch` (base URL + error handling wrapper). `chat.ts`: `sendMessage` (queues a message, returns its item id), `getSessionState`, `watchSession` (async generator over the event stream), `stopSession`, `cancelItem`. `sessions.ts` handles CRUD for chat sessions; `deleteSession` stops a running agent first (the server answers 409 until the run ends).
- **`lib/sse.ts`** — Pure async generator that parses the event stream into `SessionEvent` objects (`types/message.ts`). Each SSE message's data is the whole event: `{seq, type, run_id, data}`.
- **`lib/chat-state.ts`** — `chatReducer`: folds a `GET /messages` snapshot (`loaded`) and the events after its `seq` into `ChatState` — the saved transcript, the queue of messages the agent hasn't seen, the `wakeup` the agent booked with its sleep tool (the pending item with `slot: "sleep"`), `running`, and the draft (what the model is writing; the `assistant` event that follows replaces it).
- **`lib/thread.ts`** — `toThread(state)`: the saved transcript as assistant-ui messages (assistant + tool messages between two typed user messages become ONE turn), plus the draft and the last error on the current turn. Ids come from transcript positions so messages stay mounted as the transcript grows.
- **`hooks/use-chat-runtime.ts`** — The integration layer. `followSession` loads the state, watches events after its `seq`, and on a dropped stream loads again. Wires `useExternalStoreRuntime`: every send goes through its `queue` adapter (POST; shown queued until `item.delivered`), cancel is POST `/stop`, removing a queued item is `DELETE /items/{id}`.
- **`hooks/use-sessions.ts`** — Session state management (list, create, select, delete).
- **`components/chat/`** — The chat surface, built directly on `@assistant-ui/react` primitives (no prebuilt/styled vendor components). `Thread.tsx` owns the shell (viewport, message list, sticky composer footer); `Composer.tsx` the input form ("Sleeping until …" with Cancel and queued messages above the input, Stop beside Send during a run); there is no message editing or branching, because the server keeps one linear transcript; `AssistantMessage.tsx`/`UserMessage.tsx` the per-role message bodies via `MessagePrimitive.Parts` slots (`Text`, `Reasoning`, `Image`); `MarkdownText.tsx` the markdown renderer (`MarkdownTextPrimitive` + Shiki + per-language fence renderers). Structural styles live in `index.css` under "chat chrome" (`.chat-*` classes).
- **`components/tools/`** — Tool call rendering system. `index.tsx` registers a `makeAssistantToolUI` for each tool name fetched from `GET /tools`. `registry.ts` maps tool names to dedicated renderers (file, shell, search, web tools); `ToolCallRenderer` is the generic fallback. All renderers compose the `ToolCallCard` shell. See `README.md` — "Writing a renderer for a new tool".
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

1. On session load, `GET /sessions/{id}/messages` returns `{messages, pending, running, seq}`; the reducer takes it as `loaded`.
2. `GET /sessions/{id}/events?after=<seq>` streams everything after that point, for as long as the session is open — including runs the page didn't start (reminders, notifications, other tabs).
3. Sending is `POST /sessions/{id}/messages` (202). The message shows as queued until `item.delivered`, then joins the transcript where the agent saw it. Mid-run that's after the agent's current tool calls.
4. `delta` / `reasoning` / `tool_call_delta` build the draft; `assistant`, `tool_result` and `user_parts` append saved messages; `run.ended` clears `running` and shows any error.
5. A run that ends `suspended` is waiting. If its last tool call is `ask_user` (result starting `Asked.`), `renderers/AskUser.tsx` shows the question with its options as buttons (checkboxes and Send when `multiple`) and an "Other…" field; the answer is appended as one user message, the same as typing it. Otherwise it has booked a wake-up: its `item.queued` (with `slot: "sleep"`) shows "Sleeping until …". Cancel is `DELETE /items/{id}`; `item.cancelled` or `item.delivered` (the wake-up firing) clears it.
