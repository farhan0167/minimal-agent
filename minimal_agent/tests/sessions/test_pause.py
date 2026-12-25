"""Pausing a session a worker runs, with sleep or ask_user: the run
suspends, and a wake-up or the user's reply starts the next one."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from minimal_agent import Agent, SessionManager
from minimal_agent.events import RunEndStatus
from minimal_agent.llm.types import Role
from minimal_agent.sessions import (
    InboxKind,
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    SessionClient,
    SessionEvent,
    SessionEventType,
    WakeupSlot,
    local_inbox,
)
from minimal_agent.sessions.items import utc_now
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.builtin import AskUser, CancelSleep, Sleep
from minimal_agent.tools.builtin.sleep.schema import CancelSleepInput
from minimal_agent.tools.context import ToolContext

from .helpers import Call, HoldTool, ScriptedLLM


def sleep(seconds: int, note: str) -> Call:
    return Call("sleep", {"until": None, "seconds": seconds, "note": note})


def ask(question: str, wait_seconds: int | None = None, if_no_reply=None) -> Call:
    return Call(
        "ask_user",
        {
            "question": question,
            "options": ["staging", "prod"],
            "wait_until": None,
            "wait_seconds": wait_seconds,
            "if_no_reply": if_no_reply,
        },
    )


class PressStop(BaseTool[CancelSleepInput, str]):
    """Asks the worker to stop the run, as the Stop button does, but leaves
    the booked wake-up alone."""

    name = "press_stop"
    input_schema = CancelSleepInput

    def __init__(self, inbox: LocalInbox) -> None:
        self.inbox = inbox

    async def invoke(self, args: CancelSleepInput, ctx: ToolContext) -> str:
        self.inbox.stops.request(ctx.session.id)
        return "pressed"


@dataclass
class Setup:
    llm: ScriptedLLM
    inbox: LocalInbox
    client: SessionClient
    worker: LocalWorker
    feed: MemoryFeed

    def events(self, session_id: str) -> list[SessionEvent]:
        return list(self.feed._history.get(session_id, []))

    def of_type(self, session_id: str, event_type: SessionEventType) -> list[dict]:
        return [e.data for e in self.events(session_id) if e.type == event_type]

    def last_status(self, session_id: str) -> RunEndStatus:
        return self.of_type(session_id, SessionEventType.RUN_ENDED)[-1]["status"]

    def last_prompt(self) -> str:
        return self.llm.sent[-1][-1].content


@pytest.fixture
def make_setup(tmp_path: Path):
    inboxes: list[LocalInbox] = []

    def make(replies, extra_tools=()) -> Setup:
        llm = ScriptedLLM(replies)
        inbox = LocalInbox(base_dir=tmp_path / "sessions")
        inboxes.append(inbox)
        tools = [Sleep(), CancelSleep(), AskUser(), PressStop(inbox), *extra_tools]
        agent = Agent(
            llm,
            tools=tools,
            prompt="Test agent.",
            context_sources=[],
            workspace_root=tmp_path,
            session_manager=SessionManager(base_dir=tmp_path / "sessions"),
        )
        feed = MemoryFeed()
        agents = {"default": agent}
        return Setup(
            llm,
            inbox,
            SessionClient(agents, inbox, feed),
            LocalWorker(agents, inbox, feed),
            feed,
        )

    yield make
    for inbox in inboxes:
        inbox.close()


def time_passes(monkeypatch, delta: timedelta) -> None:
    later = utc_now() + delta
    monkeypatch.setattr(local_inbox, "utc_now", lambda: later)


async def test_sleep_suspends_the_run_and_books_a_wakeup(make_setup):
    setup = make_setup([sleep(600, "check deploy #42")])
    sid = await setup.client.create()
    earliest = utc_now() + timedelta(seconds=600)

    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    [wakeup] = await setup.client.pending(sid)
    assert (wakeup.kind, wakeup.slot, wakeup.content) == (
        InboxKind.REMINDER,
        WakeupSlot.SLEEP,
        "check deploy #42",
    )
    assert earliest <= wakeup.run_at <= utc_now() + timedelta(seconds=600)
    assert setup.last_status(sid) == RunEndStatus.SUSPENDED
    queued = setup.of_type(sid, SessionEventType.ITEM_QUEUED)[-1]
    assert (queued["item_id"], queued["slot"]) == (wakeup.id, "sleep")
    assert len(setup.llm.sent) == 1


async def test_the_agent_is_told_the_time_each_run(make_setup):
    setup = make_setup(["Hi."])
    sid = await setup.client.create()

    await setup.client.send(sid, "hello")
    await setup.worker.run_until_idle()

    assert '<context name="wakeup">\nNow: ' in setup.last_prompt()


async def test_the_wakeup_runs_the_agent_with_its_note(make_setup, monkeypatch):
    setup = make_setup([sleep(600, "check deploy #42"), "Deploy #42 is live."])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    time_passes(monkeypatch, timedelta(minutes=11))
    await setup.worker.run_until_idle()

    transcript = await setup.client.transcript(sid)
    assert [(m.role, m.content) for m in transcript[-2:]] == [
        (Role.USER, "<reminder>\ncheck deploy #42\n</reminder>"),
        (Role.ASSISTANT, "Deploy #42 is live."),
    ]
    assert "You have a wake-up booked" not in setup.last_prompt()
    assert await setup.client.pending(sid) == []
    assert setup.last_status(sid) == RunEndStatus.COMPLETED


async def test_the_wakeup_waits_until_it_is_due(make_setup, monkeypatch):
    setup = make_setup([sleep(600, "check deploy #42")])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    time_passes(monkeypatch, timedelta(minutes=9))
    await setup.worker.run_until_idle()

    assert len(setup.llm.sent) == 1
    assert len(await setup.client.pending(sid)) == 1


async def test_a_message_keeps_the_wakeup_and_the_agent_is_told(make_setup):
    setup = make_setup([sleep(600, "check deploy #42"), "Still waiting on it."])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()
    [wakeup] = await setup.client.pending(sid)

    await setup.client.send(sid, "any news?")
    await setup.worker.run_until_idle()

    assert [i.id for i in await setup.client.pending(sid)] == [wakeup.id]
    assert (
        f"You have a wake-up booked for {wakeup.run_at:%Y-%m-%d %H:%M:%S} UTC: "
        '"check deploy #42". Call cancel_sleep if you no longer need it.'
    ) in setup.last_prompt()


async def test_sleeping_again_moves_the_wakeup(make_setup):
    setup = make_setup([sleep(600, "first"), sleep(1200, "second")])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()
    [first] = await setup.client.pending(sid)

    await setup.client.send(sid, "wait longer")
    await setup.worker.run_until_idle()

    [second] = await setup.client.pending(sid)
    assert second.id != first.id
    assert second.content == "second"


async def test_cancel_sleep_cancels_the_wakeup(make_setup):
    setup = make_setup([sleep(600, "check"), Call("cancel_sleep"), "Cancelled it."])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    await setup.client.send(sid, "never mind")
    await setup.worker.run_until_idle()

    assert await setup.client.pending(sid) == []


async def test_stop_cancels_a_booked_wakeup(make_setup):
    setup = make_setup([sleep(600, "check deploy #42")])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()
    [wakeup] = await setup.client.pending(sid)

    await setup.client.stop(sid)

    assert await setup.client.pending(sid) == []
    assert setup.of_type(sid, SessionEventType.ITEM_CANCELLED) == [
        {"item_id": wakeup.id}
    ]


async def test_stop_in_the_batch_that_sleeps_cancels_the_wakeup(make_setup):
    setup = make_setup([[sleep(600, "check"), Call("press_stop")]])
    sid = await setup.client.create()

    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    assert setup.last_status(sid) == RunEndStatus.STOPPED
    assert await setup.client.pending(sid) == []


async def test_shutting_down_keeps_the_wakeup(make_setup):
    hold = HoldTool()
    setup = make_setup([[sleep(600, "check deploy #42"), Call("hold")]], [hold])
    sid = await setup.client.create()

    async with setup.worker:
        await setup.client.send(sid, "deploy it")
        await asyncio.wait_for(hold.started.wait(), timeout=2)
        asyncio.get_running_loop().call_later(0.05, hold.release.set)

    pending = await setup.client.pending(sid)
    assert [(i.slot, i.content) for i in pending if i.slot] == [
        (WakeupSlot.SLEEP, "check deploy #42")
    ]
    assert setup.last_status(sid) == RunEndStatus.STOPPED


async def test_a_wakeup_survives_a_restart(make_setup, monkeypatch):
    setup = make_setup([sleep(600, "check deploy #42")])
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()
    setup.inbox.close()

    restarted = make_setup(["Deploy #42 is live."])
    time_passes(monkeypatch, timedelta(minutes=11))
    await restarted.worker.run_until_idle()

    transcript = await restarted.client.transcript(sid)
    assert transcript[-1].content == "Deploy #42 is live."


async def test_ask_user_waits_for_the_reply(make_setup):
    setup = make_setup([ask("Deploy to staging or prod?"), "Deploying to staging."])
    sid = await setup.client.create()

    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    assert setup.last_status(sid) == RunEndStatus.SUSPENDED
    assert await setup.client.pending(sid) == []
    assert len(setup.llm.sent) == 1

    await setup.client.send(sid, "staging")
    await setup.worker.run_until_idle()

    transcript = await setup.client.transcript(sid)
    assert [(m.role, m.content) for m in transcript[-3:]] == [
        (Role.TOOL, "Asked. The reply comes as the user's next message."),
        (Role.USER, "staging"),
        (Role.ASSISTANT, "Deploying to staging."),
    ]


async def test_no_reply_in_time_wakes_the_agent(make_setup, monkeypatch):
    setup = make_setup(
        [
            ask("Deploy to staging or prod?", 600, "deploy to staging"),
            "Went with staging.",
        ]
    )
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy it")
    await setup.worker.run_until_idle()

    [timeout] = await setup.client.pending(sid)
    assert (timeout.kind, timeout.slot) == (
        InboxKind.REMINDER,
        WakeupSlot.REPLY_TIMEOUT,
    )

    time_passes(monkeypatch, timedelta(minutes=11))
    await setup.worker.run_until_idle()

    transcript = await setup.client.transcript(sid)
    assert [(m.role, m.content) for m in transcript[-2:]] == [
        (
            Role.USER,
            "<reminder>\nNo reply to your question: Deploy to staging or prod?\n"
            "You planned: deploy to staging\n</reminder>",
        ),
        (Role.ASSISTANT, "Went with staging."),
    ]


async def test_a_reply_cancels_the_timeout_but_keeps_a_sleep(make_setup):
    setup = make_setup(
        [
            sleep(3600, "check the deploy"),
            ask("Deploy to staging or prod?", 600, "deploy to staging"),
            "Staging it is.",
        ]
    )
    sid = await setup.client.create()
    await setup.client.send(sid, "deploy, then check on it")
    await setup.worker.run_until_idle()
    await setup.client.send(sid, "deploy where?")
    await setup.worker.run_until_idle()
    assert {i.slot for i in await setup.client.pending(sid)} == {
        WakeupSlot.SLEEP,
        WakeupSlot.REPLY_TIMEOUT,
    }

    await setup.client.send(sid, "staging")
    await setup.worker.run_until_idle()

    [left] = await setup.client.pending(sid)
    assert (left.slot, left.content) == (WakeupSlot.SLEEP, "check the deploy")


async def test_stop_cancels_the_reply_timeout_too(make_setup):
    setup = make_setup([sleep(3600, "check"), ask("Where?", 600, "staging")])
    sid = await setup.client.create()
    await setup.client.send(sid, "go")
    await setup.worker.run_until_idle()
    await setup.client.send(sid, "and?")
    await setup.worker.run_until_idle()

    await setup.client.stop(sid)

    assert await setup.client.pending(sid) == []
