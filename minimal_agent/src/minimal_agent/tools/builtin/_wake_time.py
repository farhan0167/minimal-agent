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


def forgive_near_misses(value):
    """For a before-validator: read "" and 0 as not given, and drop quotes
    a model put around a time."""
    if isinstance(value, str):
        value = value.strip().strip('"')
    return None if value in ("", 0) else value
