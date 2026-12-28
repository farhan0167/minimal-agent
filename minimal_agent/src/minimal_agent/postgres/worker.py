"""PostgresWorker: runs sessions as PgQueuer jobs, in any number of
processes."""

import asyncio
import logging
import signal
from contextlib import suppress
from functools import partial

import asyncpg
from pgqueuer import DatabaseRetryEntrypointExecutor, Job, PgQueuer, QueueExecutionMode

from ..agent import Agent
from ..llm import LLMRegistry
from ..llm.local_server import LocalServerStore
from ..sessions.items import InboxItem, InboxKind
from ..sessions.local_worker import CARRY_ON
from ..sessions.owners import named_agents
from ..sessions.worker import Worker
from ..tools.mcp_extra import connect_mcp_servers
from .feed import PostgresFeed
from .inbox import RUN_SESSION, PostgresInbox
from .setup import PostgresSetup

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
"""Retries of a run_session job that failed, after its first try."""


class PostgresWorker(Worker):
    """Runs the sessions that PgQueuer's run_session jobs name, at most
    max_concurrent at once. Run as many workers as you like, in any
    processes: a session's lock, held on a database connection, makes sure
    only one of them runs it. A job for a session another worker holds
    exits at once; the holder checks for work again before it lets go.

    Use `async with worker:` to run it in the background, or
    run_until_idle() to run until no job is queued. Not both at once. A
    delayed job, such as a wake-up booked for later, counts as queued.

    An error around the agent, such as the database going away, fails the
    job. PgQueuer tries it again with backoff, MAX_ATTEMPTS times; on the
    last try the claim's items are marked failed, and the job is kept with
    status failed.

    On exit, running agents stop at their next step. Any still going after
    shutdown_timeout seconds are cancelled. Sessions cut short get a
    reminder asking the agent to carry on, which any worker picks up.
    """

    def __init__(
        self,
        agents: dict[str, Agent],
        inbox: PostgresInbox,
        feed: PostgresFeed,
        *,
        llms: LLMRegistry | None = None,
        max_concurrent: int = 8,
        shutdown_timeout: float = 30.0,
    ) -> None:
        super().__init__(agents, inbox, feed, llms=llms)
        self.inbox: PostgresInbox = inbox
        self.database = inbox.database
        self.max_concurrent = max_concurrent
        self.shutdown_timeout = shutdown_timeout
        self._jobs: PgQueuer | None = None
        self._main: asyncio.Task | None = None

    async def run_session(self, job: Job) -> None:
        """The run_session entrypoint. Runs the session while it has work
        and this worker holds its lock."""
        session_id = job.payload.decode()
        last_try = job.attempts >= MAX_ATTEMPTS
        while not self.stopping.is_set() and await self.inbox.has_work(session_id):
            async with self.database.lock(f"session {session_id}") as held:
                if not held:
                    return
                await self.process_inbox(session_id, last_try)
        if self.stopping.is_set() and await self.inbox.has_work(session_id):
            await self.inbox.nudge(session_id)

    async def run(self) -> None:
        """Run jobs until the worker is stopped."""
        await self._run(QueueExecutionMode.continuous)

    async def run_until_idle(self) -> None:
        await self._run(QueueExecutionMode.drain)

    async def __aenter__(self) -> "PostgresWorker":
        self._main = asyncio.create_task(self.run())
        return self

    async def __aexit__(self, *exc_info) -> None:
        self.stopping.set()
        self.inbox.stops.request_all()
        if self._jobs is not None:
            self._jobs.shutdown.set()
        if self._main is not None:
            done, _ = await asyncio.wait([self._main], timeout=self.shutdown_timeout)
            if not done:
                self._main.cancel()
            with suppress(asyncio.CancelledError):
                await self._main
        for session_id in self.cut_short:
            await self.inbox.put(
                InboxItem(
                    session_id=session_id, kind=InboxKind.REMINDER, content=CARRY_ON
                )
            )

    async def _run(self, mode: QueueExecutionMode) -> None:
        connection = await self.database.connect()
        try:
            self._jobs = self._queue(connection)
            if self.stopping.is_set():
                return
            await self._jobs.run(
                batch_size=1, max_concurrent_tasks=self.max_concurrent, mode=mode
            )
        finally:
            await connection.close()

    def _queue(self, connection: asyncpg.Connection) -> PgQueuer:
        jobs = PgQueuer.from_asyncpg_connection(connection, settings=self.database.jobs)
        jobs.entrypoint(
            RUN_SESSION,
            on_failure="hold",
            executor_factory=partial(
                DatabaseRetryEntrypointExecutor, max_attempts=MAX_ATTEMPTS
            ),
        )(self.run_session)
        return jobs


async def run_worker(
    agents: Agent | dict[str, Agent],
    *,
    database: str,
    max_concurrent: int = 8,
) -> None:
    """Run the agents in this process, beside App(database=...) and any
    other workers on the same database, until Ctrl+C or SIGTERM (what
    `docker stop` sends). Then running agents stop at their next step, and
    another worker carries them on.

        asyncio.run(run_worker(agents, database=url))

    Pass the agents under the names App has them, and the same tools: any
    worker may run any session. Like App, it uses the local model server
    and the MCP servers saved in Settings.
    """
    agents = named_agents(agents)
    setup = PostgresSetup(database, agents)
    llms = LLMRegistry(agent.llm for agent in agents.values())
    local_server = LocalServerStore(setup.settings, llms)
    await setup.open()
    try:
        await local_server.load()
        async with (
            connect_mcp_servers(setup.settings, agents.values()),
            PostgresWorker(
                agents,
                setup.inbox,
                setup.feed,
                llms=llms,
                max_concurrent=max_concurrent,
            ),
        ):
            logger.info(
                "Running sessions of %s from %s. Stop with Ctrl+C.",
                ", ".join(agents),
                setup.database.where,
            )
            await _until_stopped()
            logger.info("Stopping: running agents end at their next step")
    finally:
        await setup.close()


async def _until_stopped() -> None:
    """Wait for SIGINT or SIGTERM. Where signal handlers can't be added
    (Windows), Ctrl+C cancels the wait instead."""
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    handled = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stopped.set)
            handled.append(sig)
    try:
        await stopped.wait()
    finally:
        for sig in handled:
            loop.remove_signal_handler(sig)
