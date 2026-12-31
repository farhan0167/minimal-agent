import asyncio
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from minimal_agent import Agent, SessionManager
from minimal_agent.agent import INTERRUPTED_RESPONSE_MARKER
from minimal_agent.events import RunEndStatus
from minimal_agent.llm.types import GenerateResponse, Role, StreamChunk, Usage
from minimal_agent.sessions import (
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    PendingItem,
    SessionBusyError,
    SessionClient,
    SessionEvent,
    SessionEventType,
    SessionNotFoundError,
    UnknownAgentError,
)
from minimal_agent.sessions.items import utc_now
from minimal_agent.shell import JobStatus, LocalShell

from .helpers import Call, HoldTool, ScriptedLLM, SlowLLM


@dataclass
class Setup:
    llm: ScriptedLLM | SlowLLM
    client: SessionClient
    worker: LocalWorker
    feed: MemoryFeed

    async def wait_for(
        self, session_id: str, event_type: SessionEventType, after: int = 0
    ) -> SessionEvent:
        async def first() -> SessionEvent:
            async for event in self.client.watch(session_id, after=after):
                if event.type == event_type:
                    return event

        return await asyncio.wait_for(first(), timeout=2)

    def events(self, session_id: str) -> list[SessionEvent]:
        return list(self.feed._history.get(session_id, []))


def build(
    tmp_path: Path, agents: dict[str, Agent]
) -> tuple[SessionClient, LocalWorker]:
    inbox = LocalInbox(base_dir=tmp_path / "sessions")
    feed = MemoryFeed()
    return SessionClient(agents, inbox, feed), LocalWorker(agents, inbox, feed)


def make_agent(tmp_path: Path, llm, tools=()) -> Agent:
    return Agent(
        llm,
        tools=list(tools),
        prompt="Test agent.",
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )


@pytest.fixture
def make_setup(tmp_path):
    inboxes: list[LocalInbox] = []

    def make(replies=(), tools=(), llm=None) -> Setup:
        llm = llm or ScriptedLLM(replies)
        client, worker = build(tmp_path, {"default": make_agent(tmp_path, llm, tools)})
        inboxes.append(client.inbox)
        return Setup(llm, client, worker, client.feed)

    yield make
    for inbox in inboxes:
        inbox.close()


class StubLLM:
    model, backend = "stub-model", "openai"

    def __init__(self, text: str):
        self.text = text

    async def generate(self, **kwargs):
        return GenerateResponse(
            text=self.text,
            usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )

    async def stream(self, **kwargs):
        yield StreamChunk(text=self.text)
        yield StreamChunk(
            finish_reason="stop",
            usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )


async def test_the_design_docs_test_worker_example(tmp_path: Path):
    manager = SessionManager(base_dir=tmp_path)
    agent = Agent(
        StubLLM("Hi there."),
        tools=[],
        prompt="Test agent.",
        session_manager=manager,
    )
    agents = {"default": agent}
    inbox = LocalInbox(base_dir=tmp_path)
    feed = MemoryFeed()
    client = SessionClient(agents, inbox, feed)
    worker = LocalWorker(agents, inbox, feed)

    sid = await client.create("default")
    await client.send(sid, "hi")
    await worker.run_until_idle()

    messages = await client.transcript(sid)
    assert messages[-1].content == "Hi there."
    inbox.close()


async def test_hello_send_a_message_and_read_the_reply(make_setup):
    setup = make_setup(["Two open PRs."])
    replies = []

    async with setup.worker:
        sid = await setup.client.create("default")
        await setup.client.send(sid, "Summarize the open PRs")
        async for event in setup.client.watch(sid):
            if event.type == SessionEventType.ASSISTANT:
                replies.append(event.data["message"]["content"])
            if event.type == SessionEventType.RUN_ENDED:
                break

    assert replies == ["Two open PRs."]


async def test_fan_out_one_session_each(make_setup):
    setup = make_setup([f"Label {n}" for n in range(5)])
    sessions = {}
    for number in range(5):
        sid = await setup.client.create("default")
        await setup.client.send(sid, f"Triage issue #{number}")
        sessions[number] = sid

    await setup.worker.run_until_idle()

    answers = [
        (await setup.client.transcript(sid))[-1].content for sid in sessions.values()
    ]
    assert sorted(answers) == [f"Label {n}" for n in range(5)]


async def test_create_without_a_name_uses_the_only_agent(make_setup):
    setup = make_setup(["ok"])

    sid = await setup.client.create()

    assert await setup.client.transcript(sid) == []


