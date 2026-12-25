"""The `ask_user` tool: ask the user a question and wait for the answer."""

from ....agent.wakeup import WakeupSlot
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._wake_time import utc_now, wake_time, wake_time_error
from .schema import MAX_OPTIONS, AskUserInput

ASKED = "Asked. The reply comes as the user's next message."


class AskUnavailable(RuntimeError):
    """This host can't ask the user and wait for the reply."""


class AskUser(BaseTool[AskUserInput, str]):
    """Where the user is right there (ctx.ask_callback, as in a terminal),
    asks and returns the answer. Otherwise pauses the session until the
    reply, booking a REPLY_TIMEOUT wake-up if the agent set a time limit.
    Sub-agents and bare contexts can do neither: a tool error."""

    name = "ask_user"
    input_schema = AskUserInput

    async def validate(self, args: AskUserInput, ctx: ToolContext) -> ValidationResult:
        if len(args.options) > MAX_OPTIONS:
            return ValidationErr(f"Give at most {MAX_OPTIONS} options.")
        if args.multiple and len(args.options) < 2:
            return ValidationErr(
                "multiple needs at least 2 options. Set it to false to ask one."
            )
        if args.wait_until is not None and args.wait_seconds is not None:
            return ValidationErr(
                "Give wait_until or wait_seconds, not both. Set the other to null."
            )
        has_limit = args.wait_until is not None or args.wait_seconds is not None
        if has_limit and args.if_no_reply is None:
            return ValidationErr("Say in if_no_reply what you'll do if no reply comes.")
        if not has_limit and args.if_no_reply is not None:
            return ValidationErr(
                "if_no_reply needs wait_until or wait_seconds. Set it to null "
                "to wait as long as it takes."
            )
        if not has_limit:
            return ValidationOk()
        error = wake_time_error(
            args.wait_until,
            args.wait_seconds,
            utc_now(),
            until_field="wait_until",
            seconds_field="wait_seconds",
        )
        return ValidationErr(error) if error else ValidationOk()

    async def invoke(self, args: AskUserInput, ctx: ToolContext) -> str:
        if ctx.ask_callback is not None:
            answer = await ctx.ask_callback(args.question, args.options, args.multiple)
            return f"The user answered: {answer}"
        if not ctx.session.wakeup.available:
            raise AskUnavailable("This host can't ask the user and wait for the reply.")
        if args.if_no_reply is None:
            ctx.suspend.set()
            return ASKED
        at = wake_time(args.wait_until, args.wait_seconds, utc_now())
        note = (
            f"No reply to your question: {args.question}\n"
            f"You planned: {args.if_no_reply}"
        )
        await ctx.session.wakeup.schedule(at, note, WakeupSlot.REPLY_TIMEOUT)
        ctx.suspend.set()
        return f"{ASKED} If none comes by {at:%Y-%m-%d %H:%M:%S} UTC, you'll be woken."
