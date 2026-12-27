# A follow-up assistant on Postgres

Hand it something to do later or keep an eye on, and it comes back on its
own: a reminder, a page to watch for changes, or a deploy to wait for. Three
processes share its chats through Postgres: the web app and two workers. A
chat that sleeps until tomorrow wakes up on whichever one is free, even after
a restart.

| File | What it is |
|---|---|
| [app.py](app.py) | The agent, and `App(agents=agent, database=DATABASE_URL)`: the API and chat UI. It runs chats too |
| [worker.py](worker.py) | `run_worker(agent, database=DATABASE_URL)` with the agent from app.py: runs chats, with no web server |
| [compose.yaml](compose.yaml) | Postgres, the app, and two workers |

Its tools: `fetch_page` reads a page's text with a fingerprint, `sleep` books
its next look, `wait_for` waits for a deploy you announce, and `hostname` says
which machine it's running on.

## Run it in Docker

```bash
cp .env.example .env    # then set your API key
docker compose up --build
```

Open http://localhost:8000 and try:

- "Remind me in 2 minutes to stretch."
- "Watch https://news.ycombinator.com and tell me when the top story
  changes. Check every 30 minutes."
- "Tell me when the api deploy finishes." Then announce one, as your CI
  would:

  ```bash
  curl -X POST localhost:8000/api/events -H 'content-type: application/json' \
    -d '{"event": "deploy.finished", "key": "api", "text": "succeeded in 3m"}'
  ```

To watch a chat move between machines, ask: "Call hostname, sleep for a
minute, then call hostname again." While it sleeps, stop the workers with
`docker compose stop worker`. The app wakes the chat up, so the second name
is the app's.

More workers: `docker compose up --scale worker=4`.

## Run it on your machine

Keep Postgres in Docker and run the processes with uv, each in its own
terminal:

```bash
docker compose up -d postgres
uv sync
uv run app.py           # → http://localhost:8000
uv run worker.py        # in another terminal; start as many as you like
```

They connect to `postgresql://agents:agents@localhost:54330/agents`. Set
`DATABASE_URL` to use another database.

## Outside this repo

The Dockerfile builds this checkout of mini-agent-kit and its web UI. In your
own project, install the release instead:

```bash
pip install "mini-agent-kit[server,postgres]"
```

and drop the `[tool.uv.sources]` section from `pyproject.toml`.