async def test_create_renders_the_prompt_with_the_sessions_variables(tmp_path):
    llm = ScriptedLLM(["hi", "hello"])
    agent = Agent(
        llm,
        tools=[],
        prompt="You serve {{ company }}.",
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    client, worker = build(tmp_path, {"default": agent})

    acme = await client.create(variables={"company": "Acme"})
    globex = await client.create(variables={"company": "Globex"})
    await client.send(acme, "hi")
    await client.send(globex, "hi")
    await worker.run_until_idle()

    assert sorted(sent[0].content for sent in llm.sent) == [
        "You serve Acme.",
        "You serve Globex.",
    ]
    client.inbox.close()


async def test_create_refuses_a_built_in_name(make_setup):
    setup = make_setup()

    with pytest.raises(ValueError, match="'git_status' is a built-in"):
        await setup.client.create(variables={"git_status": "clean"})


async def test_create_needs_a_name_when_several_agents_are_registered(tmp_path):
    llm = ScriptedLLM([])
    agents = {"a": make_agent(tmp_path, llm), "b": make_agent(tmp_path, llm)}
    client, _ = build(tmp_path, agents)

    with pytest.raises(UnknownAgentError, match="specify one of"):
        await client.create()
    with pytest.raises(UnknownAgentError, match="Unknown agent"):
        await client.create("c")
    client.inbox.close()


async def test_send_announces_the_queued_item(make_setup):
    setup = make_setup([])
    sid = await setup.client.create()

    item_id = await setup.client.send(sid, "hi")

    queued = await setup.wait_for(sid, SessionEventType.ITEM_QUEUED)
    assert queued.data == {
        "item_id": item_id,
        "kind": "user",
        "content": "hi",
        "run_at": None,
        "slot": None,
        "event": None,
        "event_key": None,
        "decision": None,
    }
    assert queued.run_id is None


async def test_a_repeated_dedupe_key_is_queued_once(make_setup):
    setup = make_setup([])
    sid = await setup.client.create()

    first = await setup.client.send(sid, "hi", dedupe_key="slack:C1:1")
    second = await setup.client.send(sid, "hi", dedupe_key="slack:C1:1")

    assert first == second
    assert len(await setup.client.pending(sid)) == 1
    queued = [e for e in setup.events(sid) if e.type == SessionEventType.ITEM_QUEUED]
    assert len(queued) == 1


async def test_notify_waits_for_the_current_run_and_is_tagged(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "Deployed.", "Saw the CI result."], tools=[hold])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    await setup.client.notify(sid, "CI passed for a1b2c3")
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert len(setup.llm.sent) == 3
    assert setup.llm.sent[1][-1].role == Role.TOOL
    assert setup.llm.sent[2][-1].content == (
        "<notification>\nCI passed for a1b2c3\n</notification>"
    )
    runs = [e for e in setup.events(sid) if e.type == SessionEventType.RUN_STARTED]
    assert len(runs) == 2


async def test_a_reminder_waits_until_it_is_due(make_setup):
    setup = make_setup([])
    sid = await setup.client.create()
    at = utc_now() + timedelta(days=3)

    item_id = await setup.client.remind(sid, "Ask if the refund arrived.", at=at)
    await setup.worker.run_until_idle()

    [pending] = await setup.client.pending(sid)
    assert isinstance(pending, PendingItem)
    assert pending.id == item_id
    assert pending.kind == "reminder"
    assert pending.run_at == at
    assert setup.llm.sent == []


async def test_a_due_reminder_reaches_the_agent_tagged(make_setup):
    setup = make_setup(["I'll ask now."])
    sid = await setup.client.create()

    await setup.client.remind(sid, "Ask if the refund arrived.", at=utc_now())
    await setup.worker.run_until_idle()

    assert setup.llm.sent[0][-1].content == (
        "<reminder>\nAsk if the refund arrived.\n</reminder>"
    )


async def test_remind_needs_a_timezone_aware_time(make_setup):
    setup = make_setup([])
    sid = await setup.client.create()

    with pytest.raises(ValueError, match="timezone-aware"):
        await setup.client.remind(sid, "later", at=utc_now().replace(tzinfo=None))


async def test_cancel_takes_back_a_queued_message(make_setup):
    setup = make_setup([])
    sid = await setup.client.create()
    item_id = await setup.client.send(sid, "never mind")

    assert await setup.client.cancel(item_id)
    assert not await setup.client.cancel(item_id)

    assert await setup.client.pending(sid) == []
    cancelled = await setup.wait_for(sid, SessionEventType.ITEM_CANCELLED)
    assert cancelled.data == {"item_id": item_id}


async def test_stop_ends_the_run_and_keeps_reminders(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "never sent"], tools=[hold])
    sid = await setup.client.create()
    reminder_id = await setup.client.remind(
        sid, "Follow up.", at=utc_now() + timedelta(days=3)
    )
    await setup.client.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    await setup.client.stop(sid)
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    ended = await setup.wait_for(sid, SessionEventType.RUN_ENDED)
    assert ended.data["status"] == RunEndStatus.STOPPED
    assert [p.id for p in await setup.client.pending(sid)] == [reminder_id]


