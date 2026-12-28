from minimal_agent.agent import FileStorage, Recording
from minimal_agent.agent.message_store import MessageStore
from minimal_agent.llm.types import Message, Role, ToolCall

SESSION = "s1"


def _path(tmp_path):
    """Where FileStorage keeps the session's transcript."""
    path = tmp_path / SESSION / "messages.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _store(tmp_path) -> MessageStore:
    """A store that saves each message, as a session's does."""
    recording = Recording(FileStorage(tmp_path), SESSION)
    return MessageStore(save=recording.save_message)


async def _resume(tmp_path) -> MessageStore:
    """The store a resumed session gets: the saved messages, repaired."""
    recording = Recording(FileStorage(tmp_path), SESSION)
    return MessageStore.resume(
        await recording.read_messages(), save=recording.save_message
    )


def test_append_and_ordering():
    store = MessageStore()
    m1 = Message(role=Role.USER, content="hello")
    m2 = Message(role=Role.ASSISTANT, content="hi")
    store.append(m1)
    store.append(m2)

    assert len(store) == 2
    assert store.messages[0] == m1
    assert store.messages[1] == m2


def test_messages_returns_copy():
    store = MessageStore()
    store.append(Message(role=Role.USER, content="hello"))

    msgs = store.messages
    msgs.append(Message(role=Role.USER, content="injected"))

    assert len(store) == 1


def test_empty_store():
    store = MessageStore()
    assert len(store) == 0
    assert store.messages == []


# --- Persistence tests ---


def test_append_writes_to_disk(tmp_path):
    path = _path(tmp_path)
    store = _store(tmp_path)

    store.append(Message(role=Role.USER, content="hello"))
    store.append(Message(role=Role.ASSISTANT, content="world"))

    lines = path.read_text().strip().splitlines()
    assert len(lines) == 2
    # Verify round-trip: each line is valid JSON that parses back to the message
    assert Message.model_validate_json(lines[0]).content == "hello"
    assert Message.model_validate_json(lines[1]).content == "world"


async def test_resume_round_trip(tmp_path):
    store = _store(tmp_path)
    store.append(Message(role=Role.USER, content="q"))
    store.append(Message(role=Role.ASSISTANT, content="a"))

    loaded = await _resume(tmp_path)

    assert len(loaded) == 2
    assert loaded.messages[0].content == "q"
    assert loaded.messages[1].content == "a"


async def test_reasoning_survives_round_trip_but_never_replays(tmp_path):
    """Reasoning is persisted for display, but stripped on the way to the model.

    See reasoning-support.md: stored + shown, never replayed.
    """
    from minimal_agent.llm.llm import LLM

    store = _store(tmp_path)
    store.append(
        Message(role=Role.ASSISTANT, content="answer", reasoning="my thinking")
    )

    # Persisted to disk and reloads with the trace intact.
    loaded = await _resume(tmp_path)
    assert loaded.messages[0].reasoning == "my thinking"
    assert loaded.messages[0].content == "answer"

    # But the reloaded message, sent to the model, carries no `reasoning` key.
    llm = LLM(model="test-model", api_key="sk-test")
    wire = llm._message_to_openai(loaded.messages[0])
    assert "reasoning" not in wire


async def test_resume_nonexistent_path(tmp_path):
    path = _path(tmp_path)
    store = await _resume(tmp_path)

    assert len(store) == 0

    # First append should create the file
    store.append(Message(role=Role.USER, content="first"))
    assert path.exists()
    assert len(path.read_text().strip().splitlines()) == 1


async def test_append_after_from_file_only_writes_new(tmp_path):
    path = _path(tmp_path)

    # Write two messages
    store = _store(tmp_path)
    store.append(Message(role=Role.USER, content="one"))
    store.append(Message(role=Role.ASSISTANT, content="two"))

    # Reload and append one more
    loaded = await _resume(tmp_path)
    loaded.append(Message(role=Role.USER, content="three"))

    # File should have exactly 3 lines, not 5
    lines = path.read_text().strip().splitlines()
    assert len(lines) == 3


def test_in_memory_store_no_files(tmp_path):
    store = MessageStore()  # No path
    store.append(Message(role=Role.USER, content="ephemeral"))

    # tmp_path should still be empty
    assert list(tmp_path.iterdir()) == []


async def test_resume_corrupt_last_line(tmp_path):
    path = _path(tmp_path)
    # Use an assistant message so the trailing-user heal doesn't fire — this
    # test is specifically about skipping a corrupt last line, not healing.
    msg = Message(role=Role.ASSISTANT, content="good")
    path.write_text(msg.model_dump_json() + "\n" + "this is not json\n")

    store = await _resume(tmp_path)

    assert len(store) == 1
    assert store.messages[0].content == "good"


async def test_resume_corrupt_mid_line(tmp_path):
    import pytest

    path = _path(tmp_path)
    good = Message(role=Role.USER, content="good")
    path.write_text(
        good.model_dump_json()
        + "\n"
        + "corrupt garbage\n"
        + good.model_dump_json()
        + "\n"
    )

    with pytest.raises(ValueError, match="Corrupt message 2"):
        await _resume(tmp_path)


async def test_resume_orphaned_tool_result(tmp_path):
    import pytest

    path = _path(tmp_path)
    # A tool result with no preceding tool call
    orphan = Message(role=Role.TOOL, tool_call_id="tc_999", content="result")
    path.write_text(orphan.model_dump_json() + "\n")

    with pytest.raises(ValueError, match="Orphaned tool result"):
        await _resume(tmp_path)


