"""Agent.run(queue=..., stop=..., suspend=..., ask_callback=...)."""

import asyncio
from unittest.mock import AsyncMock

from pydantic import BaseModel

from minimal_agent.agent import Agent, Context, MessageQueue, NullScope
from minimal_agent.events import EventEmitter, RunEnd, RunEndStatus
from minimal_agent.llm.types import (
    GenerateResponse,
    Message,
    Role,
    StreamChunk,
    ToolCall,
    ToolCallDelta,
)
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


class ListQueue:
    def __init__(self, messages: list[Message] | None = None) -> None:
        self.waiting: list[Message] = list(messages or [])
        self.drain_calls = 0
        self.delivered_batches: list[list[Message]] = []

    async def drain(self) -> list[Message]:
        self.drain_calls += 1
        taken, self.waiting = self.waiting, []
        return taken

    async def delivered(self, messages: list[Message]) -> None:
        self.delivered_batches.append(messages)


class _EmptyInput(BaseModel):
    pass


class _EchoTool(BaseTool[_EmptyInput, str]):
    name = "echo"
    input_schema = _EmptyInput

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        return "echoed"


class _StopTool(BaseTool[_EmptyInput, str]):
    name = "press_stop"
    input_schema = _EmptyInput

    def __init__(self, stop: asyncio.Event) -> None:
        self._stop = stop

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        self._stop.set()
        return "finished anyway"


class _PauseTool(BaseTool[_EmptyInput, str]):
    name = "pause"
    input_schema = _EmptyInput

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        ctx.suspend.set()
        return "paused"


class _AskTool(BaseTool[_EmptyInput, str]):
    name = "ask"
    input_schema = _EmptyInput

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        return await ctx.ask_callback("Staging or prod?", ["staging", "prod"], False)


class _RecorderSink:
    def __init__(self) -> None:
        self.events = []

    def handle(self, envelope) -> None:
        self.events.append(envelope.event)


def _calls(*names: str) -> GenerateResponse:
    return GenerateResponse(
        text="working",
        tool_calls=[
            ToolCall(id=f"tc_{i}", name=name, arguments={})
            for i, name in enumerate(names)
        ],
    )


def _answer(text: str) -> GenerateResponse:
    return GenerateResponse(text=text, tool_calls=None)


def _llm(responses: list[GenerateResponse]) -> AsyncMock:
    llm = AsyncMock()
    llm.generate = AsyncMock(side_effect=responses)
    llm.model = "test-model"
    llm.backend = "openai"
    return llm


def _context() -> tuple[Context, _RecorderSink]:
    recorder = _RecorderSink()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[recorder])
    context = Context(scope=scope)
    context.add(Message(role=Role.USER, content="deploy it"))
    return context, recorder


def _run_end(recorder: _RecorderSink) -> RunEnd:
    return next(e for e in recorder.events if isinstance(e, RunEnd))


def _sent_to_llm(llm: AsyncMock, call_index: int) -> list[Message]:
    return llm.generate.call_args_list[call_index].kwargs["messages"]


def _user_texts(messages: list[Message]) -> list[str]:
    return [m.content for m in messages if m.role == Role.USER]


def test_list_queue_satisfies_the_protocol():
    assert isinstance(ListQueue(), MessageQueue)


