import asyncio
import os
import signal
from dataclasses import dataclass

import pytest
from sqlalchemy import text

from minimal_agent.agent import Agent, SessionManager
from minimal_agent.events import RunEndStatus
from minimal_agent.llm.types import Message, Role
from minimal_agent.postgres import (
    Database,
    PostgresFeed,
    PostgresInbox,
    PostgresStorage,
    PostgresWorker,
    run_worker,
)
from minimal_agent.postgres import worker as worker_module
from minimal_agent.server import App
from minimal_agent.sessions import (
    InboxItem,
    InboxKind,
    ItemStatus,
    SessionClient,
    SessionEvent,
    SessionEventType,
)
from minimal_agent.sessions.local_worker import CARRY_ON
from minimal_agent.sessions.owners import create_session

from ..sessions.helpers import Call, HoldTool, ScriptedLLM
from .conftest import URL, drop_schema


@dataclass
class Process:
    """What one process running the agents holds."""

    llm: ScriptedLLM
    agents: dict[str, Agent]
    storage: PostgresStorage
    inbox: PostgresInbox
    feed: PostgresFeed
    worker: PostgresWorker

    async def new_session(self) -> str:
        _, session = await create_session(self.agents, "default")
        return session.session_id

    async def send(self, session_id: str, text: str) -> str:
        item_id, _ = await self.inbox.put(
            InboxItem(session_id=session_id, kind=InboxKind.USER, content=text)
        )
        return item_id

    async def transcript(self, session_id: str) -> list[tuple[Role, str]]:
        messages: list[Message] = await self.agents[
            "default"
        ].session_manager.read_messages(session_id)
        return [(m.role, m.content) for m in messages]

    async def wait_for(
        self, session_id: str, event_type: SessionEventType, after: int = 0
    ) -> SessionEvent:
        async def first():
            async for event in self.feed.watch(session_id, after=after):
                if event.type == event_type:
                    return event

        return await asyncio.wait_for(first(), timeout=10)


@pytest.fixture
async def start(connect, tmp_path):
    """Starts a process on the test's database."""
    started: list[Process] = []

    async def start(llm, tools=(), **worker_kwargs) -> Process:
        database = await connect()
        storage = PostgresStorage(database, state_dir=tmp_path / "state")
        agent = Agent(
            llm,
            tools=list(tools),
            prompt="Test agent.",
            context_sources=[],
            workspace_root=tmp_path,
            session_manager=SessionManager(storage=storage),
        )
        agents = {"default": agent}
        inbox, feed = PostgresInbox(database), PostgresFeed(database)
        await inbox.open()
        await feed.open()
        worker = PostgresWorker(agents, inbox, feed, **worker_kwargs)
        process = Process(llm, agents, storage, inbox, feed, worker)
        started.append(process)
        return process

    yield start
    for process in started:
        await process.storage.close()


async def jobs_by_status(database: Database) -> dict[str, int]:
    async with database.session() as session:
        rows = await session.execute(
            text("SELECT status, count(*) FROM pgqueuer GROUP BY status")
        )
        return dict(rows.all())


async def test_a_message_gets_a_reply(start):
    process = await start(ScriptedLLM(["Hi there."]))
    sid = await process.new_session()
    await process.send(sid, "hi")

    await process.worker.run_until_idle()

    assert await process.transcript(sid) == [
        (Role.USER, "hi"),
        (Role.ASSISTANT, "Hi there."),
    ]
    assert not await process.inbox.has_work(sid)
    ended = await process.wait_for(sid, SessionEventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.COMPLETED
    assert await jobs_by_status(process.inbox.database) == {}


async def test_messages_queued_before_a_run_share_one_run(start):
    process = await start(ScriptedLLM(["Both read."]))
    sid = await process.new_session()
    await process.send(sid, "one")
    await process.send(sid, "two")

    await process.worker.run_until_idle()

    assert await process.transcript(sid) == [
        (Role.USER, "one"),
        (Role.USER, "two"),
        (Role.ASSISTANT, "Both read."),
    ]
    assert len(process.llm.sent) == 1


async def test_two_workers_never_run_one_session_at_once(start):
    first = await start(ScriptedLLM(["From the first."]))
    second = await start(ScriptedLLM(["From the second."]))
    sid = await first.new_session()
    for text_ in ["one", "two", "three"]:
        await first.send(sid, text_)

    async with first.worker, second.worker:
        await first.wait_for(sid, SessionEventType.RUN_ENDED)
        await asyncio.sleep(0.5)

    assert len(first.llm.sent) + len(second.llm.sent) == 1
    assert [role for role, _ in await first.transcript(sid)] == [
        Role.USER,
        Role.USER,
        Role.USER,
        Role.ASSISTANT,
    ]


async def test_workers_in_two_processes_share_the_sessions(start):
    first = await start(ScriptedLLM(["A.", "B."]))
    second = await start(ScriptedLLM(["A.", "B."]))
    sessions = [await first.new_session() for _ in range(2)]
    for sid in sessions:
        await first.send(sid, "hi")

    async with first.worker, second.worker:
        for sid in sessions:
            await first.wait_for(sid, SessionEventType.RUN_ENDED)

    assert len(first.llm.sent) + len(second.llm.sent) == 2
    for sid in sessions:
        assert [role for role, _ in await second.transcript(sid)] == [
            Role.USER,
            Role.ASSISTANT,
        ]


async def test_the_background_worker_answers_new_messages(start):
    process = await start(ScriptedLLM(["First.", "Second."]))
    sid = await process.new_session()

    async with process.worker:
        await process.send(sid, "one")
        ended = await process.wait_for(sid, SessionEventType.RUN_ENDED)
        await process.send(sid, "two")
        await process.wait_for(sid, SessionEventType.RUN_ENDED, after=ended.seq)

    assert [content for _, content in await process.transcript(sid)] == [
        "one",
        "First.",
        "two",
        "Second.",
    ]


async def test_infrastructure_errors_are_retried_then_marked_failed(start, monkeypatch):
    monkeypatch.setattr(worker_module, "MAX_ATTEMPTS", 1)
    process = await start(ScriptedLLM([]))
    sid = await process.new_session()
    await process.send(sid, "hi")
    tries = 0

    async def broken_turn(claim):
        nonlocal tries
        tries += 1
        raise ConnectionError("the database went away")

    process.worker.run_turn = broken_turn

    await process.worker.run_until_idle()

    assert tries == 2
    failed = await process.wait_for(sid, SessionEventType.ITEM_FAILED)
    assert "the database went away" in failed.data["error"]
    assert not await process.inbox.has_work(sid)
    assert await jobs_by_status(process.inbox.database) == {"failed": 1}


async def test_shutdown_stops_runs_and_books_a_carry_on(start):
    hold = HoldTool()
    process = await start(ScriptedLLM([Call("hold"), "never sent"]), tools=[hold])
    sid = await process.new_session()

    async with process.worker:
        await process.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=10)
        asyncio.get_running_loop().call_later(0.05, hold.release.set)

    assert len(process.llm.sent) == 1
    ended = await process.wait_for(sid, SessionEventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.STOPPED
    pending = await process.inbox.pending(sid)
    assert [(i.kind, i.content) for i in pending] == [(InboxKind.REMINDER, CARRY_ON)]


async def test_shutdown_cancels_runs_past_the_timeout(start):
    hold = HoldTool()
    process = await start(
        ScriptedLLM([Call("hold")]), tools=[hold], shutdown_timeout=0.05
    )
    sid = await process.new_session()

    async with process.worker:
        await process.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=10)

    assert await process.inbox.is_running(sid)
    assert [i.content for i in await process.inbox.pending(sid)] == [CARRY_ON]
    assert (await jobs_by_status(process.inbox.database)).get("queued") == 1


