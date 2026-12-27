"""PostgresSetup: every part the agents keep in one database, opened and
closed together."""

from ..agent import Agent, SessionManager
from .database import Database
from .feed import PostgresFeed
from .inbox import PostgresInbox
from .settings import PostgresSettings
from .storage import PostgresStorage


class PostgresSetup:
    """The storage, inbox, feed and settings of one database. Built by
    App(database=...) and SessionClient(database=...).

    Constructing it points every agent's sessions at the database. open()
    connects, creating the tables if they're missing; close() saves what's
    left and disconnects.
    """

    def __init__(self, url: str, agents: dict[str, Agent]) -> None:
        self.database = Database(url)
        self.storage = PostgresStorage(self.database)
        self.session_manager = SessionManager(storage=self.storage)
        self.settings = PostgresSettings(self.database)
        self.inbox = PostgresInbox(self.database)
        self.feed = PostgresFeed(self.database)
        for agent in agents.values():
            agent.session_manager = self.session_manager

    async def open(self) -> None:
        await self.database.open()
        await self.settings.open()
        await self.inbox.open()
        await self.feed.open()

    async def close(self) -> None:
        try:
            await self.storage.close()
        finally:
            await self.database.close()
