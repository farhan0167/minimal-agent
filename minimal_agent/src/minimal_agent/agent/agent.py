"""Agent — owns the decide-act-observe loop.

The Agent owns its identity: behavior prompt, context sources, tools, and
LLM configuration. Sessions are instances of that identity — every session
created by an agent inherits its prompt.
"""

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ..context_sources import (
    AgentsMdSource,
    ContextSource,
    DirectoryTreeSource,
    GitStatusSource,
    SkillsContextSource,
    WakeupSource,
    WorkspaceSource,
)
from ..events import (
    CallError,
    CallFailed,
    CallResponse,
    RunEnd,
    RunEndStatus,
    RunStart,
)
from ..files import Files
from ..llm import (
    LLM,
    ContextLengthExceeded,
    Message,
    Role,
    StreamAccumulator,
    StreamChunk,
)
from ..llm.types import (
    ContentPart,
    LLMTool,
    ReasoningConfig,
    ReasoningEffort,
    ToolCall,
    Usage,
)
from ..shell import Shell
from ..skills import discover_skills
from ..tools import ToolContext, dispatch
from ..tools.base import BaseTool
from ..tools.builtin.skill import SkillTool
from ..tools.builtin.sleep import Sleep
from ..tools.context import AskCallback, PermissionCallback
from .context import Context
from .queue import MessageQueue
from .session import Session, SessionManager
from .wakeup import WakeupFacet
from .workspace import Workspace

OnUsageCallback = Callable[[Usage], None]

_DEFAULT_BEHAVIOR_PATH = Path(__file__).parent / "defaults" / "behavior.md"


def load_prompt(prompt: str | Path | None) -> str:
    """Resolve a prompt argument to a behavior prompt string.

    Part of constructing the Agent's identity:
    - Path → read the file
    - str → use as-is
    - None → load the default behavior.md
    """
    if prompt is None:
        return _DEFAULT_BEHAVIOR_PATH.read_text()
    if isinstance(prompt, Path):
        return prompt.read_text()
    return prompt


def _canonical_tools_json(tools: list[LLMTool]) -> str:
    """Canonical JSON of the tool schemas: sorted by name, sorted keys,
    compact separators — same schemas ⇒ same bytes ⇒ same blob."""
    return json.dumps(
        sorted((t.model_dump() for t in tools), key=lambda t: t["name"]),
        sort_keys=True,
        separators=(",", ":"),
    )


@dataclass
class _CallResult:
    """What one LLM call returned, filled in by _call_llm()."""

    text: str = ""
    reasoning: str | None = None
    tool_calls: list[ToolCall] | None = None
    usage: Usage | None = None


async def _call_llm(
    llm: LLM,
    messages: list[Message],
    tools: list[LLMTool],
    result: _CallResult,
    *,
    stream: bool,
    on_usage: Optional[OnUsageCallback],
    reasoning: bool,
    effort: ReasoningEffort | None,
) -> AsyncGenerator[StreamChunk, None]:
    """One LLM call, filling in `result`. Streaming, it yields each chunk as
    it arrives; otherwise it yields nothing. A ContextLengthExceeded is
    raised before the first chunk."""
    if stream:
        acc = StreamAccumulator()
        async for chunk in llm.stream(
            messages=messages,
            tools=tools,
            tool_choice="auto",
            reasoning=reasoning,
            effort=effort,
        ):
            acc.add(chunk)
            yield chunk
            # Usage rides the final chunk (include_usage is on by default in
            # the facade), not a separate response object.
            if chunk.usage:
                result.usage = chunk.usage
                if on_usage:
                    on_usage(chunk.usage)
        result.text = acc.text
        result.reasoning = acc.reasoning or None
        result.tool_calls = acc.tool_calls()
        return
    resp = await llm.generate(
        messages=messages,
        tools=tools,
        tool_choice="auto",
        reasoning=reasoning,
        effort=effort,
    )
    result.usage = resp.usage
    if on_usage and resp.usage:
        on_usage(resp.usage)
    result.text = resp.text
    result.reasoning = resp.reasoning
    result.tool_calls = resp.tool_calls


async def _added(context: Context, before: int) -> list[Message]:
    """The messages the context appended to its own store, such as a
    summary, since the store held `before`. Saved before they are returned."""
    added = context.store.messages[before:]
    if added:
        await context.scope.flush()
    return added


