"""What goes into an inbox, and what a worker claims from it."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from ..llm.types import ContentPart, Message, ReasoningEffort, Role


class InboxKind(StrEnum):
    USER = "user"
    REMINDER = "reminder"
    NOTIFICATION = "notification"


class WakeupSlot(StrEnum):
    """A session has at most one pending REMINDER item per slot: putting a
    new one cancels the old."""

    SLEEP = "sleep"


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


class InboxItem(BaseModel):
    """Something for a session's agent. USER items are what a person wrote;
    REMINDER and NOTIFICATION items reach the model as a tagged user message, so
    it knows no person typed them.

    run_at is when the item is due (None means now). Items with the same
    dedupe_key are stored once. reasoning and effort are the Thinking
    settings for the run a USER item starts; see agent.run(). Only
    REMINDER items take a slot; see WakeupSlot.
    """

    session_id: str
    kind: InboxKind
    content: str | list[ContentPart]
    run_at: datetime | None = None
    dedupe_key: str | None = None
    reasoning: bool = True
    effort: ReasoningEffort | None = None
    slot: WakeupSlot | None = None

    @model_validator(mode="after")
    def _check(self) -> "InboxItem":
        if self.kind != InboxKind.USER and not isinstance(self.content, str):
            raise ValueError(f"{self.kind} items take text content")
        if self.run_at is not None and self.run_at.tzinfo is None:
            raise ValueError("run_at must be timezone-aware")
        if self.slot is not None and self.kind != InboxKind.REMINDER:
            raise ValueError("only REMINDER items take a slot")
        return self

    def is_due(self, now: datetime) -> bool:
        return self.run_at is None or self.run_at <= now

    def to_message(self) -> Message:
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
        )


class PendingItem(BaseModel):
    """Something waiting for a session's agent: a queued message, a
    notification or a reminder."""

    id: str
    kind: InboxKind
    content: str | list[ContentPart]
    run_at: datetime | None
    created_at: datetime
    slot: WakeupSlot | None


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
