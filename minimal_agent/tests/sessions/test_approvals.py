"""Approvals in a session a worker runs: a call that needs permission waits,
unrun, and the user's decision runs it or refuses it."""

from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel

from minimal_agent import Agent, SessionManager
from minimal_agent.events import RunEndStatus
from minimal_agent.llm.types import Role
from minimal_agent.sessions import (
    ApprovalNotFoundError,
    Decision,
    InboxItem,
    InboxKind,
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    SessionClient,
    SessionEventType,
)
from minimal_agent.tools import PENDING_APPROVAL, PermissionRequest
from minimal_agent.tools.base import BaseTool
from minimal_agent.tools.context import ToolContext

from .helpers import Call, ScriptedLLM


class DeleteInput(BaseModel):
    path: str


class Delete(BaseTool[DeleteInput, str]):
    name = "delete"
    input_schema = DeleteInput

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.sessions: list[str | None] = []

    async def invoke(self, args: DeleteInput, ctx: ToolContext) -> str:
        self.deleted.append(args.path)
        self.sessions.append(ctx.session.id)
        return f"deleted {args.path}"

    def needs_permission(self, args: DeleteInput) -> bool:
        return True

    def permission_description(self, args: DeleteInput) -> str:
        return f"Delete {args.path}"


class LookInput(BaseModel):
    path: str


class Look(BaseTool[LookInput, str]):
    name = "look"
    input_schema = LookInput

    async def invoke(self, args: LookInput, ctx: ToolContext) -> str:
        return f"{args.path} is there"


def delete(path: str) -> Call:
    return Call("delete", {"path": path})


@dataclass
class Setup:
    llm: ScriptedLLM
    tool: Delete
    inbox: LocalInbox
    client: SessionClient
    worker: LocalWorker
    feed: MemoryFeed

    def of_type(self, session_id: str, event_type: SessionEventType) -> list[dict]:
        events = self.feed._history.get(session_id, [])
        return [e.data for e in events if e.type == event_type]

    def last_status(self, session_id: str) -> RunEndStatus:
        return self.of_type(session_id, SessionEventType.RUN_ENDED)[-1]["status"]


@pytest.fixture
def make_setup(tmp_path: Path):
    inboxes: list[LocalInbox] = []

    def make(replies) -> Setup:
        llm = ScriptedLLM(replies)
        tool = Delete()
        inbox = LocalInbox(base_dir=tmp_path / "sessions")
        inboxes.append(inbox)
        agent = Agent(
            llm,
            tools=[tool, Look()],
            prompt="Test agent.",
            context_sources=[],
            workspace_root=tmp_path,
            session_manager=SessionManager(base_dir=tmp_path / "sessions"),
        )
        feed = MemoryFeed()
        agents = {"default": agent}
        return Setup(
            llm,
            tool,
            inbox,
            SessionClient(agents, inbox, feed),
            LocalWorker(agents, inbox, feed),
            feed,
        )

    yield make
    for inbox in inboxes:
        inbox.close()


async def start(setup: Setup, message: str = "clean up") -> str:
    sid = await setup.client.create()
    await setup.client.send(sid, message)
    await setup.worker.run_until_idle()
    return sid


async def test_a_call_that_needs_permission_waits_unrun(make_setup):
    setup = make_setup([delete("build/")])

    sid = await start(setup)

    assert setup.tool.deleted == []
    transcript = await setup.client.transcript(sid)
    assert transcript[-1].content == PENDING_APPROVAL
    call = transcript[-2].tool_calls[0]
    assert await setup.client.awaiting_approval(sid) == [
        PermissionRequest(call, "Delete build/")
    ]
    assert setup.of_type(sid, SessionEventType.APPROVAL_REQUESTED) == [
        {"tool_call_id": call.id, "description": "Delete build/"}
    ]
    assert setup.last_status(sid) == RunEndStatus.SUSPENDED
    state = await setup.client.state(sid)
    assert [r.tool_call.id for r in state.awaiting_approval] == [call.id]


async def test_approving_runs_the_call_and_the_agent_carries_on(make_setup):
    setup = make_setup([delete("build/"), "Done."])
    sid = await start(setup)
    [request] = await setup.client.awaiting_approval(sid)

    await setup.client.approve(sid, request.tool_call.id)
    await setup.worker.run_until_idle()

    assert setup.tool.deleted == ["build/"]
    assert setup.tool.sessions == [sid]
    transcript = await setup.client.transcript(sid)
    assert [(m.role, m.content) for m in transcript[-2:]] == [
        (
            Role.USER,
            f'<approval tool_call_id="{request.tool_call.id}">\n'
            'The user approved "Delete build/". Result:\ndeleted build/\n'
            "</approval>",
        ),
        (Role.ASSISTANT, "Done."),
    ]
    assert await setup.client.awaiting_approval(sid) == []
    assert setup.last_status(sid) == RunEndStatus.COMPLETED


