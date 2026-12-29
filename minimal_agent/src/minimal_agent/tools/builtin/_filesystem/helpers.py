"""Shared filesystem helpers for builtin tools."""

from typing import TYPE_CHECKING

from ....files import PathOutsideFiles
from ...results import ValidationErr

if TYPE_CHECKING:
    from ....files import FileInfo
    from ...context import ToolContext

MAX_FILE_SIZE_BYTES = 256 * 1024  # 256 KB — same ceiling as Claude Code
DEFAULT_TRUNCATE_CHARS = 30_000


def truncate_text(
    content: str, max_chars: int = DEFAULT_TRUNCATE_CHARS
) -> tuple[str, int]:
    """Truncate *content*, keeping the first and last halves.

    Returns ``(truncated_text, total_line_count)``.
    """
    total_lines = content.count("\n") + (1 if content else 0)
    if len(content) <= max_chars:
        return content, total_lines

    half = max_chars // 2
    head = content[:half]
    tail = content[-half:]
    skipped = content[half:-half].count("\n")
    return (
        f"{head}\n\n... [{skipped} lines truncated] ...\n\n{tail}",
        total_lines,
    )


NO_FILES = "This session has no files."


async def file_info(ctx: "ToolContext", path: str) -> "FileInfo | None | ValidationErr":
    """The file at path in the session's files, or None when there is none.
    ValidationErr when the session has no files or path leads outside
    them."""
    files = ctx.session.files
    if files is None:
        return ValidationErr(NO_FILES)
    try:
        return await files.info(path)
    except PathOutsideFiles as e:
        return ValidationErr(str(e))


def check_read_first(ctx: "ToolContext", info: "FileInfo") -> ValidationErr | None:
    """ValidationErr unless the session read or wrote this version of the
    file last."""
    seen = ctx.session.workspace.file_versions.get(info.path)
    if seen is None:
        return ValidationErr(
            "File has not been read yet. "
            "Use read_file first to see its current contents."
        )
    if seen != info.version:
        return ValidationErr(
            "File has been modified since it was last read. "
            "Use read_file again to see the current contents."
        )
    return None
