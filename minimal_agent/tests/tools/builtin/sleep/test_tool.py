"""The sleep and cancel_sleep tools, run through the dispatcher."""

from datetime import datetime, timedelta, timezone

from minimal_agent.agent import NullScope, SessionView, Wakeup
from minimal_agent.llm.types import ToolCall
from minimal_agent.tools import dispatch
from minimal_agent.tools.builtin import CancelSleep, Sleep
from minimal_agent.tools.context import ToolContext


class ListWakeup:
    def __init__(self) -> None:
        self.booked: Wakeup | None = None

    async def schedule(self, at: datetime, note: str) -> Wakeup:
        self.booked = Wakeup(at=at, note=note, item_id="item-1")
        return self.booked

    async def cancel(self) -> bool:
        had_one, self.booked = self.booked is not None, None
        return had_one

    async def pending(self) -> Wakeup | None:
        return self.booked


def context(wakeup: ListWakeup | None = None) -> ToolContext:
    return ToolContext(session=SessionView(scope=NullScope(), wakeup=wakeup))


async def call(tool, ctx: ToolContext, **arguments) -> str:
    message, _ = await dispatch(
        ToolCall(id="call_1", name=tool.name, arguments=arguments),
        {tool.name: tool},
        ctx,
    )
    return message.content


def now() -> datetime:
    return datetime.now(timezone.utc)


async def test_sleep_for_seconds_books_a_wakeup_and_suspends():
    wakeup = ListWakeup()
    ctx = context(wakeup)
    earliest = now() + timedelta(seconds=600)

    result = await call(Sleep(), ctx, seconds=600, note="check deploy #42")

    latest = now() + timedelta(seconds=600)
    assert wakeup.booked.note == "check deploy #42"
    assert earliest <= wakeup.booked.at <= latest
    assert result == f"Sleeping until {wakeup.booked.at:%Y-%m-%d %H:%M:%S} UTC."
    assert ctx.suspend.is_set()


async def test_sleep_until_an_exact_time_books_it_in_utc():
    wakeup = ListWakeup()
    ctx = context(wakeup)
    local = timezone(timedelta(hours=6))
    until = (now() + timedelta(days=30)).astimezone(local)

    await call(Sleep(), ctx, until=until.isoformat(), note="renew the cert")

    assert wakeup.booked.at == until
    assert wakeup.booked.at.tzinfo == timezone.utc


async def test_sleep_needs_exactly_one_of_until_or_seconds():
    ctx = context(ListWakeup())
    until = (now() + timedelta(days=2)).isoformat()

    neither = await call(Sleep(), ctx, note="x")
    both = await call(Sleep(), ctx, until=until, seconds=600, note="x")

    expected = (
        "validation failed: Give exactly one of until or seconds, "
        "and set the other to null."
    )
    assert neither == expected
    assert both == expected
    assert not ctx.suspend.is_set()


async def test_sleep_reads_an_empty_value_as_not_given():
    wakeup = ListWakeup()
    ctx = context(wakeup)

    empty_until = await call(Sleep(), ctx, until="", seconds=120, note="x")
    zero_seconds = await call(
        Sleep(),
        ctx,
        until=(now() + timedelta(hours=1)).isoformat(),
        seconds=0,
        note="y",
    )

    assert empty_until.startswith("Sleeping until ")
    assert zero_seconds.startswith("Sleeping until ")
    assert wakeup.booked.note == "y"


async def test_sleep_drops_quotes_around_the_time():
    wakeup = ListWakeup()
    until = (now() + timedelta(days=1)).replace(microsecond=0)

    await call(Sleep(), context(wakeup), until=f'"{until.isoformat()}"', note="x")

    assert wakeup.booked.at == until


async def test_sleep_refuses_a_time_less_than_30_seconds_away():
    ctx = context(ListWakeup())

    result = await call(
        Sleep(), ctx, until=(now() + timedelta(seconds=10)).isoformat(), note="x"
    )

    assert result.startswith("validation failed:")
    assert "less than 30 seconds from now. Now is " in result
    assert not ctx.suspend.is_set()


async def test_sleep_for_30_seconds_is_allowed():
    ctx = context(ListWakeup())

    result = await call(Sleep(), ctx, seconds=30, note="x")

    assert result.startswith("Sleeping until ")


async def test_sleep_refuses_more_than_a_year():
    ctx = context(ListWakeup())

    result = await call(
        Sleep(), ctx, until=(now() + timedelta(days=400)).isoformat(), note="x"
    )

    assert result.startswith("validation failed:")
    assert result.endswith("is more than a year from now.")


async def test_sleep_seconds_are_30_to_a_day():
    ctx = context(ListWakeup())

    too_short = await call(Sleep(), ctx, seconds=29, note="x")
    too_long = await call(Sleep(), ctx, seconds=24 * 3600 + 1, note="x")

    expected = (
        "validation failed: seconds must be 30 to 86400 (a day). "
        "For longer, give until."
    )
    assert too_short == expected
    assert too_long == expected


async def test_sleep_is_a_tool_error_where_the_host_cant_resume():
    ctx = context()

    result = await call(Sleep(), ctx, seconds=600, note="x")

    assert result == (
        "tool error: WakeupUnavailable: This host can't resume the session later."
    )
    assert not ctx.suspend.is_set()


async def test_cancel_sleep_cancels_the_booked_wakeup():
    wakeup = ListWakeup()
    ctx = context(wakeup)
    await call(Sleep(), ctx, seconds=600, note="x")

    first = await call(CancelSleep(), ctx)
    second = await call(CancelSleep(), ctx)

    assert first == "Wake-up cancelled."
    assert second == "No wake-up was booked."
    assert wakeup.booked is None
