"""MCPServers against a real stdio MCP server, the way a script uses it: no App."""

import asyncio
import importlib
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from minimal_agent.agent import Agent
from minimal_agent.settings_store import FileSettings, MemorySettings
from minimal_agent.tools import ToolContext
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.mcp import MCPPassthroughInput, MCPServers

FIXTURE_SERVER = """
from mcp.server.fastmcp import FastMCP

server = FastMCP("fixture")


@server.tool(description="Add two integers.")
def add(a: int, b: int) -> int:
    return a + b


if __name__ == "__main__":
    server.run()
"""


class _LLM:
    model = "fake"
    backend = "openai"
    reasoning_config = None


@pytest.fixture
def entry(tmp_path: Path) -> dict:
    script = tmp_path / "fixture_server.py"
    script.write_text(FIXTURE_SERVER)
    return {"command": sys.executable, "args": [str(script)]}


@pytest.fixture
def store(tmp_path: Path) -> FileSettings:
    return FileSettings(tmp_path / "settings")


@pytest.fixture
def agent() -> Agent:
    return Agent(llm=_LLM(), tools=[])


def _names(agent: Agent) -> list[str]:
    return [t.name for t in agent.tools]


async def test_saved_servers_connect_on_entering_and_close_on_leaving(
    store, agent, entry
):
    await store.set("mcp", {"mcpServers": {"calc": entry}})

    async with MCPServers(store, [agent]) as mcp:
        [status] = mcp.status()
        assert status.connected and status.transport == "stdio"
        assert status.tools == ["mcp__calc__add"]
        assert _names(agent) == ["mcp__calc__add"]

    assert _names(agent) == []


async def test_a_saved_server_that_fails_is_a_status(store, agent, entry):
    await store.set(
        "mcp",
        {"mcpServers": {"calc": entry, "broken": {"command": "/no/such/command"}}},
    )

    async with MCPServers(store, [agent]) as mcp:
        statuses = {s.name: s for s in mcp.status()}
        assert statuses["calc"].connected
        assert not statuses["broken"].connected
        assert statuses["broken"].error
        assert _names(agent) == ["mcp__calc__add"]


async def test_adding_a_server_saves_it_and_hands_out_its_tools(store, agent, entry):
    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add("calc", entry)

        assert status.connected and status.tools == ["mcp__calc__add"]
        assert _names(agent) == ["mcp__calc__add"]
        assert await store.get("mcp") == {"mcpServers": {"calc": entry}}
        result = await agent.tools[0].invoke(
            agent.tools[0].input_schema(a=2, b=3), None
        )
        assert agent.tools[0].render_result_for_assistant(result) == "5"


async def test_a_server_that_fails_to_connect_is_not_saved(store, agent):
    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add("broken", {"command": "/no/such/command"})

        assert not status.connected and status.error
        assert await store.get("mcp") is None
        assert mcp.status() == []


async def test_an_unset_variable_is_the_error(store, agent, monkeypatch):
    monkeypatch.delenv("NOT_SET_TOKEN", raising=False)
    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add(
            "linear",
            {
                "url": "https://example.invalid/mcp",
                "headers": {"A": "${NOT_SET_TOKEN}"},
            },
        )

        assert status.transport == "http"
        assert "NOT_SET_TOKEN" in status.error


async def test_removing_a_server_takes_its_tools_away(store, agent, entry):
    async with MCPServers(store, [agent]) as mcp:
        await mcp.add("calc", entry)
        await mcp.remove("calc")

        assert _names(agent) == []
        assert mcp.status() == []
        assert await store.get("mcp") == {"mcpServers": {}}
        with pytest.raises(KeyError):
            await mcp.remove("calc")


async def test_reconnecting_opens_a_new_connection(store, agent, entry):
    async with MCPServers(store, [agent]) as mcp:
        await mcp.add("calc", entry)
        before = agent.tools[0]

        status = await mcp.reconnect("calc")

        assert status.connected
        assert agent.tools[0] is not before
        with pytest.raises(KeyError):
            await mcp.reconnect("missing")


async def test_connections_opened_and_closed_from_different_tasks(store, agent, entry):
    async with MCPServers(store, [agent]) as mcp:
        await asyncio.create_task(mcp.add("calc", entry))
        await asyncio.create_task(mcp.remove("calc"))

        assert _names(agent) == []


async def test_a_change_from_another_process_reaches_this_one(entry, tmp_path):
    shared = FileSettings(tmp_path / "settings")
    here, there = Agent(llm=_LLM(), tools=[]), Agent(llm=_LLM(), tools=[])

    async with MCPServers(shared, [here]) as mine, MCPServers(shared, [there]):
        await mine.add("calc", entry)
        assert _names(there) == ["mcp__calc__add"]

        await mine.remove("calc")
        assert _names(there) == []


async def test_a_script_adds_servers_in_code_with_no_file(agent, entry, tmp_path):
    async with MCPServers(MemorySettings(), [agent]) as mcp:
        await mcp.add("one", entry)
        await mcp.add("two", entry)

        assert sorted(_names(agent)) == ["mcp__one__add", "mcp__two__add"]
        tool = agent.tools[0]
        out = await tool.invoke(MCPPassthroughInput(a=20, b=22), ToolContext())
        assert tool.render_result_for_assistant(out) == "42"
    assert list(tmp_path.iterdir()) == [tmp_path / "fixture_server.py"]


async def test_variables_expand_when_connecting_and_stay_as_written(
    store, agent, entry, monkeypatch
):
    monkeypatch.setenv("FIXTURE_SCRIPT", entry["args"][0])
    written = {"command": sys.executable, "args": ["${FIXTURE_SCRIPT}"]}

    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add("calc", written)

        assert status.connected
        assert await store.get("mcp") == {"mcpServers": {"calc": written}}


def test_import_without_mcp_extra_gives_install_hint(monkeypatch):
    for mod in [m for m in sys.modules if m == "mcp" or m.startswith("mcp.")]:
        monkeypatch.delitem(sys.modules, mod)
    for mod in [m for m in sys.modules if m.startswith("minimal_agent.tools.mcp")]:
        monkeypatch.delitem(sys.modules, mod)
    # None in sys.modules makes `import mcp` raise ImportError at the guard.
    monkeypatch.setitem(sys.modules, "mcp", None)

    with pytest.raises(ImportError, match=r"mini-agent-kit\[mcp\]"):
        importlib.import_module("minimal_agent.tools.mcp")


class _NoInput(BaseModel):
    pass


class _OwnAdd(BaseTool[_NoInput, str]):
    name = "mcp__calc__add"
    input_schema = _NoInput

    async def invoke(self, args, ctx) -> str:
        return "own"


async def test_a_tool_an_agent_already_has_is_reported_as_left_out(store, entry):
    agent = Agent(llm=_LLM(), tools=[_OwnAdd()])

    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add("calc", entry)

        assert status.tools == ["mcp__calc__add"]
        assert status.left_out == ["mcp__calc__add"]
        assert [s.left_out for s in mcp.status()] == [["mcp__calc__add"]]
        assert isinstance(agent.tools[0], _OwnAdd) and len(agent.tools) == 1


async def test_a_command_that_never_answers_times_out(store, agent, monkeypatch):
    from minimal_agent.tools.mcp import servers

    monkeypatch.setattr(servers, "STDIO_CONNECT_TIMEOUT", 0.5)
    async with MCPServers(store, [agent]) as mcp:
        status = await mcp.add(
            "silent",
            {"command": sys.executable, "args": ["-c", "import time; time.sleep(30)"]},
        )

        assert status.error == "No answer after 0.5s"
        assert await store.get("mcp") is None
