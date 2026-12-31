"""SessionClient: how your code uses agents that a worker runs."""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime

from ..agent import Agent
from ..config import Backend
from ..llm import BackendUnavailableError, LLMRegistry
from ..llm.types import ContentPart, Message, ReasoningEffort
from ..prompt import Value
from ..tools import PermissionRequest
from .approvals import ApprovalNotFoundError, awaiting_approval
from .feed import SessionEvent, SessionFeed, publish_cancelled, publish_queued
from .inbox import Inbox
from .items import Decision, InboxItem, InboxKind, PendingItem
from .owners import create_session, find_owner, named_agents
from .wakeup import InboxWakeup


class SessionBusyError(RuntimeError):
    """The session's agent is running."""


@dataclass
class SessionState:
    """One session at one moment. Pass seq to watch(after=) to see what
    happens next."""

    transcript: list[Message]
    pending: list[PendingItem]
    awaiting_approval: list[PermissionRequest]
    running: bool
    seq: int


class SessionClient:
    """No server: your code calls this, and a worker in this process or
    another runs the agents. Methods that act on a session take its id, the
    same id the HTTP routes and agent.load_session() use, and raise
    SessionNotFoundError for an id no registered agent owns.

    Pass the inbox and feed the worker uses, or a Postgres URL as database
    to talk to the workers of App(database=...) from another process, and
    open it with `async with`:

        async with SessionClient(agent, database=url) as client:
            session_id = await client.create()

    Pass the agents as App has them: one Agent, or a dict by name.

    database needs the postgres extra, and points the agents' sessions at
    it.

    llms, when given, is what send() checks a chosen backend against: pass
    the worker's, so a backend it can't build is refused when it is sent.
    """

    def __init__(
        self,
        agents: Agent | dict[str, Agent],
        inbox: Inbox | None = None,
        feed: SessionFeed | None = None,
        *,
        database: str | None = None,
        llms: LLMRegistry | None = None,
    ) -> None:
        agents = named_agents(agents)
        self._postgres = None
        if database is not None:
            if inbox is not None or feed is not None:
                raise ValueError("Pass database, or an inbox and a feed")
            from ..postgres import PostgresSetup

            self._postgres = PostgresSetup(database, agents)
            inbox, feed = self._postgres.inbox, self._postgres.feed
        elif inbox is None or feed is None:
            raise ValueError("Pass an inbox and a feed, or a database")
        self.agents = agents
        self.inbox = inbox
        self.feed = feed
        self.llms = llms

    async def __aenter__(self) -> "SessionClient":
        if self._postgres is not None:
            await self._postgres.open()
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._postgres is not None:
            await self._postgres.close()

    async def create(
        self,
        agent_name: str | None = None,
        *,
        backend: Backend | None = None,
        model: str | None = None,
        variables: Mapping[str, Value] | None = None,
    ) -> str:
        """Start a session on the named agent and return its id. The name can
        be left out when only one agent is registered. backend and model,
        given together, are the model it starts on instead of the agent's
        own; raises BackendUnavailableError for a backend llms can't build.
        variables are the host's, for this session's prompt (see
        Agent.create_session)."""
        self._check_backend(backend)
        _, session = await create_session(
            self.agents, agent_name, backend=backend, model=model, variables=variables
        )
        return session.session_id

    async def send(
        self,
        session_id: str,
        content: str | list[ContentPart],
        *,
        dedupe_key: str | None = None,
        reasoning: bool = True,
        effort: ReasoningEffort | None = None,
        backend: Backend | None = None,
        model: str | None = None,
    ) -> str:
        """A message from a person. If the agent is working, it sees the
        message once its current tool calls finish. reasoning and effort
        apply to the run this message starts, and are ignored when it
        joins a run already going.

        backend and model, given together, become the session's model:
        from the run this message starts, or from the next run when it
        joins one already going. Raises BackendUnavailableError for a
        backend llms can't build."""
        self._check_backend(backend)
        return await self._put(
            session_id,
            InboxKind.USER,
            content,
            dedupe_key,
            reasoning=reasoning,
            effort=effort,
            backend=backend,
            model=model,
        )

    async def notify(
        self, session_id: str, text: str, *, dedupe_key: str | None = None
    ) -> str:
        """Something that happened outside, such as CI finishing. The agent
        sees it tagged as a notification, after its current run."""
        return await self._put(session_id, InboxKind.NOTIFICATION, text, dedupe_key)

    async def remind(
        self,
        session_id: str,
        text: str,
        *,
        at: datetime,
        dedupe_key: str | None = None,
    ) -> str:
        """Delivered to the agent at `at` (timezone-aware), tagged as a
        reminder. Survives a restart."""
        return await self._put(
            session_id, InboxKind.REMINDER, text, dedupe_key, run_at=at
        )

    async def publish(self, event: str, text: str, key: str | None = None) -> list[str]:
        """Something happened that agents may be waiting for, such as
        "ci.finished" with key "a1b2c3d", the commit sha. Every session
        waiting for this event and key gets "<event> (<key>): <text>" as a
        notification, or "<event>: <text>" without a key, and stops waiting.
        Returns their ids. Sessions that aren't waiting are not told."""
        items = await self.inbox.publish(event, text, key)
        for item in items:
            await publish_queued(self.feed, item.id, item)
        return [item.session_id for item in items]

    async def awaiting_approval(self, session_id: str) -> list[PermissionRequest]:
        """Tool calls waiting for the user's permission, oldest first. A
        call stays here until approve() or deny(), even if the agent has
        moved on."""
        agent = await find_owner(self.agents, session_id)
        return await self._awaiting_approval(agent, session_id)

    async def approve(self, session_id: str, tool_call_id: str) -> str:
        """Allow a call that is waiting for permission. The worker runs it,
        then the agent carries on with its result. Raises
        ApprovalNotFoundError if the call isn't waiting."""
        return await self._decide(session_id, tool_call_id, allowed=True)

    async def deny(self, session_id: str, tool_call_id: str) -> str:
        """Refuse a call that is waiting for permission. The agent is told,
        and carries on. Raises ApprovalNotFoundError if the call isn't
        waiting."""
        return await self._decide(session_id, tool_call_id, allowed=False)

    async def compact(self, session_id: str) -> str:
        """Summarize the older part of the conversation now, so later calls
        send the summary in its place. The worker does it once the current
        run ends. Only a session whose agent uses a CompactingContext is
        compacted; for any other, the item is done without a change."""
        return await self._put(session_id, InboxKind.COMPACT, "", None)

    async def stop(self, session_id: str) -> None:
        """End the current run once its running tool calls finish, and
        cancel what the agent booked to carry on later: its sleep, the
        timeout of a question it asked and its waits for events. Queued
        messages, notifications and remind() reminders stay queued, and
        calls waiting for permission keep waiting."""
        await find_owner(self.agents, session_id)
        await self.inbox.request_stop(session_id)
        await InboxWakeup(self.inbox, self.feed, session_id).cancel_all()

    async def cancel(self, item_id: str) -> bool:
        """Take back something send(), notify() or remind() queued, before
        the agent sees it. False if it was already delivered or cancelled."""
        item = await self.inbox.cancel(item_id)
        if item is None:
            return False
        await publish_cancelled(self.feed, item)
        return True

    async def pending(self, session_id: str) -> list[PendingItem]:
        """What's waiting for the agent, oldest first, including reminders
        that aren't due yet."""
        await find_owner(self.agents, session_id)
        return [item.to_pending() for item in await self.inbox.pending(session_id)]

    async def transcript(self, session_id: str) -> list[Message]:
        """The saved conversation. Only the worker writes to it."""
        agent = await find_owner(self.agents, session_id)
        return await agent.session_manager.read_messages(session_id)

    async def state(self, session_id: str) -> SessionState:
        """The transcript, what's pending, the calls awaiting approval,
        whether the agent is running, and the feed's seq, read together."""
        agent = await find_owner(self.agents, session_id)
        return SessionState(
            transcript=await agent.session_manager.read_messages(session_id),
            pending=[i.to_pending() for i in await self.inbox.pending(session_id)],
            awaiting_approval=await self._awaiting_approval(agent, session_id),
            running=await self.inbox.is_running(session_id),
            seq=await self.feed.last_seq(session_id),
        )

    async def delete(self, session_id: str) -> None:
        """Delete the session's transcript and everything queued for it, and
        close its shell, which stops its jobs. Raises SessionBusyError while
        its agent is running: stop() it and wait for run.ended first."""
        agent = await find_owner(self.agents, session_id)
        if await self.inbox.is_running(session_id):
            raise SessionBusyError(f"session {session_id} is running")
        await self.inbox.delete_session(session_id)
        await agent.session_manager.delete_session(session_id)
        await agent.close_workspace(session_id)

    async def watch(
        self, session_id: str, *, after: int = 0
    ) -> AsyncIterator[SessionEvent]:
        """What the agent does, live. Replays events with seq greater than
        `after`, then waits for new ones. Never ends on its own. Raises
        SessionNotFoundError when the first event is awaited."""
        await find_owner(self.agents, session_id)
        async for event in self.feed.watch(session_id, after=after):
            yield event

    def _check_backend(self, backend: Backend | None) -> None:
        if (
            backend is not None
            and self.llms is not None
            and backend not in self.llms.backends()
        ):
            raise BackendUnavailableError(f"Backend {backend.value!r} is not available")

    async def _awaiting_approval(
        self, agent: Agent, session_id: str
    ) -> list[PermissionRequest]:
        """awaiting_approval() of the transcript, less the calls already
        decided whose decision the worker hasn't applied yet."""
        decided = {
            item.decision.tool_call_id
            for item in await self.inbox.pending(session_id)
            if item.decision is not None
        }
        messages = await agent.session_manager.read_messages(session_id)
        return [
            request
            for request in awaiting_approval(agent, messages)
            if request.tool_call.id not in decided
        ]

    async def _decide(self, session_id: str, tool_call_id: str, allowed: bool) -> str:
        waiting = await self.awaiting_approval(session_id)
        if not any(r.tool_call.id == tool_call_id for r in waiting):
            raise ApprovalNotFoundError(
                f"no call {tool_call_id} is waiting for approval in {session_id}"
            )
        item = InboxItem(
            session_id=session_id,
            kind=InboxKind.APPROVAL,
            content="",
            decision=Decision(tool_call_id=tool_call_id, allowed=allowed),
            dedupe_key=f"approval:{session_id}:{tool_call_id}",
        )
        item_id, stored = await self.inbox.put(item)
        if stored:
            await publish_queued(self.feed, item_id, item)
        return item_id

    async def _put(
        self,
        session_id: str,
        kind: InboxKind,
        content: str | list[ContentPart],
        dedupe_key: str | None,
        *,
        run_at: datetime | None = None,
        reasoning: bool = True,
        effort: ReasoningEffort | None = None,
        backend: Backend | None = None,
        model: str | None = None,
    ) -> str:
        await find_owner(self.agents, session_id)
        item = InboxItem(
            session_id=session_id,
            kind=kind,
            content=content,
            run_at=run_at,
            dedupe_key=dedupe_key,
            reasoning=reasoning,
            effort=effort,
            backend=backend,
            model=model,
        )
        item_id, stored = await self.inbox.put(item)
        if stored:
            await publish_queued(self.feed, item_id, item)
        return item_id
