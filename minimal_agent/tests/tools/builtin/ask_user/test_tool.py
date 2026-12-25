"""The ask_user tool, run through the dispatcher."""

from datetime import datetime, timedelta, timezone

from minimal_agent.agent import NullScope, SessionView, Wakeup, WakeupSlot
from minimal_agent.llm.types import ToolCall
from minimal_agent.tools import dispatch
from minimal_agent.tools.builtin import AskUser
from minimal_agent.tools.context import ToolContext


class SlotWakeup:
    available = True

    def __init__(self) -> None:
        self.booked: dict[WakeupSlot, Wakeup] = {}

    async def schedule(
        self, at: datetime, note: str, slot: WakeupSlot = WakeupSlot.SLEEP
    ) -> Wakeup:
        self.booked[slot] = Wakeup(at=at, note=note, item_id=f"item-{slot}")
        return self.booked[slot]

    async def cancel(self, slot: WakeupSlot = WakeupSlot.SLEEP) -> bool:
        return self.booked.pop(slot, None) is not None

    async def pending(self) -> Wakeup | None:
        return self.booked.get(WakeupSlot.SLEEP)


def context(wakeup: SlotWakeup | None = None, ask_callback=None) -> ToolContext:
    return ToolContext(
        session=SessionView(scope=NullScope(), wakeup=wakeup),
        ask_callback=ask_callback,
    )


async def ask(ctx: ToolContext, **arguments) -> str:
    arguments = {
        "options": [],
        "multiple": False,
        "wait_until": None,
        "wait_seconds": None,
        "if_no_reply": None,
        **arguments,
    }
    message, _ = await dispatch(
        ToolCall(id="call_1", name="ask_user", arguments=arguments),
        {"ask_user": AskUser()},
        ctx,
    )
    return message.content


def now() -> datetime:
    return datetime.now(timezone.utc)


async def test_where_the_user_is_there_it_asks_and_returns_the_answer():
    asked = []

    async def ask_callback(question: str, options: list[str], multiple: bool) -> str:
        asked.append((question, options, multiple))
        return "staging"

    ctx = context(SlotWakeup(), ask_callback=ask_callback)

    result = await ask(ctx, question="Where to?", options=["staging", "prod"])

    assert result == "The user answered: staging"
    assert asked == [("Where to?", ["staging", "prod"], False)]
    assert not ctx.suspend.is_set()


async def test_multiple_reaches_the_callback():
    asked = []

    async def ask_callback(question: str, options: list[str], multiple: bool) -> str:
        asked.append(multiple)
        return "app, cron"

    ctx = context(SlotWakeup(), ask_callback=ask_callback)

    result = await ask(
        ctx, question="Delete which?", options=["app", "db", "cron"], multiple=True
    )

    assert result == "The user answered: app, cron"
    assert asked == [True]


async def test_multiple_needs_at_least_two_options():
    result = await ask(
        context(SlotWakeup()), question="?", options=["only"], multiple=True
    )

    assert result == (
        "validation failed: multiple needs at least 2 options. "
        "Set it to false to ask one."
    )


async def test_a_null_multiple_means_pick_one():
    ctx = context(SlotWakeup())

    result = await ask(ctx, question="Where to?", options=["a", "b"], multiple=None)

    assert result == "Asked. The reply comes as the user's next message."


async def test_on_a_worker_it_pauses_until_the_reply():
    wakeup = SlotWakeup()
    ctx = context(wakeup)

    result = await ask(ctx, question="Where to?", options=["staging", "prod"])

    assert result == "Asked. The reply comes as the user's next message."
    assert ctx.suspend.is_set()
    assert wakeup.booked == {}


async def test_a_time_limit_books_a_reply_timeout():
    wakeup = SlotWakeup()
    ctx = context(wakeup)
    earliest = now() + timedelta(seconds=3600)

    result = await ask(
        ctx,
        question="OK to delete the old logs?",
        options=["yes", "no"],
        wait_seconds=3600,
        if_no_reply="keep the logs and carry on",
    )

    timeout = wakeup.booked[WakeupSlot.REPLY_TIMEOUT]
    assert earliest <= timeout.at <= now() + timedelta(seconds=3600)
    assert timeout.note == (
        "No reply to your question: OK to delete the old logs?\n"
        "You planned: keep the logs and carry on"
    )
    assert result == (
        "Asked. The reply comes as the user's next message. If none comes by "
        f"{timeout.at:%Y-%m-%d %H:%M:%S} UTC, you'll be woken."
    )
    assert WakeupSlot.SLEEP not in wakeup.booked
    assert ctx.suspend.is_set()


async def test_wait_until_books_that_time():
    wakeup = SlotWakeup()
    until = (now() + timedelta(days=2)).replace(microsecond=0)

    await ask(
        context(wakeup),
        question="Renew now?",
        wait_until=until.isoformat(),
        if_no_reply="renew anyway",
    )

    assert wakeup.booked[WakeupSlot.REPLY_TIMEOUT].at == until


async def test_a_host_that_cant_wait_gives_a_tool_error():
    ctx = context()

    result = await ask(ctx, question="Where to?")

    assert result == (
        "tool error: AskUnavailable: This host can't ask the user and wait "
        "for the reply."
    )
    assert not ctx.suspend.is_set()


async def test_at_most_four_options():
    result = await ask(context(SlotWakeup()), question="?", options=list("abcde"))

    assert result == "validation failed: Give at most 4 options."


async def test_a_time_limit_takes_one_wait_and_a_plan():
    ctx = context(SlotWakeup())
    until = (now() + timedelta(hours=2)).isoformat()

    both = await ask(
        ctx, question="?", wait_until=until, wait_seconds=60, if_no_reply="go on"
    )
    no_plan = await ask(ctx, question="?", wait_seconds=60)
    plan_only = await ask(ctx, question="?", if_no_reply="go on")

    assert both == (
        "validation failed: Give wait_until or wait_seconds, not both. "
        "Set the other to null."
    )
    assert no_plan == (
        "validation failed: Say in if_no_reply what you'll do if no reply comes."
    )
    assert plan_only.startswith("validation failed: if_no_reply needs wait_until")
    assert not ctx.suspend.is_set()


async def test_wait_errors_name_the_tools_own_fields():
    result = await ask(
        context(SlotWakeup()), question="?", wait_seconds=10, if_no_reply="go on"
    )

    assert result == (
        "validation failed: wait_seconds must be 30 to 86400 (a day). "
        "For longer, give wait_until."
    )


async def test_empty_limits_mean_no_limit():
    wakeup = SlotWakeup()
    ctx = context(wakeup)

    result = await ask(ctx, question="?", wait_until="", wait_seconds=0, if_no_reply="")

    assert result == "Asked. The reply comes as the user's next message."
    assert wakeup.booked == {}
