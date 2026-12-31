"""The Storage contract, for both backends: FileStorage always, and
PostgresStorage when there is a test database."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from minimal_agent.agent import (
    BlobNotFoundError,
    FileStorage,
    Log,
    SessionNotFoundError,
)
from minimal_agent.agent.meta import LastCall
from minimal_agent.postgres import PostgresStorage
from minimal_agent.postgres import storage as storage_module

from .conftest import meta


@pytest.fixture
def file_storage(tmp_path):
    return FileStorage(tmp_path / "sessions")


@pytest.fixture
async def postgres_storage(connect, tmp_path):
    storage = PostgresStorage(await connect(), state_dir=tmp_path / "state")
    yield storage
    await storage.close()


@pytest.fixture(params=["file_storage", "postgres_storage"])
def storage(request):
    return request.getfixturevalue(request.param)


async def test_a_saved_session_reads_back(storage):
    saved = meta("s1")
    storage.save_session(saved)

    assert await storage.read_session("s1") == saved


async def test_the_last_call_reads_back(storage):
    saved = meta("s1")
    saved.last_call = LastCall(prompt_tokens=98_300, store_len=212)
    storage.save_session(saved)

    assert (await storage.read_session("s1")).last_call == saved.last_call


async def test_the_variables_and_prompt_blob_read_back(storage):
    saved = meta("s1")
    saved.variables = {"plan": "enterprise", "seats": 40, "tags": ["a", None]}
    saved.prompt_blob = "sha256:abc"
    saved.template_sha256 = "def"
    storage.save_session(saved)

    read = await storage.read_session("s1")
    assert read.variables == saved.variables
    assert (read.prompt_blob, read.template_sha256) == ("sha256:abc", "def")


async def test_reading_an_unknown_session_raises(storage):
    with pytest.raises(SessionNotFoundError):
        await storage.read_session("nope")


async def test_saving_again_replaces_the_metadata(storage):
    storage.save_session(meta("s1"))
    changed = meta("s1")
    changed.model = "other-model"
    storage.save_session(changed)

    assert (await storage.read_session("s1")).model == "other-model"


async def test_sessions_are_listed_most_recently_updated_first(storage):
    now = datetime.now(timezone.utc)
    storage.save_session(meta("old", now - timedelta(hours=1)))
    storage.save_session(meta("new", now))

    assert [m.session_id for m in await storage.list_sessions()] == ["new", "old"]


async def test_the_agent_name_is_kept(storage):
    storage.save_session(meta("s1"))
    storage.save_agent_name("s1", "coder")

    assert await storage.read_agent_name("s1") == "coder"
    assert await storage.read_agent_name("nope") is None


async def test_each_scope_and_log_keeps_its_records_in_order(storage):
    storage.save_session(meta("s1"))
    storage.append("s1", "", Log.MESSAGES, '{"n": 1}')
    storage.append("s1", "a-1", Log.MESSAGES, '{"n": 2}')
    storage.append("s1", "", Log.EVENTS, '{"n": 3}')
    storage.append("s1", "", Log.MESSAGES, '{"n": 4}')

    assert await storage.read("s1", "", Log.MESSAGES) == ['{"n": 1}', '{"n": 4}']
    assert await storage.read("s1", "a-1", Log.MESSAGES) == ['{"n": 2}']
    assert await storage.read("s1", "", Log.EVENTS) == ['{"n": 3}']
    assert await storage.read("s1", "", Log.CALLS) == []


async def test_sub_agents_are_found_at_any_depth(storage):
    storage.save_session(meta("s1"))
    storage.save_agent_meta("s1", "a-1", {"agent_id": "a-1", "task": "outer"})
    storage.save_agent_meta("s1", "a-1/a-2", {"agent_id": "a-2", "task": "inner"})

    assert await storage.find_agent("s1", "a-2") == "a-1/a-2"
    assert await storage.find_agent("s1", "a-3") is None
    assert (await storage.read_agent_meta("s1", "a-1/a-2"))["task"] == "inner"


async def test_a_blob_is_kept_once_and_read_back(storage):
    storage.save_session(meta("s1"))
    storage.put_blob("s1", "sha256:abc", "big text")
    storage.put_blob("s1", "sha256:abc", "big text")

    assert await storage.read_blob("s1", "sha256:abc") == "big text"
    with pytest.raises(BlobNotFoundError):
        await storage.read_blob("s1", "sha256:nope")


async def test_deleting_a_session_deletes_everything_it_has(storage):
    storage.save_session(meta("s1"))
    storage.append("s1", "", Log.MESSAGES, '{"n": 1}')
    storage.put_blob("s1", "sha256:abc", "big text")
    state = storage.state_dir("s1", "")
    state.mkdir(parents=True)
    await storage.flush()

    await storage.delete_session("s1")

    with pytest.raises(SessionNotFoundError):
        await storage.read_session("s1")
    assert await storage.read("s1", "", Log.MESSAGES) == []
    assert not state.exists()


async def test_writes_reach_another_process_once_flushed(connect, tmp_path):
    writer = PostgresStorage(await connect(), state_dir=tmp_path)
    reader = PostgresStorage(await connect(), state_dir=tmp_path)
    writer.save_session(meta("s1"))
    writer.append("s1", "", Log.MESSAGES, '{"n": 1}')

    await writer.flush()

    assert await reader.read("s1", "", Log.MESSAGES) == ['{"n": 1}']


async def test_writes_are_saved_soon_without_a_flush(connect, tmp_path, monkeypatch):
    monkeypatch.setattr(storage_module, "FLUSH_DELAY", 0.01)
    writer = PostgresStorage(await connect(), state_dir=tmp_path)
    reader = PostgresStorage(await connect(), state_dir=tmp_path)

    writer.save_session(meta("s1"))
    await asyncio.sleep(0.2)

    assert (await reader.read_session("s1")).session_id == "s1"


async def test_a_failed_flush_keeps_the_writes(connect, tmp_path):
    database = await connect()
    storage = PostgresStorage(database, state_dir=tmp_path)
    storage.append("s1", "", Log.MESSAGES, '{"n": 1}')

    with pytest.raises(IntegrityError):
        await storage.flush()

    storage.save_session(meta("s1"))
    await storage.flush()
    assert await storage.read("s1", "", Log.MESSAGES) == ['{"n": 1}']
