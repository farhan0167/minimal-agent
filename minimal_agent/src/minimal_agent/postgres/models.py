"""The tables, as SQLAlchemy models. A change here needs a migration in
migrations/versions; see migrations/README.md."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Text,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..sessions.items import StoredItem


def session_id_column(**kwargs) -> Mapped[str]:
    """A session_id column whose rows go when their session is deleted."""
    return mapped_column(
        Text, ForeignKey("sessions.session_id", ondelete="CASCADE"), **kwargs
    )


class Base(DeclarativeBase):
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict: JSON(none_as_null=True),
    }


class SessionRow(Base):
    """A session's metadata, and the registered agent that owns it."""

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_name: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime]
    meta: Mapped[dict]
    """SessionMeta.to_dict()."""


class RecordRow(Base):
    """One record of a scope's messages, events, runs or calls log."""

    __tablename__ = "records"
    __table_args__ = (Index("records_by_log", "session_id", "scope", "log", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    session_id: Mapped[str] = session_id_column()
    scope: Mapped[str] = mapped_column(Text)
    log: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    """The record's JSON, exactly as written."""


class SubAgentRow(Base):
    """A sub-agent's agent.json."""

    __tablename__ = "sub_agents"

    session_id: Mapped[str] = session_id_column(primary_key=True)
    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_id: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict]


class BlobRow(Base):
    __tablename__ = "blobs"

    session_id: Mapped[str] = session_id_column(primary_key=True)
    ref: Mapped[str] = mapped_column(Text, primary_key=True)
    body: Mapped[str] = mapped_column(Text)


class InboxItemRow(Base):
    """A StoredItem: something waiting for a session's agent, and its
    status."""

    __tablename__ = "inbox_items"
    __table_args__ = (
        Index(
            "inbox_items_dedupe_key",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status <> 'cancelled'"),
        ),
        Index(
            "inbox_items_open",
            "session_id",
            postgresql_where=text("status IN ('pending', 'claimed', 'delivered')"),
        ),
        Index(
            "inbox_items_waiting",
            "event",
            "event_key",
            postgresql_where=text("status = 'pending' AND event IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = session_id_column()
    kind: Mapped[str] = mapped_column(Text)
    content: Mapped[str | list] = mapped_column(JSON)
    run_at: Mapped[datetime | None]
    dedupe_key: Mapped[str | None] = mapped_column(Text)
    reasoning: Mapped[bool]
    effort: Mapped[str | None] = mapped_column(Text)
    backend: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    slot: Mapped[str | None] = mapped_column(Text)
    event: Mapped[str | None] = mapped_column(Text)
    event_key: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[dict | None]
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]
    claim_id: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    @classmethod
    def from_item(cls, item: StoredItem) -> "InboxItemRow":
        return cls(**item.model_dump(mode="json") | _times(item))

    def to_item(self) -> StoredItem:
        return StoredItem.model_validate(
            {column.key: getattr(self, column.key) for column in self.__table__.c}
        )


class FeedEventRow(Base):
    """One event of a session's feed."""

    __tablename__ = "feed_events"

    session_id: Mapped[str] = session_id_column(primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    type: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict]


class SettingRow(Base):
    __tablename__ = "settings"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict | list | str | int | float | bool] = mapped_column(JSON)


def _times(item: StoredItem) -> dict:
    """The item's times as datetimes: model_dump(mode="json") makes them
    strings."""
    return {"run_at": item.run_at, "created_at": item.created_at}
