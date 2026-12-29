"""Integration tests for the WriteFile tool (validate + invoke)."""

from pathlib import Path

from minimal_agent.tools.builtin.read_file import ReadFile, ReadFileInput
from minimal_agent.tools.builtin.write_file import WriteFile, WriteFileInput
from minimal_agent.tools.context import ToolContext

from ....conftest import bare_view


async def _read(path: str, ctx: ToolContext) -> None:
    await ReadFile().invoke(ReadFileInput(file_path=path), ctx)


class TestValidation:
    async def test_valid_write_new_file(self, ctx: ToolContext):
        args = WriteFileInput(file_path="new.txt", content="hello")
        assert (await WriteFile().validate(args, ctx)).ok is True

    async def test_rejects_outside_the_files(self, ctx: ToolContext):
        args = WriteFileInput(file_path="/etc/shadow", content="x")
        result = await WriteFile().validate(args, ctx)
        assert result.ok is False
        assert "outside" in result.message

    async def test_rejects_a_session_without_files(self):
        args = WriteFileInput(file_path="new.txt", content="x")
        result = await WriteFile().validate(args, ToolContext())
        assert result.ok is False
        assert result.message == "This session has no files."

    async def test_rejects_existing_file_not_read(
        self, tmp_path: Path, ctx: ToolContext
    ):
        (tmp_path / "existing.txt").write_text("old")
        args = WriteFileInput(file_path="existing.txt", content="new")
        result = await WriteFile().validate(args, ctx)
        assert result.ok is False
        assert "not been read" in result.message

    async def test_rejects_a_file_changed_since_it_was_read(
        self, tmp_path: Path, ctx: ToolContext
    ):
        (tmp_path / "stale.txt").write_text("original")
        await _read("stale.txt", ctx)
        (tmp_path / "stale.txt").write_text("modified externally")
        args = WriteFileInput(file_path="stale.txt", content="overwrite")
        result = await WriteFile().validate(args, ctx)
        assert result.ok is False
        assert "modified since" in result.message

    async def test_allows_existing_file_after_read(
        self, tmp_path: Path, ctx: ToolContext
    ):
        (tmp_path / "read_first.txt").write_text("content")
        await _read("read_first.txt", ctx)
        args = WriteFileInput(file_path="read_first.txt", content="updated")
        assert (await WriteFile().validate(args, ctx)).ok is True

    async def test_a_read_in_another_session_does_not_count(
        self, tmp_path: Path, ctx: ToolContext
    ):
        (tmp_path / "shared.txt").write_text("content")
        other = ToolContext(session=bare_view(tmp_path))
        await _read("shared.txt", ctx)
        args = WriteFileInput(file_path="shared.txt", content="updated")
        assert (await WriteFile().validate(args, other)).ok is False


class TestInvoke:
    async def test_creates_new_file(self, tmp_path: Path, ctx: ToolContext):
        args = WriteFileInput(file_path="created.txt", content="hello\nworld\n")
        result = await WriteFile().invoke(args, ctx)

        assert result == {"type": "create", "file_path": "created.txt", "num_lines": 2}
        assert (tmp_path / "created.txt").read_text() == "hello\nworld\n"

    async def test_creates_nested_folders(self, tmp_path: Path, ctx: ToolContext):
        args = WriteFileInput(file_path="a/b/deep.txt", content="deep")
        await WriteFile().invoke(args, ctx)
        assert (tmp_path / "a" / "b" / "deep.txt").read_text() == "deep"

    async def test_updates_an_existing_file(self, tmp_path: Path, ctx: ToolContext):
        (tmp_path / "old.txt").write_text("old")
        args = WriteFileInput(file_path="old.txt", content="new")
        result = await WriteFile().invoke(args, ctx)
        assert result["type"] == "update"

    async def test_empty_content_has_no_lines(self, ctx: ToolContext):
        args = WriteFileInput(file_path="empty.txt", content="")
        assert (await WriteFile().invoke(args, ctx))["num_lines"] == 0

    async def test_successive_writes_without_re_read(self, ctx: ToolContext):
        """After a write records the new version, a second write validates."""
        await WriteFile().invoke(
            WriteFileInput(file_path="multi.txt", content="v1"), ctx
        )
        args = WriteFileInput(file_path="multi.txt", content="v2")
        assert (await WriteFile().validate(args, ctx)).ok is True


class TestRenderResult:
    def test_render_create(self):
        out = {"type": "create", "file_path": "new.py", "num_lines": 10}
        assert (
            WriteFile().render_result_for_assistant(out) == "Created new.py (10 lines)"
        )

    def test_render_update(self):
        out = {"type": "update", "file_path": "old.py", "num_lines": 5}
        assert (
            WriteFile().render_result_for_assistant(out) == "Updated old.py (5 lines)"
        )
