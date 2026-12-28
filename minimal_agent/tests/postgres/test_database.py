import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from minimal_agent.postgres import Database, DatabaseConnectionError

from .conftest import URL


async def test_processes_that_start_together_migrate_once(connect):
    first, second = await asyncio.gather(connect(), connect())

    async with first.session() as session:
        tables = set(
            await session.scalars(
                text(
                    "SELECT table_name FROM information_schema.tables"
                    " WHERE table_schema = :schema"
                ),
                {"schema": first.schema},
            )
        )
    assert {"sessions", "records", "inbox_items", "feed_events", "pgqueuer"} <= tables
    assert second.schema == first.schema


async def test_opening_again_keeps_the_data(connect, schema):
    database = await connect()
    async with database.session.begin() as session:
        await session.execute(
            text("INSERT INTO settings (name, value) VALUES ('kept', '1')")
        )
    await database.close()

    reopened = await connect()
    async with reopened.session() as session:
        assert await session.scalar(text("SELECT count(*) FROM settings")) == 1


async def test_a_lock_is_held_by_one_process_at_a_time(connect):
    first, second = await connect(), await connect()

    async with first.lock("session s1") as held:
        assert held
        async with second.lock("session s1") as also_held:
            assert not also_held
        async with second.lock("session s2") as other:
            assert other

    async with second.lock("session s1") as held_after:
        assert held_after


async def test_a_notification_reaches_listeners_in_other_processes(connect):
    sender, receiver = await connect(), await connect()
    heard: asyncio.Queue[str | None] = asyncio.Queue()
    await receiver.listen("news", heard.put_nowait)

    async with sender.session.begin() as session:
        await sender.notify(session, "news", "hello")

    assert await asyncio.wait_for(heard.get(), timeout=2) == "hello"


def test_schema_names_are_checked():
    with pytest.raises(ValueError, match="lowercase"):
        Database("postgresql://localhost/agents", schema="Robert'); DROP")


async def test_open_says_when_nothing_answers_and_hides_the_password():
    database = Database("postgresql://app:secret@localhost:1/agents")

    with pytest.raises(DatabaseConnectionError) as raised:
        await database.open()
    await database.close()

    message = str(raised.value)
    assert message.startswith("Can't connect to Postgres at localhost:1/agents")
    assert "Is Postgres running?" in message
    assert "secret" not in message


async def test_open_says_when_the_database_is_missing(schema):
    url = make_url(URL).set(database="no_such_database")
    database = Database(url.render_as_string(hide_password=False))

    with pytest.raises(DatabaseConnectionError, match='"no_such_database" does not'):
        await database.open()
    await database.close()
