"""Tests for the ``edit_file`` builtin tool."""

from pathlib import Path

from minimal_agent.tools import ToolContext
from minimal_agent.tools.builtin.edit_file import EditFile, EditFileInput
from minimal_agent.tools.builtin.read_file import ReadFile, ReadFileInput
from minimal_agent.tools.results import ValidationErr, ValidationOk


async def _write_and_read(
    tmp_path: Path, path: str, content: str, ctx: ToolContext
) -> Path:
    """Write a file and read it with read_file, as the model would first."""
    full = tmp_path / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    await ReadFile().invoke(ReadFileInput(file_path=path), ctx)
    return full


# -- Metadata ----------------------------------------------------------------


def test_metadata():
    assert EditFile.name == "edit_file"
    assert EditFile.is_read_only is False
    assert EditFile.input_schema is EditFileInput


def test_as_llm_tool_schema():
    wire = EditFile().as_llm_tool()
    assert wire.name == "edit_file"
    assert "find-and-replace" in wire.description.lower()
    assert set(wire.parameters["required"]) == {"file_path", "old_string", "new_string"}


# -- Validation --------------------------------------------------------------


async def test_validate_rejects_outside_the_files(ctx):
    args = EditFileInput(file_path="/etc/passwd", old_string="a", new_string="b")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "outside" in result.message


async def test_validate_rejects_a_session_without_files():
    args = EditFileInput(file_path="a.py", old_string="a", new_string="b")
    result = await EditFile().validate(args, ToolContext())
    assert isinstance(result, ValidationErr)
    assert result.message == "This session has no files."


async def test_validate_rejects_nonexistent_file(ctx):
    args = EditFileInput(file_path="nope.py", old_string="a", new_string="b")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "not found" in result.message.lower()


async def test_validate_rejects_unread_file(tmp_path, ctx):
    (tmp_path / "file.py").write_text("hello", encoding="utf-8")
    args = EditFileInput(file_path="file.py", old_string="hello", new_string="world")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "not been read" in result.message


async def test_validate_rejects_a_file_changed_since_it_was_read(tmp_path, ctx):
    path = await _write_and_read(tmp_path, "file.py", "hello", ctx)
    path.write_text("hello modified", encoding="utf-8")

    args = EditFileInput(file_path="file.py", old_string="hello", new_string="world")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "modified since" in result.message


async def test_validate_rejects_identical_strings(tmp_path, ctx):
    await _write_and_read(tmp_path, "file.py", "hello world", ctx)

    args = EditFileInput(file_path="file.py", old_string="hello", new_string="hello")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "identical" in result.message


async def test_validate_rejects_old_string_not_found(tmp_path, ctx):
    await _write_and_read(tmp_path, "file.py", "hello world", ctx)

    args = EditFileInput(file_path="file.py", old_string="xyz", new_string="abc")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "not found" in result.message


async def test_validate_rejects_ambiguous_match(tmp_path, ctx):
    await _write_and_read(tmp_path, "file.py", "foo bar foo", ctx)

    args = EditFileInput(file_path="file.py", old_string="foo", new_string="baz")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationErr)
    assert "2 times" in result.message


async def test_validate_accepts_valid_edit(tmp_path, ctx):
    await _write_and_read(tmp_path, "file.py", "hello world", ctx)

    args = EditFileInput(file_path="file.py", old_string="hello", new_string="goodbye")
    result = await EditFile().validate(args, ctx)
    assert isinstance(result, ValidationOk)


# -- Invoke ------------------------------------------------------------------


async def test_invoke_replaces_content(tmp_path, ctx):
    path = await _write_and_read(tmp_path, "file.py", "def foo():\n    return 1\n", ctx)

    args = EditFileInput(
        file_path="file.py", old_string="return 1", new_string="return 42"
    )
    result = await EditFile().invoke(args, ctx)

    assert path.read_text() == "def foo():\n    return 42\n"
    assert result["file_path"] == "file.py"
    assert "return 42" in result["preview"]


async def test_a_second_edit_needs_no_new_read(tmp_path, ctx):
    await _write_and_read(tmp_path, "file.py", "aaa", ctx)

    await EditFile().invoke(
        EditFileInput(file_path="file.py", old_string="aaa", new_string="bbb"), ctx
    )

    args = EditFileInput(file_path="file.py", old_string="bbb", new_string="ccc")
    assert isinstance(await EditFile().validate(args, ctx), ValidationOk)


async def test_invoke_multiline_edit(tmp_path, ctx):
    path = await _write_and_read(
        tmp_path, "file.py", "line1\nline2\nline3\nline4\n", ctx
    )

    args = EditFileInput(
        file_path="file.py",
        old_string="line2\nline3",
        new_string="replaced2\nreplaced3\nextra",
    )
    await EditFile().invoke(args, ctx)

    assert path.read_text() == "line1\nreplaced2\nreplaced3\nextra\nline4\n"


# -- Permissions -------------------------------------------------------------


def test_needs_permission():
    args = EditFileInput(file_path="x.py", old_string="a", new_string="b")
    assert EditFile().needs_permission(args) is True


def test_permission_description():
    args = EditFileInput(
        file_path="x.py",
        old_string="one\ntwo\nthree",
        new_string="replaced",
    )
    desc = EditFile().permission_description(args)
    assert "Edit x.py" in desc
    assert "3 lines" in desc
    assert "with 1" in desc


# -- Render ------------------------------------------------------------------


def test_render_result():
    out = {"file_path": "x.py", "preview": "     1\thello"}
    rendered = EditFile().render_result_for_assistant(out)
    assert "Edited x.py" in rendered
    assert "hello" in rendered
