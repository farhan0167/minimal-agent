"""parse_mcp_server: the mcpServers entry format, ${VAR} expansion, errors."""

import pytest

from minimal_agent.tools.mcp.config import (
    MCPServerHTTP,
    MCPServerStdio,
    parse_mcp_server,
)


def test_parses_marketplace_style_stdio_entry():
    entry = {
        "command": "npx",
        "args": ["-y", "@notionhq/notion-mcp-server"],
        "env": {"OPENAPI_MCP_HEADERS": "{}"},
    }
    assert parse_mcp_server("notionApi", entry) == MCPServerStdio(
        name="notionApi",
        command="npx",
        args=["-y", "@notionhq/notion-mcp-server"],
        env={"OPENAPI_MCP_HEADERS": "{}"},
    )


def test_parses_http_entry():
    entry = {"url": "https://mcp.linear.app/mcp", "headers": {"Authorization": "x"}}
    assert parse_mcp_server("linear", entry) == MCPServerHTTP(
        name="linear",
        url="https://mcp.linear.app/mcp",
        headers={"Authorization": "x"},
    )


def test_permission_extensions_are_forwarded():
    server = parse_mcp_server(
        "fs",
        {"command": "npx", "require_permission": False, "trust_read_only_hints": True},
    )
    assert server.require_permission is False
    assert server.trust_read_only_hints is True


def test_a_pasted_snippet_gets_the_safe_settings_unasked():
    server = parse_mcp_server("fs", {"command": "npx"})
    assert server.require_permission is True
    assert server.trust_read_only_hints is False


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "x", "type": "stdio"},
        {"url": "http://h/mcp", "type": "streamable-http"},
    ],
)
def test_a_matching_type_field_is_accepted(entry):
    parse_mcp_server("s", entry)


def test_env_vars_are_expanded(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "ntn_secret")
    server = parse_mcp_server(
        "notion",
        {
            "url": "https://mcp.notion.com/mcp",
            "headers": {"Authorization": "Bearer ${NOTION_TOKEN}"},
        },
    )
    assert server.headers == {"Authorization": "Bearer ntn_secret"}


def test_an_unset_env_var_is_an_error(monkeypatch):
    monkeypatch.delenv("DEFINITELY_UNSET_VAR", raising=False)
    with pytest.raises(ValueError, match="DEFINITELY_UNSET_VAR"):
        parse_mcp_server("s", {"command": "x", "env": {"K": "${DEFINITELY_UNSET_VAR}"}})


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"command": "x", "url": "http://h"}, "exactly one"),
        ({"args": ["x"]}, "exactly one"),
        ({"command": "x", "type": "http"}, "does not match"),
        ("not an object", "JSON object"),
    ],
)
def test_malformed_entries_are_rejected(entry, message):
    with pytest.raises(ValueError, match=message):
        parse_mcp_server("s", entry)


@pytest.mark.parametrize("bad_name", ["has space", "has__dots.", "", "a/b"])
def test_a_name_that_cannot_be_in_tool_names_is_rejected(bad_name):
    with pytest.raises(ValueError, match="a-zA-Z0-9_-"):
        parse_mcp_server(bad_name, {"command": "x"})
