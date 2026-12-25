"""The `sleep` and `cancel_sleep` tools: pause the session until a set time."""

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._wake_time import utc_now, wake_time, wake_time_error
from .schema import CancelSleepInput, SleepInput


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
        error = wake_time_error(
            args.until,
            args.seconds,
            utc_now(),
            until_field="until",
            seconds_field="seconds",
        )
        return ValidationErr(error) if error else ValidationOk()

    async def invoke(self, args: SleepInput, ctx: ToolContext) -> str:
        at = wake_time(args.until, args.seconds, utc_now())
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
