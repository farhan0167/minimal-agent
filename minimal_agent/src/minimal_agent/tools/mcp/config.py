"""MCP server configs, and parsing them from the ecosystem-standard
`mcpServers` entries MCP marketplaces publish and Claude Desktop / Cursor /
VS Code read, so a server's install snippet pastes in unchanged:

    {
      "mcpServers": {
        "notionApi": {
          "command": "npx",
          "args": ["-y", "@notionhq/notion-mcp-server"],
          "env": {"NOTION_TOKEN": "${NOTION_TOKEN}"}
        },
        "linear": {
          "url": "https://mcp.linear.app/mcp",
          "headers": {"Authorization": "Bearer ${LINEAR_TOKEN}"}
        }
      }
    }

An entry with `command` is stdio; one with `url` is streamable HTTP. String
values may reference environment variables as `${VAR}`, expanded when the
server connects, so secrets can stay in the environment. The non-standard
keys `require_permission` (default true) and `trust_read_only_hints`
(default false) are our extensions.

Pure data: this module imports nothing from the `mcp` SDK. See
[.claude/specifications/mcp-integration.md](../../../.claude/specifications/mcp-integration.md).
"""

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Union

# The server name becomes the first segment of every derived tool name
# (mcp__<server>__<tool>), so it must stay function-calling-safe.
_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _validate_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise ValueError(
            f"MCP server name {name!r} must match [a-zA-Z0-9_-]+ — it is "
            "embedded in tool names shipped to the model."
        )


@dataclass(frozen=True)
class MCPServerStdio:
    """An MCP server run as a local subprocess over stdio."""

    name: str
    command: str
    args: List[str] = field(default_factory=list)
    env: Dict[str, str] = field(default_factory=dict)
    # Tools from this server prompt through the session's
    # permission_callback. Hosts that trust the server set this False.
    require_permission: bool = True
    # Whether to believe the server's own readOnlyHint annotation and skip
    # the prompt for tools it declares harmless. Off by default: the hint is
    # an untrusted claim by the party being gated, so trusting it is the
    # host's call to make, not the server's. Turning it on for a chatty
    # read-only server is the intended use.
    trust_read_only_hints: bool = False

    def __post_init__(self) -> None:
        _validate_name(self.name)


@dataclass(frozen=True)
class MCPServerHTTP:
    """An MCP server reached over streamable HTTP."""

    name: str
    url: str
    headers: Dict[str, str] = field(default_factory=dict)
    require_permission: bool = True
    # See MCPServerStdio.trust_read_only_hints. Especially worth leaving off
    # here: a hosted server's annotations are controlled by its operator.
    trust_read_only_hints: bool = False

    def __post_init__(self) -> None:
        _validate_name(self.name)


MCPServerConfig = Union[MCPServerStdio, MCPServerHTTP]


_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# `type` values seen in marketplace snippets, normalized per transport.
_STDIO_TYPES = {"stdio"}
_HTTP_TYPES = {"http", "streamable-http", "streamable_http"}


def _expand(value: str, *, server: str) -> str:
    """Substitute ${VAR} from the environment; unset variables fail fast."""

    def replace(match: re.Match) -> str:
        var = match.group(1)
        expanded = os.environ.get(var)
        if expanded is None:
            raise ValueError(
                f"MCP server {server!r}: environment variable {var!r} "
                f"is not set (referenced as ${{{var}}})"
            )
        return expanded

    return _VAR_RE.sub(replace, value)


def _expand_dict(values: dict, *, server: str) -> dict:
    return {k: _expand(v, server=server) for k, v in values.items()}


def parse_mcp_server(name: str, entry: dict) -> MCPServerConfig:
    """One `mcpServers` entry as a server config, with ${VAR} expanded.
    Raises ValueError on a malformed entry or an unset variable."""
    if not isinstance(entry, dict):
        raise ValueError(f"MCP server {name!r} must be a JSON object")

    has_command = "command" in entry
    has_url = "url" in entry
    if has_command == has_url:
        raise ValueError(
            f"MCP server {name!r} must have exactly one of "
            "'command' (stdio) or 'url' (streamable HTTP)"
        )

    declared = entry.get("type")
    if declared is not None:
        expected = _STDIO_TYPES if has_command else _HTTP_TYPES
        if declared not in expected:
            transport = "command (stdio)" if has_command else "url (streamable HTTP)"
            raise ValueError(
                f"MCP server {name!r} declares type {declared!r}, which does "
                f"not match its {transport} transport"
            )

    require_permission = bool(entry.get("require_permission", True))
    trust_read_only_hints = bool(entry.get("trust_read_only_hints", False))

    if has_command:
        return MCPServerStdio(
            name=name,
            command=_expand(entry["command"], server=name),
            args=[_expand(a, server=name) for a in entry.get("args", [])],
            env=_expand_dict(entry.get("env", {}), server=name),
            require_permission=require_permission,
            trust_read_only_hints=trust_read_only_hints,
        )
    return MCPServerHTTP(
        name=name,
        url=_expand(entry["url"], server=name),
        headers=_expand_dict(entry.get("headers", {}), server=name),
        require_permission=require_permission,
        trust_read_only_hints=trust_read_only_hints,
    )
