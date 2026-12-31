import json
from typing import AsyncIterator, List
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from minimal_agent.agent import Agent, Context, NullScope
from minimal_agent.agent.session import SessionConfigMismatchError, SessionManager
from minimal_agent.events import (
    EventEmitter,
    EventType,
    RunEnd,
    RunEndStatus,
    RunStart,
)
from minimal_agent.files import LocalFiles
from minimal_agent.llm.types import (
    GenerateResponse,
    Message,
    Role,
    StreamChunk,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from minimal_agent.shell import JobStatus, LocalShell
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


class _EmptyInput(BaseModel):
    pass


class _StubTool(BaseTool[_EmptyInput, str]):
    """Minimal concrete tool for agent tests."""

    name = "test_tool"
    input_schema = _EmptyInput

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        return "stub_result"


def _make_llm(**overrides):
    """Create a mock LLM with sensible defaults."""
    llm = AsyncMock()
    llm.generate = AsyncMock(**overrides)
    return llm


def _make_tool(name: str = "test_tool") -> BaseTool:
    """Create a stub BaseTool with the given name."""
    tool = _StubTool()
    # Override the class-level name for this instance
    type(tool).name = name  # type: ignore[assignment]
    return tool


async def test_terminates_when_no_tool_calls():
    llm = _make_llm(return_value=GenerateResponse(text="Hello!", tool_calls=None))
    agent = Agent(llm=llm, tools=[])
    context = Context(prompt="sys")
    context.add(Message(role=Role.USER, content="hi"))

    messages = [msg async for msg in agent.run(context)]

    assert len(messages) == 1
    assert messages[0].role == Role.ASSISTANT
    assert messages[0].content == "Hello!"


async def test_max_turns_respected():
    """If the model always returns tool calls, the loop stops at max_turns."""
    llm = _make_llm(
        return_value=GenerateResponse(
            text="calling",
            tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
        )
    )
    tool = _make_tool("test_tool")
    agent = Agent(llm=llm, tools=[tool], max_turns=2)

    context = Context()
    context.add(Message(role=Role.USER, content="go"))

    messages = [msg async for msg in agent.run(context)]

    # Each turn: 1 assistant + 1 tool result = 2 messages per turn, 2 turns = 4
    assert len(messages) == 4
    assert llm.generate.call_count == 2


async def test_tool_calls_dispatched_and_yielded():
    """Tool calls are dispatched and results appear in the yielded messages."""
    responses = [
        GenerateResponse(
            text="let me check",
            tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
        ),
        GenerateResponse(text="The answer is 42.", tool_calls=None),
    ]
    llm = _make_llm(side_effect=responses)
    tool = _make_tool("test_tool")
    agent = Agent(llm=llm, tools=[tool])

    context = Context()
    context.add(Message(role=Role.USER, content="question"))

    messages = [msg async for msg in agent.run(context)]

    # Turn 1: assistant + tool result. Turn 2: assistant (no tools). Total: 3
    assert len(messages) == 3
    assert messages[0].role == Role.ASSISTANT
    assert messages[1].role == Role.TOOL
    assert messages[2].role == Role.ASSISTANT
    assert messages[2].content == "The answer is 42."


class _ImageTool(BaseTool[_EmptyInput, dict]):
    """Tool that returns an image part, like read_file on an image."""

    name = "image_tool"
    input_schema = _EmptyInput

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> dict:
        return {"uri": "data:image/png;base64,ABC"}

    def render_result_for_assistant(self, out: dict) -> str:
        return "image attached below"

    def render_parts_for_assistant(self, out: dict):
        from minimal_agent.llm.types import ImagePart, ImageUrl

        return [ImagePart(image_url=ImageUrl(url=out["uri"]))]


async def test_image_tool_flushes_trailing_user_message():
    """A tool producing image parts yields a trailing USER message with the
    parts, positioned AFTER the tool result (API-legal ordering)."""
    responses = [
        GenerateResponse(
            text="reading",
            tool_calls=[ToolCall(id="tc_1", name="image_tool", arguments={})],
        ),
        GenerateResponse(text="I see it.", tool_calls=None),
    ]
    llm = _make_llm(side_effect=responses)
    agent = Agent(llm=llm, tools=[_ImageTool()])

    context = Context()
    context.add(Message(role=Role.USER, content="look"))

    messages = [msg async for msg in agent.run(context)]

    # assistant(tool_calls) → tool → user(parts) → assistant
    assert [m.role for m in messages] == [
        Role.ASSISTANT,
        Role.TOOL,
        Role.USER,
        Role.ASSISTANT,
    ]
    # The tool message is the text pointer (no image bytes on it).
    assert messages[1].content == "image attached below"
    # The trailing user message carries the image part.
    parts = messages[2].content
    assert isinstance(parts, list) and len(parts) == 1
    assert parts[0].image_url.url == "data:image/png;base64,ABC"


async def test_text_tool_produces_no_trailing_user_message():
    """A text-only tool contributes no parts — no synthetic user message."""
    responses = [
        GenerateResponse(
            text="checking",
            tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
        ),
        GenerateResponse(text="done", tool_calls=None),
    ]
    llm = _make_llm(side_effect=responses)
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")])

    context = Context()
    context.add(Message(role=Role.USER, content="go"))

    messages = [msg async for msg in agent.run(context)]

    assert [m.role for m in messages] == [Role.ASSISTANT, Role.TOOL, Role.ASSISTANT]


async def test_context_store_matches_yielded():
    """After run(), the context store contains exactly the yielded messages
    plus the original user message."""
    llm = _make_llm(return_value=GenerateResponse(text="done", tool_calls=None))
    agent = Agent(llm=llm, tools=[])

    context = Context()
    context.add(Message(role=Role.USER, content="hi"))

    yielded = [msg async for msg in agent.run(context)]

    # Store: user + assistant = 2
    assert len(context.store) == 2
    assert context.store.messages[0].role == "user"
    assert context.store.messages[1] == yielded[0]


async def test_on_usage_callback_called_per_api_call():
    """on_usage is called once per LLM.generate() call with the usage."""
    u1 = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    u2 = Usage(prompt_tokens=20, completion_tokens=10, total_tokens=30)

    responses = [
        GenerateResponse(
            text="calling",
            tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
            usage=u1,
        ),
        GenerateResponse(text="done", tool_calls=None, usage=u2),
    ]
    llm = _make_llm(side_effect=responses)
    tool = _make_tool("test_tool")
    agent = Agent(llm=llm, tools=[tool])

    context = Context()
    context.add(Message(role=Role.USER, content="go"))

    collected: list[Usage] = []
    async for _msg in agent.run(context, on_usage=collected.append):
        pass

    assert len(collected) == 2
    assert collected[0] == u1
    assert collected[1] == u2


async def test_on_usage_not_called_when_none():
    """on_usage is not called if resp.usage is None."""
    llm = _make_llm(
        return_value=GenerateResponse(text="hi", tool_calls=None, usage=None)
    )
    agent = Agent(llm=llm, tools=[])

    context = Context()
    context.add(Message(role=Role.USER, content="hi"))

    collected: list[Usage] = []
    async for _msg in agent.run(context, on_usage=collected.append):
        pass

    assert len(collected) == 0


# ---- streaming (run(stream=True)) -----------------------------------------


def _make_streaming_llm(turns: List[List[StreamChunk]]):
    """Mock LLM whose `stream` yields one list of chunks per turn.

    Each call to `llm.stream(...)` returns an async iterator over the next
    turn's chunk list, mirroring how the real facade yields a fresh stream
    per API call.
    """

    async def _gen(chunks: List[StreamChunk]) -> AsyncIterator[StreamChunk]:
        for c in chunks:
            yield c

    calls = iter(turns)

    def _stream(**_kwargs) -> AsyncIterator[StreamChunk]:
        return _gen(next(calls))

    llm = AsyncMock()
    llm.stream = _stream
    return llm


async def test_stream_yields_chunks_then_committed_message():
    """A streaming turn yields each StreamChunk, then the committed Message."""
    llm = _make_streaming_llm([[StreamChunk(text="Hel"), StreamChunk(text="lo!")]])
    agent = Agent(llm=llm, tools=[])
    context = Context(prompt="sys")
    context.add(Message(role=Role.USER, content="hi"))

    items = [item async for item in agent.run(context, stream=True)]

    # Two deltas, then one committed assistant Message.
    assert [type(i) for i in items] == [StreamChunk, StreamChunk, Message]
    assert items[-1].role == Role.ASSISTANT
    assert items[-1].content == "Hello!"
    # The committed message — not the deltas — is what lands in the store.
    assert context.store.messages[-1] == items[-1]


async def test_stream_dispatches_accumulated_tool_calls():
    """Tool-call fragments streamed across chunks are reassembled, dispatched,
    and the loop continues to a second (text-only) turn."""
    turn1 = [
        StreamChunk(text="checking"),
        StreamChunk(tool_calls=[ToolCallDelta(index=0, id="tc_1", name="test_tool")]),
        StreamChunk(tool_calls=[ToolCallDelta(index=0, arguments="{}")]),
    ]
    turn2 = [StreamChunk(text="done")]
    llm = _make_streaming_llm([turn1, turn2])
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")])

    context = Context()
    context.add(Message(role=Role.USER, content="go"))

    items = [item async for item in agent.run(context, stream=True)]

    messages = [i for i in items if isinstance(i, Message)]
    # Turn 1: assistant + tool result. Turn 2: assistant. Total 3 messages.
    assert [m.role for m in messages] == [
        Role.ASSISTANT,
        Role.TOOL,
        Role.ASSISTANT,
    ]
    assert messages[0].tool_calls[0].name == "test_tool"
    assert messages[-1].content == "done"


async def test_stream_on_usage_called_from_final_chunk():
    """Usage rides the final chunk; on_usage fires once per streamed turn."""
    u = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    llm = _make_streaming_llm([[StreamChunk(text="hi"), StreamChunk(usage=u)]])
    agent = Agent(llm=llm, tools=[])
    context = Context()
    context.add(Message(role=Role.USER, content="hi"))

    collected: list[Usage] = []
    async for _item in agent.run(context, stream=True, on_usage=collected.append):
        pass

    assert collected == [u]


# ---- session factories (create_session / load_session) ---------------------


def _make_factory_agent(model="test-model", base_dir=None, **kwargs):
    llm = _make_llm(return_value=GenerateResponse(text="hi", tool_calls=None))
    llm.model = model
    llm.backend = "openai"
    if base_dir is not None:
        kwargs["session_manager"] = SessionManager(base_dir=base_dir)
    kwargs.setdefault("prompt", "you are a test agent")
    return Agent(llm=llm, tools=[], **kwargs)


async def test_create_session_bakes_prompt_and_settings(tmp_path):
    agent = _make_factory_agent(base_dir=tmp_path / "sessions")

    session = await agent.create_session()
    await session.context.ensure_prompt_rendered()

    msgs = session.context.get_messages()
    assert msgs[0].role == Role.SYSTEM
    assert "you are a test agent" in msgs[0].content
    assert session.model == "test-model"
    assert session.backend == "openai"


async def test_a_session_gets_its_files_and_shell_from_the_agents_functions(
    tmp_path,
):
    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions",
        files=lambda session_id: LocalFiles(tmp_path / session_id),
        shell=lambda session_id: LocalShell(tmp_path / session_id),
    )

    session = await agent.create_session()

    view = session.context.session
    assert view.files.root == (tmp_path / session.session_id).resolve()
    assert view.shell.root == str((tmp_path / session.session_id).resolve())


