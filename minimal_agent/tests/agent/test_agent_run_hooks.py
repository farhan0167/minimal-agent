"""Agent.run(queue=..., stop=...) — messages that arrive mid-run, and
ending a run early. Both are checked at one point: after a tool batch,
once every tool call has its result."""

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
    """A MessageQueue backed by a list: what a simple host would write."""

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
    """Sets the run's stop event while it runs, like a Stop button
    pressed during a long shell command."""

    name = "press_stop"
    input_schema = _EmptyInput

    def __init__(self, stop: asyncio.Event) -> None:
        self._stop = stop

    async def invoke(self, args: _EmptyInput, ctx: ToolContext) -> str:
        self._stop.set()
        return "finished anyway"


class _RecorderSink:
    def __init__(self) -> None:
        self.events = []

    def handle(self, envelope) -> None:
        self.events.append(envelope.event)


def _calls(*names: str) -> GenerateResponse:
    """An assistant reply that calls each named tool once."""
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


# ---- queue -----------------------------------------------------------------


def test_list_queue_satisfies_the_protocol():
    assert isinstance(ListQueue(), MessageQueue)


async def test_waiting_message_joins_after_the_tool_batch():
    llm = _llm([_calls("echo"), _answer("deployed to staging")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, _ = _context()
    correction = Message(role=Role.USER, content="use staging")
    queue = ListQueue([correction])

    yielded = [m async for m in agent.run(context, queue=queue)]

    # assistant, tool result, the injected message, final answer
    assert [m.role for m in yielded] == [
        Role.ASSISTANT,
        Role.TOOL,
        Role.USER,
        Role.ASSISTANT,
    ]
    assert yielded[2] is correction
    # Saved to the conversation right after the tool result...
    assert context.store.messages[-2] is correction
    # ...so the second LLM call sees it.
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
    # No tool calls means no batch, so no safe point: the message is
    # left for the host's next run.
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
        if len(yielded) == 3:  # second assistant message: turn 2 has begun
            queue.waiting.append(Message(role=Role.USER, content="too late"))

    assert queue.drain_calls == 1  # after turn 1 only
    assert [m.content for m in queue.waiting] == ["too late"]
    assert _run_end(recorder).status is RunEndStatus.MAX_TURNS


async def test_delivered_runs_before_the_messages_are_yielded():
    # A consumer that disconnects on the injected message must not leave
    # it saved but unmarked: a retry would add it twice.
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


# ---- stop ------------------------------------------------------------------


async def test_stop_ends_the_run_after_the_batch_finishes():
    stop = asyncio.Event()
    llm = _llm([_calls("press_stop", "echo"), _answer("never reached")])
    agent = Agent(llm=llm, tools=[_StopTool(stop), _EchoTool()])
    context, recorder = _context()

    yielded = [m async for m in agent.run(context, stop=stop)]

    # The tool that pressed stop and the one after it both finished, so
    # every tool call has its result.
    assert [m.role for m in yielded] == [Role.ASSISTANT, Role.TOOL, Role.TOOL]
    assert llm.generate.call_count == 1
    end = _run_end(recorder)
    assert end.status is RunEndStatus.STOPPED
    assert end.calls == 1


async def test_stop_set_before_the_run_still_answers_once():
    # The check sits after a tool batch, so a run that needs no tools
    # completes normally. Hosts check stop before starting a run.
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
    # Left for the host to handle, not swallowed by the stopped run.
    assert queue.drain_calls == 0
    assert queue.waiting == [waiting]


async def test_unset_stop_changes_nothing():
    llm = _llm([_calls("echo"), _answer("done")])
    agent = Agent(llm=llm, tools=[_EchoTool()])
    context, recorder = _context()

    yielded = [m async for m in agent.run(context, stop=asyncio.Event())]

    assert len(yielded) == 3
    assert _run_end(recorder).status is RunEndStatus.COMPLETED
