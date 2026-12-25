"""Input schemas for the `sleep` and `cancel_sleep` tools."""

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from .._wake_time import forgive_near_misses


class SleepInput(BaseModel):
    """Pause and carry on later. Use it while waiting on something slow,
    such as a deploy, CI or a long job. Ends your turn. You have one sleep
    at a time: calling sleep again moves it. When you wake, check that your
    note still applies.

    Give either until or seconds, and set the other to null:
    {"until": null, "seconds": 120, "note": "check the deploy"}
    {"until": "2027-06-01T09:00:00Z", "seconds": null, "note": "renew the cert"}
    """

    until: AwareDatetime | None = Field(
        None,
        description="Exact wake time, ISO 8601 with a timezone. Use it for "
        "anything longer than a day. Null if you give seconds.",
    )
    seconds: int | None = Field(
        None,
        description="How long to wait, 30 to 86400 (a day). Null if you give until.",
    )
    note: str = Field(
        ..., description="What to do when you wake. You get it back then."
    )

    _forgive_near_misses = field_validator("until", "seconds", mode="before")(
        forgive_near_misses
    )


class CancelSleepInput(BaseModel):
    """Cancel your booked wake-up, if you no longer need it."""