async def test_resume_orphaned_tool_call_at_tail_healed(tmp_path):
    """Interrupted tool calls at the tail get synthetic error results appended."""
    path = _path(tmp_path)

    assistant = Message(
        role=Role.ASSISTANT,
        content="calling tools",
        tool_calls=[
            ToolCall(id="tc_1", name="a", arguments={}),
            ToolCall(id="tc_2", name="b", arguments={}),
            ToolCall(id="tc_3", name="c", arguments={}),
        ],
    )
    result_1 = Message(role=Role.TOOL, tool_call_id="tc_1", content="ok")

    path.write_text(
        assistant.model_dump_json() + "\n" + result_1.model_dump_json() + "\n"
    )

    store = await _resume(tmp_path)

    # Original 2 messages + 2 synthetic interrupt results
    assert len(store) == 4
    # The two synthetic results should be for tc_2 and tc_3
    synthetic = [m for m in store.messages if "interrupted" in (m.content or "")]
    assert len(synthetic) == 2
    synthetic_ids = {m.tool_call_id for m in synthetic}
    assert synthetic_ids == {"tc_2", "tc_3"}
    # They should suggest retrying
    for m in synthetic:
        assert "you may retry" in m.content

    # Synthetic results should also be persisted to disk
    lines = path.read_text().strip().splitlines()
    assert len(lines) == 4

    # Each synthetic append is recorded as a healing action.
    assert sorted(store.healing_actions) == [
        "synthetic_tool_result:tc_2",
        "synthetic_tool_result:tc_3",
    ]


async def test_resume_orphaned_tool_call_mid_conversation(tmp_path):
    """Orphaned tool calls mid-conversation (not at tail) are corruption."""
    import pytest

    path = _path(tmp_path)

    # Assistant requests tool call, no result follows, then a new user message
    assistant = Message(
        role=Role.ASSISTANT,
        content="calling tool",
        tool_calls=[ToolCall(id="tc_1", name="a", arguments={})],
    )
    user = Message(role=Role.USER, content="moving on")
    # Second assistant with a complete tool pair so tail is clean
    assistant2 = Message(
        role=Role.ASSISTANT,
        content="calling another",
        tool_calls=[ToolCall(id="tc_2", name="b", arguments={})],
    )
    result_2 = Message(role=Role.TOOL, tool_call_id="tc_2", content="ok")

    path.write_text(
        assistant.model_dump_json()
        + "\n"
        + user.model_dump_json()
        + "\n"
        + assistant2.model_dump_json()
        + "\n"
        + result_2.model_dump_json()
        + "\n"
    )

    with pytest.raises(ValueError, match="mid-conversation"):
        await _resume(tmp_path)


async def test_resume_all_tool_calls_orphaned_at_tail(tmp_path):
    """All tool calls orphaned (none completed) — all get healed."""
    path = _path(tmp_path)

    assistant = Message(
        role=Role.ASSISTANT,
        content="calling tools",
        tool_calls=[
            ToolCall(id="tc_1", name="a", arguments={}),
            ToolCall(id="tc_2", name="b", arguments={}),
        ],
    )

    path.write_text(assistant.model_dump_json() + "\n")

    store = await _resume(tmp_path)

    assert len(store) == 3  # 1 assistant + 2 synthetic
    synthetic_ids = {m.tool_call_id for m in store.messages if m.role == Role.TOOL}
    assert synthetic_ids == {"tc_1", "tc_2"}


async def test_resume_valid_tool_pairs(tmp_path):
    path = _path(tmp_path)

    assistant = Message(
        role=Role.ASSISTANT,
        content="calling tool",
        tool_calls=[ToolCall(id="tc_1", name="test", arguments={})],
    )
    tool_result = Message(role=Role.TOOL, tool_call_id="tc_1", content="done")

    path.write_text(
        assistant.model_dump_json() + "\n" + tool_result.model_dump_json() + "\n"
    )

    store = await _resume(tmp_path)
    assert len(store) == 2


async def test_resume_heals_trailing_user_message(tmp_path):
    """A session ending on an unanswered user message (mid-stream interrupt
    artifact) gets a synthetic assistant marker appended so roles alternate."""
    from minimal_agent.agent.message_store import INTERRUPTED_RESPONSE_MARKER

    path = _path(tmp_path)
    user = Message(role=Role.USER, content="hello")
    assistant = Message(role=Role.ASSISTANT, content="hi")
    user2 = Message(role=Role.USER, content="follow up")  # unanswered
    path.write_text(
        user.model_dump_json()
        + "\n"
        + assistant.model_dump_json()
        + "\n"
        + user2.model_dump_json()
        + "\n"
    )

    store = await _resume(tmp_path)

    assert len(store) == 4
    assert store.messages[-1].role == Role.ASSISTANT
    assert store.messages[-1].content == INTERRUPTED_RESPONSE_MARKER
    # The heal is persisted, not just in-memory.
    reloaded = await _resume(tmp_path)
    assert len(reloaded) == 4


async def test_resume_does_not_heal_when_assistant_is_last(tmp_path):
    """A normally-terminated conversation (ends on assistant) is untouched."""
    path = _path(tmp_path)
    user = Message(role=Role.USER, content="hello")
    assistant = Message(role=Role.ASSISTANT, content="hi")
    path.write_text(user.model_dump_json() + "\n" + assistant.model_dump_json() + "\n")

    store = await _resume(tmp_path)
    assert len(store) == 2
    assert store.messages[-1].role == Role.ASSISTANT


async def test_resume_empty_is_not_healed(tmp_path):
    """An empty session stays empty — nothing to heal."""
    path = _path(tmp_path)
    path.write_text("")

    store = await _resume(tmp_path)
    assert len(store) == 0
