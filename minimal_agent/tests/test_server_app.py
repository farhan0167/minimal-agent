"""App (minimal_agent.server) — sessions CRUD, chat over the inbox and the
event stream, registry routing, user-route precedence over the UI mount."""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import ClassVar

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from pydantic import BaseModel

from minimal_agent import App
from minimal_agent.agent import (
    INTERRUPTED_RESPONSE_MARKER,
    Agent,
    CompactingContext,
    Context,
)
from minimal_agent.config import Backend, settings
from minimal_agent.llm.local_server import (
    LocalServerUnreachableError,
    check_local_server,
)
from minimal_agent.llm.types import (
    ContentPart,
    GenerateResponse,
    ImagePart,
    ImageUrl,
    StreamChunk,
    ToolCallDelta,
    Usage,
)
from minimal_agent.server.routes import local_server as local_server_routes
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.builtin import Event, Sleep, WaitFor
from minimal_agent.tools.context import ToolContext

# --- Stub LLM -----------------------------------------------------------


class StubLLM:
    """Duck-typed LLM: streams a fixed reply in two chunks, no tool calls."""

    def __init__(self, text: str = "Hello from stub."):
        self.model = "stub-model"
        self.backend = "openai"
        self.text = text
        self.thinking: list[tuple[bool, str | None]] = []

    async def generate(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        return GenerateResponse(text=self.text, usage=self._usage())

    async def stream(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        self.thinking.append((reasoning, effort))
        mid = len(self.text) // 2
        yield StreamChunk(text=self.text[:mid])
        yield StreamChunk(text=self.text[mid:])
        yield StreamChunk(finish_reason="stop", usage=self._usage())

    def _usage(self) -> Usage:
        return Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)


def make_agent(text: str = "Hello from stub.") -> Agent:
    return Agent(
        llm=StubLLM(text),
        tools=[],
        prompt="You are a test agent.",
    )


def make_app(tmp_path, agents=None, **kwargs) -> App:
    if agents is None:
        agents = make_agent()
    return App(agents=agents, sessions_dir=tmp_path / "sessions", **kwargs)


@pytest.fixture(autouse=True)
def _reset_sse_appstatus():
    """sse-starlette keeps a class-level exit event bound to the first
    event loop that runs a response; TestClient spins a fresh loop per
    context, so reset it between tests."""
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None


@pytest.fixture
def serve(unused_tcp_port):
    """Run an App on real uvicorn: TestClient can't read an event stream
    that never ends."""

    @asynccontextmanager
    async def start(app: App) -> AsyncIterator[httpx.AsyncClient]:
        config = uvicorn.Config(
            app, host="127.0.0.1", port=unused_tcp_port, log_level="warning"
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve())
        while not server.started:
            if task.done():
                await task
            await asyncio.sleep(0.01)
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{unused_tcp_port}/api"
            ) as http:
                yield http
        finally:
            server.should_exit = True
            await task

    return start


async def create(http: httpx.AsyncClient, agent: str | None = None) -> str:
    resp = await http.post("/sessions", json={"agent": agent})
    assert resp.status_code == 201
    return resp.json()["session_id"]


async def send(http: httpx.AsyncClient, session_id: str, message: str, **body) -> str:
    resp = await http.post(
        f"/sessions/{session_id}/messages", json={"message": message, **body}
    )
    assert resp.status_code == 202
    return resp.json()["item_id"]


async def watch(
    http: httpx.AsyncClient, session_id: str, *, after: int = 0, until: str
) -> list[dict]:
    """The session's events after `after`, up to the first of type `until`."""
    events = []
    async with asyncio.timeout(5):
        async with http.stream(
            "GET", f"/sessions/{session_id}/events", params={"after": after}
        ) as resp:
            assert resp.status_code == 200
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    event = json.loads(line.removeprefix("data:"))
                    events.append(event)
                    if event["type"] == until:
                        return events
    raise AssertionError(f"the stream ended before {until}")


def of_type(events: list[dict], event_type: str) -> list[dict]:
    return [e["data"] for e in events if e["type"] == event_type]


def send_and_wait(client: TestClient, session_id: str, message: str) -> None:
    """Send, then poll until the agent is done. For tests that only need
    the run to have happened."""
    url = f"/api/sessions/{session_id}/messages"
    assert client.post(url, json={"message": message}).status_code == 202
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get(url).json()
        if not state["running"] and not state["pending"]:
            return
        time.sleep(0.01)
    raise AssertionError("the run never finished")


# --- Basics --------------------------------------------------------------


def test_health_and_config(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}

        config = client.get("/api/config").json()
        assert config["default_agent"] == "default"
        (agent_info,) = config["agents"]
        assert agent_info["name"] == "default"
        assert agent_info["model"] == "stub-model"
        assert agent_info["backend"] == "openai"
        assert agent_info["tools"] == []


def test_config_lists_the_backends_a_session_can_switch_to(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LLM_BACKEND", Backend.OPENAI)
    monkeypatch.setattr(settings, "LLM_BACKEND_API_KEY", None)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "openrouter-key")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/config").json()["backends"] == ["openai", "openrouter"]


