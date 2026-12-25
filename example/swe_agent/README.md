# SWE Agent

A software-engineer agent served in the browser: file read/write/edit, shell,
background jobs (a build or test run it hears back from when it ends),
search, web, sub-agent spawning, sleep (wait on CI or a deploy, then carry
on by itself) and ask_user (ask you and wait for the answer) — the full
toolset. Commands that change things, and file writes and edits, wait for
you to click Allow. The whole thing is
[main.py](main.py).

## Run it

```bash
cp .env.example .env    # then edit — set OPENAI_API_KEY (and TAVILY_API_KEY)
uv sync
uv run main.py
```

Open http://localhost:8000. API docs at `/docs`, endpoints under `/api`.

> `uv sync` installs `mini-agent-kit` editable from the sibling `../../minimal_agent`
> checkout. From a source checkout, also build the UI once with `make ui` at the
> repo root (needs Node); released wheels ship it prebuilt. Prefer the PyPI
> release? `pip install "mini-agent-kit[server]"` works too.

## It's just FastAPI

`App` subclasses `FastAPI`, so add routes/middleware, pass a `lifespan`, or run
with uvicorn directly for hot reload (which `serve()` can't do):

```bash
uvicorn main:app --reload
```
