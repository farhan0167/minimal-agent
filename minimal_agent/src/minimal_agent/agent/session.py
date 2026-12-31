"""Session — the user-facing root of a recording tree.

`Session` owns identity metadata, usage rollup, and the root `Scope`'s
Context. Persistence policy — which Storage keeps sessions, which sinks
record them — belongs to `SessionManager`; how a Storage lays its records
out is its own business (FileStorage: a folder per session).

Child scopes (sub-agents) are immutable records of nested-agent runs,
never sessions: not resumable, not listed, no config validation. See
[.claude/specifications/scopes-and-session-management.md](../.claude/specifications/scopes-and-session-management.md).
"""

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..events import SessionCreated, SessionLoaded, Sink
from ..llm.types import Message, Usage
from ..prompt import Value
from ..prompt.template import PromptTemplate, check_variables
from .context import Context
from .file_storage import DEFAULT_SESSIONS_DIR, FileStorage
from .message_store import MessageStore
from .meta import LastCall, SessionMeta
from .scope import RecordedScope
from .storage import BlobNotFoundError, Recording, Storage
from .wakeup import WakeupFacet
from .workspace import Workspace

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_SESSIONS_DIR",
    "Session",
    "SessionConfigMismatchError",
    "SessionManager",
    "SessionMeta",
]


def _qualname(cls: type) -> str:
    """The persisted spelling of a Context class — its import path.

    The default is the real `Context`, never a sentinel, so a default
    session stamps a real class name and compares against the same string
    on load: one spelling of the default, on disk and in memory.
    """
    return f"{cls.__module__}.{cls.__qualname__}"


class SessionConfigMismatchError(Exception):
    """Raised when resuming a session with a different Context class."""


class Session:
    """One conversation: meta + the root scope's Context.

    Usage accounting is automatic — the session subscribes to the root
    scope's totals, which every scope in the tree forwards to, so the
    saved metadata reflects the true cost including nested agents. Hosts
    never call an accounting method.
    """

    def __init__(
        self,
        *,
        meta: SessionMeta,
        context: Context,
        storage: Storage,
        scope: RecordedScope,
    ) -> None:
        self._meta = meta
        self._context = context
        self._storage = storage
        self._scope = scope
        scope.subscribe_calls(self._on_call)
        scope.subscribe_prompts(self._on_prompt)
        scope.totals.subscribe(self._on_usage)

    @property
    def session_id(self) -> str:
        return self._meta.session_id

    @property
    def context(self) -> Context:
        return self._context

    @property
    def scope(self) -> RecordedScope:
        """The root of this session's recording tree."""
        return self._scope

    @property
    def model(self) -> str:
        """The model this session runs on: the agent's own at creation,
        then whatever set_model() last chose."""
        return self._meta.model

    @property
    def backend(self) -> str:
        return self._meta.backend

    def set_model(self, *, backend: str, model: str) -> None:
        """Choose the model and backend for this session's next runs. A
        host passes the matching LLM to Agent.run(llm=...); the session
        only records the choice."""
        if backend == self._meta.backend and model == self._meta.model:
            return
        self._meta.backend = backend
        self._meta.model = model
        self._meta.updated_at = datetime.now(tz=timezone.utc)
        self._save_metadata()

    @property
    def created_at(self) -> datetime:
        return self._meta.created_at

    @property
    def updated_at(self) -> datetime:
        return self._meta.updated_at

    @property
    def usage(self) -> Usage | None:
        return self._meta.usage

    @property
    def variables(self) -> Mapping[str, Value]:
        """The host's variables, given when the session was created."""
        return self._meta.variables

    async def flush(self) -> None:
        """Save everything the session has recorded so far. Agent.run()
        flushes after each step; call this after adding messages outside a
        run. Does nothing on FileStorage, which saves as it goes."""
        await self._storage.flush()

    def _on_call(self, last_call: LastCall) -> None:
        """Root-scope call listener: keep the main agent's latest call. Saved
        by _on_usage, which the same call.response triggers right after."""
        self._meta.last_call = last_call

    def _on_prompt(self, prompt: str) -> None:
        """Root-scope prompt listener: keep the prompt the run started with,
        and what it was rendered from, for load_session() to reuse."""
        ref = self._scope.recording.put_blob(prompt)
        template = self._context.template
        sha256 = template.sha256 if template is not None else None
        if (ref, sha256) != (self._meta.prompt_blob, self._meta.template_sha256):
            self._meta.prompt_blob = ref
            self._meta.template_sha256 = sha256
            self._save_metadata()

    def _on_usage(self, total: Usage) -> None:
        """Root-totals listener: mirror the running total into the metadata."""
        self._meta.usage = total.model_copy()
        self._meta.updated_at = datetime.now(tz=timezone.utc)
        self._save_metadata()

    def _save_metadata(self) -> None:
        self._storage.save_session(self._meta)


