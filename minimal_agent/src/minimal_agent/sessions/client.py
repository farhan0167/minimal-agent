"""SessionClient: how your code uses agents that a worker runs."""

import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime

from ..agent import Agent
from ..llm.types import ContentPart, Message, ReasoningEffort
from .feed import SessionEvent, SessionEventType, SessionFeed
from .inbox import Inbox
from .items import InboxItem, InboxKind, PendingItem
from .owners import create_session, find_owner


class SessionBusyError(RuntimeError):
    """The session's agent is running."""


@dataclass
class SessionState:
    """One session at one moment. Pass seq to watch(after=) to see what
    happens next."""

    transcript: list[Message]
    pending: list[PendingItem]
    running: bool
    seq: int


class SessionClient:
    """No server: your code calls this, and a worker in this process or
    another runs the agents. Methods that act on a session take its id, the
    same id the HTTP routes and agent.load_session() use, and raise
    SessionNotFoundError for an id no registered agent owns.
    """

    def __init__(
        self, agents: dict[str, Agent], inbox: Inbox, feed: SessionFeed
    ) -> None:
        self.agents = agents
        self.inbox = inbox
        self.feed = feed

    async def create(self, agent_name: str | None = None) -> str:
        """Start a session on the named agent and return its id. The name can
        be left out when only one agent is registered."""
        _, session = await create_session(self.agents, agent_name)
        return session.session_id

    async def send(
        self,
        session_id: str,
        content: str | list[ContentPart],
        *,
        dedupe_key: str | None = None,
        reasoning: bool = True,
        effort: ReasoningEffort | None = None,
    ) -> str:
        """A message from a person. If the agent is working, it sees the
        message once its current tool calls finish. reasoning and effort
        apply to the run this message starts, and are ignored when it
        joins a run already going."""
        return await self._put(
            session_id,
            InboxKind.USER,
            content,
            dedupe_key,
            reasoning=reasoning,
            effort=effort,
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

    async def stop(self, session_id: str) -> None:
        """End the current run once its running tool calls finish. Queued
        messages and reminders stay queued."""
        find_owner(self.agents, session_id)
        await self.inbox.request_stop(session_id)

    async def cancel(self, item_id: str) -> bool:
        """Take back something send(), notify() or remind() queued, before
        the agent sees it. False if it was already delivered or cancelled."""
        item = await self.inbox.cancel(item_id)
        if item is None:
            return False
        await self.feed.publish(
            item.session_id, SessionEventType.ITEM_CANCELLED, {"item_id": item.id}
        )
        return True

    async def pending(self, session_id: str) -> list[PendingItem]:
        """What's waiting for the agent, oldest first, including reminders
        that aren't due yet."""
        find_owner(self.agents, session_id)
        return [item.to_pending() for item in await self.inbox.pending(session_id)]

    async def transcript(self, session_id: str) -> list[Message]:
        """The saved conversation. Only the worker writes to it."""
        agent = find_owner(self.agents, session_id)
        return agent.session_manager.read_messages(session_id)

    async def state(self, session_id: str) -> SessionState:
        """The transcript, what's pending, whether the agent is running, and
        the feed's seq, read together."""
        agent = find_owner(self.agents, session_id)
        return SessionState(
            transcript=agent.session_manager.read_messages(session_id),
            pending=[i.to_pending() for i in await self.inbox.pending(session_id)],
            running=await self.inbox.is_running(session_id),
            seq=await self.feed.last_seq(session_id),
        )

    async def delete(self, session_id: str) -> None:
        """Delete the session's transcript and everything queued for it.
        Raises SessionBusyError while its agent is running: stop() it and
        wait for run.ended first."""
        agent = find_owner(self.agents, session_id)
        if await self.inbox.is_running(session_id):
            raise SessionBusyError(f"session {session_id} is running")
        await self.inbox.delete_session(session_id)
        shutil.rmtree(agent.session_manager.base_dir / session_id)

    def watch(self, session_id: str, *, after: int = 0) -> AsyncIterator[SessionEvent]:
        """What the agent does, live. Replays events with seq greater than
        `after`, then waits for new ones. Never ends on its own."""
        find_owner(self.agents, session_id)
        return self.feed.watch(session_id, after=after)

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
    ) -> str:
        find_owner(self.agents, session_id)
        item = InboxItem(
            session_id=session_id,
            kind=kind,
            content=content,
            run_at=run_at,
            dedupe_key=dedupe_key,
            reasoning=reasoning,
            effort=effort,
        )
        item_id, stored = await self.inbox.put(item)
        if stored:
            data = {
                "item_id": item_id,
                **item.model_dump(mode="json", include={"kind", "content", "run_at"}),
            }
            await self.feed.publish(session_id, SessionEventType.ITEM_QUEUED, data)
        return item_id
