"""The ``edit_file`` tool — surgical find-and-replace edits."""

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import check_read_first, file_info
from .helpers import apply_edit, build_preview, find_match_count
from .schema import EditFileInput


class EditFile(BaseTool[EditFileInput, dict]):
    name = "edit_file"
    input_schema = EditFileInput
    is_read_only = False

    async def validate(self, args: EditFileInput, ctx: ToolContext) -> ValidationResult:
        info = await file_info(ctx, args.file_path)
        if isinstance(info, ValidationErr):
            return info
        if info is None:
            return ValidationErr(f"File not found: {args.file_path}")

        error = check_read_first(ctx, info)
        if error is not None:
            return error

        if args.old_string == args.new_string:
            return ValidationErr(
                "old_string and new_string are identical — nothing to change."
            )

        content = (await ctx.session.files.read(args.file_path)).decode("utf-8")

        count = find_match_count(content, args.old_string)
        if count == 0:
            return ValidationErr(
                "old_string was not found in the file. "
                "Make sure it matches exactly, including whitespace and indentation."
            )
        if count > 1:
            return ValidationErr(
                f"old_string appears {count} times in the file. "
                "Include more surrounding context to make the match unique."
            )

        return ValidationOk()

    async def invoke(self, args: EditFileInput, ctx: ToolContext) -> dict:
        files = ctx.session.files
        content = (await files.read(args.file_path)).decode("utf-8")

        new_content = apply_edit(content, args.old_string, args.new_string)
        info = await files.write(args.file_path, new_content.encode("utf-8"))
        ctx.session.workspace.file_versions[info.path] = info.version

        return {
            "file_path": info.path,
            "preview": build_preview(new_content, args.new_string),
        }

    def needs_permission(self, args: EditFileInput) -> bool:
        return True

    def permission_description(self, args: EditFileInput) -> str:
        old_lines = args.old_string.count("\n") + 1
        new_lines = args.new_string.count("\n") + 1
        return f"Edit {args.file_path} (replace {old_lines} lines with {new_lines})"

    def render_result_for_assistant(self, out: dict) -> str:
        return f"Edited {out['file_path']}\n\n{out['preview']}"
