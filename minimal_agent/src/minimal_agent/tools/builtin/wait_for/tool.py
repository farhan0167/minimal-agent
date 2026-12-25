"""The `wait_for` and `cancel_wait` tools: pause the session until an event
the host publishes."""

from dataclasses import dataclass
from inspect import cleandoc

from ....llm.types import LLMTool
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._wake_time import time_limit_error, utc_now, wake_time
from .schema import CancelWaitInput, WaitForInput


@dataclass(frozen=True)
class Event:
    """An event the host publishes. description tells the model when it
    happens. key, if given, tells the model what says which one, such as
    "the commit sha": the agent must then wait with that key, and the host
    publishes with it. Without key, the event is waited for and published
    without one."""

    name: str
    description: str
    key: str | None = None

    def listed(self) -> str:
        description = self.description.rstrip(".")
        if self.key is None:
            return f"- {self.name}: {description}. No key."
        return f"- {self.name}: {description}. Key: {self.key.rstrip('.')}."


def waiting_for(event: str, key: str | None) -> str:
    """How the tools name a wait to the model: "ci.finished (a1b2c3)"."""
    return event if key is None else f"{event} ({key})"


class WaitFor(BaseTool[WaitForInput, str]):
    """Waits through ctx.session.wakeup for one of the events the host
    publishes with SessionClient.publish(), and pauses the session. Hosts
    that can't resume a session later give a tool error instead."""

    name = "wait_for"
    input_schema = WaitForInput

    def __init__(self, events: list[Event]) -> None:
        if not events:
            raise ValueError("WaitFor needs at least one event")
        self.events = {event.name: event for event in events}
        if len(self.events) != len(events):
            raise ValueError("WaitFor got two events with the same name")

    def as_llm_tool(self) -> LLMTool:
        listed = "\n".join(event.listed() for event in self.events.values())
        description = f"{cleandoc(WaitForInput.__doc__)}\n\nEvents:\n{listed}"
        return LLMTool.from_model(
            self.input_schema, name=self.name, description=description
        )

    async def validate(self, args: WaitForInput, ctx: ToolContext) -> ValidationResult:
        event = self.events.get(args.event)
        if event is None:
            return ValidationErr(
                f"Unknown event {args.event!r}. You can wait for: "
                f"{', '.join(self.events)}."
            )
        if event.key is not None and args.key is None:
            return ValidationErr(f"{event.name} needs a key: {event.key}.")
        if event.key is None and args.key is not None:
            return ValidationErr(f"{event.name} has no key. Set key to null.")
        error = time_limit_error(
            args.wait_until,
            args.wait_seconds,
            args.if_no_event,
            utc_now(),
            plan_field="if_no_event",
            runs_out="it doesn't come",
        )
        return ValidationErr(error) if error else ValidationOk()

    async def invoke(self, args: WaitForInput, ctx: ToolContext) -> str:
        named = waiting_for(args.event, args.key)
        waiting = f"Waiting for {named}. It comes as a notification."
        if args.if_no_event is None:
            await ctx.session.wakeup.wait_for(args.event, args.key)
            ctx.suspend.set()
            return waiting
        at = wake_time(args.wait_until, args.wait_seconds, utc_now())
        note = f"{named} didn't come in time.\nYou planned: {args.if_no_event}"
        await ctx.session.wakeup.wait_for(args.event, args.key, at, note)
        ctx.suspend.set()
        deadline = f"{at:%Y-%m-%d %H:%M:%S} UTC"
        return f"{waiting} If it hasn't come by {deadline}, you'll be woken."


class CancelWait(BaseTool[CancelWaitInput, str]):
    name = "cancel_wait"
    input_schema = CancelWaitInput

    async def invoke(self, args: CancelWaitInput, ctx: ToolContext) -> str:
        named = waiting_for(args.event, args.key)
        if await ctx.session.wakeup.cancel_wait(args.event, args.key):
            return f"Stopped waiting for {named}."
        return f"You weren't waiting for {named}."
