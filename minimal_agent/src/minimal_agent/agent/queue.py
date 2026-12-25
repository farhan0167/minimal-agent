"""MessageQueue: messages a host hands to a run that is already going."""

from typing import Protocol, runtime_checkable

from ..llm.types import Message


@runtime_checkable
class MessageQueue(Protocol):
    """Passed to `Agent.run(queue=...)`. After each tool batch the loop calls
    `drain()`, saves what it returns to the conversation, then calls
    `delivered()` with the same list. `delivered()` is skipped when `drain()`
    returns nothing.

    A host with a durable store marks the messages done in `delivered()`.
    """

    async def drain(self) -> list[Message]: ...

    async def delivered(self, messages: list[Message]) -> None: ...
