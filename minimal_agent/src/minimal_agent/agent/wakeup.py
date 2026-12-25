"""The wakeup facet: lets a tool have the session carry on later, at a
set time, when an event happens, or when its own work finishes.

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

    async def wait_for(
        self,
        event: str,
        key: str | None = None,
        at: datetime | None = None,
        note: str = "",
    ) -> None:
        """Wake the session when the host publishes `event` with this `key`
        (None: published without one); the agent gets what was published.
        With `at`, wake then instead if the event hasn't come, and the agent
        gets `note`. Replaces the session's earlier wait for the same event
        and key."""
        ...

    async def cancel_wait(self, event: str, key: str | None = None) -> bool:
        """Stop waiting for `event` with this `key`. False if the session
        wasn't waiting."""
        ...

    async def notify(self, text: str) -> None:
        """Wake the session now: its agent gets `text` as a notification,
        once its current run ends. For a tool whose work finishes after its
        call returns, such as a background job."""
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

    async def wait_for(
        self,
        event: str,
        key: str | None = None,
        at: datetime | None = None,
        note: str = "",
    ) -> None:
        raise WakeupUnavailable("This host can't resume the session later.")

    async def cancel_wait(self, event: str, key: str | None = None) -> bool:
        return False

    async def notify(self, text: str) -> None:
        raise WakeupUnavailable("This host can't resume the session later.")
