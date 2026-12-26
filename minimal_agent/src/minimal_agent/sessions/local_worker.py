"""LocalWorker: runs sessions as asyncio tasks in this process."""

import asyncio
import logging
from contextlib import suppress

from ..agent import Agent
from ..llm import LLMRegistry
from .feed import SessionFeed
from .items import InboxItem, InboxKind
from .local_inbox import LocalInbox
from .worker import Worker

logger = logging.getLogger(__name__)

MAX_TRIES = 5
CARRY_ON = (
    "The app restarted in the middle of your last run. "
    "Carry on from where you left off."
)


class LocalWorker(Worker):
    """One asyncio task per session with work, at most max_concurrent at
    once. The task is the session lock: a session never has two.

    Use `async with worker:` to run it in the background, or
    run_until_idle() to run until nothing is due. Not both at once.

    On exit, running agents stop at their next step. Any still going after
    shutdown_timeout seconds are cancelled. Sessions cut short get a
    reminder asking the agent to carry on, which runs on the next start.
    """

    def __init__(
        self,
        agents: dict[str, Agent],
        inbox: LocalInbox,
        feed: SessionFeed,
        *,
        llms: LLMRegistry | None = None,
        max_concurrent: int = 8,
        shutdown_timeout: float = 30.0,
    ) -> None:
        super().__init__(agents, inbox, feed, llms=llms)
        self.inbox: LocalInbox = inbox
        self.max_concurrent = max_concurrent
        self.shutdown_timeout = shutdown_timeout
        self.running: dict[str, asyncio.Task] = {}
        self._main: asyncio.Task | None = None

    async def run(self) -> None:
        while not self.stopping.is_set():
            self.start_sessions()
            await self.inbox.wait()

    async def run_until_idle(self) -> None:
        while True:
            self.start_sessions()
            if not self.running:
                return
            await asyncio.wait(
                list(self.running.values()), return_when=asyncio.FIRST_COMPLETED
            )

    def start_sessions(self) -> None:
        for session_id in self.inbox.sessions_with_work():
            if len(self.running) >= self.max_concurrent:
                return
            if session_id not in self.running:
                task = asyncio.create_task(self.run_session(session_id))
                self.running[session_id] = task

    async def run_session(self, session_id: str) -> None:
        failures = 0
        try:
            while not self.stopping.is_set() and await self.inbox.has_work(session_id):
                try:
                    await self.process_inbox(
                        session_id, last_try=failures + 1 == MAX_TRIES
                    )
                    failures = 0
                except Exception:
                    failures += 1
                    logger.exception(
                        "session %s failed, try %d of %d",
                        session_id,
                        failures,
                        MAX_TRIES,
                    )
                    if failures == MAX_TRIES:
                        return
                    await self._back_off(failures)
        finally:
            del self.running[session_id]
            self.inbox.ring()

    async def _back_off(self, failures: int) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self.stopping.wait(), min(2**failures, 300))

    async def __aenter__(self) -> "LocalWorker":
        self._main = asyncio.create_task(self.run())
        return self

    async def __aexit__(self, *exc_info) -> None:
        self.stopping.set()
        self.inbox.ring()
        self.inbox.stops.request_all()
        tasks = list(self.running.values())
        if tasks:
            _, late = await asyncio.wait(tasks, timeout=self.shutdown_timeout)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        if self._main is not None:
            await self._main
        for session_id in self.cut_short:
            await self.inbox.put(
                InboxItem(
                    session_id=session_id, kind=InboxKind.REMINDER, content=CARRY_ON
                )
            )
