"""Context — composes a MessageStore with the agent's prompt and a projection
strategy.

The Agent interacts with the conversation exclusively through this class.
Storage is append-only; projection is where shaping lives.

The prompt is a template, rendered once per session (see
`ensure_prompt_rendered`). Everything else the model sees is in the store,
so every call can be rebuilt from the store's ranges and the prompt.
"""

from collections.abc import Mapping

from ..events import CallRequest, EventEmitter, ProjectionEntry, hash_messages
from ..llm.llm import LLM
from ..llm.types import Message, Role, Usage
from ..prompt import Value
from ..prompt.template import PromptTemplate
from .message_store import MessageStore
from .meta import LastCall
from .scope import NullScope, Scope
from .view import SessionView
from .workspace import Workspace


class Context:
    def __init__(
        self,
        *,
        prompt: PromptTemplate | str | None = None,
        variables: Mapping[str, Value] | None = None,
        scope: Scope | None = None,
        workspace: Workspace | None = None,
        session: SessionView | None = None,
    ) -> None:
        """prompt is the template rendered into the system message; text is
        a template too. variables are the host's, rendered with it."""
        # The scope supplies both storage and the event seam. A bare
        # Context gets a NullScope: in-memory store, zero-sink emitter —
        # byte-identical behavior, nothing recorded.
        self._scope: Scope = scope if scope is not None else NullScope()
        self._store = self._scope.store
        self._template = PromptTemplate(prompt) if isinstance(prompt, str) else prompt
        self._variables = dict(variables or {})
        # The inside view of this session, handed to every tool call.
        # Normally minted by Scope.new_context(), which knows the session id
        # and state dir; a bare Context() builds the degraded one (no
        # session id, tempdir state) from its NullScope.
        self._session = (
            session
            if session is not None
            else SessionView(
                scope=self._scope, workspace=workspace, variables=self._variables
            )
        )
        self._prompt: str | None = None
        self._rendered = False
        self._render_again = False

    def add(self, msg: Message) -> None:
        """Append a message to the conversation."""
        self._store.append(msg)

    @property
    def store(self) -> MessageStore:
        """Access to the underlying store (for inspection, debugging, persistence)."""
        return self._store

    @property
    def scope(self) -> Scope:
        """The recording node this context hangs off (NullScope if bare)."""
        return self._scope

    @property
    def session(self) -> SessionView:
        """This session as seen from inside — the handle every tool call
        receives. One per Context, for its lifetime."""
        return self._session

    @property
    def template(self) -> PromptTemplate | None:
        """The template the prompt is rendered from."""
        return self._template

    @property
    def variables(self) -> Mapping[str, Value]:
        """The host's variables the prompt is rendered with."""
        return self._variables

    @property
    def system_prompt(self) -> str | None:
        """The rendered prompt, None before the first render or without a
        prompt. Agent.run() stamps it onto run.start after rendering."""
        return self._prompt or None

    @property
    def events(self) -> EventEmitter:
        """The scope's event seam — always present, zero sinks when bare."""
        return self._scope.events

    def get_messages(self) -> list[Message]:
        """Project the stored messages into what the LLM should see this turn:
        the rendered prompt as the system message, then project().

        Sync and pure — no I/O, no rendering — so UIs, tests, and debuggers
        can call it at any frequency. Before the first render there is no
        system message.
        """
        return self._with_system(self.project())

    def _with_system(self, projected: list[Message]) -> list[Message]:
        """Prepend the system message (if any) to a projection."""
        msgs: list[Message] = []
        system = self.system_prompt
        if system is not None:
            msgs.append(Message(role=Role.SYSTEM, content=system))
        msgs.extend(projected)
        return msgs

    async def ensure_prompt_rendered(self) -> None:
        """Render the prompt if it hasn't been rendered or restored, or if a
        compaction asked for it (render_again()).

        Agent.run() calls this at the start of each run, before run.start,
        so the prompt stays the same for the whole run and run.start records
        the one every call of the run saw. A template error propagates: a
        broken template fails the first run loudly. Nothing is kept until
        the render completes, so a failed render is tried again next time.
        """
        if self._rendered and not self._render_again:
            return
        if self._template is not None:
            self._prompt = await self._template.render(self._session, self._variables)
        self._rendered = True
        self._render_again = False

    def restore_prompt(self, prompt: str) -> None:
        """Use a prompt rendered earlier, such as the one a resumed session
        saved, instead of rendering it again."""
        self._prompt = prompt
        self._rendered = True
        self._render_again = False

    def render_again(self) -> None:
        """Have the next run render the prompt again, picking up changes to
        what it gathers. CompactingContext calls this after a compaction,
        which breaks the prompt cache anyway."""
        self._render_again = True

    async def assemble(self, *, llm: LLM | None = None) -> list[Message]:
        """The full input for one LLM call: the system prompt, then the
        projection.

        llm is the run's LLM, for a subclass that calls a model while
        assembling, such as CompactingContext. This class ignores it.

        Renders the prompt first if it never was, for contexts driven
        without Agent.run(); it never renders again mid-run. Every call
        emits one call.request recording what was assembled.
        """
        if not self._rendered:
            await self.ensure_prompt_rendered()
        # project() once: the same list is both sent and audited, so the
        # recorded ranges cannot drift from what the model actually saw.
        projected = self.project()
        msgs = self._with_system(projected)
        self._emit_call_request(msgs, projected)
        return msgs

    def record_usage(self, usage: Usage | None) -> None:
        """Called by Agent.run() after each LLM call with its usage, None
        when the backend reported none. This class ignores it."""

    def restore_last_call(self, last_call: LastCall) -> None:
        """Called by SessionManager.load_session() with the main agent's
        latest call, as the session saved it, so a resumed context knows how
        big its last prompt was. This class ignores it."""

    async def on_overflow(self, llm: LLM) -> bool:
        """Called by Agent.run() when the backend refuses a call because the
        input is too long. Return True after making project() return less,
        to have the call tried once more; this class returns False, and the
        error ends the run."""
        return False

    def _emit_call_request(
        self,
        msgs: list[Message],
        projected: list[Message],
    ) -> None:
        """Record the audit payload for one assembled input."""
        self._scope.events.emit(
            CallRequest(
                projected=self._projection_recipe(projected),
                store_len=len(self._store),
                assembled_sha256=hash_messages(msgs),
            )
        )

    def _projection_recipe(self, projected: list[Message]) -> list[ProjectionEntry]:
        """Express this call's projection as an ordered list of audit entries.

        The recipe is what reconstruct_call() replays to rebuild the exact
        model input, so it must describe what project() actually returned —
        never what the default would have returned. Each entry is one of:

        - `(start, end)` — a contiguous run of stored messages, by reference,
          replayed as `messages.jsonl[start:end]`.
        - `Message` — one message the model saw that is not in the store, by
          value. `CallLogSink` interns it into `blobs/` at persist time, so
          the record on disk holds a `{"blob": "sha256:…"}` ref.

        Entries are in the order the model saw them, so the two forms compose:
        a rewriting projection records ranges around the messages it left
        alone and blobs for the ones it replaced.

        Stored messages are matched by object identity, which is exact for any
        projection that *selects* them (the default, windows, filters) and
        O(len(projected)). A projection that rewrites (`model_copy()`) or
        synthesizes a message misses that index by construction — the copy is
        a different object — and the message is captured by value instead.
        This is what makes a summarizing or eliding Context reconstructible:
        the framework already holds project()'s return value here, so it can
        quote what it cannot reference.

        Recording position, never provenance: a by-value entry asserts only
        "the model saw this message here". Which stored message a rewrite
        derives from is the projection author's semantics, not something the
        framework can know — and a value-similarity guess would be exactly the
        dishonesty this recipe exists to refuse.
        """
        stored = self._store.messages
        index = {id(m): i for i, m in enumerate(stored)}

        entries: list[ProjectionEntry] = []
        start = prev = None

        def close_range() -> None:
            nonlocal start, prev
            if start is not None:
                entries.append((start, prev + 1))
                start = prev = None

        for msg in projected:
            i = index.get(id(msg))
            if i is None:
                # Not in the store: a rewrite or a synthetic message. Quote it.
                close_range()
                entries.append(msg)
            elif start is None:
                start = prev = i
            elif i == prev + 1:
                prev = i
            else:
                # A gap or a step backwards — both just start a new range, so
                # reordering selections are expressible too.
                close_range()
                start = prev = i
        close_range()
        return entries

    def project(self) -> list[Message]:
        """The projection strategy: the messages the LLM should see.

        Default: everything in the store. Override to implement a sliding
        window, summarization, token-aware truncation, etc. Supply the
        subclass to an Agent with `Agent(..., context_cls=MyContext)`.

        Contract:
        - Return a list of Messages for the LLM; the framework sends them
          in the order returned.
        - MUST NOT mutate the store. Projection is a *view*; the durable
          transcript is what the store holds. Filter and copy — never
          `self._store.messages.pop()`.
        - Called on every LLM call in the loop. Keep it cheap, or cache
          against the store's length.

        Whatever this returns is replayable by audit.reconstruct_call().
        Messages returned *as stored* (same objects) are recorded on
        call.request as store-index ranges; messages this method rewrites or
        synthesizes are captured by value into `blobs/`, since they exist
        nowhere else. Either way the recorded recipe reproduces exactly what
        the model saw — a summarizing or eliding subclass costs nothing but
        the bytes of the messages it invents. See _projection_recipe().
        """
        return self._store.messages
