"""SessionView — the session as seen from inside.

The *outside* view of a session is `Session`/`SessionManager` (create, load,
list). The *plumbing* is `Scope` (how a session records itself). This module
is the third view: what code running **within** a session sees — its
identity, its conversation so far, its files and shell, a way to be
observed, a way to spawn children.

One view is minted alongside every `Context` (in `Scope.new_context()`) and
handed to tools as `ToolContext.session`, and to the built-in variables the
prompt is rendered with. Everything session-specific reaches extension code
through it — never through a tool's constructor, which would be agent-level
state shared across every session that agent serves.

Each field is a *facet*: the narrowest interface that serves its consumer.
The transcript is structurally read-only and events are fire-and-forget.
New session-scoped capabilities land here as new fields, additively.
"""

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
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
    """

    def __init__(
        self,
        *,
        scope: "Scope",
        session_id: str | None = None,
        workspace: Workspace | None = None,
        wakeup: WakeupFacet | None = None,
        variables: "Mapping[str, Value] | None" = None,
    ) -> None:
        self._scope = scope
        self._variables = MappingProxyType(dict(variables or {}))
        self._session_id = session_id
        self._workspace = workspace if workspace is not None else Workspace()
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
        sub-agent's Context (carrying the child's own view: child
        transcript, same emitter tree). This is the one sanctioned route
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
