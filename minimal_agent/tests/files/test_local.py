"""LocalFiles: Files in a folder on this machine."""

import shutil
from pathlib import Path

import pytest

from minimal_agent.files import Files, LocalFiles, PathOutsideFiles, SearchMatch


def test_it_is_files():
    assert isinstance(LocalFiles("."), Files)


async def test_write_then_read(tmp_path: Path):
    files = LocalFiles(tmp_path)

    info = await files.write("notes/todo.md", b"buy milk")

    assert await files.read("notes/todo.md") == b"buy milk"
    assert info.path == "notes/todo.md"
    assert info.size == 8
    assert (tmp_path / "notes" / "todo.md").read_bytes() == b"buy milk"


async def test_info_of_a_missing_file_or_a_folder_is_none(tmp_path: Path):
    (tmp_path / "folder").mkdir()
    files = LocalFiles(tmp_path)

    assert await files.info("nope.txt") is None
    assert await files.info("folder") is None


async def test_the_version_changes_with_the_content(tmp_path: Path):
    files = LocalFiles(tmp_path)
    first = await files.write("a.txt", b"one")

    second = await files.write("a.txt", b"two!")

    assert first.version != second.version
    assert (await files.info("a.txt")).version == second.version


async def test_an_absolute_path_inside_the_folder_works(tmp_path: Path):
    files = LocalFiles(tmp_path)
    await files.write("a.txt", b"x")

    info = await files.info(str(tmp_path / "a.txt"))

    assert info.path == "a.txt"


@pytest.mark.parametrize(
    "path", ["../outside.txt", "/etc/passwd", "a/../../outside.txt"]
)
async def test_a_path_outside_the_folder_is_refused(tmp_path: Path, path: str):
    files = LocalFiles(tmp_path / "root")

    with pytest.raises(PathOutsideFiles):
        await files.read(path)


async def test_a_symlink_out_of_the_folder_is_refused(tmp_path: Path):
    (tmp_path / "root").mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    (tmp_path / "root" / "link.txt").symlink_to(tmp_path / "secret.txt")
    files = LocalFiles(tmp_path / "root")

    with pytest.raises(PathOutsideFiles):
        await files.read("link.txt")


async def test_delete(tmp_path: Path):
    files = LocalFiles(tmp_path)
    await files.write("a.txt", b"x")

    await files.delete("a.txt")

    assert await files.info("a.txt") is None
    with pytest.raises(FileNotFoundError):
        await files.delete("a.txt")


async def test_glob_lists_files_with_paths_from_the_root(tmp_path: Path):
    files = LocalFiles(tmp_path)
    await files.write("top.py", b"")
    await files.write("src/app.py", b"")
    await files.write("src/notes.md", b"")

    everything = await files.glob("**/*.py")
    in_src = await files.glob("*", "src")

    assert sorted(info.path for info in everything) == ["src/app.py", "top.py"]
    assert sorted(info.path for info in in_src) == ["src/app.py", "src/notes.md"]


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
class TestSearch:
    async def test_matching_lines_with_their_numbers(self, tmp_path: Path):
        files = LocalFiles(tmp_path)
        await files.write("a.txt", b"hello\nbye\nhello again\n")

        matches = await files.search("hello")

        assert matches == [
            SearchMatch(path="a.txt", line_number=1, text="hello"),
            SearchMatch(path="a.txt", line_number=3, text="hello again"),
        ]

    async def test_in_a_folder_with_a_glob(self, tmp_path: Path):
        files = LocalFiles(tmp_path)
        await files.write("src/a.py", b"x")
        await files.write("src/a.md", b"x")
        await files.write("b.py", b"x")

        matches = await files.search("x", path="src", glob="*.py")

        assert [match.path for match in matches] == ["src/a.py"]

    async def test_ignore_case(self, tmp_path: Path):
        files = LocalFiles(tmp_path)
        await files.write("a.txt", b"Hello\n")

        assert await files.search("hello") == []
        assert len(await files.search("hello", ignore_case=True)) == 1

    async def test_a_multiline_match_holds_every_line(self, tmp_path: Path):
        files = LocalFiles(tmp_path)
        await files.write("a.txt", b"start\nmiddle\nend\n")

        matches = await files.search("start.*end", multiline=True)

        assert matches == [
            SearchMatch(path="a.txt", line_number=1, text="start\nmiddle\nend")
        ]

    async def test_a_pattern_that_looks_like_a_flag(self, tmp_path: Path):
        files = LocalFiles(tmp_path)
        await files.write("a.txt", b"-v\n")

        assert len(await files.search("-v")) == 1

    async def test_a_folder_outside_is_refused(self, tmp_path: Path):
        with pytest.raises(PathOutsideFiles):
            await LocalFiles(tmp_path).search("x", path="..")
