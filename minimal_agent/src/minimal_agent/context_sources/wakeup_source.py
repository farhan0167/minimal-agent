"""WakeupSource — the time now and the booked wake-up, refreshed per run."""

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .base import Placement

if TYPE_CHECKING:
    from ..agent.view import SessionView


class WakeupSource:
    """Gives the model the time, which it needs to write an exact wake
    time, and reminds it of a wake-up it booked. WorkspaceSource's date is
    a snapshot from the session's start, so after a long sleep it is out
    of date. The Agent adds this source when it has the sleep tool."""

    placement = Placement.RUN
    name = "wakeup"

    async def gather(self, session: "SessionView") -> str | None:
        lines = [f"Now: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC."]
        booked = await session.wakeup.pending()
        if booked is not None:
            lines.append(
                f"You have a wake-up booked for {booked.at:%Y-%m-%d %H:%M:%S} UTC: "
                f'"{booked.note}". Call cancel_sleep if you no longer need it.'
            )
        return "\n".join(lines)
