"""Compaction: when a session's prompt nears the model's limit, summarize the
older part of the conversation and send the summary in its place.

The summary is appended to the store as a user message with a Compaction
marker. The store keeps every message; project() sends the latest summary
and the messages after its cut, all as stored, so every call stays
reconstructible from store ranges.
"""

import json

from ..events import ContextCompacted
from ..llm.llm import LLM, ContextLengthExceeded
from ..llm.types import (
    Compaction,
    CompactionReason,
    Message,
    Role,
    TextPart,
    Usage,
)
from .agent import Agent
from .context import Context
from .meta import LastCall

SUMMARY_PROMPT = """\
You are compacting a conversation between a user and an AI agent that uses
tools. The agent will carry on with only your summary and the most recent
messages, so anything you leave out is lost to it.

Write the summary under these headings:
## Task: what the user asked for, in their words where it matters
## Done: what is finished, with file paths, commands and results
## Decisions: choices made and why, and constraints the user set
## Open: errors not yet fixed, questions not yet answered
## Next: what the agent was about to do

Be specific: paths, names, numbers, exact error messages. Leave out tool
output that no longer matters. Reply with the summary only."""

CHARS_PER_TOKEN = 4
TOOL_RESULT_CHARS = 2_000


class CompactionFailed(Exception):
    """The summary call returned no text. The store is unchanged."""


class CompactingContext(Context):
    """A Context that compacts itself once the next prompt reaches
    `compact_at` of the context window, keeping about `keep_recent` of it in
    the newest messages verbatim. The window is `context_window` when set,
    else the model's (LLM.context_window()). Subclass it to change the
    settings:

        class SweContext(CompactingContext):
            compact_at = 0.7

        agent = Agent(llm, tools, context_cls=SweContext)
    """

    context_window: int | None = None
    compact_at: float = 0.8
    keep_recent: float = 0.15
    summary_prompt: str = SUMMARY_PROMPT

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._last_call: LastCall | None = None

    def record_usage(self, usage: Usage | None) -> None:
        if usage is not None:
            self._last_call = LastCall(
                prompt_tokens=usage.prompt_tokens, store_len=len(self._store)
            )

    def restore_last_call(self, last_call: LastCall) -> None:
        last = latest_summary_index(self._store.messages)
        if last is not None and last >= last_call.store_len:
            return
        self._last_call = last_call

    def prompt_tokens(self) -> int:
        """How big the next prompt will be: the last call's prompt, as its
        usage reported it, plus an estimate for the messages added since.
        Without a last call (none yet, or a summary came after it), all of
        it is an estimate."""
        messages = self._store.messages
        if self._last_call is None:
            system = len(self.system_prompt or "") // CHARS_PER_TOKEN
            return system + sum(estimate_tokens(m) for m in self.project())
        added = messages[self._last_call.store_len :]
        return self._last_call.prompt_tokens + sum(
            estimate_tokens(m) for m in added if m.compaction is None
        )

    async def window(self, llm: LLM) -> int:
        """The context window, in tokens: `context_window` when set, else
        the model's."""
        if self.context_window is not None:
            return self.context_window
        return await llm.context_window()

    async def assemble(self, *, llm: LLM | None = None) -> list[Message]:
        if llm is not None:
            window = await self.window(llm)
            if self.prompt_tokens() >= self.compact_at * window:
                await self._compact(llm, CompactionReason.THRESHOLD, window)
        return await super().assemble(llm=llm)

    async def on_overflow(self, llm: LLM) -> bool:
        """The prompt didn't fit, so the window is smaller than it, whatever
        the model was thought to take."""
        window = min(await self.window(llm), self.prompt_tokens())
        summary = await self._compact(llm, CompactionReason.OVERFLOW, window)
        return summary is not None

    async def compact(self, llm: LLM, *, reason: CompactionReason) -> Message | None:
        """Summarize everything before a new cut and append the summary.
        Returns None when nothing is old enough to summarize. Raises
        CompactionFailed when the summary call returns no text."""
        return await self._compact(llm, reason, await self.window(llm))

    async def _compact(
        self, llm: LLM, reason: CompactionReason, window: int
    ) -> Message | None:
        messages = self._store.messages
        last = latest_summary_index(messages)
        start = messages[last].compaction.through if last is not None else 0
        keep_recent = int(self.keep_recent * window)
        cut = safe_cut(messages, start=start, keep_recent=keep_recent)
        if cut is None:
            return None

        older = [m for m in messages[start:cut] if m.compaction is None]
        earlier = text_of(messages[last]) if last is not None else None
        tokens_before = self.prompt_tokens()
        text = await self._summarize(llm, older, earlier)

        summary = Message(
            role=Role.USER,
            content=render_summary(text, task=first_user_text(messages)),
            compaction=Compaction(
                through=cut, tokens_before=tokens_before, reason=reason
            ),
        )
        self.add(summary)
        self.events.emit(
            ContextCompacted(
                through=cut,
                summary_index=len(self._store) - 1,
                tokens_before=tokens_before,
                reason=reason,
            )
        )
        self._last_call = None
        self.render_again()
        return summary

    async def _summarize(
        self, llm: LLM, older: list[Message], earlier: str | None
    ) -> str:
        """A summary of the `earlier` summary, if any, and the `older`
        messages. When the model refuses that as too long, the first half of
        the messages is summarized, then that summary with the second half."""
        transcript = render_transcript(older)
        if earlier is not None:
            transcript = f"[earlier summary]\n{earlier}\n\n{transcript}"
        try:
            return await self._summary_call(llm, transcript)
        except ContextLengthExceeded:
            if len(older) < 2:
                raise
        half = len(older) // 2
        first = await self._summarize(llm, older[:half], earlier)
        return await self._summarize(llm, older[half:], first)

    async def _summary_call(self, llm: LLM, transcript: str) -> str:
        """One call to the model, run and recorded like a sub-agent."""
        summarizer = Agent(llm=llm, tools=[], prompt=self.summary_prompt, max_turns=1)
        text = ""
        with self.session.spawn(
            spawned_by="compaction", task="Summarize the conversation so far"
        ) as scope:
            context = scope.new_context(prompt=summarizer.template)
            context.add(Message(role=Role.USER, content=transcript))
            async for message in summarizer.run(context, reasoning=False):
                if message.role is Role.ASSISTANT and message.content:
                    text = message.content
        if not text.strip():
            raise CompactionFailed("the summary call returned no text")
        return text

    def project(self) -> list[Message]:
        messages = self._store.messages
        last = latest_summary_index(messages)
        if last is None:
            return messages
        cut = messages[last].compaction.through
        return [
            messages[last],
            *(m for m in messages[cut:] if m.compaction is None),
        ]


