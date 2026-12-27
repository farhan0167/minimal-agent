"""App — a FastAPI subclass that serves registered Agents over HTTP/SSE
with a bundled web UI.

    from minimal_agent import Agent, App

    agent = Agent(llm=..., tools=[...], workspace_root=Path.cwd())
    app = App(agents=agent)

    if __name__ == "__main__":
        app.serve()   # → http://localhost:8000 — API under /api, chat UI at /

Because App *is* a FastAPI, everything FastAPI works untouched: add
routes with @app.get(...), middleware, dependencies, and
`uvicorn my_app:app --reload` for hot reload.
"""

from contextlib import asynccontextmanager
from pathlib import Path, PurePath

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from ..agent import Agent, SessionManager
from ..config import settings
from ..llm import LLMRegistry
from ..sessions import LocalInbox, LocalWorker, MemoryFeed, SessionClient
from ..settings_store import FileSettings
from .local_server import LocalServerStore
from .routes import api_router
from .session_defaults import SessionDefaults

_STATIC_DIR = Path(__file__).parent / "static"


class _WebUI(StaticFiles):
    """The bundled web UI. /session/<id> is a page of the UI, not a file,
    so it gets index.html."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if PurePath(path).parts[:1] == ("session",):
            path = "index.html"
        return await super().get_response(path, scope)


_FALLBACK_HTML = """<!doctype html>
<html>
  <head><title>minimal-agent</title></head>
  <body style="font-family: system-ui, sans-serif; max-width: 40rem;
               margin: 4rem auto; line-height: 1.6; color: #1a1a18;">
    <h1>minimal-agent</h1>
    <p>The API is live — interactive docs at <a href="/docs">/docs</a>,
       endpoints under <code>/api</code>.</p>
    <p>The web UI isn't bundled in this install. Running from a source
       checkout? Build it once with <code>make ui</code> at the repo root,
       then restart.</p>
  </body>
