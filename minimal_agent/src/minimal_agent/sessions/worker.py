"""Worker: the turn code every setup shares. Subclasses decide how a session
gets picked up and locked, then call process_inbox()."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import aclosing

from ..agent import INTERRUPTED_RESPONSE_MARKER, Agent, CompactingContext, Session
from ..config import Backend
from ..events import RunEndStatus
from ..llm import LLM, LLMRegistry
from ..llm.types import CompactionReason, Message, Role, StreamChunk, Usage
from .approvals import apply_decision, ask_later
from .feed import SessionEventType, SessionFeed
from .inbox import Inbox
from .items import Claim, InboxKind, StoredItem
from .owners import open_session
from .wakeup import InboxWakeup

logger = logging.getLogger(__name__)


class InboxQueue:
    """The MessageQueue a worker hands to agent.run(): USER items that arrive
    mid-run join the running claim."""

    def __init__(self, inbox: Inbox, claim: Claim, feed: SessionFeed) -> None:
        self._inbox = inbox
        self._claim = claim
        self._feed = feed
        self._taken: list[StoredItem] = []
        self._injected: list[Message] = []

    async def drain(self) -> list[Message]:
        self._taken = await self._inbox.take(self._claim, {InboxKind.USER})
        return [item.to_message() for item in self._taken]

    async def delivered(self, messages: list[Message]) -> None:
        await self._inbox.mark_delivered(self._claim, self._taken)
        self._injected.extend(messages)
        for item, message in zip(self._taken, messages, strict=True):
            await publish_delivered(self._feed, self._claim, item, message)

    def was_injected(self, message: Message) -> bool:
        return any(message is injected for injected in self._injected)


class Worker:
    """llms builds the LLM for each session's chosen model; by default one
    seeded with the agents' own LLMs."""

    def __init__(
        self,
        agents: dict[str, Agent],
        inbox: Inbox,
        feed: SessionFeed,
        *,
        llms: LLMRegistry | None = None,
    ) -> None:
        self.agents = agents
        self.inbox = inbox
        self.feed = feed
        self.llms = llms or LLMRegistry(agent.llm for agent in agents.values())
        self.stopping = asyncio.Event()
        self.cut_short: set[str] = set()

    async def process_inbox(self, session_id: str, last_try: bool) -> None:
        """Run turns until nothing is due. An exception here is an
        infrastructure error: the subclass retries. On the last try the
        claim's items are marked failed first."""
        while not self.stopping.is_set() and (
            claim := await self.inbox.claim(session_id)
        ):
            try:
                await self.run_turn(claim)
            except Exception as e:
                if last_try:
                    await self.inbox.mark_failed(claim, repr(e))
                    await self.feed.publish(
                        session_id,
                        SessionEventType.ITEM_FAILED,
                        {"item_ids": [i.id for i in claim.items], "error": repr(e)},
                        run_id=claim.run_id,
                    )
                raise
            await self.inbox.complete(claim)

    async def run_turn(self, claim: Claim) -> None:
        wakeup = InboxWakeup(self.inbox, self.feed, claim.session_id)
        agent, session = await open_session(
            self.agents, claim.session_id, wakeup=wakeup
        )
        try:
            await self.add_to_transcript(claim, agent, session)
            if needs_reply(session):
                await self.run_agent(claim, agent, session)
                save_model_choice(claim, session)
        finally:
            await asyncio.shield(session.flush())

    def llm_for(self, claim: Claim, agent: Agent, session: Session) -> LLM | None:
        """The LLM to override the agent's with for the session's model,
        after the claim's choice if it made one; None when that is the
        agent's own. A choice that can't be built, such as a backend whose
        key was removed, falls back to the agent's own model, and the
        session records that."""
        save_model_choice(claim, session)
        own = agent.llm
        if session.backend == own.backend and session.model == own.model:
            return None
        try:
            return self.llms.get(Backend(session.backend), session.model, default=own)
        except ValueError as e:
            logger.warning(
                "session %s: %s; running on the agent's own model",
                session.session_id,
                e,
            )
            session.set_model(backend=own.backend, model=own.model)
            return None

    async def add_to_transcript(
        self, claim: Claim, agent: Agent, session: Session
    ) -> None:
        """Each item becomes a message, saved before the item is marked
        delivered. An APPROVAL item is applied first: if it allowed a
        waiting call, the call runs here and the message has its result.
        One for a call that isn't waiting adds nothing."""
        for item in claim.undelivered():
            if item.kind == InboxKind.COMPACT:
                await self.compact(claim, agent, session)
                message = None
            elif item.kind == InboxKind.APPROVAL:
                message = await apply_decision(item.decision, agent, session)
            else:
                message = item.to_message()
            if message is not None:
                session.context.add(message)
                await session.flush()
            await self.inbox.mark_delivered(claim, [item])
            if message is not None:
                await publish_delivered(self.feed, claim, item, message)

    async def compact(self, claim: Claim, agent: Agent, session: Session) -> None:
        """Compact the session for a COMPACT item, on the session's model.
        Nothing happens for a session whose context can't compact. Like an
        agent error, a failed compaction is not retried: compaction.done
        carries the error, and the transcript is unchanged."""
        context = session.context
        if not isinstance(context, CompactingContext):
            return
        llm = self.llm_for(claim, agent, session) or agent.llm
        await self.feed.publish(
            claim.session_id,
            SessionEventType.COMPACTION_STARTED,
            {},
            run_id=claim.run_id,
        )
        try:
            summary = await context.compact(llm, reason=CompactionReason.MANUAL)
        except Exception as e:
            logger.exception("compaction failed in session %s", claim.session_id)
            done = {"error": repr(e)}
        else:
            await session.flush()
            done = {"message": message_data(summary)} if summary else {"skipped": True}
        await self.feed.publish(
            claim.session_id,
            SessionEventType.COMPACTION_DONE,
            done,
            run_id=claim.run_id,
        )

    async def run_agent(self, claim: Claim, agent: Agent, session: Session) -> None:
        """Agent errors end the run with status error. They are not retried:
        a retry would repeat LLM calls and maybe shell commands.

        A stop request ends the run at its next step. If it comes while the
        model is still writing, the reply is cut off there and saved with
        INTERRUPTED_RESPONSE_MARKER. A running tool is never cut off. A
        stop also cancels wake-ups booked during the run, except when the
        worker itself is shutting down.

        A run a tool suspends ends with status suspended; the item that
        resumes the session, such as the wake-up or the user's reply,
        starts the next one. So does a call that needs the user's
        permission: it waits, unrun, for client.approve() or deny()."""
        session_id = claim.session_id
        queue = InboxQueue(self.inbox, claim, self.feed)
        suspend = asyncio.Event()
        usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)

        def add_usage(call_usage: Usage) -> None:
            usage.prompt_tokens += call_usage.prompt_tokens
            usage.completion_tokens += call_usage.completion_tokens
            usage.total_tokens += call_usage.total_tokens

        await self.feed.publish(
            session_id,
            SessionEventType.RUN_STARTED,
            {"item_ids": [i.id for i in claim.items]},
            run_id=claim.run_id,
        )
        llm = self.llm_for(claim, agent, session)
        with self.inbox.stops.watch(session_id) as stop:
            try:
                run = agent.run(
                    session.context,
                    llm=llm,
                    stream=True,
                    on_usage=add_usage,
                    permission_callback=ask_later(self.feed, claim),
                    queue=queue,
                    stop=stop,
                    suspend=suspend,
                    **thinking_settings(claim),
                )
                cut_off_text = await self.publish_run(claim, run, queue, stop)
            except asyncio.CancelledError:
                if self.stopping.is_set():
                    self.cut_short.add(session_id)
                raise
            except Exception as e:
                logger.exception("agent run failed in session %s", session_id)
                await self.publish_run_ended(
                    claim, RunEndStatus.ERROR, usage, error=repr(e)
                )
                return
            if cut_off_text is None:
                status = end_status(session, stop, suspend)
            else:
                reply = interrupted_reply(cut_off_text)
                session.context.add(reply)
                await self.publish_output(claim, reply)
                status = RunEndStatus.STOPPED

        if status == RunEndStatus.STOPPED:
            if self.stopping.is_set():
                self.cut_short.add(session_id)
            else:
                await InboxWakeup(self.inbox, self.feed, session_id).cancel_all()
        await self.publish_run_ended(claim, status, usage)

    async def publish_run(
        self,
        claim: Claim,
        run: AsyncIterator[Message | StreamChunk],
        queue: InboxQueue,
        stop: asyncio.Event,
    ) -> str | None:
        """Publish the run's output until it ends. If stop is set while the
        model is writing, close the run and return the text it wrote so far."""
        written = ""
        async with aclosing(run):
            async for output in run:
                if isinstance(output, StreamChunk):
                    if stop.is_set():
                        return written
                    written += output.text or ""
                elif output.role == Role.ASSISTANT:
                    written = ""
                if not queue.was_injected(output):
                    await self.publish_output(claim, output)
        return None

    async def publish_output(self, claim: Claim, output: Message | StreamChunk) -> None:
        events: list[tuple[SessionEventType, dict]] = []
        if isinstance(output, StreamChunk):
            if output.reasoning:
                events.append((SessionEventType.REASONING, {"text": output.reasoning}))
            if output.text:
                events.append((SessionEventType.DELTA, {"text": output.text}))
            if output.tool_calls:
                deltas = [d.model_dump(exclude_none=True) for d in output.tool_calls]
                events.append(
                    (SessionEventType.TOOL_CALL_DELTA, {"tool_calls": deltas})
                )
        elif output.compaction is not None:
            events.append(
                (SessionEventType.COMPACTION_DONE, {"message": message_data(output)})
            )
        else:
            event_type = {
                Role.ASSISTANT: SessionEventType.ASSISTANT,
                Role.TOOL: SessionEventType.TOOL_RESULT,
                Role.USER: SessionEventType.USER_PARTS,
            }[output.role]
            events.append((event_type, {"message": message_data(output)}))
        for event_type, data in events:
            await self.feed.publish(
                claim.session_id, event_type, data, run_id=claim.run_id
            )

    async def publish_run_ended(
        self,
        claim: Claim,
        status: RunEndStatus,
        usage: Usage,
        *,
        error: str | None = None,
    ) -> None:
        data = {"status": status, "usage": usage.model_dump()}
        if error is not None:
            data["error"] = error
        await self.feed.publish(
            claim.session_id, SessionEventType.RUN_ENDED, data, run_id=claim.run_id
        )


