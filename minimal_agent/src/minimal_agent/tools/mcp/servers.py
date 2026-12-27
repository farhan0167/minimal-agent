"""`MCPServers` — the MCP servers saved in settings, connected while the app
runs, their tools handed to the agents.

The "mcp" setting holds the standard `{"mcpServers": {...}}` document (see
[config.py](config.py)). Every change to it, from this process or another
sharing the store, makes this process connect and disconnect to match.
"""

import asyncio
from collections.abc import Iterable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Literal

from ...agent import Agent
from ...settings_store import SettingsStore
from .adapter import MCPToolAdapter
from .config import MCPServerConfig, MCPServerStdio, parse_mcp_server
from .connect import connect_server

SETTING = "mcp"
# A command may download its server first (npx, uvx), which on a slow
# network takes minutes; a URL answers or it doesn't.
STDIO_CONNECT_TIMEOUT = 180
HTTP_CONNECT_TIMEOUT = 60


@dataclass
class MCPServerStatus:
    name: str
    transport: Literal["stdio", "http"]
    target: str
    """The command line it runs, or its URL."""
    connected: bool
    error: str | None = None
    tools: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    """Its tools no agent got, because the agent has its own tool of that
    name."""


class _Connection:
    """One server, held open by its own task: the MCP SDK's transports must
    be closed by the task that opened them."""

    def __init__(self, name: str, entry: dict) -> None:
        self.name = name
        self.entry = entry
        self.tools: list[MCPToolAdapter] = []
        self.error: str | None = None
        self._close = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def open(self) -> None:
        """Connect. A failure is kept as `error`, never raised."""
        try:
            config = parse_mcp_server(self.name, self.entry)
        except ValueError as e:
            self.error = str(e)
            return
        timeout = (
            STDIO_CONNECT_TIMEOUT
            if isinstance(config, MCPServerStdio)
            else HTTP_CONNECT_TIMEOUT
        )
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._hold(config, ready))
        try:
            self.tools = await asyncio.wait_for(ready, timeout)
        except asyncio.TimeoutError:
            self.error = f"No answer after {timeout}s"
            task, self._task = self._task, None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        except Exception as e:
            self.error = _describe(e)
            await self.close()

    async def _hold(self, config: MCPServerConfig, ready: asyncio.Future) -> None:
        try:
            async with AsyncExitStack() as stack:
                ready.set_result(await connect_server(stack, config))
                await self._close.wait()
        except Exception as e:
            if not ready.done():
                ready.set_exception(e)

    async def close(self) -> None:
        if self._task is None:
            return
        self._close.set()
        task, self._task = self._task, None
        try:
            await asyncio.wait_for(task, 10)
        except (asyncio.TimeoutError, Exception):
            pass
        self.tools = []

    def status(self, left_out: set[str] = frozenset()) -> MCPServerStatus:
        names = [t.name for t in self.tools]
        return MCPServerStatus(
            name=self.name,
            transport="stdio" if "command" in self.entry else "http",
            target=(
                " ".join([self.entry["command"], *self.entry.get("args", [])])
                if "command" in self.entry
                else str(self.entry.get("url", ""))
            ),
            connected=self.error is None,
            error=self.error,
            tools=names,
            left_out=[n for n in names if n in left_out],
        )


def _describe(error: BaseException) -> str:
    """The innermost message, so a failure inside a task group reads as its
    cause rather than "unhandled errors in a TaskGroup"."""
    while getattr(error, "exceptions", None):
        error = error.exceptions[0]
    return str(error) or type(error).__name__


class MCPServers:
    """The MCP servers in the "mcp" setting, each with its own connection.
    Keeps this process's connections matching the setting and hands the
    agents the tools of the connected ones.

    Use it as an async with block: entering connects the saved servers and
    listens for changes to the setting, leaving closes every connection.
    A server that fails to connect shows its error in status(); it never
    stops the block from opening.
    """

    def __init__(self, settings: SettingsStore, agents: Iterable[Agent]) -> None:
        self._settings = settings
        self._agents = list(agents)
        self._connections: dict[str, _Connection] = {}
        self._lock = asyncio.Lock()
        self._unsubscribe = None
        self._left_out: set[str] = set()

    async def __aenter__(self) -> "MCPServers":
        await self._sync(await self._settings.get(SETTING))
        self._unsubscribe = self._settings.subscribe(SETTING, self._sync)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        async with self._lock:
            for connection in self._connections.values():
                await connection.close()
            self._connections.clear()
            self._hand_out_tools()

    def status(self) -> list[MCPServerStatus]:
        return [c.status(self._left_out) for c in self._connections.values()]

    async def add(self, name: str, entry: dict) -> MCPServerStatus:
        """Connect to the server, and save it only if that worked. Replaces
        a saved server of the same name; a failed attempt leaves it as it
        was."""
        connection = _Connection(name, entry)
        await connection.open()
        if connection.error is not None:
            return connection.status()
        async with self._lock:
            old = self._connections.pop(name, None)
            self._connections[name] = connection
            self._hand_out_tools()
        if old is not None:
            await old.close()
        await self._settings.set(SETTING, _with(await self._saved(), name, entry))
        return connection.status(self._left_out)

    async def remove(self, name: str) -> None:
        """Forget the server. Raises KeyError if it isn't saved."""
        saved = await self._saved()
        del saved[name]
        await self._settings.set(SETTING, {"mcpServers": saved})

    async def reconnect(self, name: str) -> MCPServerStatus:
        """Close the server's connection and open it again, in this process.
        Raises KeyError if it isn't saved."""
        async with self._lock:
            old = self._connections[name]
            await old.close()
            connection = _Connection(name, old.entry)
            await connection.open()
            self._connections[name] = connection
            self._hand_out_tools()
        return connection.status(self._left_out)

    async def _saved(self) -> dict[str, dict]:
        value = await self._settings.get(SETTING) or {}
        return dict(value.get("mcpServers", {}))

    async def _sync(self, value: dict | None) -> None:
        """Make this process's connections match the setting: close servers
        that are gone or whose entry changed, connect the ones not open. A
        server already open with the same entry is left alone."""
        entries = (value or {}).get("mcpServers", {})
        async with self._lock:
            for name in list(self._connections):
                if self._connections[name].entry != entries.get(name):
                    await self._connections.pop(name).close()
            new = [
                _Connection(name, entry)
                for name, entry in entries.items()
                if name not in self._connections
            ]
            await asyncio.gather(*(c.open() for c in new))
            for connection in new:
                self._connections[connection.name] = connection
            self._hand_out_tools()

    def _hand_out_tools(self) -> None:
        tools = [t for c in self._connections.values() for t in c.tools]
        self._left_out = {
            name for agent in self._agents for name in agent.set_mcp_tools(tools)
        }


def _with(saved: dict[str, dict], name: str, entry: dict) -> dict:
    return {"mcpServers": {**saved, name: entry}}
