"""The `sleep` and `cancel_sleep` tools: pause the session until a set time."""

from datetime import datetime, timedelta, timezone

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .schema import CancelSleepInput, SleepInput

SHORTEST_SLEEP = timedelta(seconds=30)
LONGEST_WAIT = timedelta(days=1)
LONGEST_SLEEP = timedelta(days=366)


def wake_time(args: SleepInput, now: datetime) -> datetime:
    return args.until or now + timedelta(seconds=args.seconds)


class Sleep(BaseTool[SleepInput, str]):
    """Books a wake-up through ctx.session.wakeup and pauses the session.
    Hosts that can't resume a session later give a tool error instead."""

    name = "sleep"
    input_schema = SleepInput

    async def validate(self, args: SleepInput, ctx: ToolContext) -> ValidationResult:
        if (args.until is None) == (args.seconds is None):
            return ValidationErr(
                "Give exactly one of until or seconds, and set the other to null."
            )
        wait = timedelta(seconds=args.seconds or 0)
        if args.seconds is not None and not SHORTEST_SLEEP <= wait <= LONGEST_WAIT:
            return ValidationErr(
                "seconds must be 30 to 86400 (a day). For longer, give until."
            )
        now = datetime.now(timezone.utc)
        at = wake_time(args, now)
        if at < now + SHORTEST_SLEEP:
            return ValidationErr(
                f"{at:%Y-%m-%d %H:%M:%S} UTC is less than 30 seconds from now. "
                f"Now is {now:%Y-%m-%d %H:%M:%S} UTC."
            )
        if at > now + LONGEST_SLEEP:
            return ValidationErr("Can't sleep for more than a year.")
        return ValidationOk()

    async def invoke(self, args: SleepInput, ctx: ToolContext) -> str:
        at = wake_time(args, datetime.now(timezone.utc)).astimezone(timezone.utc)
        await ctx.session.wakeup.schedule(at, args.note)
        ctx.suspend.set()
        return f"Sleeping until {at:%Y-%m-%d %H:%M:%S} UTC."


class CancelSleep(BaseTool[CancelSleepInput, str]):
    name = "cancel_sleep"
    input_schema = CancelSleepInput

    async def invoke(self, args: CancelSleepInput, ctx: ToolContext) -> str:
        if await ctx.session.wakeup.cancel():
            return "Wake-up cancelled."
        return "No wake-up was booked."
