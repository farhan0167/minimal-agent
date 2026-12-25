import asyncio
import json
from dataclasses import dataclass, field

from pydantic import BaseModel

from minimal_agent.llm.types import Message, StreamChunk, ToolCallDelta, Usage
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


@dataclass
class Call:
    tool: str
    arguments: dict = field(default_factory=dict)


class ScriptedLLM:
    """Each reply is text, one tool call, a list of tool calls for one
    batch, or an exception to raise."""

    model = "stub-model"
    backend = "openai"

    def __init__(self, replies: list[str | Call | list[Call] | Exception]) -> None:
        self.replies = list(replies)
        self.sent: list[list[Message]] = []
        self.thinking: list[tuple[bool, str | None]] = []

    async def stream(self, **kwargs):
        self.sent.append(list(kwargs["messages"]))
        self.thinking.append((kwargs["reasoning"], kwargs["effort"]))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Call | list):
            calls = reply if isinstance(reply, list) else [reply]
            deltas = [
                ToolCallDelta(
                    index=i,
                    id=f"call_{len(self.sent)}_{i}",
                    name=call.tool,
                    arguments=json.dumps(call.arguments),
                )
                for i, call in enumerate(calls)
            ]
            yield StreamChunk(tool_calls=deltas)
        else:
            yield StreamChunk(text=reply)
        yield StreamChunk(
            finish_reason="stop",
            usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )


class _NoInput(BaseModel):
    pass


class HoldTool(BaseTool[_NoInput, str]):
    name = "hold"
    input_schema = _NoInput

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def invoke(self, args: _NoInput, ctx: ToolContext) -> str:
        self.started.set()
        await self.release.wait()
        return "held"


class SlowLLM:
    """Writes `first`, waits for release, then writes `rest`."""

    model = "stub-model"
    backend = "openai"

    def __init__(self, first: str, rest: str) -> None:
        self.first = first
        self.rest = rest
        self.release = asyncio.Event()
        self.calls = 0

    async def stream(self, **kwargs):
        self.calls += 1
        yield StreamChunk(text=self.first)
        await self.release.wait()
        yield StreamChunk(text=self.rest)
        yield StreamChunk(
            finish_reason="stop",
            usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )
