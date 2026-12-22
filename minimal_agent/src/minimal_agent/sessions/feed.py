"""The feed: what each session's agent does, live, for anyone watching."""

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class EventType(StrEnum):
    ITEM_DELIVERED = "item.delivered"
    ITEM_FAILED = "item.failed"
    RUN_STARTED = "run.started"
    DELTA = "delta"
    REASONING = "reasoning"
    TOOL_CALL_DELTA = "tool_call_delta"
    ASSISTANT = "assistant"
    TOOL_RESULT = "tool_result"
    USER_PARTS = "user_parts"
    RUN_ENDED = "run.ended"


@dataclass
class Event:
    """seq counts up per session; pass it as `after` to resume from here."""

    seq: int
    type: EventType
    run_id: str | None
    data: dict


class SessionFeed(Protocol):
    async def publish(
        self,
        session_id: str,
        type: EventType,
        data: dict,
        *,
        run_id: str | None = None,
    ) -> Event: ...

    def events(self, session_id: str, *, after: int = 0) -> AsyncIterator[Event]:
        """Events with seq greater than `after`, then new ones as they come.
        Never ends on its own."""
        ...


class MemoryFeed:
    """A SessionFeed in memory, for one process. Keeps the last
    max_events_per_session events of each session for replay."""

    def __init__(self, max_events_per_session: int = 10_000) -> None:
        self._max_events = max_events_per_session
        self._history: dict[str, deque[Event]] = {}
        self._last_seq: dict[str, int] = {}
        self._changed: dict[str, asyncio.Event] = {}

    async def publish(
        self,
        session_id: str,
        type: EventType,
        data: dict,
        *,
        run_id: str | None = None,
    ) -> Event:
        seq = self._last_seq.get(session_id, 0) + 1
        self._last_seq[session_id] = seq
        event = Event(seq=seq, type=type, run_id=run_id, data=data)
        history = self._history.setdefault(session_id, deque(maxlen=self._max_events))
        history.append(event)
        self._changed_event(session_id).set()
        self._changed[session_id] = asyncio.Event()
        return event

    async def events(self, session_id: str, *, after: int = 0) -> AsyncIterator[Event]:
        while True:
            changed = self._changed_event(session_id)
            for event in list(self._history.get(session_id, ())):
                if event.seq > after:
                    after = event.seq
                    yield event
            await changed.wait()

    def _changed_event(self, session_id: str) -> asyncio.Event:
        return self._changed.setdefault(session_id, asyncio.Event())
