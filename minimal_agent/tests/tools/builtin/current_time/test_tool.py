"""Tests for the `current_time` builtin tool."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from minimal_agent.tools.builtin import CurrentTime, CurrentTimeInput
from minimal_agent.tools.builtin.current_time import tool as tool_module
from minimal_agent.tools.context import ToolContext

NOW = datetime(2027, 1, 1, 8, 30, 5, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _frozen(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(tool_module, "datetime", Frozen)


async def test_utc_by_default():
    result = await CurrentTime().invoke(CurrentTimeInput(), ToolContext())

    assert result == (
        "Friday, 2027-01-01 08:30:05 UTC\nISO 8601: 2027-01-01T08:30:05+00:00"
    )


async def test_in_a_time_zone():
    args = CurrentTimeInput(timezone="America/New_York")

    result = await CurrentTime().invoke(args, ToolContext())

    assert result == (
        "Friday, 2027-01-01 03:30:05 EST (America/New_York)\n"
        "ISO 8601: 2027-01-01T03:30:05-05:00"
    )


def test_an_unknown_time_zone_is_refused():
    with pytest.raises(ValidationError, match="unknown time zone 'Mars/Base'"):
        CurrentTimeInput(timezone="Mars/Base")


def test_read_only_and_needs_no_permission():
    tool = CurrentTime()

    assert tool.is_read_only
    assert not tool.needs_permission(CurrentTimeInput())
