import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import text

from minimal_agent.postgres import Database, PostgresInbox
from minimal_agent.sessions import InboxItem, InboxKind, ItemStatus, WakeupSlot
from minimal_agent.sessions.items import utc_now

from .conftest import add_sessions


@pytest.fixture
async def inbox(database):
    await add_sessions(database, "s1", "s2")
    inbox = PostgresInbox(database)
    await inbox.open()
    return inbox


def user(text: str, session_id: str = "s1", **kwargs) -> InboxItem:
    return InboxItem(session_id=session_id, kind=InboxKind.USER, content=text, **kwargs)


def reminder(text: str, session_id: str = "s1", **kwargs) -> InboxItem:
    return InboxItem(
        session_id=session_id, kind=InboxKind.REMINDER, content=text, **kwargs
    )


def waiting(
    event: str, session_id: str = "s1", content: str = "it never came", **kwargs
) -> InboxItem:
    return InboxItem(
        session_id=session_id,
        kind=InboxKind.NOTIFICATION,
        content=content,
        event=event,
        **kwargs,
    )


async def jobs(database: Database) -> list[tuple[str, bool]]:
    """The queued run_session jobs: (session id, whether it is delayed)."""
    async with database.session() as session:
        rows = await session.execute(
            text(
                "SELECT convert_from(payload, 'utf8'), execute_after > now()"
                " FROM pgqueuer WHERE entrypoint = 'run_session' ORDER BY id"
            )
        )
        return [tuple(row) for row in rows]


async def test_put_then_claim_returns_the_item(inbox):
    item_id, stored = await inbox.put(user("hi"))

    claim = await inbox.claim("s1")

    assert stored
    assert [i.id for i in claim.items] == [item_id]
    assert claim.items[0].status == ItemStatus.CLAIMED
    assert claim.items[0].claim_id == claim.id


async def test_put_queues_a_job_for_the_session(inbox, database):
    await inbox.put(user("hi"))

    assert await jobs(database) == [("s1", False)]


async def test_a_delayed_item_waits_and_its_job_is_delayed(inbox, database):
    await inbox.put(user("later", run_at=utc_now() + timedelta(hours=1)))

    assert not await inbox.has_work("s1")
    assert await inbox.claim("s1") is None
    assert [i.content for i in await inbox.pending("s1")] == ["later"]
    assert await jobs(database) == [("s1", True)]


async def test_items_are_claimed_in_due_order(inbox):
    now = utc_now()
    await inbox.put(user("second", run_at=now - timedelta(seconds=1)))
    await inbox.put(user("first", run_at=now - timedelta(seconds=2)))
    await inbox.put(user("third"))

    claim = await inbox.claim("s1")

    assert [i.content for i in claim.items] == ["first", "second", "third"]


async def test_same_dedupe_key_is_stored_once(inbox):
    first = await inbox.put(user("hi", dedupe_key="slack:1"))
    second = await inbox.put(user("hi again", dedupe_key="slack:1"))

    assert first[1] is True
    assert second == (first[0], False)
    assert len(await inbox.pending("s1")) == 1


async def test_a_dedupe_key_put_from_two_sessions_at_once_is_stored_once(inbox):
    results = await asyncio.gather(
        inbox.put(user("one", "s1", dedupe_key="gh:7")),
        inbox.put(user("two", "s2", dedupe_key="gh:7")),
    )

    assert sorted(stored for _, stored in results) == [False, True]
    assert results[0][0] == results[1][0]


