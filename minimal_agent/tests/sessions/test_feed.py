import asyncio

from minimal_agent.sessions import MemoryFeed, SessionEventType


async def take(feed: MemoryFeed, session_id: str, count: int, after: int = 0):
    events = []
    async for event in feed.watch(session_id, after=after):
        events.append(event)
        if len(events) == count:
            return events


async def test_events_replay_from_the_start():
    feed = MemoryFeed()
    await feed.publish("s1", SessionEventType.DELTA, {"text": "a"}, run_id="r1")
    await feed.publish("s1", SessionEventType.DELTA, {"text": "b"}, run_id="r1")

    events = await asyncio.wait_for(take(feed, "s1", 2), timeout=1)

    assert [e.seq for e in events] == [1, 2]
    assert [e.data["text"] for e in events] == ["a", "b"]
    assert events[0].run_id == "r1"


async def test_after_skips_what_was_seen():
    feed = MemoryFeed()
    for text in "abc":
        await feed.publish("s1", SessionEventType.DELTA, {"text": text})

    events = await asyncio.wait_for(take(feed, "s1", 1, after=2), timeout=1)

    assert events[0].data["text"] == "c"


async def test_events_published_later_arrive_live():
    feed = MemoryFeed()
    watcher = asyncio.create_task(take(feed, "s1", 2))
    await asyncio.sleep(0)

    await feed.publish("s1", SessionEventType.DELTA, {"text": "a"})
    await asyncio.sleep(0)
    await feed.publish("s1", SessionEventType.DELTA, {"text": "b"})

    events = await asyncio.wait_for(watcher, timeout=1)
    assert [e.data["text"] for e in events] == ["a", "b"]


async def test_sessions_have_separate_sequences():
    feed = MemoryFeed()
    await feed.publish("s1", SessionEventType.DELTA, {})
    other = await feed.publish("s2", SessionEventType.DELTA, {})

    assert other.seq == 1


async def test_history_keeps_the_newest_events():
    feed = MemoryFeed(max_events_per_session=2)
    for text in "abc":
        await feed.publish("s1", SessionEventType.DELTA, {"text": text})

    events = await asyncio.wait_for(take(feed, "s1", 2), timeout=1)

    assert [e.data["text"] for e in events] == ["b", "c"]
