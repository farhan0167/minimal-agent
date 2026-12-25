"""The wait_for and cancel_wait tools, run through the dispatcher."""

from datetime import datetime, timedelta, timezone

import pytest

from minimal_agent.agent import NullScope, SessionView
from minimal_agent.llm.types import ToolCall
from minimal_agent.tools import dispatch
from minimal_agent.tools.builtin import CancelWait, Event, WaitFor
from minimal_agent.tools.context import ToolContext

EVENTS = [
    Event("ci.finished", "a CI run finished", key="the commit sha"),
    Event("market.opened", "the stock market opened."),
]


class ListWaits:
    available = True

    def __init__(self) -> None:
        self.waits: dict[tuple[str, str | None], tuple[datetime | None, str]] = {}

    async def wait_for(
        self,
        event: str,
        key: str | None = None,
        at: datetime | None = None,
        note: str = "",
    ):
        self.waits[(event, key)] = (at, note)

    async def cancel_wait(self, event: str, key: str | None = None) -> bool:
        return self.waits.pop((event, key), None) is not None


def context(wakeup: ListWaits | None = None) -> ToolContext:
    return ToolContext(session=SessionView(scope=NullScope(), wakeup=wakeup))


async def call(tool, ctx: ToolContext, **arguments) -> str:
    message, _ = await dispatch(
        ToolCall(id="call_1", name=tool.name, arguments=arguments),
        {tool.name: tool},
        ctx,
    )
    return message.content


def wait(ctx, event="ci.finished", key="a1b2c3d", **limit) -> str:
    arguments = {"wait_until": None, "wait_seconds": None, "if_no_event": None}
    return call(WaitFor(EVENTS), ctx, event=event, key=key, **{**arguments, **limit})


def test_the_description_lists_the_events_and_their_keys():
    description = WaitFor(EVENTS).as_llm_tool().description

    assert description.endswith(
        "Events:\n"
        "- ci.finished: a CI run finished. Key: the commit sha.\n"
        "- market.opened: the stock market opened. No key."
    )


def test_wait_for_needs_an_event():
    with pytest.raises(ValueError):
        WaitFor([])


def test_event_names_must_differ():
    with pytest.raises(ValueError, match="same name"):
        WaitFor([Event("ci.finished", "a"), Event("ci.finished", "b")])


async def test_wait_for_waits_and_suspends():
    waits = ListWaits()
    ctx = context(waits)

    result = await wait(ctx)

    assert waits.waits == {("ci.finished", "a1b2c3d"): (None, "")}
    assert result == "Waiting for ci.finished (a1b2c3d). It comes as a notification."
    assert ctx.suspend.is_set()


async def test_an_event_without_a_key_is_waited_for_without_one():
    waits = ListWaits()

    result = await wait(context(waits), "market.opened", None)

    assert waits.waits == {("market.opened", None): (None, "")}
    assert result == "Waiting for market.opened. It comes as a notification."


async def test_a_limit_books_the_plan_for_when_it_runs_out():
    waits = ListWaits()
    earliest = datetime.now(timezone.utc) + timedelta(seconds=600)

    result = await wait(context(waits), wait_seconds=600, if_no_event="check CI")

    at, note = waits.waits[("ci.finished", "a1b2c3d")]
    assert earliest <= at <= datetime.now(timezone.utc) + timedelta(seconds=600)
    assert note == "ci.finished (a1b2c3d) didn't come in time.\nYou planned: check CI"
    assert result.endswith(
        f"If it hasn't come by {at:%Y-%m-%d %H:%M:%S} UTC, you'll be woken."
    )


@pytest.mark.parametrize(
    ("event", "limit", "error"),
    [
        (
            "deploy.done",
            {},
            "Unknown event 'deploy.done'. You can wait for: ci.finished, "
            "market.opened.",
        ),
        (
            "ci.finished",
            {"key": None},
            "ci.finished needs a key: the commit sha.",
        ),
        (
            "ci.finished",
            {"key": ""},
            "ci.finished needs a key: the commit sha.",
        ),
        (
            "market.opened",
            {"key": "nyse"},
            "market.opened has no key. Set key to null.",
        ),
        (
            "ci.finished",
            {"wait_seconds": 600},
            "Say in if_no_event what you'll do if it doesn't come.",
        ),
        (
            "ci.finished",
            {"if_no_event": "check"},
            "if_no_event needs wait_until or wait_seconds. Set it to null to "
            "wait as long as it takes.",
        ),
        (
            "ci.finished",
            {"wait_seconds": 5, "if_no_event": "check"},
            "wait_seconds must be 30 to 86400 (a day). For longer, give wait_until.",
        ),
    ],
)
async def test_bad_calls_are_explained(event, limit, error):
    waits = ListWaits()
    ctx = context(waits)

    result = await wait(ctx, event, **{"key": "a1b2c3d", **limit})

    assert result == f"validation failed: {error}"
    assert waits.waits == {}
    assert not ctx.suspend.is_set()


async def test_a_host_that_cant_resume_gives_a_tool_error():
    ctx = context()

    result = await wait(ctx)

    assert result == (
        "tool error: WakeupUnavailable: This host can't resume the session later."
    )
    assert not ctx.suspend.is_set()


async def test_cancel_wait():
    waits = ListWaits()
    ctx = context(waits)
    await wait(ctx)

    cancel = {"event": "ci.finished", "key": "a1b2c3d"}

    assert await call(CancelWait(), ctx, **cancel) == (
        "Stopped waiting for ci.finished (a1b2c3d)."
    )
    assert await call(CancelWait(), ctx, **cancel) == (
        "You weren't waiting for ci.finished (a1b2c3d)."
    )
