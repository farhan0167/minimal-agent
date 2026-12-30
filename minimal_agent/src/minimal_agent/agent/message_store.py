"""Append-only message storage.

The single source of truth for the conversation. Never mutated for
context-window reasons — that's the projection's job.

When constructed with `save`, each append() also hands the message to it,
which is how a recorded scope keeps its transcript in Storage. Without it,
the store lives in memory only.
"""

import logging
from collections.abc import Callable

from ..llm.types import Message, Role

logger = logging.getLogger(__name__)

# Marker text committed in place of (or alongside) an assistant reply that was
# cut off mid-stream — e.g. the client disconnected while tokens were still
# arriving. Recorded truthfully so the model sees on the next turn that its
# previous response was interrupted and can react (resume, restate, etc.).
INTERRUPTED_RESPONSE_MARKER = "[response interrupted before completion]"


class MessageStore:
    def __init__(self, *, save: Callable[[Message], None] | None = None) -> None:
        self._messages: list[Message] = []
        self._save = save
        # Healing actions resume() took (synthetic appends), recorded so
        # session loading can report them (e.g. on a session.loaded event).
        self.healing_actions: list[str] = []

    def append(self, msg: Message) -> None:
        """Append a message, and save it if the store has `save`."""
        self._messages.append(msg)
        if self._save is not None:
            self._save(msg)

    @classmethod
    def resume(
        cls,
        messages: list[Message],
        *,
        save: Callable[[Message], None] | None = None,
    ) -> "MessageStore":
        """Rebuild a store from saved messages, repairing what a crash or
        an interrupted run left behind.

        Validates tool_use/tool_result pairing. Messages the repair appends
        go through `save`, so the saved transcript matches the history the
        model is about to be given. For a read that must not repair, use the
        messages as they are.
        """
        store = cls(save=save)
        store._messages = list(messages)
        store._validate_tool_pairs()
        store._heal_trailing_user_message()
        return store

    def _validate_tool_pairs(self) -> None:
        """Verify tool_call / tool_result pairing integrity.

        Checks two directions:
        1. Every tool result must reference a preceding tool call.
           Violation → corruption → raise ValueError.
        2. Every tool call must have a matching tool result.
           Orphaned tool calls at the *tail* of the conversation are
           interrupt/crash artifacts — we append synthetic error results
           to close them (truthful: the tool *was* interrupted).
           Orphaned tool calls mid-conversation indicate deeper corruption
           → raise ValueError.
        """
        seen_tool_call_ids: set[str] = set()
        seen_tool_result_ids: set[str] = set()

        for msg in self._messages:
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    seen_tool_call_ids.add(tc.id)
            if msg.role == Role.TOOL and msg.tool_call_id:
                if msg.tool_call_id not in seen_tool_call_ids:
                    raise ValueError(
                        f"Orphaned tool result: tool_call_id={msg.tool_call_id!r} "
                        f"has no matching tool_call in a preceding assistant message"
                    )
                seen_tool_result_ids.add(msg.tool_call_id)

        orphaned_call_ids = seen_tool_call_ids - seen_tool_result_ids
        if not orphaned_call_ids:
            return

        # Determine which orphaned calls are at the tail vs mid-conversation.
        # Walk backwards: collect tool_call_ids from the last assistant message
        # that has tool_calls. Any orphaned ids in that set are tail orphans;
        # the rest are mid-conversation corruption.
        tail_call_ids: set[str] = set()
        for msg in reversed(self._messages):
            if msg.tool_calls:
                tail_call_ids = {tc.id for tc in msg.tool_calls}
                break

        tail_orphans = orphaned_call_ids & tail_call_ids
        mid_orphans = orphaned_call_ids - tail_orphans

        if mid_orphans:
            raise ValueError(
                f"Orphaned tool call(s) mid-conversation: {mid_orphans!r} "
                f"have no matching tool results — this indicates corruption"
            )

        # Tail orphans: append synthetic interrupt results (truthful record).
        for orphan_id in tail_orphans:
            msg = Message(
                role=Role.TOOL,
                tool_call_id=orphan_id,
                content=(
                    "error: tool execution was interrupted "
                    "— you may retry this tool call"
                ),
            )
            self.append(msg)
            self.healing_actions.append(f"synthetic_tool_result:{orphan_id}")
            logger.info(
                "Appended synthetic interrupt result for tool_call_id=%s",
                orphan_id,
            )

    def _heal_trailing_user_message(self) -> None:
        """Close a conversation that ends on an unanswered user message.

        A trailing user message with no following assistant reply is an
        interrupt/crash artifact: the request was persisted, but the response
        was cut off before any assistant message was committed (e.g. the
        client disconnected mid-stream). Left as-is, the next user message
        produces two user turns in a row, which many chat templates reject
        ("roles must alternate").

        We append a synthetic assistant message marking the interruption —
        the same truthful-record approach `_validate_tool_pairs` uses for
        orphaned tool calls. The model sees on its next turn that the prior
        response never completed.

        A summary (a user message with a compaction marker) is not a
        request: the message looked at is the last one that isn't a summary.
        """
        conversation = [m for m in self._messages if m.compaction is None]
        if not conversation or conversation[-1].role != Role.USER:
            return

        self.append(Message(role=Role.ASSISTANT, content=INTERRUPTED_RESPONSE_MARKER))
        self.healing_actions.append("interrupted_response_marker")
        logger.info(
            "Healed trailing unanswered user message with an interrupted-"
            "response marker (likely mid-stream interrupt artifact)."
        )

    @property
    def messages(self) -> list[Message]:
        """Read-only view of all stored messages.

        Returns a copy so callers cannot mutate storage.
        """
        return list(self._messages)

    def __len__(self) -> int:
        return len(self._messages)