def test_a_message_on_a_backend_without_a_key_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    monkeypatch.setattr(settings, "LLM_BACKEND", Backend.OPENAI)
    app = make_app(tmp_path)
    with TestClient(app) as client:
        session_id = client.post("/api/sessions", json={}).json()["session_id"]
        resp = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"message": "hi", "backend": "anthropic", "model": "claude"},
        )
        assert resp.status_code == 400
        assert "anthropic" in resp.json()["detail"]


def test_a_backend_without_a_model_is_malformed(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        session_id = client.post("/api/sessions", json={}).json()["session_id"]
        resp = client.post(
            f"/api/sessions/{session_id}/messages",
            json={"message": "hi", "backend": "openrouter"},
        )
        assert resp.status_code == 422


@pytest.fixture
def openrouter_key(monkeypatch):
    monkeypatch.setattr(settings, "LLM_BACKEND", Backend.OPENAI)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "openrouter-key")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)


def test_new_sessions_start_on_the_agents_own_model_by_default(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        (agent_info,) = client.get("/api/config").json()["agents"]
        assert agent_info["session_default"] == {
            "backend": "openai",
            "model": "stub-model",
            "saved": False,
        }


def test_a_saved_default_is_where_new_sessions_start(tmp_path, openrouter_key):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        before = client.post("/api/sessions", json={}).json()

        resp = client.put(
            "/api/agents/default/session-default",
            json={"backend": "openrouter", "model": "qwen/qwen3-coder"},
        )
        assert resp.json() == {
            "backend": "openrouter",
            "model": "qwen/qwen3-coder",
            "saved": True,
        }

        after = client.post("/api/sessions", json={}).json()
        assert (after["backend"], after["model"]) == ("openrouter", "qwen/qwen3-coder")
        reread = client.get(f"/api/sessions/{before['session_id']}").json()
        assert (reread["backend"], reread["model"]) == ("openai", "stub-model")


def test_a_saved_default_survives_a_restart(tmp_path, openrouter_key):
    with TestClient(make_app(tmp_path)) as client:
        client.put(
            "/api/agents/default/session-default",
            json={"backend": "openrouter", "model": "qwen/qwen3-coder"},
        )

    with TestClient(make_app(tmp_path)) as client:
        (agent_info,) = client.get("/api/config").json()["agents"]
        assert agent_info["session_default"]["model"] == "qwen/qwen3-coder"


def test_reset_goes_back_to_the_agents_own_model(tmp_path, openrouter_key):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        client.put(
            "/api/agents/default/session-default",
            json={"backend": "openrouter", "model": "qwen/qwen3-coder"},
        )

        resp = client.delete("/api/agents/default/session-default")

        assert resp.json() == {
            "backend": "openai",
            "model": "stub-model",
            "saved": False,
        }
        session = client.post("/api/sessions", json={}).json()
        assert session["model"] == "stub-model"


def test_a_default_on_a_backend_without_a_key_is_refused(tmp_path, openrouter_key):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.put(
            "/api/agents/default/session-default",
            json={"backend": "anthropic", "model": "claude"},
        )
        assert resp.status_code == 400

        assert (
            client.put(
                "/api/agents/nope/session-default",
                json={"backend": "openai", "model": "x"},
            ).status_code
            == 404
        )
        assert (
            client.put(
                "/api/agents/default/session-default",
                json={"backend": "openai", "model": ""},
            ).status_code
            == 422
        )


@pytest.fixture
def local_server_answers(monkeypatch):
    """The local server check, answering without a network call."""
    checked = []

    async def answer(base_url, api_key):
        checked.append((base_url, api_key))
        return ["llama3.2"]

    monkeypatch.setattr(local_server_routes, "check_local_server", answer)
    return checked


def test_a_local_server_makes_localhost_a_backend(tmp_path, local_server_answers):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert "localhost" not in client.get("/api/config").json()["backends"]

        resp = client.put(
            "/api/local-server", json={"base_url": "http://localhost:11434/v1/"}
        )

        assert resp.json() == {
            "base_url": "http://localhost:11434/v1",
            "has_api_key": False,
            "models": ["llama3.2"],
        }
        config = client.get("/api/config").json()
        assert "localhost" in config["backends"]
        assert config["local_server"] == {
            "base_url": "http://localhost:11434/v1",
            "has_api_key": False,
        }


def test_the_local_server_survives_a_restart_and_keeps_its_key_private(
    tmp_path, local_server_answers
):
    with TestClient(make_app(tmp_path)) as client:
        client.put(
            "/api/local-server",
            json={"base_url": "http://localhost:8000/v1", "api_key": "local-key"},
        )
    saved = tmp_path / "settings" / "local_server.json"
    assert not (tmp_path / "sessions" / "local_server.json").exists()
    assert saved.stat().st_mode & 0o777 == 0o600

    with TestClient(make_app(tmp_path)) as client:
        config = client.get("/api/config").json()
        assert "localhost" in config["backends"]
        assert config["local_server"]["has_api_key"] is True
        assert "local-key" not in json.dumps(config)


def test_a_new_url_keeps_the_saved_key_unless_told(tmp_path, local_server_answers):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        client.put(
            "/api/local-server",
            json={"base_url": "http://localhost:8000/v1", "api_key": "local-key"},
        )
        kept = client.put(
            "/api/local-server", json={"base_url": "http://localhost:9000/v1"}
        ).json()
        removed = client.put(
            "/api/local-server",
            json={"base_url": "http://localhost:9000/v1", "api_key": ""},
        ).json()

    assert kept["has_api_key"] is True
    assert removed["has_api_key"] is False
    assert local_server_answers[1] == ("http://localhost:9000/v1", "local-key")


def test_a_local_server_that_does_not_answer_is_refused(tmp_path, monkeypatch):
    async def no_answer(base_url, api_key):
        raise LocalServerUnreachableError(f"No server answered at {base_url}")

    monkeypatch.setattr(local_server_routes, "check_local_server", no_answer)
    app = make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.put(
            "/api/local-server", json={"base_url": "http://localhost:1/v1"}
        )
        assert resp.status_code == 400
        assert "localhost:1" in resp.json()["detail"]
        assert client.get("/api/config").json()["local_server"] is None

        not_a_url = client.put("/api/local-server", json={"base_url": "localhost"})
        assert not_a_url.status_code == 422


def test_removing_the_local_server(tmp_path, local_server_answers):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        client.put("/api/local-server", json={"base_url": "http://localhost:8000/v1"})

        assert client.delete("/api/local-server").status_code == 204

        config = client.get("/api/config").json()
        assert "localhost" not in config["backends"]
        assert config["local_server"] is None


async def test_the_check_reports_a_server_that_is_not_there(unused_tcp_port):
    with pytest.raises(LocalServerUnreachableError, match="No OpenAI-compatible"):
        await check_local_server(f"http://127.0.0.1:{unused_tcp_port}/v1", None)


def test_agents_and_tools_listing(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        agents = client.get("/api/agents").json()["agents"]
        assert agents == [{"name": "default", "display_name": "Default"}]

        tools = client.get("/api/tools").json()["tools"]
        assert tools == []

        assert client.get("/api/tools", params={"agent": "nope"}).status_code == 404


# --- Sessions CRUD -------------------------------------------------------


def test_session_lifecycle(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        created = client.post("/api/sessions", json={})
        assert created.status_code == 201
        session = created.json()
        assert session["agent"] == "default"
        assert session["model"] == "stub-model"
        session_id = session["session_id"]

        listed = client.get("/api/sessions").json()["sessions"]
        assert [s["session_id"] for s in listed] == [session_id]
        assert listed[0]["agent"] == "default"

        fetched = client.get(f"/api/sessions/{session_id}")
        assert fetched.status_code == 200
        assert fetched.json()["session_id"] == session_id

        assert client.delete(f"/api/sessions/{session_id}").status_code == 204
        assert client.get(f"/api/sessions/{session_id}").status_code == 404
        assert client.delete(f"/api/sessions/{session_id}").status_code == 404


def test_create_session_with_variables(tmp_path):
    agent = Agent(llm=StubLLM("ok"), tools=[], prompt="Plan: {{ plan }}.")
    app = make_app(tmp_path, agents=agent)
    with TestClient(app) as client:
        created = client.post("/api/sessions", json={"variables": {"plan": "pro"}})
        refused = client.post("/api/sessions", json={"variables": {"skills": []}})

    assert created.status_code == 201
    manager = agent.session_manager
    meta = asyncio.run(manager.read_meta(created.json()["session_id"]))
    assert meta.variables == {"plan": "pro"}
    assert refused.status_code == 422
    assert "'skills' is a built-in" in refused.json()["detail"]


def test_create_session_unknown_agent(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.post("/api/sessions", json={"agent": "nope"})
        assert resp.status_code == 404


def test_multi_agent_requires_name(tmp_path):
    agents = {
        "alpha": make_agent(text="I am alpha."),
        "beta": make_agent(text="I am beta."),
    }
    app = make_app(tmp_path, agents=agents)
    with TestClient(app) as client:
        assert client.post("/api/sessions", json={}).status_code == 422
        resp = client.post("/api/sessions", json={"agent": "beta"})
        assert resp.status_code == 201
        assert resp.json()["agent"] == "beta"


# --- Chat: send, watch, stop ---------------------------------------------


async def test_send_streams_the_reply_and_saves_it(tmp_path, serve):
    async with serve(make_app(tmp_path)) as http:
        session_id = await create(http)
        item_id = await send(http, session_id, "hi")
        events = await watch(http, session_id, until="run.ended")

        assert [e["type"] for e in events] == [
            "item.queued",
            "item.delivered",
            "run.started",
            "delta",
            "delta",
            "assistant",
            "run.ended",
        ]
        assert [e["seq"] for e in events] == list(range(1, 8))
        assert of_type(events, "item.queued")[0]["item_id"] == item_id
        assert "".join(d["text"] for d in of_type(events, "delta")) == (
            "Hello from stub."
        )
        (assistant,) = of_type(events, "assistant")
        assert assistant["message"]["content"] == "Hello from stub."
        (ended,) = of_type(events, "run.ended")
        assert ended["status"] == "completed"
        assert ended["usage"]["total_tokens"] == 15

        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        assert [m["role"] for m in state["messages"]] == ["user", "assistant"]
        assert state["messages"][1]["content"] == "Hello from stub."
        assert state["pending"] == []
        assert state["running"] is False
        assert state["seq"] == 7

        replay = await watch(http, session_id, after=5, until="run.ended")
        assert [e["seq"] for e in replay] == [6, 7]


async def test_send_sets_thinking_for_the_run(tmp_path, serve):
    agent = make_agent()
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "hi", reasoning=False, effort="high")
        await watch(http, session_id, until="run.ended")

    assert agent.llm.thinking == [(False, "high")]


async def test_a_repeated_dedupe_key_is_queued_once(tmp_path, serve):
    async with serve(make_app(tmp_path)) as http:
        session_id = await create(http)
        first = await send(http, session_id, "hi", dedupe_key="msg-1")
        again = await send(http, session_id, "hi", dedupe_key="msg-1")
        events = await watch(http, session_id, until="run.ended")

    assert again == first
    assert len(of_type(events, "item.queued")) == 1


class ReasoningStubLLM(StubLLM):
    """Streams a thinking trace ahead of the answer, then commits both."""

    async def stream(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        yield StreamChunk(reasoning="Let me ")
        yield StreamChunk(reasoning="think.")
        mid = len(self.text) // 2
        yield StreamChunk(text=self.text[:mid])
        yield StreamChunk(text=self.text[mid:])
        yield StreamChunk(finish_reason="stop", usage=self._usage())


async def test_reasoning_streams_and_is_saved(tmp_path, serve):
    agent = Agent(
        llm=ReasoningStubLLM(),
        tools=[],
        prompt="You are a test agent.",
    )
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "hi")
        events = await watch(http, session_id, until="run.ended")

        reasoning = "".join(d["text"] for d in of_type(events, "reasoning"))
        assert reasoning == "Let me think."
        deltas = "".join(d["text"] for d in of_type(events, "delta"))
        assert deltas == "Hello from stub."
        (assistant,) = of_type(events, "assistant")
        assert assistant["message"]["reasoning"] == "Let me think."

        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        assert state["messages"][1]["reasoning"] == "Let me think."


class ToolCallStubLLM(StubLLM):
    """Streams a tool call in argument fragments, then answers with text.

    Mimics OpenAI's wire shape: the first fragment carries id + name, the
    rest carry incremental JSON string chunks of the arguments.
    """

    async def stream(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        if not any(m.role.value == "tool" for m in messages):
            yield StreamChunk(
                tool_calls=[ToolCallDelta(index=0, id="call_1", name="echo")]
            )
            yield StreamChunk(tool_calls=[ToolCallDelta(index=0, arguments='{"tex')])
            yield StreamChunk(
                tool_calls=[ToolCallDelta(index=0, arguments='t": "hi"}')]
            )
            yield StreamChunk(finish_reason="tool_calls", usage=self._usage())
        else:
            yield StreamChunk(text=self.text)
            yield StreamChunk(finish_reason="stop", usage=self._usage())


class EchoInput(BaseModel):
    text: str


class EchoTool(BaseTool[EchoInput, str]):
    name: ClassVar[str] = "echo"
    input_schema: ClassVar[type[BaseModel]] = EchoInput

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
        self.started.set()
        await self.release.wait()
        return args.text


def tool_agent(tmp_path, tool: BaseTool, llm: StubLLM | None = None) -> Agent:
    return Agent(
        llm=llm or ToolCallStubLLM(),
        tools=[tool],
        prompt="You are a test agent.",
    )


async def test_tool_call_deltas_stream(tmp_path, serve):
    async with serve(
        make_app(tmp_path, agents=tool_agent(tmp_path, EchoTool()))
    ) as http:
        session_id = await create(http)
        await send(http, session_id, "hi")
        events = await watch(http, session_id, until="run.ended")

    assert [d["tool_calls"] for d in of_type(events, "tool_call_delta")] == [
        [{"index": 0, "id": "call_1", "name": "echo"}],
        [{"index": 0, "arguments": '{"tex'}],
        [{"index": 0, "arguments": 't": "hi"}'}],
    ]
    first_assistant = of_type(events, "assistant")[0]["message"]
    assert first_assistant["tool_calls"][0]["arguments"] == {"text": "hi"}
    (tool_result,) = of_type(events, "tool_result")
    assert tool_result["message"]["content"] == "hi"


_PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="


class ShowInput(BaseModel):
    path: str


class ShowImageTool(BaseTool[ShowInput, str]):
    """Multimodal tool: text on the tool message, image relocated."""

    name: ClassVar[str] = "echo"
    input_schema: ClassVar[type[BaseModel]] = ShowInput

    async def invoke(self, args: ShowInput, ctx: ToolContext) -> str:
        return "read 1 image"

    def render_parts_for_assistant(self, out: str) -> list[ContentPart]:
        return [ImagePart(image_url=ImageUrl(url=_PIXEL))]


class ShowStubLLM(StubLLM):
    async def stream(self, *, messages, **kw):
        if not any(m.role.value == "tool" for m in messages):
            yield StreamChunk(tool_calls=[ToolCallDelta(index=0, id="c1", name="echo")])
            yield StreamChunk(
                tool_calls=[ToolCallDelta(index=0, arguments='{"path": "x.png"}')]
            )
            yield StreamChunk(finish_reason="tool_calls", usage=self._usage())
        else:
            yield StreamChunk(text="That's a pixel.")
            yield StreamChunk(finish_reason="stop", usage=self._usage())


async def test_image_parts_flushed_after_a_tool_batch_stream(tmp_path, serve):
    """The loop can't put non-text parts on a `tool` message, so it flushes
    them as a trailing user message. It must reach the UI live, as
    user_parts, and match what a reload shows."""
    agent = tool_agent(tmp_path, ShowImageTool(), llm=ShowStubLLM())
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "hi")
        events = await watch(http, session_id, until="run.ended")

        (parts,) = of_type(events, "user_parts")
        assert parts["message"]["role"] == "user"
        assert parts["message"]["content"] == [
            {"type": "image_url", "image_url": {"url": _PIXEL}}
        ]
        types = [e["type"] for e in events]
        assert types.index("tool_result") < types.index("user_parts")

        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        history = state["messages"]

    # The web UI tells a flush from a typed upload by the tool message right
    # before it (assistant → tool → user(parts)). Pin that ordering.
    flush_idx = next(
        i
        for i, m in enumerate(history)
        if m["role"] == "user" and isinstance(m["content"], list)
    )
    assert history[flush_idx]["content"] == parts["message"]["content"]
    assert history[flush_idx - 1]["role"] == "tool"


async def test_send_routes_to_the_sessions_agent(tmp_path, serve):
    agents = {
        "alpha": make_agent(text="I am alpha."),
        "beta": make_agent(text="I am beta."),
    }
    async with serve(make_app(tmp_path, agents=agents)) as http:
        session_id = await create(http, agent="beta")
        await send(http, session_id, "who are you")
        events = await watch(http, session_id, until="run.ended")

    assert of_type(events, "assistant")[0]["message"]["content"] == "I am beta."


class SlowStubLLM(StubLLM):
    """Writes the first half, waits for release, then writes the rest."""

    def __init__(self, text: str = "Hello from stub."):
        super().__init__(text)
        self.release = asyncio.Event()

    async def stream(self, *, messages, **kw):
        mid = len(self.text) // 2
        yield StreamChunk(text=self.text[:mid])
        await self.release.wait()
        yield StreamChunk(text=self.text[mid:])
        yield StreamChunk(finish_reason="stop", usage=self._usage())


async def test_stop_cuts_off_the_reply_being_written(tmp_path, serve):
    llm = SlowStubLLM()
    agent = Agent(
        llm=llm,
        tools=[],
        prompt="You are a test agent.",
    )
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "hi")
        started = await watch(http, session_id, until="delta")
        assert (await http.post(f"/sessions/{session_id}/stop")).status_code == 204
        llm.release.set()
        events = await watch(
            http, session_id, after=started[-1]["seq"], until="run.ended"
        )

        (assistant,) = of_type(events, "assistant")
        cut_off = f"Hello fr\n\n{INTERRUPTED_RESPONSE_MARKER}"
        assert assistant["message"]["content"] == cut_off
        assert of_type(events, "run.ended")[0]["status"] == "stopped"
        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        assert state["messages"][-1]["content"] == cut_off


async def test_a_message_sent_mid_run_waits_and_can_be_cancelled(tmp_path, serve):
    tool = EchoTool()
    tool.release.clear()
    async with serve(make_app(tmp_path, agents=tool_agent(tmp_path, tool))) as http:
        session_id = await create(http)
        await send(http, session_id, "hi")
        await asyncio.wait_for(tool.started.wait(), timeout=5)
        item_id = await send(http, session_id, "never mind")

        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        assert state["running"] is True
        assert [p["id"] for p in state["pending"]] == [item_id]
        assert (await http.delete(f"/sessions/{session_id}")).status_code == 409

        cancel = f"/sessions/{session_id}/items/{item_id}"
        assert (await http.delete(cancel)).status_code == 204
        assert (await http.delete(cancel)).status_code == 404
        tool.release.set()
        events = await watch(http, session_id, until="run.ended")

        assert of_type(events, "item.cancelled") == [{"item_id": item_id}]
        delivered = [d["item_id"] for d in of_type(events, "item.delivered")]
        assert item_id not in delivered
        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        assert "never mind" not in [m["content"] for m in state["messages"]]
        assert (await http.delete(f"/sessions/{session_id}")).status_code == 204


class SleepStubLLM(StubLLM):
    async def stream(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        arguments = '{"until": null, "seconds": 600, "note": "check deploy #42"}'
        call = ToolCallDelta(index=0, id="call_1", name="sleep", arguments=arguments)
        yield StreamChunk(tool_calls=[call])
        yield StreamChunk(finish_reason="tool_calls", usage=self._usage())


async def test_a_sleeping_session_shows_its_wakeup_and_stop_cancels_it(tmp_path, serve):
    agent = tool_agent(tmp_path, Sleep(), llm=SleepStubLLM())
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "deploy it")
        events = await watch(http, session_id, until="run.ended")
        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        stop = await http.post(f"/sessions/{session_id}/stop")
        after_stop = (await http.get(f"/sessions/{session_id}/messages")).json()

    assert of_type(events, "run.ended")[0]["status"] == "suspended"
    assert state["running"] is False
    [wakeup] = state["pending"]
    assert (wakeup["kind"], wakeup["slot"], wakeup["content"]) == (
        "reminder",
        "sleep",
        "check deploy #42",
    )
    assert wakeup["run_at"] is not None
    assert stop.status_code == 204
    assert after_stop["pending"] == []


class GuardedInput(BaseModel):
    path: str


class GuardedTool(BaseTool[GuardedInput, str]):
    name: ClassVar[str] = "delete"
    input_schema: ClassVar[type[BaseModel]] = GuardedInput

    async def invoke(self, args: GuardedInput, ctx: ToolContext) -> str:
        return f"deleted {args.path}"

    def needs_permission(self, args: GuardedInput) -> bool:
        return True

    def permission_description(self, args: GuardedInput) -> str:
        return f"Delete {args.path}"


class OneCallStubLLM(StubLLM):
    """Calls one tool when the user writes; says Done. after anything else."""

    def __init__(self, name: str, arguments: str):
        super().__init__("Done.")
        self.call = ToolCallDelta(index=0, id="call_1", name=name, arguments=arguments)

    async def stream(
        self, *, messages, tools=None, tool_choice=None, reasoning=True, effort=None
    ):
        if messages[-1].content == "clean up":
            yield StreamChunk(tool_calls=[self.call])
            yield StreamChunk(finish_reason="tool_calls", usage=self._usage())
            return
        async for chunk in super().stream(messages=messages):
            yield chunk


async def test_a_call_waits_for_approval_and_allow_runs_it(tmp_path, serve):
    llm = OneCallStubLLM("delete", '{"path": "build/"}')
    agent = tool_agent(tmp_path, GuardedTool(), llm=llm)
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "clean up")
        events = await watch(http, session_id, until="run.ended")
        waiting = (await http.get(f"/sessions/{session_id}/messages")).json()
        url = f"/sessions/{session_id}/approvals/call_1"
        allow = await http.post(url, json={"allowed": True})
        after = await watch(http, session_id, after=waiting["seq"], until="run.ended")
        again = await http.post(url, json={"allowed": False})
        done = (await http.get(f"/sessions/{session_id}/messages")).json()

    requested = {"tool_call_id": "call_1", "description": "Delete build/"}
    assert of_type(events, "approval.requested") == [requested]
    assert of_type(events, "run.ended")[0]["status"] == "suspended"
    assert waiting["awaiting_approval"] == [requested]
    assert allow.status_code == 202
    [queued] = of_type(after, "item.queued")
    assert (queued["item_id"], queued["kind"], queued["decision"]) == (
        allow.json()["item_id"],
        "approval",
        {"tool_call_id": "call_1", "allowed": True},
    )
    assert "deleted build/" in of_type(after, "item.delivered")[0]["message"]["content"]
    assert of_type(after, "run.ended")[0]["status"] == "completed"
    assert again.status_code == 404
    assert done["awaiting_approval"] == []
    assert done["messages"][-1]["content"] == "Done."


async def test_deny_refuses_the_waiting_call(tmp_path, serve):
    llm = OneCallStubLLM("delete", '{"path": "build/"}')
    agent = tool_agent(tmp_path, GuardedTool(), llm=llm)
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "clean up")
        await watch(http, session_id, until="run.ended")
        seq = (await http.get(f"/sessions/{session_id}/messages")).json()["seq"]
        url = f"/sessions/{session_id}/approvals/call_1"
        deny = await http.post(url, json={"allowed": False})
        after = await watch(http, session_id, after=seq, until="run.ended")

    assert deny.status_code == 202
    assert of_type(after, "item.queued")[0]["decision"]["allowed"] is False
    assert of_type(after, "item.delivered")[0]["message"]["content"] == (
        '<approval tool_call_id="call_1">\nThe user denied "Delete build/". '
        "Don't work around it. If you're not sure what they want, ask.\n"
        "</approval>"
    )


