"""Database: one Postgres database the agents share."""

import asyncio
import logging
import re
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from alembic import command
from alembic.config import Config
from pgqueuer import Queries
from pgqueuer.domain.settings import DBSettings
from sqlalchemy import Connection, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA = "minimal_agent"
MIGRATIONS = Path(__file__).parent / "migrations"

Listener = Callable[[str | None], None]
"""Called with a notification's payload, or with None after the listening
connection was lost and opened again: something may have been missed, so
check everything."""


class DatabaseConnectionError(ConnectionError):
    """Database.open() couldn't connect: Postgres isn't running there, or
    the URL's host, port, user, password or database is wrong."""


class Database:
    """A Postgres database shared by every process that runs or talks to
    the agents.

    The tables live in their own schema, "minimal_agent" unless you name
    another, so they never meet your app's tables. open() creates the
    schema and brings its tables up to date, so nobody runs migrations by
    hand: ours with the package's Alembic migrations, PgQueuer's (the jobs
    that wake workers) with PgQueuer's own upgrade. Processes that start
    together take turns.

    Connect directly or through a pooler in session mode: a worker holds a
    lock on a connection for as long as it runs a session, which a pooler in
    transaction mode (PgBouncer's default) breaks. max_connections must
    cover the sessions a worker runs at once (Worker's max_concurrent) plus
    a few for everything else.
    """

    def __init__(
        self,
        url: str,
        *,
        schema: str = DEFAULT_SCHEMA,
        max_connections: int = 20,
    ) -> None:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
            raise ValueError(
                f"schema {schema!r}: use lowercase letters, digits and underscores"
            )
        self.schema = schema
        self._url = make_url(url).set(drivername="postgresql+asyncpg")
        self.engine = create_async_engine(
            self._url,
            pool_size=max_connections,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)
        """Opens an AsyncSession, for the tables in models.py."""
        self.jobs = DBSettings(db_schema=schema, channel=self._channel("jobs"))
        """Where PgQueuer keeps its jobs, and the channel it notifies."""
        self._listening: asyncpg.Connection | None = None
        self._listeners: dict[str, list[Listener]] = {}
        self._reconnect: asyncio.Task | None = None
        self._closing = False

    async def open(self) -> None:
        """Create the schema and migrate its tables, then start listening
        for notifications."""
        if self._listening is not None:
            return
        self._closing = False
        await self._check_connection()
        async with self.engine.begin() as connection:
            await connection.execute(
                select(
                    func.pg_advisory_xact_lock(func.hashtext(f"migrate {self.schema}"))
                )
            )
            await connection.execute(
                text(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
            )
            await connection.run_sync(_migrate)
        await self._install_jobs()
        await self._listen()

    async def close(self) -> None:
        self._closing = True
        if self._reconnect is not None:
            self._reconnect.cancel()
            self._reconnect = None
        if self._listening is not None:
            await self._listening.close()
            self._listening = None
        await self.engine.dispose()

    async def __aenter__(self) -> "Database":
        await self.open()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    async def listen(self, name: str, listener: Listener) -> None:
        """Call listener with the payload of every notify() on name, from
        any process."""
        first = name not in self._listeners
        self._listeners.setdefault(name, []).append(listener)
        if first and self._listening is not None:
            await self._listening.add_listener(self._channel(name), self._deliver)

    async def notify(self, session: AsyncSession, name: str, payload: str) -> None:
        """Tell every listener of name, in every process, once the
        session's transaction commits."""
        await session.execute(select(func.pg_notify(self._channel(name), payload)))

    @asynccontextmanager
    async def lock(self, key: str) -> AsyncIterator[bool]:
        """Hold a lock named key, across every process, while the block
        runs. Yields False, without waiting, if someone else holds it. If
        this process dies, its connection closes and the lock is released."""
        lock_id = func.hashtextextended(key, 0)
        async with self.engine.connect() as connection:
            connection = await connection.execution_options(
                isolation_level="AUTOCOMMIT"
            )
            held = await connection.scalar(select(func.pg_try_advisory_lock(lock_id)))
            try:
                yield held
            finally:
                if held:
                    try:
                        await connection.execute(
                            select(func.pg_advisory_unlock(lock_id))
                        )
                    except BaseException:
                        await connection.invalidate()
                        raise

    async def connect(self) -> asyncpg.Connection:
        """A plain asyncpg connection of its own, outside the pool, with
        the schema on its search path. The caller closes it."""
        url = self._url.set(drivername="postgresql")
        return await asyncpg.connect(
            url.render_as_string(hide_password=False),
            server_settings={"search_path": self.schema},
        )

    @property
    def where(self) -> str:
        """host:port/database, without the user or password."""
        return f"{self._url.host}:{self._url.port or 5432}/{self._url.database}"

    async def _check_connection(self) -> None:
        url, where = self._url, self.where
        try:
            async with self.engine.connect():
                pass
        except socket.gaierror as e:
            raise DatabaseConnectionError(
                f"Can't connect to Postgres at {where}: no host is named {url.host}"
            ) from e
        except OSError as e:
            raise DatabaseConnectionError(
                f"Can't connect to Postgres at {where}: nothing answered there."
                " Is Postgres running?"
            ) from e
        except DBAPIError as e:
            raise DatabaseConnectionError(
                f"Can't connect to Postgres at {where}: {e.orig.args[0]}"
            ) from e

    def _channel(self, name: str) -> str:
        return f"{self.schema}_{name}"

    def _deliver(self, connection, pid, channel: str, payload: str) -> None:
        self._tell(channel.removeprefix(f"{self.schema}_"), payload)

    def _tell(self, name: str, payload: str | None) -> None:
        for listener in list(self._listeners.get(name, [])):
            try:
                listener(payload)
            except Exception:
                logger.exception("A listener of %r failed", name)

    async def _install_jobs(self) -> None:
        connection = await self.connect()
        try:
            jobs = Queries.from_asyncpg_connection(connection, self.jobs)
            async with jobs.schema_lock():
                if await jobs.schema_is_installed():
                    await jobs.apply_upgrade()
                else:
                    await jobs.install(create_schema=False)
        finally:
            await connection.close()

    async def _listen(self) -> None:
        self._listening = await self.connect()
        self._listening.add_termination_listener(self._lost)
        for name in self._listeners:
            await self._listening.add_listener(self._channel(name), self._deliver)

    def _lost(self, connection) -> None:
        if self._closing or self._reconnect is not None:
            return
        logger.warning("Lost the connection that listens for notifications")
        self._listening = None
        self._reconnect = asyncio.get_running_loop().create_task(self._listen_again())

    async def _listen_again(self) -> None:
        delay = 1.0
        while not self._closing:
            try:
                await self._listen()
            except (OSError, asyncpg.PostgresError):
                logger.warning("Can't listen for notifications yet; retrying")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)
                continue
            self._reconnect = None
            for name in list(self._listeners):
                self._tell(name, None)
            return


def _migrate(connection: Connection) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = connection
    alembic_log = logging.getLogger("alembic.runtime.migration")
    alembic_log.addFilter(_only_upgrades)
    try:
        command.upgrade(config, "head")
    finally:
        alembic_log.removeFilter(_only_upgrades)


def _only_upgrades(record: logging.LogRecord) -> bool:
    """Of Alembic's log, keep the migrations it runs, which name what
    changed; drop what it says on every start."""
    return record.getMessage().startswith("Running upgrade")
