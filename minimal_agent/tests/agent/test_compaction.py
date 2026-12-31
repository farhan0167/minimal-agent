"""CompactingContext: summarizing the older part of a session."""

import httpx
import openai
import pytest

from minimal_agent.agent import (
    Agent,
    CompactingContext,
    CompactionFailed,
    Context,
    MessageStore,
    SessionManager,
)
from minimal_agent.agent.compaction import (
    SUMMARY_PROMPT,
    render_transcript,
    safe_cut,
)
from minimal_agent.agent.meta import LastCall
from minimal_agent.audit import read_call_records, read_events, reconstruct_call
from minimal_agent.llm import LLM, ContextLengthExceeded
from minimal_agent.llm.types import (
    Compaction,
    CompactionReason,
    GenerateResponse,
    Message,
    Role,
    ToolCall,
    Usage,
)
from minimal_agent.prompt.built_ins import BUILT_IN


class SmallContext(CompactingContext):
    context_window = 1_000
    compact_at = 1.0
    keep_recent = 0.01


class FakeLLM:
    """Answers summary calls with "summary <n>" and other calls from
    `replies`: a GenerateResponse, or an exception to raise."""

    model = "fake-model"
    backend = "openai"

    def __init__(
        self,
        replies=(),
        summary: str | None = None,
        window: int = 1_000_000,
        summary_limit: int | None = None,
    ) -> None:
        self.replies = list(replies)
        self.summary = summary
        self.window = window
        self.summary_limit = summary_limit
        self.sent: list[list[Message]] = []
        self.summary_calls: list[list[Message]] = []

    async def context_window(self) -> int:
        return self.window

    async def generate(self, **kwargs) -> GenerateResponse:
        messages = kwargs["messages"]
        if messages[0].content == SUMMARY_PROMPT:
            transcript = messages[1].content
            if self.summary_limit and len(transcript) > self.summary_limit:
                raise ContextLengthExceeded("prompt is too long")
            self.summary_calls.append(messages)
            text = self.summary
            if text is None:
                text = f"summary {len(self.summary_calls)}"
            return GenerateResponse(
                text=text,
                usage=Usage(prompt_tokens=50, completion_tokens=5, total_tokens=55),
            )
        self.sent.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def answer(text: str, prompt_tokens: int = 10) -> GenerateResponse:
    return GenerateResponse(
        text=text,
        usage=Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=1,
            total_tokens=prompt_tokens + 1,
        ),
    )


def make_agent(tmp_path, llm, context_cls=SmallContext) -> Agent:
    return Agent(
        llm,
        tools=[],
        prompt="Test agent.",
        context_cls=context_cls,
        session_manager=SessionManager(base_dir=tmp_path),
    )


async def ask(agent: Agent, session, text: str) -> list[Message]:
    session.context.add(Message(role=Role.USER, content=text))
    return [m async for m in agent.run(session.context)]


def user(text: str) -> Message:
    return Message(role=Role.USER, content=text)


def assistant(text: str) -> Message:
    return Message(role=Role.ASSISTANT, content=text)


def summary_of(through: int) -> Message:
    return Message(
        role=Role.USER,
        content="summary",
        compaction=Compaction(
            through=through, tokens_before=0, reason=CompactionReason.MANUAL
        ),
    )


# --- the cut ---------------------------------------------------------------


def test_the_cut_is_the_latest_assistant_message_keeping_enough():
    messages = [
        user("task one"),
        assistant("answer one"),
        user("second"),
        assistant("answer two"),
        user("third"),
    ]

    assert safe_cut(messages, start=0, keep_recent=10) == 3


def test_the_cut_never_splits_a_tool_call_from_its_result():
    messages = [
        user("task"),
        Message(
            role=Role.ASSISTANT,
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={})],
        ),
        Message(role=Role.TOOL, tool_call_id="c1", content="x" * 400),
        assistant("done"),
    ]

    assert safe_cut(messages, start=0, keep_recent=50) == 1


def test_no_cut_when_too_little_comes_after_the_last_cut():
    messages = [user("task"), assistant("answer"), user("more")]

    assert safe_cut(messages, start=0, keep_recent=1_000) is None
    assert safe_cut(messages, start=1, keep_recent=1) is None


