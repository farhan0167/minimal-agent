from pathlib import Path

import pytest
from jinja2 import UndefinedError

from minimal_agent.agent import Workspace
from minimal_agent.agent.context import Context
from minimal_agent.agent.scope import NullScope
from minimal_agent.events import CallRequest, EventEmitter, hash_messages
from minimal_agent.files import LocalFiles
from minimal_agent.llm.types import Message, Role, TextPart
from minimal_agent.prompt.built_ins import BUILT_IN


async def _rendered(prompt=None, **kwargs) -> Context:
    ctx = Context(prompt=prompt, **kwargs)
    await ctx.ensure_prompt_rendered()
    return ctx


def _with_agents_md(folder: Path, text: str, prompt="{{ agents_md }}") -> Context:
    (folder / "AGENTS.md").write_text(text)
    return Context(prompt=prompt, workspace=Workspace(files=LocalFiles(folder)))


# ---- messages -----------------------------------------------------------------


async def test_get_messages_with_system_prompt():
    ctx = await _rendered("You are helpful.")
    ctx.add(Message(role=Role.USER, content="hi"))

    msgs = ctx.get_messages()

    assert len(msgs) == 2
    assert msgs[0].role == Role.SYSTEM
    assert msgs[0].content == "You are helpful."
    assert msgs[1].role == Role.USER


async def test_get_messages_without_system_prompt():
    ctx = await _rendered()
    ctx.add(Message(role=Role.USER, content="hi"))

    msgs = ctx.get_messages()

    assert len(msgs) == 1
    assert msgs[0].role == Role.USER


async def test_get_messages_reflects_additions():
    ctx = await _rendered("sys")
    ctx.add(Message(role=Role.USER, content="q"))

    assert len(ctx.get_messages()) == 2

    ctx.add(Message(role=Role.ASSISTANT, content="a"))

    assert len(ctx.get_messages()) == 3


async def test_get_messages_is_pure():
    """Calling get_messages twice returns equivalent but distinct lists."""
    ctx = await _rendered("sys")
    ctx.add(Message(role=Role.USER, content="hi"))

    a = ctx.get_messages()
    b = ctx.get_messages()

    assert a == b
    assert a is not b


def test_store_access():
    ctx = Context()
    ctx.add(Message(role=Role.USER, content="hi"))

    assert len(ctx.store) == 1
    assert ctx.store.messages[0].content == "hi"


def test_get_messages_before_the_first_render_has_no_system_message():
    ctx = Context(prompt="sys")
    ctx.add(Message(role=Role.USER, content="hi"))

    assert [m.role for m in ctx.get_messages()] == [Role.USER]
    assert ctx.system_prompt is None


async def test_assemble_sends_the_stored_messages_as_they_are():
    ctx = await _rendered("sys")
    stored = [
        Message(role=Role.USER, content="go"),
        Message(role=Role.ASSISTANT, content="working"),
        Message(role=Role.TOOL, content="ok", tool_call_id="tc_1"),
    ]
    for msg in stored:
        ctx.add(msg)

    msgs = await ctx.assemble()

    assert msgs[0] == Message(role=Role.SYSTEM, content="sys")
    assert all(a is b for a, b in zip(msgs[1:], stored, strict=True))


# ---- rendering the prompt -----------------------------------------------------


async def test_assemble_renders_the_prompt_the_first_time():
    ctx = Context(prompt="Hi {{ company }}.", variables={"company": "Acme"})
    ctx.add(Message(role=Role.USER, content="hi"))

    msgs = await ctx.assemble()

    assert msgs[0].content == "Hi Acme."
    assert ctx.system_prompt == "Hi Acme."


async def test_the_prompt_is_rendered_once(tmp_path: Path):
    ctx = _with_agents_md(tmp_path, "v1")
    await ctx.ensure_prompt_rendered()

    (tmp_path / "AGENTS.md").write_text("v2")
    await ctx.ensure_prompt_rendered()
    ctx.add(Message(role=Role.USER, content="hi"))
    msgs = await ctx.assemble()

    assert msgs[0].content == "v1"


