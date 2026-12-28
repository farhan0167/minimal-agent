"""PostgresInbox: the Inbox in a table, shared by every process."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import uuid4

from pgqueuer import Queries
from sqlalchemy import (
    ColumnElement,
    and_,
    case,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..sessions.inbox import StopRequests
from ..sessions.items import (
    Claim,
    InboxItem,
    InboxKind,
    ItemStatus,
    StoredItem,
    WakeupSlot,
    utc_now,
)
from .database import Database
from .models import InboxItemRow as Row

RUN_SESSION = "run_session"
"""The PgQueuer job that tells a worker a session may have work."""

STOP_CHANNEL = "stop"

PUT_LOCK = 1
"""First key of the two-key advisory lock that orders put()s per session."""

OPEN = Row.status.in_([ItemStatus.CLAIMED, ItemStatus.DELIVERED])


def _due(now: datetime) -> ColumnElement[bool]:
    """A pending item that is due at now."""
    return or_(and_(Row.run_at.is_(None), Row.event.is_(None)), Row.run_at <= now)


def _work(now: datetime) -> ColumnElement[bool]:
    """Items a worker claims: due ones, and leftovers of a worker that died."""
    return or_(OPEN, and_(Row.status == ItemStatus.PENDING, _due(now)))


class PostgresInbox:
    """An Inbox in the inbox_items table, shared by every process on the
    database.

    put() and publish() also enqueue a run_session job, which PgQueuer
    hands to a PostgresWorker in any process: now, or when a delayed item
    is due. A job only means "this session may have work"; the worker that
    holds the session's lock claims the items.

    Finished items stay in the table with status done, and keep their
    dedupe keys.

    Call open() once the database is open, so stop requests from other
    processes are heard.
    """

    def __init__(self, database: Database) -> None:
        self.database = database
        self.stops = StopRequests()

    async def open(self) -> None:
        await self.database.listen(STOP_CHANNEL, self._heard_stop)

    async def put(self, item: InboxItem) -> tuple[str, bool]:
        stored = StoredItem(**dict(item))
        try:
            async with self.database.session.begin() as session:
                await session.execute(
                    select(
                        func.pg_advisory_xact_lock(
                            PUT_LOCK, func.hashtext(item.session_id)
                        )
                    )
                )
                if item.dedupe_key and (
                    existing := await _find_key(session, item.dedupe_key)
                ):
                    return existing, False
                replaces = item.slot
                if item.kind == InboxKind.USER:
                    replaces = WakeupSlot.REPLY_TIMEOUT
                if replaces:
                    await _cancel_all(
                        session, Row.session_id == item.session_id, Row.slot == replaces
                    )
                if item.event:
                    await _cancel_all(
                        session,
                        Row.session_id == item.session_id,
                        Row.event == item.event,
                        Row.event_key.is_not_distinct_from(item.event_key),
                    )
                session.add(Row.from_item(stored))
                await session.flush()
                if item.event is None or item.run_at is not None:
                    await self._nudge(session, [item.session_id], at=item.run_at)
        except IntegrityError:
            if not item.dedupe_key:
                raise
            async with self.database.session() as session:
                existing = await _find_key(session, item.dedupe_key)
            if existing is None:
                raise
            return existing, False
        return stored.id, True

    async def publish(
        self, event: str, text: str, key: str | None = None
    ) -> list[StoredItem]:
        named = event if key is None else f"{event} ({key})"
        async with self.database.session.begin() as session:
            rows = await session.scalars(
                update(Row)
                .where(
                    Row.status == ItemStatus.PENDING,
                    Row.event == event,
                    Row.event_key.is_not_distinct_from(key),
                )
                .values(
                    content=f"{named}: {text}", event=None, event_key=None, run_at=None
                )
                .returning(Row)
            )
            published = _items(rows)
            if published:
                await self._nudge(session, {i.session_id for i in published})
        return published

    async def cancel(self, item_id: str) -> StoredItem | None:
        return await self._cancel_one(Row.id == item_id)

    async def cancel_slot(self, session_id: str, slot: WakeupSlot) -> StoredItem | None:
        return await self._cancel_one(Row.session_id == session_id, Row.slot == slot)

    async def cancel_wait(
        self, session_id: str, event: str, key: str | None = None
    ) -> StoredItem | None:
        return await self._cancel_one(
            Row.session_id == session_id,
            Row.event == event,
            Row.event_key.is_not_distinct_from(key),
        )

    async def pending(self, session_id: str) -> list[StoredItem]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(Row).where(
                    Row.session_id == session_id, Row.status == ItemStatus.PENDING
                )
            )
            return _items(rows)

    async def is_running(self, session_id: str) -> bool:
        async with self.database.session() as session:
            return await session.scalar(
                select(exists().where(Row.session_id == session_id, OPEN))
            )

    async def delete_session(self, session_id: str) -> None:
        async with self.database.session.begin() as session:
            await session.execute(delete(Row).where(Row.session_id == session_id))

    async def request_stop(self, session_id: str) -> None:
        self.stops.request(session_id)
        async with self.database.session.begin() as session:
            await self.database.notify(session, STOP_CHANNEL, session_id)

    async def claim(self, session_id: str) -> Claim | None:
        claim_id = uuid4().hex
        claimed = case(
            (Row.status == ItemStatus.PENDING, ItemStatus.CLAIMED), else_=Row.status
        )
        async with self.database.session.begin() as session:
            rows = await session.scalars(
                update(Row)
                .where(Row.session_id == session_id, _work(utc_now()))
                .values(claim_id=claim_id, status=claimed)
                .returning(Row)
            )
            items = _items(rows)
        if not items:
            return None
        return Claim(
            id=claim_id, session_id=session_id, run_id=uuid4().hex, items=items
        )

    async def has_work(self, session_id: str) -> bool:
        async with self.database.session() as session:
            return await session.scalar(
                select(exists().where(Row.session_id == session_id, _work(utc_now())))
            )

    async def take(self, claim: Claim, kinds: set[InboxKind]) -> list[StoredItem]:
        async with self.database.session.begin() as session:
            rows = await session.scalars(
                update(Row)
                .where(
                    Row.session_id == claim.session_id,
                    Row.status == ItemStatus.PENDING,
                    _due(utc_now()),
                    Row.kind.in_(kinds),
                )
                .values(status=ItemStatus.CLAIMED, claim_id=claim.id)
                .returning(Row)
            )
            taken = _items(rows)
        claim.items.extend(taken)
        return taken

    async def mark_delivered(self, claim: Claim, items: list[StoredItem]) -> None:
        await self._set(items, status=ItemStatus.DELIVERED)

    async def complete(self, claim: Claim) -> None:
        await self._set(_with(claim, ItemStatus.DELIVERED), status=ItemStatus.DONE)
        await self._set(
            _with(claim, ItemStatus.CLAIMED), status=ItemStatus.PENDING, claim_id=None
        )

    async def mark_failed(self, claim: Claim, error: str) -> None:
        await self._set(_with(claim, ItemStatus.DELIVERED), status=ItemStatus.DONE)
        await self._set(
            _with(claim, ItemStatus.CLAIMED), status=ItemStatus.FAILED, error=error
        )

    async def nudge(self, session_id: str) -> None:
        """Enqueue a run_session job for the session, so a worker looks at
        it. put() and publish() do this themselves."""
        async with self.database.engine.connect() as connection:
            raw = await connection.get_raw_connection()
            await _enqueue(self.database, raw.driver_connection, [session_id])

    async def _nudge(
        self,
        session: AsyncSession,
        session_ids: Iterable[str],
        at: datetime | None = None,
    ) -> None:
        """Enqueue the jobs in session's transaction, so they commit with
        its items. Call it after the items are written: the transaction
        only begins with its first statement."""
        raw = await (await session.connection()).get_raw_connection()
        connection = raw.driver_connection
        if not connection.is_in_transaction():
            raise RuntimeError("_nudge() runs after the transaction's writes")
        await _enqueue(self.database, connection, session_ids, at=at)

    async def _cancel_one(self, *where: ColumnElement[bool]) -> StoredItem | None:
        async with self.database.session.begin() as session:
            row = await session.scalar(
                select(Row)
                .where(Row.status == ItemStatus.PENDING, *where)
                .limit(1)
                .with_for_update()
            )
            if row is None:
                return None
            row.status = ItemStatus.CANCELLED
            return row.to_item()

    async def _set(self, items: list[StoredItem], **values) -> None:
        """Update the items' rows and the items themselves."""
        if not items:
            return
        async with self.database.session.begin() as session:
            await session.execute(
                update(Row).where(Row.id.in_([i.id for i in items])).values(**values)
            )
        for item in items:
            for name, value in values.items():
                setattr(item, name, value)

    def _heard_stop(self, payload: str | None) -> None:
        if payload:
            self.stops.request(payload)


async def _enqueue(
    database: Database,
    connection,
    session_ids: Iterable[str],
    at: datetime | None = None,
) -> None:
    payloads = [session_id.encode() for session_id in session_ids]
    delay = None if at is None else max(at - utc_now(), timedelta(0))
    jobs = Queries.from_asyncpg_connection(connection, database.jobs)
    await jobs.enqueue(
        entrypoint=[RUN_SESSION] * len(payloads),
        payload=payloads,
        priority=[0] * len(payloads),
        execute_after=[delay] * len(payloads),
    )


async def _find_key(session: AsyncSession, key: str) -> str | None:
    return await session.scalar(
        select(Row.id).where(Row.dedupe_key == key, Row.status != ItemStatus.CANCELLED)
    )


async def _cancel_all(session: AsyncSession, *where: ColumnElement[bool]) -> None:
    await session.execute(
        update(Row)
        .where(Row.status == ItemStatus.PENDING, *where)
        .values(status=ItemStatus.CANCELLED)
    )


def _items(rows: Iterable[Row]) -> list[StoredItem]:
    return sorted((row.to_item() for row in rows), key=StoredItem.order)


def _with(claim: Claim, status: ItemStatus) -> list[StoredItem]:
    return [i for i in claim.items if i.status == status]