def needs_reply(session: Session) -> bool:
    """False once the agent has given its final answer. Keeps a retry after
    a finished run from answering twice. A summary is not something to
    answer, so the last message looked at is the last that isn't one."""
    messages = [m for m in session.context.store.messages if m.compaction is None]
    if not messages:
        return False
    last = messages[-1]
    return not (last.role == Role.ASSISTANT and not last.tool_calls)


def end_status(
    session: Session, stop: asyncio.Event, suspend: asyncio.Event
) -> RunEndStatus:
    if not needs_reply(session):
        return RunEndStatus.COMPLETED
    if stop.is_set():
        return RunEndStatus.STOPPED
    if suspend.is_set():
        return RunEndStatus.SUSPENDED
    return RunEndStatus.MAX_TURNS


def thinking_settings(claim: Claim) -> dict:
    """reasoning and effort of the newest USER item in the claim.
    Empty for a run only reminders or notifications started."""
    for item in reversed(claim.items):
        if item.kind == InboxKind.USER:
            return {"reasoning": item.reasoning, "effort": item.effort}
    return {}


def save_model_choice(claim: Claim, session: Session) -> None:
    """Save the model the newest USER item in the claim chose, if any. After
    a run, that includes items that joined it, so their choice applies from
    the next run."""
    for item in reversed(claim.items):
        if item.kind == InboxKind.USER and item.model is not None:
            session.set_model(backend=item.backend, model=item.model)
            return


def interrupted_reply(text: str) -> Message:
    content = (
        f"{text}\n\n{INTERRUPTED_RESPONSE_MARKER}"
        if text
        else INTERRUPTED_RESPONSE_MARKER
    )
    return Message(role=Role.ASSISTANT, content=content)


def message_data(message: Message) -> dict:
    return message.model_dump(mode="json", exclude_none=True)


async def publish_delivered(
    feed: SessionFeed, claim: Claim, item: StoredItem, message: Message
) -> None:
    await feed.publish(
        claim.session_id,
        SessionEventType.ITEM_DELIVERED,
        {"item_id": item.id, "kind": item.kind, "message": message_data(message)},
        run_id=claim.run_id,
    )
