"""The `ask_user` tool: ask the user a question and wait for the answer."""

from ....agent.wakeup import WakeupSlot
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._wake_time import time_limit_error, utc_now, wake_time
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
        error = time_limit_error(
            args.wait_until,
            args.wait_seconds,
            args.if_no_reply,
            utc_now(),
            plan_field="if_no_reply",
            runs_out="no reply comes",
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