def test_summaries_do_not_count_toward_what_is_kept():
    messages = [
        user("task"),
        assistant("answer"),
        user("more"),
        summary_of(1),
    ]

    assert safe_cut(messages, start=0, keep_recent=10) == 1
    assert safe_cut(messages, start=0, keep_recent=12) is None


def test_the_transcript_clips_long_tool_results():
    text = render_transcript(
        [
            user("task"),
            Message(role=Role.TOOL, tool_call_id="c1", content="y" * 5_000),
        ]
    )

    assert "[user]\ntask" in text
    assert "y" * 2_000 + "\n[3000 more characters]" in text


# --- the message -----------------------------------------------------------


def test_a_message_that_is_not_a_summary_serializes_as_before():
    message = user("hi")

    assert "compaction" not in message.model_dump_json()
    assert "compaction" not in message.model_dump()


def test_a_summary_round_trips():
    summary = summary_of(3)

    assert Message.model_validate_json(summary.model_dump_json()) == summary


# --- compacting at the threshold -------------------------------------------


async def test_a_call_past_the_threshold_compacts_before_the_next(tmp_path):
    llm = FakeLLM(
        [
            answer("answer one", prompt_tokens=500),
            answer("answer two", prompt_tokens=2_000),
            answer("answer three"),
        ]
    )
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second")
    assert llm.summary_calls == []
    outputs = await ask(agent, session, "third")

    stored = session.context.store.messages
    summary = stored[5]
    assert summary.compaction == Compaction(
        through=3, tokens_before=2_011, reason=CompactionReason.THRESHOLD
    )
    assert "summary 1" in summary.content
    assert "The user's first message:\ntask one" in summary.content
    assert summary in outputs
    assert llm.sent[-1][1:] == [summary, stored[3], stored[4]]

    transcript = llm.summary_calls[0][1].content
    assert "[user]\ntask one" in transcript
    assert "[user]\nsecond" in transcript
    assert "third" not in transcript


async def test_after_a_compaction_the_next_run_renders_the_prompt_again(
    tmp_path, monkeypatch
):
    renders: list[int] = []

    async def counting(session) -> str:
        renders.append(1)
        return f"v{len(renders)}"

    monkeypatch.setitem(BUILT_IN, "agents_md", counting)
    llm = FakeLLM(
        [
            answer("answer one", prompt_tokens=500),
            answer("answer two", prompt_tokens=2_000),
            answer("answer three"),
            answer("answer four"),
        ]
    )
    agent = Agent(
        llm,
        tools=[],
        prompt="Test agent. {{ agents_md }}",
        context_cls=SmallContext,
        session_manager=SessionManager(base_dir=tmp_path),
    )
    session = await agent.create_session()

    for text in ("task one", "second", "third", "fourth"):
        await ask(agent, session, text)

    assert len(llm.summary_calls) == 1
    # The run that compacted keeps its prompt; the next one renders again.
    assert [call[0].content for call in llm.sent] == [
        "Test agent. v1",
        "Test agent. v1",
        "Test agent. v1",
        "Test agent. v2",
    ]


async def test_the_compacted_call_replays_from_the_store(tmp_path):
    llm = FakeLLM(
        [
            answer("answer one", prompt_tokens=2_000),
            answer("answer two"),
        ]
    )
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    recording = session.scope.recording
    last = (await read_call_records(recording))[-1]
    assert all(isinstance(entry, list) for entry in last["projected"])
    replayed = await reconstruct_call(recording, last["call_id"])
    assert replayed.verified
    assert replayed.messages == llm.sent[-1]


async def test_the_summary_call_is_recorded_as_a_child_scope(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=2_000), answer("ok")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    events = await read_events(session.scope.recording)
    types = [e["type"] for e in events]
    spawn = next(e for e in events if e["type"] == "agent.spawn")
    compacted = next(e for e in events if e["type"] == "context.compacted")
    assert spawn["payload"]["spawned_by"] == "compaction"
    assert types.index("agent.spawn") < types.index("context.compacted")
    assert compacted["payload"]["through"] == 1
    assert compacted["payload"]["reason"] == "threshold"


