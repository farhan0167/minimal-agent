"""Per-call harness context passed into every tool invocation.

See [.claude/specifications/tool-system.md](../.claude/specifications/tool-system.md)
for the design rules. Rule: no field lands here speculatively. Each one
arrives with the first tool that genuinely needs it.

The rule the two carriers encode:
    session-scoped capability → a SessionView facet (ctx.session)
    call-scoped payload       → a ToolContext field
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Optional

from ..llm.types import ToolCall

if TYPE_CHECKING:
    from ..agent.view import SessionView
    from ..llm import LLM


class Permission(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    PENDING = "pending"
    """Not decided yet: the call isn't run and the run pauses after the
    batch, until the host applies the decision."""


@dataclass(frozen=True)
class PermissionRequest:
    """A tool call that needs the user's permission. description is the
    tool's permission_description(), for showing to the user."""

    tool_call: ToolCall
    description: str


PermissionCallback = Callable[[PermissionRequest], Awaitable[Permission]]

# Signature: (question, options, multiple) → the user's answer; with
# multiple, the picked options joined by ", ". For hosts where the user is
# right there, such as a terminal.
AskCallback = Callable[[str, list[str], bool], Awaitable[str]]


def _bare_session() -> "SessionView":
    # Deferred import: tools/ must not import from agent/ at module level
    # (agent/ imports tools/ — a top-level import here would be a cycle).
    from ..agent.scope import NullScope
    from ..agent.view import SessionView

    return SessionView(scope=NullScope())


@dataclass
class ToolContext:
    """Cross-cutting side-channel for tool execution.

    Fields are added as concrete tools need them. The parameter exists on
    `BaseTool.invoke` from the start so new fields can be added additively
    without changing every tool's signature.
    """

    permission_callback: Optional[PermissionCallback] = field(default=None)
    # Set by a host that can ask the user and wait for the answer; ask_user
    # uses it. Without one, ask_user pauses the session instead.
    ask_callback: Optional[AskCallback] = field(default=None)
    # The session this tool call is running in, as seen from inside: its
    # files and shell (ctx.session.files, ctx.session.shell), the
    # conversation so far (ctx.session.transcript), a
    # per-session directory to remember things in (ctx.session.state_dir),
    # the event seam, and spawn() for tools that run their own agent:
    #     with ctx.session.spawn(spawned_by=self.name, task=...,
    #                            tool_call_id=ctx.tool_call_id) as scope: ...
    # Everything session-specific arrives here, per call — never through a
    # tool's constructor, which is agent-level state shared across every
    # session that agent serves. Defaults to a bare view, so bare
    # ToolContexts run unrecorded with tempdir-backed state.
    session: "SessionView" = field(default_factory=_bare_session)
    # Id of the tool call being dispatched — stamped by the dispatcher so
    # tools can link child scopes to the exact call that spawned them.
    tool_call_id: Optional[str] = field(default=None)
    # Set it to pause the session: the run ends once the current tool batch
    # finishes, with status SUSPENDED. Shared by every call in the run;
    # see Agent.run(suspend=...).
    suspend: asyncio.Event = field(default_factory=asyncio.Event)
    # The LLM this run is on: the agent's own, or the one the run was given
    # (Agent.run(llm=...)). spawn_agents runs its sub-agents on it.
    llm: Optional["LLM"] = field(default=None)