async def test_waiting_message_joins_after_the_tool_batch():
    llm = _llm([_calls("echo"), _answer("deployed to staging")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    correction = Message(role=Role.USER, content="use staging")
    queue = ListQueue([correction])

    yielded = [m async for m in agent.run(context, queue=queue)]

    assert [m.role for m in yielded] == [
        Role.ASSISTANT,
        Role.TOOL,
        Role.USER,
        Role.ASSISTANT,
    ]
    assert yielded[2] is correction
    assert context.store.messages[-2] is correction
    assert _user_texts(_sent_to_llm(llm, 1))[-1] == "use staging"
    assert queue.delivered_batches == [[correction]]


async def test_empty_queue_is_never_told_delivered():
    llm = _llm([_calls("echo"), _answer("done")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    queue = ListQueue()

    [m async for m in agent.run(context, queue=queue)]

    assert queue.drain_calls == 1
    assert queue.delivered_batches == []


async def test_queue_is_not_checked_after_the_final_answer():
    llm = _llm([_answer("all done")])
    agent = Agent(llm=llm, tools=[])
    context, _ = _context()
    late = Message(role=Role.USER, content="one more thing")
    queue = ListQueue([late])

    [m async for m in agent.run(context, queue=queue)]

    assert queue.drain_calls == 0
    assert queue.waiting == [late]


async def test_queue_is_not_checked_on_the_last_turn():
    llm = _llm([_calls("echo"), _calls("echo")])
    agent = Agent(llm=llm, tools=[_EchoTool()], max_turns=2)
    context, recorder = _context()
    queue = ListQueue()

    yielded = []
    async for message in agent.run(context, queue=queue):
        yielded.append(message)
        if len(yielded) == 3:
            queue.waiting.append(Message(role=Role.USER, content="too late"))

    assert queue.drain_calls == 1
    assert [m.content for m in queue.waiting] == ["too late"]
    assert _run_end(recorder).status is RunEndStatus.MAX_TURNS


async def test_delivered_runs_before_the_messages_are_yielded():
    llm = _llm([_calls("echo"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    queue = ListQueue([Message(role=Role.USER, content="use staging")])

    run = agent.run(context, queue=queue)
    async for message in run:
        if message.role == Role.USER:
            break
    await run.aclose()

    assert len(queue.delivered_batches) == 1


async def test_several_waiting_messages_join_in_order():
    llm = _llm([_calls("echo"), _answer("ok")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    first = Message(role=Role.USER, content="use staging")
    second = Message(role=Role.USER, content="and skip the tests")
    queue = ListQueue([first, second])

    [m async for m in agent.run(context, queue=queue)]

    assert _user_texts(_sent_to_llm(llm, 1))[-2:] == [
        "use staging",
        "and skip the tests",
    ]
    assert queue.delivered_batches == [[first, second]]


async def test_streaming_run_takes_waiting_messages_too():
    turns = [
        [
            StreamChunk(
                tool_calls=[
                    ToolCallDelta(index=0, id="tc_0", name="echo", arguments="{}")
                ]
            )
        ],
        [StreamChunk(text="deployed to staging")],
    ]
    llm = AsyncMock()
    llm.model = "test-model"
    llm.backend = "openai"
    sent: list[list[Message]] = []

    async def fake_stream(**kwargs):
        sent.append(list(kwargs["messages"]))
        for chunk in turns[len(sent) - 1]:
            yield chunk

    llm.stream = fake_stream
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    queue = ListQueue([Message(role=Role.USER, content="use staging")])

    [m async for m in agent.run(context, stream=True, queue=queue)]

    assert _user_texts(sent[1])[-1] == "use staging"
    assert len(queue.delivered_batches) == 1


async def test_stop_ends_the_run_after_the_batch_finishes():
    stop = asyncio.Event()
    llm = _llm([_calls("press_stop", "echo"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_StopTool(stop), _EchoTool()])
    context, recorder = _context()

    yielded = [m async for m in agent.run(context, stop=stop)]

    assert [m.role for m in yielded] == [Role.ASSISTANT, Role.TOOL, Role.TOOL]
    assert llm.generate.call_count == 1
    end = _run_end(recorder)
    assert end.status is RunEndStatus.STOPPED
    assert end.calls == 1


async def test_stop_set_before_the_run_still_answers_once():
    stop = asyncio.Event()
    stop.set()
    llm = _llm([_answer("hello")])
    agent = Agent(llm=llm, tools=[])
    context, recorder = _context()

    [m async for m in agent.run(context, stop=stop)]

    assert _run_end(recorder).status is RunEndStatus.COMPLETED


async def test_stop_wins_over_the_queue():
    stop = asyncio.Event()
    llm = _llm([_calls("press_stop"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_StopTool(stop)])
    context, recorder = _context()
    waiting = Message(role=Role.USER, content="use staging")
    queue = ListQueue([waiting])

    [m async for m in agent.run(context, queue=queue, stop=stop)]

    assert _run_end(recorder).status is RunEndStatus.STOPPED
    assert queue.drain_calls == 0
    assert queue.waiting == [waiting]


async def test_unset_stop_changes_nothing():
    llm = _llm([_calls("echo"), _answer("done")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, recorder = _context()

    yielded = [m async for m in agent.run(context, stop=asyncio.Event())]

    assert len(yielded) == 3
    assert _run_end(recorder).status is RunEndStatus.COMPLETED


async def test_a_tool_that_suspends_ends_the_run_after_its_batch():
    llm = _llm([_calls("pause", "echo"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_PauseTool(), _EchoTool()])
    context, recorder = _context()

    yielded = [m async for m in agent.run(context)]

    assert [m.content for m in yielded] == ["working", "paused", "echoed"]
    assert llm.generate.call_count == 1
    assert _run_end(recorder).status is RunEndStatus.SUSPENDED


async def test_the_suspend_event_passed_in_is_the_one_tools_set():
    llm = _llm([_calls("pause")])
    agent = Agent(llm=llm, tools=[_PauseTool()])
    context, _ = _context()
    suspend = asyncio.Event()

    [m async for m in agent.run(context, suspend=suspend)]

    assert suspend.is_set()


async def test_a_waiting_message_drops_the_pause():
    llm = _llm([_calls("pause"), _answer("answered instead")])
    agent = Agent(llm=llm, tools=[_PauseTool()])
    context, recorder = _context()
    suspend = asyncio.Event()
    queue = ListQueue([Message(role=Role.USER, content="are you there?")])

    yielded = [m async for m in agent.run(context, queue=queue, suspend=suspend)]

    assert yielded[-1].content == "answered instead"
    assert not suspend.is_set()
    assert _run_end(recorder).status is RunEndStatus.COMPLETED


async def test_stop_wins_over_suspend():
    stop = asyncio.Event()
    llm = _llm([_calls("press_stop", "pause"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_StopTool(stop), _PauseTool()])
    context, recorder = _context()

    [m async for m in agent.run(context, stop=stop)]

    assert _run_end(recorder).status is RunEndStatus.STOPPED


async def test_a_suspend_on_the_last_turn_still_suspends():
    llm = _llm([_calls("pause")])
    agent = Agent(llm=llm, tools=[_PauseTool()], max_turns=1)
    context, recorder = _context()

    [m async for m in agent.run(context)]

    assert _run_end(recorder).status is RunEndStatus.SUSPENDED


async def test_ask_callback_reaches_the_tools():
    llm = _llm([_calls("ask"), _answer("deploying to staging")])
    agent = Agent(llm=llm, tools=[_AskTool()])
    context, _ = _context()

    async def ask_callback(question: str, options: list[str], multiple: bool) -> str:
        return f"{options[0]}, please"

    yielded = [m async for m in agent.run(context, ask_callback=ask_callback)]

    assert yielded[1].content == "staging, please"
