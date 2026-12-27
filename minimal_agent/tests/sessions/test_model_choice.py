import asyncio

import pytest

from minimal_agent.agent import Agent, SessionManager
from minimal_agent.config import Backend
from minimal_agent.llm import BackendUnavailableError
from minimal_agent.sessions import (
    InboxItem,
    InboxKind,
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    SessionClient,
)

from .helpers import Call, HoldTool, ScriptedLLM


class FakeLLMs:
    """An LLMRegistry stand-in: hands out the LLMs it was given, by
    backend and model."""

    def __init__(self, llms: list[ScriptedLLM], unavailable: tuple[str, ...] = ()):
        self.llms = {(llm.backend, llm.model): llm for llm in llms}
        self.unavailable = unavailable

    def backends(self) -> list[Backend]:
        return [Backend(b) for b, _ in self.llms if b not in self.unavailable]

    def get(self, backend, model, *, default=None):
        if backend in self.unavailable:
            raise BackendUnavailableError(f"Backend {backend!r} is not available")
        return self.llms[(backend, model)]


def scripted(replies, *, backend="openai", model="stub-model") -> ScriptedLLM:
    llm = ScriptedLLM(replies)
    llm.backend = backend
    llm.model = model
    return llm


@pytest.fixture
def make_setup(tmp_path):
    opened: list[LocalInbox] = []

    def make(own: ScriptedLLM, llms: FakeLLMs, tools=()):
        sessions_dir = tmp_path / "sessions"
        agent = Agent(
            own,
            tools=list(tools),
            prompt="Test agent.",
            context_sources=[],
            workspace_root=tmp_path,
            session_manager=SessionManager(base_dir=sessions_dir),
        )
        agents = {"default": agent}
        inbox = LocalInbox(base_dir=sessions_dir)
        opened.append(inbox)
        feed = MemoryFeed()
        client = SessionClient(agents, inbox, feed, llms=llms)
        worker = LocalWorker(agents, inbox, feed, llms=llms)
        return agent, client, worker

    yield make
    for inbox in opened:
        inbox.close()


async def test_a_message_that_chooses_a_model_runs_on_it(make_setup):
    own = scripted(["never sent"])
    chosen = scripted(["From qwen."], backend="openrouter", model="qwen")
    agent, client, worker = make_setup(own, FakeLLMs([own, chosen]))
    sid = await client.create()

    await client.send(sid, "hi", backend=Backend.OPENROUTER, model="qwen")
    await worker.run_until_idle()

    assert own.sent == []
    assert len(chosen.sent) == 1
    meta = await agent.session_manager.read_meta(sid)
    assert (meta.backend, meta.model) == ("openrouter", "qwen")


async def test_the_choice_stays_for_later_messages(make_setup):
    own = scripted(["never sent"])
    chosen = scripted(["one", "two"], backend="openrouter", model="qwen")
    _, client, worker = make_setup(own, FakeLLMs([own, chosen]))
    sid = await client.create()

    await client.send(sid, "first", backend=Backend.OPENROUTER, model="qwen")
    await worker.run_until_idle()
    await client.send(sid, "second")
    await worker.run_until_idle()

    assert own.sent == []
    assert len(chosen.sent) == 2


async def test_without_a_choice_the_agent_runs_on_its_own_model(make_setup):
    own = scripted(["Hi."])
    _, client, worker = make_setup(own, FakeLLMs([]))
    sid = await client.create()

    await client.send(sid, "hi")
    await worker.run_until_idle()

    assert len(own.sent) == 1


async def test_a_choice_made_mid_run_applies_from_the_next_run(make_setup):
    hold = HoldTool()
    own = scripted([Call("hold"), "Answered both."])
    chosen = scripted(["From qwen."], backend="openrouter", model="qwen")
    agent, client, worker = make_setup(own, FakeLLMs([own, chosen]), tools=[hold])
    sid = await client.create()
    await client.send(sid, "deploy")

    running = asyncio.create_task(worker.run_until_idle())
    await asyncio.wait_for(hold.started.wait(), timeout=2)
    await client.send(sid, "use staging", backend=Backend.OPENROUTER, model="qwen")
    hold.release.set()
    await asyncio.wait_for(running, timeout=2)

    assert len(own.sent) == 2
    assert chosen.sent == []
    assert (await agent.session_manager.read_meta(sid)).model == "qwen"

    await client.send(sid, "and now?")
    await worker.run_until_idle()
    assert len(chosen.sent) == 1


async def test_a_saved_backend_that_is_gone_falls_back_to_the_agents_model(
    make_setup,
):
    own = scripted(["Back on mine."])
    agent, client, worker = make_setup(
        own, FakeLLMs([own], unavailable=("openrouter",))
    )
    sid = await client.create()
    session = await agent.load_session(sid)
    session.set_model(backend="openrouter", model="qwen")

    await client.send(sid, "hi")
    await worker.run_until_idle()

    assert len(own.sent) == 1
    meta = await agent.session_manager.read_meta(sid)
    assert (meta.backend, meta.model) == ("openai", "stub-model")


async def test_send_refuses_a_backend_it_cannot_build(make_setup):
    own = scripted([])
    _, client, _ = make_setup(own, FakeLLMs([own]))
    sid = await client.create()

    with pytest.raises(BackendUnavailableError):
        await client.send(sid, "hi", backend=Backend.ANTHROPIC, model="claude")

    assert await client.pending(sid) == []


def test_backend_and_model_go_together():
    with pytest.raises(ValueError, match="together"):
        InboxItem(session_id="s", kind=InboxKind.USER, content="hi", model="qwen")


def test_only_user_items_choose_a_model():
    with pytest.raises(ValueError, match="only USER"):
        InboxItem(
            session_id="s",
            kind=InboxKind.NOTIFICATION,
            content="ci done",
            backend=Backend.OPENROUTER,
            model="qwen",
        )
