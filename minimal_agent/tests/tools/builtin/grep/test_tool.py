"""Integration tests for the Grep tool, searching with ripgrep."""

import os
import shutil
from pathlib import Path

import pytest

from minimal_agent.tools.builtin.grep import Grep, GrepInput
from minimal_agent.tools.context import ToolContext

needs_ripgrep = pytest.mark.skipif(
    shutil.which("rg") is None, reason="ripgrep is not installed"
)


class TestValidation:
    async def test_valid_pattern(self, ctx: ToolContext):
        result = await Grep().validate(GrepInput(pattern="hello"), ctx)
        assert result.ok is True

    async def test_rejects_empty_pattern(self, ctx: ToolContext):
        result = await Grep().validate(GrepInput(pattern="   "), ctx)
        assert result.ok is False
        assert "empty" in result.message.lower()

    async def test_rejects_a_session_without_files(self):
        result = await Grep().validate(GrepInput(pattern="x"), ToolContext())
        assert result.ok is False
        assert result.message == "This session has no files."

    async def test_rejects_context_lines_in_files_mode(self, ctx: ToolContext):
        args = GrepInput(
            pattern="x",
            output_mode="files_with_matches",
            context_lines=3,
        )
        result = await Grep().validate(args, ctx)
        assert result.ok is False
        assert "context_lines" in result.message


@needs_ripgrep
class TestInvoke:
    async def test_files_with_matches_newest_first(
        self, tmp_path: Path, ctx: ToolContext
    ):
        (tmp_path / "a.py").write_text("hello")
        (tmp_path / "b.py").write_text("hello")
        (tmp_path / "c.py").write_text("bye")
        os.utime(tmp_path / "a.py", (1_000_000, 1_000_000))

        result = await Grep().invoke(GrepInput(pattern="hello"), ctx)

        assert result["output_mode"] == "files_with_matches"
        assert result["num_files"] == 2
        assert result["filenames"] == ["b.py", "a.py"]

    async def test_no_matches(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.py").write_text("hello")
        result = await Grep().invoke(GrepInput(pattern="nonexistent"), ctx)
        assert result["num_files"] == 0

    async def test_content_mode(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.txt").write_text("hello world\nbye\nhello there\n")

        args = GrepInput(pattern="hello", output_mode="content")
        result = await Grep().invoke(args, ctx)

        assert result["content"] == "a.txt:1:hello world\na.txt:3:hello there"

    async def test_context_lines(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.txt").write_text("one\ntwo\nmatch\nfour\nfive\nsix\nmatch\n")

        args = GrepInput(pattern="match", output_mode="content", context_lines=1)
        result = await Grep().invoke(args, ctx)

        assert result["content"] == (
            "a.txt-2-two\na.txt:3:match\na.txt-4-four\n--\na.txt-6-six\na.txt:7:match"
        )

    async def test_count_mode(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.py").write_text("x\nx\nx\n")
        (tmp_path / "b.py").write_text("x\n")

        args = GrepInput(pattern="x", output_mode="count")
        result = await Grep().invoke(args, ctx)

        assert result["num_files"] == 2
        assert sorted(result["content"].split("\n")) == ["a.py:3", "b.py:1"]

    async def test_case_insensitive_by_default(self, tmp_path: Path, ctx):
        (tmp_path / "a.txt").write_text("Hello\n")
        result = await Grep().invoke(GrepInput(pattern="hello"), ctx)
        assert result["filenames"] == ["a.txt"]

    async def test_case_sensitive(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.txt").write_text("Hello\n")
        args = GrepInput(pattern="hello", case_sensitive=True)
        assert (await Grep().invoke(args, ctx))["num_files"] == 0

    async def test_glob_and_path(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_text("hello")
        (tmp_path / "src" / "a.txt").write_text("hello")
        (tmp_path / "b.py").write_text("hello")

        args = GrepInput(pattern="hello", path="src", glob="*.py")
        result = await Grep().invoke(args, ctx)

        assert result["filenames"] == ["src/a.py"]

    async def test_multiline(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.txt").write_text("start\nend\n")

        args = GrepInput(pattern="start.end", output_mode="content", multiline=True)
        result = await Grep().invoke(args, ctx)

        assert result["content"] == "a.txt:1:start\na.txt:2:end"


class TestRenderResult:
    def test_files_with_matches_render(self):
        out = {
            "output_mode": "files_with_matches",
            "content": "",
            "num_files": 2,
            "filenames": ["a.py", "b.py"],
            "total_lines": 0,
        }
        rendered = Grep().render_result_for_assistant(out)
        assert rendered == "Found 2 files\na.py\nb.py"

    def test_no_files_render(self):
        out = {
            "output_mode": "files_with_matches",
            "content": "",
            "num_files": 0,
            "filenames": [],
            "total_lines": 0,
        }
        assert Grep().render_result_for_assistant(out) == "No files found"

    def test_content_render(self):
        out = {
            "output_mode": "content",
            "content": "a.py:1:match here",
            "num_files": 0,
            "filenames": [],
            "total_lines": 1,
        }
        assert "match here" in Grep().render_result_for_assistant(out)