</html>
"""


def _normalize_agents(agents: Agent | dict[str, Agent]) -> dict[str, Agent]:
    if isinstance(agents, Agent):
        return {"default": agents}
    if not agents:
        raise ValueError("App requires at least one agent")
    return dict(agents)


class App(FastAPI):
    """FastAPI + an agent registry + pre-wired agent routes + a bundled UI.

    While the app runs, a LocalWorker in this process runs the agents, and
    `app.client` is the SessionClient the routes use. Your own routes and
    lifespan can use it too. One process per sessions folder: a second
    process on the same folder fails at startup with FolderInUseError.

    Each session runs on its own model, which a message can switch to any
    backend in `app.llms.backends()`: the agents' own, and any other with
    an API key in the environment. A new session starts on the model saved
    for its agent in `app.session_defaults` (set from the UI's Settings),
    else on its agent's LLM. The `localhost` backend talks to the server
    saved in `app.local_server`, also set from Settings.

    The MCP servers in `<settings_dir>/mcp.json` connect at startup, and
    their tools reach every agent beside its own (`app.mcp_servers`, None
    without the mcp extra). Settings adds and removes them while it runs.

    Args:
        agents: A single Agent, or a dict mapping names to Agents. Names
            appear in the UI's agent picker and in the per-session sidecar.
        sessions_dir: Where sessions are stored. Every registered agent is
            rebound to one SessionManager here, so all sessions live in a
            single consistent store. Defaults to settings.SESSIONS_DIR.
        settings_dir: Where settings set from the UI are saved
            (session_defaults.json, local_server.json, mcp.json). Defaults to
            settings.SETTINGS_DIR.
        **fastapi_kwargs: Passed through to FastAPI (title, version,
            lifespan, ...).
    """

    def __init__(
        self,
        *,
        agents: Agent | dict[str, Agent],
        sessions_dir: str | Path | None = None,
        settings_dir: str | Path | None = None,
        **fastapi_kwargs,
    ) -> None:
        fastapi_kwargs.setdefault("title", "minimal-agent")

        # The UI mount must be appended to the route table *after* every
        # user-registered route (a "/" mount matches all paths, so routes
        # added behind it would be shadowed). Startup is the one moment
        # that is reliably after all registration, so the mount rides the
        # lifespan — wrapping the user's own lifespan when one is given.
        user_lifespan = fastapi_kwargs.pop("lifespan", None)

        @asynccontextmanager
        async def _lifespan(app: FastAPI):
            self._mount_ui()
            async with self._run_agents():
                if user_lifespan is not None:
                    async with user_lifespan(app):
                        yield
                else:
                    yield

        super().__init__(lifespan=_lifespan, **fastapi_kwargs)

        self.agents: dict[str, Agent] = _normalize_agents(agents)
        base_dir = Path(sessions_dir) if sessions_dir else Path(settings.SESSIONS_DIR)
        self.session_manager = SessionManager(base_dir=base_dir)
        # One store for every agent — sessions created by any of them are
        # listable and resumable through this App.
        for agent in self.agents.values():
            agent.session_manager = self.session_manager
        self.llms = LLMRegistry(agent.llm for agent in self.agents.values())
        self.settings = FileSettings(settings_dir or settings.SETTINGS_DIR)
        self.session_defaults = SessionDefaults(self.settings)
        self.local_server = LocalServerStore(self.settings, self.llms)

        self.include_router(api_router, prefix="/api")
        self._ui_mounted = False
        self._client: SessionClient | None = None
        self.mcp_servers = None

    @property
    def client(self) -> SessionClient:
        if self._client is None:
            raise RuntimeError("app.client is ready once the app has started")
        return self._client

    @asynccontextmanager
    async def _run_agents(self):
        await self.local_server.load()
        inbox = LocalInbox(self.session_manager.base_dir)
        try:
            self._client = SessionClient(
                self.agents, inbox, MemoryFeed(), llms=self.llms
            )
            async with (
                self._connect_mcp_servers(),
                LocalWorker(self.agents, inbox, self._client.feed, llms=self.llms),
            ):
                yield
        finally:
            self._client = None
            inbox.close()

    @asynccontextmanager
    async def _connect_mcp_servers(self):
        try:
            from ..tools.mcp import MCPServers
        except ImportError:
            yield
            return
        async with MCPServers(self.settings, self.agents.values()) as mcp:
            self.mcp_servers = mcp
            try:
                yield
            finally:
                self.mcp_servers = None

    def _mount_ui(self) -> None:
        """Serve the bundled web UI at /, or a pointer page without it."""
        if self._ui_mounted:
            return
        self._ui_mounted = True
        if (_STATIC_DIR / "index.html").is_file():
            self.mount("/", _WebUI(directory=_STATIC_DIR, html=True), name="ui")
        else:

            async def fallback(request):
                return HTMLResponse(_FALLBACK_HTML)

            self.add_route("/", fallback, methods=["GET"], include_in_schema=False)

    @staticmethod
    def _reject_reload(uvicorn_kwargs: dict) -> None:
        if uvicorn_kwargs.get("reload"):
            raise ValueError(
                "reload needs an import string, not a live app — run "
                "`uvicorn my_app:app --reload` instead"
            )

    def serve(self, host: str = "0.0.0.0", port: int = 8000, **uvicorn_kwargs):
        """Run the app with uvicorn. Blocks until interrupted."""
        self._reject_reload(uvicorn_kwargs)
        import uvicorn

        uvicorn.run(self, host=host, port=port, **uvicorn_kwargs)

    async def a_serve(self, host: str = "0.0.0.0", port: int = 8000, **uvicorn_kwargs):
        """Serve on the *current* event loop; awaits until interrupted.

        Use instead of `serve()` when the app must run inside an async
        context whose resources live on this loop, which the agent's tool
        calls reach through the serving loop. `serve()` there would raise:
        `uvicorn.run` calls `asyncio.run`, which refuses to nest inside a
        running loop.
        """
        self._reject_reload(uvicorn_kwargs)
        import uvicorn

        await uvicorn.Server(
            uvicorn.Config(self, host=host, port=port, **uvicorn_kwargs)
        ).serve()