async def test_dedupe_key_still_counts_after_done(inbox):
    item_id, _ = await inbox.put(user("hi", dedupe_key="k"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items)
    await inbox.complete(claim)

    assert await inbox.put(user("again", dedupe_key="k")) == (item_id, False)


async def test_dedupe_key_is_free_again_after_cancel(inbox):
    item_id, _ = await inbox.put(user("hi", dedupe_key="k"))
    await inbox.cancel(item_id)

    new_id, stored = await inbox.put(user("again", dedupe_key="k"))

    assert stored
    assert new_id != item_id


async def test_cancel_only_takes_back_pending_items(inbox):
    item_id, _ = await inbox.put(user("hi"))

    cancelled = await inbox.cancel(item_id)

    assert cancelled.status == ItemStatus.CANCELLED
    assert await inbox.pending("s1") == []
    assert await inbox.cancel(item_id) is None


async def test_an_item_in_a_taken_slot_replaces_the_old_one(inbox):
    await inbox.put(reminder("old", slot=WakeupSlot.SLEEP))
    await inbox.put(reminder("new", slot=WakeupSlot.SLEEP))

    assert [i.content for i in await inbox.pending("s1")] == ["new"]


async def test_a_user_item_cancels_the_reply_timeout_only(inbox):
    later = utc_now() + timedelta(hours=1)
    await inbox.put(reminder("timeout", slot=WakeupSlot.REPLY_TIMEOUT, run_at=later))
    await inbox.put(reminder("sleep", slot=WakeupSlot.SLEEP, run_at=later))

    await inbox.put(user("reply"))

    assert sorted(i.content for i in await inbox.pending("s1")) == ["reply", "sleep"]


async def test_cancel_slot_cancels_the_pending_item_in_it(inbox):
    await inbox.put(reminder("wake", slot=WakeupSlot.SLEEP))

    cancelled = await inbox.cancel_slot("s1", WakeupSlot.SLEEP)

    assert cancelled.content == "wake"
    assert await inbox.cancel_slot("s1", WakeupSlot.SLEEP) is None


async def test_take_adds_due_items_of_the_kinds_asked_for(inbox):
    await inbox.put(user("first"))
    claim = await inbox.claim("s1")
    await inbox.put(user("joins"))
    await inbox.put(reminder("waits"))

    taken = await inbox.take(claim, {InboxKind.USER})

    assert [i.content for i in taken] == ["joins"]
    assert [i.content for i in claim.items] == ["first", "joins"]
    assert [i.content for i in await inbox.pending("s1")] == ["waits"]


async def test_complete_finishes_delivered_and_returns_the_rest(inbox):
    await inbox.put(user("one"))
    await inbox.put(user("two"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items[:1])

    await inbox.complete(claim)

    assert [i.status for i in claim.items] == [ItemStatus.DONE, ItemStatus.PENDING]
    assert [i.content for i in await inbox.pending("s1")] == ["two"]
    assert not await inbox.is_running("s1")


async def test_mark_failed_fails_undelivered_items(inbox):
    await inbox.put(user("one"))
    await inbox.put(user("two"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items[:1])

    await inbox.mark_failed(claim, "boom")

    assert [i.status for i in claim.items] == [ItemStatus.DONE, ItemStatus.FAILED]
    assert claim.items[1].error == "boom"
    assert not await inbox.has_work("s1")


async def test_leftovers_count_as_work_and_are_claimed_again(inbox):
    await inbox.put(user("one"))
    await inbox.put(user("two"))
    first = await inbox.claim("s1")
    await inbox.mark_delivered(first, first.items[:1])

    assert await inbox.is_running("s1")
    assert await inbox.has_work("s1")
    again = await inbox.claim("s1")

    assert [(i.content, i.status) for i in again.items] == [
        ("one", ItemStatus.DELIVERED),
        ("two", ItemStatus.CLAIMED),
    ]
    assert again.undelivered()[0].content == "two"


async def test_a_wait_is_not_due_and_queues_no_job(inbox, database):
    await inbox.put(waiting("deploy"))

    assert not await inbox.has_work("s1")
    assert await jobs(database) == []


async def test_publish_makes_the_wait_due_and_queues_its_job(inbox, database):
    await inbox.put(waiting("deploy", event_key="web"))
    await inbox.put(waiting("deploy", "s2", event_key="api"))

    published = await inbox.publish("deploy", "it went out", key="web")

    assert [i.content for i in published] == ["deploy (web): it went out"]
    assert await inbox.has_work("s1")
    assert not await inbox.has_work("s2")
    assert await jobs(database) == [("s1", False)]


async def test_a_wait_with_a_limit_is_due_then(inbox, database):
    await inbox.put(waiting("deploy", run_at=utc_now() - timedelta(seconds=1)))

    assert await inbox.has_work("s1")
    assert await jobs(database) == [("s1", False)]


async def test_a_wait_for_the_same_event_replaces_the_old_one(inbox):
    await inbox.put(waiting("deploy", content="first"))
    await inbox.put(waiting("deploy", content="second"))

    assert [i.content for i in await inbox.pending("s1")] == ["second"]


async def test_cancel_wait_cancels_only_the_wait_with_that_key(inbox):
    await inbox.put(waiting("deploy", event_key="web"))
    await inbox.put(waiting("deploy", event_key="api"))

    cancelled = await inbox.cancel_wait("s1", "deploy", key="web")

    assert cancelled.event_key == "web"
    assert [i.event_key for i in await inbox.pending("s1")] == ["api"]


async def test_a_stop_request_reaches_the_run_in_another_process(inbox, connect):
    other = PostgresInbox(await connect())
    await other.open()

    with inbox.stops.watch("s1") as stop:
        await other.request_stop("s1")
        await asyncio.wait_for(stop.wait(), timeout=2)


async def test_deleting_a_session_deletes_its_items(inbox):
    await inbox.put(user("hi"))

    await inbox.delete_session("s1")

    assert await inbox.pending("s1") == []
