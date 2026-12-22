import asyncio
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel

from minimal_agent.agent import Agent, SessionManager
from minimal_agent.events import RunEndStatus
from minimal_agent.llm.types import (
    Message,
    Role,
    StreamChunk,
    ToolCallDelta,
    Usage,
)
from minimal_agent.sessions import (
    EventType,
    InboxItem,
    InboxKind,
    ItemStatus,
    LocalInbox,
    LocalWorker,
    MemoryFeed,
)
from minimal_agent.sessions import local_worker as local_worker_module
from minimal_agent.sessions.local_worker import CARRY_ON
from minimal_agent.sessions.owners import create_session, save_agent_name
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext


@dataclass
class Call:
    tool: str


class ScriptedLLM:
    model = "stub-model"
    backend = "openai"

    def __init__(self, replies: list[str | Call | Exception]) -> None:
        self.replies = list(replies)
        self.sent: list[list[Message]] = []

    async def stream(self, **kwargs):
        self.sent.append(list(kwargs["messages"]))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Call):
            delta = ToolCallDelta(
                index=0, id=f"call_{len(self.sent)}", name=reply.tool, arguments="{}"
            )
            yield StreamChunk(tool_calls=[delta])
        else:
            yield StreamChunk(text=reply)
        yield StreamChunk(
            finish_reason="stop",
            usage=Usage(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )


class _NoInput(BaseModel):
    pass


class HoldTool(BaseTool[_NoInput, str]):
    name = "hold"
    input_schema = _NoInput

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def invoke(self, args: _NoInput, ctx: ToolContext) -> str:
        self.started.set()
        await self.release.wait()
        return "held"


@dataclass
class Setup:
    llm: ScriptedLLM
    agents: dict[str, Agent]
    inbox: LocalInbox
    feed: MemoryFeed
    worker: LocalWorker
    sessions_dir: Path

    async def new_session(self) -> str:
        _, session = await create_session(self.agents, "default")
        return session.session_id

    async def send(self, session_id: str, text: str) -> str:
        return await self.inbox.put(
            InboxItem(session_id=session_id, kind=InboxKind.USER, content=text)
        )

    def transcript(self, session_id: str) -> list[Message]:
        return self.agents["default"].session_manager.read_messages(session_id)

    async def wait_for(self, session_id: str, event_type: EventType):
        async def first():
            async for event in self.feed.events(session_id):
                if event.type == event_type:
                    return event

        return await asyncio.wait_for(first(), timeout=2)

    def event_types(self, session_id: str) -> list[EventType]:
        return [e.type for e in self.feed._history.get(session_id, [])]

    def reopen(self) -> "Setup":
        self.inbox.close()
        inbox = LocalInbox(base_dir=self.sessions_dir)
        feed = MemoryFeed()
        return Setup(
            llm=self.llm,
            agents=self.agents,
            inbox=inbox,
            feed=feed,
            worker=LocalWorker(self.agents, inbox, feed),
            sessions_dir=self.sessions_dir,
        )


@pytest.fixture
def make_setup(tmp_path):
    opened: list[LocalInbox] = []

    def make(replies, tools=(), **worker_kwargs) -> Setup:
        sessions_dir = tmp_path / "sessions"
        llm = ScriptedLLM(replies)
        agent = Agent(
            llm,
            tools=list(tools),
            prompt="Test agent.",
            context_sources=[],
            workspace_root=tmp_path,
            session_manager=SessionManager(base_dir=sessions_dir),
        )
        agents = {"default": agent}
        inbox = LocalInbox(base_dir=sessions_dir)
        opened.append(inbox)
        feed = MemoryFeed()
        worker = LocalWorker(agents, inbox, feed, **worker_kwargs)
        return Setup(llm, agents, inbox, feed, worker, sessions_dir)

    yield make
    for inbox in opened:
        inbox.close()


async def test_a_message_gets_a_reply(make_setup):
    setup = make_setup(["Hi there."])
    sid = await setup.new_session()
    item_id = await setup.send(sid, "hi")

    await setup.worker.run_until_idle()

    assert [(m.role, m.content) for m in setup.transcript(sid)] == [
        (Role.USER, "hi"),
        (Role.ASSISTANT, "Hi there."),
    ]
    assert not await setup.inbox.has_work(sid)
    assert setup.event_types(sid) == [
        EventType.ITEM_DELIVERED,
        EventType.RUN_STARTED,
        EventType.DELTA,
        EventType.ASSISTANT,
        EventType.RUN_ENDED,
    ]
    delivered = await setup.wait_for(sid, EventType.ITEM_DELIVERED)
    assert delivered.data["item_id"] == item_id
    ended = await setup.wait_for(sid, EventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.COMPLETED
    assert ended.data["usage"]["total_tokens"] == 5
    assert ended.run_id == delivered.run_id


async def test_messages_queued_before_a_run_share_one_run(make_setup):
    setup = make_setup(["Got both."])
    sid = await setup.new_session()
    await setup.send(sid, "first")
    await setup.send(sid, "second")

    await setup.worker.run_until_idle()

    assert len(setup.llm.sent) == 1
    assert [m.content for m in setup.transcript(sid)][:2] == ["first", "second"]


async def test_a_message_sent_mid_run_joins_at_the_next_step(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "Using staging."], tools=[hold])
    sid = await setup.new_session()
    await setup.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    injected_id = await setup.send(sid, "use staging")
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert len(setup.llm.sent) == 2
    assert setup.llm.sent[1][-1].content == "use staging"
    assert [m.role for m in setup.transcript(sid)] == [
        Role.USER,
        Role.ASSISTANT,
        Role.TOOL,
        Role.USER,
        Role.ASSISTANT,
    ]
    delivered = [
        e for e in setup.feed._history[sid] if e.type == EventType.ITEM_DELIVERED
    ]
    assert delivered[-1].data["item_id"] == injected_id
    assert EventType.USER_PARTS not in setup.event_types(sid)
    assert not await setup.inbox.has_work(sid)


async def test_stop_ends_the_run_after_the_running_tool(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "never sent"], tools=[hold])
    sid = await setup.new_session()
    await setup.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    await setup.inbox.request_stop(sid)
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert len(setup.llm.sent) == 1
    assert setup.transcript(sid)[-1].role == Role.TOOL
    ended = await setup.wait_for(sid, EventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.STOPPED
    assert not await setup.inbox.has_work(sid)


async def test_an_agent_error_ends_the_run_and_is_not_retried(make_setup):
    setup = make_setup([RuntimeError("model is down")])
    sid = await setup.new_session()
    await setup.send(sid, "hi")

    await setup.worker.run_until_idle()

    assert len(setup.llm.sent) == 1
    ended = await setup.wait_for(sid, EventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.ERROR
    assert "model is down" in ended.data["error"]
    assert not await setup.inbox.has_work(sid)


async def test_infrastructure_errors_are_retried_then_marked_failed(
    make_setup, monkeypatch
):
    async def no_wait(self, failures):
        pass

    monkeypatch.setattr(local_worker_module, "MAX_TRIES", 3)
    monkeypatch.setattr(LocalWorker, "_back_off", no_wait)
    setup = make_setup([])
    sid = await setup.new_session()
    save_agent_name(setup.agents["default"].session_manager, sid, "unregistered")
    item_id = await setup.send(sid, "hi")

    await setup.worker.run_until_idle()

    [item] = setup.inbox._items[sid]
    assert item.id == item_id
    assert item.status == ItemStatus.FAILED
    assert "unregistered" in item.error
    failed = await setup.wait_for(sid, EventType.ITEM_FAILED)
    assert failed.data["item_ids"] == [item_id]


async def test_a_dead_workers_undelivered_items_run_after_a_restart(make_setup):
    setup = make_setup(["Hi there."])
    sid = await setup.new_session()
    await setup.send(sid, "hi")
    await setup.inbox.claim(sid)

    restarted = setup.reopen()
    await restarted.worker.run_until_idle()

    assert [m.content for m in restarted.transcript(sid)] == ["hi", "Hi there."]


async def test_a_finished_answer_is_not_repeated_after_a_restart(make_setup):
    setup = make_setup(["Hi there."])
    sid = await setup.new_session()
    await setup.send(sid, "hi")
    await setup.worker.run_until_idle()
    await setup.send(sid, "thanks")
    claim = await setup.inbox.claim(sid)
    session = await setup.agents["default"].load_session(sid)
    session.context.add(claim.items[0].to_message())
    session.context.add(Message(role=Role.ASSISTANT, content="You're welcome."))
    await setup.inbox.mark_delivered(claim, claim.items)

    restarted = setup.reopen()
    await restarted.worker.run_until_idle()

    assert len(setup.llm.sent) == 1
    assert restarted.transcript(sid)[-1].content == "You're welcome."
    assert not await restarted.inbox.has_work(sid)


async def test_the_background_worker_answers_new_messages(make_setup):
    setup = make_setup(["One.", "Two."])
    sid = await setup.new_session()

    async with setup.worker:
        await setup.send(sid, "first")
        first_run = await setup.wait_for(sid, EventType.RUN_ENDED)
        await setup.send(sid, "second")
        async for event in setup.feed.events(sid, after=first_run.seq):
            if event.type == EventType.RUN_ENDED:
                break

    assert [m.content for m in setup.transcript(sid)] == [
        "first",
        "One.",
        "second",
        "Two.",
    ]


async def test_sessions_run_in_parallel(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), Call("hold"), "done", "done"], tools=[hold])
    first = await setup.new_session()
    second = await setup.new_session()
    await setup.send(first, "go")
    await setup.send(second, "go")

    running = asyncio.create_task(setup.worker.run_until_idle())
    for _ in range(50):
        if len(setup.llm.sent) == 2:
            break
        await asyncio.sleep(0.01)
    assert set(setup.worker.running) == {first, second}
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)


