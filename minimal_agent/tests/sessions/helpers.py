import asyncio
from dataclasses import dataclass

from pydantic import BaseModel

from minimal_agent.llm.types import Message, StreamChunk, ToolCallDelta, Usage
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


@dataclass
class Call:
    tool: str


class ScriptedLLM:
    model = "stub-model"
    backend = "openai"

    def __init__(self, replies: list[str | Call | Exception]) -> None:
        self.replies = list(replies)
        self.sent: list[list[Message]] = []

    async def stream(self, **kwargs):
        self.sent.append(list(kwargs["messages"]))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Call):
            delta = ToolCallDelta(
                index=0, id=f"call_{len(self.sent)}", name=reply.tool, arguments="{}"
            )
            yield StreamChunk(tool_calls=[delta])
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
