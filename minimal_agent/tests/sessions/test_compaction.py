"""Compaction through the client and worker: client.compact() and the feed."""

from pathlib import Path

from minimal_agent import Agent, SessionManager
from minimal_agent.agent import CompactingContext, Context
from minimal_agent.agent.compaction import SUMMARY_PROMPT
from minimal_agent.llm.types import (
    CompactionReason,
    GenerateResponse,
    Message,
    StreamChunk,
    Usage,
)
from minimal_agent.sessions import (
    LocalInbox,
    LocalWorker,
    MemoryFeed,
    SessionClient,
    SessionEvent,
    SessionEventType,
)


class SmallContext(CompactingContext):
    context_window = 1_000
    compact_at = 1.0
    keep_recent = 0.01


class FakeLLM:
    """Streams `replies` in turn, each with `prompt_tokens` of usage, and
    answers summary calls with "summary <n>" (or raises `summary_error`)."""

    model = "fake-model"
    backend = "openai"

    def __init__(self, replies, prompt_tokens: int = 10, summary_error=None):
        self.replies = list(replies)
        self.prompt_tokens = prompt_tokens
        self.summary_error = summary_error
        self.sent: list[list[Message]] = []
        self.summaries = 0

    async def generate(self, **kwargs) -> GenerateResponse:
        assert kwargs["messages"][0].content == SUMMARY_PROMPT
        if self.summary_error is not None:
            raise self.summary_error
        self.summaries += 1
        return GenerateResponse(text=f"summary {self.summaries}")

    async def stream(self, **kwargs):
        self.sent.append(list(kwargs["messages"]))
        yield StreamChunk(text=self.replies.pop(0))
        yield StreamChunk(
            finish_reason="stop",
            usage=Usage(
                prompt_tokens=self.prompt_tokens,
                completion_tokens=1,
                total_tokens=self.prompt_tokens + 1,
            ),
        )


def setup(tmp_path: Path, llm: FakeLLM, context_cls=SmallContext):
    agent = Agent(
        llm,
        tools=[],
        prompt="Test agent.",
        context_sources=[],
        context_cls=context_cls,
        session_manager=SessionManager(base_dir=tmp_path / "sessions"),
    )
    agents = {"default": agent}
    inbox = LocalInbox(base_dir=tmp_path / "sessions")
    feed = MemoryFeed()
    return SessionClient(agents, inbox, feed), LocalWorker(agents, inbox, feed)


def events(client: SessionClient, sid: str) -> list[SessionEvent]:
    return list(client.feed._history.get(sid, []))


def of_type(found: list[SessionEvent], event_type: SessionEventType):
    return [e for e in found if e.type == event_type]


async def chat(client, worker, sid, *texts):
    for text in texts:
        await client.send(sid, text)
        await worker.run_until_idle()


async def test_compact_summarizes_an_idle_session_without_a_run(tmp_path):
    llm = FakeLLM(["answer one", "answer two"])
    client, worker = setup(tmp_path, llm)
    sid = await client.create()
    await chat(client, worker, sid, "task one", "second question")
    runs_before = len(of_type(events(client, sid), SessionEventType.RUN_STARTED))

    await client.compact(sid)
    await worker.run_until_idle()

    transcript = await client.transcript(sid)
    summary = transcript[-1]
    assert summary.compaction.reason is CompactionReason.MANUAL
    assert "summary 1" in summary.content
    found = events(client, sid)
    assert len(of_type(found, SessionEventType.RUN_STARTED)) == runs_before
    (started,) = of_type(found, SessionEventType.COMPACTION_STARTED)
    (done,) = of_type(found, SessionEventType.COMPACTION_DONE)
    assert started.seq < done.seq
    assert done.data["message"]["compaction"]["through"] == summary.compaction.through
    assert await client.pending(sid) == []
    client.inbox.close()


async def test_the_next_message_is_answered_from_the_summary(tmp_path):
    llm = FakeLLM(["answer one", "answer two", "answer three"])
    client, worker = setup(tmp_path, llm)
    sid = await client.create()
    await chat(client, worker, sid, "task one", "second question")
    await client.compact(sid)
    await worker.run_until_idle()

    await chat(client, worker, sid, "third question")

    transcript = await client.transcript(sid)
    summary = next(m for m in transcript if m.compaction is not None)
    sent = llm.sent[-1]
    assert sent[1] == summary
    assert sent[-1].content == "third question"
    assert all("task one" != m.content for m in sent)
    client.inbox.close()


async def test_a_compaction_at_the_threshold_reaches_the_feed(tmp_path):
    llm = FakeLLM(["answer one", "answer two"], prompt_tokens=2_000)
    client, worker = setup(tmp_path, llm)
    sid = await client.create()

    await chat(client, worker, sid, "task one", "second question")

    (done,) = of_type(events(client, sid), SessionEventType.COMPACTION_DONE)
    assert done.data["message"]["compaction"]["reason"] == "threshold"
    assert of_type(events(client, sid), SessionEventType.USER_PARTS) == []
    client.inbox.close()


async def test_a_session_that_cannot_compact_is_left_alone(tmp_path):
    llm = FakeLLM(["answer one", "answer two"])
    client, worker = setup(tmp_path, llm, context_cls=Context)
    sid = await client.create()
    await chat(client, worker, sid, "task one", "second question")
    before = await client.transcript(sid)

    await client.compact(sid)
    await worker.run_until_idle()

    assert await client.transcript(sid) == before
    assert of_type(events(client, sid), SessionEventType.COMPACTION_STARTED) == []
    assert await client.pending(sid) == []
    client.inbox.close()


async def test_a_failed_compaction_is_reported_and_changes_nothing(tmp_path):
    llm = FakeLLM(["answer one", "answer two"], summary_error=RuntimeError("down"))
    client, worker = setup(tmp_path, llm)
    sid = await client.create()
    await chat(client, worker, sid, "task one", "second question")
    before = await client.transcript(sid)

    await client.compact(sid)
    await worker.run_until_idle()

    assert await client.transcript(sid) == before
    (done,) = of_type(events(client, sid), SessionEventType.COMPACTION_DONE)
    assert "down" in done.data["error"]
    assert await client.pending(sid) == []
    client.inbox.close()


async def test_nothing_to_cut_is_reported_as_skipped(tmp_path):
    llm = FakeLLM(["answer one"])
    client, worker = setup(tmp_path, llm)
    sid = await client.create()
    await chat(client, worker, sid, "task one")

    await client.compact(sid)
    await worker.run_until_idle()

    (done,) = of_type(events(client, sid), SessionEventType.COMPACTION_DONE)
    assert done.data == {"skipped": True}
    client.inbox.close()