class SessionManager:
    """Persistence policy — which Storage keeps sessions and how they are
    recorded.

    Agents hold one (a default is constructed when none is given) and
    delegate their session factories to it; hosts construct one explicitly
    only to change policy:

        manager = SessionManager(base_dir=Path("/var/lib/app/sessions"))
        agent = Agent(llm, tools, session_manager=manager)

    base_dir is where FileStorage keeps session folders. Pass storage
    instead to keep sessions elsewhere, such as PostgresStorage.
    """

    def __init__(
        self,
        *,
        storage: Storage | None = None,
        base_dir: Path | None = None,
        extra_sinks: list[Sink] | None = None,
    ) -> None:
        if storage is not None and base_dir is not None:
            raise ValueError("Pass storage or base_dir, not both")
        self._storage = storage or FileStorage(base_dir or DEFAULT_SESSIONS_DIR)
        # Appended to every scope's emitter in every session this manager
        # creates — the seam for live UI feeds, OTel exporters, etc.
        self._extra_sinks = list(extra_sinks) if extra_sinks else []

    @property
    def storage(self) -> Storage:
        return self._storage

    async def create_session(
        self,
        *,
        model: str,
        backend: str,
        prompt: PromptTemplate | str | None = None,
        variables: Mapping[str, Value] | None = None,
        context_cls: type[Context] = Context,
        workspace: Callable[[str], Workspace] | None = None,
    ) -> Session:
        """Start a new session and save it.

        Takes the prompt template, never a rendered prompt: the Context
        renders it at the start of the session's first run. variables are
        the host's, saved with the session and rendered with the prompt;
        raises TypeError or ValueError, naming the variable, for one that
        isn't plain data or has a built-in's name. The Context class is
        saved, because resuming under a different projection silently
        changes what the model sees.

        workspace gives the session its Workspace from its id; without it
        the session has no files and no shell.
        """
        variables = dict(variables or {})
        check_variables(variables)
        now = datetime.now(tz=timezone.utc)
        meta = SessionMeta(
            session_id=now.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:4],
            model=model,
            backend=backend,
            created_at=now,
            updated_at=now,
            context_cls=_qualname(context_cls),
            variables=variables,
        )

        scope = self._root_scope(meta.session_id)
        context = scope.new_context(
            prompt=prompt,
            variables=variables,
            workspace=workspace(meta.session_id) if workspace else None,
            context_cls=context_cls,
        )

        session = Session(
            meta=meta, context=context, storage=self._storage, scope=scope
        )
        session._save_metadata()
        scope.events.emit(SessionCreated())
        await self._storage.flush()
        return session

    async def load_session(
        self,
        session_id: str,
        *,
        prompt: PromptTemplate | str | None = None,
        context_cls: type[Context] = Context,
        workspace: Callable[[str], Workspace] | None = None,
        wakeup: WakeupFacet | None = None,
    ) -> Session:
        """Resume a saved session.

        Validates that the current Context class matches what the session
        was created with, and raises SessionConfigMismatchError if not:
        resuming a windowed session under the plain Context would ship the
        entire transcript to the LLM, and the reverse would silently truncate
        history the caller believes is live. The model and backend are not
        checked: they are the session's own choice (Session.set_model).

        The prompt the session last rendered is reused while prompt is the
        template it was rendered from, so resuming doesn't change what the
        model sees. Otherwise — a new template, or a session that never
        rendered one — the prompt is rendered at the next run, with the
        session's saved variables. workspace is as in create_session().

        The transcript is repaired as MessageStore.resume() describes.
        wakeup becomes the view's wakeup facet; see SessionView.wakeup.
        """
        meta = await self.read_meta(session_id)

        current_cls = _qualname(context_cls)
        if meta.context_cls != current_cls:
            raise SessionConfigMismatchError(
                "Cannot resume session with a different Context class: "
                f"context_cls: session={meta.context_cls!r}, current={current_cls!r}"
            )

        recording = self.recording(session_id)
        store = MessageStore.resume(
            await recording.read_messages(), save=recording.save_message
        )
        scope = self._root_scope(session_id, store=store)
        context = scope.new_context(
            prompt=prompt,
            variables=meta.variables,
            workspace=workspace(session_id) if workspace else None,
            context_cls=context_cls,
            wakeup=wakeup,
        )
        template = context.template
        if (
            meta.prompt_blob is not None
            and template is not None
            and meta.template_sha256 == template.sha256
        ):
            try:
                context.restore_prompt(await recording.read_blob(meta.prompt_blob))
            except BlobNotFoundError:
                logger.warning(
                    "session %s's saved prompt is missing; rendering it again",
                    session_id,
                )
        if meta.last_call is not None:
            context.restore_last_call(meta.last_call)
        scope.events.emit(
            SessionLoaded(
                message_count=len(store),
                healed=list(store.healing_actions),
            )
        )

        return Session(meta=meta, context=context, storage=self._storage, scope=scope)

    async def read_meta(self, session_id: str) -> SessionMeta:
        """Read a session's metadata without loading its messages.

        The cheap peek for hosts that need e.g. the model before deciding
        how to resume a session. Raises
        SessionNotFoundError if the session doesn't exist.
        """
        return await self._storage.read_session(session_id)

    async def read_messages(self, session_id: str) -> list[Message]:
        """Read a session's stored transcript without resuming it.

        The read-only counterpart to load_session(): no config validation —
        a session recorded under a custom Context class stays inspectable
        without importing that class — no Context, and no events emitted, so
        inspection never writes to the session's records. Returns the
        messages as recorded (the store, not any projection): a Context that
        elides history shapes what the *model* sees, never what a reader of
        the conversation sees. Nothing is repaired: a run may be going, so a
        trailing user message is an answer still being written. Raises
        SessionNotFoundError if the session doesn't exist.
        """
        await self.read_meta(session_id)
        return await self.recording(session_id).read_messages()

    async def list_sessions(self) -> list[SessionMeta]:
        """Every session, most recently updated first.

        A session whose metadata can't be read is left out: one corrupt (or
        pre-`context_cls`) session must not take down the listing of every
        other one. read_meta() and load_session() stay loud — there the
        caller named a specific session and deserves the error.
        """
        return await self._storage.list_sessions()

    async def delete_session(self, session_id: str) -> None:
        """Delete the session and everything recorded for it."""
        await self._storage.delete_session(session_id)

    def recording(self, session_id: str) -> Recording:
        """The records of the session's main agent, for minimal_agent.audit.
        Recording.find_agent() reaches its sub-agents."""
        return Recording(self._storage, session_id)

    def _root_scope(
        self, session_id: str, *, store: MessageStore | None = None
    ) -> RecordedScope:
        """Wire the artifact kit for a session root.

        Recording is default-on exactly where persistence is: every
        session-backed context records; only bare contexts don't.
        """
        return RecordedScope(
            self.recording(session_id), store=store, extra_sinks=self._extra_sinks
        )
