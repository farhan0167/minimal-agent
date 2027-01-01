"""SessionView — the inside view of a session.

The load-bearing property under test: everything session-specific reaches a
tool or a source through the env, per call, so one Agent can serve N
sessions with zero cross-talk. See
[.claude/specifications/session-env.md](../../.claude/specifications/session-env.md).
"""

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from minimal_agent.agent import Context, SessionManager, SessionView, Workspace
from minimal_agent.agent.scope import NullScope
from minimal_agent.events import ContextCompacted
from minimal_agent.files import LocalFiles
from minimal_agent.llm.types import CompactionReason, Message, Role, ToolCall
from minimal_agent.prompt.built_ins import BUILT_IN
from minimal_agent.prompt.template import PromptTemplate
from minimal_agent.tools import BaseTool, ToolContext


def _manager(tmp_path: Path) -> SessionManager:
    return SessionManager(base_dir=tmp_path / "sessions")


async def _session(tmp_path: Path, **kwargs):
    return await _manager(tmp_path).create_session(
        model="test-model", backend="openai", **kwargs
    )


# ---- Transcript: read-only by construction ----------------------------------


class TestTranscript:
    async def test_mirrors_the_store(self, tmp_path):
        ctx = (await _session(tmp_path)).context
        ctx.add(Message(role=Role.USER, content="one"))
        ctx.add(Message(role=Role.ASSISTANT, content="two"))

        assert len(ctx.session.transcript) == 2
        assert ctx.session.transcript[0].content == "one"
        assert [m.content for m in ctx.session.transcript] == ["one", "two"]

    async def test_is_live_not_a_snapshot(self, tmp_path):
        """A tool sees the messages that preceded it in the current turn."""
        ctx = (await _session(tmp_path)).context
        transcript = ctx.session.transcript
        assert len(transcript) == 0

        ctx.add(Message(role=Role.USER, content="later"))
        assert len(transcript) == 1

    async def test_has_no_mutating_method(self, tmp_path):
        """The footgun is unrepresentable, not merely documented against:
        a source appending mid-assemble() would corrupt the transcript."""
        transcript = (await _session(tmp_path)).context.session.transcript

        assert not hasattr(transcript, "append")
        with pytest.raises(TypeError):
            transcript[0] = Message(role=Role.USER, content="nope")

    async def test_tool_calls_filters_by_name(self, tmp_path):
        ctx = (await _session(tmp_path)).context
        ctx.add(
            Message(
                role=Role.ASSISTANT,
                tool_calls=[
                    ToolCall(id="1", name="browser", arguments={"step": 1}),
                    ToolCall(id="2", name="grep", arguments={}),
                ],
            )
        )
        ctx.add(
            Message(
                role=Role.ASSISTANT,
                tool_calls=[ToolCall(id="3", name="browser", arguments={"step": 2})],
            )
        )

        assert [c.id for c in ctx.session.transcript.tool_calls()] == ["1", "2", "3"]
        browser = ctx.session.transcript.tool_calls(name="browser")
        assert [c.arguments["step"] for c in browser] == [1, 2]

    async def test_tool_calls_empty_for_plain_conversation(self, tmp_path):
        ctx = (await _session(tmp_path)).context
        ctx.add(Message(role=Role.USER, content="hi"))
        assert ctx.session.transcript.tool_calls() == []


# ---- identity ---------------------------------------------------------------


class TestIdentity:
    async def test_recorded_session_carries_its_id_and_workspace(self, tmp_path):
        files = LocalFiles(tmp_path)
        session = await _session(
            tmp_path, workspace=lambda session_id: Workspace(files=files)
        )

        view = session.context.session

        assert view.id == session.session_id
        assert view.files is files
        assert view.shell is None

    def test_bare_context_has_no_session_id(self):
        assert Context().session.id is None


# ---- wiring: one env per Context, reaching both surfaces --------------------


class _In(BaseModel):
    pass


