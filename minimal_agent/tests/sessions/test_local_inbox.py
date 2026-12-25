import asyncio
import time
from datetime import timedelta

import pytest

from minimal_agent.llm.types import ImagePart, ImageUrl, Role, TextPart
from minimal_agent.sessions import (
    Decision,
    FolderInUseError,
    InboxItem,
    InboxKind,
    ItemStatus,
    LocalInbox,
    WakeupSlot,
)
from minimal_agent.sessions.items import utc_now


@pytest.fixture
def inbox(tmp_path):
    inbox = LocalInbox(base_dir=tmp_path)
    yield inbox
    inbox.close()


def user(text: str, session_id: str = "s1", **kwargs) -> InboxItem:
    return InboxItem(session_id=session_id, kind=InboxKind.USER, content=text, **kwargs)


async def test_put_then_claim_returns_the_item(inbox):
    item_id, _ = await inbox.put(user("hi"))

    claim = await inbox.claim("s1")

    assert [i.id for i in claim.items] == [item_id]
    assert claim.items[0].status == ItemStatus.CLAIMED
    assert claim.items[0].claim_id == claim.id


async def test_claim_with_nothing_due_returns_none(inbox):
    assert await inbox.claim("s1") is None
    assert not await inbox.has_work("s1")


async def test_future_item_waits_until_due(inbox):
    await inbox.put(user("later", run_at=utc_now() + timedelta(hours=1)))

    assert not await inbox.has_work("s1")
    assert inbox.sessions_with_work() == []
    assert [i.content for i in await inbox.pending("s1")] == ["later"]


async def test_past_run_at_is_due(inbox):
    await inbox.put(user("now", run_at=utc_now() - timedelta(seconds=1)))

    assert await inbox.has_work("s1")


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


async def test_dedupe_key_is_unique_across_sessions(inbox):
    first, _ = await inbox.put(user("hi", session_id="s1", dedupe_key="k"))
    second, _ = await inbox.put(user("hi", session_id="s2", dedupe_key="k"))

    assert first == second
    assert await inbox.pending("s2") == []


