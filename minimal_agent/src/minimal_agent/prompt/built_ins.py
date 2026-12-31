"""Built-in variables: what the framework gathers from the session for the
template, as plain data.

Each built-in returns an empty value ("", [] or {}) when there's nothing to
give, so `{% if git_status %}` works in a template. `skills` comes from the
agent's configuration, not the session, so it isn't in BUILT_IN.
"""

import datetime
import platform
import posixpath
import re
import shlex
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Union

from ..files import PathOutsideFiles
from ..skills import SkillMeta

if TYPE_CHECKING:
    from ..agent.view import SessionView
    from ..files import Files

Value = Union[str, int, float, bool, None, list["Value"], dict[str, "Value"]]

BuiltIn = Callable[["SessionView"], Awaitable[Value]]

TIMEOUT_SECONDS = 10
SEPARATOR = "--- minimal-agent ---"

MAX_STATUS_LINES = 50
COMMITS = 5

AGENTS_MD = "AGENTS.md"
IMPORT = re.compile(r"^\s*@(?P<path>\S+)\s*$")

TREE_DEPTH = 3
MAX_TREE_LINES = 200
SKIPPED = (
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".mypy_cache",
    ".ruff_cache",
)


def check_plain(name: str, value: object) -> None:
    """Raise TypeError naming the variable unless value is plain data: text,
    numbers, true/false, None, and lists and dicts of those, with text keys."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return
    if isinstance(value, list):
        for item in value:
            check_plain(name, item)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            check_plain(name, item)
        return
    raise TypeError(
        f"variable {name!r} holds {type(value).__name__}, expected plain data"
    )


async def workspace(session: "SessionView") -> dict[str, Value]:
    """Where the agent acts: {"root", "platform", "date", "is_git",
    "has_files"}. root and platform are None without a shell, is_git is
    None without files."""
    files, shell = session.files, session.shell
    is_git = None
    if files is not None:
        is_git = await files.info(".git/HEAD") is not None
    return {
        "root": shell.root if shell is not None else None,
        "platform": platform.system().lower() if shell is not None else None,
        "date": datetime.date.today().isoformat(),
        "is_git": is_git,
        "has_files": files is not None,
    }


async def agents_md(session: "SessionView") -> str:
    """AGENTS.md at the root of the session's files, "" if missing or blank.

    A line that is exactly `@<path>` is replaced by that file's contents,
    one level deep; a missing target leaves the line as written.
    """
    files = session.files
    if files is None:
        return ""
    raw = await _read(files, AGENTS_MD)
    if raw is None or not raw.strip():
        return ""
    lines: list[str] = []
    for line in raw.splitlines():
        match = IMPORT.match(line)
        imported = await _read(files, match.group("path")) if match else None
        lines.append(imported.rstrip("\n") if imported is not None else line)
    text = "\n".join(lines)
    return text if text.strip() else ""


async def git_status(session: "SessionView") -> dict[str, Value]:
    """{"branch", "status": [...], "more", "commits": [...]} from git in the
    session's shell, {} without a shell or outside a git repo. status holds
    up to MAX_STATUS_LINES lines of `git status --short`, and more counts
    the rest."""
    shell = session.shell
    if shell is None:
        return {}
    git = f"git -C {shlex.quote(shell.root)}"
    result = await shell.run(
        f"if {git} rev-parse --is-inside-work-tree >/dev/null 2>&1; then "
        f"{git} branch --show-current; echo {shlex.quote(SEPARATOR)}; "
        f"{git} status --short; echo {shlex.quote(SEPARATOR)}; "
        f"{git} log --oneline -n {COMMITS}; fi",
        timeout_seconds=TIMEOUT_SECONDS,
    )
    sections = result.stdout.split(SEPARATOR + "\n")
    if len(sections) != 3:
        return {}
    branch, status, commits = (
        [line.rstrip() for line in section.splitlines() if line.strip()]
        for section in sections
    )
    return {
        "branch": branch[0].strip() if branch else "",
        "status": status[:MAX_STATUS_LINES],
        "more": max(len(status) - MAX_STATUS_LINES, 0),
        "commits": commits,
    }


async def directory_tree(session: "SessionView") -> str:
    """A file tree of the session's shell root, TREE_DEPTH levels deep,
    folders first, cut at MAX_TREE_LINES lines. "" without a shell or for an
    empty folder."""
    shell = session.shell
    if shell is None:
        return ""
    skipped = " -o ".join(f"-name {shlex.quote(name)}" for name in SKIPPED)
    find = (
        f"find {shlex.quote(shell.root)} -mindepth 1 "
        f"-maxdepth {TREE_DEPTH + 1} \\( {skipped} \\) -prune -o"
    )
    result = await shell.run(
        f"{find} -type d -print; echo {shlex.quote(SEPARATOR)}; {find} -type f -print",
        timeout_seconds=TIMEOUT_SECONDS,
    )
    sections = result.stdout.split(SEPARATOR + "\n")
    if len(sections) != 2:
        return ""
    folders, files = (
        [posixpath.relpath(line, shell.root) for line in section.splitlines()]
        for section in sections
    )
    lines = _tree(folders, files)
    if len(lines) > MAX_TREE_LINES:
        more = len(lines) - MAX_TREE_LINES
        lines = lines[:MAX_TREE_LINES] + [f"... ({more} more)"]
    return "\n".join(lines)


def skills(found: list[SkillMeta]) -> list[dict[str, Value]]:
    """[{"name", "description"}, ...] for the skills not shadowed by
    another of the same name."""
    return [
        {"name": skill.name, "description": skill.description}
        for skill in found
        if skill.shadowed_by is None
    ]


BUILT_IN: dict[str, BuiltIn] = {
    "workspace": workspace,
    "agents_md": agents_md,
    "git_status": git_status,
    "directory_tree": directory_tree,
}


async def _read(files: "Files", path: str) -> str | None:
    try:
        return (await files.read(path)).decode("utf-8")
    except (OSError, UnicodeDecodeError, PathOutsideFiles):
        return None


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