async def test_publishing_an_event_wakes_the_waiting_session(tmp_path, serve):
    arguments = (
        '{"event": "ci.finished", "key": "a1b2c3d", "wait_until": null, '
        '"wait_seconds": null, "if_no_event": null}'
    )
    llm = OneCallStubLLM("wait_for", arguments)
    events = [Event("ci.finished", "CI finished", key="the commit sha")]
    agent = tool_agent(tmp_path, WaitFor(events), llm=llm)
    async with serve(make_app(tmp_path, agents=agent)) as http:
        session_id = await create(http)
        await send(http, session_id, "clean up")
        await watch(http, session_id, until="run.ended")
        waiting = (await http.get(f"/sessions/{session_id}/messages")).json()
        other = await http.post(
            "/events", json={"event": "ci.finished", "text": "x", "key": "e4f5a6b"}
        )
        published = await http.post(
            "/events",
            json={"event": "ci.finished", "text": "run 42 passed", "key": "a1b2c3d"},
        )
        after = await watch(http, session_id, after=waiting["seq"], until="run.ended")

    [wait] = waiting["pending"]
    assert (wait["kind"], wait["event"], wait["event_key"]) == (
        "notification",
        "ci.finished",
        "a1b2c3d",
    )
    assert other.json() == {"session_ids": []}
    assert published.json() == {"session_ids": [session_id]}
    [delivered] = of_type(after, "item.delivered")
    assert delivered["message"]["content"] == (
        "<notification>\nci.finished (a1b2c3d): run 42 passed\n</notification>"
    )


