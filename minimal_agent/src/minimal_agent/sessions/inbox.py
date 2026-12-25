"""The Inbox protocol: what's waiting for each session, and each item's state."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from .items import Claim, InboxItem, InboxKind, StoredItem, WakeupSlot


class StopRequests:
    """One stop event per session while its agent runs. A request for a
    session with no run going does nothing."""

    def __init__(self) -> None:
        self._events: dict[str, asyncio.Event] = {}

    @contextmanager
    def watch(self, session_id: str) -> Iterator[asyncio.Event]:
        event = asyncio.Event()
        self._events[session_id] = event
        try:
            yield event
        finally:
            del self._events[session_id]

    def request(self, session_id: str) -> None:
        if event := self._events.get(session_id):
            event.set()

    def request_all(self) -> None:
        for event in self._events.values():
            event.set()


class Inbox(Protocol):
    """Items move pending → claimed → delivered → done, or to cancelled or
    failed. Only the worker that holds a session calls claim() and the
    methods after it; the inbox itself locks nothing.

    Methods that take a claim update the status of its items in place.
    """

    stops: StopRequests

    async def put(self, item: InboxItem) -> tuple[str, bool]:
        """Store the item and wake a worker. Returns (item id, True). If an
        item with the same dedupe_key exists (and wasn't cancelled), stores
        nothing and returns (that item's id, False). In the same step, a
        slotted item cancels the session's pending item in its slot, an item
        waiting for an event cancels the session's earlier wait for that
        event and key, and
        a USER item cancels the one in REPLY_TIMEOUT: it is the reply."""
        ...

    async def publish(
        self, event: str, text: str, key: str | None = None
    ) -> list[StoredItem]:
        """Make every pending item waiting for this event and key, in any
        session, due now, with "<event>: <text>" as its content, or
        "<event> (<key>): <text>". Returns them."""
        ...

    async def cancel(self, item_id: str) -> StoredItem | None:
        """Cancel a pending item and return it. None if no pending item has
        this id."""
        ...

    async def cancel_slot(self, session_id: str, slot: WakeupSlot) -> StoredItem | None:
        """Cancel the session's pending item in this slot and return it.
        None if the slot is empty."""
        ...

    async def cancel_wait(
        self, session_id: str, event: str, key: str | None = None
    ) -> StoredItem | None:
        """Cancel the session's pending item waiting for this event and key
        and return it. None if it wasn't waiting."""
        ...

    async def pending(self, session_id: str) -> list[StoredItem]: ...

    async def is_running(self, session_id: str) -> bool:
        """True from claim() until complete() or mark_failed(), and while
        a dead worker's leftovers wait to be claimed again."""
        ...

    async def delete_session(self, session_id: str) -> None:
        """Forget the session's items and dedupe keys."""
        ...

    async def request_stop(self, session_id: str) -> None:
        """Stop the session's run at its next step."""
        ...

    async def claim(self, session_id: str) -> Claim | None:
        """Claim every due item, plus claimed or delivered leftovers from a
        worker that died. None if there are neither."""
        ...

    async def has_work(self, session_id: str) -> bool: ...

    async def take(self, claim: Claim, kinds: set[InboxKind]) -> list[StoredItem]:
        """Add due items of these kinds to a claim that is already running."""
        ...

    async def mark_delivered(self, claim: Claim, items: list[StoredItem]) -> None:
        """The items are saved in the session's transcript."""
        ...

    async def complete(self, claim: Claim) -> None:
        """Delivered items become done. Claimed items that never reached the
        transcript go back to pending."""
        ...

    async def mark_failed(self, claim: Claim, error: str) -> None:
        """Claimed items become failed. Delivered items become done: they
        are already in the transcript."""
        ...
