import asyncio

import pytest

from minimal_agent.postgres import PostgresFeed
from minimal_agent.sessions import SessionEventType

from .conftest import add_sessions


@pytest.fixture
async def feed(database):
    await add_sessions(database, "s1", "s2")
    feed = PostgresFeed(database)
    await feed.open()
    return feed


async def first_events(feed: PostgresFeed, session_id: str, count: int, after=0):
    events = []
    async for event in feed.watch(session_id, after=after):
        events.append(event)
        if len(events) == count:
            return events


async def test_events_are_numbered_per_session(feed):
    one = await feed.publish("s1", SessionEventType.RUN_STARTED, {})
    two = await feed.publish("s1", SessionEventType.DELTA, {"text": "hi"})
    other = await feed.publish("s2", SessionEventType.RUN_STARTED, {})

    assert (one.seq, two.seq, other.seq) == (1, 2, 1)
    assert await feed.last_seq("s1") == 2
    assert await feed.last_seq("nope") == 0


async def test_watch_replays_after_the_given_seq(feed):
    await feed.publish("s1", SessionEventType.RUN_STARTED, {})
    await feed.publish("s1", SessionEventType.DELTA, {"text": "hi"})

    events = await asyncio.wait_for(first_events(feed, "s1", 1, after=1), 2)

    assert [(e.seq, e.data) for e in events] == [(2, {"text": "hi"})]


async def test_a_watcher_in_another_process_sees_new_events(feed, connect):
    other = PostgresFeed(await connect())
    await other.open()
    watching = asyncio.create_task(first_events(other, "s1", 2))
    await asyncio.sleep(0.1)

    await feed.publish("s1", SessionEventType.RUN_STARTED, {}, run_id="r1")
    await feed.publish("s1", SessionEventType.DELTA, {"text": "hi"}, run_id="r1")

    events = await asyncio.wait_for(watching, 2)
    assert [e.type for e in events] == [
        SessionEventType.RUN_STARTED,
        SessionEventType.DELTA,
    ]
    assert events[1].run_id == "r1"


async def test_a_finished_run_keeps_its_messages_but_not_the_pieces(feed):
    await feed.publish("s1", SessionEventType.RUN_STARTED, {}, run_id="r1")
    await feed.publish("s1", SessionEventType.DELTA, {"text": "hi"}, run_id="r1")
    await feed.publish("s1", SessionEventType.REASONING, {"text": "h"}, run_id="r1")
    await feed.publish("s1", SessionEventType.ASSISTANT, {"message": {}}, run_id="r1")
    await feed.publish("s1", SessionEventType.RUN_ENDED, {}, run_id="r1")

    events = await asyncio.wait_for(first_events(feed, "s1", 3), 2)

    assert [(e.seq, e.type) for e in events] == [
        (1, SessionEventType.RUN_STARTED),
        (4, SessionEventType.ASSISTANT),
        (5, SessionEventType.RUN_ENDED),
    ]
