"""SessionMeta: what is stored about a session besides its records."""

from dataclasses import asdict, dataclass
from datetime import datetime

from ..llm.types import Usage


@dataclass
class LastCall:
    """The main agent's latest LLM call, as its usage reported it: the size
    of the whole prompt sent, and how many messages the store held then."""

    prompt_tokens: int
    store_len: int


@dataclass
class SessionMeta:
    """What a Storage saves about each session: its session.json, in
    FileStorage."""

    session_id: str
    model: str
    backend: str
    created_at: datetime
    updated_at: datetime
    # The Context class this session's messages were projected through —
    # identity, like model and backend, and validated the same way on
    # resume. Always a real class name (the default stamps `Context`).
    context_cls: str
    usage: Usage | None = None
    last_call: LastCall | None = None

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "model": self.model,
            "backend": self.backend,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "context_cls": self.context_cls,
            "usage": self.usage.model_dump() if self.usage else None,
            "last_call": asdict(self.last_call) if self.last_call else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SessionMeta":
        return cls(
            session_id=data["session_id"],
            model=data["model"],
            backend=data["backend"],
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
            context_cls=data["context_cls"],
            usage=Usage(**data["usage"]) if data.get("usage") else None,
            last_call=LastCall(**data["last_call"]) if data.get("last_call") else None,
        )
