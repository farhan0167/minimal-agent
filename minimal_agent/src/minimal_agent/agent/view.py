"""SessionView — the session as seen from inside.

The *outside* view of a session is `Session`/`SessionManager` (create, load,
list). The *plumbing* is `Scope` (how a session records itself). This module
is the third view: what code running **within** a session sees — its
identity, its conversation so far, a place to remember things, a way to be
observed, a way to spawn children.

One view is minted alongside every `Context` (in `Scope.new_context()`) and
handed to tools as `ToolContext.session`, and to the built-in variables the
prompt is rendered with. Everything session-specific reaches extension code
through it — never through a tool's constructor, which would be agent-level
state shared across every session that agent serves.

Each field is a *facet*: the narrowest interface that serves its consumer.
The transcript is structurally read-only, events are fire-and-forget, and
`state_dir` is a fenced-off directory the framework never touches. New
session-scoped capabilities land here as new fields, additively.
"""

import tempfile
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, overload

from ..llm.types import Message, ToolCall
from .wakeup import NoWakeup, WakeupFacet
from .workspace import Workspace

if TYPE_CHECKING:
    from ..files import Files
    from ..prompt import Value
    from ..shell import Shell
    from .message_store import MessageStore
    from .scope import Scope


class Transcript(Sequence[Message]):
    """Read-only view of the conversation so far.

    A `Sequence[Message]` over the store, with no mutating method. Writing
    to the conversation is the agent loop's job, exclusively: a source
    appending during `assemble()` — while `assemble()` is iterating that
    very store — is transcript corruption, and a tool appending directly
    bypasses the loop's yield contract. The read-only wrapper makes both
    unrepresentable rather than merely documented-against.

    The view is live, not a copy: it reflects the store as of each read,
    so a tool sees the messages that preceded it in the current turn.
    """

    def __init__(self, store: "MessageStore") -> None:
        self._store = store

    def __len__(self) -> int:
        return len(self._store)

    @overload
    def __getitem__(self, i: int) -> Message: ...

    @overload
    def __getitem__(self, i: slice) -> list[Message]: ...

    def __getitem__(self, i):
        return self._store.messages[i]

    def tool_calls(self, name: str | None = None) -> list[ToolCall]:
        """Every tool call in the conversation, oldest first.

        Optionally filtered by tool name — the recurring query ("what have
        I, this tool, done so far in this session?") shipped as a helper so
        every tool author doesn't rewrite the same scan.
        """
        calls: list[ToolCall] = []
        for msg in self._store.messages:
            for tc in msg.tool_calls or ():
                if name is None or tc.name == name:
                    calls.append(tc)
        return calls

    def __repr__(self) -> str:
        return f"Transcript({len(self)} messages)"


class SessionView:
    """The session as seen from inside.

    Handed to every tool invocation (`ToolContext.session`) and to the
    prompt's built-in variables. Facets, not internals.

    The pair worth keeping straight:

        workspace   where the agent *acts*: its files and shell, which the
                    app chooses for the session
        state_dir   where the agent *remembers*: a folder private to this
                    session
    """

    def __init__(
        self,
        *,
        scope: "Scope",
        session_id: str | None = None,
        workspace: Workspace | None = None,
        state_dir: Path | None = None,
        wakeup: WakeupFacet | None = None,
        variables: "Mapping[str, Value] | None" = None,
    ) -> None:
        self._scope = scope
        self._variables = MappingProxyType(dict(variables or {}))
        self._session_id = session_id
        self._workspace = workspace if workspace is not None else Workspace()
        # None ⇒ unrecorded: state_dir lazily mints a tempdir on first use.
        self._state_dir = state_dir
        self._transcript = Transcript(scope.store)
        self._wakeup = wakeup if wakeup is not None else NoWakeup()

    @property
    def id(self) -> str | None:
        """This session's id, or None for a bare (unrecorded) context."""
        return self._session_id

    @property
    def variables(self) -> "Mapping[str, Value]":
        """The host's variables, given when the session was created,
        read-only. A sub-agent's view has none unless its tool passes them
        on."""
        return self._variables

    @property
    def workspace(self) -> Workspace:
        """The session's files and shell."""
        return self._workspace

    @property
    def files(self) -> "Files | None":
        """The session's files, or None when its agent has none."""
        return self._workspace.files

    @property
    def shell(self) -> "Shell | None":
        """The session's shell, or None when its agent has none."""
        return self._workspace.shell

    @property
    def transcript(self) -> Transcript:
        """The conversation so far, read-only."""
        return self._transcript

    @property
    def events(self):
        """The observability seam. `emit()` is fire-and-forget and never
        raises, so user code can emit custom events into `events.jsonl` and
        every extra sink alongside the framework's own trace."""
        return self._scope.events

    @property
    def state_dir(self) -> Path:
        """Per-session user land — where the agent remembers.

        Recorded sessions: the folder the Storage gives the scope
        (FileStorage: `<session folder>/state/`), created on first access
        and re-attached by `load_session()`, so a note written in run 1 is
        readable in run 40. Bare contexts: a lazily created tempdir —
        scratch, evaporates, byte-identical behavior otherwise.

        Always a real, writable directory: callers never branch on None.
        The framework never reads, writes, migrates, or garbage-collects
        anything under it. That fence is what keeps the rest of the session
        directory private and evolvable.
        """
        if self._state_dir is None:
            # Unrecorded: scratch space with the same shape, no durability.
            # Best-effort cleanup is the OS tempdir policy's business.
            self._state_dir = Path(tempfile.mkdtemp(prefix="minimal-agent-state-"))
        self._state_dir.mkdir(parents=True, exist_ok=True)
        return self._state_dir

    @property
    def wakeup(self) -> WakeupFacet:
        """Book a time for the session to carry on. Only a host that can
        resume the session later provides one; everywhere else, sub-agents
        included, schedule() raises WakeupUnavailable."""
        return self._wakeup

    def spawn(
        self,
        *,
        spawned_by: str,
        task: str,
        tool_call_id: str | None = None,
    ) -> AbstractContextManager["Scope"]:
        """Open a recorded home for a nested agent.

        Yields the child `Scope`, whose `new_context()` builds the
        sub-agent's Context (carrying the child's own view: child transcript,
        child state_dir, same emitter tree). This is the one sanctioned route
        from extension code back into the recording tree — `spawn_agents` is
        the reference implementation.
        """
        return self._scope.child(
            spawned_by=spawned_by, task=task, tool_call_id=tool_call_id
        )

    def __repr__(self) -> str:
        return (
            f"SessionView(session_id={self._session_id!r}, "
            f"workspace={self._workspace!r}, "
            f"transcript={len(self._transcript)} messages)"
        )
