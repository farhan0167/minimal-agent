"""Agent.run(llm=...): one run on another LLM than the agent's own."""

import copy

from pydantic import BaseModel

from minimal_agent.agent import Agent, Context, NullScope
from minimal_agent.events import EventEmitter, RunStart
from minimal_agent.llm.types import (
    GenerateResponse,
    Message,
    ReasoningConfig,
    Role,
    ToolCall,
)
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


class FakeLLM:
    def __init__(self, model: str, backend: str, replies: list[GenerateResponse]):
        self.model = model
        self.backend = backend
        self.replies = replies
        self.calls = 0
        self.reasoning_config = None

    async def generate(self, **kwargs) -> GenerateResponse:
        self.calls += 1
        return self.replies.pop(0)

    def construct_with_reasoning(self, config: ReasoningConfig) -> "FakeLLM":
        clone = copy.copy(self)
        clone.reasoning_config = config
        return clone


class _NoInput(BaseModel):
    pass


class _SeeLLM(BaseTool[_NoInput, str]):
    name = "see_llm"
    input_schema = _NoInput

    def __init__(self) -> None:
        self.seen = []

    async def invoke(self, args: _NoInput, ctx: ToolContext) -> str:
        self.seen.append(ctx.llm)
        return "seen"


def call_then_done() -> list[GenerateResponse]:
    return [
        GenerateResponse(
            text="", tool_calls=[ToolCall(id="tc_1", name="see_llm", arguments={})]
        ),
        GenerateResponse(text="done"),
    ]


class _Recorder:
    def __init__(self):
        self.events = []

    def handle(self, env) -> None:
        self.events.append(env.event)


def recorded_context() -> tuple[Context, _Recorder]:
    rec = _Recorder()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[rec])
    context = Context(scope=scope)
    context.add(Message(role=Role.USER, content="go"))
    return context, rec


async def test_a_run_on_another_llm_calls_it_and_records_it():
    own = FakeLLM("own-model", "openai", [])
    other = FakeLLM("qwen", "openrouter", call_then_done())
    tool = _SeeLLM()
    agent = Agent(llm=own, tools=[tool])
    context, rec = recorded_context()

    async for _ in agent.run(context, llm=other):
        pass

    assert own.calls == 0
    assert other.calls == 2
    start = next(e for e in rec.events if isinstance(e, RunStart))
    assert (start.model, start.backend) == ("qwen", "openrouter")
    assert tool.seen == [other]


async def test_tools_see_the_agents_own_llm_without_an_override():
    own = FakeLLM("own-model", "openai", call_then_done())
    tool = _SeeLLM()
    agent = Agent(llm=own, tools=[tool])
    context, _ = recorded_context()

    async for _ in agent.run(context):
        pass

    assert tool.seen == [own]


async def test_the_reasoning_config_follows_an_override_on_the_same_backend():
    config = ReasoningConfig()
    own = FakeLLM("own-model", "openai", [])
    other = FakeLLM("gpt-4.1", "openai", call_then_done())
    tool = _SeeLLM()
    agent = Agent(llm=own, tools=[tool], reasoning_config=config)
    context, _ = recorded_context()

    async for _ in agent.run(context, llm=other):
        pass

    assert tool.seen[0].model == "gpt-4.1"
    assert tool.seen[0].reasoning_config is config


async def test_the_reasoning_config_stays_off_another_backend():
    own = FakeLLM("own-model", "openai", [])
    other = FakeLLM("qwen", "openrouter", call_then_done())
    tool = _SeeLLM()
    agent = Agent(llm=own, tools=[tool], reasoning_config=ReasoningConfig())
    context, _ = recorded_context()

    async for _ in agent.run(context, llm=other):
        pass

    assert tool.seen == [other]
    assert other.reasoning_config is None
