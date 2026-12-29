"""Integration tests for the Glob tool."""

import os
from pathlib import Path

import pytest

from minimal_agent.files import PathOutsideFiles
from minimal_agent.tools.builtin.glob import Glob, GlobInput
from minimal_agent.tools.context import ToolContext


class TestValidation:
    async def test_valid_pattern(self, ctx: ToolContext):
        result = await Glob().validate(GlobInput(pattern="**/*.py"), ctx)
        assert result.ok is True

    async def test_rejects_empty_pattern(self, ctx: ToolContext):
        result = await Glob().validate(GlobInput(pattern="  "), ctx)
        assert result.ok is False

    async def test_rejects_a_session_without_files(self):
        result = await Glob().validate(GlobInput(pattern="*"), ToolContext())
        assert result.ok is False
        assert result.message == "This session has no files."


class TestInvoke:
    async def test_finds_matching_files(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.py").write_text("x")
        (tmp_path / "b.py").write_text("x")
        (tmp_path / "c.txt").write_text("x")

        result = await Glob().invoke(GlobInput(pattern="*.py"), ctx)

        assert result["num_files"] == 2
        assert sorted(result["filenames"]) == ["a.py", "b.py"]

    async def test_recursive_glob(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "deep.py").write_text("x")
        (tmp_path / "top.py").write_text("x")

        result = await Glob().invoke(GlobInput(pattern="**/*.py"), ctx)

        assert sorted(result["filenames"]) == ["sub/deep.py", "top.py"]

    async def test_folders_are_not_listed(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "src").mkdir()
        result = await Glob().invoke(GlobInput(pattern="*"), ctx)
        assert result["num_files"] == 0

    async def test_no_matches(self, ctx: ToolContext):
        result = await Glob().invoke(GlobInput(pattern="*.rs"), ctx)
        assert result["num_files"] == 0

    async def test_newest_first(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "a.py").write_text("first")
        (tmp_path / "b.py").write_text("second")
        os.utime(tmp_path / "a.py", (1_000_000, 1_000_000))

        result = await Glob().invoke(GlobInput(pattern="*.py"), ctx)

        assert result["filenames"] == ["b.py", "a.py"]

    async def test_truncation_at_max_results(self, tmp_path: Path, ctx: ToolContext):
        for i in range(110):
            (tmp_path / f"file{i:03d}.txt").write_text("x")

        result = await Glob().invoke(GlobInput(pattern="*.txt"), ctx)

        assert result["num_files"] == 110
        assert len(result["filenames"]) == 100
        assert result["truncated"] is True

    async def test_in_a_folder(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("x")

        result = await Glob().invoke(GlobInput(pattern="*.py", path="src"), ctx)

        assert result["filenames"] == ["src/main.py"]

    async def test_a_folder_outside_the_files_is_refused(self, ctx: ToolContext):
        with pytest.raises(PathOutsideFiles):
            await Glob().invoke(GlobInput(pattern="*", path="/etc"), ctx)


class TestRenderResult:
    def test_no_files(self):
        out = {"filenames": [], "num_files": 0, "truncated": False}
        assert Glob().render_result_for_assistant(out) == "No files found"

    def test_with_files(self):
        out = {"filenames": ["a.py", "b.py"], "num_files": 2, "truncated": False}
        assert Glob().render_result_for_assistant(out) == "a.py\nb.py"

    def test_truncated(self):
        out = {"filenames": ["a.py"], "num_files": 101, "truncated": True}
        rendered = Glob().render_result_for_assistant(out)
        assert "truncated" in rendered.lower()