async def test_stop_while_the_model_writes_saves_what_it_wrote(make_setup):
    llm = SlowLLM("Half an ans", "wer.")
    setup = make_setup(llm=llm)
    client = setup.client
    sid = await client.create()
    await client.send(sid, "explain")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await setup.wait_for(sid, SessionEventType.DELTA)
    await client.stop(sid)
    llm.release.set()
    await asyncio.wait_for(running, timeout=2)

    cut_off = f"Half an ans\n\n{INTERRUPTED_RESPONSE_MARKER}"
    transcript = await client.transcript(sid)
    assert [(m.role, m.content) for m in transcript] == [
        (Role.USER, "explain"),
        (Role.ASSISTANT, cut_off),
    ]
    events = setup.events(sid)
    assistant = next(e for e in events if e.type == SessionEventType.ASSISTANT)
    assert assistant.data["message"]["content"] == cut_off
    assert events[-1].type == SessionEventType.RUN_ENDED
    assert events[-1].data["status"] == RunEndStatus.STOPPED
    assert llm.calls == 1


async def test_send_sets_thinking_for_the_run_it_starts(make_setup):
    setup = make_setup(["Hello.", "Noted."])
    sid = await setup.client.create()
    await setup.client.send(sid, "hi", reasoning=False, effort="low")
    await setup.worker.run_until_idle()
    await setup.client.notify(sid, "CI passed")
    await setup.worker.run_until_idle()

    assert setup.llm.thinking == [(False, "low"), (True, None)]


async def test_state_reads_the_session_at_one_moment(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "Done."], tools=[hold])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    item_id = await setup.client.send(sid, "and tell me when done")
    during = await setup.client.state(sid)
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)
    after = await setup.client.state(sid)

    assert during.running
    assert [p.id for p in during.pending] == [item_id]
    queued = next(e for e in setup.events(sid) if e.data.get("item_id") == item_id)
    assert during.seq == queued.seq
    assert [m.role for m in during.transcript] == [Role.USER, Role.ASSISTANT]
    assert during.transcript[-1].tool_calls
    assert not after.running
    assert after.pending == []
    assert after.transcript[-1].content == "Done."
    assert after.seq == setup.events(sid)[-1].seq


async def test_delete_refuses_a_running_session(make_setup):
    hold = HoldTool()
    setup = make_setup([Call("hold"), "Done."], tools=[hold])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy")

    running = asyncio.create_task(setup.worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    with pytest.raises(SessionBusyError):
        await setup.client.delete(sid)
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert (await setup.client.transcript(sid))[-1].content == "Done."


async def test_delete_removes_the_transcript_and_the_queue(make_setup, tmp_path):
    setup = make_setup([])
    sid = await setup.client.create()
    await setup.client.remind(sid, "Follow up.", at=utc_now() + timedelta(days=3))

    await setup.client.delete(sid)

    assert not (tmp_path / "sessions" / sid).exists()
    assert await setup.client.inbox.pending(sid) == []
    with pytest.raises(SessionNotFoundError):
        await setup.client.transcript(sid)


async def test_delete_closes_the_sessions_shell(tmp_path):
    agent = Agent(
        ScriptedLLM([]),
        tools=[],
        prompt="Test agent.",
        shell=LocalShell(tmp_path),
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    client, _ = build(tmp_path, {"default": agent})
    sid = await client.create()
    shell = agent.workspace(sid).shell
    job = await shell.start("sleep 30")

    await client.delete(sid)
    client.inbox.close()

    assert (await shell.job(job.id, lines=0)).status == JobStatus.STOPPED


async def test_transcript_is_the_saved_conversation(make_setup):
    setup = make_setup(["Hello."])
    sid = await setup.client.create()
    await setup.client.send(sid, "hi")
    await setup.worker.run_until_idle()

    transcript = await setup.client.transcript(sid)

    assert [(m.role, m.content) for m in transcript] == [
        (Role.USER, "hi"),
        (Role.ASSISTANT, "Hello."),
    ]


async def test_an_unknown_session_id_raises(make_setup):
    setup = make_setup([])
    client = setup.client
    calls = [
        client.send("nope", "hi"),
        client.notify("nope", "CI passed"),
        client.remind("nope", "later", at=utc_now()),
        client.stop("nope"),
        client.pending("nope"),
        client.transcript("nope"),
        client.state("nope"),
        client.delete("nope"),
    ]

    for call in calls:
        with pytest.raises(SessionNotFoundError):
            await call
    with pytest.raises(SessionNotFoundError):
        await anext(client.watch("nope"))
    assert await client.inbox.pending("nope") == []