async def test_a_files_object_is_shared_and_a_shell_object_is_copied_per_session(
    tmp_path,
):
    files = LocalFiles(tmp_path)
    shell = LocalShell(tmp_path)
    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions", files=files, shell=shell
    )

    first = (await agent.create_session()).context.session
    second = (await agent.create_session()).context.session

    assert first.files is files
    assert second.files is files
    assert first.shell is not shell
    assert first.shell is not second.shell
    assert first.shell.root == second.shell.root == shell.root


async def test_each_function_is_called_once_per_session(tmp_path):
    calls = []

    def files(session_id):
        calls.append(session_id)
        return LocalFiles(tmp_path)

    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions",
        files=files,
        shell=LocalShell(tmp_path),
    )
    first = await agent.create_session()
    second = await agent.create_session()
    loaded = await agent.load_session(first.session_id)

    assert calls == [first.session_id, second.session_id]
    assert loaded.context.session.workspace is first.context.session.workspace
    assert first.context.session.shell is not second.context.session.shell


async def test_a_session_has_no_files_or_shell_without_the_functions(tmp_path):
    agent = _make_factory_agent(base_dir=tmp_path / "sessions")

    session = await agent.create_session()

    assert session.context.session.files is None
    assert session.context.session.shell is None


async def test_close_workspace_closes_the_shell_and_forgets_the_workspace(
    tmp_path,
):
    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions",
        shell=LocalShell(tmp_path),
    )
    session = await agent.create_session()
    shell = session.context.session.shell
    await shell.start("sleep 30")

    await agent.close_workspace(session.session_id)

    assert (await shell.job("job-1", lines=0)).status == JobStatus.STOPPED
    assert agent.workspace(session.session_id) is not session.context.session.workspace


