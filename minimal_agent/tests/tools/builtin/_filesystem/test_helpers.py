"""Tests for the shared filesystem helpers of the built-in tools."""

from pathlib import Path

from minimal_agent.tools.builtin._filesystem import (
    check_read_first,
    file_info,
    truncate_text,
)
from minimal_agent.tools.context import ToolContext
from minimal_agent.tools.results import ValidationErr


class TestTruncateText:
    def test_under_limit(self):
        text = "short output"
        result, _ = truncate_text(text, max_chars=100)
        assert result == text

    def test_over_limit(self):
        text = "A" * 100 + "\n" + "B" * 100
        result, _ = truncate_text(text, max_chars=50)
        assert result.startswith("A" * 25)
        assert result.endswith("B" * 25)
        assert "truncated" in result

    def test_empty(self):
        result, lines = truncate_text("")
        assert result == ""
        assert lines == 0


class TestFileInfo:
    async def test_a_file(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.txt").write_text("hello")
        info = await file_info(ctx, "a.txt")
        assert info.path == "a.txt"
        assert info.size == 5

    async def test_no_file_is_none(self, ctx: ToolContext):
        assert await file_info(ctx, "nope.txt") is None

    async def test_outside_the_files_is_an_error(self, ctx: ToolContext):
        result = await file_info(ctx, "../outside.txt")
        assert isinstance(result, ValidationErr)
        assert "outside" in result.message

    async def test_no_files_is_an_error(self):
        result = await file_info(ToolContext(), "a.txt")
        assert isinstance(result, ValidationErr)
        assert result.message == "This session has no files."


class TestCheckReadFirst:
    async def test_the_version_read_last_passes(self, tmp_path: Path, ctx):
        (tmp_path / "a.txt").write_text("hello")
        info = await file_info(ctx, "a.txt")
        ctx.session.workspace.file_versions["a.txt"] = info.version
        assert check_read_first(ctx, info) is None

    async def test_an_unread_file_fails(self, tmp_path: Path, ctx):
        (tmp_path / "a.txt").write_text("hello")
        error = check_read_first(ctx, await file_info(ctx, "a.txt"))
        assert "not been read" in error.message

    async def test_another_version_fails(self, tmp_path: Path, ctx):
        (tmp_path / "a.txt").write_text("hello")
        ctx.session.workspace.file_versions["a.txt"] = "an older version"
        error = check_read_first(ctx, await file_info(ctx, "a.txt"))
        assert "modified since" in error.message
