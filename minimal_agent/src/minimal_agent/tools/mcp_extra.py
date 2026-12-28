"""connect_mcp_servers(): the MCP servers in the "mcp" setting, connected
when the mcp extra is installed. A process that runs agents opens it before
its worker, so every agent has the servers' tools."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from ..agent import Agent
from ..settings_store import SettingsStore

if TYPE_CHECKING:
    from .mcp import MCPServers


@asynccontextmanager
async def connect_mcp_servers(
    settings: SettingsStore, agents: Iterable[Agent]
) -> AsyncIterator["MCPServers | None"]:
    """Yields the open MCPServers, or None without the mcp extra."""
    try:
        from .mcp import MCPServers
    except ImportError:
        yield None
        return
    async with MCPServers(settings, agents) as servers:
        yield servers
