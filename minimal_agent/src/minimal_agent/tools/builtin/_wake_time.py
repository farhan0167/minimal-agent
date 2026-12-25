"""Wake times for the tools that pause a session: an exact time or a wait
in seconds, and the limits on both."""

from datetime import datetime, timedelta, timezone

SHORTEST_WAIT = timedelta(seconds=30)
LONGEST_SECONDS = timedelta(days=1)
LONGEST_WAIT = timedelta(days=366)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def wake_time(until: datetime | None, seconds: int | None, now: datetime) -> datetime:
    """until in UTC, or now plus seconds. One of them must be given."""
    if until is not None:
        return until.astimezone(timezone.utc)
    return now + timedelta(seconds=seconds)


def wake_time_error(
    until: datetime | None,
    seconds: int | None,
    now: datetime,
    *,
    until_field: str,
    seconds_field: str,
) -> str | None:
    """Why this wake time can't be used, or None. Field names are the
    tool's own, so the model knows which argument to fix."""
    if seconds is not None and not (
        SHORTEST_WAIT <= timedelta(seconds=seconds) <= LONGEST_SECONDS
    ):
        return (
            f"{seconds_field} must be 30 to 86400 (a day). "
            f"For longer, give {until_field}."
        )
    at = wake_time(until, seconds, now)
    if at < now + SHORTEST_WAIT:
        return (
            f"{at:%Y-%m-%d %H:%M:%S} UTC is less than 30 seconds from now. "
            f"Now is {now:%Y-%m-%d %H:%M:%S} UTC."
        )
    if at > now + LONGEST_WAIT:
        return f"{at:%Y-%m-%d} is more than a year from now."
    return None


def time_limit_error(
    until: datetime | None,
    seconds: int | None,
    plan: str | None,
    now: datetime,
    *,
    plan_field: str,
    runs_out: str,
) -> str | None:
    """For a wait with an optional limit, given as wait_until or
    wait_seconds, and a plan for when it runs out: why these can't be used,
    or None. runs_out says when the plan applies, e.g. "no reply comes"."""
    if until is not None and seconds is not None:
        return "Give wait_until or wait_seconds, not both. Set the other to null."
    has_limit = until is not None or seconds is not None
    if has_limit and plan is None:
        return f"Say in {plan_field} what you'll do if {runs_out}."
    if not has_limit and plan is not None:
        return (
            f"{plan_field} needs wait_until or wait_seconds. Set it to null "
            "to wait as long as it takes."
        )
    if not has_limit:
        return None
    return wake_time_error(
        until, seconds, now, until_field="wait_until", seconds_field="wait_seconds"
    )


def forgive_near_misses(value):
    """For a before-validator: read "" and 0 as not given, and drop quotes
    a model put around a time."""
    if isinstance(value, str):
        value = value.strip().strip('"')
    return None if value in ("", 0) else value