async def test_a_carry_on_runs_on_another_worker(start):
    hold = HoldTool()
    stopped = await start(ScriptedLLM([Call("hold")]), tools=[hold])
    sid = await stopped.new_session()
    async with stopped.worker:
        await stopped.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=10)
        asyncio.get_running_loop().call_later(0.05, hold.release.set)

    other = await start(ScriptedLLM(["Carried on."]), tools=[HoldTool()])
    await other.worker.run_until_idle()

    last_two = (await other.transcript(sid))[-2:]
    assert last_two == [
        (Role.USER, f"<reminder>\n{CARRY_ON}\n</reminder>"),
        (Role.ASSISTANT, "Carried on."),
    ]


async def test_a_dead_workers_leftovers_run_on_the_next_job(start):
    process = await start(ScriptedLLM(["Done."]))
    sid = await process.new_session()
    item_id = await process.send(sid, "hi")
    claim = await process.inbox.claim(sid)
    assert claim.items[0].status == ItemStatus.CLAIMED

    await process.worker.run_until_idle()

    assert await process.transcript(sid) == [
        (Role.USER, "hi"),
        (Role.ASSISTANT, "Done."),
    ]
    delivered = await process.wait_for(sid, SessionEventType.ITEM_DELIVERED)
    assert delivered.data["item_id"] == item_id


@pytest.fixture
async def default_schema():
    """The schema App(database=) and SessionClient(database=) use."""
    if URL is None:
        pytest.skip("set MINIMAL_AGENT_TEST_DATABASE_URL to run the Postgres tests")
    await drop_schema("minimal_agent")
    yield
    await drop_schema("minimal_agent")


def agents_on(llm, workspace) -> dict[str, Agent]:
    return {
        "default": Agent(
            llm,
            tools=[],
            prompt="Test agent.",
            context_sources=[],
            workspace_root=workspace,
        )
    }


async def reply_to(client: SessionClient, text_: str) -> list[tuple[Role, str]]:
    session_id = await client.create()
    await client.send(session_id, text_)
    async with asyncio.timeout(10):
        async for event in client.watch(session_id):
            if event.type == SessionEventType.RUN_ENDED:
                break
    return [(m.role, m.content) for m in await client.transcript(session_id)]


async def test_a_client_in_another_process_talks_to_the_apps_workers(
    default_schema, tmp_path
):
    app_llm = ScriptedLLM(["Hello from the app."])
    app = App(agents=agents_on(app_llm, tmp_path), database=URL)

    async with app.router.lifespan_context(app):
        async with SessionClient(
            agents_on(ScriptedLLM([]), tmp_path), database=URL
        ) as client:
            transcript = await reply_to(client, "hi")

    assert transcript == [(Role.USER, "hi"), (Role.ASSISTANT, "Hello from the app.")]
    assert len(app_llm.sent) == 1


async def test_run_worker_runs_sessions_until_sigterm(default_schema, tmp_path):
    worker_llm = ScriptedLLM(["Hello from the worker."])
    worker = asyncio.create_task(
        run_worker(agents_on(worker_llm, tmp_path)["default"], database=URL)
    )

    async with SessionClient(
        agents_on(ScriptedLLM([]), tmp_path), database=URL
    ) as client:
        transcript = await reply_to(client, "hi")
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(worker, timeout=10)

    assert transcript == [
        (Role.USER, "hi"),
        (Role.ASSISTANT, "Hello from the worker."),
    ]