async def test_render_again_waits_for_the_next_run(tmp_path: Path):
    ctx = _with_agents_md(tmp_path, "v1")
    ctx.add(Message(role=Role.USER, content="hi"))
    await ctx.ensure_prompt_rendered()
    (tmp_path / "AGENTS.md").write_text("v2")

    ctx.render_again()

    # Mid-run, assemble() keeps the prompt the run started with.
    assert (await ctx.assemble())[0].content == "v1"
    # The next run's start renders it again.
    await ctx.ensure_prompt_rendered()
    assert (await ctx.assemble())[0].content == "v2"


async def test_restore_prompt_skips_rendering(tmp_path: Path):
    ctx = _with_agents_md(tmp_path, "v2")

    ctx.restore_prompt("v1")
    await ctx.ensure_prompt_rendered()

    assert ctx.system_prompt == "v1"


async def test_a_failed_render_is_tried_again(monkeypatch):
    attempts = []

    async def flaky(session):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("git lock")
        return "rules"

    monkeypatch.setitem(BUILT_IN, "agents_md", flaky)
    ctx = Context(prompt="{{ agents_md }}")

    with pytest.raises(RuntimeError):
        await ctx.ensure_prompt_rendered()
    assert ctx.system_prompt is None

    await ctx.ensure_prompt_rendered()
    assert ctx.system_prompt == "rules"


async def test_a_misspelled_name_fails_loudly():
    ctx = Context(prompt="{{ compnay }}", variables={"company": "Acme"})

    with pytest.raises(UndefinedError, match="compnay"):
        await ctx.ensure_prompt_rendered()


async def test_an_empty_prompt_sends_no_system_message():
    ctx = await _rendered("{% if false %}x{% endif %}")
    ctx.add(Message(role=Role.USER, content="hi"))

    assert [m.role for m in await ctx.assemble()] == [Role.USER]


# ---- observability (call.request emission + audit round-trip) ---------------


class _Recorder:
    def __init__(self):
        self.envelopes = []

    def handle(self, env) -> None:
        self.envelopes.append(env)


def _recorded_context(prompt="sys") -> tuple[Context, "_Recorder"]:
    rec = _Recorder()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[rec])
    return Context(prompt=prompt, scope=scope), rec


def _call_requests(rec: "_Recorder") -> list[CallRequest]:
    return [e.event for e in rec.envelopes if isinstance(e.event, CallRequest)]


async def test_assemble_emits_one_call_request_per_call():
    ctx, rec = _recorded_context()
    ctx.add(Message(role=Role.USER, content="hi"))

    await ctx.assemble()
    await ctx.assemble()

    reqs = _call_requests(rec)
    assert len(reqs) == 2
    assert reqs[0].projected == [(0, 1)]
    assert reqs[0].store_len == 1


async def test_assemble_without_emitter_is_byte_identical():
    recorded, _rec = _recorded_context()
    bare = Context(prompt="sys")
    recorded.add(Message(role=Role.USER, content="hi"))
    bare.add(Message(role=Role.USER, content="hi"))

    assert await recorded.assemble() == await bare.assemble()


_USER = Message(role=Role.USER, content="go")
_MULTIMODAL_USER = Message(role=Role.USER, content=[TextPart(text="look at this")])
_TOOL_ROUND = [
    Message(role=Role.ASSISTANT, content="working"),
    Message(role=Role.TOOL, content="ok", tool_call_id="tc_1"),
]


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param([_USER], id="user"),
        pytest.param([_USER, *_TOOL_ROUND], id="tool_round"),
        pytest.param([_MULTIMODAL_USER], id="multimodal"),
    ],
)
async def test_round_trip_reconstruction_matches_hash(stored):
    """The prompt plus the recorded ranges rebuild the call exactly. The
    prompt is a run-level fact (it rides run.start), so it's supplied here
    the way reconstruct_call() joins it from the run record."""
    ctx, rec = _recorded_context()
    for msg in stored:
        ctx.add(msg)

    assembled = await ctx.assemble()

    (req,) = _call_requests(rec)
    rebuilt = [Message(role=Role.SYSTEM, content=ctx.system_prompt)]
    for start, end in req.projected:
        rebuilt.extend(ctx.store.messages[start:end])
    assert hash_messages(rebuilt) == req.assembled_sha256
    assert rebuilt == assembled