async def test_load_session_reattaches_system_prompt(tmp_path):
    """Regression: resumed sessions must never run promptless."""
    base = tmp_path / "sessions"
    agent = _make_factory_agent(base_dir=base)
    created = await agent.create_session()

    loaded = await agent.load_session(created.session_id)
    await loaded.context.ensure_prompt_rendered()

    msgs = loaded.context.get_messages()
    assert msgs[0].role == Role.SYSTEM
    assert "you are a test agent" in msgs[0].content


async def test_load_session_reuses_the_prompt_the_session_rendered(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("v1")
    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions", files=LocalFiles(ws), prompt="{{ agents_md }}"
    )
    created = await agent.create_session()
    created.context.add(Message(role=Role.USER, content="hi"))
    async for _ in agent.run(created.context):
        pass

    (ws / "AGENTS.md").write_text("v2")
    loaded = await agent.load_session(created.session_id)
    await loaded.context.ensure_prompt_rendered()

    assert loaded.context.system_prompt == "v1"


async def test_load_session_keeps_the_sessions_model(tmp_path):
    base = tmp_path / "sessions"
    created = await _make_factory_agent(base_dir=base).create_session()

    other = _make_factory_agent(model="other-model", base_dir=base)
    loaded = await other.load_session(created.session_id)

    assert loaded.model == created.model


