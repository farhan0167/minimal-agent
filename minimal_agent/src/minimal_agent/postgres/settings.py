"""PostgresSettings: app settings in a table, shared by every process."""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession

from ..settings_store import Listener, Listeners
from .database import Database
from .models import SettingRow

logger = logging.getLogger(__name__)

CHANNEL = "settings"


class PostgresSettings:
    """A SettingsStore in the settings table. A change saved by any process
    reaches the listeners in every process: in this one when set() or
    delete() returns, in the others soon after.

    Call open() once the database is open, so changes from other processes
    are heard.
    """

    def __init__(self, database: Database) -> None:
        self.database = database
        self._listeners = Listeners()
        self._origin = uuid4().hex
        self._tasks: set[asyncio.Task] = set()

    async def open(self) -> None:
        await self.database.listen(CHANNEL, self._heard)

    async def get(self, name: str) -> Any | None:
        async with self.database.session() as session:
            return await session.scalar(
                select(SettingRow.value).where(SettingRow.name == name)
            )

    async def set(self, name: str, value: Any) -> None:
        async with self.database.session.begin() as session:
            statement = upsert(SettingRow).values(name=name, value=value)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[SettingRow.name],
                    set_={"value": statement.excluded.value},
                )
            )
            await self._notify(session, name)
        await self._listeners.tell(name, value)

    async def delete(self, name: str) -> None:
        async with self.database.session.begin() as session:
            await session.execute(delete(SettingRow).where(SettingRow.name == name))
            await self._notify(session, name)
        await self._listeners.tell(name, None)

    def subscribe(self, name: str, listener: Listener) -> Callable[[], None]:
        return self._listeners.subscribe(name, listener)

    async def _notify(self, session: AsyncSession, name: str) -> None:
        payload = json.dumps({"name": name, "origin": self._origin})
        await self.database.notify(session, CHANNEL, payload)

    def _heard(self, payload: str | None) -> None:
        if payload is None:
            names = self._listeners.names()
        else:
            change = json.loads(payload)
            if change["origin"] == self._origin:
                return
            names = [change["name"]]
        for name in names:
            task = asyncio.get_running_loop().create_task(self._reload(name))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _reload(self, name: str) -> None:
        try:
            value = await self.get(name)
        except Exception:
            logger.exception("Couldn't read the %r setting after a change", name)
            return
        await self._listeners.tell(name, value)
