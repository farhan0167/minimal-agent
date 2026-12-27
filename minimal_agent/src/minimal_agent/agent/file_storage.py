"""FileStorage: sessions as folders of files, the default Storage."""

import json
import logging
import os
import shutil
from pathlib import Path

from .meta import SessionMeta
from .storage import MAIN_SCOPE, BlobNotFoundError, Log, SessionNotFoundError

logger = logging.getLogger(__name__)

DEFAULT_SESSIONS_DIR = Path(".minimal_agent/sessions")

SESSION_FILE = "session.json"
OWNER_FILE = "agent_type.json"
AGENT_FILE = "agent.json"


class FileStorage:
    """One folder per session under folder:

        <session_id>/
            session.json       its SessionMeta
            agent_type.json    the registered agent that owns it
            messages.jsonl     the main agent's logs, one record per line
            events.jsonl
            runs.jsonl
            calls.jsonl
            blobs/<sha256>     shared by every agent in the session
            state/             SessionView.state_dir
            agents/<agent_id>/ a sub-agent: agent.json, its own logs,
                               state/ and agents/

    Writes go straight to the files, so flush() does nothing. One process
    at a time; use PostgresStorage for more.
    """

    def __init__(self, folder: str | Path = DEFAULT_SESSIONS_DIR) -> None:
        self.folder = Path(folder)
        self._known_blobs: set[tuple[str, str]] = set()

    def save_session(self, meta: SessionMeta) -> None:
        path = self._dir(meta.session_id) / SESSION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta.to_dict(), indent=2) + "\n")

    async def read_session(self, session_id: str) -> SessionMeta:
        path = self._dir(session_id) / SESSION_FILE
        if not path.exists():
            raise SessionNotFoundError(f"No session {session_id!r} in {self.folder}")
        return SessionMeta.from_dict(json.loads(path.read_text()))

    async def list_sessions(self) -> list[SessionMeta]:
        sessions = []
        if not self.folder.exists():
            return sessions
        for path in self.folder.glob(f"*/{SESSION_FILE}"):
            try:
                sessions.append(SessionMeta.from_dict(json.loads(path.read_text())))
            except (KeyError, ValueError, OSError):
                logger.debug("skipping unreadable session %s", path, exc_info=True)
        sessions.sort(key=lambda meta: meta.updated_at, reverse=True)
        return sessions

    async def delete_session(self, session_id: str) -> None:
        shutil.rmtree(self._dir(session_id), ignore_errors=True)
        self._known_blobs = {k for k in self._known_blobs if k[0] != session_id}

    def save_agent_name(self, session_id: str, name: str) -> None:
        path = self._dir(session_id) / OWNER_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent_type": name}))

    async def read_agent_name(self, session_id: str) -> str | None:
        path = self._dir(session_id) / OWNER_FILE
        if not path.exists():
            return None
        return json.loads(path.read_text())["agent_type"]

    def append(self, session_id: str, scope: str, log: Log, record: str) -> None:
        path = self._dir(session_id, scope) / f"{log}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(record + "\n")

    async def read(self, session_id: str, scope: str, log: Log) -> list[str]:
        path = self._dir(session_id, scope) / f"{log}.jsonl"
        if not path.exists():
            return []
        return [line for line in path.read_text().splitlines() if line.strip()]

    def save_agent_meta(self, session_id: str, scope: str, meta: dict) -> None:
        path = self._dir(session_id, scope) / AGENT_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta, indent=2) + "\n")

    async def read_agent_meta(self, session_id: str, scope: str) -> dict | None:
        path = self._dir(session_id, scope) / AGENT_FILE
        if not path.exists():
            return None
        return json.loads(path.read_text())

    async def find_agent(self, session_id: str, agent_id: str) -> str | None:
        session_dir = self._dir(session_id)
        for path in session_dir.glob(f"**/agents/{agent_id}/{AGENT_FILE}"):
            meta = json.loads(path.read_text())
            if meta.get("agent_id") == agent_id:
                scope_dir = path.parent.relative_to(session_dir)
                return "/".join(scope_dir.parts[1::2])
        return None

    def put_blob(self, session_id: str, ref: str, text: str) -> None:
        if (session_id, ref) in self._known_blobs:
            return
        path = self._blob_path(session_id, ref)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f".{path.name}.tmp")
            temp.write_text(text)
            os.replace(temp, path)
        self._known_blobs.add((session_id, ref))

    async def read_blob(self, session_id: str, ref: str) -> str:
        path = self._blob_path(session_id, ref)
        if not path.exists():
            raise BlobNotFoundError(f"blob {ref!r} not found in {path.parent}")
        return path.read_text()

    def state_dir(self, session_id: str, scope: str) -> Path:
        return self._dir(session_id, scope) / "state"

    async def flush(self) -> None:
        pass

    def _dir(self, session_id: str, scope: str = MAIN_SCOPE) -> Path:
        path = self.folder / session_id
        for agent_id in scope.split("/") if scope else []:
            path = path / "agents" / agent_id
        return path

    def _blob_path(self, session_id: str, ref: str) -> Path:
        return self._dir(session_id) / "blobs" / ref.removeprefix("sha256:")
