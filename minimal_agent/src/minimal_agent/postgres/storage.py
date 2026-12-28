"""PostgresStorage: sessions recorded in Postgres tables."""

import asyncio
import logging
import shutil
from pathlib import Path

from sqlalchemy import delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession

from ..agent import BlobNotFoundError, Log, SessionMeta, SessionNotFoundError
from .database import Database
from .models import BlobRow, RecordRow, SessionRow, SubAgentRow

logger = logging.getLogger(__name__)

DEFAULT_STATE_DIR = Path(".minimal_agent/state")

FLUSH_DELAY = 0.1
"""Seconds a write waits to be saved when nothing calls flush() first."""


class _Writes:
    """Writes not saved yet. Each kind keeps what saving needs: every
    record in order, and only the latest of everything else."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}
        self.agent_names: dict[str, str] = {}
        self.records: list[dict] = []
        self.sub_agents: dict[tuple[str, str], dict] = {}
        self.blobs: dict[tuple[str, str], dict] = {}

    def __bool__(self) -> bool:
        return bool(
            self.sessions
            or self.agent_names
            or self.records
            or self.sub_agents
            or self.blobs
        )

    def put_back(self, newer: "_Writes") -> None:
        """Add the writes made while these were being saved, which failed."""
        self.sessions |= newer.sessions
        self.agent_names |= newer.agent_names
        self.records += newer.records
        self.sub_agents |= newer.sub_agents
        self.blobs |= newer.blobs

    def forget(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)
        self.agent_names.pop(session_id, None)
        self.records = [r for r in self.records if r["session_id"] != session_id]
        self.sub_agents = {
            k: v for k, v in self.sub_agents.items() if k[0] != session_id
        }
        self.blobs = {k: v for k, v in self.blobs.items() if k[0] != session_id}

    async def save(self, session: AsyncSession) -> None:
        """Sessions first: everything else refers to them."""
        if self.sessions:
            statement = upsert(SessionRow)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[SessionRow.session_id],
                    set_={
                        "updated_at": statement.excluded.updated_at,
                        "meta": statement.excluded.meta,
                    },
                ),
                list(self.sessions.values()),
            )
        if self.agent_names:
            await session.execute(
                update(SessionRow),
                [
                    {"session_id": session_id, "agent_name": name}
                    for session_id, name in self.agent_names.items()
                ],
            )
        if self.records:
            await session.execute(insert(RecordRow), self.records)
        if self.sub_agents:
            statement = upsert(SubAgentRow)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[SubAgentRow.session_id, SubAgentRow.scope],
                    set_={"meta": statement.excluded.meta},
                ),
                list(self.sub_agents.values()),
            )
        if self.blobs:
            await session.execute(
                upsert(BlobRow).on_conflict_do_nothing(), list(self.blobs.values())
            )


class PostgresStorage:
    """A Storage whose records are rows, so every process that shares the
    database sees every session.

    Writes are kept in memory and saved together, in order and in one
    transaction, by flush(). Agent.run() and the worker flush at every
    point that matters; anything else is saved within FLUSH_DELAY seconds.
    A read flushes first, so this process always reads its own writes.

    A session must be saved before anything else is written for it.

    state_dir is the folder on this machine that holds each session's
    SessionView.state_dir. It is not shared between machines.
    """

    def __init__(
        self, database: Database, *, state_dir: str | Path = DEFAULT_STATE_DIR
    ) -> None:
        self.database = database
        self._state_dir = Path(state_dir)
        self._writes = _Writes()
        self._known_blobs: set[tuple[str, str]] = set()
        self._flushing = asyncio.Lock()
        self._flush_soon: asyncio.Task | None = None

    def save_session(self, meta: SessionMeta) -> None:
        self._writes.sessions[meta.session_id] = {
            "session_id": meta.session_id,
            "updated_at": meta.updated_at,
            "meta": meta.to_dict(),
        }
        self._written()

    async def read_session(self, session_id: str) -> SessionMeta:
        meta = await self._scalar(
            select(SessionRow.meta).where(SessionRow.session_id == session_id)
        )
        if meta is None:
            raise SessionNotFoundError(f"No session {session_id!r} in the database")
        return SessionMeta.from_dict(meta)

    async def list_sessions(self) -> list[SessionMeta]:
        await self.flush()
        async with self.database.session() as session:
            rows = await session.execute(
                select(SessionRow.session_id, SessionRow.meta).order_by(
                    SessionRow.updated_at.desc()
                )
            )
        sessions = []
        for session_id, meta in rows:
            try:
                sessions.append(SessionMeta.from_dict(meta))
            except (KeyError, ValueError):
                logger.debug("skipping unreadable session %s", session_id)
        return sessions

    async def delete_session(self, session_id: str) -> None:
        self._writes.forget(session_id)
        self._known_blobs = {k for k in self._known_blobs if k[0] != session_id}
        async with self.database.session.begin() as session:
            await session.execute(
                delete(SessionRow).where(SessionRow.session_id == session_id)
            )
        shutil.rmtree(self._state_dir / session_id, ignore_errors=True)

    def save_agent_name(self, session_id: str, name: str) -> None:
        self._writes.agent_names[session_id] = name
        self._written()

    async def read_agent_name(self, session_id: str) -> str | None:
        return await self._scalar(
            select(SessionRow.agent_name).where(SessionRow.session_id == session_id)
        )

    def append(self, session_id: str, scope: str, log: Log, record: str) -> None:
        self._writes.records.append(
            {"session_id": session_id, "scope": scope, "log": str(log), "body": record}
        )
        self._written()

    async def read(self, session_id: str, scope: str, log: Log) -> list[str]:
        await self.flush()
        async with self.database.session() as session:
            bodies = await session.scalars(
                select(RecordRow.body)
                .where(
                    RecordRow.session_id == session_id,
                    RecordRow.scope == scope,
                    RecordRow.log == str(log),
                )
                .order_by(RecordRow.id)
            )
            return list(bodies)

    def save_agent_meta(self, session_id: str, scope: str, meta: dict) -> None:
        self._writes.sub_agents[(session_id, scope)] = {
            "session_id": session_id,
            "scope": scope,
            "agent_id": meta["agent_id"],
            "meta": dict(meta),
        }
        self._written()

    async def read_agent_meta(self, session_id: str, scope: str) -> dict | None:
        return await self._scalar(
            select(SubAgentRow.meta).where(
                SubAgentRow.session_id == session_id, SubAgentRow.scope == scope
            )
        )

    async def find_agent(self, session_id: str, agent_id: str) -> str | None:
        return await self._scalar(
            select(SubAgentRow.scope).where(
                SubAgentRow.session_id == session_id,
                SubAgentRow.agent_id == agent_id,
            )
        )

    def put_blob(self, session_id: str, ref: str, text: str) -> None:
        if (session_id, ref) in self._known_blobs:
            return
        self._writes.blobs[(session_id, ref)] = {
            "session_id": session_id,
            "ref": ref,
            "body": text,
        }
        self._known_blobs.add((session_id, ref))
        self._written()

    async def read_blob(self, session_id: str, ref: str) -> str:
        body = await self._scalar(
            select(BlobRow.body).where(
                BlobRow.session_id == session_id, BlobRow.ref == ref
            )
        )
        if body is None:
            raise BlobNotFoundError(f"blob {ref!r} not found for {session_id}")
        return body

    def state_dir(self, session_id: str, scope: str) -> Path:
        path = self._state_dir / session_id
        for agent_id in scope.split("/") if scope else []:
            path = path / "agents" / agent_id
        return path

    async def flush(self) -> None:
        async with self._flushing:
            writes, self._writes = self._writes, _Writes()
            if not writes:
                return
            try:
                async with self.database.session.begin() as session:
                    await writes.save(session)
            except BaseException:
                writes.put_back(self._writes)
                self._writes = writes
                raise

    async def close(self) -> None:
        """Save what's left. Call before closing the database."""
        if self._flush_soon is not None:
            self._flush_soon.cancel()
            self._flush_soon = None
        await self.flush()

    async def _scalar(self, statement):
        await self.flush()
        async with self.database.session() as session:
            return await session.scalar(statement)

    def _written(self) -> None:
        if self._flush_soon is not None and not self._flush_soon.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._flush_soon = loop.create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await asyncio.sleep(FLUSH_DELAY)
        try:
            await self.flush()
        except Exception:
            logger.warning(
                "Couldn't save session records; the next flush tries again",
                exc_info=True,
            )
