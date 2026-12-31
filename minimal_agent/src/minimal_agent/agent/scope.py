"""Scope — a node in the session's recording tree.

How a session *records itself*: plumbing, not application surface. Code
running inside a session sees `SessionView` ([view.py](view.py)) instead —
`Scope` reaches extension code only as what `session.spawn()` yields.

The uniform handle every recorded context hangs off. The session root is a
scope; any tool can mint a *child scope* for an agent it is about to run
(`ctx.session.spawn(...)`), which allocates `agents/a-<id>/` under the current
scope with the identical artifact kit — transcript, trace, audit — linked
bidirectionally to its parent. Recording a whole tree of agents is
structural, not optional.

Two implementations, and only two:

- `RecordedScope` — bound to a `Recording` (one scope's records in a
  `Storage`). Built by `SessionManager` for the session root; `child()`
  builds another for the sub-agent, whose blobs are the session's (content
  addressing makes cross-scope dedup free), forwarding usage to the root
  totals.
- `NullScope` — for bare (unrecorded) contexts. Emitter with zero sinks,
  in-memory store, children are NullScopes. No `None` checks anywhere.

Child scopes are immutable *records of runs*, never resumable conversations.
Everything here is best-effort: a child whose agent.json can't be written
degrades to a NullScope with a warning — the sub-agent still runs, the
trail degrades. See
[.claude/specifications/scopes-and-session-management.md](../.claude/specifications/scopes-and-session-management.md).
"""

import asyncio
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import uuid4

from ..events import (
    AgentEnd,
    AgentEndStatus,
    AgentSpawn,
    CallRequest,
    CallResponse,
    Envelope,
    EventEmitter,
    RunStart,
    Sink,
)
from ..llm.types import Usage
from .message_store import MessageStore
from .meta import LastCall
from .sinks import CallLogSink, RunLogSink, TraceSink
from .storage import Recording

if TYPE_CHECKING:
    from ..prompt import Value
    from ..prompt.template import PromptTemplate
    from .context import Context
    from .wakeup import WakeupFacet
    from .workspace import Workspace

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class UsageTotals:
    """Mutable usage accumulator with change notification.

    The root scope's totals are the session's: every scope in the tree
    forwards its per-call usage here, and the Session subscribes to write
    the running total through to session.json.
    """

    def __init__(self) -> None:
        self.usage: Usage | None = None
        self._listeners: list[Callable[[Usage], None]] = []

    def subscribe(self, fn: Callable[[Usage], None]) -> None:
        """Register a listener called with the running total after each add."""
        self._listeners.append(fn)

    def add(self, usage: Usage) -> None:
        if self.usage is None:
            self.usage = usage.model_copy()
        else:
            self.usage = Usage(
                prompt_tokens=self.usage.prompt_tokens + usage.prompt_tokens,
                completion_tokens=self.usage.completion_tokens
                + usage.completion_tokens,
                total_tokens=self.usage.total_tokens + usage.total_tokens,
            )
        for fn in self._listeners:
            try:
                fn(self.usage)
            except Exception:
                logger.debug("usage listener %r failed; continuing", fn, exc_info=True)


class ScopeMetaSink:
    """Per-scope observer riding the scope's own emitter.

    Captures the agent fingerprint from run.start (for agent.json) and
    accumulates usage from call.response into the scope's totals — and
    forwards it to the session root's totals, so session.json truthfully
    includes every nested agent. Accounting is a sink, not a host callback.

    Each of this scope's own calls (not its children's) is also reported to
    the call listeners as a LastCall, before the totals are added to, and
    each of its runs' prompts to the prompt listeners.
    """

    def __init__(
        self, totals: UsageTotals, root_totals: UsageTotals | None = None
    ) -> None:
        self.model: str | None = None
        self.backend: str | None = None
        self._totals = totals
        self._root_totals = root_totals
        self._store_len = 0
        self.call_listeners: list[Callable[[LastCall], None]] = []
        self.prompt_listeners: list[Callable[[str], None]] = []

    def handle(self, envelope: Envelope) -> None:
        if isinstance(envelope.event, RunStart):
            self.model = envelope.event.model
            self.backend = envelope.event.backend
            if envelope.event.system_prompt is not None:
                for listener in self.prompt_listeners:
                    listener(envelope.event.system_prompt)
        elif isinstance(envelope.event, CallRequest):
            self._store_len = envelope.event.store_len
        elif isinstance(envelope.event, CallResponse) and envelope.event.usage:
            usage = Usage(**envelope.event.usage)
            last_call = LastCall(
                prompt_tokens=usage.prompt_tokens, store_len=self._store_len
            )
            for listener in self.call_listeners:
                listener(last_call)
            self._totals.add(usage)
            if self._root_totals is not None:
                self._root_totals.add(usage)