async def test_a_second_compaction_builds_on_the_first(tmp_path):
    llm = FakeLLM(
        [
            answer("answer one", prompt_tokens=2_000),
            answer("answer two", prompt_tokens=2_000),
            answer("answer three"),
        ]
    )
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")
    await ask(agent, session, "third question")

    assert len(llm.summary_calls) == 2
    transcript = llm.summary_calls[1][1].content
    assert transcript.startswith("[earlier summary]\n")
    assert "summary 1" in transcript
    assert "[assistant]\nanswer one" in transcript
    assert llm.sent[-1][1].content.count("summary 2") == 1


async def test_an_empty_summary_changes_nothing(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=2_000)], summary=" ")
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")
    before = session.context.store.messages

    with pytest.raises(CompactionFailed):
        await ask(agent, session, "second question")

    assert session.context.store.messages == [*before, user("second question")]


# --- compacting on overflow ------------------------------------------------


async def test_an_overflowing_call_is_compacted_and_tried_again(tmp_path):
    class BigContext(SmallContext):
        compact_at = 10**6

    llm = FakeLLM(
        [
            answer("answer one"),
            ContextLengthExceeded("prompt is too long"),
            answer("answer two"),
        ]
    )
    agent = make_agent(tmp_path, llm, context_cls=BigContext)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    stored = session.context.store.messages
    assert stored[-1] == assistant("answer two")
    assert stored[3].compaction.reason is CompactionReason.OVERFLOW
    assert llm.sent[-1][1:] == [stored[3], stored[1], stored[2]]
    events = await read_events(session.scope.recording)
    failed = next(e for e in events if e["type"] == "call.failed")
    assert failed["payload"]["error"] == "context_length"


async def test_an_overflow_with_nothing_to_cut_ends_the_run(tmp_path):
    llm = FakeLLM([ContextLengthExceeded("prompt is too long")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()

    with pytest.raises(ContextLengthExceeded):
        await ask(agent, session, "task one")


async def test_a_plain_context_does_not_recover_from_an_overflow(tmp_path):
    llm = FakeLLM([answer("one"), ContextLengthExceeded("prompt is too long")])
    agent = make_agent(tmp_path, llm, context_cls=Context)
    session = await agent.create_session()
    await ask(agent, session, "task one")

    with pytest.raises(ContextLengthExceeded):
        await ask(agent, session, "second question")
    assert llm.summary_calls == []


# --- resuming --------------------------------------------------------------


async def test_a_resumed_session_sends_the_summary(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=2_000), answer("ok")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    resumed = await agent.load_session(session.session_id)

    assert resumed.context.project() == session.context.project()


async def test_a_session_ending_on_a_summary_is_not_healed(tmp_path):
    llm = FakeLLM([answer("answer one"), answer("answer two")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")
    await ask(agent, session, "second question")
    await session.context.compact(llm, reason=CompactionReason.MANUAL)
    await session.flush()

    resumed = await agent.load_session(session.session_id)

    assert resumed.context.store.healing_actions == []
    assert resumed.context.store.messages[-1].compaction is not None


def test_a_request_before_a_summary_is_still_closed():
    store = MessageStore.resume(
        [user("task"), assistant("answer"), user("unanswered"), summary_of(1)]
    )

    assert store.healing_actions == ["interrupted_response_marker"]
    assert store.messages[-1].role is Role.ASSISTANT


async def test_the_estimate_stands_in_before_the_first_reported_usage():
    context = SmallContext()
    context.add(user("x" * 4_000))

    assert context.prompt_tokens() == 1_004


async def test_messages_since_the_last_call_are_added_to_its_count():
    context = SmallContext()
    context.add(user("task"))
    context.record_usage(
        Usage(prompt_tokens=900, completion_tokens=1, total_tokens=901)
    )
    context.add(assistant("x" * 400))

    assert context.prompt_tokens() == 900 + 104


async def test_the_last_call_is_saved_and_restored_on_load(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=900)])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")

    meta = await agent.session_manager.read_meta(session.session_id)
    resumed = await agent.load_session(session.session_id)

    assert meta.last_call == LastCall(prompt_tokens=900, store_len=1)
    assert resumed.context.prompt_tokens() == 900 + 6


async def test_a_resumed_session_past_the_threshold_compacts(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=2_000), answer("ok")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")

    resumed = await agent.load_session(session.session_id)
    await ask(agent, resumed, "second question")

    assert len(llm.summary_calls) == 1


async def test_a_count_from_before_a_summary_is_ignored_on_load(tmp_path):
    llm = FakeLLM([answer("answer one"), answer("answer two", prompt_tokens=2_000)])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")
    await ask(agent, session, "second question")
    await session.context.compact(llm, reason=CompactionReason.MANUAL)
    await session.flush()

    resumed = await agent.load_session(session.session_id)

    assert resumed.context.prompt_tokens() < SmallContext.context_window


async def test_a_sub_agent_call_is_not_the_last_call(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=2_000), answer("ok")])
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    meta = await agent.session_manager.read_meta(session.session_id)

    assert meta.last_call == LastCall(prompt_tokens=10, store_len=4)
    assert meta.usage.prompt_tokens == 2_000 + 50 + 10


