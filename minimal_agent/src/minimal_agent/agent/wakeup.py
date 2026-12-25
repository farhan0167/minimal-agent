"""The wakeup facet: lets a tool book a time for the session to carry on.

A host that can resume a session later (the sessions worker) loads it with
its own facet. Everywhere else, sub-agents and bare contexts included, the
view carries NoWakeup.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class WakeupUnavailable(RuntimeError):
    """This host can't resume the session later."""


@dataclass(frozen=True)
class Wakeup:
    at: datetime
    note: str
    item_id: str


class WakeupFacet(Protocol):
    """One booked wake-up per session. When it is due, the session's agent
    runs again and gets the note back."""

    async def schedule(self, at: datetime, note: str) -> Wakeup:
        """Book a wake-up at `at` (timezone-aware), replacing any booked one."""
        ...

    async def cancel(self) -> bool:
        """Cancel the booked wake-up. False if none was booked."""
        ...

    async def pending(self) -> Wakeup | None: ...


class NoWakeup:
    async def schedule(self, at: datetime, note: str) -> Wakeup:
        raise WakeupUnavailable("This host can't resume the session later.")

    async def cancel(self) -> bool:
        return False

    async def pending(self) -> Wakeup | None:
        return None