@runtime_checkable
class Scope(Protocol):
    """A node in the session's recording tree."""

    events: EventEmitter
    store: MessageStore

    def new_context(
        self,
        *,
        prompt: "PromptTemplate | str | None" = None,
        variables: "Mapping[str, Value] | None" = None,
        workspace: "Workspace | None" = None,
        context_cls: type["Context"] | None = None,
    ) -> "Context": ...

    def child(
        self,
        *,
        spawned_by: str,
        task: str,
        tool_call_id: str | None = None,
    ) -> AbstractContextManager["Scope"]: ...

    def children_of(self, tool_call_id: str | None) -> list[str]: ...

    async def flush(self) -> None:
        """Save what the scope has recorded so far."""
        ...


class NullScope:
    """The unrecorded scope — zero sinks, in-memory store, Null children.

    Behavior of everything built on it is byte-identical to a recorded
    scope; nothing is ever written.
    """

    def __init__(self) -> None:
        self.events = EventEmitter(sinks=[])
        self.store = MessageStore()

    def new_context(
        self,
        *,
        prompt: "PromptTemplate | str | None" = None,
        variables: "Mapping[str, Value] | None" = None,
        workspace: "Workspace | None" = None,
        context_cls: type["Context"] | None = None,
    ) -> "Context":
        from .context import Context
        from .view import SessionView

        # The degraded view: no session id, tempdir-backed state
        # (state_dir=None ⇒ lazily minted). Extension code cannot tell
        # the difference except that nothing durable is written.
        cls = context_cls or Context
        return cls(
            prompt=prompt,
            variables=variables,
            scope=self,
            workspace=workspace,
            session=SessionView(scope=self, workspace=workspace, variables=variables),
        )

    @contextmanager
    def child(
        self,
        *,
        spawned_by: str,
        task: str,
        tool_call_id: str | None = None,
    ) -> "Iterator[Scope]":
        yield NullScope()

    def children_of(self, tool_call_id: str | None) -> list[str]:
        return []

    async def flush(self) -> None:
        pass


