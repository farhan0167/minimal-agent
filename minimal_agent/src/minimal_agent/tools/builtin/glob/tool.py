"""The `glob` tool — finds files by name pattern."""

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import NO_FILES
from .schema import GlobInput

MAX_RESULTS = 100


class Glob(BaseTool[GlobInput, dict]):
    name = "glob"
    input_schema = GlobInput
    is_read_only = True

    async def validate(self, args: GlobInput, ctx: ToolContext) -> ValidationResult:
        if ctx.session.files is None:
            return ValidationErr(NO_FILES)
        if not args.pattern.strip():
            return ValidationErr("Pattern cannot be empty.")
        return ValidationOk()

    async def invoke(self, args: GlobInput, ctx: ToolContext) -> dict:
        found = await ctx.session.files.glob(args.pattern, args.path or "")
        found.sort(key=lambda info: (-info.modified, info.path))
        return {
            "filenames": [info.path for info in found[:MAX_RESULTS]],
            "num_files": len(found),
            "truncated": len(found) > MAX_RESULTS,
        }

    def render_result_for_assistant(self, out: dict) -> str:
        if out["num_files"] == 0:
            return "No files found"
        result = "\n".join(out["filenames"])
        if out["truncated"]:
            result += "\n(Results truncated. Consider a more specific path or pattern.)"
        return result