class _EnvCapturingTool(BaseTool[_In, str]):
    name = "capture_env"
    input_schema = _In

    def __init__(self) -> None:
        self.seen: SessionView | None = None

    async def invoke(self, args: _In, ctx: ToolContext) -> str:
        self.seen = ctx.session
        return "ok"


class TestWiring:
    async def test_tool_receives_the_contexts_env(self, tmp_path):
        from minimal_agent.tools import dispatch

        session = await _session(tmp_path)
        tool = _EnvCapturingTool()

        await dispatch(
            ToolCall(id="c1", name="capture_env", arguments={}),
            {"capture_env": tool},
            ToolContext(session=session.context.session),
        )

        # Identity, not equality: the very same env object.
        assert tool.seen is session.context.session

    async def test_built_ins_receive_the_contexts_env(self, tmp_path, monkeypatch):
        seen: list[SessionView] = []

        async def capture(session: SessionView) -> str:
            seen.append(session)
            return ""

        monkeypatch.setitem(BUILT_IN, "agents_md", capture)
        session = await _session(tmp_path, prompt="{{ agents_md }}")

        await session.context.ensure_prompt_rendered()

        assert seen == [session.context.session]

    async def test_the_view_carries_the_sessions_variables(self, tmp_path):
        session = await _session(tmp_path, variables={"plan": "pro"})

        variables = session.context.session.variables

        assert variables == {"plan": "pro"}
        with pytest.raises(TypeError):
            variables["plan"] = "free"

    async def test_one_env_per_context_for_its_lifetime(self, tmp_path):
        ctx = (await _session(tmp_path)).context
        assert ctx.session is ctx.session


# ---- the load-bearing test: multi-session correctness ------------------------


async def test_two_concurrent_sessions_never_cross_contaminate(tmp_path):
    """One template, two live sessions, each with its own variables. Each
    session sees exactly its own."""
    manager = _manager(tmp_path)
    template = PromptTemplate("You serve {{ company }}.")

    async def new_session(company: str):
        return await manager.create_session(
            model="test-model",
            backend="openai",
            prompt=template,
            variables={"company": company},
        )

    s1, s2 = await new_session("alpha"), await new_session("beta")

    async def run(session) -> str:
        session.context.add(Message(role=Role.USER, content="who do you serve?"))
        msgs = await session.context.assemble()
        return msgs[0].content

    a, b = await asyncio.gather(run(s1), run(s2))

    assert (a, b) == ("You serve alpha.", "You serve beta.")


# ---- events: user code participates in the trace ----------------------------
#
# NOTE: `Event` is a closed Union of framework events, so a user CANNOT yet
# define a novel event type — the env hands out the emitter, but the taxonomy
# is sealed. Opening it up (an event base class + sink dispatch that tolerates
# unknown types) is its own change; see the spec's extension gallery #4.


_COMPACTED = ContextCompacted(
    through=1, summary_index=2, tokens_before=10, reason=CompactionReason.MANUAL
)


async def test_env_emitter_writes_to_the_session_trace(tmp_path):
    session = await _session(tmp_path)

    session.context.session.events.emit(_COMPACTED)

    trace = (tmp_path / "sessions" / session.session_id / "events.jsonl").read_text()
    assert '"context.compacted"' in trace


def test_bare_view_emit_is_a_no_op():
    """Fire-and-forget: emitting on an unrecorded env goes nowhere, safely."""
    Context().session.events.emit(_COMPACTED)


# ---- spawn: the one door back into the recording tree -----------------------


class TestSpawn:
    async def test_child_env_has_its_own_transcript(self, tmp_path):
        session = await _session(tmp_path)
        session.context.add(Message(role=Role.USER, content="parent msg"))

        with session.context.session.spawn(spawned_by="t", task="sub") as scope:
            child = scope.new_context(prompt="child")

            assert len(child.session.transcript) == 0
            assert len(session.context.session.transcript) == 1

    def test_bare_view_spawn_degrades_to_null(self):
        with Context().session.spawn(spawned_by="t", task="sub") as scope:
            assert isinstance(scope, NullScope)
