"""The wakeup facet: lets a tool book a time for the session to carry on.

A host that can resume a session later (the sessions worker) loads it with
its own facet. Everywhere else, sub-agents and bare contexts included, the
view carries NoWakeup.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class WakeupUnavailable(RuntimeError):
    """This host can't resume the session later."""


class WakeupSlot(StrEnum):
    """A session has at most one booked wake-up per slot: booking a new one
    replaces the old."""

    SLEEP = "sleep"
    REPLY_TIMEOUT = "reply_timeout"


@dataclass(frozen=True)
class Wakeup:
    at: datetime
    note: str
    item_id: str


class WakeupFacet(Protocol):
    """When a booked wake-up is due, the session's agent runs again and gets
    the note back. SLEEP is the sleep tool's; REPLY_TIMEOUT is ask_user's,
    and the user's next message cancels it."""

    available: bool
    """Whether this host can resume the session later."""

    async def schedule(
        self, at: datetime, note: str, slot: WakeupSlot = WakeupSlot.SLEEP
    ) -> Wakeup:
        """Book a wake-up at `at` (timezone-aware), replacing the slot's
        booked one."""
        ...

    async def cancel(self, slot: WakeupSlot = WakeupSlot.SLEEP) -> bool:
        """Cancel the slot's booked wake-up. False if none was booked."""
        ...

    async def pending(self) -> Wakeup | None:
        """The SLEEP slot's booked wake-up."""
        ...


class NoWakeup:
    available = False

    async def schedule(
        self, at: datetime, note: str, slot: WakeupSlot = WakeupSlot.SLEEP
    ) -> Wakeup:
        raise WakeupUnavailable("This host can't resume the session later.")

    async def cancel(self, slot: WakeupSlot = WakeupSlot.SLEEP) -> bool:
        return False

    async def pending(self) -> Wakeup | None:
        return None