# ---- the prompt through the loop --------------------------------------------


def _sent_messages(llm) -> list[list[Message]]:
    """The messages= list of every llm.generate() call, in order."""
    return [c.kwargs["messages"] for c in llm.generate.call_args_list]


def _user_texts(msgs: list[Message]) -> list[str]:
    return [m.content for m in msgs if m.role is Role.USER]


async def test_the_prompt_is_rendered_once_per_session(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("v1")
    llm = _make_llm(
        side_effect=[
            GenerateResponse(
                text="checking",
                tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
            ),
            GenerateResponse(text="done", tool_calls=None),
            GenerateResponse(text="again", tool_calls=None),
        ]
    )
    llm.model = "test-model"
    llm.backend = "openai"
    agent = Agent(
        llm=llm,
        tools=[_make_tool("test_tool")],
        prompt="Rules: {{ agents_md }}",
        files=LocalFiles(ws),
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    session = await agent.create_session()

    session.context.add(Message(role=Role.USER, content="run one"))
    async for _ in agent.run(session.context):
        pass
    (ws / "AGENTS.md").write_text("v2")
    session.context.add(Message(role=Role.USER, content="run two"))
    async for _ in agent.run(session.context):
        pass

    sent = _sent_messages(llm)
    assert [call[0].content for call in sent] == ["Rules: v1"] * 3
    # Nothing is added to the user's messages: the model sees them as stored.
    assert _user_texts(sent[2]) == ["run one", "run two"]


async def test_streaming_run_sends_the_rendered_prompt(tmp_path):
    captured: list[list[Message]] = []

    async def _gen():
        yield StreamChunk(text="hi")

    def _stream(**kwargs):
        captured.append(kwargs["messages"])
        return _gen()

    llm = AsyncMock()
    llm.stream = _stream
    llm.model = "test-model"
    llm.backend = "openai"
    agent = Agent(
        llm=llm,
        tools=[],
        prompt="you are a test agent",
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    session = await agent.create_session()
    session.context.add(Message(role=Role.USER, content="hello"))

    async for _ in agent.run(session.context, stream=True):
        pass

    assert [(m.role, m.content) for m in captured[0]] == [
        (Role.SYSTEM, "you are a test agent"),
        (Role.USER, "hello"),
    ]


async def test_default_agent_puts_git_status_in_the_system_prompt(tmp_path):
    """End to end in a real git repo, with the default prompt."""
    import asyncio

    ws = tmp_path / "ws"
    ws.mkdir()

    async def _git(*args):
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(ws),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()

    await _git("init")
    await _git("config", "user.email", "t@t.com")
    await _git("config", "user.name", "T")
    (ws / "f.txt").write_text("x")
    await _git("add", ".")
    await _git("commit", "-m", "init")

    llm = _make_llm(return_value=GenerateResponse(text="hi", tool_calls=None))
    llm.model = "test-model"
    llm.backend = "openai"
    agent = Agent(
        llm=llm,
        tools=[],
        files=LocalFiles(ws),
        shell=LocalShell(ws),
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    session = await agent.create_session()

    session.context.add(Message(role=Role.USER, content="status?"))
    async for _ in agent.run(session.context):
        pass

    [sent] = _sent_messages(llm)
    assert "<git_status>" in sent[0].content
    assert "Branch:" in sent[0].content
    assert f"Working directory: {ws}" in sent[0].content
    assert _user_texts(sent) == ["status?"]


# ---- observability (run.start / call.response / run.end) -------------------


class _RecorderSink:
    def __init__(self):
        self.envelopes = []

    def handle(self, env) -> None:
        self.envelopes.append(env)


def _recorded_context(**ctx_kwargs) -> tuple[Context, "_RecorderSink"]:
    rec = _RecorderSink()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[rec])
    ctx = Context(scope=scope, **ctx_kwargs)
    return ctx, rec


def _event_types(rec: "_RecorderSink") -> list[str]:
    return [env.event.type for env in rec.envelopes]


def _traced_llm(responses) -> AsyncMock:
    llm = _make_llm(side_effect=responses)
    llm.model = "test-model"
    llm.backend = "openai"
    return llm


async def test_two_call_run_emits_ordered_events_sharing_one_run_id():
    u = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    llm = _traced_llm(
        [
            GenerateResponse(
                text="checking",
                tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
                usage=u,
            ),
            GenerateResponse(text="done", tool_calls=None),
        ]
    )
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")])
    context, rec = _recorded_context()
    context.add(Message(role=Role.USER, content="go"))

    async for _ in agent.run(context):
        pass

    assert _event_types(rec) == [
        EventType.RUN_START,
        EventType.CALL_REQUEST,
        EventType.CALL_RESPONSE,
        EventType.TOOL_START,
        EventType.TOOL_END,
        EventType.CALL_REQUEST,
        EventType.CALL_RESPONSE,
        EventType.RUN_END,
    ]
    run_ids = {env.run_id for env in rec.envelopes}
    assert len(run_ids) == 1 and run_ids != {None}

    first_response = rec.envelopes[2].event
    assert first_response.usage == u.model_dump()
    assert first_response.tool_calls == 1
    end = rec.envelopes[-1].event
    assert end.status is RunEndStatus.COMPLETED
    assert end.calls == 2


async def test_second_run_gets_a_distinct_run_id():
    llm = _traced_llm(
        [
            GenerateResponse(text="one", tool_calls=None),
            GenerateResponse(text="two", tool_calls=None),
        ]
    )
    agent = Agent(llm=llm, tools=[])
    context, rec = _recorded_context()

    context.add(Message(role=Role.USER, content="a"))
    async for _ in agent.run(context):
        pass
    context.add(Message(role=Role.USER, content="b"))
    async for _ in agent.run(context):
        pass

    starts = [env.run_id for env in rec.envelopes if isinstance(env.event, RunStart)]
    assert len(starts) == 2
    assert starts[0] != starts[1]


async def test_max_turns_exhaustion_records_max_turns_status():
    llm = _traced_llm(
        [
            GenerateResponse(
                text="again",
                tool_calls=[ToolCall(id=f"tc_{i}", name="test_tool", arguments={})],
            )
            for i in range(2)
        ]
    )
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")], max_turns=2)
    context, rec = _recorded_context()
    context.add(Message(role=Role.USER, content="go"))

    async for _ in agent.run(context):
        pass

    end = next(env.event for env in rec.envelopes if isinstance(env.event, RunEnd))
    assert end.status is RunEndStatus.MAX_TURNS
    assert end.calls == 2


async def test_closing_generator_mid_run_records_abandoned():
    llm = _traced_llm(
        [
            GenerateResponse(
                text="checking",
                tool_calls=[ToolCall(id="tc_1", name="test_tool", arguments={})],
            ),
            GenerateResponse(text="never reached", tool_calls=None),
        ]
    )
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")])
    context, rec = _recorded_context()
    context.add(Message(role=Role.USER, content="go"))

    gen = agent.run(context)
    await gen.__anext__()  # assistant message with a pending tool call
    await gen.aclose()  # consumer disconnects

    end = next(env.event for env in rec.envelopes if isinstance(env.event, RunEnd))
    assert end.status is RunEndStatus.ABANDONED


async def test_llm_exception_records_error_and_still_propagates():
    llm = _make_llm(side_effect=RuntimeError("api down"))
    llm.model = "test-model"
    llm.backend = "openai"
    agent = Agent(llm=llm, tools=[])
    context, rec = _recorded_context()
    context.add(Message(role=Role.USER, content="go"))

    with pytest.raises(RuntimeError, match="api down"):
        async for _ in agent.run(context):
            pass

    end = next(env.event for env in rec.envelopes if isinstance(env.event, RunEnd))
    assert end.status is RunEndStatus.ERROR


async def test_streaming_and_nonstreaming_emit_equivalent_sequences():
    streaming_llm = _make_streaming_llm([[StreamChunk(text="hi")]])
    streaming_llm.model = "test-model"
    streaming_llm.backend = "openai"
    stream_ctx, stream_rec = _recorded_context()
    stream_ctx.add(Message(role=Role.USER, content="go"))
    async for _ in Agent(llm=streaming_llm, tools=[]).run(stream_ctx, stream=True):
        pass

    plain_llm = _traced_llm([GenerateResponse(text="hi", tool_calls=None)])
    plain_ctx, plain_rec = _recorded_context()
    plain_ctx.add(Message(role=Role.USER, content="go"))
    async for _ in Agent(llm=plain_llm, tools=[]).run(plain_ctx):
        pass

    assert _event_types(stream_rec) == _event_types(plain_rec)


async def test_run_start_tools_json_parses_back_to_the_tool_schemas():
    llm = _traced_llm([GenerateResponse(text="hi", tool_calls=None)])
    agent = Agent(llm=llm, tools=[_make_tool("test_tool")])
    context, rec = _recorded_context()
    context.add(Message(role=Role.USER, content="go"))

    async for _ in agent.run(context):
        pass

    start = next(env.event for env in rec.envelopes if isinstance(env.event, RunStart))
    assert start.model == "test-model"
    assert start.backend == "openai"
    parsed = json.loads(start.tools_json)
    assert [t["name"] for t in parsed] == ["test_tool"]
    assert parsed == [t.model_dump() for t in agent._toolset.llm_tools]


async def test_bare_context_emits_nothing_and_runs_unchanged():
    llm = _make_llm(return_value=GenerateResponse(text="hi", tool_calls=None))
    agent = Agent(llm=llm, tools=[])
    context = Context()  # NullScope: zero-sink emitter
    context.add(Message(role=Role.USER, content="go"))

    messages = [msg async for msg in agent.run(context)]

    assert len(messages) == 1  # no events machinery in the way


async def test_run_start_carries_fully_rendered_prompt():
    """run.start must record the prompt the run's calls will see: it is
    rendered before the event is emitted (run 1), and later runs keep it."""

    llm = _traced_llm(
        [
            GenerateResponse(text="one", tool_calls=None),
            GenerateResponse(text="two", tool_calls=None),
        ]
    )
    agent = Agent(llm=llm, tools=[])
    context, rec = _recorded_context(prompt="sys {{ workspace.date }}")

    context.add(Message(role=Role.USER, content="go"))
    async for _ in agent.run(context):
        pass
    context.add(Message(role=Role.USER, content="more"))
    async for _ in agent.run(context):
        pass

    starts = [env.event for env in rec.envelopes if isinstance(env.event, RunStart)]
    assert len(starts) == 2
    assert starts[0].system_prompt.startswith("sys 20")  # rendered, not bare
    # Run 2 re-emits the same prompt — rendered once per context.
    assert starts[1].system_prompt == starts[0].system_prompt
    assert starts[0].system_prompt == context.system_prompt


# ---- the prompt template ------------------------------------------------------


class TestPrompt:
    async def test_none_renders_the_default(self):
        agent = Agent(llm=_make_llm(), tools=[])
        context = Context(prompt=agent.template)
        await context.ensure_prompt_rendered()
        assert "software engineering" in context.system_prompt.lower()
        assert "{%" not in context.system_prompt

    async def test_text_is_a_template(self):
        agent = Agent(llm=_make_llm(), tools=[], prompt="You are {{ 'a test' }}.")
        context = Context(prompt=agent.template)
        await context.ensure_prompt_rendered()
        assert context.system_prompt == "You are a test."

    async def test_path_reads_the_file(self, tmp_path):
        from pathlib import Path

        prompt_file = tmp_path / "my_prompt.md"
        prompt_file.write_text("Custom prompt content.")
        agent = Agent(llm=_make_llm(), tools=[], prompt=Path(prompt_file))
        context = Context(prompt=agent.template)
        await context.ensure_prompt_rendered()
        assert context.system_prompt == "Custom prompt content."


# ---- pluggable Context class (context_cls) ---------------------------------


class _LastTwoContext(Context):
    """Projection strategy: the LLM sees only the last two messages."""

    def project(self) -> List[Message]:
        return self._store.messages[-2:]


def test_context_cls_defaults_to_context():
    agent = Agent(llm=_make_llm(), tools=[])
    assert agent.context_cls is Context


def test_context_cls_is_identity():
    agent = Agent(llm=_make_llm(), tools=[], context_cls=_LastTwoContext)
    assert agent.context_cls is _LastTwoContext


async def test_create_session_builds_the_agents_context_class(tmp_path):
    agent = _make_factory_agent(
        base_dir=tmp_path / "sessions", context_cls=_LastTwoContext
    )

    session = await agent.create_session()

    assert isinstance(session.context, _LastTwoContext)


async def test_load_session_rebuilds_the_same_context_class(tmp_path):
    base = tmp_path / "sessions"
    agent = _make_factory_agent(base_dir=base, context_cls=_LastTwoContext)
    created = await agent.create_session()

    loaded = await agent.load_session(created.session_id)

    assert isinstance(loaded.context, _LastTwoContext)


async def test_load_session_rejects_swapped_context_class(tmp_path):
    """A windowed session resumed under the plain Context would silently ship
    the whole transcript — the exact drift the check exists to catch."""
    base = tmp_path / "sessions"
    created = await _make_factory_agent(
        base_dir=base, context_cls=_LastTwoContext
    ).create_session()

    plain = _make_factory_agent(base_dir=base)
    with pytest.raises(SessionConfigMismatchError) as exc:
        await plain.load_session(created.session_id)

    msg = str(exc.value)
    assert "context_cls" in msg
    assert "_LastTwoContext" in msg  # the persisted side
    assert "minimal_agent.agent.context.Context" in msg  # the current side


async def test_load_session_rejects_context_class_added_to_default_session(tmp_path):
    """The reverse drift: full → windowed silently truncates live history."""
    base = tmp_path / "sessions"
    created = await _make_factory_agent(base_dir=base).create_session()

    windowed = _make_factory_agent(base_dir=base, context_cls=_LastTwoContext)
    with pytest.raises(SessionConfigMismatchError, match="context_cls"):
        await windowed.load_session(created.session_id)


async def test_projection_shapes_what_the_llm_sees_without_touching_the_store():
    """End-to-end: the subclass's project() governs the LLM input, and the
    store still holds the whole durable transcript (invariant 7)."""
    llm = _make_llm(return_value=GenerateResponse(text="ok", tool_calls=None))
    agent = Agent(llm=llm, tools=[], context_cls=_LastTwoContext)

    context = agent.context_cls(prompt="sys")
    for i in range(5):
        context.add(Message(role=Role.USER, content=f"m{i}"))

    [msg async for msg in agent.run(context)]

    sent = llm.generate.call_args.kwargs["messages"]
    non_system = [m for m in sent if m.role is not Role.SYSTEM]
    assert [m.content for m in non_system] == ["m3", "m4"]
    # The store is the durable transcript — projection is only a view of it.
    assert [m.content for m in context.store.messages if m.role is Role.USER] == [
        "m0",
        "m1",
        "m2",
        "m3",
        "m4",
    ]
