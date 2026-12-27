"""Storage: where sessions are recorded.

For each session a Storage keeps its metadata (SessionMeta), the name of
the registered agent that owns it, and blobs. For the session's main agent
and each sub-agent it keeps four logs, written in order and never changed:
messages, events, runs and calls. A sub-agent also has its agent.json.

Each agent in the session is a scope, named by its path: "" for the main
agent, "a-1f2e" for a sub-agent it spawned, "a-1f2e/a-77c0" for one that
sub-agent spawned.

Writes don't wait: a Storage may keep them in memory until flush(), which
saves them in order. Reads wait, and see what was flushed. Agent.run()
flushes after each step and a worker flushes before it marks an item
delivered, so nothing a worker acts on is lost. FileStorage writes as it
goes; its flush() does nothing.
"""

import hashlib
import json
import logging
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ..llm.types import Message

if TYPE_CHECKING:
    from .meta import SessionMeta

logger = logging.getLogger(__name__)

MAIN_SCOPE = ""


class Log(StrEnum):
    MESSAGES = "messages"
    EVENTS = "events"
    RUNS = "runs"
    CALLS = "calls"


class SessionNotFoundError(LookupError):
    """No session with this id is stored, or none that a registered agent
    owns."""


class BlobNotFoundError(LookupError):
    """A record refers to a blob that isn't stored."""


class Storage(Protocol):
    def save_session(self, meta: "SessionMeta") -> None:
        """Create the session, or replace its metadata."""
        ...

    async def read_session(self, session_id: str) -> "SessionMeta":
        """Raises SessionNotFoundError."""
        ...

    async def list_sessions(self) -> list["SessionMeta"]:
        """Every session, most recently updated first. A session whose
        metadata can't be read is left out."""
        ...

    async def delete_session(self, session_id: str) -> None:
        """Delete everything stored for the session."""
        ...

    def save_agent_name(self, session_id: str, name: str) -> None:
        """The registered agent that owns the session."""
        ...

    async def read_agent_name(self, session_id: str) -> str | None: ...

    def append(self, session_id: str, scope: str, log: Log, record: str) -> None:
        """Add a record, one JSON document, to the end of a scope's log."""
        ...

    async def read(self, session_id: str, scope: str, log: Log) -> list[str]:
        """The scope's log, oldest first. Empty if it has none."""
        ...

    def save_agent_meta(self, session_id: str, scope: str, meta: dict) -> None:
        """A sub-agent's agent.json: who spawned it, its task, how it ended."""
        ...

    async def read_agent_meta(self, session_id: str, scope: str) -> dict | None: ...

    async def find_agent(self, session_id: str, agent_id: str) -> str | None:
        """The scope of the session's sub-agent with this id, at any depth."""
        ...

    def put_blob(self, session_id: str, ref: str, text: str) -> None:
        """Keep text under ref, its hash. Putting the same ref again does
        nothing."""
        ...

    async def read_blob(self, session_id: str, ref: str) -> str:
        """Raises BlobNotFoundError."""
        ...

    def state_dir(self, session_id: str, scope: str) -> Path:
        """A folder on this machine for the scope's own files
        (SessionView.state_dir). The framework never reads it."""
        ...

    async def flush(self) -> None:
        """Save every write made so far, in order."""
        ...


class Recording:
    """What one scope records, and how to read it back. The sinks write
    through it, and minimal_agent.audit reads through it."""

    def __init__(
        self, storage: Storage, session_id: str, scope: str = MAIN_SCOPE
    ) -> None:
        self.storage = storage
        self.session_id = session_id
        self.scope = scope

    def child(self, agent_id: str) -> "Recording":
        """The recording of a sub-agent this scope spawned."""
        scope = f"{self.scope}/{agent_id}" if self.scope else agent_id
        return Recording(self.storage, self.session_id, scope)

    def save_message(self, message: Message) -> None:
        self.storage.append(
            self.session_id, self.scope, Log.MESSAGES, message.model_dump_json()
        )

    def append(self, log: Log, record: dict) -> None:
        """Add a record to an events, runs or calls log. A write that fails
        is logged and dropped: the run goes on without it."""
        try:
            self.storage.append(
                self.session_id,
                self.scope,
                log,
                json.dumps(record, separators=(",", ":")),
            )
        except OSError:
            logger.warning(
                "cannot record to the %s log of %s; dropped",
                log,
                self,
                exc_info=True,
            )

    async def read(self, log: Log) -> list[dict]:
        records = await self.storage.read(self.session_id, self.scope, log)
        return [json.loads(record) for record in records]

    async def read_messages(self) -> list[Message]:
        """The scope's messages. A last message cut off by a crash while it
        was written is skipped; one cut off anywhere else raises
        ValueError."""
        records = await self.storage.read(self.session_id, self.scope, Log.MESSAGES)
        messages = []
        for i, record in enumerate(records):
            try:
                messages.append(Message.model_validate_json(record))
            except ValueError as e:
                if i < len(records) - 1:
                    raise ValueError(f"Corrupt message {i + 1} in {self}: {e}") from e
                logger.warning(
                    "Skipping corrupt last message in %s (likely crash artifact): %s",
                    self,
                    e,
                )
        return messages

    def put_blob(self, text: str) -> str:
        """Keep text once per session and return its ref, "sha256:<hex>"."""
        ref = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
        try:
            self.storage.put_blob(self.session_id, ref, text)
        except OSError:
            logger.warning(
                "cannot save blob %s for %s; the ref may dangle",
                ref,
                self,
                exc_info=True,
            )
        return ref

    async def read_blob(self, ref: str) -> str:
        return await self.storage.read_blob(self.session_id, ref)

    def save_agent_meta(self, meta: dict) -> None:
        self.storage.save_agent_meta(self.session_id, self.scope, meta)

    async def agent_meta(self) -> dict | None:
        """The sub-agent's agent.json. None for the main agent."""
        if self.scope == MAIN_SCOPE:
            return None
        return await self.storage.read_agent_meta(self.session_id, self.scope)

    async def find_agent(self, agent_id: str) -> "Recording | None":
        """The recording of the session's sub-agent with this id, at any
        depth."""
        scope = await self.storage.find_agent(self.session_id, agent_id)
        if scope is None:
            return None
        return Recording(self.storage, self.session_id, scope)

    def state_dir(self) -> Path:
        return self.storage.state_dir(self.session_id, self.scope)

    def __repr__(self) -> str:
        where = f"/{self.scope}" if self.scope else ""
        return f"Recording({self.session_id}{where})"
