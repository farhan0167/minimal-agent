"""Connecting to one MCP server: transport, handshake, tool discovery."""

from contextlib import AsyncExitStack
from typing import List

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from .adapter import MCPToolAdapter
from .config import MCPServerConfig, MCPServerStdio


async def connect_server(
    stack: AsyncExitStack, config: MCPServerConfig
) -> List[MCPToolAdapter]:
    """Open one server on the stack and return its tools (tools/list runs
    once). The tools work until the stack closes."""
    if isinstance(config, MCPServerStdio):
        transport = stdio_client(
            StdioServerParameters(
                command=config.command,
                args=config.args,
                env=config.env or None,
            )
        )
        read, write = await stack.enter_async_context(transport)
    else:
        transport = streamablehttp_client(config.url, headers=config.headers or None)
        read, write, _get_session_id = await stack.enter_async_context(transport)
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    listing = await session.list_tools()
    return [
        MCPToolAdapter(
            session=session,
            server_name=config.name,
            tool=tool,
            require_permission=config.require_permission,
            trust_read_only_hints=config.trust_read_only_hints,
        )
        for tool in listing.tools
    ]