async def test_dedupe_key_still_counts_after_done(inbox):
    first, _ = await inbox.put(user("hi", dedupe_key="k"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items)
    await inbox.complete(claim)

    assert await inbox.put(user("hi", dedupe_key="k")) == (first, False)
    assert not await inbox.has_work("s1")


async def test_dedupe_key_is_free_again_after_cancel(inbox):
    first, _ = await inbox.put(user("hi", dedupe_key="k"))
    await inbox.cancel(first)

    second, stored = await inbox.put(user("hi", dedupe_key="k"))

    assert stored
    assert second != first


async def test_cancel_only_takes_back_pending_items(inbox):
    pending_id, _ = await inbox.put(user("a"))
    cancelled = await inbox.cancel(pending_id)
    assert cancelled.id == pending_id
    assert cancelled.status == ItemStatus.CANCELLED
    assert await inbox.pending("s1") == []

    claimed_id, _ = await inbox.put(user("b"))
    await inbox.claim("s1")
    assert await inbox.cancel(claimed_id) is None
    assert await inbox.cancel("no-such-id") is None


def wakeup(note: str, session_id: str = "s1") -> InboxItem:
    return InboxItem(
        session_id=session_id,
        kind=InboxKind.REMINDER,
        content=note,
        run_at=utc_now() + timedelta(hours=1),
        slot=WakeupSlot.SLEEP,
    )


async def test_an_item_in_a_taken_slot_replaces_the_old_one(inbox):
    await inbox.put(wakeup("first"))
    await inbox.put(user("hi"))
    await inbox.put(wakeup("other session", session_id="s2"))

    second_id, _ = await inbox.put(wakeup("second"))

    assert [(i.id == second_id, i.content) for i in await inbox.pending("s1")] == [
        (False, "hi"),
        (True, "second"),
    ]
    assert len(await inbox.pending("s2")) == 1


async def test_a_user_item_cancels_the_reply_timeout_only(inbox):
    await inbox.put(wakeup("check the deploy"))
    timeout = wakeup("no reply")
    timeout.slot = WakeupSlot.REPLY_TIMEOUT
    await inbox.put(timeout)

    await inbox.put(user("staging"))

    assert [(i.slot, i.content) for i in await inbox.pending("s1")] == [
        (None, "staging"),
        (WakeupSlot.SLEEP, "check the deploy"),
    ]


async def test_cancel_slot_cancels_the_pending_item_in_it(inbox):
    item_id, _ = await inbox.put(wakeup("check"))
    await inbox.put(user("hi"))

    cancelled = await inbox.cancel_slot("s1", WakeupSlot.SLEEP)
    again = await inbox.cancel_slot("s1", WakeupSlot.SLEEP)

    assert (cancelled.id, cancelled.status) == (item_id, ItemStatus.CANCELLED)
    assert again is None
    assert [i.content for i in await inbox.pending("s1")] == ["hi"]


async def test_a_slot_survives_a_restart(tmp_path):
    first = LocalInbox(base_dir=tmp_path)
    await first.put(wakeup("check"))
    first.close()

    second = LocalInbox(base_dir=tmp_path)
    [item] = await second.pending("s1")
    second.close()

    assert item.slot == WakeupSlot.SLEEP


async def test_take_adds_due_items_of_the_kinds_asked_for(inbox):
    await inbox.put(user("first"))
    claim = await inbox.claim("s1")
    await inbox.put(user("mid-run"))
    await inbox.put(
        InboxItem(session_id="s1", kind=InboxKind.NOTIFICATION, content="CI passed")
    )
    await inbox.put(user("later", run_at=utc_now() + timedelta(hours=1)))

    taken = await inbox.take(claim, {InboxKind.USER})

    assert [i.content for i in taken] == ["mid-run"]
    assert [i.content for i in claim.items] == ["first", "mid-run"]
    assert taken[0].claim_id == claim.id


async def test_complete_finishes_delivered_and_returns_the_rest(inbox):
    await inbox.put(user("delivered"))
    await inbox.put(user("never delivered"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items[:1])

    await inbox.complete(claim)

    pending = await inbox.pending("s1")
    assert [i.content for i in pending] == ["never delivered"]
    assert pending[0].claim_id is None


async def test_mark_failed_fails_undelivered_items(inbox):
    await inbox.put(user("delivered"))
    await inbox.put(user("stuck"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items[:1])

    await inbox.mark_failed(claim, "disk full")

    assert claim.items[0].status == ItemStatus.DONE
    assert claim.items[1].status == ItemStatus.FAILED
    assert claim.items[1].error == "disk full"
    assert not await inbox.has_work("s1")


async def test_leftovers_count_as_work_and_are_claimed_again(inbox):
    await inbox.put(user("a"))
    await inbox.put(user("b"))
    first = await inbox.claim("s1")
    await inbox.mark_delivered(first, first.items[:1])

    assert await inbox.has_work("s1")
    second = await inbox.claim("s1")

    assert [i.content for i in second.items] == ["a", "b"]
    assert [i.content for i in second.undelivered()] == ["b"]
    assert second.id != first.id


async def test_sessions_with_work_lists_oldest_first(inbox):
    await inbox.put(user("x", session_id="newer", run_at=utc_now()))
    await inbox.put(
        user("y", session_id="older", run_at=utc_now() - timedelta(minutes=1))
    )
    await inbox.put(
        user("z", session_id="asleep", run_at=utc_now() + timedelta(hours=1))
    )

    assert inbox.sessions_with_work() == ["older", "newer"]


async def test_items_survive_a_restart(tmp_path):
    inbox = LocalInbox(base_dir=tmp_path)
    await inbox.put(user("queued"))
    await inbox.put(user("done", dedupe_key="k", session_id="s2"))
    claim = await inbox.claim("s2")
    await inbox.mark_delivered(claim, claim.items)
    await inbox.complete(claim)
    await inbox.put(user("leftover", session_id="s3"))
    await inbox.claim("s3")
    inbox.close()

    reopened = LocalInbox(base_dir=tmp_path)

    assert [i.content for i in await reopened.pending("s1")] == ["queued"]
    assert await reopened.put(user("again", dedupe_key="k")) == (
        claim.items[0].id,
        False,
    )
    assert reopened.sessions_with_work() == ["s1", "s3"]
    reopened.close()


async def test_finished_items_leave_the_file(inbox, tmp_path):
    await inbox.put(user("hi"))
    claim = await inbox.claim("s1")
    await inbox.mark_delivered(claim, claim.items)
    await inbox.complete(claim)

    assert '"items":[]' in (tmp_path / "s1" / "inbox.json").read_text()


async def test_multimodal_content_survives_a_restart(tmp_path):
    parts = [
        TextPart(text="look"),
        ImagePart(image_url=ImageUrl(url="data:image/png;base64,AAAA")),
    ]
    inbox = LocalInbox(base_dir=tmp_path)
    await inbox.put(InboxItem(session_id="s1", kind=InboxKind.USER, content=parts))
    inbox.close()

    reopened = LocalInbox(base_dir=tmp_path)
    [item] = await reopened.pending("s1")
    reopened.close()

    assert item.content == parts


def test_second_inbox_on_the_same_folder_fails(inbox, tmp_path):
    with pytest.raises(FolderInUseError):
        LocalInbox(base_dir=tmp_path)


def test_folder_is_free_after_close(tmp_path):
    LocalInbox(base_dir=tmp_path).close()
    LocalInbox(base_dir=tmp_path).close()


async def test_wait_returns_on_ring(inbox):
    async def ring_soon():
        await asyncio.sleep(0.01)
        inbox.ring()

    asyncio.create_task(ring_soon())
    await asyncio.wait_for(inbox.wait(), timeout=1)


async def test_wait_returns_when_a_delayed_item_is_due(inbox):
    await inbox.put(user("soon", run_at=utc_now() + timedelta(seconds=0.05)))
    await inbox.wait()

    started = time.monotonic()
    await asyncio.wait_for(inbox.wait(), timeout=1)

    assert time.monotonic() - started >= 0.03
    assert await inbox.has_work("s1")


async def test_request_stop_sets_the_running_session_event(inbox):
    await inbox.request_stop("s1")

    with inbox.stops.watch("s1") as stop:
        assert not stop.is_set()
        await inbox.request_stop("s1")
        assert stop.is_set()


def test_user_item_becomes_a_plain_user_message():
    message = user("hi").to_message()

    assert message.role == Role.USER
    assert message.content == "hi"


@pytest.mark.parametrize(
    ("kind", "tag"),
    [(InboxKind.REMINDER, "reminder"), (InboxKind.NOTIFICATION, "notification")],
)
def test_other_items_reach_the_model_tagged(kind, tag):
    message = InboxItem(session_id="s1", kind=kind, content="CI passed").to_message()

    assert message.role == Role.USER
    assert message.content == f"<{tag}>\nCI passed\n</{tag}>"


def test_tagged_items_take_text_only():
    with pytest.raises(ValueError, match="text content"):
        InboxItem(
            session_id="s1", kind=InboxKind.REMINDER, content=[TextPart(text="hi")]
        )


def test_only_reminders_take_a_slot():
    with pytest.raises(ValueError, match="only REMINDER items take a slot"):
        user("hi", slot=WakeupSlot.SLEEP)


def test_run_at_must_be_timezone_aware():
    with pytest.raises(ValueError, match="timezone-aware"):
        user("hi", run_at=utc_now().replace(tzinfo=None))


def waiting(event: str, session_id: str = "s1", **kwargs) -> InboxItem:
    return InboxItem(
        session_id=session_id,
        kind=InboxKind.NOTIFICATION,
        content=kwargs.pop("content", ""),
        event=event,
        **kwargs,
    )


async def test_an_item_waiting_for_an_event_is_not_due(inbox):
    await inbox.put(waiting("ci.finished"))

    assert await inbox.claim("s1") is None


async def test_publish_makes_the_waiting_items_due_with_the_text(inbox):
    first, _ = await inbox.put(waiting("ci.finished", "s1"))
    second, _ = await inbox.put(waiting("ci.finished", "s2"))
    await inbox.put(waiting("pr.merged", "s3"))

    published = await inbox.publish("ci.finished", "run 42 passed")

    assert sorted(i.id for i in published) == sorted([first, second])
    claim = await inbox.claim("s1")
    assert [(i.id, i.content, i.event) for i in claim.items] == [
        (first, "ci.finished: run 42 passed", None)
    ]
    assert await inbox.claim("s3") is None


async def test_a_wait_with_a_limit_is_due_then(inbox):
    soon = utc_now() + timedelta(milliseconds=50)
    await inbox.put(waiting("ci.finished", content="no CI", run_at=soon))
    assert await inbox.claim("s1") is None

    await asyncio.sleep(0.06)

    [item] = (await inbox.claim("s1")).items
    assert item.content == "no CI"


async def test_publishing_a_wait_with_a_limit_makes_it_due_now(inbox):
    later = utc_now() + timedelta(hours=1)
    await inbox.put(waiting("ci.finished", content="no CI", run_at=later))

    await inbox.publish("ci.finished", "run 42 passed")

    [item] = (await inbox.claim("s1")).items
    assert item.content == "ci.finished: run 42 passed"


async def test_publish_with_a_key_makes_only_that_wait_due(inbox):
    mine, _ = await inbox.put(waiting("ci.finished", event_key="a1b2c3d"))
    await inbox.put(waiting("ci.finished", event_key="e4f5a6b"))
    await inbox.put(waiting("ci.finished"))

    [published] = await inbox.publish("ci.finished", "passed", "a1b2c3d")

    assert (published.id, published.content, published.event_key) == (
        mine,
        "ci.finished (a1b2c3d): passed",
        None,
    )
    assert {(i.event, i.event_key) for i in await inbox.pending("s1")} == {
        (None, None),
        ("ci.finished", "e4f5a6b"),
        ("ci.finished", None),
    }


async def test_publish_without_a_key_makes_only_the_wait_without_one_due(inbox):
    await inbox.put(waiting("ci.finished", event_key="a1b2c3d"))
    plain, _ = await inbox.put(waiting("ci.finished"))

    [published] = await inbox.publish("ci.finished", "passed")

    assert published.id == plain
    assert {(i.event, i.event_key) for i in await inbox.pending("s1")} == {
        (None, None),
        ("ci.finished", "a1b2c3d"),
    }


async def test_waits_for_the_same_event_with_other_keys_are_kept(inbox):
    await inbox.put(waiting("ci.finished", event_key="a1b2c3d", content="old"))
    await inbox.put(waiting("ci.finished", event_key="e4f5a6b"))
    await inbox.put(waiting("ci.finished", event_key="a1b2c3d", content="new"))

    pending = await inbox.pending("s1")

    assert {(i.event_key, i.content) for i in pending} == {
        ("e4f5a6b", ""),
        ("a1b2c3d", "new"),
    }


async def test_cancel_wait_cancels_only_the_wait_with_that_key(inbox):
    await inbox.put(waiting("ci.finished", event_key="a1b2c3d"))
    await inbox.put(waiting("ci.finished", event_key="e4f5a6b"))

    cancelled = await inbox.cancel_wait("s1", "ci.finished", "a1b2c3d")

    assert cancelled.event_key == "a1b2c3d"
    assert [i.event_key for i in await inbox.pending("s1")] == ["e4f5a6b"]
    assert await inbox.cancel_wait("s1", "ci.finished") is None


async def test_a_wait_for_the_same_event_replaces_the_old_one(inbox):
    await inbox.put(waiting("ci.finished", content="old"))
    await inbox.put(waiting("pr.merged"))
    newer, _ = await inbox.put(waiting("ci.finished", content="new"))

    pending = await inbox.pending("s1")

    assert {(i.event, i.content) for i in pending} == {
        ("ci.finished", "new"),
        ("pr.merged", ""),
    }
    assert newer in [i.id for i in pending]


async def test_cancel_wait_cancels_the_wait_for_that_event(inbox):
    item_id, _ = await inbox.put(waiting("ci.finished"))

    cancelled = await inbox.cancel_wait("s1", "ci.finished")

    assert cancelled.id == item_id
    assert await inbox.pending("s1") == []
    assert await inbox.cancel_wait("s1", "ci.finished") is None
    assert await inbox.publish("ci.finished", "run 42 passed") == []


async def test_a_published_item_survives_a_restart(tmp_path):
    inbox = LocalInbox(base_dir=tmp_path)
    await inbox.put(waiting("ci.finished"))
    await inbox.publish("ci.finished", "run 42 passed")
    inbox.close()

    reopened = LocalInbox(base_dir=tmp_path)
    try:
        [item] = (await reopened.claim("s1")).items
        assert item.content == "ci.finished: run 42 passed"
    finally:
        reopened.close()


def test_only_notifications_wait_for_an_event():
    with pytest.raises(ValueError, match="NOTIFICATION"):
        InboxItem(session_id="s1", kind=InboxKind.REMINDER, content="x", event="e")


def test_an_event_key_needs_an_event():
    with pytest.raises(ValueError, match="event_key"):
        InboxItem(
            session_id="s1", kind=InboxKind.NOTIFICATION, content="", event_key="k"
        )


def test_approval_items_and_only_they_take_a_decision():
    decision = Decision(tool_call_id="call_1", allowed=True)
    with pytest.raises(ValueError, match="decision"):
        InboxItem(session_id="s1", kind=InboxKind.APPROVAL, content="")
    with pytest.raises(ValueError, match="decision"):
        InboxItem(session_id="s1", kind=InboxKind.USER, content="x", decision=decision)
