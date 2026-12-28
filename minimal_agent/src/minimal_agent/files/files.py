"""The Files interface: the files an agent reads and saves.

A session gets its Files from its agent (Agent(files=...)), and the file
tools reach them as ctx.session.files. Paths are relative to the files'
root and use "/", such as "notes/todo.md".
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class PathOutsideFiles(ValueError):
    """The path leads outside the files' root."""


@dataclass(frozen=True)
class FileInfo:
    """One file. version changes whenever the file's content does, so a
    tool can tell whether a file changed since it read it."""

    path: str
    size: int
    modified: float
    version: str


@dataclass(frozen=True)
class SearchMatch:
    """A line that matched a search. line_number counts from 1. A
    multiline match holds every line it spans."""

    path: str
    line_number: int
    text: str


@runtime_checkable
class Files(Protocol):
    async def info(self, path: str) -> FileInfo | None:
        """The file at path, or None when there is none. A folder is not a
        file."""
        ...

    async def read(self, path: str) -> bytes:
        """Raises FileNotFoundError when there is no file at path."""
        ...

    async def write(self, path: str, data: bytes) -> FileInfo:
        """Create or replace the file, with any folders it needs."""
        ...

    async def delete(self, path: str) -> None:
        """Raises FileNotFoundError when there is no file at path."""
        ...

    async def glob(self, pattern: str, path: str = "") -> list[FileInfo]:
        """The files under path whose path from there matches pattern, such
        as "**/*.py"."""
        ...

    async def search(
        self,
        pattern: str,
        *,
        path: str = "",
        glob: str | None = None,
        ignore_case: bool = False,
        multiline: bool = False,
    ) -> list[SearchMatch]:
        """The lines that match the regular expression pattern, in the files
        under path (or the file at path). glob limits the files searched by
        name, such as "*.py". With multiline, a match may span lines."""
        ...
