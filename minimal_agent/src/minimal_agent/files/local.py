"""LocalFiles: Files in a folder on this machine."""

import asyncio
import glob as globlib
import json
import shutil
from pathlib import Path

from .files import FileInfo, PathOutsideFiles, SearchMatch

SEARCH_TIMEOUT_SECONDS = 10
MAX_SEARCH_OUTPUT_BYTES = 10_000_000


class LocalFiles:
    """Files in a folder on this machine. An absolute path inside the
    folder works too. search runs ripgrep, which skips hidden files and
    what .gitignore lists."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def __repr__(self) -> str:
        return f"LocalFiles({str(self.root)!r})"

    def full_path(self, path: str) -> Path:
        """The path on this machine. Raises PathOutsideFiles when path
        leads outside the folder."""
        full = (self.root / path).resolve()
        if not full.is_relative_to(self.root):
            raise PathOutsideFiles(f"{path} is outside {self.root}")
        return full

    def _info(self, full: Path) -> FileInfo:
        stat = full.stat()
        return FileInfo(
            path=full.relative_to(self.root).as_posix(),
            size=stat.st_size,
            modified=stat.st_mtime,
            version=f"{stat.st_mtime_ns}-{stat.st_size}",
        )

    async def info(self, path: str) -> FileInfo | None:
        full = self.full_path(path)
        if not full.is_file():
            return None
        return self._info(full)

    async def read(self, path: str) -> bytes:
        return self.full_path(path).read_bytes()

    async def write(self, path: str, data: bytes) -> FileInfo:
        full = self.full_path(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
        return self._info(full)

    async def delete(self, path: str) -> None:
        self.full_path(path).unlink()

    async def glob(self, pattern: str, path: str = "") -> list[FileInfo]:
        folder = self.full_path(path)
        found = []
        for match in globlib.glob(pattern, root_dir=folder, recursive=True):
            full = (folder / match).resolve()
            if full.is_file() and full.is_relative_to(self.root):
                found.append(self._info(full))
        return found

    async def search(
        self,
        pattern: str,
        *,
        path: str = "",
        glob: str | None = None,
        ignore_case: bool = False,
        multiline: bool = False,
    ) -> list[SearchMatch]:
        ripgrep = shutil.which("rg")
        if ripgrep is None:
            raise RuntimeError(
                "ripgrep (rg) is not installed. Install it: "
                "https://github.com/BurntSushi/ripgrep#installation"
            )
        args = ["--json"]
        if ignore_case:
            args.append("-i")
        if multiline:
            args.extend(["-U", "--multiline-dotall"])
        if glob:
            args.extend(["--glob", glob])
        args.extend(
            ["--", pattern, self.full_path(path).relative_to(self.root).as_posix()]
        )
        process = await asyncio.create_subprocess_exec(
            ripgrep,
            *args,
            cwd=self.root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(), SEARCH_TIMEOUT_SECONDS
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            raise TimeoutError(
                f"The search took longer than {SEARCH_TIMEOUT_SECONDS} seconds. "
                "Search a smaller folder or fewer files."
            ) from None
        return _matches(stdout[:MAX_SEARCH_OUTPUT_BYTES])


def _matches(ripgrep_json: bytes) -> list[SearchMatch]:
    matches = []
    for line in ripgrep_json.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event["data"]
        text = data["lines"].get("text")
        if text is None:
            continue
        matches.append(
            SearchMatch(
                path=Path(data["path"]["text"]).as_posix(),
                line_number=data["line_number"],
                text=text.removesuffix("\n").removesuffix("\r"),
            )
        )
    return matches