async def test_denying_tells_the_agent_without_running_the_call(make_setup):
    setup = make_setup([delete("build/"), "Leaving it."])
    sid = await start(setup)
    [request] = await setup.client.awaiting_approval(sid)

    await setup.client.deny(sid, request.tool_call.id)
    await setup.worker.run_until_idle()

    assert setup.tool.deleted == []
    transcript = await setup.client.transcript(sid)
    assert transcript[-2].content == (
        f'<approval tool_call_id="{request.tool_call.id}">\n'
        "The user denied \"Delete build/\". Don't work around it. If you're not "
        "sure what they want, ask.\n"
        "</approval>"
    )
    assert transcript[-1].content == "Leaving it."


async def test_a_decision_is_queued_then_applied(make_setup):
    setup = make_setup([delete("build/"), "Done."])
    sid = await start(setup)
    [request] = await setup.client.awaiting_approval(sid)

    item_id = await setup.client.approve(sid, request.tool_call.id)

    [pending] = await setup.client.pending(sid)
    assert (pending.id, pending.kind, pending.decision) == (
        item_id,
        InboxKind.APPROVAL,
        Decision(tool_call_id=request.tool_call.id, allowed=True),
    )
    assert await setup.client.awaiting_approval(sid) == []
    queued = setup.of_type(sid, SessionEventType.ITEM_QUEUED)[-1]
    assert queued["decision"] == {"tool_call_id": request.tool_call.id, "allowed": True}


async def test_a_call_can_be_decided_once(make_setup):
    setup = make_setup([delete("build/"), "Done."])
    sid = await start(setup)
    [request] = await setup.client.awaiting_approval(sid)
    await setup.client.approve(sid, request.tool_call.id)

    with pytest.raises(ApprovalNotFoundError):
        await setup.client.deny(sid, request.tool_call.id)
    await setup.worker.run_until_idle()
    with pytest.raises(ApprovalNotFoundError):
        await setup.client.approve(sid, request.tool_call.id)

    assert setup.tool.deleted == ["build/"]


async def test_an_unknown_call_cant_be_decided(make_setup):
    setup = make_setup([Call("look", {"path": "build/"}), "It's there."])
    sid = await start(setup)
    [call] = (await setup.client.transcript(sid))[-3].tool_calls

    with pytest.raises(ApprovalNotFoundError):
        await setup.client.approve(sid, "call_nope")
    with pytest.raises(ApprovalNotFoundError):
        await setup.client.approve(sid, call.id)


async def test_a_decision_for_a_call_already_answered_runs_nothing(make_setup):
    setup = make_setup([delete("build/"), "Done."])
    sid = await start(setup)
    [request] = await setup.client.awaiting_approval(sid)
    decision = Decision(tool_call_id=request.tool_call.id, allowed=True)
    for key in ("first", "second"):
        await setup.inbox.put(
            InboxItem(
                session_id=sid,
                kind=InboxKind.APPROVAL,
                content="",
                decision=decision,
                dedupe_key=key,
            )
        )

    await setup.worker.run_until_idle()

    assert setup.tool.deleted == ["build/"]
    transcript = await setup.client.transcript(sid)
    assert (
        sum(
            m.content.startswith("<approval") for m in transcript if m.role == Role.USER
        )
        == 1
    )


async def test_two_waiting_calls_decided_together_take_one_run(make_setup):
    setup = make_setup([[delete("build/"), delete("dist/")], "Both handled."])
    sid = await start(setup)
    first, second = await setup.client.awaiting_approval(sid)

    await setup.client.approve(sid, first.tool_call.id)
    await setup.client.deny(sid, second.tool_call.id)
    await setup.worker.run_until_idle()

    assert setup.tool.deleted == ["build/"]
    assert len(setup.llm.sent) == 2
    transcript = await setup.client.transcript(sid)
    assert [m.content.split("\n")[1] for m in transcript[-3:-1]] == [
        'The user approved "Delete build/". Result:',
        "The user denied \"Delete dist/\". Don't work around it. If you're not "
        "sure what they want, ask.",
    ]


async def test_other_calls_in_the_batch_still_run(make_setup):
    setup = make_setup([[Call("look", {"path": "build/"}), delete("build/")]])

    sid = await start(setup)

    transcript = await setup.client.transcript(sid)
    assert [m.content for m in transcript[-2:]] == ["build/ is there", PENDING_APPROVAL]
    assert setup.last_status(sid) == RunEndStatus.SUSPENDED


async def test_a_message_while_waiting_is_answered_and_the_call_keeps_waiting(
    make_setup,
):
    setup = make_setup([delete("build/"), "I'm waiting for your OK.", "Done."])
    sid = await start(setup)

    await setup.client.send(sid, "what's happening?")
    await setup.worker.run_until_idle()

    assert (await setup.client.transcript(sid))[
        -1
    ].content == "I'm waiting for your OK."
    [request] = await setup.client.awaiting_approval(sid)
    await setup.client.approve(sid, request.tool_call.id)
    await setup.worker.run_until_idle()
    assert setup.tool.deleted == ["build/"]


async def test_stop_leaves_the_call_waiting(make_setup):
    setup = make_setup([delete("build/")])
    sid = await start(setup)

    await setup.client.stop(sid)

    assert len(await setup.client.awaiting_approval(sid)) == 1
