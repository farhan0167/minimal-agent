"""Input schema for the `current_time` tool."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator


class CurrentTimeInput(BaseModel):
    """The date and time now, with the day of the week. Call it before
    working out a time, such as when to sleep until or how long ago
    something was."""

    timezone: str = Field(
        "UTC",
        description="An IANA time zone, such as Europe/Berlin or "
        "America/New_York. UTC if left out.",
    )

    @field_validator("timezone")
    @classmethod
    def _known(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(
                f"unknown time zone {name!r}; use an IANA name such as Europe/Berlin"
            ) from None
        return name
