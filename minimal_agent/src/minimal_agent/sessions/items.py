"""What goes into an inbox, and what a worker claims from it."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from ..agent.wakeup import WakeupSlot
from ..config import Backend
from ..llm.types import ContentPart, Message, ReasoningEffort, Role


class InboxKind(StrEnum):
    USER = "user"
    REMINDER = "reminder"
    NOTIFICATION = "notification"
    APPROVAL = "approval"
    COMPACT = "compact"


class ItemStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    DELIVERED = "delivered"
    DONE = "done"
    CANCELLED = "cancelled"
    FAILED = "failed"


_TAGS = {InboxKind.REMINDER: "reminder", InboxKind.NOTIFICATION: "notification"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Decision(BaseModel):
    """The user's answer to a tool call waiting for their permission."""

    tool_call_id: str
    allowed: bool


class InboxItem(BaseModel):
    """Something for a session's agent. USER items are what a person wrote;
    REMINDER and NOTIFICATION items reach the model as a tagged user message, so
    it knows no person typed them. An APPROVAL item carries a decision; the
    worker applies it, running the call if it was allowed. A COMPACT item
    asks the worker to compact the session; its content is empty.

    run_at is when the item is due (None means now). Items with the same
    dedupe_key are stored once. reasoning and effort are the Thinking
    settings for the run a USER item starts; see agent.run(). backend and
    model, given together and only on USER items, choose the session's
    model from the run that item starts on; see Session.set_model(). Only
    REMINDER items take a slot; see WakeupSlot.

    A NOTIFICATION item with an event waits for it, and for its event_key
    if it has one: Inbox.publish() with that event and key makes it due
    with what was published. With a run_at as well, it is due then if the
    event hasn't come, and its content is what the agent gets.
    """

    session_id: str
    kind: InboxKind
    content: str | list[ContentPart]
    run_at: datetime | None = None
    dedupe_key: str | None = None
    reasoning: bool = True
    effort: ReasoningEffort | None = None
    backend: Backend | None = None
    model: str | None = None
    slot: WakeupSlot | None = None
    event: str | None = None
    event_key: str | None = None
    decision: Decision | None = None

    @model_validator(mode="after")
    def _check(self) -> "InboxItem":
        if self.kind != InboxKind.USER and not isinstance(self.content, str):
            raise ValueError(f"{self.kind} items take text content")
        if self.run_at is not None and self.run_at.tzinfo is None:
            raise ValueError("run_at must be timezone-aware")
        if self.slot is not None and self.kind != InboxKind.REMINDER:
            raise ValueError("only REMINDER items take a slot")
        if self.event is not None and self.kind != InboxKind.NOTIFICATION:
            raise ValueError("only NOTIFICATION items wait for an event")
        if self.event_key is not None and self.event is None:
            raise ValueError("an event_key needs an event")
        if (self.decision is not None) != (self.kind == InboxKind.APPROVAL):
            raise ValueError("APPROVAL items, and only they, take a decision")
        if (self.backend is None) != (self.model is None):
            raise ValueError("backend and model go together")
        if self.model is not None and self.kind != InboxKind.USER:
            raise ValueError("only USER items choose a model")
        return self

    def is_due(self, now: datetime) -> bool:
        if self.event is not None and self.run_at is None:
            return False
        return self.run_at is None or self.run_at <= now

    def to_message(self) -> Message:
        """The item as it enters the transcript. Not for APPROVAL or COMPACT
        items: the worker applies those."""
        if self.kind == InboxKind.USER:
            return Message(role=Role.USER, content=self.content)
        tag = _TAGS[self.kind]
        return Message(role=Role.USER, content=f"<{tag}>\n{self.content}\n</{tag}>")


class StoredItem(InboxItem):
    id: str = Field(default_factory=lambda: uuid4().hex)
    status: ItemStatus = ItemStatus.PENDING
    created_at: datetime = Field(default_factory=utc_now)
    claim_id: str | None = None
    error: str | None = None

    def order(self) -> tuple[datetime, datetime]:
        return (self.run_at or self.created_at, self.created_at)

    def to_pending(self) -> "PendingItem":
        return PendingItem(
            id=self.id,
            kind=self.kind,
            content=self.content,
            run_at=self.run_at,
            created_at=self.created_at,
            slot=self.slot,
            event=self.event,
            event_key=self.event_key,
            decision=self.decision,
        )


class PendingItem(BaseModel):
    """Something waiting for a session's agent: a queued message, a
    notification, a reminder, a wait for an event, or a decision the worker
    hasn't applied yet."""

    id: str
    kind: InboxKind
    content: str | list[ContentPart]
    run_at: datetime | None
    created_at: datetime
    slot: WakeupSlot | None
    event: str | None
    event_key: str | None
    decision: Decision | None


@dataclass
class Claim:
    """The items a worker took for one turn of one session, in order.

    Includes leftovers from a worker that died mid-turn. run_id labels the
    turn's events in the feed.
    """

    id: str
    session_id: str
    run_id: str
    items: list[StoredItem]

    def undelivered(self) -> list[StoredItem]:
        return [i for i in self.items if i.status == ItemStatus.CLAIMED]
