"""Tests for the built-in variables."""

import asyncio
import datetime
import platform
from pathlib import Path

import pytest

from minimal_agent.agent import NullScope, SessionView, Workspace
from minimal_agent.files import LocalFiles
from minimal_agent.prompt.built_ins import (
    BUILT_IN,
    MAX_STATUS_LINES,
    MAX_TREE_LINES,
    agents_md,
    check_plain,
    directory_tree,
    git_status,
    skills,
    workspace,
)
from minimal_agent.skills import SkillMeta, SkillSource

from ..conftest import bare_view


async def _git(folder: Path, *args: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(folder),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()


async def _repo(folder: Path) -> None:
    await _git(folder, "init", "-b", "main")
    await _git(folder, "config", "user.email", "test@test.com")
    await _git(folder, "config", "user.name", "Test")
    (folder / "file.txt").write_text("hello")
    await _git(folder, "add", ".")
    await _git(folder, "commit", "-m", "init")


class TestCheckPlain:
    @pytest.mark.parametrize(
        "value",
        ["text", 3, 1.5, True, None, [], {}, {"a": [1, {"b": None}]}],
    )
    def test_accepts_plain_data(self, value):
        check_plain("v", value)

    @pytest.mark.parametrize("value", [object(), (1, 2), {1: "a"}, [{"a": {1}}]])
    def test_refuses_anything_else(self, value):
        with pytest.raises(TypeError, match="variable 'v'"):
            check_plain("v", value)


class TestWorkspace:
    async def test_with_files_and_shell(self, tmp_path: Path):
        assert await workspace(bare_view(tmp_path)) == {
            "root": str(tmp_path),
            "platform": platform.system().lower(),
            "date": datetime.date.today().isoformat(),
            "is_git": False,
            "has_files": True,
        }

    async def test_git_dir(self, tmp_path: Path):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        assert (await workspace(bare_view(tmp_path)))["is_git"] is True

    async def test_files_without_a_shell(self, tmp_path: Path):
        view = SessionView(
            scope=NullScope(), workspace=Workspace(files=LocalFiles(tmp_path))
        )
        result = await workspace(view)
        assert result["root"] is None
        assert result["platform"] is None
        assert result["has_files"] is True

    async def test_always_has_a_date(self):
        result = await workspace(bare_view())
        assert result["date"] == datetime.date.today().isoformat()
        assert result["is_git"] is None
        assert result["has_files"] is False


class TestAgentsMd:
    async def test_empty_without_files(self):
        assert await agents_md(bare_view()) == ""

    async def test_empty_when_missing(self, tmp_path: Path):
        assert await agents_md(bare_view(tmp_path)) == ""

    async def test_empty_when_blank(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("   \n\n  ")
        assert await agents_md(bare_view(tmp_path)) == ""

    async def test_passthrough_content(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("Use tabs, not spaces.")
        assert await agents_md(bare_view(tmp_path)) == "Use tabs, not spaces."

    async def test_expands_import_at_line_start(self, tmp_path: Path):
        (tmp_path / "CLAUDE.md").write_text("Project rules here.")
        (tmp_path / "AGENTS.md").write_text("Header\n@CLAUDE.md\nFooter")
        result = await agents_md(bare_view(tmp_path))
        assert result == "Header\nProject rules here.\nFooter"

    async def test_missing_import_left_literal(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("@NOPE.md")
        assert await agents_md(bare_view(tmp_path)) == "@NOPE.md"

    async def test_import_not_at_line_start_ignored(self, tmp_path: Path):
        (tmp_path / "CLAUDE.md").write_text("SHOULD NOT APPEAR")
        (tmp_path / "AGENTS.md").write_text("ping user @CLAUDE.md now")
        result = await agents_md(bare_view(tmp_path))
        assert result == "ping user @CLAUDE.md now"

    async def test_import_one_level_only(self, tmp_path: Path):
        (tmp_path / "B.md").write_text("leaf")
        (tmp_path / "CLAUDE.md").write_text("start\n@B.md\nend")
        (tmp_path / "AGENTS.md").write_text("@CLAUDE.md")
        assert await agents_md(bare_view(tmp_path)) == "start\n@B.md\nend"

    async def test_import_outside_root_left_literal(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("@../secret.md")
        assert await agents_md(bare_view(tmp_path)) == "@../secret.md"

    async def test_long_file_kept_whole(self, tmp_path: Path):
        (tmp_path / "AGENTS.md").write_text("x" * 100_000)
        assert await agents_md(bare_view(tmp_path)) == "x" * 100_000


class TestGitStatus:
    async def test_empty_without_a_shell(self):
        assert await git_status(bare_view()) == {}

    async def test_empty_outside_a_git_repo(self, tmp_path: Path):
        assert await git_status(bare_view(tmp_path)) == {}

    async def test_clean_repo(self, tmp_path: Path):
        await _repo(tmp_path)
        result = await git_status(bare_view(tmp_path))
        assert result["branch"] == "main"
        assert result["status"] == []
        assert result["more"] == 0
        assert len(result["commits"]) == 1
        assert result["commits"][0].endswith(" init")

    async def test_keeps_the_leading_space_of_status_lines(self, tmp_path: Path):
        await _repo(tmp_path)
        (tmp_path / "file.txt").write_text("changed")
        result = await git_status(bare_view(tmp_path))
        assert result["status"] == [" M file.txt"]

    async def test_status_capped(self, tmp_path: Path):
        await _repo(tmp_path)
        for i in range(MAX_STATUS_LINES + 3):
            (tmp_path / f"new{i:03}.txt").write_text("")
        result = await git_status(bare_view(tmp_path))
        assert len(result["status"]) == MAX_STATUS_LINES
        assert result["more"] == 3


class TestDirectoryTree:
    async def test_empty_without_a_shell(self):
        assert await directory_tree(bare_view()) == ""

    async def test_empty_directory(self, tmp_path: Path):
        assert await directory_tree(bare_view(tmp_path)) == ""

    async def test_folders_first_indented(self, tmp_path: Path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("")
        (tmp_path / "README.md").write_text("")
        result = await directory_tree(bare_view(tmp_path))
        assert result == "src/\n  main.py\nREADME.md"

    async def test_skips_noise_dirs(self, tmp_path: Path):
        (tmp_path / ".git").mkdir()
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("")
        result = await directory_tree(bare_view(tmp_path))
        assert ".git" not in result
        assert "__pycache__" not in result

    async def test_capped(self, tmp_path: Path):
        for i in range(MAX_TREE_LINES + 5):
            (tmp_path / f"f{i:04}.txt").write_text("")
        lines = (await directory_tree(bare_view(tmp_path))).splitlines()
        assert len(lines) == MAX_TREE_LINES + 1
        assert lines[-1] == "... (5 more)"


class TestSkills:
    def _make(self, name: str, desc: str, shadowed: bool = False) -> SkillMeta:
        return SkillMeta(
            name=name,
            description=desc,
            path=Path(f"/fake/{name}/SKILL.md"),
            source=SkillSource.PROJECT,
            shadowed_by=SkillSource.USER if shadowed else None,
        )

    def test_empty(self):
        assert skills([]) == []

    def test_leaves_out_shadowed(self):
        found = [
            self._make("commit", "Project commit."),
            self._make("commit", "User commit.", shadowed=True),
        ]
        assert skills(found) == [{"name": "commit", "description": "Project commit."}]


async def test_every_built_in_is_plain_data(tmp_path: Path):
    await _repo(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Rules.")
    view = bare_view(tmp_path)
    for name, built_in in BUILT_IN.items():
        check_plain(name, await built_in(view))
