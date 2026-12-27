"""Agent.set_mcp_tools(): tools beside the agent's own, changed between runs."""

import json

from pydantic import BaseModel

from minimal_agent.agent import Agent, Context, NullScope
from minimal_agent.events import EventEmitter, RunStart
from minimal_agent.llm.types import GenerateResponse, Message, Role, ToolCall
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


class FakeLLM:
    model = "fake"
    backend = "openai"
    reasoning_config = None

    def __init__(self, replies: list[GenerateResponse]):
        self.replies = replies
        self.tools_sent: list[list[str]] = []

    async def generate(self, *, tools, **kwargs) -> GenerateResponse:
        self.tools_sent.append([t.name for t in tools])
        return self.replies.pop(0)


class _NoInput(BaseModel):
    pass


class _Tool(BaseTool[_NoInput, str]):
    input_schema = _NoInput

    def __init__(self, name: str, on_invoke=None) -> None:
        self.name = name
        self._on_invoke = on_invoke

    async def invoke(self, args: _NoInput, ctx: ToolContext) -> str:
        if self._on_invoke:
            self._on_invoke()
        return self.name


class _Recorder:
    def __init__(self):
        self.events = []

    def handle(self, env) -> None:
        self.events.append(env.event)


def _context() -> tuple[Context, _Recorder]:
    recorder = _Recorder()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[recorder])
    context = Context(scope=scope)
    context.add(Message(role=Role.USER, content="go"))
    return context, recorder


def _call(name: str) -> GenerateResponse:
    return GenerateResponse(
        text="", tool_calls=[ToolCall(id=f"tc_{name}", name=name, arguments={})]
    )


async def _run(agent: Agent, context: Context) -> list[Message]:
    return [m async for m in agent.run(context)]


async def test_the_next_run_gets_the_new_mcp_tools():
    llm = FakeLLM([GenerateResponse(text="a"), _call("mcp__s__t"), _done()])
    agent = Agent(llm=llm, tools=[_Tool("own")])

    first, first_events = _context()
    await _run(agent, first)
    agent.set_mcp_tools([_Tool("mcp__s__t")])
    second, second_events = _context()
    messages = await _run(agent, second)

    assert llm.tools_sent == [["own"], ["own", "mcp__s__t"], ["own", "mcp__s__t"]]
    assert [t.name for t in agent.tools] == ["own", "mcp__s__t"]
    assert any(m.role == Role.TOOL and m.content == "mcp__s__t" for m in messages)
    starts = [e for e in second_events.events if isinstance(e, RunStart)]
    assert [t["name"] for t in json.loads(starts[0].tools_json)] == [
        "mcp__s__t",
        "own",
    ]


async def test_a_run_going_keeps_the_tools_it_started_with():
    llm = FakeLLM([_call("own"), _call("mcp__s__old"), _done()])
    agent = Agent(
        llm=llm,
        tools=[_Tool("own", on_invoke=lambda: agent.set_mcp_tools([]))],
    )
    agent.set_mcp_tools([_Tool("mcp__s__old")])

    context, _ = _context()
    messages = await _run(agent, context)

    assert llm.tools_sent == [["own", "mcp__s__old"]] * 3
    assert any(m.role == Role.TOOL and m.content == "mcp__s__old" for m in messages)
    assert [t.name for t in agent.tools] == ["own"]


def test_an_mcp_tool_named_like_an_own_tool_is_left_out():
    agent = Agent(llm=FakeLLM([]), tools=[_Tool("same")])
    own = agent.tools[0]

    left_out = agent.set_mcp_tools([_Tool("same"), _Tool("mcp__s__t")])

    assert left_out == ["same"]
    assert agent.tools[0] is own
    assert [t.name for t in agent.tools] == ["same", "mcp__s__t"]


def _done() -> GenerateResponse:
    return GenerateResponse(text="done")