class _Toolset(NamedTuple):
    """The tools one run is given: a name lookup for dispatch, the schemas
    sent to the model, and their canonical JSON for run.start."""

    by_name: dict[str, BaseTool]
    llm_tools: list[LLMTool]
    tools_json: str


def _toolset(tools: list[BaseTool]) -> _Toolset:
    llm_tools = [t.as_llm_tool() for t in tools]
    return _Toolset(
        by_name={t.name: t for t in tools},
        llm_tools=llm_tools,
        tools_json=_canonical_tools_json(llm_tools),
    )


# Default context sources for the built-in software engineering agent.
_DEFAULT_CONTEXT_SOURCES: list[ContextSource] = [
    GitStatusSource(),
    DirectoryTreeSource(),
]


class Agent:
    def __init__(
        self,
        llm: LLM,
        tools: list[BaseTool],
        *,
        reasoning_config: ReasoningConfig | None = None,
        prompt: Union[str, Path, None] = None,
        context_sources: list[ContextSource] | None = None,
        context_cls: type[Context] = Context,
        max_turns: int = 10,
        files: Files | Callable[[str], Files] | None = None,
        shell: Shell | Callable[[str], Shell] | None = None,
        skills_from: Path | None = None,
        session_manager: SessionManager | None = None,
    ) -> None:
        """files and shell say what each session works on; leave one out
        and sessions have none. The file tools need files; run_shell and
        the job tools need a shell.

        files is a Files every session shares, such as LocalFiles(repo), or
        a function from a session's id to its Files, such as a folder per
        chat. shell is a Shell, such as LocalShell(repo), that each session
        gets its own copy of (Shell.for_session), or a function from a
        session's id to its Shell. See Agent.workspace().

        skills_from is a folder to find skills from: .minimal_agent/skills/
        there and in each folder above it, then ~/.minimal_agent/skills/.
        Without it the agent has no skills.
        """
        # Reasoning is agent-level config: attach the provider contract to the
        # LLM so every generate/stream carries it. Passing reasoning_config=...
        # here is equivalent to constructing LLM(..., reasoning_config=...)
        # yourself. (`reasoning` the name is reserved for run()'s per-run bool.)
        self._llm = (
            llm.construct_with_reasoning(reasoning_config)
            if reasoning_config is not None
            else llm
        )
        self._reasoning_config = reasoning_config
        # Identity lives here; persistence policy lives in the manager.
        # The default manager records under .minimal_agent/sessions.
        self._session_manager = (
            session_manager if session_manager is not None else SessionManager()
        )
        self._own_tools: dict[str, BaseTool] = {t.name: t for t in tools}
        self._mcp_tools: list[BaseTool] = []
        self._max_turns = max_turns
        self._behavior_prompt = load_prompt(prompt)
        self._context_cls = context_cls
        self._files = files
        self._shell = shell
        self._workspaces: dict[str, Workspace] = {}

        # Default prompt → default context sources.
        # Custom prompt → blank slate (user opts in).
        if context_sources is not None:
            resolved_sources = list(context_sources)
        elif prompt is None:
            resolved_sources = list(_DEFAULT_CONTEXT_SOURCES)
        else:
            resolved_sources = []

        # AGENTS.md rides alongside every agent, default or custom — it
        # augments the behavior prompt, never replaces it. Skipped when the
        # caller explicitly supplied their own sources.
        if context_sources is None:
            resolved_sources.append(AgentsMdSource())

        # Skill discovery: scan the filesystem once at construction, register
        # the SkillTool and inject the metadata list into the system prompt.
        if skills_from is not None:
            skills = discover_skills(skills_from)
            active = [s for s in skills if s.shadowed_by is None]
            if active:
                skill_tool = SkillTool(skills)
                self._own_tools[skill_tool.name] = skill_tool
                resolved_sources.append(SkillsContextSource(skills))

        if any(isinstance(t, Sleep) for t in tools):
            resolved_sources.append(WakeupSource())

        # The <workspace> block rides every identity, default or custom — first,
        # so the model reads where it is before any other context. The
        # Context of each session partitions the full list by placement.
        self._context_sources: list[ContextSource] = [
            WorkspaceSource(),
            *resolved_sources,
        ]

        # Carried on run.start (tools_json) so "when did a tool description
        # change?" is answerable from the session directory alone.
        self._toolset = _toolset(self.tools)

    @property
    def behavior_prompt(self) -> str:
        """The static identity prompt — config, never gathered."""
        return self._behavior_prompt

    @property
    def context_sources(self) -> list[ContextSource]:
        """All context sources (every placement), WorkspaceSource included."""
        return list(self._context_sources)

    @property
    def context_cls(self) -> type[Context]:
        """The Context class this agent's sessions are built from — the
        projection strategy, as identity. Read by SpawnAgents so a
        sub-agent's context is built from *its* agent's class, not its
        parent's."""
        return self._context_cls

    @property
    def session_manager(self) -> SessionManager:
        """The persistence policy this agent's session factories use."""
        return self._session_manager

    @session_manager.setter
    def session_manager(self, manager: SessionManager) -> None:
        """Rebind the persistence policy (e.g. a host consolidating all
        registered agents onto one store)."""
        self._session_manager = manager

    @property
    def llm(self) -> LLM:
        """The LLM this agent runs on, unless a run overrides it."""
        return self._llm

    @property
    def tools(self) -> list[BaseTool]:
        """The agent's own tools (with any registered by skill discovery),
        then its MCP tools."""
        own = list(self._own_tools.values())
        return own + [t for t in self._mcp_tools if t.name not in self._own_tools]

    def set_mcp_tools(self, tools: list[BaseTool]) -> list[str]:
        """Replace the agent's MCP tools, kept beside the tools it was built
        with. Runs that start after this get them; a run already going keeps
        the tools it started with. A tool named like one of the agent's own
        is left out; returns the names left out."""
        self._mcp_tools = list(tools)
        self._toolset = _toolset(self.tools)
        return [t.name for t in tools if t.name in self._own_tools]

    def workspace(self, session_id: str) -> Workspace:
        """The session's files and shell, made once per session in this
        process, so a shell keeps its state between runs."""
        workspace = self._workspaces.get(session_id)
        if workspace is None:
            workspace = Workspace(
                files=self._files_for(session_id), shell=self._shell_for(session_id)
            )
            self._workspaces[session_id] = workspace
        return workspace

    def _files_for(self, session_id: str) -> Files | None:
        if callable(self._files):
            return self._files(session_id)
        return self._files

    def _shell_for(self, session_id: str) -> Shell | None:
        if self._shell is None:
            return None
        if callable(self._shell):
            return self._shell(session_id)
        return self._shell.for_session(session_id)

    async def close_workspace(self, session_id: str) -> None:
        """Close the session's shell, which stops its jobs, and forget its
        workspace. SessionClient.delete() calls this."""
        workspace = self._workspaces.pop(session_id, None)
        if workspace is not None and workspace.shell is not None:
            await workspace.shell.close()

    async def create_session(
        self,
        *,
        backend: str | None = None,
        model: str | None = None,
    ) -> Session:
        """Create a new session carrying this agent's identity.

        Identity (behavior prompt, context sources) comes from the agent;
        persistence wiring comes from the attached SessionManager — callers
        state each exactly once. Passes identity, not a rendered prompt:
        SESSION sources gather at the context's first assemble(), inside
        the session.

        backend and model, given together, are the model the session starts
        on (see Session.set_model); by default the agent's own LLM.
        """
        if (backend is None) != (model is None):
            raise ValueError("backend and model go together")
        return await self._session_manager.create_session(
            model=model or self._llm.model,
            backend=backend or self._llm.backend,
            behavior_prompt=self._behavior_prompt,
            context_sources=self._context_sources,
            context_cls=self._context_cls,
            workspace=self.workspace,
        )

    async def load_session(
        self, session_id: str, *, wakeup: WakeupFacet | None = None
    ) -> Session:
        """Resume a session with this agent's identity re-attached.

        The system prompt is rebuilt fresh at the resumed context's first
        assemble() (rebuild, don't restore). Raises
        SessionConfigMismatchError if the session's Context class doesn't
        match this agent's. A session on another model resumes: the model is
        the session's choice (Session.set_model), passed to run() as an
        override.

        wakeup is for hosts that can resume the session later; see
        SessionView.wakeup.
        """
        return await self._session_manager.load_session(
            session_id,
            behavior_prompt=self._behavior_prompt,
            context_sources=self._context_sources,
            context_cls=self._context_cls,
            workspace=self.workspace,
            wakeup=wakeup,
        )

    def _llm_for_run(self, llm: LLM | None) -> LLM:
        if llm is None:
            return self._llm
        if self._reasoning_config is not None and llm.backend == self._llm.backend:
            return llm.construct_with_reasoning(self._reasoning_config)
        return llm

    async def run(
        self,
        context: Context,
        *,
        llm: LLM | None = None,
        stream: bool = False,
        on_usage: Optional[OnUsageCallback] = None,
        permission_callback: Optional[PermissionCallback] = None,
        ask_callback: AskCallback | None = None,
        queue: MessageQueue | None = None,
        stop: asyncio.Event | None = None,
        suspend: asyncio.Event | None = None,
        reasoning: bool = True,
        effort: ReasoningEffort | None = None,
    ) -> AsyncGenerator[Union[Message, StreamChunk], None]:
        """Run the agent loop, yielding each message as it's produced.

        The loop:
        1. Call LLM with context.assemble() + tool schemas. assemble()
           gathers RUN sources on the run's first call (begin_run() marks
           the boundary), CALL sources every call, and injects the blocks
           per the merge rule — the loop sends its output verbatim.
        2. Yield the assistant message.
        3. If tool calls present, dispatch each one, yield results.
        4. After the batch: end the run if `stop` is set, otherwise add
           any messages waiting in `queue`. If nothing was waiting, end the
           run if `suspend` is set.
        5. Repeat until no tool calls or max_turns exhausted.

        Yield contract:
            Non-streaming (default), each yield is a `Message`.
            Streaming (`stream=True`), each assistant turn first yields the
            incremental `StreamChunk`s as tokens arrive, then the committed
            assistant `Message` (the one added to context). Tool-result yields
            are always `Message`. Callers should `isinstance`-check to tell a
            live delta from a committed message.

        Model:
            llm: Runs this run on another LLM than the agent's own, such as
                the model a user picked for the session. run.start records
                the one used, and tools get it as ToolContext.llm. The
                agent's reasoning_config is applied to it when it is on the
                agent's own backend; on another backend it is used as given,
                because a reasoning config is written for one provider.

        Callbacks:
            on_usage: Called with the Usage from each LLM API call.
            permission_callback: Called when a tool requires user confirmation.
            ask_callback: Called by ask_user to ask the user and wait for the
                answer, where the user is right there (a terminal). Without
                it, ask_user pauses the session (see suspend).

        Run hooks (for hosts that serve a session while it runs):
            queue: Messages that arrive while the run is going, such as a
                user's correction. Checked after each tool batch, once every
                tool call has its result; anything waiting is added to the
                context, reported with `queue.delivered()`, then yielded. A
                message that arrives during the final LLM call (no tool calls)
                is not seen by this run, nor is one waiting when max_turns
                is reached; both stay in the queue for the host's next run.
            stop: Set it from outside to end the run early. Checked after
                each tool batch, before `queue`, so a running tool is never
                cut off. The run ends with status STOPPED; messages still in
                the queue stay there for the host to handle.
            suspend: Set by a tool (ToolContext.suspend) to pause the
                session, such as `sleep` once it has booked a wake-up. The
                run ends after the batch with status SUSPENDED. A message
                from `queue` in the same batch drops the pause: the agent
                answers it instead. Pass your own Event to see whether a run
                was suspended.

        Reasoning (per-run, not per-agent):
            reasoning: Whether to request a reasoning/thinking trace for this
                run. Defaults to True (backward compatible). No-op unless the
                agent was built with a reasoning_config — that config is the
                contract for *how*; this flag is the per-run trigger for
                *whether*.
            effort: The reasoning effort level for this run (none|minimal|low|
                medium|high|xhigh). Written to the config's effort_param key
                (default: "reasoning_effort"); ignored when reasoning=False
                or effort is None.

        The run is traced through the context's scope: run.start/run.end
        frame it (run.end fires from a finally, so even an abandoned or
        crashed run leaves a truthful record), and each LLM call emits a
        call.response with latency and usage. On a bare context the scope
        is a NullScope and the same emissions go nowhere.

        The scope is flushed after each step, once the reply and its tool
        results are recorded, and before queued messages are reported
        delivered. run.end itself is saved by the next flush; a host that
        stores sessions in a database (the worker does this) flushes after
        the run.
        """
        llm = self._llm_for_run(llm)
        toolset = self._toolset
        context.begin_run()
        # The SESSION snapshot must exist before run.start is emitted:
        # the event's system_prompt is blob-interned as the run record's
        # only persisted copy of the SESSION blocks — emitting the bare
        # behavior prompt would break byte-exact call reconstruction.
        # A no-op on every run but the context's first.
        await context.ensure_session_gathered()
        events = context.events
        events.emit(
            RunStart(
                model=llm.model,
                backend=str(llm.backend),
                tools_json=toolset.tools_json,
                system_prompt=context.system_prompt,
                store_len=len(context.store),
            )
        )
        run_t0 = time.monotonic()
        calls = 0
        status = RunEndStatus.MAX_TURNS
        suspend = suspend if suspend is not None else asyncio.Event()

        call_settings = {
            "stream": stream,
            "on_usage": on_usage,
            "reasoning": reasoning,
            "effort": effort,
        }

        try:
            for turn in range(self._max_turns):
                tool_ctx = ToolContext(
                    permission_callback=permission_callback,
                    ask_callback=ask_callback,
                    session=context.session,
                    suspend=suspend,
                    llm=llm,
                )
                before = len(context.store)
                messages = await context.assemble(llm=llm)
                for message in await _added(context, before):
                    yield message
                calls += 1
                call_t0 = time.monotonic()
                result = _CallResult()
                try:
                    async for chunk in _call_llm(
                        llm, messages, toolset.llm_tools, result, **call_settings
                    ):
                        yield chunk
                except ContextLengthExceeded:
                    events.emit(CallFailed(error=CallError.CONTEXT_LENGTH))
                    before = len(context.store)
                    if not await context.on_overflow(llm):
                        raise
                    messages = await context.assemble(llm=llm)
                    for message in await _added(context, before):
                        yield message
                    calls += 1
                    call_t0 = time.monotonic()
                    result = _CallResult()
                    async for chunk in _call_llm(
                        llm, messages, toolset.llm_tools, result, **call_settings
                    ):
                        yield chunk

                events.emit(
                    CallResponse(
                        latency_ms=int((time.monotonic() - call_t0) * 1000),
                        usage=result.usage.model_dump() if result.usage else None,
                        tool_calls=len(result.tool_calls or []),
                    )
                )
                context.record_usage(result.usage)

                assistant_msg = Message(
                    role=Role.ASSISTANT,
                    content=result.text,
                    reasoning=result.reasoning,
                    tool_calls=result.tool_calls,
                )
                context.add(assistant_msg)
                yield assistant_msg

                if not result.tool_calls:
                    await context.scope.flush()
                    status = RunEndStatus.COMPLETED
                    return

                pending_parts: list[ContentPart] = []
                for tc in result.tool_calls:
                    result_msg, extra_parts = await dispatch(
                        tc, toolset.by_name, tool_ctx
                    )
                    context.add(result_msg)
                    yield result_msg
                    pending_parts.extend(extra_parts)

                # Non-text parts (images from an image/PDF read) can't ride a
                # `tool` message and can't interleave between tool results —
                # the API rejects both. Flush them as ONE user message after
                # the whole batch is answered, the only API-legal slot. This
                # message is harness-generated, not user-typed; it's persisted
                # and replayed so the model re-sees the bytes next turn.
                if pending_parts:
                    parts_msg = Message(role=Role.USER, content=pending_parts)
                    context.add(parts_msg)
                    yield parts_msg

                await context.scope.flush()
                if stop is not None and stop.is_set():
                    status = RunEndStatus.STOPPED
                    return
                is_last_turn = turn == self._max_turns - 1
                if queue is not None and not is_last_turn:
                    waiting = await queue.drain()
                    if waiting:
                        suspend.clear()
                        for msg in waiting:
                            context.add(msg)
                        await context.scope.flush()
                        await queue.delivered(waiting)
                        for msg in waiting:
                            yield msg
                if suspend.is_set():
                    status = RunEndStatus.SUSPENDED
                    return
        except GeneratorExit:
            # Consumer closed the generator (e.g. client disconnect
            # mid-stream) — record it truthfully rather than silently.
            status = RunEndStatus.ABANDONED
            raise
        except BaseException:
            status = RunEndStatus.ERROR
            raise
        finally:
            # Sync emit — fires even on GeneratorExit, where an await
            # would be illegal.
            events.emit(
                RunEnd(
                    status=status,
                    calls=calls,
                    duration_ms=int((time.monotonic() - run_t0) * 1000),
                )
            )