# --- spotting an overflow --------------------------------------------------


class _RefusingCompletions:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def create(self, **kwargs):
        raise self.error


def refusing_llm(message: str, code: str | None = None) -> LLM:
    request = httpx.Request("POST", "http://localhost/v1/chat/completions")
    error = openai.BadRequestError(
        message,
        response=httpx.Response(400, request=request),
        body={"error": {"message": message, "code": code}},
    )
    llm = LLM(model="m", api_key="k", base_url="http://localhost/v1")
    llm._client = type(
        "Client",
        (),
        {"chat": type("Chat", (), {"completions": _RefusingCompletions(error)})()},
    )()
    return llm


@pytest.mark.parametrize(
    "message",
    [
        "This model's maximum context length is 128000 tokens.",
        "prompt is too long: 210000 tokens > 200000 maximum",
        "the request exceeds the available context size",
    ],
)
async def test_a_too_long_error_becomes_context_length_exceeded(message):
    llm = refusing_llm(message)

    with pytest.raises(ContextLengthExceeded):
        await llm.generate([user("hi")])
    with pytest.raises(ContextLengthExceeded):
        async for _ in llm.stream([user("hi")]):
            pass


async def test_other_bad_requests_are_left_as_they_are():
    llm = refusing_llm("Invalid value for 'temperature'")

    with pytest.raises(openai.BadRequestError):
        await llm.generate([user("hi")])


# --- the window ------------------------------------------------------------


async def test_without_a_set_window_the_models_is_used(tmp_path):
    llm = FakeLLM([answer("y" * 800, prompt_tokens=850), answer("ok")], window=1_000)
    agent = make_agent(tmp_path, llm, context_cls=CompactingContext)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    assert len(llm.summary_calls) == 1


async def test_a_window_too_big_for_the_model_does_not_compact_early(tmp_path):
    llm = FakeLLM([answer("answer one", prompt_tokens=850), answer("ok")])
    agent = make_agent(tmp_path, llm, context_cls=CompactingContext)
    session = await agent.create_session()

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    assert llm.summary_calls == []


async def test_an_overflow_naming_no_limit_is_cut_to_the_prompt_size(tmp_path):
    llm = FakeLLM(
        [
            answer("y" * 800, prompt_tokens=900),
            ContextLengthExceeded("prompt is too long"),
            answer("ok"),
        ]
    )
    agent = make_agent(tmp_path, llm, context_cls=CompactingContext)
    session = await agent.create_session()

    await ask(agent, session, "x" * 2_000)
    await ask(agent, session, "second question")

    stored = session.context.store.messages
    assert stored[3].compaction == Compaction(
        through=1, tokens_before=900 + 204 + 7, reason=CompactionReason.OVERFLOW
    )
    assert stored[-1] == assistant("ok")


async def test_a_summary_call_too_long_for_the_model_is_split(tmp_path):
    llm = FakeLLM(
        [answer("answer one", prompt_tokens=2_000), answer("ok")],
        summary_limit=1_500,
    )
    agent = make_agent(tmp_path, llm)
    session = await agent.create_session()
    session.context.add(user("a" * 1_000))
    session.context.add(assistant("b" * 1_000))

    await ask(agent, session, "task one")
    await ask(agent, session, "second question")

    first, second = (call[1].content for call in llm.summary_calls)
    assert "a" * 1_000 in first and "b" * 1_000 not in first
    assert second.startswith("[earlier summary]\nsummary 1\n\n")
    assert "b" * 1_000 in second
    assert "summary 2" in session.context.store.messages[-2].content
