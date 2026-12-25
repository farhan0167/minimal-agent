"""Input schemas for the `wait_for` and `cancel_wait` tools."""

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from .._wake_time import forgive_near_misses


class WaitForInput(BaseModel):
    """Wait for something to happen, such as a CI run finishing, instead of
    checking again and again. Ends your turn. When it happens you get a
    notification saying what happened. The events you can wait for are
    listed below.

    An event with a key needs one, saying which one you mean, such as the
    commit sha for a CI run. Set key to null for an event without one.

    To wait only so long, give wait_until or wait_seconds, and say in
    if_no_event what you'll do then. Otherwise set all three to null:
    {"event": "ci.finished", "key": "a1b2c3d", "wait_until": null,
     "wait_seconds": null, "if_no_event": null}
    {"event": "ci.finished", "key": "a1b2c3d", "wait_until": null,
     "wait_seconds": 1800, "if_no_event": "check the CI page myself"}
    """

    event: str = Field(..., description="One of the events listed above.")
    key: str | None = Field(
        None,
        description="Which one: what the event's key is, as listed above. "
        "Null for an event without a key.",
    )
    wait_until: AwareDatetime | None = Field(
        None,
        description="If the event hasn't come by this time (ISO 8601 with a "
        "timezone), you're woken. Null if you give wait_seconds or don't "
        "want a limit.",
    )
    wait_seconds: int | None = Field(
        None,
        description="Or: how long to wait for it, 30 to 86400 (a day). Null "
        "if you give wait_until or don't want a limit.",
    )
    if_no_event: str | None = Field(
        None,
        description="What you'll do if it doesn't come in time. You get it "
        "back then. Null when there's no limit.",
    )

    _forgive_near_misses = field_validator(
        "key", "wait_until", "wait_seconds", "if_no_event", mode="before"
    )(forgive_near_misses)


class CancelWaitInput(BaseModel):
    """Stop waiting for an event, if you no longer need it."""

    event: str = Field(..., description="The event you were waiting for.")
    key: str | None = Field(
        None, description="The key you waited with. Null if you gave none."
    )

    _forgive_near_misses = field_validator("key", mode="before")(forgive_near_misses)