class RecordedScope:
    """A scope bound to a Recording — the artifact kit lives there.

    The root scope records the session's main agent; a child records a
    sub-agent under `<parent scope>/<agent_id>`. Sinks are per-scope
    instances writing to per-scope logs: concurrency safety across sibling
    scopes is isolation, not locking.
    """

    def __init__(
        self,
        recording: Recording,
        *,
        root_totals: UsageTotals | None = None,
        store: MessageStore | None = None,
        extra_sinks: list[Sink] | None = None,
    ) -> None:
        self.recording = recording
        self._extra_sinks = list(extra_sinks) if extra_sinks else []
        self.totals = UsageTotals()
        # Root scope (root_totals=None): its own totals ARE the session's.
        self._root_totals = root_totals if root_totals is not None else self.totals
        self._meta_sink = ScopeMetaSink(self.totals, root_totals)
        self.events = EventEmitter(
            sinks=[
                TraceSink(recording),
                RunLogSink(recording),
                CallLogSink(recording),
                self._meta_sink,
                *self._extra_sinks,
            ]
        )
        self.store = (
            store if store is not None else MessageStore(save=recording.save_message)
        )
        # agent_ids of children, keyed by the tool_call_id that spawned them —
        # read back by the dispatcher to stamp tool.end with its children.
        self._spawned: dict[str | None, list[str]] = {}

    def new_context(
        self,
        *,
        prompt: "PromptTemplate | str | None" = None,
        variables: "Mapping[str, Value] | None" = None,
        workspace: "Workspace | None" = None,
        context_cls: type["Context"] | None = None,
        wakeup: "WakeupFacet | None" = None,
    ) -> "Context":
        from .context import Context
        from .view import SessionView

        # state_dir is user land: the framework never reads, writes, or
        # migrates anything under it. Each scope has its own, so a
        # sub-agent's state is private to it — the same way its transcript
        # already is.
        cls = context_cls or Context
        return cls(
            prompt=prompt,
            variables=variables,
            scope=self,
            workspace=workspace,
            session=SessionView(
                scope=self,
                session_id=self.recording.session_id,
                workspace=workspace,
                state_dir=self.recording.state_dir(),
                wakeup=wakeup,
                variables=variables,
            ),
        )

    def children_of(self, tool_call_id: str | None) -> list[str]:
        return list(self._spawned.get(tool_call_id, []))

    def subscribe_calls(self, fn: Callable[[LastCall], None]) -> None:
        """Call fn after each of this scope's own LLM calls that reported
        usage, before the totals' listeners hear of it."""
        self._meta_sink.call_listeners.append(fn)

    def subscribe_prompts(self, fn: Callable[[str], None]) -> None:
        """Have fn called with the prompt of each run this scope starts
        (not its children's)."""
        self._meta_sink.prompt_listeners.append(fn)

    async def flush(self) -> None:
        await self.recording.storage.flush()

    @contextmanager
    def child(
        self,
        *,
        spawned_by: str,
        task: str,
        tool_call_id: str | None = None,
    ) -> "Iterator[Scope]":
        """Open a recorded home for a nested agent.

        On entry: allocates the child's recording, writes agent.json, emits
        agent.spawn on THIS emitter. On exit — always, even when the body
        raises or is cancelled — emits agent.end with a truthful status and
        finalizes agent.json. If agent.json cannot be written, degrades to
        a NullScope: the sub-agent still runs, unrecorded.
        """
        agent_id = "a-" + uuid4().hex[:8]
        recording = self.recording.child(agent_id)
        meta: dict = {
            "agent_id": agent_id,
            "spawned_by": spawned_by,
            "task": task,
            "parent": {
                "session_id": self.recording.session_id,
                "run_id": self.events.run_id,
                "call_id": self.events.call_id,
                "tool_call_id": tool_call_id,
            },
            "created_at": _utc_now_iso(),
        }
        try:
            recording.save_agent_meta(meta)
        except OSError:
            logger.warning(
                "cannot record sub-agent %s; it runs unrecorded",
                recording,
                exc_info=True,
            )
            yield NullScope()
            return

        child = RecordedScope(
            recording,
            root_totals=self._root_totals,
            extra_sinks=self._extra_sinks,
        )
        self._spawned.setdefault(tool_call_id, []).append(agent_id)
        self.events.emit(
            AgentSpawn(
                agent_id=agent_id,
                spawned_by=spawned_by,
                task=task,
                tool_call_id=tool_call_id,
            )
        )

        t0 = time.monotonic()
        status = AgentEndStatus.COMPLETED
        try:
            yield child
        except (GeneratorExit, asyncio.CancelledError):
            status = AgentEndStatus.ABANDONED
            raise
        except BaseException:
            status = AgentEndStatus.ERROR
            raise
        finally:
            usage = child.totals.usage
            self.events.emit(
                AgentEnd(
                    agent_id=agent_id,
                    status=status,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    usage=usage.model_dump() if usage else None,
                )
            )
            meta.update(
                {
                    "model": child._meta_sink.model,
                    "backend": child._meta_sink.backend,
                    "ended_at": _utc_now_iso(),
                    "status": str(status),
                    "usage": usage.model_dump() if usage else None,
                }
            )
            try:
                recording.save_agent_meta(meta)
            except OSError:
                logger.warning(
                    "cannot finish agent.json of %s", recording, exc_info=True
                )