def latest_summary_index(messages: list[Message]) -> int | None:
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].compaction is not None:
            return i
    return None


def safe_cut(messages: list[Message], *, start: int, keep_recent: int) -> int | None:
    """Where the verbatim tail begins: the latest assistant message after
    `start` with at least `keep_recent` tokens from it to the end. None if
    there is none.

    The loop answers every tool call before the next LLM call, so no call is
    still open at an assistant message: cutting there never separates a call
    from its result. Starting the tail with an assistant message also keeps
    the summary from being followed by another user message.
    """
    kept = 0
    for i in range(len(messages) - 1, start, -1):
        if messages[i].compaction is not None:
            continue
        kept += estimate_tokens(messages[i])
        if kept >= keep_recent and messages[i].role is Role.ASSISTANT:
            return i
    return None


def estimate_tokens(message: Message) -> int:
    return len(text_of(message)) // CHARS_PER_TOKEN + 4


def text_of(message: Message) -> str:
    parts: list[str] = []
    if isinstance(message.content, str):
        parts.append(message.content)
    elif isinstance(message.content, list):
        parts.extend(
            p.text if isinstance(p, TextPart) else f"[{p.type}]"
            for p in message.content
        )
    for call in message.tool_calls or []:
        parts.append(f"{call.name}({json.dumps(call.arguments)})")
    return "\n".join(parts)


def render_transcript(messages: list[Message]) -> str:
    """The older messages as one plain-text transcript. Plain text needs no
    tool schemas on the summary call, and clipping long tool results keeps
    the call well under the model's limit."""
    blocks = []
    for message in messages:
        text = text_of(message)
        if message.role is Role.TOOL:
            label = "tool result"
            if len(text) > TOOL_RESULT_CHARS:
                hidden = len(text) - TOOL_RESULT_CHARS
                text = f"{text[:TOOL_RESULT_CHARS]}\n[{hidden} more characters]"
        else:
            label = message.role.value
        blocks.append(f"[{label}]\n{text}")
    return "\n\n".join(blocks)


def render_summary(text: str, *, task: str) -> str:
    return (
        "<conversation-summary>\n"
        "The start of this conversation was compacted into this summary. "
        "The messages after it are verbatim.\n\n"
        f"The user's first message:\n{task}\n\n"
        f"{text.strip()}\n"
        "</conversation-summary>"
    )


def first_user_text(messages: list[Message]) -> str:
    first = next(
        (m for m in messages if m.role is Role.USER and m.compaction is None),
        None,
    )
    return text_of(first) if first is not None else ""
