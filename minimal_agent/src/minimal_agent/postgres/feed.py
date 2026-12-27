"""PostgresFeed: the feed in a table, watched from any process."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress

from sqlalchemy import delete, func, insert, select

from ..sessions.feed import SessionEvent, SessionEventType
from .database import Database
from .models import FeedEventRow as Row

CHANNEL = "feed"

SEQ_LOCK = 2
"""First key of the two-key advisory lock that numbers a session's events."""

STREAMED = [
    SessionEventType.DELTA,
    SessionEventType.REASONING,
    SessionEventType.TOOL_CALL_DELTA,
]


class PostgresFeed:
    """A SessionFeed in the feed_events table: an event published by a
    worker in one process reaches watchers in every process, through
    NOTIFY. Events are kept until their session is deleted, so seq never
    starts over.

    Once a run ends, its streamed pieces (delta, reasoning and
    tool_call_delta) are deleted: the finished messages it published carry
    the same text. A watcher that replays a finished run gets those
    messages without the pieces.

    Call open() once the database is open.
    """

    def __init__(self, database: Database, *, poll_interval: float = 30.0) -> None:
        self.database = database
        self.poll_interval = poll_interval
        self._changed: dict[str, asyncio.Event] = {}

    async def open(self) -> None:
        await self.database.listen(CHANNEL, self._heard)

    async def publish(
        self,
        session_id: str,
        type: SessionEventType,
        data: dict,
        *,
        run_id: str | None = None,
    ) -> SessionEvent:
        async with self.database.session.begin() as session:
            await session.execute(
                select(func.pg_advisory_xact_lock(SEQ_LOCK, func.hashtext(session_id)))
            )
            seq = await session.scalar(
                select(func.coalesce(func.max(Row.seq), 0) + 1).where(
                    Row.session_id == session_id
                )
            )
            await session.execute(
                insert(Row).values(
                    session_id=session_id, seq=seq, type=type, run_id=run_id, data=data
                )
            )
            if type == SessionEventType.RUN_ENDED and run_id is not None:
                await session.execute(
                    delete(Row).where(
                        Row.session_id == session_id,
                        Row.run_id == run_id,
                        Row.type.in_(STREAMED),
                    )
                )
            await self.database.notify(session, CHANNEL, session_id)
        self._wake(session_id)
        return SessionEvent(seq=seq, type=type, run_id=run_id, data=data)

    async def watch(
        self, session_id: str, *, after: int = 0
    ) -> AsyncIterator[SessionEvent]:
        while True:
            changed = self._changed.setdefault(session_id, asyncio.Event())
            async with self.database.session() as session:
                rows = (
                    await session.scalars(
                        select(Row)
                        .where(Row.session_id == session_id, Row.seq > after)
                        .order_by(Row.seq)
                    )
                ).all()
            for row in rows:
                after = row.seq
                yield SessionEvent(
                    seq=row.seq,
                    type=SessionEventType(row.type),
                    run_id=row.run_id,
                    data=row.data,
                )
            with suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), self.poll_interval)

    async def last_seq(self, session_id: str) -> int:
        async with self.database.session() as session:
            return await session.scalar(
                select(func.coalesce(func.max(Row.seq), 0)).where(
                    Row.session_id == session_id
                )
            )

    def _heard(self, payload: str | None) -> None:
        if payload is None:
            for session_id in list(self._changed):
                self._wake(session_id)
        else:
            self._wake(payload)

    def _wake(self, session_id: str) -> None:
        if changed := self._changed.pop(session_id, None):
            changed.set()
