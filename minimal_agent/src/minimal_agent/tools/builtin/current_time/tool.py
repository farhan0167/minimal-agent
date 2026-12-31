"""The `current_time` tool: the date and time now."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ...base import BaseTool
from ...context import ToolContext
from .schema import CurrentTimeInput


class CurrentTime(BaseTool[CurrentTimeInput, str]):
    name = "current_time"
    input_schema = CurrentTimeInput
    is_read_only = True

    async def invoke(self, args: CurrentTimeInput, ctx: ToolContext) -> str:
        now = datetime.now(timezone.utc).astimezone(ZoneInfo(args.timezone))
        zone = now.tzname()
        if zone != args.timezone:
            zone += f" ({args.timezone})"
        return (
            f"{now:%A, %Y-%m-%d %H:%M:%S} {zone}\n"
            f"ISO 8601: {now.isoformat(timespec='seconds')}"
        )
