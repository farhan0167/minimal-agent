"""MessageQueue — how a host hands the loop messages that arrive mid-run.

A user who sends "actually, use staging" while the agent is still working
should not have to wait for the run to end. The host keeps those messages
somewhere (an inbox, a list, a database table) and passes a MessageQueue
to `Agent.run(queue=...)`. After each tool batch the loop asks the queue
for new messages, adds them to the conversation, and tells the queue they
were saved. The next LLM call sees them.

The loop never asks between an assistant message and its tool results:
the API rejects a transcript where a tool call has no result.
"""

from typing import Protocol, runtime_checkable

from ..llm.types import Message


@runtime_checkable
class MessageQueue(Protocol):
    """Messages waiting to join a run that is already going.

    The loop calls the two methods as a pair, after each tool batch:

    1. `drain()` returns the messages waiting now, or an empty list.
    2. The loop adds each one to the conversation, where it is saved.
    3. `delivered(messages)` is called with the same list, right after
       the save, so the host can mark them done. It is not called when
       `drain()` returned nothing.

    A host that keeps messages in a durable store marks them done in
    `delivered()`. A crash before that call leaves them not done, so a
    retry may add them again; a crash after it never does.
    """

    async def drain(self) -> list[Message]:
        """Take the messages waiting now. Return [] when there are none."""
        ...

    async def delivered(self, messages: list[Message]) -> None:
        """The loop saved these messages to the conversation."""
        ...
