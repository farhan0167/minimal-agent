"""Input schema for the `ask_user` tool."""

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from .._wake_time import forgive_near_misses

MAX_OPTIONS = 4


class AskUserInput(BaseModel):
    """Ask the user something only they can answer, and wait for the reply.
    Ends your turn; the reply arrives as their next message. Give options
    when there are a few likely answers: they show as buttons, and the user
    can still write something else. Set multiple to true only when the user
    may pick more than one; their picks then arrive joined by commas.

    To wait only so long, give wait_until or wait_seconds, and say in
    if_no_reply what you'll do then. Otherwise set all three to null:
    {"question": "Deploy to staging or prod?", "options": ["staging", "prod"],
     "multiple": false, "wait_until": null, "wait_seconds": null,
     "if_no_reply": null}
    {"question": "Which logs can I delete?", "options": ["app", "db", "cron"],
     "multiple": true, "wait_until": null, "wait_seconds": 3600,
     "if_no_reply": "keep them all and carry on"}
    """

    question: str = Field(..., description="The question, as the user will read it.")
    options: list[str] = Field(
        ...,
        description=f"Up to {MAX_OPTIONS} short answers, shown as buttons. "
        "[] for none.",
    )
    multiple: bool = Field(
        False, description="True if the user may pick more than one option."
    )
    wait_until: AwareDatetime | None = Field(
        None,
        description="If no reply by this time (ISO 8601 with a timezone), "
        "you're woken. Null if you give wait_seconds or don't want a limit.",
    )
    wait_seconds: int | None = Field(
        None,
        description="Or: how long to wait for a reply, 30 to 86400 (a day). "
        "Null if you give wait_until or don't want a limit.",
    )
    if_no_reply: str | None = Field(
        None,
        description="What you'll do if no reply comes in time. You get it "
        "back then. Null when there's no limit.",
    )

    @field_validator("multiple", mode="before")
    @classmethod
    def _null_means_one(cls, value):
        return False if value is None else value

    _forgive_near_misses = field_validator(
        "wait_until", "wait_seconds", "if_no_reply", mode="before"
    )(forgive_near_misses)
