"""minimal_agent.tools.mcp — MCP server tools as ordinary `BaseTool`s.

`MCPServers` connects the servers in the "mcp" setting and hands their tools
to agents, kept matching the setting while it runs.

Requires the mcp extra: pip install "mini-agent-kit[mcp]".
"""

try:
    import mcp as _mcp  # noqa: F401
except ImportError as e:
    raise ImportError(
        'MCP support requires the mcp extra — pip install "mini-agent-kit[mcp]"'
    ) from e

from .adapter import MCPPassthroughInput, MCPToolAdapter, MCPToolError
from .servers import MCPServers, MCPServerStatus

__all__ = [
    "MCPPassthroughInput",
    "MCPServerStatus",
    "MCPServers",
    "MCPToolAdapter",
    "MCPToolError",
]