class _SmallContext(CompactingContext):
    context_window = 1_000
    keep_recent = 0.005


def compacting_agent() -> Agent:
    return Agent(
        llm=StubLLM("Summary or reply."),
        tools=[],
        prompt="You are a test agent.",
        context_cls=_SmallContext,
    )


def test_config_says_which_agents_compact(tmp_path):
    agents = {"plain": make_agent(), "compacting": compacting_agent()}
    with TestClient(make_app(tmp_path, agents=agents)) as client:
        infos = client.get("/api/config").json()["agents"]

    assert {a["name"]: a["compacts"] for a in infos} == {
        "plain": False,
        "compacting": True,
    }


async def test_compact_summarizes_the_session(tmp_path, serve):
    async with serve(make_app(tmp_path, agents=compacting_agent())) as http:
        session_id = await create(http)
        await send(http, session_id, "task one")
        first = await watch(http, session_id, until="run.ended")
        await send(http, session_id, "second question")
        second = await watch(
            http, session_id, after=first[-1]["seq"], until="run.ended"
        )

        resp = await http.post(f"/sessions/{session_id}/compact")
        events = await watch(
            http, session_id, after=second[-1]["seq"], until="compaction.done"
        )

        assert resp.status_code == 202
        assert of_type(events, "compaction.started") == [{}]
        (done,) = of_type(events, "compaction.done")
        state = (await http.get(f"/sessions/{session_id}/messages")).json()
        summary = state["messages"][-1]
        assert summary["compaction"] == done["message"]["compaction"]
        assert summary["compaction"]["reason"] == "manual"
        assert state["messages"][0]["compaction"] is None


