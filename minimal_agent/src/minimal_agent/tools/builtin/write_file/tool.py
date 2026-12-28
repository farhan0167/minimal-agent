"""The `write_file` tool — writes a file to the session's files."""

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import check_read_first, file_info
from .schema import WriteFileInput


class WriteFile(BaseTool[WriteFileInput, dict]):
    name = "write_file"
    input_schema = WriteFileInput
    is_read_only = False

    async def validate(
        self, args: WriteFileInput, ctx: ToolContext
    ) -> ValidationResult:
        info = await file_info(ctx, args.file_path)
        if isinstance(info, ValidationErr):
            return info
        if info is not None:
            return check_read_first(ctx, info) or ValidationOk()
        return ValidationOk()

    async def invoke(self, args: WriteFileInput, ctx: ToolContext) -> dict:
        files = ctx.session.files
        existed = await files.info(args.file_path) is not None
        info = await files.write(args.file_path, args.content.encode("utf-8"))
        ctx.session.workspace.file_versions[info.path] = info.version
        return {
            "type": "update" if existed else "create",
            "file_path": info.path,
            "num_lines": len(args.content.splitlines()),
        }

    def needs_permission(self, args: WriteFileInput) -> bool:
        return True

    def permission_description(self, args: WriteFileInput) -> str:
        num_lines = args.content.count("\n") + 1
        return f"Write {args.file_path} ({num_lines} lines)"

    def render_result_for_assistant(self, out: dict) -> str:
        verb = "Created" if out["type"] == "create" else "Updated"
        return f"{verb} {out['file_path']} ({out['num_lines']} lines)"