async def test_max_concurrent_limits_running_sessions(make_setup):
    hold = HoldTool()
    setup = make_setup(
        [Call("hold"), "done", Call("hold"), "done"], tools=[hold], max_concurrent=1
    )
    first = await setup.new_session()
    second = await setup.new_session()
    await setup.send(first, "go")
    await setup.send(second, "go")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    assert len(setup.worker.running) == 1
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert setup.transcript(first)[-1].content == "done"
    assert setup.transcript(second)[-1].content == "done"


async def test_shutdown_stops_runs_and_books_a_carry_on(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "never sent"], tools=[hold])
    sid = await setup.new_session()

    async with setup.worker:
        await setup.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=2)
        asyncio.get_running_loop().call_later(0.05, hold.release.set)

    assert len(setup.llm.sent) == 1
    ended = await setup.wait_for(sid, EventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.STOPPED
    [carry_on] = await setup.inbox.pending(sid)
    assert carry_on.kind == InboxKind.WAKE
    assert carry_on.content == CARRY_ON


async def test_shutdown_cancels_runs_past_the_timeout(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold")], tools=[hold], shutdown_timeout=0.05)
    sid = await setup.new_session()

    async with setup.worker:
        await setup.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=2)

    statuses = [i.status for i in setup.inbox._items[sid]]
    assert ItemStatus.DELIVERED in statuses
    assert [i.content for i in await setup.inbox.pending(sid)] == [CARRY_ON]
    assert await setup.inbox.has_work(sid)


async def test_a_carry_on_runs_on_the_next_start(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "Carried on."], tools=[hold])
    sid = await setup.new_session()
    async with setup.worker:
        await setup.send(sid, "deploy")
        await asyncio.wait_for(hold.started.wait(), timeout=2)
        asyncio.get_running_loop().call_later(0.05, hold.release.set)

    restarted = setup.reopen()
    await restarted.worker.run_until_idle()

    last_two = restarted.transcript(sid)[-2:]
    assert last_two[0].content == f"<reminder>\n{CARRY_ON}\n</reminder>"
    assert last_two[1].content == "Carried on."