def test_chat_routes_404_for_an_unknown_session(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        base = "/api/sessions/nope"
        assert (
            client.post(f"{base}/messages", json={"message": "hi"}).status_code == 404
        )
        assert client.get(f"{base}/messages").status_code == 404
        assert client.get(f"{base}/events").status_code == 404
        assert client.post(f"{base}/stop").status_code == 404
        assert client.post(f"{base}/compact").status_code == 404
        assert client.delete(f"{base}/items/x").status_code == 404
        decide = client.post(f"{base}/approvals/call_1", json={"allowed": True})
        assert decide.status_code == 404


def test_app_client_is_ready_only_while_running(tmp_path):
    app = make_app(tmp_path)
    with pytest.raises(RuntimeError, match="started"):
        _ = app.client
    with TestClient(app):
        assert app.client.agents is app.agents
    with pytest.raises(RuntimeError, match="started"):
        _ = app.client


# --- Read-only inspection ------------------------------------------------


class _WindowedContext(Context):
    """A downstream projection that hides all but the last message from the
    model. The chat UI must still show the whole conversation."""

    def project(self):
        return self.store.messages[-1:]


def _custom_context_app(tmp_path):
    agent = Agent(
        llm=StubLLM(),
        tools=[],
        prompt="You are a test agent.",
        context_cls=_WindowedContext,
    )
    return make_app(tmp_path, agents=agent)


def test_inspection_routes_work_for_a_custom_context_cls(tmp_path):
    """Regression: inspection must not depend on the session's identity.
    These routes used to drive load_session(), which cannot echo a class and
    so failed its own context_cls check with a 500."""
    with TestClient(_custom_context_app(tmp_path)) as client:
        session_id = client.post("/api/sessions", json={}).json()["session_id"]
        send_and_wait(client, session_id, "hi")

        assert client.get(f"/api/sessions/{session_id}").status_code == 200
        resp = client.get(f"/api/sessions/{session_id}/messages")
        assert resp.status_code == 200

        # The record, not the projection: _WindowedContext would have shown
        # only the last message to the model — the reader still sees both.
        assert [m["role"] for m in resp.json()["messages"]] == ["user", "assistant"]


def test_messages_unknown_session_is_404(tmp_path):
    """The empty-store trap: a missing session must not 200 with []."""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/sessions/nope/messages").status_code == 404
        assert client.get("/api/sessions/nope").status_code == 404


def test_inspection_does_not_write_to_the_session(tmp_path):
    """Read-only GETs used to emit SessionLoaded, appending to events.jsonl."""
    app = make_app(tmp_path)
    with TestClient(app) as client:
        session_id = client.post("/api/sessions", json={}).json()["session_id"]
        send_and_wait(client, session_id, "hi")

        session_dir = tmp_path / "sessions" / session_id
        before = {
            p.relative_to(session_dir).as_posix(): p.read_bytes()
            for p in sorted(session_dir.rglob("*"))
            if p.is_file()
        }

        for _ in range(3):
            client.get(f"/api/sessions/{session_id}")
            client.get(f"/api/sessions/{session_id}/messages")

        after = {
            p.relative_to(session_dir).as_posix(): p.read_bytes()
            for p in sorted(session_dir.rglob("*"))
            if p.is_file()
        }
        assert after == before


# --- User extension and UI mount -----------------------------------------


def _without_static(monkeypatch, tmp_path):
    """Point the App at an empty static dir so tests don't depend on
    whether `make ui` has been run in this checkout."""
    import minimal_agent.server.app as server_app

    monkeypatch.setattr(server_app, "_STATIC_DIR", tmp_path / "no-static")


def test_user_routes_win_over_ui_mount(tmp_path, monkeypatch):
    _without_static(monkeypatch, tmp_path)
    app = make_app(tmp_path)

    @app.get("/custom")
    def custom():
        return {"custom": True}

    with TestClient(app) as client:
        # User route registered after construction still resolves — the UI
        # mount is appended at startup, behind everything else.
        assert client.get("/custom").json() == {"custom": True}
        assert client.get("/api/health").status_code == 200

        # No bundled static → fallback page at /.
        root = client.get("/")
        assert root.status_code == 200
        assert "make ui" in root.text


def test_bundled_ui_served_at_root(tmp_path, monkeypatch):
    import minimal_agent.server.app as server_app

    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html><body>bundled ui</body></html>")
    monkeypatch.setattr(server_app, "_STATIC_DIR", static)

    app = make_app(tmp_path)
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "bundled ui" in root.text
        # API still wins over the catch-all static mount.
        assert client.get("/api/health").status_code == 200


def test_a_session_page_gets_the_ui(tmp_path, monkeypatch):
    import minimal_agent.server.app as server_app

    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html><body>bundled ui</body></html>")
    monkeypatch.setattr(server_app, "_STATIC_DIR", static)

    with TestClient(make_app(tmp_path)) as client:
        page = client.get("/session/20261225-185236-846b")
        assert (page.status_code, page.text) == (
            200,
            static.joinpath("index.html").read_text(),
        )
        assert client.get("/sessions/x").status_code == 404
        assert client.get("/nope").status_code == 404


def test_user_lifespan_composes(tmp_path, monkeypatch):
    _without_static(monkeypatch, tmp_path)
    from contextlib import asynccontextmanager

    seen = []

    @asynccontextmanager
    async def user_lifespan(app):
        seen.append("start")
        yield
        seen.append("stop")

    app = make_app(tmp_path, lifespan=user_lifespan)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert seen == ["start"]
        # UI fallback still mounted even with a user lifespan.
        assert "make ui" in client.get("/").text
    assert seen == ["start", "stop"]


def test_single_agent_normalizes_to_default(tmp_path):
    agent = make_agent()
    app = App(agents=agent, sessions_dir=tmp_path / "sessions")
    assert list(app.agents) == ["default"]
    # Registration rebinds session storage onto the App's store.
    assert agent.session_manager is app.session_manager


def test_empty_registry_rejected(tmp_path):
    with pytest.raises(ValueError):
        App(agents={}, sessions_dir=tmp_path / "sessions")


def test_serve_rejects_reload(tmp_path):
    app = make_app(tmp_path)
    with pytest.raises(ValueError, match="reload"):
        app.serve(reload=True)


async def test_a_serve_runs_on_current_loop(tmp_path, unused_tcp_port):
    """a_serve serves on the already-running loop — the property serve() lacks."""
    app = make_app(tmp_path)
    with pytest.raises(ValueError, match="reload"):
        await app.a_serve(reload=True)

    # Start it for real on an ephemeral port, confirm it answers, shut down.
    import asyncio

    import httpx

    task = asyncio.create_task(app.a_serve(host="127.0.0.1", port=unused_tcp_port))
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(50):
                try:
                    response = await client.get(
                        f"http://127.0.0.1:{unused_tcp_port}/api/agents"
                    )
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            else:
                pytest.fail("a_serve never came up")
        assert response.status_code == 200
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_an_agent_on_localhost_keeps_it_with_no_local_server_saved(tmp_path):
    agent = make_agent()
    agent.llm.backend = Backend.LOCALHOST
    with TestClient(make_app(tmp_path, agents=agent)) as client:
        assert "localhost" in client.get("/api/config").json()["backends"]

        resp = client.put(
            "/api/local-server", json={"base_url": "http://localhost:1/v1"}
        )
        assert resp.status_code == 400
        assert client.delete("/api/local-server").status_code == 204
        assert "localhost" in client.get("/api/config").json()["backends"]
