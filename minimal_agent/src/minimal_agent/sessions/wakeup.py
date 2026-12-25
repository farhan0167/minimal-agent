"""InboxWakeup: the wakeup facet a worker gives the sessions it runs."""

from datetime import datetime

from ..agent.wakeup import Wakeup, WakeupSlot
from .feed import SessionFeed, publish_cancelled, publish_queued
from .inbox import Inbox
from .items import InboxItem, InboxKind


class InboxWakeup:
    """A wake-up is a REMINDER item in its slot. Its content is the note,
    so the agent gets the note back as a reminder when it is due. Booking
    puts a new item, which replaces the slot's booked one.

    A wait for an event is a NOTIFICATION item with that event and key, and
    notify() puts a plain NOTIFICATION item."""

    available = True

    def __init__(self, inbox: Inbox, feed: SessionFeed, session_id: str) -> None:
        self._inbox = inbox
        self._feed = feed
        self._session_id = session_id

    async def schedule(
        self, at: datetime, note: str, slot: WakeupSlot = WakeupSlot.SLEEP
    ) -> Wakeup:
        item_id = await self._put(
            InboxItem(
                session_id=self._session_id,
                kind=InboxKind.REMINDER,
                content=note,
                run_at=at,
                slot=slot,
            )
        )
        return Wakeup(at=at, note=note, item_id=item_id)

    async def cancel(self, slot: WakeupSlot = WakeupSlot.SLEEP) -> bool:
        item = await self._inbox.cancel_slot(self._session_id, slot)
        if item is None:
            return False
        await publish_cancelled(self._feed, item)
        return True

    async def cancel_all(self) -> None:
        """Cancel every booked wake-up and every wait for an event."""
        for slot in WakeupSlot:
            await self.cancel(slot)
        for item in await self._inbox.pending(self._session_id):
            if item.event is not None:
                await self.cancel_wait(item.event, item.event_key)

    async def wait_for(
        self,
        event: str,
        key: str | None = None,
        at: datetime | None = None,
        note: str = "",
    ) -> None:
        await self._put(
            InboxItem(
                session_id=self._session_id,
                kind=InboxKind.NOTIFICATION,
                content=note,
                run_at=at,
                event=event,
                event_key=key,
            )
        )

    async def cancel_wait(self, event: str, key: str | None = None) -> bool:
        item = await self._inbox.cancel_wait(self._session_id, event, key)
        if item is None:
            return False
        await publish_cancelled(self._feed, item)
        return True

    async def notify(self, text: str) -> None:
        await self._put(
            InboxItem(
                session_id=self._session_id,
                kind=InboxKind.NOTIFICATION,
                content=text,
            )
        )

    async def pending(self) -> Wakeup | None:
        items = await self._inbox.pending(self._session_id)
        booked = next((i for i in items if i.slot == WakeupSlot.SLEEP), None)
        if booked is None:
            return None
        return Wakeup(at=booked.run_at, note=booked.content, item_id=booked.id)

    async def _put(self, item: InboxItem) -> str:
        item_id, _ = await self._inbox.put(item)
        await publish_queued(self._feed, item_id, item)
        return item_id
