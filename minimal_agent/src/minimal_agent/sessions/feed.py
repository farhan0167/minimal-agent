"""The feed: what each session's agent does, live, for anyone watching."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .items import InboxItem, StoredItem


class SessionEventType(StrEnum):
    ITEM_QUEUED = "item.queued"
    ITEM_CANCELLED = "item.cancelled"
    ITEM_DELIVERED = "item.delivered"
    ITEM_FAILED = "item.failed"
    RUN_STARTED = "run.started"
    DELTA = "delta"
    REASONING = "reasoning"
    TOOL_CALL_DELTA = "tool_call_delta"
    ASSISTANT = "assistant"
    TOOL_RESULT = "tool_result"
    USER_PARTS = "user_parts"
    APPROVAL_REQUESTED = "approval.requested"
    COMPACTION_STARTED = "compaction.started"
    COMPACTION_DONE = "compaction.done"
    RUN_ENDED = "run.ended"


@dataclass
class SessionEvent:
    """seq counts up per session; pass it as `after` to resume from here."""

    seq: int
    type: SessionEventType
    run_id: str | None
    data: dict


class SessionFeed(Protocol):
    async def publish(
        self,
        session_id: str,
        type: SessionEventType,
        data: dict,
        *,
        run_id: str | None = None,
    ) -> SessionEvent: ...

    def watch(self, session_id: str, *, after: int = 0) -> AsyncIterator[SessionEvent]:
        """Events with seq greater than `after`, then new ones as they come.
        Never ends on its own."""
        ...

    async def last_seq(self, session_id: str) -> int:
        """The seq of the session's newest event, or 0."""
        ...


class MemoryFeed:
    """A SessionFeed in memory, for one process. Keeps the last
    max_events_per_session events of each session for replay. Events are
    lost on restart and seq starts again from 1."""

    def __init__(self, max_events_per_session: int = 10_000) -> None:
        self._max_events = max_events_per_session
        self._history: dict[str, deque[SessionEvent]] = {}
        self._last_seq: dict[str, int] = {}
        self._changed: dict[str, asyncio.Event] = {}

    async def publish(
        self,
        session_id: str,
        type: SessionEventType,
        data: dict,
        *,
        run_id: str | None = None,
    ) -> SessionEvent:
        seq = self._last_seq.get(session_id, 0) + 1
        self._last_seq[session_id] = seq
        event = SessionEvent(seq=seq, type=type, run_id=run_id, data=data)
        history = self._history.setdefault(session_id, deque(maxlen=self._max_events))
        history.append(event)
        self._changed_event(session_id).set()
        self._changed[session_id] = asyncio.Event()
        return event

    async def watch(
        self, session_id: str, *, after: int = 0
    ) -> AsyncIterator[SessionEvent]:
        while True:
            changed = self._changed_event(session_id)
            for event in list(self._history.get(session_id, ())):
                if event.seq > after:
                    after = event.seq
                    yield event
            await changed.wait()

    async def last_seq(self, session_id: str) -> int:
        return self._last_seq.get(session_id, 0)

    def _changed_event(self, session_id: str) -> asyncio.Event:
        return self._changed.setdefault(session_id, asyncio.Event())


async def publish_queued(feed: SessionFeed, item_id: str, item: InboxItem) -> None:
    data = {
        "item_id": item_id,
        **item.model_dump(
            mode="json",
            include={
                "kind",
                "content",
                "run_at",
                "slot",
                "event",
                "event_key",
                "decision",
            },
        ),
    }
    await feed.publish(item.session_id, SessionEventType.ITEM_QUEUED, data)


async def publish_cancelled(feed: SessionFeed, item: StoredItem) -> None:
    await feed.publish(
        item.session_id, SessionEventType.ITEM_CANCELLED, {"item_id": item.id}
    )
