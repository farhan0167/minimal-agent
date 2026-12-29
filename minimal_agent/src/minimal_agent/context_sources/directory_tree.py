"""Directory tree — a depth-limited file listing of the shell's root."""

import posixpath
import shlex
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..agent.view import SessionView

TIMEOUT_SECONDS = 10
SEPARATOR = "--- minimal-agent ---"
SKIPPED = (
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".mypy_cache",
    ".ruff_cache",
)


class DirectoryTreeSource:
    """Gathers a depth-limited file tree of the session's shell root, by
    running find in the shell."""

    def __init__(self, max_depth: int = 3) -> None:
        self._max_depth = max_depth

    @property
    def name(self) -> str:
        return "directoryStructure"

    async def gather(self, session: "SessionView") -> str | None:
        shell = session.shell
        if shell is None:
            return None
        skipped = " -o ".join(f"-name {shlex.quote(name)}" for name in SKIPPED)
        find = (
            f"find {shlex.quote(shell.root)} -mindepth 1 "
            f"-maxdepth {self._max_depth + 1} \\( {skipped} \\) -prune -o"
        )
        result = await shell.run(
            f"{find} -type d -print; echo {shlex.quote(SEPARATOR)}; "
            f"{find} -type f -print",
            timeout_seconds=TIMEOUT_SECONDS,
        )
        sections = result.stdout.split(SEPARATOR + "\n")
        if len(sections) != 2:
            return None
        folders, files = (
            [posixpath.relpath(line, shell.root) for line in section.splitlines()]
            for section in sections
        )
        lines = _tree(folders, files)
        return "\n".join(lines) if lines else None


def _tree(folders: list[str], files: list[str]) -> list[str]:
    """Folders first, then files, each by name, indented two spaces a
    level."""
    folders_in: dict[str, list[str]] = defaultdict(list)
    files_in: dict[str, list[str]] = defaultdict(list)
    for folder in folders:
        folders_in[posixpath.dirname(folder)].append(folder)
    for file in files:
        files_in[posixpath.dirname(file)].append(file)

    lines: list[str] = []

    def walk(folder: str, indent: str) -> None:
        for child in sorted(folders_in[folder], key=posixpath.basename):
            lines.append(f"{indent}{posixpath.basename(child)}/")
            walk(child, indent + "  ")
        for file in sorted(files_in[folder], key=posixpath.basename):
            lines.append(f"{indent}{posixpath.basename(file)}")

    walk("", "")
    return lines
