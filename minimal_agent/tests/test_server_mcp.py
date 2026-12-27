"""App: MCP servers set from Settings (/api/mcp-servers)."""

import json
import sys

import pytest
from fastapi.testclient import TestClient

from minimal_agent import App
from minimal_agent.agent import Agent
from minimal_agent.config import settings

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
    model = "stub-model"
    backend = "openai"
    reasoning_config = None


@pytest.fixture
def entry(tmp_path) -> dict:
    script = tmp_path / "fixture_server.py"
    script.write_text(FIXTURE_SERVER)
    return {"command": sys.executable, "args": [str(script)]}


def make_app(tmp_path) -> App:
    agent = Agent(
        llm=_LLM(),
        tools=[],
        prompt="You are a test agent.",
        context_sources=[],
        workspace_root=tmp_path / "ws",
    )
    return App(agents=agent, sessions_dir=tmp_path / "sessions")


def test_a_server_added_from_settings_gives_every_agent_its_tools(tmp_path, entry):
    with TestClient(make_app(tmp_path)) as client:
        assert client.get("/api/mcp-servers").json() == {
            "available": True,
            "servers": [],
        }

        resp = client.put("/api/mcp-servers/calc", json=entry)

        assert resp.status_code == 200
        assert resp.json()["connected"] is True
        assert resp.json()["tools"] == ["mcp__calc__add"]
        assert resp.json()["target"] == f"{sys.executable} {entry['args'][0]}"
        tools = client.get("/api/tools").json()["tools"]
        assert [t["name"] for t in tools] == ["mcp__calc__add"]
        [agent] = client.get("/api/config").json()["agents"]
        assert agent["tools"] == ["mcp__calc__add"]


def test_saved_servers_connect_on_the_next_start(tmp_path, entry):
    with TestClient(make_app(tmp_path)) as client:
        client.put("/api/mcp-servers/calc", json=entry)

    saved = json.loads((tmp_path / "settings" / "mcp.json").read_text())
    assert saved == {"mcpServers": {"calc": entry}}

    with TestClient(make_app(tmp_path)) as client:
        [server] = client.get("/api/mcp-servers").json()["servers"]
        assert server["name"] == "calc" and server["connected"] is True


def test_a_saved_server_that_fails_does_not_stop_the_app(tmp_path):
    folder = tmp_path / "settings"
    folder.mkdir()
    (folder / "mcp.json").write_text(
        json.dumps({"mcpServers": {"broken": {"command": "/no/such/command"}}})
    )

    with TestClient(make_app(tmp_path)) as client:
        [server] = client.get("/api/mcp-servers").json()["servers"]
        assert server["connected"] is False and server["error"]


def test_a_server_that_does_not_connect_is_refused_and_not_saved(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        resp = client.put("/api/mcp-servers/broken", json={"command": "/no/such"})

        assert resp.status_code == 400
        assert resp.json()["detail"]
        assert client.get("/api/mcp-servers").json()["servers"] == []
    assert not (tmp_path / "settings" / "mcp.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"command": "npx", "url": "https://example.com/mcp"},
        {"url": "https://example.com/mcp", "env": {"A": "b"}},
        {"command": "npx", "headers": {"A": "b"}},
        {"command": "npx", "unknown": 1},
    ],
)
def test_a_malformed_entry_is_rejected(tmp_path, body):
    with TestClient(make_app(tmp_path)) as client:
        assert client.put("/api/mcp-servers/x", json=body).status_code == 422


def test_a_name_that_cannot_be_in_tool_names_is_rejected(tmp_path, entry):
    with TestClient(make_app(tmp_path)) as client:
        assert client.put("/api/mcp-servers/a.b", json=entry).status_code == 422


def test_env_values_are_never_sent_back(tmp_path, entry):
    secret = "sk-very-secret"
    with TestClient(make_app(tmp_path)) as client:
        resp = client.put(
            "/api/mcp-servers/calc", json={**entry, "env": {"TOKEN": secret}}
        )

        assert resp.status_code == 200
        assert secret not in resp.text
        assert secret not in client.get("/api/mcp-servers").text


def test_removing_and_reconnecting(tmp_path, entry):
    with TestClient(make_app(tmp_path)) as client:
        client.put("/api/mcp-servers/calc", json=entry)

        assert client.post("/api/mcp-servers/calc/reconnect").json()["connected"]
        assert client.delete("/api/mcp-servers/calc").status_code == 204
        assert client.get("/api/tools").json()["tools"] == []
        assert client.delete("/api/mcp-servers/calc").status_code == 404
        assert client.post("/api/mcp-servers/calc/reconnect").status_code == 404


def test_the_settings_folder_is_the_apps(tmp_path, entry, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_DIR", str(tmp_path / "elsewhere"))
    with TestClient(make_app(tmp_path)) as client:
        client.put("/api/mcp-servers/calc", json=entry)
    assert (tmp_path / "elsewhere" / "mcp.json").exists()
